# Optimus

Find what slows down a Frappe or ERPNext workflow.

[![CI](https://github.com/aerele/optimus/actions/workflows/ci.yml/badge.svg)](https://github.com/aerele/optimus/actions/workflows/ci.yml)
[![Integration](https://github.com/aerele/optimus/actions/workflows/integration.yml/badge.svg)](https://github.com/aerele/optimus/actions/workflows/integration.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/aerele/optimus/blob/main/license.txt)
![Frappe v15 | v16](https://img.shields.io/badge/Frappe-v15%20%7C%20v16-blue)

Optimus is a flow-aware performance profiler for Frappe and ERPNext. You press Start, run one slow business flow and press Stop. Optimus puts the requests and the background jobs of that flow into one session. Then it makes one HTML report with findings, SQL queries and stack traces.

Read the documentation at <https://aerele.github.io/optimus/>.

![The top of the sample report with the session name and the headline.](docs/assets/report-overview.png)

Read the [public sample report](https://aerele.github.io/optimus/samples/sample-report.html). It comes from a demo site with synthetic data. In the sample report, the CPU and memory findings come from the busy recording host. You can also try the [Playground](https://aerele.github.io/optimus/playground/), a simulated tour of Optimus with sample data.

## Demo

Start a session, run a real slow flow, press **Stop**, and open the report.

https://github.com/user-attachments/assets/2bca86f6-a7f7-44cd-a62f-ef6ec1d3ded6

## Install

```bash
cd ~/frappe-bench
bench get-app https://github.com/aerele/optimus.git
bench setup requirements
bench --site <your-site> install-app optimus
bench restart
```

On a development bench that runs `bench start`, stop that command and run it again. `bench restart` does not always restart it.

Optimus needs Frappe v15 or v16. Read [Get started](docs/getting-started.md) for the prerequisites and the roles.

## 60-second quickstart

1. Open the Desk as a System Manager, or reload an open Desk tab. A grey **Profiler** button, the pill, is at the bottom right.
2. Click **Profiler**. The **Start profiling session** dialog opens.
3. Type a **Session label**, or keep the default.
4. Click **Start**. The button shows **Recording** and the elapsed time.
5. Run your flow. For example, save a Sales Invoice and submit it.
6. Click the button one time to stop. It shows **Stopping…** and then **Analyzing…**.
7. Wait for the **Optimus Session ready** popup, or for the blue **Report ready** button.
8. Click the session name in the popup, or click the button.
9. On the session form, open the **Reports** group.
10. Click **Open Report** or **Download Report**. Then confirm.

If a step does not work, read [Troubleshooting](docs/troubleshooting.md).

[![A submitted Sales Invoice with the pill in the state Report ready.](docs/assets/stop-to-ready.png)](docs/assets/stop-to-ready.gif)

Select the image to see the animation of steps 6 and 7. The animation is faster than real time, because it shortens the wait for the analysis.

## Comparison

| Topic | `frappe.recorder` | APM (always-on SaaS) | Optimus |
|---|---|---|---|
| When it records | All requests and jobs of the site, after the Administrator starts it. It turns off after 5 minutes (v15) or 10 minutes (v16). | Always on | Only your requests and jobs, from Start to Stop |
| SQL queries | Yes, with stacks and `EXPLAIN` | Varies by product | Yes, through `frappe.recorder` |
| Python profile | Optional `cProfile` text, off by default | Varies by product | `pyinstrument` call tree |
| Background jobs | A separate record for each job | Varies by product | Joined to your session |
| Analysis | Counts duplicate queries. **Suggest Optimizations** proposes indexes, and **Add Indexes** creates them. | Varies by product | Findings with severity and estimated impact |
| Browser and server data | No | Varies by product | XHR times, Web Vitals, CPU, memory, database connections and queue depth |
| Masked secrets | No. It stores headers and form data as they are. | Varies by product | Yes, see [Redaction](#redaction) |
| Output | Records in Redis, with JSON export | Varies by product | One HTML report file |
| Where the data goes | Stays on your bench | Leaves your site | Stays on your bench, unless you turn on AI fix suggestions |
| Cost | Part of Frappe | Usually for each host | Free (MIT). An AI provider has its own fees. |

## Redaction

Optimus masks these values before it stores the data:

- Sensitive request headers and form data: the value becomes `<REDACTED:keyname>`.
- Sensitive SQL columns: the value becomes `'<REDACTED>'`.
- Values in SQL that have the shape of a stored secret.
- Secret URL parameters in browser request URLs and page URLs.
- Literal values in PostgreSQL query plans: Optimus keeps only the structural fields of each plan.

When Optimus renders the report, it masks the form data, headers, SQL and frontend URLs again. It also keeps only the structural fields of each PostgreSQL query plan.

Other data stays in the report. This includes all other SQL literals, stack traces, source lines, file paths and request paths. It also includes the user name, your notes and AI suggestions.

The report page does not print the request headers or the form data. It can show a document name from the form data. The recordings snapshot file holds both. **Treat the report as sensitive data.** Read [The report](docs/report.md) before you share it.

## How it works

```mermaid
flowchart TD
    widget["floating_widget.js"] --> start["api.start"]
    start -->|"the session is active"| hooks["hooks_callbacks.before_request and before_job"]
    hooks --> recorder["frappe.recorder"]
    recorder --> redis[("Redis")]
    widget --> stop["api.stop"]
    stop --> analyze["analyze.run"]
    redis --> analyze
    analyze --> session["Optimus Session"]
    analyze --> renderer["renderer.render_raw"]
    renderer --> report["report.html"]
```

The diagram as text:

1. `floating_widget.js` calls `api.start`, which makes your session active.
2. For an active session, `hooks_callbacks.before_request` and `before_job` start `frappe.recorder`.
3. The recordings go to Redis.
4. The widget calls `api.stop`, which starts `analyze.run`.
5. `analyze.run` reads the recordings and writes the findings to the **Optimus Session**.
6. `renderer.render_raw` makes the report from the `report.html` template.

## Documentation

- [Get started](docs/getting-started.md): prerequisites, installation, roles and your first report.
- [Use Optimus](docs/using-optimus.md): the widget, the session form and the statuses.
- [The report](docs/report.md): contents, redaction, file permissions, sharing and PDF.
- [Findings](docs/findings.md): the analyzers and the finding types.
- [Line profiling](docs/line-profiling.md): time for each line of a hot function.
- [AI setup](docs/ai-setup.md): optional AI fix suggestions.
- [Configuration](docs/configuration.md): Optimus Settings and the Sensitivity Profiles.
- [Site configuration](docs/site-config.md): the `site_config.json` keys.
- [Operations](docs/operations.md): production safety, limits and data retention.
- [Troubleshooting](docs/troubleshooting.md): symptoms, causes and fixes.
- [Architecture](docs/architecture.md): capture, analyze, render and custom analyzers.

The [documentation index](docs/index.md) also lists the reference documents. The [CHANGELOG](CHANGELOG.md) lists the changes of each version.

## Contributing

Pull requests are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) for the tests and the rules.

To report a security problem, follow [SECURITY.md](SECURITY.md). Do not open a public issue for it.

## License

MIT. See [license.txt](license.txt).
