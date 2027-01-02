# Use Optimus

## The floating widget

The floating widget is the button at the bottom right of the Desk. These pages also call it the pill. It is the normal control to start and stop a session. System Managers and Administrator see it, when **Profiler Enabled** is on.

The label shows the state. The colour helps you to read it.

| Colour | Label | Meaning | A click |
|---|---|---|---|
| Grey | **Profiler** | You have no active session. | Opens the Start dialog. |
| Green | **Recording**, with the elapsed time | Optimus records your requests. | Stops the session. |
| Green | **Line profiling recording…** | A line-profile run records. | Stops the run. |
| Orange | **Stopping…** or **Stopping line profiling…** | Optimus processes your stop. | Does nothing. |
| Orange | **Analyzing…**, **Analyzing N%** or **Line profiling analyzing…** | The analysis runs. | Does nothing. |
| Blue | **Report ready** or **Line profiling report ready** | The report is ready. | Opens the session form. |
| Blue | **No data** | The session recorded no requests. | Opens the session form. |
| Blue | **Line profiling results saved** | Optimus saved the results, but the report needs an update. | Opens the session form. |
| Red | **Analyze failed** or **Line profiling failed** | The analysis failed. | Opens the session form. |
| Orange | **Check report** | The widget stopped its status checks after 15 minutes. | Opens the session form. |

After you open the session from the widget, the button shows **Profiler** again.

## Widget states

```mermaid
stateDiagram-v2
    [*] --> inactive
    inactive --> recording: Start or Run Line-Profile Pass
    recording --> stopping: click, automatic stop or other tab
    recording --> analyzing: analysis starts
    recording --> inactive: server reports no session
    stopping --> analyzing: stop accepted
    stopping --> ready: analysis ends in the stop request
    stopping --> inactive: nothing to stop
    stopping --> recording: stop request fails
    analyzing --> ready: ready, failed or time limit
    analyzing --> inactive: server reports no session
    ready --> inactive: click
    ready --> recording: a newer recording starts
```

The diagram as text:

1. `inactive` (label **Profiler**) changes to `recording` when you start a session or a line-profile run.
2. `recording` changes to `stopping` when you click the button, when the session ends without a click, or when another tab stops it.
3. `recording` changes to `analyzing` when the server starts the analysis. It changes to `inactive` when the server reports no session.
4. `stopping` changes to `analyzing` when the server accepts the stop. It changes to `ready` when the analysis ran inside the stop request.
5. `stopping` changes to `inactive` when there is nothing to stop. It changes back to `recording` when the stop request fails.
6. `analyzing` changes to `ready` when the analysis succeeds or fails, or at the 15 minute limit. It changes to `inactive` when the server reports no session.
7. `ready` changes to `inactive` when you click the button. It changes to `recording` when a newer recording starts.

## Start a session

1. Click **Profiler**. The **Start profiling session** dialog opens.
2. Type a **Session label** of 140 characters or less. Optimus fills a default from the current page and time.
3. Click **Start**.

![Animation: a click on the Profiler pill, the label "Invoice submit", a click on Start, then the pill shows Recording.](assets/start-recording.gif)

The animation shows these steps on the Sales Invoice list. It plays one time. If it does not play, see the [still image of the last frame](assets/start-recording.png).

The label is the name of the session in the list. Use a name that you can find later, for example `SI submit, 100 items`.

The dialog keeps your typed label when you close it or when the start fails. It keeps the label only while you stay on the same page.

The widget always captures the Python call tree. A caller of the API can pass `capture_python_tree=False` to `optimus.api.start` to capture only SQL.

To add context for the reader, open the session form. Write it in **Steps to Reproduce / Notes**. Then click **Regenerate Reports** to put it in the report.

If you start a session while one is active, Optimus stops the old session first.

## During a session

Optimus records only the requests of your user. It also records the background jobs that those requests enqueue. The Start dialog gives this estimate: "Recording adds ~1.5–2× wall-clock overhead per request while it's running."

Click the button to stop. A session also stops after 10 minutes without activity, and then Optimus analyzes the captured data. A session takes 200 recorded requests and jobs by default. See [Site configuration](site-config.md) to change this limit.

## The completion popup

A popup tells you when a session is ready, failed or has no data. It gives a link to the session.

The popup has one of these titles: **Optimus Session ready**, **Optimus Session has no data** or **Optimus analysis failed**. It opens one time for each run, only in a visible tab, for the user who recorded. While you type or another dialog is open, it waits for about 30 seconds at most. It does not open when you are already on that session form.

![Animation, faster than real time: the pill shows Recording, Stopping and Analyzing with a percentage, then the dialog "Optimus Session ready" shows.](assets/stop-to-ready.gif)

The animation shows a stop, the analysis and the popup. The animation speeds up the wait for the analysis. The animation plays one time. If it does not play, see the [still image of the last frame](assets/stop-to-ready.png).

