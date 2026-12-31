# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""The ORM call behind a repeated query and the advice that fits it. Frame names are from
Frappe 15.0, 15.83, 16.0 and 16.65."""

import json

import pytest

from optimus.analyzers import n_plus_one, redundant_calls
from optimus.analyzers.base import AnalyzeContext, walk_callsite
from optimus.analyzers.orm_calls import orm_call

USER = {"filename": "apps/myapp/myapp/api.py", "lineno": 12, "function": "run"}
INIT, DB, DOC = "frappe/__init__.py", "frappe/database/database.py", "frappe/model/document.py"
QB = ("frappe/query_builder/utils.py", "execute_query")
WRAP = ("optimus/capture.py", "wrapped")
TYPED = ("frappe/utils/typing_validations.py", "wrapper")

STACKS = {
	"sql": [],
	"qb": [QB],
	"get_value": [(DB, "get_value"), (DB, "get_values"), QB],
	"get_all": [(INIT, "get_all"), (INIT, "get_list"), ("frappe/model/db_query.py", "execute")],
	"get_list": [(INIT, "get_list"), ("frappe/model/qb_query.py", "execute"), QB],
	"exists": [(DB, "exists"), (DB, "get_value"), (DB, "get_values"), QB],
	"count": [(DB, "count"), QB],
	"set_value": [(DB, "set_value"), QB],
	"db.delete": [(DB, "delete"), QB],
	"delete": [(DOC, "delete"), ("frappe/model/delete_doc.py", "delete_doc")],
	"delete_doc": [(INIT, "delete_doc"), ("frappe/model/delete_doc.py", "delete_doc"), (DB, "delete"), QB],
	"get_doc": [WRAP, TYPED, (DOC, "get_doc_str"), (DOC, "__init__"), (DOC, "load_from_db")],
	"get_cached_value": [(DOC, "get_cached_value"), (DOC, "get_cached_doc"), (DOC, "get_doc_str")],
	"save": [(DOC, "save"), (DOC, "_save"), (DOC, "db_update")],
	"submit": [TYPED, (DOC, "submit"), (DOC, "_submit"), (DOC, "save")],
}


def _stack(frames, user=USER):
	return [{"filename": "frappe/app.py", "lineno": 1, "function": "application"}, user] + [
		{"filename": f, "lineno": 5, "function": fn} for f, fn in frames
	]


@pytest.mark.parametrize("name", STACKS)
def test_the_first_frappe_frame_below_the_users_line_names_the_call(name):
	stack = _stack(STACKS[name])
	assert orm_call(stack, walk_callsite(stack)) == name


def test_frappe_15_get_doc_has_other_frames():
	stack = _stack([WRAP, (INIT, "get_doc"), (DOC, "get_doc"), (DOC, "__init__"), (DOC, "load_from_db"), (DB, "get_value")])
	assert orm_call(stack, walk_callsite(stack)) == "get_doc"


@pytest.mark.parametrize("frames", [
	[("frappe/utils/nestedset.py", "rebuild_tree"), QB],
	[("frappe/desk/reportview.py", "get_list"), QB],
	[("frappe/model/rename_doc.py", "rename_doc"), (DB, "set_value"), QB],
	[(DOC, "run_method"), QB],
])
def test_another_frappe_function_is_no_orm_call(frames):
	stack = _stack(frames)
	assert orm_call(stack, walk_callsite(stack)) is None


@pytest.mark.parametrize("stack", [
	None, [], [None], [{"filename": None}], "x", [USER, None], [USER, {"filename": DOC, "function": ["save"]}],
])
def test_a_malformed_stack_gives_no_call(stack):
	assert orm_call(stack, USER) is None


@pytest.mark.parametrize("raw", [None, lambda i: "SELECT * FROM `tabOrder` WHERE `name` = 'O1'"])
def test_a_get_last_doc_loop_is_never_told_to_read_one_document_for_all(raw):
	frames = [(DOC, "get_last_doc"), (DOC, "get_doc_str"), (DOC, "load_from_db")]
	hint = _finding("get_last_doc", raw=raw, frames=frames)[1]["fix_hint"]
	assert "If the filters are the same each time" in hint and "newest row for each key" in hint


@pytest.mark.parametrize("name", ["set_value", "save"])
def test_the_bulk_update_advice_mentions_the_document_cache(name):
	assert "document cache" in _finding(name, query=UPDATE)[1]["fix_hint"]


def _finding(name, query="SELECT `email` FROM `tabItem` WHERE `name` = ?", raw=None, n=30, frames=None, **call):
	calls = [
		{"query": raw(i) if raw else query.replace("?", f"'I{i}'"), "normalized_query": query, "duration": 2.0,
		 "stack": _stack(STACKS[name] if frames is None else frames), **call}
		for i in range(n)
	]
	rec = {"uuid": "r", "path": "/", "cmd": "", "event_type": "HTTP Request", "duration": 100, "calls": calls}
	found = n_plus_one.analyze([rec], AnalyzeContext(session_uuid="t", docname="t")).findings
	assert len(found) == 1
	return found[0], json.loads(found[0]["technical_detail_json"])


UPDATE = "UPDATE `tabItem` SET `note`=? WHERE `name`=?"
ADVICE = [
	("get_value", None, ["frappe.get_all()", "dict"]),
	("get_all", None, ["one frappe.get_all()"]),
	("get_list", None, ["frappe.get_list()", "permission checks"]),
	("exists", None, ["set"]),
	("count", None, ["Count and groupby"]),
	("get_doc", None, ["frappe.get_all()", "child table", "frappe.get_doc()"]),
	("get_cached_value", None, ["frappe.get_all()"]),
	("set_value", UPDATE, ["frappe.db.set_value()", "frappe.db.bulk_update()", "Frappe 15.50 or later"]),
	("db.delete", "DELETE FROM `tabItem` WHERE `parent`=?", ["one frappe.db.delete()"]),
	("sql", UPDATE, ["one statement"]),
	("qb", UPDATE, ["one statement"]),
	("sql", None, ["one query"]),
]


@pytest.mark.parametrize(("name", "query", "words"), ADVICE)
def test_the_advice_names_the_call_that_fits(name, query, words):
	finding, detail = _finding(name, **({"query": query} if query else {}))
	assert detail["orm_call"] == name
	for word in words:
		assert word in detail["fix_hint"], detail["fix_hint"]
	assert "myapp/api.py:12" in detail["fix_hint"]


@pytest.mark.parametrize("name", ["set_value", "db.delete", "sql", "qb"])
def test_a_write_loop_gets_no_advice_for_reads(name):
	finding, detail = _finding(name, query=UPDATE)
	text = detail["fix_hint"] + finding["customer_description"]
	assert "get_all" not in text and "fetch" not in text and "writes its rows" in finding["customer_description"]


def test_a_get_list_loop_is_never_sent_to_get_all():
	hint = _finding("get_list")[1]["fix_hint"]
	assert "one frappe.get_all()" not in hint and "skips" in hint


@pytest.mark.parametrize("name", ["get_value", "get_doc", "get_all", "sql"])
def test_the_same_query_every_time_is_read_once(name):
	hint = _finding(name, raw=lambda i: "SELECT `email` FROM `tabItem` WHERE `name` = 'I1'")[1]["fix_hint"]
	assert "before the loop" in hint and '"in" filter' not in hint
	assert ("get_cached" in hint) == (name in ("get_value", "get_doc"))


@pytest.mark.parametrize("extra", [
	{"raw": lambda i: "SELECT `email` FROM `tabItem` WHERE `api_key` = '<REDACTED>'"},
	{"raw": lambda i: "SELECT `email` FROM `tabItem` WHERE `name` = ?", "optimus_literals_masked": True},
	{"raw": lambda i: "SELECT `email` FROM `tabItem` WHERE `name` = ?"},
	{"raw": lambda i: ""},
])
def test_hidden_values_never_count_as_the_same_query(extra):
	assert '"in" filter' in _finding("get_value", **extra)[1]["fix_hint"]


def test_an_unknown_frappe_function_keeps_the_general_advice():
	finding, detail = _finding(None, frames=[("frappe/utils/nestedset.py", "rebuild_tree"), QB])
	assert detail["orm_call"] is None and "classic N+1 pattern" in detail["fix_hint"]


@pytest.mark.parametrize("name", ["save", "submit", "delete_doc", "delete"])
def test_no_projected_time_for_a_call_that_cannot_be_batched(name):
	detail = _finding(name, query=UPDATE)[1]
	assert detail["projected_total_ms"] is None and detail["projected_avg_time_ms"] is None
	assert detail["projected_speedup_label"] is None


@pytest.mark.parametrize("name", ["save", "submit", "delete_doc"])
def test_a_call_that_runs_document_hooks_says_what_a_bulk_call_skips(name):
	hint = _finding(name, query=UPDATE)[1]["fix_hint"]
	assert "hooks" in hint and "background job" in hint and "again and again" not in hint


def test_the_bulk_delete_advice_says_what_stays_behind():
	hint = _finding("delete_doc", query="DELETE FROM `tabItem` WHERE `name`=?")[1]["fix_hint"]
	assert all(word in hint for word in ("child rows", "attachments", "permission check"))


@pytest.mark.parametrize("name", ["get_doc", "get_value", "sql"])
def test_a_loop_that_locks_rows_gets_no_unlocked_replacement(name):
	hint = _finding(name, query="SELECT * FROM `tabItem` WHERE `name` = ? FOR UPDATE")[1]["fix_hint"]
	assert "locks the row" in hint and "get_all" not in hint and "cached" not in hint


def test_the_cached_call_is_only_named_for_a_lookup_by_name():
	hint = _finding(
		"get_value", query="SELECT `name` FROM `tabItem` WHERE `email` = ?",
		raw=lambda i: "SELECT `name` FROM `tabItem` WHERE `email` = 'a'",
	)[1]["fix_hint"]
	assert "before the loop" in hint and "cached" not in hint


def test_no_value_from_a_query_is_in_the_advice():
	finding, detail = _finding("get_value", raw=lambda i: "SELECT `email` FROM `tabItem` WHERE `name` = 'SECRET-7'")
	assert "SECRET-7" not in json.dumps(finding)


def test_a_redundant_get_doc_names_the_cached_call(empty_context):
	entry = {
		"fn_name": "get_doc", "identifier_raw": ["Item", "I1"], "identifier_safe": ["Item", "abc"],
		"caller_stack": list(reversed(_stack([]))),
	}
	found = redundant_calls.analyze([{"sidecar": [entry] * 30, "calls": []}], empty_context).findings
	hint = json.loads(found[0]["technical_detail_json"])["fix_hint"]
	assert "frappe.get_cached_doc()" in hint and "only reads" in hint
