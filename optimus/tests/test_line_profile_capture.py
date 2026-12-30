# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Tests for optimus.line_profile.capture.aggregate_samples the
pure merge step that turns per-request line_profiler stats into the
analyzer's input shape."""

import html
import importlib
import json
import linecache
import sys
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


def _timed(first_lineno: int, lineno: int, hits: int = 5, total_us: int = 900, qualname: str = "work") -> dict:
	return {**_sample("/p/x.py", qualname, lineno, hits, total_us), "first_lineno": first_lineno}


def _picked_at(first_lineno: int, name: str = "work") -> dict:
	return _pick(f"my_app.{name}", "/p/x.py", [(first_lineno + i, f"line {i}") for i in range(4)])


class TestSamplesOfAnotherVersion:
	def test_lines_of_another_version_are_left_out(self):
		batches = [[_timed(12, 13)], [_timed(10, 11, total_us=5000)]]

		results = capture.aggregate_samples(batches, [_picked_at(10)])

		assert [line["total_ms"] for line in results[0]["lines"]] == [0, 5.0, 0, 0]

	def test_old_samples_and_other_functions_are_not_touched(self):
		picks = [_picked_at(10), _picked_at(20, "other")]
		batches = [[_sample("/p/x.py", "work", 11, 5, 900), _timed(20, 21, qualname="other")]]

		results = capture.aggregate_samples(batches, picks)

		assert [sum(line["hits"] for line in r["lines"]) for r in results] == [5, 5]
		assert capture.changed_functions(batches, picks) == []

	def test_a_line_without_hits_does_not_name_a_function(self):
		assert capture.changed_functions([[_timed(12, 13, hits=0, total_us=0)]], [_picked_at(10)]) == []

	def test_a_malformed_first_line_is_refused(self):
		with pytest.raises(capture.CaptureInputError):
			capture.aggregate_samples([[_timed("12", 13)]], [_picked_at(10)])


_MODULE_SOURCE = """import functools


def traced(fn):
	@functools.wraps(fn)
	def wrapper():
		return fn()

	return wrapper


@traced
def work():
	total = 0
	total += 1
	return total


def idle():
	return 0
"""


@pytest.fixture
def profiled(monkeypatch, tmp_path):
	"""A run that picked two functions of an app module, with the real hooks and line_profiler."""
	pytest.importorskip("line_profiler")
	from optimus import renderer
	from optimus.renderer import source

	monkeypatch.syspath_prepend(str(tmp_path))
	monkeypatch.setattr(sys, "dont_write_bytecode", True)
	monkeypatch.setattr(source, "_installed_apps", lambda: {"edited_app"})
	monkeypatch.setattr(frappe, "cache", Cache(), raising=False)
	monkeypatch.setattr(frappe, "local", types.SimpleNamespace(cache={}), raising=False)
	monkeypatch.setattr(frappe, "conf", {"optimus_phase2_overhead_budget_seconds": 0}, raising=False)
	monkeypatch.setattr(frappe, "session", types.SimpleNamespace(user="u@x.com"), raising=False)
	monkeypatch.setattr(frappe, "log_error", lambda *a, **k: None, raising=False)
	monkeypatch.setattr(frappe, "get_doc", lambda *a: types.SimpleNamespace(actions=[]), raising=False)
	monkeypatch.setattr(hooks.hooks_callbacks, "_should_skip_request", lambda: False)
	capture._resolved_fns_by_run.clear()

	def load(text=_MODULE_SOURCE):
		"""Import the module as a process does that starts while the file holds ``text``."""
		(tmp_path / "edited_app.py").write_text(text)
		sys.modules.pop("edited_app", None)
		importlib.invalidate_caches()
		linecache.checkcache()
		return importlib.import_module("edited_app")

	def edit(text):
		"""Change the file without restarting the process that already imported it."""
		(tmp_path / "edited_app.py").write_text(text)
		linecache.checkcache()

	def start(*names):
		capture.start_line_profile_pass(
			session_uuid="sess-1", run_uuid="run-1", user="u@x.com",
			picks=[{"dotted_path": f"edited_app.{name}", "source": "curated"} for name in names or ("work", "idle")],
		)

	def request(module):
		"""Run ``work`` in a server process that holds ``module``."""
		sys.modules["edited_app"] = module
		capture._resolved_fns_by_run.clear()
		monkeypatch.setattr(frappe, "local", types.SimpleNamespace(cache={}), raising=False)
		hooks.before_request_line_profile()
		module.work()
		hooks.after_request_line_profile()

	def report():
		"""Analyze the run: its hit count, its warnings and its panel in the report."""
		results, result, total_ms = analyzer._compute_run("session-1", "run-1")
		run = types.SimpleNamespace(
			run_uuid="run-1", status="Ready", started_at=None, ended_at=None, total_ms=total_ms,
			picks_json="[]", results_json=json.dumps(results), warnings_json=json.dumps(result.warnings),
		)
		panel = renderer._render_line_drilldown_panel(types.SimpleNamespace(phase_2_runs=[run]))
		hits = sum(line["hits"] for fn in results for line in fn["lines"])
		return types.SimpleNamespace(hits=hits, warnings=result.warnings, panel=html.unescape(panel))

	return types.SimpleNamespace(load=load, edit=edit, start=start, request=request, report=report)


