# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""The finding-card "Line-Level Drilldown" callout links a finding to its
line profiling hot line via (file-basename, function-name). The index is keyed on the
line profiling result's ``qualname`` while the lookup uses the callsite ``function``,
and the two can disagree on the module/class prefix (``common.bg_recheck_users``
vs bare ``bg_recheck_users``). These tests pin that matching stays robust to the
prefix on both sides.
"""

import json
from types import SimpleNamespace

from optimus import renderer
from optimus.line_profile import diff
from optimus.renderer.line_drilldown import _render_line_drilldown_panel, _render_phase2_diff_table
from optimus.tests.line_profile_rows import _fn, _run


def _doc(qualname, file_path="/abs/apps/ugly_code/ugly_code/python/common.py", total_ms=300.0):
	return SimpleNamespace(phase_2_runs=[SimpleNamespace(
		run_uuid="r1", status="Ready",
		results_json=json.dumps([{
			"dotted_path": "ugly_code.python.common.bg_recheck_users",
			"qualname": qualname,
			"file": file_path,
			"lines": [{"lineno": 204, "content": "x", "total_ms": total_ms, "hits": 100}],
		}]),
	)])


def _lookup(doc, filename, function):
	idx = renderer._build_line_drilldown_callsite_index(doc)
	return renderer._make_line_drilldown_lookup(idx)(filename, function)


class TestDrilldownMatchRobustness:
	def test_bare_function_matches_prefixed_index_qualname(self):
		# Index qualname carries a module prefix; finding looks up the bare name.
		hit = _lookup(_doc("common.bg_recheck_users"),
			"ugly_code/python/common.py", "bg_recheck_users")
		assert hit and hit["lineno"] == 204

	def test_prefixed_function_matches_bare_index_qualname(self):
		# Reverse: index has the bare name, finding looks up a prefixed one.
		hit = _lookup(_doc("bg_recheck_users"),
			"ugly_code/python/common.py", "common.bg_recheck_users")
		assert hit and hit["lineno"] == 204

	def test_exact_match_still_works(self):
		hit = _lookup(_doc("bg_recheck_users"),
			"ugly_code/python/common.py", "bg_recheck_users")
		assert hit and hit["lineno"] == 204

	def test_different_function_does_not_match(self):
		assert _lookup(_doc("bg_recheck_users"),
			"ugly_code/python/common.py", "something_else") is None

	def test_different_basename_does_not_match(self):
		assert _lookup(_doc("bg_recheck_users"),
			"ugly_code/python/other.py", "bg_recheck_users") is None


class TestDiffDeltaCellStyling:
	"""The cross-run diff Δ-ms cell must not carry the amber ``time-high`` alarm:
	the row is already tinted green (faster) / red (slower), so alarming the delta
	value made a 1.6s improvement look identical to a 1.6s regression."""

	def _improvement_row(self):
		return {
			"status": "matched", "lineno_old": 10, "lineno_new": 10,
			"ms_old": 5000.0, "ms_new": 3400.0, "delta_ms": -1600.0,
			"content": "value = compute()",
		}

	def test_improvement_delta_is_plain_not_alarmed(self):
		html = _render_phase2_diff_table([self._improvement_row()], 1000.0)
		# The delta rolls over to seconds but is NOT wrapped in the alarm span.
		assert "-1.60s" in html
		assert 'class="time-high">-1.60s' not in html
		# The improvement still reads as an improvement via the row tint.
		assert 'class="added"' in html

	def test_regression_delta_also_plain(self):
		row = self._improvement_row()
		row.update(ms_old=3400.0, ms_new=5000.0, delta_ms=1600.0)
		html = _render_phase2_diff_table([row], 1000.0)
		assert "1.60s" in html
		assert 'class="time-high">1.60s' not in html
		assert 'class="removed"' in html


def _diff_cells(html):
	table = html.split('<table class="line-prof line-prof-diff">', 1)[1].split("</table>", 1)[0]
	body = table.split("<tbody>", 1)[1]
	return [cell.split("</td>", 1)[0].split(">", 1)[1] for cell in body.split("<td")[1:]]


class TestCrossRunColumns:
	def test_table_shows_the_line_numbers_and_times_of_both_runs(self):
		file = "/bench/apps/my_app/my_app/sales.py"
		before = _fn("my_app.sales.validate", "validate", file, [(77, "	a = compute()", 100, 812.5)])
		after = _fn("my_app.sales.validate", "validate", file, [(83, "	a = compute()", 100, 203.25)])
		session = SimpleNamespace(phase_2_runs=[_run("r1", [before], 812.5), _run("r2", [after], 203.25)])

		status, prev_no, curr_no, prev_ms, curr_ms, delta = _diff_cells(
			_render_line_drilldown_panel(session, 1000.0))[:6]

		assert status == "matched" and "-609.25ms" in delta
		assert (prev_no, curr_no) == ("77", "83")
		assert "812.50ms" in prev_ms and "203.25ms" in curr_ms

	def test_table_reads_the_keys_the_aligner_emits(self):
		old = [{"lineno": 4, "content": "a()", "content_hash": "a", "total_ms": 20.0}]
		new = [{"lineno": 6, "content": "b()", "content_hash": "b", "total_ms": 30.0}]

		html = _render_phase2_diff_table(diff.align_function(old, new), 1000.0)

		assert '<td class="num">4</td>' in html and '<td class="num">6</td>' in html
		assert "20.00ms" in html and "30.00ms" in html


class TestPanelStatusForRunsStillAnalyzing:
	def _panel(self, results_json):
		from optimus.renderer.line_drilldown import _render_line_drilldown_panel

		run = SimpleNamespace(run_uuid="r1", status="Analyzing", started_at="2026-10-28 10:00:00",
			ended_at=None, total_ms=5.0, picks_json="[]", results_json=results_json)
		return _render_line_drilldown_panel(SimpleNamespace(phase_2_runs=[run]))

	def test_saved_results_render_as_ready(self):
		html = self._panel("[]")
		assert "status-Ready" in html and "status-Analyzing" not in html

	def test_unsaved_run_keeps_its_stored_status(self):
		assert "status-Analyzing" in self._panel(None)
