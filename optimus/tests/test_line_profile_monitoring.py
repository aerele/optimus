# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Line profiling must never leak the process-global ``sys.monitoring`` profiler tool.

On Python 3.12+ line_profiler drives ``sys.monitoring`` tool id 2 (PROFILER_ID).
A botched teardown can leave its line-trace events registered process-wide, so
every subsequent request in the worker is line-traced (CPU saturation, frozen
UI). These tests pin that the teardown always releases tool 2.
"""

import contextlib
import html
import json
import sys
import threading
import types
from concurrent.futures import ThreadPoolExecutor

import pytest

pytest.importorskip("line_profiler")

import frappe  # noqa: E402
from line_profiler import LineProfiler  # noqa: E402

from optimus.line_profile import analyzer  # noqa: E402
from optimus.line_profile import capture as cap  # noqa: E402
from optimus.line_profile import hooks as lp_hooks  # noqa: E402
from optimus.tests.phase2_cache_fake import Cache  # noqa: E402

HAS_MON = hasattr(sys, "monitoring")
pytestmark = pytest.mark.skipif(not HAS_MON, reason="sys.monitoring requires Python 3.12+")
PID = sys.monitoring.PROFILER_ID if HAS_MON else None


def _hot():
	x = 0
	for i in range(20):
		x = x + i
	return x


def _leak_tool():
	"""Register tool 2 as ``line_profiler`` with line events on exactly the
	state a botched line_profiler teardown leaves behind. Done via raw
	``sys.monitoring`` (not ``LineProfiler.enable_by_count``) so it can't desync
	line_profiler's process-global manager across tests."""
	if sys.monitoring.get_tool(PID) is not None:
		sys.monitoring.set_events(PID, 0)
		sys.monitoring.free_tool_id(PID)
	sys.monitoring.use_tool_id(PID, "line_profiler")
	sys.monitoring.set_events(PID, sys.monitoring.events.LINE)


@pytest.fixture(autouse=True)
def _guarantee_no_leak_escapes():
	# Belt-and-suspenders: never let a leaked tool 2 from one test poison the
	# rest of the suite (it would silently slow every following test).
	yield
	if HAS_MON and sys.monitoring.get_tool(PID) is not None:
		try:
			sys.monitoring.set_events(PID, 0)
			sys.monitoring.free_tool_id(PID)
		except Exception:
			pass


def test_release_reclaims_leaked_tool():
	_leak_tool()
	assert sys.monitoring.get_tool(PID) == "line_profiler"  # leaked + tracing
	assert sys.monitoring.get_events(PID) != 0

	cap.release_monitoring_tool()

	assert sys.monitoring.get_tool(PID) is None
	assert sys.monitoring.get_events(PID) == 0


def test_release_is_idempotent():
	cap.release_monitoring_tool()  # nothing registered
	cap.release_monitoring_tool()  # still safe
	assert sys.monitoring.get_tool(PID) is None


def _drive_after_request(monkeypatch, profiler, serialize_raises=False):
	monkeypatch.setattr(frappe, "log_error", lambda *a, **k: None, raising=False)
	monkeypatch.setattr(frappe, "local",
		types.SimpleNamespace(_lp_profiler=profiler, _lp_run_uuid="r1"), raising=False)
	if serialize_raises:
		monkeypatch.setattr(cap, "serialize_stats",
			lambda p: (_ for _ in ()).throw(RuntimeError("boom")), raising=True)
	else:
		monkeypatch.setattr(cap, "serialize_stats", lambda p: [], raising=True)
	monkeypatch.setattr(cap, "flush_samples", lambda r, s: None, raising=True)
	lp_hooks.after_request_line_profile()


def test_after_request_releases_tool(monkeypatch):
	p = LineProfiler()
	p.add_function(_hot)
	p.enable_by_count()
	_hot()
	_drive_after_request(monkeypatch, p)
	# The hook must leave NO global line-trace hook behind.
	assert sys.monitoring.get_tool(PID) is None


