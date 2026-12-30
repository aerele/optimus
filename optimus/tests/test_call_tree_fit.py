# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""A call tree too large for its action row is cut to fit and stays a tree the report and the
line-profile picker can read; the full tree goes to the attached File."""

import json
import random
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from optimus import analyze, safe_call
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


# --- what analyze stores and logs for a tree that was cut ---------------------


class _JobTimeout(Exception):
	pass


@pytest.fixture
def error_lines(monkeypatch):
	"""The lines written to the optimus log at ERROR, without the dedupe window."""
	import frappe

	lines = []
	monkeypatch.setattr(safe_call, "_claim_slot", lambda *a: True)
	monkeypatch.setattr(frappe, "logger", lambda name=None: SimpleNamespace(error=lines.append), raising=False)
	return lines


def _persist_one_big_tree(monkeypatch, insert_error):
	"""``analyze._persist`` for one action whose tree is too large for its row, with a File insert
	that raises ``insert_error``. Returns the session doc and the context."""
	doc = MagicMock(notes="written by the user", title="fake title")

	def get_doc(first, *args):
		if not isinstance(first, dict):
			return doc
		file_doc = MagicMock(file_url="/private/files/tree.json")
		file_doc.insert.side_effect = insert_error
		return file_doc

	monkeypatch.setattr(analyze, "frappe", SimpleNamespace(
		get_doc=get_doc, db=SimpleNamespace(get_value=lambda *a: doc.notes, set_value=lambda *a, **kw: None)))
	monkeypatch.setattr(analyze, "safe_commit", lambda: None)
	monkeypatch.setattr(analyze.session, "get_jobs", lambda *a: [])
	context = analyze.AnalyzeContext("fake-session", "PS-0001")
	context.actions = [{"idx": 0, "call_tree_json": json.dumps(_two_hot_subtrees())}]
	analyze._persist("PS-0001", context, [])
	return doc, context


def test_persist_stores_the_warnings_of_a_cut_tree_and_logs_a_failed_file_write(monkeypatch, error_lines):
	doc, context = _persist_one_big_tree(monkeypatch, OSError("disk full"))

	stored = doc.analyzer_warnings.splitlines()
	assert "Action 0: overflow file write failed; the full call tree is not kept" in stored
	assert any(line.startswith("Action 0: the call tree was truncated to its ") for line in stored)
	assert context.actions[0]["call_tree_overflow_file"] is None
	assert error_lines == [
		"optimus: could not save the full call tree of session PS-0001, action 0, as a File (OSError)"
	]


def test_persist_stores_the_truncation_warning_when_the_file_was_written(monkeypatch, error_lines):
	doc, context = _persist_one_big_tree(monkeypatch, None)

	assert doc.analyzer_warnings.startswith("Action 0: the call tree was truncated to its ")
	assert context.actions[0]["call_tree_overflow_file"] == "/private/files/tree.json"
	assert error_lines == []


def test_a_job_timeout_during_the_file_write_stops_the_analyze(monkeypatch):
	monkeypatch.setattr(safe_call, "job_timeout_types", lambda: (_JobTimeout,))

	with pytest.raises(_JobTimeout):
		_persist_one_big_tree(monkeypatch, _JobTimeout("deadline"))


def test_a_job_timeout_during_the_fit_is_raised_again(monkeypatch):
	def deadline(*args):
		raise _JobTimeout("deadline")

	monkeypatch.setattr(safe_call, "job_timeout_types", lambda: (_JobTimeout,))
	monkeypatch.setattr(analyze, "fit_call_tree", deadline)

	with pytest.raises(_JobTimeout):
		_apply(json.dumps(_two_hot_subtrees()))


def test_a_failed_fit_logs_the_exception_type(error_lines):
	_apply("{" * (_LIMIT + 1))

	assert error_lines == [
		"optimus: could not fit the call tree of action 3 (JSONDecodeError); tree hard-truncated"
	]


def _forty_frames():
	return _root(*[_frame(f"f{i}", 100 - i) for i in range(39)])


def test_a_small_tree_over_the_limit_is_still_cut():
	fitted, captured, kept = fit_call_tree(_forty_frames(), 2_000)

	assert captured == 40 and 1 < kept < 40 and len(fitted) < 2_000


def test_a_fit_stops_at_the_root():
	_fitted, captured, kept = fit_call_tree(_forty_frames(), 1)

	assert (captured, kept) == (40, 1)  # the root alone is as far as it goes, over the limit or not
