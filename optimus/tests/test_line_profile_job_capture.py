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


# ---------------------------------------------------------------------------
# A deadlocked job: Frappe wipes ``frappe.local`` and runs the job again, with
# the same kwargs (marker already popped) and without ``after_job``.
# ---------------------------------------------------------------------------


@pytest.fixture
def retry_env(lp_env, monkeypatch):
	import ugly_hot

	rq_job = types.SimpleNamespace()
	rq = types.SimpleNamespace(get_current_job=lambda: rq_job)
	monkeypatch.setitem(sys.modules, "rq", rq)
	monkeypatch.setattr(cap, "_active_profiler_count", 0)
	monkeypatch.setattr(frappe, "conf", {"optimus_phase2_overhead_budget_seconds": 0}, raising=False)
	monkeypatch.setattr(lp_hooks, "_renew_active", lambda user: None)
	made = []
	make_profiler = cap.make_profiler
	monkeypatch.setattr(cap, "make_profiler", lambda run: made.append(make_profiler(run)) or made[-1])
	cap.start_line_profile_pass(
		session_uuid="sess-1", run_uuid="A", user=lp_env.user,
		picks=[{"dotted_path": "ugly_hot.bg_recheck_users", "source": "curated"}],
	)

	def attempt(kwargs, *, user=lp_env.user, dies=False, keeps_local=False):
		if not keeps_local:
			monkeypatch.setattr(frappe, "local", types.SimpleNamespace(cache={}))
		frappe.session.user = user
		lp_hooks.before_job_line_profile(method="m", kwargs=kwargs)
		ugly_hot.bg_recheck_users(**kwargs)
		if not dies:
			lp_hooks.after_job_line_profile(method="m", kwargs=kwargs)

	yield types.SimpleNamespace(user=lp_env.user, rq_job=rq_job, attempt=attempt)
	for profiler in filter(None, made):
		while profiler.enable_count:
			profiler.disable_by_count()
	cap.release_monitoring_tool()


# Frappe 16 retries as the job's user; Frappe 15 does not pass it on, so as Administrator.
@pytest.mark.parametrize("retry_user", ["u@x.com", "Administrator"])
def test_retried_job_is_line_profiled(retry_env, retry_user):
	kwargs = {"_lp_session_id": "A"}
	retry_env.attempt(kwargs, dies=True)
	retry_env.attempt(kwargs, user=retry_user, dies=True)

	retry_env.attempt(kwargs, user=retry_user)

	assert _hits("A") == CALLS


# With is_async=False Frappe keeps frappe.local for the retry, so the first profiler is still on.
def test_retry_that_keeps_frappe_local_starts_no_second_profiler(retry_env):
	kwargs = {"_lp_session_id": "A"}
	retry_env.attempt(kwargs, dies=True)

	retry_env.attempt(kwargs, keeps_local=True)

	assert cap.active_profiler_count() == 0
	assert _hits("A") == 2 * CALLS


def test_retry_after_stop_is_not_line_profiled(retry_env):
	kwargs = {"_lp_session_id": "A"}
	retry_env.attempt(kwargs, dies=True)
	cap.stop_line_profile_pass("A", retry_env.user)

	retry_env.attempt(kwargs)

	assert _hits("A") == 0


def test_untagged_job_is_not_traced_and_keeps_no_retry_state(retry_env):
	retry_env.attempt({})

	assert _hits("A") == 0
	assert not hasattr(retry_env.rq_job, "_optimus_retry_state")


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
