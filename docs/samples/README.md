# Sample report

[sample-report.html](sample-report.html) is a real Optimus report. It comes from a demo site with synthetic data. Download the file and open it in a browser.

## What the sample shows

The recorded flow creates one Sales Invoice with 20 items, saves it and submits it. After the analysis, one line-profile run did the same flow again. Thus the report has a **Line-Level Drilldown** section.

| Item | Value |
|---|---|
| Company | Demo Widgets Ltd |
| Customer | Demo Customer Co |
| Items | `DEMO-ITEM-01` to `DEMO-ITEM-20`, not stock items |
| Versions | Optimus 0.12.197, Frappe 16.63.1, ERPNext 16.62.0 |

## How the demo site differs from a normal site

- `erpnext` was removed from **Ignored Apps** in Optimus Settings. Thus the report and the line-profile picker show ERPNext functions.
- The web server was a development server.
- The maintainers recorded the sample on a busy shared host. Thus its CPU, memory and network findings are high. These findings come from the load on the host, not from the invoice flow.
- AI suggestions were off. The report has no model output.

## What was replaced

The downloaded report held absolute folder paths from the demo computer. A script replaced them before publication. It did not change findings, timings or source code.

| Category | New value |
|---|---|
| Folder of the Optimus source | `/home/frappe/frappe-bench/apps/optimus` |
| Folder of the bench | `/home/frappe/frappe-bench` |
| Folder of the Python runtime | `/usr/lib/python3` |
| Address of the demo site | `demo.example.com` |

In this sample, only the bench folder occurred. The contact data at the top of the report is part of the report template.

## Make a new sample

This section is the procedure for maintainers. Use it only if the maintainers record a new sample in the future.

1. Set up a scratch site with ERPNext and Optimus. Never use a production site or a copy of one.
2. Add only synthetic data.
3. Remove `erpnext` from **Ignored Apps** in Optimus Settings.
4. Record the flow with the floating widget.
5. Run one line-profile pass and do the same flow again.
6. Use **Reports**, then **Download Report**.
7. Replace the private values with the [redaction snippet](../assets/README.md#redaction-snippet).
8. Search the new file for private data. Look for user names, computer names, folders, passwords, keys, email addresses and network addresses.
9. Open the file and read it before you publish it.
10. Update the tables on this page.
11. Update the report values that the Playground shows in `docs/playground/playground.js`. Then run `optimus/tests/test_docs_truth.py`.
12. Make the report images in [docs/assets](../assets/README.md) again. Their names start with `report-`.
13. Make `docs/playground/sales-invoice.png` again. It shows the Sales Invoice form of the recorded flow.