## The session form

Each session is one **Optimus Session** record. The form has these tabs:

| Tab | Contents |
|---|---|
| **Overview** | **Status & Report**, **Totals**, **Summary**, **Session Details** and **Steps to Reproduce / Notes**. |
| **Findings** | The findings table. |
| **Recording** | The **Actions** table and the **Background Jobs** table. |
| **Line Profiling** | The **Line Profiling Runs** table. |
| **Technical** | **AI Usage** and **Profiler Health**. |

![The Optimus Session form, tab Findings, with a table of type, severity, title, impact and count.](assets/session-findings.png)

## Form buttons

The owner of the session, a System Manager and a user with a write share can use the buttons that change a session. A user with a read share cannot change it.

| Button | Group | When it shows | What it does |
|---|---|---|---|
| **Download Report** | **Reports** | **Ready**, with a report | Asks you to confirm, then saves the HTML file. |
| **Open Report** | **Reports** | **Ready**, with a report | Asks you to confirm, then opens the report in a new tab. |
| **Retry Analyze** | Top level | **Failed** | Runs the analysis again from the captured data. |
| **Regenerate Reports** | Top level | **Ready** or **Failed** | Renders the report again from stored data. |
| **Refresh AI suggestions** | **AI** | See below | Puts a request for new AI suggestions in the queue. |
| **Resume AI refresh** | **AI** | A full refresh stopped before the end | Continues that refresh. You can resume it at most 3 times. |
| **Run Line-Profile Pass** | **Line Profiling** | **Ready** | Opens the dialog to pick functions. |
| **Stop Line Profiling Run** | **Line Profiling** | A run records | Stops the run and starts its analysis. |
| **Retry Line Profiling Analyze** | **Line Profiling** | A run failed or did not finish | Runs the analysis of that run again. |
| **Retry next N line profiling runs** | **Line Profiling** | Two or more runs need a retry | Retries at most 5 runs. |
| **Force Stop Stuck Run** | **Line Profiling** | **Ready** | Marks each of your line-profile runs in the state **Recording** as failed, also a live run in another session. It does not analyze them. |

**Regenerate Reports** does not run the analyzer and does not call the AI provider. It keeps the saved AI suggestions. It uses the current settings. Use it after a settings change or an Optimus upgrade.

**Refresh AI suggestions** shows on a **Ready** session when AI is on in Optimus Settings. The session must also have an eligible finding or steps to rewrite. Missing and outdated suggestions come first. While a refresh runs, Optimus pauses Save, and **Cancel AI refresh** stops it. Read [AI setup](ai-setup.md) for the details.

For line profiling, read [Line profiling](line-profiling.md).

## Session statuses

The janitor is a scheduled clean-up job of Optimus. It stops stale sessions and queues a lost analysis again.

| Status | Meaning |
|---|---|
| **Recording** | Optimus records requests. |
| **Stopping** | The recording ended, and the analysis waits to start. |
| **Capturing Background Jobs** | Optimus waits for the background jobs of the flow. |
| **Analyzing** | The analysis runs. |
| **Ready** | The report is ready. |
| **Failed** | The analysis failed. The top of the form shows the reason. |

```mermaid
stateDiagram-v2
    state "Capturing Background Jobs" as Capturing
    [*] --> Recording: Start
    Recording --> Stopping: Stop, new Start or janitor
    Stopping --> Capturing: jobs not complete
    Stopping --> Analyzing: analysis starts
    Stopping --> Failed: inline limit or error
    Capturing --> Analyzing: jobs done or wait limit
    Capturing --> Stopping: janitor queues the analysis again
    Capturing --> Failed: inline limit or error
    Analyzing --> Ready: report written
    Analyzing --> Failed: error or time limit
    Failed --> Stopping: Retry Analyze
```

The diagram as text:

1. **Start** makes a session with the status **Recording**.
2. **Recording** changes to **Stopping** when you stop, when you start a new session, or when the janitor stops a stale session.
3. **Stopping** changes to **Capturing Background Jobs** when background jobs are not complete.
4. **Stopping** and **Capturing Background Jobs** change to **Analyzing** when the analysis starts.
5. The janitor can change **Capturing Background Jobs** back to **Stopping** to queue a lost analysis again.
6. **Analyzing** changes to **Ready** when Optimus writes the report.
7. **Stopping**, **Capturing Background Jobs** and **Analyzing** change to **Failed** on an error or a limit.
8. **Retry Analyze** changes **Failed** to **Stopping**.

While a line-profile run is active, the header of a **Ready** session shows **Line profile recording** or **Line profile analyzing** in grey. The status of the session does not change.

In the session list, a **Ready** session shows its top severity: **High severity**, **Medium severity**, **Low severity** or **No issues**. The list menu has the filters **Last 24 hours**, **This week** and **This month**.
