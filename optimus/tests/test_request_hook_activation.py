# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""The request and job hooks around one worker: a profiler left running by an earlier request is
stopped, and a user set after ``before_request`` (API key, Basic, OAuth) is still recorded."""

import importlib
import threading
import types

import pytest

import optimus
from optimus import capture, hooks, infra_capture, redis_keys, settings
from optimus import hooks_callbacks as hc
from optimus.line_profile import capture as lp_capture
from optimus.line_profile import hooks as lp_hooks

frappe = hc.frappe

ALICE = "alice@example.com"
BOB = "bob@example.com"
LEAK_LINE = "optimus: stopped a Python profiler left running by an earlier request or job"


class _Store:
	"""``optimus.session``; ``reads`` holds one entry per Redis GET of an active-session pointer."""

	def __init__(self):
		self.active = {ALICE: "s1"}
		self.reads = []
		self.broken = False

	def get_active_session_for(self, user):
		if self.broken:
			raise ConnectionError("redis is down")
		self.reads.append(user)
		return self.active.get(user)

	def get_session_meta(self, uuid):
		return {"capture_python_tree": True}

	def register_recording(self, session_uuid, recording_uuid, user=None):
		return True


class _Cache:
	"""``frappe.cache`` as line profiling reads it; ``reads`` holds one entry per GET."""

	def __init__(self):
		self.runs = {}
		self.reads = []

	def get_value(self, key, *args, **kwargs):
		self.reads.append(key)
		return self.runs.get(key)

	def set_value(self, *args, **kwargs):
		pass


class _LineProfiler:
	def __init__(self):
		self.enabled = 0

	def enable_by_count(self):
		self.enabled += 1

	def disable_by_count(self):
		self.enabled -= 1

	def disable(self):
		pass

	def get_stats(self):
		return types.SimpleNamespace(timings={}, unit=1e-6)


@pytest.fixture
def env(monkeypatch):
	pytest.importorskip("pyinstrument")
	state = types.SimpleNamespace(
		store=_Store(), cache=_Cache(), recorders=0, profilers=[], line_profilers=[], made=[], lines=[],
		line_profiler_available=True,
	)

	def record_forced():
		state.recorders += 1
		frappe.local._recorder = types.SimpleNamespace(uuid=f"rec{state.recorders}", cleanup=lambda: None)

	real_start = hc._capture._start_pyi_session

	def start(**kwargs):
		prof = real_start(**kwargs)
		if prof is not None:
			state.profilers.append(prof)
		return prof

	def make_profiler(run_uuid):
		state.made.append(run_uuid)
		if not state.line_profiler_available:
			return None
		state.line_profilers.append(_LineProfiler())
		return state.line_profilers[-1]

	monkeypatch.setattr(hc, "session", state.store)
	monkeypatch.setattr(frappe, "local", types.SimpleNamespace(form_dict={}), raising=False)
	monkeypatch.setattr(frappe, "session", types.SimpleNamespace(user=ALICE), raising=False)
	monkeypatch.setattr(frappe, "conf", {}, raising=False)
	monkeypatch.setattr(frappe, "log_error", lambda *a, **kw: None, raising=False)
	monkeypatch.setattr(frappe, "cache", state.cache, raising=False)
	monkeypatch.setattr(optimus, "_try_install_capture_wraps", lambda: None)
	monkeypatch.setattr(settings, "is_enabled", lambda: True)
	monkeypatch.setattr(
		settings,
		"get_config",
		lambda: types.SimpleNamespace(skip_users=[], skip_request_paths=[], pyinstrument_sampler_interval_ms=2.5),
	)
	monkeypatch.setattr(infra_capture, "snapshot", lambda: {"cpu": 1})
	monkeypatch.setattr(infra_capture, "diff", lambda a, b: {})
	monkeypatch.setattr(hc._capture, "record_forced", record_forced)
	monkeypatch.setattr(hc._capture, "_start_pyi_session", start)
	monkeypatch.setattr(hc, "_flag_sql_recording_off", lambda *a: None)
	monkeypatch.setattr(hc, "_signed_tree_blob", lambda *a: None)
	monkeypatch.setattr(hc, "_inject_correlation_header", lambda *a, **kw: None)
	monkeypatch.setattr(hc.safe_call, "log_error_line", lambda message, **kw: state.lines.append((message, kw)))
	monkeypatch.setattr(lp_capture, "make_profiler", make_profiler)
	monkeypatch.setattr(lp_capture, "release_monitoring_tool", lambda: None)
	monkeypatch.setattr(lp_capture, "start_overhead_watchdog", lambda run_uuid, seconds: None)
	monkeypatch.setattr(lp_capture, "renew_active", lambda user: None)
	capture._last_profiler.set(None)
	yield state
	# A leaked profiler would poison every later test of this thread.
	for prof in state.profilers:
		if prof.is_running:
			prof.stop()
	capture._last_profiler.set(None)
	while lp_capture.active_profiler_count() > 0:
		lp_capture.decr_active_profilers()


def _next_request(user=ALICE):
	"""What ``frappe.init`` does between two requests of one worker: a new, empty ``frappe.local``."""
	frappe.local = types.SimpleNamespace(
		form_dict={}, response=None, request=types.SimpleNamespace(path="/api/method/frappe.client.get")
	)
	frappe.session.user = user


def _run_hooks(paths):
	for path in paths:
		module, attr = path.rsplit(".", 1)
		getattr(importlib.import_module(module), attr)()


def _request(before, after=None):
	"""Frappe's order: ``before_request`` runs, ``validate_auth`` sets the token's user, then every
	``auth_hooks`` entry runs."""
	_next_request(before)
	_run_hooks(hooks.before_request)
	frappe.session.user = after or before
	_run_hooks(hooks.auth_hooks)


def _finish():
	_run_hooks(hooks.after_request)


def _arm_line_run(env, user, run="run-1"):
	env.cache.runs[redis_keys.lp_active(user)] = run


# ---------------------------------------------------------------------------
# A profiler left running by an earlier request or job
# ---------------------------------------------------------------------------


def _leak_a_profiler(env):
	"""A request whose after hooks never ran."""
	_next_request()
	hc.before_request()
	assert env.profilers[0].is_running


def test_the_next_guest_request_stops_a_leaked_profiler_and_logs_one_line(env):
	_leak_a_profiler(env)
	_next_request("Guest")

	hc.before_request()

	assert not env.profilers[0].is_running
	assert env.lines == [(LEAK_LINE, {"dedupe_key": "leaked profiler"})]


def test_the_next_job_stops_a_leaked_profiler(env):
	_leak_a_profiler(env)
	_next_request("Guest")

	hc.before_job(method="my_app.tasks.rebuild", kwargs={})

	assert not env.profilers[0].is_running
	assert env.lines == [(LEAK_LINE, {"dedupe_key": "leaked profiler"})]


def test_a_job_retried_without_after_job_is_still_profiled(env):
	"""Frappe's deadlock retry destroys ``frappe.local`` and runs the job again without ``after_job``."""
	_next_request()
	first = hc._capture._start_pyi_session(local_proxy=frappe.local, interval_ms=2.5)
	_next_request()

	retry = hc._capture._start_pyi_session(local_proxy=frappe.local, interval_ms=2.5)

	assert retry is not None and not first.is_running


