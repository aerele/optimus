"""Run the Phase 1 orchestrator across duplicate, missing-input and commit failures."""
from copy import deepcopy
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from optimus import analyze, recording_bundle, renderer, session
from optimus import hooks_callbacks as hc
from optimus.tests.test_disclosures_present import _fake_doc
from optimus.tests.test_hooks_request_job_flow import (  # noqa: F401  (env and live are fixtures)
	ALICE,
	env,
	live,
	send_response,
)

STOPPED_AT = datetime(2026, 1, 1, 12)
MISSING_TITLE = "Some data is missing from this report"
_FINALIZE_EMPTY = analyze._finalize_with_empty_session  # before the fixture replaces it


@pytest.fixture
def delivery(monkeypatch):
	import frappe
	state = SimpleNamespace(status="Stopping", total_queries=0, requested=["r"],
		recordings=[{"uuid": "r", "calls": [{"query": "SELECT 1"}]}],
		events=[], committed_status="Stopping", fail_ready_commit=False, cleanup_failure=False,
		on_acquire=lambda: None, metadata={}, open=set(), stopped_at=STOPPED_AT)
	def value(doctype, name, field=None, **kw):
		if isinstance(name, dict):
			return "doc"
		return {"status": state.status, "total_queries": state.total_queries, "owner": "owner",
			"stopped_at": state.stopped_at}.get(field)
	def write(doctype, name, field, value):
		state.events.append(("write", field, value))
		if field == "status":
			state.status = value
	def commit():
		state.events.append(("commit", state.status))
		if state.status == "Ready" and state.fail_ready_commit:
			raise RuntimeError("synthetic Ready commit failure")
		state.committed_status = state.status
	def rollback():
		state.status = state.committed_status
	def record(name):
		return lambda *a, **kw: state.events.append((name,))
	def acquire(*a):
		state.on_acquire()
		return True
	def cleanup(*a):
		state.events.append(("cleanup", state.committed_status))
		if state.cleanup_failure:
			raise ConnectionError("synthetic Redis outage")
		state.recordings.clear()
	monkeypatch.setattr(frappe, "db", SimpleNamespace(get_value=value, set_value=write,
		commit=commit, rollback=rollback), raising=False)
	monkeypatch.setattr(frappe, "local", SimpleNamespace(), raising=False)
	monkeypatch.setattr(frappe, "conf", {"optimus_analyze_gc_collect": False}, raising=False)
	monkeypatch.setattr(frappe, "cache", SimpleNamespace(get_value=lambda *a: None), raising=False)
	monkeypatch.setattr(analyze, "session", SimpleNamespace(get_recordings=lambda s: state.requested,
		get_session_meta=lambda s: state.metadata, delete_session_state=record("delete_session_state"),
		open_requests=lambda s: set(state.open)))
	monkeypatch.setattr(analyze, "is_scheduler_disabled", lambda: True)
	monkeypatch.setattr(analyze, "_acquire_singleflight", acquire)
	monkeypatch.setattr(analyze, "_release_singleflight", record("release"))
	monkeypatch.setattr(analyze, "_touch_singleflight", lambda *a: None)
	monkeypatch.setattr(analyze, "_bg_wait_for_pending_jobs", lambda *a: 0)
	monkeypatch.setattr(analyze, "_fetch_recordings", lambda uuids: iter(state.recordings))
	monkeypatch.setattr(analyze, "_get_analyzers", lambda: [])
	monkeypatch.setattr(analyze, "_enrich_recordings", lambda *a: [])
	for name in ("_persist", "_persist_recordings_file", "_render_and_attach_reports",
		"_finalize_with_empty_session", "_auto_arm_phase2", "queue_analyze_time_ai"):
		monkeypatch.setattr(analyze, name, record(name))
	monkeypatch.setattr(analyze, "_publish_progress", lambda *a: None)
	monkeypatch.setattr(analyze, "_publish_session_event", lambda *a, **kw: None)
	monkeypatch.setattr(analyze, "_log_ai_step_failure", record("log"))
	monkeypatch.setattr(analyze, "_cleanup_redis", cleanup)
	return state


