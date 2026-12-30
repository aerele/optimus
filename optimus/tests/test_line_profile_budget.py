# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Line profiling overhead budget: profiling must observe without spoiling the flow.

A time-budget watchdog auto-disengages line tracing mid-request so a hot-loop
function can't freeze the user's flow. These tests pin the watchdog wiring and
the budget-hit flag deterministically (fake profiler for the hooks; raw
sys.monitoring registration for the disengage path no real line_profiler
enable, so line_profiler's process-global manager can't desync across tests).
"""

import json
import pickle
import subprocess
import sys
import time
import types
from contextvars import ContextVar
from pathlib import Path

import frappe
import pytest

from optimus import safe_call
from optimus.line_profile import capture as cap
from optimus.line_profile import hooks as lp_hooks

HAS_MON = hasattr(sys, "monitoring")
PID = sys.monitoring.PROFILER_ID if HAS_MON else None


class FakeCache:
	def __init__(self):
		self.store = {}

	def get_value(self, k):
		return self.store.get(k)

	def make_key(self, k):
		return k

	def set(self, k, v, ex=None):
		"""The raw write, which raises when Redis is down (``set_value`` would hide that)."""
		self.store[k] = pickle.loads(v)
		self.expires_in_sec = ex

	def delete_value(self, k):
		self.store.pop(k, None)


class FakeProfiler:
	"""Stand-in so hook tests exercise the watchdog wiring without a real
	LineProfiler (which would touch the global sys.monitoring manager)."""

	def __init__(self):
		self.enabled = 0

	def enable_by_count(self):
		self.enabled += 1

	def disable_by_count(self):
		self.enabled -= 1

	def get_stats(self):
		return types.SimpleNamespace(timings={}, unit=1e-6)


@pytest.fixture
def env(monkeypatch):
	cache = FakeCache()
	monkeypatch.setattr(frappe, "cache", cache, raising=False)
	monkeypatch.setattr(frappe, "log_error", lambda *a, **k: None, raising=False)
	monkeypatch.setattr(frappe, "session", types.SimpleNamespace(user="u@x.com"), raising=False)
	monkeypatch.setattr(frappe, "local", types.SimpleNamespace(), raising=False)
	monkeypatch.setattr(
		frappe, "conf",
		types.SimpleNamespace(get=lambda k, d=None: {"optimus_phase2_overhead_budget_seconds": 10}.get(k, d)),
		raising=False,
	)
	yield types.SimpleNamespace(cache=cache, monkeypatch=monkeypatch)
	# Never let a leaked tool 2 escape to other tests.
	if HAS_MON and sys.monitoring.get_tool(PID) is not None:
		try:
			sys.monitoring.set_events(PID, 0)
			sys.monitoring.free_tool_id(PID)
		except Exception:
			pass


# --------------------------------------------------------------------------
# budget-hit flag + disengage
# --------------------------------------------------------------------------

def test_budget_flag_roundtrip(env):
	assert cap.budget_was_hit("r1") is False
	cap.mark_budget_hit("r1")
	assert cap.budget_was_hit("r1") is True
	cap.clear_budget_hit("r1")
	assert cap.budget_was_hit("r1") is False


def test_disengage_stops_events_without_freeing_tool(env):
	"""The watchdog disengages line tracing by zeroing events; it must NOT
	free_tool_id. Freeing the tool from the timer thread mid-request yanks it
	out from under line_profiler's still-active manager, so its
	``disable_by_count`` fails ("tool 2 is not in use") and orphans a profiler
	whose finalizer later crashes at teardown. Disengage = events 0, tool stays
	registered for line_profiler's own disable to clean up."""
	if HAS_MON:
		sys.monitoring.use_tool_id(PID, "line_profiler")
		sys.monitoring.set_events(PID, sys.monitoring.events.LINE)
	cap._disengage_run("r2")
	if HAS_MON:
		# Still ours (not freed) → line_profiler.disable_by_count stays valid…
		assert sys.monitoring.get_tool(PID) == "line_profiler"
		# …but line tracing is disengaged so the flow runs at full speed.
		assert sys.monitoring.get_events(PID) == 0
	# Before Python 3.12 nothing can be cut from the timer thread, so the run is not partial.
	assert cap.budget_was_hit("r2") is HAS_MON


