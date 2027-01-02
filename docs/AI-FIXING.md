# AI Fix Suggestions: data flow and privacy

This document lists **exactly** what data leaves your host when you enable the AI fix suggestions of Optimus. It shows where the data goes and how to keep all data on your host with a local LLM. Operators read it before they give consent. Reviewers (compliance, security or a dev shop that receives a profile) use it to audit the wire.

If you are new to Optimus, note this: every AI feature is **off by default**. The other sections matter only after an operator turns a feature on.

Saved answers stay available when Optimus groups findings under another finding. Expand the related finding in **Findings**, or use **View AI suggestion** from its action or background job. Each answer appears once, with its original review status and safety warnings. An incomplete or withheld answer uses **View AI response**.

**Regenerate Reports** shows these saved answers and does not request new ones. **Refresh AI suggestions** requests new answers and uses provider tokens. The observed time of a related query is separate from the time of the function around it. A query fix does not prove that you can recover all the time of the function.

---

## 1. TL;DR: default OFF

Optimus ships with `ai_enabled = 0` in `Optimus Settings`. This is the master gate. No request leaves your host until a System Manager turns on the master gate AND configures a provider (or points at a local LLM). `ai_auto_suggest` is on by default, but it has no effect while the master gate is off.

With AI off:

- The analyze pipeline runs to completion as usual.
- The report shows each finding with the deterministic fix hints of the profiler.
- Optimus sends nothing to any LLM endpoint, hosted or not.

When AI is on, three settings control every outbound call:

| Knob (Optimus Settings → AI) | Default | What it does |
|---|---|---|
| `ai_enabled` | OFF | Master gate. OFF → zero LLM calls ever. |
| `ai_auto_suggest` | ON | Batch mode. It works only when `ai_enabled` is on. ON → after Optimus saves the profile as Ready, a separate background run sends the fixes for enabled findings and the fresh captured Steps. OFF → AI runs only when the operator uses the **Refresh AI suggestions** action of the session. |
| `ai_excluded_finding_types` | empty | One finding type per line. Optimus skips the listed types in **both** auto-suggest and on-demand calls. It does not build or send the request body. |

With the master `ai_enabled=OFF`, Optimus sends nothing in all cases. After you enable AI, you control consent at three levels:

- **Feature:** the master gate.
- **Event:** `ai_auto_suggest`. It is on by default, so Optimus adds suggestions to the report. Set it to OFF to require a refresh from the session.
- **Finding type:** the exclusion list.

---

## 2. What data leaves the host

`ai_send_raw_values` is off by default. Both prompt builders obey it, also for SQL that a finding already holds. Optimus omits SQL literals and comments, and the document names and session title of Steps, unless you enable it. A fresh SQL consent check goes with each opt-in. Optimus checks consent again before a redirect, a parameter retry or a repair request sends the prompt again.

Source code, titles and schema names still leave the host. They can contain sensitive business information. If you cannot accept this disclosure, disable AI or exclude finding types. Optimus keeps a version history of each settings change.

There are three outbound request shapes. Each table lists each distinct field that crosses the network boundary, its typical size and its source.

### 2.1 Finding fix suggestion (`/v1/messages` or `/chat/completions`)

The **Refresh AI suggestions** action of the session starts this request. Automatic enrichment also starts it after the profile is Ready. `ai_fix._build_fix_request` in `optimus/ai_fix.py` builds it.

**System prompt** (static, about 6.8 KB, about 2,100 conservatively estimated tokens). It holds the Frappe framework rules for the proposed code and idioms for the cache and data layers. It also holds the grounding rules and the output format (Diagnosis / Fix / Why it works / Verify). The prompt is byte-identical for each finding, so providers can use its prefix again. Anthropic requests include one cache breakpoint. The cache still depends on the minimum prefix size of the model.

**User message** (one for each finding, sized to the context window of the model, with a cap of 18,000 budget units):

Optimus wraps each value that it captured from your site (title, callsite, source, SQL, EXPLAIN, hot line) in a `<data-NONCE kind="...">` block. The block has a nonce for each request. Source and SQL fences are longer than any captured backtick run. The system prompt tells the model to treat those blocks as data only.

| Field | Source | Typical size | Notes |
|---|---|---|---|
| `finding_type` | Optimus Finding | ~15 chars | One of the 5 eligible types (§ 5). |
| `severity` | Optimus Finding | 4–6 chars | High / Medium / Low. |
| `title` | Optimus Finding | 60–200 chars | The label that the profiler makes (e.g. "`frappe.get_doc` on line 12 loops 18×"). |
| `estimated_impact_ms` | Optimus Finding | ~5 chars | The impact estimate of the profiler. |
| `affected_count` | Optimus Finding | ~3 chars | The occurrence count. |
| `callsite.filename` | technical_detail_json | 40–80 chars | Relative path under your bench, e.g. `apps/myapp/myapp/forms/invoice.py`. |
| `callsite.lineno` | technical_detail_json | 3–5 chars | Line number. |
| `callsite.function` | technical_detail_json | 20–60 chars | Function name from your code. |
| **`source_window`** | `analyze._ai_grounding_window` | **1-2 KB typical** | The full function around the line, with decorators, when it fits in 80 lines. Otherwise 24 lines before and after the callsite. The request budget can make it shorter. The block includes comments, strings and names verbatim, with a cap of 200 characters for each source line. **This is the largest field in a typical request.** |
| loop facts | `ai_grounding.loop_facts_from_tree` over the AST of the whole source file | bounded by the request budget | Only for N+1 Query, Redundant Call and Hot Line. See the note on loop facts below. |
| index advice | `index_recipes.advise_finding` | up to 1,600 chars | Only for Slow Query: the deterministic index advice of the profiler (route, DocType, columns and explanation), in a data block. |
| `phase2_hotline` | Line profiling | 100–400 chars | When available, the hottest single line from line profiling (line number, content, total ms, hit count). |
| `technical_detail.function` | technical_detail_json | 30–80 chars | The hot function name, when the finding has one (for example the deepest hot frame of a Slow Background Job). |
| `technical_detail.job_method` | technical_detail_json | up to 300 chars | Only for Slow Background Job: the last component of the method that the queue ran. |
| `technical_detail.cumulative_ms` | technical_detail_json | ~5 chars | Time in that function. |
| `technical_detail.action_wall_time_ms` | technical_detail_json | ~5 chars | The total wall time of the action. |
| `technical_detail.normalized_query` | technical_detail_json | 100–2400 chars | **Capped 2400.** Normalized SQL. Optimus keeps table names, column names and the WHERE clause structure, and replaces literals with `?`. If they match sensitive column names, `optimus.redaction` redacts them again. |
| `technical_detail.explain_row` | technical_detail_json | 100–800 chars | `EXPLAIN` output, capped. MariaDB: type / rows / key / Extra etc. PostgreSQL: only the structural fields of the plan node (node type, relation, index name, costs, planner rows) and the estimated table size. The expression fields, which print the query's literal values, are dropped. |
| `technical_detail.validation_note` | technical_detail_json | 0–300 chars | Caveats. |
| **`technical_detail.example_queries`** | live recording (Redis) | **0–4800 chars** | Up to 2 query examples, each capped at 2400 chars. By default, Optimus removes SQL literals and comments, also from examples that it saved before. With raw-value consent, Optimus keeps business literals, subject to sensitive-column redaction. It omits malformed or oversized SQL. |

**Note on loop facts.** The facts give the loops around the callsite (innermost first, comprehensions and `while` included). For each loop, they give the loop variables that the call uses. They also say whether the code uses the result and which writes the profiler can name (subscript and formatted-SQL writes among them). Identifiers only, no values, inside a data block (fenced).

A container that the loop changes in place (`filters.update(...)`, `conditions.append(...)`) counts as a variable that changes in the loop when the call reads it. The `doc.append("items", row)` call of a Frappe document changes only that table. A `frappe.qb` receiver builds a query and changes nothing.

Optimus parses the file once for each run and shares the result with all its findings. It splits source lines on `\n` only, as Python numbers them. It computes the facts after the budget trims the window, so they cover only lines that the trimmed prompt still shows. A line in no loop of its function gets a caller hint, for N+1 Query and Redundant Call, that a caller can loop.

Optimus assembles the user message to fit the context window of the provider (section 4.2). It drops optional parts whole, the least useful first (for example the example queries, the EXPLAIN row, the normalized query and the loop facts). Only then does it shrink the source window around the target line. Optimus does not cut inside a block.

Optimus clips oversized title and callsite text before it wraps them. It keeps a source line verbatim, or omits it with a no-source notice. An omitted line cannot ground a proposed diff.

### 2.2 Humanize "Steps to Reproduce" (`/v1/messages` or `/chat/completions`)

Refresh AI suggestions includes this request when `ai_humanize_steps` is enabled. With `ai_auto_suggest` on, automatic work also humanizes freshly captured Steps. Automatic work keeps user-written notes, earlier humanized notes and each captured note that a user saved through Desk. A manual refresh can replace notes. `_build_steps_messages` in `optimus/ai_fix.py` builds the request.

**System prompt** (static, ~4 KB). It holds ERPNext workflow knowledge, rules to decode the Frappe API and collapse rules. It also holds the output specification: an ordered Markdown list and a one-sentence summary.

**User message** (one for each session, ~1–8 KB, **8 KB hard cap**):

| Field per action | Source | Typical size | Notes |
|---|---|---|---|
| `label` | `per_action.humanized_label(recording)` | 20–100 chars | Default: "Save Sales Order". Optimus includes the document name only with raw-value consent. |
| `cmd` | recording.cmd | 20–80 chars | E.g. "frappe.desk.form.save.savedocs". |
| `path` | recording.path | 30–100 chars | Default: the route shape without document names, query and fragment. Raw-value consent permits original paths. |
| `method` | recording.method | 4–8 chars | HTTP verb. |
| `doctype` | extracted from form_dict | 20–60 chars | E.g. "Sales Invoice". |
| `duration_ms` | recording.duration | ~5 chars | Wall time. |

Optimus sends at most 50 actions (`_AUTO_NOTES_MAX_ENTRIES`); `_build_steps_messages` also has a cap of `_MAX_STEPS_ACTIONS = 60`. All actions go in one data block, with a limit of 8,000 chars or the context budget, whichever is smaller. `_is_reproducer_noise` first removes polls, form loads and asset requests.

### 2.3 Index suggestion (removed)

Optimus builds the index advice itself. This covers Missing Index, Full Table Scan, Filesort, Temporary Table and Low Filter Ratio findings, and the index cards of each table. One advisor (`optimus/renderer/index_recipes.py`) serves both, so a finding and a card never disagree. The advisor uses the DocType metadata, the real column types and the indexes of the table. This path sends nothing to the AI provider. A Slow Query prompt carries the same advice as data.

**Evidence comes first.** Before it writes code, the advisor checks the final recipe (after it leaves out a column) against the real indexes of the table.

**Column order in a finding recipe.** A finding recipe puts its equality columns (compared by `=`, `IN` or `IS NULL`) in one fixed order. First come business columns, then Check fields, then `creation` and `modified`. Last comes a column that cannot lead an index (JSON, a Postgres text column, one too wide alone).

Each group is in order by name. An equality filter uses the first columns of an index in the same way in any order. So the same filter in another predicate order gives the same recipe and the same index name. A column that cannot lead never decides the verdict by its name.

**Column order in a table card.** A table card keeps the most-used-first order of the analyzer, which its text promises ("leftmost-first"). So a card and a finding on the same columns can still name different indexes. For the checks below, each column of a card counts as an equality column.

**No code because an index exists.** A recipe of several columns can find an index of the table that already serves it. That index starts with its equality columns in any order, then its range or sort columns in order. The recipe then gets no code. For example, `(posting_date, company)` serves `company = ? AND posting_date = ?`, so the GL Entry and Stock Ledger Entry indexes of ERPNext are not duplicated. It does not serve `company = ? ORDER BY posting_date`.

A recipe also gets no code when one of its equality columns is unique on its own. The same applies when all columns of a unique index are among its equality columns. Examples are UNIQUE `(po_no, customer)` with `po_no = ? AND customer = ? AND company = ?`, and the `(item_code, warehouse)` index of tabBin. The database finds the row through that index. A unique range or sort column, as in `ORDER BY username`, needs the composite.

**Check fields.** A recipe also gets no code when an index of the table serves every column except its Check fields. This means its equality columns in any order, then its range or sort columns in order. A Check field usually matches most rows of the table. So the `creation` index of Frappe serves `creation > ? AND is_return = ?`. The index `(item_code, warehouse, posting_datetime, creation)` serves the stock-ledger lookups `item_code = ? AND warehouse = ? AND is_cancelled = 0 ORDER BY posting_datetime` of ERPNext.

Optimus cannot see how the values of a Check field are spread. So the text says "usually". It also names the index that helps a query for the rare value. An example is "if this query looks for the rare value, an index on (is_return, posting_date) can help". A filter on Check fields alone says the same instead of "an index would not help". The verdict stays no code.

When all equality columns are Check fields, the index that the text names serves only the range or sort column and none of the filter. So the text never says that it serves the filter.

A list-view query that sorts and takes its first rows, `is_return = ? ORDER BY creation DESC LIMIT ?`, gets `(is_return, creation)`. The database sorts it although `creation` exists. An index on the Check field and then the sort returns the first rows directly for either value. A note says this when the query compares the Check field with `=`. A collapsed `IN (?)` can hold both values, and then the first sentence says so instead.

Without the LIMIT, the query reads each row of that value, so the Check verdict stays. A table card and a Missing Index finding have no query. So their Check text speaks of the slow queries ("if the slow queries look for the rare value"). It tells the reader to check them with EXPLAIN, and never to filter on a more selective field.

**Key lookups.** A query gets no code when it finds its row by `name` (the primary key). The same applies to the rows of a child table found by `parent` (one parent has only a few rows). No other index can help it.

This needs a comparison of the key with a value: `?`, a literal, or an `IN` list or subquery. A column of another table that the query fixes to a value also counts. In `mpa.parent = mp.name AND mp.name = ?`, the database carries the value over.

A query gets no code when its main FROM reads the table more than once. An example is the self-join `tabAccount a JOIN tabAccount p ON a.parent_account = p.name WHERE p.name = ?`. Such a query gets the "could not read how this query filters" text. A filter or a key on one reference says nothing about the other. Optimus cannot tell which reference the finding is about.

A comparison of a key with a column of another table is a join condition, never a lookup. In `pr.supplier = ? AND pr_item.parent = pr.name`, the database can read Purchase Receipt first, by `(supplier, posting_date)`. So that table still gets its index.

The `parent` rule also needs a real index that `parent` leads in the index list of the table. Frappe adds `index parent(parent)` to each child table on MariaDB (`mariadb/schema.py`), but none on Postgres (`postgres/schema.py`). The real index list decides, as for every other check.

**The column cap.** An index here holds at most four columns. When a recipe has more equality columns than that, evidence selects the kept columns, never the name. First come the columns of an index of the table whose columns are all compared with known values. Then come the fields by type (Link and Data before dates, numbers and Select), and Check fields last. The note names the columns that it left out.