@pytest.mark.parametrize("became_ready_while_queued", [False, True])
def test_ready_duplicate_has_no_mutations_or_input_cleanup(delivery, became_ready_while_queued):
	state = delivery
	state.requested, state.recordings, state.total_queries = [], [], 17
	if became_ready_while_queued:
		def finish_previous():
			state.status = state.committed_status = "Ready"
		state.on_acquire = finish_previous
	else:
		state.status = state.committed_status = "Ready"
	analyze.run("s")
	assert state.status == "Ready"
	assert not [e for e in state.events if e[0] in {"write", "cleanup", "_persist", "_persist_recordings_file",
		"_finalize_with_empty_session", "_render_and_attach_reports", "delete_session_state", "queue_analyze_time_ai"}]


@pytest.mark.parametrize("kind", ["partial", "all_missing", "expired", "lost_before_first_analysis"])
def test_missing_expected_inputs_never_finalize_or_delete_last_input(delivery, kind):
	state = delivery
	if kind == "partial":
		state.requested.append("missing")
	elif kind == "all_missing":
		state.recordings = []
	elif kind == "expired":
		state.requested, state.recordings, state.total_queries = [], [], 17
	else:
		state.requested, state.recordings, state.metadata = [], [], None
	before = deepcopy(state.recordings)
	with pytest.raises(recording_bundle.SnapshotUnavailable):
		analyze.run("s")
	assert state.status == "Failed" and state.recordings == before
	assert not [e for e in state.events if e[0] in {"cleanup", "_persist", "_persist_recordings_file",
		"_finalize_with_empty_session", "_render_and_attach_reports", "delete_session_state"}]


def test_run_waits_for_the_background_jobs_and_yields_when_the_wait_re_enqueued_it(delivery, monkeypatch):
	state = delivery
	waits, acquired = [], []
	monkeypatch.setattr(analyze, "_bg_wait_for_pending_jobs", lambda *a: waits.append(a))  # None: re-enqueued
	state.on_acquire = lambda: acquired.append(True)
	analyze.run("s")
	assert waits == [("s", "doc", None)]
	assert acquired == [] and state.status == "Stopping"
	assert not [e for e in state.events if e[0] in {"write", "_persist", "cleanup", "delete_session_state"}]


def test_run_drops_own_queries_from_the_fetched_recordings_for_its_session(delivery, monkeypatch):
	state = delivery
	state.requested = ["rec"]
	state.recordings = [{"uuid": "rec", "calls": []}]
	seen = []
	monkeypatch.setattr(analyze, "_strip_own_calls", lambda recordings, session: seen.append((recordings, session)))
	analyze.run("s")
	assert seen == [([{"uuid": "rec", "calls": []}], "s")]


def test_empty_capture_publishes_ready_event_flagged_empty(delivery, monkeypatch):
	state = delivery
	state.requested, state.recordings = [], []
	published = []
	monkeypatch.setattr(analyze, "_publish_session_event", lambda *a, **kw: published.append((a, kw)))
	analyze.run("s")
	assert published[-1] == (
		("optimus_session_ready",), {"session_uuid": "s", "docname": "doc", "empty": True}
	)
	# One ready event only: a duplicate would make the widget open the report twice.
	assert [a[0] for a, _ in published].count("optimus_session_ready") == 1


def test_empty_capture_renders_report_before_ready(delivery):
	state = delivery
	state.requested, state.recordings = [], []
	analyze.run("s")
	order = [e[0] if e[0] != "write" else e[2] for e in state.events if e[0] in {
		"_finalize_with_empty_session", "_render_and_attach_reports", "write"}]
	assert order.index("_finalize_with_empty_session") < order.index("_render_and_attach_reports") < order.index("Ready")
	assert state.status == "Ready"