def test_after_request_releases_even_when_serialize_raises(monkeypatch):
	# If serialize/flush blows up, the tool must STILL be released (finally).
	p = LineProfiler()
	p.add_function(_hot)
	p.enable_by_count()
	_hot()
	_drive_after_request(monkeypatch, p, serialize_raises=True)
	assert sys.monitoring.get_tool(PID) is None


def test_after_request_releases_tool_even_when_disable_fails(monkeypatch):
	# The production bug: line_profiler's teardown raised "tool 2 is not in use"
	# and left tool 2 registered → process-wide tracing leak. Simulate that
	# leaked state, then drive after_request with a profiler whose disable
	# raises; the hook's finally-release must STILL clear tool 2.
	# (Pre-fix this assertion fails the leak survives.)
	_leak_tool()
	assert sys.monitoring.get_tool(PID) == "line_profiler"

	class BrokenProfiler:
		def disable_by_count(self):
			raise ValueError("tool 2 is not in use")

		def disable(self):
			raise ValueError("tool 2 is not in use")

	_drive_after_request(monkeypatch, BrokenProfiler())
	assert sys.monitoring.get_tool(PID) is None


# ---------------------------------------------------------------------------
# Startup probe + LOUD pre-arm orphan-reclaim logging (Critical Risk #3).
# ---------------------------------------------------------------------------
# A worker that died mid-line profiling leaves tool 2 owned by ``line_profiler``;
# on respawn, the next request inherits the orphan AND immediately gets
# line-traced. The per-arm self-heal in line_profile/hooks.py catches it,
# but ONLY when the next line profiling request fires every interim request
# pays the trace tax. The startup probe in optimus/__init__.py runs at
# app-import and reclaims the orphan immediately. The pre-arm self-heal
# stays as a per-request safety net, now with a LOUD log so the operator
# sees when it actually triggers.


class _LogCapture:
	"""Tiny replacement for frappe.logger().error so tests can assert
	the message without depending on Frappe's logging configuration."""

	def __init__(self):
		self.warnings: list[str] = []

	def error(self, msg: str) -> None:
		self.warnings.append(msg)


def _patch_logger(monkeypatch) -> _LogCapture:
	cap = _LogCapture()
	monkeypatch.setattr(frappe, "logger", lambda *a, **k: cap, raising=False)
	return cap


def test_startup_probe_releases_line_profiler_orphan_and_logs(monkeypatch):
	"""Tool 2 owned by line_profiler at probe time → auto-reclaim + WARN log.
	This is the worker-respawn-after-mid-line profiling-crash case."""
	import optimus

	cap = _patch_logger(monkeypatch)
	_leak_tool()
	assert sys.monitoring.get_tool(PID) == "line_profiler"

	optimus._startup_probe_tool2()

	# Reclaimed.
	assert sys.monitoring.get_tool(PID) is None
	# Logged loudly so journalctl / Error Log captures the recovery.
	assert any("orphan" in m.lower() and "line_profiler" in m for m in cap.warnings), (
		f"expected an orphan-reclaim warning; got: {cap.warnings!r}"
	)


def test_startup_probe_warns_about_unknown_owner_without_reclaiming(monkeypatch):
	"""Tool 2 owned by something else → WARN but DO NOT touch. Operator
	needs the log signal; we don't stomp another component's profiler."""
	import optimus

	cap = _patch_logger(monkeypatch)

	# Own tool 2 as a non-line_profiler value (e.g. a third-party profiler).
	if sys.monitoring.get_tool(PID) is not None:
		sys.monitoring.set_events(PID, 0)
		sys.monitoring.free_tool_id(PID)
	sys.monitoring.use_tool_id(PID, "some_other_profiler")

	try:
		optimus._startup_probe_tool2()
		# Still owned the probe must NOT touch a non-line_profiler tool.
		assert sys.monitoring.get_tool(PID) == "some_other_profiler"
		# Warning logged.
		assert any(
			"already owned" in m and "some_other_profiler" in m for m in cap.warnings
		), f"expected an unknown-owner warning; got: {cap.warnings!r}"
	finally:
		# Cleanup (the autouse fixture also handles this, but be defensive).
		try:
			sys.monitoring.set_events(PID, 0)
			sys.monitoring.free_tool_id(PID)
		except Exception:
			pass


