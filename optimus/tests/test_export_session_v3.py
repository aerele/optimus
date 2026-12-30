# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Tests for the fields in api.export_session output shape."""

import inspect
import json
from types import SimpleNamespace

from optimus import api
from optimus.renderer.index_recipes import _explain_index_names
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