@pytest.mark.parametrize("failing, last", [(False, "optimus_session_ready"), (True, "optimus_session_failed")])
def test_a_run_tells_the_widget_it_is_analyzing_and_then_how_it_ended(delivery, monkeypatch, failing, last):
	# Without these events the open widgets hang on "Stopping" or "Analyzing" until a reload.
	sent = []
	monkeypatch.setattr(analyze, "_publish_session_event", lambda name, **kw: sent.append((name, kw["session_uuid"])))
	if failing:
		def boom(*a, **kw):
			raise KeyError("detail")
		monkeypatch.setattr(analyze, "_persist", boom)
		with pytest.raises(KeyError):
			analyze.run("s")
	else:
		analyze.run("s")
	assert sent == [("optimus_session_analyzing", "s"), (last, "s")]


@pytest.mark.parametrize("legacy", [False, True])
def test_run_attaches_infra_and_frontend_data_before_the_analyzers(delivery, monkeypatch, legacy):
	import frappe

	from optimus.analyzers.base import AnalyzerResult

	infra = {"cpu_percent": 71}
	current = {"xhr": [{"url": "/api/a"}], "vitals": []}
	older = {"xhr": [{"url": "/api/older"}], "vitals": [{"name": "LCP"}]}
	blobs = {analyze._redis_keys.infra("r"): infra, analyze._redis_keys.frontend_legacy("s"): older}
	monkeypatch.setattr(frappe, "cache", SimpleNamespace(get_value=lambda key, *a: blobs.get(key)), raising=False)
	# A session captured just before the two-list format has only the single legacy blob.
	monkeypatch.setattr("optimus.api._read_frontend_data",
		lambda uuid: {"xhr": [], "vitals": []} if legacy else current)
	seen = []

	def spy(recordings, context):
		seen.append((context.frontend_data, [rec.get("infra") for rec in recordings]))
		return AnalyzerResult()

	monkeypatch.setattr(analyze, "_get_analyzers", lambda: [spy])
	analyze.run("s")
	assert seen == [(older if legacy else current, [infra])]


def test_empty_capture_render_failure_marks_failed_never_ready(delivery, monkeypatch):
	state = delivery
	state.requested, state.recordings = [], []
	def broken(*a, **kw):
		raise RuntimeError("render failed")
	monkeypatch.setattr(analyze, "_render_and_attach_reports", broken)
	with pytest.raises(RuntimeError, match="render failed"):
		analyze.run("s")
	assert state.status == "Failed"
	assert ("write", "status", "Ready") not in state.events


def test_empty_summary_save_does_not_set_ready(monkeypatch):
	saved = []
	doc = SimpleNamespace(status="Analyzing")
	monkeypatch.setattr(analyze.frappe, "get_doc", lambda *a: doc, raising=False)
	import optimus.managed as managed
	monkeypatch.setattr(managed, "save_session", lambda d: saved.append(d.status))
	monkeypatch.setattr(analyze, "safe_commit", lambda: None)
	analyze._finalize_with_empty_session("OS-1")
	assert saved == ["Analyzing"] and doc.total_queries == 0


def test_ready_commit_failure_retains_input(delivery):
	state = delivery
	state.fail_ready_commit = True
	before = deepcopy(state.recordings)
	with pytest.raises(RuntimeError, match="Ready commit"):
		analyze.run("s")
	assert state.recordings == before
	assert not [e for e in state.events if e[0] == "cleanup"]


def test_cleanup_failure_after_ready_never_demotes_or_skips_optional_admission(delivery):
	state = delivery
	state.cleanup_failure = True
	analyze.run("s")
	assert state.status == state.committed_status == "Ready"
	assert ("cleanup", "Ready") in state.events
	assert ("queue_analyze_time_ai",) in state.events


def test_late_failure_cannot_demote_a_concurrent_ready_result(delivery, monkeypatch):
	state = delivery
	def lost_input(*a):
		state.status = state.committed_status = "Ready"
		raise ConnectionError("a different worker completed while this one failed")
	monkeypatch.setattr(analyze, "_fetch_recordings", lost_input)
	analyze.run("s")
	assert state.status == "Ready"
	assert not [e for e in state.events if e[:2] == ("write", "status") and e[2] == "Failed"]


