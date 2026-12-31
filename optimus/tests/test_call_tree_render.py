# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Call-tree rendering tests (renderer._render_call_tree_node / _panel):
hide [other: N frames] nodes, drop <sql> leaves, auto-open the hottest path
down to the first user-app frame and multi-action panel layout.
"""

import json
import re

import pytest

from optimus import renderer


def _node(fn, file, ms, children=None, self_ms=0, lineno=1):
	return {
		"function": fn, "filename": file, "lineno": lineno,
		"cumulative_ms": ms, "self_ms": self_ms, "children": children or [],
	}


def _tree():
	# framework spine (handle) → first user frame (looped_validate) → user
	# children + a synthetic [other] node + two sub-1ms <sql> leaves.
	return _node("handle", "frappe/handler.py", 100, [
		_node("looped_validate", "ugly_code/python/common.py", 95, [
			_node("_run_validations", "ugly_code/python/common.py", 90, []),
			{"function": "[other: 50 frames]", "filename": "", "lineno": 0,
			 "cumulative_ms": 4, "self_ms": 0, "children": []},
			_node("<sql>", "ugly_code/common.py", 0.3),
			_node("<sql>", "frappe/db.py", 0.2),
		]),
	])


def _open_state(html, fn):
	"""True/False whether frame `fn`'s <details> renders open; None if the frame isn't present."""
	m = re.search(
		r'<details class="[^"]*?"( open)?><summary><span class="frame-name">'
		+ re.escape(fn) + "<",
		html,
	)
	if not m:
		return None
	return bool(m.group(1))


def test_other_frames_node_is_dropped():
	html = renderer._render_call_tree_node(_tree(), parent_ms=100, depth=0)
	assert "[other:" not in html
	assert "50 frames" not in html


def test_more_frames_omitted_node_is_dropped():
	# The analyzer's deep-tree pruning placeholder "[N more frames omitted]" is a
	# synthetic collapse node with no callsite drop it like [other: N frames].
	tree = _node("handle", "frappe/handler.py", 100, [
		_node("looped_validate", "ugly_code/python/common.py", 95),
		{"function": "[208 more frames omitted]", "filename": "", "lineno": 0,
		 "cumulative_ms": 14, "self_ms": 0, "children": []},
	])
	html = renderer._render_call_tree_node(tree, parent_ms=100, depth=0)
	assert "more frames omitted" not in html
	assert "208" not in html
	assert "looped_validate" in html


def test_sql_leaves_dropped_from_tree():
	# ALL <sql> leaf siblings are dropped from the call-tree display no
	# summary line, no rows. The call tree shows only the Python hierarchy;
	# the queries themselves live in the Slowest-queries / per-action sections.
	tree = _node("handle", "frappe/handler.py", 100, [
		_node("looped_validate", "ugly_code/common.py", 50),
		_node("<sql>", "ugly_code/common.py", 40),   # 40ms still dropped
		_node("<sql>", "frappe/db.py", 0.3),
		_node("<sql>", "frappe/db.py", 0.2),
	])
	html = renderer._render_call_tree_node(tree, parent_ms=100, depth=0)
	assert "looped_validate" in html         # the real frame still renders
	assert "SQL quer" not in html            # no collapsed summary line
	assert "click to expand" not in html
	assert "&lt;sql&gt;" not in html         # no <sql> rows at all


def test_auto_opens_down_to_first_user_frame():
	html = renderer._render_call_tree_node(_tree(), parent_ms=100, depth=0)
	# framework root + the first user-app frame are auto-opened…
	assert _open_state(html, "handle") is True
	assert _open_state(html, "looped_validate") is True
	# …but a frame below the first user frame is collapsed.
	assert _open_state(html, "_run_validations") is False


def test_panel_intro_reworded():
	action = {
		"call_tree_json": json.dumps({"cumulative_ms": 100, "children": [_tree()]}),
		"duration_ms": 100,
		"action_label": "savedocs:Submit",
	}
	panel = renderer._render_call_tree_panel([action])
	assert "auto-open" in panel.lower()
	assert "Click any frame to expand its children" not in panel


def _act(label, dur, tree=None):
	return {
		"call_tree_json": json.dumps(
			{"cumulative_ms": dur, "children": [tree or _tree()]}
		),
		"duration_ms": dur,
		"action_label": label,
	}


def test_panel_single_action_keeps_legacy_layout():
	# One action → unchanged singular heading, label in the section-tag and
	# no per-action header (byte-compatible with the pre-v0.13 panel).
	panel = renderer._render_call_tree_panel([_act("solo", 900)])
	assert "Call tree (top action)" in panel
	assert "Call trees (top actions)" not in panel
	assert "call-tree-action-head" not in panel
	assert "solo" in panel


def test_panel_renders_top_three_slowest_actions():
	# v0.13: the panel surfaces the top-3 slowest actions, each as its own
	# labeled sub-tree; the 4th-slowest is dropped by the cap.
	acts = [
		_act("act_a", 5000),
		_act("act_b", 4000),
		_act("act_c", 3000),
		_act("act_d", 1000),
	]
	panel = renderer._render_call_tree_panel(acts)
	assert "Call trees (top actions)" in panel
	assert "3 slowest" in panel
	assert "act_a" in panel and "act_b" in panel and "act_c" in panel
	assert "act_d" not in panel  # 4th-slowest dropped by _CALL_TREE_MAX_ACTIONS
	assert panel.count('class="call-tree-action"') == 3
	assert "#1" in panel and "#2" in panel and "#3" in panel


def test_flat_top_action_does_not_hide_deep_action():
	# The core fix: a flat #1 action (an RQ-style loop) no longer hides the
	# deep framework→user hierarchy of the #2 action.
	flat = _node("bg_loop", "ugly_code/python/common.py", 6000, [
		_node("worker", "ugly_code/python/common.py", 200),
		_node("worker", "ugly_code/python/common.py", 190),
	])
	acts = [
		{"call_tree_json": json.dumps({"cumulative_ms": 6000, "children": [flat]}),
		 "duration_ms": 6000, "action_label": "flat_top"},
		{"call_tree_json": json.dumps({"cumulative_ms": 100, "children": [_tree()]}),
		 "duration_ms": 100, "action_label": "deep_second"},
	]
	panel = renderer._render_call_tree_panel(acts)
	assert "flat_top" in panel and "deep_second" in panel
	# the deep action's user frame renders its structure is no longer hidden
	assert "looped_validate" in panel


def test_panel_empty_when_only_background_jobs():
	# Nothing but jobs -> no call-tree section at all. Legacy "Background Job" is
	# excluded too, not just the normalised "RQ Job".
	acts = [
		{**_act("bg_a", 9000), "event_type": "RQ Job"},
		{**_act("bg_b", 8000), "event_type": "Background Job"},
	]
	assert renderer._render_call_tree_panel(acts) == ""


def test_slow_job_does_not_steal_a_top_n_slot():
	# The exclusion runs before ranking, so the slowest action being a job must
	# not consume one of the top-N slots. Here the job is #1 by duration; with it
	# dropped, the three slowest FOREGROUND actions render (not two + the job).
	acts = [
		{**_act("bg_slowest", 9000), "event_type": "RQ Job"},
		_act("http_a", 5000),
		_act("http_b", 4000),
		_act("http_c", 3000),
	]
	panel = renderer._render_call_tree_panel(acts)
	assert "bg_slowest" not in panel
	assert "http_a" in panel and "http_b" in panel and "http_c" in panel
	assert panel.count('class="call-tree-action"') == 3


def test_the_line_number_of_a_frame_is_escaped():
	html = renderer._render_call_tree_node(_node("fn", "a.py", 5, lineno="<b>"), parent_ms=5)

	assert "<b>" not in html and ":&lt;b&gt;" in html


def _marker_action(**marker):
	return {"call_tree_json": json.dumps({"_overflow": True, **marker}), "duration_ms": 1600,
		"action_label": "Submit Sales Invoice"}


def test_an_unreadable_overflow_marker_shows_a_note_without_its_path():
	# Sessions analyzed before 0.12.207 store only this pointer for a large tree.
	action = _marker_action(url="/private/files/tree<b>_action_0.json")

	html = renderer._render_call_tree_panel([action])

	assert "saved to a file that can no longer be read" in html and "Submit Sales Invoice" in html
	assert "tree&lt;b&gt;" not in html and "<b>" not in html
	assert "/private/files" not in html and "<a " not in html


def test_an_overflow_marker_without_a_url_shows_the_note():
	html = renderer._render_call_tree_panel([_marker_action()])

	assert "saved to a file that can no longer be read" in html


def test_drilldown_chain_strips_doctype_suffix():
	# _attach_action_context suffixes a hook finding's callsite.function with
	# " (DocType)" before the chain is built, but the pyinstrument tree holds the
	# raw name. The walk must strip the suffix or the origin lookup misses and the
	# chain wrongly comes back empty (which then shows only the def line).
	tree = _node("looped_validate", "ugly_code/common.py", 100, [
		_node("_check_user_exists", "ugly_code/common.py", 95, [], lineno=20),
	], lineno=8)
	cs = {"filename": "ugly_code/common.py", "function": "looped_validate (Sales Invoice)", "lineno": 8}
	chain = renderer._walk_drilldown_chain(tree, cs, tracked_apps=("ugly_code",))
	assert [c["function"] for c in chain] == ["_check_user_exists"]


def test_drilldown_chain_skips_other_frames():
	# v0.7.x: the finding call-chain breadcrumb must not walk into a synthetic
	# "[other: N frames]" node (you can't drill into a collapsed bucket).
	tree = _node("looped_validate", "ugly_code/common.py", 100, [
		_node("_check_user_exists", "ugly_code/common.py", 95, [
			{"function": "[other: 450 frames]", "filename": "", "lineno": 0,
			 "cumulative_ms": 90, "self_ms": 0, "children": []},
			_node("_maybe_log_user", "ugly_code/common.py", 5),
		], lineno=20),
	], lineno=8)
	chain = renderer._walk_drilldown_chain(
		tree,
		{"filename": "ugly_code/common.py", "lineno": 8, "function": "looped_validate"},
		tracked_apps=("ugly_code",),
	)
	fns = [c["function"] for c in chain]
	assert not any("[other" in f for f in fns), f"chain leaked [other]: {fns}"


def _unreadable_slowest():
	return {**_marker_action(url="/private/files/gone.json"), "duration_ms": 9000, "action_label": "slowest_one"}


def test_an_unreadable_slowest_action_keeps_its_place_and_says_so():
	html = renderer._render_call_tree_panel([_act("second", 400), _unreadable_slowest()])

	assert "saved to a file that can no longer be read" in html
	assert html.index("slowest_one") < html.index("second")  # it stays first in the ranking
	assert "inside the slowest action." not in html and "2 slowest" in html


def test_the_slowest_wording_is_dropped_when_the_slowest_action_is_not_shown():
	empty = {**_act("empty_slowest", 9000), "call_tree_json": json.dumps({"children": []})}

	one = renderer._render_call_tree_panel([empty, _act("second", 400)])
	two = renderer._render_call_tree_panel([empty, _act("second", 400), _act("third", 300)])

	assert "second" in one and "slowest" not in one and "top action" not in one
	assert "third" in two and "slowest" not in two and "top actions" not in two


def test_an_overflow_marker_with_a_readable_file_renders_its_tree(monkeypatch):
	from optimus.call_tree_store import CallTrees
	from optimus.tests.call_tree_fakes import FakeFiles, marker
	from optimus.tests.gate_fakes import DOCNAME

	files = FakeFiles().install(monkeypatch)
	files.add({"function": "<root>", "cumulative_ms": 100, "children": [_tree()]})
	action = {"call_tree_json": marker(), "duration_ms": 100, "action_label": "Submit Sales Invoice"}

	html = renderer._render_call_tree_panel([action], trees=CallTrees(DOCNAME))

	assert "looped_validate" in html and "can no longer be read" not in html


def test_a_tree_left_unread_by_the_budget_says_so(monkeypatch):
	from optimus import call_tree_store
	from optimus.tests.call_tree_fakes import FakeFiles, marker
	from optimus.tests.gate_fakes import DOCNAME

	files = FakeFiles().install(monkeypatch)
	files.add({"function": "<root>", "cumulative_ms": 100, "children": [_tree()]})
	monkeypatch.setattr(call_tree_store, "OVERFLOW_READ_BUDGET_BYTES", 0)
	action = {"call_tree_json": marker(), "duration_ms": 100, "action_label": "Submit Sales Invoice"}

	html = renderer._render_call_tree_panel([action], trees=call_tree_store.CallTrees(DOCNAME))

	assert "saved call trees of this session are too large together" in html
	assert "can no longer be read" not in html


_TREE_HELP = ("auto-opens", "click any", "cumulative time", "highlighted as hot")


@pytest.mark.parametrize("notes", [1, 2])
def test_the_intro_does_not_describe_a_tree_when_the_panel_holds_only_notes(notes):
	actions = [{**_unreadable_slowest(), "action_label": f"act_{i}"} for i in range(notes)]

	html = renderer._render_call_tree_panel(actions)

	assert "Hierarchical breakdown of where wall-clock time went inside" in html
	assert not [words for words in _TREE_HELP if words in html]


def test_the_intro_describes_the_tree_when_one_is_shown_next_to_a_note():
	html = renderer._render_call_tree_panel([_act("second", 400), _unreadable_slowest()])

	assert all(words in html for words in _TREE_HELP)
