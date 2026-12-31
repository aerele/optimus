# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Tests for the fields in api.export_session output shape."""

import inspect
import json
import sys
from types import SimpleNamespace

import pytest

from optimus import api, call_tree_store
from optimus.renderer.index_recipes import _explain_index_names
from optimus.tests.call_tree_fakes import URL, FakeFiles, marker
from optimus.tests.gate_fakes import (
	DOCNAME,
	OWNER,
	SESSION_UUID,
	fake_session_doc,
	install,
	make_fake_frappe,
	session_row,
)


def test_export_session_source_includes_new_fields():
	src = inspect.getsource(api.export_session)
	# These field names should appear in the export logic
	assert "total_python_ms" in src
	assert "total_sql_ms" in src
	assert "hot_frames" in src
	assert "session_time_breakdown" in src
	assert "call_tree" in src


def _exported_trees(monkeypatch, content, rows, durations=None, more_files=()):
	"""``export_session``'s ``call_tree`` for actions whose rows hold ``rows``; the File behind
	the marker holds ``content``."""
	actions = [
		SimpleNamespace(
			idx=idx,
			action_label="a",
			event_type="HTTP Request",
			http_method="POST",
			path="/p",
			recording_uuid="r",
			duration_ms=(durations or {}).get(idx, 1),
			queries_count=0,
			query_time_ms=0,
			slowest_query_ms=0,
			call_tree_json=row,
			call_tree_overflow_file=URL,
		)
		for idx, row in enumerate(rows, 1)
	]
	doc = fake_session_doc(
		user=OWNER,
		title="Checkout",
		status="Ready",
		started_at=None,
		stopped_at=None,
		total_duration_ms=1,
		total_requests=1,
		total_queries=1,
		total_query_time_ms=1,
		analyzer_warnings=None,
		top_queries_json="[]",
		actions=actions,
	)
	fake = make_fake_frappe(sessions={SESSION_UUID: session_row()}, docs={DOCNAME: doc})
	lookup = fake.db.get_value
	fake.db.get_value = lambda doctype, filters=None, fieldname="name", as_dict=False, **kw: (
		{"name": DOCNAME} if as_dict and fieldname == "name" else lookup(doctype, filters, fieldname, as_dict)
	)
	install(monkeypatch, fake)
	monkeypatch.setattr(api, "_require_session_permission", lambda *a, **kw: DOCNAME)
	monkeypatch.setattr(api.ratelimit, "enforce_user_rate_limit", lambda *a, **kw: None)
	monkeypatch.setattr(api, "_export_index_advice", lambda findings, tables: None)
	files = FakeFiles().install(monkeypatch)
	files.add(content)
	for url in more_files:
		files.add(content, url)
	return [a["call_tree"] for a in api.export_session(session_uuid=SESSION_UUID)["actions"]]


def test_export_reads_the_tree_behind_a_marker(monkeypatch):
	tree = {"function": "<root>", "children": [{"function": "fake_save", "children": []}]}

	assert _exported_trees(monkeypatch, tree, [marker()]) == [tree]


def test_export_marks_a_marker_whose_file_cannot_be_read(monkeypatch):
	assert _exported_trees(monkeypatch, None, [marker()]) == [
		{"_overflow": True, "url": URL, "unavailable": True}
	]


def test_export_says_when_a_tree_was_left_unread_by_the_budget(monkeypatch):
	tree = {"function": "<root>", "children": []}
	other = "/private/files/optimus_call_tree_SESS-1_action_2.json"
	monkeypatch.setattr(call_tree_store, "OVERFLOW_READ_BUDGET_BYTES", len(json.dumps(tree)))

	# The second action is the slower one, so the budget goes to it.
	first, second = _exported_trees(
		monkeypatch, tree, [marker(), marker(other)], durations={2: 900}, more_files=[other]
	)

	assert second == tree
	assert first == {
		"_overflow": True,
		"url": URL,
		"unavailable": True,
		"reason": "saved_call_trees_too_large_together",
	}


def test_export_marks_a_tree_that_the_response_cannot_hold(monkeypatch):
	tree = {"function": "<root>", "children": []}
	monkeypatch.setattr(api, "_fits_in_a_json_response", lambda tree: False)

	assert _exported_trees(monkeypatch, tree, [marker()]) == [
		{"_overflow": True, "url": URL, "unavailable": True, "reason": "call_tree_too_deep_for_json"}
	]


