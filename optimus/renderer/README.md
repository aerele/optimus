# `optimus.renderer`: package layout and extraction recipe

`optimus.renderer` turns a fully-analyzed `Optimus Session` row into the
self-contained report HTML. From v0.10.0, it is a **package** that collects
one submodule for each concern. Before v0.10.0, it was a single 4,958-line
module.

This README is the roadmap for future authors. It tells you why the package
exists and how to extract more clusters. It also describes the structural
snapshot test that protects the template contract, and the code that stays in
`_internal.py`.

## What the renderer produces

The renderer makes one report. `render()` returns one self-contained HTML
string with inline CSS and no JavaScript. The app calls `render_raw()`, which
limits the Server Script source that a render can read and then calls
`render()`. The caller does the permission checks.

`_internal.py` is the orchestrator. It builds the context for the template, and
it loads `optimus/templates/report.html` from disk. The submodules do the work
for each section. `render()` also redacts sensitive values again with
`optimus/redaction.py`, as a second defence.

## Why a package

The monolith was the largest maintenance hazard in the app. A change to one
helper affected 15+ callers across 3,000+ lines of context. A code review was
"find the section" before it was "review the change". New contributors had a
hard start. The report layer was the hardest place to extend safely.

The package split does **not** write the logic again. It moves self-contained
clusters into named modules. The output HTML keeps the same structure. The
structural snapshot test (below) enforces this for every extraction. It compares
ids, class tokens and tag counts, not bytes.

## Current layout

```
optimus/renderer/          # line counts are approximate
  __init__.py              # ~40   re-export shim: `from optimus.renderer import X` works
  _internal.py             # ~2,400 orchestrator: render(), render_raw(), template context
  index_recipes.py         # ~2,300 the one index advisor (findings and table cards)
                           #        advise, advise_finding, advise_table
  ensure_indexes_template.py
                           # ~170  text of the generated ensure_indexes() code
  index_evidence.py        # ~60   facts about one table that the advisor uses
  where_scan.py            # ~570  WHERE columns that an index can use
  recipe_enrichment.py     # ~620  reads index evidence per render, adds recipes and
                           #       stale notes: apply_finding_recipes, apply_table_recipes
  finding_enrichment.py    # ~1,400 root-cause groups, drill-down chains, finding dicts
                           #        _finding_to_dict, _markdown_to_safe_html
  queries_per_action.py    # ~100  rows of "Queries per action", by Tracked Apps
  doc_event_renderer.py    # ~500  doc-event hook binding and per-DocType breakdown
                           #       _attach_action_context, _build_doc_event_breakdown
  line_drilldown.py        # ~420  Line-Level Drilldown panel and per-function tables
                           #       _render_line_drilldown_panel,
                           #       _build_line_drilldown_callsite_index (analyze.py calls it)
  call_tree_renderer.py    # ~300  call-tree panel (nested <details> tree)
                           #       _render_call_tree_panel, _render_call_tree_node
  source.py                # ~320  source-file reads, path boundary, _BoundedFileCache (LRU)
                           #       _resolve_source_path, _read_source_snippet
                           #       (the AI window lives in optimus/ai_grounding.py)
  source_resolution.py     # ~250  dotted path to (abs_file, lineno, func_name)
                           #       _action_entry_callsite, _resolve_frame_key_to_callsite
  syntax.py                # ~180  Pygments highlighting and diff blocks
                           #       _highlight_python_snippet, _highlight_diff_html
  visualization.py         # ~120  donut chart, hot frames, frame-name redaction
                           #       build_donut_svg, build_hot_frames_table, redact_frame_name
  time_format.py           # ~100  duration and datetime text
                           #       _format_duration_ms, _format_datetime_display
  README.md                # this file
```

`_internal.py` imports names from most submodules. It does not import
`index_recipes.py`, `index_evidence.py`, `ensure_indexes_template.py` or
`where_scan.py`. Other submodules import these four.

Moved names keep their original names, so old call sites resolve without
changes. The `__init__.py` of the package goes through
`dir(_internal)` and re-exports every name that is not a dunder. This includes
the internal names that start with an underscore. External callers (`analyze.py`,
`api.py`, `report_refresh.py`, the test suite) see the same surface as before
the split.

## The extraction recipe (for follow-up PRs)

1. **Find a self-contained cluster.** Look for a group of functions that call
   only each other and standard helpers. They must not call back into
   `_internal.py`. The table at the bottom of this file gives the clusters and
   their coupling.

2. **Create the new submodule.** Copy the functions of the cluster, and the
   module-level constants that they need, into `optimus/renderer/<name>.py`.
   Add the standard file header (copyright and a docstring of one paragraph that
   gives the purpose of the module).

3. **Delete the originals from `_internal.py`.** Then add an explicit
   `from optimus.renderer.<name> import …` at the top of `_internal.py`. It must
   bring back every name that the rest of `_internal.py` still uses.

4. **Run the structural snapshot test.** `pytest
   optimus/tests/test_renderer_structure_snapshot.py -v` must stay green. If the
   fingerprint changed, you changed the DOM (examine the extraction again), or
   you added a new template section. For the second case, use the regeneration
   command below.

5. **Run the full suite.** `pytest optimus/tests/ -q
   --ignore=optimus/tests/test_pdf_export.py` must keep the current pass count,
   plus the tests that you add.

Add a one-line CHANGELOG entry under the current dev release. Give the cluster
that moved and the name of the new submodule.

## The structural snapshot canary

