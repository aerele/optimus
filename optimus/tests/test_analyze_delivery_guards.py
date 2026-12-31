"""Run the Phase 1 orchestrator across duplicate, missing-input and commit failures."""
from copy import deepcopy
from itertools import count
from types import SimpleNamespace

import pytest

from optimus import analyze, recording_bundle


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


REAL_RENDER_AND_ATTACH = analyze._render_and_attach_reports  # ``delivery`` replaces both
REAL_BG_WAIT = analyze._bg_wait_for_pending_jobs


class _Row(dict):
	__getattr__ = dict.get


@pytest.fixture
def rendering(delivery, monkeypatch):
	"""``delivery`` with the real render and publish step, over one session row whose
	``modified`` moves on every write, as in Frappe."""
	import frappe

	from optimus import report_refresh

	row = {"status": "Stopping", "modified": 1, "session_uuid": "s", "owner": "owner", "title": "before",
		"total_queries": 1, "analyzer_warnings": None, "raw_report_file": None, "actions": []}
	state = SimpleNamespace(row=row, committed=dict(row), renders=[], published=[], cleanups=0,
		during_render=lambda: None)
	versions = count(2)

	def get_value(doctype, name, field=None, **kw):
		if doctype != "Optimus Session":
			return None  # no AI refresh holds the session
		if isinstance(name, dict):
			return "doc"
		if field == "*":
			return _Row(row)
		if isinstance(field, list):
			return _Row({key: row.get(key) for key in field})
		return row.get(field)

	def write(doctype, name, field, value=None, update_modified=True):
		if isinstance(name, dict) and "status" in name and row["status"] not in name["status"][1]:
			return  # the status filter matches no row
		row.update(field if isinstance(field, dict) else {field: value})
		if update_modified:
			row["modified"] = next(versions)

	def commit():
		state.committed = dict(row)

	def rollback():
		row.clear()
		row.update(state.committed)

	def get_doc(table, name=None):
		if isinstance(table, str):
			return _Row(row)
		file_doc = _Row(name="file", file_url="/private/files/report.html", is_private=1)
		file_doc.insert = lambda **kw: state.published.append(table["content"].decode())
		return file_doc

	def render(doc, recordings):
		state.renders.append(doc.title)
		state.during_render()
		return f"<html>{doc.title}</html>"

	def cleanup(*a):
		state.cleanups += 1

	monkeypatch.setattr(frappe, "db", SimpleNamespace(get_value=get_value, set_value=write,
		get_values=lambda *a, **kw: [], commit=commit, rollback=rollback), raising=False)
	monkeypatch.setattr(frappe, "get_doc", get_doc, raising=False)
	monkeypatch.setattr(report_refresh, "frappe", frappe)
	monkeypatch.setattr(report_refresh.renderer, "render_raw", render)
	monkeypatch.setattr(analyze, "_render_and_attach_reports", REAL_RENDER_AND_ATTACH)
	monkeypatch.setattr(analyze, "_cleanup_redis", cleanup)

	def save_from_elsewhere(**values):
		"""Another transaction commits a change to the session."""
		row.update(values, modified=next(versions))
		commit()

	state.save_from_elsewhere = save_from_elsewhere
	return state


def _once(state, action):
	def hook():
		state.during_render = lambda: None
		action()
	state.during_render = hook


def test_a_title_save_during_the_render_gives_a_report_with_the_new_title(rendering):
	_once(rendering, lambda: rendering.save_from_elsewhere(title="after"))
	analyze.run("s")
	assert rendering.row["status"] == "Ready" and rendering.cleanups == 1
	assert rendering.published == ["<html>after</html>"]  # the outdated render is never published


def test_a_second_delivery_that_begins_during_the_render_does_not_fail_the_session(rendering):
	_once(rendering, lambda: analyze._begin_analysis("doc"))
	analyze.run("s")
	assert rendering.row["status"] == "Ready" and rendering.cleanups == 1
	assert len(rendering.renders) == 2 and len(rendering.published) == 1


@pytest.mark.parametrize("ended", ["Ready", "Failed"])
def test_no_second_render_once_the_session_left_analyzing(rendering, ended):
	_once(rendering, lambda: rendering.save_from_elsewhere(status=ended))
	analyze.run("s")
	assert rendering.row["status"] == ended and len(rendering.renders) == 1
	assert not rendering.published and not rendering.cleanups


def test_a_session_that_changes_during_every_render_fails_after_three(rendering):
	from optimus.report_refresh import StaleReport

	rendering.during_render = lambda: rendering.save_from_elsewhere()
	with pytest.raises(StaleReport):
		analyze.run("s")
	assert len(rendering.renders) == 3
	assert rendering.row["status"] == "Failed" and not rendering.published and not rendering.cleanups


def test_the_single_flight_flag_is_renewed_before_each_new_render(rendering, monkeypatch):
	log = []
	monkeypatch.setattr(analyze, "_touch_singleflight", lambda uuid: log.append(("touch", uuid)))

	def change_twice():
		log.append("render")
		if len(rendering.renders) < 3:
			rendering.save_from_elsewhere()

	rendering.during_render = change_twice
	analyze.run("s")
	first = log.index("render")
	assert log[first:] == ["render", ("touch", "s"), "render", ("touch", "s"), "render"]
	assert rendering.row["status"] == "Ready"


def _background_jobs_still_running(monkeypatch):
	"""From here on a delivery finds a job of the flow still running, and waits for it."""
	import frappe

	queued = []
	monkeypatch.setattr(analyze, "_bg_wait_for_pending_jobs", REAL_BG_WAIT)
	monkeypatch.setattr(analyze.session, "get_pending_jobs", lambda s: ["j1"], raising=False)
	monkeypatch.setattr("optimus.settings.get_config",
		lambda: SimpleNamespace(background_job_wait_seconds=60))
	monkeypatch.setattr(analyze, "is_scheduler_disabled", lambda: False)
	monkeypatch.setattr(analyze, "_apply_nice", lambda: None)
	monkeypatch.setattr(analyze, "_job_in_flight", lambda *a: True)
	monkeypatch.setattr(analyze.time, "sleep", lambda seconds: None)
	monkeypatch.setattr(frappe, "enqueue", lambda method, **kw: queued.append(method), raising=False)
	return queued


def test_a_wait_for_background_jobs_shows_its_status_before_the_analysis(rendering, monkeypatch):
	queued = _background_jobs_still_running(monkeypatch)
	analyze.run("s")
	assert rendering.row["status"] == "Capturing Background Jobs" and queued == ["optimus.analyze.run"]


def test_a_second_delivery_that_waits_for_background_jobs_does_not_fail_the_session(rendering, monkeypatch):
	queued = []

	def second_delivery():
		queued.append(_background_jobs_still_running(monkeypatch))
		analyze.run("s")

	_once(rendering, second_delivery)
	analyze.run("s")
	assert queued == [["optimus.analyze.run"]]  # it waited and re-queued itself
	assert rendering.row["status"] == "Ready" and rendering.cleanups == 1
	assert len(rendering.published) == 1


def test_a_render_error_other_than_an_outdated_report_is_not_retried(rendering):
	def broken():
		raise ValueError("template error")

	rendering.during_render = broken
	with pytest.raises(ValueError, match="template error"):
		analyze.run("s")
	assert len(rendering.renders) == 1
	assert rendering.row["status"] == "Failed" and not rendering.published and not rendering.cleanups
