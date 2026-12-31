# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Line profiling endpoints behind the session gate (PR-1): a run_uuid is resolved to its parent
session and gated there; the run instruments the caller's own requests."""

import datetime
import json
import sys
import types
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from optimus import api, call_tree_store
from optimus.line_profile.jobs import MAX_ATTEMPTS, runs_counted_by_limit
from optimus.tests.call_tree_fakes import FakeFiles, marker
from optimus.tests.gate_fakes import (
	DOCNAME,
	OWNER,
	SESSION_UUID,
	FakePermissionError,
	FakeValidationError,
	fake_session_doc,
	install,
	install_module,
	make_fake_frappe,
	owner_perms,
	session_row,
)

PICKS = '[{"dotted_path": "app.mod.fn", "source": "freeform"}]'
MANAGER = "manager@example.com"
pytestmark = pytest.mark.rq


def _env(monkeypatch, *, user=OWNER, roles=("Optimus User",), perms=None, run_status="Recording", session_status="Ready"):
	doc = fake_session_doc(phase_2_runs=[SimpleNamespace(run_uuid="run-1", status=run_status, ended_at=None)])
	fake = make_fake_frappe(
		user=user, roles=roles, sessions={SESSION_UUID: session_row(status=session_status)},
		runs={"run-1": {"name": "RUN-1", "parent": DOCNAME, "status": run_status}},
		perms=owner_perms() if perms is None else perms, docs={DOCNAME: doc},
	)
	install(monkeypatch, fake)
	seen = SimpleNamespace(saved=[], capture=[], analyzed=[], queued=[], prepared=[], cleaned=[])
	monkeypatch.setattr(api, "_lock_phase2_for_write", lambda *a, **kw: None)
	monkeypatch.setattr(api, "_save_parent_bypassing_perms", lambda parent: seen.saved.append(parent.name))
	install_module(monkeypatch, "optimus.line_profile.capture", SimpleNamespace(
		is_active=lambda u, **kw: None,
		validate_picks=lambda picks: None,
		prepare_line_profile_picks=lambda picks: seen.prepared.append(picks) or picks,
		start_line_profile_pass=lambda **kw: seen.capture.append(("start", kw))
		or [{"dotted_path": "app.mod.fn", "source": "freeform", "eligible": True}],
		stop_line_profile_pass=lambda run_uuid, u: seen.capture.append(("stop", run_uuid, u)),
		cleanup_run=lambda run_uuid: seen.cleaned.append(run_uuid),
		runs_with_input=lambda runs: set(runs),
		CaptureError=type("CaptureError", (Exception,), {}),
	))
	install_module(monkeypatch, "optimus.line_profile.picker", SimpleNamespace(expand_hot_chain=lambda *a, **k: []))
	install_module(monkeypatch, "optimus.line_profile.analyzer", SimpleNamespace(run_analyze=lambda s, r: seen.analyzed.append((s, r))))
	def request(docname, session_uuid, run_uuid, requested_by, **kw):
		seen.queued.append((docname, session_uuid, run_uuid, requested_by, kw))
		return {"run_uuid": run_uuid, "session_uuid": session_uuid, "status": "Analyzing", "ran_inline": False, "reason": None}
	install_module(monkeypatch, "optimus.line_profile.jobs", SimpleNamespace(request=request, is_live=lambda row: False,
		MAX_ATTEMPTS=MAX_ATTEMPTS, runs_counted_by_limit=runs_counted_by_limit,
		capture_creation=lambda *args: nullcontext()))
	scheduler = types.ModuleType("frappe.utils.scheduler")
	scheduler.is_scheduler_disabled = lambda: False
	monkeypatch.setitem(sys.modules, "frappe.utils.scheduler", scheduler)
	monkeypatch.setattr(api, "session", SimpleNamespace(get_active_session_for=lambda u: None))
	# api.py binds frappe.utils.now_datetime at import; the real one reads the site timezone.
	monkeypatch.setattr(api, "now_datetime", lambda: datetime.datetime(2026, 9, 24, 12, 0, 0))
	return fake, doc, seen


