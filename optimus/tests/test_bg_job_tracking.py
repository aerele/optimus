# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Hook-time bg-job status tracking: before_job / after_job write
Running/Completed + started_at / ended_at / duration_ms to the session's jobs
hash, so analyze doesn't have to re-fetch from RQ (whose records may be GC'd by
the time analyze persists). Companion to ``test_bg_job_status.py`` (the
analyze-time ``_capture_job_terminal_status`` fallback); these cover the
authoritative hook-time path.
"""

import time
import types

import frappe
import pytest

from optimus import hooks_callbacks, session

pytest.importorskip("rq")
pytestmark = pytest.mark.rq  # selected by ai-quality.yml, which installs rq


# ---------------------------------------------------------------------------
# Test doubles keep mocks lean so each test owns just what it exercises.
# ---------------------------------------------------------------------------


class FakeJob:
	"""Stand-in for an RQ Job. ``get_current_job()`` returns one of these
	inside the worker; before_job / after_job read .id / .get_status() /
	.exc_info off it."""

	def __init__(self, job_id="J1", status="started", exc_info=None):
		self.id = job_id
		self._status = status
		self.exc_info = exc_info

	def get_status(self, refresh=True):
		return self._status


@pytest.fixture
def captures(monkeypatch):
	"""Capture calls to session.record_job and session.set_job_status without
	hitting Redis. Returns the same dict to all tests; tests inspect it."""
	store = {"record_job": [], "set_job_status": []}
	monkeypatch.setattr(
		session,
		"record_job",
		lambda su, jid, m: store["record_job"].append((su, jid, m)),
		raising=False,
	)
	monkeypatch.setattr(
		session,
		"set_job_status",
		lambda su, jid, **kw: store["set_job_status"].append((su, jid, kw)),
		raising=False,
	)
	return store


@pytest.fixture
def fake_local(monkeypatch):
	"""Replace frappe.local with a clean namespace so the SUT can set
	``optimus_bg_job_start_mono`` etc. without touching real state. Also stubs
	``frappe.utils.now_datetime`` to a fixed string (the real one reads
	``frappe.db`` for the timezone, which isn't wired up in plain pytest and
	would make the SUT silently skip ``set_job_status``).
	"""
	import frappe
	import frappe.utils

	local = types.SimpleNamespace()
	monkeypatch.setattr(frappe, "local", local, raising=False)
	monkeypatch.setattr(
		frappe.utils,
		"now_datetime",
		lambda: "2026-05-24 15:20:00.000000",
		raising=False,
	)
	return local


@pytest.fixture
def fake_rq_job(monkeypatch):
	"""Install a FakeJob as the current RQ job. Tests pass status/exc_info."""
	import rq

	holder = {"job": FakeJob("J1", "started")}
	monkeypatch.setattr(rq, "get_current_job", lambda: holder["job"], raising=False)
	# Also patch the symbol on the SUT-side module since the helpers do a
	# fresh ``from rq import get_current_job`` per call monkeypatching the
	# rq module covers it because the lazy import reads ``rq.__dict__``.
	return holder


@pytest.fixture
def fake_db(monkeypatch):
	"""Stub ``frappe.db`` wholesale (replace the whole proxy, never patch its
	attributes) so the late-finish DocType-update fallback in
	``_track_bg_job_finished`` can be exercised without a real DB.

	The SUT calls ``frappe.db.get_value`` in a fixed sequence:
	  1. ("Optimus Session", {"session_uuid": ...}, "name")  → session_name
	  2. ("Optimus Session", session_name, "status")         → session_status
	  3. ("Optimus Background Job", {"parent", "job_id"}, "name") → child_name
	  4. ("Optimus Background Job", child_name, ["status", "error"]) → (status, error)

	Tests tweak the four canned values via the returned ``state`` dict, which
	also captures ``set_value`` + ``commit`` calls.
	"""
	import frappe

	state = {
		"session_name": "PS-001",
		"session_status": "Ready",
		"child_name": "child-abc",
		"child_status": "Running",
		"child_error": None,
		"set_value_calls": [],
		"commit_calls": 0,
	}

	def fake_get_value(doctype, filters, field):
		if doctype == "Optimus Background Job" and isinstance(field, list):
			return (state["child_status"], state["child_error"])
		if doctype == "Optimus Session":
			if isinstance(filters, dict) and "session_uuid" in filters:
				return state["session_name"]
			return state["session_status"]
		if doctype == "Optimus Background Job":
			if isinstance(filters, dict) and "parent" in filters:
				return state["child_name"]
			return state["child_status"]
		return None

	def fake_set_value(doctype, name, fields):
		state["set_value_calls"].append((doctype, name, fields))

	def fake_commit():
		state["commit_calls"] += 1

	class FakeDb:
		get_value = staticmethod(fake_get_value)
		set_value = staticmethod(fake_set_value)
		commit = staticmethod(fake_commit)

	monkeypatch.setattr(frappe, "db", FakeDb(), raising=False)
	return state


# ---------------------------------------------------------------------------
# _track_bg_job_started fires from before_job once the marker is valid
# ---------------------------------------------------------------------------


class TestTrackBgJobStarted:
	def test_records_method_and_marks_running_with_started_at(self, captures, fake_local, fake_rq_job):
		hooks_callbacks._track_bg_job_started("S1", "myapp.tasks.foo")

		# Method recorded so analyze can populate the bg-job row's Method
		# column even when the enqueue patch couldn't (after_commit path).
		assert captures["record_job"] == [("S1", "J1", "myapp.tasks.foo")]

		# Marked Running with a started_at timestamp.
		assert len(captures["set_job_status"]) == 1
		su, jid, fields = captures["set_job_status"][0]
		assert (su, jid) == ("S1", "J1")
		assert fields["status"] == "Running"
		assert "started_at" in fields and fields["started_at"]

		# Monotonic baseline stashed for the after_job duration calc.
		assert hasattr(fake_local, "optimus_bg_job_start_mono")
		assert isinstance(fake_local.optimus_bg_job_start_mono, float)

	def test_callable_method_uses___name__(self, captures, fake_local, fake_rq_job):
		"""frappe.enqueue accepts a callable too extract its __name__ so the
		row doesn't render ``<function foo at 0x...>``."""
		def my_callable():
			pass

		hooks_callbacks._track_bg_job_started("S1", my_callable)
		assert captures["record_job"][0][2] == "my_callable"

	def test_no_current_job_is_noop(self, captures, fake_local, monkeypatch):
		"""Outside a worker context (no RQ job) → tracking quietly does
		nothing; never raises."""
		import rq

		monkeypatch.setattr(rq, "get_current_job", lambda: None, raising=False)
		hooks_callbacks._track_bg_job_started("S1", "myapp.tasks.foo")
		assert captures["record_job"] == []
		assert captures["set_job_status"] == []

	def test_swallows_exceptions(self, captures, fake_local, fake_rq_job, monkeypatch):
		"""Tracking is best-effort; a Redis hiccup must NEVER break the job."""
		def boom(*a, **kw):
			raise RuntimeError("redis is on fire")

		monkeypatch.setattr(session, "set_job_status", boom, raising=False)
		# Must not raise.
		hooks_callbacks._track_bg_job_started("S1", "myapp.tasks.foo")


