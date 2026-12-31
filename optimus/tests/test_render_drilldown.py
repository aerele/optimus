# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Render-level test for the call-tree drill-down on finding cards.

Builds a doc with one slow action carrying a hand-crafted ``call_tree_json``
and a Slow-Hot-Path finding whose callsite is the ``looped_validate`` frame.
The rendered HTML must contain a Drill-down block that walks one or two
user-code frames below and stops at the framework boundary.
"""

import importlib.util
import json
import types

import pytest


def _tree_for_screenshot():
	"""Mirrors the user's screenshot scenario."""
	return {
		"function": "<root>", "filename": "", "lineno": 0,
		"self_ms": 0.0, "cumulative_ms": 689.0,
		"children": [
			{
				"function": "looped_validate",
				"filename": "apps/ugly_code/ugly_code/python/common.py",
				"lineno": 6, "self_ms": 5.0, "cumulative_ms": 689.0,
				"children": [
					{
						"function": "_run_validations",
						"filename": "apps/ugly_code/ugly_code/python/common.py",
						"lineno": 15, "self_ms": 10.0, "cumulative_ms": 620.0,
						"children": [
							{
								"function": "_check_user_exists",
								"filename": "apps/ugly_code/ugly_code/python/common.py",
								"lineno": 19, "self_ms": 30.0, "cumulative_ms": 530.0,
								"children": [
									{
										"function": "get_doc",
										"filename": "apps/frappe/frappe/model/document.py",
										"lineno": 42, "self_ms": 500.0, "cumulative_ms": 520.0,
										"children": [],
									},
								],
							},
						],
					},
				],
			},
		],
	}


def _finding(callsite_filename, callsite_function, callsite_lineno, action_ref="0"):
	return types.SimpleNamespace(
		finding_type="Slow Hot Path",
		severity="High",
		title="In frappe.desk.form.save.savedocs:Save, 67% of the time was spent in looped_validate",
		customer_description="",
		estimated_impact_ms=689.0,
		affected_count=1,
		action_ref=action_ref,
		technical_detail_json=json.dumps({
			"callsite": {
				"filename": callsite_filename,
				"lineno": callsite_lineno,
				"function": callsite_function,
			},
			"cumulative_ms": 689.0,
		}),
		llm_fix_json=None,
	)


def _action(action_label, recording_uuid, duration_ms, call_tree):
	return types.SimpleNamespace(
		action_label=action_label,
		event_type="HTTP Request",
		http_method="POST",
		path="/api/method/frappe.desk.form.save.savedocs",
		recording_uuid=recording_uuid,
		duration_ms=duration_ms,
		queries_count=0,
		query_time_ms=0,
		slowest_query_ms=0,
		call_tree_json=json.dumps(call_tree),
	)


def _doc(actions, findings):
	return types.SimpleNamespace(
		name="PS-dd", session_uuid="dd-uuid", title="drill-down test",
		user="a@example.com", status="Ready",
		started_at="2026-05-13T00:00:00", stopped_at="2026-05-13T00:00:01",
		notes=None, top_severity="High", summary_html=None,
		total_duration_ms=1199, total_query_time_ms=600,
		total_queries=50, total_requests=1,
		top_queries_json="[]", table_breakdown_json="[]",
		hot_frames_json="[]", session_time_breakdown_json=None,
		total_python_ms=None, total_sql_ms=None,
		analyzer_warnings=None, v5_aggregate_json="{}",
		actions=actions, findings=findings, phase_2_runs=[],
	)