Sometimes this would leave out every column of an index that the query fixes. There is then no code if that index narrows the rows at least as well as the new one. This applies when the index is unique ("an existing index already finds these rows": a unique index returns at most one row). It also applies by field type, with the rank of the cap. The lead column of that index must rank at least as well as the weakest column that the new index would keep.

For example, the GL lookup of ERPNext `company = ? AND account = ? AND voucher_type = ? AND voucher_no = ? AND voucher_detail_no = ?` keeps four Link columns. It leaves out the Data column `voucher_detail_no`, whose own index already narrows the rows to a few, so it gets no code. In other cases, the capped recipe stays and the note names the columns that it left out. Optimus cannot know the selectivity of a left-out index. A `status_index` on a Select field behind Link columns can match many rows. That no-code is about the filter only and never claims the sort.

**When the database chose another plan.** A Filesort or Temporary Table finding whose sort an index of the table already serves means that the database chose another plan. So the advice is the recipe without the sort (with the range filter). Its note names that index ("can already remove the sort for this filter, but the captured query did not use it that way").

Only a `LIMIT` keeps that "already serves" verdict (the query takes its first rows, which that index returns in order). Its text then names the range recipe as the alternative, and does not say that a new index would not help. The EXPLAIN from the capture is no evidence either way. The `possible_keys` of MariaDB never lists an index that only serves the ORDER BY. A Postgres plan node names only the index that it used, so an index that it does not name can exist.

The verdict also needs an index that returns the rows in the order of the whole ORDER BY. This means equality columns first, then each sort column in order, or a unique index that the filter fixes. An index that only refused a recipe that the parser or the column cap cut short of a sort column says nothing about the sort.

An index that the first column leads, or that EXPLAIN uses, says nothing about a composite. `WHERE customer = ? ORDER BY creation` needs `(customer, creation)` even when `customer` has its own index.

**One-column recipes.** A one-column recipe also gets no code when the column is unique on its own. This means a Unique field or a one-column unique index. To lead a composite unique index is only to lead an index. It gets no code when the column already leads an index under any name. It also gets no code when the column leads the index that the EXPLAIN row names (`key` or `possible_keys`).

The Search Index flag is never proof of an index. On Postgres, Frappe names a Search Index after the bare field name, and index names are schema-wide. So only the first table with that field name gets one. `creation` and `modified` never stand alone in a recipe, so the `creation` index of Frappe never turns one into "no code".

- **No code** also applies in these cases:

    - The index exists already (above).
    - The column does not exist (or differs in case), is not a field, or is a MariaDB reserved word on MariaDB.
    - The database cannot index the column, or it is a text column in the first position on Postgres.

    A JSON field cannot take an index, whatever type the database reports. The information_schema of MariaDB reports JSON as `longtext`. A `(255)` prefix on it is wrong, because schema sync drops it. So the DocField type decides.

    `add_index` on Postgres quotes column names, so a reserved word is no problem there. Such an entry gets a `postgres` stamp, because `add_index` on MariaDB writes names without quotes. A wide key keeps its first columns. Optimus leaves out the last columns until the key fits 3072 bytes (2704 on Postgres), and the note names them. There is no code only when the first column alone is too wide.

    Optimus does not parse a query longer than 4 KB, except for Missing Index findings, which need no parse. The report says why.

    For an index that exists, it names only a filter shape on the other columns of the query. The scan must find that shape (a LIKE, a function, an OR). It says that the filter looks index-friendly when it found none. With no query (a Missing Index finding, a table card), it only says to check the slow queries with EXPLAIN. It never says to rewrite a filter that it did not see.

- **Shapes that give no code**, because an index on the column cannot help:

    - an `OR` between conditions;
    - a `LIKE` with a wildcard at the start;
    - a function around the column (`IFNULL`, `YEAR`, `DATE`, the rewrite of `!=` into `IFNULL(col, ?) <> ?`);
    - a `CASE` expression or arithmetic;
    - a comparison of the column with another column.

    The text names only the shapes that the scan found, and only their rewrites. For a LIKE, this is an exact match or a pattern without a wildcard at the start. For an OR, it is one query for each branch. For a function, CASE or arithmetic, it is the bare column. The text never calls one column a composite.

    A `!=`, `<>` or `NOT` comparison usually matches most rows of the table, so Optimus never uses it to narrow an index. `IS NOT NULL` stays a range. A bare `NOT col = ?` counts as one too, so `NOT name = ?` is not a lookup by name.

    A filter with `!=`, `<>` or `NOT` can still keep only the rare rows (`project != ''` on Stock Entries, most of which have no project). So a filter with nothing else gets the same hedge as a Check field, and no code. An example is "if the rows this query looks for are rare, an index on (project) can help". The text never says "an index would not help".

    Examples of a query that Optimus cannot read are a query cut at 500 characters, a UNION and a derived table. A query that Optimus cannot read gets the "Optimus could not read how this query combines its filters" text and the EXPLAIN advice. Optimus never claims that an index would not help. A UNION that filters the table in more than one top-level branch gets no code with the same honest "could not read" text. The scan reads only the filter of the first branch, so code from it would be partial advice.

    The same applies when the WHERE clause names a column of the table that the SQL parser (sql_metadata) did not report. The parser leaves out some unquoted names (`account`, `user`, `role`, `type`, `date`, `comment`, `language`, `source`, `data`, `level` and others). It also leaves out every unqualified column of a query on several tables. Advice without such a column can call an index on the rest "already there". The parser reads quoted names (`` `account` ``), as the query builder of Frappe writes them.

    Optimus checks only a table of the FROM of the main query, never one that appears only in a subquery. A table that the query joins with `JOIN ... ON` is one of them. Optimus never reads a qualified column of the ON clause (`ON gl.voucher_no = p.name`) as a table name.

    When the table is the only one in that FROM, it owns every unqualified column. So Optimus reads a column that the parser left out from the WHERE clause and advises on it. The query builder of Frappe adds a subquery for `IN (SELECT ...)`, which makes the parser drop every unqualified column.

    The same applies to the ORDER BY of a Filesort and the GROUP BY of a Temporary Table. Optimus reads a bare column of that only table from the clause when the parser left it out. Examples are the outer `ORDER BY posting_date` next to a WHERE subquery, and an unquoted `ORDER BY account`. The sort columns keep the order of the clause. An ORDER BY of a UNION sorts the rows of the union, and Optimus never reads it that way.

    With other tables in the FROM, the "could not read" no code appears only when the filter shape would let an index use the column. A column that the query only compares inside an `OR` or a function keeps its shape verdict. About a dozen scanner gaps are recorded as residuals. Each one fails closed (no code) and never gives a wrong migration.

- **Column order** is equality columns first, then either one range column or the sort/group columns, not both.

    For a Filesort or Temporary Table finding whose index serves the sort or the group, the sort/group columns win. The index is (equality columns, sort columns), and the note says that the range filter cannot also use it.

    A Filesort query with no `LIMIT` is the exception. It reads each row that it matches, so a usable range filter on another column wins. The recipe is (equality columns, range column), and the note says that the sort stays (`posting_date > ? ORDER BY due_date` gets `(posting_date)`).

    In other cases, one range column follows the equality columns, and the sort columns stay out, with the reason. A sort column that the index cannot return in order (an `IN` list of several values, an expression sort) always stays out. Optimus never appends it where it would only widen the index ("it would not remove the sort", or "the temporary table"). A column that is both the range filter and a sort column then stays as the range.

    The Frappe recorder writes every `IN` list as `IN (?)` (normalize_query). So a captured `IN (?)` can hold one value, the usual case for a user-permission `company in (...)`. It keeps the sort column, and the first sentence of the finding says that the sort stays if the list has more than one value. Only an `IN` on a column that the index keeps counts: `docstatus IN (?, ?)` never costs the sort.

    A sort on `creation` or `modified` can only follow an equality filter column. The text says this, and does not claim that Optimus never indexes it.

    A column that a `LEFT JOIN` only uses as a probe value is no index candidate for it. Such a column sits in the `ON` clause of a join to another table. The `WHERE` names a column of that joined table only as `col IS NULL`, or not at all (an anti-join `WHERE c.name IS NULL`). Any other `WHERE` on the joined table rejects NULLs. This turns the join into an inner join that the database can drive either way, so the column stays.

    Sometimes nothing is left to index without the probe (an anti-join with no other filter on the table). The finding then says that Optimus could not find a filter an index could use. It does not keep the "Add an index on the WHERE/JOIN columns" text of the analyzer.

    Some sort or group recipes on a query of several tables get no code. In these, only a join binds the equality column. An example is `si JOIN tabCustomer c ON c.name = si.customer WHERE c.territory = ? ORDER BY si.posting_date`, or the same join in the WHERE. It gets the "could not read how this query sorts" text. That column takes every value that the join brings. So an index on it and then the sort column can return the rows out of order.

    The joined `ON` column of the table is its lookup key and stays, at every SELECT level, derived tables included.

    The sort wins only when every sort or group item is a bare column of the target table, in the same direction. An `IN` or `IS NULL OR =` filter still sorts, and does not claim "already sorted". The sort-first recipe stands only when it keeps every sort or group column. The four-column cap or the key width can leave some of them out. The index then cannot return the rows in the query order, so the recipe without the sort is the advice.

    For example, `voucher_type = ? AND voucher_no = ? ORDER BY account, debit, credit` on GL Entry gets the verdict that the index `(voucher_type, voucher_no)` already serves the filter, with a note that the sort stays. A first sentence can say "already sorted", or that the group reads the index. It does so only when each sort or group column is in the index or an equality filter fixes it. A `GROUP BY ..., parent` keeps its temporary table, because Optimus never indexes `parent`.

    A Filesort recipe can hold only sort columns. It gets no code when the query has no `LIMIT` and no filter that the index could narrow (an `OR`, or only `col IS NOT NULL`). MariaDB rarely walks a whole index instead of a sort when the query has no LIMIT. Add a LIMIT or a filter that narrows the rows first. `creation` and `modified` never lead.

    When the sort or the temporary table stays, the first sentence of the finding opens with "This index narrows the filter, but". It never makes the Full Table Scan promise that the index stops a whole-table read. It names the one cause that the query has:

    - an aggregate in ORDER BY (`ORDER BY SUM(x)` or its select alias);
    - GROUP BY and ORDER BY with different columns;
    - a DISTINCT without GROUP BY;
    - a sort or group column of another table;
    - no ORDER BY (or no GROUP BY or DISTINCT) on this table at all;
    - a Frappe metadata sort or group column, or a select alias;
    - a name that is no column of the table, or a text or JSON column;
    - mixed ASC and DESC, or an expression (a function, CASE, arithmetic or a parameter).

- **Tick Search Index** for one non-text column of a field that you control on MariaDB. This means the DocType of your app (an app in Tracked Apps), a Custom Field, or a DocType made in the UI. With Tracked Apps empty, no installed app counts as yours. The schema sync of Frappe then owns the index.

    With Tracked Apps empty, a single column of an app outside the Frappe framework apps gets the Property Setter entry below. The note does not say "do not edit it". It says "if <app> is your app, tick Search Index on the field instead; set Tracked Apps in Optimus Settings so Optimus can tell". Optimus cannot tell whose app it is. If it treated every app as yours, it would send third-party DocTypes (hrms, india_compliance) to "tick Search Index".

- **`ensure_indexes()`** for everything else: composites, a text column (a 255-character prefix on MariaDB), a field of another app, and any index on Postgres.

    Save the module below in your app. Register it on `after_install`, `after_sync` and `after_migrate` in hooks.py. Make it the last item of each list. Then your own hooks, which can create the fields that it indexes, run first. Many apps set these hooks as a string.

    A list pasted under that string replaces it, or the string replaces the list. So make it a list that keeps the string first (`after_migrate = ["<the string already there>", "your_app.optimus_indexes.ensure_indexes"]`). `after_sync` runs right after the fixture sync of the install. So a Custom Field that a fixture ships also gets its index on a fresh install. If the file already exists, add only the new entry to its `INDEXES` list.

    **Commits and errors.** The module commits each entry on its own. It commits the earlier work first, so a failed entry rolls back only itself. It checks the table, its columns and the index first. A failure writes an Error Log row and moves on, so it never blocks `bench migrate`.

    The failure handler has three separate steps: roll back, write the Error Log row and commit it, roll back again. On Postgres, one failed statement aborts the whole transaction. The last rollback thus makes sure that a failed Error Log write gives no aborted transaction to the next `after_migrate` hook (of another app). A rollback that raises never costs the row. If the Error Log write fails too, the module writes one line to stderr, so the output of `bench migrate` still names the failed index. The line holds the Error Log title (with the index name and the error type) plus "the Error Log row could not be written either".

    **Lock cap.** The module puts the 300-second lock cap back at the end of the run. It commits right after it restores the old lock setting. On Postgres, the setting is part of the open transaction. Without that commit, a later `after_migrate` hook that rolls back its own work would undo the restore. Then the 300-second cap would stay for the rest of the migrate session.

    **Row title.** The title of the row starts with the index name (the field for a Property Setter entry) and the error type. It ends with the DocType (`ensure_indexes: idx_sales_invoice_04c198b9 was not created (OperationalError) on Sales Invoice`). The index name grows with the DocType name. So the 140-character cut on v15 can shorten only the DocType, which the row reference also holds. The row keeps the traceback and links to the DocType (Reference DocType `DocType`).

    **The `db` stamp.** An entry gets a `db` stamp (`mariadb` or `postgres`) when it is right on only one database. These are a Property Setter entry, a text-prefix entry, a single column on Postgres and a MariaDB key wider than 2704 bytes. The module skips a stamped entry on the other database, with one Error Log row.

    The check for that row filters on the reference columns, which Error Log indexes on MariaDB (`reference_name` on v16, `reference_doctype` on v15). It never filters on the title alone, which has no index. So on MariaDB it never reads the whole Error Log table on each migrate.

    On Postgres this is true only when Error Log got the index. Frappe names a Search Index after the bare field name, and index names are schema-wide. So only the first table with a `reference_name` (or `reference_doctype`) Search Index gets one. On a site where another table took the name, the check reads the whole Error Log table. It runs only for a stamped entry on the other database, once per migrate. A plain composite has no stamp and runs on both databases, so it carries the Postgres caveat below too.

    **A single column of another app on MariaDB.** The entry first builds `<field>_index`, unless the column already has a single-column index of its own under any name. The check is `frappe.db.get_column_index`, which the Frappe sync also makes before it adds `<field>_index`. Only then does it write the `search_index` Property Setter, so the schema sync of Frappe keeps that index.

    The order matters. Suppose a Property Setter exists before a build that then fails. The next sync of that DocType would build the index outside this guard, and fail there. A migrate of the owner app, a Custom Field insert or a Customize Form save starts such a sync.

    The module never calls `updatedb`, so a later migrate runs no DDL at all after the index exists. `ensure_indexes()` caps the lock wait of the connection at 300 seconds while it runs (MariaDB `lock_wait_timeout`, Postgres `lock_timeout`), and restores the old value after. An install has no cap (only a v16 migrate sets 300 seconds). An index build that waits for a lock on a busy table holds every later query on that table behind it. Index names are `idx_<doctype>_<hash>`: at most 53 characters, and unique across the schema (Postgres index names are schema-wide).

