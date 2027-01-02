# Line profiling

The normal profile shows which functions are hot. Line profiling shows which lines inside those functions are hot.

## When to use it

Use line profiling when the report shows a hot function, but you cannot tell which line does the work. Line profiling does not replay the first run. You do the flow again, so the flow changes data again.

## Before you start

- The session status is **Ready**.
- You own the session, or you are a System Manager, or the session is shared with you for edits. You also need the System Manager or Optimus User role.
- A background worker listens on the `long` queue.
- You have no profiling session that records, and no other line-profile run.

A session can hold 10 line-profile runs by default. Failed runs do not count. The setting is **Line Profiling: Max Runs per Session** in [Optimus Settings](configuration.md). The value `0` removes the limit.

## Run a line-profile pass

1. Open the Ready Optimus Session.
2. Click **Line Profiling**, then **Run Line-Profile Pass**.
3. Tick the functions to measure.
4. Keep **Auto-expand hot chain (recommended)** ticked.
5. Click **Run Line-Profile Pass** in the dialog. The pill (the floating widget at the bottom right of the Desk) shows "Line profiling recording…".

    ![The session form with the message that line profiling is armed.](assets/line-profile-armed.png)

6. Do the same flow again with the same user.
7. Click **Stop Line Profiling Run** on the session form, or click the pill.
8. Wait for "Line profiling report ready". The pill shows "Line profiling analyzing…" first.
9. Open the report and find the **Line-Level Drilldown** section.

The pill shows only for a System Manager or Administrator. Other users stop the run from the session form. A click on the pill shows "Stopping line profiling…".

While the run records, Optimus measures the requests and background jobs of the user who started it. It measures the picked functions only. It does not record SQL or a call tree again.

## Pick functions

The dialog is **Line Profiling: Pick Functions to Line-Profile**. It lists hot functions from the call trees of the session. It ticks each function from your apps that took 50 ms or more. It does not tick a framework function, so tick the framework functions that you want.

![The dialog to pick functions for line profiling, with two functions ticked and Auto-expand hot chain on.](assets/line-profile-picker.png)

The image shows framework functions from `erpnext`, after the user ticked two of them.

Functions from the apps in **Ignored Apps** do not show. A new install adds the installed framework apps, such as `frappe` and `erpnext`, to that list. Framework functions that do show are in a separate list.

Thus on a site with only Frappe and ERPNext, the dialog shows **No curated functions available**. To see the ERPNext functions, remove `erpnext` from **Ignored Apps** in [Optimus Settings](configuration.md). The report then also shows the findings for `erpnext`.

To add a function that is not in the list, type its dotted path under **Additional dotted paths**. Write one path on each line. A run can hold 100 functions.

Optimus cannot line-profile these functions:

- Built-in functions and C extensions.
- Lambda functions.
- Server Scripts.
- Functions of Optimus itself.

## Auto-expand the hot chain

Auto-expand adds more functions to each function that you tick. It follows the hottest eligible child in the call tree, one level at a time. It does not expand a path that you type.

A child is not eligible if it is a framework helper, for example an ORM call. A child is also not eligible if it took less than 50 ms. The chain stops when no child is eligible, or when it is 10 levels deep.

You can change the two numbers with the **Auto-Expand** settings in [Optimus Settings](configuration.md). The value `0` for the depth follows the chain to its end. The **Line Profiling: Default Auto-Expand Hot Chain** setting controls the default state of the box.

## Automatic start after analysis

Optimus can start a line-profile run after the analysis of a session. Set `optimus_phase2_auto_arm` to `1` in [site_config.json](site-config.md). Optimus then picks the recommended functions. You do the flow again and click **Stop Line Profiling Run**.

## Overhead budget

Line profiling slows the code that it measures. Each request or job has a budget of 10 seconds. After the budget, Optimus stops the line measurement, so the code continues at its normal speed. The report then says that the results are partial.

Set `optimus_phase2_overhead_budget_seconds` in [site_config.json](site-config.md) to change the budget. The value `0` removes the budget.

A run does not stay open. It ends after 10 minutes without a measured request, or after 2 hours. The scheduler then queues the analysis of the captured data. A run without captured data is marked as failed. With the scheduler off, the run stays **Recording** until you stop it.

## Read the results

The **Line-Level Drilldown** section has one table for each function. The columns are the line number, the hits, the total time, the time per hit and the source.

- A function that the flow did not call is under "Not exercised in this pass".
- A function with two or more runs also has a **Cross-Run Comparison** table.
- The run can add **Hot Line** findings. See [findings](findings.md#line-profiling-2-types).

If **Run AI suggestions automatically after profiling** is on, Optimus queues AI suggestions after the run. If it is off, use **AI**, then **Refresh AI suggestions**. See [AI setup](ai-setup.md).

If the report update fails, the run is still **Ready** and shows a warning. Use **Regenerate Reports**.

## Retry or recover a run

The **Line Profiling** group on the session form has these buttons:

| Button | When it shows | What it does |
|---|---|---|
| **Retry Line Profiling Analyze (ID)** | A run failed or has no completed analysis. | Queues the analysis of that run again. The ID is the start of the run ID. |
| **Retry next N line profiling runs** | Two or more runs can be retried. | Queues up to 5 of them. |
| **Force Stop Stuck Run** | On each Ready session. | Marks each of your runs in the state **Recording** as failed, also a live run in another session. It does not analyze them. |

A run allows 4 analysis attempts. The captured data stays for 24 hours. After that, start a new line-profile pass.

Use **Force Stop Stuck Run** when Optimus says "You already have a line profiling run active." Then use **Retry Line Profiling Analyze** for a run that you want to keep.