class TestDrilldownRender:
	def test_drilldown_block_appears_under_finding_card(self):
		from optimus import renderer

		doc = _doc(
			actions=[_action(
				action_label="POST /api/method/frappe.desk.form.save.savedocs",
				recording_uuid="r0", duration_ms=1199,
				call_tree=_tree_for_screenshot(),
			)],
			findings=[_finding(
				callsite_filename="apps/ugly_code/ugly_code/python/common.py",
				callsite_function="looped_validate",
				callsite_lineno=6,
			)],
		)
		html = renderer.render_raw(doc, recordings=[])

		# The drill-down label appears on the card.
		assert '<div class="chain-label">Drill-down</div>' in html
		# Both user-code frames below looped_validate are surfaced.
		assert "_run_validations" in html
		assert "_check_user_exists" in html
		# Framework frame (frappe.../get_doc) does NOT appear in the drill-down.
		# (It might appear elsewhere in the report if framework data is
		# rendered, but for the drill-down block we just verify the chain
		# stops before it.)
		# The drill-down block lives inside the smoking-gun container, so
		# locate it and assert the framework path isn't inside that span.
		dd_idx = html.find("Drill-down")
		assert dd_idx > 0
		dd_segment = html[dd_idx:dd_idx + 4000]
		assert "frappe/frappe/model/document.py" not in dd_segment, (
			"framework frame leaked into the drill-down block"
		)
		# v0.7.x Phase D: drill-down chain renders as pill steps; the
		# per-step `% of parent` value isn't shown in the new layout
		# (the mock dropped it for visual cleanliness data still
		# available via the underlying drilldown_chain dict for API
		# consumers).

	def test_drilldown_renders_as_indented_tree(self):
		"""The chain renders as a nested-call tree (not the old single-line
		arrow track): the root sits first with no connector, each deeper frame
		is indented one level under a corner connector; the deepest user frame
		is the terminal (accent) node; the intermediate frame carries its own
		function:lineno."""
		from optimus import renderer

		doc = _doc(
			actions=[_action(
				action_label="POST /api/method/frappe.desk.form.save.savedocs",
				recording_uuid="r0", duration_ms=1199,
				call_tree=_tree_for_screenshot(),
			)],
			findings=[_finding(
				callsite_filename="apps/ugly_code/ugly_code/python/common.py",
				callsite_function="looped_validate",
				callsite_lineno=6,
			)],
		)
		html = renderer.render_raw(doc, recordings=[])

		# New tree container; the old pill track is gone.
		assert 'class="chain-tree"' in html
		assert 'class="chain-track"' not in html

		# Isolate the Drill-down block.
		start = html.find('chain-label">Drill-down')
		assert start > 0
		dd = html[start:html.find("chain-foot", start)]

		# Root first (no terminal styling), intermediate frame labelled with its
		# own line, deepest frame is terminal.
		assert 'class="ct-step">looped_validate</span>' in dd
		assert 'class="ct-step">_run_validations:15</span>' in dd
		assert 'ct-step terminal">_check_user_exists:19' in dd
		# Frames render in call order: root -> intermediate -> deepest.
		assert (
			dd.find("looped_validate")
			< dd.find("_run_validations:15")
			< dd.find("_check_user_exists:19")
		)
		# Two nested rows below the root, each with a corner connector and a
		# deeper indent than the last (depth carried by --ctd; padding is derived
		# in CSS so print can scale it down).
		assert dd.count("ct-branch") == 2
		assert "--ctd: 1" in dd and "--ctd: 2" in dd

	def test_call_chain_renders_as_indented_tree(self):
		"""The line-profiling Drill-down block goes through the same nested-tree macro:
		every step keeps its `qualname:lineno`, the first is the root and the
		deepest is the terminal node."""
		from optimus import renderer

		f = types.SimpleNamespace(
			finding_type="Hot Line", severity="High", title="hot line finding",
			customer_description="", estimated_impact_ms=120.0, affected_count=1,
			action_ref="0",
			technical_detail_json=json.dumps({
				"callsite": {
					"filename": "apps/ugly_code/ugly_code/python/common.py",
					"lineno": 30, "function": "compute",
				},
				"call_chain": [
					{"qualname": "compute", "lineno": 30},
					{"qualname": "_inner_loop", "lineno": 41},
					{"qualname": "_do_math", "lineno": 55},
				],
			}),
			llm_fix_json=None,
		)
		doc = _doc(
			actions=[_action("POST /x", "r0", 500, _tree_for_screenshot())],
			findings=[f],
		)
		html = renderer.render_raw(doc, recordings=[])

		start = html.find('chain-label">Drill-down')
		assert start > 0
		cc = html[start:html.find("chain-foot", start)]
		assert 'class="chain-tree"' in cc
		assert 'class="ct-step">compute:30</span>' in cc          # root keeps lineno
		assert 'class="ct-step">_inner_loop:41</span>' in cc      # intermediate frame
		assert 'ct-step terminal">_do_math:55' in cc              # deepest is terminal
		# Steps render in call order: root -> intermediate -> deepest.
		assert (
			cc.find("compute:30")
			< cc.find("_inner_loop:41")
			< cc.find("_do_math:55")
		)
		assert cc.count("ct-branch") == 2                          # two nested rows
		assert "--ctd: 1" in cc and "--ctd: 2" in cc

	def test_chain_step_without_lineno_omits_colon(self):
		"""A frame whose lineno is None (a pass-through step the analyzer left
		without a line) renders as the bare function name, never `qualname:None`."""
		from optimus import renderer

		f = types.SimpleNamespace(
			finding_type="Hot Line", severity="High", title="hl",
			customer_description="", estimated_impact_ms=120.0, affected_count=1,
			action_ref="0",
			technical_detail_json=json.dumps({
				"callsite": {
					"filename": "apps/ugly_code/ugly_code/python/common.py",
					"lineno": 30, "function": "compute",
				},
				"call_chain": [
					{"qualname": "compute", "lineno": 30},
					{"qualname": "_pass_through", "lineno": None},
					{"qualname": "_do_math", "lineno": 55},
				],
			}),
			llm_fix_json=None,
		)
		doc = _doc(
			actions=[_action("POST /x", "r0", 500, _tree_for_screenshot())],
			findings=[f],
		)
		html = renderer.render_raw(doc, recordings=[])

		start = html.find('chain-label">Drill-down')
		assert start > 0
		cc = html[start:html.find("chain-foot", start)]
		assert ":None" not in cc
		assert 'class="ct-step">_pass_through</span>' in cc

	def test_leaf_finding_renders_ancestry_call_path(self):
		"""A finding that sits at a leaf user frame (nothing to drill below, so the
		downward chain is empty) renders its nested call path instead of the bare
		'no deeper user-code frame' placeholder: the outer frame at the top down to
		the finding as the terminal."""
		from optimus import renderer

		# callsite = _check_user_exists, whose only child in the tree is the
		# framework get_doc -> downward chain empty -> ancestry fallback.
		f = types.SimpleNamespace(
			finding_type="N+1 Query", severity="High",
			title="Same query ran 150x at common.py:19",
			customer_description="", estimated_impact_ms=70.0, affected_count=150,
			action_ref="0",
			technical_detail_json=json.dumps({
				"callsite": {
					"filename": "apps/ugly_code/ugly_code/python/common.py",
					"lineno": 19, "function": "_check_user_exists",
				},
			}),
			llm_fix_json=None,
		)
		doc = _doc(
			actions=[_action("POST /x", "r0", 689, _tree_for_screenshot())],
			findings=[f],
		)
		html = renderer.render_raw(doc, recordings=[])

		start = html.find('chain-label">Drill-down')
		assert start > 0
		dd = html[start:html.find("chain-foot", start) + 120]
		# The nested path renders as a tree, finding is the terminal.
		assert 'class="chain-tree"' in dd
		assert 'class="ct-step">looped_validate:6</span>' in dd
		assert 'class="ct-step">_run_validations:15</span>' in dd
		assert 'ct-step terminal">_check_user_exists:19' in dd
		# Ancestry foot, not the old "no deeper user-code frame" placeholder.
		assert "nested call path to" in dd
		assert "no deeper user-code frame" not in dd

	def test_print_media_caps_indent_and_breaks_long_labels(self):
		"""On paper the card can't scroll, so the chain tree must cap its indent
		and let a long pill shrink and break, or a deep chain clips past the
		card's edge. Lock the print rules in the rendered stylesheet."""
		from optimus import renderer

		doc = _doc(
			actions=[_action("POST /x", "r0", 689, _tree_for_screenshot())],
			findings=[_finding(
				callsite_filename="apps/ugly_code/ugly_code/python/common.py",
				callsite_function="looped_validate", callsite_lineno=6,
			)],
		)
		html = renderer.render_raw(doc, recordings=[])
		# Indent is derived from --ctd so print can scale it: 16px/level on
		# screen, 6px/level capped at a quarter of the row on paper.
		assert "calc(var(--ctd, 0) * 16px)" in html
		assert "min(calc(var(--ctd, 0) * 6px), 25%)" in html
		# The pill can shrink below its content and break a long name in print.
		assert (
			"min-width: 0; overflow-wrap: break-word; word-break: break-word;"
			in html
		)

	def test_finding_without_action_ref_skips_drilldown(self):
		from optimus import renderer

		f = _finding(
			callsite_filename="apps/ugly_code/ugly_code/python/common.py",
			callsite_function="looped_validate",
			callsite_lineno=6,
			action_ref="",  # no action to look up
		)
		doc = _doc(
			actions=[_action(
				action_label="POST /api/method/foo",
				recording_uuid="r0", duration_ms=500,
				call_tree=_tree_for_screenshot(),
			)],
			findings=[f],
		)
		html = renderer.render_raw(doc, recordings=[])

		assert "Drill-down" not in html

	def test_action_without_call_tree_skips_drilldown(self):
		from optimus import renderer

		action = _action(
			action_label="POST /api/method/foo",
			recording_uuid="r0", duration_ms=500,
			call_tree={},  # empty tree
		)
		# Override to make call_tree_json empty string (more realistic for
		# pre-v0.3.0 sessions where the field didn't exist).
		action.call_tree_json = ""
		doc = _doc(
			actions=[action],
			findings=[_finding(
				callsite_filename="apps/ugly_code/ugly_code/python/common.py",
				callsite_function="looped_validate",
				callsite_lineno=6,
			)],
		)
		html = renderer.render_raw(doc, recordings=[])
		assert "Drill-down" not in html