@pytest.mark.parametrize("recorder_removed", [False, True], ids=["normal", "recorder removed"])
def test_a_finished_request_leaves_the_worker_free_to_profile_the_next(env, recorder_removed):
	"""``frappe.recorder.do_not_record`` deletes ``frappe.local._recorder`` inside the handler."""
	_next_request()
	hc.before_request()
	if recorder_removed:
		del frappe.local._recorder

	hc.after_request()

	assert not env.profilers[0].is_running
	_next_request()
	hc.before_request()
	assert len(env.profilers) == 2 and env.lines == []


def test_the_requests_own_profiler_survives_a_second_hook_and_an_inline_job(env):
	_next_request()
	hc.before_request()

	hc.before_request()
	hc.before_job(method="my_app.tasks.rebuild", kwargs={})

	assert env.profilers[0].is_running
	assert env.lines == []


def test_a_profiler_of_another_thread_is_not_touched(env):
	_next_request()
	hc.before_request()
	_next_request("Guest")

	other = threading.Thread(target=hc.before_request)
	other.start()
	other.join()

	assert env.profilers[0].is_running
	assert env.lines == []


def test_a_request_without_a_profiler_has_nothing_to_force_stop(env, monkeypatch):
	stops = []
	monkeypatch.setattr(capture, "_force_stop_inflight_capture", lambda **kw: stops.append(kw))
	_next_request("Guest")

	hc.before_request()
	hc.after_request()

	assert stops == []


@pytest.mark.parametrize("hook", [hc.before_request, lambda: hc.before_job(method="m", kwargs={})])
def test_a_failing_stop_never_leaves_the_hook(env, monkeypatch, hook):
	def fail(local_proxy):
		raise RuntimeError("cannot stop")

	monkeypatch.setattr(capture, "stop_leaked_profiler", fail)
	_next_request("Guest")

	hook()


