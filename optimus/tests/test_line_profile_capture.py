# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Tests for optimus.line_profile.capture.aggregate_samples the
pure merge step that turns per-request line_profiler stats into the
analyzer's input shape."""

import html
import json
import sys
import threading
import time
import types

import frappe
import pytest

from optimus.line_profile import analyzer, capture, diff, hooks
from optimus.tests.phase2_cache_fake import Cache


def _pick(dotted_path: str, file: str, lines: list[tuple[int, str]]) -> dict:
	return {
		"dotted_path": dotted_path,
		"qualname": dotted_path.rsplit(".", 1)[-1],
		"file": file,
		"first_lineno": lines[0][0] if lines else 0,
		"source_lines": [{"lineno": ln, "content": txt} for ln, txt in lines],
	}


def _sample(file: str, qualname: str, lineno: int, hits: int, total_us: int) -> dict:
	return {
		"file": file,
		"qualname": qualname,
		"lineno": lineno,
		"hits": hits,
		"total_us": total_us,
	}


class TestAggregateSamplesShape:
	def test_no_samples_yields_zeroed_lines_per_pick(self):
		picks = [_pick("my_app.x", "/p/x.py", [(10, "def x():"), (11, "    return 1")])]

		results = capture.aggregate_samples(samples=[], picks=picks)

		assert len(results) == 1
		entry = results[0]
		assert entry["dotted_path"] == "my_app.x"
		assert entry["file"] == "/p/x.py"
		assert len(entry["lines"]) == 2
		for line in entry["lines"]:
			assert line["hits"] == 0
			assert line["total_ms"] == 0.0
			assert line["per_hit_us"] == 0.0

	def test_lines_carry_content_and_content_hash(self):
		picks = [_pick("my_app.x", "/p/x.py", [(10, "    return 1   ")])]

		results = capture.aggregate_samples(samples=[], picks=picks)

		line = results[0]["lines"][0]
		assert line["lineno"] == 10
		assert line["content"] == "    return 1   "
		# hash uses stripped content so trailing whitespace is normalized
		assert line["content_hash"] == diff.content_hash("    return 1   ")
		assert line["content_hash"] == diff.content_hash("return 1")


class TestAggregateSamplesMerging:
	def test_single_sample_attaches_to_matching_line(self):
		picks = [_pick("my_app.x", "/p/x.py", [(10, "def x():"), (11, "    a = 1")])]
		batch = [_sample("/p/x.py", "x", 11, hits=5, total_us=2000)]

		results = capture.aggregate_samples(samples=[batch], picks=picks)

		lines = {l["lineno"]: l for l in results[0]["lines"]}
		assert lines[10]["hits"] == 0
		assert lines[10]["total_ms"] == 0.0
		assert lines[11]["hits"] == 5
		assert lines[11]["total_ms"] == 2.0  # 2000us / 1000 = 2ms
		assert lines[11]["per_hit_us"] == 400.0  # 2000us / 5

	def test_multiple_batches_sum_hits_and_us(self):
		picks = [_pick("my_app.x", "/p/x.py", [(11, "    a = 1")])]
		batch1 = [_sample("/p/x.py", "x", 11, hits=5, total_us=2000)]
		batch2 = [_sample("/p/x.py", "x", 11, hits=3, total_us=900)]

		results = capture.aggregate_samples(samples=[batch1, batch2], picks=picks)

		line = results[0]["lines"][0]
		assert line["hits"] == 8
		assert line["total_ms"] == 2.9  # (2000+900)/1000
		assert line["per_hit_us"] == round(2900 / 8, 2)

	def test_sample_for_line_not_in_source_is_ignored(self):
		# Stale sample referencing a line that no longer exists in current source
		picks = [_pick("my_app.x", "/p/x.py", [(11, "    a = 1")])]
		batch = [_sample("/p/x.py", "x", 99, hits=1, total_us=100)]

		results = capture.aggregate_samples(samples=[batch], picks=picks)

		assert len(results[0]["lines"]) == 1
		assert results[0]["lines"][0]["lineno"] == 11
		assert results[0]["lines"][0]["hits"] == 0  # nothing attached

	def test_sample_for_unknown_function_is_ignored(self):
		picks = [_pick("my_app.x", "/p/x.py", [(11, "    a = 1")])]
		batch = [_sample("/p/other.py", "unknown", 1, hits=10, total_us=5000)]

		results = capture.aggregate_samples(samples=[batch], picks=picks)

		assert results[0]["lines"][0]["hits"] == 0


