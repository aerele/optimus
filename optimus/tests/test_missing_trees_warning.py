# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""The report says when Python call trees are missing, and tells expiry from never captured."""

import html
from datetime import datetime, timedelta, timezone

import pytest

from optimus import analyze, renderer, safe_call
from optimus.analyzers.base import AnalyzeContext
from optimus.tests.test_disclosures_present import _fake_doc
from optimus.timing import RECORDING_DATA_TTL_SECONDS

NOW = datetime(2026, 11, 6, 12, 0, 0)
TREE = object()


def _rec(age_seconds, tree=None, **extra):
	return {"time": NOW - timedelta(seconds=age_seconds), "pyi_session": tree, **extra}


@pytest.fixture
def errors(monkeypatch):
	lines = []
	monkeypatch.setattr(safe_call, "log_error_line", lines.append)
	return lines


def _notes(recordings, meta=None):
	context = AnalyzeContext(session_uuid="s1", docname="d1")
	analyze._report_missing_trees(context, recordings, meta or {}, NOW)
	return context.warnings


def test_trees_older_than_the_ttl_are_reported_as_expired_with_the_limit_named_and_an_error_line(errors):
	old = RECORDING_DATA_TTL_SECONDS + 60
	warnings = _notes([_rec(old), _rec(old), _rec(10, TREE)])

	assert len(warnings) == 1
	assert "2 of 3" in warnings[0] and "6 hours" in warnings[0] and "expired" in warnings[0]
	assert "SQL data does not expire with them" in warnings[0]
	assert len(errors) == 1


def test_trees_that_were_never_captured_get_a_neutral_note_and_no_error(errors):
	warnings = _notes([_rec(10), _rec(20, TREE)])

	assert len(warnings) == 1
	assert "1 of 2" in warnings[0] and "not captured" in warnings[0] and "expired" not in warnings[0]
	assert errors == []


def test_expired_and_never_captured_are_counted_separately(errors):
	warnings = _notes([_rec(RECORDING_DATA_TTL_SECONDS + 1), _rec(5), _rec(5, TREE)])

	assert len(warnings) == 2
	assert "1 of 3" in warnings[0] and "expired" in warnings[0]
	assert "1 of 3" in warnings[1] and "not captured" in warnings[1]
	assert len(errors) == 1


def test_a_recording_exactly_at_the_ttl_is_not_called_expired(errors):
	warnings = _notes([_rec(RECORDING_DATA_TTL_SECONDS)])

	assert "not captured" in warnings[0]
	assert errors == []


def test_a_recording_time_stored_as_text_is_read(errors):
	text_time = (NOW - timedelta(seconds=RECORDING_DATA_TTL_SECONDS + 5)).isoformat(sep=" ")
	warnings = _notes([{"time": text_time, "pyi_session": None}])

	assert "expired" in warnings[0]


def test_a_time_zone_aware_recording_time_is_compared_without_error(errors):
	aware = (NOW - timedelta(seconds=RECORDING_DATA_TTL_SECONDS + 5)).replace(tzinfo=timezone.utc)
	warnings = _notes([{"time": aware, "pyi_session": None}])

	assert "expired" in warnings[0]


def test_the_neutral_note_also_names_eviction_and_an_encryption_key_change(errors):
	note = _notes([_rec(10)])[0]

	assert "evicted" in note and "encryption key" in note
	assert "pyinstrument" in note and "Recorder" in note


def test_a_diagnostic_failure_never_fails_analyze_and_is_logged(errors):
	context = AnalyzeContext(session_uuid="s1", docname="d1")

	analyze._note_missing_trees(context, ["not a recording"], {})

	assert context.warnings == []
	assert len(errors) == 1 and "missing-tree check failed" in errors[0]


def test_a_missing_or_unreadable_recording_time_counts_as_not_captured(errors):
	warnings = _notes([{"pyi_session": None}, {"time": "garbage", "pyi_session": None}])

	assert "2 of 2" in warnings[0] and "not captured" in warnings[0]
	assert errors == []


def test_nothing_is_said_when_every_request_has_a_tree(errors):
	assert _notes([_rec(RECORDING_DATA_TTL_SECONDS + 1, TREE), _rec(1, TREE)]) == []
	assert errors == []


def test_nothing_is_said_for_a_session_that_chose_sql_only_capture(errors):
	assert _notes([_rec(RECORDING_DATA_TTL_SECONDS + 1)], {"capture_python_tree": False}) == []
	assert errors == []


MISSING_TITLE = "Some data is missing from this report"


def _report_text(warnings):
	"""The text of the report made from these stored warnings."""
	doc = _fake_doc(analyzer_warnings="\n".join(warnings) or None)
	return html.unescape(renderer.render(doc, recordings=[]))


