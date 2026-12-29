"""The form offers Retry only for runs a manual retry can still admit."""

import types

import pytest

from optimus.line_profile import capture, jobs


class _Row(types.SimpleNamespace):
	def get(self, key, default=None):
		return getattr(self, key, default)


def _row(run_uuid, status="Failed", attempts=0, **fields):
	return _Row(run_uuid=run_uuid, status=status, analyze_attempts=attempts, **fields)


@pytest.fixture(autouse=True)
def run_cap(monkeypatch):
	config = types.SimpleNamespace(phase2_max_runs_per_session=0)
	monkeypatch.setattr("optimus.settings.get_config", lambda: config)
	return config


def test_runs_with_no_retries_left_or_no_input_are_not_retryable(monkeypatch):
	monkeypatch.setattr(capture, "runs_with_input", lambda runs: {run for run in runs if run != "gone"})
	rows = [
		_row("ok"), _row("busy", "Analyzing", 2), _row("spent", attempts=jobs.MAX_ATTEMPTS),
		_row("gone"), _row("done", "Ready"), _row("live", "Recording"), _row("none", attempts=None),
	]
	assert jobs.retryable_runs(rows) == ["ok", "busy", "none"]
	assert jobs.retryable_runs(None) == []


def test_a_session_at_the_run_limit_offers_no_retry_of_failed_runs(monkeypatch, run_cap):
	"""The endpoint refuses these through the same count, so the form must not offer them."""
	monkeypatch.setattr(capture, "runs_with_input", lambda runs: set(runs))
	rows = [_row("failed"), _row("stuck", "Analyzing"), _row("done", "Ready")]
	run_cap.phase2_max_runs_per_session = 2
	assert jobs.retryable_runs(rows) == ["stuck"], "an Analyzing run already holds its slot"
	run_cap.phase2_max_runs_per_session = 3
	assert jobs.retryable_runs(rows) == ["failed", "stuck"]


def test_a_live_run_on_its_last_attempt_is_not_reported_as_spent(monkeypatch):
	monkeypatch.setattr(capture, "runs_with_input", lambda runs: set())
	live = _row("live", "Analyzing", jobs.MAX_ATTEMPTS, analyze_generation="g", analyze_lease_until=jobs._now() + 600)
	assert jobs.retryable_runs([live]) == ["live"]


def test_redis_failure_keeps_retry_offered(monkeypatch):
	def boom(runs):
		raise ConnectionError("synthetic Redis failure")
	monkeypatch.setattr(capture, "runs_with_input", boom)
	assert jobs.retryable_runs([_row("a"), _row("spent", attempts=jobs.MAX_ATTEMPTS)]) == ["a"]


class _Pipe:
	def __init__(self, present):
		self.present, self.asked = present, []

	def __enter__(self):
		return self

	def __exit__(self, *exc):
		return False

	def exists(self, *keys):
		self.asked.append(keys)

	def execute(self):
		return [sum(key in self.present for key in keys) for keys in self.asked]


def test_runs_with_input_reads_every_run_in_one_round_trip(monkeypatch):
	import frappe

	pipes = []
	present = {"site|profiler:lp:a:picks", "site|profiler:lp:a:source", "site|profiler:lp:b:picks"}
	def pipeline():
		pipes.append(_Pipe(present))
		return pipes[-1]
	cache = types.SimpleNamespace(pipeline=pipeline, make_key=lambda key: f"site|{key}")
	monkeypatch.setattr(frappe, "cache", cache, raising=False)
	monkeypatch.setattr(capture, "_require_frappe", lambda: None)
	assert capture.runs_with_input(["a", "b", "c"]) == {"a"}, "a retry reads picks and source, so both must exist"
	assert len(pipes) == 1 and pipes[0].asked == [
		("site|profiler:lp:a:picks", "site|profiler:lp:a:source"),
		("site|profiler:lp:b:picks", "site|profiler:lp:b:source"),
		("site|profiler:lp:c:picks", "site|profiler:lp:c:source"),
	]
	assert capture.runs_with_input([]) == set() and len(pipes) == 1


def test_is_live_needs_a_leased_analyzing_generation():
	row = {"status": "Analyzing", "analyze_generation": "g", "analyze_lease_until": 200}
	assert jobs.is_live(row, now=100)
	assert not jobs.is_live({**row, "analyze_lease_until": 50}, now=100)
	assert not jobs.is_live({**row, "analyze_generation": None}, now=100)
	assert not jobs.is_live({**row, "status": "Failed"}, now=100)
	assert not jobs.is_live(None, now=100)
