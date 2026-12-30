# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""A call tree too large for its action row is cut to fit and stays a tree the report and the
line-profile picker can read; the full tree goes to the attached File."""

import json
import random

import pytest

from optimus import analyze
from optimus.call_tree_fit import SQL_TEXT_MAX_CHARS, fit_call_tree
from optimus.line_profile import picker
from optimus.renderer import call_tree_renderer

_LIMIT = analyze.CALL_TREE_OVERFLOW_THRESHOLD_BYTES
_APP_FILE = "apps/my_app/my_app/overrides/sales_invoice_with_a_long_name.py"


def _frame(function, ms, *children, filename=_APP_FILE):
	return {
		"function": function, "filename": filename, "lineno": 1, "self_ms": 0, "cumulative_ms": ms,
		"kind": "python", "children": list(children),
	}


def _sql(number, ms=2, text_chars=900):
	return {
		"function": "<sql>", "filename": f"{_APP_FILE}:123", "lineno": None, "self_ms": ms, "cumulative_ms": ms,
		"kind": "sql", "query_normalized": "S" * text_chars + str(number), "query_count": 1,
		"explain_flags": ["full_scan"], "partial_match": False, "children": [],
	}


def _root(*children):
	return _frame("<root>", sum(c["cumulative_ms"] for c in children), *children, filename="")


def _walk(node):
	yield node
	for child in node.get("children") or []:
		yield from _walk(child)


def _apply(tree_json, write_file=lambda name, content: f"/private/files/{name}"):
	warnings = []
	stored, url = analyze._apply_overflow_or_pass(
		tree_json, action_idx=3, docname="PS-0001", write_file=write_file, warnings_sink=warnings,
	)
	return stored, url, warnings


def _disk_full(name, content):
	raise RuntimeError("disk full")


def test_a_tree_under_the_limit_is_not_changed():
	tree = _root(_frame("validate", 5, _sql(1, text_chars=50)))
	fitted, captured, kept = fit_call_tree(json.loads(json.dumps(tree)), _LIMIT)
	assert json.loads(fitted) == tree
	assert captured == kept == 2


def test_long_sql_text_is_cut_before_anything_is_dropped():
	tree = _root(_frame("validate", 900, *[_sql(i) for i in range(300)]))
	fitted, captured, kept = fit_call_tree(tree, _LIMIT)
	out = json.loads(fitted)
	texts = [n["query_normalized"] for n in _walk(out) if n["kind"] == "sql"]
	assert len(texts) == 300 and all(t == "S" * SQL_TEXT_MAX_CHARS + "..." for t in texts)
	assert captured == kept == 2 and "_truncated" not in out


def test_sql_leaves_go_before_any_python_frame():
	python = [_frame(f"py_{i}", 1) for i in range(59)]
	stored, url, warnings = _apply(json.dumps(_root(_frame("top", 990, *[_sql(i) for i in range(440)], *python))))
	out = json.loads(stored)
	assert len(stored) < _LIMIT and url
	assert [n["function"] for n in _walk(out)][-59:] == [f"py_{i}" for i in range(59)]
	assert not any(n["kind"] == "sql" for n in _walk(out))
	assert warnings == [] and "_truncated" not in out


def _two_hot_subtrees():
	def subtree(name, ms):
		cold = [_frame(f"{name}_cold_{i}", ms / 2000) for i in range(900)]
		return _frame(name, ms, _frame(f"{name}_hot", ms * 0.9), *cold)

	return _root(subtree("one", 900), subtree("two", 880))


@pytest.mark.parametrize("writer,failure", [
	(lambda name, content: f"/private/files/{name}", None),
	(_disk_full, "Action 3: overflow file write failed; the full call tree is not kept"),
	(None, "Action 3: no overflow writer; the full call tree is not kept"),
], ids=["written", "write fails", "no writer"])
def test_each_hot_subtree_keeps_its_hot_child(writer, failure):
	stored, url, warnings = _apply(json.dumps(_two_hot_subtrees()), writer)
	out = json.loads(stored)
	names = {n["function"] for n in _walk(out)}
	assert {"one", "one_hot", "two", "two_hot"} <= names
	assert _LIMIT // 2 < len(stored) < _LIMIT
	captured, kept = out["_captured_frames"], out["_kept_frames"]
	assert out["_truncated"] and captured == 1805 and 1 < kept < captured
	truncated = f"Action 3: the call tree was truncated to its {kept} slowest of {captured} frames"
	assert warnings == [w for w in (failure, truncated) if w]
	assert bool(url) == (failure is None)


def test_the_full_tree_is_what_goes_to_the_file():
	tree_json = json.dumps(_two_hot_subtrees())
	files = {}

	def write_file(name, content):
		files[name] = content
		return f"/private/files/{name}"

	_stored, url, _warnings = _apply(tree_json, write_file)
	assert files == {"optimus_call_tree_PS-0001_action_3.json": tree_json.encode("utf-8")}
	assert url == "/private/files/optimus_call_tree_PS-0001_action_3.json"


def test_each_cut_leaves_one_collapse_node_with_the_omitted_time():
	children = [_frame(f"f{i}", 1000 - i) for i in range(900)]
	fitted, _captured, kept = fit_call_tree(_root(_frame("top", 990, *children)), 60_000)
	top = json.loads(fitted)["children"][0]
	*real, summary = top["children"]
	assert [c["function"] for c in real] == [f"f{i}" for i in range(kept - 2)]  # the root and top are kept too
	omitted = children[kept - 2:]
	assert summary["function"] == f"[{len(omitted)} more frames omitted]"
	assert summary["cumulative_ms"] == summary["self_ms"] == sum(c["cumulative_ms"] for c in omitted)
	assert call_tree_renderer._ct_is_other_frame(summary["function"])


def test_random_trees_always_fit():
	rng = random.Random(1)
	for _ in range(30):
		nodes = [_frame("<root>", 100)]
		for i in range(400):
			parent = rng.choice(nodes)
			child = _frame(f"n{i}", round(rng.random() * 110, 3))
			parent["children"].append(child)
			nodes.append(child)
		fitted, captured, kept = fit_call_tree(nodes[0], 20_000)
		assert len(fitted) < 20_000 and captured == 401 and 1 < kept < 401
		assert sum(1 for n in _walk(json.loads(fitted)) if not n["function"].startswith("[")) == kept


def test_a_fitted_tree_still_renders_and_feeds_the_line_profile_picker():
	hook = _frame("validate_credit_limit", 1500, *[_sql(i) for i in range(300)])
	stored, url, _warnings = _apply(json.dumps(_root(hook)))
	assert len(stored) < _LIMIT and url
	html = call_tree_renderer._render_call_tree_panel([{
		"action_label": "Submit Sales Invoice", "duration_ms": 1600.0, "event_type": "HTTP Request",
		"call_tree_json": stored,
	}])
	assert "validate_credit_limit" in html
	candidates = picker._build_tree_indented_candidates([json.loads(stored)])
	assert [c["qualname"] for c in candidates] == ["validate_credit_limit"]


def test_a_tree_that_cannot_be_fitted_is_hard_truncated():
	stored, url, warnings = _apply("{" * (_LIMIT + 1))
	assert json.loads(stored)["_parse_failed"] and url
	assert warnings == ["Action 3: the call tree could not be fitted; tree hard-truncated"]