`optimus/tests/test_renderer_structure_snapshot.py` renders a synthetic session
through `render_raw()`. It asserts a **structural fingerprint** against a
checked-in golden file, `optimus/tests/fixtures/renderer_structure.json`. The
fingerprint has these parts:

* the sorted list of `id="…"` values that appear (which sections rendered)
* the count of each `class="…"` token (which CSS classes are in use)
* the count of each tag in the whole document (a check of the DOM shape)

The test suite before v0.10.0 locked the **content** ("the string '50× hits'
appears in the HTML") but never the **structure**. For example, a refactor can
rename `<div class="finding-card">` to `<section class="finding">`. All those
tests passed, and the CSS of the frozen template broke without a message. The
snapshot closes that gap.

**Regenerate the snapshot.** A correct template change (a new section, a renamed
CSS class, a new data attribute) makes the snapshot test fail with a short diff.
To accept the new shape, run this command:

```bash
REGENERATE_RENDERER_SNAPSHOT=1 \
  env/bin/python -m pytest \
  optimus/tests/test_renderer_structure_snapshot.py::TestStructureSnapshot::test_fingerprint_matches_golden
```

The test writes `fixtures/renderer_structure.json` again and ends with a skip.
Commit the new fixture with the template change. The diff in code review shows
the reviewer exactly which IDs, classes and tag counts changed.

## The frozen template

The owner has a permanent rule: `optimus/templates/report.html` is frozen. Do not
change its markup, CSS, labels, section IDs or class names unless the user asks
for that change explicitly.

The rendered HTML must also work fully offline. It has no `<script>` tags, no
CDN or remote `src=` / `href=` resource loads, no `@import`, and no `url(http…)`
in CSS. Tests lock both rules:

* `test_renderer_structure_snapshot.py::TestStructureSnapshot::test_self_containment_invariant`
* `test_report_a11y.py::test_report_is_self_contained_offline`

## Public-API stability

The package has a contract: a set of names that external callers (`analyze.py`,
`api.py`, the test suite, third-party forks) MUST always find. This test lists
and locks the names:

`test_renderer_structure_snapshot.py::TestPublicAPIPreserved`

It now asserts: `render`, `render_raw`, `_finding_to_dict`, `build_donut_svg`,
`build_hot_frames_table`, `redact_frame_name`, `_BoundedFileCache`,
`_read_source_snippet`, `_markdown_to_safe_html`,
`_build_line_drilldown_callsite_index`.

An addition to that list is a deliberate promise of stability. The removal of a
name is a breaking change, and it requires a major-version bump.

## Remaining clusters (the follow-up PR roadmap)

The structural map found five clusters in `_internal.py` that were worth an
extraction. Four of them are now in their own modules (`call_tree_renderer`
v0.12.8, `doc_event_renderer` v0.12.10, `line_drilldown` v0.12.12,
`finding_enrichment` v0.12.16 to v0.12.26). One remains: the `render()`
orchestrator. It stays in `_internal.py`.

| Cluster | Approx LOC | Coupling | Notes |
|---|---|---|---|
| ✓ `call_tree_renderer` (done in v0.12.8) | 240 | Weak | `_render_call_tree_panel`, `_render_call_tree_node`, `_ct_is_user_frame`, `_ct_is_sql_leaf`, `_ct_is_other_frame`. Renders a self-contained tree. |
| ✓ `doc_event_renderer` (done in v0.12.10) | 376 | Moderate | `_extract_target_doc`, `_attach_action_context`, `_build_doc_event_breakdown`, plus 6 helpers and constants. Self-contained at module import time, although the coupling at analyze time is "Moderate". |
| ✓ `line_drilldown` (done in v0.12.12) | 416 (scoped) | Internal | `_render_line_drilldown_panel`, `_build_line_drilldown_callsite_index`, `_make_line_drilldown_lookup`, `_phase2_invoked`, `_render_phase2_function_table`, `_render_phase2_diff_table` and 3 back-compat aliases. `analyze.py` calls the semi-public `_build_line_drilldown_callsite_index` through the package shim. It is smaller than the earlier 840-LOC estimate, because `_find_call_line_in_function_body` (a helper that walks the AST), `_retarget_phase1_callsites_to_drilldown_leaf`, `_root_cause_key` and `_group_findings_by_root_cause` moved with the `finding_enrichment` cluster. |
| ✓ `finding_enrichment` (done in v0.12.16 + v0.12.19 + v0.12.26) | ~700 LOC at extraction, now fully extracted | HIGH (resolved by the `source_resolution.py` prep in v0.12.23) | First step (v0.12.16): `_root_cause_key`, `_group_findings_by_root_cause`, `_normalize_callsite` and `_GROUPING_SEVERITY_RANK`. Second step (v0.12.19): `_find_node_in_tree`, `_walk_drilldown_chain`, `_attach_drilldown_chains`. Third step (v0.12.26): `_finding_to_dict` (~200 LOC), `_attach_representative_callsites`, `_expand_self_time_snippets`, `_retarget_phase1_callsites_to_drilldown_leaf`, `_find_call_line_in_function_body`, `_markdown_to_safe_html`, `_SQL_REDFLAG_FINDING_TYPES`. |
| `render()` orchestrator | ~880 | Core | The large function itself. You can split it into helpers inside `_internal.py`, but a split into modules is not natural. It is an orchestrator, not a section. Keep it in one module. |

Each follow-up PR uses the recipe above. The structural snapshot test is the
shared safety net. The public-API tests are the contract harness.
