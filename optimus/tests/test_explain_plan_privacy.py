# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""A Postgres plan prints the query's literal values in its expression keys (Filter, Index Cond and
the like). Optimus keeps only the structural keys where it reads the plan."""

import json
import types
from dataclasses import asdict

import frappe
import pytest

from optimus import ai_fix
from optimus.analyzers import explain_flags
from optimus.dbdialect.base import PG_TABLE_ROWS_KEY, structural_plan_row
from optimus.dbdialect.postgres import PostgresDialect
from optimus.renderer import index_recipes

EMAIL = "jane@acme.com"
_MATCH = f"((email_id)::text = '{EMAIL}'::text)"
_QUERY = f"SELECT name FROM \"tabContact\" WHERE email_id = '{EMAIL}'"

_NESTED_PLAN = [{"Plan": {
	"Node Type": "Bitmap Heap Scan", "Relation Name": "tabContact", "Alias": "tabContact", "Plan Rows": 50000,
	"Recheck Cond": _MATCH, "Filter": _MATCH, "Output": [f"'{EMAIL}'::text"],
	"Plans": [{
		"Node Type": "Bitmap Index Scan", "Index Name": "tabContact_email_id_index", "Index Cond": _MATCH,
	}],
}}]


@pytest.fixture(autouse=True)
def _own_catalog_memo(monkeypatch):
	monkeypatch.setattr(frappe.local, "optimus_pg_table_rows", {}, raising=False)


def _explain(monkeypatch, plan):
	"""``explain_result`` as analyze stores it for a Postgres plan."""
	monkeypatch.setattr(frappe, "db", types.SimpleNamespace(
		sql=lambda q, *a, **k: [(plan,)] if q.startswith("EXPLAIN") else [],
		savepoint=lambda name: None, rollback=lambda save_point=None: None, release_savepoint=lambda name: None,
	), raising=False)
	result = PostgresDialect().run_explain(_QUERY)
	assert result.ok and result.tables
	return [asdict(t) for t in result.tables]


def _full_scan_finding(monkeypatch, empty_context):
	plan = [{"Plan": {
		"Node Type": "Seq Scan", "Relation Name": "tabContact", "Plan Rows": 50000, "Filter": _MATCH,
		"Plans": [{"Node Type": "Result", "Output": [f"'{EMAIL}'::text"]}],
	}}]
	call = {
		"query": _QUERY, "normalized_query": "SELECT name FROM \"tabContact\" WHERE email_id = ?",
		"duration": 100, "explain_result": _explain(monkeypatch, plan), "stack": [],
	}
	result = explain_flags.analyze([{"calls": [call]}], empty_context)
	(finding,) = [f for f in result.findings if f["finding_type"] == "Full Table Scan"]
	return finding


def test_a_stored_plan_row_holds_no_query_literal(monkeypatch):
	items = _explain(monkeypatch, _NESTED_PLAN)
	assert EMAIL not in json.dumps(items)
	assert items[0]["raw"] == {
		"Node Type": "Bitmap Heap Scan", "Relation Name": "tabContact", "Alias": "tabContact", "Plan Rows": 50000,
		"filtered": None,
	}


def test_a_new_finding_holds_no_query_literal(monkeypatch, empty_context):
	finding = _full_scan_finding(monkeypatch, empty_context)
	assert EMAIL not in finding["technical_detail_json"]


def test_the_ai_prompt_of_a_new_finding_holds_no_plan_literal(monkeypatch, empty_context):
	finding = _full_scan_finding(monkeypatch, empty_context)
	payload = {**finding, "technical_detail": json.loads(finding["technical_detail_json"])}
	_system, messages, _shown = ai_fix._build_fix_request(
		payload, threshold_ms=1000.0, context_tokens=32000, send_raw=False,
	)
	assert "EXPLAIN row" in json.dumps(messages)
	assert EMAIL not in json.dumps(messages)


def test_structural_plan_row_cuts_only_postgres_plan_nodes():
	node = {
		"Node Type": "Index Scan", "Index Name": "tabContact_email_id_index", "Total Cost": 8.3,
		"Index Cond": _MATCH, "Plans": [{"Filter": _MATCH}], PG_TABLE_ROWS_KEY: 5000,
	}
	assert structural_plan_row(node) == {
		"Node Type": "Index Scan", "Index Name": "tabContact_email_id_index", "Total Cost": 8.3,
		PG_TABLE_ROWS_KEY: 5000,
	}
	assert node["Index Cond"] == _MATCH  # the caller's row is not changed
	mariadb = {"table": "tabContact", "type": "ALL", "key": None, "Extra": "Using where"}
	assert structural_plan_row(mariadb) == mariadb
	assert structural_plan_row("Seq Scan on tabContact") == "Seq Scan on tabContact"
	assert structural_plan_row(None) is None


def test_the_index_name_survives_for_the_index_advice():
	row = structural_plan_row({"Node Type": "Index Scan", "Index Name": "tabContact_email_id_index"})
	assert index_recipes._explain_index_names(row) == [("tabContact_email_id_index", True)]
