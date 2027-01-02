# Optimus documentation

Optimus is a flow-aware performance profiler for Frappe and ERPNext. You record one business flow, for example a Sales Invoice save and submit. Optimus then makes an HTML report with findings, SQL queries and stack traces.

**Start here:** read [Get started](getting-started.md). To look first, open the [sample report](samples/sample-report.html) or the [Playground](playground/index.html). In the sample report, the CPU and memory findings come from the busy recording host.

## What Optimus does

- **It records on demand.** You press Start, run the slow flow, then press Stop. When you have no active session, the capture hook reads one Redis key on each request and stops.
- **It follows the flow.** One session holds your requests and the background jobs that those requests enqueue. One Sales Invoice `submit` with its GL and stock jobs is one session.
- **It names your code.** For example, an N+1 finding can name `my_app/overrides/sales_invoice.py:48` in your app and not `frappe/database/database.py:sql`. Findings also cover Document hooks and repeated permission checks.
- **It puts server, browser and infrastructure data together.** The report holds CPU, memory, database connections and queue depth for each action. It also holds XHR times and Web Vitals. You can separate slow code from a slow server, and a slow backend from a slow network.
- **It makes one self-contained report.** The report holds sensitive data. Read [The report](report.md) before you share it.
- **It keeps the data on your bench.** Optional AI fix suggestions are off by default. When you turn them on, Optimus sends data to the provider that you configure.

## What Optimus is not

- **It is not always-on monitoring.** To get an alert when production p95 time gets worse, use New Relic, Datadog or Sentry.
- **It is not distributed tracing.** Optimus sees only Frappe. A system with services in Python, Go and Node needs OpenTelemetry.
- **It does not replace `frappe.recorder`.** Optimus uses the SQL capture of `frappe.recorder`. It adds redaction, sessions, background jobs, resource data, browser timings and analysis.

## Pages

| Page | What it gives you |
|---|---|
| [Get started](getting-started.md) | Prerequisites, installation, roles and your first report. |
| [Use Optimus](using-optimus.md) | The widget, the Start dialog, the session form and the statuses. |
| [The report](report.md) | Report contents, redaction, file permissions, sharing and PDF. |
| [Findings](findings.md) | The analyzers and the finding types. |
| [Line profiling](line-profiling.md) | Time for each line of a hot function. |
| [AI setup](ai-setup.md) | Optional AI fix suggestions: provider, privacy and automatic runs. |
| [Configuration](configuration.md) | Optimus Settings and the Sensitivity Profiles. |
| [Site configuration](site-config.md) | The `site_config.json` keys for operators. |
| [Operations](operations.md) | Production safety, limits, data retention and the verification checklist. |
| [Troubleshooting](troubleshooting.md) | Symptoms, causes and fixes. |
| [Architecture](architecture.md) | Capture, analyze and render, hooks, dependencies and custom analyzers. |

## Reference documents

| Document | What it covers |
|---|---|
| [AI fix suggestions](AI-FIXING.md) | The data that leaves your host, providers, guardrails and AI troubleshooting. |
| [AI refresh engine](AI-REFRESH.md) | How the background AI refresh works. |
| [Redis schema](REDIS-SCHEMA.md) | The Redis keys, their values and their TTLs. |
| [HMAC envelope](HMAC-ENVELOPE.md) | The signature format for payloads in Redis. |
| [Frappe code review checklist](frappe-quality-review.md) | The reference for the review rules in the AI prompt. |
| [Frappe data-layer idioms](frappe-app-dev-idioms.md) | The reference for the Frappe idioms in the AI prompt. |