def test_startup_probe_silent_when_no_owner(monkeypatch):
	"""Happy path: nobody owns tool 2 at startup → probe is silent."""
	import optimus

	cap = _patch_logger(monkeypatch)
	# Ensure clean state.
	if sys.monitoring.get_tool(PID) is not None:
		sys.monitoring.set_events(PID, 0)
		sys.monitoring.free_tool_id(PID)
	assert sys.monitoring.get_tool(PID) is None

	optimus._startup_probe_tool2()

	assert cap.warnings == []
	assert sys.monitoring.get_tool(PID) is None


def test_startup_probe_silent_on_python_without_sys_monitoring(monkeypatch):
	"""Python 3.11 and earlier have no sys.monitoring the probe must
	be a clean no-op (no exception, no warning)."""
	import optimus

	cap = _patch_logger(monkeypatch)
	# Hide sys.monitoring for the duration of this test.
	monkeypatch.delattr(sys, "monitoring", raising=True)

	optimus._startup_probe_tool2()  # must not raise

	assert cap.warnings == []


def test_per_request_pre_arm_logs_when_reclaiming_orphan(monkeypatch):
	"""The per-request self-heal in line_profile.hooks must log a WARN when it
	reclaims an orphan (a silent reclaim would hide the leak)."""
	logged: list[str] = []
	monkeypatch.setattr(lp_hooks.safe_call, "log_error_line", logged.append)
	monkeypatch.setattr(frappe, "session", types.SimpleNamespace(user="u@x.com"), raising=False)
	monkeypatch.setattr(frappe, "local", types.SimpleNamespace(), raising=False)
	monkeypatch.setattr(cap, "is_active", lambda user: "run-1")
	monkeypatch.setattr(lp_hooks.hooks_callbacks, "_should_skip_request", lambda: False)
	monkeypatch.setattr(cap, "make_profiler", lambda run_uuid: types.SimpleNamespace(
		enable_by_count=lambda: None, disable_by_count=lambda: None))
	monkeypatch.setattr(cap, "active_profiler_count", lambda: 0)
	monkeypatch.setattr(cap, "incr_active_profilers", lambda: 1)
	monkeypatch.setattr(cap, "start_overhead_watchdog", lambda run_uuid, budget: None)
	monkeypatch.setattr(lp_hooks, "_renew_active", lambda user: None)

	# The worker-respawn state: tool 2 owned by line_profiler, no profiler on frappe.local.
	_leak_tool()
	lp_hooks.before_request_line_profile()

	assert sys.monitoring.get_tool(PID) is None  # reclaimed
	assert any("reclaiming orphan" in line for line in logged), (
		f"expected pre-arm reclaim warning; got: {logged!r}"
	)


def test_pyproject_pins_line_profiler_5_x():
	"""pyproject.toml must require line_profiler >= 5.x. The 4.x line uses the
	legacy sys.settrace path, which doesn't go through tool 2 and isn't covered
	by the tool-2 leak fix."""
	import os
	import re

	pyproject_path = os.path.join(
		os.path.dirname(__file__), "..", "..", "pyproject.toml"
	)
	with open(pyproject_path) as f:
		text = f.read()
	m = re.search(r'"line_profiler\s*(?P<spec>[^"]*)"', text)
	assert m, "line_profiler dependency line not found in pyproject.toml"
	spec = m.group("spec")
	# Accept >=5.0, >=5.1, ==5.x, ~=5.0, etc. anything that doesn't
	# permit 4.x. The bare ">=4.0" historical value should fail here.
	assert ">=5" in spec or "==5" in spec or "~=5" in spec, (
		f"line_profiler must be pinned to >=5.x; pyproject has: {spec!r}"
	)


