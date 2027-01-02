# Operations

Optimus is made to run on production, because you must measure with real data volumes. A recording still costs time. This page describes the cost, the limits, the clean-up and the recovery.

## Recording overhead

| Capture | Overhead |
|---|---|
| SQL and Python call tree, while a session records | See the estimate below the table |
| Infrastructure snapshot | About 0.8 ms at each action boundary |

The Start dialog gives this estimate for the SQL and call tree capture: "Recording adds ~1.5–2× wall-clock overhead per request while it's running."

A user who does not record pays almost nothing. For each request, Optimus only checks Redis for an active session. A call to `api.start` with `capture_python_tree=False` records only SQL, with less overhead.

Read the times in a report as relative values. A step that takes five times longer than another is a real difference. The absolute time includes the recording overhead.

## Who gets recorded

Only the user who starts a session is recorded. Requests of other users at the same time are not recorded.

- The widget shows for System Managers and Administrator.
- The API accepts the roles `Optimus User`, `System Manager` and Administrator.
- An endpoint that changes a session also needs the session owner, a System Manager or a write share.
- `submit_frontend_metrics` rejects data for a session of another user.
- Optimus never records its own API calls or the calls of the Frappe recorder page.

## Background jobs

A background job that a recorded request enqueues belongs to the same session. Optimus tags the job when `frappe.enqueue` runs, and the worker reads the tag before the job starts. After you click Stop, jobs of the flow are still recorded while analyze waits for them. If you start a new session, later jobs of the old flow are not recorded.

## Hard caps

| Cap | Default | How to change it |
|---|---|---|
| Recorded requests and jobs in one session | 200 | `optimus_max_recordings_per_session` |
| Time without activity before a session stops | 10 minutes | Fixed |
| Time that call trees, infrastructure values and browser timings stay in Redis | 6 hours | Fixed |
| Queries that analyze enriches in one recording | 2000 | **Max Queries per Recording** |
| Wait for background jobs | 300 seconds | **Wait for Background Jobs (seconds)** (up to 300) |
| Time budget of the analyzers, from the start of the analyze job | 20 minutes | Fixed |
| Time limit of an analyze job on the `long` queue | 1500 seconds | `workers` in `common_site_config.json` |
| Time for one analyzer before a warning | 60 seconds | Fixed |
| Recordings for an inline analyze (scheduler off) | 50 | `optimus_inline_analyze_limit` |
| Browser XHR entries in one session | 1000 (the newest) | Fixed |
| Web vitals entries in one session | 200 (the newest) | Fixed |
| Python call tree of one recording in Redis | 1 MiB (then thinned) | Fixed |
| Argument log entries of one recording | 10,000 | Fixed |
| Lock events of one recording | 200 | Fixed |
| Call tree of one action in the database | 200 KB (then a private file) | Fixed |
| Call tree hard limit | 16 MB (then cut to 300 frames) | Fixed |

Analyze checks its time budget only before it starts each analyzer. After the budget, it skips the other analyzers and adds a warning. The time limit of the queue stops the job.

At the recordings cap, Optimus drops later requests and jobs. The report does not show this. The session then ends after 10 minutes, or when you click Stop. If it ends by itself, the widget shows "Recording reached its request limit, so later requests were not captured. Analyzing what was captured." Start a new session to record more.

