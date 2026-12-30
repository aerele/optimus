# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""The session's Top Severity follows the findings that line profiling merged into it."""

import json
from types import SimpleNamespace

from optimus import analyze, managed  # noqa: F401  analyze: imported before conftest's fence
from optimus.line_profile import analyzer
from optimus.tests.line_profile_rows import _fn, _run

APP = "/bench/apps/my_app/my_app"


def _pick(dotted, content, ms=900.0, hits=1):
	module, _, qualname = dotted.rpartition(".")
	file = f"/bench/apps/my_app/{module.replace('.', '/')}.py"
	return _fn(dotted, qualname, file, [(10, content, hits, ms), (11, "	return rows", 1, 1.0)])


class _Row(SimpleNamespace):
	def get(self, key, default=None):
		return getattr(self, key, default)

	def set(self, key, value):
		setattr(self, key, value)


def _persist(monkeypatch, results, findings, top_severity):
	"""Persist one analyzed run into a session holding ``findings``; return the session."""
	child = _Row(**vars(_run("run-1", [], 0)))
	child.results_json = None
	doc = _Row(phase_2_runs=[child], actions=[], findings=findings, flags=SimpleNamespace(),
		top_severity=top_severity)
	doc.append = lambda field, value: getattr(doc, field).append(_Row(**value))
	monkeypatch.setattr(analyzer, "frappe", SimpleNamespace(get_doc=lambda *a, **k: doc))
	monkeypatch.setattr(managed, "save_session", lambda d, **k: d)

	analyzer._persist_run("PS-1", "run-1", results, analyzer.analyze(results), 0.0)
	return doc


def test_top_severity_goes_up_with_a_merged_hot_line(monkeypatch):
	results = [_pick("my_app.sales.validate", "	rows = frappe.get_all('Item')", ms=5000.0)]

	doc = _persist(monkeypatch, results, [], "None")

	assert [(r.finding_type, r.severity) for r in doc.findings] == [("Hot Line", "High")]
	assert doc.top_severity == "High"


def test_top_severity_goes_down_when_the_recheck_downgrades(monkeypatch):
	callsite = {"filename": f"{APP}/sales.py", "function": "validate", "lineno": 10}
	phase1 = _Row(finding_type="Slow Hot Path", severity="High", estimated_impact_ms=10000.0,
		title="slow", customer_description="slow", affected_count=1, action_ref="0",
		technical_detail_json=json.dumps({"callsite": callsite}))
	results = [_pick("my_app.sales.validate", "	rows = frappe.get_all('Item')", ms=40.0)]

	doc = _persist(monkeypatch, results, [phase1], "High")

	assert [r.severity for r in doc.findings] == ["Medium"]
	assert doc.top_severity == "Medium"
