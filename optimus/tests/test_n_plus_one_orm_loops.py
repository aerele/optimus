# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""A loop around an ORM call that runs several queries is an N+1. One call that runs a
statement per child row or per settings field is not. Frames are from real recordings."""

import json

import pytest

from optimus.analyzers import n_plus_one
from optimus.analyzers.base import AnalyzeContext

INIT, DB, DOC = "frappe/__init__.py", "frappe/database/database.py", "frappe/model/document.py"
DELETE, NAMING, META = "frappe/model/delete_doc.py", "frappe/model/naming.py", "frappe/model/meta.py"
QB = ("frappe/query_builder/utils.py", "execute_query")
WRAP, TYPED = ("optimus/capture.py", "wrapped"), ("frappe/utils/typing_validations.py", "wrapper")

GET_DOC_16 = [WRAP, TYPED, (DOC, "get_doc_str"), (DOC, "__init__"), (DOC, "load_from_db")]
GET_DOC_15 = [WRAP, (INIT, "get_doc"), (DOC, "get_doc"), (DOC, "__init__"), (DOC, "load_from_db")]
CONTROLLER = [WRAP, TYPED, (DOC, "get_doc_str"), ("frappe/model/base_document.py", "get_controller"),
	("frappe/model/base_document.py", "import_controller"), (DB, "get_value"), QB]
GET_META = [WRAP, (DOC, "get_doc_str"), (DOC, "__init__"), (META, "get_meta"), (META, "load_from_db"), QB]
SAVE = [(DOC, "save"), (DOC, "_save")]
SUBMIT = [TYPED, (DOC, "submit"), (DOC, "_submit"), *SAVE]
DELETE_DOC = [(INIT, "delete_doc"), (DELETE, "delete_doc")]

PARENT = "SELECT * FROM `tabOrder` WHERE `name` = ?"
CHILDREN = "SELECT * FROM `tabOrder Item` WHERE `parent`=? AND `parenttype`=? AND `parentfield`=?"
UPDATE = "UPDATE `tabOrder` SET `customer`=? WHERE `name`=?"
UPDATE_CHILD = "UPDATE `tabOrder Item` SET `qty`=?, `parentfield`=? WHERE `name`=?"
INSERT = "INSERT INTO `tabOrder` (`name`, `customer`) VALUES (?, ?)"
INSERT_CHILD = "INSERT INTO `tabOrder Item` (`name`, `parentfield`) VALUES (?, ?)"
VERSION = "INSERT INTO `tabVersion` (`name`, `data`) VALUES (?, ?)"
SERIES = "UPDATE `tabSeries` SET `current` = `current` + ? WHERE `name`=?"
SINGLE_FIELD = "INSERT INTO `tabSingles` (`doctype`, `field`, `value`) VALUES (?, ?, ?)"
SINGLE_CLEAR = "DELETE FROM `tabSingles` WHERE `doctype`=?"
DOCTYPE = "SELECT `module`, `custom` FROM `tabDocType` WHERE `name`=?"


def _calls(query, frames, n, file="apps/myapp/myapp/api.py", ms=2.0):
	stack = [{"filename": file, "lineno": 12, "function": "run"}]
	stack += [{"filename": f, "lineno": 5, "function": fn} for f, fn in frames]
	return [{"query": query, "normalized_query": query, "duration": ms, "stack": stack} for _ in range(n)]


def _run(*calls):
	rec = {"uuid": "r", "path": "/", "cmd": "", "event_type": "HTTP Request", "duration": 900, "calls": sum(calls, [])}
	return n_plus_one.analyze([rec], AnalyzeContext(session_uuid="t", docname="t")).findings


LOOPS = {
	"get_doc": (PARENT, [(PARENT, GET_DOC_16, 30), (CHILDREN, GET_DOC_16, 30), (DOCTYPE, CONTROLLER, 1)]),
	"get_doc on Frappe 15": (PARENT, [
		(PARENT, [*GET_DOC_15, (DB, "get_value"), (DB, "get_values"), QB], 30),
		(CHILDREN, [*GET_DOC_15, (DB, "get_values"), QB], 30),
	]),
	"get_all with an empty column cache": ("SELECT `item` FROM `tabOrder Item` WHERE `parent`=?", [
		("SELECT `item` FROM `tabOrder Item` WHERE `parent`=?", [(INIT, "get_all"), (INIT, "get_list"), QB], 30),
		("SELECT `column_name` FROM `information_schema`.`columns`", [(INIT, "get_all"), (DB, "get_table_columns")], 1),
	]),
	"save": (UPDATE, [
		(UPDATE, [*SAVE, (DOC, "db_update")], 30), (UPDATE_CHILD, [*SAVE, (DOC, "update_children"), (DOC, "db_update")], 90),
		(VERSION, [*SAVE, (DOC, "run_post_save_methods"), (DOC, "insert"), (DOC, "db_insert")], 30),
	]),
	"submit": (UPDATE, [(UPDATE, [*SUBMIT, (DOC, "db_update")], 30), (PARENT, [*SUBMIT, (DOC, "load_from_db")], 30)]),
	"insert": (INSERT, [
		(INSERT, [(DOC, "insert"), (DOC, "db_insert")], 30), (INSERT_CHILD, [(DOC, "insert"), (DOC, "db_insert")], 60),
	]),
	"db_set": (UPDATE, [
		(UPDATE, [(DOC, "db_set"), (DB, "set_value"), QB], 30), (PARENT, [(DOC, "db_set"), (DOC, "load_from_db")], 30),
	]),
	"delete_doc": ("DELETE FROM `tabOrder` WHERE `name`=?", [
		("DELETE FROM `tabOrder` WHERE `name`=?", [*DELETE_DOC, (DELETE, "delete_from_table"), (DB, "delete"), QB], 30),
		("DELETE FROM `tabOrder Item` WHERE `parenttype`=? AND `parent`=?", [*DELETE_DOC, (DELETE, "delete_from_table"), QB], 30),
		("DELETE FROM `__global_search` WHERE `name`=?", [*DELETE_DOC, ("frappe/utils/global_search.py", "delete_for_document"), QB], 30),
		("INSERT INTO `tabComment` (`name`) VALUES (?)", [*DELETE_DOC, (DELETE, "insert_feed"), (DOC, "db_insert")], 30),
	]),
	"save of a settings page": (SINGLE_CLEAR, [
		(SINGLE_CLEAR, [*SAVE, (DOC, "update_single"), QB], 30), (SINGLE_FIELD, [*SAVE, (DOC, "update_single"), QB], 900),
	]),
}


@pytest.mark.parametrize("name", LOOPS)
def test_a_loop_is_reported_once_with_the_documents_own_query(name):
	query, parts = LOOPS[name]
	found = _run(*(_calls(*part) for part in parts))
	assert [f["finding_type"] for f in found] == ["N+1 Query"]
	detail = json.loads(found[0]["technical_detail_json"])
	assert (detail["normalized_query"], detail["loop_count"]) == (query, 30)
	assert detail["variant_count"] == len(parts) and "also runs other queries" in found[0]["customer_description"]
	assert "30×" in found[0]["title"]


ONE_CALL = {
	"insert with 40 child rows": [
		(INSERT, [(DOC, "insert"), (DOC, "db_insert")], 1), (INSERT_CHILD, [(DOC, "insert"), (DOC, "db_insert")], 40),
	],
	"insert with 40 child rows named from a series": [
		(INSERT, [(DOC, "insert"), (DOC, "db_insert")], 1),
		(SERIES, [(DOC, "insert"), (DOC, "set_new_name"), (NAMING, "set_new_name"), (NAMING, "getseries"), QB], 40),
	],
	"save with 40 child rows": [
		(UPDATE, [*SAVE, (DOC, "db_update")], 1), (UPDATE_CHILD, [*SAVE, (DOC, "update_children"), (DOC, "db_update")], 40),
	],
	"save of a settings page with 40 fields": [
		(SINGLE_CLEAR, [*SAVE, (DOC, "update_single"), QB], 1), (SINGLE_FIELD, [*SAVE, (DOC, "update_single"), QB], 40),
	],
	"set_value of 40 settings": [
		("DELETE FROM `tabSingles` WHERE `field` IN (?)", [(DB, "set_value"), QB], 1), (SINGLE_FIELD, [(DB, "set_value")], 40),
	],
	"save whose hooks insert 40 documents": [
		(UPDATE, [*SAVE, (DOC, "db_update")], 1),
		(VERSION, [*SAVE, (DOC, "run_post_save_methods"), (DOC, "run_method"), (DOC, "insert"), (DOC, "db_insert")], 40),
	],
	"delete_doc of a document with 40 attachments": [
		("DELETE FROM `tabOrder` WHERE `name`=?", [*DELETE_DOC, (DELETE, "delete_from_table"), (DB, "delete"), QB], 1),
		("DELETE FROM `tabFile` WHERE `name`=?", [
			*DELETE_DOC, ("frappe/utils/file_manager.py", "remove_all"), *DELETE_DOC, (DELETE, "delete_from_table"), QB,
		], 40),
	],
	"delete_doc that clears 40 logs": [
		("DELETE FROM `tabOrder` WHERE `name`=?", [*DELETE_DOC, (DELETE, "delete_from_table"), (DB, "delete"), QB], 1),
		("DELETE FROM `tabLog` WHERE `ref`=?", [*DELETE_DOC, (DB, "delete"), QB], 40),
	],
	"insert of an amended document with 40 attachments": [
		(INSERT, [(DOC, "insert"), (DOC, "db_insert")], 1),
		("INSERT INTO `tabFile` (`name`) VALUES (?)", [
			(DOC, "insert"), (DOC, "copy_attachments_from_amended_from"), (DOC, "insert"), (DOC, "db_insert"),
		], 40),
	],
	"save that writes to another table itself": [
		(UPDATE, [*SAVE, (DOC, "db_update")], 1), ("UPDATE `tabOther` SET `a`=?", [*SAVE, QB], 40),
	],
	"get_doc that loads 40 DocTypes": [(PARENT, GET_DOC_16, 1), ("SELECT * FROM `tabDocType` WHERE `name`=?", GET_META, 40)],
	"another Frappe function": [
		("UPDATE `tabTree` SET `lft`=?", [("frappe/utils/nestedset.py", "rebuild_tree"), QB], 40),
		("SELECT `name` FROM `tabTree`", [("frappe/utils/nestedset.py", "rebuild_tree"), QB], 40),
	],
	"direct SQL with two shapes": [("SELECT 1 FROM `tabA`", [], 40), ("SELECT 2 FROM `tabB`", [], 40)],
	"nine rounds": [(PARENT, GET_DOC_16, 9), (CHILDREN, GET_DOC_16, 9)],
}


@pytest.mark.parametrize("name", ONE_CALL)
def test_one_call_or_an_unclear_line_is_not_reported(name):
	assert _run(*(_calls(*part) for part in ONE_CALL[name])) == []


def test_calls_spread_over_requests_are_no_loop():
	rec = {"uuid": "r", "path": "/", "cmd": "", "event_type": "HTTP Request", "duration": 9}
	recs = [{**rec, "calls": _calls(PARENT, GET_DOC_16, 1) + _calls(CHILDREN, GET_DOC_16, 1)} for _ in range(30)]
	assert n_plus_one.analyze(recs, AnalyzeContext(session_uuid="t", docname="t")).findings == []


def test_a_framework_line_with_several_queries_stays_out():
	found = _run(
		_calls(PARENT, GET_DOC_16, 30, "apps/erpnext/erpnext/stock/utils.py"),
		_calls(CHILDREN, GET_DOC_16, 30, "apps/erpnext/erpnext/stock/utils.py"),
	)
	assert found == []


def test_the_time_is_the_loops_own():
	found = _run(_calls(PARENT, GET_DOC_16, 30, ms=1.0), _calls(CHILDREN, GET_DOC_16, 30, ms=50.0))
	assert found[0]["estimated_impact_ms"] == 30.0
	assert _run(_calls(PARENT, GET_DOC_16, 30, ms=0.1), _calls(CHILDREN, GET_DOC_16, 30, ms=0.1)) == []


def test_a_line_that_loads_and_saves_is_a_save_loop():
	update = [*SAVE, (DOC, "db_update")]
	found = _run(_calls(PARENT, GET_DOC_16, 30, ms=9.0), _calls(UPDATE, update, 30))
	assert json.loads(found[0]["technical_detail_json"])["orm_call"] == "save" and len(found) == 1
	found = _run(_calls(PARENT, GET_DOC_16, 30, ms=9.0), _calls(UPDATE, update, 30, ms=0.1))
	assert json.loads(found[0]["technical_detail_json"])["orm_call"] == "get_doc"