class TestAggregateSamplesMultiplePicks:
	def test_each_pick_gets_its_own_entry(self):
		picks = [
			_pick("my_app.alpha", "/p/a.py", [(1, "def alpha(): pass")]),
			_pick("my_app.beta", "/p/b.py", [(1, "def beta(): pass")]),
		]
		batch = [
			_sample("/p/a.py", "alpha", 1, hits=2, total_us=200),
			_sample("/p/b.py", "beta", 1, hits=5, total_us=500),
		]

		results = capture.aggregate_samples(samples=[batch], picks=picks)

		assert len(results) == 2
		by_path = {r["dotted_path"]: r for r in results}
		assert by_path["my_app.alpha"]["lines"][0]["hits"] == 2
		assert by_path["my_app.beta"]["lines"][0]["hits"] == 5

	def test_results_order_matches_picks_order(self):
		picks = [
			_pick("my_app.beta", "/p/b.py", [(1, "x")]),
			_pick("my_app.alpha", "/p/a.py", [(1, "x")]),
		]

		results = capture.aggregate_samples(samples=[], picks=picks)

		assert [r["dotted_path"] for r in results] == ["my_app.beta", "my_app.alpha"]


class _FakeStats:
	"""Stand-in for ``line_profiler.LineStats``: same attribute surface but
	no install dependency on the package."""

	def __init__(self, timings: dict, unit: float = 1e-6):
		self.timings = timings
		self.unit = unit


class _FakeProfiler:
	def __init__(self, stats: _FakeStats):
		self._stats = stats

	def get_stats(self):
		return self._stats


class TestSerializeStats:
	def test_none_profiler_returns_empty(self):
		assert capture.serialize_stats(None) == []

	def test_microsecond_unit_passes_through(self):
		stats = _FakeStats(
			timings={
				("/p/x.py", 10, "MyClass.method"): [(11, 5, 2000), (12, 3, 600)],
			},
			unit=1e-6,
		)
		profiler = _FakeProfiler(stats)

		samples = capture.serialize_stats(profiler)

		assert len(samples) == 2
		first = next(s for s in samples if s["lineno"] == 11)
		assert first["file"] == "/p/x.py"
		assert first["qualname"] == "MyClass.method"
		assert first["hits"] == 5
		assert first["total_us"] == 2000

	def test_millisecond_unit_converted_to_microseconds(self):
		# Some line_profiler versions expose stats.unit = 1e-3 (ms). The
		# serializer must scale to a uniform microsecond shape.
		stats = _FakeStats(
			timings={("/p/x.py", 1, "fn"): [(1, 1, 5)]},  # 5 ms
			unit=1e-3,
		)
		samples = capture.serialize_stats(_FakeProfiler(stats))

		assert samples[0]["total_us"] == 5000

	def test_empty_timings_yields_empty(self):
		stats = _FakeStats(timings={})
		assert capture.serialize_stats(_FakeProfiler(stats)) == []

	def test_three_or_more_tuple_fields_handled(self):
		# line_profiler may emit (lineno, hits, time, time_per_hit) or
		# similar serializer reads only the first three.
		stats = _FakeStats(
			timings={("/p/x.py", 1, "fn"): [(1, 4, 800, 200, "extra")]},
		)
		samples = capture.serialize_stats(_FakeProfiler(stats))

		assert samples[0]["hits"] == 4
		assert samples[0]["total_us"] == 800


# ---------------------------------------------------------------------------
# Stop while a request or job is still traced.
# ---------------------------------------------------------------------------
# These drive the real hooks and the real line_profiler against a fake Redis.

_PICKED_APP = """def work(times, each=None):
	total = 0
	for i in range(times):
		total += i
		if each:
			each(i)
	return total
"""
_LOOP_LINE = 4  # one hit for each pass
_IN_FLIGHT = "profiler:lp:run-a:in_flight"
_NOT_ENDED = (
	"Partial line data: 1 request(s) or job(s) had not ended 30 seconds after Stop, so their lines are "
	"missing. Run the flow again and click Stop after it has finished."
)


