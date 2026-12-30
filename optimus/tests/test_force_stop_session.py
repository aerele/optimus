# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Force Stop ends a session that is stuck before Ready and keeps what Retry Analyze needs."""

from datetime import datetime
from types import SimpleNamespace

import pytest

from optimus import analyze
from optimus.tests.fixtures.ai_refresh_journal import journal as _journal_fixture  # noqa: F401
from optimus.tests.phase2_cache_fake import Cache
from optimus.tests.test_analyze_delivery_guards import delivery  # noqa: F401

DOC, UUID = "fake-session-doc", "fake-session"
STUCK = ("Recording", "Stopping", "Capturing Background Jobs", "Analyzing")
NOW = datetime(2026, 10, 14, 12)  # what the journal fixture answers for now_datetime
REASON = "Force Stop was used while this session was {0}, so no new report was made."


def _parent(journal, **values):
	row = journal.db.rows["Optimus Session"][DOC]
	row.update(values)
	return row


def _runs(journal, **statuses):
	rows = journal.db.rows["Optimus Phase Two Run"] = {
		name: {"name": name, "parent": DOC, "run_uuid": f"{name}-run", "status": status}
		for name, status in statuses.items()
	}
	return rows


def _force_stop(journal, session_uuid=UUID, **kwargs):
	with journal.db.transaction():
		return journal.mod.force_stop(
			DOC, session_uuid, statuses=STUCK, requested_by="fake-owner", now=100, **kwargs
		)


# --- the store transaction --------------------------------------------------------------------


@pytest.mark.parametrize("status", STUCK)
def test_each_stuck_status_becomes_failed_with_its_reason(journal, status):
	parent = _parent(journal, status=status)
	before = _force_stop(journal)
	assert before["status"] == status
	assert parent["status"] == "Failed"
	assert parent["analyzer_warnings"] == REASON.format(status)
	assert parent["stopped_at"] == NOW
	# The status is read under the row lock, as the transaction's first statement.
	assert journal.db.calls[0] == ("Optimus Session", DOC, True)


@pytest.mark.parametrize("status", ["Ready", "Failed"])
def test_a_status_that_cannot_stick_is_left_alone(journal, status):
	parent = _parent(journal, status=status)
	before = dict(parent)
	assert _force_stop(journal) is None
	assert parent == before
	assert journal.run["state"] == "queued"


def test_another_session_uuid_is_refused(journal):
	parent = _parent(journal, status="Analyzing")
	before = dict(parent)
	assert _force_stop(journal, session_uuid="other-session") is None
	assert parent == before


def test_stopped_at_is_kept_when_it_is_set(journal):
	parent = _parent(journal, status="Stopping", stopped_at=datetime(2026, 10, 1))
	_force_stop(journal)
	assert parent["stopped_at"] == datetime(2026, 10, 1)


def test_an_active_ai_refresh_is_cancelled(journal):
	_parent(journal, status="Analyzing")
	cancelled = []
	_force_stop(journal, cancelled_refreshes=cancelled)
	run = journal.db.rows[journal.mod.RUN]["fake-run"]
	assert run["state"] == "cancelled" and run["active_session"] is None
	assert run["cancelled_by"] == "fake-owner"
	assert [row["name"] for row in cancelled] == ["fake-run"]


def test_live_line_profile_runs_are_marked_failed(journal):
	_parent(journal, status="Analyzing", user="recording-user")
	rows = _runs(journal, one="Recording", two="Analyzing", three="Ready")
	captures = []
	_force_stop(journal, stopped_captures=captures)
	assert {name: row["status"] for name, row in rows.items()} == {
		"one": "Failed",
		"two": "Failed",
		"three": "Ready",
	}
	assert (
		rows["one"]["warnings_json"]
		== '["Line profiling stopped because Force Stop was used on the session."]'
	)
	assert rows["one"]["analyze_dispatch_pending"] == 0
	assert captures == [("one-run", "recording-user")]


def test_a_second_call_changes_nothing(journal):
	parent = _parent(journal, status="Stopping")
	_force_stop(journal)
	first = dict(parent)
	assert _force_stop(journal) is None
	assert parent == first


# --- the clean-up after the commit ------------------------------------------------------------


@pytest.fixture
def clean_up(journal, monkeypatch):
	"""``ai_jobs.force_stop_session`` over the journal rows and a fake Redis. The session's user is
	not the caller and both have a recording pointer."""
	from optimus import ai_jobs, redis_keys, safe_call, session
	from optimus.line_profile import jobs as line_profile_jobs

	def transaction(operation):
		with journal.db.transaction():
			return operation()

	cache = Cache()
	state = SimpleNamespace(
		cache=cache,
		lines=[],
		stopped=[],
		journal=journal,
		parent=_parent(journal, status="Recording", user="recording-user"),
		pointer=cache.make_key(redis_keys.session_active("recording-user")),
	)
	cache.set_value(redis_keys.session_active("recording-user"), UUID)
	cache.set_value(redis_keys.session_active("fake-owner"), UUID)
	for builder in (
		redis_keys.session_meta,
		redis_keys.session_recordings,
		redis_keys.session_pending_jobs,
		redis_keys.session_jobs,
	):
		cache.set_value(builder(UUID), "kept")

	def stop_captures(captures):
		assert not journal.db.active, "Redis work waits for the commit"
		state.stopped.extend(captures)

	monkeypatch.setattr(ai_jobs, "_transaction", transaction)
	monkeypatch.setattr(session, "frappe", SimpleNamespace(cache=cache, local=SimpleNamespace(cache={})))
	monkeypatch.setattr(line_profile_jobs, "stop_captures", stop_captures)
	monkeypatch.setattr(safe_call, "log_error_line", lambda message, **kw: state.lines.append(message))
	return state