class TestDrilldownHeadingWithBothBlocks:
	"""A card shows the Drill-down heading once, whichever blocks it has."""

	LABEL = '<div class="chain-label">Drill-down</div>'
	CHAIN = [
		{"qualname": "compute", "lineno": 30},
		{"qualname": "_inner_loop", "lineno": 41},
	]

	def _render(self, function, lineno, call_chain=None, with_tree=True, hint=None):
		from optimus import renderer

		detail = {"callsite": {
			"filename": "apps/ugly_code/ugly_code/python/common.py",
			"lineno": lineno, "function": function,
		}}
		if call_chain:
			detail["call_chain"] = call_chain
		if hint:
			detail["phase1_hint"] = hint
		f = types.SimpleNamespace(
			finding_type="Hot Line", severity="High", title="t",
			customer_description="", estimated_impact_ms=120.0, affected_count=1,
			action_ref="0", technical_detail_json=json.dumps(detail), llm_fix_json=None,
		)
		tree = _tree_for_screenshot() if with_tree else None
		if tree:
			tree["children"].append({
				"function": "leaf_at_the_top", "filename": "apps/ugly_code/ugly_code/python/common.py",
				"lineno": 1, "self_ms": 5.0, "cumulative_ms": 5.0, "children": [],
			})
		doc = _doc(actions=[_action("POST /x", "r0", 689, tree)], findings=[f])
		return renderer.render_raw(doc, recordings=[])

	def test_only_sampled_tree_block(self):
		html = self._render("looped_validate", 6)
		assert html.count(self.LABEL) == 1
		assert "time inside <code>looped_validate</code> walked through" in html
		assert "Call chain" not in html

	def test_only_line_profiling_block(self):
		html = self._render("compute", 30, call_chain=self.CHAIN, with_tree=False)
		assert html.count(self.LABEL) == 1
		assert "deepest line is where the cost is incurred" in html
		assert "Call chain" not in html

	def test_both_blocks_share_one_heading(self):
		html = self._render("looped_validate", 6, call_chain=self.CHAIN)
		assert html.count(self.LABEL) == 1
		assert "deepest line is where the cost is incurred" in html
		assert "time inside <code>looped_validate</code> walked through" in html
		# The labelled block is the line-profiling one; the sampled tree follows it unlabelled.
		assert html.find(self.LABEL) < html.find("deepest line is where")
		assert html.find("deepest line is where") < html.find("walked through")
		assert "Call chain" not in html

	def test_hint_box_does_not_split_the_two_trees(self):
		hint = {"next_hot_callee": "frappe.get_doc", "phase1_cumulative_ms": 50.0}
		html = self._render("looped_validate", 6, call_chain=self.CHAIN, hint=hint)
		assert html.find("<strong>Hint:</strong>") < html.find(self.LABEL)
		assert html.find("deepest line is where") < html.find("walked through")

	def test_neither_block_keeps_single_placeholder_heading(self):
		html = self._render("leaf_at_the_top", 1)
		assert html.count(self.LABEL) == 1
		assert "no deeper user-code frame" in html
		assert "deepest line is where" not in html
		assert "Call chain" not in html

	def test_line_profiling_chain_with_placeholder_keeps_one_heading(self):
		html = self._render("leaf_at_the_top", 1, call_chain=self.CHAIN)
		assert html.count(self.LABEL) == 1
		assert html.find(self.LABEL) < html.find("deepest line is where")
		assert "no deeper user-code frame" in html