def test_completed_parent_fences_late_persistence(delivery, monkeypatch):
	state = delivery
	def another_completed(*a):
		state.status = state.committed_status = "Ready"
		return []
	monkeypatch.setattr(analyze, "_enrich_recordings", another_completed)
	analyze.run("s")
	assert state.status == "Ready" and ("_persist",) not in state.events



def test_persistence_conflict_is_not_replayed_with_mutated_trees(delivery, monkeypatch):
	calls = []
	from optimus import sql_work
	def persist(*a):
		calls.append("overflow tree mutated before SQL conflict")
		raise RuntimeError("synthetic deadlock")
	monkeypatch.setattr(analyze, "_persist", persist)
	monkeypatch.setattr(sql_work, "is_retryable_conflict", lambda *a, **kw: True)
	with pytest.raises(RuntimeError, match="synthetic deadlock"):
		analyze.run("s")
	assert len(calls) == 1 and delivery.status == "Failed"
	assert delivery.recordings and not [e for e in delivery.events if e[0] == "cleanup"]


def test_omitted_request_values_are_reported_in_the_analyzer_warnings(delivery, monkeypatch):
	state = delivery
	state.recordings = [{"uuid": "r", "calls": [], "form_dict": {"_optimus_omitted": 2}}]
	persisted = []
	monkeypatch.setattr(analyze, "_persist", lambda docname, context, *a: persisted.append(list(context.warnings)))
	analyze.run("s")
	assert any(w.startswith("2 request values were omitted") for w in persisted[0])


def test_no_omitted_values_warning_for_a_clean_capture(delivery, monkeypatch):
	persisted = []
	monkeypatch.setattr(analyze, "_persist", lambda docname, context, *a: persisted.append(list(context.warnings)))
	analyze.run("s")
	assert not any("omitted" in w for w in persisted[0])


def test_generic_failure_stores_its_type_for_the_session_form(delivery, monkeypatch):
	def boom(*a, **kw):
		raise KeyError("secret-detail")
	monkeypatch.setattr(analyze, "_persist", boom)
	with pytest.raises(KeyError):
		analyze.run("s")
	writes = [e[2] for e in delivery.events if e[:2] == ("write", "analyzer_warnings")]
	assert writes == [analyze.ANALYZE_FAILURE_WARNING.format("KeyError")]
	assert "secret-detail" not in writes[0] and "optimus ai analyze" in writes[0]
	assert delivery.status == "Failed"


def test_snapshot_failure_keeps_its_own_warning(delivery):
	delivery.requested.append("missing")
	with pytest.raises(recording_bundle.SnapshotUnavailable):
		analyze.run("s")
	writes = [e[2] for e in delivery.events if e[:2] == ("write", "analyzer_warnings")]
	assert writes == [recording_bundle.SNAPSHOT_FAILURE_WARNING]


def test_the_analyzers_get_the_overall_deadline_in_their_context(delivery, monkeypatch):
	import time

	seen = []

	def spy(recordings, context):
		seen.append(context.deadline)
		from optimus.analyzers.base import AnalyzerResult

		return AnalyzerResult()

	monkeypatch.setattr(analyze, "_get_analyzers", lambda: [spy])
	before = time.monotonic()
	analyze.run("s")

	assert len(seen) == 1
	assert seen[0] - before == pytest.approx(analyze.ANALYZE_TOTAL_BUDGET_SECONDS, abs=30)


