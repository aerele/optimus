# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Tests for call_tree_json overflow handling in analyze._apply_overflow_or_pass."""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from optimus import analyze


def _big_tree(approx_kb):
	"""Build a JSON-serialized tree of approximately the given KB size."""
	leaves = []
	per_leaf = 200  # approximate bytes
	for i in range(int(approx_kb * 1024 / per_leaf)):
		leaves.append({
			"function": f"app.module.func_{i:05d}_with_some_padding_to_increase_size",
			"filename": f"apps/some_app/some/path/module_{i}.py",
			"lineno": i,
			"self_ms": float(i),
			"cumulative_ms": float(i),
			"kind": "python",
			"children": [],
		})
	return {
		"function": "<root>",
		"filename": "",
		"lineno": 0,
		"self_ms": 0,
		"cumulative_ms": 1000,
		"kind": "python",
		"children": leaves,
	}


def test_apply_overflow_below_threshold_returns_unchanged():
	tree_json = json.dumps({"function": "<root>", "children": [], "cumulative_ms": 0})
	result, overflow_url = analyze._apply_overflow_or_pass(
		tree_json, action_idx=0, docname="PS-001",
		write_file=lambda *a, **kw: "/files/x.json",
	)
	assert result == tree_json
	assert overflow_url is None


def test_apply_overflow_above_threshold_writes_the_file_and_keeps_a_fitted_tree():
	big = _big_tree(approx_kb=300)
	tree_json = json.dumps(big, default=str)
	assert len(tree_json) > 200_000

	def fake_write(filename, content, **kw):
		return f"/files/{filename}"

	result, overflow_url = analyze._apply_overflow_or_pass(
		tree_json, action_idx=0, docname="PS-001", write_file=fake_write,
	)
	assert overflow_url == "/files/optimus_call_tree_PS-001_action_0.json"
	assert len(result) < analyze.CALL_TREE_OVERFLOW_THRESHOLD_BYTES
	parsed = json.loads(result)
	assert parsed["_truncated"] is True
	assert big["children"][-1]["function"] in {c["function"] for c in parsed["children"]}  # the slowest is kept


def test_apply_overflow_falls_back_to_truncation_on_file_failure():
	big = _big_tree(approx_kb=300)
	tree_json = json.dumps(big, default=str)

	def failing_write(*a, **kw):
		raise RuntimeError("disk full")

	warnings = []
	result, overflow_url = analyze._apply_overflow_or_pass(
		tree_json, action_idx=2, docname="PS-001",
		write_file=failing_write, warnings_sink=warnings,
	)
	# Falls back to truncated tree, no overflow URL
	assert overflow_url is None
	parsed = json.loads(result)
	assert parsed.get("_truncated") is True
	# Warning recorded
	assert any("truncated" in w.lower() for w in warnings)


def test_apply_overflow_hard_sanity_guard_at_16mb():
	"""A 17MB JSON gets hard-truncated even before overflow attempt."""
	big_str = "x" * (17 * 1024 * 1024)
	tree_json = json.dumps({
		"_data": big_str,
		"function": "<root>",
		"children": [],
		"cumulative_ms": 0,
	})

	def never_called(*a, **kw):
		pytest.fail("file write should not be attempted past the hard guard")

	warnings = []
	result, overflow_url = analyze._apply_overflow_or_pass(
		tree_json, action_idx=0, docname="PS-001",
		write_file=never_called,
		warnings_sink=warnings,
		hard_max_bytes=16_000_000,
	)
	# Hard-truncated, no file
	parsed = json.loads(result)
	assert parsed.get("_truncated") is True
	assert any("16" in w or "hard guard" in w.lower() for w in warnings)


def test_hard_truncate_tree_keeps_top_n_frames():
	# Build a tree with many frames at varying cumulative_ms
	tree = {
		"function": "<root>",
		"filename": "",
		"lineno": 0,
		"self_ms": 0,
		"cumulative_ms": 1000,
		"kind": "python",
		"children": [
			{
				"function": f"f{i}",
				"filename": "u.py",
				"lineno": i,
				"self_ms": 0,
				"cumulative_ms": float(i),
				"kind": "python",
				"children": [],
			}
			for i in range(400)
		],
	}
	tree_json = json.dumps(tree)
	truncated_str = analyze._hard_truncate_tree(tree_json)
	truncated = json.loads(truncated_str)

	assert truncated["_truncated"] is True
	# 401 nodes (400 children and the root) go in; only the CALL_TREE_HARD_TRUNCATE_KEEP_FRAMES
	# with the largest cumulative_ms stay, so the slowest frames survive and the cheapest go.
	assert len(truncated["children"]) == analyze.CALL_TREE_HARD_TRUNCATE_KEEP_FRAMES
	functions = [c["function"] for c in truncated["children"]]
	assert "f399" in functions
	assert "f0" not in functions


def _persist_trees(monkeypatch, trees):
	"""``analyze._persist`` for one action per tree. Returns the session doc, the context and the
	names of the Files it inserted."""
	doc = MagicMock(notes="written by the user")
	inserted = []

	def get_doc(first, *args):
		if not isinstance(first, dict):
			return doc
		inserted.append(first["file_name"])
		return MagicMock(file_url=f"/private/files/{first['file_name']}")

	monkeypatch.setattr(analyze, "frappe", SimpleNamespace(
		get_doc=get_doc, db=SimpleNamespace(get_value=lambda *a: doc.notes, set_value=lambda *a, **kw: None)))
	monkeypatch.setattr(analyze, "safe_commit", lambda: None)
	monkeypatch.setattr(analyze.session, "get_jobs", lambda *a: [])
	context = analyze.AnalyzeContext("fake-session", "PS-001")
	context.actions = [{"call_tree_json": json.dumps(tree)} for tree in trees]
	analyze._persist("PS-001", context, [])
	return doc, context, inserted


def test_a_truncation_warning_is_stored_on_the_session(monkeypatch):
	doc, context, _inserted = _persist_trees(
		monkeypatch, [{"function": "<root>", "children": [], "x": "y" * 16_000_001}])

	assert any("hard-truncated" in w for w in context.warnings)  # the writer did report it
	assert "hard-truncated" in (doc.analyzer_warnings or "")


def test_two_overflowed_actions_get_their_own_file_name_and_warning_number(monkeypatch):
	doc, context, inserted = _persist_trees(monkeypatch, [_big_tree(300), _big_tree(300)])

	names = ["optimus_call_tree_PS-001_action_1.json", "optimus_call_tree_PS-001_action_2.json"]
	assert inserted == names
	assert [a["call_tree_overflow_file"] for a in context.actions] == [f"/private/files/{n}" for n in names]
	assert [line.split(":")[0] for line in doc.analyzer_warnings.splitlines()] == ["Action 1", "Action 2"]
