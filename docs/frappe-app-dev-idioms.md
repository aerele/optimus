# Frappe data-layer idioms for AI fix suggestions

This is the performance-fix subset for `FRAPPE_DEV_IDIOMS` in `optimus/ai_prompts.py`. It was checked against the local Frappe v16 sources. The broader upstream reference is [frappe-app-dev](https://github.com/frappe/skills/tree/main/skills/frappe-app-dev).

The prompt is about code that is already there. It tells the model to batch reads, to keep permissions and transactions, and to avoid state that sites share. App scaffolds and operations are outside that scope.

## The idioms adopted into `FRAPPE_DEV_IDIOMS` (prompt v2)

1. **Caching**: use `frappe.get_cached_value` / `frappe.get_cached_doc` for document data. The cache is cleared on save, and you must never modify the result. Use `frappe.db.get_single_value` for Single settings.

    Use `@request_cache` / `@redis_cache(ttl=..., user=True when user-dependent)` from `frappe.utils.caching`. Never use `functools.lru_cache`, module dicts or hand-rolled caches on `frappe.local` / `frappe.flags`. `frappe.cache` is an object. (`caching.md`.)

2. **Single DocTypes**: use `get_single_value` / `set_single_value`, not `get_value(dt, None, ...)`. (`database.md`.)
3. **Controllers**: use `self.db_set(field, value)` in `on_update` / `on_submit` / `on_cancel` / `after_insert`. Never add or remove child rows while you iterate over them. (`controllers.md`.)
4. **Background work**: use `frappe.enqueue(..., queue="long", enqueue_after_commit=True)`. Add `job_id` and `deduplicate=True` for each document. (`background-jobs.md`.)
5. **Query builder**: use `.orderby(field, order=frappe.qb.desc)`. (`database.md`.)
6. **Large reads**: use `.run(as_iterator=True, as_dict=True)` inside `frappe.db.unbuffered_cursor()`. Do this only when the loop makes no other DB call and the query selects no child-table fields. (`database.md`.)
7. **Batched writes** (in `FRAPPE_REVIEW_RULES`): use `frappe.db.set_value(doctype, {filters}, field, value)` / `frappe.db.bulk_update(...)`. These calls skip validation and hooks, so fields that need validation keep `doc.save()`.

## Deliberately dropped in prompt v2

- `frappe.qb.get_query` dot-notation joins: this method ignores permissions by default. The prompt teaches the same joins through `frappe.get_list` / `frappe.get_all` fields (`"customer.customer_name"`, `{"items": [...]}`). These keep the permission semantics of the call that the fix replaces.
- The `frappe.db.delete` and `delete_doc` hook rules: they are correct, but a performance fix does not change them. They were dropped so that the prompt fits in a 4,096-token window.
- Request memoization on `frappe.local` and `frappe.cache()`: `frappe.utils.caching` replaced it.
- App scaffolds, bench operations, site management, and DocType and permission setup: these are not relevant to the fix of a finding.
