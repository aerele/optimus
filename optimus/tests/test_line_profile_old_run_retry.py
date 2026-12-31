# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""A Hot Line finding shows the newest run that measured its function, in any order of analysis."""

import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from optimus import analyze, managed  # noqa: F401  analyze: imported before conftest's fence
from optimus.line_profile import analyzer, persist

WORK, OTHER = "my_app.sales.work", "my_app.sales.other"
NOON = datetime(2026, 5, 7, 12, 0, 0)


class _Row(SimpleNamespace):
	def get(self, key, default=None):
		return getattr(self, key, default)

	def set(self, key, value):
		setattr(self, key, value)


class _Session:
	"""The session's line profiling runs and findings, saved the way the worker saves them."""

	def __init__(self, monkeypatch):
		self.phase_2_runs, self.findings, self.actions = [], [], []
		self.flags = SimpleNamespace()
		monkeypatch.setattr(analyzer, "frappe", SimpleNamespace(get_doc=lambda *a, **k: self))
		monkeypatch.setattr(managed, "save_session", lambda doc, **kw: None)

	def append(self, _table, values):
		self.findings.append(_Row(**values))

	def set(self, _table, rows):
		self.findings = rows

	def record(self, run_uuid, minutes, status="Analyzing"):
		"""A run recorded ``minutes`` after noon, with no results yet."""
		run = _Row(run_uuid=run_uuid, status=status, started_at=NOON + timedelta(minutes=minutes),
			ended_at=None, results_json=None, warnings_json=None, total_ms=None)
		self.phase_2_runs.append(run)
		return run

	def analyze(self, run, *functions, warnings=()):
		"""Analyze ``run`` and save it; its report is attached afterwards."""
		result = analyzer.analyze(list(functions))
		result.warnings.extend(warnings)
		run.status = "Analyzing"
		analyzer._persist_run("PS-1", run.run_uuid, list(functions), result, 0.0)

	def hot_lines(self):
		details = [json.loads(row.technical_detail_json) for row in self.findings]
		return {d["dotted_path"]: d["lineno"] for d in details}


def _function(dotted, *lines):
	"""One ``results_json`` entry; ``lines`` are ``(lineno, total_ms)``."""
	return {
		"dotted_path": dotted, "qualname": dotted.rsplit(".", 1)[-1], "file": "/bench/apps/my_app/my_app/sales.py",
		"lines": [
			{"lineno": n, "content": f"\tvalue_{n} = items[{n}]", "content_hash": f"h{n}",
				"hits": 1 if ms else 0, "total_ms": ms, "per_hit_us": ms * 1000}
			for n, ms in lines
		],
	}


def _slow_line(lineno, dotted=WORK):
	return _function(dotted, (lineno, 900.0), (lineno + 1, 1.0))


def _no_hot_line(dotted=WORK):
	return _function(dotted, (10, 1.0), (11, 1.0), (12, 1.0))


def _not_called(dotted=WORK):
	return _function(dotted, (10, 0.0), (11, 0.0))


@pytest.fixture
def session(monkeypatch):
	return _Session(monkeypatch)


def test_old_run_keeps_the_newer_runs_hot_line_and_ai_fix(session):
	old, new = session.record("old", 0, status="Failed"), session.record("new", 5)
	session.analyze(new, _slow_line(22))
	session.findings[0].llm_fix_json = "{}"

	session.analyze(old, _slow_line(10))

	assert session.hot_lines() == {WORK: 22}
	assert session.findings[0].llm_fix_json == "{}"


def test_old_run_without_a_hot_line_does_not_remove_the_newer_one(session):
	old, new = session.record("old", 0), session.record("new", 5)
	session.analyze(new, _slow_line(22))

	session.analyze(old, _no_hot_line())

	assert session.hot_lines() == {WORK: 22}


def test_old_run_does_not_bring_back_a_hot_line_the_newer_run_no_longer_has(session):
	old, new = session.record("old", 0), session.record("new", 5)
	session.analyze(new, _no_hot_line())

	session.analyze(old, _slow_line(10))

	assert session.hot_lines() == {}


def test_old_run_adds_functions_the_newer_run_did_not_measure(session):
	old, new = session.record("old", 0), session.record("new", 5)
	session.analyze(new, _not_called(WORK))

	session.analyze(old, _slow_line(10, WORK), _slow_line(30, OTHER))

	assert session.hot_lines() == {WORK: 10, OTHER: 30}


def test_each_function_is_decided_on_its_own(session):
	old, new = session.record("old", 0), session.record("new", 5)
	session.analyze(new, _slow_line(22, WORK))

	session.analyze(old, _slow_line(10, WORK), _slow_line(30, OTHER))

	assert session.hot_lines() == {WORK: 22, OTHER: 30}


def test_retried_middle_run_loses_to_the_newest_and_beats_the_oldest(session):
	first, middle, last = session.record("a", 0), session.record("b", 5), session.record("c", 10)
	session.analyze(first, _slow_line(10, WORK), _slow_line(10, OTHER))
	session.analyze(last, _slow_line(22, WORK))

	session.analyze(middle, _slow_line(14, WORK), _slow_line(16, OTHER))

	assert session.hot_lines() == {WORK: 22, OTHER: 16}


@pytest.mark.parametrize("status", ["Recording", "Analyzing", "Failed"])
def test_newer_run_without_results_has_no_say(session, status):
	old = session.record("old", 0)
	session.record("new", 5, status=status)

	session.analyze(old, _slow_line(10))

	assert session.hot_lines() == {WORK: 10}


def test_newer_failed_run_has_no_say_even_with_results(session):
	old, new = session.record("old", 0), session.record("new", 5, status="Failed")
	new.results_json = json.dumps([_slow_line(22)])

	session.analyze(old, _slow_line(10))

	assert session.hot_lines() == {WORK: 10}


def test_newer_run_retried_later_takes_its_function_back(session):
	old, new = session.record("old", 0), session.record("new", 5, status="Failed")
	session.analyze(old, _slow_line(10))

	session.analyze(new, _slow_line(22))

	assert session.hot_lines() == {WORK: 22}


def test_newer_time_budgeted_run_still_decides(session):
	old, new = session.record("old", 0), session.record("new", 5)
	session.analyze(new, _slow_line(22), warnings=[persist.BUDGET_WARNING_PREFIX])

	session.analyze(old, _slow_line(10))

	assert session.hot_lines() == {WORK: 22}


def test_newer_run_with_unreadable_results_has_no_say(session):
	old, new = session.record("old", 0), session.record("new", 5, status="Ready")
	new.results_json = "{not json"

	session.analyze(old, _slow_line(10))

	assert session.hot_lines() == {WORK: 10}


def test_runs_started_at_the_same_time_keep_their_table_order(session):
	first, second = session.record("first", 0), session.record("second", 0)
	session.analyze(second, _slow_line(22))

	session.analyze(first, _slow_line(10))

	assert session.hot_lines() == {WORK: 22}


def test_runs_are_ordered_by_when_they_were_recorded_not_analyzed(session):
	old, new = session.record("old", 0), session.record("new", 5)
	session.analyze(old, _slow_line(10))
	old.status, old.ended_at = "Ready", NOON + timedelta(hours=8)  # a retry that finished late

	session.analyze(new, _slow_line(22))

	assert session.hot_lines() == {WORK: 22}