class _SetCache(Cache):
	def __init__(self):
		super().__init__()
		self.ttls = {}

	def sadd(self, key, *values):
		self.data.setdefault(self.make_key(key), set()).update(v.encode() for v in values)

	def srem(self, key, *values):
		key = self.make_key(key)
		members = self.data.get(key, set())
		members.difference_update(v.encode() for v in values)
		if not members:  # Redis drops an empty set, and its TTL with it
			self.data.pop(key, None)
			self.ttls.pop(key, None)

	def smembers(self, key):
		return set(self.data.get(self.make_key(key), ()))

	def expire(self, key, seconds):
		self.ttls[key] = seconds


class _Local(threading.local):
	def __init__(self):
		self.cache = {}


class _Callbacks(list):
	add = list.append


@pytest.fixture
def live_site(monkeypatch, tmp_path):
	"""A fake site with one picked app function and an RQ job. ``start`` arms the run ``run-a``."""
	line_profiler = pytest.importorskip("line_profiler")
	from optimus.renderer import source

	(tmp_path / "picked_app.py").write_text(_PICKED_APP)
	monkeypatch.syspath_prepend(str(tmp_path))
	monkeypatch.delitem(sys.modules, "picked_app", raising=False)
	monkeypatch.setattr(source, "_installed_apps", lambda: {"picked_app"})
	cache, logs = _SetCache(), []
	rq = types.ModuleType("rq")
	job = types.SimpleNamespace(id="job-1")
	rq.get_current_job = lambda: job
	monkeypatch.setitem(sys.modules, "rq", rq)
	monkeypatch.setattr(frappe, "cache", cache, raising=False)
	monkeypatch.setattr(frappe, "local", _Local(), raising=False)
	monkeypatch.setattr(frappe, "session", types.SimpleNamespace(user="a@x.com"), raising=False)
	monkeypatch.setattr(frappe, "conf", {"optimus_phase2_overhead_budget_seconds": 0}, raising=False)
	monkeypatch.setattr(frappe, "log_error", lambda *a, **k: None, raising=False)
	monkeypatch.setattr(frappe, "get_doc", lambda *a: types.SimpleNamespace(actions=[]), raising=False)
	monkeypatch.setattr(hooks.safe_call, "log_error_line", lambda line, **k: logs.append(line))
	monkeypatch.setattr(hooks.hooks_callbacks, "_should_skip_request", lambda: False)
	monkeypatch.setattr(hooks, "_renew_active", lambda user: None)
	monkeypatch.setattr(capture, "_active_profiler_count", 0)
	monkeypatch.setattr(capture, "_tracing_thread", None, raising=False)
	capture._resolved_fns_by_run.clear()

	def start():
		capture.start_line_profile_pass(session_uuid="s1", run_uuid="run-a", user="a@x.com",
			picks=[{"dotted_path": "picked_app.work", "source": "curated"}])

	yield types.SimpleNamespace(cache=cache, logs=logs, job=job, rq=rq, start=start)

	for manager in list(line_profiler.LineProfiler._managers.values()):  # also those of dead threads
		for profiler in list(manager.active_instances):
			profiler.enable_count = 0
			manager._handle_disable_event(profiler)
	capture.release_monitoring_tool()


def _new_local(**attributes):
	"""Frappe gives each request and job an empty ``frappe.local``."""
	frappe.local.__dict__.clear()
	frappe.local.__dict__.update(cache={}, **attributes)


def _start_request():
	_new_local(request=types.SimpleNamespace(after_response=_Callbacks()))
	hooks.before_request_line_profile()


def _send_response():
	"""Frappe runs these after the response, also when an after hook failed."""
	for callback in frappe.local.request.after_response:
		callback()


def _traced_request(passes, each=None):
	import picked_app

	_start_request()
	picked_app.work(passes, each)
	hooks.after_request_line_profile()
	_send_response()


def _job_attempt(kwargs, fails=False):
	"""One attempt of a job. Frappe retries with the same kwargs and runs no after hook in between."""
	import picked_app

	_new_local()
	hooks.before_job_line_profile(method="m", kwargs=kwargs)
	picked_app.work(3)
	if not fails:
		hooks.after_job_line_profile(method="m", kwargs=kwargs)


