# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Picked functions that share a name each keep their findings, and the session's
top severity follows what line profiling merged into it."""

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from optimus import analyze, managed  # noqa: F401  analyze, picker: imported before conftest's fence
from optimus.line_profile import analyzer, picker  # noqa: F401
from optimus.tests.line_profile_rows import _fn, _run

APP = "/bench/apps/my_app/my_app"


def _pick(dotted, content, ms=900.0, hits=1):
	module, _, qualname = dotted.rpartition(".")
	file = f"/bench/apps/my_app/{module.replace('.', '/')}.py"
	return _fn(dotted, qualname, file, [(10, content, hits, ms), (11, "	return rows", 1, 1.0)])


def _frame(function, filename, ms, *children):
	return {"function": function, "filename": filename, "lineno": 1, "cumulative_ms": ms,
		"kind": "python", "children": list(children)}


def _details(result):
	return {d["dotted_path"]: d for d in (json.loads(f["technical_detail_json"]) for f in result.findings)}


def _chain(detail):
	return [step["dotted_path"] for step in detail.get("call_chain") or []]


def test_same_named_picks_each_keep_their_hot_line():
	picks = [_pick(f"my_app.{mod}.validate", "	rows = frappe.get_all('Item')")
		for mod in ("sales", "stock", "buying")]

	assert sorted(_details(analyzer.analyze(picks))) == [
		"my_app.buying.validate", "my_app.sales.validate", "my_app.stock.validate"]


def test_uninvoked_twin_does_not_hide_the_invoked_function():
	hot = _pick("my_app.sales.validate", "	rows = frappe.get_all('Item')")
	idle = _fn("my_app.stock.validate", "validate", f"{APP}/stock.py", [(10, "	rows = 1", 0, 0.0)])

	result = analyzer.analyze([hot, idle])

	assert list(_details(result)) == ["my_app.sales.validate"]
	assert "my_app.stock.validate" in result.warnings[0]


def _submit_and_validate():
	return [
		_pick("my_app.api.submit", "	doc.save()"),
		_pick("my_app.sales.validate", "	rows = frappe.get_all('Item')"),
	]


def test_validate_in_another_file_never_suppresses_a_hot_line():
	tree = _frame("submit", "my_app/api.py", 1000, _frame("validate", "my_app/stock.py", 900))

	result = analyzer.analyze(_submit_and_validate(), call_trees=[tree])

	assert sorted(_details(result)) == ["my_app.api.submit", "my_app.sales.validate"]


def test_validate_in_the_picked_file_suppresses_the_wrapper():
	tree = _frame("submit", "my_app/api.py", 1000, _frame("validate", "my_app/sales.py", 900))

	details = _details(analyzer.analyze(_submit_and_validate(), call_trees=[tree]))

	assert list(details) == ["my_app.sales.validate"]
	assert _chain(details["my_app.sales.validate"]) == ["my_app.api.submit", "my_app.sales.validate"]


def test_an_ancestor_frame_in_another_file_does_not_anchor_the_search():
	tree = _frame("submit", "my_app/other.py", 1000, _frame("validate", "my_app/sales.py", 900))

	result = analyzer.analyze(_submit_and_validate(), call_trees=[tree])

	assert sorted(_details(result)) == ["my_app.api.submit", "my_app.sales.validate"]


def test_a_caller_of_a_name_two_picks_share_keeps_its_finding():
	picks = [
		_pick("my_app.api.submit", "	validate(doc)"),
		_pick("my_app.api.cancel", "	doc.run_checks()"),
		_pick("my_app.sales.validate", "	rows = frappe.get_all('Item')"),
		_pick("my_app.stock.validate", "	rows = frappe.get_all('Bin')"),
	]
	tree = _frame("cancel", "my_app/api.py", 1000, _frame("validate", "my_app/sales.py", 900))

	details = _details(analyzer.analyze(picks, call_trees=[tree]))

	assert sorted(details) == ["my_app.api.cancel", "my_app.api.submit",
		"my_app.sales.validate", "my_app.stock.validate"]


def test_a_shared_name_is_not_looked_up_in_the_call_tree():
	"""The tree frame ``validate`` could be either pick, so neither is treated as the wrapper."""
	picks = [
		_pick("my_app.sales.validate", "	self.check()"),
		_pick("my_app.stock.validate", "	self.check()"),
		_pick("my_app.utils.helper", "	rows = frappe.get_all('Item')"),
	]
	tree = _frame("validate", "my_app/sales.py", 1000, _frame("helper", "my_app/utils.py", 900))

	details = _details(analyzer.analyze(picks, call_trees=[tree]))

	assert sorted(details) == ["my_app.sales.validate", "my_app.stock.validate", "my_app.utils.helper"]


def test_a_unique_callee_is_still_suppressed_and_the_chain_is_built():
	picks = [
		_pick("my_app.api.submit", "	check_stock(doc)"),
		_pick("my_app.stock.check_stock", "	rows = frappe.get_all('Bin')"),
	]

	details = _details(analyzer.analyze(picks))

	assert list(details) == ["my_app.stock.check_stock"]
	detail = details["my_app.stock.check_stock"]
	assert _chain(detail) == ["my_app.api.submit", "my_app.stock.check_stock"]
	assert [step["qualname"] for step in detail["call_chain"]] == ["submit", "check_stock"]


def test_the_rightmost_callee_on_the_hot_line_wins():
	picks = [
		_pick("my_app.api.submit", "	first(second(doc))"),
		_pick("my_app.api.first", "	rows = frappe.get_all('Item')"),
		_pick("my_app.api.second", "	rows = frappe.get_all('Bin')"),
	]

	details = _details(analyzer.analyze(picks))

	assert _chain(details["my_app.api.second"]) == ["my_app.api.submit", "my_app.api.second"]
	assert _chain(details["my_app.api.first"]) == []


def test_the_longer_name_wins_when_two_picks_match_the_same_call():
	line = "	Stock.check(doc)"

	assert analyzer._detect_pass_through_callee(line, "submit", ["check", "Stock.check"]) == "Stock.check"
	assert analyzer._detect_pass_through_callee(line, "submit", ["Stock.check", "check"]) == "Stock.check"


_SEEDED_ANALYZE = """
import json
from optimus.line_profile import analyzer
from optimus.tests.line_profile_rows import _fn

names = ["submit", "first", "second", "third", "fourth"]
lines = {"submit": "	first(second(third(fourth())))"}
picks = [_fn("my_app.api." + name, name, "/bench/apps/my_app/my_app/api.py",
	[(10, lines.get(name, "	rows = 1"), 1, 900.0)]) for name in names]
print(json.dumps(analyzer.analyze(picks).findings))
"""


def test_results_do_not_depend_on_the_hash_seed():
	outputs = set()
	for seed in ("0", "1", "2"):
		proc = subprocess.run(
			[sys.executable, "-c", _SEEDED_ANALYZE], capture_output=True, text=True, timeout=60,
			cwd=Path(__file__).resolve().parents[2], env={**os.environ, "PYTHONHASHSEED": seed},
		)
		assert proc.returncode == 0, proc.stderr[-2000:]
		outputs.add(proc.stdout)
	assert len(outputs) == 1


# --- the session's Top Severity follows the merged findings -------------------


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
