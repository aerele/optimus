"""A recorded compound query must never replay its trailing writes."""

import html
from types import SimpleNamespace

import frappe
import pytest

from optimus import renderer
from optimus.dbdialect.mariadb import MariaDBDialect
from optimus.dbdialect.postgres import PostgresDialect
from optimus.tests.test_disclosures_present import _fake_doc


@pytest.fixture
def explain_db(monkeypatch):
	operations = []
	def sql(query, **kwargs):
		operations.append(("sql", query))
		if query.startswith("EXPLAIN (FORMAT JSON)"):
			return [([{"Plan": {"Node Type": "Result"}}],)]
		return []
	monkeypatch.setattr(frappe, "db", SimpleNamespace(
		sql=sql, savepoint=lambda name: operations.append(("savepoint", name)),
		rollback=lambda save_point: operations.append(("rollback", save_point)),
		release_savepoint=lambda name: operations.append(("release", name)),
	), raising=False)
	return operations


@pytest.mark.parametrize("dialect", [MariaDBDialect, PostgresDialect])
@pytest.mark.parametrize("query", [
	"SELECT 1; UPDATE tabCounter SET value = value + 1",
	"SELECT 1; DELETE FROM tabCounter",
	"SELECT 1; COMMIT; UPDATE tabCounter SET value = value + 1;",
	"SELECT 1;;", "SELECT ';'", 'SELECT "semi;colon" FROM tabCounter',
	"SELECT $$semi;colon$$", "SELECT $tag$semi;colon$tag$",
	"SELECT E'back\\\\slash;string'", "SELECT 1 /* ; */", "SELECT 1 -- ; comment\n", "",
])
def test_declined_query_never_reaches_database(dialect, query, explain_db):
	plan = dialect().run_explain(query)
	assert not plan.ok and not plan.tables
	assert "EXPLAIN skipped" in plan.reason
	assert explain_db == []


@pytest.mark.parametrize("dialect", [MariaDBDialect, PostgresDialect])
@pytest.mark.parametrize("query", [
	"SELECT 1", " SELECT 1; \n", "SELECT 1 /* comment */;",
	"UPDATE tabCounter SET value = 2 WHERE value = 1;",
	"DELETE FROM tabCounter WHERE value = 1;",
])
def test_single_statement_still_has_plan(dialect, query, explain_db):
	assert dialect().run_explain(query).ok
	sql = [value for op, value in explain_db if op == "sql"]
	assert len(sql) == 1 and ";" not in sql[0]
	if dialect is PostgresDialect:
		assert [op for op, _ in explain_db] == ["savepoint", "sql", "rollback", "release"]
		assert explain_db[0][1] == explain_db[2][1] == explain_db[3][1]


def test_enrichment_surfaces_decline_even_with_cached_empty_result(monkeypatch):
	from optimus import analyze, settings
	monkeypatch.setattr(analyze, "safe_commit", lambda: None)
	monkeypatch.setattr(analyze, "is_query_type", lambda query, _types: query.lstrip().upper().startswith("SELECT"))
	monkeypatch.setattr(frappe, "conf", {"optimus_explain_cache_ttl_seconds": 60}, raising=False)
	monkeypatch.setattr(settings, "get_config", lambda: SimpleNamespace(max_queries_per_recording=100))
	cache_reads = []
	monkeypatch.setattr(frappe, "cache", SimpleNamespace(get_value=lambda key: cache_reads.append(key) or []), raising=False)
	calls = [{"query": "SELECT 1; UPDATE tabCounter SET value = 2"}, {"query": "SELECT ';'"}]
	warnings = analyze._enrich_recordings([{"calls": calls}])
	assert len(warnings) == 1 and "EXPLAIN skipped" in warnings[0]
	assert all(call["explain_warning"] == warnings[0] and call["explain_result"] == [] for call in calls)
	assert cache_reads == []


