# Configuration

Most settings are in one **Optimus Settings** document. Search for "Optimus Settings" in the Desk, or open `/app/optimus-settings`. Only a System Manager can read or change it. The form has three tabs: **General**, **Analysis** and **AI Fix Suggestions**. On Frappe 16, click the info icon next to a label to read its description. On Frappe 15, each description shows below its field.

Some settings for operators are only in `site_config.json`. See [site_config.json](site-config.md).

## Which value wins

1. If the Sensitivity Profile is `Strict`, `Recommended` or `Relaxed`, the preset value applies to each field that the preset sets. Optimus ignores the stored field and `site_config.json`.
2. If the profile is `Custom`, the stored field applies.
3. If a `Custom` field is empty, Optimus reads `site_config.json` for the four keys in the list below. Then it uses the default.
4. A field that the profiles do not set always uses its stored value, or the default when it is empty.

The four keys are `optimus_redundant_doc_threshold`, `optimus_redundant_cache_threshold`, `optimus_redundant_perm_threshold` and `optimus_n_plus_one_threshold`.

Optimus caches the settings for 60 seconds and clears the cache when you save. A saved value below the minimum for its field is raised to that minimum.

## Sensitivity Profiles

The **Sensitivity Profile** field sets many fields at once. The tables below show the three values for each field that a profile sets.

- `Strict` uses lower thresholds. It reports more findings and more noise. It also samples the call tree every 0.5 ms and puts no limit on the queries that analyze checks with `EXPLAIN`. Thus a recording costs more and the analysis is slower. Do not use it for a long flow on a busy production site.
- `Recommended` is the default. New preset values from an upgrade apply at once.
- `Relaxed` uses higher thresholds. It reports less.
- `Custom` lets you set each field. The fields are read-only in the other profiles.

## General tab

### General

