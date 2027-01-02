# The report

Optimus makes one HTML report for each session. It renders the report from `templates/report.html`. The file is self-contained, so you can open it without your bench.

![Animation that jumps through the sample report: the top, Line-Level Drilldown, then Findings.](assets/report-findings.gif)

The animation shows parts of the [sample report](samples/sample-report.html). It plays one time. If it does not play, see the [still image](assets/report-findings.png) of the Findings section.

## What the report contains

A section shows only when it has data. The report has these parts, in this order:

1. The title, the user who recorded, and the start and stop times.
2. A **Report is partial** banner, when the analysis truncated queries.
3. **The headline**, which names the most important finding.
4. A panel with links to two other Aerele tools, Jarvis and Lens.
5. Links to jump to the sections.
6. **Steps to Reproduce**, with your notes.
7. Four numbers: **Total time**, **Database queries**, **Operations** and **Issues found**.
8. **Summary**.
9. **Line-Level Drilldown**, after a line-profile run.
10. The call trees of the slowest actions.
11. **Findings - what to fix**, grouped by app.
12. **Recommended action plan** and **Where the time went**.
13. **Per-action breakdown**, **RQ Jobs** and **Doc-event lifecycle**.
14. **Server Resource** and **Frontend**.
15. **Hot frames** and the slowest queries of your app.
16. **Queries per action** and **Time spent per database table**.
17. **How to read this report** and the footer.

![The section Line-Level Drilldown with hits and time for each line of two ERPNext functions.](assets/report-line-drilldown.png)

**Queries per action** lists the slowest queries, each with its action and callsite. The function that issued the query shows below the callsite. A callsite link opens the file in VS Code or Cursor. For a Server Script, the link opens the script on the Desk.

The report loads no CDN fonts, external scripts or `@import` styles. Its content security policy blocks remote assets. The tests `test_report_a11y.py` and `tests_integration/test_safe_report_self_contained_on_real_bench.py` check this.

## Redaction at capture

Optimus removes the listed secrets before it stores the data in Redis. The table also shows how Optimus handles your notes.

| Data | What Optimus does |
|---|---|
| SQL literals | Preserved verbatim, except values of columns in the default sensitive list and in *Sensitive SQL Columns*, which become `'<REDACTED>'` at capture |
| Stored-secret value shapes in SQL | A literal in the shape of a password hash or an encrypted value becomes `'<REDACTED>'`, in each column |
| Headers + form data | Values under sensitive keys (`Authorization`, `Cookie`, CSRF, anything that matches `password\|secret\|token\|api[-_]?key\|...`) become `<REDACTED:keyname>` at capture |
| Browser request URLs and page URLs | The values of secret URL parameters are masked |
| User notes | Sanitized with Frappe's `sanitize_html` when Optimus renders the report. This removes `<script>` tags, `onclick` attributes and `javascript:` URLs. |

A key is sensitive when its name contains one of the built-in words. The words include `password`, `token`, `secret`, `cookie`, `authorization`, `csrf`, `api_key`, `otp`, `card` and `bank`. Add your own names in **Sensitive Form / Header Keys** and in **Sensitive SQL Columns**. You cannot remove a built-in name.

If Optimus cannot redact a query, it does not store the raw query. It masks the whole statement or omits it.

A PostgreSQL query plan prints literal values of the query in expression fields, for example `Filter` and `Index Cond`. When analyze runs `EXPLAIN` on PostgreSQL, Optimus keeps only the structural fields of each table scan, for example the node type and the index name.

## Redaction at render

The renderer applies redaction again to the captured data:

- Request form data and headers.
- The SQL of the action queries, of the slowest queries and of the findings.
- The URLs in the **Frontend** section.
- The PostgreSQL query plans of the findings.

It also removes the queries that Optimus itself runs.

A stored finding can still hold plan literals in the database, for example one that a version before v0.12.199 saved. Each user who can read the **Optimus Session** can see them in the form and through REST. This includes a user with a document share.

**Regenerate Reports** makes a new report file without these values in the query plans. It does not remove the old report files and PDF files. They stay attached to the session, with their plan literals.

To remove the values and the old files, delete the session, or let [Session Retention](configuration.md#general) delete it. Session Retention deletes permanently. A delete by a person, in the Desk or through REST, keeps a copy of the session in **Deleted Document**. That copy holds the plan literals. Delete that copy too.

To delete a session, you need the System Manager role. Optimus does not let you delete one report file or PDF file from the form sidebar, unless you are Administrator.

## What stays in the file

Redaction masks only the data in the lists above. The file can still hold sensitive data:

- SQL literals of all other columns.
- Stack traces, function names and source code lines.
- File paths on your server, in the callsite links.
- Request paths, the user name and your notes.
- AI suggestions, when you use them.

The report page does not print the request headers or the form data. It can show a document name from the form data. The recordings snapshot file holds both. The confirm dialogs and the report footer still name them, so treat the report with the same care.

## Share a report

The report contains sensitive data. Sensitive header and form keys are masked, as are values of sensitive SQL columns, but nothing else is certain to be masked. Redact the file yourself before you share it outside your organization. Share it only with persons who are allowed to see that data.

**Download Report** and **Open Report** both ask you to confirm this.

There is no redacted export. Do not share the **Optimus Session** record with a person who must not see the raw data.

## File permissions

All these files are private. The **Report** field (`raw_report_file`) links to the HTML report. The hidden `recordings_file` field links to the recordings snapshot.

| File | File name | Permission check |
|---|---|---|
| HTML report | `optimus_report_<hex>.html` | System Manager or the user who recorded |
| PDF report | `optimus_report_<session_uuid>_<hex>.pdf` | System Manager or the user who recorded |
| Recordings snapshot | `optimus_recordings_<session_uuid>.json.gz` | System Manager or the user who recorded |
| Large call tree | `optimus_call_tree_<docname>_action_<idx>.json` | No Optimus check. Access follows the session. |

A `File.has_permission` hook (`optimus.permissions.file_has_permission`) runs in the permission checks of Frappe: the File form, REST and `frappe.has_permission`. It lets only a System Manager or the user who recorded through.

A direct `/private/files` download URL does not run that hook. Frappe then gives the file to anyone who can read the **Optimus Session**. This includes a user with a read share of the session. An Optimus User can share their own sessions.

The `recordings_file` field is hidden, but its URL comes back when a reader gets the session through REST.

## Make a PDF

The `download_pdf` API makes the PDF, because there is no PDF button. The session must be **Ready**. Only the user who recorded, a System Manager or Administrator can call it.

1. Open the **Optimus Session** form on the Desk.
2. Open the browser console.
3. Run this code:

```js
frappe.call({
    method: "optimus.api.download_pdf",
    args: { session_uuid: cur_frm.doc.session_uuid },
    callback: (r) => console.log(r.message.file_url),
});
```

4. Open the printed URL.

The first call makes the PDF with `wkhtmltopdf` and stores it in the **Report (PDF)** field. Later calls use the stored file.

A new render of the report clears the **Report (PDF)** field, so the next call makes a new PDF. The old PDF file stays attached to the session. **Retry Analyze** deletes the PDF file that the field links to.

The PDF shows all collapsed sections open. The API accepts 20 calls each minute for each user.
