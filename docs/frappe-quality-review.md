# Frappe Quality Code Review (reference checklist)

> **Source:** https://github.com/frappe/skills/blob/main/skills/quality-code-review/SKILL.md
> **Synced:** 2026-09-13
> **Maintained copy.** This checklist is the reference for `FRAPPE_REVIEW_RULES` in `optimus/ai_prompts.py`. That constant puts only the performance-fix subset (the rules that the `+` lines of a fix can break) into the AI-fix prompt. Optimus does not send the full checklist. When Frappe updates the upstream skill, sync this file again. Then check that `FRAPPE_REVIEW_RULES` and its fact pins in `optimus/tests/test_ai_prompts.py` are still correct.

---

# Quality Code Review

This is a checklist for reviewers of Frappe applications. Protect **correctness,
security, and the future maintainer**, in that order of consequence. The sections
below have the same order. Give most of your attention to §1 and §2. A fix of the
root cause is better than a workaround. For each finding, say *why* it matters
(what breaks, and for whom).

---

## 1. Correctness and stability (highest consequence)

The worst bug is **silent stateful corruption**. An example is wrong ledgers or
stock that post with no error. Treat stateful and legal, accounting or compliance
code as **"failure is not an option"** code.

- **Fail early and loudly.** Use assertions for internal invariants:
  `assert total_credit == total_debit`. Assertions are for invariants that the
  code guarantees. They are not validation for users.
- **Think about how the code breaks.** For every change, ask: *Where can this
  break? How will someone misuse this?* Write fool-proof code. In extensions and
  overrides, handle all types of failure modes.
- **No partial commits.** A stray `frappe.db.commit()` / `db.rollback()` in the
  middle of a transaction ends the transaction and exposes partial state. Report
  every one. A submit or save that bypasses validation is a critical bug
  (documents post with no SL/GL entry when validation fails).
- **Do not give up atomicity for convenience.** For example, `autocommit` that
  you add to fix a bootstrap problem makes transactions non-atomic. Use
  autocommit only for schema creation.
- **Keep invariants before UX.** "Compromise UX, but guarantee correctness." Do
  not make correct code worse to accommodate broken code.
- **Validate the issue before you fix it.** Sometimes the correct fix is "don't
  fix this". Find the root causes first.
- **Look for destructive DB APIs with empty or `None` filters.**
  `set_value("Site", None, ...)` or `db.delete` with no filter updates or deletes
  *every* row. These calls must give an error. They must not operate silently on
  the whole table. Report any `set_value`/`delete`/`get_value` where the name or
  filter can be `None`, empty, or under the control of an attacker.
- **Check that the types in a condition match.** A comparison between different
  types (string and `datetime`, string and int) silently never matches, or is
  always true. Cast the values explicitly (`cint`/`flt`) at the boundary.
- **Question the return shape.** Before you index a result, ask if it can be
  `None` or `[None, None]`. Watch for confusion between `as_dict=1` (a list of
  dicts) and a scalar.
- **Do not change old semantics silently.** A behaviour that callers have used
  for a long time is a contract. A change to it is a hidden breaking change, even
  when no signature changes.

## 2. Security

It is much easier to avoid a vulnerability than to fix one safely. Check
security-critical code (authentication, authorization, permissions, user
management) very carefully.

**Injection**

- NEVER build SQL with string concatenation or f-strings. Use the ORM or the
  query builder. If raw SQL is necessary, use parameter substitution
  (`frappe.db.sql("... where name = %s", (user,))`). Never interpolate the values
  yourself.
- It is better to **add no new raw SQL at all**. Raw SQL has injection risk and
  also ties the code to one database. The framework aims to stay DB-agnostic
  (Postgres support). Use `frappe.qb` when you can.
- **Type confusion is an injection vector, even with the ORM.** Frappe accepts
  complex types. Thus a parameter that must be a string can arrive as a filter
  list. For example, `{"key": ["!=", ""]}` passed to `db.get_value` bypasses a
  secret-key check. **Validate input *types* at trust boundaries** with an
  explicit `isinstance(key, str)`. Check every `@frappe.whitelist` method for
  this.
- Never `eval`/`exec` anything yourself. Use only `safe_eval`/`safe_exec`, only
  in limited volume. Remember that "safe_exec is not magic." Never accept a
  method path from a client and execute it.

**Sandboxes and trust boundaries**

- Sandboxed execution (RestrictedPython/`safe_exec`) is not reliably safe. Assume
  that escapes exist. Put security toggles at the **right trust boundary**. The
  switch that enables server scripts is a *bench*-level config, never a
  site-level config. With a site-level switch, a tenant can enable it and take
  control of the whole server.
- **Allowlists** are better than **blocklists**, because users can bypass
  blocklists. Do not expose everything by default.

**Access control**

- "Think 10 times before `allow_guest=True`". It is not a shortcut around real
  authentication and authorization. Web pages must apply permissions *before*
  they read or share data. `get_list`/`get_all` are better than hand-made
  queries.