def test_card_order_is_recheck_then_hint_then_drilldown():
	"""#103's recheck block stays above the Hint box, which sits above the Drill-down chain."""
	from pathlib import Path

	src = (Path(__file__).resolve().parent.parent / "templates" / "report.html").read_text(encoding="utf-8")
	recheck = src.index("Line-Level Recheck:")
	hint = src.index("<strong>Hint:</strong>")
	chain = src.index('<div class="chain-label">Drill-down</div>')
	assert recheck < hint < chain


def _realistic_tree():
	"""The product's own reconcile/prune/cap over one save that runs 450 different queries."""
	from optimus.analyzers import call_tree

	columns = ", ".join(f"`tabSales Invoice Item`.`some_custom_column_{i}`" for i in range(20))
	calls = [{
		"duration": 3.0,
		"normalized_query": f"SELECT {columns} FROM `tabDoctype {i}` WHERE `name` = ?",
		"stack": [
			{"function": "looped_validate", "filename": "apps/ugly_code/ugly_code/python/common.py", "lineno": 6},
			{"function": "_run_validations", "filename": "apps/ugly_code/ugly_code/python/common.py", "lineno": 15},
		],
	} for i in range(450)]
	tree = _tree_for_screenshot()
	for call in calls:
		point, partial = call_tree._find_graft_point(tree, call["stack"])
		point["children"].append(call_tree._make_sql_leaf(call, partial))
	call_tree._coalesce_sql_siblings(tree)
	call_tree._prune(tree, 1199, call_tree.DEFAULT_PRUNE_THRESHOLD_PCT)
	return call_tree._soft_cap_nodes(tree, call_tree.DEFAULT_TREE_NODE_CAP)