def test_start_accepts_json_picks_and_string_flag(monkeypatch):
	_, doc, seen = _env(monkeypatch)
	out = api.start_line_profile_pass(session_uuid=SESSION_UUID, picks=PICKS, auto_expand="0")
	assert out["session_uuid"] == SESSION_UUID and out["docname"] == DOCNAME
	assert out["auto_expanded"] is False
	((kind, kw),) = seen.capture
	assert kind == "start" and kw["user"] == OWNER
	assert kw["prepared"] == [{"dotted_path": "app.mod.fn", "source": "freeform"}]
	assert seen.saved == [DOCNAME] and len(doc.phase_2_runs) == 2


def test_api_marks_only_server_derived_descendants_as_expanded(monkeypatch):
	_, _, seen = _env(monkeypatch)
	monkeypatch.setattr(sys.modules["optimus.line_profile.picker"], "expand_hot_chain", lambda *a, **k: [
		{"dotted_path": "app.mod.fn", "depth": 0}, {"dotted_path": "json.loads", "depth": 1}])
	def prepare(picks, *, server_expanded):
		assert server_expanded == {"json.loads"}
		assert [p["dotted_path"] for p in picks] == ["app.mod.fn", "json.loads"]
		return [{**p, "eligible": p["dotted_path"] not in server_expanded} for p in picks]
	monkeypatch.setattr(sys.modules["optimus.line_profile.capture"], "prepare_line_profile_picks", prepare)
	api.start_line_profile_pass(SESSION_UUID, '[{"dotted_path":"app.mod.fn","source":"curated"}]', auto_expand=True)
	assert seen.capture[0][1]["prepared"][1]["eligible"] is False


def test_start_runs_as_the_caller_not_the_owner(monkeypatch):
	perms = {("read", DOCNAME, MANAGER): True, ("write", DOCNAME, MANAGER): True}
	_, _, seen = _env(monkeypatch, user=MANAGER, roles=("System Manager",), perms=perms)
	api.start_line_profile_pass(session_uuid=SESSION_UUID, picks=PICKS, auto_expand=False)
	((_, kw),) = seen.capture
	assert kw["user"] == MANAGER


def test_start_needs_a_ready_session(monkeypatch):
	_, _, seen = _env(monkeypatch, session_status="Failed")
	with pytest.raises(FakeValidationError):
		api.start_line_profile_pass(session_uuid=SESSION_UUID, picks=PICKS)
	assert seen.capture == []


def test_start_rejects_a_bad_picks_payload_with_a_title(monkeypatch):
	fake, _, seen = _env(monkeypatch)
	with pytest.raises(FakeValidationError):
		api.start_line_profile_pass(session_uuid=SESSION_UUID, picks="not json")
	assert fake.spies.throws[-1]["title"] == "Optimus" and seen.capture == []


def test_stop_by_the_owner(monkeypatch):
	fake, doc, seen = _env(monkeypatch)
	out = api.stop_line_profile_pass(run_uuid="run-1")
	assert out == {"run_uuid": "run-1", "session_uuid": SESSION_UUID, "status": "Analyzing", "ran_inline": False, "reason": None}
	assert seen.capture == [("stop", "run-1", OWNER)]
	assert seen.queued == [(DOCNAME, SESSION_UUID, "run-1", OWNER, {"from_recording": True})]
	assert not seen.analyzed and not seen.saved


def test_stop_rejects_run_not_recording_without_writes(monkeypatch):
	fake, _, seen = _env(monkeypatch, run_status="Analyzing")
	with pytest.raises(FakeValidationError):
		api.stop_line_profile_pass(run_uuid="run-1")
	assert seen.capture == [] and seen.saved == [] and fake.spies.enqueue == []


def test_stop_denies_a_stranger_before_the_run_status(monkeypatch):
	_, _, seen = _env(monkeypatch, user="stranger@example.com", perms={}, run_status="Ready")
	with pytest.raises(FakePermissionError):
		api.stop_line_profile_pass(run_uuid="run-1")
	assert seen.capture == []


def test_retry_phase2_analyze_by_the_owner(monkeypatch):
	_, _, seen = _env(monkeypatch, run_status="Failed")
	assert api.retry_phase2_analyze(run_uuid="run-1")["status"] == "Analyzing"
	assert not seen.analyzed and not seen.saved
	assert seen.queued == [(DOCNAME, SESSION_UUID, "run-1", OWNER, {})]