@pytest.mark.parametrize("monitoring", [False, True], ids=["before python 3.12", "another tracer"])
def test_a_run_whose_tracing_could_not_be_cut_is_not_marked_partial(env, monitoring):
	"""Python 3.10 and 3.11, or ``LINE_PROFILER_CORE=legacy``: line_profiler traces with
	``sys.settrace``, which the timer thread cannot stop, so the data is complete."""
	if not monitoring:
		env.monkeypatch.setattr(cap, "sys", types.SimpleNamespace())

	cap._disengage_run("r7")

	assert cap.budget_was_hit("r7") is False


@pytest.mark.skipif(
	not HAS_MON or not cap._LP_AVAILABLE,
	reason="needs sys.monitoring + line_profiler",
)
def test_disengage_does_not_desync_real_line_profiler(env):
	"""The watchdog firing mid-request must leave line_profiler's own teardown
	working (no ``ValueError: tool 2 is not in use``, no orphaned profiler)."""
	from line_profiler import LineProfiler

	def hot():
		total = 0
		for i in range(1000):
			total += i
		return total

	prof = LineProfiler()
	prof.add_function(hot)
	prof.enable_by_count()
	try:
		cap._disengage_run("rX")  # watchdog fires while the profiler is live
		# line_profiler's own count-guarded teardown must still succeed.
		prof.disable_by_count()
		assert sys.monitoring.get_tool(PID) is None  # cleanly freed by disable
	finally:
		cap.release_monitoring_tool()


@pytest.mark.skipif(not HAS_MON, reason="sys.monitoring requires Python 3.12+")
def test_started_watchdog_disengages_after_budget(env):
	# A real Timer fires the disengage, which zeroes events on a registered
	# tool 2 (stops the overhead) without freeing it.
	sys.monitoring.use_tool_id(PID, "line_profiler")
	sys.monitoring.set_events(PID, sys.monitoring.events.LINE)
	cap.start_overhead_watchdog("r3", 0.05)
	time.sleep(0.25)
	assert sys.monitoring.get_tool(PID) == "line_profiler"  # not freed
	assert sys.monitoring.get_events(PID) == 0  # tracing disengaged mid-request
	assert cap.budget_was_hit("r3") is True


# --------------------------------------------------------------------------
# the timer thread writes the flag in the request's context
# --------------------------------------------------------------------------

_SITE = ContextVar("optimus_test_site")


class SiteBoundCache(FakeCache):
	"""Like Frappe's cache: a write needs the request's context, and records its expiry."""

	def set(self, k, v, ex=None):
		_SITE.get()  # LookupError on a thread that did not copy the request's context
		super().set(k, v, ex=ex)


def test_the_watchdog_thread_marks_the_run_in_the_requests_context(env):
	cache = SiteBoundCache()
	env.monkeypatch.setattr(frappe, "cache", cache, raising=False)
	# No profiler is tracing here, so stand in for one that was cut.
	env.monkeypatch.setattr(cap, "disengage_monitoring", lambda: True)
	token = _SITE.set("site-a")
	try:
		cap.start_overhead_watchdog("r4", 0.01).join(5)
	finally:
		_SITE.reset(token)

	assert cap.budget_was_hit("r4") is True
	assert cache.expires_in_sec == cap.DATA_TTL_SECONDS  # the flag outlives the run's other data


class DownCache(FakeCache):
	def set(self, k, v, ex=None):
		raise ConnectionError("redis is down")