# ---------------------------------------------------------------------------
# A user set after before_request
# ---------------------------------------------------------------------------


def test_auth_hooks_hold_only_the_phase_1_hook():
	"""A cached hooks list can be newer than a running worker's code, so no new path goes here."""
	assert hooks.auth_hooks == ["optimus.hooks_callbacks.before_request"]
	assert set(hooks.auth_hooks) <= set(hooks.before_request)


@pytest.mark.parametrize(
	"before,after,expected",
	[(BOB, None, (1, 1)), ("Guest", None, (0, 0)), ("Guest", BOB, (1, 1))],
	ids=["cookie", "guest", "token"],
)
def test_a_request_without_a_session_costs_one_get_per_feature(env, before, after, expected):
	_request(before, after)

	assert (len(env.store.reads), len(env.cache.reads)) == expected
	assert env.recorders == 0 and env.made == []


@pytest.mark.parametrize("before", [ALICE, "Guest"], ids=["cookie", "token"])
def test_the_recording_users_request_gets_one_recorder(env, before):
	_request(before, ALICE)

	assert env.recorders == 1 and len(env.profilers) == 1
	assert frappe.local.optimus_session_id == "s1"


@pytest.mark.parametrize("before", [BOB, "Guest"], ids=["cookie", "token"])
def test_line_profiling_starts_once(env, before):
	_arm_line_run(env, BOB)

	_request(before, BOB)

	assert env.made == ["run-1"] and env.line_profilers[0].enabled == 1
	_finish()
	assert env.line_profilers[0].enabled == 0 and lp_capture.active_profiler_count() == 0


def test_a_user_change_without_a_session_starts_the_new_users_line_profiling(env):
	_arm_line_run(env, BOB)

	_request("carol@example.com", BOB)

	assert env.made == ["run-1"]


@pytest.mark.parametrize("available", [True, False])
def test_the_line_hook_builds_a_profiler_at_most_once_per_request(env, available):
	env.line_profiler_available = available
	_arm_line_run(env, ALICE)
	_next_request()

	lp_hooks.before_request_line_profile()
	lp_hooks.before_request_line_profile()

	assert env.made == ["run-1"]


def test_the_first_line_hook_of_a_request_ignores_a_profiler_left_on_local(env):
	"""Only the second run, for a user set later, spares a started profiler."""
	_arm_line_run(env, ALICE)
	_next_request()
	frappe.local._lp_profiler = _LineProfiler()

	lp_hooks.before_request_line_profile()

	assert env.made == ["run-1"] and env.line_profilers[0].enabled == 1


def test_a_user_change_never_replaces_a_started_line_profiler(env):
	_arm_line_run(env, BOB, "run-bob")
	_arm_line_run(env, "carol@example.com", "run-carol")

	_request(BOB, "carol@example.com")

	assert env.made == ["run-bob"] and frappe.local._lp_run_uuid == "run-bob"


def test_a_user_change_during_a_recording_does_not_move_it(env):
	env.store.active[BOB] = "s2"

	_request(ALICE, BOB)

	assert frappe.local.optimus_session_id == "s1" and env.recorders == 1


def test_a_token_user_is_not_line_traced_inside_another_users_recording(env):
	"""A cookie of the recording user plus a token of a user with a line profiling run."""
	_arm_line_run(env, BOB)

	_request(ALICE, BOB)

	assert frappe.local.optimus_session_id == "s1" and env.made == []


def test_a_token_user_who_is_also_recording_is_still_line_traced(env):
	env.store.active[BOB] = "s2"
	_arm_line_run(env, BOB)

	_request("Guest", BOB)

	assert frappe.local.optimus_session_id == "s2" and env.made == ["run-1"]


def test_the_user_markers_do_not_outlive_the_request(env):
	_request(ALICE)

	_finish()

	assert not hasattr(frappe.local, "optimus_checked_user")
	assert frappe.local._lp_checked_user is None


@pytest.mark.parametrize("after", [None, ALICE], ids=["cookie", "token"])
def test_a_failing_session_store_never_leaves_a_hook(env, after):
	env.store.broken = True

	_request("Guest" if after else ALICE, after)

	assert env.recorders == 0


def test_a_failing_line_hook_never_leaves_the_auth_hook(env, monkeypatch):
	def fail():
		raise RuntimeError("line hook failed")

	_next_request("Guest")
	hc.before_request()
	monkeypatch.setattr(lp_hooks, "before_request_line_profile", fail)
	frappe.session.user = ALICE

	_run_hooks(hooks.auth_hooks)

	assert env.recorders == 1