def test_batch_isolates_a_foreign_run(monkeypatch):
	other = "other@example.com"
	doc = fake_session_doc(phase_2_runs=[SimpleNamespace(run_uuid="run-1", status="Failed", ended_at=None)])
	fake = make_fake_frappe(
		sessions={SESSION_UUID: session_row(), "uuid-2": session_row(name="SESS-2", owner=other)},
		runs={
			"run-1": {"name": "RUN-1", "parent": DOCNAME, "status": "Failed"},
			"run-2": {"name": "RUN-2", "parent": "SESS-2", "status": "Failed"},
		},
		perms=owner_perms(), docs={DOCNAME: doc},
	)
	install(monkeypatch, fake)
	saved, analyzed = [], []
	monkeypatch.setattr(api, "_save_parent_bypassing_perms", lambda parent: saved.append(parent.name))
	install_module(monkeypatch, "optimus.line_profile.analyzer", SimpleNamespace(run_analyze=lambda s, r: analyzed.append((s, r))))
	queued = []
	def request(docname, session_uuid, run_uuid, requested_by):
		queued.append(run_uuid)
		return {"run_uuid": run_uuid, "session_uuid": session_uuid, "status": "Analyzing", "ran_inline": False}
	install_module(monkeypatch, "optimus.line_profile.jobs", SimpleNamespace(request=request, is_live=lambda row: False,
		MAX_ATTEMPTS=MAX_ATTEMPTS, runs_counted_by_limit=runs_counted_by_limit))
	install_module(monkeypatch, "optimus.line_profile.capture", SimpleNamespace(runs_with_input=lambda runs: set(runs)))
	out = api.retry_phase2_analyzes_batch(run_uuids='["run-1", "run-2"]')
	assert queued == ["run-1"] and not analyzed
	assert out["tallies"] == {"Ready": 0, "Failed": 1, "Analyzing": 1, "Skipped": 0}
	assert out["results"][0] == {"run_uuid": "run-1", "session_uuid": SESSION_UUID, "status": "Analyzing", "ran_inline": False}
	assert out["results"][1]["run_uuid"] == "run-2" and out["results"][1]["status"] == "Failed"
	assert not saved


@pytest.mark.rq
@pytest.mark.parametrize("kind", ["rq", "exit"])
def test_batch_interrupt_stops_further_admissions_and_detaches_context(monkeypatch, kind):
	_env(monkeypatch, run_status="Failed")
	Timeout = pytest.importorskip("rq.timeouts", exc_type=ImportError).JobTimeoutException
	interrupt = Timeout("fake timeout") if kind == "rq" else SystemExit("fake exit")
	called = []
	def fail(run):
		called.append(run)
		try:
			raise ValueError("private inner detail")
		except ValueError:
			raise interrupt
	monkeypatch.setattr(api, "retry_phase2_analyze", fail)
	with pytest.raises(type(interrupt)) as caught:
		api.retry_phase2_analyzes_batch(["run-1", "run-2"])
	assert called == ["run-1"]
	assert caught.value.__context__ is None
	assert (caught.value is interrupt) == (kind == "exit")


@pytest.mark.parametrize("status", ["Recording", "Ready"])
def test_retry_refuses_non_retryable_run_before_queue(monkeypatch, status):
	_, _, seen = _env(monkeypatch, run_status=status)
	with pytest.raises(FakeValidationError):
		api.retry_phase2_analyze(run_uuid="run-1")
	assert not seen.queued and not seen.analyzed


def test_retry_refuses_a_run_whose_captured_input_is_gone(monkeypatch):
	_, _, seen = _env(monkeypatch, run_status="Failed")
	monkeypatch.setattr(sys.modules["optimus.line_profile.capture"], "runs_with_input", lambda runs: set())
	with pytest.raises(FakeValidationError, match="captured data is gone"):
		api.retry_phase2_analyze(run_uuid="run-1")
	assert not seen.queued and not seen.analyzed


def test_a_refused_retry_uses_no_rate_limit_budget(monkeypatch):
	_, _, seen = _env(monkeypatch, run_status="Failed")
	monkeypatch.setattr(sys.modules["optimus.line_profile.capture"], "runs_with_input", lambda runs: set())
	charged = []
	monkeypatch.setattr(api.ratelimit, "enforce_user_rate_limit", lambda action, **kw: charged.append(action))
	with pytest.raises(FakeValidationError, match="captured data is gone"):
		api.retry_phase2_analyze(run_uuid="run-1")
	assert charged == []