@pytest.fixture
def refusing_db(monkeypatch):
	"""Enrichment against a database that refuses the EXPLAIN of the queries ``refused`` picks."""
	from optimus import analyze, safe_call, settings

	state = SimpleNamespace(refused=lambda sql: True, shared={}, log=[])

	def sql(query, *a, **kw):
		if state.refused(query):
			raise PermissionError("secret 'x@y.z'")
		return [([{"Plan": {"Node Type": "Result"}}],)] if query.startswith("EXPLAIN (FORMAT JSON)") else []

	monkeypatch.setattr(frappe, "db", SimpleNamespace(
		sql=sql, savepoint=lambda name: None, rollback=lambda **kw: None, release_savepoint=lambda name: None,
	), raising=False)
	monkeypatch.setattr(frappe, "conf", {"optimus_explain_cache_ttl_seconds": 60}, raising=False)
	monkeypatch.setattr(frappe, "cache", SimpleNamespace(
		get_value=state.shared.get, set_value=lambda key, value, **kw: state.shared.update({key: value}),
	), raising=False)
	monkeypatch.setattr(settings, "get_config", lambda: SimpleNamespace(max_queries_per_recording=100))
	monkeypatch.setattr(analyze, "safe_commit", lambda: None)
	monkeypatch.setattr(analyze, "is_query_type", lambda query, _types: True)  # the stub answers False
	monkeypatch.setattr(analyze, "get_dialect", MariaDBDialect)
	monkeypatch.setattr(safe_call, "log_error_line", lambda message, **kw: state.log.append(message))
	return state


def _query(table):
	return {"query": f"SELECT name FROM `tab{table}` WHERE email = 'x@y.z'", "duration": 5, "stack": []}


def _analyze_report(*tables):
	"""Enrich one recording with these queries; return the warnings and the report made from them."""
	from optimus import analyze

	warnings = analyze._enrich_recordings([{"calls": [_query(table) for table in tables]}])
	doc = _fake_doc(analyzer_warnings="\n".join(warnings) or None)
	return warnings, html.unescape(renderer.render(doc, recordings=[]))


@pytest.mark.parametrize("dialect", [MariaDBDialect, PostgresDialect])
def test_refused_explains_are_counted_in_the_report(dialect, refusing_db, monkeypatch):
	from optimus import analyze

	monkeypatch.setattr(analyze, "get_dialect", dialect)
	warnings, report = _analyze_report("A", "B", "B")
	assert "Some data is missing from this report" in report
	assert "The database could not explain 2 of 2 different queries (PermissionError x2)." in report
	assert "Some refusals are normal" in report
	assert refusing_db.log == ["optimus: EXPLAIN failed for 2 of 2 queries (PermissionError x2)"]
	assert "x@y.z" not in "".join(warnings) and "tabA" not in "".join(warnings)
	assert refusing_db.shared == {}  # or the next analysis takes the refusal for a plan


def test_the_total_includes_queries_the_shared_cache_answered(refusing_db):
	refusing_db.refused = lambda sql: "tab1`" in sql
	for _analysis in range(2):
		_warnings, report = _analyze_report(*range(10))
		assert "could not explain 1 of 10 different queries (PermissionError x1)" in report


def test_an_error_outside_the_database_call_is_counted_too(refusing_db, monkeypatch):
	from optimus import analyze

	def broken(query):
		raise KeyError("tabA")

	monkeypatch.setattr(analyze, "get_dialect", lambda: SimpleNamespace(run_explain=broken))
	_warnings, report = _analyze_report("A")
	assert "could not explain 1 of 1 different queries (KeyError x1)" in report


def test_a_plan_that_cannot_be_read_is_counted(refusing_db, monkeypatch):
	from optimus import analyze

	refusing_db.refused = lambda sql: False
	monkeypatch.setattr(analyze, "get_dialect", PostgresDialect)
	monkeypatch.setattr(frappe.db, "sql", lambda query, *a, **kw: [("not a plan",)])
	_warnings, report = _analyze_report("A")
	assert "could not explain 1 of 1 different queries (unreadable plan x1)" in report