def _job(session_uuid=UUID):
	from optimus import ai_jobs

	return ai_jobs.force_stop_session(DOC, session_uuid, requested_by="fake-owner", statuses=STUCK)


def test_the_pointer_of_the_sessions_user_is_cleared_and_nothing_else(clean_up):
	before = dict(clean_up.cache.data)
	assert _job() is True
	assert clean_up.parent["status"] == "Failed"
	before.pop(clean_up.pointer)
	# The caller's pointer, the recordings, the meta and the pending jobs are all as they were.
	assert clean_up.cache.data == before
	assert clean_up.lines == []


def test_a_pointer_to_a_newer_session_is_kept(clean_up):
	from optimus import redis_keys

	clean_up.cache.set_value(redis_keys.session_active("recording-user"), "newer-session")
	before = dict(clean_up.cache.data)
	assert _job() is True
	assert clean_up.cache.data == before
	assert clean_up.lines == []


def test_captures_stop_and_the_refresh_ends_after_the_commit(clean_up, monkeypatch):
	from optimus import ai_jobs

	ended = []
	monkeypatch.setattr(ai_jobs, "_note_ending", lambda run, docname: ended.append((run["name"], docname)))
	_runs(clean_up.journal, one="Recording")
	assert _job() is True
	assert clean_up.stopped == [("one-run", "recording-user")]
	assert ended == [("fake-run", DOC)]


def test_a_redis_outage_after_the_commit_still_reports_success(clean_up):
	def down():
		raise ConnectionError("synthetic Redis outage")

	clean_up.cache.pipeline = down
	assert _job() is True
	assert clean_up.parent["status"] == "Failed"
	assert len(clean_up.lines) == 1 and "recording pointer" in clean_up.lines[0]


def test_a_pointer_that_keeps_changing_is_reported_once(clean_up, monkeypatch):
	from optimus import session

	monkeypatch.setattr(session, "clear_active_session_if", lambda user, uuid: None)
	assert _job() is True
	assert len(clean_up.lines) == 1 and "recording pointer" in clean_up.lines[0]


def test_a_refused_force_stop_touches_no_redis(clean_up):
	clean_up.parent["status"] = "Ready"
	before = dict(clean_up.cache.data)
	assert _job() is False
	assert clean_up.cache.data == before and clean_up.stopped == []


# --- force stop against an analyze run --------------------------------------------------------


@pytest.fixture
def stuck(delivery, monkeypatch):  # noqa: F811
	"""The analyze delivery fixture, whose session row the real store can also read and write."""
	import frappe

	from optimus import ai_jobs, ai_refresh_store, session

	inner = frappe.db

	def get_value(doctype, name, field=None, **kwargs):
		if doctype == ai_refresh_store.RUN:
			return None
		if field == "*":
			return {"name": name, "session_uuid": "s", "status": delivery.status, "user": "recording-user"}
		return inner.get_value(doctype, name, field, **kwargs)

	def set_value(doctype, name, field, value=None, **kwargs):
		for key, val in field.items() if isinstance(field, dict) else [(field, value)]:
			inner.set_value(doctype, name, key, val)

	monkeypatch.setattr(
		frappe,
		"db",
		SimpleNamespace(
			get_value=get_value,
			set_value=set_value,
			get_values=lambda *a, **kw: [],
			commit=inner.commit,
			rollback=inner.rollback,
		),
	)
	monkeypatch.setattr("frappe.utils.now_datetime", lambda: NOW)
	monkeypatch.setattr(session, "clear_active_session_if", lambda user, uuid: True)

	def force_stop():
		assert ai_jobs.force_stop_session("doc", "s", requested_by="fake-owner", statuses=STUCK)

	delivery.force_stop = force_stop
	return delivery


FINISHING = {
	"_persist",
	"_persist_recordings_file",
	"_render_and_attach_reports",
	"cleanup",
	"delete_session_state",
	"queue_analyze_time_ai",
}


def _writes(events):
	return [(e[1], e[2]) for e in events if e[0] == "write"]


def test_a_force_stop_during_the_analysis_stays_failed(stuck, monkeypatch):
	written_by_then = []

	def interrupted(*args):
		stuck.force_stop()
		written_by_then.extend(stuck.events)
		return []

	monkeypatch.setattr(analyze, "_enrich_recordings", interrupted)
	analyze.run("s")
	assert stuck.status == "Failed"
	late = stuck.events[len(written_by_then) :]
	assert _writes(late) == []
	assert not [e for e in late if e[0] in FINISHING]


def test_a_queued_job_that_starts_after_a_force_stop_does_nothing(stuck):
	stuck.force_stop()
	before = len(stuck.events)
	analyze.run("s")
	assert stuck.status == "Failed"
	assert [e for e in stuck.events[before:] if e[0] in FINISHING | {"write"}] == []


def test_retry_analyze_after_a_force_stop_gives_ready(stuck):
	from optimus import ai_jobs

	stuck.force_stop()
	assert ai_jobs.prepare_analyze_retry("doc", "s", requested_by="fake-owner")
	assert stuck.status == "Stopping"
	analyze.run("s")
	assert stuck.status == "Ready"
	assert "_persist" in [e[0] for e in stuck.events]
