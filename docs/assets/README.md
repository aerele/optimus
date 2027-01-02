# Images and animations

This folder holds the screenshots and animations of the documentation. All data in them is synthetic.

This page is a guide for contributors. You do not need it to use Optimus.

## Rules for synthetic data

- Use a scratch site. Never use a production site or a copy of one.
- Use invented names, for example Demo Widgets Ltd and Demo Customer Co.
- Do not show a real person, company, email address, folder, computer name or branch name.
- Do not show a password, a key or the list of installed apps.
- Read each image and each animation frame before you publish it.

## Capture the screenshots

1. Open Desk in Chrome with a width of 1440 pixels.
2. Close the message "Optimus is installed" with **Got it**.
3. Take screenshots of the page only, without the browser frame.
4. Cut each image to the applicable area. Remove the left sidebar.
5. Keep each PNG file at 300 KB or less.

The images of the report come only from the [sample report](../samples/sample-report.html). Make them after you remove the private values from that file.

## Capture the Desk pill animation

The floating widget at the bottom right of Desk is the pill.

1. Open the Sales Invoice list.
2. Take about four screenshots each second.
3. Click the **Profiler** pill, enter a session label and click **Start**.
4. Close the message "Profiler started", because it hides the pill.
5. Stop the screenshots after the pill shows "Recording".

For the second animation, click the pill to stop the record. Close the message at once. Continue until the pill shows "Report ready".

Make the GIF file with Pillow. Do not give a `loop` value, so the animation plays one time.

```python
from PIL import Image

# paths: the selected screenshot files. durations: milliseconds for each frame.
frames = [Image.open(p).convert("RGB").crop((281, 0, 1440, 900)) for p in paths]
frames[0].save("flow.gif", save_all=True, append_images=frames[1:], duration=durations, optimize=True)
frames[-1].save("flow.png", optimize=True)
```

Each GIF file has these limits:

- 2 MB or less.
- 5 seconds or less in total.
- 1280 pixels or less in width.
- A PNG file of the last frame with the same name.

All images and animations together are 6 MB or less. To stay in the 5 seconds, remove frames from the waits.

## Redaction snippet

This script replaces private values in a downloaded report. Set the values at the top for your computer. One folder can be inside a different folder, so the script replaces the longer value first.

To find the folder of the Optimus source, run this command in the bench folder:

```bash
env/bin/python -c "import os, optimus; print(os.path.dirname(os.path.dirname(os.path.realpath(optimus.__file__))))"
```

To find the folder of the Python runtime, run this command in the bench folder:

```bash
env/bin/python -c "import sysconfig; print(sysconfig.get_path('stdlib'))"
```

```python
import re
import sys

BENCH = "/path/to/your/bench"  # the folder of your demo bench
OPTIMUS = "/path/to/your/optimus"  # the folder of the Optimus source
PYTHON = "/path/to/your/python/lib"  # the folder of the Python runtime
# The site name, and each other host name in the address bar of the demo site.
HOSTS = ("your-demo-site.localhost",)

FOLDERS = {
    BENCH: "/home/frappe/frappe-bench",
    OPTIMUS: "/home/frappe/frappe-bench/apps/optimus",
    PYTHON: "/usr/lib/python3",
}

with open(sys.argv[1], encoding="utf-8") as source:
    text = source.read()
for folder in sorted(FOLDERS, key=len, reverse=True):
    text = text.replace(folder, FOLDERS[folder])
for host in sorted(HOSTS, key=len, reverse=True):
    text = re.sub(re.escape(host) + r"(:\d+)?", "demo.example.com", text)
with open(sys.argv[2], "w", encoding="utf-8") as target:
    target.write(text)
```

The script does not find all private data. Search and read the new file before you publish it.

## Files and alternative text

Use this text as the `alt` text when you add a file to a page.

| File | Alternative text |
|---|---|
| `pill-states.png` | The floating widget in seven states: Profiler, Recording, Stopping, Analyzing 20%, Report ready, Line profiling recording and Line profiling report ready. |
| `start-dialog.png` | The dialog "Start profiling session" with the session label "Invoice submit", a note and the button Start. |
| `start-recording.gif` | Animation: a click on the Profiler pill, the label "Invoice submit", a click on Start, then the pill shows Recording. |
| `start-recording.png` | The Sales Invoice list with the pill in the state Recording. |
| `stop-to-ready.gif` | Animation, faster than real time: the pill shows Recording, Stopping and Analyzing with a percentage, then the dialog "Optimus Session ready" shows. |
| `stop-to-ready.png` | A submitted Sales Invoice with the pill in the state Report ready. |
| `ready-popup.png` | The dialog "Optimus Session ready" with a link to the session "Invoice submit". |
| `session-overview.png` | The Optimus Session form, tab Overview, with the counts of findings, the status Ready and the report file. |
| `session-findings.png` | The Optimus Session form, tab Findings, with a table of type, severity, title, impact and count. |
| `reports-menu.png` | The menu Reports with Download Report and Open Report. |
| `download-confirm.png` | The confirmation dialog that warns about private values in the downloaded report. |
| `line-profile-picker.png` | The dialog to pick functions for line profiling, with two functions ticked and Auto-expand hot chain on. |
| `line-profile-armed.png` | The session form with the message that line profiling is armed. |
| `report-overview.png` | The top of the sample report with the session name and the headline. |
| `report-line-drilldown.png` | The section Line-Level Drilldown with hits and time for each line of two ERPNext functions. |
| `report-findings.gif` | Animation that jumps through the sample report: the top, Line-Level Drilldown, then Findings. |
| `report-findings.png` | The section Findings of the sample report with two findings of high severity. |