def _render_overflowed(monkeypatch, row, content, overflow_file=None):
	"""A report for one Slow Hot Path finding on an action whose row holds ``row`` and whose
	saved File holds ``content`` (None: the file is gone)."""
	from optimus import renderer
	from optimus.tests.call_tree_fakes import URL, FakeFiles

	files = FakeFiles().install(monkeypatch)
	files.add(content, docname="PS-dd")
	action = _action("POST savedocs", "r0", 1199, {})
	action.call_tree_json = row
	action.call_tree_overflow_file = overflow_file and URL
	finding = _finding("apps/ugly_code/ugly_code/python/common.py", "looped_validate", 6)
	html = renderer.render_raw(_doc([action], [finding]), recordings=[])
	return html, files


def _drilldown_block(html):
	start = html.find('chain-label">Drill-down')
	return html[start:html.find("chain-foot", start)] if start >= 0 else ""


class TestOverflowedCallTree:
	def test_control_the_same_tree_inline_renders(self, monkeypatch):
		raw = json.dumps(_realistic_tree())
		assert len(raw) > 200_000
		html, files = _render_overflowed(monkeypatch, raw, None)

		assert 'id="call-tree"' in html and "no deeper user-code frame" not in html
		assert files.lookups == 0

	def test_report_shows_the_call_tree_of_an_overflowed_action(self, monkeypatch):
		from optimus.tests.call_tree_fakes import marker

		html, files = _render_overflowed(monkeypatch, marker(), json.dumps(_realistic_tree()))

		assert 'id="call-tree"' in html and "looped_validate" in html
		assert "can no longer be read" not in html
		assert len(files.reads) == 1  # the panel and the drill-down share one read

	def test_report_does_not_claim_there_is_no_deeper_user_code(self, monkeypatch):
		from optimus.tests.call_tree_fakes import marker

		html, _files = _render_overflowed(monkeypatch, marker(), json.dumps(_realistic_tree()))

		assert "no deeper user-code frame" not in html
		assert 'class="ct-step">_run_validations:15</span>' in _drilldown_block(html)

	def test_a_function_cut_from_the_fitted_tree_still_shows_its_call_path(self, monkeypatch):
		tree = _tree_with_a_cold_finding()
		row = _fitted(tree)
		assert "looped_validate" not in row  # cut from the row

		html, _files = _render_overflowed(monkeypatch, row, json.dumps(tree), overflow_file=True)

		assert 'class="ct-step">_run_validations:15</span>' in _drilldown_block(html)
		assert "no deeper user-code frame" not in html

	def test_an_unreadable_file_makes_no_claim_for_a_pointer_row(self, monkeypatch):
		from optimus.tests.call_tree_fakes import marker

		html, _files = _render_overflowed(monkeypatch, marker(), None)

		assert "no deeper user-code frame" not in html and "Drill-down" not in html
		assert "saved to a file that can no longer be read" in html

	@pytest.mark.parametrize("content", [
		{"function": "<root>", "children": "x"},
		{"function": "<root>", "cumulative_ms": 689, "children": [{
			"function": "looped_validate", "filename": "apps/ugly_code/ugly_code/python/common.py",
			"lineno": "<img src=x onerror=alert(1)>", "cumulative_ms": 689, "children": [],
		}]},
		{"function": "<root>", "cumulative_ms": 689, "children": [{
			"function": "looped_validate\ud800", "filename": "apps/ugly_code/ugly_code/python/common.py",
			"lineno": 6, "cumulative_ms": 689, "children": [],
		}]},
		{},
		{"error": "not a call tree"},
	], ids=["children-not-a-list", "markup-lineno", "lone-surrogate", "empty-object", "no-tree-keys"])
	def test_a_bad_file_never_fails_the_report_or_reaches_it(self, monkeypatch, content):
		from optimus.tests.call_tree_fakes import marker

		html, files = _render_overflowed(monkeypatch, marker(), content)

		assert "saved to a file that can no longer be read" in html
		assert "<img src=x" not in html and "no deeper user-code frame" not in html
		assert len(files.logged) == 1
		html.encode("utf-8")  # analyze writes the report as UTF-8

	def test_the_read_budget_goes_to_the_slowest_action_before_the_drill_down(self, monkeypatch):
		from optimus import call_tree_store, renderer
		from optimus.tests.call_tree_fakes import FakeFiles, marker

		urls = ["/private/files/fast.json", "/private/files/slow.json"]
		content = json.dumps(_tree_for_screenshot())
		files = FakeFiles().install(monkeypatch)
		actions = []
		for url, label, duration_ms in zip(urls, ["Fast save", "Slow save"], [700, 9000], strict=True):
			files.add(content, url, docname="PS-dd")
			action = _action(label, label, duration_ms, {})
			action.call_tree_json = marker(url)
			actions.append(action)
		monkeypatch.setattr(call_tree_store, "OVERFLOW_READ_BUDGET_BYTES", len(content))
		# The finding is on the fast action, which the drill-down would otherwise read first.
		finding = _finding("apps/ugly_code/ugly_code/python/common.py", "looped_validate", 6)

		html = renderer.render_raw(_doc(actions, [finding]), recordings=[])

		assert [files.rows[name]["file_url"] for name in files.reads] == [urls[1]]
		assert "too large together" in html and "can no longer be read" not in html

	def test_an_unreadable_file_makes_no_claim_for_a_cut_tree(self, monkeypatch):
		row = _fitted(_tree_with_a_cold_finding())

		html, _files = _render_overflowed(monkeypatch, row, None, overflow_file=True)

		assert "no deeper user-code frame" not in html and "Drill-down" not in html
		assert 'id="call-tree"' in html  # the cut tree is still shown