def _marked():
	return {"_lp_session_id": "run-a"}


def _listed(live_site):
	return live_site.cache.smembers(_IN_FLIGHT)


def _report():
	"""What the analysis of the run gives: hits of the loop line, warnings, the report's panel."""
	from optimus import renderer

	results, result, total_ms = analyzer._compute_run("session-1", "run-a")
	row = types.SimpleNamespace(run_uuid="run-a", status="Ready", started_at=None, ended_at=None,
		total_ms=total_ms, picks_json="[]", results_json=json.dumps(results),
		warnings_json=json.dumps(result.warnings))
	panel = renderer._render_line_drilldown_panel(types.SimpleNamespace(phase_2_runs=[row]))
	hits = sum(line["hits"] for fn in results for line in fn["lines"] if line["lineno"] == _LOOP_LINE)
	return types.SimpleNamespace(hits=hits, warnings=result.warnings, panel=html.unescape(panel))


def _stop_during_a_request(live_site, monkeypatch, wait):
	"""Stop at pass 5 of 30. The request goes on once the analysis waits for it, or has ended."""
	waits_or_ended = threading.Event()

	def sleep(seconds):
		waits_or_ended.set()
		time.sleep(0.01)

	monkeypatch.setattr(capture, "time", types.SimpleNamespace(sleep=sleep, monotonic=time.monotonic))
	monkeypatch.setattr(capture, "CAPTURE_WAIT_SECONDS", wait, raising=False)
	live_site.start()
	reports = []

	def stop_and_analyze():
		try:
			capture.stop_line_profile_pass("run-a", "a@x.com")
			reports.append(_report())
			capture.cleanup_run("run-a")
		finally:
			waits_or_ended.set()

	analysis = threading.Thread(target=stop_and_analyze)

	def stop_at_pass_5(i):
		if i == 5:
			analysis.start()
			assert waits_or_ended.wait(30)

	_traced_request(30, stop_at_pass_5)
	analysis.join()
	return reports[0]