Optimus stores analyze warnings in the hidden `analyzer_warnings` field of the session. The report shows only one of them, the **Report is partial** banner for the query limit. To read the others, see [troubleshooting](troubleshooting.md#symptoms).

The keys in this table are described in [site_config.json](site-config.md). The settings are in [configuration](configuration.md).

## Sessions that stop by themselves

A session stops after 10 minutes without activity, and Optimus analyzes the captured data. If the widget does not do this, a janitor job on the scheduler does it. It runs every 5 minutes.

| Situation | What the janitor does |
|---|---|
| A `Recording` session is older than 11 minutes and its activity record is gone | It stops the session and starts analyze. |
| A session stays `Stopping` or `Capturing Background Jobs` for 11 minutes | It starts analyze again. |
| A session stays `Analyzing` for 30 minutes and no analyze holds it | It sets `Failed`. |

A line profiling run stops after 2 hours. A daily janitor job deletes old sessions as [Session Retention](configuration.md#general) says. It deletes up to 100 sessions in each run.

## Redis data and clean-up

| Data | Time to live |
|---|---|
| The active-session pointer of a user | 10 minutes, renewed by each recorded request |
| Call tree, argument log, lock events and infrastructure values of a recording | 6 hours |
| State of tracked background jobs | 24 hours |
| Captured input of a line profiling run | 24 hours |
| SQL recordings of the Frappe recorder | No time limit until the clean-up |

When a session becomes `Ready`, Optimus first saves a compressed snapshot of the recordings as a private file. The file is in the hidden **Recordings Snapshot** field. Then it deletes the session data in Redis. The session record, the report files and the snapshot stay. The snapshot does not contain call trees or argument logs.

If Optimus cannot save the snapshot, the session becomes `Failed` and keeps the data in Redis. You have 7 days to click **Retry Analyze**. Do not clear the Recorder data in this time. After 7 days, the daily job deletes the data.

Call trees, argument logs, lock events, infrastructure values and browser timings stay only 6 hours. Click **Retry Analyze** in that time to keep them. A later retry has the SQL data but not these.

Each other `Failed` session also keeps its SQL recordings in Redis. They stay until you delete the session, or until [Session Retention](configuration.md#general) deletes it. The daily job then removes them. With a retention of 0, they stay until you delete the session.

A read share of a session does not hide data. A direct `/private/files` download of a report file or of the snapshot does not check the File permission hook. See [file permissions](report.md#file-permissions).

## Retry Analyze and Regenerate Reports

| Button | Session status | What it does |
|---|---|---|
| **Retry Analyze** | `Failed` | Runs analyze again on the recordings in Redis. |
| **Regenerate Reports** | `Ready` or `Failed` | Renders the report again from the saved session data and the snapshot. It does not analyze again and does not call the AI provider. |

**Retry Analyze** needs the captured data in Redis. If that data is gone, the run fails. The session form then shows "Recording snapshot could not be saved. Redis input was retained for up to 7 days; do not clear Recorder data." The form shows the same message for a failed file write. The `snapshot_*` code is in the Error Log row `optimus ai analyze`, not on the form. For the codes and their fixes, see [Find the snapshot code](troubleshooting.md#find-the-snapshot-code).

**Regenerate Reports** keeps the old report if it cannot load the retained recordings. It is not available while an AI refresh runs.

## Sites with the scheduler off

When the scheduler is disabled, Optimus does not queue the analyze job. It runs analyze inside the Stop request. The workers continue to run other queued jobs.

- The Stop request blocks until analyze ends.
- The widget goes from **Stopping…** to **Report ready**, **No data** or **Analyze failed**.
- Analyze does not wait for background jobs and does not wait for another analyze.
- A session with more recordings than `optimus_inline_analyze_limit` becomes `Failed`. The message tells you to run `bench enable-scheduler` and click **Retry Analyze**.
- **Retry Analyze** and the stop of an expired session use the same rule.
- The janitor jobs do not run.

## Verification checklist

After `bench migrate`, check these items in order.

1. Check the database tables. On MariaDB:

   ```bash
   bench --site <site> mariadb -e "SHOW TABLES LIKE 'tabOptimus%';"
   ```

   On MariaDB or PostgreSQL, you can also run this line in `bench --site <site> console`:

   ```python
   sorted(t for t in frappe.db.get_tables(cached=False) if t.startswith("tabOptimus"))
   ```

   The list includes `tabOptimus Session`, `tabOptimus Action`, `tabOptimus Finding`, `tabOptimus Tracked App`, `tabOptimus Phase Two Run`, `tabOptimus Background Job`, `tabOptimus AI Refresh Run`, `tabOptimus AI Refresh Attempt` and `tabOptimus AI Refresh Control`. Optimus Settings is a Single doctype, so it has no table.

2. Check the enqueue patch. In `bench --site <site> console`, run:

   ```python
   import frappe, optimus
   frappe.enqueue._profiler_patched
   ```

   The result is `True`.

3. Check the version of the web process that runs. Log in to the Desk in a browser. Then open `/api/method/frappe.utils.change_log.get_versions` on your site. Read `version` in the `optimus` entry. It must match `__version__` in `optimus/__init__.py`.

   An older value means that the web process did not restart. Run `bench restart`. A `bench console` is a new process, so it cannot show an old process.

   This request does not check the workers. Restart them after each upgrade. With supervisor, run `sudo supervisorctl status` and make sure that each worker started after the upgrade. On a development bench, stop `bench start` and start it again.

4. Check the widget. Log in as a System Manager and open a Desk page. A grey **Profiler** button shows at the bottom right. To check the build, see [troubleshooting](troubleshooting.md#check-the-widget-build).

5. Check the correlation header. Start a session and open the Network tab of the developer tools. Open a page in the Desk. The response headers include `X-Optimus-Recording-Id` and `Access-Control-Expose-Headers: X-Optimus-Recording-Id`. Without the second header, the browser hides the first from the Desk script.

6. Run a full test. Stay logged in as Administrator in the browser, then run in the console:

   ```python
   from optimus import api
   api.start(label="smoke", notes="quick verification")
   # open a Sales Invoice list in the browser tab
   api.stop()
   ```

   Open the new **Optimus Session** in the Desk. Its status becomes `Ready` and it has actions.

7. Check that the report is self-contained. Click **Download Report**, disconnect the network and open the file. The page shows fully.

8. Check the scheduler-off path. Do this step on a test site only. `disable-scheduler` stops all scheduled jobs of the site. Run `bench --site <site> disable-scheduler`, record a session and click Stop.

   The widget goes from **Stopping…** to **Report ready**. Then run `bench --site <site> enable-scheduler`. This command enables the scheduler, also if it was off before step 8.

9. Check the PDF export. There is no PDF button. See [make a PDF](report.md#make-a-pdf).

## Uninstall

An uninstall does not remove all profiling data. Do these steps in order.

1. Delete the **Optimus Session** records. A delete of a session also deletes its report files and its recordings snapshot.
2. A delete in the Desk or through REST keeps a copy of each record in **Deleted Document**. If the data is sensitive, delete these copies too.
3. Run `bench --site <site> uninstall-app optimus`. Bench first makes a database backup, and this backup holds the profiling data.
4. If no other site uses the app, run `bench remove-app optimus`.
5. Run `bench restart`.

The uninstall removes the Optimus tables and the `profiler:*` keys in Redis. It keeps these items:

- The **Optimus User** role.
- The report files and the snapshots of sessions that you did not delete. In the **File** list, filter on **Attached To DocType** = `Optimus Session`.
- SQL recordings in Redis that a session did not clean up. To remove them, open the **Recorder** page and click **Clear**. This also removes all other Recorder data.
