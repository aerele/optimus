# Get started

This page takes you from installation to your first report.

## Prerequisites

| Item | Requirement |
|---|---|
| Frappe | v15 or v16. `pyproject.toml` requires `>=15.0.0,<17.0.0`. |
| Python | 3.10 or later. |
| Database | MariaDB. The integration tests in CI use MariaDB 10.6. A PostgreSQL dialect exists, and CI tests the AI refresh SQL on PostgreSQL 16. |
| Redis | The Redis services of your bench. Optimus keeps captured data in Redis. |
| Background workers | A worker for the `long` queue. The analysis runs on this queue. |
| Scheduler | Keep it enabled. It recovers stale sessions, AI work and line-profile work. |
| wkhtmltopdf | Necessary only for a PDF report. |

If the scheduler is disabled, Stop runs the analysis inside the request. That path refuses a session with more than 50 recorded requests and jobs by default. Read [Operations](operations.md) for the details.

## Install

```bash
cd ~/frappe-bench
bench get-app https://github.com/aerele/optimus.git
bench setup requirements
bench --site <your-site> install-app optimus
bench restart
```

On a development bench that runs `bench start`, stop that command and run it again. `bench restart` does not always restart it. Then reload each open Desk tab.

Optimus cannot install on a site that has the old `frappe_profiler` app. Run `bench --site <your-site> uninstall-app frappe_profiler` first.

The app declares `required_apps = ["frappe"]`. The runtime dependencies are in [`pyproject.toml`](https://github.com/aerele/optimus/blob/main/pyproject.toml): `pyinstrument`, `line_profiler`, `requests`, `redis`, `sqlparse`, `Jinja2`, `nh3`, `markdown2`, `beautifulsoup4`, `html5lib` and `tinycss2`.

`nh3` sanitizes the HTML of AI suggestions. On Frappe v15, run `bench setup requirements` after you pull Optimus, to install `nh3`. Without `nh3`, the report shows AI suggestions as escaped plain text in a `<pre>` block.

After you upgrade Optimus, run `bench --site <your-site> migrate` and then `bench restart`.

## Roles

The installation creates the **Optimus User** role. It gives this role to each System Manager. A new System Manager also gets it: a `User.validate` hook adds the role when you save the User.

| Role | Widget | Profiler API | Optimus Session records | Optimus Settings |
|---|---|---|---|---|
| Administrator | Yes | Yes | Full access | Full access |
| System Manager | Yes | Yes | Read, create, write, delete and share | Read, create and write |
| Optimus User | No | Yes | Own sessions only: read, print, report and share | No access |

A user with only the Optimus User role can call the API, but gets no widget on the Desk.

The install also fills two app lists in Optimus Settings. **Tracked Apps** gets your installed custom apps. **Ignored Apps** gets installed Frappe apps such as `frappe` and `erpnext`. The report hides findings that blame an ignored app. To see those findings, remove the app from **Ignored Apps**.

The lists do not change when you install an app later. If **Tracked Apps** has rows, add each new custom app to it.

## Your first report

1. Open the Desk as a System Manager, or reload an open Desk tab. A grey **Profiler** button, the pill, is at the bottom right.
2. Click **Profiler**. The **Start profiling session** dialog opens.

    ![The dialog "Start profiling session" with the session label "Invoice submit", a note and the button Start.](assets/start-dialog.png)

3. Type a **Session label**, or keep the default.
4. Click **Start**. The button turns green and shows **Recording** and the elapsed time.
5. Run your flow. For example, save a Sales Invoice and submit it.
6. Click the button one time to stop. The button shows **Stopping…** and then **Analyzing…**.

    ![The floating widget in seven states: Profiler, Recording, Stopping, Analyzing 20%, Report ready, Line profiling recording and Line profiling report ready.](assets/pill-states.png)

7. Wait for the **Optimus Session ready** popup. Click the session name in it. You can also close the popup and click the blue **Report ready** button.

    ![The dialog "Optimus Session ready" with a link to the session "Invoice submit".](assets/ready-popup.png)

8. On the session form, open the **Reports** group.

    ![The Optimus Session form, tab Overview, with the counts of findings, the status Ready and the report file.](assets/session-overview.png)

    ![The menu Reports with Download Report and Open Report.](assets/reports-menu.png)

9. Click **Open Report** or **Download Report**. Then confirm.

    ![The confirmation dialog that warns about private values in the downloaded report.](assets/download-confirm.png)


![The top of the sample report with the session name and the headline.](assets/report-overview.png)

The image shows the top of the [sample report](samples/sample-report.html). Your report shows your session name and your results.

After you stop, Optimus waits for the background jobs of your flow. The default limit is 300 seconds.

Read [The report](report.md) before you send the file to other persons. For all widget states and form buttons, read [Use Optimus](using-optimus.md). If a step does not work, read [Troubleshooting](troubleshooting.md).