@pytest.fixture
def waiting(delivery, monkeypatch):
	"""An analysis on a worker, one second after Stop, on a clock that moves only when it sleeps."""
	import frappe.utils

	clock = SimpleNamespace(now=0.0, on_tick=lambda: None, persisted=[], progress=[])

	def sleep(seconds):
		clock.now += seconds
		clock.on_tick()

	monkeypatch.setattr(frappe.utils, "now_datetime", lambda: STOPPED_AT, raising=False)
	monkeypatch.setattr(analyze, "is_scheduler_disabled", lambda: False)
	monkeypatch.setattr(analyze, "_apply_nice", lambda: None)
	monkeypatch.setattr(analyze.time, "monotonic", lambda: clock.now)
	monkeypatch.setattr(analyze.time, "sleep", sleep)
	monkeypatch.setattr(analyze, "_publish_progress", lambda percent, text, uuid: clock.progress.append(text))
	monkeypatch.setattr(analyze, "_fetch_recordings",
		lambda uuids: iter([r for r in delivery.recordings if r["uuid"] in uuids]))
	monkeypatch.setattr(analyze, "_persist", lambda docname, context, recordings, *a: clock.persisted.append(
		(list(context.warnings), [r["uuid"] for r in recordings])))
	return clock


def _report(warnings):
	"""The report of a session with these stored analyzer warnings."""
	doc = _fake_doc(analyzer_warnings="\n".join(warnings) or None)
	return renderer.render(doc, recordings=[])


def test_a_request_still_running_at_stop_is_in_the_report(live, delivery, waiting, monkeypatch):  # noqa: F811
	# The real hooks and session state; only Redis, the database and the clock are fakes.
	import frappe

	monkeypatch.setattr(frappe, "cache", live.redis)
	monkeypatch.setattr(frappe, "local", live.local)
	monkeypatch.setattr(analyze, "session", session)
	delivery.recordings = []
	hc.before_request()
	session.clear_active_session(ALICE)  # Stop, while the request is still running

	def request_goes_on():
		if waiting.now == 2:
			hc.after_request()  # registered, not saved yet
		elif waiting.now == 3:
			send_response(live.local)
			delivery.recordings.append({"uuid": "rec-1", "calls": []})

	waiting.on_tick = request_goes_on

	analyze.run("s1")

	assert delivery.status == "Ready"
	assert [uuids for _, uuids in waiting.persisted] == [["rec-1"]]
	assert waiting.now == 3  # not before Frappe had saved the recording
	assert MISSING_TITLE not in _report(waiting.persisted[0][0])
	assert waiting.progress.count("Waiting for 1 request(s) to finish…") == 3


@pytest.mark.parametrize("inline, waited", [(False, 30), (True, 0)])
def test_a_request_that_never_ends_is_named_in_the_report(delivery, waiting, monkeypatch, inline, waited):
	# Inline, the analysis runs inside the Stop request, so it does not wait.
	monkeypatch.setattr(analyze, "is_scheduler_disabled", lambda: inline)
	delivery.open = {"slow"}

	analyze.run("s")

	assert waiting.now == waited
	html = _report(waiting.persisted[0][0])
	assert MISSING_TITLE in html
	assert ("1 request had not finished when the analysis started (it was still running, or its server process "
		"stopped), so this report does not include it. Record the flow again and click Stop after the last page "
		"has finished loading.") in html
	assert delivery.status == "Ready"


def test_the_report_counts_the_unfinished_requests(delivery, waiting):
	delivery.open = {"slow", "slower"}

	analyze.run("s")

	assert ("2 requests had not finished when the analysis started (they were still running, or their server "
		"processes stopped), so this report does not include them.") in _report(waiting.persisted[0][0])


@pytest.mark.parametrize("stopped_at, waited", [
	(STOPPED_AT - timedelta(seconds=10), 20),
	# So a Retry long after Stop does not wait again for a request whose process was killed.
	(STOPPED_AT - timedelta(minutes=5), 0),
	# A clock that moved back, or a row without a Stop time, never makes the wait longer.
	(STOPPED_AT + timedelta(hours=1), 30),
	(None, 30),
])
def test_the_wait_is_counted_from_stop(delivery, waiting, stopped_at, waited):
	delivery.open = {"slow"}
	delivery.stopped_at = stopped_at

	analyze.run("s")

	assert waiting.now == waited
	assert "1 request had not finished" in _report(waiting.persisted[0][0])