def test_a_retry_over_the_attempts_limit_uses_no_rate_limit_budget(monkeypatch):
	_, _, seen = _env(monkeypatch, run_status="Failed")
	real = api.frappe.db.get_value
	def get_value(doctype, filters=None, fieldname="name", as_dict=False, **kw):
		row = real(doctype, filters, fieldname, as_dict, **kw)
		return {**row, "analyze_attempts": MAX_ATTEMPTS} if "analyze_attempts" in fieldname else row
	monkeypatch.setattr(api.frappe.db, "get_value", get_value)
	charged = []
	monkeypatch.setattr(api.ratelimit, "enforce_user_rate_limit", lambda action, **kw: charged.append(action))
	with pytest.raises(FakeValidationError, match="retry limit reached"):
		api.retry_phase2_analyze(run_uuid="run-1")
	assert charged == [] and not seen.queued


def test_retry_goes_ahead_when_redis_cannot_say(monkeypatch):
	_, _, seen = _env(monkeypatch, run_status="Failed")
	def boom(runs):
		raise ConnectionError("synthetic Redis failure")
	monkeypatch.setattr(sys.modules["optimus.line_profile.capture"], "runs_with_input", boom)
	assert api.retry_phase2_analyze(run_uuid="run-1")["status"] == "Analyzing"
	assert [queued[2] for queued in seen.queued] == ["run-1"]


def test_a_live_analysis_attaches_even_without_input(monkeypatch):
	_, _, seen = _env(monkeypatch, run_status="Analyzing")
	monkeypatch.setattr(sys.modules["optimus.line_profile.capture"], "runs_with_input", lambda runs: set())
	monkeypatch.setattr(sys.modules["optimus.line_profile.jobs"], "is_live", lambda row: row["status"] == "Analyzing")
	assert api.retry_phase2_analyze(run_uuid="run-1")["status"] == "Analyzing"
	assert [queued[2] for queued in seen.queued] == ["run-1"]


def test_stop_never_falls_back_inline_when_scheduler_is_disabled(monkeypatch):
	_, _, seen = _env(monkeypatch)
	sys.modules["frappe.utils.scheduler"].is_scheduler_disabled = lambda: True
	out = api.stop_line_profile_pass(run_uuid="run-1")
	assert out["status"] == "Analyzing" and out["ran_inline"] is False
	assert seen.queued and not seen.analyzed


def test_manual_start_obeys_the_configured_run_cap_before_capture(monkeypatch):
	_, _, seen = _env(monkeypatch)
	monkeypatch.setattr("optimus.settings.get_config", lambda: SimpleNamespace(phase2_max_runs_per_session=1))
	with pytest.raises(FakeValidationError, match="the most allowed"):
		api.start_line_profile_pass(SESSION_UUID, PICKS, auto_expand=False)
	assert not seen.capture and not seen.saved


@pytest.mark.parametrize("statuses,refused", [
	(("Failed", "Failed"), False), (("Ready", "Failed"), False), (("Ready", "Analyzing"), True), (("Recording", "Failed"), False),
])
def test_run_cap_counts_only_runs_that_are_not_failed(monkeypatch, statuses, refused):
	_, _, seen = _env(monkeypatch)
	api.frappe.get_doc("Optimus Session", DOCNAME).phase_2_runs = [
		SimpleNamespace(run_uuid=f"old-{i}", status=status, ended_at=None) for i, status in enumerate(statuses)]
	monkeypatch.setattr("optimus.settings.get_config", lambda: SimpleNamespace(phase2_max_runs_per_session=2))
	if refused:
		with pytest.raises(FakeValidationError, match="already has 2 line profiling runs"):
			api.start_line_profile_pass(SESSION_UUID, PICKS, auto_expand=False)
		assert not seen.capture
	else:
		api.start_line_profile_pass(SESSION_UUID, PICKS, auto_expand=False)
		assert seen.saved