def test_a_declined_statement_keeps_its_own_warning_and_is_not_counted(refusing_db, monkeypatch):
	from optimus import analyze
	from optimus.dbdialect.base import NormalizedPlan

	declined = NormalizedPlan(ok=False, tables=[], reason="EXPLAIN skipped: synthetic")
	monkeypatch.setattr(analyze, "get_dialect", lambda: SimpleNamespace(run_explain=lambda query: declined))
	warnings, report = _analyze_report("A")
	assert warnings == ["EXPLAIN skipped: synthetic"]
	assert "Some data is missing from this report" not in report


def test_nothing_is_said_when_no_explain_failed(refusing_db):
	refusing_db.refused = lambda sql: False
	warnings, report = _analyze_report("A")
	assert warnings == []
	assert "Some data is missing from this report" not in report
	assert refusing_db.log == [] and len(refusing_db.shared) == 1


@pytest.mark.parametrize("total_requests, said", [
	(3, "No finding in the recorded data. Some data is missing, see above."),
	(0, "No request was recorded. Some data is missing, see above."),
])
def test_the_headline_does_not_call_a_session_with_missing_data_clean(total_requests, said):
	warning = "Missing data: The database could not explain 2 of 10 different queries (PermissionError x2)."
	doc = _fake_doc(analyzer_warnings=warning, total_requests=total_requests)

	html = renderer.render(doc, recordings=[])

	assert said in html
	assert "Nothing to fix" not in html
	assert "all under threshold" not in html
	# A session with all its data keeps the clean headline.
	assert "Nothing to fix in this session" in renderer.render(_fake_doc(), recordings=[])


def test_a_report_with_missing_data_never_says_all_is_well():
	import json
	from types import SimpleNamespace

	from optimus import analyze, renderer
	from optimus.analyzers.base import AnalyzeContext
	from optimus.tests.test_disclosures_present import _fake_doc

	note = (
		"Missing data: The database could not explain 5 of 5 different queries (OperationalError x5). "
		"Findings that need a query plan, such as full table scans, can be missing for them. Some "
		"refusals are normal, for example for a temporary table that no longer exists."
	)
	action = SimpleNamespace(action_label="frappe.desk.form.load.getdoc", event_type="HTTP Request",
		http_method="GET", path="/api/method/frappe.desk.form.load.getdoc", recording_uuid="r1", duration_ms=40.0,
		queries_count=3, query_time_ms=5.0, slowest_query_ms=2.0, call_tree_json=None, idx=1)
	table = {"table": "tabToDo", "queries": 3, "consolidated_time_ms": 5.0, "reads": 3, "writes": 0,
		"write_count": 0, "index_candidates": [{"column": "status", "sources": ["where"], "hits": 3}]}

	def report(warnings):
		doc = _fake_doc(analyzer_warnings=warnings, actions=[action], table_breakdown_json=json.dumps([table]))
		return renderer.render(doc, recordings=[])

	complete, incomplete = report(None), report(note)

	for said in (
		"Nothing to fix",
		"all under threshold",
		"none detected",
		"We checked your flow for the usual culprits",
		"nothing significant turned up",
		"already well-optimized",
		"No significant performance issues detected.",
		"&check; Clear",
		"No queries cleared",
		"adding an index here is low-risk",
	):
		assert said in complete  # a report with all its data says what it did before
		assert said not in incomplete
	for said in (
		"none in the recorded data",
		"No significant issue found in the recorded data.",
		"No query in the recorded data cleared",
		"No writes in the recorded data; assess the write cost in production.",
	):
		assert said in incomplete
		assert said not in complete
	# The summary stored by the analysis, shown on the session form.
	context = AnalyzeContext(session_uuid="s", docname="doc")
	context.warnings.append(note)
	stored = analyze._build_summary_html(context, 0)
	assert "nothing significant turned up" not in stored and "well-optimized" not in stored
	assert "potential issue" not in stored and "potential issue" not in incomplete
