# Changelog

All notable changes to the Optimus app.

The format is loosely based on [Keep a Changelog](https://keepachangelog.com/),
and this project follows [SemVer](https://semver.org/) (pre-1.0, so minor
versions may contain breaking changes see migration notes below).

---

## [0.12.198] - 2026-12-30

### Upgrade steps

1. Update the app and run `bench --site <site> migrate`.
2. Run `bench restart`.
3. After the restart, run `bench --site <site> clear-cache`. If you skip this step, requests that use an API key may not be recorded.

To go back to an earlier version, switch the code, run `bench restart`, and then run `bench --site <site> clear-cache`.

### Changed

- **Requests that use an API key, Basic authentication or an OAuth token are now recorded** while their user is recording, and line profiled during that user's line profiling run. Before, they were missed. Each recorded request also restarts the 10-minute idle timer and counts toward the recording limit (200 by default). If an integration calls the site with the recording user's key, a session you forget to stop stays open and can fill up to that limit. To leave such calls out, add their paths to Skip Request Paths in Optimus Settings, or give the integration its own user and API key.
- While Profiler Enabled is off, starting a session or a line profiling run now shows a message instead of recording nothing, and scripts that call `optimus.api.start` get an error. A line profiling run that is already going no longer traces new requests and jobs, and automatic line profiling does not start. You can still stop a run.
- EXPLAIN results are no longer kept between analyses by default, so a report made after you add an index shows the new plan. To keep them, set `optimus_explain_cache_ttl_seconds` in the site config. A site that already sets it keeps its value.
- A slow document event is now reported as Hook Bottleneck. This covers a DocType's own methods, such as `validate`, and the hooks that apps add. The title names the slow function, which can be the handler or a function it calls. Before, these were reported as Slow Hot Path, so counts by type can differ from older reports.
- On PostgreSQL, a full table scan now shows about how many rows the table holds, estimated from the table statistics, instead of how many rows the query was expected to return. Some findings get a higher severity. When the size of the table is not known, the text is as before.
- The Top Severity of a session is updated after line profiling, so it can go up or down.
- Optimus no longer sends a temperature setting to the Anthropic provider, because newer Claude models refuse it. Models that accept it, including the default model, now use the provider's default temperature instead of 0.1.

### Fixed

- Privacy: on PostgreSQL, values from your queries, such as email addresses, could appear in the report, the export and the text sent to the AI provider. New analyses keep only the structure of the query plan. Findings saved before this version still hold these values in the database: delete those sessions, or let Session Retention remove them. To clean an existing report file, use Regenerate Reports.
- Privacy: secrets saved as a name and a value in separate fields, such as webhook headers and API parameters, are now masked in recorded form data. This includes webhooks saved through the REST API, `set_value` and bulk updates of webhook header values.
- Privacy: OAuth access tokens and authorization codes are now masked in recorded SQL and in the recorded names of loaded documents, because Frappe names those rows by the secret itself. Webhook header values are now also masked in the change history that Frappe writes when a Webhook is saved. Sessions analyzed before this version can still hold these values: delete those sessions, or let Session Retention remove them.
- Security: the title of a session is shown as plain text in the "Profiler started" message.
- Security: the AI fix safety check now blocks a database schema change that is split over several strings. A saved answer that contains one is withheld with the usual notice.
- Very large call trees are shown in the report again. Long query text is shortened first, then the query entries are left out of the tree. If it is still too large, only the slowest functions are kept, and a warning and a note in the Hot frames section say how many of the total are kept. The full tree is attached to the session as a file when the file can be saved, and the JSON export holds the same shortened tree. For sessions analyzed before this version, the report names the attached file instead.
- Two long queries that start with the same 500 characters no longer share one EXPLAIN result, and a failed EXPLAIN is no longer reused by later analyses. An analysis can now run more EXPLAINs, for long queries that differ only near the end.
- The report now shows the real number of waiting background jobs. It always showed 0, so Background Queue Backlog was never reported. When the queue Redis does not answer, each read gives up after about half a second, not without limit. A recorded request or job reads it twice, so it waits about one second longer. Behind Redis Sentinel, each node that does not answer can add its own half second to each read.
- Infrastructure limits set with `bench set-config` without `-p` now work. A value that is not a number is ignored and written to the log, also for the recording limits and the EXPLAIN cache time.
- Creating several new documents in a loop is no longer reported as fetching the same document again and again.
- Line profiling now shows times for methods that a class inherits, says in the report when a run has partial data because it reached its time limit, and keeps the findings of functions that share a name. A function that you pick through two classes is reported once, under the first pick. If the partial mark cannot be saved, this is written to the log. The time limit can stop line tracing only on Python 3.12 or newer. On Python 3.10 and 3.11 tracing runs to the end of the request, so the run is not marked as partial.
- The line profiling hint now also appears on findings from save and submit actions, and it is no longer taken from a file of the same name in another folder. The comparison of two runs shows its line numbers and times.
- A request or job that ended early could leave the Python profiler running, which slowed later requests on the same worker and left them without a call tree. The profiler is now stopped.
- When a page closes with more browser timings than the browser will send at once, Optimus now sends the page vitals and the newest timings. It posts the older ones separately, and the browser can drop that request while the page closes.
- Stopping or force stopping a line profiling run, or the end of background job capture, no longer throws away unsaved edits on the session form. The line profiling picker now stays open when a run cannot start, so your picks are kept.

## [0.12.197] - 2026-12-29

### Fixed

- Sensitive Form / Header Keys entries now match whatever case they are typed in, as the setting already promised. An entry with a capital letter, such as `X-Customer-Id`, never matched, so that header, form or URL value was recorded in clear text.
- A recording cap set with `bench set-config` without `-p` is stored as a string, such as "500". `optimus_max_recordings_per_session` then failed every profiled request, so no recording was kept, and `optimus_inline_analyze_limit` made Stop fail after the session was already marked Stopping on a site with the scheduler disabled. Both are now read as numbers.
- The AI fix safety check now blocks more ways of bypassing permissions: `ignore_permissions` passed positionally to `insert`, `save` or `delete` on any document, and `flags.ignore_permissions` set through a subscript, `update`, `setattr`, an annotated or tuple assignment, or a `flags` variable.
- The AI fix safety check now blocks a module-level dict used as a cache, and `lru_cache` imported under another name or applied as a call. Both share data across sites.
- The AI fix safety check now reports a removed permission check even when another check with different arguments is still nearby, when the check is weakened, for example from `write` to `read`, or when it is left only in a comment.
- A recording cap in site config that is negative, zero or not a number now falls back to the default instead of dropping every recording or refusing every inline analysis.
- Text that looks like JSON but is cut off or malformed is now also checked against Sensitive Form / Header Keys in any case.

## [0.12.196] - 2026-12-29

### Fixed

- The Optimus Session form no longer offers Retry Line Profiling Analyze on runs that cannot be retried: runs that have used all four attempts, runs whose captured data is gone (a recording that expired and was cleaned up), and failed runs in a session that is at Line Profiling: Max Runs per Session. Before, every click on them was refused or failed again. The form says how many runs cannot be retried and why, and the note goes away when you open another session.
- A direct retry of a run whose captured data is gone, or that has no attempts left, is now refused with a message to record a new pass, and the refusal no longer uses up the retry rate limit. A run still being analyzed attaches to that analysis as before. If the check cannot reach Redis, the form still loads and keeps offering Retry, and the server checks again when you click.

## [0.12.195] - 2026-12-29

### Fixed

- Failed line profiling runs no longer count toward Line Profiling: Max Runs per Session, for manual runs and for auto-arm. Before, a few failed or expired runs could lock line profiling on a session for good, since runs cannot be deleted. A retried failed run counts again, so Retry on a failed run is refused while the session is at the limit.
- Failed runs stay on the session and have no limit of their own. This is a deliberate choice: a second limit on them would bring the permanent lock back, and starting a run is already limited to 10 a minute per user.
- The Max Runs per Session description and the README now say that failed runs do not count.
- The refusal message now gives the limit and says how to continue: record a new session, or raise the limit in Optimus Settings.

## [0.12.194] - 2026-12-22

### Fixed

- The Optimus Session form again says how many findings were not sent to the AI because Optimus gives its own advice for them, and how many were left out because their type is listed under Excluded finding types. The counts were still recorded on every run, but nothing showed them since AI refresh moved to the background. They now appear in the AI refresh banner, for the automatic run after analysis as well as for a manual refresh.

## [0.12.193] - 2026-12-21

### Changed
- The floating profiler pill is now shown to System Managers (and Administrator) only.
  Users who only have the Optimus User role no longer see it. The profiler API itself
  is unchanged and still accepts the Optimus User role.

## [0.12.192] - 2026-12-20

### Changed
- The app logo shown on the Frappe Apps screen is now the Optimus icon instead of
  the Aerele logo (`optimus/public/images/optimus_logo.png`).

## [0.12.191] - 2026-12-12

### Changed

- Optimus Settings no longer prints every field description under its field. Each field now has a small info icon next to its label, and clicking it shows the description, the same way ERPNext's settings pages do. This makes the long settings page much shorter. The Tracked Apps table has the same icon. The text of the descriptions is unchanged. The section intro paragraphs that only repeated those descriptions (Skip Rules, Capture Capacity, Display Filters, Analyzer Thresholds, Severity Thresholds and Line Profiling Defaults) are removed; the one fact only the Skip Rules paragraph had, that the profiler's own admin endpoints are always skipped, is now in the request paths description. The Redaction, Sensitivity Profile, AI Fix Suggestions and Privacy & Operations paragraphs are removed as well: the Profile field's description now says that choosing a preset updates all the other fields and lists the retention of each preset, and the Enable AI and Send raw values descriptions already carry the consent and privacy warnings. Only the two Apps paragraphs stay, cut to about two lines each. On Frappe 15 the icon is not available, so the descriptions keep showing under the fields as before.

## [0.12.190] - 2026-11-29

### Fixed

- In the report's "Where the time went" section, the HIGH and BG JOB label no longer sits on top of the bar, where it hid the end of long bars. The bar is now a slim, fixed-width progress bar (200px) and the label has its own column between the bar and the time, so long action names are no longer cut off. Just above the mobile breakpoint, where the fixed columns would otherwise squeeze the name, the bar track narrows so long names keep enough room there as well.

## [0.12.189] - 2026-11-29

### Fixed

- On the Optimus Session form, the header badge no longer says "Ready" while a line profiling run is still going. It now reads "Line profile analyzing" (or "Line profile recording") in grey, matching the run row and the floating pill, and goes back to "Ready" when the run finishes. The "Stop Line Profiling Run" button and the "could not include N function(s)" and "no line profiling run was started" notices are no longer yellow.

## [0.12.188] - 2026-11-29

### Fixed

- In the report's "Queries per action" table the function name is now shown under the callsite path instead of in its own narrow column, where long names were cut off with "...". Long names wrap, so they are always readable in full.

## [0.12.187] - 2026-11-29

### Fixed

- Findings that flag a system condition rather than a specific line of code (worker memory pressure, a hot frame repeated across several actions and similar) are no longer hidden from the report. Because they have no source location they were being dropped, so the "Issues found" count could be lower than the number of findings on the session, and a session whose most serious finding was one of these could show nothing to fix and a Top Severity of "None". They now appear in the Observations section and are counted in the total and the severity breakdown. Regenerating a report picks up the restored count; the session list's Top Severity updates the next time the session is analyzed. Findings that point at your own code are unchanged: one with no source line is still left out, since there is nothing there to open.

---

## [0.12.186] - 2026-11-18

### Fixed

- With two Desk tabs open, starting a new recording in one tab no longer leaves the other tab's pill on "Report ready" for the previous session, where a click opened the old report instead of stopping the new recording. When you return to that tab, the pill now switches to the new recording once the tracked session has finished, and Stop then stops the new one. This also covers a tab left on a line profiling run whose capture already ended. A session that is still being analyzed keeps its pill until it is done.

---

## [0.12.185] - 2026-11-17

### Fixed

- Line profiling no longer stops capturing 10 minutes after Start while the flow is still being reproduced. The run's active flag is now refreshed on every profiled request or background job, the same way a normal recording keeps its session alive, so it only expires after 10 minutes with no profiled traffic.
- The janitor no longer ends a live line profiling run once it is 11 minutes old, which stopped its capture mid-flow and analyzed only the lines captured so far. It now only expires a Recording run whose active flag has expired or moved to another run, or one that started more than two hours ago: that run is stopped even while its traffic continues, so a run nobody stopped is not profiled forever. Live runs no longer count toward the 100 runs the janitor checks in one pass.
- Stopping a line profiling run retries, with a short pause, when a profiled request refreshes the active flag at the same moment, so Stop still ends the capture. A failed refresh is logged as a renewal failure and no longer as a failed start. If the flag keeps changing it is logged instead of being skipped silently.

---

## [0.12.181] - 2026-11-07

### Fixed

- A request whose form data is nested thousands of levels deep (or whose JSON text field is) is now redacted: the over-deep part is replaced by `<REDACTED:nested too deep>`, so the secret inside is never stored, and the report no longer fails to render. Before, the nesting crashed the redaction, the form data was kept as sent, and the report broke on it. Normal requests, nested up to 100 levels, are unchanged. The report shows how many values were omitted this way ("N request values were omitted at capture...").
- If redaction of a request's form data or headers fails for any other reason, the recording now holds `<REDACTED:redaction failed>` in their place instead of the raw values, and one line naming only the field and the error class is logged at error level, once per process.
- Request data that refers to itself, or shares the same sub-part so many times that walking it would take forever, no longer hangs the request: the repeated part is replaced by `<REDACTED:circular>` or, past 100,000 containers, `<REDACTED:too large>`. Sets, `dict.keys()` and `dict.items()` are redacted like lists and dicts; bytes, `dict.values()` and any other object are replaced by `<REDACTED:unsupported type>` instead of being kept as is.
- A text field that looks like JSON but cannot be read (cut off or malformed) and names a sensitive key is now replaced by `<REDACTED:unreadable json>` instead of being kept. A text that starts with `{` or `[` is checked for a quoted key such as `"password"` or `"x-api-key"` wherever it appears (for example `[1, {"password": "x"} trailing`), and for a sensitive word anywhere when it opens like JSON (`{"`, `[{`, `[[`); other text, such as `[INFO] token refreshed`, is kept. A JSON text with a repeated key no longer comes back unchanged when the last copy was already masked. Each attempt to read a JSON text now counts against the same 100,000 budget, and text that cannot be JSON is not parsed, so a form full of tiny `{x` strings no longer holds the request.
- A request whose `action` or `method` is not text (for example `{"action": 5}`) no longer breaks the actions table or the step labels.
- A request whose `cmd` is not text (for example `{"cmd": 5}` in a JSON body) no longer writes an Error Log entry for every request, is no longer skipped from profiling, and no longer breaks the actions table. Recordings already stored with such a value are read as having no `cmd`.
- The "Generated" time of a report and the time on an AI fix now show in the site's time zone instead of UTC or the server's own zone. Times already stored are unchanged and are converted when shown.
- A redundant-call check no longer fails on an argument nested past the recursion limit; that entry is skipped and counted.
- Not covered: call-tree depth limits, and the SQL redaction paths, are unchanged.

### Action needed

- Recordings captured before this version are not cleaned. Their form data and headers were stored as sent, so a payload that was nested too deep is still in Redis and in any saved session until it expires or is deleted. The report cuts deep nesting when it is built, but the analysis step, the doc-event view and direct reads of a stored recording still see the stored data. To remove them, delete the old Optimus Sessions and let Redis recordings expire, or clear them from Redis.

---

## [0.12.180] - 2026-11-07

### Fixed

- Automatic line profiling now skips a function it cannot read, or one longer than 5,000 lines, instead of giving up on the whole run. It also takes the 100 slowest functions when more than 100 qualify, instead of refusing, and skips a function that would push the run over the source size limits, or that comes from an app that is not installed. The skipped functions are named by their full dotted path with the reason for each: a short summary in an alert when the run starts, and the complete list in a collapsible notice on the session form, which stays after the alert is gone. A function whose code fails to load, or whose captured source does not validate, is skipped too instead of stopping the run, and the reason shown is fixed text, never the raw error. When nothing at all could be captured, no run starts: one line with the first reasons is written to the log and the form shows a notice listing every function and why. A function you pick yourself is still refused with a message naming it. The 5,000-line limit now also applies to functions you pick yourself: a longer one is refused with that reason, where before it was accepted up to the 100,000-line run limit. Nothing to run on upgrade.

---

## [0.12.179] - 2026-11-07

### Fixed

- A session whose analysis failed now says why on its form: the error type and where the details are logged (the Error Log entry titled "optimus ai analyze"). Users who can retry also see to use Retry Analyze; others are told to ask the session owner, and only a System Manager is pointed to the Error Log. A long error type wraps inside the notice on a narrow screen. Before, the form only said Failed.
- A line profiling pass left recording past its time window is now analyzed with the lines it captured, as if you had pressed Stop, instead of being failed with its samples deleted. If that cannot be done right away (the session is busy, an AI refresh is running, or the sample count cannot be read), it is tried again on each check for up to an hour; after that (counted from when the run started), or at once when the user lost access or the retry limit is reached, the run is marked Failed with a message that its analysis could not start, and its samples stay so that Retry can use them while they are kept (up to 24 hours). Each give-up and each unreadable sample count is written once to the optimus log. A run that captured nothing still fails as before.
- Picking the same function twice (an alias, or a doubled app prefix) now profiles it once. Different functions that cannot be profiled each keep their own reason.
- Line profiling picker paths are now read correctly when a bench is installed under a folder named `apps`, or when a library is loaded from `site-packages`.
- More of the pill, the start dialog, the first-visit notice and the session form can now be translated: messages built from pieces (framework frame count, auto-expanded functions, runs in progress, pop-up errors) are whole sentences with placeholders, and the session list shows translated status labels.

### Not covered

- Failure texts written by older versions are shown as stored (English). The stale-analysis, unsaved-snapshot and inline-cap texts are translated on the form.
- The picker's "nothing to pick" hints, written by the server, and the default session titles (for example "Profiling session") are still English.
- A failed analysis on a session that predates this version shows no reason until it is retried and fails again.

---

## [0.12.178] - 2026-11-07

### Fixed

- Page-load timings are no longer lost. First Contentful Paint, the early Largest Contentful Paint and navigation timing were dropped because the browser ignored our request for timings recorded before the script loaded. Each page load now reports once, under the page's own address, instead of being split across two rows when Desk changes the URL during load.
- A malformed frontend timing (text or an oversized number where a number belongs) is now ignored. Before, it could hide the whole Frontend section or make the report fail to render.
- A timing that is negative or absurdly large (over ten minutes, or a size over 2 GB) is now ignored instead of becoming a false slow-page finding, and a bad row can no longer blank a good value from the same page. The report counts the ignored rows and says when no page-load timings were captured. One bad row in a batch no longer rejects the other rows, and a single oversized entry is dropped.
- On a phone the Frontend tiles stack and its two tables scroll inside their own box instead of widening the page. A burst of layout shifts can no longer push out the page's first paint, and finding a recording already running no longer discards buffered request timings.
- Timings from a page that was loaded before you pressed Record are no longer added to the session, and neither are request timings left over from earlier. The Frontend section now says so: to include a page's load, reload it while recording.

### Not covered

- Page-load timings are only captured for the load of the page itself; moving between Desk pages afterwards adds none. Largest Contentful Paint needs Firefox 122 or Safari 26.2 and newer, and Cumulative Layout Shift is Chromium-only; those cells stay empty elsewhere.
- Timings are still sent when you press Stop or the page closes. A session that ends by itself does not send them.

---

## [0.12.177] - 2026-11-07

### Fixed

- Secrets in URL query strings and fragments are now masked. A password-reset link, an `api_key`, `token`, `sid` or signed-link `_signature` in the URL no longer shows in a recorded header (the `Referer`), in the browser timing URLs of a report (XHR and page URLs), or in a report's request details. Only the secret value is replaced; the rest of the URL stays readable (`?api_key=<REDACTED>&doctype=User`). The browser URLs are also masked before they are stored. A URL inside a longer text value is masked too, and `user:password@` in a URL becomes `<REDACTED>@`.
- In a URL, these parameter names are always masked: `key`, `signature`, `sig`, `code`, `auth`, `jwt`, `bearer`, `session`, `pin`, `refresh`, `reset_key`, anything ending in `_signature` or `_sig` (`X-Amz-Signature`, `oauth_signature`), `X-Amz-Credential` and `X-Amz-Security-Token`, plus every name that is sensitive as a field (`token`, `password`, `sid`, ...). Names that only contain these words (`item_code`, `code_name`, `session_user`) stay visible. `code`, `session` and the other short names are masked in URLs only, never as form fields or header names.
- Header and field names such as `X-Api-Key`, `api-key`, `X-Session-Id`, `X-Session`, `accessKey`, `privateKey`, `sid`, `Cf-Access-Jwt-Assertion`, `jwt`, `X-Signature`, `X-Hub-Signature-256`, `Stripe-Signature`, `WWW-Authenticate`, `Proxy-Authenticate`, `Authentication` and `Sec-WebSocket-Key` are now treated as sensitive. `Content-Type`, `Accept`, `Origin`, `Referer`, `Host`, `Keep-Alive`, `Sec-Fetch-Site` and `X-Frappe-CMD` stay visible, and the CSRF token stays masked.
- A bare `key` is always masked inside a URL string. In the recorded form data it is masked only on a password reset (`/update-password?key=...`) or a print share link (`/printview?...&key=...`), where it is a credential; on any other request `key` is usually an ordinary field such as a setting name and stays visible.
- The Error Log scrub for AI errors also masks secret query values in any URL it finds in a record.
- A secret in a list filter is masked too: a row such as `["User", "password", "=", "..."]` in the filters of a request or of a URL has its value replaced when the field name is sensitive. Punctuation after a URL in running text (`).,;`, a closing quote or bracket) is kept.
- Not covered: a secret inside a URL path (for example `/reset/<token>`), a name written with look-alike characters (homoglyphs), and a `key=value` pair in free text that is not inside a URL cannot be detected and are shown as is. OAuth `state` is not masked (`code` now is, in URLs). Sessions recorded before this version keep their raw URLs in the stored session data (the Desk form and the exported JSON); their reports and the AI Steps text show them masked, so delete a session that profiled a reset or API-key link. A URL longer than 8 KiB loses its whole query part (`?<query omitted>`).
- Masking a URL is now linear in its length. A guest could send a long run of text ending in `@` (a form value, the `Referer` header or a browser timing URL) and keep a worker busy for many seconds. A URL over 8 KiB is no longer scanned past its first 8 KiB, and user info (`user:pass@`) stops at a space.
- A secret inside a URL that is itself the value of a parameter is masked too, whether it is percent-encoded or not: `/login?redirect-to=%2Fupdate-password%3Fkey%3D...`, `?next=/a?token=...` and a second `?`. The rest of the URL stays readable. A value nested more than four levels deep is masked whole.
- Header names that end in `-Key` (`Ocp-Apim-Subscription-Key`, `X-Master-Key`, `X-Key`) and names with an `auth` or `bearer` part (`X-Auth`, `Auth`, `X-Bearer`) are masked. `Idempotency-Key` stays visible. This applies to header names only, so a form field called `sort_key` or `auth` is not changed.
- The `code` of an OAuth login callback is masked in the recorded form data.
- If masking the form data or the headers of a recorded request fails, that field is stored as `{"_optimus": "<REDACTION FAILED: omitted>"}` (the other field is still masked) and one ERROR line naming the error class is written to the log. Before, a failure left both fields raw and silent.
- Your own `sensitive_form_keys` are now applied in every place a URL or header is masked (capture, the browser timing store, report context, the frontend analyzer, AI Steps and the AI error scrub). If Optimus Settings cannot be read, one ERROR line is logged and only the built-in names are applied; before, the failure was silent.
- A list is treated as a filter row only when its operator is a real one (`=`, `like`, `in`, ...), and JSON text that is cut short or nested too deeply to parse has the values after secret names masked instead of being kept as it was.

### Action needed

Masking applies as data is recorded and rendered. Rows stored before this version are not rewritten:

- Delete any Optimus Session that profiled a password-reset link, a print share link, an OAuth login or a request with an API key in its URL or headers. Its stored form data and headers keep the raw values (the report and the AI Steps text show them masked).
- Old AI error rows can still hold URLs with secrets. Run `bench --site <site> execute optimus.maintenance.scrub_error_log_secrets --kwargs "{'dry_run': False}"`; to delete them instead, count with `bench --site <site> execute optimus.maintenance.purge_ai_error_logs --kwargs "{'dry_run': True}"`, then run it with `'dry_run': False`. Both lock Error Log while they run, so prefer off-peak hours.
- Rotate any credential that appeared in a stored URL or header, and in a backup taken before this upgrade.

---

## [0.12.175] - 2026-11-07

### Fixed

- Scheduled jobs from any app, and Optimus's own jobs, no longer show up in a session you record. Before, if you were recording while the scheduler queued an hourly job, that job was recorded into your session and analysis waited for it. Jobs queued from inside an Optimus job, or from inside a scheduled job the scheduler started, are left out as well. A job or scheduled job you start yourself from a page (for example Execute on a scheduled job in Desk), and the jobs it starts, are still recorded. A scheduled job counts as started by the scheduler when it is queued with no web request and no running job, so one queued from `bench execute` or the console is left out too.
- A session stuck in Stopping is analyzed again once, even when two schedulers or a manual `bench execute` run the janitor at the same time. A lock wait or deadlock on one stuck session no longer stops the sweep for the others.
- The daily Redis cleanup no longer retries the same failing sessions every run. It starts from a different place each day, skips a session that raises and carries on, and writes one log line with the number it could not clean.

### Not covered

- Two workers can still receive the same analyze job twice if the queue itself delivers it twice; that is a separate follow-up.

---

## [0.12.174] - 2026-11-07

### Fixed

- Missing-index suggestions now read each table's structure and row count once per analysis instead of once per query. A session with 200 query shapes on one table used to send about 1,800 statements to the database for this; it now sends about 10 (rough figures; they depend on the queries).
- A column whose distinct-value count times out is no longer tried again for every query on that table, which could add minutes to an analysis. Only errors that would repeat are remembered; a lost connection or lock wait is tried again.
- Index suggestions no longer write an "optimizer failure" Error Log entry for a column named after an SQL reserved word (such as `read`), including when the table reads are not cached. The report now says "N query shape(s) use a column name MariaDB rejects unquoted, such as `read`; their cardinality was not checked", instead of blaming the SQL parser.
- Index suggestions now stop after 2 minutes (or sooner if the whole analysis is near its 20-minute limit), check the slowest queries first, and say in the report how many queries were not checked. The Error Log also gets a line when this limit stops the check.
- A one-off statement timeout while reading a table's structure is no longer remembered for the rest of the analysis; only the distinct-value count remembers a timeout.
- A syntax error from the distinct-value count that does not look like a reserved word is now written to the log once, so a parser bug does not go unseen.

---

## [0.12.173] - 2026-11-07

### Fixed

- The Profiler pill now notices within a minute when a session ended by itself (10 minutes without activity, or the per-session request limit). It says so once, in plain words, and analyzes what was captured. Before, the pill kept saying "Recording" until you clicked it. This only applies while the Desk tab is visible; a background tab catches up when you return to it.
- Opening Desk while one of your sessions has already ended by itself now analyzes that session right away, and the pill shows "Analyzing" until it is done, so a new session cannot be started from the pill meanwhile. With the scheduler disabled that analysis runs inside the page-load request.
- The pill is now a real button: you can reach it with Tab, open and stop with Enter or Space, it shows a focus ring, and its tooltip says what a click does ("Start a profiling session", "Stop recording and analyze") instead of a build number. The running timer is no longer read out every second by screen readers.
- A failed start keeps the dialog open with your label, so you can fix the problem and press Start again. Pressing Enter or Ctrl+S twice no longer starts two sessions. Closing the dialog with Escape keeps what you typed for the next time you open it on the same page (kept in this tab only, gone on reload).
- Clicking Stop after another tab has already stopped that session now says what happened, instead of leaving the pill stuck on "Stopping".
- The pill, the start dialog note, the first-visit notice and the line profiling picker now follow the Desk dark theme, Windows high-contrast mode and the reduced-motion setting, and their text meets the contrast minimums. The pill now stays below Desk's pop-up notices, so they are never covered, and below an open dialog's backdrop.
- The "recording stopped after 10 minutes" and "request limit" notices, and the pill's "taking unusually long" notices, can now be translated. Before, they always showed in English.
- The pill now keeps its 12px corner offset on narrow screens, and the first-visit notice keeps a margin from both screen edges at 320px wide.
- Screen readers now hear the pill's state changes (Recording, Stopping, Analyzing, Report ready) once each, without the running timer.
- If the pill cannot stop a session that ended by itself, it now says so and points you to the session, instead of saying it already stopped. If a Stop is not confirmed and the status check fails, the pill no longer waits up to 15 minutes on "Stopping".
- Pressing Escape in a dialog or input no longer dismisses the first-visit notice.

### Not covered

- Line profiling recordings are not checked by the pill; they are still stopped from the session form.
- A session that reaches the request limit keeps showing "Recording" on the pill until it ends; the limit is explained when the session ends.

---

## [0.12.172] - 2026-11-06

### Fixed

- Line profiling now captures the whole function. Before, the function's source was cut at its first blank line, so any timed line after it was missing from the drill-down, a function whose timed lines were all below the cut was shown as "not invoked", and the function's total time was understated, which inflated the severity of Hot Line findings. Some functions also failed to start with a server error. A function you chose whose source cannot be read in full now refuses the run with a message naming the function and the reason; a function added automatically is skipped instead. A source line longer than 20,000 characters, or too many source lines in one run, now shows a clear message instead of a server error. Runs recorded on 0.12.72 to 0.12.141 may be incomplete, so re-record them.

---

## [0.12.171] - 2026-11-07

### Fixed

- A Recorder setting left in cache after the Frappe Recorder was stopped (it lingers for up to 10 minutes), such as a job filter that does not match, "Record SQL" off, or "Profile" on, could fail a recorded background job, lose its queries, or fail the analysis. Optimus now records its own requests and jobs with Frappe's default settings, so that leftover setting no longer changes or breaks an Optimus recording. Your stored Recorder settings are not changed.
- While the Frappe Recorder is actively recording at the same time, Optimus shares that recording and its settings. When that shared recording has SQL recording or call stacks turned off, or its profiler turned on, the report now says how many actions were affected and that some queries or call details are missing. A failure while saving this note no longer loses the recording.
- A request was silently missing from a session when Frappe's Recorder was switched on with a path filter that did not match it. Optimus now starts its own recording for that request.
- The Event Type of every recorded action is now always "HTTP Request" or "Background Job", so saving the analysis no longer fails on any other value.
- Not covered: only verified against Frappe 16; on Frappe 15 Optimus keeps its previous behaviour for the Recorder settings.

### Internal

- If this and the URL/header redaction change both edit `_patch_recorder` and `_profiler_init` in `optimus/__init__.py`, this one lands after it; the two touch different functions and should merge with a small textual conflict at most.

---

## [0.12.170] - 2026-11-06

### Fixed

- A background job now shows as `RQ Job: <method>` in Steps to Reproduce, the AI-drafted steps, the summary and the Actions table in the Desk, instead of `GET <dotted.method.path>` as if it were a page request. The report's own Actions table already showed jobs correctly. A job is also labelled correctly in the text sent to the AI provider when private mode is on.
- Job findings now read "In job <method>, ..." and no longer name the job's own method as the slow part. A job whose method is slow inside a callee now names that callee. A slow job that is mostly SQL or framework time gets a Slow Background Job finding; it can get an AI suggestion like other findings, and you can add it to Excluded finding types to keep it from the AI provider.
- The summary no longer reads "went into In job <method>, ..." for a slow job.
- On a narrow screen the report's per-action table now scrolls sideways inside its own box instead of making the whole page wider, and its column headers (such as Slowest query) are no longer cut off. The table was already too wide on develop.
- Sessions analyzed before this version keep their old labels, steps and findings in the Desk. Their summary changes when the report is regenerated, and an AI Steps refresh uses the new job label. Record the flow again for fully new results.

### Internal

- Removed the unused `finding_inline_html` field from the report's action rows.

---

## [0.12.169] - 2026-11-06

### Security

- Secrets in the SQL a report shows are now hidden in far more shapes. Before, only `column = 'value'` was caught, so a password set by `INSERT ... VALUES (...)` (including the stored password row Frappe writes), a value behind `CAST(...)`, `CASE ... END` (the shape `bulk_update` writes), a function, a hex or negative number, `!=`, `<>`, `BETWEEN`, `REGEXP`, `SIMILAR TO`, or written the other way round (`'value' = password`) appeared in the report as typed. Settings rows keyed by a field name (`api_key`, `client_secret`, webhook and SMS parameters), JSON in version and request-log rows (`"Authorization": "Bearer ..."`) and values shaped like a stored hash or encrypted secret are masked too.
- A statement Optimus cannot read safely (an unterminated quote, a comment that hides a quote, an `INSERT` with no column list) is no longer shown as typed. Every literal in it is masked and the statement stays visible, or the statement is replaced by `[SQL omitted: could not be read safely]` when even its quotes cannot be trusted. EXPLAIN is skipped for such a statement, it is not counted as an exact duplicate of another, and it gets no index suggestion. If the redaction code itself fails, the SQL is omitted instead of stored raw, and one warning naming only the error class is logged per process.
- The default hidden names now also cover card numbers, bank account numbers, IBAN, CVV, session ids, `sessiondata`, `authorization_code`, `salt`, `passkey`, `hmac` and credentials. The plain words `credit`, `card` and `bank` are no longer on the SQL list, so a `tabGL Entry` `credit > 100` filter is no longer masked. Names you add in Optimus Settings now match in any letter case.
- The SQL sent to an AI provider under raw-value consent is stripped for the same names as before and for every new one, so nothing newly reaches the provider.
- A statement longer than 256 KB, with more than 120,000 tokens, or with a long run of unclosed `$tag$` quotes is omitted without being read, so a huge bulk insert cannot slow a request. Identifiers and JSON keys are matched in camelCase too (`accessToken`, `clientSecret`, `secretKey`). Also masked now: `IDENTIFIED BY '...'`, `PASSWORD()` and `AES_*()` arguments, `ARRAY[...]`, `REPLACE(...)`, `CONCAT(...)`, `&&`, `@@`, `MEMBER OF`, `data->>'password'`, and `field IN (...)` settings rows.
- On a statement that goes through the slower path, comments are replaced by one space. The `-- [Optimus: query truncated ...]` note at the end of a cut query is kept. A statement that was cut inside a quote is now omitted instead of shown cut. One existing test (`test_slow_query_full_sql_render`) now ends its long query with a value instead of a comment.
- The default names are exact words and underscore compounds. Spellings such as `secrets`, `mypassword`, `accesstoken`, `pin` and `pan` are not default names: add them under Sensitive SQL Columns in Optimus Settings.
- Text inside a string literal is masked again: `password=...&client_secret=...` form bodies, `?api_key=` and `token=` in a callback URL or an Email Queue message, in any letter case (`PassWord=`) and with hyphens (`Api-Key=`). Only the value after the `=` is replaced, so the rest of the text stays readable.
- Hyphenated and spaced names are matched like underscore names: `X-API-Key`, `X-Auth-Token`, `X-Secret` and `api-key` as a JSON key, a settings key or a quoted column, and `PassWord` written with a capital inside the word. A name you add in Optimus Settings matches in both spellings.
- A PostgreSQL `$$...$$` or `$tag$...$tag$` quote that a long statement cut short is omitted instead of shown as typed. A value that follows `LEFT`, `RIGHT`, `INNER`, `CROSS`, `NATURAL` or `FULL` `JOIN` no longer swallows that word, so the shown SQL and its EXPLAIN keep the join type.
- A last pass masks a stored-hash or encrypted-secret shape (`gAAAAA...`, `$argon2...`, `$2b$...`, `$pbkdf2-...`, `pbkdf2:sha256:...`) wherever it sits in the statement, also inside a longer literal.
- A Settings list that cannot be read now logs one warning (the error class only) and masks the default names; before, the names you added were dropped without a trace. When a report omitted or masked whole at least half of 10 or more statements, one warning with the counts is logged, so a drift to hiding most SQL is visible.
- The stored-key check no longer stalls on a statement of many long keys: it looks at the last word run of a key and remembers each answer.

### Action needed

- Sessions recorded before this version keep their old SQL. Regenerate Reports rewrites only the HTML and PDF report. The Desk form and the exported session JSON keep the values stored when the session was recorded, so delete any session that profiled a login, password change or API key flow. Optimus has no purge command for them.
- The plain words `credit`, `card` and `bank` no longer mask a value. If your sites filter on a column that holds such data, add it under Sensitive SQL Columns in Optimus Settings (for example `credit_card` or `bank_account`, which were never default names either).

---

## [0.12.168] - 2026-11-06

### Fixed

- The per-action table, Steps to Reproduce and the AI-drafted steps now list actions in the order they ran. Before, they followed an internal random id, so a flow could read out of order. Background jobs sit on the same timeline, at the point they started. Sessions analysed before this release keep their old order; record again to get the new order.

---

## [0.12.167] - 2026-11-07

### Internal

- Tests that needed a real Frappe now also run in the Frappe-free CI against small stand-ins: the single-flight flag against a copy of Frappe v16's Redis value API (including its swallowing of connection errors), the health-window query, and the Guest denial of the frontend metrics endpoint. `download_pdf` is now checked to be POST-only.
- CI now fails when a test is skipped without a listed reason (`optimus/tests/ci_skips.py`), so a test can no longer stop running unnoticed. It applies only where Frappe is not installed; bench runs are unchanged. Every integration test module must be in `integration.yml` or on a manual-only list with a reason. The bench-only tests still run manually. No product code changed.

---

## [0.12.164] - 2026-11-07

### Fixed

- Problems that used to be logged below error level (a recording dropped at the session limit, a background job that could not be tracked, an unreadable permission check, line profiling recovery, the retention backlog) now reach the log on production sites, which drop warnings.
- A capture problem that repeats on every request or job now writes one Error Log entry a minute per title and exception type, shared across web and worker processes, instead of one per request. A failing logger can no longer break the request or job it was reporting on. The one-minute window needs Redis; without it each process still limits itself.
- Clearing the cache or migrating no longer resets Optimus's analysis lock, rate limits and error-log windows. `bench clear-cache` also no longer clears `optimus:*` keys (the analyze-inflight lock, AI refresh entries, the schema version). The lock and the other timed keys expire by their own TTL; `optimus:schema_version` has none and is rewritten at every app start. If an analysis is stuck behind a lock that does not expire, delete the key as described in `docs/REDIS-SCHEMA.md`.
- A failed AI store setup no longer fails `install-app`, the patch run or other apps' migrate hooks. It is logged once, and the next migrate retries it. A migrate that changes nothing no longer commits.
- The line profiling status scan, which runs every minute, now has an index on `status`, declared on the DocType so a migrate keeps it. On PostgreSQL, if another table already owns the index name `status`, a table-qualified index is added instead.
- During a rolling update, a web worker and a background worker on different releases no longer crash or overwrite each other's cached settings.
- The retention backlog marker now lasts 25 hours, so it is still there when the daily sweep next runs.

Not covered: index suggestions still log an "optimizer failure" for tables with reserved column names, and Error Log rows written outside request and job hooks (the janitor, install and API calls) are not deduplicated.

### Upgrade note

- Run `bench migrate` after updating: it adds the scan index. Restart the web and worker processes.

---

## [0.12.159] - 2026-11-07

### Fixed

- The README and the Settings help now match the shipped Sensitivity Profiles. Strict keeps sessions for only 1 day (not 90), has no limit on queries per recording or line profiling runs per session, and hides actions under 1 ms; the README rows for those fields, and the note that the profile covers only nine thresholds, were wrong. The Settings intro no longer says Strict "keeps data longer" or Relaxed "prunes faster". The Settings help for "Line Profiling: Max Runs per Session" no longer says old runs are moved to a private file: once a session has that many runs, new runs are refused.
- Setting `optimus_singleflight_max_wait_seconds` to `0` now turns single-flight off, as the README says. Before, `0` was read as "not set" and the 600 second default applied.
- The README, CONTRIBUTING and the renderer notes no longer describe things that were removed or never existed: the Safe report, the PDF button, baseline comparison, the customer-to-partner handoff, `renderer.py` and `recorder.py`. A short "Sharing a report" note says the report holds sensitive data, so redact it yourself before sharing it. The README now says 23 finding types and 11 analyzers, lists the four types it missed, and shows redacted values as `<REDACTED:keyname>`. Not covered: other open pull requests still own some README and Redis schema wording.

### Internal

- New guard tests fail when a README preset row differs from the code, or when the docs mention a removed feature again.
- The API hardening integration checks (`test_api_hardening`) now run in the Integration workflow, and their cleanup now removes the metrics lists they write.

### Upgrade notes

- Run `bench migrate` once so the Optimus Settings form shows the corrected help text.

---

## [0.12.157] - 2026-11-07

### Fixed

- Long requests no longer flood Redis with their Python call tree. Sizes depend on how deep the call stacks are. Examples measured on generated profiles: a 3-second busy request went from 366 KB to 21 KB, a 3-second request recursing 500 deep from 28.6 MB to 249 KB, and one 400 deep from 167 MB to 264 KB. Nothing is lost while a tree is small. A tree larger than 1 MB, or with more than 300,000 stack frames in total, is first shrunk by merging identical neighbouring samples, which loses nothing, and only then thinned to fit (a long wait, such as a slow query, keeps its own place in it); thinning picks a random sample from each stretch of time, so a repeating call pattern keeps its share, and the report says which requests were thinned. This work runs once at the end of a recorded request. It takes about 0.2 seconds for up to 60,000 samples and grows in step with the sample count beyond that (a million samples took 1.6 seconds); analyze rebuilds a stored tree in about 0.2 seconds or less. SQL findings are never affected, though SQL can appear under a parent function in a thinned tree. A tree that cannot fit even thinned is not stored, and the report says it was too large to keep. Trees stored before this version are read as before.
- Optimus reads its settings once per request or job instead of once per recorded database query, and no longer reads them for requests that have no recording session or for background jobs that are not part of one. Recorded timings are no longer inflated by Optimus's own settings reads. The hook's own Redis reads for a request without a session drop from three to one; other Optimus hooks (for example line profiling) still make their own. A settings change still takes effect on the next request; a long-running console session keeps the settings it first read until it is restarted. Nothing changes for users.

---

## [0.12.156] - 2026-11-07

### Fixed

- Optimus Settings now says plainly that turning on AI Fix Suggestions also sends findings, and Steps to Reproduce while the humanized-steps option is on (the default), to your AI provider automatically when a session reaches Ready, up to the automatic-suggestion limit. The text also says that "Send raw values to the AI provider" controls whether raw values are included, and that unticking "Run AI suggestions automatically after profiling" turns automatic sending off. Behaviour is unchanged: automatic sending is still on by default once AI is enabled, and nothing is migrated.

---

## [0.12.153] - 2026-11-06

### Fixed

- Re-queued or retried analysis no longer gets recorded into the session you started next. Before, stopping a session and starting another could make the first one's analysis run count as part of the second.
- A session's Python call trees now survive until it is analyzed. They were kept for only 10 minutes after each request, so a session that stopped by itself (the janitor stops one after 10 minutes without activity) was analyzed with no call trees at all. They, and the other per-request data (infrastructure readings, lock events, browser timings), are now kept for 6 hours. A report whose trees expired says so and names the 6 hour limit. One whose trees were never captured says that instead. SQL findings are never affected. Held in Redis, a session can take 10 MB to 400 MB while it waits (up to 200 requests of 50 KB to 2 MB each); if memory runs short Redis drops the oldest data first, which costs the call trees, not correctness.
- Stop works after the 10-minute idle timeout. Before, it said "No active session" and left the session recording until the janitor stopped it, up to 16 minutes later. It now stops the session that timed out and analyzes it. That includes a bare Stop with no active session: it ends your latest timed-out recording. Stopping an old session from a stale tab never touches the session you are recording in another tab, and a finished session is never reopened.
- The janitor and a Stop click no longer both analyze the same timed-out session.
- Requests and background jobs dropped at the per-session recording limit no longer leave their Frappe Recorder entry in Redis forever, and no longer leave a profiler running on the worker thread. A cleanup that failed part-way keeps its index so the daily sweep can finish it, and the sweep now also removes the entries of sessions without a row and of finished sessions that a late background job left data on.
- The start dialog now says the session stops after 10 minutes without activity, and that recording ends at the per-session request limit.

### Action needed

- Check the Frappe Recorder for old entries. Before this update, requests and background jobs dropped at the per-session recording limit left their full Recorder entry (SQL, form data and headers) in Redis with no expiry, and nothing removes those old entries. Check the size of the `recorder-requests` and `recorder-requests-sparse` Redis hashes by counting the rows in the Recorder page or running `frappe.cache.hlen("recorder-requests")` in `bench console`. If nobody uses the Recorder, clear them from the Recorder page or with `frappe.recorder.delete()` in `bench console`. Entries dropped after this update are removed automatically.

### Upgrade note

- Restart the web and worker processes after updating. Sessions still recording at the time of the update keep the old 10-minute lifetime for the data they already captured, and may lose their Python call trees.

### Internal

- The Redis lifetimes and stale-session limits now live in `optimus/timing.py`, with a test of how they relate.

---

## [0.12.151] - 2026-11-06

### Fixed

- Hot frames under "Your app's code" no longer show 0ms. The table now has a Total time column (the function and the functions it calls, with a recursive function counted once) and a Self time column (the function's own lines), and it is ordered by Self time. Since May 2026 the row time was the self time, which was never recorded, so every row read 0ms.
- Self time is shown only when it adds up to the sampled time of the session. If it is missing or does not add up, the table shows Total only and is ordered by Total.
- The hot-frames tables scroll inside their own box on a phone instead of widening the page. The box keeps a visible scrollbar and shows a "Swipe the table sideways" hint on phones.
- A report that has no Self time recorded shows Total and a "-" for Self, with a note to record the flow again. This applies to every report analyzed before 0.12.151, because their self time was never recorded and cannot be recovered. Their list is ordered by Total, so it may not be the true top 20, and their Total may count a recursive function more than once.
- Total Python Time on the session is now filled in: it is the Python time without the SQL time, taken off action by action and never below zero for an action, so one SQL-heavy action cannot erase the Python time of the others.
- The call tree no longer shows "[self]" rows, and a function that spends time in its own lines shows "self ..." beside its time.
- Repeated Hot Frame findings and the self-time hot path findings can appear again. They are raised only when Self time is recorded and adds up to the sampled time. Some Slow Hot Path findings are now titled as a self-time hot path. Self time is wall-clock, so a function that waits on I/O inside its own lines can still be flagged; the finding says so.

---

## [0.12.150] - 2026-11-06

### Fixed

- Line profiling no longer captures Optimus's own wrapper code when a Frappe function such as `frappe.get_doc` is picked. It now profiles the Frappe function itself. A function typed from Optimus's own code is refused with a visible reason, and a run where every pick is refused now lists each pick with its reason.
- Decorated functions, including `@frappe.whitelist()` ones, now get line-profiling hits. Before, the pick pointed at the decorator's file while the worker profiled the real function, so every line showed 0 hits.
- Optimus's own checks on File inserts, File reads, settings reads and job queueing no longer show up as the user's queries or redundant calls, even when they run inside the user's own code. The hide is fail-safe: an Optimus frame that is not a known entry point and has a developer's code outside it (for example a new wrapper that only forwards the user's call) keeps its query in the report, and the analysis logs an error that names the count, the session and the frame so the wrapper can be registered. A normal session that hides many of its own queries logs nothing above debug. The report footer now says how many queries from Optimus's own code were excluded, so a wrongly hidden query shows.
- A form load, permission check or File insert that only runs Frappe code is no longer hidden as Optimus's own query. One malformed stack frame in a recording is skipped instead of failing the analysis.
- Auto-arming a line-profiling pass after analysis now does nothing, without recording a failure, when none of the recommended functions can be profiled (for example Optimus's own code). The skip is logged at debug with the session. Picking them by hand still shows the reason.
- An app whose name or folder contains "optimus" (for example `acme_optimus` or `myapp/optimus/`) is no longer hidden from the call tree and the line-profiling picker.

### Upgrade notes

- Restart the web server and the workers after updating: the wrappers are installed when the app loads.
- To refresh a report made by an older version, use Regenerate Reports: it re-renders the stored recordings with the new rule. Recording the flow again is only certain to be needed for the repeated-call findings (stored sidecar data) and for stored line-profiling runs. Reports from sessions whose recordings were stored as reduced (degraded) snapshots are not corrected.
- An editable install that is not under the bench's `apps/optimus/` folder or a `site-packages/` or `dist-packages/` folder is not recognised by the path rule.

---

## [0.12.147] - 2026-11-06

### Internal

- The inline-stop "empty session" test now replaces `frappe.db` wholesale with a fake instead of patching an attribute on it, so it passes on a real bench as well as in CI. On a bench `frappe.db` is an unbound LocalProxy, so patching an attribute resolved the unbound `frappe.local` and raised during test setup. No product code changed.

---

## [0.12.143] - 2026-11-06

### Changed

- The popup that appears when a profiling session finishes now shows the session's title, underlined, as a normal Frappe link to the session, on the same line as the message. If a session has no title, the link shows its name (ID). The "Open Session" and "Review and Retry" button is gone, and so is the "Session ID" line. The popup for a failed analysis and for an empty session use the same layout.
- The session events now carry the session title so the popup can show it. The title goes only to the people who already receive these events.
- A long title with no spaces now wraps inside the popup instead of overflowing it sideways.

---

## [0.12.141] - 2026-11-05

### Fixed

- Deleting a session while it is still recording now ends the recording. Before, the recording user kept recording into the deleted session: every request was still captured, the pill showed Recording, and Stop found no session. Its captured requests are dropped too.

---

## [0.12.140] - 2026-11-05

### Fixed

- A line profiling run that is still recording stays on the pill after a page reload. Before, the reloaded pill showed Profiler and the run could only be stopped from the session form. Clicking the pill now stops the run, as it does before a reload.
- The session form no longer counts a recording line profiling run as "Line profiling analyzing…". That run already has its own armed banner.

---

## [0.12.138] - 2026-11-04

### Fixed

- A user with a read-only share of a session no longer sees Regenerate Reports, Retry Analyze or the Line Profiling run, stop and retry buttons, which the server refuses for them. Their notes say to ask the session owner instead.

---

## [0.12.137] - 2026-11-04

### Fixed

- A session that recorded a request path over 140 characters (a long attachment URL, a long document name or any long 404) no longer fails analyze with "Value too big". The action's label and path are cut to 140 characters with a trailing `...`, the size of their Data fields.

---

## [0.12.136] - 2026-11-04

### Fixed

- The recording pill's elapsed time is correct when the browser's time zone differs from the server's. It read the server's naive `started_at` as browser-local time, so a UTC browser on an Asia/Kolkata site showed `-330:-56` instead of `0:04`. The time is now read in the system time zone.

---

## [0.12.135] - 2026-11-01

### Fixed

- Claude CLI: a cut-off reply (`max_tokens` or `model_context_window_exceeded`) is kept as truncated only when nothing else is wrong. The `terminal_reason` and `subtype` gate now runs first, so a cut-off that was also an aborted stream, a refusal or a hook stop is a classified failure and not a suggestion.
- Claude CLI: "Context limit reached" (no HTTP status) is the per-prompt `context` kind and no longer a non-fatal `unknown` that counted toward the failure streak.
- Claude CLI: a 403 whose text says usage, quota or billing (for example "Credit balance is too low") is the fatal `quota` kind and not "session expired". A 403 without such text and every 401 stay `auth`.

---

## [0.12.134] - 2026-11-01

### Fixed

- Claude CLI: the npm install (`@anthropic-ai/claude-code`, whose `bin/claude.exe` the `claude` link resolves to) is accepted again. It was refused as "not the native install" although the docs promised npm worked. A `claude.exe` is accepted only inside `claude-code/bin/`, next to the existing `cli.js` and native `versions/<semver>` shapes and still has to pass the ownership and permission check.
- Claude CLI: a reply that did not end normally is never returned as a suggestion. `read_reply` now needs a `subtype` of `success` and a `terminal_reason` of `completed` (or none): a refusal (`stop_reason` or `terminal_reason`), an aborted stream or tool run, a hook stop and any other ending become a classified failure even when `is_error` is false. A reply that ran into the context window (`model_context_window_exceeded`) is kept and marked cut off.
- Claude CLI: failures are classified from `api_error_status`, then `terminal_reason`, then the message text. The usage-limit text set is wider (reached or hit your ... limit, out of (extra) usage, credit balance, spend limit, billing, account on hold) and is the fatal `quota` kind, so a bulk on an exhausted plan stops at the first call. A 429 without such text is the non-fatal `rate_limited`; a 413 or "prompt too long" is the per-prompt `context` kind and a refusal is `refused`, so one oversize or declined prompt no longer stops the whole bulk. A plain 400 stays `config`. The unreachable top-level `error` / `api_retry` branch is removed.
- Claude CLI: the failure log line carries the specific cause (`detail=`), the HTTP `status=` and a `terminal=` reason from a fixed list, so the first real run is diagnosable. The result text and any account detail are never logged.
- Claude CLI: `optimus_claude_cli_model` accepts a context suffix (`sonnet[1m]`) and a value that is dropped (malformed, the placeholder `claude` or not text) now logs a fixed `model_alias_ignored` line instead of silently using Claude's default.

### Changed

- `_call_local_cli` runs the backend the validated provider names (`backend_key`) instead of re-reading the cached settings, so a Settings switch in the window between the check and the exec cannot run the other CLI.
- Claude has a tested range (2.1.312 to 2.1.316) and Connect warns outside it, as for Codex. The two Codex-worded strings in the shared shell moved to backend data (`reworded_status_text`) and a backend method (`untested_version_message`).
- `backend` is now required by `_cli_missing_text`, `_login_failure`, `_login_failure_text` and the real-login `_cli_sandbox` and `display` by `_out_of_time`, so a forgotten argument can no longer silently use Codex. Dead code removed (`_sign_in_hint`, the unreachable envelope branch in `ClaudeBackend.classify`, the Claude-only known failures that were never stderr-derived).
- `NODE_EXTRA_CA_CERTS` reaches the CLI child (both backends), so a developer behind a TLS-inspecting proxy no longer gets a bare network error.
- The AI-not-ready message uses generic wording when the saved Subscription CLI is unknown or unreadable, instead of naming Codex.
- Optimus Settings: changing the Subscription CLI clears the stored Connect status of the previous CLI.

### Residual risks (Claude), additions

- Admin-managed (policy) settings, such as `/etc/claude-code/managed-settings.json`, still apply under `--safe-mode` and `--restricted`.
- Linux only: the login is the plaintext `~/.claude/.credentials.json`. On macOS (Keychain) from the scratch `HOME` it is untested and may read as signed out.
- The telemetry environment switches (`DISABLE_TELEMETRY`, `DISABLE_AUTOUPDATER`, `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC`) are set but that they take effect is unproven. `sessions/` and the separate `~/.claude/.claude.json` global config are state the CLI keeps updating.
- Docs corrected: Claude serialises its own token refresh (a cross-process lock), so the "can sign your terminal out" wording is softened; for Claude `--restricted` confines the file tools to the working directory, so "reads any file by absolute path" is Codex-specific.

### Tests

- `test_ai_claude_cli.py`: the real `claude.exe` npm layout (and look-alikes refused), 403/429/413/400 and each usage-text variant, `terminal_reason` classification, refusal and `aborted_*` replies with `is_error` false, the cut-off replies, the log line (specific label, status, terminal, no result text), the alias suffix and `model_alias_ignored`, backend threading, the Claude tested range, generic wording for an unknown choice, the status check with unreadable settings, the login probe `OSError`, `_out_of_time` naming and the JS status clearing.

---

## [0.12.133] - 2026-11-01

### Added

- A second subscription backend: **Claude CLI** (Anthropic's `claude`), picked with the Subscription CLI field (`ai_subscription_cli`, now "Codex CLI" or "Claude CLI") when Connection = Subscription. It mirrors the Codex backend: it uses your REAL terminal login in `~/.claude`, Optimus keeps no token and never logs in for you and Connect is only a read-only `claude auth status`. Connected means a Claude subscription login (`authMethod` `claude.ai`); an API-key login is refused with a pointer to Connection = API Key. Same gate as Codex (`developer_mode` and `optimus_allow_subscription_cli`), off by default and for personal use on your own developer machine only (Anthropic's terms restrict automated use of a consumer subscription).
- The Claude run is `claude -p --output-format json --tools "" --strict-mcp-config --safe-mode --restricted --no-session-persistence --permission-prompts none` with the prompt on stdin: no tools, no MCP, no CLAUDE.md, skills, plugins or hooks (`--safe-mode`, so the Claude counterpart of the Codex skills leak is closed), no settings files (`--restricted`, so an `apiKeyHelper` or `env` block cannot swap the login) and no session transcript. Never `--bare`, a bypass permission mode or `--max-budget-usd`. No `--model` is passed by default (Claude's own default model); set `optimus_claude_cli_model` in the site config to an alias such as `sonnet` to choose one.
- The child gets `CLAUDE_CONFIG_DIR` = your `~/.claude` for the status check and the run only, a scratch `HOME`, no `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` or `CLAUDE_CODE_OAUTH_TOKEN` and `DISABLE_TELEMETRY`, `DISABLE_AUTOUPDATER` and `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` set to 1.
- Claude reports failures inside its JSON result, often with exit code 0. The reply reader fails closed: a result with `is_error`, non-JSON output, a cut-off envelope or no `result` text is a classified error (auth, quota, not found, bad request, transport), never a suggestion and never raw stdout. A usage-limit reply is the fatal `quota` kind, so a bulk run stops cleanly and the 10-finding bulk cap applies to Claude too. Connect and the logs carry no email, organisation or plan and the diagnostic prefix is `claude cli:`.

### Changed

- The generic CLI shell (`_call_local_cli`) now runs through a small `_CliBackend` seam (`_CodexBackend`, `_ClaudeBackend`): the login check, argv, reply reader, error classifier and copy differ per CLI, everything else is shared. The Codex backend behaves as before. `_exec_cli_once` returns a `_CliRun` and a backend may raise a classified error from its reply reader whatever the exit code.
- The AI-not-ready message and the Connect button name the selected CLI. The provider identity now carries a `backend` key, so changing Subscription CLI stops queued jobs as "configuration changed" and the settings snapshot reads `ai_subscription_cli` (a never-saved field means Codex on both sides).

### Residual risks (Claude)

- `~/.claude` is shared with your own terminal claude. Claude serialises its own token refresh with a cross-process lock, so a clash is handled by Claude (if you are ever signed out, sign in again with `claude`). Claude has no known refresh-race text, so unlike Codex a failed refresh is not retried. A bulk run spends your own plan usage.
- The CLI still updates its own state under `~/.claude` (`.claude.json`, backups, the plugin store). `--no-session-persistence` writes no transcript. Checked on claude 2.1.316 with a call refused as not logged in; whether `history.jsonl` gets a line from a real prompt and that the subscription login survives `--safe-mode --restricted` end to end, are not verified without one billed call.
- A global `~/.claude/CLAUDE.md`, your skills, plugins and hooks are not read (`--safe-mode`). The isolation rests on the installed claude honouring `--tools ""`, `--safe-mode` and `--restricted`; re-check it before moving to a newer claude. Unlike Codex, the agent has no tool and `--restricted` confines Claude's file tools to the working directory. See SECURITY.md.

### Tests

- New `optimus/tests/test_ai_claude_cli.py` with a fake `claude` script: the discriminator and staleness identity (including the SELECT placeholder and bound-value count and a never-saved field), native and npm install checks, the real-login environment, the exact argv, the status check (PII free, memoized for 30 seconds, missing `~/.claude` is signed out), fail-closed reply parsing, `is_error` with exit 0 or 1, SIGTERM, no features probe, no credential file touched and the bulk cap.

---

## [0.12.132] - 2026-11-01

### Changed (behaviour change, read before upgrading)

- The Codex subscription backend (Connection = Subscription, Codex CLI) now uses your REAL terminal login in `~/.codex` instead of a separate sign-in that Optimus kept in `<site>/private/optimus-codex`. Optimus keeps no token of its own, never logs in for you and Connect is only a read-only `codex login status` check of your login. The earlier guarantee "your own ~/.codex is never read, copied or written" no longer holds: the codex child runs with `CODEX_HOME` set to your `~/.codex`, so a prompt injection that gets past the tool list can read or replace that sign-in. The child still gets a private scratch `HOME` and `TMPDIR` (your real home is not exposed through `HOME` or relative paths; a read-only agent can still read files the bench user can read by absolute path, and `~/.codex` also holds `config.toml` with possible MCP tokens, `sessions/` and `history.jsonl`), `--sandbox read-only --ephemeral` and every other isolation flag unchanged. Only the `codex login status` check and the `exec` see your `~/.codex`; the `features list` and `--version` probes get an empty scratch `CODEX_HOME`, so your `config.toml` cannot change the computed tool isolation.
- Sign in with plain `codex login` in your own terminal. Every "not signed in" and Connect message now says that, instead of `CODEX_HOME=<site>/private/optimus-codex codex login`.
- Accepted risks, now documented in SECURITY.md and docs/AI-FIXING.md: your login is shared with your own terminal codex, so a run can rarely clash with it on the in-place token refresh and sign your terminal session out (sign in again with `codex login`; the existing single retry of a lost refresh race is kept) and a bulk run spends your own plan usage and can use it up for a while.
- Bulk runs are now bounded in subscription mode: the findings per run are capped at `SUBSCRIPTION_BULK_MAX_FINDINGS` (10) and a cap of 0 ("all") or any larger value becomes that maximum. This covers manual refresh, Regenerate all and the automatic run after analyze (**Maximum findings per AI refresh** and **Max auto-suggested findings per session**; their descriptions and docs/AI-REFRESH.md now say so). A run resumed from before the upgrade keeps the cap it was stored with. API-key providers keep their configured cap. A codex usage-limit reply was already a fatal `quota` error and still stops a bulk run cleanly.
- The `ai_connection_type`, `ai_subscription_cli` and `ai_cli_path` field descriptions, SECURITY.md and docs/AI-FIXING.md no longer describe the Optimus-owned Codex home.

### Fixed (review wave)

- A first run with no `~/.codex` (or a file there) is now "not signed in" with the plain `codex login` hint, not a transient "try again" error: the check answers without starting codex, and codex's own `CODEX_HOME points to ... does not exist` / `is not a directory` text is recognised as a sign-out too. A bench user with no home directory gets a clear configuration error instead.
- Your Codex skills no longer reach the model: the exec passes `-c skills.include_instructions=false` (codex otherwise lists every skill in `~/.codex/skills` in the prompt, even with `--ignore-user-config`). A global `~/.codex/AGENTS.md` still does: no codex flag disables it (checked on 0.166). This is an accepted, documented risk (SECURITY.md, docs/AI-FIXING.md); keep private text out of that file on a bench that uses this mode. A test renders the prompt with `codex debug prompt-input` (skipped without codex) and fails if a private skill appears.
- Optimus uses the bench user's `~/.codex` and ignores a `CODEX_HOME` exported in a terminal or service; the worker's `HOME` may differ from your shell's. docs/AI-FIXING.md troubleshooting explains it, and a signed-out check now logs the fixed label `codex_dir_missing` or `codex_dir_present`.

### Removed

- The dedicated-home code (`_ensure_codex_home`, `_codex_home_path`, `_codex_login_command` and the `with_auth` plumbing and the dedicated-home branch in `_cli_sandbox` and `_build_cli_env`; `_build_cli_env` now just takes the `codex_home` it is given, and `_cli_sandbox(real_login=True)` passes the real `~/.codex`).

### Migration

- New patch `optimus.patches.v0_12_128.remove_dedicated_codex_home` deletes an existing `<site>/private/optimus-codex` folder on migrate (it holds a live refresh token and is orphaned now), printing one line. If it cannot delete the folder it prints a warning with the path and the migrate goes on; delete the folder by hand. The token is only deleted locally and is not revoked on the server: to revoke it, run `CODEX_HOME=<that folder> codex logout` before you migrate, and if a backup or snapshot holds that folder, sign those sessions out from your ChatGPT account. Both patch messages now say so. If you had signed in only to that folder, run `codex login` in your terminal afterwards.

### Tests

- The dedicated-home tests in `test_ai_subscription_cli.py` are rewritten to the real-login behaviour (CODEX_HOME is `~/.codex`, HOME is a private scratch dir, no credential file is opened, copied or written, `<site>/private/optimus-codex` is never created or read, the refresh-race retry still fires, messages say plain `codex login`, status stays free of account details). New tests cover the migrate patch and the bulk batch cap.

---

## [0.12.131] - 2026-10-31

### Fixed

- The Slow Query finding card now shows the complete query again, labelled "Full SQL, sensitive values hidden". This reverses the earlier removal of the query block from finding cards (v0.7.x); only Slow Query cards get it, other types keep their SQL in the queries tables. Statements over 2,000 characters sit in a collapsed block with a character count and are keyboard-scrollable.
- The slowest-queries table and the Slow Query card are no longer clipped when exported to PDF or printed; a long card may break across pages.
- Statements larger than 200,000 characters are stored up to that size with a visible "query truncated at N of M characters" note, which the label also mentions, and the cut is logged. A quoted value left open by the cut is dropped.
- The card's SQL is redacted after the index advice is built, one finding at a time; if redaction fails for a finding its SQL is left out rather than shown.

---

## [0.12.130] - 2026-10-31

### Changed

- The phone number in the report header is now plain text instead of a clickable `tel:` link. The website, email and social links are unchanged.

## [0.12.129] - 2026-10-31

### Changed

- Removed the "Tables written to this session" line from the "Time spent per database table" section. The table itself, including its Reads and Writes columns, is unchanged.

## [0.12.128] - 2026-10-31

### Fixed

- The "#" column of the Server Resource table now starts at 1 and shows the same number the Actions table gives that action. Before, it showed a 0-based index, so it started at 0 and did not line up with the Actions table. Actions with no resource snapshot are still left out, so the numbers can skip. Framework actions show as "fw 1", "fw 2" to match the collapsed framework table, and the framework table now prints the same "fw " prefix in its own "#" column. An action hidden by Min Action Duration shows "-" with a tooltip saying so, and when Min Action Duration hides every action no numbers are invented.

---

## [0.12.127] - 2026-10-31

### Fixed

- The local Codex CLI auth retry now runs only after a plain non-zero exit (not a signal exit such as 137, nor 126/127) and only when the last lines of stderr are a token-refresh failure ("refresh token was already used or revoked", "token was revoked", "access token could not be refreshed"), not for any line containing "unauthorized". These texts are now their own stderr label, `auth_refresh_race`, checked before `auth_expired`, so the retry and the classifier use one pattern list and the same stderr tail. The user still gets an auth error with the `codex login` hint; after a retry the message says "Codex session expired after a retry.". The 2-second wait has +/- 50% jitter so parallel runs do not retry in step, and the retry is skipped when the longest wait would leave less than 5 seconds to run.
- The Optimus log now records `auth_retry`, `auth_retry_ok` and `auth_retry_skipped` with the wait in seconds.
- A relative Codex home path now raises a translatable configuration error that names the path, instead of an assertion.
- The floating widget now always writes one console warning when its 30-second wait for the realtime socket gives up (the other widget traces still need `window.OPTIMUS_DEBUG = true`).

### Tests

- Also adds two assertions on the "Line profiling results saved" alert in the pill state harness (`optimus/tests/js/pill_state_harness.js`), which were outside the original scope of this PR.

---

## [0.12.126] - 2026-10-31

### Changed

- The "Phase 2" feature is now called "Line profiling" in what you see: the Optimus Session form buttons and dialogs (Line Profiling > Run Line-Profile Pass, Stop Line Profiling Run, Retry Line Profiling Analyze), the floating widget and status pill text, notifications and error messages, the Optimus Settings labels, and the report text. Reports now say "in the normal profile" instead of "in phase 1" in the line profiling fallback hint.
- Error Log titles for the line profiling workers were renamed too (for example `optimus ai phase 2 worker availability` is now `optimus ai line profiling worker availability`), so saved Error Log filters on the old titles stop matching.
- Messages that were built by joining strings now use placeholders so they can be translated. Site Translation overrides keyed on the old strings stop matching, and findings or reports stored by earlier runs keep the old wording until re-analysed.
- No DocType name, fieldname, event, API method or setting key changed.

---

## [0.12.125] - 2026-10-30

### Fixed

- Line profiling (Line-Level Drilldown): a run no longer shows "Ready" before its
  report exists. The results and findings are saved while the run is still
  "Analyzing" (with `analyze_render_pending` set), the report is rebuilt and
  attached, and only then is the run flipped to "Ready" (fenced to the worker
  that owns the run by generation and token) and the "Phase 2 report generated"
  popup shown. If the rebuild fails the run still becomes Ready with the flag
  kept, meaning a report update is owed, so Regenerate Reports can finish it.
- A saved run whose worker died before the report step is completed by the
  queue recovery after 10 minutes (Ready, report update owed, one log line), and
  by the legacy janitor sweep, instead of being marked Failed over a populated
  drill-down. If the report did get attached meanwhile, the owed flag is cleared.
- Retrying an expired saved run starts clean (stale results are dropped).
- The report's drill-down panel and run list read one shared rule: a run with
  persisted results reads as Ready. An AI report refresh no longer clears the
  owed-report flag of a run that is still Analyzing.
- Line profiling results are saved while the run is still "Analyzing"; the
  phase-1 recheck counts that run as the newest one, so findings are judged
  against it.
- The Session form and floating widget agree with the report: a saved run is not
  offered Retry, and the floating pill (in `optimus_pill_state.js`) says "results
  saved" with an orange alert when the report update is owed.

## [0.12.124] - 2026-10-30

### Added

- AI fix suggestions can now use the local Codex CLI signed in with ChatGPT instead of a cloud API key. In Optimus Settings > AI set Connection to "Subscription (local CLI)" and click Connect to check the CLI and the sign-in. The default stays "API Key", so existing setups are unchanged. Codex is the only CLI supported.
- Subscription mode needs `developer_mode` and the `optimus_allow_subscription_cli` site flag: run `bench --site <site> set-config optimus_allow_subscription_cli 1`, then restart the bench (or run `bench clear-cache`). The blocked message and the field description now say so.
- Subscription mode uses a Codex home that only Optimus uses, `<site>/private/optimus-codex` (created mode 0700). Sign in once with `CODEX_HOME=<bench>/sites/<site>/private/optimus-codex codex login`; the Connect button, the "not signed in" message, the settings field description, SECURITY.md and docs/AI-FIXING.md show the exact command. Your own `~/.codex` is never read, copied or written.
- The analyze-time auto-suggest and the "Refresh AI suggestions" button both run through the CLI. A queued refresh re-reads the saved settings before every call, so turning AI off or switching the connection stops the rest of the job. A terminal CLI failure (missing CLI, signed out, usage limit, a rejected flag) stops a refresh at the first failure; a timeout, a rate limit or a network error does not.
- The Connect button shows when it last checked, cannot be double clicked, and does not change the modified time of Optimus Settings.

### Security

- The CLI runs as a read-only, ephemeral agent with an allow-listed environment. `HOME` and `TMPDIR` point into a private scratch directory that is deleted afterwards (stale ones left by a killed worker are removed on the next run, with one log line), and `CODEX_HOME` is the Optimus-owned Codex home. The codex CLI refreshes its own sign-in there; Optimus copies, locks and writes back nothing.
- On Linux the CLI child is started with `PR_SET_PDEATHSIG` so the kernel stops it when the worker dies (the direct child only), and a run that is abandoned is logged (`exec_abandoned`).
- The reply file is opened without following links and must be a regular file. The capability filter also turns off features named like `daemon`, `skill` or `realtime` that the CLI reports as on.
- Only the tool features the installed CLI lists are turned off (`--disable`), plus every capability-looking feature it reports as on. Before, a fixed list was always passed and one unknown name made every call fail. If `codex features list` cannot be read, the call is refused instead of running with a guess.
- The CLI path (or the `PATH` hit) must be a `codex` launcher or a Node entrypoint owned by the bench user or root and not writable by group or others. A path that fails now says which check failed.
- A CLI send marks the raw-value request as sent, so a re-ask after raw-value consent is revoked is refused. The guardrail re-ask is skipped for this mode because the CLI takes one flat prompt.
- The reply goes through a pattern scrub for secrets. Known limits: the tool list is a denylist and the scrub is pattern based. Use this mode only on a developer bench with data you trust. Tested with codex 0.164 to 0.165; Connect warns outside that range. See SECURITY.md.

### Fixed

- A failure is read from the last lines of the CLI's error output only. A rate limit is a temporary "rate limited" error, a usage limit is the fatal "quota" error, and a bare `401` in echoed text is no longer a sign-out. A login check that fails without saying "not logged in", a process killed by the system, or a CLI or Node that cannot start is a temporary error, not a sign-out.
- A failed run that may have reached OpenAI is recorded as "sent, outcome unknown" so it is not repeated automatically. Only a rejection before any answer counts as a known outcome.
- A reply cut at the output limit ends with a "(truncated)" marker and is treated as incomplete by the guardrails.
- A call stays inside its time limit: the sign-in check and the feature check come out of it, and the run stops with a timeout when too little is left. The sign-in check is remembered for 5 minutes and cleared when a run reports an expired session.
- The CLI process group is always stopped when a call ends, and output is read with a size limit. A descendant that keeps the pipe open can no longer hang the call.
- The unavailable message now tells a non-admin to ask a System Manager to open Optimus Settings and click Connect, and does not mention Connect while AI is off.
- The Optimus Codex home is always an absolute path, so the CLI child (which runs in a scratch folder) finds the sign-in; before, Frappe's relative site path made Connect and every run fail on a real bench.
- The CLI's real refresh-failure messages ("refresh token was already used", "token was revoked", "access token could not be refreshed", "log out and sign in") are an expired-session error with the `codex login` hint. Because parallel runs share one sign-in, a run that gets that error is tried once more after 2 seconds (when the time limit allows) before it fails.
- The capability filter also turns off `goals`, `mentions`, `worktrees`, `write_stdin` and `collab` features. A corrupt `auth.json` ("Error checking login status") reads as signed out, and the Connect message says the token is checked on first use.

---

## [0.12.123] - 2026-10-29

### Changed

- The "Call chain" block on a finding card is now labelled "Drill-down", matching the existing Drill-down block. When a card has both, they sit together under a single "Drill-down" heading: the line-profiling chain first, then the sampled call path without a second heading, each keeping its own footer line. The Hint box now renders above both trees so it no longer separates them.
- The message shown for framework-code lines that skip the AI now says "Follow the drill-down above" instead of "call chain".

---

## [0.12.122] - 2026-10-30

### Added

- When a profiling session finishes, fails or ends with no recorded requests, a popup shows the Optimus Session ID with a button that opens the record. It appears once per run even with several tabs open, only in a visible tab, wherever you are in Desk, except when you are already on that session's form.
- The popup waits while you type in a text field or another dialog is open, and opens anyway after about 30 seconds. If it fails to open, the error goes to the browser console and it can still show on the next attempt or in another tab.
- The pill and alert for a session with no recorded requests say "No data" instead of "Report ready", and so does the alert on the session form. The inline stop response carries `empty` so the widget can tell. The session form shows a red "Analysis failed" alert when analysis fails.

### Fixed

- The widget never received the session events on a fresh page load: it subscribed before Frappe had created the realtime socket, where `frappe.realtime.on` does nothing, so no popup, pill or alert update arrived. The widget now waits for the socket (checking every 250 ms, for up to 30 seconds) and registers its handlers exactly once.

---

## [0.12.121] - 2026-10-29

### Added

- The "Queries per action" table has a separate Function column showing the function that issued each query, next to the callsite. Long names are cut with an ellipsis (full name on hover and when copied) and wrap in PDF export; queries with no captured stack show a dash.

---

## [0.12.120] - 2026-10-29

### Fixed

- The Hot frames section now reliably separates your app's code from framework code. Before, the split guessed the app from a shortened file name, so frappe frames could appear under your app and, with Tracked Apps set, your own tracked app's frames could be pushed into the framework group. Each frame is now classified from its full file path, using the same rules as the rest of the report. Optimus's own code and frames with no file name are never shown as your app.
- Hot frames no longer lose framework rows on large sessions: when the working set is trimmed, app frames are ranked by self time and framework frames by cumulative time, each in its own group.

### Changed

- Hot frames now has two labelled groups, "Your app's code" first and "Framework code" second, each showing its own top 20.
- Rows are totalled by app-relative file path plus function, so two files whose shortened names match (a framework `user/user.py` and your app's `user/user.py`) stay separate rows with their own times, while the same file reached by a relative or absolute path is one row. Labels are lengthened only when two rows would otherwise read the same. If two rows still read the same at every length, each shows its last three path segments plus a short hash, never the full path.

---

## [0.12.119] - 2026-10-29

### Added

- Capture and surface DB lock contention. A query that hits a deadlock (`QueryDeadlockError`) or a lock-wait timeout (`QueryTimeoutError`) is recorded and reported as a High-severity "Lock Contention" finding. The Frappe recorder only logs queries that succeed, so these failed queries were invisible before. Optimus patches `Database.sql` once at class level, gated on an active Optimus session, records the contended callsite plus the normalized query (no row data) and re-raises the error unchanged. It keeps working when the recorder runs with "Record SQL" off. Run `bench migrate` to add the new finding type.
- Findings are raised only for contention at a callsite in your own code (same app classification as the Redundant Call and N+1 analyzers). Lock errors Frappe catches itself (session touch, change-log write, dashboard refresh) are dropped even when your code is above them in the stack, deliberate `NOWAIT` probes are skipped, and a Postgres statement timeout is not reported as a lock wait.
- The finding is actionable, names the callsite, lists every distinct contended query, shows the wall time the query waited before failing, and gives a fix hint. Within a root-cause group it outranks timed findings of the same severity. It is not sent to the LLM; it shows only its canned fix hint.
- Stored events are bounded: at most 200 per recording (a truncation marker is added past that), the callsite plus a short tail of frames, and the error cut to its first line.
- A background job that Frappe retries in the same worker after a deadlock or lock-wait timeout keeps its session and its lock events across the retry, so the deadlock that caused the retry is reported. If the session ends or the user is skipped before the retry starts, the retry runs unprofiled and the first attempt's lock events are not reported.
- A lock error that is filtered out (`NOWAIT` probe, handled by Frappe, no callsite in your own code) is logged at debug level in the `optimus` logger with the reason.

### Fixed

- The session summary no longer calls a finding with no measured impact "the biggest issue this session".
- Lock capture no longer swallows an RQ job timeout raised while a lock event is being recorded.

---

## [0.12.118] - 2026-10-29

### Fixed

- Profiling a flow that calls `frappe.enqueue(..., now=True)`, `is_async=False` or the legacy `async=False` no longer passes Optimus's internal markers to your method, which crashed methods that do not accept extra keyword arguments. Positional flags are read from frappe's own signature.
- Background jobs queued with `enqueue_after_commit=True` are now tracked like any other job, so the report waits for them and includes their recording. A job whose transaction has not committed yet (up to two minutes after it was queued) is kept waiting and shown as "Queued" instead of "Stopped / Never ran". Jobs frappe skips as duplicates are not tracked.
- Jobs started by another background job after you press Stop (while the report is still collecting jobs) are now captured and attributed to the same session. A job chain no longer revives a session that is already finished, and the job keys expire 24 hours after they are created.
- A job that is still waiting in the queue when the wait ends is shown as "Queued" instead of "Running". A job that finishes after the report was saved now replaces a "Queued" row or a "Never ran" placeholder with its real result. A job RQ has no record of is shown as "Stopped" with an explanation, in a warning colour. A job still Queued or Running when the report was prepared gets a note saying so.

### Added

- Each background job in the report now says which action (or parent job) triggered it ("Triggered by POST ..."). Existing sessions are unaffected; a migration adds the column.

---

## [0.12.117] - 2026-10-29

### Changed

- A line-level (phase 2) run now rechecks the phase 1 findings against the newest ready run. When a finding's function was line-profiled, the finding shows the measured function time and the hottest line with its time, hit count and code. If the measured function time is under a quarter of the estimate, the finding is downgraded one severity step; a measurement is never used to raise severity. The finding's impact stays the phase 1 estimate, with the measured time shown beside it.
- The recheck only judges when the numbers are comparable. Findings whose estimate is summed over many calls (N+1, repeated calls), and functions from a time-budgeted run, are shown as measured with no change to severity.
- A finding is matched to a profiled function by file name, parent folder and function name; names shared by several profiled functions are not guessed. Findings the line profile did not cover say why they were not rechecked.
- The recheck and the Line-Level Drilldown now use the same function index, so both show the same hottest line from the newest run.

### Fixed

- Running phase 2 again no longer adds a second Hot Line row for the same function. The row is updated in place, and old duplicate rows are removed.
- A failure while rechecking no longer stops the phase 2 results from being saved. If a row cannot be written, the rows already rechecked are put back, so the findings table is never left half rechecked.

---

## [0.12.116] - 2026-10-29

### Changed

- The "Preparing report" and "Capturing background jobs" banners on the Optimus Session form are now a slim one-line strip with a thin progress bar instead of a large block, so they no longer push the form content down. They stay aligned and wrap cleanly on narrow screens and follow the Desk dark theme. The strip text is announced politely to screen readers, its contrast is higher, the drain text is escaped, and the bar and spinner animations stop when the user prefers reduced motion.

---

## [0.12.115] - 2026-10-29

### Fixed

- The small pill in the bottom-right corner no longer stays on "Analyzing" after the report is ready. It now checks the server when the page loads, when you come back to the tab, when the live connection returns and while it is waiting. It covers both the normal analyze after stopping and the second-pass analyze, and a page reload while a report is still being built brings the "Analyzing" pill back.
- While waiting, the pill checks with a growing delay and gives up 15 minutes after the wait began, even if the server keeps answering "still analyzing". It then shows "Check report" instead of polling forever.
- A late "analyzing" update can no longer replace a "Report ready" pill, and a slow server reply can no longer undo a click on the pill or a newly started recording.
- A failed analyze and the "Check report" give-up state now have their own red and amber colours instead of the blue "ready" look, and a stop click discards any status reply that was already on its way.
- These background checks no longer pop an error dialog when they fail, a failed second-pass analyze found after a reload no longer shows placeholder text, and a stuck "Phase 2 recording" is rechecked after a failed stop. The failed-analyze alert text is now translatable as a whole sentence.

---

## [0.12.114] - 2026-10-29

### Fixed

- A session with no recordings is now marked Ready only after its (empty) report is rendered and attached, like every other session. If the report cannot be produced, the session is marked Failed instead of showing Ready with no report. The Ready notification is now also sent for such sessions.

## [0.12.113] - 2026-10-29

### Fixed

- A "Slow Background Job" finding in the Findings section now gets an AI fix suggestion like the other findings. Before, it was skipped and the card said it "does not carry enough code or SQL context". The prompt carries the last part of the job method name, the deepest hot frame with its share of the job's time, the source around it and the job's slowest queries (taken from the job's recording when the prompt is built). A job whose hot frame is framework code, or that names no source line, gets no AI call; the card shows a note saying why, and any older stored suggestion is hidden.

### Action needed

- This type is now eligible with no opt-in. To keep it away from the AI provider, add `Slow Background Job` to Excluded finding types in Optimus Settings.

---

## [0.12.112] - 2026-10-29

### Fixed

- Missing-index suggestions no longer propose an index that an existing index already serves for the same query. A composite index such as (a, b) counts for a query that filters `a` and `b` by equality, a FULLTEXT index no longer hides a real missing index, and a column used only inside a function (such as `DATE(col)` or Frappe's `ifnull(col, '')`) gets no suggestion because a plain index cannot serve it. The warning for that case lists the real options: a range rewrite, a functional index, or avoiding the code path that wraps the column.
- `NOT (col = ...)`, `NOT EXISTS (...)`, `ANY`, `ALL` and `IN (...)` are no longer mistaken for function calls. `LIKE` with anything but a plain prefix literal, such as `LIKE CONCAT('%', x)`, counts as a scan, `IS NOT NULL` is not treated as a weak negation, and a top-level `UNION` is treated as ambiguous so a real suggestion is kept.
- When a column leads an existing index but the only filter on it is `!=`, `NOT IN` or `NOT LIKE`, the warning says the index exists but may not be able to serve that filter.
- Many leading `/* ... */` comments, deep parenthesis nesting or unterminated quotes in a recorded statement can no longer stall the analyze worker; the statement and write parsers now run in linear time.
- The savings floor and the example queries are computed from the queries that still need the index, the first known column cardinality is kept (numeric strings and Decimal values count), and a non-string query or a parser error fails open instead of dropping every index finding. An RQ job timeout is no longer swallowed while reading table aliases.

### Changed

- Before suggesting an index, Optimus checks the other queries in the same session. It drops the suggestion when the column is updated, or the table is written, far more often than the index would help reads (`HOT_COLUMN_MIN_UPDATES` 5, `WRITE_HEAVY_MIN_WRITES` 50, ratio 10), and says why in the warning. Otherwise it adds a "Before adding, check:" note with the write counts and the flows that write, a table with at least `CAUTION_MIN_WRITES` (10) writes, a column with at most `LOW_CARDINALITY_MAX` (10) distinct values, and an existing composite index that already holds the column. The finding's JSON gains `cautions` and `write_impact`.
- Write detection also reads aliased UPDATE statements and double-quoted table names; `UPDATE ... JOIN` and multi-table `UPDATE a, b SET` are not counted (stated in the module docstring), which only means fewer suppressions. A failed alias parse is logged at debug level.

---

## [0.12.111] - 2026-10-29

### Changed

- The Optimus Session form is reorganised so the most useful things come first. An Overview tab shows the status, top severity and report links, then the totals, the summary, the session details and your notes. Findings, the recorded actions and background jobs, line-profiling runs and the technical and AI usage details each get their own tab or collapsed section. Existing sessions pick this up on the next migrate, and no session data changes.

---

## [0.12.103] - 2026-10-29

### Fixed

- Frontend metrics sent when leaving a page during a session are no longer rejected with a CSRF error (400). The beacon now carries the CSRF token in its body.

---

## [0.12.102] - 2026-10-29

### Fixed

- Removing every row from Ignored Apps now ignores no app, instead of silently falling back to the 11 default framework apps. A one-time patch seeds the table on installs that predate the seed, so their behavior does not change.

---

## [0.12.101] - 2026-10-29

### Fixed

- Captured SQL now redacts values of columns that contain a secret name as one part, such as reset_password_key or api_secret. Previously only exact names were matched, so the password reset key hash reached the stored recordings.

---

## [0.12.100] - 2026-10-29

### Fixed

- Top Severity now counts only the findings the report shows. A session whose only finding has no callsite (such as Memory Pressure) no longer shows High in the list while its report says there is nothing to fix.

---

## [0.12.99] - 2026-10-29

### Fixed

- Saving a document that clears the cache (such as Print Settings) while a session is recording no longer hangs the server. Re-reading Optimus Settings recorded its own queries, which read the settings again in a loop.

---

## [0.12.94] - 2026-10-29

### Fixed

- A save that clears the cache (such as Print Settings) no longer ends the active recording session. Profiler keys are now kept by frappe.clear_cache(); the Optimus Settings cache is still cleared.

---

## [0.12.92] - 2026-10-27

### Internal

- The MariaDB optimizer time limit (`SET SESSION max_statement_time`) is now passed as a bound value instead of being formatted into the SQL text. The value was already coerced with `float()`, so behavior is unchanged. This clears the pinned `frappe-sql-format-injection` semgrep rule, which failed the release PR's diff scan against main.

---

## [0.12.91] - 2026-10-27

### Fixed

- Optimus's own queries (such as the server-resource snapshots) no longer appear anywhere in the report. They are removed when a recording is loaded, so the query counts, DB time, table breakdown, slowest queries and findings never include them.
- "Queries per action" now respects Optimus Settings. When Tracked Apps is set, it lists only queries issued from those apps and says how many queries from other apps were left out. When it is empty, every non-Optimus query is listed as before. The callsite shown is now the app code that issued the query, not the innermost Frappe frame.
- Apps whose name merely ends in "optimus" are no longer mistaken for the profiler.

---

## Unreleased — 0.12.83 / PR69 review fixes

- Block legacy numeric metadata endpoints, bound frontend metric submissions,
  require POST for PDF generation, hide batch retry exception text, and withhold
  credential-bearing source from AI requests.
- Preserve PostgreSQL schema names in redacted AI prompts, omit ambiguous SQL safely,
  and keep capped duplicate grouping bounded.
- Ignore completed analysis deliveries, fence late writes, and retain inputs until
  the final status commits. Add direct guard and missing-input regression coverage.
- Recover refresh controls after refused requests, explain Save holds, retain Cancel
  focus, and count accepted manual admissions instead of refusals.
- Check File source URLs before core reads or rewrites them; allow ordinary identical
  uploads while guarding artifact mutation. Invalidate settings after commit with a
  bounded cache, visible failure breadcrumbs, and isolated queue recovery.

- Commit recording snapshots before deleting Recorder input; retain failed captures
  for Retry Analyze, preserve reports when evidence is missing, and disclose bounded
  reduced-detail snapshots. Failed snapshot input has a seven-day recovery window.
- Accept ordinary Query Builder read updates while withholding ambiguous writes and
  unparseable proposed Python. Check qualified Frappe policy APIs consistently.
- Request bounded AI output budgets, support unknown Anthropic model IDs, validate
  alternate completion metadata, and keep PostgreSQL sensitive examples private.
- Skip server-expanded library picks before import, profile decorated source bodies,
  permit shared readers to read refresh status, and show an actionable Phase2 error.
- Preserve SQL sort order and semicolon handling in index advice, account for large
  write statements, and retain rich notes on older v15 sanitizers. Add a pinned
  Frappe15.83 integration leg and correct duplicate-start Redis assertions.

### Develop fixes integrated into PR69

- Attach SQL to the matching function in the same file when names repeat.
- Attribute callee-dominated endpoint time to the slow callee, report hot own time
  separately, and label otherwise-unattributed time as the function and its callees.


- Slowest-queries table no longer clips SQL at 500 characters; the full normalized statement is shown (scrollable in the cell).

### Internal

- Removed unused imports from test modules and the dead numeric-coercion
  helpers (`_to_float`, `_to_int`) in `analyzers/explain_flags.py`. EXPLAIN
  numeric columns are coerced in the dbdialect layer (`dbdialect.base.to_float` /
  `to_int`, used from `dbdialect/mariadb.py`).

- The "after fix" projection for Low Filter Ratio findings now uses the
  dialect-blind `selectivity_pct` instead of MariaDB's raw `filtered` key, so it
  also works for Postgres plans.
- Normalized EXPLAIN rows are coerced with `to_int` / `to_float`, so a string or
  `Decimal` value no longer drops that row's findings. `to_int` / `to_float` also
  treat `nan` / `inf` as missing instead of passing them to threshold checks.
- Test coverage is now configured for the unit suite (line and branch; tests, integration tests and data patches excluded). Run `python -m pytest optimus/tests/ --cov --cov-report=term-missing:skip-covered`.
- New behaviour tests for the session start/stop/retry endpoints, the request and background-job hooks, install/uninstall, the AI settings warning, the janitor and the Redis schema sentinel.
- Removed an unused test fixture (`sidecar_with_pii.json`).



### Fixed

- Index suggestions now cap each optimizer statement at 5 seconds on MariaDB. Frappe's optimizer checks column cardinality with a full-table `COUNT(DISTINCT)`, which ran with no limit on the live database. A query whose check times out is skipped, and the report says so.



### Fixed

- Secrets inside JSON string payloads are now redacted at capture, such as the `doc` that `savedocs` sends with a User's `new_password`. So is `set_value`'s `value` when `fieldname` names a sensitive field. Before, only dict keys were checked, so both reached Redis and the report.
- The stale-recording sweep no longer clears a user's active session pointer after it has moved to a newer session. Before, it stopped the user's new recording.



### Fixed

- The daily orphan Redis sweep and the uninstall cleanup now delete keys. Both called `frappe.cache.get_redis_connection()`, which Frappe's cache wrapper doesn't have, so they silently returned without deleting anything.
- Queries past Max Queries per Recording are no longer removed from the recording. Only the first N are fully enriched (formatting, EXPLAIN, index lookups); the rest are grouped by a cheap literal-free shape and still count in query totals, N+1 and Top Queries. Before, they were dropped while the report said they were still visible.



## [0.12.82] - 2026-10-18

### Security and correctness

- Hide the floating widget for users without a profiler role, avoiding a
  permission-error dialog on Desk load. Keep the API and boot role gate aligned.
- Close qualified and aliased execution/deserialization gates; revalidate stored
  raw index DDL, including inline code. Apply current sensitive SQL rules once
  per payload build and omit queries on redaction failure. Mask rotated,
  schemeless and oversized header secrets; withhold all unverified AI log fields.
- Journal malformed finding preparation as unsent skips without starving later
  fixes or Steps. Wake idle forms after committed AI admission; pause hidden-tab
  polling and preserve unsaved notes. Keep Retry Analyze cleanup independent of
  reconciliation logging failures.
- Restore Server Script representative snippets and links, reject unusable JOIN
  index recipes, and classify recovered filters before sort columns. Retain
  unrelated File uploads while protecting aliases of profiling artifacts.
- Preserve capture samples after safe teardown recovery; use atomic bounded
  Redis appends and retry changed snapshots. Workerless Phase 2 refusals retain
  input and retry diagnostics without using an analysis attempt.
- Protect Session identities, profiling data, child rows and generated Files from
  generic document writes, including attachment aliases. Remove generic Session
  creation from Optimus User. Title and notes remain editable.
- Restore lazy PDF generation for text File contents; bind source/cache/deletion
  to the exact private Session attachment. Fence stale and competing renders,
  remove pdfkit option metadata and prevent privileged private-image embedding.
- Preserve visible source characters in safety checks; resolve Frappe aliases by
  lexical scope and reject ambiguous/dynamic access or removed permission denials.
  Bound alias depth, visits, identity count and string allocations; withhold
  unchecked code instead of crashing. Normalize PDF styles and declarations
  across framework reparses.
- Retain Frappe identities for literal dynamic imports and skip enclosing class
  namespaces when checking nested class bodies, preventing unsafe code from
  being displayed as an unrelated object call.
- Use eligible full b-tree keys and verified full leading key parts for index
  coverage, preserving expression positions and excluding partial, ignored,
  invalid and non-btree proofs. A trailing prefix never proves unique coverage.
- Bound optional SQL parsing and formatting. Prevent Phase 1/2 capture overlap
  with atomic Redis admission. Roll back each failed retention deletion separately.
- Bound saved-answer validation per report to `RENDER_VALIDATION_CHARS = 262144`
  characters and `RENDER_VALIDATION_ANSWERS = 128` distinct answers. Withhold code
  beyond that budget for local review, without marking it outdated or retrying AI.

### AI behavior and upgrade

- Check new N+1 suggestions for repeated reads across for/while loops; request
  a correction or withhold API-only rewrites and unsupported query-count claims.
- Automatic finding fixes and captured Steps share the automatic-consent toggle.
  Steps rewriting preserves user-written/edited notes and concurrent saves.
- Record provider-send certainty; block unknown outcomes and legacy timeout rows
  until explicit retry consent. Unknown sends count toward the failure breaker.
- Run `bench migrate`, then restart all web and queue workers together. See
  docs/AI-REFRESH.md for additive fields, pre-release worker overlap and Custom
  DocPerm cleanup. Session read sharing includes raw artifact downloads.

## [0.12.72] - 2026-10-14

### Security

- Read persisted recordings as bounded, session-bound JSON from an exact
  private File attachment. Never unpickle persisted trees or sidecars.
  Live Redis trees require HMAC verification by default on signing-capable
  sites; legacy unsigned input requires an explicit compatibility override.
- Validate provider URLs and every redirect target. Withhold API keys over
  non-loopback HTTP unless explicitly enabled by the operator. Bind the
  provider settings and encrypted credential in one SQL snapshot before
  dispatch, so a changed key cannot be paired with an old cached endpoint.
- Keep provider replies and endpoint details out of public errors and AI logs.
  Detach prompt, reply and URL frames from escaping AI exceptions. Preserve
  worker interrupts and administrator-only scrubbed connection diagnostics.
- Default raw-value consent off. Remove SQL literals/comments and Steps
  document names/session title at the prompt boundary. Record Settings
  changes, strip URL credentials before history, and clear unchanged stored
  keys when the effective destination changes.
- Restrict source reads to canonical app/library source, with bounded reads.
  Check Server Script permission for both the principal and actor before
  reading cached or saved snippets. Import dotted paths only from installed apps.
- Prepare Phase 2 picks/source before SQL locks, record the capture actor, and
  reserve complete input atomically. Stop only the expected generation.
  Reject corrupt, evicted or over-budget input and retain interrupt behavior.
- Delete private AI journals with their Session in one transaction; preserve
  uncertain history while the Session exists. Reject document saves that
  overwrite worker-maintained usage counters. Escape identifiers in errors.

### Upgrade notes

- Back up, migrate the new consent and capture-actor fields, then replace web,
  workers and scheduler together. Do not mix old and new capture writers.
  The endpoint-policy patch warns without decrypting keys or changing settings.
- New Phase 2 input expires after 24 hours; missing/expired input requires a
  new capture. Legacy input can lack TTLs. Old persisted JSON remains usable
  within the new bounds, but its trees and sidecars are ignored.
- Review raw-value consent, provider TLS/egress policy and source permissions.
  The URL policy does not resolve DNS or prevent DNS rebinding. Settings
  validation in developer mode can still snapshot submitted form data.
- This does not close the accepted direct private-file download limitation or
  rewrite historical reports/Versions. Final model evaluation and deployment
  acceptance remain release gates. See [security boundaries](SECURITY.md) and
  [refresh operations](docs/AI-REFRESH.md).

## [0.12.71] - 2026-10-14

### Changed

- Save profiling findings and the first report before queuing optional AI
  enrichment. Provider failures and timeouts no longer discard a completed
  profile. Refresh AI suggestions now queues background work and shows SQL
  progress, cancellation, reported usage and uncertain outcomes in Desk.
- Select missing and outdated suggestions by default. Replacing current
  answers or retrying an uncertain provider call requires explicit consent.
  Keep unsaved form edits when background work finishes.
- Queue Phase 2 analysis and retries, including when the scheduler is
  disabled. Persist generation ownership, bounded attempts and delivery intent
  so duplicate or stale workers cannot append findings twice. Saved Phase 2
  results remain Ready if optional report rendering fails.
- Replace reports transactionally, retaining the previous report on failure.
  Regenerate Reports repairs pending output using saved results without AI.
- Add an independent manual refresh cap of 20 and expose the existing model
  context-window setting. An explicitly saved zero cap remains unlimited
  within the refresh deadline.

### Upgrade notes

- Migrate the new Phase 2 queue fields and Settings defaults, then replace
  web, worker and scheduler processes together. Keep a `long` worker for
  Phase 2 and a worker on the configured AI queue. Minute recovery sweeps
  require the scheduler. Old running workers do not acquire the new fences.
- Refresh and Phase 2 stop/retry responses now acknowledge queued work;
  integrations must poll saved progress instead of assuming inline completion.
  See [refresh operations and compatibility](docs/AI-REFRESH.md).
- This staged integration still requires recording/provider/source/privacy
  hardening and final deployment and model acceptance before release.

## [0.12.70] - 2026-10-12

### Internal

- Add the background AI refresh engine (`optimus/ai_jobs.py`, `optimus/ai_refresh_store.py`)
  and its private SQL journal: three DocTypes (Optimus AI Refresh Run, Attempt
  and Control) with no Desk or REST permissions. A send intent commits before
  the provider call. The answer, the attempt's outcome and the run's counters
  commit together, in the same short transaction that adds the reported usage
  to the session through #72's log-and-continue counter; a failed increment is
  logged and the run's `tokens_reported` keeps the count. Duplicate deliveries
  cannot repeat a claimed slice, and cancelled or expired workers cannot
  overwrite newer results. Nothing starts a refresh yet.
- Handle SQL conflicts the way Frappe raises them. A deadlock, lock wait,
  snapshot conflict (MariaDB 11.8's 1020) or serialization failure, raw or as
  `frappe.QueryDeadlockError` / `QueryTimeoutError`, is retried as a whole short
  transaction, at most three in all. Settlement follows `_write_ai_answer`: three
  tries, a read-back of the attempt's settled bit (unknown when it cannot be
  read), and an `outcome=` on every Error Log row; the rows say when the second
  write recorded the tokens. That write keeps the outcome and its kind (only an
  answer that could not be saved becomes a failure), so an uncertain call stays
  uncertain and a fatal kind still stops the run. Every journal transaction locks the
  session row first and takes its locks before its first plain read, except an
  admission's takeover, which reads the active run and then locks it by key. A
  duplicate attempt or reservation is caught by its unique key, and the
  requester's User row is never locked. Admission avoids range locks on journal
  runs, and a new attempt inserts without reading its missing key; other locking
  reads of missing journal keys can still take gap locks on MariaDB. The recheck's
  `FOR UPDATE` read of the session's Phase 2 rows can make
  another session's Phase 2 insert wait. A user refresh takes the site mutex
  (NOWAIT) only after its session; a busy mutex, or a session row held past one
  lock wait timeout, answers `busy`. On PostgreSQL, which has no lock wait limit
  unless one is set, an admission or a cancellation waits at most 30 seconds: it
  sets that for its own transaction (`SET LOCAL lock_timeout`) unless a stricter
  `lock_timeout` is already set, which it keeps. MariaDB keeps the server's
  `innodb_lock_wait_timeout`. Analyze-time runs never take the mutex.
- Keep interrupted calls with an unknown outcome as uncertain. Recovery
  delivers queued work but never repeats an uncertain provider call. Explicit
  resumes keep the original selection time, cap and sections, count the cap
  over the whole chain, and are limited to three in a chain.
- Recover without the scheduler. An admission takes over its session's run
  whose lease or deadline has passed, in its own transaction, and progress shows
  such a run as interrupted (`stalled`). A queued run past its lease cannot be
  claimed by a late delivery. The recovery sweep isolates each row, skips a
  session row another transaction holds (NOWAIT) and returns its counts. A
  cancel, the sweep or a takeover releases a run whose journal rows are
  inconsistent and writes one Error Log row for it.
- Add durable progress, SQL cancellation, site and per-user admission limits,
  bounded job slices and provider failure limits. Redis coordinates queue
  delivery; progress and accounting stay in SQL. A slice is dispatched at once
  when it continues; three slices in a row that begin no item, or a provider
  switched off mid-run, stop the run. Settings stored as digit strings are
  accepted, and every setting, the queue name included, is checked before
  admission.
- Distinguish known zero token usage (a refusal before any request, proven by
  the call count) from missing or contradictory usage, keep reported usage on
  processing failures, and keep RQ timeouts fresh, including when worker
  cleanup fails. A timeout that cuts an outcome write leaves one row with the
  reply's known tokens.
- Follow #72's contracts. The refresh is counted once, when it is accepted (a
  resume is a click), and no ending counts it. Only `ai_fix.AI_FATAL_KINDS` stop
  a run at once; a rate limit joins the three-in-a-row streak; `context` and
  `refused` are recorded under their own kind and never feed it; the skip kinds
  are `ai_fix.AI_SKIP_KINDS`. The engine and #72's Refresh each refuse while the
  other holds the session. The run keeps the selection's gated and excluded
  counts, and background fix prompts get the Phase 2 and Slow Query evidence the
  synchronous Refresh gets.
- Write every engine Error Log row under a title that starts with
  `optimus ai refresh` (worker, cleanup, item, result storage, enqueue, worker
  availability, recovery, release, selection, evidence), carrying the session
  and the run where known; a failed recovery candidate read has neither. A call that becomes uncertain (`optimus ai refresh uncertain`,
  with the attempt and the reason) and a run that ends interrupted or stops for
  `no_progress`, `history_limit`, `disabled`, `phase2` or `permission`
  (`optimus ai refresh ended`) are one row each, written after the transaction
  that decided it. Two release-blocking signals are one row each, written when they
  happen: `optimus ai refresh discarded` (a paid answer was dropped because its
  attempt is stale or fenced) and `optimus ai refresh duplicate blocked` (the
  journal stopped a second send or delivery). A token count above 2147483647 (which
  the session counter ignores) is logged as an `optimus ai refresh item` row before
  the Steps display figure is clamped. The runbook in
  [docs/AI-REFRESH.md](docs/AI-REFRESH.md) maps each title to a state and gives
  a read-only query that compares a session's `ai_tokens_spent` with the
  journal and candidate dropped increments from `optimus ai spend`; settlement
  outcomes must be checked before treating a candidate as a missing charge.
- A failure while reading the Phase 2 line data for the fix prompts
  (`analyze._phase2_index_for`) is no longer silent: it writes one
  `optimus ai phase 2 context` row with the session, and the prompts go
  without that context.
- Change the stored answer shape. A fix answer in `llm_fix_json`, written by
  `suggest_fix` for the synchronous Refresh, analyze's auto-suggest and the
  engine alike, now always has `usage_complete`, and has `tokens` when the usage
  is complete even at zero tokens. `fix_state` ignores both keys, so stored
  answers from before still read as they did.
- Create a journal index on PostgreSQL that Frappe skipped. Frappe names an
  index after its column and PostgreSQL index names are unique per schema, so
  the second of the Run and Attempt tables never got its `session_name` index.
  The seed patch now creates any missing journal index as
  `<table>_<column>_index`. MariaDB is unchanged.

### API

The engine's functions are internal (module `optimus.ai_jobs`); no whitelisted
endpoint starts, cancels or recovers a run yet (only `api.refill_ai_suggestions`
asks `live_run`, below).

- `start_refresh(...)` answers `{"status": "queued", "refresh": <progress>}` for
  a new run, `{"status": "already_running", "refresh": <progress>}` when the
  session has a live run, or `{"status": "refused", "reason": ...}`. The
  reasons: `busy` (the session row or the site mutex is held), `site_cap`,
  `user_cap` (counting live runs only: a run whose lease or deadline has passed
  holds no slot), `refresh_running` (#72's Refresh holds the session; with a
  `message`), `disabled`, `no_worker`, `queue_unavailable`, `not_ready` (the
  session is not Ready), `permission` (the requester has no access), `phase2` (a
  Phase 2 run is in progress), and for a resume `not_resumable`,
  `already_resumed`, `retry_limit`. `not_ready`, `permission` and `phase2` are
  answered before any progress is shown. An unusable site setting raises an
  error naming it. A user refresh with no mutex row raises
  `JournalUnavailable`, whose message names the repair command.
- `cancel_refresh(run_id, *, docname, requested_by)` answers
  `{"status": "cancelled", "refresh": <progress>}` or
  `{"status": "refused", "reason": "busy" | "not_running"}`; a `run_id` that is
  not a string of 1 to 140 characters names no run (`not_running`).
- The progress dict (`public_state`) adds `stalled` (the lease or deadline has
  passed; `state` then reads `interrupted`), `gated` and `excluded`, beside the
  counts, `usage`, `end_reason` and `breaker_kind`.
- `recover_pending()` returns `{"interrupted", "dispatched", "busy", "failed"}`.
  `live_run(docname)` returns the session's live run or None.
  `refresh_state(docname)` returns the progress dict of the session's newest run,
  or None; it only reads, and the caller checks access to the session.
- `suggest_fix(..., usage_out=)` is the one additive keyword on a #72 helper:
  a `Usage` that becomes the call's usage, so the caller counts every attempted
  call. Without it nothing changes.
- `api.refill_ai_suggestions` (#72's Refresh) now answers
  `{"ok": False, "busy": True, "message": ...}`, without counting or billing,
  while the engine holds the session.

### Upgrade notes

- Nothing calls the engine yet: existing refresh behavior stays synchronous.
  The wiring follow-up must land before release; profiling isolation is
  completed there.
- Normal deployment migration installs the three internal DocTypes. The seed
  (`optimus.patches.v0_12_0.initialize_ai_refresh_store`, in `[post_model_sync]`)
  adds the admission mutex and, on PostgreSQL, any missing journal index; install
  runs it too, and every later `bench migrate` runs it again. A missing journal
  table fails every admission; a missing mutex row fails a user refresh closed.
  The repair is `bench --site <site> execute optimus.patches.v0_12_0.initialize_ai_refresh_store.execute`.
- Do not run `bench trim-database` during a rollback you may undo: it drops the
  journal tables, and with them the uncertain attempts that keep an unknown
  provider call from being sent again.
- Upgrading from 0.12.69 keeps `ai_steps_tokens` as a 32-bit Int (the engine
  clamps what it stores), so this change requires no Optimus Session column-type
  rebuild. A site that deployed the earlier draft with a nullable Long Int is
  different: migration narrows that column and can rebuild the table. Back up
  first and, before migrating, replace its NULLs with zero using the appropriate
  statement below. Check any values outside the signed 32-bit range before
  narrowing; the NULL update does not repair those values.

  MariaDB: ``UPDATE `tabOptimus Session` SET ai_steps_tokens = 0 WHERE ai_steps_tokens IS NULL;``

  PostgreSQL: `UPDATE "tabOptimus Session" SET ai_steps_tokens = 0 WHERE ai_steps_tokens IS NULL;`
- Data retention: the journal is not pruned. Each run keeps `requested_by` (and
  `cancelled_by`), user ids that outlive the session's own retention sweep, until
  the privacy follow-up (#75) decides retention.
- AI Quality runs the journal checks on MariaDB 10.6, MariaDB 11.8 and
  PostgreSQL 16; the PostgreSQL role must be a superuser. See
  [background engine details](docs/AI-REFRESH.md) for transactions, queue
  requirements, the runbook and the remaining deployment work.

## [0.12.69] - 2026-10-03

### Changed

- Classify AI provider errors consistently. Request-validation retries can
  remove temperature or rename the output-token parameter, at most once each,
  within a shared request budget. Network failures are not retried. Known
  reasoning models keep the provider-aware output cap; inline thinking is
  removed before an answer is processed.
- A prompt that does not fit the model's context window is a `context`
  failure, before sending or from the provider; it was `config`. A window too
  small for any Optimus prompt stays `config`, and an unknown provider is now
  `config` (it was `unknown`). `AiFixError.fatal` stays True for `auth`,
  `quota`, `not_found` and `config` (`AI_FATAL_KINDS`) and is the one list of
  failures that need the operator first; `context` is not fatal, so one
  oversized prompt never stops the other findings.
- A content-moderation refusal is a new, non-fatal `refused` kind: a 400 or
  403 whose reply says the input was flagged (OpenRouter's moderation 403,
  with `flagged_input`) or Azure's `content_filter`. A flagged prompt was
  `auth` (fatal) on a 403; any other 401 or 403 stays `auth`.
- AI failure messages are translated, say what happened and what to do next.
  A context failure names the cause and, for a hosted provider, no longer
  points at Ollama settings. A timeout names the request's whole budget in
  whole seconds, not the fraction a retry or a guardrail re-ask had left. A
  connect timeout that had the full 10 seconds to connect (as the first
  request of a 10-second Request timeout does) is a reachability
  (`transport`) failure, not a slow model; one that had less of the request's
  budget left (a parameter retry, a redirect, a re-ask) is a `timeout`. A
  rejected request names the Base URL only for a provider whose Base URL you
  set, and a hosted provider's 404 names only the Model (its Base URL is
  built in). A reply with no text, or an empty one, says to try again or
  choose another Model. A timeout says where Request timeout (seconds) lives:
  Optimus Settings > AI Fix Suggestions > Privacy & Operations. The provider's
  reply follows as "The provider replied: ...", without the old ".:" join. An
  unexpected error names only its type, and its Error Log row records where it
  happened as plain `file:line:function` frames. A transport failure's row
  keeps only the error types (`ConnectionError (NameResolutionError)`), never
  the message, which can quote a URL that carries a key.
- The guardrail re-ask reuses the parameter changes its first call needed
  (temperature dropped, `max_completion_tokens`), so it no longer repeats a
  rejected request. Nothing is kept from one suggestion to the next.
- Regenerate Reports uses stored answers and does not call the model. Report
  regeneration and step humanization read recording JSON without loading
  Python trees or sidecars. Use Refresh AI suggestions for new answers. Its
  confirmation now says so: it does not re-run the analyzer and does not call
  the AI provider, saved AI suggestions are kept, and a Ready session is
  pointed at AI > Refresh AI suggestions when AI is enabled (a Failed session,
  or a site with AI off, is not, because the button is not shown there).
  README and AI-FIXING say the same.
- Phase 2 no longer asks the AI for fixes for the Hot Line findings it adds
  (its report re-render used to fill missing suggestions when AI suggestions
  were on by default). Run AI > Refresh AI suggestions on the Ready session to
  fill them in; the background refresh will queue a missing-only refresh for
  it.
- The Error Log row of a failed AI call opens with `kind=`, `fatal=` and a
  short fixed `hint=` for the kind and adds `tokens=` when the failed call was
  billed. A provider failure's row (`optimus ai_fix`) also has the request's
  `provider=`, `where=` and `status=`, and, for a call that went through the
  parameter retries, `attempts=` and `dropped=` (the parameters changed); a
  failure after the reply arrived is the step's row and has no request lines.
  Every AI Error Log title now starts with `optimus ai`, so one search finds
  them all: `optimus humanize_steps`, `optimus humanize_steps fetch`,
  `optimus AI re-render`, `optimus regenerate_reports fetch`, `optimus
  recording cache read`, `optimus load recordings bundle` and `phase 2
  re-render failed` are now `optimus ai humanize_steps`, `optimus ai
  humanize_steps fetch`, `optimus ai re-render`, `optimus ai
  regenerate_reports fetch`, `optimus ai recording cache read`, `optimus ai
  load recordings bundle` and `optimus ai phase 2 re-render`. The analyze
  warning, the Refresh toast and AI-FIXING say to search for titles starting
  with `optimus ai`, and AI-FIXING section 5.3 lists every title (a test keeps
  that list equal to the titles the code writes). The runbook table in 6.5
  gives every kind, its `fatal=` value as the row spells it (`True` or
  `False`), the symptom and the action. The reply body is never in a row.
- The analyze-time warning for findings that got no AI suggestion names the
  first failure's kind and what to do (for example "The first failure was
  quota: The provider account is out of credit or quota. Top it up, then
  refresh."), instead of "provider error or timeout" for every failure.
- The model-window figures in the AI-FIXING troubleshooting entry are
  current: about 2,760 tokens for a fix suggestion and 2,168 for the Steps to
  Reproduce rewrite.
- Internal: the recording readers and Phase 2's re-render use the one
  capture-then-log helper (`analyze._run_ai_step`) and the shared interrupt
  guard (`safe_call.InterruptGuard`); an RQ job timeout in a recording read now
  writes its Error Log row before it stops the job. The unused
  `_backfill_ai_suggestions` is removed.
- One selection of the findings an AI refresh asks about
  (`analyze.eligible_findings`; `_run_ai_backfill` now uses it, so there is no
  second copy). A stored answer is `missing` (nothing stored), `current` (an
  answer with suggestion text made with this prompt version or a newer one,
  the same rule as the report's "earlier version" footer; a newer answer is
  not downgraded, and a float, boolean or string version is outdated) or
  `outdated` (unparseable, an older version or no suggestion text). An answer
  whose code the guardrail removed is a usable, current answer. The Refresh AI
  suggestions button still regenerates every eligible finding
  (`regenerate_all=True`, so it also overwrites current and newer answers);
  skipping current answers applies to a selection made without
  `regenerate_all`, which the background refresh will use. Order: missing,
  then outdated, then current; inside each, High severity first (a blank
  severity as Low, an unrecognised one last), then the larger impact, then the
  older answer. It returns a list that also carries `gated` and `excluded`,
  the counts `refill_ai_suggestions` reports. Corrupt stored text is now
  outdated in both paths (a missing-only run leaves it, a full regenerate
  redoes it).
- The resume time of `eligible_findings(requested_at=)` is read the way Frappe
  stores it: a naive datetime is in the site's System Settings timezone, an
  aware one keeps its offset (it was read as UTC, which skewed the cutoff by
  the site's UTC offset). A value of another type, or a string that is not a
  date, raises instead of silently meaning "no cutoff". Stored `generated_at`
  times are UTC.
- Reading recordings for report regeneration and the Steps rewrite keeps only
  the recordings in memory (about 78 MB for a 1 GB bundle on a real site, from
  1.06 GB), reads the bundle once per Refresh across the Steps rewrite and the
  re-render, and shares the bundle shape reader with the full loader, so the
  older bare uuid map is read the same way in both.
- Add explicit session
  attribution (`session_uuid` / `docname` on `suggest_fix` and `humanize_steps`),
  and portable atomic usage/counter helpers for background work. Refresh AI
  suggestions now attributes its fix calls explicitly and records each call's
  tokens with its answer (see Fixed); analyze and the Steps to Reproduce
  rewrite are still charged to the session being analyzed or refreshed. A
  counter increment runs in a savepoint inside the caller's transaction: a
  failed increment is rolled back alone and logged, and the answer it paid for
  is kept; that call's tokens are then missing and the Error Log row records
  them. It is raised only when the whole transaction is already gone (a
  MariaDB deadlock, 1213, or 1020 "Record has changed since last read", which
  MariaDB 11.8 raises by default; Frappe raises both as
  `frappe.QueryDeadlockError`), and only to a caller that records spend
  itself, which tries its short write again: a per-call charge keeps the
  reply. An explicitly attributed call's Error Log rows are filed under its
  own session (a `docname` alone is enough), never under the session the
  worker served last; only an unattributed call's rows use that one. A billed
  call stopped by an RQ job timeout leaves `suggest_fix` / `humanize_steps`
  with its `usage` on the fresh timeout, and only there: the caller reads it
  from the exception it catches.
- Count each AI call's tokens once, into one session. A call without explicit
  attribution is charged to the session being analyzed or refreshed; a caller
  that attributes a call explicitly records its tokens itself
  (`analyze._add_ai_spend`), and that call is never charged to another session.
  The Steps to Reproduce rewrite is charged whether or not its caller asks for
  the usage (`humanize_steps(usage_out=None)` used to skip the charge), and a
  failed rewrite reports only its own tokens.

### Fixed

- A Phase 2 run that was saved as Ready is never marked Failed afterwards. If
  the report re-render that follows fails, or the job is interrupted during
  it, the run stays Ready with the warning "The report re-render did not
  finish. Use Regenerate Reports on this session to refresh it."; the job
  timeout still stops the job, and the run's Redis state is dropped before the
  re-render instead of after it. The same holds for an error that leaves the
  save after its COMMIT (an `after_commit` callback that fails, a job timeout
  in that instant): the run's status is read again from the database, and a
  committed Ready run keeps its status and gets the warning. A session deleted while its Phase 2 run was
  being analyzed leaves one line in the `optimus` log instead of nothing.
- Keep reported token usage when a response is unusable or later validation
  fails. Preserve fresh RQ timeouts and the existing failure-log marker.
- Keep recording-read failure logs outside exception handlers, and propagate
  RQ timeouts instead of swallowing them. A Redis read failure falls back to
  the saved recording bundle.
- Phase 2 report regeneration uses the internal render helper without a
  second HTTP permission/rate-limit gate. The 24-hour analysis health metric
  uses the session stop time, independent of later AI updates.
- Keep the Steps to Reproduce tokens in a session's AI Tokens Spent. Analyze
  added them, then saved the session with the count it had loaded earlier, so
  every analyzed session lost them. Any save of a session now keeps the stored
  AI Tokens Spent and AI Refresh Count.
- Record AI token spend with portable SQL that also runs on Postgres. A failed
  spend update writes an Error Log row (`optimus ai spend`) instead of being
  dropped silently, and an RQ job timeout during it stops the job.
- Count a Refresh AI suggestions run with one atomic increment, committed
  before the refresh calls the provider, instead of a read-modify-write.
- Refresh AI suggestions writes each answer and the tokens of the call that
  made it in one short transaction, committed before it asks about the next
  finding. On MariaDB 11.8 (`innodb_snapshot_isolation` is on by default), a
  write to the session row by anything else during a refresh (a Phase 2 run
  finishing, a Desk save) made the next spend charge fail with 1020 ("Record
  has changed since last read"), which rolls back the whole transaction: every
  answer of that refresh not yet committed was lost, and the toast still
  counted it as added. The write now starts after the provider call's read
  view is gone, is tried again from a rollback when the database ends the
  whole transaction (`frappe.QueryDeadlockError`, at most three tries; the
  provider is never asked again), and `added` counts only committed answers
  (an error raised after the COMMIT, by an `after_commit` callback, is
  checked by reading the answer back, so a saved answer still counts).
  A billed reply that turned out unusable is charged at once. No transaction
  stays open across a provider call, so the Steps to Reproduce call no longer
  runs while the refresh holds the session row.
- A failed Steps to Reproduce rewrite on Refresh AI suggestions now writes an
  Error Log row (`optimus ai humanize_steps`, as at analyze) and the toast says
  why ("Steps to Reproduce were not rewritten: ..."); it was silent. The
  reason is shown as text, never as HTML. An unexpected error there no longer
  fails the whole refresh after its answers were saved, and the tokens of a
  billed but unusable reply are committed at once.
- Only one Refresh AI suggestions runs per session at a time. A second click
  while one runs is answered "A refresh is already running for this session"
  at once, before the refresh is counted or the provider is called; two
  overlapping refreshes billed every finding twice and overwrote each other's
  answers. The flag is a Redis key (`optimus:ai_refresh:<session_uuid>`, taken
  with `SET NX EX`) that only the refresh holding it releases; it expires on
  its own after the longest a refresh can run, and a Redis failure lets the
  refresh run without it.
- Treat Moonshot/Kimi's HTTP 429 `exceeded_current_quota_error` (a spent
  balance or a suspended account) as exhausted quota, not a rate limit to wait
  out.
- Recognise more context-limit replies: Anthropic's "prompt is too long" and
  "input length and `max_tokens` exceed context limit", Moonshot's "exceeded
  model token limit", and the `context_length_exceeded` and
  `exceed_context_size_error` codes. They are no longer sent through the
  parameter retries. `max_tokens` is renamed to `max_completion_tokens` only
  when the reply says the parameter is not supported (or carries the
  `unsupported_parameter` code and names `max_tokens`), not for a value error
  such as "max_tokens is too large".

### Upgrade notes

- Background refresh jobs and persistence before optional AI work are still
  pending follow-up changes. Refresh remains synchronous in this change.
- Request read timeouts measure socket inactivity, not a strict wall-clock
  deadline. Worker time limits remain necessary.
- No migration. Steps to Reproduce tokens already lost on earlier sessions
  are not restored.

## [0.12.68] - 2026-10-02

### Changed

- Make index-advice and gate failures diagnosable. The `optimus: index advice failed` log
  line now names `(finding type or table: error type)` pairs (deduped, at most 10) and, like
  the new `optimus: hot-line gate failed: <type>` and `optimus: evidence read failed for
  <table>: <type>` lines, is written at ERROR, the lowest level a production site keeps. A
  table whose evidence read raised says Optimus could not read it, not that it has no
  DocType. The auto-analyze warnings and the Refresh toasts say what happened and where to
  look (Error Log titles `optimus ai auto-suggest` and `optimus ai backfill`), name the
  setting "Excluded finding types", point at AI > Refresh AI suggestions, and no longer count
  index findings as "not sent to the AI". AI-FIXING 6.5 has a runbook table for the new
  signals.
- Build index advice from analyzer evidence, without an AI call. One advisor serves
  index findings and per-table cards, so they always agree. It reads each field's
  Unique flag and type, the real column types, the table's existing indexes and the
  finding's EXPLAIN key first, and never takes the Search Index flag as proof of an index
  (on Postgres a Search Index is named after the bare field, schema-wide, so only one
  table gets it). A finding recipe's equality columns are put in one fixed order (business
  columns, Check fields, creation and modified, then a column that cannot lead, each by
  name), so the same filter in any predicate order gives one recipe and one index name; a
  table card keeps the analyzer's most-used-first order. A recipe of several columns gets
  no code when an existing index starts with its equality columns in any order and then
  its range or sort columns in order (ERPNext's GL Entry and Stock Ledger Entry composites
  are no longer duplicated), when an equality column is unique on its own or a unique
  index's columns are all among its equality columns, or when an existing index serves
  every column but its Check fields (Frappe's creation index serves `creation > ? AND
  is_return = ?`; the text says a Check field usually matches most rows and names the
  index that helps a query for the rare value, since Optimus cannot see the values); a one-column recipe also when its column is unique on its own, leads an
  index or is the index EXPLAIN names. A lookup by `name` (the primary key), or by
  `parent` on a child table whose real index list has an index that `parent` leads
  (MariaDB adds one to every child table, Postgres none), gets no code, but only when the
  key is compared with a value (`?`, a literal, an IN list or subquery, or another table's
  column the query fixes to a value): a join condition such as `pr_item.parent = pr.name`
  is no lookup, since the database may read either table first. A recipe wider than four
  columns keeps the columns of an existing index first, then by field type, Check fields
  last, and names the rest; if that would leave out every column of an index the query
  fixes that is unique, or whose lead column ranks by field type at least as well as the
  weakest kept column (GL Entry's voucher_detail_no_index), there is no code, since a new
  index cannot narrow the rows further (a Select index left out behind Link columns may
  match many rows, so the recipe stays). `!=`, `<>`
  and `NOT` never narrow an index. A sort column the index cannot return in order is left
  out rather than appended, but a captured `IN (?)` (Frappe's recorder collapses every IN
  list to one placeholder) may be one value, so it keeps the sort with a hedged lead. An
  existing sort-serving index on a Filesort finding was rejected by the optimizer, so the
  range recipe is given and names that index, unless the query has a LIMIT; that kept
  verdict names the range recipe and needs an index that returns the rows in the order of
  the whole ORDER BY. The capture-time EXPLAIN is no evidence: MariaDB's possible_keys
  never lists an index that only serves ORDER BY, and a Postgres plan node names only the
  index it used. A sort recipe that keeps only some sort columns (the cap left the rest
  out) gives way to the recipe without the sort, and no lead says the rows come back
  sorted unless every sort column is in the index or fixed by the filter. A Filesort
  recipe of sort columns only, for a query with no LIMIT and no filter it narrows, gets no
  code, since the database rarely walks a whole index instead of sorting. A column the table only feeds into a LEFT JOIN that
  the WHERE keeps a LEFT JOIN is no index candidate. A missing column, a MariaDB reserved word on MariaDB (Postgres
  quotes names; such an entry is Postgres-only), a JSON field (MariaDB reports it as
  longtext, so the field type decides), a leading text column on Postgres, a first column
  alone wider than the key limit (3072 bytes; 2704 on Postgres), a query over 4 KB (Missing
  Index excepted), or a query shape an index cannot use (OR, a leading-wildcard LIKE, a
  function, CASE or arithmetic around the column) gets an explanation and no code. A query
  Optimus cannot read, a UNION that filters the table in more than one branch, a WHERE
  column the SQL parser did not report (an unquoted `account`, `user`, `type`, `date` and
  others, or an unqualified column of a query on several tables, when the filter shape lets
  an index use it; the only table of the main FROM gets such a column advised instead, and
  its ORDER BY or GROUP BY columns the parser left out too, in the clause's order),
  and a table Optimus has
  no information about (tabSessions, tabSeries, a removed DocType) say so, and
  a card then opens with "Optimus cannot say whether this index would help." instead of
  "Do not add this index.". For an existing index the text names only a filter shape the
  query has, and a card or Missing Index finding is never told to rewrite a filter. A
  trailing `creation` or `modified` column never makes a recipe "no code". Trailing columns of a wide key are left out until it fits, and the note names them.
  Columns are ordered equality first, then either one range column or the sort/group
  columns, not both; a Filesort or Temporary Table index serves the sort and says the
  range filter cannot also use it, except a Filesort query with no LIMIT, which reads every
  row it matches, so the range filter wins and the note says the sort stays. A single non-text column of a field you control on MariaDB
  (an app in Tracked Apps, a Custom Field or a DocType created in the UI) gets "tick
  Search Index"; a Custom Field your app creates in code gets `"search_index": 1` in its
  `create_custom_fields()` dict. Every other index becomes one entry of a generated, idempotent
  `ensure_indexes()` for your app, registered as the last item of `after_install`, `after_sync`
  and `after_migrate` (a hook set as a string becomes a list that keeps the string first, since
  a pasted list would replace it): a short, table-unique `index_name`, a `db` stamp on an entry
  that is right on only one database,
  `table_exists`, `has_column` and `has_index` guards, a commit per entry, an Error Log row
  instead of a failed migrate, and "if the file exists, add only this entry" guidance. For
  another app's single column on MariaDB the entry builds `<field>_index` itself, unless the
  column already has a single-column index of its own, and only then writes the `search_index`
  Property Setter. It never calls `updatedb`: a setter committed before a failed build made the
  owner app's next DocType sync retry the build outside the guard and fail the migrate, and an
  index Frappe had named `<field>` re-ran the sync on every migrate. A failed entry rolls back,
  writes its Error Log row and commits it, then rolls back again, each step on its own, so a
  failed log write never leaves a Postgres transaction aborted for the next `after_migrate`
  hook. The row's title starts with the index (or field) name and the error type and ends
  with the DocType, so the 140-character cut can shorten only the DocType. The once-only
  "skipped on this database" row is looked up by Error Log's reference columns, which MariaDB
  indexes, not by a scan of the unindexed title; on Postgres Frappe's Search Index names are
  schema-wide, so Error Log may have no such index and the lookup can scan it. Index
  builds wait at most 300 seconds for a table lock (an install has no cap), and the old
  setting comes back afterwards. An entry without a `db` stamp carries the Postgres caveat
  too.
- Retire the index-only AI prompt, helpers and refresh step, and the system prompt's
  own index rules. Slow Query prompts carry the deterministic advice as data. The
  index-AI Settings field is read-only, has no effect and is labelled "retired".
- Limit AI finding fixes to N+1 Query, Slow Query, Redundant Call and Hot Line. A Hot
  Line goes to the AI unless it sits in framework code, Phase 1 named its callee, or
  Phase 2 measured at least 1000 microseconds per hit on a line that calls a
  non-builtin; a gate that raises fails closed. Framework N+1 and index findings do
  not call the model, and the report says why.
- Correct the Redundant Call walk: sidecar stack paths are cut to apps-relative form
  (absolute bench paths no longer hide user code) at the bench's apps dir, the `/apps/`
  followed by `<app>/<app>/`, so an `apps` package inside an app keeps its path. Each
  finding is anchored on its most frequent callsite that loops on its own (reaches the
  threshold within one action), else its most frequent callsite, a user one before a
  framework one, so a per-request line that outnumbers a loop no longer hides it. Its
  count, title and severity count only that callsite's calls, which must reach the
  threshold within one action on their own: one user call beside an ERPNext loop no
  longer reports the loop's 31 calls as its own, and the loop is suppressed as framework
  code. When no callsite loops, nothing is blamed on framework code; a callsite whose
  calls reach the threshold only across requests gets the per-request note.
  Optimus's own calls are skipped (its settings read on every recorded query became
  a false "Redundant cache lookup" on the user's query line). New findings are stamped.
  Older unstamped findings keep a stored suggestion with a re-record note and are not
  sent to the AI.
- Ground finding prompts in the enclosing function when it fits within 80 lines,
  otherwise 24 lines either side. Loop facts come from the whole file's AST (the loop
  chain, comprehension and while shapes, subscript and formatted-SQL writes, a caller
  hint for a line in no loop), cover only lines the trimmed prompt still shows and sit
  inside a data block. Prompt version 4 marks older displayed suggestions as outdated.
  A container changed in place by `update`, `append`, `setdefault` and the like counts
  as a variable that changes in the loop when the call reads it (not a query-builder
  receiver, and `doc.append("items", row)` changes only `doc.items`). The file is parsed
  once per run and shared by its findings. Source lines split on `\n` only, as Python
  numbers them, so a form feed or U+2028 in a file no longer shifts every later line.
- Hot Line gate: the opener of a multi-line call (`total = sum(`, `if any(`) that
  reaches the per-hit threshold counts as calling something unnamed, since its callee is
  on a line the gate does not see, so it is gated instead of sent to the AI. A line
  whose call runs once per item of its own comprehension or generator (in the element,
  a filter or a later iterable, not the first iterable or an argument beside it) gets a
  note that the line runs its own loop over its items and the time is that loop, with
  no item count, instead of blaming the call inside it.
- Refresh AI suggestions puts missing or outdated suggestions first, skips excluded
  types and reports gated and excluded counts in its toast. Only a `not_eligible`
  `AiFixError` is a skip; `config` and every other kind is a logged, counted failure.
  The analyze-time AI step touches the single-flight flag before every call, only
  while it holds it, and caps each call at 240 seconds (below the flag's lifetime).
- Read the analyze single-flight flag from Redis on every check, not from the RQ job's
  `frappe.local.cache`, which kept the first value read for the whole job. A run whose
  flag lapsed no longer writes over or deletes the next session's flag, and on Frappe v15
  a finished run frees the flag instead of making the next analyze wait up to 5 minutes.
  The flag is taken with one atomic `SET NX EX`, so two analyses starting together no
  longer both take it, and renewed with `EXPIRE`; a session that already held it goes on
  only if the renewal confirms it still does. A heartbeat that fails or finds another
  session's flag writes one `optimus` log line per run, and the janitor's note on a stuck
  Analyzing session names a lapsed analyze heartbeat as a possible cause.
- A finding or card whose index advice cannot be built shows a neutral note with a next
  step (check the query with EXPLAIN; if it keeps happening, send the bench log line
  "optimus: index advice failed" to the Optimus maintainers), and the failure is counted
  in the bench log. The report and the export share one advice step, and one parser per
  render or export memoises each query's alias map, so a query behind several findings is
  parsed once (that second parse took 42 to 69 percent of the recipe stage).
- An index finding's title, description and action-plan step follow its advice, at render
  time and in the export, because the analyzers bake "Add index on ..." and "add this
  index in a database migration" in before any advice exists: a Missing Index with no code
  is "Index on <table>(<column>): no new index recommended" with the step "Check the query
  with EXPLAIN", an EXPLAIN-family finding with no code drops "Adding an appropriate index
  is usually the fix", and a Missing Index with code points at the steps under How to fix.
  Stored findings keep the analyzer's text; advice that is no verdict gets a neutral
  "cannot say" line instead. A Filesort or Temporary Table finding names why the sort or
  temporary table stays: an aggregate ORDER BY, a GROUP BY and ORDER BY that differ, a
  DISTINCT, a column of another table, no ORDER BY or GROUP BY on this table, a metadata
  column. With Tracked Apps empty, a non-framework
  app's Property Setter entry says "if <app> is your app, tick Search Index on the field
  instead; set Tracked Apps" rather than "do not edit it".
- Read index evidence and word index advice with more care. An index list that comes back
  empty for a table with columns is a failed read (every DocType table has a primary key,
  and the database adapters turned a failed `SHOW INDEX` into an empty list, so the advice
  could give code for an index that already existed): the report says Optimus could not
  read the table's details and the bench log gets `optimus: evidence read failed for
  <table>: EmptyIndexList`. A job timeout in a column or index read is no longer read as an
  empty list: it escapes the report render and the export (analyze's analyzer loop and its
  report step, which Regenerate Reports also runs, still catch every exception, log it and
  go on). On Postgres a table's whole evidence read runs under a savepoint, so a failed
  statement no longer aborts the render's transaction. The FROM-clause reader no longer takes a
  qualified ON column (`ON gl.voucher_no = p.name`) for a table name, which kept a joined
  table out of the check for columns the SQL parser dropped and gave a false "already leads
  an index" on joined GL Entry queries; they now say Optimus could not read the filter. A
  list-view query on a Check field that sorts with a LIMIT (`is_return = ? ORDER BY
  creation DESC LIMIT ?`) gets `(is_return, creation)` again, with a note when the field is
  compared with `=`, instead of a false "already serves this filter and sort", and an index
  that serves only the range or sort column is never said to serve a filter of Check
  fields. A self-join (the table read more than once in the main FROM) gets no code and
  says Optimus could not read how the query filters. A `!=`, `<>` or `NOT` filter on its
  own, a bare `NOT col = ?` included (so `NOT name = ?` is no lookup by name), gets the
  Check-style hedge ("if the rows this query looks for are rare, an index on (project) can
  help") instead of "an index would not help". An anti-join (`LEFT JOIN ... WHERE c.name
  IS NULL`) stays a LEFT JOIN, so its joining column is no index candidate, and with no
  other filter left the finding says Optimus found no filter an index could use instead of
  keeping the analyzer's "Add an index" hint. A sort or group recipe whose equality column
  only a join binds (`si JOIN tabCustomer c ON c.name = si.customer WHERE c.territory = ?
  ORDER BY si.posting_date`) gets no code and says Optimus could not read how the query
  sorts, never that the rows come back sorted. The texts name only the filter shapes and
  the sort cause the query has, with only their rewrites, never call one column a
  composite, and on a card or a Missing Index finding speak of the slow queries; a card
  whose no-code only hedges on Check fields opens with "Optimus cannot say whether this
  index would help.". A Filesort or Temporary Table lead whose index keeps the sort or the
  temporary table opens "This index narrows the filter, but", and the finding loses
  "Adding an index that covers the ORDER BY clause usually fixes it" and its "Avoid the
  filesort" step, with a note that the index does not remove the sort (or may not, when
  the sort comes from elsewhere in the query). A Missing Index with no verdict is titled "Index on <table>(<column>):
  Optimus cannot say".

- Operability fixes for the index advice. The Hot Line gate note tells the reader to send
  the `optimus: hot-line gate failed` log line. The generated `ensure_indexes()` writes one
  line when the index fails and its Error Log row cannot be written either, and on Postgres
  commits right after it restores the lock timeout, so a later hook's rollback cannot leave
  the 300 s cap on. The runbook names the 300 s lock wait as a cause. Evidence-read
  failures past the first 10 tables get one "and N more tables" line. A loop-facts or AI-path
  index-advice crash leaves one deduplicated log line. The recipe-failure and analyze
  heartbeat lines go through `safe_call.log_error_line`, and a run that never held the
  single-flight flag says it "does not hold it". The Refresh AI suggestions toast no longer
  says "Nothing to refresh." when calls failed. One shared `cut_at_bench_apps` helper in
  `analyzers/base.py` replaces three path cuts. AI-FIXING section 9 lists the split modules.
  A malformed hand-edited `INDEXES` entry (no `doctype`, a typo'd key, not a dict) no longer
  fails `bench migrate` from inside the failure handler: the Error Log row falls back to a
  title without the entry. A join column pinned only by an `IN` list or subquery counts as
  join-bound for a sort recipe (no verdict instead of "the rows come back already sorted").

### API

- `optimus.api.refill_ai_suggestions` no longer returns an `indexes` result; its
  `fixes` gains `gated`, `excluded` and `skipped_ineligible`.
  `optimus.api.ai_capabilities` always reports `indexes: false`.
- `optimus.api.export_session` no longer exports `suggested_ddl` or `ai_index`.
  Index-family findings carry `index_advice` and, when advice exists, a `fix_hint`
  taken from the report text (otherwise the stored hint stays and `index_advice` is null),
  and the report's `title` and `customer_description` (a no-code Missing Index is not
  titled "Add index on ..."); `index_advice` has an `unknown` flag (no verdict: Optimus
  could not tell, or the advisor failed) and a `sort_stays` value (`"stays"` or `"may
  stay"` when a Filesort or Temporary Table code leaves the sort or the temporary table in
  place, or may, else `""`); a table's
  `recommended_index` gains `requested_columns`.

### Upgrade notes

- Regenerate Reports rebuilds index advice and the older-suggestion notices without
  changing stored suggestion JSON. Index-family, Framework N+1 and gated Hot Line AI
  suggestions and the table index-AI advice of earlier versions are hidden; their
  tokens still count in the report's AI token total.
- To apply index advice, save the generated `optimus_indexes.py` in your app and add
  its `ensure_indexes` as the last item of `after_install`, `after_sync` and
  `after_migrate` in hooks.py, turning a hook set as a string into a list that keeps the
  string first. If the file exists, add only the new entry to its `INDEXES` list. A
  fixture-shipped Custom Field is indexed right after fixtures sync on install. To remove
  an entry, delete it from `INDEXES`, drop its index, and for a Property Setter entry
  delete the `<DocType>-<field>-search_index` Property Setter; `bench --site <site>
  uninstall-app` (and later `bench remove-app`) removes neither, and a `before_uninstall`
  hook can drop them (docs/AI-FIXING.md section 2.3).
- On Postgres, Frappe's schema sync can drop a Search Index named after a column of a
  new composite index on another table until that table syncs again (a Frappe issue);
  check `pg_indexes` after `bench migrate`.
- Re-record flows with older Redundant Call findings to obtain corrected callsites.
- This change does not move AI work out of analysis or add a persistence
  checkpoint before optional AI calls. Those changes remain follow-up work.

## [0.12.67] - 2026-10-02

### Changed

- **AI finding suggestions validate proposed code before storing it.** One
  bounded repair request handles fabricated diffs, unsafe code and checked
  Frappe rule violations. Code that still fails is removed with a profiler
  note; advisory rules retain the code. Set `optimus_ai_reask` to `false` in
  site_config to disable the repair request.
- **AI prompts fit the provider's context window.** Captured data is
  delimited, optional context is dropped before source lines, and non-ASCII
  text is budgeted conservatively. Output-limit stops remove incomplete
  code. Anthropic requests use a static cacheable prefix and count cache
  tokens in usage.
- Session and Phase 2 starts now allow 10 requests per user per minute, their
  stops allow 20, and Phase 2 retries allow 5. Retry batches accept at most
  5 entries, deduplicate runs and stop on a rate-limit refusal. Recovery
  cancellation remains unlimited. Override limits with `optimus_rate_limits`
  in site_config, as described in 0.12.66 below.

### Fixed

- Guardrails inspect Python code regardless of its fence label and ground
  diffs in every section. Existing SQL in context cannot authorize an
  additional raw SQL call, and enqueueing with after-commit explicitly
  disabled is flagged.
- Index suggestions use the provider's output budget and reject prompts
  that cannot fit. A reported zero prompt-token count triggers the silent
  truncation note; missing usage does not.
- Call-tree SQL totals exclude the Error Log hook's own reads, matching the
  other query summaries.

### Upgrade notes

- Restart web and background workers together after deployment. Existing
  stored AI suggestions continue to render; refresh them to apply the new
  guardrails. Follow the security migration and restart runbook in 0.12.63
  when deploying these changes with the preceding security fixes.

---

## [0.12.66] - 2026-10-01

### Removed

- **Four unused AI endpoints.** `optimus.api.suggest_fix`,
  `optimus.api.backfill_ai_fixes`, `optimus.api.humanize_steps` and
  `optimus.api.suggest_index` are gone. Nothing in Optimus called them since
  the session form's single "Refresh AI suggestions" button
  (`optimus.api.refill_ai_suggestions`) replaced the per-section buttons. A
  script that still calls one now gets a "Failed to get method" error; call
  `refill_ai_suggestions` (POST, `session_uuid`) instead. The AI library
  functions behind them are unchanged.

### Changed

- **Optimus Users can run AI and session actions on their own sessions.** A
  user with the Optimus User role can now run Refresh AI suggestions,
  Regenerate Reports, Retry Analyze and the Phase 2 start, stop and retry
  actions on sessions they recorded. Before, most of these failed for anyone
  who was not a System Manager. A user the session is shared with for editing
  can run them too; a read-only share still only lets the user view the
  session. The Optimus Session permissions themselves are unchanged.
- **Mutating API endpoints accept POST only.** `refill_ai_suggestions`,
  `regenerate_reports`, `retry_analyze`, `test_ai_connection`, `start`,
  `stop`, `mark_onboarding_seen`, `start_line_profile_pass`,
  `stop_line_profile_pass`, `retry_phase2_analyze`,
  `retry_phase2_analyzes_batch` and `force_stop_phase2` now reject GET, so a
  link on another site can no longer trigger them. The Desk UI already used
  POST; scripts that call these endpoints with GET must switch to POST.
- **Rate limits are per user.** Limits used to be per IP and could be bypassed
  by adding a form field. Defaults: `refill_ai_suggestions` 6 per hour;
  `regenerate_reports` 30 per minute; `retry_analyze` 5 per minute;
  `test_ai_connection` 10 per minute; `download_pdf` and `export_session` 20
  per minute. Override any of them in site_config:
  `"optimus_rate_limits": {"refill_ai_suggestions": [12, 3600]}`.
- `retry_analyze` on a session that is not Failed now returns an error instead
  of `{"retried": false}`.

### Fixed

- Refresh AI suggestions no longer fails with a permission error after the AI
  calls already ran (and were billed): the final report re-render no longer
  re-checks permissions. If that re-render fails, the AI results stay saved,
  the error is logged and the response says `regenerated: false`.
- The Phase 2 re-render after analysis now works for session owners.
- The Optimus Settings "incomplete AI config" warning reads which providers need
  an API key from the provider table instead of a hard-coded provider name.
- The "No Optimus Session found" message no longer echoes the requested id
  unescaped.

### Internal

- One permission gate (`permissions.may_act_on_session` plus
  `api._session_action_gate`, `_ai_session_gate` and `_phase2_run_gate`)
  replaces five copy-pasted owner checks. A structural test fails the build if a
  session-scoped endpoint that writes skips its gate, is not POST-only or has an
  unannotated parameter, and another if a whitelisted AI endpoint has no Desk
  caller.
- The AI endpoint tests call the endpoints instead of searching the source text.

### Upgrade notes

- No `bench migrate` is needed (no DocType or patch change), and no
  `bench --site <site> clear-cache` (no form JS change; running it is
  harmless). Open Desk tabs need no reload.
- Restart web AND background workers together (`bench restart`, or your
  process manager): the Phase 2 re-render runs `regenerate_reports` inside a
  worker, which must run the same code as the web tier.
- New optional site_config key: `optimus_rate_limits`
  (`{"<endpoint name>": [limit, seconds]}`).
- Scripts: switch calls to the four removed endpoints to
  `optimus.api.refill_ai_suggestions`, and any GET call to a mutating endpoint
  to POST.
- Verify: as a user with only the Optimus User role, open one of your Ready
  sessions and click Regenerate Reports (it now works); a GET to
  `/api/method/optimus.api.regenerate_reports` returns 403.

---

## [0.12.65] - 2026-10-01

### Fixed

- AI-generated report content now uses a strict HTML allowlist. Remote images,
  scripts, forms, frames, inline styles and IDs are removed. Links stay clickable
  only for exact `http` or `https` URLs on `frappeframework.com`, `docs.frappe.io`,
  `docs.erpnext.com`, or `github.com/frappe` paths. Userinfo, ports, look-alike
  hosts, dot segments and ambiguous URL characters are rejected; other links
  keep their text. This applies to fix suggestions, index suggestions and
  AI-written steps to reproduce.
- Markdown containing angle brackets, such as `List<int>` inside code, now
  converts normally. HTML and Jinja inside code fences remain escaped and
  readable, and diff highlighting is preserved. Conversion or sanitizer failures
  fall back to escaped plain text without adding an error log.

### Upgrade notes

- Run `bench setup requirements` after pulling the update. Optimus now declares
  `nh3>=0.2.22` and `markdown2>=2.5` directly. Frappe v16 already installs these
  dependencies; Frappe v15 needs `nh3`. Without it, AI suggestions safely render
  as escaped text in a `<pre>` block instead of formatted Markdown.
- Restart web and background workers together to load the sanitizer in every
  process. There is no schema change or migration patch.
- Existing report files retain their old HTML. Use **Regenerate Reports**, a
  new analysis, or **Refresh AI suggestions** to rebuild them. Previously
  downloaded copies also retain their old content.
- Verify a regenerated AI-fix card: documentation links remain clickable,
  off-domain links lose their href, remote images disappear, and fenced code
  remains readable. `AI_LINK_HOSTS` and `ai_link_allowed` provide the shared
  renderer link policy for future AI checks.

---

## AI integration draft 0.12.64 - 2026-09-30

These changes were staged on the AI integration branch and were not part of
the published 0.12.64 release recorded below.

### Fixed

- **Advisory: every v16 site with Optimus installed had non-Administrator File
  permission checks denied.** `optimus.permissions.file_has_permission` returned
  `None` to mean "no objection, defer to the next check" for every File that
  wasn't a gated profiler artifact (in practice, almost every File on the
  site), but Frappe v16's `has_controller_permissions` treats any falsy hook
  result, `False` or `None`, as an outright deny, and calls app hooks in
  reversed install order, so this hook ran before Frappe core's own File
  permission check in the same AND loop. Practical effect on any v16 site
  with Optimus installed: form loads, deletes, library attaches and REST
  calls against File records were denied for every non-Administrator user,
  regardless of whether they owned the file or had a valid share.
  Administrator was unaffected (it short-circuits earlier in Frappe's
  permission pipeline). On Frappe 16 the fix returns `True` (no objection)
  instead of `None` in every deferring branch; the profiler artifacts' own admin/owner
  gate still returns `False` explicitly where it denies. The "no objection"
  value is version-aware: Frappe v15 stops at the first hook that answers
  non-`None` (a `True` there would skip Frappe's own File check), so on v15
  the hook keeps returning `None` exactly as before. Verified live on a
  Frappe 16 test site; v15 semantics are pinned by a replay test of v15's
  loop.
- **`recordings_file` now gated like the two report files.** The raw
  recordings snapshot (a compressed JSON bundle of the whole flow, including
  SQL parameters and Python call trees) was reachable by anyone with read
  access to the parent Optimus Session, including a read-sharee who was only
  ever meant to see the rendered report. It is now denied in Frappe's
  permission checks (the File form, REST, `frappe.has_permission`) to
  anyone other than a System Manager or the recording user, the same check
  already applied to `raw_report_file` and `raw_report_pdf_file`. A direct
  `/private/files` download bypasses this hook and still grants a parent
  read-sharee access to the raw bundle and reports. `recordings_file` is
  hidden but remains at permlevel 0, so reading the parent Session through
  REST can reveal its URL. This release does not close that download gap;
  the tests of the controller hook do not prove raw-artifact confidentiality.
- No migration needed (both changes are in-memory Python, not schema or data).
  **Upgrade:** restart the web and worker processes together after deploying
  so they load the fixed `optimus/permissions.py` (a partial restart leaves
  some workers still serving the pre-fix, over-denying behaviour until they
  too are restarted; there is no under-denial window, since the pre-fix bug
  only ever denies more than it should). No `bench clear-cache` is required
  (no DocType JS or `client_cache` entry changes) and no new `site_config`
  keys are introduced. Verify: as a non-Administrator user, open a public
  File (e.g. a ToDo attachment) through the File form or the REST API; it
  should succeed (200) instead of failing with a permission error (403).

---

## AI integration draft 0.12.63 - 2026-09-28

These changes were staged on the AI integration branch and were not part of
the published 0.12.63 release recorded below.

### Security

- **Advisory: the AI provider API key could be stored in plain text in the
  Error Log.** Affects every earlier release with AI fix suggestions, on any
  site where an AI call ever failed (network error, rejected key, timeout,
  rate limit, unexpected reply). The failure was logged with Frappe's full
  traceback, which prints the local variables of every frame. The provider
  settings and the request headers were such locals, so the key, and the
  prompt (your source code and SQL with literal values), were written to
  `tabError Log`. The same traceback could reach Sentry when
  `FRAPPE_SENTRY_DSN` was set, the snapshot Frappe stores for a server error
  or for any error in developer mode, and the failed-job log of background
  workers. A key containing a character outside latin-1 (a pasted smart
  quote) leaked through the HTTP library's own frames, and a provider that
  echoed the key in its error reply had it shown in the error message.
- Fixed: the key now exists only in the encrypted Password field, in local
  variables named `api_key` or `secret` (names Frappe's traceback sanitizer
  and Sentry redact), for a moment in the `literals` parameter of
  `redaction.scrub_secrets` (which moves the key into `secret` before it
  scrubs anything), and in a masked `requests` auth object
  (`ai_fix._ApiKeyAuth`). That object sets the header on the HTTP library's
  own prepared request, whose headers hold the key while the request is
  sent; the response keeps that request, and neither one's `repr` shows its
  headers. Apart from those, it is never in a dict, a header dict, a request
  body, an exception message or an exception chain. A call reads the stored
  key once (one SELECT on `__Auth`). A provider's error reply is scrubbed
  before it is shown, of the key the request was sent with (the only key the
  provider received, so an echo is masked even when the key in Settings was
  changed while the request ran), or of the key stored in Optimus Settings
  when the request carried none, each in its raw and its JSON-escaped form.
  A 404 message names the request URL with any credentials in it masked (a
  `user:password@` typed into a custom Base URL, or the key), or only "(the
  configured Base URL)" when the URL cannot be scrubbed. The HTTP library
  never follows a redirect for Optimus: it drops only a header named
  `Authorization` when it follows one to another host, so the `x-api-key`
  header Anthropic uses would have been sent on to the redirect target.
  Optimus itself follows at most three 307 or 308 redirects that stay on the
  same host and port (the same scheme, or http to https on that host),
  sending the same request, key included, again; it follows no other
  redirect, and never logs or shows the address a redirect points to. Every
  Error Log row the AI code writes goes through one
  function, `ai_fix.log_ai_failure`, with an explicit, scrubbed message (no
  frame locals) that links to the Optimus Session, written after the failure
  has been handled, so Sentry never receives the frames of the failed
  request, where the prepared headers are. A provider call cut off by the
  web server's worker timeout (a `SystemExit` in the request) leaves without
  the frames that held the request headers, and writes no Error Log row;
  such an interrupt while the key is being decrypted leaves without the
  decryption frames too, and one while a provider's reply is scrubbed or a
  failure's log message is built leaves without the reply or the unscrubbed
  message. A behavioural canary test pushes a fake key through
  every AI entry point in each of the failure scenarios it models, and fails
  if the key appears in any log, traceback, error-tracker payload or
  response.
- New: an Error Log `before_insert` hook (`optimus.error_log_mask`) masks the
  AI key in Error Log rows as Frappe inserts them. Frappe runs it for every
  Error Log row, before `validate`, the length check and the INSERT, whether
  `frappe.log_error` inserts the row at once or Frappe inserts it later from
  its deferred-insert queue in Redis (a server error's snapshot, or an error
  logged while the site is read-only: bench migrate inserts those right after
  the patches, and the scheduler every 15 minutes). It changes only a row from
  Optimus's AI code (an `optimus/ai_fix.py` or `frappe_profiler/ai_fix.py`
  frame in its error, title or metadata) or one holding the key stored in
  Optimus Settings (raw, JSON-escaped or repr-escaped). In such a row it masks
  the key, the key shapes `redaction.scrub_secrets` knows and the bare header value lines
  of the HTTP library's frames in `error`, `method` (the title) and
  `metadata`, and moves a title longer than its 140-character column in front
  of the error, as Frappe v16 does, so on Frappe v15 such a row is no longer
  dropped by the length check. Every other row, another app's included, is
  stored exactly as it was. It normally reads the stored key once per Error Log insert
  (one SELECT on `__Auth`, and a decrypt when a key is stored), never caches
  it, and never raises, except an RQ job timeout, which still stops the job.
  When the key cannot be read, only the AI frame check identifies a row
  to mask. A row it would mask whose masking fails is withheld: its error text is
  replaced by "Optimus withheld this error text: it could not be masked. See
  logs/optimus.log for the reason.", its title and metadata too when they hold
  an `ai_fix.py` frame or the key (a title holding neither is kept, cut to 140
  characters). A row whose AI check itself fails is treated as an AI row. Each
  failure, and each use of the fallback below, writes one line to the
  `optimus` log (`logs/optimus.log`), naming at most an exception type: the
  first time that outcome happens in a process, then every 1000th time, with
  its count, so a storm of failing inserts cannot fill the log.

  On an in-place upgrade (the new code on the filesystem the running processes
  use), a process still running the previous release that reads the new hooks
  resolves the hook without error, since its module imports only the standard
  library. There its import of the rest of Optimus can fail (the old modules
  are still loaded), and it then falls back to Frappe alone: it masks the
  stored key, raw, JSON-escaped or repr-escaped, in `error`, `method` and
  `metadata`, but not the other key shapes or the value lines; step 3 masks those in the
  table. An image-based or rolling deployment is different: see the upgrade
  notes.

  Frappe caches every app's hooks in Redis, and a process still running the
  previous release can cache the old hooks, without this one, during or after
  the migrate (`bench update`'s asset build flushes the whole Redis cache,
  every site's, after the migrate and before the restart); every process then
  reads those until the cache is cleared, and a restart does not clear it. A
  real run of the scrub clears and reloads that cache first, as the migrate
  patch does when it skips or cannot run the scrub, and reads it back to check
  that it holds the Error Log hook, so the hook reaches every process once the
  scrub runs after the restart (step 3). In developer mode Frappe keeps the
  hooks in each process instead of Redis, so there a restart is what gives
  every process the new hooks.
- **Do this, in this order:**
  1. Now, before upgrading: rotate every AI provider key that was configured
     on a site running an earlier release. Create a new key at the provider
     and revoke the old one there. Backups and replicas already hold the
     plain-text rows, and old processes keep running the old code until they
     restart; only revoking the old key makes those copies harmless. Keep
     the old key in Optimus Settings until step 3 is done: the scrub also
     searches the Error Log for the key stored there.
  2. Pull, run `bench --site <site> migrate`, then restart the web server and
     the background workers together (`bench restart`, or your supervisor or
     systemd units). On an image-based or rolling deployment (Docker,
     Kubernetes, or blue-green benches sharing one `redis_cache`), stop or
     replace every web and worker process of the old release before running
     the migrate, and run step 3 once the rollout is done (see the upgrade
     notes). The patch `v0_12_0.scrub_ai_keys_from_error_log` masks the keys in
     existing Error Log rows and in Deleted Document copies of them, and
     prints how many rows it masked, or that none needed it. It never reads or
     changes the Error Log records waiting in Frappe's deferred-insert queue
     in Redis: the Error Log hook masks the key in them when Frappe inserts
     them, bench migrate right after the patches and the scheduler every 15
     minutes, and the patch prints a line saying nothing needs doing for the
     queue. Its last line says to run step 3 after restarting the web server
     and the background workers, or, if you cannot,
     `bench --site <site> clear-cache` after the restart; it first says that
     Frappe's cached hooks were not refreshed during the migrate when that
     refresh failed or could not be attempted. Rows the old processes insert
     until the restart may be stored unmasked, or with only the stored key
     masked: step 3 masks them in the table.
  3. After the restart, run the scrub again, to catch rows the old processes
     wrote during and after the migrate, until the restart, and so the Error
     Log hook reaches every process (a real run clears and reloads Frappe's
     cached hooks first), then check it:
     `bench --site <site> execute optimus.maintenance.scrub_error_log_secrets --kwargs "{'dry_run': False}"`,
     then, right after it, the same command with `'dry_run': True`, which must
     report these values: `changed` 0, `deleted_docs_changed` 0, `residual` 0,
     `failed` 0 and `key_unreadable` False. The result also holds
     `hooks_refreshed`, which is not one of those values: True when the real
     run refreshed Frappe's cached hooks, confirmed the Redis key exists and
     found the Error Log hook in this process's hooks (only that check runs
     in developer mode); always False on a dry run. A failed refresh is not
     counted in `failed`; if the real run's `hooks_refreshed` is False, or you
     cannot run this step, run `bench --site <site> clear-cache` after the restart.
     To confirm that the hooks the site's processes read carry the Error Log
     hook, check that this prints `optimus.error_log_mask.mask_error_log`
     under `before_insert`:
     `bench --site <site> execute frappe.get_doc_hooks | grep -o '"Error Log": {[^}]*}'`
     (in developer mode it shows only its own process's hooks). If it does
     not, a process of the previous release still runs or cached the old
     hooks: restart or replace every such process, run
     `bench --site <site> clear-cache`, and check again. Each run of the scrub
     that completes writes one line with its counts to the `optimus` log
     (`logs/optimus.log`). The scrub reads only the Error Log and Deleted
     Document tables: it never reads or changes Frappe's deferred-insert
     queue, and a dry run neither refreshes the cached hooks nor reads that
     queue. `key_unreadable` is True when a key is stored in Optimus Settings
     but cannot be decrypted (the site's `encryption_key` changed, for example
     on a backup restored onto another site): the scrub can then neither
     search for the key nor mask it by value, and it counts one in `failed`.
     Restore the site's `encryption_key`, or enter the OLD key again in
     Optimus Settings (the scrub searches for the key that leaked), then run
     the scrub again. If Optimus Settings cannot be read for another reason,
     `failed` counts one and `key_unreadable` stays False. The scrub locks the
     Error Log while it scans it (the table is MyISAM on MariaDB), one window
     of 1000 rows per statement, so on a site with a large Error Log run it
     off-peak. Run it with `bench execute` or `bench --site <site> console`,
     never as a background job: it refuses to run inside one, because a failed
     job's log would store the unmasked rows it reads. Then clear the failed
     background jobs from before the upgrade: their stored error text
     (`rq:job:*` `exc_info`) may hold a provider reply that echoed the key
     (Desk: RQ Job list, "Remove Failed Jobs", or
     `bench --site <site> execute frappe.core.doctype.rq_job.rq_job.remove_failed_jobs`).
  4. Enter the new key in Optimus Settings.
  - Optional: delete the old AI error rows entirely, since they can also
    hold prompt text. Check the counts first, then delete:
    `bench --site <site> execute optimus.maintenance.purge_ai_error_logs --kwargs "{'dry_run': True}"`,
    then the same command with `'dry_run': False`. It deletes the rows with
    a frame in `optimus/ai_fix.py`, or in `frappe_profiler/ai_fix.py` from
    releases before the app was renamed, and their Deleted Document copies.
    On MariaDB it locks the Error Log while it scans it too, so on a busy
    site run it off-peak.
  - If the site sends errors to Sentry, delete the events whose stack
    contains `ai_fix.py`. Treat database backups taken before this upgrade
    as containing plain-text keys, and treat bench log files (`logs/`) and
    binlogs from before the upgrade like backups.
  - A site where Optimus was uninstalled and installed again never runs the
    patch (a new install marks every patch as done): run step 3 by hand.
    Nor does a site that ran `frappe_profiler` 0.6.x with AI fix suggestions
    and then installed Optimus fresh: run step 3 by hand there too. The
    scrub's passes that find rows by an `ai_fix.py` frame and a secret
    marker also find the rows with a `frappe_profiler/ai_fix.py` frame. A
    site that ran an earlier release and then uninstalled Optimus still
    holds the rows, and there `bench execute optimus.maintenance...` fails
    because the app is not installed on the site. With the app still on the
    bench, run the scrub from `bench --site <site> console` instead:

    ```python
    from optimus.maintenance import scrub_error_log_secrets
    scrub_error_log_secrets(dry_run=False)
    scrub_error_log_secrets(dry_run=True)  # must report the values of step 3
    ```

    Or install Optimus on the site again and run step 3. If no key
    is stored on the site any more, the scrub has no stored key to search
    for; its passes that find rows by an `ai_fix.py` frame and a secret
    marker still run, and `key_unreadable` is False there (no key is
    stored). The Error Log hook does not run on such a site: Frappe runs
    only the hooks of the apps installed on the site.
  - If you downgrade to an earlier release, clear the site's cache after it
    (`bench migrate` does, and after the restart run
    `bench --site <site> clear-cache`): Frappe's cached hooks still name the
    Error Log hook, which the earlier release does not have, and until they
    are cleared every Error Log insert fails (`frappe.log_error` raises, and
    a queued record is dropped). The earlier release can also write keys
    into the Error Log again, and upgrading again does not re-run the patch:
    repeat step 3 by hand after the re-upgrade.

### Fixed

- A failed AI call now writes one Error Log row instead of two.
- An RQ job that times out during AI enrichment now stops. Each AI loop
  catches failures with `except Exception`, which also caught the job
  timeout, so the loop logged it and went on calling the provider past the
  job's deadline. The timeout is now logged once and raised again, so the
  job ends as a timed-out job and the rest of its AI work is skipped.
- AI Error Log rows written by the HTTP layer now link to the Optimus
  Session. For an HTTP error status the row names the provider's own error
  code (`provider_error=`, for example `invalid_request_error` or
  `insufficient_quota`) when the reply carries one made only of lowercase
  words (letters joined by `_`, `.`, `:` or `-`, at most 64 characters). Any
  other value is left out, so a key-shaped string is never logged there,
  and the reply body itself is never logged, since it can echo the prompt.
  That holds when the HTTP layer's row cannot be written and the caller
  logs the error instead: the caller's row shows the status, the call site
  and `provider_error=` in place of the error's message, which can quote
  the reply. An unexpected error inside the HTTP layer is logged with its
  type and plain `file:line:function` frames, without local variables or
  its message.
- The per-table `optimus refill_indexes <table>` titles are now one title,
  `optimus refill_indexes`, with the table in the message, so the Error Log
  groups them. An HTTP failure during that refill is logged once, by the
  HTTP layer, as `optimus ai_fix` (with the provider, the call site, the
  status and `provider_error=`), so its row does not name the table.
- A provider reply that is JSON but not an object (a list or a string) is
  reported as an unexpected response instead of failing the request with a
  server error. A malformed token count in a reply no longer fails a
  suggestion that was otherwise returned. An Anthropic reply whose text is not
  a string is reported as an empty response instead of failing the request
  with a server error. An OpenAI-compatible reply whose content is a list of
  parts keeps the text of its parts when one of them has no text (`null`),
  instead of being reported as a reply without text. A redirect that is not
  followed (any HTTP 3xx reply but a 307 or 308 to the same host and port,
  and a fourth redirect) is reported as an unexpected response that names
  its status and says that a Base URL that redirects
  must be set to the final URL it redirects to,
  instead of being read as the reply; its Error Log row holds the status and
  the call site (and `provider_error=` when the reply names a code), never
  the body or the address the redirect points to.
- An API key pasted with a trailing newline or spaces is trimmed. A key must
  be plain printable ASCII: a key with any other character (a space inside
  it, a pasted smart quote or no-break space, a control character such as a
  newline or a tab) now fails before any request is made, with a message
  that names the usual causes: a pasted smart quote, a stray space, a
  no-break space, or a control character such as a newline or tab. That
  holds for a provider that needs a key. The OpenAI-compatible provider needs
  none (Ollama, LM Studio, vLLM): there such a key is neither sent nor
  refused, and the request goes without a key; a key it can send is still
  sent (a router such as OpenRouter needs one).
- The masking (the scrub, the Error Log hook in the rows it changes, and
  every AI Error Log row) now also recognises an `x-api-key` header line as
  the HTTP library builds it (`x-api-key: <key>`) and a header value quoted in
  an "Invalid header value" error of `http.client` or `requests`, without
  needing the key itself, so a key no longer stored in Optimus Settings (a
  rotated one) is masked there too. A web address with an e-mail address in
  its query string or fragment (`?to=a@b.com`) is no longer masked as
  credentials: only the `user:password@` part in front of the host is.
- The scrub's `residual` count is driven by the known key first: it counts a
  row still holding the stored key (raw, JSON-escaped or repr-escaped), then
  adds provider key shapes at their real lengths, as whole tokens (`sk-` keys
  of OpenAI, Anthropic, DeepSeek, Kimi and OpenRouter, Groq's `gsk_`,
  Google's `AIza`), so an identifier, a file name or prose that only starts
  with such a prefix is not counted. A residual of 0 means no current key
  and no known provider-shaped key is left in the rows read, not that no key
  of any provider is (a rotated Mistral or Cohere key has no shape it
  knows).
- An AI failure row is written to the Error Log immediately. On MariaDB the
  Error Log table is MyISAM, so the row survives a rollback of the request
  or background job that logged it. On Postgres, if the request or
  background job then fails and its transaction is rolled back (for example,
  the `optimus.api.suggest_fix` endpoint reporting the provider's error),
  the same row is queued in Redis: the scheduler writes it at its next
  deferred-insert run (every 15 minutes), or the next `bench migrate` does.
  Before, that rollback lost the row on Postgres. When a row may be missing
  (its write failed; after a rollback, its existence could not be checked
  or it could not be queued again; or the rollback callback could not be
  registered), or a hook that runs after the insert failed (a broken Error
  Log notification, say: the row is then written, and a caller that logs
  the same error again writes a second row), one line naming only the
  error type goes to the `optimus` log (`logs/optimus.log`): "an AI Error
  Log row may not have been written or re-queued, or a hook after the
  insert failed". It is logged at error level, the lowest level Frappe's
  loggers keep on a production site.

- A second log of an AI failure that is already in the Error Log (the HTTP
  layer logs its own failure, then the caller logs the same error with the
  finding or step it was working on) no longer drops the caller's context:
  its title and `k=v` lines, scrubbed like the message, are appended to the
  row already written: there is still one row. A failed append leaves one line with
  its error type in the `optimus` log.
- The masking now also recognises a header entry whose value is bytes
  (`'x-api-key': b'...'`), a lowercase or upper-case `bearer`, `basic` or
  `token` followed by a token holding a digit, the `Key` and `ApiKey`
  schemes of an `Authorization` header, and an `api-key` or `api_key` header
  line holding a digit. Ordinary prose ("the bearer of", "token expired") is
  left alone.
- The Error Log hook reads the stored AI key only when one is stored: no key
  is read on a site where none is stored (AI never enabled). It checks the
  Password field's plain value (asterisks, never the key) first.
- The Error Log hook is fail-closed for Optimus's own rows: a row from
  Optimus's AI code is withheld whenever it cannot be masked, including in a
  process still running the previous release and after an unexpected
  failure of the hook. Another app's row is still stored exactly as it was.
- The Error Log hook cuts each text field of a row it masks to 65536
  characters (the last token before the cut is dropped, and `[...]` is
  appended) and masks again only the lines around the join of a long title
  and its error, so a huge row costs a bounded amount of work.
- The report's per-action breakdown now leaves out the Error Log hook's own
  key read too, so its rows add up to the session's query count and time.
- A worker-timeout interrupt while a failure's message is scrubbed, or while
  a redirect's address is read, now leaves without the key, the unscrubbed
  text or the Base URL.

An unexpected hook failure triggers one independent stored-key read with
Frappe alone. A row holding that key, including its JSON-escaped or repr-escaped form, is withheld even without an AI frame. A row from the AI code is
withheld whenever it cannot be masked; unrelated rows remain unchanged. Quoted
header values cut off before their closing quote are masked through the end of
that line, including keys that have since been rotated.

- AI availability checks use the cached Password-field presence without
  decrypting the key. Each AI request still reads and validates its key.
- Token totals preserve the sum of valid input and output counts when that
  sum exceeds the bound applied to individual provider fields.
- AI steps return a boolean failure flag after logging, so callers retain no
  caught exception or traceback.

### Upgrade notes

- `bench migrate` is required: it runs the scrub patch (batches of 200 rows, a
  commit per batch) and clears the cache. The scrub never stops the migrate:
  if the Error Log and the Deleted Document table together hold more than
  200,000 rows, or their size cannot be read, or the scrub fails, the patch
  rolls back its open transaction (on Postgres a failed statement would
  otherwise block every later write of the migrate), clears and reloads
  Frappe's cached hooks when `optimus.maintenance` imports (so the migrate's
  own insert of the queued Error Log records, right after the patches, runs
  the Error Log hook, unless a process still running the previous release
  caches the old hooks again in between), prints the command to run the scrub
  by hand after the restart, writes an Error Log row titled "Optimus: Error
  Log key scrub did not run" with the reason (a row count or an error type
  name; never row text) and that command, and carries on (step 3 above re-runs
  it anyway). If the scrub ran but could not process every row, still found a
  key-shaped value or could not read the stored key (`key_unreadable`), the
  patch writes an Error Log row titled "Optimus: Error Log key scrub did not
  finish" with its counts and the command. Every path then prints one line
  saying that Optimus masks the Error Log entries still queued in Redis when
  Frappe inserts them and nothing needs doing for the queue, or, when
  `optimus.maintenance` cannot be imported, that only key shapes may stay
  unmasked in rows, queued ones included, until it can. Every path ends
  with a line saying to run the scrub (step 3) after restarting the web server and the background
  workers, since it also refreshes Frappe's cached hooks, or, if you cannot,
  `bench --site <site> clear-cache` after the restart; that line first says
  the cached hooks were not refreshed during the migrate when the refresh
  failed or was not attempted. Every outcome also writes one line to the
  `optimus` log (`logs/optimus.log`), at error level, with the outcome and its
  counts or error type only, and a scrub that ran writes its own line of
  counts there too.
- What the scrub sends to the database: its search sends at most an
  8-character fragment of the stored key, never the whole key, and checks the
  full key in Python, and its UPDATEs carry masked text. So the database's
  query logs record at most that fragment of the stored key.
  A ROW-format binlog still records each UPDATE's before-image, the row as it
  was. Binlogs, replicas, bench `logs/` files and backups from before the
  upgrade (including the backup `bench update` takes when it starts) still
  hold the old text; rotating the key makes them harmless.
- Restart the web server and the background workers together after the
  migrate: until they restart, the old processes run the old code, and the
  rows they insert may be stored unmasked (while they read the old hooks) or
  with only the stored key masked (once they read the new hooks, the Error Log
  hook's import of the rest of Optimus can fail there, and it then masks the
  stored key with Frappe alone). That holds for an in-place upgrade, where the
  old processes can import the hook's module from the same filesystem.
- On an image-based or rolling deployment (Docker, Kubernetes, or blue-green
  benches sharing one `redis_cache`), the processes still running the old
  image do not have the Error Log hook's module. Once the new hooks are cached
  they read them too, and Frappe resolves the hook outside any error handling,
  so every Error Log insert in those processes fails, for every app
  (`frappe.log_error` raises, and a queued record is dropped), until they are
  replaced. Nothing in this release can prevent it, since the old code runs
  there. Stop or replace every old web and worker process before running the
  migrate, then run step 3 after the rollout.
- Requests to the AI provider follow a redirect only when it is a 307 or 308
  to the same host and port (http to https on that host included), at most
  three in a row. A Base URL that answers any other redirect (a 301, 302 or
  303, the usual way a server sends http to https, or a redirect to another
  host or port, or through a proxy that rewrites the host) now fails with a
  message naming the redirect's status. A Base URL that redirects (301, 302
  or 303, or a 307 or 308 to another host) must be set to the final URL it
  redirects to: change the Base URL in Optimus Settings to that final URL.
- A stored AI key with a space inside it or a character that is not plain
  printable ASCII (a pasted smart quote, a no-break space, a control
  character) is now rejected with a clear message, both when a request is
  made and when Optimus Settings is saved: such a key is refused when
  Optimus Settings is saved, with the same message. Keyless providers
  (OpenAI-compatible) are unaffected: there such a key is neither sent nor
  refused.
- Every Error Log insert on the site normally reads the stored AI key once
  (the Error Log hook needs it to tell a row holding the key). While Optimus
  profiles a flow, the per-table and per-action breakdowns, index suggestions,
  the N+1 and slowest-query findings and the session's query count and query
  time leave these reads out, as Optimus's own queries. A site where no key is
  stored reads none.
- No Desk form or JavaScript change (open tabs need no reload) and no new
  `site_config.json` key.
- Verify: the dry run in step 3 above reports the values listed there, the
  check `bench --site <site> execute frappe.get_doc_hooks | grep -o '"Error Log": {[^}]*}'`
  shows the Error Log hook, and a failed AI call leaves
  exactly one Error Log row whose text is an explicit message without a dump
  of local variables.

---

## [0.12.64] - 2026-10-01

### Internal

- Set the app publisher to "Aerele Technologies" and the support email to
  hello@aerele.in in `hooks.py` (both were blank before), so the app's About
  page and marketplace metadata show the right owner.
- Added a `CODEOWNERS` file so pull requests are routed to the app maintainers
  for review.

---

## [0.12.63] - 2026-09-29

### Changed

- Finding cards now render the Drill-down and Call chain as an indented tree of
  nested function calls instead of a single-line arrow breadcrumb. The outer
  frame sits at the top and each deeper call is indented one level under a corner
  connector, with the deepest user frame shown as the terminal (red) node. Deep
  or long chains that used to overflow the card now read top to bottom. This
  applies to every finding card through one shared template block.
- A finding that sits inside a nested function now always shows a drill-down. When
  the finding is at a leaf user frame with nothing to drill into below it (an N+1
  query, a redundant call, a framework call made from user code), the drill-down
  shows the nested call path that leads to it, from the outermost user frame down
  to the finding, instead of the bare "no deeper user-code frame" note. A finding
  called straight from the framework (not nested under any user frame) keeps that
  note. Grouped sub-findings (collapsed under a shared root cause) carry their own
  drill-down as well, so every finding in a nested function shows its call path.

---

## [0.12.62] - 2026-09-28

### Internal

- Declared the app's Frappe dependency in `[tool.bench.frappe-dependencies]`
  (`frappe >=15.0.0,<17.0.0`, covering v15 and v16), mirroring `hooks.py`
  `required_apps`, so bench and Frappe Cloud resolve and version-gate it at deploy
  time. optimus runs on plain Frappe (ERPNext optional), so frappe is the only
  hard dependency.

---

## [0.12.61] - 2026-09-26

### Fixed

- Self-time hot path findings now point at the exact hot line. When a function's
  time is spent in database calls, its card pinned only to the `def` signature or
  a call-to-another-function line, because the call tree holds framework
  internals with no user-code line for the hot work. The card now pins to the
  hottest related finding line (the N+1 or slow query) inside its deepest user
  frame and shows it with context, the way a chain-pinned finding does. This
  covers both a job that calls the database directly and a validate hook whose
  deepest user frame runs the N+1 loop. The line comes from persisted findings,
  so it survives a report re-render. A compute-only path with no related finding
  still falls back to the signature line plus the Line-Level Drilldown note.

---

## [0.12.59] - 2026-09-25

### Changed

- The call tree no longer includes background jobs. A slow job's flat worker
  loop used to crowd out the request hierarchies the panel is meant to surface.
  Jobs already have their own RQ Jobs section, so the call tree now shows only
  foreground actions.

---

## [0.12.58] - 2026-09-25

### Fixed

- The Python call tree no longer hides its deepest frames. Each nesting level
  indents the tree and long file paths run wide, so deep frames were squeezed
  into an unreadable sliver clipped inside the panel. The call tree section now
  has its own horizontal scrollbar and its rows keep their natural width, so
  every frame stays full width and reachable. The row highlight spans the full
  scrolled width so scrolling right leaves no blank gap. Scoped to the call tree, so the
  rest of the report layout is unchanged. In print the scroll is dropped and
  rows fit the page width so the meta ellipsizes rather than running off the
  page edge.

---

## [0.12.56] - 2026-09-23

### Fixed

- Optimus Settings no longer stacks a duplicate intro banner. Toggling the AI
  master switch re-enters the form's refresh handler (`frm.trigger("refresh")`),
  and Frappe's `set_intro` appends a new message rather than replacing the
  previous one, so a second identical banner appeared. The intro is now a single
  id-scoped element rendered outside Frappe's shared message container, so it
  cannot duplicate and does not clear sibling banners in that container (for
  example the concurrent-edit warning).

---

## [0.12.55] - 2026-09-22

### Fixed

- Background-job status writes now use `safe_commit()` so a failed COMMIT rolls
  back and leaves the connection clean instead of corrupting the next statement.

### Changed

- User-facing `frappe.throw` / `frappe.msgprint` messages are wrapped in `_()`
  so they can be translated for non-English deployments. This includes the
  operator-facing fallback strings on the index-suggestion, humanize-steps and
  phase-2 status paths (the dynamic reason text stays unwrapped).

### Internal

- Documented why the session-write endpoints use `ignore_permissions=True`
  (ownership is enforced by the endpoint's permission check first).

---

## [0.12.53] - 2026-09-22

### Internal

- Removed three unused imports flagged by the code audit (`json` in `ai_fix.py`,
  `SEVERITY_ORDER` in `analyzers/call_tree.py`, `defaultdict` in
  `analyzers/explain_flags.py`). No behavior change.

---

## [0.12.52] - 2026-09-20

### Fixed

- **Line-Level Drilldown table no longer overflows the report.** Long source lines
  used `white-space: pre` and never wrapped, so the per-function drilldown table grew
  wider than its card and the row borders spilled past the report container. The source
  column now wraps so the per-function table stays within its card; any table still wider
  than its card (the cross-run diff table) scrolls inside the card instead of spilling.
- **A 404 from the AI provider now points at fixable causes and shows the reason.** The
  404 message named only the Base URL, which is fixed and hidden for hosted providers, so
  it steered the operator away from the real cause. It now leads with the Model name (a
  wrong model returns 404 and the field is editable for every provider), phrases the custom
  Base URL note as a conditional so a hosted-provider operator skips it and surfaces the
  provider's own error body.

---

## [0.12.51] - 2026-09-17

### Added

- **DeepSeek as an AI provider.** Pick "DeepSeek" under Optimus Settings ▸ AI Fix
  Suggestions and paste a DeepSeek API key. Its API is OpenAI-compatible, so it reuses
  the existing OpenAI wire path with DeepSeek's hosted endpoint
  (`https://api.deepseek.com/v1`) and defaults to the `deepseek-chat` (V3) model;
  `deepseek-reasoner` (R1) also works. No new request path was added.

### Changed

- **"Suggest AI fixes in the report by default" (`ai_auto_suggest`) now defaults to on.**
  When AI Fix Suggestions is enabled, analyze auto-suggests fixes for the top-N eligible
  findings so they are built into the report without a per-finding click. This changes
  behaviour only *after* an operator enables AI: the master `ai_enabled` switch is still
  off by default, so nothing is sent to any LLM out of the box. Untick the field to go
  back to on-demand (click-to-send) suggestions. Existing sites keep their saved value;
  only fresh installs pick up the new default.

---

## [0.12.50] - 2026-09-16

### Fixed

- **A per-action or background-job row that displays "1.00s" is now flagged red.**
  The per-action and RQ-jobs tables decided the red "hot" text and the red/amber bar
  from the raw millisecond value while the value cell rolled a value in [999.5, 1000)
  up to "1.00s" by rounding, so such a row showed a full second but got only an amber
  accent. The tables now read the round-based `duration_is_hot` / `bar_kind` computed
  in `report_context` (the same rollover the display uses), instead of re-deciding from
  the raw ms in the template.
- **A Slow Query, Slow Frontend Render or Network Overhead finding's title and its
  impact badge always agree.** These three analyzers stored the raw duration as
  `estimated_impact_ms` (which drives the badge) while the title baked `dur()` (which
  rounds to 0.01ms), so at a rounding boundary the title could read "624ms" beside a
  "623ms" badge (or flip ms↔seconds). They now store `round(x, 2)`, matching the other
  analyzers, so the title and badge roll over from the same number.
- **A blank or non-numeric large-duration threshold can no longer reset the whole
  config.** `_read_doctype_row` coerced the stored threshold with a bare `float()`
  guarded only against `None`/`""`, so a whitespace-only or non-numeric value raised
  `ValueError`, which escaped `get_config()`'s blanket `except` and silently reset the
  entire config (tracked/ignored apps, AI settings, profile, retention) to defaults on
  every read. A shared `_opt_float` helper now coerces it, preserving an explicit 0 but
  turning any unparseable value into "fall through to the default".
- **The stored-summary fallback no longer corrupts the "(&gt;200ms)" caption.** When the
  render-time summary is empty and the template falls back to the stored summary, it is
  now formatted markers-only (like the render-time path) and only when it will actually
  be shown, so a custom display threshold ≤ 200 can't rewrite the fixed "(&gt;200ms)"
  slow-query caption to "(&gt;0.20s)".

### Internal

- The hot-path picker (`optimus_fmt_ms`) now strips a negative zero in the seconds
  branch too, matching the millisecond branch and the server formatter.
- `boot_session` resolves the (Redis-cached) config once instead of twice, keeping the
  two-try split so a threshold read error can't flip a disabled Optimus back on.
- Two duration tests were sharpened so they actually exercise what they name. The title
  truncation test now positions the duration marker so it straddles the cut boundary,
  really exercising the straddle guard. The report-context fallback test now asserts on
  the built `slow_queries` output, so a regression to a hardcoded 1000ms rollover would
  fail it.

## [0.12.49] - 2026-09-13

### Internal

- **Durations are now formatted from structured markers at render time instead of
  being parsed back out of prose.** Every analyzer tags a duration through a small
  `dur()` helper, which writes the raw millisecond value plus an invisible separator
  into the text. At render time `format_durations` finds those markers by exact match
  and applies the seconds rollover honouring `large_duration_threshold_ms`. Because the
  analyzer controls the exact spelling of the number, each app-generated duration is now
  carried by an exact marker rather than being re-discovered by the fuzzy prose scanner,
  so its formatting is immune to the comma, space, non-breaking-space,
  scientific-notation, URL and HTML edge cases that the previous approach had to defend
  against one at a time. The fuzzy prose scanner still runs, after the marker pass, over
  the same text: it is the fallback for a raw "<n>ms" in free text (an AI humanizer's
  notes) and the backstop if a stored title is truncated and its trailing marker is
  severed, and it still carries all of those guards. No user-visible change: durations
  render the same way.
- **Edge-case hardening from a follow-up review.** A raw duration written immediately
  before an em dash in a note or the summary now rolls over correctly (durations are
  formatted before the em-dash sweep, not after). A finding title that must be truncated
  at its 140-char limit is never cut through a duration token, so it can't leave a
  unit-less "5234m" or a bare number. The stored-summary fallback (used when the
  render-time summary is empty) is now formatted like every other duration. The
  report-context duration formatter honours the configured threshold even when a caller
  omits the injected formatter, so a non-default profile can't split the report into
  seconds-here / milliseconds-there. The ms-vs-seconds highlight decision is
  single-sourced instead of sniffing the formatted string, and the per-row amber bar
  boundary is single-sourced instead of hardcoded in three places.
- **A second review pass caught the same em-dash ordering on the findings path.** The
  first pass fixed the notes and summary; a separate sweep over finding titles and
  descriptions still ran before their durations were formatted, so a raw "5234ms" glued
  to an em dash in a title stayed in milliseconds while the badge showed seconds. Those
  fields are now formatted before the em-dash sweep too. The default display threshold
  (1000ms) is now a single `DEFAULT_DISPLAY_THRESHOLD_MS` constant read by every Python
  resolver and formatter default instead of being retyped in a dozen places, and the
  repeated "coerce to a finite number of milliseconds" guard is one shared `_coerce_ms`
  helper used by the formatter, the rollover decision and `dur()`.
- **The render-time summary formats from its tags only; stored text keeps the prose
  fallback.** The summary is rebuilt fresh on every render (always tagged), so it uses
  the exact-tag path and a threshold literal like ">200ms" is left alone. Finding
  titles and descriptions are read back from stored rows that can predate the tags (a
  session analyzed on an older Optimus), so they keep the full formatter (tags first,
  then the prose fallback): this is what lets a legacy "1374ms" title still roll over to
  match its "1.37s" impact badge on re-render. A stray "<n>ms" inside a real analyzer
  label does not occur in practice, and URLs are already guarded, so the fallback stays.
  A follow-up review also fixed: title truncation now drops a whole duration token
  (tagged or legacy) rather than severing it; a plain ASCII space is no longer treated
  as a thousands separator (so "12 500ms", a count then a duration, is not merged into
  "12.50s" — NBSP and narrow-NBSP locale grouping still work); `_resolve_threshold_ms`
  coerces its value to float so a stringy config value can't reach the numeric
  comparison; and some duration formatting that no template rendered was removed.
- **A further review pass.** The cross-run diff table's headers said "ms" while its
  cells had started rendering seconds (a 1000x misread) — they are now unit-less like
  the sibling table. A finding title and its impact badge could disagree at a rounding
  boundary (999.495ms read "999ms" beside a "1.00s" badge) because the title rounded the
  raw value while the badge used `round(x, 2)`; `dur()` now rounds to 0.01ms so both
  decide the rollover from the same number. A blank (`""`) duration threshold stored on
  Optimus Settings no longer makes `float("")` raise and silently reset the whole config
  to defaults, and `_resolve_threshold_ms` falls back to the default on any non-numeric
  value instead of raising. The prose fallback no longer skips a real duration written
  after a count ("top 3 2400ms" now rolls over). Plus cleanup: a dead import removed, and
  the remaining render helpers read the single `DEFAULT_DISPLAY_THRESHOLD_MS` default. The
  Desk duration picker's comment is corrected: it matches the report's unit decision but
  its seconds can differ by 0.01s on a whole-ms value ending in 5 (the report is the
  source of truth). The per-row hot / total-time danger flags now use the same
  round-based decision as the display (via the shared `_rolls_over_to_seconds`), so a row
  that displays "1.00s" can't be left un-flagged, and the format-before-em-dash order is
  enforced in one `_finalize_prose` helper instead of four hand-ordered copies.

## [0.12.48] - 2026-09-10

### Fixed

- **"Keep every duration in milliseconds" now actually works from Optimus Settings.**
  Setting "Render durations in seconds above (ms)" to 0 is meant to switch the seconds
  rollover off, but a stored 0 was being turned back into the 1000 default before any
  report saw it, so the switch did nothing. A 0 saved in the settings is now preserved
  all the way through, exactly like the sibling "minimum action duration" field already
  was, so the whole report stays in milliseconds when you ask it to.
- **URLs inside a finding no longer get mangled.** The step that rewrites a duration like
  "1500ms" into "1.50s" was also rewriting the same pattern where it appears inside a
  browser-reported web address (for example a link ending in "query-2000ms-test" or a
  "?t=1500ms" query string), which quietly broke the link. It now leaves web addresses
  alone while still converting real durations in the surrounding text.
- **The AI fix suggestion sees durations in the same unit as the report.** The context
  Optimus sends the model was always formatted with the default 1000ms rollover, so on a
  Strict, Relaxed or "off" profile the model read different numbers than the ones on
  screen. It now uses the configured threshold.
- **A cross-run speed improvement is no longer coloured like a warning.** In the line by
  line comparison between two runs, the change column highlighted every difference of a
  second or more in the same amber "slow" style, so a 1.6s improvement looked identical to
  a 1.6s regression. The row already shows green for faster and red for slower, so the
  change value now stays plain.
- **A finding's title and its impact badge always agree.** The two were rounded from the
  duration in slightly different ways, so right on a rounding boundary the title could read
  "1.24s" while the badge beside it read "1.23s". Both now round the same way, and a
  sub-millisecond improvement no longer shows as "-0.00ms". The frontend findings (slow
  render, network overhead) were the worst case here, baking their title with truncation
  while the badge rounded; they now round like everything else.
- **The Optimus Session hot-path picker matches the report.** The Desk-side duration
  formatter rounded to seconds from the raw value while the report now rounds from the whole
  millisecond, so the picker and the report could show the same duration as "1.23s" in one
  place and "1.24s" in the other. The picker now decides the unit the same way (rounding
  from the whole millisecond); the final two-decimal seconds can still differ by 0.01s on
  a whole-ms value ending in 5 (`toFixed` rounds half away, Python `%.2f` half to even),
  and the report HTML remains the source of truth.
- **Duration reformatting no longer reaches inside HTML attributes.** The render step that
  rewrites "1500ms" into "1.50s" runs over the notes and summary HTML too; it now rewrites
  only the visible text between tags, so a duration-like value inside an attribute (an inline
  style, say) can't corrupt the markup.
- **The hot-path picker strips a negative zero like the report.** A value that rounds to zero
  now reads "0ms" on the Optimus Session form too, not "-0ms", matching the server formatter
  it mirrors.

### Internal

- **The seconds-rollover threshold resolves in one place.** The boot payload and the AI fix
  context each re-implemented the "missing value falls back to 1000" logic; that is now a
  single accessor (`settings.display_threshold_ms`). The "0 disables it" rule lives once in
  the settings resolver, and the boot payload and renderer read the already-resolved value
  straight off the config rather than re-deriving it. (The renderer and the render-config
  reader still carry a defensive 1000 fallback for a malformed/absent value, so the literal
  default is not strictly single-sourced.)

---

## [0.12.47] - 2026-09-10

### Changed

- **Durations of a second or more now read in seconds, everywhere they appear.** One
  second is 1000ms, so a value that reaches a full second reads as "1.50s" instead of
  a hard-to-skim four-digit "1500ms". The main report tables already did this; this
  extends the same rule to every other place a duration shows up: the Web Vitals table,
  the per-page XHR and network figures, the call-tree panel, the line-level phase-2
  timings, the session summary, the hot-path picker on the Optimus Session page and the
  wording of the findings themselves (slow query, N+1, slow hot path, hook bottleneck,
  slow background job, slow frontend render, network overhead and missing-index
  suggestions). Anything under a second still reads in milliseconds. A single shared
  helper (`humanize_duration_ms`) backs the finding and summary text so the wording
  stays consistent. The same rollover is applied to the context Optimus sends the AI
  when it drafts a fix so the model sees the numbers the way the report does.

### Fixed

- **More run-on sentences left by the em-dash sweep.** The v0.12.44 pass mended the
  report template; this extends the same repair to the strings the em-dash removal
  fused elsewhere: the floating widget, the analyzer descriptions (index suggestions,
  EXPLAIN flags, call tree, redundant calls, top queries, N+1), the Optimus Settings
  dialogs, the line-profile messages, the DB-dialect notice and the AI fix errors.
- **One consistent way of writing a duration.** The report had drifted into three
  slightly different duration styles; a value like 5.23 seconds could appear with or
  without a space before the unit depending on where you looked, and a value sitting
  right on the one-second line could round to seconds in one spot and stay in
  milliseconds right beside it. All duration text now goes through one helper, so the
  spacing, the rounding and the rollover point match everywhere in the report.
- **"Turn the rollover off" now applies to the whole report.** Setting the threshold to
  0 (keep everything in milliseconds) was honoured by the main tables but ignored by the
  findings, KPIs, database tables and line-level timings, which fell back to the default.
  A 0 is now respected on every surface, so the report can no longer show milliseconds in
  one half and seconds in the other.
- **The "Total time" danger colour no longer follows the display setting.** The headline
  Total-time figure turned red based on the same "show durations in seconds above" knob,
  so changing the display unit accidentally moved the alarm (nearly always red on the
  default, never red on Relaxed). Danger now uses a real performance threshold that is
  independent of how durations are displayed.

---

## [0.12.46] - 2026-09-09

### Fixed

- **The "Preparing report" progress bar no longer stacks on the Optimus Session
  form.** Analyze publishes `optimus_progress` many times per run (fetch, EXPLAIN,
  one per analyzer, render, complete) and the form's handler drove
  `frm.dashboard.set_headline` on every tick. In this Frappe version `set_headline`
  appends a new `.form-message` each call rather than replacing it, so the form
  filled with a stack of "Preparing report N% ..." bars. The handler now updates a
  single self-managed banner element in place (the same pattern already used for the
  background-jobs drain banner), styled with Frappe's native `.form-message.blue`
  theme classes so it fits the desk UI in light and dark mode. It is removed when
  the session reaches Ready or Failed and on any refresh that shows a different or
  a new session (it is tagged with its owning session), so a stale bar cannot
  linger when you navigate away, while the banner for the session you are watching
  keeps updating in place.
- **The Phase 2 "Line profiling is armed" notice no longer stacks either.** It was
  painted with `frm.set_intro`, which routes to the same `show_message` that appends
  rather than replaces, so refreshing while a pass was Recording piled up duplicate
  orange notices. It now uses the same single in-place banner helper and Frappe's
  native orange theme.

---

## [0.12.45] - 2026-09-09

### Added

- **"Try our other AI tools" section, pairing Jarvis with Aerele Lens.** The report now shows
  both tools as a matched side-by-side pair under the Jump-to nav. Jarvis (jarvis.aerele.in)
  is introduced as an AI teammate for your business that connects your chat subscriptions,
  API keys or local AI models and answers questions from your ERPNext data, so you make the
  call and Jarvis does the work.
- **Product logo on each companion card.** The Jarvis spark mark and the Aerele Lens
  magnifier mark are both drawn inline as SVG, so the marks ship inside the report with no
  remote assets and the saved-HTML offline guarantee is untouched.

### Changed

- **Companion cards now use the Jarvis brand colour.** Both the Jarvis and Aerele Lens cards
  use the violet from jarvis.aerele.in (a light violet tint background with a violet rail and
  call-to-action), so they read as one matched pair. Each card keeps the report's Fraunces
  display serif and hairline rules and wraps to a stack on narrow widths and in print.
- **Companion links open in a new tab.** Each call-to-action now carries
  `target="_blank"` (with `rel="noopener"`), so a click opens the product site in a new tab
  instead of navigating away from the report. Each link is labelled so screen readers
  announce that it opens in a new tab.

---

## [0.12.44] - 2026-09-05

### Fixed

- **Report text broken by the em-dash sweep.** Removing every em dash in v0.12.42 blanked
  or fused several user-visible strings in the HTML report. Restored them without em dashes.
  The per-action and background-jobs totals rows now show "-" in the intentionally-suppressed
  column instead of an empty cell that read as missing data. The AI fix badge reads
  "Unverified: review before applying" again. The Slow-Queries empty state is two sentences
  instead of a run-on. The "How to read this report" list uses colons and parentheses to set
  off its inline examples. The shipped sample report under `docs/` got the same fixes.

---

## [0.12.43] - 2026-09-05

### Changed

- **Remove the comma before "and" across the app.** Comments, docstrings, settings
  help text, the report template, user-facing strings and Markdown docs now follow the
  house style of no comma before "and": a list of three or more reads "a, b and c" and
  a clause is no longer preceded by a comma before "and" where the sentence reads on
  naturally. This is a pure style pass with no behaviour change; the MIT `license.txt`
  is left untouched.

---

## [0.12.42] - 2026-09-04

### Changed

- **Remove em dashes across the app.** Comments, docstrings, settings help text, the
  report template and user-facing strings now use standard punctuation (a colon for
  labels, headings and definitions; parentheses for a bracketed list) or simply drop
  the dash where the sentence reads on naturally. Cells that mean "no value" render
  blank instead of a dash and CHANGELOG release headers use the standard
  `## [x.y.z] - date` form. The renderer's own `_strip_em` routine, which strips em
  dashes from user-entered notes at render time, is unchanged.

---

## [0.12.41] - 2026-08-31

### Fixed

- **Exclusion-mode classification now uses the installed-apps allowlist as ground
  truth instead of guessing from a name.** For six review rounds the
  application-vs-library decision swung between an installed-apps *backstop* and a
  pure hardcoded *denylist* and each denylist tweak just relocated the bug: an app
  literally named like a bundled library (`redis`, `requests`, `pandas`) was hidden
  as framework; an out-of-bench checkout or a library not on the list was
  misclassified; and the PR's own promise ("only installed apps are treated as
  application code") wasn't actually implemented. Rewrote `is_framework_callsite`'s
  exclusion mode to consult `frappe.get_installed_apps()` (resolved ONCE per
  analyze via `base.installed_apps_allowlist()` and threaded into every classifying
  analyzer n_plus_one, redundant_calls, explain_flags, top_queries and into
  call_tree's hot-frame leaderboard): a callsite whose app root is an installed
  Frappe app (and not a framework/stock app) is the developer's code; everything
  else the developer can't patch. This makes an installed app named `redis`
  actionable, a real `redis` library non-actionable and an *unknown* library
  correctly non-actionable with no denylist to maintain. Framework apps
  (`frappe`/`erpnext`/…) are still checked first and Server Scripts stay
  actionable via an explicit carve-out (so the allowlist can't demote them
  the regression that started this). Off-bench (frappe unavailable, e.g. the
  pure-Python unit suite) it falls back to the previous hardcoded heuristic, so
  existing tests are unchanged. Verified on `dev.local`. **The hot-frame side keys
  the allowlist on the RESOLVED app root** (`_last_app_segment`, the same
  resolution the SQL side and the donut use) not the raw first path segment,
  which would read `apps`/`home` for an `apps/`-prefixed or absolute path and
  silently drop the user's own frames from the leaderboard / Slow Hot Path and
  only fires in exclusion mode (a free-text tracked app that isn't installed is
  kept), with a truthy guard so an empty set falls back to the heuristic. Regression
  tests exercise the on-bench (`installed_apps` populated) path the pure-Python
  suite otherwise never hits.

- **New-doc name resolution now handles integer (autoincrement) docnames.**
  `_saved_doc_from_response` required `isinstance(name, str)`, so a doc using
  Frappe's autoincrement naming (an integer `name` in the response) silently kept
  its `new-…` placeholder. Now accepts a `str` or an `int` (not `bool`, not a
  non-scalar) so a malformed response can't stamp a garbage docname.

- **Fixed a broken editor link when a Slow Hot Path drilldown retargets onto a
  Server Script parent.** Now that a Server Script body is readable, the drilldown
  can anchor a finding on a `<serverscript>` parent frame; that anchor is now tagged
  as a Desk link (`_link_kind="desk"` + `desk_url`) like every other Server Script
  callsite, instead of emitting a `vscode://file` link built from the wrapper's real
  path.

---

## [0.12.40] - 2026-08-31

### Changed

- **The SQL and hot-frame classifiers now share one third-party library list.**
  `call_tree._THIRD_PARTY_LIB_SEGMENTS` had drifted to a subset of
  `base._THIRD_PARTY_LIB_NAMES` (missing `rq`, `werkzeug`, `gunicorn`, `pytz`,
  `dateutil`, `pyinstrument`) even though a comment claimed they mirrored a
  maintenance hazard that already bit once. Pointed `call_tree` at
  `base._THIRD_PARTY_LIB_NAMES` directly so the two surfaces can never disagree on
  whether a library is user code. Behavior-neutral: the six names were already
  filtered from the hot-frame leaderboard via `_PURE_HELPER_PATH_SUBSTRINGS`, so
  this only removes the drift risk. Added a guard test that pins the two together.

---

## [0.12.39] - 2026-08-31

### Fixed

- **New-doc name resolution was dead for HTTP/Desk saves.** The feature that shows
  a doc's real save-assigned name (instead of the browser's `new-…` placeholder)
  did a read-modify-write of frappe's own `RECORDER_REQUEST_HASH` in
  `after_request`: but for HTTP, `after_request` runs in `application()`'s
  `finally` **before** `frappe.recorder.dump()` (which runs later in the WSGI
  `ClosingIterator`, after the response), so the recorder hash wasn't written yet:
  the `hget` returned `None` and the resolved name was silently dropped (the
  `isinstance` guard hid it and the tests inject the field directly so CI stayed
  green). A stale code comment even asserted the opposite ordering. Rewrote it to
  write the resolved `{doctype, name}` to an **Optimus-owned sidecar key**
  (`redis_keys.resolved_doc`, mirroring the `infra` sidecar) and **merge it at
  analyze time**: which removes the ordering dependency entirely and takes the
  read-modify-write off the request hot path. Corrected the `hooks.py` ordering
  comment. Added source-inspection regression guards
  (`TestResolvedDocSidecarWiring`) that close the coverage gap that let this ship
  green: the write must ride the sidecar and never re-introduce the recorder-hash
  `hset` and analyze must merge + clean it up.

---

## [0.12.38] - 2026-08-28

### Added

- **Document-header masthead + aerele branding on the Raw Report.** The report now
  opens with a document-style masthead (brand column + contact links) and the
  Optimus sidebar/report logo is the aerele logo (`app_logo_url`, a new bundled
  `aerele_logo.png`, embedded in the template as an inline base64 data URI so the
  report stays fully self-contained). Purely presentational.

- **Tracked Apps now scopes the call_tree findings, not just the SQL findings.**
  When *Optimus Settings ▸ Tracked Apps* is set, the inclusion-mode classifier
  already restricted the N+1 / redundant-call / EXPLAIN / top-query findings to
  those apps but the call_tree findings (Repeated Hot Frame, Slow Hot Path, Hook
  Bottleneck, Slow Background Job) and the hot-frames leaderboard ignored it and
  still surfaced frames from every app. Plumbed the tracked-apps set into
  call_tree's two frame gatekeepers (`_is_pure_helper_frame` /
  `_is_walker_plumbing_frame`) so a frame outside the tracked apps is treated as
  out-of-scope plumbing the walker descends past it to your code, exactly as it
  already does for framework frames. Reuses the same `is_framework_callsite`
  inclusion decision the SQL side uses, so both surfaces agree. Empty Tracked
  Apps → profile everything (unchanged default). Verified end-to-end: with
  `Tracked Apps = ["myapp"]`, only `myapp` frames appear as findings and in the
  hot-frames leaderboard. **Server Scripts are exempt**: they're the developer's
  own optimizable code and live in the database, not in any app, so their findings
  stay actionable on both surfaces even when Tracked Apps is set. **Not yet
  scoped:** the Phase-2 line-profile candidate picker still offers hot frames from
  any app a follow-up.

### Changed

- **Session name capped explicitly at 140 characters.** The session name (the
  `title` shown in the report header and list view) is a `Data` field. Frappe
  already caps a `Data` column and its form control at 140 by default, so the new
  enforcement that actually matters is a defensive `title[:140]` in `api.start` for
  **direct API callers** (which bypass the form control). The explicit `length: 140`
  on the DocType field and the Start-dialog input make the limit self-documenting
  and belt-and-suspenders; they don't change the effective DB/typing limit.

- **Reverted the report masthead's top-right document name.** The header's
  top-right corner showed the touched document (doctype as the heading + document
  name below it); reverted to the previous behaviour it now shows the session
  title. The per-action "Document:" breadcrumb further down the report is
  unchanged. (Removed the `primary_doc` computation and the `.masthead-docname`
  markup/CSS.)

- **Reverted the callsite classifier to the proven `main` approach.** The
  in-progress rewrite on this branch (the 0.12.37 classifier unification plus the
  bench-apps backstop / installed-apps rescue) traded simplicity for edge-case
  handling and, under review, introduced regressions of its own most notably
  demoting real Server Script N+1s to non-actionable Observations on live sites.
  Rather than layer more special-casing on top (an angle-bracket sentinel
  carve-out, an out-of-bench lib fallback, a shared `_is_third_party_path`), we
  restored `base.is_framework_callsite` and `call_tree._is_pure_helper_frame` /
  `_top_level_app` to `main`'s simpler substring-based classification: match
  framework app names, `site-packages` and a known-library list, else treat the
  frame as the user's own code. Server Scripts are correctly actionable again by
  falling through to that default.

### Fixed

- **Framework/library names matched mid-path hid user code (present on `main`
  too).** `is_framework_callsite` matched a `FRAMEWORK_APPS` name as a substring
  anywhere (`norm.startswith("crm/") or "/crm/" in norm`), so a user app's
  submodule named like a framework app (`mybiz/mybiz/crm/lead_utils.py`), the
  standard `/home/frappe/…` server home and `acme/acme/payments/…` were all
  demoted to non-actionable Observations. Now framework apps match on the
  **resolved app root** only (the boundary-anchored `apps/<app>/` segment via
  `_last_app_segment`, else the top segment) never mid-path plus a user-app
  guard so a vendored lib under `apps/<app>/…/requests/…` stays the user's code.
  Real framework roots, `site-packages`, pyinstrument-stripped libs and
  out-of-bench absolute lib paths still classify correctly. (One narrow residual:
  a lib vendored under a *pyinstrument-stripped* user path no `apps/` prefix
  is still substring-matched; rare and ambiguous.)

- **Third-party libraries could leak into the hot-frame leaderboard.** In default
  mode (no Tracked Apps), `call_tree._is_pure_helper_frame` only caught libraries
  in a fixed ~24-name list, so a venv frame outside it (`gevent`, `sentry_sdk`,
  `greenlet`, …) was aggregated into the Repeated Hot Frame leaderboard as if it
  were the developer's code. Restored the blanket `site-packages/` / `dist-packages/`
  guard (which `base.is_framework_callsite` already has) so any venv path is
  filtered regardless of the lib name.

- **Slow-path / hook / background-job findings inside Server Scripts were silently
  dropped on real sites.** The Slow-Hot-Path walker's Server Script carve-out
  (`_is_walker_plumbing_frame`) matched `<serverscript-` (trailing hyphen), but
  Frappe's `safe_exec` emits `<serverscript>` (bare) or `<serverscript>: <name>`:
  never the hyphenated form. So on live sites the carve-out never fired, Server
  Script frames were treated as plumbing and no Slow Hot Path / Hook Bottleneck /
  Slow Background Job finding ever surfaced inside a Server Script body (a
  long-standing bug; the Tracked-Apps work touched this line and a test using the
  obsolete `<serverscript-N>` shape masked it). Now matches the `<serverscript`
  prefix, consistent with the sister checks in `_display_name_for_node` /
  `_top_level_app`; the regression test uses the real `<serverscript>: name` shape.

- **App-name resolution now handles benches nested under a folder named `apps`.**
  `_top_level_app` (the session-time donut) and `_extract_app_segment` (which
  powers Tracked Apps inclusion mode) resolved the app with a first-match
  `.find("apps/")`, so a bench installed under `/opt/apps/frappe-bench/apps/<app>/`
  (or a multi-bench server holding several benches under one `apps/` dir) bucketed
  frames under the bogus `frappe-bench` prefix and, worse, Tracked Apps failed
  to match a tracked app on such a bench (its findings were hidden as framework).
  Both now go through one boundary-anchored, last-`apps/`-wins parser
  (`_last_app_segment`), so the real app resolves and an app whose own name ends
  in `apps` (`webapps/…`) is no longer misparsed. Normal single-`apps/` benches
  are unchanged.

- **Widened the third-party library list so N+1s inside common libraries are not
  blamed on the developer.** `main`'s classifier only shows a library frame as a
  (non-actionable) Observation if the library is on a hardcoded list and that
  list was short so a query looping inside `pandas`, `redis`, `requests`,
  `numpy`, `jinja2`, `cryptography`, `psycopg2`, `boto3`, … was reported as an
  actionable user N+1 the developer can't fix. Expanded the library list
  (`base._THIRD_PARTY_LIB_NAMES`) to cover the common
  data/DB/cache/HTTP/serialization/crypto libraries, matched on the **resolved
  app root** (first segment) like `call_tree._THIRD_PARTY_LIB_SEGMENTS`: **not**
  a substring anywhere. This matters because frappe's recorder strips the `apps/`
  prefix, so a SQL callsite is `<app>/<app>/…`; a substring match would blame a
  user module merely *named* like a library (`myapp/myapp/requests/api.py`) as
  framework and hide a real, fixable N+1. Out-of-bench absolute paths keep a
  segment-anywhere fallback (`/opt/pkgs/rq/…`). No backstop, no installed-apps
  lookup. Verified end-to-end: a `pandas`/`redis` loop renders as "Framework N+1 ·
  Observation" while a Server Script, the user's own app and a user module named
  like a library all stay actionable.

- **Legacy N+1 backfill no longer mislabels a cumulative number as loop-scoped.**
  The re-render backfill that tags an old `N+1 Query` finding `recoverable` now
  fires only when the finding carries a loop-scoped magnitude (`loop_count` /
  `run_count`); a pre-loop-scoping finding whose `estimated_impact_ms` is the
  cross-request cumulative total is left unlabelled rather than misdescribed.

## [0.12.37] - 2026-08-26

### Fixed

- **The SQL and hot-frame classifiers disagreed on whether a third-party library
  is user code.** `call_tree._is_pure_helper_frame` (hot-frame findings) gained an
  installed-apps backstop and a larger third-party denylist, but
  `base.is_framework_callsite` (N+1 / redundant-call / EXPLAIN findings) kept a
  smaller, separate list and no backstop so an N+1 inside a lib like `requests`,
  `numpy`, `redis`, `jinja2`, or `click` was reported as an actionable *user* N+1
  by one path while the same frame was dropped as framework plumbing by the other.
  The two hand-maintained denylists are now **one canonical
  `base.THIRD_PARTY_LIB_SEGMENTS`** (the union of both, matched identically on the
  exact top path segment) and `is_framework_callsite` gained the same
  installed-apps rescue call_tree has ordered after the framework-app check so
  `frappe`/`erpnext` stay framework and a no-op off-bench. An installed app named
  like a library (`babel`, `redis`) is still correctly treated as user code on
  both surfaces. Also corrects now-stale comments that described substring
  matching (the lists have matched exact top segments since 0.12.x).

## [0.12.36] - 2026-08-26

### Fixed

- **Observation-only findings leaked into the "Fix these first" action plan with
  a false "est. saving."** The action plan was built from the full, ungrouped
  `all_findings` list, but `_build_action_plan` is a generic top-N-by-severity/
  impact renderer with no finding-type guard. So an observation-only finding
  (e.g. **Framework N+1**, which the verb map even labels "Eliminate the N+1
  query (framework code)") could sort into the top-3 and render under "Fix these
  first" with `est. saving` = its cumulative time directly contradicting its
  own TL;DR hero ("usually not something you can change") and Observations card.
  The same list is also the *ungrouped* one, so two findings that root-cause-group
  into a single card (an N+1 and a Slow Query at the same callsite) double-listed
  as two separate action steps. The plan is now fed the already-split,
  root-cause-grouped `actionable_findings`, so it shows only genuinely actionable
  items and reconciles with the Findings section's grouping.

### Tests

- **Locked the `n_plus_one_min_occurrences` clamp against silent removal.** The
  `max(2, …)` floor is what stops a misconfigured `min_occurrences ≤ 1` from
  re-admitting the cross-request false positive ("same query ran 50×" for a
  once-per-request query). It had no test, so deleting it stayed green; a
  regression test now misconfigures the setting to 1 and asserts a
  once-per-request query across 50 requests still produces no finding.

## [0.12.35] - 2026-08-25

### Fixed

- **An installed app whose name collides with a third-party lib token was hidden
  from hot-path findings.** `_is_pure_helper_frame` checked the hardcoded
  `_THIRD_PARTY_LIB_SEGMENTS` set (widened in 0.12.x with common tokens like
  `babel`, `markdown`, `click`, `redis`) *before* the installed-apps backstop, so
  a site with an app literally named `babel`/`markdown` had its pyinstrument-
  stripped frames dropped as plumbing. The installed-apps set is now consulted
  first as a positive rescue an installed app is the user's own code and always
  wins over the heuristic lib match.

## [0.12.34] - 2026-08-25

### Added

- **The "Document:" breadcrumb resolves a new doc's real name.** When a flow
  creates a document, the insert request only knows Frappe's throwaway
  `new-<doctype>-<random>` placeholder, while the later submit/cancel already
  carry the permanent name (e.g. `SAL-ORD-2026-00042`) so the same document
  read inconsistently across a session. `after_request` now captures the real
  name the save assigned (from the response) and stashes it on the recording
  (`resolved_target_doc`); the renderer replaces the placeholder with it. Only
  new-doc saves in an active session write it, it rides on the recording (no new
  Redis key) and old sessions gracefully fall back to the placeholder. Note:
  this real name shows in **both** reports consistent with submit/cancel, which
  already did; ask if you want document names redacted from the Safe report.

## [0.12.33] - 2026-08-25

### Fixed

- **App-path classification edge cases from the 0.12.31 hardening (review
  follow-up).**
  - The installed-apps backstop no longer fails *closed*: an out-of-bench absolute
    path (a custom script like `/home/frappe/custom/foo.py`) resolves to a
    filesystem prefix, not an app, so firing the backstop wrongly hid real user
    code from Slow Hot Path / hot-frame findings. It now only fires for reliable
    shapes (relative, or absolute with an `/apps/` segment); venv libs are caught
    by an explicit `site-packages/` check.
  - The stripped third-party lib fragments (`lxml`, `cryptography`, `pydantic`, …)
    are matched only at the **top-level path segment**, so a user submodule named
    like a lib (`myapp/cryptography/…`, the pyinstrument-stripped form of a real
    app path) is no longer misread as framework.
  - `_skip_decorators_to_def` falls back to a direct read when the source-read
    primitive rejects an out-of-bench path, so an app installed outside the bench
    tree still anchors its callsite on the `def`, not the decorator.
  - `_finding_to_dict` normalizes a non-object `technical_detail_json` (a stray
    `null`/list) to an empty dict, so one malformed finding can't crash the render.

## [0.12.32] - 2026-08-25

### Fixed

- **Long `/api/method/…` URLs (and paths) overflowed their table cell in the
  report.** Fixed at the shared level instead of per-table: a single
  `table.data td code` guard now bounds every code cell to its column and wraps
  it at any character across *all* data tables (XHR timing, Web Vitals, orphaned
  XHRs, DB tables, flat queries, …). The load-bearing bit is `display:
  inline-block`: `max-width` is inert on a bare inline `<code>`, which is why the
  bug kept recurring when patched one table at a time. The XHR-timing table also
  gets an explicit URL-column width so it can't be squeezed to a sliver.

## [0.12.31] - 2026-08-25

### Fixed

- **Re-rendering an old report could mislabel a user N+1 as unfixable framework
  code.** 0.12.30 routed the TL;DR hero on `impact_scope_label`, a field absent
  from sessions analyzed before it shipped so a legacy user N+1 fell into the
  framework branch on **Regenerate reports**. The hero now routes on the stable
  `finding_type` (present on every finding) and the card backfills
  `impact_scope_label` from it, so hero and card agree on legacy re-renders.
- **App-path classification misread several bench layouts.** The `apps/` marker
  is now matched only at a path boundary and on the **last** `apps/` segment, so
  a bench installed under an `apps`-containing directory (`/opt/apps/…`) still
  resolves the real app (core framework code is no longer flagged as user code),
  an app whose name ends in `apps` (`webapps`) isn't dropped and a tracked app
  with such a name is still recognised. A third-party lib in an app-local venv
  (`apps/<app>/.venv/…/site-packages/…`) is classified before the user-app check
  so it stays library code, while a directory vendored under a user app and named
  after a lib (`apps/myapp/lxml/…`) is kept as user code.

### Internal

- Consolidated three divergent `apps/`-segment parsers into one canonical
  `base._app_under_apps_dir`; `_extract_app_segment` and `call_tree._frame_top_app`
  now delegate to it. The installed-apps backstop cache is scoped to `frappe.local`
  (per request/job) instead of the process lifetime, so a worker picks up an
  install/uninstall on its next job.

## [0.12.30] - 2026-08-24

### Fixed

- **Self-time "Slow Hot Path" cards showed `@frappe.whitelist()` instead of the
  function name.** pyinstrument anchors a decorated function on its first
  decorator line (CPython 3.11+), so the narrowed self-time snippet rendered the
  decorator rather than the signature. The card now shows the decorator line(s)
  *through* the `def` and moves the highlight + `file:line` onto the `def`
  (e.g. `sales_order.py:795 · calculate_discount`). Render-only re-run the
  flow or use **Regenerate reports** to see it on existing sessions.
- **Framework N+1 could hijack the TL;DR hero with actionable wording.** A Low
  Framework N+1 (Frappe's own code, not user-fixable) could sort into the hero
  and print "the single biggest win here", contradicting its own body. The hero
  now routes user-vs-framework on the analyzer-declared `impact_scope_label`
  (same field the card uses); the user-N+1 title/hero also hedge "up to N×" for
  loops spanning several requests.
- **Slow Hot Path findings blamed third-party libraries as user code.**
  pyinstrument strips the `site-packages/` prefix, so `pydantic`/`click`/… looked
  like app code and got flagged as fixable hot paths. Now only frames from the
  site's installed apps (`frappe.get_installed_apps()`, memoised) are actionable;
  every other package is treated as library code. Needs a **re-analyze**
  (re-profile) to drop existing findings.

### Internal

- Consolidated the hand-copied source-read code into one `source._source_lines`
  (also fixes Server Script callsites silently failing in `_read_source_window`
  / `_skip_decorators_to_def`); removed the now-orphaned
  `_read_function_body_snippet`.
- `analyzers/n_plus_one.py` review cleanups: `_LoopScope` dataclass instead of
  duplicated 14-param builders; the analyze loop bails on multi-variant callsites
  and builds the dominant-action `Counter` once; `min_occurrences` clamped to
  `>= 2`; `<1ms` instead of a misleading `0ms`; dead `avg_ms` / `variant_count` /
  `all_variants` removed; shared `_p95`. Behaviour-preserving.

## [0.12.26] - 2026-05-25

**Renderer extraction COMPLETE `finding_enrichment` phase 3 is the
final extraction. The renderer-package roadmap is fully closed.**

The HIGH-coupling subset that v0.12.16 documented as "deferred until
a proper coupling-graph design" and v0.12.19 further deferred
("needs a sibling `source_resolution.py` extraction first") now
ships, completing the v0.10.0 renderer extraction roadmap.

The path that unblocked this: **v0.12.23's `source_resolution.py`
extraction**. Before that, the 5 phase-3 functions depended on 6
helpers (`_action_dotted_entry`, `_skip_decorators_to_def`,
`_resolve_dotted_to_code`, `_action_entry_callsite`,
`_resolve_frame_key_to_callsite`, `_bench_relative_display`) that
lived in `_internal.py`. Moving them out together would have been an
11-function PR, hard to review. v0.12.23 moved the 6 helpers first as
a clean independent extraction; today's PR moves the remaining 5 +
3 sibling helpers as the final phase.

### Moved

8 functions + 1 constant from `_internal.py` →
`optimus/renderer/finding_enrichment.py`:

- `_find_call_line_in_function_body`: AST-walker for finding a
  callee's call line inside a parent function. Uses `_resolve_source_path`
  (lazy from `source.py`).
- `_retarget_phase1_callsites_to_drilldown_leaf`: re-aim phase-1
  finding callsites at the call site of the deepest user-code frame
  in their drill-down chain. Uses `_find_call_line_in_function_body`
  + `_read_source_snippet` + `_bench_relative_display`.
- `_finding_to_dict` (~200 LOC) the main render-dict builder.
  Flattens a `Optimus Finding` child row, parses the JSON detail
  blob, synthesises a unified `callsite` shape, lazily attaches
  source snippets, handles Server Script Desk-link rewriting,
  builds the LLM-fix block.
- `_attach_representative_callsites`: attach a representative
  callsite (+ `is_representative` flag) to SQL red-flag findings
  by matching their normalized query against the recording calls.
  Uses `walk_callsite` (lazy from `optimus.analyzers.base`),
  `_resolve_source_path`, `_bench_relative_display`,
  `_read_source_snippet`.
- `_markdown_to_safe_html`: render Markdown → sanitised HTML for
  embedding in the report. Lazy `frappe.utils.markdown` /
  `sanitize_html` + `_highlight_diff_html` (from `syntax.py`).
- `_read_function_body_snippet`: read a whole function body
  starting from its `def` line. Used for self-time hot-path
  findings. Lazy `_resolve_source_path` + `_SNIPPET_TRUNCATE_CHARS`
  (from `source.py`) + `optimus.server_script_source` lazy import.
- `_expand_self_time_snippets`: for Slow Hot Path findings with
  empty `drilldown_chain`, narrow the smoking-gun snippet to the
  function's signature line and flag `self_time_no_pinpoint`.
  Uses `_read_function_body_snippet`.
- `_SQL_REDFLAG_FINDING_TYPES` constant used by
  `_attach_representative_callsites`.

Out of `optimus/renderer/_internal.py` (now ~2,265 LOC; was ~2,928),
into existing `optimus/renderer/finding_enrichment.py` (extended
from ~375 LOC → ~995 LOC).

### Implementation

- **Lazy imports of sibling submodules** inside each function body
  rather than at module-top. Same pattern as phase 2 keeps the
  submodule free of circular import risk (`_internal.py` re-imports
  ALL phase-1/2/3 names from `finding_enrichment.py`).
- **Standard back-import block** at the top of `_internal.py`
  re-imports all 8 new names + the constant so call sites
  (including `analyze.py:_finding_to_dict` + `:_markdown_to_safe_html`
  via `renderer.X` package shim) resolve unchanged.
- **Structural-snapshot canary stays byte-identical**: no fixture
  regeneration needed. Confirmed by 14 tests in
  `test_renderer_structure_snapshot.py`.
- **Public-API contract preserved**: the
  `test_renderer_structure_snapshot.py:TestPublicAPIPreserved` block
  tests `_finding_to_dict`, `_markdown_to_safe_html`,
  `_read_function_body_snippet`, all still resolve via `renderer.X`
  through the package `__init__.py` dir-walk.

### Renderer extraction is now complete

| Submodule | Origin | Status |
|---|---|---|
| `source.py` | v0.10.0 | ✓ |
| `syntax.py` | v0.10.0 | ✓ |
| `time_format.py` | v0.10.0 | ✓ |
| `visualization.py` | v0.10.0 | ✓ |
| `call_tree_renderer.py` | v0.12.8 | ✓ |
| `doc_event_renderer.py` | v0.12.10 | ✓ |
| `line_drilldown.py` | v0.12.12 | ✓ |
| `finding_enrichment.py` | v0.12.16 + v0.12.19 + v0.12.26 | ✓ |
| `source_resolution.py` | v0.12.23 | ✓ |

The only thing left in `_internal.py` is the `render()` orchestrator
itself + its immediate inline helpers. The README's "keep integrated"
guidance for that final 800-LOC function still holds splitting
it across submodules would create circular dependencies.

### Unchanged

- Behaviour identical every call site resolves the same function
  through the back-import shim.
- `analyze.py` callers of `renderer._finding_to_dict` and
  `renderer._markdown_to_safe_html` stay green without changes.

### Compatibility

No behaviour change. Pure refactor. Unit suite stays at 1870.

---

## [0.12.25] - 2026-05-25

**Janitor proactive envelope-version census per-key visibility
complement to v0.12.18's sentinel sweep.**

The v0.12.18 release shipped `_sweep_schema_drift` (sentinel-level
signal: "schema version on disk differs from the code's"). This
release adds the follow-up signal: "OK how many cached values are
actually stale?". Useful immediately after a schema bump operators
see "5 of 12 session_meta values are still at envelope v0" and can
plan cleanup vs. let-them-age-out without waiting for per-read
`redis.schema_drift` events to accumulate one-by-one.

### Added

- **NEW `janitor._sweep_envelope_versions()`**: per-key census
  across the `session_meta` cache (the v0.12.21 rollout target).
  Scans `profiler:session:*:meta`, reads each value via
  `frappe.cache.get_value`, unwraps via `redis_schema.unwrap_value`,
  counts per envelope version (current / legacy-unversioned /
  drift-other). Emits one `janitor.envelope_version_census`
  telemetry event with the breakdown in context, severity
  `warning`.
- **Emit gates**: skips telemetry on empty bench (`total == 0`)
  AND on the all-current happy path (`legacy + drift == 0`). Daily
  clean-bench runs stay silent.
- **Wired into `sweep_old_sessions`** as the fifth try/except'd
  inner sweep (after retention, orphan-redis, schema-drift,
  old-telemetry sweeps). Wrapped in its own try/except that emits
  `janitor.sweep_envelope_versions` on its own failure (matching
  the sibling-sweep pattern).
- **NEW `optimus/tests/test_janitor_envelope_census.py`** (~150
  LOC, 11 tests across 3 classes):
  - `TestEmitDecisionMatrix` (6 tests) the emit-or-skip decision
    distilled to a pure function (`_emit_decision`). Empty bench,
    all-current, legacy-only, drift-only, mixed, only-legacy.
  - `TestSweepSourceMatchesDecisionMatrix` (3 tests) source-grep
    canaries: `total == 0` guard present, `(legacy + drift) == 0`
    gate present, event name is `janitor.envelope_version_census`.
  - `TestSweepWiringInDailyCron` (2 tests) source-grep canaries
    on the wiring and the scan pattern.

### Why source-inspection tests (no in-process mocking)

The sweep depends on a live `frappe.cache.get_redis_connection` +
`frappe.cache.scan` + per-key `frappe.cache.get_value` pipeline.
Mocking that pipeline in pure-pytest is fragile (the conftest's
`SimpleNamespace` stub lacks `get_redis_connection` and
`mock.patch.object` replacements don't survive cross-test isolation
in the full suite when other tests have left state behind). The
integration suite (`tests_integration/`) is the right place for the
end-to-end execution test against real Redis out of scope today.

The pure-function `_emit_decision` covers the logic-level contract;
the source-grep canaries cover the wiring contract. Together they
catch any regression in either the emit gate or the cron wiring.

### Compatibility

Pure additive change. No reads of any pre-existing value shape; only
adds a new daily-cron pass. Unit suite stays at 1859 + 11 new = 1870.

---

## [0.12.24] - 2026-05-25

**`session.py` local key helpers retired in favour of
`optimus.redis_keys.session_*` aliases.**

`optimus/session.py` was the last module still defining inline
`profiler:*` f-string key helpers. The v0.12.0 release centralised
every Redis key in `optimus/redis_keys.py` and added
`test_redis_audit.py` to catch new inline f-strings; the session
helpers were exempted from the audit and stayed inline as deferred
cleanup. This release closes that gap. Same pattern as v0.12.20 for
LP capture.

### Changed

- **`optimus/session.py`**: 5 local key helpers (`_active_key`,
  `_meta_key`, `_recordings_key`, `_pending_jobs_key`, `_jobs_key`)
  replaced with module-level aliases to the v0.12.0 redis_keys
  equivalents:
  ```python
  from optimus import redis_keys as _redis_keys

  _active_key = _redis_keys.session_active
  _meta_key = _redis_keys.session_meta
  _recordings_key = _redis_keys.session_recordings
  _pending_jobs_key = _redis_keys.session_pending_jobs
  _jobs_key = _redis_keys.session_jobs
  ```

### Why aliases (not call-site rewrites)

Unlike v0.12.20's LP cleanup which migrated every call site to
`_redis_keys.lp_*(...)`, session.py has 27 internal call sites + 7
test references via `session._meta_key(uuid)` / `session._jobs_key(sid)`.
Replacing 34 call sites would be churn-heavy; aliasing preserves
the existing API surface. The end result is identical (every key
string is built via `redis_keys.session_*`); the difference is
zero call-site churn and zero test churn.

### Byte-identical keys

- `_active_key(user)` → `f"profiler:active:{user}"` ✓ matches `redis_keys.session_active`.
- `_meta_key(sid)` → `f"profiler:session:{sid}:meta"` ✓.
- `_recordings_key(sid)` → `f"profiler:session:{sid}:recordings"` ✓.
- `_pending_jobs_key(sid)` → `f"profiler:session:{sid}:pending_jobs"` ✓.
- `_jobs_key(sid)` → `f"profiler:session:{sid}:jobs"` ✓.

On-disk Redis values from pre-v0.12.24 benches resolve unchanged.

### Unchanged

- The v0.12.0 `test_redis_audit.py` drift checker keys built via
  the alias are reached through `redis_keys.session_*`, which the
  audit's allow-list already covers.
- Behaviour identical every cache write/read produces the same
  key, just resolved through the centralized module.

### Compatibility

Pure cleanup. No behaviour change. Unit suite stays at 1859.

---

## [0.12.23] - 2026-05-25

**Renderer extraction NEW `source_resolution.py` submodule. Prep work
for finding_enrichment phase 3.**

The HIGH-coupling finding-enrichment subset (`_finding_to_dict`,
`_attach_representative_callsites`, etc.) depends on 6 source-
resolution helpers that have been intermixed with action-rendering
code in `_internal.py`. Lifting those 6 helpers to a sibling submodule
NOW means the next renderer-extraction PR can move the finding-
enrichment subset cleanly without dragging in a sprawling helper
family.

### Moved

Six functions from `_internal.py` → `optimus/renderer/source_resolution.py`:

- `_action_dotted_entry(action)`: derive an action's dotted entry-
  point path (RQ Job: method; HTTP `/api/method/<dotted>`: dotted).
- `_skip_decorators_to_def(abs_filename, start_lineno, fn_name)`:
  walk past `@decorator` lines to land on `def <fn_name>` (Python
  3.11+ `co_firstlineno` points at the first decorator, not the def).
- `_resolve_dotted_to_code(dotted)`: `(abs_filename, lineno,
  func_name)` from a dotted module path. Uses `importlib` (NOT
  `frappe.get_attr`: no live-site dependency).
- `_bench_relative_display(abs_path)`: `apps/<app>/...` display form
  via `frappe.utils.get_bench_path`. Falls back to absolute.
- `_action_entry_callsite(action, *, cache)`: full resolution:
  action → dotted → code → `{filename, _abs, lineno, function,
  source_snippet}`.
- `_resolve_frame_key_to_callsite(function_key, *, cache)`: same
  but starting from a repeated-hot-frame key (`short_path::func`).

Out of `optimus/renderer/_internal.py` (now ~2,919 LOC; was ~3,170),
into NEW `optimus/renderer/source_resolution.py` (~260 LOC).

### Implementation

- All 6 functions form a tight cluster (only call each other +
  stdlib + sibling renderer submodules' `_read_source_snippet` /
  `_resolve_source_path` from `source.py`).
- Lazy import of `frappe.utils.get_bench_path` inside
  `_bench_relative_display` preserved keeps the module importable
  in non-bench contexts (pure-pytest).
- Standard back-import block at the top of `_internal.py` re-imports
  all 6 names so call sites (including ~6 in-`_internal.py` callers
  + tests via `renderer.X`) resolve unchanged.
- Structural-snapshot canary stays byte-identical without fixture
  regeneration.

### Why now

`finding_enrichment` phase 3 needs these helpers as a stable
dependency. Two paths were possible:

1. **Move them with phase 3**: would put 6 helpers + 5 finding-
   enrichment functions in the same PR, 11 moves at once.
2. **Move them first** (this PR) clean 6-function extraction
   today; phase 3 becomes a clean 5-function extraction tomorrow.

Option 2 wins on reviewability and on testability (any regression in
option 1 could be blamed on either move; option 2's halves are
independently validated).

### Docs

- `optimus/renderer/README.md`: current-layout block bumped to 9
  submodules; new `source_resolution.py` row added with the 6-
  function inventory.

### Unchanged

- Behaviour identical every call site resolves the same function
  through the back-import shim.
- 59 unit tests across `test_action_entry_callsite.py` (which
  exercises 5 of the 6 moved helpers via `renderer.X`) stay green
  without modification.
- `test_renderer_structure_snapshot.py` stays green (no fixture
  update).

### Compatibility

No behaviour change. Pure refactor. Unit suite stays at 1859.

---

## [0.12.22] - 2026-05-25

**Docs `docs/HMAC-ENVELOPE.md` specifies the future-scheme design
(v2 HMAC-SHA512, v3 AES-SIV, v4+ key rotation) using v0.12.14's
1-byte version marker as the extension point.**

The v0.12.14 release shipped the 1-byte HMAC scheme marker without
specifying what future schemes look like the marker was an extension
point but the extension semantics weren't documented. A future
operator who needs SHA-512 (FIPS 140-3 compliance) or AES-SIV
(encryption at rest in Redis) would have had to re-derive the design
from scratch. This release pre-designs those paths.

### Added

- **NEW `docs/HMAC-ENVELOPE.md`**: documents:
  - The v0 (legacy, pre-v0.12.14) + v1 (current) byte layouts.
  - The backward-compat read path's single-HMAC-step + first-byte
    disambiguation, with the rationale for `\x01` as the marker
    (pickle never emits it; producer-compat table for msgpack /
    JSON / raw bytes).
  - **Scheme v2 (HMAC-SHA512) implementation sketch**: handles
    the 32 → 64 byte signature length change via two-attempt
    verify, preserves v0/v1 compat. Includes a defence-in-depth
    guard against attacker-crafted v0 blobs whose body starts with
    a future scheme marker.
  - **Scheme v3 (AES-SIV authenticated encryption) sketch**: same
    envelope shape as v1; SIV tag replaces HMAC; deterministic-
    encryption fits the multi-read Redis pattern.
  - **Scheme v4+ (key rotation)**: marker low-bits carry a
    key-id; operator-driven extension requiring per-key-id secret
    resolution in `_hmac_secret`.
  - The existing v0.12.14 canary-test suite (~13 tests) + the
    additional `TestSchemeV2RoundTrip` / `TestV0V1V2Coexistence`
    /`TestV1ReaderRejectsV2Blob` tests a future v2 PR should add.
  - Operator notes: how to inspect a blob's scheme from
    `frappe.cache.hget` output; the four-step re-sign procedure
    (no inline migration today); when the janitor's daily cron
    could automate the re-sign post-bump.
  - **Out-of-scope deferrals**: nonce-based AEAD (AES-GCM /
    ChaCha20-Poly1305 don't fit the deterministic-retrieval
    pattern); asymmetric signatures (Ed25519 overkill for the
    intra-bench trust model).

### Why pre-design

When the real need for scheme v2 lands, the operator doing the work
will have:
* The byte layout pre-decided (no design rounds with reviewers).
* The backward-compat semantics pre-specified (no risk of
  inadvertently breaking v0/v1 read paths).
* The canary-test additions enumerated.
* A defence-in-depth guard baked in (the attacker-crafted-v0
  edge case).

The v0.12.14 PR itself was straightforward because the v0 → v1
transition was simple. v1 → v2 involves a signature-length change;
the design needs to live somewhere readable before the implementation
PR lands.

### Unchanged

No code change. Documentation-only PR. Unit suite stays at 1859.

---

## [0.12.21] - 2026-05-25

**Redis-schema rollout continues `session_meta` is the fifth value
migrated to the v0.12.0 `wrap_value` / `unwrap_value` envelope.**

The session metadata dict (set by `api.start`, updated through the
session's life, read on every recording's `before_request` /
`before_job` hook) is now wrapped on write and unwrapped on read.

Previous phases: `settings_cache` (v0.12.11), `retention_backlog` +
`onboarding_seen` (v0.12.13), `explain_cache` (v0.12.17).

### Changed

- **`optimus/session.py:set_session_meta`** now wraps the meta dict
  via `redis_schema.wrap_value` before `frappe.cache.set_value`.
- **`optimus/session.py:get_session_meta`** now unwraps via
  `redis_schema.unwrap_value` and returns the payload dict. Also
  adds a **defensive `isinstance(dict)` normalisation**: if the
  unwrapped value isn't a dict (corrupt write, future-version
  envelope where `unwrap_value` returned the `default=None`), the
  function returns `None` rather than passing through to callers
  which would crash on `.get(...)`.

### Why session_meta

- **Hot path**: read on every recording's request/job hook;
  envelope overhead must be invisible. Single Redis GET +
  isinstance check.
- **Stable dict shape**: fields documented in the docstring; the
  shape is the same v0.3.0+ contract, perfect for envelope.
- **Single writer / single reader pair**: both inside `session.py`,
  no cross-module coordination needed.

### Added

- **NEW `optimus/tests/test_envelope_rollout_phase4.py`** (~155
  LOC, 5 tests):
  - `test_set_session_meta_stores_envelope`: write-path canary.
  - `test_get_session_meta_unwraps_new_envelope`: happy path.
  - `test_get_session_meta_handles_legacy_bare_dict`: the
    migration-safety contract: pre-v0.12.21 bare dicts resolve
    unchanged.
  - `test_get_session_meta_returns_none_for_missing_key`: cache
    miss case.
  - `test_get_session_meta_returns_none_for_corrupt_non_dict`:
    defensive non-dict normalisation.

### Docs

- `docs/REDIS-SCHEMA.md`: `profiler:session:<uuid>:meta` row
  updated to reflect the envelope shape + the defensive
  normalisation note.

### Compatibility

- **Forward** (new readers, old writers): supported via
  `unwrap_value`'s legacy-detection branch.
- **Backward** (old readers, new writers): NOT supported an old
  reader would call `.get("session_uuid")` on the envelope dict and
  get `None` (the envelope dict has `_v` + `data`, not the meta
  fields), then treat the session as inactive. The session's
  recording hooks would skip the request; downstream analyze would
  see fewer recordings than expected. Bench restart cycles workers
  atomically so the mixed window is bounded; in-flight sessions
  during the gap would lose some recordings.

### Unchanged

- `optimus/redis_schema.py`: envelope helpers ship as-is.
- `session_recordings` (the per-session set of recording UUIDs)
  stays unmigrated. Sets aren't a natural fit for the value envelope
  (the envelope wraps a single value; sets are member collections).
  Per-member wrapping would add overhead per recording without
  obvious benefit (members are opaque UUIDs).

Unit suite: 1854 → 1859 (+5 from the new phase-4 test module).
Integration suite unchanged at 39.

---

## [0.12.20] - 2026-05-25

**LP key-helper unification Phase-2 line_profile capture now uses
`optimus.redis_keys.lp_*` instead of its local key helpers.**

The v0.12.0 release centralised every Redis key pattern in
`optimus/redis_keys.py` and added drift-detection (`test_redis_audit.py`),
but `optimus/line_profile/capture.py` kept its own `_active_key` /
`_picks_key` / `_source_key` / `_samples_key` / `_budget_hit_key`
helpers deferred from v0.12.0 as cleanup. This release closes that
gap. Pure cleanup; zero behaviour change.

### Changed

- **`optimus/line_profile/capture.py`**: top-of-module
  `from optimus import redis_keys as _redis_keys` added; the 5 local
  key helpers retired; ~16 call sites migrated to
  `_redis_keys.lp_active(user)` / `_redis_keys.lp_picks(run_uuid)` /
  etc. The `cleanup_run` iterable that walked the local helpers as
  function references now walks the `_redis_keys.lp_*` references
  instead.

### Why this matters

- **Single source of truth**: `optimus/redis_keys.py` is the
  documented "every key built here, every key found via
  `test_redis_audit.py`" location. The LP local helpers were the
  last surviving exception (per `[[reference_optimus_redis_schema]]`).
- **Drift protection**: the v0.12.0 audit test's inline-key regex
  scanned for f-string `profiler:*` patterns; the LP local helpers
  were f-strings, which is why they tripped the audit and got
  flagged on the deferred-work list.
- **Byte-identical keys**: `_redis_keys.lp_active(user)` produces
  the EXACT same string (`profiler:lp:active:<user>`) the local
  helper did. On-disk Redis values from pre-v0.12.20 benches resolve
  unchanged.

### Unchanged

- All v0.12.0 unit tests (`test_redis_audit.py` etc.) they didn't
  need to change because the key strings stayed identical.
- `redis_keys.lp_*` functions in `optimus/redis_keys.py`: the
  receiving side stays as the v0.12.0 documented shape.
- Behaviour identical every cache write/read produces the same
  key, just resolved through the centralized module.

### Compatibility

Pure cleanup. No behaviour change. Unit suite stays at 1854.

---

## [0.12.19] - 2026-05-25

**Renderer extraction `finding_enrichment` phase 2 (drill-down chain
attachers) ships alongside the existing phase 1. Same submodule.**

The drill-down chain cluster `_find_node_in_tree`,
`_walk_drilldown_chain`, `_attach_drilldown_chains`: is a self-
contained sub-cluster of the larger finding_enrichment family that
the v0.12.16 docstring documented as "still in `_internal.py`". Today
it moves into `finding_enrichment.py` alongside the phase 1 helpers.
Same submodule because their architectural identity matches; the
"phase" distinction is about extraction batches, not boundaries.

### Moved

- **`_find_node_in_tree(tree, basename, function)`**: depth-first
  walk a pyinstrument call tree for a `(basename, function)` match.
  Stdlib-only.
- **`_walk_drilldown_chain(tree, callsite, ...)`**: hottest-child
  traversal below a finding's origin frame. Uses
  `_find_node_in_tree` + lazy imports of
  `optimus.renderer.call_tree_renderer._ct_is_other_frame` and
  `optimus.analyzers.base.is_framework_callsite`.
- **`_attach_drilldown_chains(findings, actions, tracked_apps)`**:
  in-place attachment of the chain onto each finding's
  `technical_detail`. Uses `_walk_drilldown_chain` + `json.loads` for
  tree deserialisation.

Out of `optimus/renderer/_internal.py` (now ~3,158 LOC; was ~3,320),
into existing `optimus/renderer/finding_enrichment.py` (extended from
~210 LOC → ~375 LOC).

### Implementation

- The `_ct_is_other_frame` lazy import inside `_walk_drilldown_chain`
  avoids the circular import risk: `call_tree_renderer.py` could
  theoretically grow a dependency on finding_enrichment in the
  future; the lazy form makes that direction safe.
- `is_framework_callsite` already lazy-loaded inside the original
  function body preserved.
- The standard back-import block at the top of `_internal.py`
  re-imports `_find_node_in_tree`, `_walk_drilldown_chain`,
  `_attach_drilldown_chains` so call sites in `render()` resolve
  unchanged through the same shim path.

### What stays in _internal.py (the still-deferred subset)

The HIGH-coupling subset depends on source-resolution helpers
(`_action_dotted_entry`, `_skip_decorators_to_def`,
`_resolve_dotted_to_code`, `_action_entry_callsite`,
`_resolve_frame_key_to_callsite`, `_bench_relative_display`) which
are themselves intermixed with action-rendering code. Phase 3 needs
either a sibling `source_resolution.py` extraction first (clean) or
an expanded back-import design (messy). Per-batch scope decision:
ship phase 2 today (clean), document phase 3 for later.

Still in `_internal.py` pending phase 3:
- `_finding_to_dict` (~200 LOC, the main render-dict builder).
- `_attach_representative_callsites` (calls 6 source-resolution
  helpers above).
- `_expand_self_time_snippets` (calls `_read_function_body_snippet`).
- `_retarget_phase1_callsites_to_drilldown_leaf` (uses
  `_find_call_line_in_function_body`).
- `_find_call_line_in_function_body` (AST walker).

### Docs

- `optimus/renderer/README.md`: current-layout block updated
  (`finding_enrichment.py` now lists phase 1+2 contents); roadmap
  table marks `finding_enrichment` as ◐ phase 1+2 done, ~365 LOC
  remaining.

### Unchanged

- Behaviour identical every call site through `_internal.py`'s
  shim resolves the function the same way.
- All 62 unit tests across `test_drilldown_chain.py` +
  `test_finding_card_smoking_gun.py` (which exercise the moved
  functions via the `renderer.X` package surface) stay green without
  modification.
- `test_renderer_structure_snapshot.py` (14 tests) stays green
  without fixture regeneration output HTML is byte-equivalent.

### Compatibility

No behaviour change. Pure refactor. Unit suite stays at 1854.

---

## [0.12.18] - 2026-05-25

**Janitor proactive schema-drift sweep the daily cron now compares
the persisted `optimus:schema_version` sentinel against the current
`SCHEMA_VERSION` and emits one telemetry event per drift detection.**

The v0.12.0 release introduced the `optimus:schema_version` sentinel
written at app-import as the foundation for future migration paths.
The sentinel was deliberately not READ by anything except the test
"reactive cleanup-on-read is sufficient for the foundation. A future
release can add a janitor pass that enumerates `profiler:*` keys and
migrates / purges those with mismatched versions" (v0.12.0 docstring
in `redis_schema.py`). This release ships the **visibility** half of
that future-release plan; **migration** stays deferred (per-value
shape would need per-value migrators).

### Added

- **NEW `janitor._sweep_schema_drift()`**: pure-function sweep that
  reads the sentinel via `read_schema_sentinel`, compares against
  `SCHEMA_VERSION` and on real drift:
  - Writes the current sentinel via `write_schema_sentinel` so the
    NEXT sweep sees the new value (single emit per drift).
  - Emits one `janitor.schema_sentinel_drift` telemetry event with
    severity `warning` and context `{persisted_version,
    current_version}`.
  - No-ops on the happy path (sentinel == current).
  - No-ops with sentinel-write only (no telemetry) on the fresh-
    install path (sentinel is None) that's the normal startup
    transition, not interesting enough to alert on.
- **`sweep_old_sessions` wired** to call `_sweep_schema_drift` after
  the existing `_sweep_old_telemetry`. Wrapped in its own try/except
  that emits `janitor.sweep_schema_drift` on its own failure
  (matching the sibling-sweep pattern).
- **NEW `optimus/tests/test_janitor_schema_drift.py`** (~200 LOC,
  6 tests):
  - `test_no_op_when_sentinel_matches_current`: happy path.
  - `test_fresh_install_writes_sentinel_no_telemetry`: fresh
    install transition silently writes the sentinel.
  - `test_post_upgrade_drift_emits_telemetry`: sentinel < current
    fires the telemetry warning.
  - `test_post_downgrade_drift_emits_telemetry`: sentinel >
    current fires symmetrically (catches operator downgrade).
  - `test_sentinel_write_failure_swallowed`: Redis hiccup during
    sentinel write doesn't propagate; telemetry still fires.
  - `test_sweep_old_sessions_calls_sweep_schema_drift`: wiring
    canary on the cron entry point.

### Why visibility (not migration)

Per-value migration would need a per-value migrator since each value
shape has its own evolution semantics. The reactive cleanup-on-read
(via `unwrap_value`'s legacy-detection branch + per-read
`redis.schema_drift` telemetry) already handles the data-correctness
path. The proactive sweep's job is **operator visibility**: one
per-day high-confidence notification when the schema actually shifts,
so operators can plan migrations / rollbacks before per-read drift
events flood the telemetry table.

### Unchanged

- `optimus/redis_schema.py`: `read_schema_sentinel` /
  `write_schema_sentinel` / `SCHEMA_VERSION` / `wrap_value` /
  `unwrap_value` all ship as-is.
- `_sweep_orphan_redis_state`, `_sweep_old_telemetry`: the existing
  daily sweeps stay unchanged.

### Compatibility

No behaviour change at the cache-value layer. Pure visibility
addition. On the first daily-cron run after deploying v0.12.18, sites
that have been on the v0.12.0 schema (SCHEMA_VERSION=1) see no drift;
sites that were on an older version (sentinel missing) silently write
the sentinel.

Unit suite: 1848 → 1854 (+6 from the new schema-drift test module).
Integration suite unchanged at 39.

---

## [0.12.17] - 2026-05-25

**Redis-schema rollout continues `explain_cache` is the fourth
value migrated to the v0.12.0 `wrap_value` / `unwrap_value` envelope.**

Previous phases covered `settings_cache` (v0.12.11),
`retention_backlog` + `onboarding_seen` (v0.12.13). This release adds
`explain_cache`: the cross-session cache of EXPLAIN query results
that powers the analyzer's slow-query / missing-index detection.

### Changed

- **`optimus/analyze.py`**: the EXPLAIN cache write/read pair around
  line 1352-1380 now uses the envelope:
  - WRITE: `frappe.cache.set_value(shared_key,
    _redis_schema.wrap_value(result), expires_in_sec=cache_ttl)`.
  - READ: `raw_cached = frappe.cache.get_value(shared_key);
    cached, _version = _redis_schema.unwrap_value(raw_cached)`.

  Top-of-module `from optimus import redis_schema as _redis_schema`
  added alongside the existing `redis_keys as _redis_keys` import.

### Why explain_cache

- **Highest-frequency cache by call count**: every analyze run that
  touches a slow query checks here; the hit rate determines whether
  re-analyze is fast (~5s) or slow (~30s, runs EXPLAIN again).
- **Most complex shape rolled out so far**: payload is
  `list[dict]` (EXPLAIN row results from MariaDB); validates that
  the envelope preserves nested structure cleanly.
- **TTL-bounded**: pre-v0.12.17 cached entries fall off the cache
  naturally within `optimus_explain_cache_ttl_seconds` (default
  3600s); the legacy-shape backward-compat branch covers the brief
  window after deploy.

### Added

- **NEW `optimus/tests/test_envelope_rollout_phase3.py`** (~110
  LOC, 5 tests):
  - `TestExplainCacheEnvelopeRoundTrip` (3 tests)
    list-of-dicts round-trip, empty-list round-trip, legacy
    bare-list pass-through (the migration-safety contract).
  - `TestAnalyzeSourceUsesEnvelope` (2 tests) source-grep canaries
    on the write + read sites.

### Docs

- `docs/REDIS-SCHEMA.md`: `profiler:explain:<cache_key>` row updated
  to reflect the new envelope shape + legacy-compat note.

### Compatibility

- **Forward** (new readers, old writers): supported via
  `unwrap_value`'s legacy-detection branch. Pre-v0.12.17 cached
  EXPLAIN results stored as bare list[dict] still resolve cleanly.
- **Backward** (old readers, new writers): NOT supported. An old
  worker reading a new envelope would try to use the dict as the
  EXPLAIN result, likely crashing downstream when an analyzer
  accesses `result[0]["select_type"]`. Bench restart cycles workers
  atomically; the TTL on the cache (default 1h) means stale-new
  values age out within an hour anyway.

### Unchanged

- `optimus/redis_schema.py`: envelope helpers ship as-is.
- The remaining bare-shaped values (`analyze_inflight`, LP
  `picks`/`source`/`samples`/`active`, the session hash family, the
  Frontend buckets) future PRs roll out one at a time.

Unit suite: 1843 → 1848 (+5 from the new phase-3 test module).
Integration suite unchanged at 39.

---

## [0.12.16] - 2026-05-25

**Renderer extraction `finding_enrichment` phase 1 (the low-coupling
subset) is the eighth submodule out of `_internal.py`.**

The full `finding_enrichment` cluster spans ~11 functions
non-contiguously across ~1500 LOC of `_internal.py`. The previous
batch documented this as a "defer to focused PR" item because of the
high coupling. This release ships the **tight subset**: the 3 pure-
function helpers that have minimal back-coupling leaving the
HIGH-coupling subset (`_finding_to_dict` family + AST walker + chain
attachers) for a future PR.

### Moved

- **`_root_cause_key(finding)`**: `(basename, function)` deepest-
  user-code anchor for a finding. Stdlib-only.
- **`_group_findings_by_root_cause(findings)`**: collapse findings
  sharing a root cause into one primary + `sub_findings` list. Uses
  `_root_cause_key` + `_GROUPING_SEVERITY_RANK`.
- **`_normalize_callsite(callsite)`**: normalize dict-or-string
  callsite shapes to a single `{filename, lineno, function}` dict.
  Stdlib-only.
- **Constant `_GROUPING_SEVERITY_RANK`**: severity-rank lookup
  (different from `doc_event_renderer._SEVERITY_RANK`; different
  values + use).

Out of `optimus/renderer/_internal.py` (now ~3,316 LOC; was ~3,482),
into NEW `optimus/renderer/finding_enrichment.py` (~210 LOC).

### Implementation

- Standard `from optimus.renderer.finding_enrichment import …` shim
  block at the top of `_internal.py`. Re-imports `_GROUPING_SEVERITY_RANK`,
  `_root_cause_key`, `_group_findings_by_root_cause`, `_normalize_callsite`
  so call sites resolve unchanged.
- Structural-snapshot canary stays green without fixture regeneration.

### Deferred (the remaining HIGH-coupling subset)

The following stay in `_internal.py` pending a focused future PR with
proper coupling-graph design:

- `_finding_to_dict` (~200 LOC, the renderer's main finding-to-dict
  builder calls many internal helpers).
- `_walk_drilldown_chain` + `_attach_drilldown_chains`.
- `_attach_representative_callsites` (calls source-resolution
  helpers `_action_dotted_entry`, `_skip_decorators_to_def`,
  `_resolve_dotted_to_code`, `_action_entry_callsite`,
  `_resolve_frame_key_to_callsite`, `_bench_relative_display`).
- `_expand_self_time_snippets`.
- `_retarget_phase1_callsites_to_drilldown_leaf` (uses
  `_find_call_line_in_function_body`).
- `_find_call_line_in_function_body` (AST walker).

A future "finding_enrichment phase 2" PR would need to either move
the source-resolution helper family with the cluster (extracting a
new `source_resolution.py`-style sibling submodule), or leave the
helpers in `_internal.py` and use the back-import pattern at
sufficient scale that the cycle-detection becomes worth designing
for. Neither is a one-batch task.

### Docs

- `optimus/renderer/README.md`: current-layout block bumped to 8
  submodules; roadmap table marks `finding_enrichment` as ◐ (phase 1
  done; rest deferred). Updated cluster-size estimate.

### Unchanged

- Behaviour identical every call site through `_internal.py`'s
  shim resolves the function the same way.
- All unit tests pass without modification (the 3 moved functions
  weren't directly imported by name in any test file outside
  `_internal.py` itself).

### Compatibility

No behaviour change. Pure refactor. Unit suite stays at 1843.

---

## [0.12.15] - 2026-05-25

**Workflow cleanup `.github/workflows/integration.yml`'s 9 hard-coded
`bench run-tests --module` invocations replaced with a single shell
loop driven by an `INTEGRATION_MODULES` env list.**

The v0.11.0 → v0.12.7 deferred-tests roadmap grew the integration
workflow from 3 to 9 modules. Each was a separate ~4-line stanza
copied + edited from its predecessor. Adding a future module meant
remembering the boilerplate; reviewers had to verify the per-stanza
shape stayed consistent.

### Changed

- **`.github/workflows/integration.yml`**: the `Run the integration
  suite` step now declares its modules in one place:
  ```yaml
  env:
    INTEGRATION_MODULES: |-
      test_install_smoke
      test_recording_lifecycle_e2e
      test_atomic_lua_merge_concurrent
      test_telemetry_flush_doctype_sink
      test_ai_privacy_exclusion_on_api
      test_regenerate_reports_idempotent
      test_phase2_tool_orphan_recovery
      test_safe_report_self_contained_on_real_bench
      test_janitor_sweeps_actually_delete
  ```
  A shell `while read` loop iterates the list and invokes `bench
  run-tests` per module. Adding a future module is a one-line edit
  to the env list.
- **Failure accumulation**: the pre-v0.12.15 implementation used
  `set -e`, which made the FIRST failing module abort all siblings
  (despite the YAML comment claiming otherwise). The new accumulator
  pattern runs EVERY module then fails the workflow if any failed
  a single push surfaces every failure at once. **Behaviour
  improvement**: more signal per CI run when a refactor breaks two
  unrelated test modules.

### Unchanged

- Per-module log artifacts (`integration-<module>.log`) still upload
  on failure via the existing artifact-upload step. No log path
  changes.
- The 9 module names same set, same order, exact same module paths.
- All other workflow steps (services, caches, install, summary,
  artifact upload) untouched.
- Frappe v16 bench bootstrap path via `.github/helper/install.sh`:
  unchanged.

### Compatibility

CI-only change. Local `bench run-tests --app optimus
--module optimus.tests_integration.<name>` invocations are unaffected.

Unit suite unchanged at 1843. Integration suite unchanged at 39.

---

## [0.12.14] - 2026-05-25

**HMAC envelope versioning `sign_blob` / `unsign_blob` now embed a
1-byte scheme version between the signature and the payload.**

The v0.12.0 `wrap_value` rollout addressed value-shape versioning at
the cache-value boundary. The HMAC envelope at the bytes-on-the-wire
boundary (`optimus/session.py:sign_blob` / `unsign_blob`, signing the
pickled pyinstrument trees that recordings stash in Redis) had no
equivalent versioning hook. A future signing-scheme bump (HMAC-SHA512,
AES-SIV, key-rotation tag) would have required a hard cutover; this
release adds the extension point so future bumps land cleanly.

### Changed

- **`optimus/session.py:sign_blob`** now inserts a 1-byte scheme
  marker (`_HMAC_SCHEME_V1 = 0x01`) between the 32-byte HMAC and the
  payload. The HMAC covers the version-tagged body
  (`HMAC(\\x01 + payload)`), so tampering with the marker is detected
  on read.
- **`optimus/session.py:unsign_blob`** handles two body shapes after
  the 32-byte signature:
  - **v1 (current, v0.12.14+)**: body starts with
    `_HMAC_SCHEME_V1`; strip the marker, return `body[1:]`.
  - **v0 (legacy, pre-v0.12.14)**: body is the raw payload; return
    `body` as-is.

  The single HMAC verification step handles both cases for v1 the
  HMAC was computed over `\\x01 + payload` AND that's exactly what the
  body is; for v0 the HMAC was computed over the payload AND the body
  is just the payload. Post-verify, the body's first byte
  disambiguates.

### Why `\x01` as the marker

Pickle (the only producer of payloads for `sign_blob` today) never
uses `\x01` as a leading opcode:

- Pickle protocols 2-5 start with `\x80` (PROTO opcode).
- Pickle protocol 0 starts with printable ASCII opcodes (`(`, `c`,
  `[`, etc.).

So a legacy pre-v0.12.14 pickle payload's first byte can never
accidentally trigger the v1 strip branch in `unsign_blob`. Future
producers (msgpack, JSON, raw binary) just need to avoid `\x01` as a
leading byte or write through the v1 path so the marker is
explicit.

### Added

- **NEW `optimus/tests/test_hmac_envelope_versioning.py`** (~220
  LOC, 13 tests):
  - **`TestSignUnsignRoundTrip`** (3 tests): v1 round-trip for
    typical payload, empty payload, pickle-shaped payload.
  - **`TestLegacyShapeBackwardCompat`** (2 tests): hand-crafted
    pre-v0.12.14 v0 blobs (no version marker) still verify and
    return the original payload; pickle-shaped legacy blobs work
    too (the `\x80` first byte stays as-is, no incorrect strip).
  - **`TestNewShapeByteLayout`** (1 test): canary on the byte
    layout `[32-byte HMAC] + \\x01 + payload`, length =
    `32 + 1 + len(payload)`.
  - **`TestTamperingDetection`** (3 tests): tampered signature →
    None; tampered version byte → None (HMAC covers it); tampered
    payload → None.
  - **`TestEdgeCases`** (4 tests): too-short input → None; non-bytes
    input → None; `sign_blob` rejects non-bytes; the
    no-stable-secret path passes through unsigned (preserves Phase
    K behaviour when `frappe.conf.encryption_key` is absent).

### Compatibility

- **Forward** (new readers, old writers): supported. The v0 branch
  in `unsign_blob` handles pre-v0.12.14 blobs cleanly.
- **Backward** (old readers, new writers): NOT supported. A
  pre-v0.12.14 reader computes HMAC over the body bytes (which now
  include the version marker) and gets a verification mismatch →
  returns None → the recording / pyinstrument tree is silently
  dropped on that worker. Bench restart cycles all workers
  atomically, so the mixed window is small. On a multi-day rollout
  where workers don't all restart together, in-flight recordings
  during the gap would be lost (same constraint as the
  `wrap_value` rollout in v0.12.11+).

### Unchanged

- `_has_stable_hmac_secret()` and `_hmac_secret()`: secret
  resolution unchanged.
- `_SIG_LEN = 32`: signature length unchanged (still SHA-256).
- The Phase K no-secret pass-through path (returns raw blob when
  `frappe.conf.encryption_key` is absent) unchanged. The version
  marker is only inserted when the HMAC actually fires.

Unit suite: 1830 → 1843 (+13 from the new envelope-versioning test
module). Integration suite unchanged at 39.

---

## [0.12.13] - 2026-05-25

**Redis-schema rollout continues `retention_backlog` and
`onboarding_seen` are the second and third values migrated to the
v0.12.0 `wrap_value` / `unwrap_value` envelope.**

v0.12.11 shipped the first migration (`settings_cache`). This release
continues the rollout to two more values, both simple-shape (int +
string) which exercises the legacy-detection branch in
`unwrap_value` more thoroughly than the dict-shaped `settings_cache`
did.

### Changed

- **`optimus/janitor.py`**: both `retention_backlog` write sites
  (after-cap + after-clear) now wrap their int payload via
  `redis_schema.wrap_value(backlog)` / `redis_schema.wrap_value(0)`.
  No in-app reader exists yet (operator-facing metric only), so the
  rollout is write-only for now; the future-safety value is that any
  consumer reading directly from Redis gets the envelope shape.
- **`optimus/api.py`**: `mark_onboarding_seen` writes via
  `wrap_value("1")` and `check_onboarding_seen` reads via
  `unwrap_value(...)`. Both shapes (new envelope + legacy bare string)
  resolve to a truthy `bool(payload)` so the toast-dismissed semantics
  are unchanged.

### Added

- **NEW `optimus/tests/test_envelope_rollout_phase2.py`** (~200 LOC,
  7 tests):
  - `TestRetentionBacklogEnvelope` (2 tests): write-shape assertion
    + source-grep canary against a regression that reverts the wrap.
  - `TestOnboardingSeenEnvelopeReadCompat` (3 tests): unwrap of new
    envelope → truthy; unwrap of legacy bare string `"1"` → truthy
    (the migration-safety contract); unwrap of missing key → falsy.
  - `TestOnboardingSeenEnvelopeWriteShape` (2 tests): source-grep
    canaries on `mark_onboarding_seen` (writes via `wrap_value`)
    and `check_onboarding_seen` (reads via `unwrap_value`).

### Docs

- `docs/REDIS-SCHEMA.md`: `optimus:retention_backlog` and
  `profiler:onboarding_seen:<user>` rows updated to reflect the new
  envelope shape + legacy-compat note.

### Compatibility

- **Forward** (new readers, old writers): supported for
  `onboarding_seen` via `unwrap_value`'s legacy-detection branch.
  Not relevant for `retention_backlog` (write-only).
- **Backward** (old readers, new writers): NOT supported for
  `onboarding_seen`: an old reader would do `bool(envelope_dict)`
  which is always truthy (dicts are truthy in Python). The
  practical effect on a mid-deploy bench is that some users might
  see "onboarding already dismissed" even when the underlying value
  was just set; the toast stays hidden either way, so no user
  visible issue. For `retention_backlog`, old code reading via
  `int(envelope_dict)` would crash but there's no in-app reader.

### Unchanged

- `optimus/redis_schema.py`: envelope helpers ship as-is.
- All other Redis values the session hash family, the LP pick
  keys, `explain_cache`, `analyze_inflight`: all still bare-shaped.
  Future PRs roll out one at a time as the cost/benefit warrants.

Unit suite: 1823 → 1830 (+7 from the new envelope-rollout-phase-2
test module). Integration suite unchanged at 39.

---

## [0.12.12] - 2026-05-25

**Renderer extraction `line_drilldown` is the seventh submodule out
of `_internal.py`. Structural snapshot stays byte-identical.**

The line_drilldown cluster was the README's "single biggest remaining
chunk" (Internal coupling, 840 LOC nominal). The extraction landed at
416 LOC by scoping NARROWER than the README's original outline:
`_find_call_line_in_function_body` (AST-walking helper) and the
finding-enrichment helpers it serves (`_retarget_phase1_callsites_to_drilldown_leaf`,
`_root_cause_key`, `_group_findings_by_root_cause`) stay in
`_internal.py` for the still-pending finding_enrichment extraction.

### Moved

- **Semi-public surface** (called by `analyze.py` via the
  package shim):
  - `_build_line_drilldown_callsite_index(session_doc)`: builds
    the `(basename, function_name) → hottest-line` lookup powering
    the finding-card "Line-Level Drilldown hot line: …" callout.
- **Public render entry-point**:
  - `_render_line_drilldown_panel(session_doc)`: the section HTML
    builder. Empty string when the session has no phase-2 runs.
- **Internal helpers**:
  - `_make_line_drilldown_lookup`: Jinja adapter for tuple-keyed
    lookups.
  - `_phase2_invoked`: per-function "did it run?" check (delegates
    to `optimus.line_profile.analyzer._function_invoked`).
  - `_render_phase2_function_table`: per-function HTML table.
  - `_render_phase2_diff_table`: cross-run delta HTML table.
- **Back-compat aliases** (pre-v0.7.x renames):
  - `_build_phase2_callsite_index = _build_line_drilldown_callsite_index`
  - `_make_phase2_lookup = _make_line_drilldown_lookup`
  - `_render_phase2_panel = _render_line_drilldown_panel`

Out of `optimus/renderer/_internal.py` (now ~3,470 LOC; was ~3,886),
into NEW `optimus/renderer/line_drilldown.py` (~416 LOC).

### Implementation

- The new submodule imports `_highlight_python_snippet` from
  `optimus.renderer.syntax` (the v0.10.0 extraction) and
  `_format_duration_ms` from `optimus.renderer.time_format` (also
  v0.10.0). Lazy imports of `optimus.line_profile.diff` and
  `optimus.line_profile.analyzer` stay intact.
- Standard `from optimus.renderer.line_drilldown import …` block at
  the top of `_internal.py` re-imports every name (public + aliases)
  so package-level dir-walk re-export still surfaces them under
  legacy `optimus.renderer.X` paths.
- Output HTML byte-equivalent: `test_renderer_structure_snapshot.py`
  (14 tests) stays green without fixture regeneration.

### Why narrower than the README

The README's 840-LOC estimate bundled `_find_call_line_in_function_body`
(AST-walking helper) and `_retarget_phase1_callsites_to_drilldown_leaf`
(callsite-rewriting helper) into the line_drilldown cluster. In
practice, both are called by code that stays in `_internal.py` (the
`render()` orchestrator's finding-enrichment phase). Moving them now
would require a back-import that's then immediately re-imported into
the orchestrator defeating the goal of a clean cluster boundary.
The finding_enrichment extraction will own those helpers.

### Docs

- `optimus/renderer/README.md`: current-layout block bumped to 7
  submodules; roadmap table marks `line_drilldown` as ✓ done.
  Updated `finding_enrichment` row to note the additional helpers it
  now owns. 1 cluster remains (plus `render()` orchestrator which is
  flagged "keep integrated").

### Unchanged

- Behaviour identical every call site through `_internal.py`'s
  shim resolves the function the same way.
- `analyze.py` still calls `renderer._build_line_drilldown_callsite_index`
  unchanged via the package re-export.
- All unit tests that resolve via `renderer.X` (test_render_phase2_panel.py,
  test_line_drilldown_matching.py, test_line_profile_job_capture.py,
  test_renderer_structure_snapshot.py:test_build_line_drilldown_callsite_index_resolves)
  stay green without changes.

### Compatibility

No behaviour change. Pure refactor. Unit suite stays at 1823.

---

## [0.12.11] - 2026-05-25

**Redis-schema versioning first value migrated to the `wrap_value`
/ `unwrap_value` envelope.**

The v0.12.0 release shipped the versioning foundation
(`optimus/redis_schema.py`: `wrap_value`, `unwrap_value`,
`SCHEMA_VERSION`, sentinel-write at app-import) but deliberately did
not wrap any existing value. This release starts the rollout:
**`settings_cache`** is the first value to migrate.

### Why settings_cache first

* **Hot path**: `get_config()` is called from every request hook;
  the envelope overhead has to be invisible.
* **Single writer + single reader**: both inside
  `optimus/settings.py`, no cross-module coordination.
* **Stable dict shape**: `OptimusConfig.__dict__` is well-defined.
  Future schema bumps would touch the dataclass fields, which is
  exactly the situation the envelope was designed for.
* **Cache invalidation already in place**: the Optimus Settings
  DocType controller's `on_update` deletes the key, so the next
  request rebuilds the value with the new envelope shape
  automatically. Rollout proves itself live on the first save after
  upgrade.

### Changed

- **`optimus/settings.py:get_config()`**:
  - WRITE: `frappe.cache.set_value(_CACHE_KEY,
    redis_schema.wrap_value(cfg.__dict__))` instead of bare
    `set_value(_CACHE_KEY, cfg.__dict__)`.
  - READ: `payload, _version = redis_schema.unwrap_value(
    frappe.cache.get_value(_CACHE_KEY))`; new-shape envelopes
    unwrap to the dict, legacy pre-v0.12.11 bare-dict values pass
    through unchanged via `unwrap_value`'s legacy-detection branch.

### Added

- **NEW `optimus/tests/test_settings_envelope_rollout.py`** (~200 LOC,
  4 tests, all pure-pytest with a dict-backed `_FakeCache`):
  - `test_fresh_write_stores_envelope_not_bare_dict`: write-path
    canary; asserts the post-write cache value is shaped
    `{"_v": SCHEMA_VERSION, "data": {...}}`.
  - `test_hit_on_enveloped_value_returns_config`: new-shape read
    path; cache HIT reconstructs OptimusConfig without re-resolving.
  - `test_hit_on_legacy_bare_dict_returns_config`: **the
    migration-safety contract**. Pre-v0.12.11 writers stored bare
    dicts; new readers must NOT crash. Catches a regression where
    `unwrap_value`'s legacy-detection branch goes away.
  - `test_drift_falls_through_to_resolve`: a future-schema
    envelope (`_v=999`) triggers fall-through to `_resolve` AND a
    `redis.schema_drift` telemetry event; the next write produces a
    fresh current-version envelope so the cache doesn't stay broken.

### Docs

- `docs/REDIS-SCHEMA.md`: `optimus_settings_cached` row updated to
  reflect the new envelope shape; legacy-compat note added.

### Compatibility

- **Forward** (new readers, old writers): supported. The legacy
  bare-dict path stays open in `unwrap_value` for as long as readers
  might encounter pre-v0.12.11 values.
- **Backward** (old readers, new writers): NOT supported. An old
  worker reading a new-shape value would try
  `OptimusConfig(**{"_v": 1, "data": {...}})` and fail on the
  unrecognised `_v` keyword arg. Bench restart cycles all workers
  at once, so the mixed-state window is the bounded few-second
  gap between worker stop + worker start. Per
  `[[reference_optimus_redis_schema]]` the rollout was always going
  to require a single-bench restart cadence; this is documented in
  the schema-bump contract.

### Unchanged

- `optimus/redis_schema.py`: the envelope helpers ship as-is; no
  edits to the wrap/unwrap logic. Only the call-site code changed.
- All other Redis values `retention_backlog`, `analyze_inflight`,
  `onboarding_seen`, `explain_cache`, the session hash, etc. all
  still bare-shaped. Future PRs roll out one at a time.

Unit suite: 1819 → 1823 (+4 from the new envelope-rollout test
module). Integration suite unchanged at 39.

---

## [0.12.10] - 2026-05-25

**Renderer extraction `doc_event_renderer` is the sixth submodule
out of `_internal.py`. Structural snapshot stays byte-identical.**

Per the v0.10.0 renderer-package roadmap, the doc-event lifecycle
cluster was the next target Moderate coupling per the README
(touches lifecycle-binding logic) but cleanly module-import-time
self-contained.

### Moved

- **Public surfaces** (called from the render orchestrator in
  `_internal.py`):
  - `_extract_target_doc(form_dict)`: best-effort pull of
    `{doctype, name}` from a request's form_dict.
  - `_attach_action_context(actions, findings, recordings_by_uuid)`
    in-place enrichment of `target_doc` + `hook_events`.
  - `_build_doc_event_breakdown(findings)`: pure-function transform
    that groups findings by DocType → lifecycle event.
- **Internal helpers** (only called within the cluster):
  - `_module_from_filename`, `_doctype_from_controller_path`,
    `_build_doc_event_hook_index`, `_doc_event_hook_index`,
    `_finding_hook_events`, `_finding_lifecycle_bindings`.
- **Constants**: `_LIFECYCLE_EVENTS`, `_KIND_DOC_EVENTS_HOOK`,
  `_KIND_CONTROLLER_OVERRIDE`, `_SEVERITY_RANK`.

Out of `optimus/renderer/_internal.py` (now ~3,869 LOC; was ~4,213),
into NEW `optimus/renderer/doc_event_renderer.py` (~423 LOC).

### Implementation

- `_SEVERITY_RANK` is a local constant in the new submodule (the
  same name exists in `_internal.py` as `_GROUPING_SEVERITY_RANK`
  with different values unrelated; renamed-in-original avoided
  collision). The new submodule's `_SEVERITY_RANK` matches the
  pre-extraction local-scope name + values.
- Standard `from optimus.renderer.doc_event_renderer import …`
  shim block at the top of `_internal.py` re-imports every public
  name + every constant, so package-level dir-walk re-export still
  surfaces them under legacy `optimus.renderer.X` paths.
- Output HTML byte-equivalent: `test_renderer_structure_snapshot.py`
  (14 tests) stays green without fixture regeneration.

### Docs

- `optimus/renderer/README.md`: current-layout block bumped to 6
  submodules; follow-up roadmap table marks `doc_event_renderer` as
  ✓ done. 3 clusters remain (`line_drilldown`, `finding_enrichment`,
  `render()` orchestrator).

### Unchanged

- Behaviour identical every call site through `_internal.py`'s
  shim resolves the function the same way.
- All 57 unit tests across `test_doc_event_lifecycle.py` +
  `test_action_context.py` (which resolve via `renderer.X`) stay
  green without test changes.

### Compatibility

No behaviour change. Pure refactor. Unit suite stays at 1819.

---

## [0.12.9] - 2026-05-25

**Bug fix `api.regenerate_reports` now enforces its documented
"Ready or Failed sessions only" contract.**

v0.12.4 surfaced (via the new integration test) that
`api.regenerate_reports` had **no `status` gate** in its
implementation. The docstring claimed "Allowed on Ready OR Failed
sessions" but the code accepted any status Recording, Stopping,
Analyzing all re-rendered. Re-rendering an in-flight session would
attach an incomplete report to a still-running analyze, which the
pipeline would then overwrite on completion. Confusing for
operators; load-bearing only for the few who had a Failed session
they wanted to re-render after a renderer fix.

### Changed

- **`api.regenerate_reports` now throws `ValidationError`** for any
  status outside `{Ready, Failed}` with a message pointing the
  operator at `retry_analyze` as the recourse for stuck pipelines
  (`api.py:1167-1180`). The gate fires after the
  ``session_uuid`` / row-existence checks but before any other side
  effect, so refused calls produce zero attachment churn.

### Added

- **`optimus/tests/test_regenerate_reports_api.py::test_status_gate_rejects_non_terminal_sessions`**
  pure-pytest source-inspection test that confirms the gate is
  present and the error message points at `retry_analyze`.
- **`optimus/tests_integration/test_regenerate_reports_idempotent.py::test_regenerate_refuses_non_terminal_status`**
  integration test that demotes a session to `Analyzing` and
  asserts the endpoint raises with an operator-friendly message.

### Compatibility

Soft breaking. Any external automation that called
`regenerate_reports` against an Analyzing / Recording / Stopping
session would now see a `ValidationError`. In practice no operator
flow does this the UI button is only visible on Ready / Failed
sessions per the existing `test_button_visible_on_ready_and_failed`
test. Anyone shelling out to the endpoint directly (rare) would have
been getting incomplete / overwritten reports before this fix.

### Discovery → fix lineage

- v0.12.4 CHANGELOG documented the gap as "out of scope for this PR".
- v0.12.9 (this PR) closes it.

Unit suite: 1819 (1818 + 1 new source-inspection test). Integration
suite: 39 (38 + 1 new test in the existing module).

---

## [0.12.8] - 2026-05-25

**Renderer extraction `call_tree_renderer` is the fifth submodule
out of `_internal.py`. Structural snapshot stays byte-identical.**

Per the v0.10.0 renderer-package roadmap
(`optimus/renderer/README.md`), the call-tree panel cluster was the
next lowest-coupling target. Moves:

* `_CALL_TREE_MAX_DEPTH`, `_CALL_TREE_HARD_CAP`: depth constants.
* `_CT_OTHER_RE`: synthetic-placeholder regex.
* `_ct_is_other_frame`, `_ct_is_sql_leaf`, `_ct_is_user_frame`: node
  classifiers.
* `_render_call_tree_node`, `_render_call_tree_panel`: the rendering
  pair.

Out of `optimus/renderer/_internal.py` (now ~4,213 LOC; was ~4,420),
into NEW `optimus/renderer/call_tree_renderer.py` (~225 LOC). The 4
extracted functions only call each other plus a lazy
`optimus.analyzers.base.FRAMEWORK_APPS` import inside `_ct_is_user_frame`
self-contained cluster as flagged in the README's coupling table.

### Implementation

- The new submodule carries a local copy of the tiny `_e` HTML-escape
  helper (4 lines) rather than importing `_internal._e`. Avoids a
  circular import: `_internal.py` re-imports the call-tree names so
  call sites resolve unchanged and importing back from `_internal`
  would close the cycle.
- The standard `from optimus.renderer.call_tree_renderer import …`
  block lives at the top of `_internal.py` (right after the
  v0.10.0 visualization-module import block). Every name in the
  extracted cluster is re-imported including the constants and
  the regex so package-level `__init__.py`'s dir-walk re-export
  still surfaces them under the legacy `optimus.renderer.X` paths
  the unit suite uses (`test_call_tree_render.py`).
- Output HTML is byte-equivalent: the structural-snapshot canary
  (`test_renderer_structure_snapshot.py`) stays green without
  regenerating the golden fixture.

### Docs

- `optimus/renderer/README.md`: current-layout block updated;
  follow-up roadmap table marks `call_tree_renderer` as ✓ done in
  v0.12.8; 4 clusters remain (`line_drilldown`, `doc_event_renderer`,
  `finding_enrichment`, `render()` orchestrator).

### Unchanged

- The render path itself every caller of `_render_call_tree_panel`
  / `_render_call_tree_node` (test code + the one call site in
  `_internal.py`'s `render` function) keeps working through the
  re-import shim.
- `optimus/tests/test_call_tree_render.py`: pure-pytest unit tests
  resolve the names via `renderer._render_call_tree_panel` etc.
  through the package `__init__.py` re-export; no change needed.

### Compatibility

No behaviour change. Pure refactor. Unit suite stays at 1818.
Structural snapshot stays byte-identical (no fixture update).

---

## [0.12.7] - 2026-05-25

**Integration test `janitor.sweep_old_sessions` actually deletes.
Seventh and final row of the v0.11.0 deferred-tests table is now
ticked. The integration extraction roadmap is complete.**

The janitor's `sweep_old_sessions` (janitor.py:96-139) is the daily
cron that enforces the retention policy: Ready / Failed sessions older
than `DEFAULT_RETENTION_DAYS` (90, configurable via
`site_config.optimus_session_retention_days`) get hard-deleted. The
unit suite covers individual sweep functions in isolation but mocks
the deletion. It can't prove that the cron actually deletes the
DocType row + cascades to attached File rows, or that the
terminal-state filter is correct.

### Added

- **NEW `optimus/tests_integration/test_janitor_sweeps_actually_delete.py`**
  (~250 LOC, 4 tests). Each test seeds an Optimus Session with a
  controlled `started_at` + status, calls
  `janitor.sweep_old_sessions()` and asserts the post-sweep state.
  `tearDown` tracks every UUID created so anything the sweep DIDN'T
  delete (negative controls) gets wiped:
  - `test_sweep_deletes_session_older_than_retention`: the canary.
    100-day-old Ready session → deleted. Without this, the Optimus
    Session table grows unbounded.
  - `test_sweep_keeps_session_within_retention`: negative control.
    30-day-old Ready session → kept. Catches over-aggressive
    deletion.
  - `test_sweep_keeps_active_sessions_regardless_of_age`:
    terminal-state contract. 100-day-old Analyzing session → kept.
    The daily sweep filters `status IN (Ready, Failed)` exclusively;
    non-terminal states are the 5-minute `sweep_stale_sessions`'s
    job.
  - `test_sweep_cascades_attached_file_deletion`: disk-hygiene
    contract. Deletes the session AND its `raw_report_file` File
    row. Orphan File rows would inflate disk usage forever even
    though the parent session is gone.
- Workflow line in `.github/workflows/integration.yml`.

### Per-test isolation

- Per-test unique `session_uuid` tracked in `self._uuids` list;
  tearDown wipes any UUID that survived the sweep (negative-control
  rows) plus their attached File rows.
- The synthetic File-row insertion clears `frappe.local.request`
  before insert so Frappe's `validate_file_extension` hits its
  no-request bypass same pattern `analyze._save_report_file`
  uses for the same reason.

### Docs

- `optimus/tests_integration/README.md`: row 7 of the extraction
  roadmap ticked. **All 7 deferred-tests rows now complete.**

### Unchanged

- `optimus/janitor.py`: function under test stays as-is.
- All unit-suite janitor tests (`test_janitor.py`,
  `test_janitor_telemetry.py`, etc.) they stay as the pure-pytest
  backstop.

### Compatibility

No behaviour change. Pure test addition. Integration-suite total:
34 → 38 tests. Unit suite stays at 1818.

### Milestone

The v0.11.0 deferred-tests roadmap is now fully complete:

1. ✓ v0.12.1 `test_atomic_lua_merge_concurrent.py`
2. ✓ v0.12.2 `test_telemetry_flush_doctype_sink.py`
3. ✓ v0.12.3 `test_ai_privacy_exclusion_on_api.py`
4. ✓ v0.12.4 `test_regenerate_reports_idempotent.py`
5. ✓ v0.12.5 `test_phase2_tool_orphan_recovery.py`
6. ✓ v0.12.6 `test_safe_report_self_contained_on_real_bench.py`
7. ✓ v0.12.7 `test_janitor_sweeps_actually_delete.py`

Every high-impact integration scenario the v0.7.x architecture
review identified now has a real-bench canary.

---

## [0.12.6] - 2026-05-25

**Integration test safe-report self-containment on the real bench.
Sixth row of the v0.11.0 deferred-tests table is now ticked.**

The safe-report HTML is the **dev-shop interchange format**: a
self-contained file an operator can email / attach / archive without
needing a live Frappe bench to view it. Per
`[[feedback_safe_report_self_contained]]`: "no CDN/remote fetches;
load-bearing offline guarantee with a canary acceptance test." The
unit suite (`test_report_a11y.py::test_report_is_self_contained_offline`)
covers this against the in-memory render. It can't cover the on-disk
file after Frappe's `file_manager` writes it.

### Added

- **NEW `optimus/tests_integration/test_safe_report_self_contained_on_real_bench.py`**
  (~200 LOC, 3 tests). Each test creates a minimal synthetic Optimus
  Session, calls `api.regenerate_reports(uuid)`, reads
  `raw_report_file` via the File doc and asserts:
  - `test_on_disk_report_has_no_remote_resource_urls`: mirrors the
    unit-suite canary at the integration boundary: no `src=https?:`,
    no `<link href=https?:`, no `@import`, no `url(http`. Includes
    a positive sanity check (at least one human-facing anchor link
    exists) so the negative checks don't trivially pass on an empty
    page.
  - `test_on_disk_report_has_no_inline_or_external_javascript`:
    no `<script` tag in any form (the safe report is JS-free, which
    is part of why it's safe to open in an arbitrary browser).
  - `test_on_disk_report_does_not_reference_live_bench_asset_urls`
    no `/assets/`, no `/files/`, no `/api/method/` in
    `src`/`href` positions. Bench-local asset references would
    render in a live-bench browser but break the moment the file is
    moved off-bench.
- Workflow line in `.github/workflows/integration.yml`.

### Per-test isolation

- Unique `session_uuid` per test; explicit File-row + Session-row
  cleanup in tearDown.
- `setUp` does the regenerate call so each test gets fresh on-disk
  HTML (independent of sibling-test side effects).

### Docs

- `optimus/tests_integration/README.md`: row 6 of the extraction
  roadmap ticked. 1 row remains
  (`test_janitor_sweeps_actually_delete.py`).

### Unchanged

- `optimus/api.py` `regenerate_reports`: endpoint under test stays
  as-is.
- `optimus/analyze.py` `_save_report_file`: file-write path
  unchanged.
- Unit-suite self-containment canaries
  (`test_report_a11y.py`, `test_lens_promo.py`, etc.) stay as the
  pure-pytest backstop.

### Compatibility

No behaviour change. Pure test addition. Integration-suite total:
31 → 34 tests. Unit suite stays at 1818.

---

## [0.12.5] - 2026-05-25

**Integration test Phase-2 tool-2 orphan recovery. Fifth row of the
v0.11.0 deferred-tests table is now ticked.**

On Python 3.12+ line_profiler drives the process-global
`sys.monitoring` PROFILER_ID (tool 2). A pre-`fbf3179` failure mode
left tool 2's LINE events registered process-wide after a botched
teardown → every subsequent request in that worker line-traced → CPU
peg + frozen UI. The `fbf3179` fix added the worker-respawn recovery
path: `optimus._startup_probe_tool2()` reclaims tool 2 at app-import
if it's owned by `line_profiler` (i.e. a prior worker died
mid-Phase-2 and its state survived). The unit suite
(`test_line_profile_monitoring.py`) covers `release_monitoring_tool()`
at the function-call boundary. It can't cover the startup probe in a
real bench with `frappe.logger()` reachable and the v0.8.0 telemetry
path live.

### Added

- **NEW `optimus/tests_integration/test_phase2_tool_orphan_recovery.py`**
  (~210 LOC, 4 tests). Each test manipulates `sys.monitoring` tool 2
  state directly (via `use_tool_id` / `set_events` / `free_tool_id`),
  invokes `optimus._startup_probe_tool2()` and asserts the
  post-probe state. `setUp` + `tearDown` hard-reset tool 2 to free
  so a leak from one test cannot poison the rest of the suite.
  - `test_probe_reclaims_leaked_line_profiler_tool_2_on_simulated_worker_respawn`
    the canary. Register tool 2 as `"line_profiler"` with LINE
    events on, call probe, assert tool 2 is now unowned + events
    cleared. Without the probe, this leak would line-trace every
    later request → CPU peg + freeze.
  - `test_probe_is_noop_when_tool_2_is_already_free`: happy path.
    Probe does NOT grab the tool slot itself (catches a regression
    where the probe might accidentally register as owner).
  - `test_probe_warns_but_does_not_reclaim_non_line_profiler_owner`
    boundary contract. Register tool 2 as
    `"third-party-debugger"`, call probe, assert ownership is
    PRESERVED. Without this constraint, the probe would silently
    break a third-party profiler / IDE debugger.
  - `test_probe_emits_no_telemetry_on_happy_path`: quiet-on-success
    contract. The probe runs at every worker import; emitting
    telemetry on the no-op path would flood
    `Optimus Telemetry Event` with worker-restart noise. Confirms
    `emit_failure` only fires when the probe itself raises (the
    error branch).
- Workflow line in `.github/workflows/integration.yml`.

### Per-test isolation

- **`setUp` + `tearDown` hard-reset tool 2** via
  `sys.monitoring.set_events(PID, 0)` + `free_tool_id(PID)`: same
  pattern as the unit suite's `_guarantee_no_leak_escapes` autouse
  fixture. A leaked tool from one test silently slows every later
  test in the suite, so this guard is non-negotiable.
- **`setUp` + `tearDown` wipe `Optimus Telemetry Event` rows for
  `event_name="startup_probe_tool2"`** so the no-telemetry happy-path
  assertion is tight.
- **Skips on Python < 3.12** via `pytest.mark.skipif(not _HAS_MON)`
  `sys.monitoring` is the 3.12+ entry point that drives the whole
  pathway under test.

### Docs

- `optimus/tests_integration/README.md`: row 5 of the extraction
  roadmap ticked. 2 rows remain
  (`test_safe_report_self_contained_on_real_bench.py`,
  `test_janitor_sweeps_actually_delete.py`).

### Unchanged

- `optimus/__init__.py` `_startup_probe_tool2`: the function under
  test stays as-is.
- `optimus/line_profile/capture.py` `release_monitoring_tool`:
  unchanged.
- All v0.7.x unit-suite tool-2 tests
  (`optimus/tests/test_line_profile_monitoring.py`) they stay as
  the pure-pytest backstop.

### Compatibility

No behaviour change. Pure test addition. Integration-suite total:
27 → 31 tests. Unit suite stays at 1818.

---

## [0.12.4] - 2026-05-25

**Integration test `api.regenerate_reports` is byte-stable across
consecutive calls. Fourth row of the v0.11.0 deferred-tests table is
now ticked.**

`api.regenerate_reports(session_uuid)` (api.py:1121-1241) re-renders
the safe-report HTML from an already-analyzed session without
re-running the analyze pipeline. Its purpose is to let an operator
pick up a renderer / template upgrade on a historical session without
the cost of re-analysis. That makes it **load-bearing for upgrades**:
v0.7.0 template polish, v0.10.0 renderer split, every later round of
finding-card refinement all shipped on the assumption that
operators could regenerate old sessions and see the new UI.

The pure-pytest unit test
(`optimus/tests/test_regenerate_reports_api.py`) does source
inspection only: whitelisted, takes session_uuid, doesn't enqueue
analyze, calls clear_cached_pdf, gates on permissions. It says
nothing about the output. What it can't prove:

* That two consecutive `regenerate_reports` calls produce
  **byte-identical** HTML. Future non-determinism (a fresh UUID, a
  dict-iteration order change, a `time.time()` snapshot) would
  silently start producing diff'd HTML breaking `regenerate` as a
  way to roll forward and breaking any safe-report diffing workflow.
* That the endpoint actually attaches HTML to
  `Optimus Session.raw_report_file` and the URL resolves.
* That a session-data change produces a different HTML (the canary's
  complement; catches silent caching).
* That the documented "Allowed on Ready OR Failed sessions" claim
  holds.

This integration test fills that gap.

### Added

- **NEW `optimus/tests_integration/test_regenerate_reports_idempotent.py`**
  (~260 LOC, 4 tests). Patches
  `optimus.renderer._internal._now_iso` to a fixed string at the
  test-class level so the embedded "Generated at" stamp is
  deterministic (otherwise two consecutive renders would differ by
  their stamp alone). Each test uses a unique session_uuid +
  minimal synthetic Optimus Session (reqd fields only) + explicit
  cleanup of attached File rows in tearDown.
  - `test_two_consecutive_regenerates_produce_byte_identical_html`
    the canary. `api.regenerate_reports(uuid)` twice, no changes
    in between; the two `file_doc.get_content()` results must be
    byte-identical. Catches future non-determinism in the renderer.
  - `test_regenerate_attaches_html_to_raw_report_file_and_url_resolves`
    the side-effect contract: `raw_report_file` URL set,
    File row is private + attached_to_doctype="Optimus Session" +
    content starts with `<!DOCTYPE` or `<html`.
  - `test_regenerate_byte_diff_when_session_field_changes`: the
    canary's complement. Render once, snapshot. Mutate `title` via
    `frappe.db.set_value`. Render again, snapshot. The two HTMLs
    must DIFFER and the new title must appear in HTML 2 but not
    HTML 1. Catches silent caching.
  - `test_regenerate_works_on_failed_status_session`: sets
    `status="Failed"`, calls regenerate, asserts it succeeds +
    attaches a fresh file. Validates the docstring claim that
    Failed sessions are explicitly allowed ("unblocks a demo when
    a render-time bug was fixed" api.py:1147-1150).
- Workflow line in `.github/workflows/integration.yml` to run the new
  module against the bench-bootstrapped `test_site`.

### Per-test isolation

- **Unique `session_uuid` per test** so attached File rows scope
  cleanly.
- **`setUpClass` patches `optimus.renderer._internal._now_iso`** to
  a fixed timestamp via `mock.patch`. Module-attribute lookup at
  render time means the patch takes effect immediately for every
  render through the API endpoint.
- **`tearDown` explicit cleanup**: `frappe.db.delete("File",
  {attached_to_doctype: "Optimus Session", attached_to_name: name})`
  to wipe every File row regenerate created (one per call), then
  `frappe.delete_doc("Optimus Session", name, force=1)`.

### Discovery

- `api.regenerate_reports` has **no `status` gate**: any session
  status (Ready, Failed, Analyzing, etc.) re-renders. The docstring
  says "Allowed on Ready OR Failed" but the code doesn't enforce it.
  Out of scope for this PR; documented in the test that exercises
  the Failed branch.

### Docs

- `optimus/tests_integration/README.md`: row 4 of the extraction
  roadmap ticked. 3 rows remain
  (`test_phase2_tool_orphan_recovery.py`,
  `test_safe_report_self_contained_on_real_bench.py`,
  `test_janitor_sweeps_actually_delete.py`).

### Unchanged

- `optimus/api.py`: the endpoint under test stays as-is.
- `optimus/renderer/_internal.py`: `_now_iso` is patched per-test;
  production behaviour unchanged.
- `optimus/analyze.py`: `_render_and_attach_reports` /
  `_save_report_file` stay as-is.
- `optimus/report_context.py`: `build_report_context` stays as-is.
- All v0.7.0 unit-suite regenerate tests
  (`optimus/tests/test_regenerate_reports_api.py`) they stay as
  the pure-pytest source-inspection backstop.

### Compatibility

No behaviour change. Pure test addition. Integration-suite total:
23 → 27 tests. Unit suite stays at 1818.

---

## [0.12.3] - 2026-05-25

**Integration test `api.suggest_fix` honours
`ai_excluded_finding_types`. Third row of the v0.11.0 deferred-tests
table is now ticked.**

The v0.9.0 release (`043fa66`) shipped AI privacy hardening: the
`ai_excluded_finding_types` Settings field (Small Text, multi-line,
exact case-sensitive match) backed by `ai_fix.is_finding_type_excluded()`.
The unit-suite tests (`optimus/tests/test_ai_privacy.py`) cover the
parser, the helper, the inner `ai_fix.suggest_fix(finding)` refusal,
and a `requests.post`-never-called spy. They can't prove:

* That the **whitelisted endpoint** `api.suggest_fix(session_uuid,
  finding_ref, regenerate)` actually honours the exclusion before any
  AI dispatch there's a separate refusal site at `api.py:1333-1347`
  with its own user-readable error message.
* That the live Optimus Settings cache invalidation (the doc's
  `on_update` deletes `redis_keys.settings_cache()`) propagates so the
  endpoint sees the operator's edit without a restart.
* That the v0.8.0 telemetry event `ai.fix_call_refused_by_exclusion`
  (severity `warning`, context `{finding_type: ...}`) actually lands
  in `tabOptimus Telemetry Event` after a refusal.
* That the exclusion is case-sensitive at the API boundary.

That gap is what this integration test fills.

### Added

- **NEW `optimus/tests_integration/test_ai_privacy_exclusion_on_api.py`**
  5 tests covering the v0.9.0 exclusion gate at the live API
  boundary against real MariaDB + the live Optimus Settings cache:
  - `test_excluded_finding_type_throws_with_clear_error_message`:
    `api.suggest_fix(session_uuid, "0")` on a "Slow Query" finding
    while "Slow Query" is in the exclusion list → raises
    `frappe.ValidationError` with a message that contains both
    "exclusion list" and "Optimus Settings" (verbatim substrings
    from the user-facing message at api.py:1343-1346).
  - `test_excluded_finding_type_emits_telemetry_refusal_event`:
    after the refusal raises, `telemetry.flush()` lands exactly one
    row in `Optimus Telemetry Event` with
    `event_name="ai.fix_call_refused_by_exclusion"`,
    `severity="warning"` and `last_context` mentioning the
    refused finding type.
  - `test_exclusion_is_case_sensitive_at_api_boundary`: exclusion
    = "slow query" (lowercase), finding type = "Slow Query"
    (capitalised). With `ai_fix.suggest_fix` patched to a benign
    stub, the endpoint reaches the stub (gate doesn't fire on case
    mismatch) and returns its payload. Zero refusal telemetry rows
    afterwards.
  - `test_empty_exclusion_list_does_not_refuse`: exclusion = ""
    (empty Small Text). Endpoint reaches the stubbed AI dispatch
    and returns its payload. Zero refusal telemetry rows.
  - `test_settings_save_invalidates_cache_so_api_picks_up_new_exclusion`
    start with exclusion = ""; first call succeeds (stub
    invoked). Save Optimus Settings with exclusion = "Slow Query"
    → the doc's `on_update` deletes `redis_keys.settings_cache()`.
    Second call → raises the exclusion error WITHOUT invoking
    `ai_fix.suggest_fix`. Confirms the cache-invalidation contract
    across the integration boundary.
- Workflow line in `.github/workflows/integration.yml` to run the new
  module against the bench-bootstrapped `test_site`.

### Per-test isolation

- **Unique `session_uuid` per test** (`test-{frappe.generate_hash
  (length=12)}`) so the synthesised Optimus Session doesn't collide
  with sibling tests in the same process.
- **`setUpClass` patches `ai_fix.is_available` to True** so the
  endpoint's early "AI fix suggestions aren't configured" guard
  doesn't preempt the exclusion gate. Production is unaffected the
  patch is scoped to this TestCase only.
- **`setUp` snapshots `telemetry_enabled`, `telemetry_sink_doctype`,
  `ai_enabled`, `ai_suggest_findings`, `ai_excluded_finding_types`**
  from the live Settings doc, then forces the test env. `tearDown`
  restores whatever the original values were.
- **`tearDown` does `frappe.delete_doc("Optimus Session", name, force=1)`
  + `frappe.db.delete("Optimus Telemetry Event", {event_name:
  "ai.fix_call_refused_by_exclusion"})`** so the bench is left clean.
- **Non-refusal tests patch `optimus.ai_fix.suggest_fix`** to a
  benign stub (`unittest.mock.patch.object`) so the test never
  reaches a real LLM HTTP call.

### Synthetic Optimus Session

- The session is created directly via `frappe.get_doc({
  "doctype": "Optimus Session", "session_uuid": ..., "title": ...,
  "user": "Administrator", "status": "Ready", "started_at": now,
  "findings": [{"doctype": "Optimus Finding",
  "finding_type": "Slow Query", "severity": "high",
  "title": "test finding", "llm_fix_json": ""}]}).insert(...)`. We
  deliberately avoid the full `api.start → analyze` pipeline because
  the refusal gate at `api.py:1333` only needs `status="Ready"` +
  `findings[0].finding_type IN exclusion-list`; standing up a real
  workload would be extra surface area for no test value.

### Docs

- `optimus/tests_integration/README.md`: row 3 of the extraction
  roadmap ticked. 4 rows remain
  (`test_regenerate_reports_idempotent.py`,
  `test_phase2_tool_orphan_recovery.py`,
  `test_safe_report_self_contained_on_real_bench.py`,
  `test_janitor_sweeps_actually_delete.py`).

### Unchanged

- `optimus/api.py`: the endpoint under test stays exactly as-is.
- `optimus/ai_fix.py`: the helpers under test (`is_finding_type_excluded`,
  `is_available`, `AI_ELIGIBLE_FINDING_TYPES`) stay as-is.
- `optimus/settings.py`: resolve / cache logic unchanged.
- `Optimus Settings` / `Optimus Session` / `Optimus Finding` DocType
  JSONs schemas are the v0.9.0 / pre-existing shapes.
- All v0.9.0 unit-suite ai-privacy tests
  (`optimus/tests/test_ai_privacy.py`) they stay as the pure-pytest
  backstop.

### Compatibility

No behaviour change. Pure test addition. Integration-suite total:
18 → 23 tests. Unit suite stays at 1818.

---

## [0.12.2] - 2026-05-25

**Integration test telemetry flush → Optimus Telemetry Event DocType
end-to-end. Second row of the v0.11.0 deferred-tests table is now
ticked.**

The v0.8.0 release (`5529cde`) shipped opt-in failure telemetry: a
bounded in-process deque, a scheduled `flush()`, the `Optimus Telemetry
Event` DocType, a JSONL sink and signature-based dedup. The
unit-suite tests (`optimus/tests/test_telemetry.py`) cover the emit
hot path, the bounded deque, signature dedup, path/context scrub,
settings clamps and `flush()` against a **mocked** `frappe.db.sql`.
What they can't prove: that `flush()` actually writes a row that lands
in `tabOptimus Telemetry Event` with the right shape, that the
DocType's deterministic `name` (sha1 of `event_name|signature`) enforces
the upsert correctly, that toggling `telemetry_enabled` via the live
Settings doc invalidates the cached config and that the PII-scrubbed
traceback round-trips through MariaDB unchanged. That gap is what this
integration test fills.

### Added

- **NEW `optimus/tests_integration/test_telemetry_flush_doctype_sink.py`**
  5 tests covering the v0.8.0 telemetry pipeline against real
  MariaDB + the live Optimus Settings cache invalidation:
  - `test_emit_then_flush_persists_doctype_row`: canonical
    round-trip. Emit once, flush, assert one row exists with the right
    `event_name`, `severity`, `count=1`, populated `first_seen` /
    `last_seen` / `optimus_version` / `python_version` /
    `frappe_version`.
  - `test_repeated_emits_dedup_to_single_row_with_count`: 5 emits
    with the same `event_name` + `exc=None` (deterministic signature)
    → one DocType row with `count=5`. Validates the signature-dedup
    grouping at flush time.
  - `test_flush_no_op_when_master_disabled`: toggle
    `telemetry_enabled` OFF via `frappe.get_single('Optimus Settings')
    → save`, emit, flush. Returns 0; no DocType row created. Confirms
    the master gate is honoured at flush time AND that the
    `on_update` cache-invalidation hook fires so `flush()` sees the
    new value.
  - `test_persisted_row_has_scrubbed_traceback`: raise a real
    `ValueError`, emit with that exception, flush. The persisted
    `last_traceback` must contain `<bench>/apps/optimus/` (the
    scrubbed marker for the optimus frame) AND must NOT contain
    `/Users/` / `/home/` / `/private/` raw absolute prefixes.
    Locks in the PII-scrub round-trip through MariaDB.
  - `test_second_flush_increments_count_via_upsert`: emit 3 + flush,
    emit 4 + flush; assert one row with `count=7`. Confirms the
    v0.8.0 `INSERT … ON DUPLICATE KEY UPDATE count = count +
    VALUES(count)` SQL path executes (not a duplicate-key error or a
    second-row insert).
- Workflow line in `.github/workflows/integration.yml` to run the new
  module against the bench-bootstrapped `test_site`.

### Per-test isolation

- **Unique `event_name` prefix per test** (`test.{frappe.generate_hash
  (length=10)}`) so concurrent runs / sibling tests can't collide on
  the shared `Optimus Telemetry Event` table.
- **`setUp` snapshots `telemetry_enabled` + `telemetry_sink_doctype`**
  from the live Settings doc, then forces both ON. `tearDown`
  restores whatever the original values were the bench is left in
  the same state it was found in.
- **`tearDown` does `frappe.db.delete('Optimus Telemetry Event',
  {event_name: like prefix%})`** because `_write_doctype` uses direct
  SQL that auto-commits past the `FrappeTestCase` per-test
  transaction.
- **`setUp` + `tearDown` both call `telemetry.drain_for_test()`** so
  emit-deque state can't bleed across tests in the same Python
  process.

### Docs

- `optimus/tests_integration/README.md`: row 2 of the extraction
  roadmap ticked. 5 rows remain
  (`test_ai_privacy_exclusion_on_api.py`,
  `test_regenerate_reports_idempotent.py`,
  `test_phase2_tool_orphan_recovery.py`,
  `test_safe_report_self_contained_on_real_bench.py`,
  `test_janitor_sweeps_actually_delete.py`).

### Unchanged

- `optimus/telemetry.py`: the function under test. The integration
  test is exactly that testing, not editing.
- `Optimus Telemetry Event` DocType JSON schema is the same v0.8.0
  shape; the test asserts the columns that release defined.
- All v0.8.0 unit-suite telemetry tests
  (`optimus/tests/test_telemetry.py`) they stay as the pure-pytest
  backstop that runs on every PR.

### Compatibility

No behaviour change. Pure test addition. Integration-suite total: 13 →
18 tests. Unit suite stays at 1818 (the new file in
`tests_integration/` is invisible to the pytest collector).

---

## [0.12.1] - 2026-05-25

**Integration test atomic Lua merge under multi-worker contention.
First row of the v0.11.0 deferred-tests table is now ticked.**

The v0.11.0 release shipped the real-bench integration harness with two
pilot tests; `optimus/tests_integration/README.md` enumerated seven
deferred follow-ups. This is the first of those: a real-Redis + real-Lua
+ real-threading test that proves the v0.7.x bg-tracking trilogy
(`a356f64` → `0e4a270` → `f30f44e`) is lossless under genuine
multi-worker contention. The unit-suite version
(`test_session_jobs.py::TestAtomicMergeJobMetaConcurrent`) silently
`pytest.skip`s when Redis/Lua aren't available under pure pytest,
that's every run. The integration version is the first-class CI gate.

### Added

- **NEW `optimus/tests_integration/test_atomic_lua_merge_concurrent.py`**
  5 tests covering the v0.7.x trilogy's invariants under real Redis
  + Lua:
  - `test_recording_uuid_and_status_race_is_lossless`: the canonical
    regression test. 50 distinct job_ids × 2 racing threads per job
    (one writes `recording_uuid`, one writes `status`), released
    simultaneously via `threading.Barrier`. Asserts every job has
    BOTH fields after the dust settles.
  - `test_concurrent_distinct_job_ids_dont_clobber`: 20 threads
    write to 20 distinct hash fields simultaneously; validates the
    per-field cjson isolation inside the Lua script.
  - `test_setdefault_first_writer_wins`: 20 threads race
    `_SETDEFAULT_JOB_META_LUA` after a known first-writer's seed; the
    first value must survive.
  - `test_fallback_path_writes_when_lua_unavailable`: single-thread
    test (`frappe.local` is main-thread only). Monkey-patches
    `frappe.cache.eval` to raise; asserts `_atomic_merge_job_meta`
    still writes via the Python read-modify-write fallback.
  - `test_atomic_merge_does_not_raise_when_lua_unavailable`:
    defensive lock-in: the wrapper catches eval failures silently and
    the host code never sees the underlying error.
- Workflow line in `.github/workflows/integration.yml` to run the new
  module against the bench-bootstrapped `test_site`.
- README row in `optimus/tests_integration/README.md` ticked with a
  pointer to the new file.

### Engineering

- 5 new integration tests; integration suite total 8 → 13. Unit suite
  unchanged at 1818 passing (the unit-suite backstop at
  `test_session_jobs.py::TestAtomicMergeJobMetaConcurrent` continues
  to skip under pure pytest).
- Each test owns a per-test fixture session_uuid + purges the jobs
  hash in setUp/tearDown independent of the autouse
  `cleanup_session` fixture (which handles Optimus Session DocType
  rows but not arbitrary Redis hashes the test creates directly).
- The 4 race-test methods pre-compute the prefixed Redis key in the
  main thread (the same technique the unit-suite version uses;
  `frappe.local.conf` isn't initialised in non-main threads).

### Deferred

The remaining 6 rows of the integration-test extraction roadmap stay
deferred `test_telemetry_flush_doctype_sink`,
`test_ai_privacy_exclusion_on_api`,
`test_regenerate_reports_idempotent`,
`test_phase2_tool_orphan_recovery`,
`test_safe_report_self_contained_on_real_bench`,
`test_janitor_sweeps_actually_delete`. Each is a similar-sized
follow-up PR using the same harness pattern.

Version: 0.12.0 → 0.12.1.

---

## [0.12.0] - 2026-05-24

**Redis schema versioning foundation closes the architecture review's
mid-term refactor list.**

Pre-v0.12.0, every Redis key Optimus writes had been evolving across
the v0.5 → v0.11 sweep (the v0.7.x bg-tracking trilogy added per-job
hashes; v0.8.0 added the telemetry buffer; v0.5.1 split combined
frontend metrics into separate XHR/vitals lists) and **nothing in the
codebase carried a version tag**: not the key names, not the value
envelopes, not a startup sentinel. The HMAC envelope used for
``profiler:tree:*`` was bare ``sig | pickle``; a future change to the
pyinstrument tree shape would silently corrupt reads with no detection
layer. Five modules also built keys via inline f-strings, scattering
the schema surface across the codebase.

This release establishes the foundation. It does NOT retroactively
wrap every existing Redis value in a versioned envelope (that would
break in-flight benches); it makes every FUTURE schema change safe by
construction.

### Added

- **NEW `optimus/redis_keys.py`**: single source of truth for every
  Redis key Optimus writes. ~22 public builder functions, one per key
  pattern. ``SCHEMA_VERSION = 1`` constant + a ``KEY_PATTERNS`` tuple
  the audit test cross-references against the doc.
- **NEW `optimus/redis_schema.py`**: versioned-value envelope helpers
  (``wrap_value`` / ``unwrap_value``) + schema-version sentinel write/
  read (``write_schema_sentinel`` / ``read_schema_sentinel``). The
  helpers are opt-in for new code; legacy un-wrapped values continue
  to read exactly as today. On drift detection, ``unwrap_value``
  emits a ``redis.schema_drift`` telemetry event (via the v0.8.0
  pipeline) so operators see the mismatch in
  ``Optimus Telemetry Event``.
- **NEW `docs/REDIS-SCHEMA.md`**: full schema documentation. Every
  key pattern × value shape × encoding × TTL × lifecycle, with a
  versioning contract section + a contributor checklist. The audit
  asserts this doc stays in lock-step with ``KEY_PATTERNS``.
- **NEW `optimus/tests/test_redis_audit.py`**: drift-protection
  canary in the v0.11.1 audit-test style. Two assertions: no inline
  f-string keys inside ``frappe.cache.*`` calls (orphans are listed
  with file:line on failure); ``redis_keys.KEY_PATTERNS`` equals the
  documented inventory. Plus 4 round-trip tests for the envelope +
  sentinel helpers.
- **NEW schema-version sentinel write** at app import in
  ``optimus/__init__.py`` (after the existing ``_startup_probe_tool2``
  / ``_try_install_capture_wraps`` patches). Best-effort; a Redis
  hiccup never breaks app load.

### Migrated

15 inline ``f"profiler:..."`` / ``f"optimus:..."`` keys across 6 files
now resolve through ``redis_keys.*`` builders:
``optimus/api.py`` (5), ``optimus/hooks_callbacks.py`` (3),
``optimus/analyze.py`` (5 + delete sites in ``_cleanup_redis``),
``optimus/settings.py`` (1), ``optimus/janitor.py`` (1),
``optimus/session.py`` (3 ``delete_session_state`` cleanup lines),
``optimus/optimus/doctype/optimus_settings/optimus_settings.py`` (1).
Behaviour-preserving the strings the builders return are identical
to the f-strings they replace; no deployed Redis state shifts.

### Untouched

- The HMAC ``sign_blob`` / ``unsign_blob`` envelope adding a version
  tag inside the signed envelope is a follow-up with its own
  migration story.
- ``session.py`` / ``line_profile/capture.py``'s pre-v0.12.0 internal
  helpers (``_active_key``, ``_meta_key``, etc.) those callers don't
  go through ``frappe.cache.X(literal_key, ...)``; they pass the
  helper's return value, which is invisible to the audit.
- Every existing Redis value envelope no wrapping in this PR. The
  ``wrap_value`` / ``unwrap_value`` helpers are reserved for the next
  schema-version bump.

### Deferred

- **Wrap every existing value in a versioned envelope** (per-key
  rollout in v0.13.0+).
- **Add a version tag inside the HMAC envelope** (worth its own PR
  with a migration path for in-flight signed blobs).
- **Migrate the jobs hash to JSON-only encoding** to drop the dual-
  encoding hazard documented in REDIS-SCHEMA.md § 5.
- **Janitor proactive purge on schema-version mismatch**: reactive
  cleanup-on-read is sufficient for the foundation.
- **Unify the legacy ``session._meta_key`` etc. into ``redis_keys``**
  could be done now but doubles the diff size; cleaner as its own
  follow-up.

### Engineering

- 7 new tests in ``test_redis_audit.py``. Full suite **1818 passing
  + 1 skipped** (1811 → 1818). Ruff clean.
- Two existing wiring tests (``test_analyze_run_v5_wiring`` +
  ``test_correlation_header``) updated to grep for the new
  ``redis_keys.X(`` builder calls instead of the migrated inline
  f-strings.

Version: 0.11.1 → 0.12.0.

---

## [0.11.1] - 2026-05-24

**Telemetry instrumentation sweep closes the v0.8.0 deferral.**

v0.8.0 (`5529cde`) shipped opt-in failure telemetry with 15 hand-picked
top-of-stack migration sites and an explicit deferral: *"migration of
remaining ~65 log_error sites picked once we see the v0.8.0 signal
shape."* This release closes that deferral with a sweep of **72 additional
sites** across 8 files, plus a **drift-protection audit test** that
forever-after fails CI if a new `frappe.log_error(...)` call lands
without a matching `telemetry.emit_failure(...)` within the next 16
lines.

### Added

- **NEW `optimus/tests/test_telemetry_audit.py`**: the forever-after
  drift-protection canary. Walks every `.py` file under `optimus/`,
  asserts every `frappe.log_error(` line has a `telemetry.emit_failure(`
  call within 16 lines after. Excludes `tests/`, `tests_integration/`,
  `patches/`, `renderer/_internal.py` (deferred per the renderer-split
  roadmap) and `telemetry.py` itself (its sink-failure handler can't
  recurse into emit). Lists orphans with file:line on failure so a new
  contributor knows exactly where to add the emit. The audit is the
  v0.11.1 contract from this PR forward, drift is mechanically caught.

### Code

- `optimus/api.py`: 16 new emit sites (`api.set_draining_window`,
  `api.scheduler_check`, `api.inline_analyze.mark_failed`,
  `api.inline_analyze.run`, `api.frontend_metrics.{xhr,vitals}_{rpush,ltrim}`,
  `api.regenerate_reports.{fetch,ai_backfill}`, `api.suggest_fix.persist`,
  `api.humanize_steps.fetch`, `api.refill_indexes.per_table`,
  `api.phase2.{force_stop_redis_cleanup,force_stop_parent_save,scheduler_check}`).
- `optimus/analyze.py`: 22 new emit sites
  (`analyze.{custom_hook.{not_callable,load_failed},singleflight_reenqueue,
  bg_job_wait_reenqueue,auto_arm_phase2,missing_session,analyzer_failed,
  ai_auto_suggest_outer,ai_index_suggest_outer,pyi_tree.{load_failed_both_paths,
  signature_mismatch,deserialize},sidecar.load_failed,bg_job.{persist_row,
  persist_batch},ai_auto_suggest,ai_backfill,ai_index_suggest,humanize_steps,
  render_raw_report,save_report_file,cleanup_session_state}`). Dynamic
  identifiers (analyzer_name, recording_uuid, filename, table) go into
  `context=`, not the event_name, so the DocType-level dedup groups all
  failures of the same class under one row.
- `optimus/janitor.py`: 14 new emit sites covering the 7 outer
  sweep wrappers + the 7 inner-loop sites (per-old-session deletes,
  enqueue_failed, stopping re-enqueue, phase-2 cleanup ×2, stuck phase-2
  ×2).
- `optimus/infra_capture.py`: 6 new emit sites
  (`infra_capture.{process_metrics,system_metrics,loadavg,db_metrics,
  redis_metrics,rq_metrics}`).
- `optimus/install.py`: 5 new emit sites
  (`install.after_install.{auto_role,tracked_apps_seed}`,
  `install.on_user_role_change`, `install.before_uninstall.capture`,
  `install.uninstall.cleanup`).
- `optimus/hooks_callbacks.py`: 5 sites missed by the v0.8.0 sweep
  (`after_request.{infra_end,header_injection,pyi_dump,sidecar_dump}`,
  `after_job.infra_end`).
- `optimus/analyzers/explain_flags.py`: 1 new emit site
  (`analyzers.explain_flags.row_parse`).
- `optimus/analyzers/index_suggestions.py`: 2 new emit sites
  (`analyzers.index_suggestions.{optimizer_failure,dropped}`).
- `optimus/line_profile/analyzer.py`: 1 new emit site
  (`phase2.rerender_failed`).

Every migrated site keeps its existing `frappe.log_error(...)` call
unchanged the emit is **additive**, never a replacement. Bare
`except Exception:` blocks were converted to `except Exception as exc:`
to feed the exception into `emit_failure`.

### Event-name taxonomy (forever-after convention)

- **Module prefix**: `api.`, `analyze.`, `janitor.`, `infra_capture.`,
  `install.`, `analyzers.`, `phase2.`, `after_request.`, `after_job.`
- **Phase suffix** where the failure has a natural inner identity
  (e.g. `analyze.pyi_tree.deserialize`).
- **Dynamic identity in context, not event_name**: the per-analyzer
  failures all share `event_name="analyze.analyzer_failed"` with the
  analyzer name in `context["analyzer"]`. Keeps the operator-facing
  Optimus Telemetry Event list view scannable as instrumentation grows.

### Operator notes

- Defaults preserve existing behavior telemetry stays opt-in
  (`telemetry_enabled` default OFF). This release adds instrumentation,
  not surveillance.
- High-rate loops (frontend XHR/vitals rpush, per-finding AI auto-
  suggest, per-pyi-tree deserialize, per-analyzer, per-bg-job, per-table
  index, janitor per-old-session deletes) compress to a handful of
  unique signatures at flush time via the v0.8.0 signature dedup one
  DocType row per `(event_name, signature)` with `count=N`. The deque's
  `maxlen=500` provides backpressure if a single 10-minute window
  somehow produces > 500 distinct signatures.

### Deferred

- `optimus/renderer/_internal.py`: graceful-degradation paths inside
  the 60+ silent excepts. Picked up in a follow-up PR using the
  renderer-split extraction recipe in `optimus/renderer/README.md`. The
  allowlist entry in `test_telemetry_audit.py` documents the deferral.
- Event-name standardization for the v0.8.0-migrated sites they're
  shipped + stable; no reason to churn.
- A Frappe report ranking telemetry events by recent count operator UX,
  not blocked by this PR.

### Engineering

- 1 new test (`test_telemetry_audit.py::test_no_orphan_log_error_sites`,
  the drift-protection canary). Unit suite: 1810 → 1811 passing,
  1 skipped. Ruff clean.

---

## [0.11.0] - 2026-05-24

**Real-bench integration-test foundation CI workflow + harness + two
pilot tests.**

The pre-v0.11.0 CI (`.github/workflows/tests.yml`) is a fast (~6 s)
pure-pytest pipeline using the Frappe stub in `optimus/tests/conftest.py`
great for logic regressions, blind to the integration layer:
`before_request` / `after_request` / `before_job` / `after_job` hooks,
`scheduler_events`, the atomic Lua merge for bg-job tracking (the v0.7.x
trilogy's `TestAtomicMergeJobMetaConcurrent` test is explicitly skipped
in pure-pytest because it needs a real Redis), the recording lifecycle
end-to-end, the `bench install-app` path, `bench migrate` idempotence,
and the line_profiler tool-2 startup probe.

This release stands up the foundation: a parallel CI workflow that
provisions a real Frappe v16 bench in GitHub Actions and runs an
integration suite against it. Two pilot tests prove the pattern; the
five-seven follow-up scenarios identified by the architecture review
each become a small follow-up PR using this harness.

### Added

- **NEW `.github/workflows/integration.yml`**: provisions a Frappe v16
  bench against MariaDB 10.6 + two Redis service containers; runs the
  integration suite via `bench run-tests --app optimus --module …`.
  Triggers on PRs to `main`, push to `main`, scheduled daily at 04:00
  UTC and manual dispatch. Job timeout 25 minutes (expected wall-clock
  ~10-15 minutes cold, ~6-8 minutes with pip + yarn caches warm). Logs
  for both the test runs + the bench's own logs are uploaded as the
  `integration-logs` artifact on failure (14-day retention). No secrets
  required a fork's CI runs identically.
- **NEW `.github/helper/install.sh`**: ~50-line bash script following
  the established Frappe / ERPNext community pattern. Runs `bench init
  --frappe-branch version-16`, points it at the runner's service
  containers, symlinks the optimus checkout as `apps/optimus`, creates
  a `test_site`, installs optimus, runs `bench migrate`. Idempotent +
  reusable locally for spinning up a clean test bench.
- **NEW `optimus/tests_integration/`**: sibling directory to
  `optimus/tests/`. Tests subclass `frappe.tests.utils.FrappeTestCase`
  and use real `frappe.db` / `frappe.cache` / `frappe.get_doc` calls.
  The pure-pytest workflow never traverses this directory; the Frappe
  test runner never traverses `optimus/tests/`. Clean separation.
- **NEW `tests_integration/conftest.py`**: bench-aware fixtures:
  `test_site` (current site name), `cleanup_session` (autouse
  hard-deletes leftover Optimus Session rows + clears the per-user
  Redis active-session pointer; defence-in-depth on top of the per-test
  transaction rollback), `seeded_session` (start → yield uuid → stop +
  wait for terminal status).
- **NEW `test_install_smoke.py`**: 4 tests: `Optimus User` role
  exists, all 8 Optimus DocTypes registered, Optimus Settings Single
  doc readable, `bench migrate` idempotent (re-runs without raising +
  no schema drift).
- **NEW `test_recording_lifecycle_e2e.py`**: 4 tests covering the
  canonical capture → analyze → render pipeline: `api.start` creates
  the DocType row + Redis pointer; `api.stop` clears the pointer +
  marks the session for analyze; the full lifecycle reaches a terminal
  state within 60 s + the report file is attached; session totals are
  populated post-analyze. This is the canonical regression canary for
  the integration layer.
- **NEW `tests_integration/README.md`**: harness documentation, the
  "no flakiness" rule (quarantine in 24 h, never retry-on-failure) and
  the seven-row extraction roadmap for follow-up PRs.

### Modified

- **`CONTRIBUTING.md`**: added an "Integration tests (real bench)"
  section with the local + CI commands and a pointer at the
  tests_integration README.

### Untouched (the point of the two-track design)

- `.github/workflows/tests.yml`: the pure-pytest workflow stays the
  fast-feedback loop. Both workflows run in parallel on PRs; branch
  protection gates merge on both.
- `optimus/tests/`: the 1810-test pure-pytest suite continues
  unchanged. The Frappe stub in its `conftest.py` doesn't apply to
  `tests_integration/` (sibling directory, never imported under
  `pytest optimus/tests/`).
- `pyproject.toml`: no new pip dependencies. `frappe-bench` is
  installed inside the bench helper script, not declared as a
  project dep.
- The renderer package, the telemetry module, the AI fix path every
  v0.7.x → v0.10.0 piece stays exactly as-is. Integration tests
  exercise them via the live bench, but the code under test doesn't
  change.

### Engineering

- 8 new integration tests (4 in `test_install_smoke.py`, 4 in
  `test_recording_lifecycle_e2e.py`). Unit suite stays at 1810
  passing.

### Deferred (each is a follow-up PR using this harness)

- `test_atomic_lua_merge_concurrent.py`: un-skip the v0.7.x trilogy's
  concurrent Redis test.
- `test_telemetry_flush_doctype_sink.py`: emit → flush → assert
  DocType row.
- `test_ai_privacy_exclusion_on_api.py`: live `api.suggest_fix` with
  an excluded type.
- `test_regenerate_reports_idempotent.py`: render → regenerate → diff.
- `test_phase2_tool_orphan_recovery.py`: leak `sys.monitoring` tool 2
  + verify the startup probe reclaims.
- `test_safe_report_self_contained_on_real_bench.py`: the canary on a
  real bench's File-served HTML.
- `test_janitor_sweeps_actually_delete.py`: janitor cron + retention.
- Cross-version matrix (Frappe v15 + v16), coverage reporting from the
  integration suite, parallel test sharding all out of scope for the
  foundation.

---

## [0.10.0] - 2026-05-24

**Renderer refactor foundation PR splitting the 4,958-line monolith
into a package, with a structural-snapshot canary.**

`optimus/renderer.py` (4,958 lines, 86 top-level defs, one 812-line
`render()` orchestrator) was the app's single biggest maintainability
hazard. Touching one helper rippled through 15+ callers spread over
3,000+ lines of context; code review became "find the section" before
"review the change"; new contributors faced a steep on-ramp.

This release converts the file into a package and extracts the four
lowest-coupling clusters as a proof-of-concept of the extraction
recipe. The remaining five clusters stay in `_internal.py` and are
staged for follow-up PRs see `optimus/renderer/README.md` for the
roadmap.

### Architecture

`optimus/renderer.py` → `optimus/renderer/` (package). A backward-compat
shim in `__init__.py` walks `dir(_internal)` and re-exports every
non-dunder name (including underscore-prefixed internals), so every
existing `from optimus.renderer import X` and `optimus.renderer.X` call
site continues to work unchanged `analyze.py`, `api.py`, the test
suite and any third-party fork stay on the contract.

### Extracted modules (~538 LOC moved)

- `optimus/renderer/syntax.py`: Pygments highlighting + diff-block
  wrapper. `_ensure_pygments`, `_highlight_python_block_cached`,
  `_highlight_python_snippet`, `_highlight_all_snippets`,
  `_highlight_diff_html`, plus the `_PRE_BLOCK_RE` / `_diff_line_class`
  / `_looks_like_diff` internals.
- `optimus/renderer/source.py`: source-file I/O + bounded LRU cache.
  `_BoundedFileCache`, `_path_within_bench`, `_resolve_source_path`,
  `_read_source_snippet`, `_read_source_window`,
  `_SNIPPET_TRUNCATE_CHARS`, `_FILE_CACHE_MAX_ENTRIES`.
- `optimus/renderer/visualization.py`: donut chart + hot-frames table +
  frame-name redaction. `build_donut_data`, `build_donut_svg`,
  `build_hot_frames_table`, `redact_frame_name`, plus the
  `_DONUT_COLORS` palette.
- `optimus/renderer/time_format.py`: duration + datetime formatting.
  `_format_duration_ms`, `_format_datetime_display`,
  `_get_server_timezone`.

### Added

- **NEW `test_renderer_structure_snapshot.py`**: the structural canary.
  Pre-v0.10.0 tests asserted *content* ("the string '50× hits' appears
  in the HTML") but never *structure*. A refactor that renamed
  `<div class="finding-card">` to `<section class="finding">` would
  have passed every existing test and quietly broken the (frozen)
  template's CSS. The new test renders a synthetic fixture through
  `render_raw()`, computes a structural fingerprint (section IDs + CSS
  class multiset + per-tag count) and compares against
  `optimus/tests/fixtures/renderer_structure.json`. Regenerate via
  `REGENERATE_RENDERER_SNAPSHOT=1 pytest`. 14 tests total, including
  enumerated public-API resolution checks for the 10 named symbols that
  matter to external callers.
- **NEW `optimus/renderer/README.md`**: the future-author roadmap: why
  the package exists, the 5-step extraction recipe, the structural
  snapshot's role, the public-API stability promise and the 5-cluster
  follow-up table with coupling estimates.

### Code

- `git mv optimus/renderer.py → optimus/renderer/_internal.py` to
  preserve blame; the four extractions are smaller moves that follow
  function-level via `git log --follow -L`.
- `_internal.py`: 4,958 → 4,420 lines after the extractions. Each
  submodule is imported back at the top of `_internal.py` so the bulk
  of the file resolves all four clusters' names unchanged.
- Updated tests that referenced `optimus/renderer.py` as a known file
  path (5 test files, ~14 sites) to point at the new
  `optimus/renderer/_internal.py`.
- `test_app_priority_split.py`: one `patch.object(renderer, X)` call
  rewritten to `patch.object(_renderer_internal, X)` because the
  package re-export trick doesn't apply when `_internal.py`'s own call
  sites resolve names through its own globals.

### Deferred (follow-up PRs)

- `call_tree_renderer` (~240 LOC, weak coupling).
- `line_drilldown` (~840 LOC, internal coupling) single biggest
  remaining chunk.
- `doc_event_renderer` (~300 LOC, moderate coupling).
- `finding_enrichment` (~380 LOC, HIGH coupling) tightly coupled to
  `analyze.py`; defer until the surrounding modules are extracted.
- `render()` orchestrator (~812 LOC, core) keep integrated; an
  orchestrator isn't a section.

### Engineering

- 14 new pure-pytest tests in `test_renderer_structure_snapshot.py`:
  fingerprint match, self-containment invariant, section minimum,
  public-API resolution (10 named symbols) and a circular-import
  defense. Full suite **1810 passing + 1 skipped** (1796 → 1810).

---

## [0.9.0] - 2026-05-24

**AI privacy hardening Critical Risk #2 of the architecture review.**

When AI fix suggestions are enabled, Optimus sends source code, normalized
and raw SQL (including table/column names and EXPLAIN output) and action
labels to the configured LLM provider. The pre-v0.9.0 controls were the
master switch (`ai_enabled`), the batch toggle (`ai_auto_suggest`) and the
per-pathway hard-off toggles fine-grained enough to disable AI entirely
but with no opt-out short of that for an operator who wanted to keep
specific *categories* of finding off the wire.

This release adds three pieces, all additive:

### Added

- **NEW `docs/AI-FIXING.md`**: definitive data-flow documentation. Per-
  pathway inventory tables (finding-fix, humanize-steps, index-suggestion,
  connectivity probe) listing every field that crosses the wire with
  typical and maximum sizes. What does *not* leave the host. Provider
  matrix. Three local-LLM recipes (ollama, LM Studio, vLLM) with starting
  timeout recommendations and first-token latency expectations. Threat
  model + note for dev shops receiving a profile.
- **`ai_excluded_finding_types`**: new field in `Optimus Settings → AI →
  Privacy & Operations`. Multi-line, `#` comments, exact-match
  case-sensitive. Listed types are skipped in both auto-suggest and
  on-demand calls the payload is never built and no request leaves the
  host. Mirrors the parsing pattern of the existing `skip_request_paths` /
  `sensitive_sql_columns` skip-lists.
- **`ai_request_timeout_seconds`**: new field with default 60, clamped
  10–600. Replaces the hardcoded 60-second `_HTTP_TIMEOUT` (which was
  fatal for local-LLM cold starts: ollama / vLLM first-token latency on a
  CPU-only host or first model load routinely exceeds 60s). Hosted
  providers still answer in seconds; the default is behavior-preserving.

### Code

- `optimus/ai_fix.py`: new pure helper `is_finding_type_excluded(type)`;
  `_http_post` now reads the configured timeout via `_resolve_timeout_seconds`;
  `suggest_fix` short-circuits with `AiFixError("excluded by
  ai_excluded_finding_types")` before any payload is built.
- `optimus/analyze.py:_enrich_findings_with_ai_suggestions` filters
  excluded types out of the eligible list before the budget loop. Emits a
  single `ai.auto_suggest_skipped_by_exclusion` telemetry event per run
  when the filter actually drops findings, so the operator sees the
  exclusion taking effect in `Optimus Telemetry Event` (when v0.8.0
  telemetry is enabled).
- `optimus/api.py:suggest_fix` throws a clear "this type is on the
  exclusion list" message pointing at the setting; emits
  `ai.fix_call_refused_by_exclusion` telemetry per refusal.

### Operator notes

- Defaults preserve existing behavior every operator who isn't on the
  exclusion list path or doesn't need a longer timeout gets the same
  outcome as v0.8.0.
- `bench migrate` applies the v0_9_0 patch automatically.
- Read `docs/AI-FIXING.md` before deciding what to add to the exclusion
  list. The doc enumerates exactly what each finding type's payload
  contains.
- For data residency, the `OpenAI-compatible` provider already supported
  local LLMs but the 60s timeout made it impractical; raise
  `ai_request_timeout_seconds` to 180 for cold-start tolerance.

### Engineering

- 12 new pure-pytest tests in `test_ai_privacy.py`: exclusion parsing,
  exclusion application, on-demand refusal, timeout resolution + clamp,
  settings floor and a doc-staleness check that compares the doc's
  eligible-types list against `AI_ELIGIBLE_FINDING_TYPES` byte-for-line.

### Deferred

- Per-finding consent dialog (JS modal). The on-demand button click is
  already explicit consent; a modal layer adds UX surface without
  changing data flow. Worth revisiting only on customer feedback.
- Per-row `excluded_from_ai` Check on `Optimus Finding`. Type-level
  exclusion covers most needs; child-table-grid UI for one checkbox is
  not a great trade.
- Per-severity exclusion / per-app exclusion. The existing `ignored_apps`
  already drops findings entirely before AI sees them.

---

## [0.8.0] - 2026-05-24

**Opt-in failure telemetry Critical Risk #4 of the architecture review.**

The app previously had ~79 `frappe.log_error` call sites and ~200+ silent
`try/except` blocks but no aggregation: every failure landed in Frappe's
global `Error Log` as a one-off row, so an operator couldn't tell
*"fails 4000×/day from THIS code path"* from *"happened once and never
again"*.

This release adds an opt-in counter that aggregates failures by signature
(event name + last 5 traceback frames). Default **OFF**: per the
self-hosted product thesis, telemetry never phones home. When enabled the
default sink is a local `Optimus Telemetry Event` DocType the operator
inspects in their own Desk; a JSONL file sink (`<bench>/logs/optimus_telemetry.jsonl`)
is opt-in for log aggregators. An HTTPS endpoint field exists in Settings
for forward compatibility but its transport implementation is deferred to
a follow-up release.

### Added

- `optimus/telemetry.py`: bounded in-process buffer (`maxlen=500`) +
  lock-free `emit_failure()` hot path + scheduled `flush()` every 10 minutes.
  PII scrub: file paths under bench rewrite to `<bench>/apps/<app>/file.py:LINE`,
  frames outside `optimus/` collapse to `<user_code>:LINE`, context dicts
  cap at 8 keys × 200 chars/value.
- New DocType `Optimus Telemetry Event` (event_name, signature, count,
  first_seen, last_seen, scrubbed traceback, version metadata). Unique key
  via deterministic row name from `(event_name, signature)` enables atomic
  `INSERT … ON DUPLICATE KEY UPDATE` so multi-worker flushes converge.
- 15 high-leverage migration sites in `__init__.py`, `hooks_callbacks.py`,
  `line_profile/hooks.py`, `analyze.py` and `ai_fix.py`. Telemetry is
  **additive** to the existing `frappe.log_error` calls Error Log
  visibility is unchanged; misconfigured telemetry cannot regress it.
- Optimus Settings: new Telemetry tab with five additive fields
  (master toggle, DocType sink, JSONL sink, endpoint URL, retention days).
  All depend_on the master toggle so the form stays clean when OFF.
- Janitor: `_sweep_old_telemetry()` runs in the existing daily cron,
  deletes rows older than the configured retention (default 30 days),
  capped at 100 deletions per run.
- Patch `v0_8_0.add_telemetry_fields` reloads the new DocType + the
  modified Settings deterministically during `bench migrate`.

### Operator notes

- Master toggle defaults OFF; the feature is invisible until enabled.
- When enabled, the first rows appear within one 10-minute flush window.
- Inspect via `Desk → Optimus Telemetry Event` (System Manager only;
  read+delete permissions, no create/write writes happen exclusively
  via the flush worker).
- The HTTPS endpoint field accepts a URL today but does nothing the
  transport will ship in a follow-up release without requiring a schema
  change.

### Engineering

- 33 new pure-pytest tests covering emit hot path, signature dedup, path
  scrub, context cap, flush sink wiring, settings clamp and janitor
  retention. Suite total now 1777 passing + 1 skipped.

---

## [0.7.0] - 2026-05-13

**The rename release.** The app rebrands from `frappe_profiler` →
`optimus`, end-to-end: the Python package, the GitHub repo, every
DocType, the auto-installed Role, the realtime channels, the
`X-Profiler-Recording-Id` HTTP correlation header and every
user-facing string in the report HTML and floating widget.

Also bundles the v0.6.x development cycle that shipped to the main
branch since v0.5.2: line-profile Phase 2 drilldown, the audit-response
patches (DocType title-case, redundant-cache threshold bump, hidden
framework-tables default, safe-mode field deletions, AI fix fields
revamp) and the per-finding drill-down chain that walks pyinstrument
trees down to the first signal-floor leaf.

### Install

**Fresh deploy only**: no upgrade path from a pre-v0.7.0
`frappe_profiler` install is supported. The 0.7.0 rename moves the
package directory, renames every DocType / Role / realtime channel /
HTTP header / `frappe.local.profiler_*` attribute / `frappe.conf
.get("profiler_*")` key and changes the `tabModule Def` row name
an in-place upgrade would need a substantial migration patch set,
which is intentionally out of scope for the 0.7.0 release.

Install fresh:

```bash
bench get-app https://github.com/Aerele-RnD/optimus.git
bench --site <yoursite> install-app optimus
```

### Renamed in 0.7.0

  - **DocTypes** (6): `Profiler Action / Finding / Phase Two Run /
    Session / Settings / Tracked App` → `Optimus X`.
  - **Role**: `Profiler User` → `Optimus User`.
  - **Realtime channels**: `profiler_session_*` → `optimus_session_*`,
    `profiler_progress` → `optimus_progress`.
  - **HTTP correlation header**: `X-Profiler-Recording-Id` →
    `X-Optimus-Recording-Id`.
  - **`frappe.local.profiler_*` attributes** + **`frappe.conf.get
    ("profiler_*")` keys** → `optimus_*`.
  - **GitHub repo**: `Aerele-RnD/frappe_profiler` →
    `Aerele-RnD/optimus`. GitHub auto-redirects the old git URL.

### Added (rolled in from v0.6.x development)

  - Line-profile Phase 2 drilldown pick a hot function, profile it
    line-by-line on a second recording, render hit/per-hit timing
    next to the source.
  - Per-finding drill-down chain walks the pyinstrument tree from
    a finding's origin frame down to the first leaf below the
    signal floor (10% of origin cumulative_ms), rendered as a chain
    of indented call-site links.
  - AI fix suggestions `Suggest a fix (AI)` action on every finding
    sends the smoking-gun source window + recorded SQL evidence to
    the configured LLM endpoint and renders the response inline.

### Changed

  - DocType name `Profiler Phase 2 Run` → `Profiler Phase Two Run`
    (intermediate v0.6.0 rename) → `Optimus Phase Two Run` (v0.7.0).
  - `redundant_cache_threshold` default bumped 10 → 50 (lab data
    showed the lower default fired on benign hooks).

### Fixed

  - Suite isolation: per-test `sys.modules` fence in `conftest.py`
    snapshots and restores per test, so stub-installer tests don't
    pollute downstream tests in the same pytest session.
  - `frappe.db` is a Werkzeug Local proxy tests now replace it
    wholesale via `monkeypatch.setattr` instead of patching its
    attributes (which the proxy intercepts inconsistently).

### CI

  - GitHub Actions workflow runs ruff + pytest matrix (Python 3.12 +
    3.14) on every push. The baseline frappe stub in conftest.py
    lets the suite collect on a non-bench Python without installing
    frappe.

---

## [0.5.1] - 2026-04-15

The "architect review" release. After v0.5.0 landed on the branch, we
did seven back-to-back architect-review passes over the entire diff
looking for production bugs, false positives and bad UX. Each pass
found 2–3 real issues of a different class surface bugs, tests
mirroring broken production code, end-to-end error path regressions,
HTTP-layer integration gaps, inconsistent helper adoption and
schema-field typos. This release bundles all of those fixes plus the
user-reported widget bugs that surfaced during manual smoke testing
against a real site. Zero new features entirely product quality
and correctness work.

**No DocType schema changes.** No migration needed beyond
`bench restart` + hard browser refresh.

### Fixed: security

- **Stored XSS bypass via `sanitize_html` JSON fast-path.** The
  v0.5.0 renderer called Frappe's `sanitize_html` on the `notes`
  field before passing to the template's `|safe` filter but
  without `always_sanitize=True`, sanitize_html has a JSON fast-path
  that returns the input unchanged when it parses as valid JSON.
  An attacker could set `notes` to `'{"x":"<script>alert(1)</script>"}'`
  (a valid JSON string literal containing a script tag) and the
  fast-path would pass it through, letting the template render a
  live `<script>` tag to anyone viewing the session. Fixed by
  passing `always_sanitize=True` so nh3/bleach runs on every input
  regardless of format detection, with an `html.escape` fallback
  if sanitize_html itself fails.

- **Safe Report URL redaction switched from allowlist to denylist.**
  `_safe_url`'s query-string redactor previously used an allowlist
  of known-PII keys (`source_name`, `filters`, etc.) and passed
  through everything else. A custom filter key added by a third-party
  app would silently leak PII in Safe mode. v0.5.1 redacts every
  query-string value by default and whitelists only schema refs,
  pagination, sort flags and format hints (`doctype`, `limit`,
  `order_by`, `as_dict`, etc.). Unknown keys now redact, which is
  the safe direction.

- **`_DOCNAME_PATH_RE` now skips Frappe reserved second-segments.**
  `/app/<doctype>/view/list` used to redact `view` as if it were a
  docname, producing `/app/sales-invoice/<name>/list`. Cosmetic
  but semantically wrong. v0.5.1 guards against 13 reserved
  keywords (`view`, `list`, `new`, `edit`, `report`, `tree`,
  `dashboard`, `calendar`, `kanban`, `gantt`, `image`, `inbox`,
  `print`) so only actual docnames get stripped.

- **`_inject_correlation_header` uses tokenwise idempotency check,
  not substring match.** Previously the `X-Optimus-Recording-Id not
  in existing` check was a substring compare. If another app had
  already set `Access-Control-Expose-Headers: X-Optimus-Recording-Id-Legacy`
  (or similar), the substring match would falsely think our header
  was already present and skip appending it silently breaking
  the entire frontend correlation feature because the browser would
  refuse to surface the real header to JavaScript. Fixed with a
  proper comma-split case-insensitive token comparison.

- **Correlation header gated on active profiler session, not just
  recorder presence.** The `after_request` hook previously injected
  `X-Optimus-Recording-Id` whenever `frappe.local._recorder` had a
  `.uuid`: which is true any time the standalone Frappe Recorder UI
  is running, even for users who have no profiler session. The header
  was leaking onto every recorded response site-wide and
  `optimus_frontend.js` was buffering XHRs tagged to a recording
  that no session could claim. Now gated on
  `frappe.local.optimus_session_id` which is only set by our own
  `before_request` hook.

### Fixed: production bugs that tests were covering for

These bugs shipped with v0.5.0 because my tests mocked the same
broken pattern the production code used, so the test suite rubber-
stamped the bugs. v0.5.1 includes new regression guards that would
have caught each one via behavioral tests instead of source-string
matching.

- **`infra_capture` tried to access `frappe.cache.redis` as a child
  attribute.** But `frappe.cache` IS a `redis.Redis` subclass
  (`RedisWrapper` at `frappe/utils/redis_wrapper.py`), not a wrapper
  with a `.redis` child. `getattr(frappe.cache, "redis", None)`
  returned `None` in production, silently disabling Redis ops/sec
  and all RQ queue depth metrics. Every production snapshot since
  v0.5.0 landed would have had those keys as None. The `FakeCache`
  mock mirrored the broken code exactly (`FakeCache.redis = ...`)
  so the tests passed without exercising the real access pattern.
  Fixed by calling `frappe.cache.info("stats")` directly and
  passing `frappe.cache` as the RQ connection. New `Tripwire` test
  stub raises on `.redis` access and asserts `info()` is called on
  the root object behavioral catch instead of string matching.

- **Cap-exceeded failure path wrote to phantom `analyze_error`
  field.** v0.5.0's inline-analyze safety cap (default 50 recordings)
  called `frappe.db.set_value("Optimus Session", docname,
  {"analyze_error": "..."})`: but that field does NOT exist on the
  doctype. The real field is `analyzer_warnings` (plural). On
  scheduler-disabled sites with ≥51 recordings, clicking Stop
  crashed with MariaDB `Unknown column 'analyze_error' in 'field
  list'`, the stop API returned 500 and the widget stranded the
  user on Stopping→Analyzing→hang-forever. Fixed by writing to the
  real field, with a test that explicitly asserts the payload dict
  contains `analyzer_warnings` AND does NOT contain `analyze_error`.

- **Inline analyze failure path stranded the widget.** `analyze.run`
  catches its own exceptions, marks the session Failed and
  re-raises. When analyze ran inline via `frappe.enqueue(now=True)`,
  the re-raise propagated all the way up through `_enqueue_analyze`
  → `_stop_session` → `stop()` → the client. The widget's error
  callback fired, showed "Failed to stop profiler try again,"
  and reset the widget to Recording but the session was actually
  Failed server-side. User clicks again, `status()` says no active
  session, widget falls into "Analyzing…" and hangs forever. Fixed
  by catching the inline-analyze re-raise in `_enqueue_analyze` and
  having `stop()` read the final session status from the DocType
  before returning. The widget now branches on `data.status` when
  `ran_inline` is true to show "Report ready" or "Analyze failed"
  correctly.

- **`submit_frontend_metrics` had a GET-merge-SET race.** Two
  concurrent submits (stop-time `frappe.call` racing a `beforeunload`
  sendBeacon) could both read the same existing blob, both compute
  a merged result and both write losing one submission's data.
  v0.5.1 switched to two atomic Redis lists per session
  (`profiler:frontend:<uuid>:xhr` and `:vitals`) written via RPUSH +
  LTRIM. Each submit appends its entries atomically; LTRIM enforces
  the soft cap tail-preferring so the newest entries survive on
  overflow. A new `_read_frontend_data` helper decodes the lists
  back into the dict shape `frontend_timings.analyze` expects.
  Legacy single-blob fallback kept for upgrade safety on sessions
  captured just before the v0.5.1 upgrade.

- **sendBeacon silently dropped every payload.** The endpoint
  signature is `submit_frontend_metrics(payload: str)`, which works
  fine for the stop-time `frappe.call` path (sends `args:{payload: body}`
  via form encoding). But sendBeacon sends the raw JSON body as
  `application/json` and Frappe's request handler parses JSON
  bodies and flattens their top-level keys into `form_dict` as
  kwargs. So the server was being called with
  `submit_frontend_metrics(session_uuid=..., xhr=..., vitals=...)`:
  mismatching the `payload` signature and failing with `TypeError`
  deep in the request router, logged into Frappe's internal error
  log and never reaching our own. Every `beforeunload` beacon was
  silently failing. Fixed client-side: `optimus_frontend.js` now
  wraps the beacon body as `JSON.stringify({payload: body})` so
  Frappe's flattening produces `{"payload": "..."}` which matches
  the endpoint signature.

### Fixed: false positives in findings

- **Missing Index now verifies the column is actually not indexed.**
  v0.5.0 trusted `frappe.core.doctype.recorder.recorder._optimize_query`
  and emitted a finding for whatever column it suggested. But
  `DBOptimizer` is a heuristic that analyzes WHERE clauses it
  does NOT check whether an index already exists. Every Frappe
  session would likely produce false positives for pre-indexed
  columns: primary keys (`name`), framework columns (`parent`,
  `owner`, `modified`, `creation`) and any Link/Data field with
  `search_index: 1`. v0.5.1 verifies each suggestion against
  `information_schema` before emitting:

    - `SHOW INDEX FROM <table>` → set of columns that are leftmost
      of at least one index (composite non-leftmost doesn't count,
      because btree can't serve queries filtering on just that col)
    - `information_schema.columns` → per-column data type

  Outcomes:
    - Column already indexed → suppressed, warning added to report
    - Column type is JSON / geometry → suppressed (not btree-indexable)
    - Column type is TEXT / BLOB → kept, but DDL rewritten to include
      a prefix length: `ADD INDEX \`idx_col\` (\`col\`(255))`: the
      plain DDL fails on TEXT with "BLOB/TEXT column used in key
      specification without a key length"
    - Column doesn't exist on table → suppressed (sql_metadata parse
      error hallucination guard)
    - Regular indexable column → kept with the plain DDL, finding
      now carries `verified_not_indexed: true` in technical_detail

  Per-table caching: one `SHOW INDEX` + one `information_schema`
  query per distinct table in the suggestions, not one per column.

- **Repeated Hot Frame used bare function name as the dedup key.**
  User ran v0.5.0 against a real session and reported two findings:
  `wrapper appeared in 11 actions and consumed 3534ms total` and
  `handle appeared in 10 actions and consumed 2984ms total`. Both
  were false positives. The aggregator used `function` alone as the
  cross-action dedup key, so 35 different functions called `wrapper`
  (functools decorator, werkzeug wrapper, `frappe.whitelist` wrapper,
  `RedisWrapper` methods, gunicorn worker wrappers, `cached_property`,
  etc.) all collapsed into a single `wrapper` bucket. The finding's
  customer description read *"optimizing it would help every flow
  that touches it"* which is useless because there is no single
  function called `wrapper` the user can optimize; it's a name
  shared across dozens of unrelated implementations. v0.5.1 fixes
  by including the filename in the dedup key. Key format is
  `"short/path.py::function"` where `short` is the last two path
  segments readable without leaking absolute paths.

- **Repeated Hot Frame was also suppressing legitimate Frappe
  application-layer targets.** The first fix of the above used the
  broad `_is_framework_frame` filter, which skipped ALL of `frappe/*`
  to remove the framework wrappers. But that's too aggressive:
  `Document.run_method` runs the user's own doc-event hooks,
  `has_permission` evaluates user-defined permission rules (including
  custom Permission Query Conditions), `make_autoname` runs the user's
  chosen naming series all legitimate optimization targets inside
  `frappe/*`. v0.5.1 introduces a narrower `_is_pure_helper_frame`
  filter that only skips pure plumbing (`frappe/utils/`, `frappe/handler.py`,
  `frappe/app.py`, werkzeug, gunicorn, rq, pyinstrument itself,
  pytz, dateutil). Most of `frappe/*` is KEPT so findings remain
  useful when application-layer Frappe is the actual bottleneck.
  `_is_framework_frame` is unchanged and still used by SQL-to-Python
  reconciliation and Slow Hot Path findings, where the aggressive
  skip is correct.

- **DB Pool Saturation used the wrong ratio.** v0.5.0 computed
  `threads_running / threads_connected`: which measures *"of the
  currently open connections, what % are executing queries"*
  and fired when that ratio exceeded 0.9. On a dev box with 5
  connections and 5 of them busy, that's 1.0 → fires the finding,
  even though MariaDB has 495 pool slots unused. The correct
  metric is `threads_connected / max_connections`. v0.5.1 reads
  `max_connections` from `SHOW VARIABLES` (cached at module level
  since it's a config value) and uses the correct ratio, with a
  legacy fallback to the old proxy for pre-v0.5.1 infra blobs.

- **`infra_pressure` crashed on non-dict `infra` value.** The
  guard was `infra = rec.get("infra") or {}; if not infra: continue`
  which handles None and empty-dict but not a truthy non-dict
  (list, string) that could come from corrupt Redis data. Any
  such value would pass the falsy check and then crash on
  `infra.get(...)`, killing analyze.run for the entire session.
  Added `isinstance(infra, dict)` guard.

### Fixed: user-reported widget bugs

- **Widget stuck on "Recording" after clicking Stop.** Two
  compounding causes:

  1. **Cache buster inertia.** The `app_include_js` cache-buster
     uses `?v={__version__}` and `__version__` stayed at `0.5.0`
     through a lot of JS edits. Browsers that loaded Desk once
     early in testing served cached JS from that first visit,
     invisible to every subsequent fix. v0.5.1 bumps to `0.5.1`
     and adds a hardcoded `WIDGET_BUILD_ID` constant
     (`2026-04-15-stop-fix-v3`) logged at script load and exposed
     on the widget element's `title` + `data-build-id` attributes
     so users can verify from devtools which JS is actually
     running without guessing. Longer-term, the cache-buster
     should hash file contents instead of relying on manual
     version bumps; flagged as a v0.6 followup.

  2. **Stop callback didn't handle `{stopped: false}` response.**
     When the stop API returns `{stopped: false, reason: "no active
     session"}`: which happens on auto-stop, janitor sweep, or a
     retried click after a network blip on the first stop the
     callback fell into the else branch and transitioned the
     widget to "Analyzing…" despite nothing being analyzed
     server-side. No `optimus_session_ready` realtime event would
     ever fire, so the widget hung on Analyzing forever. v0.5.1
     checks `data.stopped === false` explicitly and resets the
     widget to inactive with a gray toast, clearing
     `currentState.session_uuid` and removing the
     `data-session-uuid` DOM attribute.

- **Stop error callback was too naive.** The previous error handler
  unconditionally reverted the widget to Recording and restarted
  the elapsed timer. But that's wrong when the stop actually
  succeeded server-side and the client only got a network error
  the widget would show Recording despite the session being
  gone. v0.5.1 error handler calls `status()` to ask the server
  what actually happened: if active → revert to Recording, if
  inactive → reset to inactive with a "Session already stopped"
  toast, if status() also errors → true network failure with a
  "Network error" toast.

- **Start dialog silently failed on server error.** The
  `openStartDialog` `frappe.call(api.start)` had no error callback.
  Any server-side failure permission denied, concurrent session
  conflict, server exception made `frappe.call` silently skip
  the success callback and do nothing. Dialog closed, widget
  stayed inactive, no feedback. v0.5.1 adds an error handler that
  surfaces a red toast with actionable text and the success path
  also surfaces an orange toast if the response came back without
  a `session_uuid` (unexpected 200).

- **Diagnostic logging added.** `confirmAndStop` now logs at entry,
  in the success callback (with the full response dict) and in
  the error callback (with the full error object). Log lines use
  the `[optimus]` prefix so they're easy to filter in
  devtools. Makes future "widget doesn't work" reports debuggable
  without adding ad-hoc logging after the fact.

### Fixed: inconsistent helper adoption

- **`retry_analyze` now uses `_enqueue_analyze` for the scheduler-
  aware fallback.** v0.5.0 added the scheduler fallback to
  `stop()` but left `retry_analyze` calling `frappe.enqueue`
  directly. On scheduler-disabled sites, clicking **Retry Analyze**
  on a Failed session would push to a queue no worker consumes,
  re-hitting the original hung-forever bug the v0.5.0 fallback
  was designed to fix. v0.5.1 threads `docname` through
  `_enqueue_analyze` so `retry_analyze` gets the same inline
  fallback and the same recording-count safety cap that `stop()`
  gets. Fixes the class of "I added a helper but didn't migrate
  the siblings" bug.

- **Inline-analyze cap moved from `_stop_session` into
  `_enqueue_analyze`.** Previously the cap was inline in
  `_stop_session`, so `retry_analyze` (and, in theory, the janitor
  auto-stop path) didn't get the protection. v0.5.1 moves the cap
  check inside `_enqueue_analyze` so every caller gets it
  uniformly and consolidates what was a duplicate
  `is_scheduler_disabled()` call in `_stop_session` + `_enqueue_analyze`
  into a single call path.

### Fixed: miscellaneous correctness and polish

- **Widget poll-callback race.** The pass-1 fix added a guard at
  the top of `refreshStatus` to skip polling during `stopping`/
  `analyzing` states, but only prevented NEW polls from firing.
  An in-flight poll whose `frappe.call` was already dispatched
  before the user clicked Stop would have its callback arrive
  late and overwrite the `stopping` display back to `recording`,
  clobbering the transition. v0.5.1 repeats the transient-state
  check INSIDE the status callback: late observations early-
  return without touching state.

- **`v5_aggregate_json` tail-preferring caps.** On a 200-recording
  session with rich frontend data, the v0.5.0 aggregate JSON
  could balloon to 1 MB+, slowing Optimus Session form loads
  for every viewer. v0.5.1 adds tail-preferring caps in
  `_persist`: `infra_timeline` at 200, `frontend_xhr_matched` at
  500, `frontend_orphans` at 100. Truncation surfaces a warning
  via `analyzer_warnings` so operators can see the drop.

- **`optimus_frontend.js` watchdog is a no-op when inactive.**
  Previously the 60-second watchdog interval checked
  `xhrBuffer.length > 200` every tick regardless of session
  state. v0.5.1 adds an early `if (!currentSessionUuid()) return;`
  so the inactive path is a single DOM attribute read (~1 µs)
  per tick. Still O(n) when a session IS active and the buffer
  is over threshold, but that's the correct behavior.

- **`response_size_bytes` uses TextEncoder for accurate byte
  count.** The XHR fallback path was using
  `xhr.responseText.length` which is a UTF-16 code-unit count
  undercounts multi-byte characters (emoji, non-ASCII).
  v0.5.1 uses `new TextEncoder().encode(str).length` with a Blob
  fallback and a char-count fallback for legacy browsers.

- **Missing wiring test for `analyze.run`.** v0.5.0 integration
  lacked a regression guard that someone removing
  `infra_pressure` from `_BUILTIN_ANALYZERS` or dropping the
  `context.frontend_data` load would be caught. Added
  `test_analyze_run_v5_wiring.py` with 5 source-inspection
  guards covering imports, analyzer list membership, context
  loading, per-recording infra attachment and `_persist`
  aggregate serialization.

### Changed

- `__version__` bumped from `0.5.0` to `0.5.1`. Cache-buster
  rotates; browsers re-fetch `floating_widget.js` and
  `optimus_frontend.js` on the next Desk load.
- Widget now exposes a `WIDGET_BUILD_ID` constant, logged to the
  browser console at script load and set as `title` +
  `data-build-id` attributes on the widget element so users can
  confirm which JS is running from devtools.
- README.md rewritten top-to-bottom. Previously stuck at v0.1.0
  status with outdated runtime flag docs (`capture_stack`,
  `explain`: neither exists; real flags are `capture_python_tree`
  and `notes`). The new README covers all 18 finding types, the
  full configuration surface, scheduler-disabled operation, a
  troubleshooting section with every v0.5.1-era failure mode,
  and an honest comparison matrix against frappe.recorder / New
  Relic / Scout / Bullet.
- Custom `_is_pure_helper_frame` helper in `call_tree.py` for
  Repeated Hot Frame aggregation. Narrower than the pre-existing
  `_is_framework_frame`. Both helpers are live the broad
  filter is used for SQL-to-Python reconciliation and Slow Hot
  Path findings (where it's correct), the narrow filter is used
  for hot-frame aggregation (where the broad filter was too
  aggressive).

### Migration notes

No DocType schema changes. No patches. Running
`bench --site <site> migrate` is a no-op for v0.5.1 specifically,
but `bench restart` is REQUIRED so the Python workers reload
`hooks.py` with the new `__version__` cache-buster otherwise
browsers continue serving cached JS and none of the widget /
frontend_frontend fixes take effect.

**Browser-side**: all active Desk users must hard-refresh
(Cmd+Shift+R / Ctrl+Shift+R) after `bench restart` to discard
cached `floating_widget.js` and `optimus_frontend.js`.

**Verification**: after restart + refresh, open devtools →
Console and look for
`[optimus] floating_widget.js LOADED build=2026-04-15-stop-fix-v3`.
If the build ID is different or the log line is missing, the
browser is still serving cached JS and more cache invalidation
is needed.

### Known limitations (unchanged from v0.5.0)

- `navigator.sendBeacon` delivery depends on Frappe v16's CSRF
  middleware accepting cookie-authenticated POSTs without a
  custom `X-Frappe-CSRF-Token` header. The SameSite cookie
  strategy is expected to work, but only the `beforeunload` path
  is affected the stop-time `frappe.call` flush (the primary
  delivery mechanism) is unchanged.
- Inline analyze pollutes `RECORDER_REQUEST_HASH` with an orphan
  recording containing analyze's own query activity. Operational
  noise only; the orphan self-cleans via 10-minute Redis TTL.
  Flagged as a v0.6 cleanup.
- The cache-buster pattern (`?v={__version__}`) requires manual
  version bumps between dev iterations. v0.6 will switch to a
  content-hash or file-mtime scheme so every JS edit
  auto-invalidates the browser cache.

---

## [0.5.0] - 2026-04-14

The "Is it my code or my server?" release. Closes two competitive gaps
with other profilers: there's no way to tell *code-slow* from
*server-slow* and there's no way to tell *backend-slow* from
*network-slow* or *page-paint-slow*. v0.5.0 captures the server-side
resource state at every action boundary and the browser-side transport
timing for every XHR, joins them to the matching recording and
renders them as two new report panels alongside the existing findings.
Also bundles a scheduler-disabled safety fix that affected v0.4.0 and
earlier.

### Added

- **Server infrastructure capture**: new `infra_capture.py` module
  snapshots CPU, worker RSS, system memory, swap, load average, MariaDB
  thread counts and slow-query counter, Redis ops/sec and RQ queue
  depths at the start and end of every recorded action. Balanced tier
  (14 metrics, ~0.8ms per snapshot). Runs in-line on the request path
  no background sampler thread. Every source is wrapped in its own
  try/except so a broken source degrades to `None` rather than
  breaking recording.
- **`infra_pressure` analyzer**: emits four new finding types:
  - **Resource Contention**: sustained system CPU > 85% across ≥2
    actions. Severity escalates to High if any sample hits 95% or if
    >50% of actions are affected. Distinguishes "your own flow is
    CPU-bound" from "something else on the box is hogging CPU."
  - **Memory Pressure**: worker RSS grew by > 200MB during the
    session OR swap > 100MB during any action. High severity if
    delta > 500MB or swap is active.
  - **DB Pool Saturation**: `threads_running / threads_connected`
    > 0.9 across ≥2 actions. Points at gunicorn worker count vs.
    MariaDB `max_connections` mismatch.
  - **Background Queue Backlog**: any RQ queue (`default`, `short`,
    `long`) peaked above 50 during the session. Signals that the
    flow enqueued work that's waiting behind other jobs.
- **Browser-side metrics shim**: new `optimus_frontend.js` wraps
  `window.fetch` and `XMLHttpRequest.prototype.open/send` to capture
  per-XHR timings (URL, method, duration, status, response size)
  whenever the server returns an `X-Optimus-Recording-Id` response
  header. Uses `PerformanceObserver` with `buffered: true` to capture
  Web Vitals (FCP, LCP, CLS, navigation timing). Wraps WHATWG
  primitives instead of application-level APIs so instrumentation
  survives future Frappe upgrades jQuery `$.ajax` is caught via XHR
  automatically. This is the approach every production APM library
  uses (OpenTelemetry JS, Sentry Browser, Datadog RUM).
- **`X-Optimus-Recording-Id` correlation header**: `after_request`
  injects the recording UUID as a custom response header AND appends
  it to `Access-Control-Expose-Headers` so browsers actually surface
  it to JavaScript. The expose header is load-bearing: without it,
  `xhr.getResponseHeader("X-Optimus-Recording-Id")` returns `null`
  even for same-origin requests.
- **`optimus.api.submit_frontend_metrics` endpoint**:
  receives batched XHR + Web Vitals payloads from the browser shim
  at stop time (via `frappe.call`) or at `beforeunload` (via
  `navigator.sendBeacon`). Accepts a JSON string payload because
  sendBeacon sends raw `Blob`, not form-encoded. Validates session
  ownership so a cross-user write is rejected. Soft caps (1000 XHRs,
  200 vitals) with tail-preferring truncation so end-of-flow data
  wins on overflow. Idempotent multiple submits merge into one
  Redis blob.
- **`frontend_timings` analyzer**: joins XHR timings to Profiler
  Actions by recording UUID, dedupes multi-fire LCP per page (last
  value before next navigation, matching the Web Vitals library
  convention) and emits three finding types:
  - **Slow Frontend Render**: LCP > 2500ms → Medium, > 4000ms → High.
  - **Network Overhead**: `xhr_duration - backend_duration > 500ms`
    AND `> backend * 1.5`. The multiplier is the key insight: a 500ms
    delta is disproportionate on a 1ms backend call but proportional
    on a 5s one. Only the disproportionate case flags.
  - **Heavy Response**: single response > 500KB (Low, informational).
- **Server Resource panel in the report template**: renders the
  `infra_timeline` + `infra_summary` aggregates from `infra_pressure`
  as stat cards (CPU avg/peak, RSS delta, load peak, swap peak) and
  a per-action timeline table (CPU, RSS, load, DB pool ratio, RQ
  queue depths).
- **Frontend panel in the report template**: renders the
  `frontend_xhr_matched`, `frontend_vitals_by_page`, `frontend_orphans`,
  and `frontend_summary` aggregates from `frontend_timings`. Per-action
  XHR table with backend/browser/network-delta/status/size columns,
  Web Vitals table by page (FCP, LCP, CLS, TTFB, DCL) and a
  collapsed orphans section for diagnostic use (hidden entirely in
  Safe mode).
- **`_safe_url` helper in `renderer.py`**: strips docname segments
  from `/app/<doctype>/<name>/...` paths and redacts PII query string
  keys (`source_name`, `filters`, `name`, `doctype`, `reference_name`,
  `parent`, `customer`, `supplier`) to `?`. Method URLs
  (`/api/method/frappe.client.save`) pass through method names are
  code identifiers, not PII. Applied to every URL rendered in the
  Frontend panel when `mode == "safe"`. Mirrors SQL normalization:
  full text stored, redacted form emitted.
- **Seven new `Optimus Finding.finding_type` Select options**:
  Resource Contention, Memory Pressure, DB Pool Saturation,
  Background Queue Backlog, Slow Frontend Render, Network Overhead,
  Heavy Response.
- **Upgraded `notes` field on Optimus Session** from plain `Text` to
  `Text Editor` (rich HTML), relabeled as **"Steps to Reproduce /
  Notes"**. Rendered at the top of the report above findings so any
  reviewer reads the reproduction context before the technical
  detail. Also added to the floating widget's Start dialog as an
  optional Text Editor field so users can document "what I'm about
  to do" at the moment they start. The existing `notes` field already
  covered this use case (its description literally said "reproduction
  steps"); v0.5.0 upgrades it in place rather than adding a duplicate
  `steps_to_reproduce` field, avoiding DB schema bloat and data
  migration.
- **`v5_aggregate_json` field on Optimus Session**: hidden Long
  Text field that serializes the v0.5.0 `infra_pressure` and
  `frontend_timings` aggregates as a single JSON dict. Persisted by
  `_persist` alongside the existing `top_queries_json` and
  `table_breakdown_json`, read by `renderer.render()`.
- **`data-session-uuid` attribute on the floating widget DOM element**
  set when a session is active, cleared when it ends. Read by
  `optimus_frontend.js` to tag its flush payloads, keeping the two
  modules loosely coupled without a shared global.
- **Test coverage:** 65+ new tests across:
  - `test_scheduler_inline_fallback.py`: 5 tests
  - `test_infra_capture.py`: 6 tests (snapshot, diff, force_stop,
    psutil defensive behavior, getloadavg fallback, idempotency)
  - `test_correlation_header.py`: 7 tests
  - `test_submit_frontend_metrics.py`: 7 tests
  - `test_infra_pressure_analyzer.py`: 10 tests
  - `test_frontend_timings_analyzer.py`: 11 tests
  - `test_safe_url.py`: 9 tests
  - `test_steps_to_reproduce.py`: 5 tests
  - `test_v5_panels_render.py`: 5 end-to-end panel render tests
  - `test_end_to_end_metrics.py`: 2 full-chain integration tests
  - Two new fixture files (`infra_pressure_session.json`,
    `frontend_metrics_session.json`)
  - Full suite: **277 tests passing**, zero regressions against v0.4.0.

### Changed

- **Scheduler-aware `_enqueue_analyze` fallback (also fixes a latent
  v0.4.x bug).** When `bench disable-scheduler` is in effect
  common on dev, demo and Frappe Cloud trial instances no
  `bench worker` process consumes the RQ queue on many deployments,
  so an enqueued analyze job would sit forever and the session would
  hang in the **"Stopping"** state. v0.5.0 detects
  `is_scheduler_disabled()` and passes `now=True` to `frappe.enqueue`
  so analyze runs synchronously inside the stop request. A new
  `optimus_inline_analyze_limit` site config (default 50) hard-caps
  the recording count for inline analyze sessions above the cap
  are marked Failed with an actionable error directing the user to
  `bench enable-scheduler` and the **Retry Analyze** button. Prevents
  gunicorn's 120s worker timeout from killing a 200-recording inline
  analyze mid-flight.
- **`api.stop()` response now includes `ran_inline: bool`**: the
  floating widget reads this to decide whether to transition through
  the "Analyzing…" state or jump straight to "Ready" (when analyze
  already completed inline, the report is attached by the time stop
  returns).
- **`api.start()` accepts an optional `notes` kwarg** (default `""`)
  and persists it into the new Optimus Session row. Backward
  compatible with callers that don't pass notes.
- **`floating_widget.js:confirmAndStop`** now calls
  `window.optimus_frontend.flush()` before firing the stop
  API so buffered browser metrics land in Redis before analyze runs.
  Best-effort a failed flush never blocks stop.
- **`_stop_session` signature changed** from `(user, session_uuid) -> str | None`
  to `(user, session_uuid) -> tuple[str | None, bool]`. Callers
  that discarded the return value still work; the only other
  internal caller (`start()`'s idempotent restart path) also
  discards it.
- **`before_request` / `before_job` / `after_request` / `after_job`
  hooks** now take an infra snapshot into
  `frappe.local.optimus_infra_start` at the start of the action and
  diff it against an end snapshot in the `finally` block, writing
  the result under `profiler:infra:<recording_uuid>` with the same
  TTL as other session keys. All work happens inside the existing
  try/except blocks a broken snapshot logs and falls through but
  never breaks the customer's request.
- **`capture._force_stop_inflight_capture`** is now accompanied by
  `infra_capture._force_stop_inflight` in both `api.start()` and
  `api._stop_session()` so leaked state from a previous session on
  the same worker can't poison the next one.
- **`session.delete_session_state`** now also removes
  `profiler:frontend:<session_uuid>`. Per-recording
  `profiler:infra:<recording_uuid>` keys are cleaned up alongside
  `RECORDER_REQUEST_HASH` entries when analyze walks the recording
  list.
- **`hooks.py:app_include_js`** converted from a string to a list
  and now includes `optimus_frontend.js` alongside `floating_widget.js`.
  Both entries carry the version cache-buster.
- **`analyze.run`** now loads `profiler:frontend:<session_uuid>`
  into `context.frontend_data` and attaches per-recording infra
  dicts as `rec["infra"]` before the analyzer loop runs, so
  `infra_pressure` and `frontend_timings` can read them inline
  without a Redis hop inside each analyzer. Also appends the two
  new analyzers to `_BUILTIN_ANALYZERS`. Order is irrelevant both
  are independent of every existing analyzer.

### Fixed

- **Widget stop-button race condition** (backported to v0.4.0
  `handoff-ux` branch as `e620a57`). `confirmAndStop()` set the DOM
  display to "Stopping…" but left `currentState.display` as
  `"recording"`, so the 5-second polling guard in `refreshStatus()`
  which checks `currentState.display`: never tripped. If polling
  raced the stop API and the status call returned `active=true`
  (because the server hadn't processed stop yet), the widget would
  flip back to "Recording" mid-stop. Also added an `error` callback
  on the stop `frappe.call` so a failed stop reverts to "Recording"
  with a red toast instead of stranding the user on "Stopping…"
  forever.

### Migration notes

Running `bench --site <site> migrate` will:

1. Apply `optimus.patches.v0_5_0.add_metrics_finding_types`
   which reloads the Optimus Finding DocType so the seven new
   `finding_type` Select options become available. Idempotent.
2. Apply `optimus.patches.v0_5_0.upgrade_notes_to_text_editor`
   which reloads the Optimus Session DocType to pick up the
   upgraded `notes` field (now Text Editor) and the new
   `v5_aggregate_json` Long Text field. Existing `notes` values
   carry over unchanged because plain-text content is valid Text
   Editor input no data migration needed, only the metadata
   changes.

No breaking API changes:

- `api.start` accepts a new optional `notes` kwarg with a
  backward-compatible default (`""`).
- `api.stop` adds a new `ran_inline` key to its return dict;
  existing consumers that ignore unknown keys work unchanged.
- `_stop_session` signature changed internally but is not part of
  the public API surface.

Existing v0.4.0 sessions render unchanged in v0.5.0 because
`v5_aggregate_json` is NULL for pre-v0.5.0 rows and the renderer
skips the Server Resource and Frontend panels when the aggregates
are empty.

**Known v0.5.0 operational notes:**

- On sites where the scheduler is disabled, the stop API will block
  for the full analyze duration (typically 2–20s). Widget transitions
  through "Stopping…" → "Ready" directly (no intermediate "Analyzing…"
  state) because the report is already attached when stop returns.
- If `navigator.sendBeacon` is rejected by Frappe v16's CSRF
  middleware (unverified), the `beforeunload` flush path will fail
  silently and the user loses their frontend metrics for that
  session. The server-side recording is unaffected. Mitigation: the
  stop-time flush path uses `frappe.call` (standard cookie auth)
  and is the primary delivery path. The beacon is a best-effort
  hedge for tab-close scenarios.
- `navigator.sendBeacon` calls made from *other* apps are not
  captured (beacons can't return response headers, so our shim
  can't see the `X-Optimus-Recording-Id`).

To disable the new pyinstrument + infra capture for a specific
session, uncheck **"Capture Python call tree"** in the start
dialog as before the v0.3.0 flag continues to gate the heaviest
capture paths. Infra capture is unconditional because it costs
~0.8ms per action and runs only while the user's session is active.

---

## [0.4.0] - 2026-04-14

The "Make it usable" release. Sands down the rough edges between
"customer installs the app" and "customer hands a useful report to
their software company". The product thesis is unchanged; the
handoff workflow is faster and the report is more actionable.

### Added

- **Session comparison / baseline pinning**: pin any Ready session as
  the baseline for its label. Subsequent recordings with the same label
  auto-render three comparison sections in the safe + raw reports:
  session-level delta, per-action diff and finding-level diff
  (fixed / new / unchanged buckets). Lets the dev shop prove "the fix
  worked" by recording a before/after.
- **`Pin as baseline` and `Compare with...` buttons** on the Profiler
  Session form view. Pinning is per-session-label and persists in
  Redis under `profiler:baseline:<label>`.
- **Auto-inheritance of baseline** at recording start `api.start`
  checks the baseline cache for the label and pre-populates
  `compared_to_session` on the new session.
- **`comparison.py` module**: pure-function action and finding
  matchers, fixture-testable, no Frappe DB access.
- **PDF export of the safe report**: lazy-generated on first
  download click via `frappe.utils.pdf.get_pdf` (wkhtmltopdf), cached
  to a private File attachment on the Optimus Session. Subsequent
  downloads serve from cache. Generation cost is kept out of the
  analyze pipeline.
- **`pdf_export.py` module**: `get_or_generate_pdf` and
  `clear_cached_pdf` helpers.
- **PDF download button** on the Optimus Session form (lazy generation
  with progress alert).
- **Auto-assign `Optimus User` role to System Managers** on install
  via `after_install`. Also wires a `User.validate` doc_event so new
  System Managers automatically get the Optimus User role.
- **One-time onboarding toast** on first Desk visit after install,
  pointing the user at the floating Profiler pill. Suppressed for
  experienced users (anyone with a Ready Optimus Session row).
  Tracked via `profiler:onboarding_seen:<user>` in Redis.
- **Version-driven asset cache buster**: `app_include_js` and
  `app_include_css` now read `?v={__version__}` so every release
  automatically invalidates browser caches.
- **6 new whitelisted API endpoints**:
  `check_onboarding_seen`, `mark_onboarding_seen`, `pin_baseline`,
  `unpin_baseline`, `set_comparison`, `download_pdf`.
- **3 new fields on Optimus Session**: `compared_to_session`
  (Link), `is_baseline` (Check), `safe_report_pdf_file` (Attach).
- **SVG donut fallback for PDF mode**: wkhtmltopdf doesn't handle
  `conic-gradient` reliably; the renderer now produces an inline SVG
  pie chart that's hidden in HTML mode (via `@media print` CSS) and
  shown in PDF rendering.
- **Janitor cascade**: `sweep_old_sessions` clears the baseline
  cache key before deleting a baseline session and cascades the
  v0.4.0 `safe_report_pdf_file` attachment.
- **`retry_analyze` clears the cached PDF** so the next download
  regenerates from the freshly-analyzed report.
- **Self-contained safe report regression gate**: new test
  `test_safe_report_self_contained.py` asserts the rendered HTML
  contains no external URL fetches. Catches accidental introductions
  of CDN references at CI time.

### Changed

- **No changes to the v0.3.0 capture or analyze pipelines.**
  `capture.py`, `hooks_callbacks.py`, `analyze.py` and the analyzer
  modules are frozen for this release.
- **`api.start(label, ...)` accepts the same kwargs as v0.3.0**:
  `capture_python_tree` is unchanged. The new auto-inheritance of
  `compared_to_session` is transparent to callers.
- **Renderer adds a comparison computation block** when
  `compared_to_session` is set on the session being rendered.
  Backward-compat: sessions with the field unset render exactly as
  in v0.3.0.

### Migration notes

Running `bench --site <site> migrate` will:

1. Apply patch `optimus.patches.v0_4_0.add_comparison_and_pdf_fields`
   which reloads the Optimus Session DocType.
2. Add 3 new fields to `tabOptimus Session`: `compared_to_session`,
   `is_baseline`, `safe_report_pdf_file`. All nullable / default 0.

No breaking API changes. v0.3.0 sessions render unchanged in v0.4.0
because all new fields default to NULL/0 and the renderer skips the
comparison and PDF paths when fields are unset.

To pin a session as a baseline, open it in the Optimus Session form
view (Status: Ready) and click **Pin as baseline**. Subsequent
recordings of the same flow (matching session title) will auto-include
comparison sections in their safe + raw reports.

---

## [0.3.0] - 2026-04-13

Adds a Python call tree capture and analysis layer on top of the existing
SQL-only profiler. Customers reading a safe report now see where their
flow spent time across SQL **and** Python, with hot-path detection,
hook bottleneck findings and redundant-call detection. See
`apps/frappe_profiler_design/specs/2026-04-13-call-tree-and-redundant-calls-design.md`
for the full design spec.

### Added

- **pyinstrument-based Python call tree capture** per recording. Sampled
  at 1ms intervals (configurable via
  `site_config.json: optimus_sampler_interval_ms`). Scoped per request
  so non-recording users are unaffected.
- **Reconciled unified call tree**: each captured SQL call is grafted
  onto the deepest user-code frame in the pyinstrument tree, so the
  customer sees "your `discounts.calculate` function spent 320ms 280ms
  of that in 14 SQL queries (children below)".
- **Four new finding types:**
  - `Slow Hot Path`: a Python subtree consumes >25% of an action AND >200ms.
  - `Hook Bottleneck`: same shape, but the subtree is a doc-event hook
    (called via `Document.run_method`); the finding names the hook function.
  - `Repeated Hot Frame`: the same frame appears in ≥3 actions and
    consumes ≥500ms total across the session.
  - `Redundant Call`: the same `frappe.get_doc(doctype, name)` /
    `frappe.cache.get_value(key)` / `frappe.permissions.has_permission(...)`
    fired N times from the same callsite (thresholds: 5/10/10 by default,
    all configurable).
- **Session-wide time-attribution donut** in the safe report at-a-glance
  "this session was 38% SQL, 22% erpnext, 18% your custom code, …".
- **Hot frames leaderboard** in the safe report top 20 hottest function
  paths across the whole session, sortable.
- **`api.start(label, capture_python_tree=True)`**: new kwarg lets
  customers opt out per session (falls back to v0.2.0 SQL-only capture).
  Surfaced in the floating widget's start dialog as a checkbox.
- **Auto-promote of large per-action call trees** to private File
  attachments when the inline JSON exceeds 200KB. Hard-truncation
  fallback if the file write fails. 16MB hard guard against pathological
  trees.
- **Sidecar wraps** for redundant-call detection on `frappe.get_doc`,
  `RedisWrapper.get_value` (the underlying class behind `frappe.cache`),
  and `frappe.permissions.has_permission`. Idempotent install at app
  load; restored on uninstall.
- **PII safety on sidecar arguments:** values that may contain user data
  (doc names, cache keys) are sha256-hashed (`identifier_safe`) for
  safe-mode display. Raw values stored only in raw-mode-visible
  technical details. Doctype names and ptypes are NOT hashed (schema,
  not data).
- **`pyinstrument >= 4.6, < 6` dependency** added to `pyproject.toml`.
  Pure-Python, MIT, no compiled extensions.
- **Streaming `_fetch_recordings`**: converted from list-returning to
  generator so the analyze pipeline holds bounded memory across large
  sessions.
- **Per-analyzer wall-clock budget tracker**: analyzers exceeding 60s
  are flagged; total analyze budgeted at 20 min (5-min headroom under
  RQ long-queue timeout). Past the cap, remaining analyzers are skipped
  with a partial-completion warning.
- **`api.export_session()` v0.3.0 fields**: JSON output now includes
  `call_tree`, `hot_frames`, `session_time_breakdown`, `total_python_ms`,
  `total_sql_ms`.
- **New site config keys:**
  - `optimus_sampler_interval_ms`: pyinstrument sample interval (default 1).
  - `optimus_tree_prune_threshold_pct`: drop frames below N% of action time (default 0.005).
  - `optimus_tree_node_cap`: max nodes per persisted tree (default 500, hot path always preserved).
  - `optimus_redundant_doc_threshold` (default 5).
  - `optimus_redundant_cache_threshold` (default 10).
  - `optimus_redundant_perm_threshold` (default 10).
  - `optimus_redundant_high_multiplier` (default 5).
  - `optimus_safe_extra_allowed_apps`: extra app prefixes whose function names are kept un-redacted in safe mode.

### Changed

- **Per-flow recording overhead** climbs from "10–30% per query" to
  roughly "1.5–2× wall clock during recording" when `capture_python_tree=True`.
  Non-recording users on the same site are still unaffected the
  activation gate is per-user and the wraps' hot-path check is a single
  attribute lookup with **<100ns overhead** measured against an unwrapped
  baseline.
- **`health()` `last_24h.analyze_avg_ms`** will rise after this ships.
  Customers monitoring it will see a step change at upgrade time.
- **Renderer adds donut + hot frames sections** to both safe and raw
  reports. Old v0.2.0 sessions render with the old layout (no v0.3.0
  fields → sections skipped).
- **R2 redaction policy**: function names in safe-mode reports collapse
  custom-app frames to `<app>:<top-level-module>` (e.g.
  `my_acme_app.discounts.pricing.calc_secret` → `my_acme_app:discounts`).
  Frappe / ERPNext / payments / hrms keep full names.

### Fixed (caught during v0.3.0 development)

- **`pyproject.toml` empty `authors = [{ name = "", email = ""}]`**
  broke `flit_core` on Python 3.14 with `email.errors.HeaderParseError`.
  Removed the empty entry.
- **`__init__.py` `frappe.log_error` fallback** in the
  `capture.install_wraps` except handler crashed when test code stubs
  `frappe` with a minimal fake module that lacks `log_error`. Now
  bulletproofed with a nested try/except.
- **Best-effort sidecar entry build**: a failure inside `_identify_args`
  (e.g. an arg with a broken `__str__`) used to propagate out and break
  the user's `frappe.get_doc` call. Now caught locally; the wrap skips
  the entry but always calls `orig`.

### Migration notes

Running `bench --site <site> migrate` will:

1. Apply patch `optimus.patches.v0_3_0.add_call_tree_fields`,
   which reloads `Optimus Action` and `Optimus Session` to pick up
   the new nullable columns.
2. Add 3 new fields to `tabOptimus Action`: `call_tree_json`,
   `call_tree_size_bytes`, `call_tree_overflow_file`.
3. Add 4 new fields to `tabOptimus Session`: `total_python_ms`,
   `total_sql_ms`, `hot_frames_json`, `session_time_breakdown_json`.

No breaking API changes `start`, `stop`, `status`, `get_active_session`,
`health`, `export_session`, `retry_analyze` all keep their existing
signatures (`start` accepts a new optional kwarg with backward-compatible
default).

Existing v0.2.0 sessions continue to render with the old layout
(NULL v0.3.0 fields → donut/hot frames sections skipped via the
backward-compat fallbacks).

To opt out of the new pyinstrument capture per-session, uncheck
**"Capture Python call tree"** in the start dialog or pass
`capture_python_tree=False` to `api.start`.

---

## [0.2.0] - 2026-04-09

Round 2 improvements. 28 items across correctness, operations, UX,
extensibility and housekeeping. See
`apps/frappe_profiler_design/ARCHITECTURE.md` for the full design rationale.

### Added

- **JSON export endpoint**: `optimus.api.export_session(uuid)`
  returns a structured blob (session + actions + findings + top queries +
  table breakdown) for programmatic consumption by dev-shop tools.
- **Health / metrics endpoint**: `optimus.api.health()` returns
  counts by status and analyze-pipeline performance over the last 24 hours.
  Intended for Prometheus/Grafana/Datadog scrapers.
- **Custom analyzer hook**: third-party Frappe apps can contribute
  analyzers via `hooks.py: optimus_analyzers = ["my_app.analyzers.custom.analyze"]`.
  Hooks run after the builtins and share the same `AnalyzeContext`.
- **Cross-session EXPLAIN cache**: EXPLAIN results are now cached in
  Redis with a 1-hour TTL (configurable via
  `site_config.json: optimus_explain_cache_ttl_seconds`). Two consecutive
  analyze runs on a stable schema skip the DB roundtrip entirely.
- **Notes field on Optimus Session**: customers can annotate sessions
  with reproduction steps, ticket refs, context. Editable even on Ready
  sessions. Rendered in the HTML report header.
- **Progress updates during analyze**: the analyze pipeline emits
  `frappe.publish_realtime("optimus_progress", ...)` events at each
  phase (5% fetching, 20% EXPLAIN, 50% analyzers, 80% persist, 90%
  render, 100% done). The floating widget subscribes and displays a live
  percentage instead of a bare "Analyzing…".
- **Retention-policy cleanup**: daily janitor deletes Ready/Failed
  sessions older than 90 days (configurable via
  `site_config.json: optimus_session_retention_days`).
- **Orphan Redis cleanup**: the daily janitor also sweeps
  `profiler:session:*` Redis keys whose parent Optimus Session row no
  longer exists (e.g. failed analyzes that never retried).
- **Sensitive-field redactor**: raw report now redacts known-sensitive
  fields from headers and form_dict before rendering. Redacts: password,
  secret, token, api_key, authorization, cookie, csrf, otp, card_number,
  cvv, ssn, aadhar, pan_number and similar. Defense-in-depth against
  download-and-share leaks.
- **Session TTL refresh on activity**: long flows (45+ minutes) no
  longer silently stop at the 10-minute TTL. Every
  `register_recording` call refreshes the user's active-session key so
  an actively-used session stays alive as long as there's traffic.
- **Server timezone in report header**: the report now labels times
  with an explicit server timezone so distributed teams don't get
  confused about UTC vs. local.
- **Retry Analyze button**: Failed sessions now have a "Retry Analyze"
  custom button in the form view that re-enqueues the analyze job. New
  `optimus.api.retry_analyze(session_uuid)` whitelisted endpoint.
- **Fixture builder helpers**: `optimus.tests.fixture_builders`
  provides `build_call`, `build_recording`, `build_explain_row` to
  reduce boilerplate in analyzer tests.

### Fixed

- **N+1 attribution blamed frappe framework code**: `_callsite()` now
  walks the stack skipping `frappe/` and `optimus/` prefixes so
  N+1 findings point at customer business logic (e.g.
  `erpnext/accounts/sales_invoice.py:212`) instead of framework helpers
  (`frappe/database/database.py:742`). Single most impactful fix in
  the round-1 review.
- **`explain_flags` documented a `filtered < 10` check that wasn't
  implemented**: the new check fires on queries where MariaDB's
  `filtered` column < 10 AND rows_examined > 100, emitting a new
  `Low Filter Ratio` finding type.
- **`before_request`/`before_job` could clobber an existing recorder**:
  if the standalone Recorder UI is active globally, frappe's own hook
  creates a Recorder first; our hook now checks
  `frappe.local._recorder` and piggybacks instead of overwriting it.
- **`api.start()` had no role check**: any authenticated user could
  POST to the endpoint and start a session on themselves. Now requires
  `Optimus User` or `System Manager` role (enforced at the HTTP level,
  not just the UI).
- **N+1 threshold of 5 was too low**: raised default to 10 with a
  `optimus_n_plus_one_threshold` site config override. Also requires
  minimum total time (default 20ms) so 10×0.1ms queries no longer
  trigger false positives.
- **`_enrich_recordings` had no EXPLAIN cap**: now caps at 2000
  queries per recording and dedupes EXPLAIN by query shape. Prevents
  the analyze job from running millions of EXPLAINs on pathological
  sessions.
- **DB indexes missing on `status` and `started_at`**: the janitor
  query was a table scan at scale. Added `search_index: 1` on both.
- **`index_suggestions` silently swallowed errors**: now logs the
  first 3 per-query failures and surfaces a `"Could not analyze X queries"`
  warning in the report.
- **Multi-line SQL rendered as single line in top-N table**: switched
  from `<code>` to `<pre class="sql-inline">` with bounded height.
- **`before_job` left `_profiler_session_id` in kwargs on malformed
  kwargs**: defensive type check + error log.
- **Widget polled forever in hidden tabs**: now pauses polling on
  `visibilitychange` and resumes when the tab becomes visible again.
- **Cap warning not surfaced in UI**: `analyzer_warnings` now renders
  as an orange `frm.set_intro` banner at the top of the form.
- **"Top contributor" summary missed session-wide findings**: the
  two-step fallback now picks the highest-impact finding overall when
  there's no action-specific match.
- **Session list view had no severity indicator**: new `top_severity`
  field populated by analyze, color-coded in the list view via a custom
  `listview_settings.get_indicator`.
- **`track_changes=1` on Optimus Session caused storage bloat**:
  every analyze created 10+ tabVersion rows. Disabled track_changes;
  patch `v0_2_0.remove_version_tracking` cleans up existing rows on
  `bench migrate`.
- **Potential recursive analyze**: `analyze.run()` now sets
  `frappe.local.optimus_analyzing = True` so hooks skip activation on
  the analyze pipeline's own DocType writes.
- **`_optimize_query` errors could leak query literals in the error
  log**: added a paranoia scrub (`'foo'` → `'?'`, long numbers → `?`)
  before logging.
- **Uninstall didn't clean Redis state**: `before_uninstall` now
  SCAN+DELETEs all `profiler:*` keys for the site.

### Changed

- **Analyzer unit tests**: 50+ new tests covering per_action, top_queries,
  n_plus_one (with callsite attribution assertions), explain_flags (all
  4 red flags including the new filtered check), index_suggestions (with
  `monkeypatch` for `_optimize_query`), table_breakdown, the enqueue
  patch (idempotency + session id injection) and frontend asset smoke
  tests (JS syntax + content assertions). All 67 tests pass in < 1s.
- **Shared `SEVERITY_ORDER` and `walk_callsite`**: moved from
  per-module copies to `analyzers/base.py`.
- **Refactored `_stop_session`**: split into `_clear_active`,
  `_mark_stopping`, `_enqueue_analyze` for clarity.
- **README overhauled**: operational caveats, hard-cap table, config
  knobs, verification checklist.
- **Version bumped** from 0.0.1 to 0.2.0.

### Migration notes

Running `bench --site <site> migrate` will:

1. Apply the `optimus_session.status` and `optimus_session.started_at`
   database indexes.
2. Run `patches.v0_2_0.remove_version_tracking` to delete existing
   `tabVersion` rows for Optimus Session (freeing storage; no data loss
   because these versions weren't useful anyway).
3. Add the new `notes`, `top_severity`, `analyze_duration_ms` fields to
   `tabOptimus Session`.
4. Add the new `Low Filter Ratio` value to the `Optimus Finding.finding_type`
   select.

No breaking API changes existing calls to `start`, `stop`, `status`,
`get_active_session`, `retry_analyze` are unchanged.

---

## [0.1.0] - 2026-04-08

Initial feature-complete v1. All 8 phases from the design doc plus 21
fixes from the first-review pass. See `ARCHITECTURE.md` for the design
rationale.

### Added

- Scaffold (Phase 0): installable Frappe app with three DocTypes
  (`Optimus Session`, `Optimus Action`, `Optimus Finding`).
- Session lifecycle (Phase 1): whitelisted `start`/`stop`/`status`/
  `get_active_session` API, Redis-backed per-user session tracking,
  before/after request hooks that activate the recorder only for users
  with an active session.
- Background job inheritance (Phase 2): `frappe.enqueue` monkey-patch
  injects `_profiler_session_id` into job kwargs; before/after job
  hooks pop the marker and activate recording.
- Six analyzers (Phase 3): per-action breakdown, top-N slowest queries,
  true N+1 detection, EXPLAIN red flags (full scan, filesort,
  temporary table), aggregated index suggestions, per-table breakdown.
- HTML report renderer (Phase 4): safe and raw modes from a single
  Jinja template. Self-contained HTML with inline CSS.
- UI (Phase 5): floating start/stop widget, Optimus Session form
  customization with status indicator, download buttons, findings
  dashboard.
- Production hardening (Phase 6): 200-recording cap per session, stale
  session janitor every 5 minutes, raw report permission gate,
  comprehensive README.

---

## [0.0.1] - 2026-04-08

Initial scaffold. Empty app with no logic just the DocType structure.