def test_a_run_cap_refusal_in_a_batch_does_not_stop_the_other_runs(monkeypatch):
	_, doc, seen = _env(monkeypatch, run_status="Failed")
	doc.phase_2_runs = [SimpleNamespace(run_uuid="run-1", status="Failed", ended_at=None),
		SimpleNamespace(run_uuid="old", status="Ready", ended_at=None)]
	monkeypatch.setattr("optimus.settings.get_config", lambda: SimpleNamespace(phase2_max_runs_per_session=1))
	real = api._phase2_run_gate
	def gate(run_uuid, **kw):
		ref, run = real("run-1", **kw)
		return ref, {**run, "status": "Analyzing"} if run_uuid == "run-2" else run
	monkeypatch.setattr(api, "_phase2_run_gate", gate)
	out = api.retry_phase2_analyzes_batch(["run-1", "run-2"])
	assert [r["status"] for r in out["results"]] == ["Failed", "Analyzing"]
	assert [queued[2] for queued in seen.queued] == ["run-2"]


def test_runs_counted_by_limit_reads_rows_and_dicts():
	rows = [SimpleNamespace(status="Ready"), {"status": "Failed"}, {"status": "Recording"}, SimpleNamespace(status="Failed")]
	assert runs_counted_by_limit(rows) == 2
	assert runs_counted_by_limit(None) == 0


@pytest.mark.parametrize("status,others,refused", [
	("Failed", ("Ready",), True), ("Failed", ("Failed",), False), ("Analyzing", ("Ready",), False),
])
def test_retrying_a_failed_run_needs_room_under_the_run_cap(monkeypatch, status, others, refused):
	_, doc, seen = _env(monkeypatch, run_status=status)
	doc.phase_2_runs = [SimpleNamespace(run_uuid="run-1", status=status, ended_at=None)] + [
		SimpleNamespace(run_uuid=f"old-{i}", status=other, ended_at=None) for i, other in enumerate(others)]
	monkeypatch.setattr("optimus.settings.get_config", lambda: SimpleNamespace(phase2_max_runs_per_session=1))
	if refused:
		with pytest.raises(FakeValidationError, match="already has 1 line profiling runs"):
			api.retry_phase2_analyze(run_uuid="run-1")
		assert not seen.queued
	else:
		assert api.retry_phase2_analyze(run_uuid="run-1")["status"] == "Analyzing"


def test_start_prepares_picks_before_sql_lock(monkeypatch):
	_, _, seen = _env(monkeypatch)
	def lock(*args, **kwargs):
		assert seen.prepared == [[{"dotted_path": "app.mod.fn", "source": "freeform"}]]
	monkeypatch.setattr(api, "_lock_phase2_for_write", lock)
	api.start_line_profile_pass(SESSION_UUID, PICKS, auto_expand=False)
	assert seen.capture[0][1]["prepared"] == seen.prepared[0]
	assert "picks" not in seen.capture[0][1]


def test_start_persists_the_recording_actor(monkeypatch):
	perms = {("read", DOCNAME, MANAGER): True, ("write", DOCNAME, MANAGER): True}
	_, doc, _ = _env(monkeypatch, user=MANAGER, roles=("System Manager",), perms=perms)
	api.start_line_profile_pass(SESSION_UUID, PICKS, auto_expand=False)
	assert doc.phase_2_runs[-1].recording_user == MANAGER


def test_failed_admission_cleans_only_its_own_capture(monkeypatch):
	_, _, seen = _env(monkeypatch)
	def fail(parent):
		raise RuntimeError("simulated save failure")
	monkeypatch.setattr(api, "_save_parent_bypassing_perms", fail)
	with pytest.raises(RuntimeError, match="simulated save failure"):
		api.start_line_profile_pass(SESSION_UUID, PICKS, auto_expand=False)
	run_uuid = seen.capture[0][1]["run_uuid"]
	assert seen.capture[1:] == [("stop", run_uuid, OWNER)]
	assert seen.cleaned == [run_uuid]


def test_admission_rechecks_permission_after_sql_lock(monkeypatch):
	fake, _, seen = _env(monkeypatch)
	def lock(*args, **kwargs):
		fake.has_permission = lambda *a, **kw: False
	monkeypatch.setattr(api, "_lock_phase2_for_write", lock)
	with pytest.raises(FakePermissionError):
		api.start_line_profile_pass(SESSION_UUID, PICKS, auto_expand=False)
	assert not seen.capture and not seen.saved