def _run_analyze_and_capture_warnings(monkeypatch, recordings=None, cached=None):
	"""Run the real ``analyze.run`` (by default on one recording that has no call tree) and return
	the warnings the context carries when it reaches ``_persist``. ``cached`` maps Redis keys to values."""
	from types import SimpleNamespace

	import frappe
	import frappe.utils

	recordings = recordings or [_rec(10, uuid="rec-1")]
	cached = cached or {}
	monkeypatch.setattr(frappe.utils, "now_datetime", lambda: NOW, raising=False)

	seen = []
	db = SimpleNamespace(
		get_value=lambda *a, **k: "Analyzing" if len(a) > 2 and a[2] == "status" else "PS-A",
		set_value=lambda *a, **k: None,
		rollback=lambda *a, **k: None,
	)
	monkeypatch.setattr(frappe, "db", db, raising=False)
	monkeypatch.setattr(frappe, "local", SimpleNamespace(), raising=False)
	monkeypatch.setattr(frappe, "conf", {"optimus_analyze_gc_collect": False}, raising=False)
	monkeypatch.setattr(frappe, "cache", SimpleNamespace(get_value=lambda key, *a, **k: cached.get(key)), raising=False)
	monkeypatch.setattr(frappe, "log_error", lambda *a, **k: None, raising=False)
	monkeypatch.setattr(analyze, "is_scheduler_disabled", lambda: True)
	monkeypatch.setattr(analyze, "safe_commit", lambda: None)
	monkeypatch.setattr(
		analyze,
		"session",
		SimpleNamespace(
			get_recordings=lambda *a, **k: [rec["uuid"] for rec in recordings],
			get_session_meta=lambda *a, **k: {},
			delete_session_state=lambda *a, **k: None,
		),
	)
	monkeypatch.setattr(analyze, "_bg_wait_for_pending_jobs", lambda *a, **k: 0)
	monkeypatch.setattr(analyze, "_acquire_singleflight", lambda *a, **k: True)
	monkeypatch.setattr(analyze, "_fetch_recordings", lambda *a, **k: iter(recordings))
	monkeypatch.setattr(analyze, "_enrich_recordings", lambda *a, **k: [])
	monkeypatch.setattr(analyze, "_get_analyzers", lambda: [])
	monkeypatch.setattr("optimus.api._read_frontend_data", lambda *a, **k: {"xhr": [], "vitals": []})
	monkeypatch.setattr(analyze, "_persist", lambda docname, context, *a, **k: seen.append(list(context.warnings)))
	for name in (
		"_publish_session_event",
		"_publish_progress",
		"_touch_singleflight",
		"_render_and_attach_reports",
		"_persist_recordings_file",
		"_cleanup_redis",
		"_persist_representative_callsites",
		"_enrich_findings_with_source_snippets",
		"_begin_analysis",
	):
		monkeypatch.setattr(analyze, name, lambda *a, **k: True, raising=False)
	analyze.run("A")
	return seen


def test_run_puts_the_missing_tree_note_into_the_persisted_warnings(monkeypatch, errors):
	seen = _run_analyze_and_capture_warnings(monkeypatch)

	assert len(seen) == 1
	assert any("Python call trees" in w or "call trees" in w for w in seen[0])


def test_the_report_says_that_call_trees_expired(monkeypatch, errors):
	old = _rec(RECORDING_DATA_TTL_SECONDS + 60, uuid="rec-1")
	[warnings] = _run_analyze_and_capture_warnings(monkeypatch, [old])

	text = _report_text(warnings)
	assert MISSING_TITLE in text and "Python call trees were missing for 1 of 1 requests" in text
	assert "Missing data: " not in text


def test_markup_in_a_missing_data_note_is_shown_as_text():
	doc = _fake_doc(analyzer_warnings="Missing data: <img src=x onerror=alert(1)>")
	page = renderer.render(doc, recordings=[])

	assert "<img src=x" not in page and "&lt;img src=x" in page


@pytest.mark.parametrize("total_requests, said", [
	(3, "No finding in the recorded data. Some data is missing, see above."),
	(0, "No request was recorded. Some data is missing, see above."),
])
def test_the_headline_does_not_call_a_session_with_missing_data_clean(total_requests, said):
	note = (
		"Missing data: Server resource readings, repeated call details and lock waits were missing "
		"for 1 of 3 requests."
	)
	doc = _fake_doc(analyzer_warnings=note, total_requests=total_requests)

	page = renderer.render(doc, recordings=[])

	assert said in page
	assert "Nothing to fix" not in page
	assert "all under threshold" not in page
	# A session with all its data keeps the clean headline.
	assert "Nothing to fix in this session" in renderer.render(_fake_doc(), recordings=[])


def test_a_report_with_missing_data_never_says_all_is_well():
	import json
	from types import SimpleNamespace

	from optimus import analyze, renderer
	from optimus.analyzers.base import AnalyzeContext
	from optimus.tests.test_disclosures_present import _fake_doc

	note = (
		"Missing data: Server resource readings, repeated call details and lock waits were missing for 1 "
		"of 3 requests: Optimus keeps them for 6 hours and these were recorded earlier. Findings of those "
		"kinds can be missing. SQL data does not expire with them."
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