class TestPickedFunctionEditedAfterLoad:
	def test_the_report_names_the_edited_function(self, profiled):
		old_process = profiled.load()
		profiled.load("# added\n# after the server started\n" + _MODULE_SOURCE)
		profiled.start()

		profiled.request(old_process)
		report = profiled.report()

		assert report.hits == 0  # the old line numbers mean other lines now
		[partial] = [w for w in report.warnings if w.startswith("Partial line data:")]
		assert "edited_app.work" in partial and "Restart the bench" in partial
		[unexercised] = [w for w in report.warnings if "weren't exercised" in w]
		assert "edited_app.idle" in unexercised and "edited_app.work" not in unexercised
		assert partial in report.panel
		assert "<em>No line data in this pass:</em>" in report.panel

	def test_an_unchanged_decorated_function_keeps_its_data(self, profiled):
		module = profiled.load()
		profiled.start()

		profiled.request(module)
		report = profiled.report()

		assert report.hits == 3
		assert not any(w.startswith("Partial line data:") for w in report.warnings)
		assert "<em>Not exercised in this pass:</em> edited_app.idle" in report.panel
		first_lines = {record["first_lineno"] for batch in capture.read_all_samples("run-1") for record in batch}
		assert first_lines == {module.work.__wrapped__.__code__.co_firstlineno}

	@pytest.mark.parametrize("added", ["# added\n", "# added\n# lines\n", "\n\n", "LIMIT = 10\n"],
		ids=["comment", "comments", "blank", "code"])
	def test_start_refuses_a_function_that_moved_under_its_own_process(self, profiled, added):
		# One server process, or a preloaded one: it takes the old first line and reads the new file.
		profiled.load()
		profiled.edit(_MODULE_SOURCE.replace("@traced\n", added + "@traced\n"))

		with pytest.raises(capture.CaptureError, match="edited_app.work is unavailable.*Restart the workers"):
			profiled.start("work")

	def test_only_the_edited_one_of_two_same_named_methods_is_named(self, profiled, monkeypatch):
		lines = [(10, "def run(self):"), (11, "	return 1")]
		picks = [
			{**_pick("m.A.run", "/p/m.py", lines), "qualname": "A.run"},
			{**_pick("m.B.run", "/p/m.py", [(21, "def run(self):"), (22, "	return 2")]), "qualname": "B.run"},
		]
		# B.run moved from line 20 to 21, and its old first line is where A.run starts now.
		batch = [{**_sample("/p/m.py", "B.run", 11, 1, 5), "first_lineno": 10}]
		monkeypatch.setattr(capture, "read_all_samples", lambda run: [batch])
		monkeypatch.setattr(capture, "read_picks_meta", lambda run: picks)

		report = profiled.report()

		[partial] = [w for w in report.warnings if w.startswith("Partial line data:")]
		assert "the source of m.B.run was edited" in partial
		[unexercised] = [w for w in report.warnings if "weren't exercised" in w]
		assert "m.A.run" in unexercised and "m.B.run" not in unexercised
		assert report.hits == 0
