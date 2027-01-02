# Architecture

Optimus works in three stages: capture, analyze and render. Optional AI work runs after them.

## Design choices

1. **Optimus does not fork the recorder.** It uses `frappe.recorder` for SQL capture, with `record(force=True)` and `dump()`.
2. **The order of the hooks activates a user.** The Frappe `before_request` hook runs first. It does nothing without the global recorder flag. The Optimus hook runs second and starts the recorder only for a user with an active session.
3. **Background jobs inherit the session.** A wrapper on `frappe.enqueue` adds `_profiler_session_id` to the job arguments. The worker removes it before your method runs.
4. **Browser capture wraps web standards.** `optimus_frontend.js` wraps `window.fetch` and `XMLHttpRequest`, not Frappe APIs. These web standards stay stable through Frappe upgrades, but jQuery `ajaxComplete` hooks stop if Frappe removes jQuery.
5. **Analyzers are pure functions.** Each one takes recordings and a context, and returns a result. You can test it from JSON fixtures without a site.

For more detail, read the docstrings in [`optimus/analyze.py`](https://github.com/aerele/optimus/blob/main/optimus/analyze.py) and the [renderer README](https://github.com/aerele/optimus/blob/main/optimus/renderer/README.md).

## Capture

Capture records each request and each background job of the user who has an active session.

```mermaid
flowchart TD
    record["frappe.recorder.record"] --> before["hooks_callbacks.before_request"]
    before -->|"the user has an active session"| forced["capture.record_forced"]
    forced --> enqueue["frappe.enqueue (wrapped by _patch_enqueue)"]
    forced --> after["hooks_callbacks.after_request"]
    after --> register["session.register_recording"]
    register --> dump["frappe.recorder.dump"]
    enqueue -->|"_profiler_session_id"| beforejob["hooks_callbacks.before_job"]
    beforejob --> forcedjob["capture.record_forced (job)"]
    forcedjob --> dumpjob["frappe.recorder.dump (job)"]
    dumpjob --> afterjob["hooks_callbacks.after_job"]
    afterjob --> registerjob["session.register_recording (job)"]
    dump --> redis[("RECORDER_REQUEST_HASH")]
    dumpjob --> redis
```

1. `frappe.recorder.record` runs first and does nothing without the global flag.
2. `hooks_callbacks.before_request` checks for an active session and calls `capture.record_forced`.
3. The request code can call `frappe.enqueue`. The wrapper adds `_profiler_session_id` to the job.
4. `hooks_callbacks.after_request` calls `session.register_recording`. Then `frappe.recorder.dump` writes the recording to Redis.
5. In the worker, `hooks_callbacks.before_job` removes `_profiler_session_id` and starts the recorder.
6. After the job, `frappe.recorder.dump` writes the recording. Then `hooks_callbacks.after_job` registers it.

For each recording, Optimus also collects:

- A Python call tree from `pyinstrument`.
- The calls to `frappe.get_doc`, the cache and `has_permission`.
- Lock events and server resource data.
- Browser request times and Web Vitals, sent to `api.submit_frontend_metrics`.

Optimus masks sensitive values at capture time. A patch on the Frappe `Recorder` masks `form_dict`, headers and SQL literals before they reach Redis.

Not all data in Redis expires. Call trees, argument logs, lock events, server data and browser timings expire after 6 hours. The SQL recordings and the list of recordings of a session have no time limit. A session that becomes `Ready` removes them. A `Failed` session keeps them. See [the Redis data and clean-up](operations.md#redis-data-and-clean-up) and [the Redis schema](REDIS-SCHEMA.md).

## Analyze

`api.stop` starts `analyze.run`. It runs on the `long` queue. If the scheduler is disabled, it runs in the Stop request, with a limit on the number of recordings.

```mermaid
flowchart TD
    stop["api.stop"] --> queue["api._enqueue_analyze"]
    queue --> run["analyze.run"]
    run --> wait["_bg_wait_for_pending_jobs"]
    wait --> flight["_acquire_singleflight"]
    flight --> fetch["_fetch_recordings"]
    fetch --> enrich["_enrich_recordings"]
    enrich --> builtin["built-in analyzers (see Findings)"]
    builtin --> custom["optimus_analyzers hook"]
    custom --> snippets["_enrich_findings_with_source_snippets"]
    snippets --> persist["_persist"]
    persist --> bundle["_persist_recordings_file"]
    bundle --> render["_render_and_attach_reports"]
    render --> ready["Ready"]
    ready --> cleanup["_cleanup_redis"]
    cleanup --> arm["_auto_arm_phase2"]
    arm --> ai["queue_analyze_time_ai"]
```

1. `api.stop` marks the session **Stopping** and calls `api._enqueue_analyze`.
2. `_bg_wait_for_pending_jobs` waits for the jobs of the flow. The status is **Capturing Background Jobs**.
3. `_acquire_singleflight` lets only one analysis do the heavy work at one time.
4. `_fetch_recordings` reads the recordings from Redis. `_enrich_recordings` runs EXPLAIN on the queries.
5. The [built-in analyzers (see Findings)](findings.md) run, then the analyzers from the `optimus_analyzers` hook.
6. `_enrich_findings_with_source_snippets` adds source lines to the findings.
7. `_persist` writes the Optimus Session. `_persist_recordings_file` saves a private copy of the recordings.
8. `_render_and_attach_reports` saves the report, and the status becomes **Ready**.
9. `_cleanup_redis` removes the data of the session. `_auto_arm_phase2` can start a line-profile run.
10. `queue_analyze_time_ai` queues the optional AI work.

An error changes the status to **Failed**. Each analyzer has a soft limit of 60 seconds, which only adds a warning. The analysis has a budget of 20 minutes. After it, Optimus skips the other analyzers and adds a warning.

## Render

The renderer is one Jinja template, `optimus/templates/report.html`. It makes one self-contained HTML report without JavaScript.

`renderer.render_raw` calls `renderer.render`. The renderer masks sensitive values again as a second defense. Optimus saves the HTML as a private File. A later **Regenerate Reports** renders the saved recordings again. See [the report](report.md).

A template or CSS change needs no asset build. It takes effect at the next render.

## AI refresh

AI work runs after analysis, or when you click **Refresh AI suggestions**. SQL owns the state of each run. The queue only delivers the job.

```mermaid
flowchart TD
    manual["api.refill_ai_suggestions"] --> start["ai_jobs.start_refresh"]
    auto["analyze.queue_analyze_time_ai"] --> start
    start --> admit["ai_refresh_store.admit"]
    admit --> queued(["queued"])
    queued --> send["ai_jobs._send_slice"]
    send --> slice["ai_jobs.run_ai_refresh_slice"]
    slice --> claim["ai_refresh_store.claim"]
    claim --> running(["running"])
    running --> begin["ai_refresh_store.begin_attempt"]
    begin --> provider["ai_fix.suggest_fix or ai_fix.humanize_steps"]
    provider --> settle["ai_refresh_store.settle_attempt"]
    settle --> running
    running -->|"the time of the slice ends"| next["ai_refresh_store.continue_run"]
    next --> queued
    next --> stopped(["stopped"])
    running --> finish["ai_refresh_store.finish"]
    finish --> complete(["complete"])
    finish --> stopped
    queued -->|"api.cancel_ai_refresh"| cancelled(["cancelled"])
    running -->|"api.cancel_ai_refresh"| cancelled
    queued -->|"lease or deadline ends"| interrupted(["interrupted"])
    running -->|"lease ends or worker fails"| interrupted
```

1. `api.refill_ai_suggestions` (your click) or `analyze.queue_analyze_time_ai` calls `ai_jobs.start_refresh`.
2. `ai_refresh_store.admit` reserves the session and writes a `queued` run. It can also refuse.
3. `ai_jobs._send_slice` puts `ai_jobs.run_ai_refresh_slice` on the AI queue.
4. `ai_refresh_store.claim` changes the run to `running`.
5. For each item, `begin_attempt` records the send intent. Then the provider call runs, and `settle_attempt` records the result.
6. When the slice time ends, `continue_run` queues the next slice. It can also stop the run at its deadline or without progress.
7. `finish` ends the run as `complete` or `stopped`.
8. A cancel gives `cancelled`. A live run that reaches its deadline ends as `stopped`. A run of a dead worker ends as `interrupted` when the recovery sweep or the next admission finds it.

The session banner shows the same states with a capital letter. For recovery and billing rules, see [background AI refresh](AI-REFRESH.md).

## Hooks

`optimus/hooks.py` registers these hooks:

| Hook | Function | Purpose |
|---|---|---|
| `app_include_js`, `app_include_css` | `optimus_pill_state.js`, `floating_widget.js`, `optimus_frontend.js`, `floating_widget.css` | Load the widget and the browser capture on Desk. |
| `after_install`, `before_uninstall` | `optimus.install` | Set up and remove the app. |
| `after_migrate` | `optimus.install.after_migrate` | Seed the AI refresh lock row again. |
| `boot_session` | `optimus.boot.boot_session` | Tell the widget if Optimus is on and the user can profile. |
| `before_request`, `after_request` | `optimus.hooks_callbacks` and `optimus.line_profile.hooks` | Capture and line-profile requests. |
| `before_job`, `after_job` | `optimus.hooks_callbacks` and `optimus.line_profile.hooks` | The same for background jobs. |
| `persistent_cache_keys` | `profiler:*`, `optimus:*` | Keep Optimus keys when the cache clears. |
| `scheduler_events`, each minute | `optimus.ai_jobs.recover_pending`, `optimus.line_profile.jobs.recover_pending` | Recover AI and line-profile work. |
| `scheduler_events`, every 5 minutes | `optimus.janitor.sweep_stale_sessions` | End stale sessions. |
| `scheduler_events`, daily | `optimus.janitor.sweep_old_sessions` | Delete old sessions. |
| `has_permission` for `File` | `optimus.permissions.file_has_permission` | Limit access to report and recording files. |
| `doc_events` for `File` and session child rows | `optimus.managed` | Protect report files and session rows from edits. |
| `doc_events` for `User` | `optimus.install.on_user_role_change` | Give Optimus User to each System Manager. |
| `doc_events` for `Error Log` | `optimus.error_log_mask.mask_error_log` | Mask AI provider keys. |

At import, `optimus/__init__.py` also installs these patches:

- The `frappe.enqueue` wrapper adds `_profiler_session_id` for a session and `_lp_session_id` for a line-profile run.
- The `Recorder` patch masks sensitive values.
- A probe frees a line-profiler monitoring slot that a dead worker left.
- Wrappers on `frappe.get_doc`, the cache, `has_permission` and `Database.sql` collect extra events.

## Dependencies

`pyproject.toml` declares these runtime packages. Bench installs `frappe` itself (version 15 or 16). Python 3.10 or later is necessary.

| Package | Version | Use |
|---|---|---|
| `pyinstrument` | `>=4.6,<6` | Python call trees. |
| `line_profiler` | `>=5.0,<6` | Line profiling. |
| `requests` | `>=2.28` | AI provider calls. |
| `redis` | `>=4` | Capture storage. |
| `sqlparse` | `>=0.4` | SQL text. |
| `Jinja2` | `>=3.0` | The report template. |
| `nh3` | `>=0.2.22` | Sanitize AI report HTML. |
| `markdown2` | `>=2.5` | Convert AI Markdown. |
| `beautifulsoup4` | `>=4.12` | Clean report HTML. |
| `html5lib` | `>=1.1` | HTML parser for the PDF. |
| `tinycss2` | `>=1.2` | CSS for the PDF. |

Some packages come with Frappe:

- `frappe.recorder`: the SQL recorder.
- `sql_metadata`: the columns of a query, for index advice and the table breakdown.
- `psutil`: CPU, memory, load and swap data.
- `rq`: background job and queue data.
- `pygments`: code colors in the report. Without it, the report shows plain text.

Some analysis is in-house code. The EXPLAIN findings read the EXPLAIN output of the database. N+1 detection groups the captured stacks by file and line. `FRAMEWORK_APPS` and `project_post_fix_ms` are in `optimus/analyzers/base.py`.

The test-only packages, such as `pytest` and `hypothesis`, do not come with the app. See [the CI workflow](https://github.com/aerele/optimus/blob/main/.github/workflows/ci.yml).

## Custom analyzers

A Frappe app can add its own analyzers. List their dotted paths in the `hooks.py` of that app:

```python
optimus_analyzers = [
    "my_app.performance.analyzers.orders.analyze",
    "my_app.performance.analyzers.payments.analyze",
]
```

`hooks.py` is the only way to add them. There is no site configuration key for this. Each analyzer has this signature:

```python
def analyze(
    recordings: list[dict],
    context: optimus.analyzers.base.AnalyzeContext,
) -> optimus.analyzers.base.AnalyzerResult:
    ...
```

- Keep the function pure. Do not read or write the database.
- Custom analyzers run after the built-in analyzers. They can read `context.actions`, `context.findings` and `context.aggregate`.
- An exception does not stop the analysis. Optimus logs it, adds a warning and drops the findings of that analyzer.
- Use a `finding_type` from the list of the **Optimus Finding** DocType. Another value makes the save fail.

See [`optimus/analyzers/base.py`](https://github.com/aerele/optimus/blob/main/optimus/analyzers/base.py) for the types. The files under [`optimus/analyzers/`](https://github.com/aerele/optimus/tree/main/optimus/analyzers) are examples.

## Add a built-in analyzer

1. Create `optimus/analyzers/my_analyzer.py` with a pure `analyze(recordings, context) -> AnalyzerResult` function.
2. Add it to `_BUILTIN_ANALYZERS` in `analyze.py`.
3. Write a test in `optimus/tests/` with the fixtures in `optimus/tests/fixtures/`.
4. For a new finding type, add it to the enum in `optimus_finding.json`.
5. Add a patch under `optimus/patches/v0_X_Y/` that reloads the DocType.
6. If the new finding type has a concrete fix, add it to `_ACTIONABLE_FINDING_TYPES` in `optimus/renderer/_internal.py`. Without this entry, the report shows the finding under **Observations**.

`optimus/analyzers/infra_pressure.py` shows how `_conf()` reads a threshold from the site configuration.