# ---------------------------------------------------------------------------
# Cross-thread safety: the process-wide active-profiler count gates the
# forcible free + the orphan reclaim. Under a gthread worker, freeing tool 2
# while a sibling thread is mid-profile desyncs line_profiler's shared manager
# (the tool-2 leak class). The count ensures we only free / reclaim at 0.
# ---------------------------------------------------------------------------


class _NoopProfiler:
	def disable_by_count(self):
		pass


class TestActiveProfilerCountGate:
	@pytest.fixture(autouse=True)
	def _reset_count(self):
		cap._active_profiler_count = 0
		yield
		cap._active_profiler_count = 0

	def test_after_request_keeps_tool_while_sibling_active(self, monkeypatch):
		"""Two concurrent profilers (count==2). When the first finishes, tool 2
		must NOT be freed the sibling is still tracing. Only the last one out
		frees it."""
		cap._active_profiler_count = 2  # two gthread requests profiling at once
		_leak_tool()                    # tool 2 registered (a profiler is active)
		assert sys.monitoring.get_tool(PID) == "line_profiler"

		_drive_after_request(monkeypatch, _NoopProfiler())   # first finishes: 2 -> 1
		assert cap.active_profiler_count() == 1
		assert sys.monitoring.get_tool(PID) == "line_profiler"  # NOT freed

		_drive_after_request(monkeypatch, _NoopProfiler())   # last finishes: 1 -> 0
		assert cap.active_profiler_count() == 0
		assert sys.monitoring.get_tool(PID) is None             # now freed

	def test_incr_decr_floor_and_roundtrip(self):
		assert cap.incr_active_profilers() == 1
		assert cap.incr_active_profilers() == 2
		assert cap.decr_active_profilers() == 1
		assert cap.decr_active_profilers() == 0
		# Never goes negative even if decremented past zero.
		assert cap.decr_active_profilers() == 0


# ---------------------------------------------------------------------------
# One traced request or job at a time in a server process.
# ---------------------------------------------------------------------------
# Python 3.12+ has one set of line callbacks for the whole process, so a second
# LineProfiler cuts the first one short. These drive the real hooks and the real
# line_profiler on several threads, as a gthread server does.

_PICKED_APP = """def work(times, each=None):
	total = 0
	for i in range(times):
		total += i
		if each:
			each(i)
	return total
"""
_LOOP_LINE = 4  # one hit for each pass


class _CountingCache(Cache):
	def __init__(self):
		super().__init__()
		self.ttls = {}

	def incr(self, key):
		self.data[key] = str(int(self.data.get(key, 0)) + 1).encode()

	def expire(self, key, seconds):
		self.ttls[key] = seconds


class _Local(threading.local):
	def __init__(self):
		self.cache = {}


class _Session(threading.local):
	user = "a@x.com"