def _tree_with_a_cold_finding():
	"""A tree too large for its row in which the finding's own frames are the coldest."""
	tree = _tree_for_screenshot()
	cold = tree["children"][0]
	cold["cumulative_ms"] = 1.0
	cold["children"][0]["cumulative_ms"] = 0.9
	cold["children"][0]["children"][0]["cumulative_ms"] = 0.8
	cold["children"][0]["children"][0]["children"] = []
	tree["children"] += [{
		"function": f"hot_{i}", "filename": "apps/ugly_code/ugly_code/python/hot.py", "lineno": i + 1,
		"self_ms": 100.0, "cumulative_ms": 100.0, "children": [],
	} for i in range(2000)]
	return tree


def _fitted(tree):
	"""The row analyze stores for ``tree`` when it is too large for it."""
	from optimus import analyze

	row, url = analyze._apply_overflow_or_pass(json.dumps(tree), 1, "PS-dd", write_file=lambda name, content: name)
	assert url and json.loads(row)["_truncated"]
	return row


def _sql_leaf():
	from optimus.analyzers import call_tree

	return call_tree._make_sql_leaf(
		{
			"duration": 600.0,
			"normalized_query": "SELECT ?",
			"stack": [{"function": "looped_validate", "filename": "apps/ugly_code/ugly_code/python/common.py", "lineno": 6}],
		},
		False,
	)