# ---------------------------------------------------------------------------
# _track_bg_job_finished fires from after_job's finally block
# ---------------------------------------------------------------------------


class TestTrackBgJobFinished:
	def test_completed_with_duration_no_exception(self, captures, fake_local, fake_rq_job):
		# Simulate before_job having stashed the baseline ~500ms ago.
		fake_local.optimus_bg_job_start_mono = time.monotonic() - 0.5

		hooks_callbacks._track_bg_job_finished("S1", "J1")

		assert len(captures["set_job_status"]) == 1
		su, jid, fields = captures["set_job_status"][0]
		assert (su, jid) == ("S1", "J1")
		assert fields["status"] == "Completed"
		assert fields["error"] is None
		assert "ended_at" in fields and fields["ended_at"]
		# Wide tolerance test runners vary; we only need to confirm a real
		# value was computed, not jitter-tight precision.
		assert 400 <= fields["duration_ms"] <= 1500

	def test_failed_when_exception_in_flight(self, captures, fake_local, fake_rq_job):
		"""after_job runs in a Frappe ``finally`` block if the user's method
		raised, ``sys.exc_info()`` reports it. We must capture that as
		``status=Failed`` with a useful error string."""
		fake_local.optimus_bg_job_start_mono = time.monotonic() - 0.1
		try:
			raise ValueError("bad doc_name")
		except ValueError:
			hooks_callbacks._track_bg_job_finished("S1", "J1")

		assert len(captures["set_job_status"]) == 1
		_, _, fields = captures["set_job_status"][0]
		assert fields["status"] == "Failed"
		assert "ValueError" in fields["error"]
		assert "bad doc_name" in fields["error"]

	def test_timeout_when_jobtimeoutexception_in_flight(self, captures, fake_local, fake_rq_job):
		"""RQ kills a job that exceeds its timeout with
		``rq.timeouts.JobTimeoutException``: distinguish that from a
		generic user-code failure so the report can flag it specifically."""
		# Synthesize the class so we don't depend on rq's internals (its
		# class name is what the SUT keys on, not the import path).
		class JobTimeoutException(Exception):
			pass

		fake_local.optimus_bg_job_start_mono = time.monotonic() - 0.1
		try:
			raise JobTimeoutException("Task exceeded maximum timeout value (180 seconds)")
		except JobTimeoutException:
			hooks_callbacks._track_bg_job_finished("S1", "J1")

		_, _, fields = captures["set_job_status"][0]
		assert fields["status"] == "Timeout"
		assert "JobTimeoutException" in fields["error"]
		assert "180 seconds" in fields["error"]

	def test_no_baseline_means_duration_ms_is_none(self, captures, fake_local, fake_rq_job):
		"""If before_job didn't fire (e.g. the worker was upgraded mid-job),
		we have no baseline → duration_ms is None and analyze can fall back to
		whatever RQ's record still says. Don't fabricate a duration."""
		# Note: NO optimus_bg_job_start_mono on fake_local.
		hooks_callbacks._track_bg_job_finished("S1", "J1")

		_, _, fields = captures["set_job_status"][0]
		assert fields["status"] == "Completed"
		assert fields["duration_ms"] is None

	def test_swallows_exceptions(self, captures, fake_local, fake_rq_job, monkeypatch):
		def boom(*a, **kw):
			raise RuntimeError("redis is on fire")

		monkeypatch.setattr(session, "set_job_status", boom, raising=False)
		hooks_callbacks._track_bg_job_finished("S1", "J1")  # must not raise