def test_a_budget_flag_that_cannot_be_written_is_logged_once(env):
	lines = []
	env.monkeypatch.setattr(safe_call, "_RECENT_LINES", {})
	env.monkeypatch.setattr(frappe, "logger", lambda name=None: types.SimpleNamespace(error=lines.append), raising=False)
	env.monkeypatch.setattr(frappe, "cache", DownCache(), raising=False)

	cap.mark_budget_hit("r5")
	cap.mark_budget_hit("r6")

	assert lines == [
		"optimus: line profiling run r5 stopped tracing at its time budget, but that could not be recorded "
		"(ConnectionError); its report will not say the line data is partial"
	]


_REAL_WRAPPER_SCRIPT = r"""
import json, threading
import frappe
from frappe.utils.redis_wrapper import RedisWrapper
from optimus.line_profile import capture

writes = []

class Recorder(RedisWrapper):
	def set(self, name, value, ex=None, **kw):
		writes.append([name.decode(), ex])
		return True

frappe.local.conf = frappe._dict(db_name="watchdog_db")
frappe.local.cache = {}
frappe.cache = Recorder.from_url("redis://127.0.0.1:1")  # never connected: set() is overridden

capture.disengage_monitoring = lambda: True  # no profiler is tracing in this script
capture.mark_budget_hit("main-run")  # control: the request thread can write
capture.start_overhead_watchdog("timer-run", 0.01).join(5)
print(json.dumps({"writes": writes, "available": capture._FRAPPE_AVAILABLE, "file": capture.__file__}))
"""


def test_the_watchdog_thread_writes_through_the_real_redis_wrapper():
	probe = subprocess.run([sys.executable, "-c", "import frappe.utils.redis_wrapper"], capture_output=True)
	if probe.returncode:
		pytest.skip("real frappe is not importable")
	root = Path(__file__).resolve().parents[2]
	proc = subprocess.run(
		[sys.executable, "-c", _REAL_WRAPPER_SCRIPT], capture_output=True, text=True, timeout=60, cwd=root,
	)
	assert proc.returncode == 0, proc.stderr[-2000:]
	out = json.loads(proc.stdout.strip().splitlines()[-1])
	assert out["available"] and Path(out["file"]).is_relative_to(root), out
	keys = [key for key, _ex in out["writes"]]
	assert any("budget_hit:main-run" in key for key in keys), out
	assert any("budget_hit:timer-run" in key for key in keys), out


# --------------------------------------------------------------------------
# hook wiring (fake profiler deterministic)
# --------------------------------------------------------------------------

def _arm_before(env, budget):
	env.monkeypatch.setattr(cap, "is_active", lambda u: "run-1", raising=False)
	env.monkeypatch.setattr(lp_hooks.hooks_callbacks, "_should_skip_request", lambda: False, raising=False)
	env.monkeypatch.setattr(cap, "make_profiler", lambda r: FakeProfiler(), raising=False)
	env.monkeypatch.setattr(
		frappe, "conf",
		types.SimpleNamespace(get=lambda k, d=None: {"optimus_phase2_overhead_budget_seconds": budget}.get(k, d)),
		raising=False,
	)


def test_before_request_starts_watchdog_and_after_cancels(env):
	_arm_before(env, budget=10)
	lp_hooks.before_request_line_profile()
	wd = getattr(frappe.local, "_lp_watchdog", None)
	assert wd is not None and wd.is_alive()  # observing, with a budget timer armed

	lp_hooks.after_request_line_profile()
	assert getattr(frappe.local, "_lp_watchdog", None) is None
	# Cancelled (Timer.cancel sets `finished`): a within-budget request keeps
	# full data and the timer won't disengage a later request.
	assert wd.finished.is_set()
	assert cap.budget_was_hit("run-1") is False


def test_before_request_no_watchdog_when_budget_zero(env):
	_arm_before(env, budget=0)
	lp_hooks.before_request_line_profile()
	assert getattr(frappe.local, "_lp_watchdog", None) is None  # unlimited = no timer
	lp_hooks.after_request_line_profile()
