# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""What a finding's drill-down says when it has no call path to draw.

"No deeper user-code frame" is printed only when the stored call tree shows it. The trees
here go through the product's own prune, cap and cut steps, with their default settings.
"""

import json
import types

import pytest

from optimus import analyze, renderer
from optimus.analyzers import call_tree
from optimus.renderer import finding_enrichment
from optimus.tests.test_render_drilldown import _action, _doc, _finding

APP_FILE = "ugly_code/python/common.py"
NO_DEEPER_CODE = "no deeper user-code frame"
LEFT_OUT = "were left out of the stored call tree"
ELSEWHERE = "deeper user code below"


def _frame(function, ms, *children, filename=APP_FILE, lineno=6):
	return {
		"function": function, "filename": filename, "lineno": lineno, "kind": "python",
		"self_ms": max(0, ms - sum(c["cumulative_ms"] for c in children)),
		"cumulative_ms": ms, "children": list(children),
	}


def _framework(function, ms, *children):
	return _frame(function, ms, *children, filename="frappe/model/document.py", lineno=42)


def _tree(*children):
	return _frame("<root>", sum(c["cumulative_ms"] for c in children), *children, filename="", lineno=0)


def _analyzed(profile, calls=()):
	"""``(findings, stored tree)`` the call tree analyzer gives for ``profile``."""
	wall_ms = profile["cumulative_ms"]
	context = types.SimpleNamespace(
		actions=[{"idx": 0, "action_label": "POST /x", "duration_ms": wall_ms}], warnings=[],
	)
	result = call_tree.analyze([{"pyi_session": profile, "calls": list(calls)}], context)
	return result.findings, json.loads(context.actions[0]["call_tree_json"])


def _names(node):
	return [node["function"]] + [name for child in node["children"] for name in _names(child)]


def _render_tree(tree, function="build_rows", filename=APP_FILE):
	finding = _finding(filename, function, 6)
	return renderer.render_raw(_doc([_action("POST /x", "r0", 1000, tree)], [finding]), recordings=[])


def _render_analyzed(findings, tree):
	[found] = [f for f in findings if f["finding_type"] == "Slow Hot Path"]
	assert json.loads(found["technical_detail_json"])["function"] == "build_rows"
	finding = types.SimpleNamespace(**found, llm_fix_json=None)
	return renderer.render_raw(_doc([_action("POST /x", "r0", 1000, tree)], [finding]), recordings=[])


class TestCallsLeftOutOfTheTree:
	def test_pruned_user_calls(self):
		findings, tree = _analyzed(_tree(_frame("build_rows", 1000, _frame("format_row", 4))))
		assert "format_row" not in _names(tree) and "[other: 1 frames]" in _names(tree)

		html = _render_analyzed(findings, tree)

		assert NO_DEEPER_CODE not in html
		assert LEFT_OUT in html and "<code>build_rows</code>" in html

	def test_user_calls_pruned_below_a_framework_call(self):
		findings, tree = _analyzed(_tree(
			_frame("build_rows", 1000, _framework("get_doc", 900, _frame("on_load", 4)))
		))
		assert "on_load" not in _names(tree)

		html = _render_analyzed(findings, tree)

		assert NO_DEEPER_CODE not in html and LEFT_OUT in html

	def test_user_calls_over_the_node_cap(self):
		# The hotter ERPNext call holds enough different queries to use up the default cap.
		calls = [{
			"duration": 1.0, "normalized_query": f"SELECT `field_{i}` FROM `tabItem`",
			"stack": [
				{"function": "build_rows", "filename": APP_FILE, "lineno": 6},
				{"function": "get_item_details", "filename": "erpnext/stock/get_item_details.py", "lineno": 42},
			],
		} for i in range(call_tree.DEFAULT_TREE_NODE_CAP)]
		erpnext_call = _frame("get_item_details", 600, filename="erpnext/stock/get_item_details.py", lineno=42)
		findings, tree = _analyzed(_tree(_frame("build_rows", 1000, erpnext_call, _frame("format_row", 300))), calls)
		names = _names(tree)
		assert "format_row" not in names and not any(name.startswith("[other") for name in names)
		assert names[-1] == "[1 more frames omitted]"

		html = _render_analyzed(findings, tree)

		assert NO_DEEPER_CODE not in html and LEFT_OUT in html

	def test_user_calls_cut_to_fit_the_row(self):
		hot = [_frame(f"hot_{i}", 100, lineno=i + 1) for i in range(2000)]
		full = _tree(_frame("build_rows", 1000, _frame("format_row", 50)), *hot)
		row, _url = analyze._apply_overflow_or_pass(
			json.dumps(full), 1, "PS-dd", write_file=lambda name, content: name
		)
		tree = json.loads(row)
		assert tree["_truncated"] and "build_rows" in row and "format_row" not in row

		html = _render_tree(tree)

		assert NO_DEEPER_CODE not in html and LEFT_OUT in html


class TestDeeperUserCodeInTheTree:
	@pytest.mark.parametrize("children", [
		[_frame("format_row", 50)],
		[_framework("get_doc", 600), _frame("format_row", 300)],
		[_framework("get_doc", 900, _framework("run_method", 800, _frame("on_load", 700)))],
	], ids=["under-the-signal-floor", "cooler-than-a-framework-call", "behind-framework-code"])
	def test_it_is_not_denied(self, children):
		html = _render_tree(_tree(_frame("build_rows", 1000, *children)))

		assert NO_DEEPER_CODE not in html and LEFT_OUT not in html
		assert ELSEWHERE in html

	@pytest.mark.parametrize("order", [1, -1])
	def test_every_call_of_the_function_counts(self, order):
		html = _render_tree(_tree(*[
			_frame("build_rows", 500),
			_framework("get_doc", 500, _frame("build_rows", 400, _framework("save", 300, _frame("on_load", 200)))),
		][::order]))

		assert NO_DEEPER_CODE not in html and ELSEWHERE in html

	def test_a_function_of_the_same_name_in_another_file_does_not_count(self):
		other = _frame("build_rows", 500, _frame("format_row", 300), filename="other_app/api/common.py")

		html = _render_tree(_tree(_frame("build_rows", 1000), other))

		assert NO_DEEPER_CODE in html and ELSEWHERE not in html


class TestTheClaimNeedsATreeThatShowsIt:
	def test_control_only_framework_calls_keep_the_text(self):
		findings, tree = _analyzed(_tree(_frame("build_rows", 1000, _framework("get_doc", 900))))

		html = _render_analyzed(findings, tree)

		assert f"{NO_DEEPER_CODE} - <code>build_rows</code> calls framework code directly" in html
		assert LEFT_OUT not in html and ELSEWHERE not in html

	def test_calls_left_out_elsewhere_keep_the_text(self):
		tree = _tree(_frame("build_rows", 1000), _frame("[other: 3 frames]", 5, filename="", lineno=0))

		html = _render_tree(tree)

		assert NO_DEEPER_CODE in html and LEFT_OUT not in html

	def test_a_built_in_or_library_call_is_not_user_code(self, monkeypatch):
		from optimus.analyzers import base

		monkeypatch.setattr(base, "installed_apps_allowlist", lambda: frozenset({"frappe", "ugly_code"}))
		tree = _tree(_frame(
			"build_rows", 1000,
			_frame("sleep", 50, filename="<built-in>", lineno=0),
			_frame("decode", 50, filename="json/decoder.py"),
		))

		html = _render_tree(tree)

		assert NO_DEEPER_CODE in html and ELSEWHERE not in html

	def test_a_query_is_not_user_code(self):
		call = {
			"duration": 20.0, "normalized_query": "SELECT ?",
			"stack": [{"function": "build_rows", "filename": APP_FILE, "lineno": 6}],
		}
		_findings, tree = _analyzed(_tree(_frame("build_rows", 1000)), [call])
		assert "<sql>" in _names(tree)

		html = _render_tree(tree)

		assert NO_DEEPER_CODE in html and ELSEWHERE not in html

	def test_a_function_that_is_not_in_the_tree_gets_no_claim(self):
		findings, tree = _analyzed(_tree(_frame("other_work", 1000, _frame("build_rows", 4))))
		assert findings and "build_rows" not in _names(tree)

		html = _render_tree(tree)

		assert NO_DEEPER_CODE not in html and "Drill-down" not in html

	def test_a_function_of_another_app_never_answers_for_a_missing_one(self):
		tree = _tree(_frame("build_rows", 1000, filename="other_app/api/common.py"))

		html = _render_tree(tree)

		assert NO_DEEPER_CODE not in html and "Drill-down" not in html

	def test_an_old_flat_tree_gets_no_claim(self):
		full = _tree(_frame("build_rows", 1000, _frame("format_row", 50)))
		tree = json.loads(analyze._hard_truncate_tree(json.dumps(full)))
		assert "build_rows" in _names(tree)

		html = _render_tree(tree)

		assert NO_DEEPER_CODE not in html and "Drill-down" not in html

	@pytest.mark.parametrize("children", [None, "x", [None, 3, "y"]])
	def test_a_malformed_subtree_never_raises(self, children):
		tree = _tree(dict(_frame("build_rows", 1000), children=children))
		detail = {"callsite": {"filename": APP_FILE, "function": "build_rows"}}

		finding_enrichment._attach_drilldown_chains(
			[{"action_ref": "0", "technical_detail": detail}],
			[{"idx": 0, "call_tree_json": json.dumps(tree)}],
		)