def _profile_of_a_sleeping_call(tmp_path):
	"""``(path, tree)``: a module in ``tmp_path`` and the tree a real profile of it gives."""
	pytest.importorskip("pyinstrument")
	from pyinstrument import Profiler

	from optimus.analyzers import call_tree

	path = tmp_path / "gateway.py"
	path.write_text(
		"import time\n\n\ndef slow_save():\n\twait_for_gateway()\n\n\n"
		"def wait_for_gateway():\n\ttime.sleep(0.05)\n"
	)
	spec = importlib.util.spec_from_file_location("gateway", path)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	profiler = Profiler(interval=0.001)
	profiler.start()
	module.slow_save()
	profiler.stop()
	return str(path), call_tree.reconcile(profiler.last_session, [], 50)


class TestRetargetNeedsASourceLocation:
	_COMMON = "apps/ugly_code/ugly_code/python/common.py"

	def _retargeted(self, *chain):
		from optimus.renderer.finding_enrichment import _retarget_phase1_callsites_to_drilldown_leaf

		callsite = {"filename": self._COMMON, "lineno": 6, "function": "looped_validate"}
		detail = {"callsite": dict(callsite), "drilldown_chain": [dict(row) for row in chain]}
		_retarget_phase1_callsites_to_drilldown_leaf([{"finding_type": "Slow Hot Path", "technical_detail": detail}])
		assert detail["drilldown_chain"] == list(chain)  # the drill-down is left as it was
		return callsite, detail["callsite"]

	@pytest.mark.parametrize("parents", [0, 1], ids=["sql-is-the-only-step", "sql-under-a-user-frame"])
	def test_an_sql_leaf_never_takes_the_callsite(self, parents):
		sql = {"filename": f"{self._COMMON}:6", "lineno": 0, "function": "<sql>"}
		step = {"filename": self._COMMON, "lineno": 15, "function": "_run_validations"}

		before, after = self._retargeted(*[step] * parents, sql)

		assert after == before

	@pytest.mark.parametrize("lineno", [None, 0, -3])
	def test_a_leaf_without_a_line_never_takes_the_callsite(self, lineno):
		before, after = self._retargeted({"filename": self._COMMON, "lineno": lineno, "function": "helper"})

		assert after == before

	def test_control_a_leaf_with_a_line_takes_the_callsite(self):
		_before, after = self._retargeted({"filename": self._COMMON, "lineno": 15, "function": "helper"})

		assert (after["lineno"], after["function"]) == (15, "helper")

	def test_a_built_in_call_takes_the_callsite_to_its_line_in_the_parent(self, monkeypatch, tmp_path):
		from optimus.renderer import source
		from optimus.renderer.finding_enrichment import (
			_retarget_phase1_callsites_to_drilldown_leaf,
			_walk_drilldown_chain,
		)

		# pyinstrument records a C built-in with the filename "<built-in>" and line 0.
		path, tree = _profile_of_a_sleeping_call(tmp_path)
		monkeypatch.setattr(source, "_path_within_bench", lambda _path: True)
		callsite = {"filename": path, "lineno": 4, "function": "slow_save"}
		chain = _walk_drilldown_chain(tree, callsite)
		assert [(row["function"], row["lineno"]) for row in chain] == [("wait_for_gateway", 8), ("sleep", 0)]
		assert chain[-1]["filename"] == "<built-in>"
		detail = {"callsite": callsite, "drilldown_chain": chain}

		_retarget_phase1_callsites_to_drilldown_leaf([{"finding_type": "Slow Hot Path", "technical_detail": detail}])

		after = detail["callsite"]
		assert (after["lineno"], after["function"]) == (9, "wait_for_gateway")
		assert "time.sleep(0.05)" in [line["content"].strip() for line in after["source_snippet"]]

	def test_the_report_keeps_the_callsite_when_the_hottest_child_is_a_query(self, monkeypatch):
		from optimus.tests.call_tree_fakes import marker

		tree = _tree_for_screenshot()
		tree["children"][0]["children"] = [_sql_leaf()]

		html, _files = _render_overflowed(monkeypatch, marker(), json.dumps(tree))

		assert "common.py:6 &middot; looped_validate" in html