class TestStopWhileStillTraced:
	def test_analysis_waits_for_a_request_that_is_still_traced(self, live_site, monkeypatch):
		report = _stop_during_a_request(live_site, monkeypatch, wait=30)

		assert (report.hits, report.warnings, live_site.logs) == (30, [], [])
		assert _IN_FLIGHT not in str(live_site.cache.data)

	def test_a_request_that_does_not_end_in_time_is_counted(self, live_site, monkeypatch):
		report = _stop_during_a_request(live_site, monkeypatch, wait=0)

		assert report.hits == 0
		assert report.warnings == [_NOT_ENDED]  # and no "weren't exercised" beside it
		assert _NOT_ENDED in report.panel
		assert "No line data in this pass:" in report.panel
		assert live_site.logs == [
			"optimus: line times of run run-a arrived after the run's data was deleted and were dropped"
		]

	def test_a_second_analysis_does_not_wait_again(self, live_site, monkeypatch):
		naps = []

		def sleep(seconds):
			naps.append(seconds)
			time.sleep(0.01)

		monkeypatch.setattr(capture, "time", types.SimpleNamespace(sleep=sleep, monotonic=time.monotonic))
		monkeypatch.setattr(capture, "CAPTURE_WAIT_SECONDS", 0.05, raising=False)
		live_site.start()
		_start_request()  # never ends, like a killed process

		first = _report()
		waited = len(naps)
		second = _report()

		assert waited and len(naps) == waited
		assert first.warnings[0] == second.warnings[0] == _NOT_ENDED
		assert live_site.cache.ttls[live_site.cache.make_key(_IN_FLIGHT)] == capture.DATA_TTL_SECONDS
		capture.cleanup_run("run-a")
		assert not _listed(live_site)

	@pytest.mark.parametrize("stop_between", [False, True], ids=["recording", "stopped"])
	def test_a_retried_job_leaves_no_token(self, live_site, stop_between):
		live_site.start()
		kwargs = _marked()

		_job_attempt(kwargs, fails=True)
		assert len(_listed(live_site)) == 1  # the retry is still to come
		if stop_between:
			capture.stop_line_profile_pass("run-a", "a@x.com")
		_job_attempt(kwargs)

		assert not _listed(live_site)

	def test_a_retry_that_is_traced_again_shares_the_token(self, live_site):
		live_site.start()

		_job_attempt(_marked(), fails=True)
		_job_attempt(_marked())

		assert not _listed(live_site)

	def test_a_job_is_listed_until_its_samples_are_stored(self, live_site, monkeypatch):
		live_site.start()
		flush, listed_at_flush = capture.flush_samples, []

		def watched_flush(run_uuid, samples):
			listed_at_flush.append(len(_listed(live_site)))
			flush(run_uuid, samples)

		monkeypatch.setattr(capture, "flush_samples", watched_flush)

		_job_attempt(_marked())

		assert listed_at_flush == [1]
		assert not _listed(live_site)

	def test_a_request_is_off_the_list_once_its_samples_are_stored(self, live_site, monkeypatch):
		import picked_app

		live_site.start()
		flush, listed_at_flush = capture.flush_samples, []

		def watched_flush(run_uuid, samples):
			listed_at_flush.append(len(_listed(live_site)))
			flush(run_uuid, samples)

		monkeypatch.setattr(capture, "flush_samples", watched_flush)
		_start_request()
		picked_app.work(3)

		hooks.after_request_line_profile()

		assert listed_at_flush == [1]
		assert not _listed(live_site)  # the response may still be on its way to a slow client

	def test_a_list_that_emptied_at_the_deadline_still_expires(self, live_site, monkeypatch):
		monkeypatch.setattr(capture, "CAPTURE_WAIT_SECONDS", 0, raising=False)
		live_site.start()
		_start_request()
		smembers = live_site.cache.smembers

		def read_then_end(key):
			members = smembers(key)
			_send_response()  # the request ends between this read and the "waited" mark
			return members

		monkeypatch.setattr(live_site.cache, "smembers", read_then_end)

		_report()

		key = live_site.cache.make_key(_IN_FLIGHT)
		assert live_site.cache.data.get(key) == {b"waited"}
		assert live_site.cache.ttls.get(key) == capture.DATA_TTL_SECONDS

	@pytest.mark.parametrize(
		"work", [lambda: _traced_request(1), lambda: _job_attempt(_marked())], ids=["request", "job"]
	)
	def test_work_is_listed_before_its_picks_are_loaded(self, live_site, monkeypatch, work):
		live_site.start()
		listed_at_load = []
		monkeypatch.setattr(capture, "make_profiler", lambda run: listed_at_load.append(len(_listed(live_site))))

		work()

		assert listed_at_load == [1]
		assert not _listed(live_site)

	def test_a_request_whose_after_hook_was_skipped_has_ended(self, live_site):
		live_site.start()
		_start_request()
		assert len(_listed(live_site)) == 1

		_send_response()

		assert not _listed(live_site)

	def test_work_without_a_run_touches_no_list(self, live_site):
		_traced_request(1)
		_job_attempt({})

		assert _IN_FLIGHT not in str(live_site.cache.data)
		assert not hasattr(live_site.job, "_optimus_retry_state")

	def test_a_request_without_after_response_is_traced_and_not_listed(self, live_site):
		import picked_app

		live_site.start()
		_new_local(request=types.SimpleNamespace())

		hooks.before_request_line_profile()
		picked_app.work(3)
		assert not _listed(live_site)
		hooks.after_request_line_profile()

		assert _report().hits == 3

	def test_a_job_outside_rq_is_traced_and_not_listed(self, live_site):
		live_site.start()
		live_site.rq.get_current_job = lambda: None

		_job_attempt(_marked())

		assert not _listed(live_site)
		assert _report().hits == 3

	def test_a_redis_error_on_the_list_stops_neither_tracing_nor_analysis(self, live_site, monkeypatch):
		def down(*args):
			raise ConnectionError("redis is down")

		for command in ("sadd", "srem", "smembers"):
			monkeypatch.setattr(live_site.cache, command, down)
		live_site.start()

		_traced_request(3)

		report = _report()
		assert (report.hits, report.warnings) == (3, [])

	def test_the_not_exercised_warning_explains_jobs_after_stop(self, live_site):
		live_site.start()

		[warning] = _report().warnings

		assert "click Stop only after its background jobs have finished" in warning
