# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""End-to-end reproduction of line capture for a background-job
function.

Drives the real capture functions in-process (no bench/worker): arm a pass, run
the picked function through the before/after_job hooks, aggregate and confirm
the (basename, qualname) drilldown lookup the finding card uses returns the hot
line.
"""

import sys
import threading
import time
import types

import pytest

pytest.importorskip("line_profiler")

import frappe  # noqa: E402

from optimus.line_profile import capture as cap  # noqa: E402
from optimus.line_profile import hooks as lp_hooks  # noqa: E402
from optimus.tests.phase2_cache_fake import Cache as FakeCache  # noqa: E402

HOT_LINE = 4
CALLS = 20000  # hits on the hot line for one traced call


def _hits(run_uuid):
	return sum(
		line["hits"]
		for batch in cap.read_all_samples(run_uuid)
		for line in batch
		if line["lineno"] == HOT_LINE
	)


@pytest.fixture
def lp_env(monkeypatch, tmp_path):
	# A real importable module with a deliberate hot line.
	mod_dir = tmp_path
	(mod_dir / "ugly_hot.py").write_text(
		"def bg_recheck_users(doc_name=None):\n"
		"    total = 0\n"
		"    for i in range(20000):\n"
		"        total += (i * i) % 7   # the hot line\n"
		"    return total\n"
	)
	monkeypatch.syspath_prepend(str(mod_dir))
	sys.modules.pop("ugly_hot", None)

	from optimus.renderer import source
	monkeypatch.setattr(source, "_installed_apps", lambda: {"ugly_hot"})
	cache = FakeCache()
	monkeypatch.setattr(frappe, "cache", cache, raising=False)
	monkeypatch.setattr(frappe, "local", types.SimpleNamespace(cache={}), raising=False)
	monkeypatch.setattr(frappe, "session", types.SimpleNamespace(user="u@x.com"), raising=False)
	monkeypatch.setattr(frappe, "log_error", lambda *a, **k: None, raising=False)
	# _should_skip_request is only used by the request hook; not needed here.
	cap._resolved_fns_by_run.clear()
	return types.SimpleNamespace(cache=cache, user="u@x.com")


def test_bg_job_line_capture_end_to_end(lp_env):
	run_uuid = "run-abc"
	# 1. Arm: resolve + store picks + set active flag.
	resolved = cap.start_line_profile_pass(
		session_uuid="sess-1", run_uuid=run_uuid, user=lp_env.user,
		picks=[{"dotted_path": "ugly_hot.bg_recheck_users", "source": "curated"}],
	)
	assert any(r.get("eligible") for r in resolved), resolved

	# 2. Simulate the job running with line profiling active.
	import ugly_hot
	job_kwargs = {"_lp_session_id": run_uuid, "doc_name": "X"}
	lp_hooks.before_job_line_profile(method="ugly_hot.bg_recheck_users", kwargs=job_kwargs)
	# Marker must be popped so it doesn't crash the real method call.
	assert "_lp_session_id" not in job_kwargs
	ugly_hot.bg_recheck_users(**job_kwargs)
	lp_hooks.after_job_line_profile(method="ugly_hot.bg_recheck_users", kwargs=job_kwargs, result=None)

	# 3. Aggregate THE capture assertion: at least one line has real timing.
	samples = cap.read_all_samples(run_uuid)
	picks = cap.read_picks_meta(run_uuid)
	results = cap.aggregate_samples(samples, picks)
	assert len(results) == 1
	lines = results[0]["lines"]
	hot = [ln for ln in lines if (ln["hits"] or 0) > 0 and (ln["total_ms"] or 0) > 0]
	assert hot, (
		"Line profiling captured NO per-line timing for the bg-job function "
		f"samples={samples!r} results={results!r}"
	)

	# 4. Linking the (basename, qualname) lookup the finding card uses.
	from optimus import renderer
	doc = types.SimpleNamespace(phase_2_runs=[
		types.SimpleNamespace(status="Ready", results_json=__import__("json").dumps(results)),
	])
	index = renderer._build_line_drilldown_callsite_index(doc)
	# The bg_recheck_users finding's callsite: basename common-style + bare function.
	import os
	key = (os.path.basename(results[0]["file"]), "bg_recheck_users")
	assert key in index, f"drilldown index missing {key}; keys={list(index)}"
	assert index[key].get("lineno")


# ---------------------------------------------------------------------------
# A profiler left running: Frappe retries a deadlocked job without ``after_job``
# and wipes ``frappe.local``; another app's failing after hook skips ours.
# ---------------------------------------------------------------------------


@pytest.fixture
def leak_env(lp_env, monkeypatch):
	import ugly_hot

	monkeypatch.setattr(cap, "_thread_capture", threading.local(), raising=False)
	monkeypatch.setattr(cap, "_active_profiler_count", 0)
	conf = {"optimus_phase2_overhead_budget_seconds": 0}
	monkeypatch.setattr(frappe, "conf", conf, raising=False)
	monkeypatch.setattr(lp_hooks, "_renew_active", lambda user: None)
	monkeypatch.setattr(lp_hooks.hooks_callbacks, "_should_skip_request", lambda: False)
	logged = []
	monkeypatch.setattr(lp_hooks.safe_call, "log_error_line", lambda message, **kw: logged.append(message))
	made = []
	make_profiler = cap.make_profiler
	monkeypatch.setattr(cap, "make_profiler", lambda run: made.append(make_profiler(run)) or made[-1])

	def arm(run_uuid):
		cap.start_line_profile_pass(
			session_uuid="sess-1", run_uuid=run_uuid, user=lp_env.user,
			picks=[{"dotted_path": "ugly_hot.bg_recheck_users", "source": "curated"}],
		)

	def wipe_local():
		monkeypatch.setattr(frappe, "local", types.SimpleNamespace(cache={}))

	def run_job(run_uuid=None, *, dies=False, idle=0):
		kwargs = {"_lp_session_id": run_uuid} if run_uuid else {}
		lp_hooks.before_job_line_profile(method="m", kwargs=kwargs)
		time.sleep(idle)
		ugly_hot.bg_recheck_users()
		if dies:
			wipe_local()
		else:
			lp_hooks.after_job_line_profile(method="m", kwargs=kwargs)

	yield types.SimpleNamespace(
		user=lp_env.user, conf=conf, logged=logged, arm=arm, run_job=run_job,
		wipe_local=wipe_local, work=ugly_hot.bg_recheck_users,
	)
	for profiler in filter(None, made):
		while profiler.enable_count:
			profiler.disable_by_count()
	cap.release_monitoring_tool()


def _assert_tracing_is_off():
	assert cap.active_profiler_count() == 0
	if hasattr(sys, "monitoring"):
		assert sys.monitoring.get_tool(sys.monitoring.PROFILER_ID) is None


def test_next_job_stops_the_profiler_a_retried_job_left_running(leak_env):
	leak_env.arm("A")
	leak_env.run_job("A", dies=True)

	leak_env.run_job()

	_assert_tracing_is_off()
	assert len(leak_env.logged) == 1 and "left running" in leak_env.logged[0]


def test_leftover_that_used_up_its_budget_does_not_empty_the_next_run(leak_env):
	leak_env.conf["optimus_phase2_overhead_budget_seconds"] = 0.05
	leak_env.arm("A")
	leak_env.run_job("A", dies=True)
	time.sleep(0.15)  # the budget timer fires on the profiler nobody ended
	cap.stop_line_profile_pass("A", leak_env.user)
	leak_env.conf["optimus_phase2_overhead_budget_seconds"] = 0

	leak_env.arm("B")
	leak_env.run_job("B")

	assert _hits("B") == CALLS


def test_leftover_budget_timer_does_not_cut_the_next_run(leak_env):
	leak_env.conf["optimus_phase2_overhead_budget_seconds"] = 0.3
	leak_env.arm("A")
	leak_env.run_job("A", dies=True)
	cap.stop_line_profile_pass("A", leak_env.user)
	leak_env.conf["optimus_phase2_overhead_budget_seconds"] = 0

	leak_env.arm("B")
	leak_env.run_job("B", idle=0.5)  # past the leftover's budget

	assert _hits("B") == CALLS


@pytest.mark.parametrize("still_recording", [True, False])
def test_next_request_stops_a_profiler_its_after_hook_never_ended(leak_env, still_recording):
	leak_env.arm("A")
	lp_hooks.before_request_line_profile()
	leak_env.work()
	leak_env.wipe_local()
	if not still_recording:
		cap.stop_line_profile_pass("A", leak_env.user)

	lp_hooks.before_request_line_profile()
	leak_env.work()
	lp_hooks.after_request_line_profile()

	_assert_tracing_is_off()
	assert len(leak_env.logged) == 1


def test_after_hook_with_nothing_to_end_keeps_the_leftover_for_the_next_job(leak_env):
	leak_env.arm("A")
	leak_env.run_job("A", dies=True)
	lp_hooks.after_request_line_profile()  # a request whose before hook never ran

	leak_env.run_job()

	_assert_tracing_is_off()


def test_job_that_ended_normally_leaves_nothing_to_stop(leak_env):
	leak_env.arm("A")
	leak_env.run_job("A")

	leak_env.run_job("A")

	assert leak_env.logged == []
	assert _hits("A") == 2 * CALLS


def test_job_run_inside_a_traced_request_keeps_the_requests_profiler(leak_env):
	leak_env.arm("A")
	lp_hooks.before_request_line_profile()
	leak_env.work()
	lp_hooks.before_job_line_profile(method="m", kwargs={})
	leak_env.work()
	lp_hooks.after_request_line_profile()

	assert _hits("A") == 2 * CALLS
	assert leak_env.logged == []
