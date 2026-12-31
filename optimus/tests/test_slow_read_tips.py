# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""A slow frappe.get_all() that reads every column or every name says so in its finding."""

import pytest

from optimus.analyzers import explain_flags, top_queries
from optimus.analyzers.orm_calls import slow_read_tip

USER = {"filename": "apps/myapp/myapp/api.py", "lineno": 12, "function": "run"}
GET_ALL = {"filename": "frappe/__init__.py", "lineno": 9, "function": "get_all"}
GET_LIST = {"filename": "frappe/__init__.py", "lineno": 9, "function": "get_list"}
GET_DOC = {"filename": "frappe/model/document.py", "lineno": 9, "function": "get_doc"}
STAR = "SELECT *\nFROM `tabCustom Thing`\nORDER BY `creation` DESC"
NAMES = "SELECT `name`\nFROM `tabCustom Thing`\nORDER BY `creation` DESC"
COLUMNS, COUNT = "Name only the fields the code uses", "frappe.db.count()"


def _rec(*calls):
	return {"uuid": "r", "path": "/", "event_type": "HTTP Request", "duration": 900, "calls": [
		{"query": q, "normalized_query": q, "duration": 500, "stack": [USER, *below], "explain_result": [
			{"table": "tabCustom Thing", "full_scan": True, "sort_without_index": True, "temp_used": False,
			 "used_index": None, "rows_examined": 90000, "selectivity_pct": None, "raw": {}}]}
		for q, below in calls
	]}


def _texts(analyzer, context, *calls):
	return [f["customer_description"] for f in analyzer.analyze([_rec(*calls)], context).findings]


@pytest.mark.parametrize("analyzer", [top_queries, explain_flags])
@pytest.mark.parametrize(("query", "below", "tip"), [
	(STAR, [GET_ALL, GET_LIST], COLUMNS),
	(STAR, [GET_LIST], COLUMNS),
	("select `tabCustom Thing`.*\nfrom `tabCustom Thing`", [GET_ALL], COLUMNS),
	('SELECT "tabCustom Thing".* FROM "tabCustom Thing"', [GET_ALL], COLUMNS),
	(NAMES, [GET_ALL, GET_LIST], COUNT),
	("select `tabCustom Thing`.`name` from `tabCustom Thing`", [GET_ALL], COUNT),
])
def test_the_finding_says_what_the_call_reads_too_much(empty_context, analyzer, query, below, tip):
	texts = _texts(analyzer, empty_context, (query, below))
	assert texts and all(tip in text and "myapp/api.py:12 " in text for text in texts)


@pytest.mark.parametrize("analyzer", [top_queries, explain_flags])
@pytest.mark.parametrize(("query", "below"), [
	(STAR, []),
	(STAR, [GET_DOC]),
	("SELECT `name`, `email` FROM `tabCustom Thing`", [GET_ALL]),
	("SELECT `name` FROM `tabCustom Thing` LIMIT ?", [GET_ALL]),
	(NAMES, [GET_LIST]),
	("SELECT COUNT(*) FROM `tabCustom Thing`", [GET_ALL]),
])
def test_other_reads_get_no_tip(empty_context, analyzer, query, below):
	texts = _texts(analyzer, empty_context, (query, below))
	assert texts and not any(COLUMNS in t or COUNT in t for t in texts)


def test_a_merged_finding_has_the_tip_once(empty_context):
	calls = [("SELECT `email` FROM `tabCustom Thing`", [GET_ALL]), (STAR, [GET_ALL]), (STAR, [GET_LIST]), (NAMES, [GET_ALL])]
	texts = _texts(explain_flags, empty_context, *calls)
	assert texts and all(t.count(COLUMNS) == 1 and COUNT not in t for t in texts)


def test_a_missing_stack_gives_no_tip():
	assert slow_read_tip(None, STAR) == "" and slow_read_tip([None], STAR) == ""


def test_the_top_queries_table_keeps_its_fields(empty_context):
	top = top_queries.analyze([_rec((STAR, [GET_ALL]))], empty_context).aggregate["top_queries"]
	assert set(top[0]) == {"normalized_query", "query_duration_ms", "action_idx", "recording_uuid", "callsite"}