# ---------------------------------------------------------------------------
# End-to-end: analyze persist uses what the hooks wrote
# ---------------------------------------------------------------------------
# Proves the WHOLE chain works: data written by hooks via set_job_status →
# read by session.get_jobs → persisted as Optimus Background Job rows. Uses
# the same FakeCache pattern as test_session_jobs.py.


class _FakeCache:
	def __init__(self):
		self._store = {}

	def get_value(self, key, **kw):
		return self._store.get(key)

	def set_value(self, key, val, **kw):
		self._store[key] = val

	def delete_value(self, key):
		self._store.pop(key, None)

	def hget(self, key, field):
		import json as _json

		h = self._store.get(key) or {}
		v = h.get(field)
		return _json.dumps(v) if v is not None else None

	def hset(self, key, field, val):
		h = self._store.setdefault(key, {})
		import json as _json

		h[field] = _json.loads(val) if isinstance(val, str) else val

	def hgetall(self, key):
		import json as _json

		h = self._store.get(key) or {}
		return {k: _json.dumps(v) for k, v in h.items()}


class TestEndToEndPersist:
	def test_hook_written_data_round_trips_via_session_get_jobs(self, monkeypatch):
		"""What the worker hooks write via set_job_status must surface through
		session.get_jobs in the shape analyze.py:1598-1617 expects (so the
		persisted Optimus Background Job row has Method/Status/Duration)."""
		import frappe

		cache = _FakeCache()
		monkeypatch.setattr(frappe, "cache", cache, raising=False)

		# Simulate the full hook lifecycle.
		session.record_job("S1", "J1", "myapp.tasks.foo")
		session.set_job_status("S1", "J1", status="Running", started_at="2026-05-24 15:20:00.000000")
		session.set_job_recording("S1", "J1", "REC-1")
		session.set_job_status(
			"S1",
			"J1",
			status="Completed",
			error=None,
			ended_at="2026-05-24 15:20:01.500000",
			duration_ms=1500.0,
		)

		jobs = session.get_jobs("S1")
		assert len(jobs) == 1
		j = jobs[0]
		assert j["job_id"] == "J1"
		assert j["method"] == "myapp.tasks.foo"
		assert j["status"] == "Completed"  # latest status wins (after_job)
		assert j["started_at"] == "2026-05-24 15:20:00.000000"
		assert j["ended_at"] == "2026-05-24 15:20:01.500000"
		assert j["duration_ms"] == 1500.0
		assert j["recording_uuid"] == "REC-1"
		# error=None must NOT clobber an existing (non-None) error set_job_status
		# filters None values out (see session.set_job_status implementation).
		# Here error never got set to a string, so it's just absent.
		assert "error" not in j or j["error"] is None