- **The text of the finding follows its advice.** At analyze time, before any advice exists, the analyzers write text into the stored finding. A Missing Index gets the title "Add index on ...". It also gets these descriptions: "Ask your developer to add this index in a database migration" and "Adding an appropriate index is usually the fix".

    A Missing Index with no code (or with failed advice) gets a new title at render time and in the export. The title is "Index on <table>(<column>): no new index recommended". It gets a neutral description and the action-plan step "Check the query with EXPLAIN" instead of "Add a database index". An EXPLAIN-family finding with no code loses the sentence that promises that an index fixes it.

    When the advice is no verdict (Optimus cannot tell, or the advisor failed), the description says that Optimus cannot say whether an index would help. It never says that Optimus recommends none. The `index_advice` of the export carries the same `unknown` flag. With code, the description points at "the code and steps under How to fix" instead of "a database migration". A Missing Index whose advice is no verdict gets the title "Index on <table>(<column>): Optimus cannot say".

    Sometimes a Filesort or Temporary Table finding gets code that narrows the filter but keeps the sort or the temporary table. Its first sentence says why.

    Then the finding loses "Adding an index that covers the ORDER BY clause usually fixes it". It gains "The index under How to fix does not remove the sort: How to fix says why." (or the temporary table). It says "may not remove" when the query has no ORDER BY, GROUP BY or DISTINCT on this table. The sort then comes from elsewhere and only may stay. It gets the step "Check the query with EXPLAIN" instead of "Avoid the filesort", and the `index_advice` of the export carries the same `sort_stays` value. The stored finding keeps the text of the analyzer, so Regenerate Reports applies this to older sessions too.

- **A card says "Do not add this index." only when that is a verdict.** The card opens with "Optimus cannot say whether this index would help." in these cases:

    - Optimus has no information about the table. It can be a core table such as `tabSessions` or `tabSeries`, a virtual or a removed DocType, or unread evidence.
    - Optimus could not read the filter.
    - Optimus skipped a query over 4 KB.
    - The no-code only hedges on Check fields ("if the slow queries look for the rare value, an index on (is_return) can help"). "Do not add this index." would contradict it.

- **An index list that comes back empty is a failed read.** Each DocType table has a primary key on `name`. So a table with columns and no index at all means that the index read failed. The database adapters turn an ordinary SQL error into an empty list.

    Optimus then says that it could not read the table details. It writes `optimus: evidence read failed for <table>: EmptyIndexList` to the bench log. It does not advise a table that it thinks has no index, which would give code for an index that can exist.

    An RQ job timeout during a column or index read is not read as an empty list. It escapes the report render (`render_raw`) and the export (`export_session`). The analyzer loop of analyze (whose Missing Index analyzer reads the same indexes) catches every exception. So there, Optimus logs the timeout (Error Log `optimus analyzer <module>`) and the job goes on. The loop does not catch a failure during the render and attach of the report. It reaches the main handler of analyze, and Optimus marks the session Failed.

    On Postgres, the whole read of a table (`exists`, `get_meta`, the catalog queries) runs under a savepoint and rolls back to it on failure. One failed statement aborts a Postgres transaction, and the rest of the render must still be able to query.

- **When Optimus cannot build advice**, the finding says "Optimus could not build index advice for this finding". The card says "Optimus cannot say whether this index would help. It could not build index advice for this table". Each one gives a next step. Check the query with EXPLAIN yourself. If the problem continues, send the bench log line "optimus: index advice failed" to the Optimus maintainers.

    Optimus counts the failure and writes it once to the bench log, and the export carries the same note. The failure never blocks the render. The report and the export run one shared advice step (`recipe_enrichment.export_advice`). One parser per render or export memoises the parse and the alias map of each query, so Optimus parses a query behind several findings once.

```python
# your_app/your_app/optimus_indexes.py
# In your_app/hooks.py run it after install, right after the install's fixture sync and after
# every migrate. Add it as the last item of each list:
#   after_install = ["your_app.optimus_indexes.ensure_indexes"]
#   after_sync = ["your_app.optimus_indexes.ensure_indexes"]
#   after_migrate = ["your_app.optimus_indexes.ensure_indexes"]
# When hooks.py sets one of them as a string, make it a list that keeps that string first:
#   after_migrate = ["<the string already there>", "your_app.optimus_indexes.ensure_indexes"]
import contextlib
import sys

import frappe

# An entry with "db" runs only on that database (frappe.db.db_type).
INDEXES = [
	{"doctype": "Sales Invoice", "columns": ["customer", "status"], "index_name": "idx_sales_invoice_04c198b9"},
	{"doctype": "Sales Invoice", "search_index_field": "po_no", "db": "mariadb"},
]


def ensure_indexes():
	"""Create each index in INDEXES once. One failed entry never stops the others."""
	previous = None
	try:
		# commit what ran before, so a rollback below undoes only this function's own work
		frappe.db.commit()
		previous = _lock_wait()
	except Exception:
		_rollback()
	try:
		for entry in INDEXES:
			try:
				# commit what ran before this entry, so the rollback below undoes only this entry
				frappe.db.commit()
				_ensure_index(entry)
				frappe.db.commit()
			except Exception as error:
				_rollback()
				# a hand-edited entry can lack a "doctype" or not be a dict: the handler itself must
				# not raise, or one bad entry would fail the migrate and skip the entries after it
				title = f"ensure_indexes: an entry was not created ({type(error).__name__})"
				reference = {}
				with contextlib.suppress(Exception):
					title = _title(entry, f"was not created ({type(error).__name__})")
					reference = {"reference_doctype": "DocType", "reference_name": entry["doctype"]}
				try:
					frappe.log_error(title=title, **reference)
					frappe.db.commit()
				except Exception:
					# the Error Log row failed too: migrate's output is the only record left
					with contextlib.suppress(Exception):
						sys.stderr.write(f"optimus_indexes: {title}; the Error Log row could not be written either\n")
				# a failed Error Log write must not leave a failed transaction for the next hook
				_rollback()
	finally:
		if previous is not None:
			try:
				_lock_wait(previous)
				# on Postgres the restore is part of the open transaction: commit it now, or a
				# later hook's rollback would undo it and the 300 s cap would stay for the session
				frappe.db.commit()
			except Exception:
				_rollback()


def _lock_wait(value=None):
	"""Cap how long this connection waits for a table lock at 300 seconds and return the old
	setting, so an index build on a busy table gives up instead of holding every later query
	on that table behind it. Called with that old setting, put it back."""
	if frappe.db.db_type == "mariadb":
		read, cap = "select @@session.lock_wait_timeout", 300
		write = "set session lock_wait_timeout = %s"
	elif frappe.db.db_type == "postgres":
		read, cap = "select current_setting('lock_timeout')", "300s"
		write = "select set_config('lock_timeout', %s, false)"
	else:
		return None
	previous = frappe.db.sql(read)[0][0] if value is None else None
	frappe.db.sql(write, (cap if value is None else value,))
	return previous


def _rollback():
	# on Postgres a failed statement aborts the transaction until it is rolled back
	with contextlib.suppress(Exception):
		frappe.db.rollback()


def _title(entry, what):
	# the key and what happened first: a cut to 140 characters (Error Log.method) can only
	# shorten the DocType, which reference_name also holds
	key = entry.get("index_name") or entry.get("search_index_field")
	return f"ensure_indexes: {key} {what} on {entry['doctype']}"[:140]


def _ensure_index(entry):
	doctype = entry["doctype"]
	if entry.get("db", frappe.db.db_type) != frappe.db.db_type:
		title = _title(entry, f"skipped on {frappe.db.db_type} (the entry is for {entry['db']})")
		# one row per entry, looked up by the reference columns: MariaDB indexes one of them,
		# never the title (method); on Postgres Frappe may not have indexed either
		reference = {"reference_doctype": "DocType", "reference_name": doctype}
		if not frappe.db.exists("Error Log", {**reference, "method": title}):
			frappe.log_error(title=title, **reference)
		return
	if not frappe.db.table_exists(doctype, cached=False):
		return
	field = entry.get("search_index_field")
	if field:
		if not frappe.db.has_column(doctype, field):
			return
		# the index first: a failed build leaves no Property Setter that a later sync of
		# this DocType would act on outside this guard
		if not frappe.db.get_column_index(f"tab{doctype}", field, unique=False):
			frappe.db.add_index(doctype, [field], index_name=f"{field}_index")
		# then Search Index on the field, so Frappe's schema sync keeps the index
		if not frappe.db.exists(
			"Property Setter",
			{"doc_type": doctype, "field_name": field, "property": "search_index", "value": "1"},
		):
			from frappe.custom.doctype.property_setter.property_setter import make_property_setter

			make_property_setter(doctype, field, "search_index", 1, "Check", validate_fields_for_doctype=False)
		return
	columns = entry["columns"]
	if not all(frappe.db.has_column(doctype, column.split("(", 1)[0]) for column in columns):
		return
	if frappe.db.has_index(f"tab{doctype}", entry["index_name"]):
		return
	frappe.db.add_index(doctype, columns, index_name=entry["index_name"])
```

On Postgres, an index build blocks writes to the table. Add indexes on write-hot tables in a maintenance window. A Frappe issue also applies. The schema sync of Frappe can drop a Search Index that has the name of a column of a composite index on another table. The index stays dropped until its table syncs again. Every entry that can run on Postgres carries this caveat, also a plain composite that you profiled on MariaDB.

**Silent skips.** The table or a column of an entry may not exist yet (a DocType or a Custom Field that this site did not sync). `ensure_indexes()` then skips the entry. It writes no Error Log row and tries again on the next migrate. So a missing Error Log row does not prove that the index exists. Check ``SHOW INDEX FROM `tabSales Invoice` `` on MariaDB or `pg_indexes` on Postgres.

**How to remove an index or an entry.** Delete the entry from `INDEXES` first, or the next migrate builds the index again. Then drop the index:

- For an `idx_*` index, drop it by its name.
- For a Property Setter entry, delete the Property Setter named `"Sales Invoice-po_no-search_index"` (`<DocType>-<field>-search_index`).
- Then drop `<field>_index`, or let Frappe drop it at the next sync of that DocType.

`bench --site <site> uninstall-app` (and later `bench remove-app`) removes neither. The Property Setter belongs to no module, and the indexes belong to a table of another app. Do the same by hand when you uninstall the app that holds `optimus_indexes.py`. To drop them automatically, add a `before_uninstall` hook in that app. It deletes the Property Setters and drops the indexes of your `INDEXES` entries.

### 2.4 Connectivity probe (Test AI connection button)

The **Test AI connection** button in Optimus Settings sends the smallest payload (`ai_fix.test_connection`). The system prompt is ~50 chars and the user content is ~20 chars (`Reply with exactly: OK`). The total request is a few hundred bytes. Optimus uses it only to verify the provider URL and key. In subscription mode, Optimus does not show this button. Use the **Connect** button, which only checks the CLI sign-in and sends no request.

---

## 3. What does NOT leave the host

Optimus **never** sends these items in any AI request body:

- **Sensitive SQL literals.** At capture time, Optimus replaces the literals in `password = '...'`, `api_key = '...'`, `token = '...'` and the 31 other names in `optimus.redaction.DEFAULT_SENSITIVE_SQL_COLUMNS` with `<REDACTED>`. So even the `example_queries` field sees the redacted form. Operators can extend this list with `sensitive_sql_columns` in Optimus Settings.

- **HTTP form bodies.** At capture, Optimus redacts the `form_dict` keys that match `password` / `api_key` / `token` / etc. (`optimus.redaction.DEFAULT_SENSITIVE_KEYS`). AI payloads never include form bodies. Only summary fields such as `cmd` / `doctype` reach the humanize-steps path.

- **Your API keys.** The provider API key is stored in an encrypted Password field.

    **How Optimus reads it.** To send a request, Optimus reads the current settings and the encrypted `__Auth` value together in one SQL statement. It refuses a changed destination or configuration, then decrypts the bound key once per completion. A guardrail repair request is a separate completion, so it reads the current key once when Optimus sends it. Same-origin redirects and parameter retries use the auth object of that completion again, without a second decryption. The log code and the Error Log hook also read the stored key to mask it.

    **Format check.** For a provider that needs a key, the key must be plain printable ASCII. Optimus refuses any other character (a space inside it, a pasted smart quote or no-break space, a control character) before it makes a request. The message names the usual causes (a pasted smart quote, a stray space, a no-break space, a control character). Optimus also refuses such a key when you save Optimus Settings, with the same message.

    The OpenAI-compatible provider needs no key (Ollama, LM Studio, vLLM). There, Optimus neither sends nor refuses such a key, and the request goes without one. It still sends a key that it can send (a router such as OpenRouter needs one). When no key is set, the OpenAI-compatible provider with `needs_key=False` (local endpoints) sends no auth header at all.

    **Where it lives in memory.** In the Optimus code, the key sits only in three places:

    - local variables named `api_key` or `secret` (names that the Frappe traceback sanitizer and Sentry redact);
    - for a moment, the `literals` parameter of `redaction.scrub_secrets` (which moves the key into `secret` before it scrubs anything);
    - a masked `requests` auth object (`_ApiKeyAuth`).

    The key travels only in the HTTP header (`x-api-key` or `Authorization: Bearer ...`). The auth object sets it on the prepared request of the HTTP library, whose headers hold it while the library sends the request. The response keeps that request, and neither `repr` shows the headers. Apart from these places, the key is never part of a settings dict, a header dict, the prompt or an exception message.

    **Redirects.** The HTTP library never follows a redirect. When it follows a redirect to another host, it drops only a header named `Authorization`. So it would send the `x-api-key` header on to the redirect target.

    Optimus follows at most three 307 or 308 redirects itself. It follows them only to the same host and port, with the same scheme, or from http to https. It then sends the same request and key again.

    Optimus reports any other 3xx reply (a 301, 302 or 303, another host or port, a downgrade, a fourth redirect) as an unexpected response. The message covers a Base URL that redirects (301, 302 or 303, or a 307 or 308 to another host). It says to set the Base URL to the final URL. Optimus never logs or shows the address that a redirect points to.

    **Error replies.** Before Optimus shows an error reply of a provider, it removes the key from it. It removes the key that the request used, so an echo is masked even when the key in Settings changed during the request. When the request carried no key, it removes the key stored in Optimus Settings. It removes each one in raw and in JSON-escaped form.

    Only administrators see the scrubbed provider replies and the 404 URL details (`AiFixError.detail`). Public exception strings and AI logs omit them. Provider exceptions that escape lose their frames for the prompt, reply and URL. But a live debugger or telemetry stack capture is still a consideration for your deployment.

    The canary test (`optimus/tests/test_ai_secret_canary.py`) models a set of failures. In each of them, the key appears in no Error Log row, traceback or Sentry event. Earlier releases could log it: see the API key advisory in `CHANGELOG.md`. Optimus never returns the key to the client.