@pytest.fixture
def server(monkeypatch, tmp_path):
	"""A fake site with one picked app function. ``start`` arms a run for a user."""
	from optimus.renderer import source

	(tmp_path / "picked_app.py").write_text(_PICKED_APP)
	monkeypatch.syspath_prepend(str(tmp_path))
	monkeypatch.delitem(sys.modules, "picked_app", raising=False)
	monkeypatch.setattr(source, "_installed_apps", lambda: {"picked_app"})
	cache = _CountingCache()
	monkeypatch.setattr(frappe, "cache", cache, raising=False)
	monkeypatch.setattr(frappe, "local", _Local(), raising=False)
	monkeypatch.setattr(frappe, "session", _Session(), raising=False)
	monkeypatch.setattr(frappe, "conf", {"optimus_phase2_overhead_budget_seconds": 0}, raising=False)
	monkeypatch.setattr(frappe, "log_error", lambda *a, **k: None, raising=False)
	monkeypatch.setattr(frappe, "get_doc", lambda *a: types.SimpleNamespace(actions=[]), raising=False)
	monkeypatch.setattr(lp_hooks.hooks_callbacks, "_should_skip_request", lambda: False)
	monkeypatch.setattr(lp_hooks, "_renew_active", lambda user: None)
	monkeypatch.setattr(cap, "_active_profiler_count", 0)
	monkeypatch.setattr(cap, "_tracing_thread", None, raising=False)
	cap._resolved_fns_by_run.clear()

	def start(run_uuid, user="a@x.com"):
		cap.start_line_profile_pass(session_uuid="s1", run_uuid=run_uuid, user=user,
			picks=[{"dotted_path": "picked_app.work", "source": "curated"}])

	yield types.SimpleNamespace(cache=cache, start=start)

	for manager in list(LineProfiler._managers.values()):  # also those of threads that ended
		for profiler in list(manager.active_instances):
			profiler.enable_count = 0
			with contextlib.suppress(ValueError):  # it lost the tool, which a failing test shows
				manager._handle_disable_event(profiler)
	cap.release_monitoring_tool()


def _new_local():
	"""Frappe gives each request and job an empty ``frappe.local``."""
	frappe.local.__dict__.clear()
	frappe.local.cache = {}


def _start_request(times):
	"""A request up to the point where its after hook would run."""
	import picked_app

	_new_local()
	lp_hooks.before_request_line_profile()
	picked_app.work(times)


def _request(times, each=None, user=None):
	import picked_app

	if user:
		frappe.session.user = user
	_new_local()
	lp_hooks.before_request_line_profile()
	picked_app.work(times, each)
	lp_hooks.after_request_line_profile()


def _job(times, run_uuid=None):
	import picked_app

	kwargs = {"_lp_session_id": run_uuid} if run_uuid else {}
	_new_local()
	lp_hooks.before_job_line_profile(method="m", kwargs=kwargs)
	picked_app.work(times)
	lp_hooks.after_job_line_profile(method="m", kwargs=kwargs)


def _on_another_thread(fn, *args):
	with ThreadPoolExecutor(max_workers=1) as pool:
		return pool.submit(fn, *args).result()


def _while_a_request_is_traced(times, other, *args):
	"""Run ``other`` on a second thread while a request of ``times`` passes is traced here."""
	_request(times, lambda i: _on_another_thread(other, *args) if i == 0 else None)


def _report(run_uuid):
	"""What the analysis of a run gives: hits of the loop line, warnings, the report's panel."""
	from optimus import renderer

	results, result, total_ms = analyzer._compute_run("session-1", run_uuid)
	row = types.SimpleNamespace(run_uuid=run_uuid, status="Ready", started_at=None, ended_at=None,
		total_ms=total_ms, picks_json="[]", results_json=json.dumps(results),
		warnings_json=json.dumps(result.warnings))
	panel = renderer._render_line_drilldown_panel(types.SimpleNamespace(phase_2_runs=[row]))
	hits = sum(line["hits"] for fn in results for line in fn["lines"] if line["lineno"] == _LOOP_LINE)
	return types.SimpleNamespace(hits=hits, warnings=result.warnings, panel=html.unescape(panel))


def _left_out(count):
	return (
		f"Partial line data: {count} request(s) or job(s) ran while another one was traced in the same "
		"server process, so their lines are missing or incomplete. Run one request at a time to measure it."
	)


def _counted(server):
	return [key for key in server.cache.data if b"overlapped" in key]