# ---------------------------------------------------------------------------
# Late-finish DocType fallback for jobs that exceed background_job_wait_seconds
# ---------------------------------------------------------------------------
# When a bg job runs longer than ``_MAX_BG_JOB_WAIT_SECONDS`` (300s hardcap in
# ``analyze.py``), analyze persists the row with status=Running and then
# ``_cleanup_redis`` deletes the jobs hash. The late-finishing worker's
# ``_track_bg_job_finished`` writes to a now-deleted Redis key (HSET silently
# recreates an orphan). Without the DocType fallback, the persisted row stays
# stuck at Running forever.
#
# The fallback: if the session has already finalized (status in {"Ready",
# "Failed"}) and the child row exists with status=Running, write directly to
# the DocType row via ``frappe.db.set_value`` + ``frappe.db.commit``.


class TestLateFinishDocTypeFallback:
	def test_late_finish_updates_persisted_docrow_when_session_ready(
		self, captures, fake_local, fake_rq_job, fake_db
	):
		"""Happy path: long job finishes after analyze finalized. The hook
		writes to Redis (no-op for a deleted hash) AND updates the persisted
		DocType row via set_value + commit."""
		fake_local.optimus_bg_job_start_mono = time.monotonic() - 0.5  # ~500ms
		fake_db["session_status"] = "Ready"
		fake_db["child_status"] = "Running"

		hooks_callbacks._track_bg_job_finished("S1", "J1")

		assert len(fake_db["set_value_calls"]) == 1, "DocType set_value must fire exactly once"
		doctype, name, fields = fake_db["set_value_calls"][0]
		assert doctype == "Optimus Background Job"
		assert name == "child-abc"
		assert fields["status"] == "Completed"
		assert fields["ended_at"]
		assert 400 <= fields["duration_ms"] <= 1500
		assert fields.get("error") is None
		assert fake_db["commit_calls"] == 1

	@pytest.mark.parametrize(
		("status", "error"),
		[
			("Queued", None),
			("", None),
			("Stopped", "Never ran: no RQ record found (rolled back)"),
		],
	)
	def test_late_finish_replaces_queued_and_never_ran_placeholders(
		self, captures, fake_local, fake_rq_job, fake_db, status, error
	):
		fake_local.optimus_bg_job_start_mono = time.monotonic() - 0.5
		fake_db["session_status"] = "Ready"
		fake_db["child_status"] = status
		fake_db["child_error"] = error

		hooks_callbacks._track_bg_job_finished("S1", "J1")

		assert len(fake_db["set_value_calls"]) == 1
		assert fake_db["set_value_calls"][0][2]["status"] == "Completed"

	@pytest.mark.parametrize("status", ["Completed", "Failed", "Timeout"])
	def test_late_finish_keeps_a_terminal_row(self, captures, fake_local, fake_rq_job, fake_db, status):
		fake_db["session_status"] = "Ready"
		fake_db["child_status"] = status

		hooks_callbacks._track_bg_job_finished("S1", "J1")

		assert fake_db["set_value_calls"] == []
		assert fake_db["commit_calls"] == 0

	def test_late_finish_keeps_a_stopped_row_that_did_run(self, captures, fake_local, fake_rq_job, fake_db):
		fake_db["session_status"] = "Ready"
		fake_db["child_status"] = "Stopped"
		fake_db["child_error"] = "Stopped by an operator"

		hooks_callbacks._track_bg_job_finished("S1", "J1")

		assert fake_db["set_value_calls"] == []

	def test_late_finish_noop_when_session_still_analyzing(self, captures, fake_local, fake_rq_job, fake_db):
		"""Analyze is still mid-wait → session row not yet Ready → fallback
		bails out so analyze's persist remains the source of truth. The Redis
		write (covered by test_after_job_writes_completed_with_ended_at_and_duration)
		still fires; the DocType update doesn't."""
		fake_local.optimus_bg_job_start_mono = time.monotonic() - 0.1
		fake_db["session_status"] = "Analyzing"  # not terminal

		hooks_callbacks._track_bg_job_finished("S1", "J1")

		assert fake_db["set_value_calls"] == []
		assert fake_db["commit_calls"] == 0
		# But the existing Redis path still fired sanity check.
		assert len(captures["set_job_status"]) == 1
		assert captures["set_job_status"][0][2]["status"] == "Completed"

	def test_late_finish_noop_when_session_doc_missing(self, captures, fake_local, fake_rq_job, fake_db):
		"""Session UUID has no persisted Optimus Session doc yet (analyze still
		bootstrapping, or the session was admin-deleted). Bail silently."""
		fake_local.optimus_bg_job_start_mono = time.monotonic() - 0.1
		fake_db["session_name"] = None  # session lookup returns None

		hooks_callbacks._track_bg_job_finished("S1", "J1")

		assert fake_db["set_value_calls"] == []
		assert fake_db["commit_calls"] == 0

	def test_late_finish_noop_when_child_row_missing(self, captures, fake_local, fake_rq_job, fake_db):
		"""Session is finalized but no child row for this job_id analyze
		never tracked it (extremely rare: an enqueue patch failed silently, or
		the job was enqueued from a context that the marker injection didn't
		cover). Bail rather than INSERT a phantom row."""
		fake_local.optimus_bg_job_start_mono = time.monotonic() - 0.1
		fake_db["session_status"] = "Ready"
		fake_db["child_name"] = None  # child lookup returns None

		hooks_callbacks._track_bg_job_finished("S1", "J1")

		assert fake_db["set_value_calls"] == []
		assert fake_db["commit_calls"] == 0

	def test_late_finish_writes_failed_status_with_error(self, captures, fake_local, fake_rq_job, fake_db):
		"""Failed late-finish: if the long job raised before returning, the
		fallback must persist status=Failed + the exception string into the
		DocType row (not just Completed)."""
		fake_local.optimus_bg_job_start_mono = time.monotonic() - 0.1
		fake_db["session_status"] = "Ready"
		fake_db["child_status"] = "Running"

		try:
			raise ValueError("late-finish failure")
		except ValueError:
			hooks_callbacks._track_bg_job_finished("S1", "J1")

		assert len(fake_db["set_value_calls"]) == 1
		_, _, fields = fake_db["set_value_calls"][0]
		assert fields["status"] == "Failed"
		assert "ValueError" in fields["error"]
		assert "late-finish failure" in fields["error"]

	def test_late_finish_swallows_db_errors(self, captures, fake_local, fake_rq_job, fake_db, monkeypatch):
		"""Best-effort guarantee: a DB error during the fallback must NOT raise
		out of the hook (which would break the worker's after_job dispatcher).
		The earlier Redis set_job_status write must NOT be suppressed either
		the fallback's try/except is separate from the helper's outer try."""
		fake_local.optimus_bg_job_start_mono = time.monotonic() - 0.1
		fake_db["session_status"] = "Ready"

		def boom(*a, **kw):
			raise RuntimeError("db is on fire")

		monkeypatch.setattr(frappe.db, "set_value", boom, raising=False)

		# Must not raise.
		hooks_callbacks._track_bg_job_finished("S1", "J1")

		# Redis write still landed (the fallback's failure didn't suppress it).
		assert len(captures["set_job_status"]) == 1
		assert captures["set_job_status"][0][2]["status"] == "Completed"