- **Recording UUIDs.** These are internal Redis keys.
- **Your full DB schema.** The payload names only tables that the recordings of this profile observed.
- **Other sessions / users / findings.** Each suggestion covers one finding, or one session for Steps. A repair request includes the first answer of that finding and the list of broken rules. There is no context across sessions.
- **The signed pickle blobs in Redis.** These hold the raw recording state in the middle of the pipeline. The AI payload reads only the final analyzer output.

---

## 4. Where the request goes

`Optimus Settings → AI → Provider`:

| Provider | Protocol | Default base URL | Key needed? | Notes |
|---|---|---|---|---|
| `Anthropic` | Messages | `https://api.anthropic.com` | Yes | Default model: `claude-sonnet-4-6`. |
| `OpenAI` | Chat completions | `https://api.openai.com/v1` | Yes | Default model: `gpt-4.1-mini`. |
| `Kimi (Moonshot)` | Chat completions | `https://api.moonshot.ai/v1` | Yes | Default model: `kimi-k2-0905-preview`. |
| `DeepSeek` | Chat completions | `https://api.deepseek.com/v1` | Yes | Default model: `deepseek-flash`. Optimus disables thinking by default, so the completion budget goes to the answer. |
| `Aerele` | Chat completions | `https://api.aerele.in/optimus/v1` | Yes | Temporarily disabled: you cannot select it. Managed service with a prepaid token pack. See § 10. |
| `OpenAI-compatible` | Chat completions | (you set it) | No (configurable) | Use this for local LLMs and any other server with the OpenAI shape. |

`ai_model` overrides the default model, and `ai_api_key` supplies the credential. `ai_base_url` overrides the endpoint only for OpenAI-compatible providers. The HTTP timeout is `ai_request_timeout_seconds` (default 60s, clamped 10–600s).

For an explicit choice of data residency, use `OpenAI-compatible` with a process that you run yourself (see § 6).

URL validation allows loopback and LAN HTTP(S). It refuses credentials, queries, fragments, ambiguous syntax and literal metadata or link-local addresses. It runs again for each allowed redirect. Optimus withholds keys on plain HTTP outside loopback, unless the operator explicitly enables `optimus_ai_allow_key_over_http`. Prefer HTTPS.