def test_stop_uses_recording_actor_and_current_requester(monkeypatch):
	perms = {("read", DOCNAME, MANAGER): True, ("write", DOCNAME, MANAGER): True}
	fake, _, seen = _env(monkeypatch, user=MANAGER, roles=("System Manager",), perms=perms)
	get_value = fake.db.get_value
	def get(doctype, filters, fieldname, **kw):
		out = get_value(doctype, filters, fieldname, **kw)
		if doctype == "Optimus Phase Two Run" and isinstance(out, dict):
			out["recording_user"] = "capture-user@example.com"
		return out
	fake.db = SimpleNamespace(**{**vars(fake.db), "get_value": get})
	api.stop_line_profile_pass("run-1")
	assert seen.capture == [("stop", "run-1", "capture-user@example.com")]
	assert seen.queued[0][3] == MANAGER


def test_retry_uses_current_requester(monkeypatch):
	perms = {("read", DOCNAME, MANAGER): True, ("write", DOCNAME, MANAGER): True}
	_, _, seen = _env(monkeypatch, user=MANAGER, roles=("System Manager",), perms=perms, run_status="Failed")
	api.retry_phase2_analyze("run-1")
	assert seen.queued[0][3] == MANAGER


def test_oversized_picks_json_is_rejected_before_parsing(monkeypatch):
	_, _, seen = _env(monkeypatch)
	with pytest.raises(FakeValidationError):
		api.start_line_profile_pass(SESSION_UUID, '[{"dotted_path":"app.fn","source":"' + "x" * 64000 + '"}]', auto_expand=False)
	assert not seen.prepared and not seen.capture


_OVERFLOWED_TREE = {"function": "<root>", "filename": "", "lineno": 0, "cumulative_ms": 700.0, "children": [{
	"function": "looped_validate", "filename": "apps/ugly_code/ugly_code/python/common.py", "lineno": 6,
	"self_ms": 500.0, "cumulative_ms": 700.0, "children": [],
}]}


def _picker_env(monkeypatch, content, *inline_trees):
	"""A session with one action row that only points at the File that holds its tree, then one
	row for each tree of ``inline_trees``."""
	rows = [marker(), *(json.dumps(tree) for tree in inline_trees)]
	actions = [SimpleNamespace(call_tree_json=row, call_tree_overflow_file=None) for row in rows]
	doc = fake_session_doc(actions=actions)
	install(monkeypatch, make_fake_frappe(sessions={SESSION_UUID: session_row()}, docs={DOCNAME: doc}))
	monkeypatch.setattr(api, "_require_session_permission", lambda *a, **kw: DOCNAME)
	FakeFiles().install(monkeypatch).add(content, docname=DOCNAME)


def test_picker_offers_the_functions_of_an_overflowed_action(monkeypatch):
	_picker_env(monkeypatch, _OVERFLOWED_TREE)

	out = api.get_phase2_candidates(session_uuid=SESSION_UUID)

	assert "ugly_code.python.common.looped_validate" in [c["dotted_path"] for c in out["candidates"]]
	assert out["diagnostic"]["trees_parsed_ok"] == 1 and out["diagnostic"]["hint"] == ""


def test_picker_says_when_the_saved_call_tree_cannot_be_read(monkeypatch):
	_picker_env(monkeypatch, None)

	out = api.get_phase2_candidates(session_uuid=SESSION_UUID)

	assert out["candidates"] == [] and out["observations"] == []
	assert out["diagnostic"]["trees_parsed_ok"] == 0
	assert "saved call tree file of this session cannot be read" in out["diagnostic"]["hint"]
	assert "new session" in out["diagnostic"]["hint"]


def test_picker_says_when_the_saved_call_trees_are_too_large_to_load(monkeypatch):
	_picker_env(monkeypatch, _OVERFLOWED_TREE)
	monkeypatch.setattr(call_tree_store, "OVERFLOW_READ_BUDGET_BYTES", 0)

	out = api.get_phase2_candidates(session_uuid=SESSION_UUID)

	hint = out["diagnostic"]["hint"]
	assert "too large together" in hint and "cannot be read" not in hint