def test_a_registered_request_is_not_called_missing(delivery, waiting, monkeypatch):
	monkeypatch.setattr(analyze, "is_scheduler_disabled", lambda: True)
	delivery.open = {"r"}  # its recording is registered and saved, it has not left the list yet

	analyze.run("s")

	assert [uuids for _, uuids in waiting.persisted] == [["r"]]
	assert MISSING_TITLE not in _report(waiting.persisted[0][0])


def test_a_request_that_ends_between_the_two_reads_is_not_lost(delivery, waiting, monkeypatch):
	monkeypatch.setattr(analyze, "is_scheduler_disabled", lambda: True)
	delivery.open = {"slow"}
	ended = []

	def then_the_request_ends(read):
		def wrapped(session_uuid):
			result = read(session_uuid).copy()
			if "Fetching recordings" in waiting.progress and not ended:
				ended.append(True)
				delivery.requested.append("slow")
				delivery.recordings.append({"uuid": "slow", "calls": []})
				delivery.open.clear()
			return result

		return wrapped

	for name in ("open_requests", "get_recordings"):
		monkeypatch.setattr(analyze.session, name, then_the_request_ends(getattr(analyze.session, name)))

	analyze.run("s")

	warnings, uuids = waiting.persisted[0]
	assert uuids == ["r", "slow"]
	assert MISSING_TITLE not in _report(warnings)


def test_an_unreadable_list_does_not_fail_the_analysis(delivery, waiting, monkeypatch):
	def down(session_uuid):
		raise ConnectionError("redis is down")

	monkeypatch.setattr(analyze.session, "open_requests", down)

	analyze.run("s")

	assert delivery.status == "Ready" and waiting.now == 0


def test_the_wait_comes_before_the_jobs_and_the_single_flight_flag(delivery, waiting, monkeypatch):
	# A running request can still queue a job, and other sessions must not be held up.
	order = []
	delivery.open = {"slow"}

	def request_ends():
		order.append("wait")
		delivery.open.clear()

	waiting.on_tick = request_ends
	monkeypatch.setattr(analyze, "_bg_wait_for_pending_jobs", lambda *a: order.append("jobs") or 0)
	delivery.on_acquire = lambda: order.append("flag")

	analyze.run("s")

	assert order == ["wait", "jobs", "flag"]


def test_an_empty_session_names_the_open_request(delivery, waiting, monkeypatch):
	from optimus import managed

	doc = SimpleNamespace(analyzer_warnings=None)
	monkeypatch.setattr(analyze.frappe, "get_doc", lambda *a: doc, raising=False)
	monkeypatch.setattr(managed, "save_session", lambda d: None)
	monkeypatch.setattr(analyze, "_finalize_with_empty_session", _FINALIZE_EMPTY)
	delivery.requested, delivery.recordings, delivery.open = [], [], {"slow"}

	analyze.run("s")

	assert delivery.status == "Ready"
	assert "1 request had not finished" in _report([doc.analyzer_warnings or ""])
	# The stored summary, shown on the session form, does not say that no request was made.
	assert "No finished request was recorded during this session." in doc.summary_html
	assert "no requests were made" not in doc.summary_html


@pytest.mark.parametrize("total_requests, said", [
	(3, "No finding in the recorded data. Some data is missing, see above."),
	(0, "No request was recorded. Some data is missing, see above."),
])
def test_the_headline_does_not_call_a_session_with_missing_data_clean(total_requests, said):
	doc = _fake_doc(analyzer_warnings="Missing data: one thing.", total_requests=total_requests)

	html = renderer.render(doc, recordings=[])

	assert said in html
	assert "Nothing to fix" not in html
	assert "all under threshold" not in html
	# A session with all its data keeps the clean headline.
	assert "Nothing to fix in this session" in renderer.render(_fake_doc(), recordings=[])


def test_a_report_with_missing_data_never_says_all_is_well():
	import json

	from optimus.analyzers.base import AnalyzeContext

	note = analyze._open_requests_warning(1)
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
