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
from optimus.line_profile import diff, persist
from optimus.renderer.finding_enrichment import (
	_group_findings_by_root_cause,
	_retarget_phase1_callsites_to_drilldown_leaf,
)
from optimus.renderer.line_drilldown import _render_line_drilldown_panel, _render_phase2_diff_table
from optimus.tests.line_profile_rows import _fn, _run
from optimus.tests.test_report_a11y import _doc as _report_session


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


def _session(*results):
	return SimpleNamespace(phase_2_runs=[_run("r1", list(results), 0)])


def _hot(dotted, file, lineno, qualname="validate"):
	return _fn(dotted, qualname, file, [(lineno, "x()", 5, 100.0)])


class TestDrilldownFolderAndCollisions:
	A = "/bench/apps/my_app/my_app/a/utils.py"
	B = "/bench/apps/my_app/my_app/b/utils.py"

	def test_a_file_of_the_same_name_in_another_folder_gets_no_callout(self):
		doc = _session(_hot("my_app.a.utils.validate", self.A, 11))

		assert _lookup(doc, "my_app/b/utils.py", "validate") is None
		assert _lookup(doc, "my_app/a/utils.py", "validate")["lineno"] == 11

	def test_two_profiled_functions_of_the_same_name_each_get_their_own(self):
		doc = _session(
			_hot("my_app.a.utils.validate", self.A, 11), _hot("my_app.b.utils.validate", self.B, 22))

		assert _lookup(doc, "my_app/a/utils.py", "validate")["lineno"] == 11
		assert _lookup(doc, "my_app/b/utils.py", "validate")["lineno"] == 22

	def test_a_bare_filename_with_two_candidates_gets_none(self):
		doc = _session(
			_hot("my_app.a.utils.validate", self.A, 11), _hot("my_app.b.utils.validate", self.B, 22))

		assert _lookup(doc, "utils.py", "validate") is None

	def test_two_methods_of_one_file_sharing_a_bare_name_get_none(self):
		doc = _session(
			_hot("my_app.a.utils.Invoice.validate", self.A, 11, "Invoice.validate"),
			_hot("my_app.a.utils.Order.validate", self.A, 22, "Order.validate"))

		assert _lookup(doc, "my_app/a/utils.py", "validate") is None
		assert _lookup(doc, "my_app/a/utils.py", "Order.validate")["lineno"] == 22

	def test_a_doctype_suffix_is_not_part_of_the_name(self):
		doc = _session(_hot("my_app.a.utils.validate", self.A, 11))

		assert _lookup(doc, "my_app/a/utils.py", "validate (Sales Invoice)")["lineno"] == 11


_HOOK_FILE = "/bench/apps/my_app/my_app/x.py"


def _card(function, action_ref="0"):
	detail = {"callsite": {"filename": _HOOK_FILE, "lineno": 42, "function": function,
		"source_snippet": [{"lineno": 42, "content": "	do_thing()"}]}}
	return SimpleNamespace(finding_type="Slow Hot Path", severity="High", title="slow",
		customer_description="we noticed a thing", estimated_impact_ms=100.0, affected_count=1,
		action_ref=action_ref, technical_detail_json=json.dumps(detail))


class TestDocTypeSuffix:
	def test_callout_renders_on_a_save_action(self):
		action = SimpleNamespace(idx=0, action_label="savedocs", recording_uuid="rec-0", method="POST",
			path="/api/method/frappe.desk.form.save.savedocs", duration_ms=500, queries_count=0,
			query_time_ms=0, slowest_query_ms=0, event_type="HTTP Request", http_method="POST",
			call_tree_json=None)
		run = _run("r1", [_fn("my_app.x.my_func", "my_func", _HOOK_FILE, [
			(42, "	do_thing()", 50, 160.5), (43, "	pass", 50, 0.5)])], 161.0)
		doc = SimpleNamespace(name="PS-test", session_uuid="test-uuid", title="test",
			user="tester@example.com", status="Ready", started_at="2026-05-08T00:00:00",
			stopped_at="2026-05-08T00:00:05", total_duration_ms=5000, total_requests=1, total_queries=0,
			total_query_time_ms=0, analyze_duration_ms=100, top_severity="High", summary_html=None,
			top_queries_json="[]", table_breakdown_json="[]", analyzer_warnings=None, actions=[action],
			findings=[_card("my_func")], phase_2_runs=[run], notes=None)
		recordings = [{"uuid": "rec-0", "form_dict": {
			"doc": json.dumps({"doctype": "Sales Invoice", "name": "SINV-0001"}), "action": "Save"}}]

		html = renderer.render_raw(doc, recordings=recordings)

		assert "my_func (Sales Invoice)" in html
		assert "Line-Level Drilldown:" in html and "hottest line 42" in html

	def test_suffixed_and_plain_callsites_share_a_root_cause(self):
		def finding(function, impact):
			return {"finding_type": "Slow Hot Path", "severity": "High", "title": "slow",
				"estimated_impact_ms": impact,
				"technical_detail": {"callsite": {"filename": _HOOK_FILE, "lineno": 42, "function": function}}}

		grouped = _group_findings_by_root_cause(
			[finding("my_func (Sales Invoice)", 200.0), finding("my_func", 100.0)])

		assert len(grouped) == 1 and len(grouped[0]["sub_findings"]) == 1

	def test_a_suffixed_wrapper_that_is_the_leaf_is_not_re_aimed(self):
		callsite = {"filename": "my_app/x.py", "lineno": 8, "function": "my_func (Sales Invoice)"}
		finding = {"finding_type": "Slow Hot Path", "technical_detail": {"callsite": dict(callsite),
			"drilldown_chain": [{"filename": "my_app/x.py", "lineno": 8, "function": "my_func"}]}}

		_retarget_phase1_callsites_to_drilldown_leaf([finding])

		assert finding["technical_detail"]["callsite"] == callsite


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


PARTIAL_NOTE = "Partial data: line tracing reached its time budget."


def test_the_report_says_which_run_the_time_budget_cut_short():
	rows = [_fn("app.mod.work", "work", "/x/app/mod.py", [(11, "heavy()", 3, 50.0)])]
	partial, whole = _run("r1", rows, 50.0), _run("r2", rows, 900.0)
	partial.warnings_json = json.dumps([persist.BUDGET_WARNING_PREFIX + " to avoid freezing the flow"])
	whole.warnings_json = json.dumps(["1 picked function(s) weren't exercised"])
	session = _report_session()
	session.phase_2_runs = [partial, whole]

	html = renderer.render_raw(session, recordings=[])

	assert html.count(PARTIAL_NOTE) == 1
	assert html.index("<strong>Run 1</strong>") < html.index(PARTIAL_NOTE) < html.index("<strong>Run 2</strong>")