_FRAMEWORK_TREE = {"function": "<root>", "filename": "", "lineno": 0, "cumulative_ms": 700.0, "children": [{
	"function": "savedocs", "filename": "apps/frappe/frappe/desk/form/save.py", "lineno": 1,
	"self_ms": 500.0, "cumulative_ms": 700.0, "children": [],
}]}


def _picker_with_ignored_frames(monkeypatch, content):
	"""The picker's answer when the only frames of the readable trees are on the Ignored Apps list."""
	_picker_env(monkeypatch, content, _FRAMEWORK_TREE)
	monkeypatch.setattr("optimus.settings.get_ignored_apps", lambda: ("frappe",))
	out = api.get_phase2_candidates(session_uuid=SESSION_UUID)
	assert out["candidates"] == [] and out["observations"] == []
	assert out["diagnostic"]["ignored_apps_filtered"] == 1
	return out["diagnostic"]["hint"]


def test_picker_tells_of_an_unreadable_file_next_to_ignored_frames(monkeypatch):
	hint = _picker_with_ignored_frames(monkeypatch, None)

	assert "saved call tree file of this session cannot be read" in hint and "new session" in hint
	assert "1 candidate frame(s)" in hint and "Ignored Apps" in hint and "keep at least one entry" in hint
	assert "but all" not in hint  # the ignored frames are not the whole story


def test_picker_tells_of_trees_over_the_budget_next_to_ignored_frames(monkeypatch):
	monkeypatch.setattr(call_tree_store, "OVERFLOW_READ_BUDGET_BYTES", 0)

	hint = _picker_with_ignored_frames(monkeypatch, _OVERFLOWED_TREE)

	assert "too large together" in hint and "cannot be read" not in hint
	assert "1 candidate frame(s)" in hint and "Ignored Apps" in hint and "keep at least one entry" in hint
	assert "but all" not in hint


def test_picker_blames_ignored_apps_alone_when_every_file_is_read(monkeypatch):
	_picker_env(monkeypatch, _FRAMEWORK_TREE, _FRAMEWORK_TREE)
	monkeypatch.setattr("optimus.settings.get_ignored_apps", lambda: ("frappe",))

	out = api.get_phase2_candidates(session_uuid=SESSION_UUID)

	assert out["diagnostic"]["hint"] == (
		"Call trees loaded, but all 1 candidate frame(s) belong to apps on your Ignored Apps list, "
		"so none are offered here. Remove that app from Optimus Settings › Ignored Apps (keep at "
		"least one entry clearing the list restores the framework-app defaults), or type the "
		"function you want below."
	)


@pytest.mark.parametrize(
	"lost, hint",
	[
		(
			{"unreadable": 1},
			"The saved call tree file of this session cannot be read, so there is no function to offer. "
			"Record the flow again in a new session, or type the function you want below.",
		),
		(
			{"over_budget": 1},
			"The saved call trees of this session are too large together to load, so there is no "
			"function to offer. Type the function you want below.",
		),
	],
	ids=["unreadable", "over-budget"],
)
def test_picker_does_not_name_ignored_apps_when_no_frame_was_ignored(lost, hint):
	assert api._picker_empty_hint(2, 2, 1, 0, **lost) == hint


@pytest.mark.parametrize("lost", [{"unreadable": 1}, {"over_budget": 1}], ids=["unreadable", "over-budget"])
def test_picker_gives_no_hint_while_it_offers_a_function(lost):
	assert api._picker_empty_hint(2, 2, 1, 5, ignored_apps_filtered=4, **lost) == ""


def test_auto_expand_walks_an_overflowed_tree(monkeypatch):
	_, doc, _seen = _env(monkeypatch)
	doc.actions = [SimpleNamespace(call_tree_json=marker(), call_tree_overflow_file=None)]
	FakeFiles().install(monkeypatch).add(_OVERFLOWED_TREE, docname=DOCNAME)
	walked = []
	monkeypatch.setattr(sys.modules["optimus.line_profile.picker"], "expand_hot_chain",
		lambda trees, *a, **k: walked.append(trees) or [])

	api.start_line_profile_pass(SESSION_UUID, '[{"dotted_path":"app.mod.fn","source":"curated"}]', auto_expand=True)

	assert walked == [[_OVERFLOWED_TREE]]