Optimus does not police DNS resolution or DNS rebinding, so apply network egress controls. An endpoint change clears a stored key that you did not change. At dispatch, one SQL snapshot binds the provider settings and the encrypted credential. Test AI connection has a cap of 60 seconds. It shows escaped, scrubbed details only to administrators. The [security policy](https://github.com/aerele/optimus/blob/main/SECURITY.md) describes the residual risks.

Optimus verifies every fix suggestion before it stores it (`optimus/ai_guardrails.py`). The `-` and context lines of the diff must match the source that Optimus sent. Optimus parses every block that the report would show as code (any section, any indent, indented code blocks and `~~~` fences included). It checks each block against the Frappe rules that the prompt teaches. Code that the answer quotes verbatim from the shown source counts as context.

The type-hint check runs when an answer adds a whitelist decorator or edits an argument on a later signature line, positional-only and keyword-only arguments included. A child-row mutation that an answer adds inside a loop that was already there also triggers its check. A body edit that does not relate to a signature or mutation does not turn it into a new violation.

### 4.1 Guardrail tiers

The rules come in tiers.

**N+1 Query fixes.** A new or manually refreshed **N+1 Query** fix must show how the repeated reads change. A SQL-to-ORM rewrite, an IN filter still inside the same loop, or a dummy wrapper loop does not prove fewer calls. Such an answer triggers the single optional repair request. If repair is off, not available or not successful, Optimus withholds both the code and its unsupported claim of improvement. A read replacement whose diff omits the loop around the read needs a complete grounded diff, or directional advice without code.

Other finding types keep advisory notes for partial improvements of one query. These are bounded static checks. They do not prove runtime equivalence or measured savings of queries. The prompt version is 4. These quality checks do not invalidate saved answers or regenerate them automatically. To regenerate saved suggestions, replace them explicitly.

For new N+1 fixes, function references, lambdas and new query helpers need local review or directional advice. Static inspection cannot establish how often their caller runs. A memo must visibly persist outside the loop, and the code must not reset it. Optimus can withhold an ambiguous rewrite of a loop or header, to be careful.

- **Block rules** mean that the code is fabricated, unsafe or wrong:

    - code not copied from the shown source, or a diff that changes nothing;
    - added, moved or changed raw SQL (parameter-only changes included), any DDL, or formatted SQL;
    - a removed or weakened permission check, or `ignore_permissions` / `allow_guest`;
    - `eval` / `exec`, pickle or marshal loads, or shell commands;
    - a switch to Administrator, a manual commit, or a process-wide cache;
    - `enqueue` without `enqueue_after_commit=True`;
    - an unbounded delete or update, or a change that drops the SQL limit, offset or order;
    - a safety comparison that is not possible;
    - an N+1 fix that does not prove fewer calls;
    - the four headings;
    - every Frappe rule that a pinned semgrep rule checks:

        - untranslated messages and untyped whitelisted arguments;
        - a positional `order` in `orderby`, and `get_value` on a Single DocType;
        - controller writes that are never saved, and child rows changed during a loop over them;
        - module or request-proxy state, and an unchecked `has_permission`.

    Optimus sends the model one follow-up turn that lists every broken block rule. It keeps the rewrite only if the rewrite has the four headings and breaks fewer block rules. Optimus removes code that still breaks a block rule. A profiler note then names each broken rule in plain English (the first two, then how many more). A heading problem alone never removes code.

- **Advise rules** are conventions that no pinned semgrep rule checks. They are: no dynamic imports, no index led by a Frappe metadata column, and no read that stays inside a loop. They never cost a follow-up turn and never remove code. A profiler note lists them.

- **Notes** tell you about the answer. A note can report one of these:

    - Customize Form has no index option.
    - The model saw only part of the prompt.
    - Optimus removed an image or an off-site link.
    - The answer echoed captured-data markers.
    - Part of the code could not be parsed.

Optimus never asks again automatically for a cut-off answer. It keeps the received final answer text in `llm_fix_json.received_responses` of the finding, before the guardrail fallback. Unfinished code stays out of the report. Optimus records the termination by the provider separately from the local validation.

After local validation, a new answer has one of these states: `complete`, `incomplete`, `blocked` or `processing_limited`. A missing or unfamiliar finish reason alone does not discard valid text. The retained evidence keeps the original provider reason and its unconfirmed status. An answer stays incomplete in these cases. The provider reports a used-up output budget, an explicit truncation, a paused turn, a tool request or an abort. The answer has an unclosed fence.

An empty reply fails without a repair call. A blocked response never triggers a guardrail repair call. Manual Refresh includes incomplete answers and historical unknown answers. It keeps blocked and locally limited answers, unless the operator explicitly replaces all suggestions. The `optimus_ai_reask` key in site_config controls the optional repair of a complete answer that breaks rules.

**Long answers.** An answer above the 16,384-character threshold uses a literal renderer, and Optimus does not truncate it. Optimus validates long answers from explicit fenced code, without recursive Markdown conversion. The resource limits are explicit:

- 1,048,576 characters for validation and 4,096 per line;
- 64 fenced blocks and 131,072 total characters of fenced code;
- local review for ambiguous indented or nested prose.

An answer beyond these limits gets `processing_limited`, and Optimus keeps the actual finish reason of the provider. Storage keeps up to 4,194,304 UTF-8 bytes per received answer (at most two attempts). It also keeps a hash of the full text, the original length and an explicit retention-truncated flag. These are resource limits, not targets for the answer length.

Retained raw text is not validated and never applied. Report views and exports exclude it. It has the same access permissions and deletion/reset lifecycle as the parent session. Optimus never writes it to logs or usage journals. Optimus keeps numeric counts of reasoning tokens when the provider reports them, and does not add them to total usage again. Absent counts stay unknown.

Optimus keeps this text when it saves the finding result. It does not checkpoint a request in progress, recover bytes that a transport timeout lost, or restore partial code that older versions discarded. There is no prefix continuation or recovery of a stream. Refresh requests a fresh answer and uses provider tokens. Optimus does not send retained text again automatically.

**Render limits.** A report render checks at most `RENDER_VALIDATION_CHARS = 262144` characters and `RENDER_VALIDATION_ANSWERS = 128` distinct saved answers, in report order. Identical answers share one check within that render. Optimus withholds an answer that does not fit, without use of the budget that is left, so it can still check later smaller answers.

A limited answer shows “Response needs local review”, without an outdated label or an automatic paid retry. The saved answer does not change. Generation and refresh eligibility outside the render still do the full safety check of each answer. The render makes no provider call.

### 4.2 Context window and answer size

The DeepSeek request options follow its [thinking-mode API](https://api-docs.deepseek.com/guides/thinking_mode/). Provider defaults are data in `_PROVIDER_DEFAULTS`, and other providers get no DeepSeek-specific options.

**Input assembly.** Optimus first reserves a minimum answer and a tokenization margin. The allowance of the final request is `min(requested output budget, known model output maximum, context window − estimated input − margin)`. The margin is at least 256 tokens and 10% of the estimated input.

A re-ask recalculates from its full conversation history and reported usage. Small local models use the same calculation of the context that is left. The counts are estimates, so a provider can still refuse a prompt that its tokenizer counts differently.

**Model capabilities.** The default capabilities are data in `_PROVIDER_DEFAULTS`, for exact model IDs. The context and output limits are: [GPT-4.1 mini](https://developers.openai.com/api/docs/models/gpt-4.1-mini) (1,047,576 context / 32,768 output), [Claude Sonnet 4.6](https://platform.claude.com/docs/en/models/sonnet-4-6/overview) (1M / 128K), and [DeepSeek Flash](https://api-docs.deepseek.com/api/create-chat-completion/) (1M / 393,216). The configured `deepseek-v4-flash` alias keeps its identity.

**Output budget.** The default requested output budget is 4,096 tokens (8,192 for reasoning models or enabled thinking). It is separate from the model capacity. To change it, set `optimus_ai_max_output_tokens` to an integer from 512 through 131,072 (for example, `bench --site <site> set-config -p optimus_ai_max_output_tokens 4096`; `-p` keeps its numeric type). Reasoning uses the same budget, so a model that reasons a lot can need a larger value. Unknown models also get the bounded requested budget.

Unknown Anthropic IDs use a conservative fallback of 200,000 tokens for the context. Operators can override it with the actual capacities. The retained `budget_source` shows whether the capacity is known or a context fallback. Test AI connection sends the same resolved budget as a real request and asks only for OK. No provider discovery or paid probe runs automatically. See the [Messages max_tokens contract](https://platform.claude.com/docs/en/api/typescript/messages/create) and the [Chat Completions max_completion_tokens contract](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create).

**Declared limits.** Operators can declare model capacities in site_config: `"optimus_ai_model_limits": {"Provider name": {"model-id": [context_tokens, output_tokens]}}`. Both values must be positive integers that describe actual model limits. For custom OpenAI-compatible endpoints, the Context window setting still has precedence.

A different model never inherits the output maximum of the default model. DeepSeek thinking is off by default. `"optimus_ai_thinking": {"DeepSeek": "enabled"}` turns on the declared thinking mode of the provider. The exact configured alias and mode still need a live conformance test that a user starts.

The code guardrails apply to finding fixes in every rendered block, whatever its fence label or section. Static checks do not prove that a suggestion fixes the performance problem. Review its semantics before you apply it.

## 5. Eligible finding types

Optimus builds an AI payload only for the five finding types below. Infrastructure, frontend and call-tree findings do not have enough code or SQL context. Index findings get deterministic recipes. Framework N+1 findings point at framework code that the app cannot change.

Optimus also skips a Hot Line in these cases:

1. The line sits in framework code.
2. The normal profile named the function that holds its time.
3. Line profiling measured at least 1,000 microseconds per hit (`per_hit_us`) on a line that calls a non-builtin (`ai_grounding.HOT_LINE_CALLEE_US`).

The opener of a multi-line call (`total = sum(`) counts as a call without a name, because its callee is on a later line. Some calls run once per item of their own comprehension or generator (not in the first iterable, and not in an argument beside the comprehension). The explanation says that such a line runs its own loop over its items. Its whole time belongs to the line, not to the inner call.

It quotes no item count, because the hits of the profiler count line executions. The report shows an explanation instead of an AI answer. If the gate itself raises, it fails closed: no AI call, and a neutral note that the check could not run.

- Hot Line
- N+1 Query
- Redundant Call
- Slow Background Job
- Slow Query

A Slow Background Job is the fallback finding for a slow RQ job whose call tree produced no other finding. Its prompt carries the job method (`job_method`) and the slowest queries of the job. It also carries the deepest hot user-code frame, its share of the job's wall time and the source window around it. The finding stores no queries. Optimus takes them from the job recording when it builds the prompt, and redacts them as any other query. The job method is only the last dotted component (`execute` for `myapp.tasks.sync.execute`).

Sometimes the finding names no file and line, or that frame is framework or library code (`ai_grounding.slow_job_gate`). Then Optimus makes no AI call, and the report shows a note instead of a stored suggestion. A gate that raises fails closed with a neutral note and the log line `optimus: slow-job gate failed`. Findings of other types inside a background job (N+1 Query, Slow Query, Redundant Call, Hot Line) are eligible too. Slow Hot Path and Hook Bottleneck stay without an AI suggestion by design.

Optimus excludes Redundant Call findings from AI suggestions when their recording predates the callsite correction. New analysis stamps a finding with `callsite_walk: outermost_first`. Record the flow again to get a corrected finding. Stored suggestions stay in the database.

Regeneration hides index, Framework N+1, gated Hot Line and gated Slow Background Job suggestions. An older Redundant Call suggestion stays visible with a caveat to record again. Every displayed suggestion from an earlier prompt version has the mark outdated.

The exact set lives in `optimus/ai_fix.py::AI_ELIGIBLE_FINDING_TYPES`. A test (`test_ai_privacy.py::TestDocStaysFresh`) compares the list of this section with the frozenset, so the document never drifts from the code.

### 5.1 Per-type opt-out (`ai_excluded_finding_types`)

`Optimus Settings → AI → Privacy & Operations → Excluded finding types` is a list with more than one line. Each line names one of the five types above (exact match, case-sensitive). Lines that start with `#` are comments. Optimus skips the listed types in **both** auto-suggest and on-demand calls.

It builds no payload and sends no request. Refresh AI suggestions and the automatic step after analysis count them as excluded. The AI refresh banner on the session form shows how many.

Use this list for a finding category whose SQL or source holds business logic that you must keep from a hosted provider:

```text
# We're fine sending N+1 patterns to Anthropic, but our pricing-rule SQL
# embeds margin formulas: skip Slow Query and N+1 Query.
Slow Query
N+1 Query
```

The list is empty by default. The exclusion list is **additive**: types that you do not list still flow as usual.

### 5.2 Errors, Refresh AI suggestions and the analyze-time step

`ai_fix.AiFixError` carries a `kind`:

- `config`: Optimus Settings cannot serve any call. Causes are: AI off, no model, key or Base URL, an unknown provider, or a too-small context window.
- `context`: this one prompt did not fit the context window of the model. Optimus refused it before it sent it, or the provider rejected it.
- `not_eligible`: the gate or the per-type exclusion refused the finding, and Optimus built no request.
- `auth`, `quota`, `rate_limited`, `not_found`, `server` and `bad_request`: an HTTP error status, classified as section 5.3 ("Request failures and retries") describes.
- `refused`: the content moderation of the provider refused this prompt. This is an HTTP 400 or 403 whose reply says that the input was flagged, or the `content_filter` of Azure.
- `transport`, `timeout` and `bad_response`.
- `internal`: an unexpected error during send or process.
- `unknown`.

**Only `not_eligible` counts as a skip** (`AI_SKIP_KINDS`). Every other kind, `config` and `context` included, is a failure that Optimus writes to the Error Log and counts.

`AiFixError.fatal` is True for `auth`, `quota`, `not_found` and `config` (`AI_FATAL_KINDS`). The next call fails in the same way until the operator changes the key, the credit, the model or Base URL, or the settings. It is the only list of such kinds. So code that stops a run early on a failure reads `fatal` and keeps no list of its own.

`context` and `refused` are not fatal: one prompt that does not fit, or that moderation refuses, says nothing about the prompt of the next finding. A 403 counts as `auth` unless its reply is such a moderation refusal. `rate_limited`, `server`, `transport`, `timeout`, `bad_request`, `bad_response`, `internal` and `unknown` are not fatal either.

**Failure messages.** Each message says what happened and what to do next, and Optimus translates it. A context failure names the cause ("The prompt did not fit the model's context window"). For a hosted provider, it points at a model with a larger window. For your own model server, it gives the context setting of the server (Ollama: `OLLAMA_CONTEXT_LENGTH` or `num_ctx`). A timeout names the whole time budget of the call in seconds, also when a guardrail re-ask had only what was left of it.

A connect can have the full 10 seconds (the cap on a connect). Its timeout is then a `transport` failure that asks you to check the network, not a slow model. Sometimes less than that was left of the budget of the call (a parameter retry, a redirect, a guardrail re-ask). Then it is a `timeout`, because the budget ran out.

A rejected request names the Model. It names the Base URL only for a provider whose Base URL you set. When the provider sent a reply, it follows the message as "The provider replied: ...", scrubbed and cut at 300 characters. An unexpected error names only its type.

Its Error Log row adds where it happened, as plain `file:line:function` frames, never what it said. The row of a transport failure keeps only the error type and the type of the wrapped error (for example `ConnectionError (NameResolutionError)`). It never keeps the message, which can quote the URL and a key in it.

**The refresh response.** `optimus.api.refill_ai_suggestions` only admits a background run. It returns `ok`, `status` (`queued`, `already_running`, `refused` or `unknown`) and `session_uuid`. A refusal adds a `message`. The `refresh` view holds counts only, for example `count`, `done`, `failed`, `skipped`, `uncertain`, `gated` and `excluded`.

`gated` counts AI-eligible findings and Framework N+1 that the report answers with its own advice or a note (not index findings). `excluded` counts AI-eligible types under Excluded finding types in Optimus Settings. `optimus.api.ai_capabilities` always reports `indexes: false`. Optimus refreshes missing, incomplete and outdated suggestions first, so repeated refreshes make every eligible finding current.

**How Optimus selects findings.** One selection (`analyze.eligible_findings`) is the shared definition. One rule (`ai_prompts.fix_state`) classifies the stored answer of a finding. The same rule decides the "earlier version" footer of the report:

- `missing`: nothing is stored. Optimus always picks it.
- `incomplete`: an output cutoff of the provider (`length` / `max_tokens`) or the `truncated` violation of the guardrail. Manual Refresh retries it. Automatic missing-only runs do not. Unfinished code stays removed.
- `current`: a usable answer (suggestion text, as the report shows a card) made with this prompt version or a newer one. A newer answer is current, not downgraded. A guardrail fallback that is not for truncation (its code removed) stays usable and current.
- `outdated`: any other stored content: text that cannot be parsed; an older, absent, float, boolean or string `prompt_version`; or no suggestion text. A selection that includes outdated answers picks it.

The **Refresh AI suggestions** button queues missing, incomplete and outdated eligible findings by default. To replace current answers, you must select **Also replace current suggestions and responses awaiting review**. The worker applies the same eligibility rules after admission and before it sends each call.

The order is missing, incomplete, outdated, then current. Inside each state, severity comes first: High first, a blank severity as Low, an unrecognised one last. Then come the larger impact and the older answer. Optimus never picks findings whose type is excluded, or findings that the eligibility gate refuses.

The selection also returns how many of each it found (`gated`, `excluded`). To resume an interrupted run, `requested_at` skips answers made at or after the request. A naive datetime is read in the site's System Settings timezone (as Frappe stores it), and an aware one keeps its offset. A value of another type raises `TypeError`, and a string that cannot be parsed raises `ValueError`.

**Token spend and refresh count.** Session counters change through atomic SQL increments with savepoint isolation. Every queued provider attempt settles its reported tokens once, with its answer and durable outcome. There is no worker-local spend marker: `suggest_fix` and `humanize_steps` return usage to their caller. They attribute Error Logs only to the explicit session reference.

Missing usage stays unknown, never a known zero. The journal records incomplete attempts and keeps the known tokens of interrupted or unusable replies. If a counter statement fails, Optimus logs it, and the durable attempt stays the source for reconciliation. A conflict of the whole transaction retries the short write, never the provider call. A normal save of the Session keeps the counters stored in SQL.

**Refresh and the database.** The API commits a SQL reservation and returns queued progress. One accepted user refresh or resume increments the refresh count. An attach to a run, a refusal and a completion do not. A lock on the session first and the unique active reservation make concurrent clicks run one after the other. Each attempt commits its send intent before HTTP, and its answer, usage and outcome after.

No SQL lock stays held across a provider call. Settlement retries SQL conflicts at most three times, and reads the attempt back after an ambiguous commit. Saved answers survive cancellation, report failures and later worker failures. Line profiling uses the same parent lock and changes the parent at admission, which fences older PostgreSQL snapshots. See [background refresh operations](AI-REFRESH.md).

**Analyze.** Analyze does not call the AI provider. After it saves the profile and the report as Ready, it only admits a background AI run (`analyze.queue_analyze_time_ai`). Each provider call of the run uses the configured request timeout, or less when the run has less time left.

The analyze job touches the single-flight flag (the Redis key that does not let two analyses run at once). It renews the flag only while it still holds it, so it never takes over the flag of another session. The flag lives for 300 seconds. Every check reads the flag from Redis, not from the `frappe.local.cache` of the job. That cache lives for the whole RQ job, so a cached holder goes stale.

Analyze takes the flag only when it is free, with one atomic `SET NX EX`. A heartbeat renews it with `EXPIRE`. A session that already held the flag starts only if that renewal confirms that it still holds it. A run releases the flag only while Redis still names it the holder. A heartbeat that fails, or that finds the flag of another session, writes one `optimus` log line per run at ERROR level. The note of the janitor on a stuck Analyzing session names a lapsed analyze heartbeat as a possible cause.

### 5.3 Request failures and retries

Optimus classifies failures of authentication, missing endpoint or model, exhausted quota, rate limit, context, configuration, server, transport, timeout and malformed response separately. Section 5.2 lists the kinds and which ones are fatal. The runbook table in section 6.5 says what to do for each.

Optimus recognizes a context-limit rejection from the text of OpenAI, Anthropic, Moonshot, llama.cpp and vLLM replies. It also uses the `context_length_exceeded` or `exceed_context_size_error` code of the provider. The `exceeded_current_quota_error` of Moonshot (a spent balance or a suspended account) is a quota failure, not a rate limit.

A validation rejection (HTTP 400 or 422) can lead to one of these changes:

- Optimus removes `temperature` when the reply names it.
- Optimus replaces `max_tokens` with `max_completion_tokens` when the reply says that `max_tokens` itself is not supported. It does the same for the `unsupported_parameter` code with a reply that names `max_tokens`. It does not retry a value error such as "max_tokens is too large".

Each change happens at most once. There are at most three validation attempts for this parameter adaptation, and each one can follow the permitted redirects. A guardrail re-ask starts from the parameters that the first call ended with, so it does not repeat a rejected request. Optimus remembers nothing from one suggestion to the next. Context-limit and quota failures never use this path. Optimus does not retry network failures automatically.

Parameter retries and permitted redirects use the rest of the request budget. Each connection attempt has a limit of 10 seconds, or the rest of the budget when that is shorter. The read timeout uses the rest of the budget. The read timeout of the HTTP library measures socket inactivity, not a strict overall wall-clock limit, so limits of the background worker are still necessary. A guardrail repair request also uses the rest of the completion budget.

Reasoning models keep the same output cap, which depends on the provider. Optimus removes inline thinking blocks only at the start of the reply (at most three). Unfinished thinking is an unusable response. Reported tokens stay attached to a failure after a billed response, a validation failure included.

**The Error Log row of a failed call.** Every Error Log row that the AI writes has a title that starts with `optimus ai`. Search the Error Log for `optimus ai` to see them all. The titles are:

- `optimus ai_fix`: provider or protocol failures of a call outside a background run (for example Test AI connection). The row has the call metadata, and a session reference only when the caller gives one. A background run records its failures under `optimus ai refresh item`.
- `optimus ai spend` and `optimus ai refresh count`: counter writes and their reconciliation outcomes.
- `optimus ai recording cache read`, `optimus ai load recordings bundle` and `optimus ai line profiling context`: grounding or recording data that is not available.
- `optimus ai refresh admission followup`, `optimus ai admission after analyze`, `optimus ai refresh admission` and `optimus ai refresh status`: failures of automatic admission, manual admission and status reads.
- `optimus ai refresh prepare`, `optimus ai refresh worker`, `optimus ai refresh cleanup`, `optimus ai refresh item`, `optimus ai refresh result storage`, `optimus ai refresh enqueue`, `optimus ai refresh worker availability`, `optimus ai refresh recovery`, `optimus ai refresh release`, `optimus ai refresh selection`, `optimus ai refresh evidence`, `optimus ai refresh discarded`, `optimus ai refresh duplicate blocked`, `optimus ai refresh uncertain` and `optimus ai refresh ended`: worker transitions, calls, settlement and recovery. See [the engine runbook](AI-REFRESH.md) for each outcome and its action.
- `optimus ai refresh report`, `optimus ai regenerate report` and `optimus ai line profiling report`: the replacement of a report failed. Saved results stay. Reload the session and use Regenerate Reports. After a lost commit acknowledgement, the new attachment can already exist.
- `optimus ai recording cleanup`, `optimus ai empty recording cleanup`, `optimus ai ready progress`, `optimus ai ready notification`, `optimus ai line profiling postprocess` and `optimus ai line profiling input cleanup`: independent failures of cleanup and notification after durable profiling results.
- `optimus ai recording tree read`, `optimus ai recording sidecar read`, `optimus ai recording lock events read`, `optimus ai recording tree load`, `optimus ai save recording File`, `optimus ai persist recordings` and `optimus ai analyze`: failures of recording verification, snapshot storage and analysis.
- `optimus ai auto-arm line profiling`, `optimus ai line profiling admission cleanup` and `optimus ai line profiling capture recovery`: failures of the optional capture admission or recovery.
- `optimus ai line profiling worker availability`, `optimus ai line profiling enqueue`, `optimus ai line profiling worker`, `optimus ai line profiling recovery` and `optimus ai line profiling queue recovery`: failures of durable line profiling dispatch, execution and recovery. Retry analysis only for a failed generation. A pending report needs a render, not a repeated analysis.

A failure row opens with the lines that tell you what to do, then the technical detail:

- `kind=` is the failure kind (section 5.2). `fatal=` says whether the next call fails in the same way until you act (`fatal=True`), or the failure is about this call (`fatal=False`). `hint=` is one fixed sentence for the kind. The table in section 6.5 gives the full action.
- `tokens=` appears when the provider still billed the failed call (the provider answered, and the reply was then unusable). Optimus adds these tokens to the AI Tokens Spent of the session.
- Only an `optimus ai_fix` row (a request that failed) has `provider=`, `where=`, `status=` and, when the provider sent a code, `provider_error=`. It never has the reply body, the prompt or the key.
- Only an `optimus ai_fix` row, for a call that went through the parameter retries, has `attempts=` and `dropped=`. They give the number of requests (1 to 3) and the changed parameters (`temperature` removed, `max_tokens` renamed to `max_completion_tokens`, or `none`). A model that needs a changed parameter on every call shows `attempts=2` or `3` and takes that many times as long per call. A call that succeeds after a change writes no row, so there the change shows only as latency. A call whose reply arrived and was then unusable also writes only the row of the step (`optimus ai refresh item`), with no request lines.

Regenerate Reports renders stored data and saved AI suggestions. It does not call the AI provider and does not run the analyzer again. Refresh AI suggestions (available when AI is enabled and the session is Ready) is the action for new AI answers. The Regenerate Reports confirmation points at it only then.

Both report regeneration and step humanization can load the saved recording JSON without deserialization of its Python trees or sidecars. AI work runs in background jobs, not inside analysis. Manual refresh is asynchronous.

**Line profiling and AI suggestions.** A line-profile run adds Hot Line findings to the session, then renders the report again from stored data. After normal completion saves the results and attempts the report update, it queues missing finding suggestions, when enabled. It uses the same automatic admission as after profiling. Manual Refresh AI suggestions can also fill them in. A duplicate delivery and a hard timeout do not repeat that admission.

Sometimes the render fails or an interrupt stops it, or the job fails after it saved the run (an error before the render started). Then the run stays Ready with the warning "The report re-render did not finish. Use Regenerate Reports on this session to refresh it.". The failure is in the Error Log under `optimus ai line profiling report`.

---

## 6. Keep data on-box: local-LLM recipes

To keep the finding context fully on your bench host, run an OpenAI-compatible server locally and point Optimus at it. No external network call leaves your machine. These are three stacks that work.

### 6.1 Ollama

```bash
# Pull a code-aware model. 8B fits on a 12 GB GPU; for 16 GB+ use 14B+.
ollama pull qwen2.5-coder:7b   # or llama3.1:8b, deepseek-coder-v2:16b

# Start the daemon (defaults to 127.0.0.1:11434).
ollama serve
```

Optimus Settings → AI:

- Provider: `OpenAI-compatible`
- Base URL: `http://localhost:11434/v1`
- Model: `qwen2.5-coder:7b` (the exact tag that you pulled)
- API Key: leave blank
- Context window (tokens): leave 0 for the 4,096-token budget of Optimus. Check the effective window of your server. For better answers, start Ollama with a larger window (`OLLAMA_CONTEXT_LENGTH=8192 ollama serve`, or `PARAMETER num_ctx 8192` in a Modelfile). Then enter the same number here. The OpenAI endpoint of Ollama cannot change the window per request.
- `ai_request_timeout_seconds`: `180` (a cold start of the first token can exceed 60s)

The first call after a restart pays the cost of the model load (often 5–30s on CPU; <1s on a warm GPU). Later calls are fast.

### 6.2 LM Studio

Open LM Studio, load a model, go to the **Local Server** tab and click **Start Server**. It listens on `http://localhost:1234/v1` by default.

Optimus Settings → AI:

- Provider: `OpenAI-compatible`
- Base URL: `http://localhost:1234/v1`
- Model: the model identifier that LM Studio shows (often a path-style name like `bartowski/Qwen2.5-Coder-7B-Instruct-GGUF`)
- API Key: leave blank
- `ai_request_timeout_seconds`: `180`

### 6.3 vLLM

```bash
# Production-grade local serving. Requires a GPU.
vllm serve Qwen/Qwen2.5-Coder-7B-Instruct \
    --host 127.0.0.1 --port 8000
```

Optimus Settings → AI:

- Provider: `OpenAI-compatible`
- Base URL: `http://localhost:8000/v1`
- Model: `Qwen/Qwen2.5-Coder-7B-Instruct`
- API Key: leave blank
- `ai_request_timeout_seconds`: `120` (vLLM is the fastest of the three when warm)

The command opens the server on this host only. For access from a different host, start vLLM with `--api-key` and put the same key in **API Key**. Use HTTPS, because Optimus does not send a key over plain HTTP to a different host.

### 6.4 Picking a starting timeout

| Stack | Cold start (no GPU) | Cold start (GPU) | Warm call |
|---|---|---|---|
| Ollama (7-8B) | 10–30s | 1–3s | 1–5s |
| LM Studio (7B) | 5–20s | 1–2s | 1–4s |
| vLLM (7B) | n/a (GPU only) | <1s | <1s |

The default `ai_request_timeout_seconds = 60` is fine for hosted providers (Anthropic and OpenAI usually answer in 2–10s). For local stacks, **start at 180**. Lower it after you measure the P99 of your warm calls. Optimus clamps the setting to `[10, 600]` seconds.

---

### Request failures and retries

Optimus classifies failures of authentication, missing endpoint or model, exhausted quota, rate limit, context or configuration, server, transport, timeout and malformed response separately. Error Logs keep the status and validated error codes, never the response body of the provider. A validation rejection (HTTP 400 or 422) can lead Optimus to remove `temperature` or to replace `max_tokens` with `max_completion_tokens`, each at most once. There are at most three validation attempts for this parameter adaptation, and each one can follow the permitted redirects. Context-limit and quota failures never use it. Optimus does not retry network failures automatically.

For the request budget and the time limits of retries, redirects and guardrail repair requests, see [5.3 Request failures and retries](#53-request-failures-and-retries).

Reasoning models keep the same output cap, which depends on the provider. Optimus removes inline thinking blocks at the start of the reply, and unfinished thinking is an unusable response. Reported tokens stay attached to a failure after a billed response, a validation failure included.

Regenerate Reports renders stored data and saved AI suggestions without a call to the provider. Refresh AI suggestions is the action for new AI answers. Both report regeneration and step humanization can load the saved recording JSON without deserialization of its Python trees or sidecars. Optimus queues optional AI only after it saves the profiling result.

Manual refresh is asynchronous. By default, it selects missing, incomplete and outdated suggestions, and it shows its capped selection before admission. A worker that listens on the AI queue is necessary (`optimus_ai_queue`, default `long`). Execution does not need the scheduler. The scheduler only makes the recovery of lost work faster. See [background refresh operations](AI-REFRESH.md) for deployment, cancellation, uncertain usage, resume limits, report recovery and changes to the API response.

### 6.4a Subscription mode (local Codex CLI)

You can use the Codex CLI that is signed in with ChatGPT on the bench machine instead of an API key. This is only for developer benches.

1. Install the `codex` CLI for the bench user. Then sign in with it in your own terminal, as usual:

```bash
codex login
```

Choose "Sign in with ChatGPT". Optimus refuses an API-key login. Optimus uses that same login from `~/.codex`. It keeps no token of its own and never logs in for you. It gives the codex child a scratch `HOME`, so `~/.ssh`, `~/.aws` and `~/.config` are not exposed through `HOME` or a relative path. A read-only agent can still read any file that the bench user can read by absolute path.

Optimus always uses the `~/.codex` of the bench user. It ignores a `CODEX_HOME` that you export in your terminal or service. The `HOME` of the worker can differ from the `HOME` of your shell. To check it, run `sudo -u <bench user> sh -c 'echo $HOME'` or read the service unit of the worker. The Connect button and the "not signed in" message only check your login and tell you to run `codex login`.

Optimus reads the file-based sign-in (`auth.json`) that codex keeps. If your codex keeps credentials in the OS keyring instead, set its file-based credential store before you sign in. If an earlier version kept a separate sign-in in `sites/<site>/private/optimus-codex`, the next migrate removes that folder. If you had no terminal login, sign in again with `codex login`.

2. Enable the site flags. Then restart the bench (or run `bench clear-cache`), so that the workers that run see them:

```bash
bench --site <site> set-config developer_mode 1
bench --site <site> set-config optimus_allow_subscription_cli 1
```

3. In Optimus Settings > AI, set Connection to "Subscription (local CLI)", save and click Connect. Connect only checks the CLI and the sign-in. It never logs in, and it shows when it last checked.

What to know:

- The prompt leaves the host: Codex sends it to OpenAI. Section 2 applies as for an API call.
- Each call runs `codex exec` read-only, with the file, command and browser tools turned off. Optimus does not run the calls one after the other. The codex CLI refreshes its own sign-in in place in your `~/.codex`, and Optimus retries a lost refresh race once. Your own terminal codex shares that login. So a run can rarely sign your terminal session out (sign in again with `codex login`), and Optimus cannot lock your terminal.
- A bulk refresh uses your own ChatGPT plan and can use it up for a while, which also stops your own terminal codex. In this mode, every run that processes findings in bulk has a cap of 10 findings. This includes manual refresh, Regenerate all and the automatic run after analyze. This applies whatever **Maximum findings per AI refresh** or **Max auto-suggested findings per session** says. Optimus clamps a larger value and 0 to 10. When the run hits the usage limit of the plan, it stops cleanly.
- `~/.codex` holds more than the sign-in: `config.toml` (which can carry MCP server tokens), `sessions/` and `history.jsonl`. The read-only agent can read all of it by absolute path if a prompt injection gets past the tool list.
- Your skills stay out of the prompt. Optimus passes `-c skills.include_instructions=false`, because codex otherwise lists every skill in `~/.codex/skills` (name and description) in the model input, even with `--ignore-user-config`. You CANNOT remove a global `~/.codex/AGENTS.md`: no codex flag turns it off (checked on codex 0.166). So codex sends its text to OpenAI with every prompt, and it can show up in a stored suggestion or the shared report. Keep private text out of it on a bench that uses this mode. See SECURITY.md.
- A call can take longer than 60 seconds. Raise `ai_request_timeout_seconds` (180 is a good start). The check of the CLI uses the same limit.
- If Optimus cannot read `codex features list`, it refuses the call with "refused for safety". Check that the command works for the bench user.
- This mode does not use the guardrail re-ask, because the CLI takes one flat prompt.
- Optimus is tested with codex 0.164 to 0.165. See SECURITY.md for the residual risks (denylist of tools, pattern-based output scrub).
- A killed worker: on Linux, the kernel stops the codex child with the worker (`PR_SET_PDEATHSIG`). The signal reaches only the direct child, and other platforms do not have it. Optimus logs an abandoned run (timeout, interrupt) as `exec_abandoned` and sweeps stale scratch folders (logged as `stale_sandbox_removed`). If the next call says that the session expired, run `codex login` in your terminal again.

### 6.4b Subscription mode (local Claude CLI)

This is the second subscription backend. In Optimus Settings > AI, set Connection to "Subscription (local CLI)" and Subscription CLI to "Claude CLI". It is for your own personal use on your own developer machine only. The terms of Anthropic restrict automated use of a consumer Claude subscription. So never use it on a shared or customer bench (use Connection = API Key there).

1. Install `claude` for the bench user. Use the native installer, or the npm package `@anthropic-ai/claude-code` whose `bin/claude.exe` is what the `claude` link points at. Then run `claude` in your own terminal and sign in with a Claude subscription account. Optimus uses that same login from `~/.claude`.

    It keeps no token of its own and never logs in for you. It ignores a `CLAUDE_CONFIG_DIR` that you export in your terminal or service. The `HOME` of the worker can differ from the `HOME` of your shell.

2. Set the two site flags as in 6.4a. Restart the bench (or run `bench clear-cache`). Then save the settings and click Connect. Connect runs `claude auth status` only. It connects for a Claude subscription login, and refuses an API-key login ("use Connection = API Key"). Optimus shows and logs no email, organisation or plan.

What to know (the bullets of 6.4a apply unless they name Codex):

- The prompt leaves the host: Claude sends it to Anthropic. Section 2 applies as for an API call.
- Each call runs `claude -p --output-format json --tools "" --strict-mcp-config --safe-mode --restricted --no-session-persistence --permission-prompts none` with the prompt on stdin. There is no tool, MCP server, CLAUDE.md, skill, plugin or hook (`--safe-mode`, so your skills and a global `~/.claude/CLAUDE.md` do not reach the model). `--restricted` makes Claude ignore your settings files, and Claude writes no session transcript.
- Optimus passes no `--model`, so the default model of Claude answers. To choose a model, set `optimus_claude_cli_model` in the site config to an alias such as `sonnet`. You can add a context suffix, such as `sonnet[1m]`. Restart the bench workers (or run `bench clear-cache`) after you change it, as for the two site flags. Optimus ignores a value that is not a plain model name, and the default model answers. So watch for `claude cli: model_alias_ignored` in `logs/optimus.log` (it never prints the value).
- There is no token usage report (a subscription is not billed by token), no features probe and no guardrail re-ask.
- Claude reports an error inside its JSON result, often with exit code 0. Optimus reads the HTTP status first, then the terminal reason, then the message text, and never shows a failure as a fix. These are the kinds:
    - "Not signed in" or expired (401, 403) is `auth`.
    - A usage, credit or spend limit, an exhausted plan or a billing problem is `quota`. It is fatal: a bulk run stops. A bulk run has a cap of 10 findings.
    - A 429 whose text does not say so is a per-minute `rate_limited` (not fatal).
    - A 413 or "prompt too long" is `context`, and a refusal is `refused`. Both fail only that one prompt, and the bulk goes on.
    - An unknown model is `not_found`. A plain rejected request is `config`. An overloaded or unreachable Claude is `transport`.
    - A reply that did not end normally (an aborted stream or tool run, a hook stop) is a `bad_response`, never a suggestion. Optimus keeps a reply that ran into the context window and marks it cut off.
    - A reply that is not valid JSON or has no `result` text is a `bad_response` too.
- Your login is shared with your own terminal claude. Claude takes its own cross-process lock around the token refresh. So Claude, not Optimus, handles a clash with your terminal, and a run that still loses is a failed call. If you are signed out, run `claude` and sign in again. Unlike Codex, there is no automatic retry of a lost refresh.
- The 6.4a bullet about file reads by absolute path is about Codex. For Claude, there is no tool at all (`--tools ""`). Also, `--restricted` confines the built-in file tools to the working directory, which is a scratch folder.
- The CLI still updates its own state in `~/.claude`: `.claude.json` (the global config, a file separate from `.credentials.json`), `sessions/`, backups, the plugin store and `history.jsonl`. `--no-session-persistence` writes no transcript. Two things are not verified, because each check needs a billed call. The first is that `history.jsonl` and `sessions/` stay untouched. The second is that the subscription login survives `--safe-mode --restricted` end to end. See SECURITY.md.
- Admin-managed (policy) settings such as `/etc/claude-code/managed-settings.json` still apply under `--safe-mode` and `--restricted`. Optimus cannot override them.
- Linux only. The login is the plaintext `~/.claude/.credentials.json`. On macOS, Claude keeps it in the Keychain. A lookup from the scratch `HOME` is not tested and can read as signed out. Connect warns when the installed claude is outside 2.1.312 to 2.1.316, the versions on which the isolation was checked.
- Optimus sets the telemetry switches (`DISABLE_TELEMETRY` and the other two) on every child, but it is not proven that they take effect.
- Log lines use the prefix `claude cli:`. A failed run logs one `exec_failed` line. It holds the error kind (`label=`) and the specific cause (`detail=`, for example `usage_limit` or `rate_limited`). It also holds the HTTP `status=`, a `terminal=` reason from a fixed list, the version and the exit code. It never carries the result text, the account or any part of the prompt.

### 6.5 Troubleshooting

- **Connect says "not signed in" although `codex login status` works in your terminal.** Optimus checks the `~/.codex` of the bench user and ignores a `CODEX_HOME` set in your terminal. The worker can also run with a different `HOME` or user than your shell. Run `codex login` as the user that runs the bench workers, or give them the same `HOME`.

    If `~/.codex` does not exist, the check says "not signed in" and does not start codex. The `optimus` log then gets `codex cli: signed_out label=codex_dir_missing` (or `codex_dir_present` when codex itself reports the sign-out). If the worker has no `HOME` at all, Connect says that the bench user has no home directory.

- **"The model's context window (N tokens) is too small for the Optimus prompt."** The window cannot hold the system prompt plus a minimal answer. The minimum is about 3,030 tokens for a fix suggestion and 2,168 for the Steps to Reproduce rewrite. Raise the window of the server and the Context window (tokens) setting together.
- **A suggestion ends with "the model saw only part of the prompt".** The server reported far fewer prompt tokens than Optimus sent. Ollama does this when its real `num_ctx` is smaller than the prompt (it drops tokens silently). Set `OLLAMA_CONTEXT_LENGTH` (or `num_ctx`) and the Context window (tokens) setting to the same value.
- **"the suggested code was removed because it was cut off at the output limit".** The stored answer is incomplete. To get a fresh answer and keep the completed ones, use **Refresh AI suggestions**. Do not select the replacement of current suggestions.

  Optimus cannot reconstruct partial code that an older version discarded. It keeps received text privately. No automatic paid continuation occurs.
- **"the suggested code was removed because it broke these Frappe rules: ..."** The code of the model broke a block rule that it was told about, and the one follow-up turn did not fix it. The note quotes each rule (the first two, then "And N more"; section 4.1 lists them all). Review the diagnosis and treat the fix as a direction.
- **"change the suggested code before you apply it: ..."** Optimus keeps the code, but it breaks a convention that the profiler only advises on (for example a dynamic import). Apply the listed changes when you copy the code.
- **"The prompt did not fit the model's context window."** One prompt was too large for the window. Optimus refused it before it sent it, or the provider rejected it (its reply follows the message). On your own model server, raise its window and the Context window (tokens) setting together. On a hosted provider, choose a model with a larger window. This is a `context` failure: Optimus counts and logs it, it is not fatal, and Optimus still asks about the other findings.

**Error Log rows from the AI: what `kind=` means and what to do.** An Error Log row for a failed AI call opens with `kind=`, `fatal=` and `hint=` (section 5.3). The row says `fatal=True` when the next call fails in the same way until you act, so a run that stops early stops on these. Otherwise it says `fatal=False`.

`not_eligible` is a skip, not an error, and writes no row. Sometimes Optimus cannot know the outcome of a call (for example a read timeout or an HTTP 502 or 504). The row is then `optimus ai refresh uncertain` and has no `kind=` line.

| `kind=` | `fatal=` | Symptom | What to do |
| --- | --- | --- | --- |
| `kind=config` | True | Optimus Settings cannot serve any AI call: AI is off, no Model, key or Base URL, an unknown provider, or a context window too small for any Optimus prompt. | Open Optimus Settings > AI Fix Suggestions, fix the setting that the message names, then run AI > Refresh AI suggestions. |
| `kind=auth` | True | The provider refused the API key (HTTP 401, or a 403 that is not a moderation refusal). | Replace the key in Optimus Settings with one that belongs to the selected provider. Every call fails until you do. |
| `kind=quota` | True | The account has no credit or quota left (HTTP 402; an error code such as `insufficient_quota`, `billing_not_active` or Moonshot's `exceeded_current_quota_error`; or HTTP 400 with "credit balance is too low"). | Add credit or raise the limit at the provider, then Refresh AI suggestions. |
| `kind=not_found` | True | The Model or the Base URL does not exist at the provider (HTTP 404). | Check the Model name and the Base URL in Optimus Settings. For Azure, the Model is the deployment name. |
| `kind=context` | False | One prompt did not fit the context window of the model. Optimus refused it before it sent it, or the provider rejected it. Optimus still asks about the other findings. | Hosted provider: choose a Model with a larger window. Your own model server: raise its window (Ollama: `OLLAMA_CONTEXT_LENGTH` or `num_ctx`) and the Context window (tokens) setting together. |
| `kind=refused` | False | The content moderation of the provider refused this one prompt (a 400 or 403 whose reply says that the input was flagged, or Azure's `content_filter`). | You do not need to change the settings. The finding gets no AI suggestion. If the problem continues, add its type to Excluded finding types. |
| `kind=rate_limited` | False | The provider throttles requests (HTTP 429 for request or token rate). | Wait a few minutes and Refresh AI suggestions again. It picks up the findings that are still missing. |
| `kind=server` | False | The provider had a server error (HTTP 5xx, or 529 overloaded). | Try again in a few minutes. |
| `kind=bad_request` | False | The provider rejected the request (for example HTTP 400 or 422) for a reason that is not context, quota or moderation, after the parameter retries. | Check the Model and the Base URL. On an `optimus ai_fix` row, `attempts=` and `dropped=` show what Optimus already tried. |
| `kind=transport` | False | Optimus could not reach the provider: DNS, refused connection, TLS, or a connect timeout that had the full 10 seconds (the cap on a connect). | Check the network, proxy and Base URL from the server that runs the worker. |
| `kind=timeout` | False | The provider did not answer within the request timeout, or the request used it up during the connect. | Raise Request timeout (seconds) under Optimus Settings > AI Fix Suggestions > Privacy & Operations (section 6.4 suggests values), or try again. |
| `kind=bad_response` | False | The provider answered, but the reply is unusable: not JSON, no text, only reasoning, or a redirect instead of a reply. `tokens=` shows the billed tokens. | A redirect: set the Base URL to the final URL it redirects to. Otherwise, try again, use a non-reasoning model and check that the Base URL is the API address of the provider. |
| `kind=internal` | False | An unexpected error in Optimus during the send of the request or the process of the reply. The row lists `file:line:function` frames, never what the error said. | Send the row (it holds no reply text and no key) to the Optimus maintainers. |
| `kind=unknown` | False | A failure that no rule classified. | Read the message in the row and the provider reply that it quotes. |

The signals below come from index advice, the Hot Line gate and Refresh AI suggestions. The `optimus` lines are in `logs/optimus.log`. Optimus writes them at ERROR level because the production loggers of Frappe drop anything lower. Each one says why in one place, so you can answer without a debugger:

| Signal | What it means | What to do |
| --- | --- | --- |
| The report says "Optimus could not build index advice" and `logs/optimus.log` has `optimus: index advice failed for N finding(s) or table(s) in one render (<finding type or table>: <ErrorType>, ...)` (`in one export` for the JSON export) | The index advisor raised for those findings or tables. It gave no verdict on the index, and nothing else in the report is affected. | Check the query with EXPLAIN yourself. If the problem continues, send that log line (it carries no query text or values) to the Optimus maintainers. |
| The report says "Optimus could not read the details" of a table, with `optimus: evidence read failed for <table>: <ErrorType>` in the log | Optimus raised while it read the columns and indexes of that table (a database error, for example). Or the index list came back empty (`EmptyIndexList`). Every DocType table has a primary key, so an empty list means a failed read. This is not the same as a table with no DocType on this site. | Check that the database is reachable and the table readable, then regenerate the report. |
| Error Log title `ensure_indexes: <index> was not created (<ErrorType>) on <DocType>` | The generated `ensure_indexes()` hook tried to create that index and the database refused. The hook rolled back that one entry and went on with the others. | Read the error of the row, fix the cause (permissions, a duplicate or too-wide key) and run `bench migrate` again. |
| Error Log title `ensure_indexes: <index> was not created (OperationalError)` with error 1205 (lock wait timeout), or a line `optimus_indexes: ensure_indexes: <index> was not created (<ErrorType>) on <DocType>; the Error Log row could not be written either` in the `bench migrate` output | The index build waited the full 300 s for a table lock (a busy table) and gave up. The printed line means that the Error Log write failed too, so the console is the only record. | Run `bench migrate` again in a quiet window (no traffic on that table). |
| Error Log title `ensure_indexes: <index> skipped on <db> (the entry is for <other db>) on <DocType>` | The entry has a stamp for the other database, so this site skips it by design. There is one row per entry. | Nothing to do on this site. |
| A Hot Line finding says "Optimus could not check this Hot Line" (`GATE_CHECK_FAILED_NOTE`), with `optimus: hot-line gate failed: <ErrorType>` in the log | The check that decides whether the AI can see the line raised, so Optimus did not send the line (fail closed). | Look at what the line calls and how often it runs. If the problem continues, send the log line to the Optimus maintainers. |
| AI refresh progress `failed` | The AI call failed, or Optimus could not save its answer. It kept the old suggestions. | Open the Error Log and search for titles that start with `optimus ai`. The title `optimus ai refresh item` covers a provider failure, and a failure while Optimus processed or saved the answer. The `kind=` and `hint=` of the row say what to do. See the `kind=` table above. |
| AI refresh Steps state `failed` | The rewrite of the Steps to Reproduce failed. Optimus kept the old steps. | Open the Error Log row `optimus ai refresh item`. Its message says what to do. |
| You click Refresh AI suggestions while a refresh of the same session is already active | Optimus attaches your click to the active run and shows its progress. It counts and bills nothing new. | Wait for it to finish, then reload the form. Optimus recovers expired work from the SQL lease and deadline. The form marks interrupted work and offers an explicit resume. |
| A Slow Background Job says it "names no source line" or "hot frame is in framework or library code". It can also say "could not check this Slow Background Job". The log then has `optimus: slow-job gate failed: <ErrorType>`. | The gate found nothing concrete to send, or it raised (fail closed). | Open the Line-Level Drilldown of the job. If the check failed repeatedly, send the log line to the Optimus maintainers. |
| AI refresh banner `gated` ("were not sent to the AI") | Those findings get the advice of Optimus, not an AI suggestion (a gated Hot Line, a Framework N+1, an old Redundant Call). The count does not include index findings. It includes findings that the report hides because their app is under Ignored Apps. | Nothing to fix. |
| AI refresh banner `excluded` ("left out: their type is listed") | The type of the finding is under Excluded finding types in Optimus Settings. | To let the AI see it, remove the type from that list (section 5.1). |
| A run stays in Analyzing or becomes Failed with "its analyze heartbeat lapsed" | The analyze job stopped the renewal of its single-flight flag (timeout, crash or a lost Redis key). The janitor then marked the run Failed. | Look for `optimus` heartbeat lines in `logs/optimus.log`. Then use Retry Analyze. |

## 7. Threat model

This design protects against these risks:

- **Accidental egress.** With `ai_enabled = OFF` (default), Optimus never builds a request body. No code path exfiltrates finding data.
- **Click-to-send.** With `ai_auto_suggest = OFF`, the LLM only sees a finding when the operator explicitly uses **Refresh AI suggestions**. Every send is then a deliberate action that you can attribute. Auto-suggest is on by default. So after you enable AI, a background run sends the top eligible findings after the session is Ready, unless you turn it off. The limit is `ai_auto_suggest_max` (default 5; 0 means all).
- **Category-level opt-out.** With `ai_excluded_finding_types`, you keep specific categories (e.g. Slow Query, where SQL structure flows) off the wire entirely.
- **Network residency.** The OpenAI-compatible provider plus a local LLM keeps everything on your host. You can verify with `tcpdump` / `lsof` / `netstat` that no outbound socket opens during an AI call.

This design does **not** protect against these risks:

- **A compromised LLM provider.** If you use Anthropic, OpenAI or a third party, your finding context depends on their log, retention and abuse-monitoring policies. Read the data-use policy of each provider.
- **Disk cache of the LLM client.** Local servers (Ollama, LM Studio, vLLM) can write requests to disk. This depends on their flags. Read their documents and turn off the logs if you are very careful.
- **Backups and audit logs.** Optimus stores the AI suggestion (the response text) in `Optimus Finding.llm_fix_json`, so your DB backups include it. If a fix suggestion paraphrases sensitive code or SQL, it is in those backups.
- **AI failure rows in the Error Log.** See below.

**The only writer.** `ai_fix.log_ai_failure` writes the failures of Optimus AI. It is the only function on the AI surface that writes an Error Log row. It writes one row per failure, linked to the Optimus Session.

`redaction.scrub_secrets` removes secrets from the explicit message. For an HTTP failure, the row names the provider, the call site, the status and the error code of the provider. Optimus writes `provider_error=` only for a code of lowercase words (letters joined by `_`, `.`, `:` or `-`, at most 64 characters). The row never holds the prompt, the reply body or the local variables of any frame.

**When the row cannot be written.** The same limits apply when Optimus cannot write this row and the caller logs the error instead. The row of the caller shows the status, the call site and `provider_error=` in place of the error message, which can quote the reply.

A row can be missing when its write failed. After a rollback, it can also be missing when Optimus could not check that it exists, queue it again or register the rollback callback. A hook after the insert can also fail (for example a broken Error Log notification). Then Optimus writes the row, and a caller that logs the same error again writes a second row.

In these cases, one line that names only the error type goes to the `optimus` log (`logs/optimus.log`). It uses error level, the lowest level that the Frappe loggers keep on a production site. These rows are in your backups like any other Error Log row.

**Frappe error snapshots.** The snapshots of Frappe itself still print frame locals. Frappe writes them for a server error, a background job that fails or times out, and any error in developer mode. These can include prompt text and a custom Base URL that was typed with credentials in it (see `SECURITY.md`).

**The mask hook.** An Error Log `before_insert` hook (`optimus.error_log_mask`) masks these as Frappe inserts a row:

- the stored key;
- the key shapes that `scrub_secrets` knows, so it also masks a rotated key in those forms. These include an `x-api-key: <key>` header line and a header value quoted in an "Invalid header value" error;
- the bare header value lines.

It masks every Error Log row from the AI code of Optimus and every row that holds the stored key. An AI row has an `optimus/ai_fix.py` or `frappe_profiler/ai_fix.py` frame in its error, title or metadata. This includes the rows that Frappe inserts from its deferred-insert queue in Redis. It stores every other row, of another app too, exactly as it was.

When a key is stored, the hook normally reads it once per Error Log insert. It reads no key on a site where none is stored. It cuts each text field of a row that it masks to 65536 characters. It never raises, except for an RQ job timeout, which still stops the job. It withholds a row from the AI code whenever it cannot mask it ("Optimus withheld this error text: it could not be masked. See logs/optimus.log for the reason.").

After an in-place upgrade, a process that still runs the previous release withholds a row from the AI code. It masks only the stored key in other rows, and only after it reads the new hooks.

**Profile runs.** While Optimus profiles a flow, it counts these reads as its own queries. The session results leave them out: the breakdowns per table and per action, the index suggestions, and the N+1 and slowest-query findings. The query count and query time also leave them out.

**Appended context.** Sometimes the caller logs an AI failure that the HTTP layer already logged. Optimus then appends its context (title and `k=v` lines, scrubbed) to the row that exists. The `residual` count of the scrub checks the stored key first, then known provider key shapes.

A count of 0 means that no current key and no known provider-shaped key stays in the rows that it reads. `SECURITY.md` ("API key handling" and "Known limitations") says when the hook takes effect after an upgrade. It also says why an image-based or rolling deployment must stop or replace every old process before the migrate.

An unexpected failure of the hook triggers one independent read of the stored key, with Frappe alone. The hook withholds a row that holds that key (JSON-escaped or repr-escaped forms included), even without an AI frame. It withholds a row from the AI code whenever it cannot mask it. Unrelated rows stay unchanged. It masks a quoted header value that was cut off before its end quote through the end of that line, keys that were rotated included.

---

## 8. For whoever receives a report

The HTML report of Optimus **does not** call any LLM at render time or open time. When the operator sends you a profile:

- The report is fully self-contained: no CDN and no remote fetch on open.
- AI fix suggestions, if any, are **baked into the report** when it renders after a background AI run. The HTML holds the suggestion text as static markup. A local open of the report never triggers an AI call.
- You do not need an API key or a configured provider to read the report. You need one only to **regenerate** suggestions on your own bench.

The JSON export (`optimus.api.export_session`) carries no raw DDL and no `ai_index`. Each index-family finding gains `index_advice` with these fields: `route`, `doctype`, `table`, `columns`, `index_name`, `text`, `code`, `unknown` and `sort_stays`. `unknown` means no verdict (Optimus could not tell, or the advisor failed). `sort_stays` applies to the code of a Filesort or Temporary Table finding. It is `"stays"` when the code leaves the sort or the temporary table in place. It is `"may stay"` when the code can leave it, and `""` otherwise.

The `technical_detail.fix_hint` of the finding is the same text that the report shows. When the advisor has no advice, Optimus keeps the stored hint and `index_advice` is null. The `recommended_index` of a table carries `requested_columns` (the columns that the analyzer asked for, before the advisor changed them). The permission check is unchanged.

So, if you worry that a profile shared with a third party leaks your code to their LLM provider: the profile itself does not. But AI suggestions in the report carry the same content that the LLM made. Review them before you share them, if they paraphrase sensitive logic.

---

## 9. Where the code lives

| Concern | File | Symbol |
|---|---|---|
| Index advice (findings and table cards) | `optimus/renderer/index_recipes.py`, `optimus/renderer/recipe_enrichment.py` | `advise`, `advise_finding`, `advise_table`, `ensure_indexes_code`, `make_evidence_lookup` |
| AI grounding and eligibility | `optimus/ai_grounding.py` | `grounding_window`, `loop_facts_from_tree`, `format_loop_facts`, `hot_line_gate` |
| Where-clause scan for index advice | `optimus/renderer/where_scan.py` | the WHERE-clause tokenizer that the advisor reads filters with |
| Index evidence (columns, types, indexes) | `optimus/renderer/index_evidence.py` | `TableEvidence`, `IndexEvidence` |
| The generated `optimus_indexes.py` text | `optimus/renderer/ensure_indexes_template.py` | `ensure_indexes_code`, `optimus_index_name` |
| Best-effort calls and job timeouts | `optimus/safe_call.py` | `best_effort`, `InterruptGuard` |
| Eligible-types frozenset | `optimus/ai_fix.py` | `AI_ELIGIBLE_FINDING_TYPES` |
| Provider matrix | `optimus/ai_fix.py` | `_PROVIDER_DEFAULTS` |
| Payload builders | `optimus/ai_fix.py` | `_build_fix_request`, `_build_steps_messages` |
| Prompt text | `optimus/ai_prompts.py` | `SYSTEM_PROMPT`, `FINDING_TYPE_HINTS`, `RULE_TEXT`, `PROMPT_VERSION` |
| Answer verification | `optimus/ai_guardrails.py` | `verify_fix`, `reask_message`, `apply_fallback` |
| Context budget | `optimus/ai_budget.py` | `user_char_budget`, `data_block`, `assemble`, `reask_fits` |
| HTTP layer | `optimus/ai_fix.py` | `_http_post` |
| API key on the request (masked `repr`; the key never enters a header dict of Optimus's) | `optimus/ai_fix.py` | `_ApiKeyAuth` |
| AI failure rows (the only Error Log writer on the AI surface) | `optimus/ai_fix.py` | `log_ai_failure` |
| The secret scrub of log text | `optimus/redaction.py` | `scrub_secrets` |
| Removal of keys from old Error Log rows | `optimus/maintenance.py` | `scrub_error_log_secrets`, `purge_ai_error_logs` |
| The key mask for Error Log rows when Frappe inserts them | `optimus/error_log_mask.py` | `mask_error_log` (the Error Log `before_insert` hook) |
| Per-type exclusion gate | `optimus/ai_fix.py` | `is_finding_type_excluded` |
| On-demand entry points | `optimus/api.py` | `refill_ai_suggestions` (the "Refresh AI suggestions" button), `test_ai_connection` (Optimus Settings), `ai_capabilities` (which AI buttons the form shows) |
| Auto-suggest entry point | `optimus/analyze.py` | `queue_analyze_time_ai` |
| Background run engine | `optimus/ai_jobs.py` | `start_refresh`, `run_ai_refresh_slice` |
| Settings dataclass | `optimus/settings.py` | `OptimusConfig` |

---

## 10. Aerele Managed Provider (temporarily disabled)

**This provider is temporarily disabled.** The Provider list does not include `Aerele`, and `_PROVIDER_DEFAULTS` has no entry for it. A stored `Aerele` value fails with an "Unknown AI provider" error. It stays off until the Aerele billing and the managed LLM gateway are ready. The text below describes the design. You cannot follow these steps now.

`Aerele` is a hosted option for customers who do not want to bring their own Anthropic or OpenAI key. The customer buys a **fixed token pack** (e.g. "10,000 tokens for ₹X") up front. AI fix calls draw from that pack until it is used up, and then the customer buys another pack. There is no subscription, no monthly reset and no overage. When the pack runs out, Aerele refuses calls until the customer buys a new pack.

**On the Optimus side, the design is the same as for the Anthropic, OpenAI, Kimi and DeepSeek entries.** The operator picks `Aerele` as the provider and pastes the key that Aerele issued into **API Key**. Every call then goes to the Aerele URL. Optimus keeps no bookkeeping: no balance cache, no pre-call gate, no Refresh button, no daily sync. **Aerele's separate Frappe site does all token accounting and pack validation** (the URL in the provider matrix above). The bench is a dumb client.

### 10.1 Onboarding

1. Sign up at [aerele.in/optimus/signup](https://aerele.in/optimus/signup) and buy a token pack at [aerele.in/optimus/billing](https://aerele.in/optimus/billing).
2. In Optimus Settings ▸ AI Fix Suggestions:
    - Set **Provider** to `Aerele`.
    - Paste the issued key into **API Key**.
    - Save.

That is the whole integration. `ai_base_url` and `ai_model` use the Aerele defaults (`https://api.aerele.in/optimus/v1` and the upstream model that Aerele set up for the customer). Leave them blank unless Aerele tells you otherwise.

### 10.2 Where the token pack lives

The customer manages the pack fully on `aerele.in`: sign-ups, purchases, the display of the balance that is left and usage history. Optimus never sees, shows or caches that balance. The Aerele Frappe site validates each AI call on the server. A refusal for a used-up pack or a rate limit uses the usual 4xx path of `_http_post`. It carries the error text of the response body.

When a pack runs out, the next AI fix attempt fails with the Aerele message "pack exhausted purchase a new one" as an `AiFixError`. The operator then buys another pack on aerele.in. The same API key draws from the new pack automatically, with no change in Optimus.

### 10.3 What additionally leaves the host

Compared with the data inventory in § 2, `Aerele` sends these items:

- The Aerele API key of the customer as `Authorization: Bearer <key>` on every call to `api.aerele.in`.
- The same OpenAI-shaped finding and Steps payload as in sections 2.1 and 2.2.
- A `metadata` object with the session UUID, the session name and the finding type (`_session_call_metadata`). No other provider receives this.

These items are **NOT** sent (the same as § 3):

- The `encryption_key` of the bench, or any other site secret beyond the Aerele key itself.
- Recording UUIDs, schema, or DocType names beyond what the payload of the finding already includes.
- Heartbeat, pack-status or usage-count calls. Aerele tracks consumption from the actual `/chat/completions` traffic. The bench never calls out for anything else.

### Frappe API policy for saved suggestions (0.12.77)

The first prompt and the repair prompt prefer `frappe.db.get_value` for one value, `get_all`/`get_list` for rows, `frappe.db.count` for counts, and query builder for complex queries. `frappe.db` itself is a supported API namespace. A move of a raw SQL call or a change of its parameters does not exempt it from validation. Removed lines and unchanged diff context can still show SQL that was already there. Remove an unused read only when you know that it has no required side effects. A moved call must keep permissions, return shape, order, conditions and exception handling.

This is maintained, condensed Frappe guidance in the runtime prompt, not a dynamic load of external skills. Static checks enforce changed SQL calls, not general semantic equivalence, so suggestions still need review. The single repair request and the private retention of received answers apply unchanged.

Optimus checks saved answers locally against this SQL policy. Only affected answers become outdated and eligible for an explicit manual Refresh. The prompt version stays 4, so unrelated good answers stay current. Missing-only automatic runs do not retry these answers.

Regenerated reports withhold the affected code and show “Frappe API update needed”, and keep the original answer and usage in the saved finding. The check, the render and the open of the dialog make no provider requests. HTML that you downloaded before stays a snapshot. Regenerate reports to see the new status.


### Visible Frappe safety checks (v0.12.80)

Suggestion checks reject new or moved unfiltered deletes, literal-empty `set_value` selectors, truncation and visibly executed Query Builder writes without a `where`. A computed filter is unknown to this static check, so the check does not establish that it is safe. The Single DocType helper rule still governs `None` for `set_value`. It does not claim that `None` always updates every row.

A known `frappe.has_permission` call must keep its arguments, denial mode, immediate result-use category and visible execution conditions. A direct permission conditional also keeps its visible raise, return and throw branches. The checker does not track later uses of an assigned Boolean.

The checker rejects `throw=True` added to a Boolean check whose result was ignored, because it changes behavior. It also rejects a new check that does not throw and whose result is discarded. A verbatim move of a discarded check that was already there stays allowed. An enforced check cannot move outside a visible loop or conditional or exception boundary.

Take one literal SQL SELECT that the answer replaces with one ORM read, assigned to the same result variable, in the same function and table. The checker rejects a lost or changed literal LIMIT or OFFSET, and a missing or empty explicit ORDER BY. This is not general SQL equivalence: filters, joins, field shape, arbitrary aliases, runtime values and hidden control flow still need review. Sensitive permission fragments that the checker cannot parse fail closed.

A cheaper read that replaces a read inside the same visible loop gets an advisory that database work per row remains. Its code stays available, and the warning does not trigger a paid repair. Batch, cached and simple per-key memoized replacements are exempt. Hidden loops and opaque helpers stay outside this check.

The same checks that block, which Optimus can reconstruct, classify saved Fix code locally. An affected answer shows “Safety review needed”, keeps the diagnosis and withholds the code and the obsolete rationale. Raw-SQL answers keep “Frappe API update needed”. The original response text and usage stay in the private saved finding.

The prompt version stays 4, and unrelated good answers stay current. Manual Refresh can replace affected answers after the usual cost confirmation. Automatic missing-only runs and report regeneration do not retry them. Old HTML files stay snapshots.

Permission or paired SQL changes given as full replacement code need a grounded diff at generation, so that before and after evidence exists. Optimus does not classify stored permission bodies that are not a diff as behavior changes after the fact. A parser failure withholds code and does not break the report. A repaired fragment carries an unverified-structure note. A dynamic expansion of permission arguments needs explicit arguments. The checks are static and do not prove the data flow of an assigned result, arbitrary control flow or all Frappe conventions.

The static alias analysis limits logical resolution to 100 nested hops, 10,000 resolution visits and 128 candidate identities per lookup. These are in addition to the limits of 4,000 AST nodes and 100 levels. Each identity has a limit of 1,024 characters. Each resolver allocates at most 1,048,576 characters by identity extension.

Deep or branched aliases that exceed these limits get `unverified-safety`. Optimus withholds their code and the report render does not crash. These checks run no suggested code and make no provider requests.

Optimus records preparation failures as unsent skips (`optimus ai refresh prepare`), with zero tokens and complete usage. They do not use the cap of provider calls and do not trip the breaker, so later findings and Steps can continue. Shared SQL failures keep the recovery behaviour of the worker.

Optimus applies the current committed `sensitive_sql_columns` rules to raw SQL at the input boundary. If it cannot read those rules, or the redaction of sensitive literals fails, it omits the query. The Error Log mask covers Authorization without a scheme and oversized quoted header values. When Optimus cannot scrub an AI record, it withholds its error, title and metadata together.

Line profiling needs a worker on the long queue. A stopped capture with no worker available gets Failed, and it uses no analysis attempt. Start a worker and retry while the captured input is still available. A late concurrent flush asks for a retry.

Input that is really missing or corrupt still asks for a new pass. An idle Session form stops the AI status polls. Active and unknown runs continue the recovery polls.


### Recording snapshots and recovery

Analysis commits a private JSON recording File and its Session binding before it deletes the Recorder input from Redis. A missing recording, or an encode, File or commit failure, marks the session Failed with a fixed recovery message. Retry Analyze can then use the retained input. Redis is temporary: a clear of Frappe Recorder or an eviction can remove it. The daily janitor removes the input of sessions that stay Failed with the snapshot-failure warning after a recovery window of seven days.

It works in batches of at most 100, apart from the report retention. A later crash of a retry can replace that warning. A broader Recorder cleanup for all failure and deletion states is outside this limit. With the scheduler disabled, you must run that sweep manually.

The last report stays available, and regeneration refuses to replace it when expected recordings are missing. AI refresh skips affected items and sends no request when required input is absent. Optimus stores representative SQL callsites of findings with the findings.

The writer and the reader both enforce 4,000,000 JSON nodes, 64 MiB decompressed, 16 MiB compressed, depth 64 and 20,000 recordings. The measured full-detail envelope is 12 recordings of 1,300 queries with 20 four-field stack frames and an EXPLAIN row per query. On the local Python 3.14 check, this encoded in 3.04s and read in 1.63s, with a peak of 241MiB RSS in a standalone process. These are measurements, not guarantees of production latency or memory.

A test with 26,000 queries exceeded the structural budget. It round-tripped every query with at most 3 application frames and no EXPLAIN results (0.59s read, 89MiB peak). A reduced snapshot records its detail mode and shows a warning. If even this bounded form cannot fit, analysis keeps Redis and fails. Optimus never truncates queries from a snapshot silently.

Raw SQL consent keeps business literals only in queries without names of sensitive columns. A query that mentions a default or configured sensitive column uses the private path that strips literals. Optimus omits the query when it cannot establish that. This includes PostgreSQL dollar strings, ILIKE, casts and array expressions in example queries.


The manual refresh limits count accepted SQL journal runs, resumes included, within the configured window (default six per hour). A refusal for a disabled provider, an unavailable worker, a busy session or another reason does not use the accepted-run allowance. A separate request limit protects the endpoint from repeated requests. A System Manager who deletes a session also deletes its journal history. That administrative deletion can reset the related quota history. Ordinary Optimus Users cannot delete sessions.

During a refresh, Save is paused, so that a stale form save does not replace worker updates. Your edits stay in the form. Cancel the run or wait for it to finish, then save. A rejected admission releases Save immediately.

After an ambiguous network or server response, Optimus checks SQL before it releases Save. Plain Optimus Users get guidance to ask an administrator about failed AI work. System Managers get the search prefix for the Error Log.

Redacted prompts keep PostgreSQL schema identifiers and numbered parameters. Regenerate old stored primary findings whose identifiers Frappe already erased, from retained recordings. A refresh of only the AI answers cannot reconstruct those identifiers. In redacted mode, Optimus omits ambiguous queries with backslash quotes and unsupported nested comments, rather than risk a disclosure of literal values.

The `optimus_rate_limits.refill_ai_suggestions` setting controls the quota of accepted runs. The separate `refill_ai_requests` setting controls the abuse limits for requests. Optimus checks File source URLs before core can read or rewrite them. Frappe 15 also checks protected private source URLs, because it does not have the native read gate of v16.

Ordinary uploads with supplied bytes and unchanged saves cause no artifact lookup. A scoped URL and hash check protects fallback or custom controllers and destructive alias changes. Optimus installs the guard at app startup and tries again at request or job entry, as for the capture wrapper. Restart the web and worker processes after an upgrade.


Source credential checks cover both the context window and the hottest-line text of line profiling. When either holds a detected credential, Optimus withholds all source grounding, and the request asks for advice without a diff. This stops a patch against placeholder secret values. Ordinary source stays verbatim for grounding. The detector is bounded by design and does not certify that arbitrary source has no secrets.

Known entries of model limits are reviewed metadata, not an allowlist. Other model IDs use the configured context and the bounded requested output, and report provider errors as usual. That output is normally 4096 tokens, or 8192 for configured thinking or reasoning. The local request tests do not imply a live verification of a provider.
