# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""The line profiling callout on a finding card: matched on the file's folder too, never guessed when
two functions share a name, and shown on save and submit actions, whose function carries the DocType."""

import json
from types import SimpleNamespace

from optimus import renderer
from optimus.renderer.finding_enrichment import (
	_group_findings_by_root_cause,
	_retarget_phase1_callsites_to_drilldown_leaf,
)
from optimus.tests.line_profile_rows import _fn, _run


def _lookup(doc, filename, function):
	idx = renderer._build_line_drilldown_callsite_index(doc)
	return renderer._make_line_drilldown_lookup(idx)(filename, function)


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
