# Troubleshooting

Find your symptom in the table. For AI suggestion problems, read [AI fix suggestions](AI-FIXING.md).

## Symptoms

| Symptom | Likely cause | Fix |
|---|---|---|
| The widget does not show on the Desk. | **Profiler Enabled** is off, your user is not System Manager or Administrator, or the Desk has old boot data. | Turn on **Profiler Enabled** in Optimus Settings. Give the role. Then [refresh the Desk boot data](#refresh-the-desk-boot-data). |
| The widget still shows after you turn off **Profiler Enabled**. | The Desk has old boot data. | [Refresh the Desk boot data](#refresh-the-desk-boot-data). |
| The widget still shows **Recording** after you clicked to stop, or it behaves like an old version. | Frappe or the browser can use an old script address. | [Load the new widget script](#load-the-new-widget-script). |
| Stop seems to do nothing, or you see "Failed to stop profiler try again" or "Network error please retry". | `api.stop` returned a server error to `frappe.call`, or the network failed. | Click the button again. If it fails again, [check the Error Log](#check-the-error-log). |
| You see "Profiler start failed. Check your role and try again." | `api.start` failed without a server message, for example on a server error or a network error. | Try again. [Check the Error Log](#check-the-error-log). |
| You see "You need the Optimus User or System Manager role to use the profiler." | Your user has no profiler role. | Give the role. The widget shows only for System Manager and Administrator. |
| You see "Nothing to stop: this session had already ended." or "Session already stopped". | Another tab stopped the session, or the janitor (a scheduled clean-up job) did. | No action is necessary. Open the **Optimus Session** list to find the session. |
| You see "Recording stopped after 10 minutes without activity." | The session was idle for 10 minutes. | Optimus analyzes the captured data. Start a new session if the flow is not complete. |
| The session stays on **Stopping**, or the widget shows **Check report**. | No worker takes jobs from the `long` queue, or the analysis takes very long. | Run `bench doctor` and start the workers. With the scheduler on, the janitor queues a lost analysis again. |
| Stop takes a long time and the widget shows **Stopping…**. | The scheduler is disabled, so the analysis runs inside the stop request. A large session can reach the web request timeout. | Run `bench --site <site> enable-scheduler`, or lower `optimus_inline_analyze_limit`. |
| The session is **Failed** and names the inline analyze cap. | The scheduler is disabled and the session has more recorded requests and jobs than the cap. | Enable the scheduler. Then click **Retry Analyze**. |
| The session is **Failed** and says the analyze job timed out or crashed. | The worker stopped, or the analysis did not report progress for 30 minutes. | Click **Retry Analyze**. Check the worker logs and the [Optimus log](#check-the-optimus-log). |
| The session is **Failed** and says "Recording snapshot could not be saved. Redis input was retained for up to 7 days; do not clear Recorder data." | Optimus could not write the data to a file, or the data is no longer in Redis. The form shows the same message for both. | [Find the snapshot code](#find-the-snapshot-code). |
| The session is **Failed** and says "Analysis failed (X). Details are in the Error Log under 'optimus ai analyze'." | The analysis raised an error. `X` is the error type. | Read the Error Log row `optimus ai analyze`. Correct the cause. Then click **Retry Analyze**. |
| The widget shows **No data**. The session is **Ready** and has no actions. | The session recorded no requests. Optimus records only your user. | Record again. Run the flow with the same user, after you click **Start**. |
| The completion popup does not open. | It opens one time, only in a visible tab, for the user who recorded. It does not open on the session form. | Open the session from the **Optimus Session** list. |
| The widget does not update after the analysis. | The realtime connection can be down. | Reload the page. Check that the socketio service runs. |
| The report shows **Report is partial**. | An action ran more queries than **Max Queries per Recording**. | Set **Sensitivity Profile** to **Custom**, raise the value and record again. Or record a shorter flow. |
| Requests are missing from a long session. | The session reached the limit of 200 recorded requests and jobs. | Record a shorter flow, or raise `optimus_max_recordings_per_session`. |
| The line-profile dialog shows **No curated functions available**. | The session has no call tree, or the filters removed all functions. | Read the hint and the counters in the dialog. Record a new session, or type a dotted path. |
| A line-profile run shows partial data. | The overhead budget for the request expired. | Read [Line profiling](line-profiling.md). Pick fewer functions, or raise the budget. |
| **Refresh AI suggestions** does not show. | AI is off, or no finding is eligible, or the session is not **Ready**. | Read [AI setup](ai-setup.md). |
| A missing-index finding names a column that has an index. | This is a defect. Optimus checks `information_schema` and the table indexes before it reports. | Read the `analyzer_warnings` field. File a bug with the finding's `technical_detail_json`. |
| A **Repeated Hot Frame** finding names a generic function, such as `wrapper` or `handle`. | Optimus groups frames by `file::function` and removes internal framework code such as `werkzeug`, `frappe.handler` and `frappe.utils`. | Open the finding and read the file path. If it is internal framework code, file a bug with `technical_detail_json`. |
| The **Optimus Session** form loads slowly. | The session holds a large call tree or many browser entries. | `v5_aggregate_json` keeps at most 200 timeline entries, 500 XHR matches and 100 orphans. A `call_tree_json` of 200,000 bytes or more moves into a private file. Read `analyzer_warnings` for truncation counts. |
| There is no PDF button. | The PDF comes from an API. | Read [Make a PDF](report.md#make-a-pdf). |

The `analyzer_warnings` field is hidden on the form. A System Manager can read it with `frappe.db.get_value("Optimus Session", "<name>", "analyzer_warnings")` in `bench --site <site> console`.

## Refresh the Desk boot data

Frappe puts the widget switches in the Desk boot data. It keeps this data in Redis for each user. A save of Optimus Settings does not delete it. Thus a normal page reload can use old data.

To refresh it, do one of these steps:

- On the Desk, press `Ctrl+Shift+R` or `Cmd+Shift+R`, with the cursor outside a field. Frappe clears your cache and reloads the page.
- Click **Reload** in the Desk menu.
- For all users, run `bench --site <site> clear-cache`. Then reload the Desk.

Then run these lines in the browser console:

```js
frappe.boot.optimus_enabled
frappe.boot.optimus_can_profile
```

`optimus_enabled` is the value of **Profiler Enabled**. `optimus_can_profile` is `true` for System Manager and Administrator.

## Find the snapshot code

Open the **Error Log** row with the title `optimus ai analyze`. It names one of these codes.

| Code | Meaning | Fix |
|---|---|---|
| `snapshot_write_failed` | Optimus could not write the file. | Correct the file problem. Click **Retry Analyze** within 7 days. Call trees, infrastructure values and browser timings stay only 6 hours, so a later retry does not have them. Do not clear the Recorder data before you retry. |
| `snapshot_recording_missing`, `snapshot_session_missing` or `snapshot_inputs_missing` | The captured data is no longer in Redis. | Record the flow again in a new session. |

## Load the new widget script

1. Run `bench restart`.
2. Run `bench --site <site> clear-cache`.
3. Hard-refresh the Desk with `Ctrl+Shift+R` or `Cmd+Shift+R`.
4. [Check the widget build](#check-the-widget-build).

On a development bench that runs `bench start`, stop that command and run it again instead of step 1.

## Check the widget build

In the browser console, run:

```js
document.getElementById("frappe-profiler-widget").dataset.buildId
```

The value must match `WIDGET_BUILD_ID` in `optimus/public/js/floating_widget.js`. Each `app_include_js` URL holds `__version__` and the file time. Outside developer mode, Frappe caches the list of URLs in Redis. Thus `bench restart` alone can keep an old URL.

## Turn on widget messages

The widget writes no messages to the browser console by default. To see them:

1. Open the browser console.
2. Run `window.OPTIMUS_DEBUG = true`.
3. Click the widget again.
4. Read the lines that start with `[optimus]`.

A stop writes `[optimus] stop callback: {...}`. Send these lines with your bug report.

A reload removes the flag. To see the load message `[optimus] floating_widget.js LOADED build=<current build> at ...`, set the flag while the script loads:

1. In the browser developer tools, open `floating_widget.js`.
2. Set a breakpoint on the line `if (window.OPTIMUS_DEBUG !== true) return;`.
3. Reload the page.
4. When the page pauses, run `window.OPTIMUS_DEBUG = true` in the console.
5. Remove the breakpoint and continue.

## Check the Optimus log

Optimus writes some error lines to its own log, not to the worker log. For example, the janitor and the analyze heartbeat write there. Read `logs/optimus.log` in the bench folder, or `sites/<site>/logs/optimus.log`. If `FRAPPE_STREAM_LOGGING` is set, the lines go to the standard error output instead.

## Check the Error Log

On MariaDB:

```bash
bench --site <site> mariadb -e "SELECT method, error FROM \`tabError Log\` WHERE method LIKE 'optimus%' ORDER BY creation DESC LIMIT 5;"
```

On MariaDB or PostgreSQL, you can also use one of these methods:

- In the Desk, as a System Manager, open the **Error Log** list. Filter **Title** for `optimus`.
- In `bench --site <site> console`, run this line:

  ```python
  frappe.get_all("Error Log", filters={"method": ["like", "optimus%"]}, fields=["creation", "method", "error"], order_by="creation desc", limit=5)
  ```
