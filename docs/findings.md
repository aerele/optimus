# Findings

A finding is one problem that Optimus found in a session. Each finding has a type, a severity (High, Medium or Low) and an estimated impact in milliseconds. The [report](report.md) shows the findings.

## How the analyzers run

Each analyzer has the shape `analyze(recordings, context)`. **Eleven analyzers, all pure functions** of the recordings and the context, ship with Optimus. Some of them also read framework metadata or the database schema.

Optimus runs the 11 built-in analyzers first, in the order of the table below. Then it runs the analyzers that an app adds with the `optimus_analyzers` hook in `hooks.py`. See [custom analyzers](architecture.md#custom-analyzers).

| Analyzer | Result |
|---|---|
| `per_action` | The action list. A background job shows as `RQ Job:` plus the method name. It makes no findings. |
| `top_queries` | Slow Query findings and a list of the slowest queries. |
| `n_plus_one` | N+1 Query and Framework N+1. |
| `explain_flags` | Full Table Scan, Filesort, Temporary Table and Low Filter Ratio. |
| `index_suggestions` | Missing Index. |
| `table_breakdown` | Time per database table. It makes no findings. |
| `call_tree` | Slow Hot Path, Hook Bottleneck, Repeated Hot Frame and Slow Background Job. |
| `redundant_calls` | Redundant Call. |
| `lock_contention` | Lock Contention. |
| `infra_pressure` | Resource Contention, Memory Pressure, DB Pool Saturation and Background Queue Backlog. |
| `frontend_timings` | Slow Frontend Render, Network Overhead and Heavy Response. |

If one analyzer fails, Optimus records a warning and an Error Log entry, and runs the next one. An analyzer that takes more than 60 seconds adds a warning. When analyze passes its time budget, Optimus skips the other analyzers and adds a warning.

Optimus writes these warnings to the `analyzer_warnings` field of the session. The report does not show them. See [troubleshooting](troubleshooting.md#symptoms) and [hard caps](operations.md#hard-caps).

## Finding types

Optimus emits 23 finding types. The built-in analyzers emit 21 of them. [Line profiling](line-profiling.md) owns the other 2. Current runs do not create one of them, **Function Not Invoked**.

The report lists the types with a direct fix under **Findings - what to fix**. It lists Framework N+1, Repeated Hot Frame, Resource Contention, Memory Pressure, DB Pool Saturation, Background Queue Backlog and Network Overhead under **Framework-level observations (not user-actionable)**. A finding with a direct fix shows only when it has a callsite. [Configuration](configuration.md#apps) controls what counts as framework code.

The values in the tables below are the defaults. For the values that you can change, the reference is [Analyzer Thresholds](configuration.md#analyzer-thresholds), [Severity Thresholds](configuration.md#severity-thresholds) and [site configuration](site-config.md).

### Database and SQL (9 types)

| Type | When Optimus reports it | What you get |
|---|---|---|
| **N+1 Query** | The same normalized query runs from the same line of your code at least 10 times in one request, and the loop takes at least 20 ms. A line that runs several different queries does not count. High: 50 or more runs, or more than 200 ms. Medium: 20 or more runs. | File and line, the query and advice to batch it. |
| **Framework N+1** | The same pattern, but the line is in framework code. The severity is always Low. | The query count and time for that line, for information. |
| **Slow Query** | One query takes more than 200 ms. High: more than 2.5 times the threshold. Optimus reports only the 5 slowest queries of your code. | The normalized query and the callsite. |
| **Full Table Scan** | `EXPLAIN` shows a full table scan. High: more than 10,000 rows examined. | The table and the rows examined, with index advice. |
| **Filesort** | `EXPLAIN` shows a sort without an index, on at least 100 rows examined. | The query and the table, with index advice. |
| **Temporary Table** | `EXPLAIN` shows a temporary table, on at least 100 rows examined. | The query and the table, with index advice. |
| **Low Filter Ratio** | Less than 10 percent of the examined rows match the `WHERE` clause, on more than 100 rows. Medium: more than 10,000 rows. | The table and the ratio, with index advice. |
| **Missing Index** | The Frappe index optimizer proposes an index for a `SELECT`, the column exists, no index starts with that column, and the average gain is at least 2 ms. Metadata columns, meta tables and columns that cannot take an index are excluded. High: more than 500 ms of total impact. Medium: more than 100 ms. | The table, the column, index advice and a note about the write cost. |
| **Lock Contention** | A query fails with a deadlock or a lock wait timeout at a line of your code. Optimus skips `NOWAIT` probes and errors that Frappe handles. The severity is always High. | The callsite, the failed queries and the time of the wait. |

You can change the 20 ms loop time only in [site_config.json](site-config.md#n-plus-one-and-redundancy).

On PostgreSQL, Optimus does not report **Missing Index**, and **Low Filter Ratio** never occurs.

### Python execution (5 types)

These types need the Python call tree. Redundant Call also needs the argument log. The widget always captures both.

| Type | When Optimus reports it | What you get |
|---|---|---|
| **Slow Hot Path** | A Python subtree takes at least 25 percent of the action wall time and at least 200 ms. A subtree that is internal framework code, or mostly one SQL query, does not count. High: at least 50 percent and 500 ms, or at least 1,000 ms. | The function and its call tree, with the SQL under the right frame. |
| **Hook Bottleneck** | The same as Slow Hot Path, but the subtree is a doc event hook that `Document.run_method` calls. | The hook function. |
| **Repeated Hot Frame** | The same function appears in 3 or more actions and its own time is at least 500 ms in total. Optimus skips the internal code of the web server, the queue and the utilities. When **Tracked Apps** has rows, it also skips code outside those apps. High: 2,000 ms or more. | The function and its total time across the session. |
| **Slow Background Job** | A background job takes at least 200 ms and has no other call tree finding. High: 500 ms or more. | The deepest frame of your code with its time. |
| **Redundant Call** | In one action, the same `frappe.get_doc`, `frappe.cache.get_value` or `has_permission` call runs from the same line at least 5, 50 or 10 times in that order. High: 5 times the threshold or more. | The callsite, the arguments hash and advice to cache the value. The impact is 0 ms. |

The percent and ms values follow the Slow Hot Path settings, and the counts follow the redundancy settings.

### Infrastructure (4 types)

| Type | When Optimus reports it | What you get |
|---|---|---|
| **Resource Contention** | The system CPU is above 85 percent in 2 or more actions. High: any value of 95 percent or more, or more than half of the actions. Medium: 20 percent of the actions or more. | The affected actions and the CPU values. |
| **Memory Pressure** | The worker memory (RSS) grows by more than 200 MB, or the swap use is above 100 MB. High: growth above 500 MB, or swap use. | The start, end and change of RSS, and the swap state. |
| **DB Pool Saturation** | The ratio of connected threads to `max_connections` is above 0.9 in 2 or more actions. The severity is always High. | The ratio, the affected actions and advice to raise `max_connections` or to use fewer web workers. |
| **Background Queue Backlog** | The `default`, `short` or `long` queue is longer than 50 jobs in any action. Medium: a peak above 50. | The peak queue length for each queue. |

Change these limits in [site_config.json](site-config.md#infrastructure-analyzer).

### Frontend (3 types)

These types need the browser data that the Desk script sends during a session.

**Slow Frontend Render** and **Heavy Response** findings have no callsite. Thus the report does not list them. The **Findings** tab of the session form holds them.

| Type | When Optimus reports it | What you get |
|---|---|---|
| **Slow Frontend Render** | The Largest Contentful Paint (LCP) of a page is above 2,500 ms. High: above 4,000 ms. | The page URL and the web vitals. |
| **Network Overhead** | The XHR time minus the backend time is more than 500 ms and more than 1.5 times the backend time. Medium: more than 1,000 ms of extra time. | The XHR time, the backend time, the response size and advice to check the network path (CDN, TLS or proxy). |
| **Heavy Response** | One XHR response is larger than 500,000 bytes. The severity is always Low. | The URL, the size and advice to paginate or to limit the field lists. |

### Line profiling (2 types)

[Line profiling](line-profiling.md) is a second pass on the functions that you pick.

| Type | When Optimus reports it | What you get |
|---|---|---|
| **Hot Line** | For each function that ran, its hottest line takes a large share of the function time. High: at least 50 percent and at least 100 ms. Medium: at least 25 percent and 50 ms. A simple wrapper does not count, because the deeper function gets the finding. | The line, its time and its share. |
| **Function Not Invoked** | Optimus does not create this finding in current runs. The report hides findings of this type from older sessions. | The **Line-Level Drilldown** section lists a picked function that did not run under "Not exercised in this pass". |
