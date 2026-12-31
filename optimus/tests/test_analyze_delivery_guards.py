"""Run the Phase 1 orchestrator across duplicate, missing-input and commit failures."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from optimus import analyze, recording_bundle, safe_call


@pytest.fixture
def delivery(monkeypatch):
	import frappe
	state = SimpleNamespace(status="Stopping", total_queries=0, requested=["r"],
		recordings=[{"uuid": "r", "calls": [{"query": "SELECT 1"}]}],
		events=[], committed_status="Stopping", fail_ready_commit=False, cleanup_failure=False,
		on_acquire=lambda: None, metadata={})
	def value(doctype, name, field=None, **kw):
		if isinstance(name, dict):
			return "doc"
		return {"status": state.status, "total_queries": state.total_queries, "owner": "owner"}.get(field)
	def write(doctype, name, field, value=None):
		for column, content in (field.items() if isinstance(field, dict) else [(field, value)]):
			state.events.append(("write", column, content))
			if column == "status":
				state.status = content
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
		get_session_meta=lambda s: state.metadata, delete_session_state=record("delete_session_state")))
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


def _interrupt(*a, **kw):
	# What gunicorn's sync worker raises inside a request that is over its time limit.
	raise SystemExit(1)


@pytest.fixture
def stop_request(delivery):
	"""The analysis runs inline, inside the web request that stopped the session."""
	import frappe
	frappe.local.request = object()
	return delivery


@pytest.fixture
def error_lines(monkeypatch):
	lines = []
	monkeypatch.setattr(safe_call, "log_error_line", lines.append)
	return lines


@pytest.mark.parametrize("step, interrupt", [
	("_acquire_singleflight", SystemExit),  # still Stopping
	("_enrich_recordings", SystemExit),  # Analyzing
	("_enrich_recordings", KeyboardInterrupt),  # whatever else cuts the request short
])
def test_an_interrupted_inline_analysis_is_marked_failed(stop_request, monkeypatch, step, interrupt):
	delivery = stop_request

	def cut_short(*a, **kw):
		raise interrupt()

	monkeypatch.setattr(analyze, step, cut_short)
	with pytest.raises(interrupt):
		analyze.run("s")
	assert delivery.committed_status == "Failed"
	[warning] = [e[2] for e in delivery.events if e[:2] == ("write", "analyzer_warnings")]
	assert "stopped before it finished" in warning and "bench enable-scheduler" in warning
	assert delivery.recordings and not [e for e in delivery.events if e[0] == "cleanup"]
	assert ("release",) in delivery.events


def test_a_broken_connection_is_replaced_before_the_second_try(stop_request, error_lines, monkeypatch):
	import frappe
	connection = SimpleNamespace(broken=False)
	rollback = frappe.db.rollback

	def rollback_unless_broken():
		if connection.broken:
			raise ConnectionError("Already closed")
		rollback()

	def interrupted_mid_query(*a):
		connection.broken = True
		raise SystemExit(1)

	monkeypatch.setattr(frappe.db, "rollback", rollback_unless_broken)
	monkeypatch.setattr(frappe.db, "close", lambda: setattr(connection, "broken", False), raising=False)
	monkeypatch.setattr(analyze, "_enrich_recordings", interrupted_mid_query)
	with pytest.raises(SystemExit):
		analyze.run("s")
	assert stop_request.committed_status == "Failed" and error_lines == []


def test_the_failure_write_does_not_commit_what_the_interrupt_left_half_written(stop_request, monkeypatch):
	import frappe
	pending, committed = [], []
	write, commit, rollback = frappe.db.set_value, frappe.db.commit, frappe.db.rollback

	def tracked_write(doctype, name, field, value=None):
		pending.extend(field if isinstance(field, dict) else [field])
		write(doctype, name, field, value)

	def tracked_commit():
		committed.extend(pending)
		pending.clear()
		commit()

	def tracked_rollback():
		pending.clear()
		rollback()

	def interrupted_after_a_write(*a):
		frappe.db.set_value("Optimus Session", "doc", "total_queries", 1)
		raise SystemExit(1)

	monkeypatch.setattr(frappe.db, "set_value", tracked_write)
	monkeypatch.setattr(frappe.db, "commit", tracked_commit)
	monkeypatch.setattr(frappe.db, "rollback", tracked_rollback)
	monkeypatch.setattr(analyze, "_enrich_recordings", interrupted_after_a_write)
	with pytest.raises(SystemExit):
		analyze.run("s")
	assert "analyzer_warnings" in committed and "total_queries" not in committed


def test_an_unreachable_database_keeps_the_interrupt_and_logs_one_line(stop_request, error_lines, monkeypatch):
	import frappe

	def unreachable():
		raise ConnectionError("synthetic database outage")

	monkeypatch.setattr(frappe.db, "rollback", unreachable)
	monkeypatch.setattr(frappe.db, "close", unreachable, raising=False)
	monkeypatch.setattr(analyze, "_enrich_recordings", _interrupt)
	with pytest.raises(SystemExit):
		analyze.run("s")
	[line] = error_lines
	assert "doc was not marked Failed (ConnectionError)" in line


def test_the_open_form_is_told_of_an_interrupted_analysis(stop_request, monkeypatch):
	sent = []
	monkeypatch.setattr(analyze, "_publish_session_event", lambda name, **kw: sent.append(name))
	monkeypatch.setattr(analyze, "_enrich_recordings", _interrupt)
	with pytest.raises(SystemExit):
		analyze.run("s")
	assert sent == ["optimus_session_analyzing", "optimus_session_failed"]


@pytest.mark.parametrize("local, interrupt", [
	({"job": SimpleNamespace()}, SystemExit),  # a worker that is shutting down
	({}, KeyboardInterrupt),  # Ctrl+C in bench console or bench execute
], ids=["worker", "console"])
def test_an_interrupt_outside_a_web_request_leaves_the_row_alone(delivery, monkeypatch, local, interrupt):
	import frappe
	delivery.status = delivery.committed_status = "Analyzing"  # another delivery is analyzing it
	vars(frappe.local).update(local)

	def cut_short(*a, **kw):
		raise interrupt()

	monkeypatch.setattr(analyze, "_acquire_singleflight", cut_short)
	with pytest.raises(interrupt):
		analyze.run("s")
	assert delivery.committed_status == "Analyzing"
	assert not [e for e in delivery.events if e[0] == "write"]


def test_an_interrupt_after_the_session_finished_elsewhere_keeps_it_ready(stop_request, monkeypatch):
	delivery = stop_request
	sent = []
	monkeypatch.setattr(analyze, "_publish_session_event", lambda name, **kw: sent.append(name))

	def finished_elsewhere(*a):
		delivery.status = delivery.committed_status = "Ready"
		raise SystemExit(1)

	monkeypatch.setattr(analyze, "_enrich_recordings", finished_elsewhere)
	with pytest.raises(SystemExit):
		analyze.run("s")
	assert delivery.committed_status == "Ready"
	assert not [e for e in delivery.events if e[0] == "write" and e[2] == "Failed"]
	assert sent == ["optimus_session_analyzing"]
