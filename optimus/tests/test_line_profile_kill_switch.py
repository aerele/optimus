# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Profiler Enabled off: line profiling traces nothing and no new run or session can start, while
a run that is already going can still be stopped."""

import types

import frappe
import pytest

from optimus import api, capture, hooks_callbacks, settings
from optimus.line_profile import capture as lp_capture
from optimus.line_profile import hooks as lp_hooks
from optimus.tests import test_api_phase2_endpoints as phase2
from optimus.tests.gate_fakes import OWNER, SESSION_UUID, FakeValidationError, install, make_fake_frappe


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
def lp_env(monkeypatch):
	state = types.SimpleNamespace(enabled=True, profiler=_LineProfiler(), run="run-1", reads=0)

	def is_enabled():
		state.reads += 1
		return state.enabled

	monkeypatch.setattr(frappe, "log_error", lambda *a, **kw: None, raising=False)
	monkeypatch.setattr(frappe, "session", types.SimpleNamespace(user="u@x.com"), raising=False)
	monkeypatch.setattr(frappe, "local", types.SimpleNamespace(), raising=False)
	monkeypatch.setattr(frappe, "conf", {}, raising=False)
	monkeypatch.setattr(lp_capture, "is_active", lambda user, **kw: state.run)
	monkeypatch.setattr(lp_capture, "make_profiler", lambda run_uuid: state.profiler)
	monkeypatch.setattr(lp_capture, "release_monitoring_tool", lambda: None)
	monkeypatch.setattr(lp_capture, "start_overhead_watchdog", lambda run_uuid, seconds: None)
	monkeypatch.setattr(lp_capture, "renew_active", lambda user: None)
	monkeypatch.setattr(hooks_callbacks, "_should_skip_request", lambda: False)
	monkeypatch.setattr(settings, "is_enabled", is_enabled)
	yield state
	while lp_capture.active_profiler_count() > 0:
		lp_capture.decr_active_profilers()


def _job(run="run-1"):
	kwargs = {"_lp_session_id": run, "x": 1} if run else {"x": 1}
	lp_hooks.before_job_line_profile(method="app.job", kwargs=kwargs)
	return kwargs


@pytest.mark.parametrize("enabled", [True, False])
def test_a_request_is_line_profiled_only_while_optimus_is_enabled(lp_env, enabled):
	lp_env.enabled = enabled

	lp_hooks.before_request_line_profile()

	assert lp_env.profiler.enabled == int(enabled)


@pytest.mark.parametrize("enabled", [True, False])
def test_a_job_is_line_profiled_only_while_optimus_is_enabled(lp_env, enabled):
	lp_env.enabled = enabled

	kwargs = _job()

	assert kwargs == {"x": 1}  # the marker is popped either way
	assert lp_env.profiler.enabled == int(enabled)


def test_settings_are_read_only_after_an_active_run_is_found(lp_env):
	lp_env.run = None

	lp_hooks.before_request_line_profile()
	_job(run=None)
	_job()  # the run stopped before the worker picked the job up

	assert lp_env.reads == 0


@pytest.fixture
def start_env(monkeypatch):
	seen = types.SimpleNamespace(limits=[], stopped=[], force_stops=[])
	fake = make_fake_frappe(user=OWNER)
	install(monkeypatch, fake)
	monkeypatch.setattr(settings, "is_enabled", lambda: False)
	monkeypatch.setattr(api, "session", types.SimpleNamespace(get_active_session_for=lambda user: "old-uuid"))
	monkeypatch.setattr(api, "_stop_session", lambda *a, **kw: seen.stopped.append(a))
	monkeypatch.setattr(api.ratelimit, "enforce_user_rate_limit", lambda *a, **kw: seen.limits.append(a))
	monkeypatch.setattr(capture, "_force_stop_inflight_capture", lambda **kw: seen.force_stops.append(kw))
	seen.fake = fake
	return seen


def test_start_refuses_before_any_side_effect(start_env):
	with pytest.raises(FakeValidationError, match="Profiler Enabled"):
		api.start(label="checkout")

	assert start_env.limits == [] and start_env.stopped == [] and start_env.force_stops == []
	assert start_env.fake.spies.get_doc == []  # no session row is built


def test_a_line_profiling_run_cannot_start(monkeypatch):
	_fake, _doc, seen = phase2._env(monkeypatch)
	monkeypatch.setattr(settings, "is_enabled", lambda: False)

	with pytest.raises(phase2.FakeValidationError, match="Profiler Enabled"):
		api.start_line_profile_pass(session_uuid=SESSION_UUID, picks=phase2.PICKS, auto_expand="0")

	assert seen.capture == [] and seen.prepared == [] and seen.saved == []


def test_a_running_line_profiling_run_can_still_be_stopped(monkeypatch):
	_fake, _doc, seen = phase2._env(monkeypatch)
	monkeypatch.setattr(settings, "is_enabled", lambda: False)

	api.stop_line_profile_pass(run_uuid="run-1")

	assert seen.capture == [("stop", "run-1", OWNER)]