@pytest.mark.parametrize("depth", [3, 480])
def test_the_export_response_can_always_be_written_as_json(monkeypatch, depth):
	node = '{"function": "f", "children": ['
	content = node * depth + "]}" * depth

	(exported,) = _exported_trees(monkeypatch, content, [marker()])

	# Frappe 15 writes its response with json: two containers here, then the list and the action.
	json.dumps({"message": {"actions": [{"call_tree": exported}]}})
	# Python 3.10 and 3.11 count that nesting against the recursion limit, so the deep tree is
	# left out there.
	left_out = depth == 480 and sys.version_info < (3, 12)
	assert (exported.get("reason") == "call_tree_too_deep_for_json") is left_out
	assert left_out or exported["function"] == "f"


def test_export_keeps_a_cut_tree_and_an_inline_tree_as_stored(monkeypatch):
	cut = {"function": "<root>", "children": [], "_truncated": True}
	inline = {"function": "<root>", "children": []}

	out = _exported_trees(monkeypatch, {"function": "full"}, [json.dumps(cut), json.dumps(inline), None])

	assert out == [cut, inline, []]


_PG_ROW = {
	"Node Type": "Index Scan", "Index Name": "email_index", "Plan Rows": 1,
	"Index Cond": "(email = 'jane@example.com'::text)",
	"Plans": [{"Node Type": "Seq Scan", "Filter": "(token = 's3cret'::text)"}],
}
_MARIADB_ROW = {"table": "tabUser", "type": "ALL", "Extra": "Using where"}


def _exported_details(monkeypatch, details):
	"""``export_session`` for a session whose findings hold ``details``."""
	findings = [
		SimpleNamespace(
			idx=idx, finding_type="Full Table Scan", severity="High", title="t", customer_description="d",
			technical_detail_json=json.dumps(detail), estimated_impact_ms=1.0, affected_count=1, action_ref="0",
		)
		for idx, detail in enumerate(details, 1)
	]
	doc = fake_session_doc(
		user=OWNER, title="Checkout", status="Ready", started_at=None, stopped_at=None, total_duration_ms=1,
		total_requests=1, total_queries=1, total_query_time_ms=1, analyzer_warnings=None, top_queries_json="[]",
		findings=findings,
	)
	fake = make_fake_frappe(sessions={SESSION_UUID: session_row()}, docs={DOCNAME: doc})
	# Real frappe returns a dict for one fieldname with as_dict=True; the shared fake a string.
	lookup = fake.db.get_value
	fake.db.get_value = lambda doctype, filters=None, fieldname="name", as_dict=False, **kw: (
		{"name": DOCNAME} if as_dict and fieldname == "name" else lookup(doctype, filters, fieldname, as_dict)
	)
	install(monkeypatch, fake)
	monkeypatch.setattr(api, "_require_session_permission", lambda *a, **kw: DOCNAME)
	monkeypatch.setattr(api.ratelimit, "enforce_user_rate_limit", lambda *a, **kw: None)
	monkeypatch.setattr(api, "_export_index_advice", lambda findings, tables: None)
	exported = api.export_session(session_uuid=SESSION_UUID)
	return [f["technical_detail"] for f in exported["findings"]]


def test_export_keeps_only_the_structure_of_a_stored_postgres_plan(monkeypatch):
	(detail,) = _exported_details(monkeypatch, [{"explain_row": _PG_ROW, "table": "tabUser"}])

	assert detail["explain_row"] == {"Node Type": "Index Scan", "Index Name": "email_index", "Plan Rows": 1}
	assert detail["table"] == "tabUser"
	assert "jane@example.com" not in json.dumps(detail) and "s3cret" not in json.dumps(detail)
	assert _explain_index_names(detail["explain_row"]) == _explain_index_names(_PG_ROW) != []


def test_export_leaves_other_details_as_they_are(monkeypatch):
	details = [{"explain_row": _MARIADB_ROW}, {"explain_row": "ALL"}, {"explain_row": None}, ["a list"], {}]

	assert _exported_details(monkeypatch, details) == details