# ---------------------------------------------------------------------------
# Frappe's own retry: the final attempt's outcome wins
# ---------------------------------------------------------------------------
# Frappe 15 and 16 re-run a deadlocked job from inside the ``except`` of the
# failed attempt, so that error is still "in flight" while the retry runs.


class RetryableError(Exception):
	"""Stands for the errors Frappe retries: deadlock, lock timeout, RetryBackgroundJobError."""


class JobTimeoutException(Exception):
	pass


SAME_ERROR = RetryableError("the same object every time")


def _execute_job(outcomes, kwargs, attempt=0):
	"""The shape of Frappe 16's ``execute_job``: ``outcomes`` holds what each attempt raises (None
	succeeds), and only the attempt that ends the job calls after_job. (Frappe 15 also calls it
	for the earlier attempts, later, with a fresh ``frappe.local``.)"""
	hooks_callbacks.before_job(method="myapp.tasks.foo", kwargs=kwargs)
	retrying = False
	try:
		if outcomes[attempt]:
			raise outcomes[attempt]
	except RetryableError:
		if attempt + 1 == len(outcomes):
			raise
		retrying = True
		return _execute_job(outcomes, kwargs, attempt + 1)
	finally:
		if not retrying:
			hooks_callbacks.after_job(method="myapp.tasks.foo", kwargs=kwargs)