| Setting | Default | What it does |
|---|---|---|
| **Profiler Enabled** | on | The master switch. When it is off, Optimus does not record requests or background jobs, even for an active session. The widget hides only after Frappe rebuilds the [Desk boot data](troubleshooting.md#refresh-the-desk-boot-data). |
| **Session Retention (days)** | `30` | A daily job deletes `Ready` and `Failed` sessions that started more than this many days ago, with their attached files. `0` keeps them. **Strict keeps sessions for only 1 day.** _Strict 1 · Recommended 30 · Relaxed 7._ |

### Apps

Two child tables control which apps Optimus treats as your code.

| Setting | What it does |
|---|---|
| **Tracked Apps** | The apps that you maintain. When the table has rows, only the code of these apps gives actionable findings. All other code counts as framework code. When the table is empty, Optimus uses the built-in list of framework apps (below). Do not add `frappe` or `erpnext`. |
| **Ignored Apps** | The report drops each finding whose app is in this table, and shows how many findings it hid. An empty table ignores no app. |

The built-in framework apps are `frappe`, `optimus`, `erpnext`, `payments`, `hrms`, `lms`, `helpdesk`, `insights`, `crm`, `builder`, `wiki` and `drive`. Well-known Python libraries count as framework code too.

The install step fills an empty **Tracked Apps** table with your installed apps that are not in that list. It fills an empty **Ignored Apps** table with the installed apps from `builder`, `crm`, `drive`, `erpnext`, `frappe`, `helpdesk`, `hrms`, `insights`, `lms`, `payments` and `wiki`. Remove a row for an app that you change.

An app that you install later does not join either table. If **Tracked Apps** has rows, add each new custom app to it.

### Skip Rules

| Setting | What it does |
|---|---|
| **Skip Request Paths** | One path prefix on each line. `#` starts a comment. Optimus does not record a request whose path starts with a prefix. Its own endpoints are always skipped. |
| **Skip Users** | One user email on each line. `#` starts a comment. Optimus does not record requests or background jobs of these users. |

### Redaction

Optimus redacts sensitive values when it captures them, before they reach Redis or the report. Your entries add to the built-in lists. They never remove a built-in name.

| Setting | What it does |
|---|---|
| **Sensitive SQL Columns** | Extra column names, one on each line. A name matches a whole column name, in any letter case. The value in a comparison, an `UPDATE SET` or an `INSERT` becomes `<REDACTED>`. Examples: `recovery_code`, `bank_account`, `otp_seed`. |
| **Sensitive Form / Header Keys** | Extra form field or header names, one on each line. A name matches any key that contains it, in any letter case. The value becomes `<REDACTED:keyname>`. Example: `x-customer-id`. |

The built-in form and header keys are these:

- `password`, `pwd`, `otp`, `recovery`, `salt`, `hash`
- `api_key`, `apikey`, `token`, `secret`, `csrf`, `access_key`, `encryption_key`, `private_key`
- `authorization`, `cookie`, `session_id`
- `ssn`, `credit`, `card` and `bank`.

Optimus also has its own list of SQL column names. It also masks a text that has the shape of a stored secret, such as a password hash.

### Capture Capacity

| Setting | Default | What it does |
|---|---|---|
| **Max Queries per Recording** | `2000` | Analyze runs `EXPLAIN` and index checks on this many queries in each recording. Later queries are only grouped by shape. They still count in totals, N+1 and top queries, and the report shows a **Report is partial** banner. `0` sets no limit. A higher limit makes analyze slower. _Strict 0 · Recommended 2000 · Relaxed 1000._ |
| **Sampler Interval (ms)** | `1.0` | The sample interval of the Python call tree. A lower value gives more detail and more overhead. The minimum is `0.1`. _Strict 0.5 · Recommended 1.0 · Relaxed 5.0._ |
| **Hide framework / internal database tables in the breakdown** | on | The report removes schema, meta, user and session tables, and `information_schema`, from **Time spent per database table**. Other report sections keep them. |
| **Wait for Background Jobs (seconds)** | `300` | Analyze waits this long for the background jobs that your flow started. The maximum is `300`, and `0` skips the wait. With the scheduler off, there is no wait. At the limit, a job that still runs shows as `Running`, and a job that still waits shows as `Queued`. The report does not hold the queries of these jobs. _Strict 300 · Recommended 300 · Relaxed 60._ |

When a job finishes later, Optimus updates its status. Click **Regenerate Reports** to show the new status. The queries of the job do not join the report. See [operations](operations.md#retry-analyze-and-regenerate-reports).

On a busy, production-like site, set **Sensitivity Profile** to `Custom`, and set **Sampler Interval (ms)** to a value from `5` to `10`. Optimus then stores fewer samples, so each call tree is smaller and the sampler does less work. The cost of the profiler on each function call stays, and a very short function can be absent from the tree.

### Display Filters

These fields change only how Optimus renders a report. Click **Regenerate Reports** to apply them to an old session.

| Setting | Default | What it does |
|---|---|---|
| **Min Action Duration to Show (ms)** | `0` | The report drops shorter actions from the list of actions. `0` shows all actions. _Strict 1 · Recommended 0 · Relaxed 50._ |
| **Render durations in seconds above (ms)** | `1000` | A duration above this value shows in seconds. `0` always shows milliseconds. _Strict 500 · Recommended 1000 · Relaxed 99999999._ |

## Analysis tab

### Sensitivity Profile

| Setting | Default | What it does |
|---|---|---|
| **Sensitivity Profile** | `Recommended` | One-knob preset that sets 19 fields: session retention, capture limits, display filters, detection thresholds, line profiling defaults and the automatic AI limit. **Strict deletes Ready/Failed sessions after 1 day** (Recommended 30, Relaxed 7). See [Sensitivity Profiles](#sensitivity-profiles). |

### Analyzer Thresholds

A lower value gives more findings.

| Setting | Default | What it does |
|---|---|---|
| **Redundant get_doc Threshold** | `5` | The minimum count of the same `get_doc` call from one line in one action. _Strict 3 · Recommended 5 · Relaxed 10._ |
| **Redundant Cache Lookup Threshold** | `50` | The minimum count of the same cache lookup from one line in one action. _Strict 20 · Recommended 50 · Relaxed 100._ |
| **Redundant Permission Check Threshold** | `10` | The minimum count of the same `has_permission` call from one line in one action. _Strict 5 · Recommended 10 · Relaxed 25._ |
| **N+1 Minimum Occurrences** | `10` | The minimum count of the same query from one line in one request. _Strict 5 · Recommended 10 · Relaxed 25._ |

### Severity Thresholds

| Setting | Default | What it does |
|---|---|---|
| **Slow Query Threshold (ms)** | `200` | A query that takes longer gives a Slow Query finding. _Strict 100 · Recommended 200 · Relaxed 500._ |
| **Slow Hot Path Threshold (% of action wall time)** | `25` | A Python subtree must take at least this share, and at least the minimum below. _Strict 15 · Recommended 25 · Relaxed 40._ |
| **Slow Hot Path Minimum (ms)** | `200` | The minimum time for a Slow Hot Path. _Strict 100 · Recommended 200 · Relaxed 500._ |
| **Hot Line High Severity (% of function time)** | `50` | In line profiling, one line that takes at least this share, and at least the minimum below, is High. Half of each value is Medium. _Strict 35 · Recommended 50 · Relaxed 70._ |
| **Hot Line High Severity Min (ms)** | `100` | The minimum time for a High Hot Line. _Strict 50 · Recommended 100 · Relaxed 250._ |

### Line Profiling Defaults

The line profiling dialog uses these defaults. See [line profiling](line-profiling.md).

| Setting | Default | What it does |
|---|---|---|
| **Line Profiling: Max Runs per Session** | `10` | The limit of line profiling runs in one session. Failed runs do not count. `0` sets no limit. _Strict 0 · Recommended 10 · Relaxed 5._ |
| **Line Profiling: Default Auto-Expand Hot Chain** | on | The dialog starts with **Auto-expand hot chain (recommended)** selected. Auto-expand follows each picked function down its call tree. |
| **Auto-Expand: Max Depth** | `10` | The number of levels that auto-expand follows. `0` follows to the last level. _Strict 0 · Recommended 10 · Relaxed 5._ |
| **Auto-Expand: Minimum Child Time (ms)** | `50` | Auto-expand stops when the next child takes less than this. _Strict 10 · Recommended 50 · Relaxed 100._ |

## AI Fix Suggestions tab

AI is off by default, and Optimus sends nothing to a provider until you turn it on. This tab selects the connection and the provider, the text that the AI writes, the automatic runs and the privacy controls. [AI setup](ai-setup.md) explains them, and lists each field in [AI settings fields](ai-setup.md#ai-settings-fields).

The Sensitivity Profile sets one field of this tab:

| Setting | Default | What it does |
|---|---|---|
| **Max auto-suggested findings per session** | `5` | The limit of findings for an automatic run. `0` means each eligible finding. _Strict 0 · Recommended 5 · Relaxed 3._ |
