# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""A Postgres plan stored with SQL literals is cut to its structural keys when the
report reads it. MariaDB rows and strings are shown as stored."""

import json
from types import SimpleNamespace

import pytest

from optimus import renderer
from optimus.renderer.finding_enrichment import _finding_to_dict
from optimus.renderer.index_recipes import _explain_index_names

EMAIL = "jane@acme.com"


def _stored_pg_row():
	condition = f"((email_id)::text = '{EMAIL}'::text)"
	return {
		"Node Type": "Index Scan", "Relation Name": "tabContact", "Alias": "tabContact",
		"Index Name": "email_index", "Plan Rows": 50000, "Filter": condition,
		"Plans": [{"Node Type": "Seq Scan", "Relation Name": "tabUser", "Index Cond": condition}],
	}


def _child(explain_row):
	detail = {
		"table": "tabContact",
		"callsite": {"filename": "my_app/contacts.py", "lineno": 12, "function": "find_contact"},
		"explain_row": explain_row,
	}
	return SimpleNamespace(finding_type="Full Table Scan", severity="High", title="Full scan of tabContact",
		customer_description="the query reads the whole table", estimated_impact_ms=100.0,
		affected_count=1, action_ref="0", technical_detail_json=json.dumps(detail))


def test_stored_plan_literals_are_dropped_and_the_index_name_stays():
	row = _finding_to_dict(_child(_stored_pg_row()))["technical_detail"]["explain_row"]

	assert EMAIL not in json.dumps(row)
	assert row["Node Type"] == "Index Scan" and row["Plan Rows"] == 50000
	assert _explain_index_names(row) == [("email_index", True)]


def test_the_report_does_not_show_a_stored_plan_literal():
	session = SimpleNamespace(name="PS-test", session_uuid="test-uuid", title="test",
		user="tester@example.com", status="Ready", started_at="2026-05-08T00:00:00",
		stopped_at="2026-05-08T00:00:05", total_duration_ms=5000, total_requests=1, total_queries=1,
		total_query_time_ms=100, analyze_duration_ms=100, top_severity="High", summary_html=None,
		top_queries_json="[]", table_breakdown_json="[]", analyzer_warnings=None, actions=[],
		findings=[_child(_stored_pg_row())], phase_2_runs=[], notes=None)

	html = renderer.render_raw(session, recordings=[])

	assert "EXPLAIN row" in html
	assert EMAIL not in html


@pytest.mark.parametrize("row", [
	{"type": "ALL", "table": "tabContact", "rows": 50000, "Extra": "Using where"},
	"type=ALL rows=50000",
])
def test_other_explain_rows_are_shown_as_stored(row):
	assert _finding_to_dict(_child(row))["technical_detail"]["explain_row"] == row
