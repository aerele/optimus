# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Tests for optimus.line_profile.capture.aggregate_samples the
pure merge step that turns per-request line_profiler stats into the
analyzer's input shape."""

import importlib
import sys
import textwrap

import pytest

from optimus.line_profile import capture, diff, picker
from optimus.renderer import source as renderer_source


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

	def test_first_line_of_the_function_is_kept(self):
		stats = _FakeStats(timings={("/p/x.py", 10, "Base.method"): [(11, 5, 2000)]})

		(sample,) = capture.serialize_stats(_FakeProfiler(stats))

		assert sample["first_lineno"] == 10


def _timed(first_lineno: int, lineno: int, total_us: int, *, file: str = "/p/m.py", qualname: str = "q") -> dict:
	return {**_sample(file, qualname, lineno, hits=1, total_us=total_us), "first_lineno": first_lineno}


class TestSamplesMatchTheirFunction:
	"""A sample belongs to a pick by file and first line, never by its label: an inherited method is
	sampled under its base class's name."""

	# make() at lines 1 to 4 encloses the closure api() at lines 2 to 4; the two overlap.
	PICKS = [
		_pick("m.make", "/p/m.py", [(n, "x") for n in (1, 2, 3, 4)]),
		_pick("m.api", "/p/m.py", [(n, "x") for n in (2, 3, 4)]),
	]

	def _totals(self, samples, picks=None):
		results = capture.aggregate_samples([samples], picks or self.PICKS)
		return [sum(line["total_ms"] for line in result["lines"]) for result in results]

	def test_a_base_class_label_counts_for_the_inherited_pick(self):
		pick = _pick("m.Child.method", "/p/m.py", [(2, "def method(self):"), (3, "pass")])

		assert self._totals([_timed(2, 3, 900_000, qualname="Base.method")], [pick]) == [900.0]

	def test_an_enclosing_pick_and_its_closure_each_keep_their_own_time(self):
		assert self._totals([_timed(1, 2, 1000), _timed(2, 3, 900_000)]) == [1.0, 900.0]

	def test_two_picks_of_one_inherited_function_give_one_result(self):
		# Both resolve to Base.run; a result each would count its time twice and report a class that never ran.
		lines = [(2, "def run(self):"), (3, "pass")]
		picks = [_pick("m.ChildA.run", "/p/m.py", lines), _pick("m.ChildB.run", "/p/m.py", lines)]

		results = capture.aggregate_samples([[_timed(2, 3, 900_000, qualname="Base.run")]], picks)

		assert [r["dotted_path"] for r in results] == ["m.ChildA.run"]
		assert sum(line["total_ms"] for line in results[0]["lines"]) == 900.0

	def test_the_same_line_of_another_file_does_not_count(self):
		assert self._totals([_timed(2, 3, 900_000, file="/p/other.py")]) == [0.0, 0.0]

	def test_a_batch_stored_without_the_first_line_still_counts(self):
		old = _sample("/p/m.py", "api", 3, hits=1, total_us=900_000)

		assert self._totals([old], self.PICKS[1:]) == [900.0]

	@pytest.mark.parametrize("first_lineno", [0, -1, "2", 2.0, True])
	def test_a_malformed_first_line_is_refused(self, first_lineno):
		with pytest.raises(capture.CaptureInputError):
			capture.aggregate_samples([[_timed(first_lineno, 3, 1)]], self.PICKS)


def test_an_inherited_method_pick_receives_hits_from_the_real_profiler(tmp_path, monkeypatch):
	pytest.importorskip("line_profiler")
	pkg = tmp_path / "inherit_app"
	pkg.mkdir()
	(pkg / "__init__.py").write_text("")
	(pkg / "base.py").write_text(textwrap.dedent("""
		class StatusUpdater:
			def validate_qty(self):
				total = 0
				for i in range(5):
					total += i
				return total
	"""))
	(pkg / "invoice.py").write_text(textwrap.dedent("""
		from inherit_app.base import StatusUpdater

		class SalesInvoice(StatusUpdater):
			pass
	"""))
	monkeypatch.syspath_prepend(str(tmp_path))
	importlib.invalidate_caches()
	monkeypatch.setattr(renderer_source, "_installed_apps", lambda: {"inherit_app"})
	try:
		resolved = picker.resolve_freeform("inherit_app.invoice.SalesInvoice.validate_qty")
		assert resolved["eligible"], resolved
		fn = capture._resolve_attr(resolved["dotted_path"])
		lines, reason = capture._pick_source(fn)
		assert reason is None, reason
		pick = {**capture._pick_meta({**resolved, "source": "freeform"}), "source_lines": lines}

		monkeypatch.setattr(capture, "_get_or_resolve_picks", lambda run: [fn])
		profiler = capture.make_profiler("inherit-run")
		module = sys.modules["inherit_app.invoice"]
		profiler.enable_by_count()
		try:
			assert module.SalesInvoice().validate_qty() == 10
		finally:
			profiler.disable_by_count()
		samples = capture.serialize_stats(profiler)
	finally:
		for name in [n for n in sys.modules if n.startswith("inherit_app")]:
			del sys.modules[name]

	(result,) = capture.aggregate_samples([samples], [pick])
	assert sum(line["hits"] for line in result["lines"]) > 0, sorted({s["qualname"] for s in samples})