- **Keep the scope of a relaxation narrow.** Verify that a rate-limit or
  permission exception applies to exactly the intended principal. It must not
  apply to, for example, all non-guest users.

**Path traversal and filesystem**

- It is better to use the File doctype API. If user input goes into a path, make
  sure that it cannot traverse (`/../../`) outside the site folder.

**Cryptography and secrets**

- Never write your own cryptography. Use the implementations that exist. Verify
  the authenticity of guest and webhook requests (HMAC).
- For signed or one-time URLs, use a signing value that is truly secret. Make the
  URL expire by **both** time and first use. **Validate with the URL alone, not
  with merged form data.** Frappe merges URL data and form data, so one valid
  signature can permit replay attacks.
- Store secrets in password fields, never in plain text. Never leak secrets in
  logs or error messages.

**XSS and the rest of OWASP**

- Do not inject user input into the DOM. Treat XSS as critical, even when it
  looks trivial. HTML or JS injection usually leads to account hijack.
- Do not fix XSS with a sanitizer that throws away special characters. It is
  better to escape the values immediately before you put them in the DOM.

## 3. Performance is correctness

The cheapest time to fix performance is at review. Slow code that is merged stays
undetected for years. Performance is a feature (Doherty threshold; humans
perceive about 100ms).

- **Budgets:** common reads < 100ms; reads < 1s; most writes < 5s. **Never**
  exceed about 10s. The target for the P99 of a frequent read-only request is
  about 1s. A slow synchronous request blocks a worker (head-of-line blocking).
- **Complexity rule:** an endpoint with frequent calls must do O(1) or O(log N)
  work. A large constant factor is the worst case. O(N) is never acceptable.
- A row count is O(N), not O(1). `COUNT(*)` over a large or filtered table is
  expensive. Put a limit on unbounded scans. For example, scan only the last 3
  months, or use a "1000+" sentinel. Do not scan everything.
- **Indexes are code.** Report any `WHERE`, join or filter on a column with no
  index. **Commit** indexes (and custom indexes) **in code**. Do not apply them
  ad-hoc, because a migration loses them.
- Some form loads pull comments, versions and assignments. *All* of those queries
  need an index. One query with no index makes everything slow.
- **No DB calls in loops.** "Don't write validations that call db in LOOPS."
  Report N+1 patterns. Cache stable values (UOM, docstatus, status) and do not
  query them again. A DB call in a loop is acceptable in background jobs, but
  never in requests.
- **The Remove → Reduce → Reuse ladder** applies to slow code that you cannot
  fix. Remove it, call it less often, or memoize it. Select the correct cache
  scope (`@redis_cache`, `@request_cache`, `@site_cache`). `@site_cache` uses too
  much memory if you use it too often. DO NOT make your own caches in
  `frappe.local` or `frappe.flags`: "you'll just be creating brand-new
  cache-invalidation bugs." Do not cache work that is very cheap.
- **Memory:** do not put junk in shared module-level files, `__init__.py` or
  class-level state. That data stays in memory forever. Remove unused
  module-level imports (move each import into the function that uses it). Watch
  for leaks.
- **Put the DB call last in conditionals.** In a boolean expression, put cheap
  in-memory checks first. Then short-circuit evaluation can skip the query
  completely.
- **Aggregate in SQL, not in Python.** Use `SUM()`/`COUNT()` in the query. Do not
  fetch all rows and reduce them in memory. Push filters into the subquery so
  that they apply *before* the join.
- **Do not fetch a whole doc for one value.** For one column, use
  `get_value`/`get_single_value`/`set_value`, not `get_doc().save()`. Use
  `frappe.delete_doc`, not `get_doc().delete()`, because the second form fetches
  the doc only to delete it.
- **No MyISAM tables in hot paths.** A read from a MyISAM table takes an implicit
  table-level lock. Never touch such a table in a request path.
- **Move long work to a background queue.** Put long work in
  `enqueue(..., queue="long")`. Do not do it in a synchronous request that blocks
  a worker.

## 4. Concurrency

- **Check-then-act is a race.** In `if not frappe.db.exists(...): insert()`, two
  workers can both see "not exists" and both insert. It is better to use a
  **unique constraint at DB level**: "outsource integrity to the database."
- **Lock hazards:** `SELECT ... FOR UPDATE` on a query with no index locks every
  row that it scans (and the gaps). Always make sure that the filter uses an
  index, or you lock the whole table. If you lock a parent but not its children,
  you get a "mutant" doc.
- **Module state and class attributes are global in Python.** A shared engine or
  class attribute can leak query state between concurrent requests. The result is
  garbage. Make query construction **stateless**. Do not do "weird shit with
  `frappe.local`". `local` is for variables, not for static state.

## 5. Readability and maintainability

Developers use about 50% of their time to read code. Code that decays forces a
rewrite in the end.

- **Keep functions pure when they can be pure.** Pure functions are easy to read
  and to test.
