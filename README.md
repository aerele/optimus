# Optimus

**A flow-aware performance profiler for Frappe and ERPNext.** Records a real business workflow (Sales Invoice save → submit → Delivery Note → submit → …), joins it with server resource state and browser-side timings and produces a downloadable HTML report you can actually act on, with full stack traces and SQL literals for internal debugging.

> **Status:** `v0.12.193`: production-ready. MIT-licensed. Over 11,000 unit tests and 56 integration tests run in CI on every pull request and on merge (ruff + pytest on Python 3.14; bench-driven integration suite on Frappe v15 and v16). See the [CHANGELOG](./CHANGELOG.md) for the full feature history, including the v0.7.0 rename from `frappe_profiler` → `optimus`.

---

## Table of contents

- [What it is](#what-it-is)
- [What it isn't](#what-it-isnt)
- [Install](#install)
- [60-second quickstart](#60-second-quickstart)
- [Using Optimus](#using-optimus)
- [Sharing a report](#sharing-a-report)
- [Finding types](#finding-types)
- [How it works](#how-it-works)
- [Dependencies](#dependencies)
- [Comparison with alternatives](#comparison-with-alternatives)
- [Production safety](#production-safety)
- [Scheduler-disabled sites](#scheduler-disabled-sites)
- [Configuration: Optimus Settings (DocType)](#configuration-optimus-settings-doctype)
  - [General tab](#general-tab)
  - [Analysis tab](#analysis-tab)
  - [AI Fix Suggestions tab](#ai-fix-suggestions-tab)
- [Configuration: site_config.json (operator knobs)](#configuration-site_configjson-operator-knobs)
- [Runtime flags](#runtime-flags)
- [Custom analyzers](#custom-analyzers)
- [Verification checklist](#verification-checklist)
- [Troubleshooting](#troubleshooting)
- [Development](#development)
- [Contributing](#contributing)
- [License](#license)

---

## What it is

- **On-demand profiler for specific slow flows.** You press Start, run your slow flow, press Stop and get a report. No always-on overhead. No data egress. No external service.
- **Flow-aware.** Automatically captures the entire chain of HTTP requests **and** background jobs triggered by one business operation e.g. a single Sales Invoice `submit` that enqueues GL posting, stock updates and GST calculation shows up as one session, not four disconnected transactions. The only profiler that does this for Frappe.
- **One self-contained report.** Values under sensitive header and form keys are masked and user-typed notes are bleach-sanitized. Everything else, including SQL literals and stack traces, is in the file, so treat it as sensitive (see [Sharing a report](#sharing-a-report)).
- **ERPNext-native findings.** N+1 detection blames `erpnext/accounts/gl_entry.py:211` instead of `frappe/database/database.py:sql`. Findings know about Document hooks, permission queries, naming series and child table patterns.
- **Server + browser + infra in one report.** v0.5.0 adds per-action CPU/RSS/DB pool/RQ queue snapshots and per-XHR timings with Web Vitals, joined to the matching recording by correlation header. You can tell *code-slow* from *server-slow* and *backend-slow* from *network-slow*.

## What it isn't

- **Not always-on monitoring.** If you need *"alert me when production p95 regresses,"* use New Relic / Datadog / Sentry. We're opt-in and session-scoped by design.
- **Not distributed tracing.** We only see Frappe. A microservices architecture spanning Python + Go + Node needs OpenTelemetry.
- **Not a replacement for `frappe.recorder`.** We *extend* it we reuse its SQL capture and stack walker unchanged and add session tracking, multi-request joining, resource/frontend capture and the analyze pipeline on top.

---

## Install

```bash
cd ~/frappe-bench
bench get-app https://github.com/Aerele-RnD/optimus.git
bench setup requirements
bench --site <your-site> install-app optimus
bench restart
```

Tested on **Frappe v16** and **v15** with MariaDB and Redis. The app declares `required_apps = ["frappe"]`. Runtime dependencies are listed in [`pyproject.toml`](./pyproject.toml) and installed by `bench get-app` or `bench setup requirements`: `pyinstrument`, `line_profiler`, `requests`, `sqlparse`, `Jinja2`, `nh3` and `markdown2`. Some include compiled extensions with pre-built wheels; `nh3` is the Rust HTML sanitizer used for AI suggestions. Frappe v16 already installs `nh3` and `markdown2`. On Frappe v15, run `bench setup requirements` after pulling Optimus to install `nh3`; without it, AI suggestions safely fall back to escaped plain text in a `<pre>` block.

After install, an **Optimus User** role is created automatically. All existing System Managers are granted this role and new System Managers get it automatically via a `User.validate` hook.

> **After every upgrade:** run `bench --site <your-site> migrate`, then `bench restart` so the new code loads, then `bench --site <your-site> clear-cache`. Frappe caches the app's hook list, so without the last step, after the restart, requests that use an API key may not be recorded. To go back to an earlier version, switch the code, run `bench restart`, then `clear-cache`. Sessions captured **before** the restart have null call trees on their actions their line profiling picker dialog opens with a yellow "No curated functions available" callout pointing this out. Capture a fresh session after the restart for a working picker.

---

## 60-second quickstart

1. Open Desk. A bright red **Optimus** pill appears in the bottom-right corner.
2. Click it. A dialog asks for a label, an optional "Steps to Reproduce" note and a `Capture Python call tree` toggle (leave on).
3. Click **Start**. The pill turns green and shows an elapsed timer.
4. Run your flow save a Sales Invoice, submit it, wait for background jobs, whatever you want profiled.
5. Click the pill again to **Stop**. The pill turns orange ("Analyzing…") while the analyze pipeline runs (typically 2–15 seconds).
6. Click the pill once more (now blue, "Report ready") to jump to the session form.
7. Click **Download Report** (or **Open Report**). Read [Sharing a report](#sharing-a-report) before sending it to anyone.

That's the whole workflow. No configuration required.

---

## Using Optimus

### The floating widget

The bottom-right widget is the only control surface a regular user needs.
Its color reflects state:

| Color | State | Meaning |
|---|---|---|
| Red | Idle | No active session for this user. Click to start one. |
| Green | Recording | A session is live. Elapsed timer is shown. Click to stop. |
| Orange | Analyzing | Stop was clicked; the analyze worker is generating the report. |
| Blue | Report ready | Analyze finished. Click to jump to the Optimus Session form. |
| Gray | Disabled | The master kill-switch in Optimus Settings is off, or your user is not a System Manager. |

The widget is only shown to users with the **System Manager** role.

When a profiling session finishes, fails or ends with no recorded requests, a
popup shows the Optimus Session ID and a button that opens the record. It
appears once per run, even if several tabs are open, and only in a visible tab.
It waits while you are typing in a text field or while another dialog is open,
and opens anyway after about 30 seconds. It does not appear when you are
already on that session's form. A session that recorded no requests is shown as
**No data** instead of **Report ready**, in the pill, the alert and the
session form.

The Start dialog lets you set:

- **Label**: what shows up in the session list. Pick something
  searchable (`SI submit, 100 items` beats `test`).
- **Steps to Reproduce / Notes**: a rich-text block. Rendered at the
  top of the report. Use it to give context to whoever reads the
  report ("Customer says save takes 8s; happens on every SI ≥ 50
  items").
- **Capture Python call tree**: leave on for actionable findings.
  Turning it off gives you the v0.2.0 SQL-only behavior (~10–30%
  overhead instead of 1.5–2×), useful only when you specifically
  want to verify a SQL-level hypothesis without Python overhead.

### The Optimus Session form

Every session lands as an **Optimus Session** row. The form has three
read-only sections:

1. **Status + timing**: Recording / Analyzing / Ready / Failed; start
   time; analyze wall-clock duration; counts of actions and findings.
   While a line profiling run is in progress, the header badge reads
   **Line profile analyzing** or **Line profile recording** (in grey) instead
   of **Ready**, and returns to **Ready** when the run finishes.
2. **Report**: a file link plus action buttons:
   - **Download Report** / **Open Report**: the HTML report. Download asks
     for confirmation because the file holds literal SQL values, request
     headers and stack traces. A `File.has_permission` hook runs in Frappe's permission
     checks (the File form, REST, `frappe.has_permission`) and lets
     only a System Manager or the recording user through; a direct
     download URL bypasses the hook and grants access to anyone who
     can read the parent Optimus Session, including a read-sharee.
   - **Re-analyze**: re-runs the analyze pipeline from the captured
     recordings. Call trees and timings expire from Redis 6 hours after
     they are captured; the SQL recordings stay until the session is
     analyzed or cleaned up, so SQL findings can still be recomputed.
     A call tree is stored compacted and at most 1 MiB per request; a very
     long or branchy request is thinned to fit and the report says so.
     Useful when a session ends `Failed` because of a transient
     error. Once the SQL recordings are gone re-analyze can still
     re-render reports from the persisted DocType data, but cannot
     recompute findings.
   - **Regenerate Reports**: re-renders the HTML file from the
     persisted Action/Finding rows. Cheaper than a full re-analyze;
     useful after an Optimus upgrade that improves the renderer. It
     does not re-run the analyzer and does not call the AI provider;
     saved AI suggestions are kept as they are. For new or updated
     suggestions use **AI > Refresh AI suggestions** (Ready sessions,
     with AI enabled).
   - **Line Profiling → Run Line-Profile Pass**: opens the picker dialog (see
     below).
3. **Captured actions + findings**: child tables you can drill into
   without opening the report.

### What the report contains

There is one report, rendered from `templates/report.html`. It is not
redacted: SQL literals, URLs and stack traces are all in the file.

| Aspect | Behavior |
|---|---|
| SQL literals | Preserved verbatim, except values of columns in the default sensitive list and in *Sensitive SQL Columns*, the row names of OAuth tokens and authorization codes (Frappe names those rows by the secret) and webhook header values in a Webhook's change history, which are redacted at capture |
| Headers + form data | Values under sensitive keys (`Authorization`, `Cookie`, CSRF, anything matching `password\|secret\|token\|api[-_]?key\|...`) become `<REDACTED:keyname>` at capture (SQL literals of sensitive columns become `'<REDACTED>'`) |
| User notes | bleach-sanitized HTML (strips `<script>`, `onclick`, `javascript:` URLs) |
| Permission gate | `File.has_permission` hook: System Manager or the recording user (direct `/private/files` downloads bypass it, see above) |
| Queries per action | Each query is listed with its callsite, and the function that issued it is shown underneath. Long names wrap, so they stay readable in full |
| Self-contained | Yes: no CDN fonts, no external scripts, no `@import` (`test_report_a11y.py` and `tests_integration/test_safe_report_self_contained_on_real_bench.py`) |
| PDF | Generated on request through the `download_pdf` API (there is no PDF button); once generated it is shown in the read-only **Report (PDF)** field |

### Line profiling

The default capture (the normal profile) tells you _which functions_ are hot. Line
profiling tells you _which lines inside those functions_ are hot. Use it when
the normal profile surfaces a hot path and you can't tell from reading the function
which line is doing the work.

Workflow:

1. Open a Ready session, click **Line Profiling → Run Line-Profile Pass**.
2. The picker dialog shows curated candidates from the profile's call tree.
   Functions consuming ≥ 50 ms are pre-ticked as `recommended`.
3. **Auto-expand hot chain** (ticked by default) walks each pick down
   the call tree to instrument the full chain, not just the entry
   frame.
4. Click **Run Line-Profile Pass**: the widget switches back to recording mode.
5. Re-execute the same flow you profiled in the normal profile.
6. Click Stop. Line profiling analyze runs; the report adds a **Line-Level
   Drilldown** section with per-line hit-count and time.

Line profiling has a per-request overhead budget (default 10s; tunable via
`optimus_phase2_overhead_budget_seconds` in site_config). On Python 3.12 or
newer, if the budget expires mid-request, line profiling disengages so the
request finishes at natural speed, and the report says that the run has
partial data. This stops a hot-loop pick from freezing the UI. On Python 3.10
and 3.11 tracing cannot be stopped inside a request: it runs to the end of the
request and the data is complete.

Line profiling does not ask the AI for fixes for its new Hot Line findings; run
**AI > Refresh AI suggestions** on the Ready session to fill them in. If
the report re-render after a line profiling run fails, the run stays Ready with
a warning; use **Regenerate Reports**.

### AI fix suggestions (optional)

Optimus can call an LLM (Anthropic, OpenAI, Kimi, DeepSeek, or any OpenAI-
compatible endpoint including local ones like Ollama or LM Studio) to
suggest concrete fixes for each finding. Off by default no traffic
leaves your bench until you enable it.

Feature controls, all under **Optimus Settings → AI Fix
Suggestions → Use the LLM for**:

- **Fix suggestions on findings**: enables eligible finding fixes through
  **Refresh AI suggestions** and the automatic pass during analysis.
- **Index recommendations**: retired. The report builds index advice from the
  DocType metadata, the real column types and the table's existing indexes,
  without calling the AI: tick Search Index for one column of a field you
  control on MariaDB, otherwise one generated `ensure_indexes()` for your app,
  registered on `after_install`, `after_sync` and `after_migrate` (see
  [`docs/AI-FIXING.md`](./docs/AI-FIXING.md) section 2.3).
- **Humanized "Steps to Reproduce"**: rewrites the auto-captured
  action list into a friendly flow ("Open Sales Invoice list, click
  New, …").

Instead of an API key, a developer can run AI fix suggestions through a local
subscription CLI: **Codex CLI** (your ChatGPT plan) or **Claude CLI** (your
Claude subscription). Set **Connection** to *Subscription (local CLI)*, choose
the CLI, then click **Connect** to check the CLI and its sign-in. Optimus uses
your own terminal login and keeps no token of its own. This mode is off by
default. It requires `developer_mode` and the `optimus_allow_subscription_cli`
site flag, it is meant for personal use on your own developer machine, and it
must not be used on a shared or customer bench (use an API key there). See
[`docs/AI-FIXING.md`](./docs/AI-FIXING.md) sections 6.4a (Codex) and 6.4b (Claude) for the setup steps.

Turning an active AI section off disables generation for that section;
re-rendered reports omit its stored AI block. Deterministic index advice
is independent of the AI controls. See
[`docs/AI-FIXING.md`](./docs/AI-FIXING.md) for the per-pathway data
inventory and local-LLM recipes.

**Refresh AI suggestions** regenerates missing and outdated suggestions first and says
how many findings got deterministic advice or a note instead (gated), and how many
were skipped because their type is excluded.

---

## Sharing a report

The report contains sensitive data: literal SQL values, request headers and stack traces. Sensitive header and form keys are masked, as are values of sensitive SQL columns, but nothing else is. Redact it yourself before sharing it outside your organization, and share it only with people who are allowed to see that data. **Download Report** asks you to confirm this for the same reason.

---

## Finding types

Optimus emits 23 finding types: 19 from the 11 built-in analyzers (tables below), plus 4 listed under _Other types_. Every finding has a severity (High/Medium/Low) and an estimated impact in ms.

### Database / SQL (8 types)

| Type | Trigger | Actionable detail |
|---|---|---|
| **N+1 Query** | Same normalized query fired from the same Python callsite ≥10 times, ≥20 ms total | Filename:line, the query and *"refactor to `frappe.get_all` with a name-IN filter or a JOIN"* |
| **Slow Query** | Single query > 200 ms | Normalized query + callsite + *"run EXPLAIN ANALYZE for actual cost"* |
| **Full Table Scan** | `EXPLAIN.type = ALL` | Row count scanned + suggested index |
| **Filesort** | `EXPLAIN.Extra` contains "Using filesort" | Query + ORDER BY column |
| **Temporary Table** | `EXPLAIN.Extra` contains "Using temporary" | Query + recommendation |
| **Low Filter Ratio** | `EXPLAIN.filtered < 10%` AND `rows > 100` | Query + *"WHERE clause selectivity is low"* |
| **Missing Index** | `DBOptimizer` suggests an index AND the column exists AND is not already indexed AND is btree-compatible (v0.5.1 verifies against `information_schema` before emitting) | Table, column, verified DDL (with prefix length for TEXT/BLOB), example queries |
| **Lock Contention** | A query failed with a deadlock or lock-wait timeout at a callsite in your own code (Frappe-handled errors and `NOWAIT` probes are skipped) | Callsite, the failed queries, time waited, *"keep transactions short, lock rows in a consistent order"* |

### Python call tree (4 types)

| Type | Trigger | Actionable detail |
|---|---|---|
| **Slow Hot Path** | A Python subtree consumes > 25% of action wall time AND > 200 ms | Function name + full call tree + SQL leaves grafted under the right frame |
| **Hook Bottleneck** | Same thresholds as Slow Hot Path, for a function that ran as part of a doc event: the DocType's own methods and the app hooks Frappe runs when a document is saved, submitted, cancelled, discarded, renamed or deleted | Names the slow function, which may be the handler or a function it calls, so the user knows what to optimize |
| **Repeated Hot Frame** | The same `file::function` appears in ≥3 actions and consumes ≥500 ms across the session | User-actionable: optimizing this function helps every flow that touches it. v0.5.1 filter skips plumbing (werkzeug, frappe.handler, frappe.utils) but keeps `Document.run_method`, `has_permission`, `make_autoname`, etc. |
| **Redundant Call** | The same `frappe.get_doc(doctype, name)` / `frappe.cache.get_value(key)` / `has_permission(...)` fired N times from the same callsite (thresholds 5/10/10, configurable) | Callsite + arg hash + *"cache or hoist this call"* |

### Infrastructure (4 types)

| Type | Trigger | Actionable detail |
|---|---|---|
| **Resource Contention** | System CPU sustained > 85% across ≥2 actions (→ High if any sample ≥ 95% or > 50% of actions affected) | *"Is your code CPU-bound, or is something else on the box competing?"* |
| **Memory Pressure** | Worker RSS grew > 200 MB OR swap active > 100 MB | RSS start/end/delta, swap state, *"check cache growth, long-lived references"* |
| **DB Pool Saturation** | `threads_connected / max_connections > 0.9` across ≥2 actions (v0.5.1 uses the correct ratio after an earlier version used the wrong one) | *"raise `max_connections` or reduce gunicorn workers to match"* |
| **Background Queue Backlog** | Any RQ queue (`default`/`short`/`long`) peaked > 50 during the session | *"your worker count is too low for the load; check if your flow enqueues work"* |

### Frontend (3 types)

| Type | Trigger | Actionable detail |
|---|---|---|
| **Slow Frontend Render** | Largest Contentful Paint (LCP) > 2500 ms on any page (Medium), > 4000 ms (High) | Page URL, LCP/FCP/CLS/TTFB, *"check TTFB vs render time split"* |
| **Network Overhead** | `xhr_duration - backend_duration > 500 ms` AND `> backend × 1.5` | XHR duration vs backend duration, response size, *"large response, CDN, or TLS handshake issue"* |
| **Heavy Response** | Single XHR response > 500 KB | URL, size, *"paginate or limit field lists"* |

### Other types (4 types)

| Type | Trigger | Actionable detail |
|---|---|---|
| **Framework N+1** | The N+1 pattern, but at a callsite in Frappe or another framework app. Always Low severity | Cumulative query count and time at that callsite, for information |
| **Slow Background Job** | A slow `RQ Job` action whose call tree has no hot-path finding | The deepest frame in your own code with its time |
| **Hot Line** | Line profiling: one line takes at least the Hot Line percent of its function's time and the minimum ms (see the Hot Line settings) | The line, its time and share |
| **Function Not Invoked** | Line profiling: a picked function was never called during the run | The function's dotted path |

---

## How it works

Five sentences:

1. **Don't fork the recorder.** We reuse `frappe.recorder.Recorder`, `record(force=True)` and `dump()` for SQL capture. Our app adds session tracking, per-user activation, background-job inheritance, resource/frontend capture and the analyze pipeline on top.
2. **Per-user activation via hook ordering.** Frappe's `before_request` runs `frappe.recorder.record()` first (no-op without a global flag); our `before_request` runs second and calls `record(force=True)` only if the current user has an active session in our Redis pointer. A request with an API key, Basic authentication or an OAuth token gets its user only after `before_request`, so the same hook is also listed in `auth_hooks` and runs again once Frappe has set the user; it then starts line profiling too. The queries of the authentication itself are not recorded, unless Frappe's own Recorder is on or the request also carries the recording user's login cookie; keys and tokens that Frappe looks up in them are masked. A user set by another app's later auth hook is missed, and a token request that Frappe then refuses for its IP address is still recorded.
3. **Background-job session inheritance via a `frappe.enqueue` patch.** We wrap the canonical `enqueue` to inject `_profiler_session_id` into job kwargs whenever the calling user has an active session; the worker's `before_job` hook pops the marker (so the user's method never sees it) and activates recording for the job.
4. **Frontend capture wraps WHATWG primitives, not Frappe APIs.** `optimus_frontend.js` hooks `window.fetch` and `XMLHttpRequest.prototype.open/send` directly the same approach every production APM library uses. Survives future Frappe upgrades because `fetch` and `XHR` are stable web platform standards, while jQuery `ajaxComplete` hooks would break when Frappe drops jQuery.
5. **Eleven analyzers, all pure functions.** Per-action breakdown, top-N slow queries, N+1 (by callsite), EXPLAIN flags, index suggestions (verified against schema), per-table breakdown, Python call tree (v0.3.0), redundant calls (v0.3.0), lock contention, infra pressure (v0.5.0), frontend timings (v0.5.0). Each is independently testable from JSON fixtures with no Frappe DB access.

For the full architecture (data-flow diagrams, hook order, edge cases, extension points), read the inline docstrings in [`optimus/analyze.py`](./optimus/analyze.py) and [`optimus/renderer/`](./optimus/renderer/).

---

## Dependencies

Deliberately minimal. **Only one non-Frappe dependency is declared** in `pyproject.toml`; everything else rides on Frappe, the standard library, or MariaDB's own EXPLAIN output. This keeps installs lightweight and avoids fighting anyone else's package pins.

### Declared (installed by `bench get-app`)

| Package | Version | What it powers |
|---|---|---|
| **[`pyinstrument`](https://pypi.org/project/pyinstrument/)** | `>=4.6,<6` | Statistical Python call-tree sampler. Produces the per-recording call tree that drives the **Hot Frames** leaderboard, **Slow Hot Path** findings, **Hook Bottleneck** detection, the **Time Breakdown** donut and the self-referential hot-path phrasing. Without this, the profiler would only see SQL no Python context. |

### Inherited from Frappe (no extra install)

| Package | Role in the profiler |
|---|---|
| **`frappe.recorder`** | Frappe's built-in SQL recorder. Captures every query + Python stack during a request. We reuse it unchanged for SQL capture; session tracking and analyze pipeline live on top. |
| **[`sqlparse`](https://pypi.org/project/sqlparse/)** | SQL tokenizer / pretty-printer. Formats queries in the report and normalizes whitespace for the **Top Queries** leaderboard. |
| **[`sql_metadata`](https://pypi.org/project/sql-metadata/)** | SQL parser used by `index_suggestions.py` to extract WHERE/JOIN columns for the **Missing Index** finding's suggested DDL, and by the table breakdown and index-recipe code. Parser limitations are caught and downgraded to Analyzer Notes warnings never a hard failure. |
| **[`psutil`](https://pypi.org/project/psutil/)** | CPU %, worker RSS, load average, swap. Powers the **Server Resource** panel + **Memory Pressure** / **Resource Contention** findings. |
| **[`rq`](https://pypi.org/project/rq/)** | Redis Queue reads queue depth (default/short/long) for the **Background Queue Backlog** finding. |
| **`redis`** (via `frappe.cache`) | Storage of recordings, sidecar argument logs, pyinstrument session pickles. |
| **[`Jinja2`](https://pypi.org/project/Jinja2/)** | Report template (`templates/report.html`) the single source of truth for the report. |

### Standard-library workhorses (no install, always present)

| Module | Role |
|---|---|
| `sys._getframe` | Cheap caller-stack capture in the sidecar wraps on `frappe.get_doc` / `cache.get_value` / `has_permission`. The instrumentation backbone for **Redundant Call** findings. |
| `hashlib` | SHA-256 of `identifier_raw` → `identifier_safe`, the hash bucket key for redundant-call detection (see `capture.py`). |
| `pickle` | pyinstrument session tree serialization in Redis. |
| `dataclasses`, `collections.Counter` / `defaultdict`, `re`, `json`, `urllib` | Analyzer plumbing. |

### Test-time only (not shipped with the app)

| Package | Role |
|---|---|
| **`pytest`** | Test runner. 472+ tests in the suite. |
| **[`hypothesis`](https://pypi.org/project/hypothesis/)** | Property-based testing for the call-tree pruner fuzzes its invariants (hot-path preservation, soft-cap floor, SQL-leaf preservation). |

### Written in-house (no library)

These do real analytical work without pulling a dependency:

- **EXPLAIN-based findings**: Full Table Scan / Filesort / Temporary Table / Low Filter Ratio are derived from MariaDB's own EXPLAIN output dict (no SQL-planning library).
- **N+1 detection**: groups the recorder's captured stacks by `(filename, lineno)` and collapses multi-variant loops (v0.5.2 callsite dedup).
- **Framework classifier**: pure path-boundary matching against the `FRAMEWORK_APPS` frozenset (frappe, erpnext, hrms, lms, helpdesk, insights, crm, builder, wiki, drive, payments) + third-party lib heuristics.
- **Post-fix timing projections**: per-finding-type speedup factors (20× for full-scan, 3× for filesort, 2× for temp-table, `filtered_pct/100` for low filter, 2× avg for N+1 batching). See `analyzers/base.project_post_fix_ms`.
- **Per-app bucketing, executive summary, analyzer notes, collapsible sections**: pure Python in the renderer + Jinja macros.

---

## Comparison with alternatives

| Dimension | frappe.recorder | New Relic / Datadog | Scout APM / Rails Bullet | **optimus** |
|---|---|---|---|---|
| SQL capture per request | ✓ | ✓ | ✓ | ✓ (via frappe.recorder) |
| N+1 detection strictness | No callsite attribution | Loose | **Strict** | **Strict (callsite-grouped)** |
| Python call tree | ✗ | ✓ (sampler) | ✓ | ✓ (pyinstrument) |
| Flow-aware session (HTTP + bg jobs) | ✗ | Manual trace context | ✗ | **✓ (automatic)** |
| Infra metrics per action | ✗ | ✓ (always-on) | Basic | ✓ (per-action snapshots) |
| Browser XHR + Web Vitals | ✗ | ✓ | ✗ | ✓ (v0.5.0) |
| ERPNext-native findings | ✗ | Generic | Generic | **✓ (native)** |
| On-prem / no data egress | ✓ | ✗ | ✗ | ✓ |
| Always-on monitoring | ✗ | ✓ | ✓ | ✗ (opt-in) |
| Alerting / pager integration | ✗ | ✓ | ✓ | ✗ |
| Historical trending | ✗ | ✓✓✓ | ✓✓ | ✗ |
| Cost | Free | $50–400/host/mo | $100+/mo | Free |

**Positioning:** commercial APMs are always-on monitoring for *"something regressed, find it."* optimus is on-demand debugging for *"this specific customer flow is slow, what should my dev shop fix."* They're complementary, not competitive. Most ERPNext shops run only optimus because Datadog is expensive and leaks customer data off-site.

For the specific job of *"debug a slow ERPNext workflow and get a report you can review with your team,"* optimus produces a better report than any commercial APM because of callsite-grouped N+1, framework-native findings and flow-aware session. None of those exist anywhere else at any price.

---

## Production safety

This app is **designed** to run on production because the whole point is to measure with real data volumes. That said, recording is not free.

### Overhead budget

| Capture path | Overhead |
|---|---|
| SQL only (v0.2.0 baseline) | ~10–30% per query (mostly frappe.recorder's stack capture + EXPLAIN) |
| SQL + Python call tree (v0.3.0+) | ~1.5–2× wall clock during active recording |
| Infra snapshot (v0.5.0) | ~0.8 ms per action boundary |
| Frontend capture (v0.5.0) | ~5 µs per XHR (one fetch wrap + one XHR prototype wrap) |

**When not recording**, cost is a single Redis `GET` per request to check the active-session flag sub-millisecond on local Redis. Users who are not recording pay essentially nothing.

**Reports should be read as relative, not absolute.** *"This step took 5× longer than that step"* is accurate. *"This step took exactly 4.2 seconds"* is inflated by the recording overhead.

### Per-user isolation

Only the user who clicked Start gets recorded. Other users on the same site at the same time are **not** captured. Cross-session data leaks are prevented at multiple layers:
- Widget role check
- Server-side `_require_profiler_user()` on every whitelisted endpoint
- `api.submit_frontend_metrics` has a session-ownership check that prevents users from writing to a session they don't own

### Background job inheritance

Background jobs spawned by the recording user's actions are automatically captured under the same session. ERPNext's submission path enqueues several jobs (GL postings, stock updates) without this, the report would miss huge chunks of work.

### Hard caps

| Cap | Default | Configurable via |
|---|---|---|
| Max recordings per session | 200 | `optimus_max_recordings_per_session` |
| Idle timeout | 10 minutes | The session stops after 10 minutes without activity (matches recorder TTL, not configurable). Every recorded request renews it, including requests that use the recording user's API key; to leave polling calls out, add them to **Skip Request Paths** |
| Captured data retention | 6 hours | Per-request call trees, infrastructure readings and browser timings expire from Redis 6 hours after capture (`optimus/timing.py`), or when analysis completes and cleans them up. SQL recordings have no expiry and stay until the session is analyzed or cleaned up |
| Analyze total wall clock | 20 minutes | (5-min headroom under RQ long-queue 25-min timeout) |
| Per-analyzer soft cap | 60 seconds | (soft warning, doesn't halt) |
| Inline-analyze recording count (scheduler-disabled path) | 50 | `optimus_inline_analyze_limit` |
| Frontend XHR entries per session | 1000 | (tail-preferring, hardcoded) |
| Frontend Web Vitals entries per session | 200 | (tail-preferring, hardcoded) |
| Call tree size per action before file overflow | 200 KB | A larger tree is cut to fit and stays in the report (long SQL text first, then the SQL entries, then the coldest Python frames). The full tree goes to a private File attachment; the JSON export holds the shortened one |
| Call tree hard-truncate ceiling | 16 MB | (last-resort sanity guard) |

If a session hits the recordings cap, the analyze report shows a warning under `analyzer_warnings`. Subsequent recordings are silently dropped until the customer restarts.

### Memory cleanup

When a session moves to `Ready`, the source recordings in Redis (`RECORDER_REQUEST_HASH`, `RECORDER_REQUEST_SPARSE_HASH`), the per-session keys (`profiler:session:*`, `profiler:infra:*`, `profiler:frontend:*`) and the pyinstrument tree blobs are deleted. Redis returns to baseline. The `Optimus Session` DocType row and the attached HTML report files are the durable record.

### The report file

- **`raw_report_file`**: The one report. Full data: raw SQL with literals, request headers, form data, complete stack traces. A `File.has_permission` hook (`optimus.permissions.file_has_permission`) runs in Frappe's permission checks (the File form, REST, `frappe.has_permission`) and lets only a System Manager or the recording user through. Direct `/private/files` downloads bypass this hook and allow a parent Session read-sharee access to raw HTML, PDF and recordings. The hidden `recordings_file` field remains at permlevel 0, so its URL can be returned when the parent is read through REST. A Session read share does not restrict the recipient to sanitized output; there is no redacted export, so do not share the Session when raw access is inappropriate.

---

## Scheduler-disabled sites

On sites where `bench disable-scheduler` is in effect common on dev, demo and Frappe Cloud trial instances the analyze RQ queue has no worker consuming it. v0.5.0+ detects this via `frappe.utils.scheduler.is_scheduler_disabled()` and falls back to `frappe.enqueue(now=True)`, which runs analyze **synchronously inside the stop request**.

Consequences:

- **The stop API blocks for the analyze duration** (typically 2–20 seconds). The widget transitions from "Stopping…" directly to "Report ready" or "Analyze failed" skipping the intermediate "Analyzing…" state because the session is already finalized by the time the stop response arrives.
- **A safety cap (`optimus_inline_analyze_limit`, default 50) refuses inline analyze on huge sessions** to avoid gunicorn's 120-second request timeout. When a session exceeds the cap, it's marked `Failed` with an actionable error pointing the user to `bench enable-scheduler` and the **Retry Analyze** button.
- **`retry_analyze` and the janitor's auto-stop path also use the scheduler-aware enqueue**: you can't accidentally get stuck with a Failed session that won't retry.

---

## Configuration: Optimus Settings (DocType)

Almost every knob a regular admin needs lives in the **Optimus Settings**
Single doc (go to **Desk → search "Optimus Settings"**, or
`/app/optimus-settings`). Three tabs: **General**, **Analysis**, **AI Fix
Suggestions**. On Frappe 16, each field's description sits behind a small info
icon next to its label; click the icon to read it. On Frappe 15 the
descriptions are shown under the fields. The two ops-only knobs not in the UI (memory caps, lock
behaviour, etc.) live in `site_config.json`: see the next section.

Resolution order for any field with both a DocType row and a
site_config fallback (n+1, redundant-call, sampler-interval): **DocType
row → site_config.json → hardcoded default**. The DocType wins if
populated.

### General tab

#### General section

| Field | Default | Purpose |
|---|---|---|
| **Profiler Enabled** | ✓ on | Master kill-switch. When off, no requests or background jobs are profiled or line profiled even when users have active sessions or runs, and new sessions and line profiling runs are refused. You can stop a line profiling run on the session form, and a session from a Desk tab that was already open. Otherwise a session ends by itself after 10 minutes without recorded requests, when the scheduler is enabled. Use it to pause site-wide instrumentation without touching individual widgets. |
| **Session Retention (days)** | `30` | Optimus Session rows older than this only in `Ready` or `Failed` state are deleted by the daily housekeeping job, along with their attached HTML reports and `File` rows. `0` = keep forever. **Strict keeps sessions for only 1 day.** _Reference: Strict 1 · Recommended 30 · Relaxed 7._ |

#### Apps section

Two child tables that control which Frappe apps Optimus treats as
"user code" (actionable) vs framework noise.

| Field | Purpose |
|---|---|
| **Tracked Apps** | Allowlist. When populated, **only** these apps' findings are actionable; everything else routes to the report's _Framework-level observations_ block. Leave it empty to keep the built-in defaults (`frappe`, `erpnext`, `hrms`, `lms`, `helpdesk`, `insights`, `crm`, `builder`, `wiki`, `drive`, `payments` + pip libs are framework code). **Do NOT add `frappe` or `erpnext` here**: that flips them to "user code" and floods actionable findings with framework noise. |
| **Ignored Apps** | Exclusion list. Findings whose blame-app is in this list are **dropped entirely** (both Findings and Observations sections). Use it for apps you can't or won't patch typically `frappe`, `optimus`, sometimes `erpnext`. The "Issues found" stat card surfaces a "N findings hidden" note so the total stays honest. |

#### Skip Rules section

Patterns and users to exclude from instrumentation entirely (no
recording captured in the first place cheaper than dropping at
analyze time).

| Field | Format | Purpose |
|---|---|---|
| **Skip Request Paths** | One URL prefix per line. `#` starts a comment. | Requests starting with any of these prefixes are not profiled even with an active session. Useful for healthcheck endpoints, polling APIs. The profiler's own admin endpoints are always skipped these extend the built-in list. |
| **Skip Users** | One user email per line. `#` comments. | Requests / jobs running as one of these users are not profiled. Useful for system bot users (scheduler, health-checks). |

#### Redaction section

Optimus redacts sensitive values **at capture time**: passwords, API
keys, tokens, CSRF, cookies, authorization headers never reach Redis or
the persisted report. Defaults cover 12 canonical patterns. The fields
below extend the defaults they are **never removed**. Substring match,
case-insensitive.

| Field | Format | Purpose |
|---|---|---|
| **Sensitive SQL Columns** | One name per line, `#` comments | Extra column names whose literal values in `WHERE` / `LIKE` / `IN` clauses are redacted to `<REDACTED>`. Example: `recovery_code`, `bank_account`, `otp_seed`. |
| **Sensitive Form / Header Keys** | One name per line, `#` comments | Extra key names whose values in `form_dict` / headers are replaced with `<REDACTED:keyname>`. Example: `x-customer-id`, `recovery_code`. |

#### Capture Capacity section

| Field | Default | Purpose |
|---|---|---|
| **Max Queries per Recording** | `2000` | Per-recording cap on queries enriched (`sqlparse` + `EXPLAIN` + normalization) by analyze. Queries beyond the cap are only grouped by shape (they still count in totals, N+1 and Top Queries) and the report shows a warning. `0` = no limit. Each query costs one `EXPLAIN` round-trip raising the cap scales analyze time roughly linearly. Raise to `5000` / `10000` for legitimately heavy flows (e.g. Manufacturing Plan Submit creating 100+ child orders). _Reference: Strict 0 · Recommended 2000 · Relaxed 1000._ |
| **Sampler Interval (ms)** | `1.0` | pyinstrument statistical-sampler interval. Lower = finer call-tree resolution but higher overhead. `1ms` is recommended; raise to `5–10ms` for prod-like profiling. Floor: `0.1`. _Reference: Strict 0.5 · Recommended 1.0 · Relaxed 5.0._ |
| **Hide framework / internal database tables** | ✓ on | When on, the "Time spent per database table" section drops Frappe schema/meta tables (`tabDocType`, `tabSingles`, `tabPatch Log`, etc.), framework-internal tables and `information_schema.*`. Touched by every request via framework machinery not user-actionable. Other sections (top-queries leaderboard, per-action drill-down, recordings) are unaffected. Uncheck to see them all. |
| **Wait for Background Jobs (seconds)** | `300` | How long the analyze job watches the bg jobs the profiled flow enqueued, waiting for each to reach a terminal state (Completed / Failed / Timeout). Hard-capped at `300`. `0` = don't wait. On a single-worker bench the analyze job yields the worker between checks so those jobs can run; if the scheduler is disabled, the wait is skipped. Jobs still running at the ceiling appear as `Running` in the report click _Retry Analyze_ once they finish to capture their data. _Reference: Strict 300 · Recommended 300 · Relaxed 60._ |

#### Display Filters section

These shape how reports **render**: they don't change what's captured
or analyzed.

| Field | Default | Purpose |
|---|---|---|
| **Min Action Duration to Show (ms)** | `0` | Drop actions shorter than this from the per-action breakdown. `0` = show everything. Useful for declutter when a flow generates many sub-millisecond background polls. _Reference: Strict 1 · Recommended 0 · Relaxed 50._ |
| **Render durations in seconds above (ms)** | `1000` | Durations above this render as seconds (e.g. `5234ms` → `5.23s`); below it, ms is preserved. `0` turns it off (always milliseconds). _Reference: Strict 500 · Recommended 1000 · Relaxed 99999999._ |

---

### Analysis tab

#### Sensitivity Profile section

| Field | Default | Purpose |
|---|---|---|
| **Sensitivity Profile** | `Recommended` | One-knob preset that sets 19 fields: session retention, capture (max queries, sampler interval, background-job wait), display filters, the analyzer detection thresholds, line profiling defaults and the AI auto-suggest cap. **Strict deletes Ready/Failed sessions after 1 day** (Recommended 30, Relaxed 7). **Strict** catches more (lower thresholds, more findings, more noise). **Relaxed** catches less. **Recommended** is the shipped default and automatically tracks future tuning across upgrades. **Custom** lets you hand-tune the individual fields they stay locked under the named presets. The reference values listed in each row below are what the three presets set. |

#### Analyzer Thresholds section

Repetition thresholds for the redundancy + N+1 analyzers. Lower = more
findings (and more noise); higher = fewer findings.

| Field | Default | Purpose |
|---|---|---|
| **Redundant `get_doc` Threshold** | `5` | Min `get_doc(doctype, name)` calls from the same callsite before a Redundant Call finding is emitted. _Strict 3 · Recommended 5 · Relaxed 10._ |
| **Redundant Cache Lookup Threshold** | `50` | Min cache lookups for the same key from the same callsite. Cache lookups aren't individually timed; `50` matches the high-severity threshold and cuts 0ms noise. _Strict 20 · Recommended 50 · Relaxed 100._ |
| **Redundant Permission Check Threshold** | `10` | Min `has_permission(doctype, name, ptype)` calls from the same callsite. _Strict 5 · Recommended 10 · Relaxed 25._ |
| **N+1 Minimum Occurrences** | `10` | Min identical queries from the same callsite before an N+1 finding is emitted. _Strict 5 · Recommended 10 · Relaxed 25._ |

#### Severity Thresholds section

Tune what counts as a high-severity finding. Sites with intentionally
slow analytical flows want higher numbers (suppress false positives);
sites with strict latency budgets want lower numbers.

| Field | Default | Purpose |
|---|---|---|
| **Slow Query Threshold (ms)** | `200` | A single query slower than this is flagged as a Slow Query finding. _Strict 100 · Recommended 200 · Relaxed 500._ |
| **Slow Hot Path Threshold (% of action wall time)** | `25` | A Python subtree consuming ≥ this % AND ≥ the min-ms below qualifies. _Strict 15 · Recommended 25 · Relaxed 40._ |
| **Slow Hot Path Minimum (ms)** | `200` | Absolute minimum for Slow Hot Path. _Strict 100 · Recommended 200 · Relaxed 500._ |
| **Hot Line High Severity (% of function time)** | `50` | Line profiling: a single line consuming ≥ this % of the function's total AND ≥ the min-ms below is High. _Strict 35 · Recommended 50 · Relaxed 70._ |
| **Hot Line High Severity Min (ms)** | `100` | Line profiling Hot Line absolute minimum for High. _Strict 50 · Recommended 100 · Relaxed 250._ |

#### Line Profiling Defaults section

Defaults for the line-profile picker dialog. The dialog still lets the
user override these per run.

| Field | Default | Purpose |
|---|---|---|
| **Line Profiling: Max Runs per Session** | `10` | Cap on how many line profiling runs one Optimus Session can hold. Once the session has this many runs that are recording, analyzing or finished, new runs are refused (and auto-arm stops). Failed runs do not count. `0` = no limit. _Strict 0 · Recommended 10 · Relaxed 5._ |
| **Default Auto-Expand Hot Chain** | ✓ on | When on, the picker dialog's `Auto-expand hot chain` checkbox starts ticked. Auto-expansion walks each pick down the profile's call tree to instrument the full hot chain in one shot. |
| **Auto-Expand: Max Depth** | `10` | How many levels deep auto-expand will follow (`0` = walk to the leaf). _Strict 0 · Recommended 10 · Relaxed 5._ |
| **Auto-Expand: Minimum Child Time (ms)** | `50` | Auto-expand stops descending when the next-hottest child consumes less than this. Lower = follow deeper into smaller hot spots. _Strict 10 · Recommended 50 · Relaxed 100._ |

---

### AI Fix Suggestions tab

Off by default no traffic leaves your bench until you turn it on.

#### AI Fix Suggestions section (provider wiring)

| Field | Default | Purpose |
|---|---|---|
| **Enable AI Fix Suggestions** | ✗ off | Master switch for the entire AI feature. When off, every AI button on the Session form is hidden and the API refuses. |
| **Connection** | `API Key` | `API Key` or `Subscription (local CLI)`. The subscription mode needs `developer_mode` and the `optimus_allow_subscription_cli` site flag, and uses your own Codex or Claude terminal login instead of an API key. |
| **Subscription CLI** | `Codex CLI` | Shown when Connection is a subscription. `Codex CLI` or `Claude CLI`; the **Connect** button checks the selected CLI and its sign-in. |
| **Provider** | `Anthropic` | Wire format. `Anthropic`, `OpenAI`, `Kimi`, `DeepSeek` and `OpenAI-compatible` (which requires Base URL + Model covers Ollama, LM Studio, vLLM, OpenRouter, Together, Groq). |
| **Base URL** | _empty_ | Leave blank to use the hosted default. Required for `OpenAI-compatible`: e.g. `http://localhost:11434/v1` (Ollama), `http://localhost:1234/v1` (LM Studio). |
| **Model** | _empty_ | Leave blank for the provider default. Examples: `claude-sonnet-4-6` (Anthropic), `gpt-4.1-mini` (OpenAI), `kimi-k2-0905-preview` (Kimi), `deepseek-flash` (DeepSeek), or your local model name. |
| **API Key** | _empty_ | Per-site, stored encrypted (Frappe `Password` field). Most local OpenAI-compatible endpoints don't need one; hosted ones do. |

#### Use the LLM for (section toggles)

The findings and humanized-steps switches control their respective AI
sections. The index setting is read-only and has no effect.

| Field | Default | Purpose |
|---|---|---|
| **Fix suggestions on findings** | ✓ on | Eligible finding fixes through Refresh AI suggestions and the automatic pass. |
| **Index recommendations (DB-tables breakdown, retired)** | read-only | No effect: index advice is deterministic and never uses the AI. |
| **Humanized "Steps to Reproduce"** | ✓ on | Manual background Refresh AI suggestions may rewrite the action list. Failure preserves saved results; captured actions remain available. |

#### Automatic Suggestions section

| Field | Default | Purpose |
|---|---|---|
| **Suggest AI fixes in the report by default** | ✓ on | When AI is enabled, queue optional fixes after profiling is Ready. Requires an AI worker and uses provider tokens; saved profiling results survive AI failure. |
| **Max auto-suggested findings per session** | `5` | Cap on how many findings get an automatic suggestion highest-severity, highest-impact first. `0` = every eligible finding (can be slow + costly on big sessions). _Strict 0 · Recommended 5 · Relaxed 3._ |

#### Privacy & Operations section

**Send raw values to the AI provider** is off by default. SQL literals/comments
and Steps document names/session title are omitted unless explicitly enabled.
Code, finding titles and schema names can still contain private information.
Use type exclusions or disable AI when sharing that context is unacceptable.
Captured request data stays in Redis until analysis completes and cleans
it up; call trees and timings also expire 6 hours after capture.
Settings changes are recorded in Version history. Provider URLs are validated,
and changing the destination clears an unchanged stored key. See the
[security boundaries and deployment limits](SECURITY.md) and
[background refresh operations](docs/AI-REFRESH.md).

| Field | Default | Purpose |
|---|---|---|
| **Excluded finding types** | _empty_ | One finding type per line. Those types are skipped in both auto-suggest and on-demand the payload is never built (no data ever sent for them). Exact-match, case-sensitive. `#` comments. Canonical names: `Hot Line`, `N+1 Query`, `Redundant Call`, `Slow Query`. Index findings and Framework N+1 never call the AI. Refresh AI suggestions reports how many findings it skipped this way. |
| **Request timeout (seconds)** | `60` | HTTP timeout for outbound LLM calls. `60s` fits hosted providers (Anthropic / OpenAI reply in 2–10s typically). For local LLMs (Ollama / LM Studio / vLLM) first-token cold-start can exceed 60s start at `180` and tune once warm-call P99 is known. Clamped to `10–600`. |

---

## Configuration: site_config.json (operator knobs)

Knobs that don't have a UI yet usually because they're emergency
levers, performance trade-offs, or security hardening that an admin
should not be flipping casually. All live in
`sites/<your-site>/site_config.json`; all are optional; defaults are
inert.

A handful of them (the threshold ones `optimus_redundant_*_threshold`,
`optimus_n_plus_one_threshold`, `optimus_sampler_interval_ms`) also work
as pre-DocType fallbacks. The DocType row wins if both are set.

### Recording capacity

| Key | Default | Purpose |
|---|---|---|
| `optimus_ai_reask` | `True` | When an AI fix suggestion breaks a block rule the guardrail checks (code not copied from the shown source, new raw SQL or DDL, a removed permission check, ...), send the model ONE follow-up turn listing the broken rules; the rewrite is kept only if it has the four headings and breaks fewer block rules. Advise rules (conventions no pinned semgrep rule checks) never cost a follow-up turn. Skipped when the first answer was cut off, when half the timeout budget is used or when the follow-up would not fit the context window. Set `False` to avoid the extra round-trip on a slow local model. |
| `optimus_max_recordings_per_session` | `200` | Soft cap on HTTP requests + bg jobs per session. When hit, further recordings are silently dropped and the report shows a truncation banner. |
| `optimus_inline_analyze_limit` | `50` | Max recordings allowed for inline analyze on scheduler-disabled sites. Sessions larger than this are refused with an actionable error pointing at `bench enable-scheduler` + the Retry Analyze button. |

### Analyze pipeline knobs

| Key | Default | Purpose |
|---|---|---|
| `optimus_explain_cache_ttl_seconds` | `0` | How long successful `EXPLAIN` results are reused across analyze runs. `0` (the default) reuses nothing between runs. Set it only on a stable schema: a reused plan is stale after an index or schema change until it expires. |
| `optimus_analyze_gc_collect` | `True` | After analyze frees the pyinstrument session blob, call `gc.collect()` to return RAM to the OS. Safe-on default. Set `False` only if you've measured and the collect pause matters. |
| `optimus_analyze_nice` | `5` | `os.nice` increment for the async analyze worker lower CPU priority so it doesn't fight live requests. `0` disables. Linux only; ignored on macOS. |
| `optimus_singleflight_max_wait_seconds` | `600` | Only one session runs the heavy analyze phase at a time; when another session is analyzing, this one waits up to this many seconds (with polite re-enqueue) for it to finish, then proceeds anyway. `0` disables single-flight. |
| `optimus_enrich_throttle_every` | `0` | Sleep every N enriched queries during analyze (for EXPLAIN). `0` = no throttle (default). Raise to e.g. `200` on shared MariaDB instances where back-to-back EXPLAINs cause noisy-neighbor issues. |
| `optimus_enrich_throttle_sleep_ms` | `5` | Sleep length when the throttle above fires. |

### Line profiling

| Key | Default | Purpose |
|---|---|---|
| `optimus_phase2_overhead_budget_seconds` | `10` | Per-request line-profile overhead budget. On expiry, on Python 3.12 or newer, line tracing disengages and the report says that the run has partial data. Stops a hot-loop pick from freezing the UI. On 3.10 and 3.11 tracing cannot be stopped inside a request. `0` = unbounded (NOT recommended on production). |
| `optimus_phase2_auto_arm` | `False` | When set, after each Ready session the analyze pipeline auto-arms a line profiling pass on the recommended hot paths. Opt-in + admin-only by design (the next user-flow gets instrumented automatically). |

### Security / signing

| Key | Default | Purpose |
|---|---|---|
| `optimus_allow_unsigned_pickles` | `False` with an encryption key | Legacy live-Redis compatibility only. Explicit true weakens HMAC protection; sites without an encryption key retain the legacy default. Persisted JSON bundles never unpickle. |
| `optimus_ai_allow_key_over_http` | `False` | Explicitly allow credentials over non-loopback plain HTTP on a trusted network. Prefer HTTPS; this does not encrypt prompts or credentials. |

### Infra-pressure analyzer

| Key | Default | Purpose |
|---|---|---|
| `optimus_infra_cpu_high_pct` | `85` | CPU % at which Resource Contention is Medium. |
| `optimus_infra_cpu_critical_pct` | `95` | CPU % at which severity escalates to High. |
| `optimus_infra_rss_delta_high_mb` | `200` | Worker RSS growth threshold for Memory Pressure (Medium). |
| `optimus_infra_rss_delta_critical_mb` | `500` | RSS delta for High severity. |
| `optimus_infra_swap_warn_mb` | `100` | Swap-active threshold. Any active swap is a yellow flag. |
| `optimus_infra_db_pool_high_ratio` | `0.9` | `threads_connected / max_connections` ratio for DB Pool Saturation. |
| `optimus_infra_rq_backlog_warn` | `50` | RQ queue depth threshold for Background Queue Backlog. |

### N+1 / redundancy fallbacks (DocType wins if set)

These are pre-DocType compatibility the DocType field with the same
purpose is the recommended surface. Listed here for sites still tuned
through site_config.

| Key | Default | Maps to DocType field |
|---|---|---|
| `optimus_n_plus_one_threshold` | `10` | N+1 Minimum Occurrences |
| `optimus_n_plus_one_min_total_ms` | `20` | _(no DocType equivalent min cumulative ms for an N+1 group)_ |
| `optimus_redundant_doc_threshold` | `5` | Redundant `get_doc` Threshold |
| `optimus_redundant_cache_threshold` | `50` | Redundant Cache Lookup Threshold |
| `optimus_redundant_perm_threshold` | `10` | Redundant Permission Check Threshold |
| `optimus_redundant_high_multiplier` | `5` | _(no DocType equivalent multiplier above which severity escalates to High)_ |
| `optimus_sampler_interval_ms` | `1` | Sampler Interval (ms) |

### Retention (DocType wins)

| Key | Default | Maps to DocType field |
|---|---|---|
| `optimus_session_retention_days` | `30` | Session Retention (days) |

---

## Runtime flags

Set per session via the widget's start dialog or `api.start(...)`:

| Flag | Default | Purpose |
|---|---|---|
| `label` (str, required) | | Human-readable session label. |
| `capture_python_tree` (bool) | `True` | Capture pyinstrument call tree + sidecar wraps for redundant-call detection. Disable to get v0.2.0 SQL-only behavior with ~10–30% overhead instead of 1.5–2×. |
| `notes` (str) | `""` | Free-form "Steps to Reproduce / Notes" Text Editor content. Rendered at the top of the report. Bleach-sanitized before render safe to include rich formatting but `<script>` tags are stripped. |

Example Python call:

```python
from optimus import api

api.start(
    label="Sales Invoice with 50 items",
    capture_python_tree=True,
    notes="<p>Click New Sales Invoice, add 50 items, hit Save.</p>",
)
# run your flow in another browser tab
api.stop()
```

---

## Custom analyzers

Third-party Frappe apps can contribute analyzers without forking. In your app's `hooks.py`:

```python
optimus_analyzers = [
    "my_app.performance.analyzers.orders.analyze",
    "my_app.performance.analyzers.payments.analyze",
]
```

Custom analyzers run **after** the 10 builtins and share the same `AnalyzeContext`. Each must be a pure function with signature:

```python
def analyze(
    recordings: list[dict],
    context: optimus.analyzers.base.AnalyzeContext,
) -> optimus.analyzers.base.AnalyzerResult:
    ...
```

Contract:
- **No Frappe DB access** inside the function analyzers are pure transformations over the recording data. This makes them unit-testable from JSON fixtures with no running site.
- Exceptions are caught by `analyze.run` and logged; a failing custom analyzer never halts the pipeline, but any findings it would have emitted are lost for that session.
- Custom analyzers can read earlier analyzers' output from `context.actions`, `context.findings` and `context.aggregate`.
- A 60-second soft cap per analyzer logs a warning; the 20-minute total budget aborts remaining analyzers with a partial-completion warning.

See [`optimus/analyzers/base.py`](./optimus/analyzers/base.py) for the full type contract and the analyzers under [`optimus/analyzers/`](./optimus/analyzers/) for working examples (each is a self-contained module `n_plus_one.py`, `call_tree.py`, `redundant_calls.py` and `infra_pressure.py` are good starting points).

---

## Verification checklist

After `bench migrate`, verify in this order:

1. **DocTypes exist:**
   ```bash
   bench --site <site> mariadb -e "SHOW TABLES LIKE 'tabOptimus%';"
   ```
   Should list `tabOptimus Session`, `tabOptimus Action`, `tabOptimus Finding`, `tabOptimus Settings`, `tabOptimus Tracked App`, `tabOptimus Phase Two Run`.

2. **Enqueue monkey-patch is active:**
   ```bash
   bench --site <site> console
   >>> import frappe
   >>> frappe.enqueue._profiler_patched
   True
   ```

3. **Version matches the running code:**
   ```bash
   bench --site <site> console
   >>> import optimus
   >>> optimus.__version__
   '0.12.193'   # matches __version__ in optimus/__init__.py
   ```
   If this returns an older version, `bench restart` didn't land workers are stale.

4. **Floating widget appears in Desk:** log in as a System Manager, open any Desk page, look bottom-right for the red **Optimus** pill. Hover it the tooltip should show the current build ID. Open devtools → Console you should see `[optimus] floating_widget.js LOADED build=... at ...`.

5. **Correlation header is set:** start a session, open devtools → Network, click any link in Desk, inspect the response headers. You should see `X-Optimus-Recording-Id` AND `Access-Control-Expose-Headers: X-Optimus-Recording-Id` (without the second header, browsers hide the custom header from JavaScript this is the single most common frontend instrumentation failure mode).

6. **Full end-to-end smoke test:**
   ```python
   >>> from optimus import api
   >>> api.start(label="smoke", notes="quick verification")
   >>> # in another browser tab, open a Sales Invoice list
   >>> api.stop()
   >>> # wait 5–10 seconds for the analyze worker
   >>> doc = frappe.get_last_doc("Optimus Session")
   >>> doc.status
   'Ready'
   >>> len(doc.actions), len(doc.findings)
   ```

7. **Report is self-contained:** open `doc.raw_report_file` in a browser with network disabled. It must render fully no missing fonts, no broken layout. Tested via `test_report_a11y.py` and `tests_integration/test_safe_report_self_contained_on_real_bench.py`.

8. **Scheduler-disabled fallback:** `bench --site <site> disable-scheduler`, reload Desk, run a session, click Stop. The widget should transition straight from "Stopping…" to "Report ready" (no intermediate "Analyzing…"). Re-enable: `bench --site <site> enable-scheduler`.

9. **PDF export:** there is no PDF button. Call the `download_pdf` API (POST) for a Ready session. The first call generates the PDF and caches it in **Report (PDF)**; later calls reuse it.

---

## Troubleshooting

### The widget is still showing "Recording" after I clicked Stop

**Most likely cause:** browser is serving cached JS. The `app_include_js` cache-buster rotates on `__version__` bumps and if you've been testing across dev iterations without a full restart, the browser is still running the first version it loaded.

**Fix (in order):**

1. `bench restart`: reloads the Python workers so they see the updated `__version__`.
2. Hard-refresh Desk in the browser: `Cmd+Shift+R` (Mac) / `Ctrl+Shift+R` (Windows/Linux).
3. Verify in devtools → Console: you should see `[optimus] floating_widget.js LOADED build=<current build> at ...`. Hover the widget pill the tooltip should show the same build ID.
4. If the build ID matches and the bug still reproduces, open devtools → Console, click Stop and check the `[optimus] stop callback: {...}` log. Paste it with a bug report.

### Stop button is silently doing nothing

**Most likely cause:** `api.start` or `api.stop` is returning a server error and `frappe.call` is not invoking the success callback. The widget has explicit error handlers for this case (added in v0.5.1) they show a red toast in the top-right corner. Look there first. Also check Frappe's error log:

```bash
bench --site <site> mariadb -e "SELECT method, error FROM \`tabError Log\` WHERE method LIKE 'optimus%' ORDER BY creation DESC LIMIT 5;"
```

### "No active session" after clicking Stop

Stop now also ends a session that timed out after 10 minutes of inactivity: it stops your latest timed-out recording and analyzes it. You only see this message when there is no recording to stop, usually because the janitor or another tab already stopped it. v0.5.1 handles this cleanly: the widget resets to inactive with a gray toast *"Session already stopped."* If you see the widget stuck on "Analyzing…" after this, you're on pre-v0.5.1 JS (see cache troubleshooting above).

### Missing Index finding suggests a column that's already indexed

**Shouldn't happen** in v0.5.1 the analyzer verifies against `information_schema` before emitting. If you do see this, check the session's `analyzer_warnings`: suppressed suggestions are reported there with their reason. If a genuinely false-positive finding is still reaching the report, please file a bug with the full `technical_detail_json` attached.

### Repeated Hot Frame shows generic names like `wrapper` or `handle`

**Shouldn't happen** in v0.5.1 the aggregator now groups by `file::function` instead of the bare function name and skips pure plumbing (werkzeug, `frappe.handler`, `frappe.utils`). If you still see this, verify the widget build ID is `2026-04-15-stop-fix-v3` or later.

### Scheduler is disabled and stop is taking forever

On scheduler-disabled sites, analyze runs inline inside the stop request. A session with many recordings can take 10–30 seconds; the widget shows "Stopping…" the whole time. If it exceeds ~60 seconds, gunicorn's request timeout is at risk lower `optimus_inline_analyze_limit` in site_config or re-enable the scheduler.

### Call tree is huge and slows down the Optimus Session form load

v0.5.0 caps `v5_aggregate_json` at 200 timeline entries + 500 XHR matches + 100 orphans with tail-preferring truncation. If you're still seeing slow form loads, check `analyzer_warnings` for the truncation count and the per-action `call_tree_json` field trees larger than 200 KB are cut to fit the row, and the full tree goes to a private File attachment.

---

## Development

### Running the test suite

```bash
cd ~/frappe-bench/apps/optimus
python -m pytest optimus/tests/ -v
```

Over 11,000 unit tests run in a couple of minutes on a laptop. The suite is **decoupled from Frappe**: most tests use JSON fixtures and mocked `frappe.cache` / `frappe.db`, so you can run them without a site. Tests that do need Frappe import guards are gated via `pytest.importorskip` or stubbed at module level.

A second tier of 56 **integration tests** under `optimus/tests_integration/` exercises a real Frappe v15 and v16 bench provisioned by `.github/helper/install.sh` and runs via `bench --site <site> run-tests --app optimus`. These cover install-time invariants, scheduler/cron paths, the atomic Lua merge under multi-worker load and other behaviors that can't be proven from pure-pytest stubs. See `optimus/tests_integration/README.md` for the local-run recipe.

### Test organization

- `tests/test_<analyzer>_*.py`: per-analyzer unit tests with JSON fixtures
- `tests/fixtures/*.json`: recording blobs (sanitized) used across analyzer tests
- `tests/test_frontend_assets.py`: JS syntax + widget structure regression guards (uses `node --check`)
- `tests/test_*_v5_*.py`: v0.5.0 integration tests (infra + frontend end-to-end)
- `tests/test_analyze_run_*_wiring.py`: source-inspection regression guards for orchestration changes

### Adding an analyzer

1. Create `optimus/analyzers/my_analyzer.py` with a pure `analyze(recordings, context) -> AnalyzerResult` function.
2. Add it to `_BUILTIN_ANALYZERS` in `analyze.py` OR publish a site-config / `hooks.py` `optimus_analyzers` entry.
3. Write a test in `tests/test_my_analyzer.py` using existing fixtures under `tests/fixtures/`.
4. If the analyzer produces new finding types, add them to the enum in `doctype/optimus_finding/optimus_finding.json` and write a patch under `patches/v0_X_Y/` that reloads the doctype.

See `optimus/analyzers/infra_pressure.py` for a recent example including the `_conf()` pattern for site-configurable thresholds.

---

## Contributing

MIT-licensed Frappe app. Contributions welcome via PR.

**Before submitting:**

- Run `pytest optimus/tests/ -v`: all 1820+ unit tests must pass.
- Run `node --check` on any JS changes.
- Bump `__version__` in `optimus/__init__.py` for any user-visible change so the asset cache-buster rotates.
- Add a CHANGELOG entry under the current unreleased section.
- For new analyzers: see the interface contract in [`optimus/analyzers/base.py`](./optimus/analyzers/base.py).

**Bug reports:** please include:

- `__version__`
- Browser console output (widget is noisy on purpose, look for `[optimus]` lines)
- Relevant `Error Log` entries from the site
- If it's an analyzer false positive, attach the `technical_detail_json` from the finding

---

## License

MIT see [`license.txt`](./license.txt).