class TestOneTracedRequestPerProcess:
	def test_the_first_of_two_parallel_requests_keeps_its_lines(self, server):
		server.start("run-a")

		with ThreadPoolExecutor(max_workers=1) as second:

			def overlap(i):  # passes 5 to 9 run while the second request is in progress
				if i == 5:
					second.submit(_start_request, 3).result()
				elif i == 10:
					second.submit(lp_hooks.after_request_line_profile).result()

			_request(20, overlap)

		report = _report("run-a")
		assert report.hits == 23  # line_profiler also counts the other thread's 3 passes
		assert report.warnings == [_left_out(1)]
		assert _left_out(1) in report.panel
		[counter] = _counted(server)
		assert server.cache.ttls[counter] == cap.DATA_TTL_SECONDS
		cap.cleanup_run("run-a")
		assert not _counted(server)

	def test_a_run_left_out_says_why_it_is_empty(self, server):
		server.start("run-a")
		server.start("run-b", user="b@x.com")

		_while_a_request_is_traced(20, _request, 3, None, "b@x.com")

		left_out = _report("run-b")
		assert left_out.hits == 0
		assert left_out.warnings == [_left_out(1)]  # and no "weren't exercised" beside it
		assert _left_out(1) in left_out.panel
		assert "No line data in this pass:" in left_out.panel
		assert "Not exercised in this pass:" not in left_out.panel
		assert _report("run-a").warnings == []

	def test_a_job_is_left_out_while_a_request_is_traced(self, server):
		server.start("run-a")

		_while_a_request_is_traced(20, _job, 3, "run-a")

		assert _report("run-a").warnings == [_left_out(1)]

	@pytest.mark.parametrize("next_work", [_request, _job], ids=["request", "job"])
	def test_a_claim_left_by_a_live_thread_ends_with_its_next_work(self, server, next_work):
		server.start("run-a")

		def untraced():
			frappe.session.user = "nobody@x.com"
			next_work(1)

		with ThreadPoolExecutor(max_workers=1) as owner:  # the thread stays alive
			owner.submit(_start_request, 1).result()  # another app's after hook fails
			owner.submit(untraced).result()
			_request(3)

		assert _report("run-a").hits == 3
		assert not _counted(server)

	def test_a_claim_ends_with_its_request(self, server):
		server.start("run-a")

		with ThreadPoolExecutor(max_workers=1) as first:
			first.submit(_request, 2).result()
			_request(3)

		assert _report("run-a").hits == 5
		assert not _counted(server)

	def test_a_dead_thread_does_not_block_tracing(self, server):
		server.start("run-a")
		_on_another_thread(_start_request, 1)

		_request(3)

		assert _report("run-a").hits == 3

	def test_the_claim_is_held_until_the_tool_is_freed(self, server, monkeypatch):
		server.start("run-a")
		_start_request(3)
		free, arrived = cap.release_monitoring_tool, []

		def free_as_another_request_arrives():
			if not arrived:
				arrived.append(True)
				_on_another_thread(_start_request, 3)  # it must not get the tool about to be freed
			free()

		monkeypatch.setattr(cap, "release_monitoring_tool", free_as_another_request_arrives)

		lp_hooks.after_request_line_profile()

		assert _report("run-a").warnings == [_left_out(1)]

	def test_an_owner_whose_liveness_cannot_be_read_does_not_block_tracing(self, server, monkeypatch):
		server.start("run-a")
		owner = threading.Thread(target=_start_request, args=(1,))
		owner.start()
		owner.join()

		def ended_greenlet():  # what Python 3.14 does for a gevent greenlet that has ended
			raise RuntimeError("thread is not alive")

		monkeypatch.setattr(owner, "is_alive", ended_greenlet)

		_request(3)

		assert _report("run-a").hits == 3

	def test_requests_in_a_row_are_all_traced(self, server):
		server.start("run-a")

		_request(2)
		_request(2)

		report = _report("run-a")
		assert (report.hits, report.warnings) == (4, [])
		assert not _counted(server)

	def test_python_without_sys_monitoring_never_refuses(self, server, monkeypatch):
		with ThreadPoolExecutor(max_workers=1) as owner:
			assert owner.submit(cap.claim_tracing).result()
			monkeypatch.delattr(sys, "monitoring")  # 3.10 and 3.11 trace per thread

			assert cap.claim_tracing()