@pytest.fixture
def worker(monkeypatch, captures, fake_local, fake_rq_job, fake_db):
	"""Run one tagged job through the real hooks. A Guest job is tracked but not recorded."""
	import optimus
	from optimus import settings

	monkeypatch.setattr(optimus, "_try_install_capture_wraps", lambda: None)
	monkeypatch.setattr(settings, "is_enabled", lambda: True)
	monkeypatch.setattr(frappe, "session", types.SimpleNamespace(user="Guest"), raising=False)
	monkeypatch.setattr(session, "clear_pending_job", lambda su, jid: None)

	def run(outcomes, job_id="J1"):
		fake_rq_job["job"] = FakeJob(job_id)
		try:
			_execute_job(outcomes, {"_profiler_session_id": "S1"})
		except Exception:
			pass
		return [fields for _, jid, fields in captures["set_job_status"] if jid == job_id][-1]

	return run


class TestRetriedJobStatus:
	@pytest.mark.parametrize(
		("outcomes", "status", "error"),
		[
			([RetryableError("first"), None], "Completed", None),
			([RetryableError("a"), RetryableError("b"), RetryableError("c"), None], "Completed", None),
			([RetryableError("a"), RetryableError("b"), RetryableError("c")], "Failed", "RetryableError: c"),
			([RetryableError("first"), ValueError("boom")], "Failed", "ValueError: boom"),
			([RetryableError("first"), JobTimeoutException("slow")], "Timeout", "JobTimeoutException: slow"),
			([SAME_ERROR] * 3, "Failed", "RetryableError: the same object every time"),
		],
		ids=["retry-succeeds", "third-retry-succeeds", "all-fail", "other-error", "timeout", "same-object"],
	)
	def test_final_attempt_sets_the_status_and_error(self, worker, outcomes, status, error):
		written = worker(outcomes)

		assert (written["status"], written["error"]) == (status, error)

	@pytest.mark.parametrize(
		("outcomes", "status", "error"),
		[
			([RetryableError("first"), None], "Completed", None),
			([RetryableError("first"), RetryableError("last")], "Failed", "RetryableError: last"),
		],
		ids=["retry-succeeds", "all-fail"],
	)
	def test_retry_that_ends_after_analysis_updates_the_row(self, worker, fake_db, outcomes, status, error):
		worker(outcomes)

		((_, _, fields),) = fake_db["set_value_calls"]
		assert (fields["status"], fields["error"]) == (status, error)

	def test_a_failed_job_run_again_by_hand_gets_its_own_status(self, worker, captures):
		assert worker([ValueError("boom")], job_id="J1")["status"] == "Failed"

		assert worker([None], job_id="J2")["status"] == "Completed"
		assert [f["status"] for _, jid, f in captures["set_job_status"] if jid == "J1"] == ["Running", "Failed"]