- **Do not pass mutable objects so that a function can fill them** ("assembly"
  code). Return new values. A mutable argument that a function changes forces the
  reader to open two files to understand one thing.
- Give a function that mutates its input an appropriate name.
- **Use the plain construct.** A functional map-reduce one-liner can look
  beautiful, but write a 4-line for-loop instead. Code that is easy to debug is
  better than clever code.
- **Consistency is more important than personal style.** A codebase must not be a
  mix of 10 styles. Match the format, name and import conventions of the code
  around the change. Report a change that breaks them.
- **Good taste:** restructure the code so that the edge case becomes the common
  case, and remove special-case branches. Ask: can this be simpler? Can it be
  less code? Is it an if-else mess with too much indentation?
- **It is better to extend shared components than to copy and change them.**
  3-4 forked implementations of one thing decrease long-term speed. Avoid tight
  coupling between modules. Integrate them through clear, documented public
  APIs.
- Document **public** modules, classes and functions with docstrings. **Type
  annotations are better than types that you describe in prose** ("type hints are
  10x better"). Type checkers find bugs that are not obvious.
- Mention only important things in docstrings. Keep them short and to the
  point. Do not explain what the function name already shows. Focus on "why".
- **Split unrelated changes** into separate commits or PRs. This keeps the review
  focused and keeps `git blame` and reverts clean.

## 6. API design and backward compatibility

- **Principle of least astonishment:** the name and signature of a good API
  convey about 90% of the intent. Its behaviour does not surprise users.
- **Reject loose or overloaded parameters** that accept many different types
  (string/dict/list/None). Separate functions with one purpose are better. Be
  careful with implicit fallbacks. Use explicit variants. "APIs whose correct use
  depends on tribal knowledge are a liability."
- **Build for extension, not for override.** Supply hooks. Never monkey-patch
  core at runtime ("inexcusably horrible"), because this breaks future fixes.
  Never copy a whole core file to change a few lines, because fixes will not
  propagate to the copy.
- **Backward compatibility is an obligation** for mature or public APIs. Follow
  semver: **minor versions = zero breaking changes**. These are breaking changes:
  removal of public functions or fields, reordered arguments, and new mandatory
  arguments. Changed business logic, moved or renamed files (broken imports), and
  new versions of shared dependencies are breaking changes too. A rename that does not keep the old name
  as an alias is an *unnecessary* break. Every breaking change ships a
  deprecation warning and docs.
- **Watch for schema changes that break things.** Examples are new mandatory
  fields on current sites and unique constraints on old fields (this needs a data
  patch). Other examples are field type changes without patches, and removal of
  fields.
- **Schema changes that silently skip current sites need a data patch.** Single
  doctypes do not sync the defaults of new fields to current sites. A field type
  change (for example, text→int) does not convert the stored values. Both cases
  need an explicit patch that you test against a populated site.
- **Add new parameters last, as keyword arguments with safe defaults** (`None`,
  not `""`). Then current positional callers do not break. When you rename a
  function, keep the old name as a shim:
  `def old_name(...): return new_name(...)`.
- **Patch hygiene.** Data patches must be **idempotent** (safe to run again) and
  in the **correct order** (they run after the field or doctype that they read
  exists). They must live in the **right app**. A framework change gets its patch
  in the framework, not in the downstream app.
- **A change to a current test is a red flag.** If your change passes only
  after you edit the assertions of a current test, you probably broke a real
  workflow. Justify the edit explicitly. Do not bend the test.

## 7. Testing

- **Each PR needs decent test coverage.** Measure the patch coverage of the diff,
  not only the project coverage. (The Frappe target is 85% of the lines in the
  diff.) Write tests that capture the most common business scenarios.
- **Add a regression test for every fix.** A bug fix with no test that catches
  the bug invites the regression back. For code with extreme consequences
  (stateful or compliance code), do more than examples: use property-based tests
  (Hypothesis).
- **Report migrations and data patches that have no tests.** Schema changes and
  data patches are the areas with the highest risk and the fewest tests. A change
  that alters fields or migrates data needs a patch test on a realistic,
  populated site. Empty tables always "migrate" successfully, even when the
  change is invalid.
- **Tests must be deterministic and independent.** Do not use `random` (it makes
  tests flaky). Do not rely on state that other tests leave (this makes the test
  order matter). Use `freeze_time` for logic that depends on time.

## 8. Error messages, logging and observability

- **The quality of error messages is a valid review item.** Titles must be
  specific and easy to search (never "Message"/"Error"). Refer to field names as
  fields. State *what changed*: the row, the field, and the before→after values
  (`1 → 2`). The user must know "qty changed from what to what?"
- **Show failures to the affected person**: "a broken email setup is the user's
  problem only if they know it's broken."
- **Log things.** Keep the tracebacks and the exception context, because they
  make the debug work much easier. Log destructive and admin actions with an
  identity that you can attribute (who, when, from where). Store these logs
  outside containers that are not permanent.
