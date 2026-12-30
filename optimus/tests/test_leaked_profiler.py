# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""A profiler left running by a request or job that skipped its after hook is stopped by the next one."""

import threading
import types

import pytest

import optimus
from optimus import capture, infra_capture, settings
from optimus import hooks_callbacks as hc

frappe = hc.frappe

ALICE = "alice@example.com"
LEAK_LINE = "optimus: stopped a Python profiler left running by an earlier request or job"


class _Store:
	"""``optimus.session`` while ALICE records."""

	def get_active_session_for(self, user):
		return "s1" if user == ALICE else None

	def get_session_meta(self, uuid):
		return {"capture_python_tree": True}

	def register_recording(self, session_uuid, recording_uuid, user=None):
		return True


@pytest.fixture
def env(monkeypatch):
	pytest.importorskip("pyinstrument")
	state = types.SimpleNamespace(store=_Store(), recorders=0, profilers=[], lines=[])

	def record_forced():
		state.recorders += 1
		frappe.local._recorder = types.SimpleNamespace(uuid=f"rec{state.recorders}", cleanup=lambda: None)

	real_start = hc._capture._start_pyi_session

	def start(**kwargs):
		prof = real_start(**kwargs)
		if prof is not None:
			state.profilers.append(prof)
		return prof

	monkeypatch.setattr(hc, "session", state.store)
	monkeypatch.setattr(frappe, "local", types.SimpleNamespace(form_dict={}), raising=False)
	monkeypatch.setattr(frappe, "session", types.SimpleNamespace(user=ALICE), raising=False)
	monkeypatch.setattr(frappe, "conf", {}, raising=False)
	monkeypatch.setattr(frappe, "log_error", lambda *a, **kw: None, raising=False)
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
	yield state
	# A leaked profiler would poison every later test of this thread.
	for prof in state.profilers:
		if prof.is_running:
			prof.stop()


def _next_request(user=ALICE):
	"""What ``frappe.init`` does between two requests of one worker: a new, empty ``frappe.local``."""
	frappe.local = types.SimpleNamespace(
		form_dict={}, response=None, request=types.SimpleNamespace(path="/api/method/frappe.client.get")
	)
	frappe.session.user = user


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
