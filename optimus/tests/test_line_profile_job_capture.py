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
import types

import pytest

pytest.importorskip("line_profiler")

import frappe  # noqa: E402

from optimus.line_profile import capture as cap  # noqa: E402
from optimus.line_profile import hooks as lp_hooks  # noqa: E402
from optimus.tests.phase2_cache_fake import Cache as FakeCache  # noqa: E402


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


@pytest.fixture
def flow(lp_env, monkeypatch):
	"""A recorded request and its jobs, queued through the real enqueue wrapper."""
	import frappe.utils

	import optimus

	queued = []
	background_jobs = types.ModuleType("frappe.utils.background_jobs")
	background_jobs.enqueue = lambda method, **kwargs: queued.append(kwargs)
	monkeypatch.setitem(sys.modules, "frappe.utils.background_jobs", background_jobs)
	monkeypatch.setattr(frappe.utils, "background_jobs", background_jobs, raising=False)
	monkeypatch.setattr(frappe, "enqueue", None, raising=False)
	monkeypatch.setattr(frappe, "conf", {"optimus_phase2_overhead_budget_seconds": 0}, raising=False)
	monkeypatch.setattr(optimus, "_outside_user_flow", lambda *a: False)
	monkeypatch.setattr(lp_hooks.hooks_callbacks, "_should_skip_request", lambda: False)
	optimus._patch_enqueue()
	cap.start_line_profile_pass(
		session_uuid="sess-1", run_uuid="run-abc", user=lp_env.user,
		picks=[{"dotted_path": "ugly_hot.bg_recheck_users", "source": "curated"}],
	)
	import ugly_hot

	def work(switch_to):
		ugly_hot.bg_recheck_users()
		if switch_to:
			frappe.session.user = switch_to
		background_jobs.enqueue("ugly_hot.bg_recheck_users")
		return queued[-1]

	def request(switch_to=None):
		"""Serve a request that queues a job. Returns the job's kwargs."""
		frappe.session.user = lp_env.user
		frappe.local = types.SimpleNamespace(cache={})
		lp_hooks.before_request_line_profile()
		job_kwargs = work(switch_to)
		lp_hooks.after_request_line_profile()
		return job_kwargs

	def job(job_kwargs, user, switch_to=None):
		"""Run a queued job as ``user``. Returns the kwargs of the job that it queues."""
		frappe.session.user = user
		frappe.local = types.SimpleNamespace(cache={})
		lp_hooks.before_job_line_profile(method="m", kwargs=job_kwargs)
		assert job_kwargs == {}  # the marker never reaches the method
		child_kwargs = work(switch_to)
		lp_hooks.after_job_line_profile(method="m", kwargs=job_kwargs)
		return child_kwargs

	def traced_calls():
		lines = [r for batch in cap.read_all_samples("run-abc") for r in batch if r["lineno"] == 4]
		return sum(r["hits"] for r in lines) // 20000

	return types.SimpleNamespace(request=request, job=job, traced_calls=traced_calls, user=lp_env.user)


def test_job_queued_after_a_user_switch_is_line_profiled(flow):
	job_kwargs = flow.request(switch_to="Administrator")
	flow.job(job_kwargs, user="Administrator")
	assert flow.traced_calls() == 2  # the request and the job


def test_job_of_a_traced_job_is_line_profiled_after_a_user_switch(flow):
	child_kwargs = flow.job(flow.request(), user=flow.user, switch_to="Administrator")
	flow.job(child_kwargs, user="Administrator")
	assert flow.traced_calls() == 3


def test_job_queued_by_the_recording_user_keeps_the_plain_marker(flow):
	# Workers that still run the older code understand this form.
	assert flow.request() == {"_lp_session_id": "run-abc"}


def test_job_queued_after_a_user_switch_is_not_traced_after_stop(flow):
	job_kwargs = flow.request(switch_to="Administrator")
	cap.stop_line_profile_pass("run-abc", flow.user)
	flow.job(job_kwargs, user="Administrator")
	assert flow.traced_calls() == 1  # only the request
