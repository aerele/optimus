# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Session lifecycle endpoints in ``optimus.api`` (start, stop, status, retry)."""

import ast
import datetime
import time
import types
from pathlib import Path

import pytest

from optimus import api, capture, infra_capture


class FakeSessionStore:
	"""In-memory ``optimus.session``."""

	def __init__(self):
		self.active = {}
		self.meta = {}
		self.pending = {}
		self.draining = {}
		self.recordings = 0

	def get_active_session_for(self, user):
		return self.active.get(user)

	def set_active_session(self, user, uuid):
		self.active[user] = uuid

	def clear_active_session(self, user):
		self.active.pop(user, None)

	def set_session_meta(self, uuid, meta):
		self.meta[uuid] = meta

	def get_session_meta(self, uuid):
		return self.meta.get(uuid)

	def get_pending_jobs(self, uuid):
		return self.pending.get(uuid, [])

	def set_draining(self, uuid, deadline):
		self.draining[uuid] = deadline

	def recording_count(self, uuid):
		return self.recordings


class FakeDB:
	def __init__(self):
		self.rows = {}  # session_uuid -> {"name", "user", "status", ...}

	def get_value(self, doctype, filters, fieldname=None, *a, **kw):
		if isinstance(filters, str):  # lookup by docname
			row = next((r for r in self.rows.values() if r["name"] == filters), None)
			if isinstance(fieldname, list):  # Frappe returns a tuple for a field list
				return tuple(row.get(f) for f in fieldname) if row else None
			return row.get(fieldname) if row else None
		matches = [
			dict(row, session_uuid=uuid)
			for uuid, row in self.rows.items()
			if all(row.get(key, uuid if key == "session_uuid" else None) == value for key, value in filters.items())
		]
		if kw.get("order_by"):
			column, _, direction = kw["order_by"].partition(" ")
			matches.sort(key=lambda row: row.get(column, 0), reverse=direction.strip().lower() == "desc")
		if not matches:
			return None
		if isinstance(fieldname, list):
			return {f: matches[0].get(f) for f in fieldname}
		return matches[0].get(fieldname)

	def set_value(self, doctype, name, values, value=None):
		updates = values if isinstance(values, dict) else {values: value}
		# As in Frappe, ``name`` is a docname or a filter dict.
		filters = name if isinstance(name, dict) else {"name": name}
		for row in self.rows.values():
			if all(row.get(key) == expected for key, expected in filters.items()):
				row.update(updates)

	def rollback(self):
		pass


class FakeDoc:
	def __init__(self, fields):
		self.fields = fields
		self.name = "OPT-0001"

	def insert(self, ignore_permissions=False):
		assert ignore_permissions is True  # the profiler user has no create perm
		return self


@pytest.fixture
def env(monkeypatch):
	frappe = api.frappe

	store = FakeSessionStore()
	db = FakeDB()
	created = []
	enqueued = []
	force_stops = []

	def _get_doc(fields):
		doc = FakeDoc(fields)
		created.append(doc)
		return doc

	monkeypatch.setattr(api, "session", store)
	monkeypatch.setattr(api, "safe_commit", lambda: None)
	monkeypatch.setattr(api, "now_datetime", datetime.datetime.now)
	monkeypatch.setattr(api, "_publish_session_event", lambda *a, **kw: None)
	monkeypatch.setattr(capture, "_force_stop_inflight_capture", lambda **kw: force_stops.append("capture"))
	monkeypatch.setattr(infra_capture, "_force_stop_inflight", lambda *a, **kw: force_stops.append("infra"))
	monkeypatch.setattr(api.ratelimit, "enforce_user_rate_limit", lambda *a, **kw: None)
	monkeypatch.setattr(api, "_require_profiler_user", lambda: "alice@example.com")
	monkeypatch.setattr(api, "_require_session_permission", lambda *a, **kw: "OPT-0001")
	monkeypatch.setattr(frappe, "db", db, raising=False)
	monkeypatch.setattr(frappe, "local", types.SimpleNamespace(), raising=False)
	monkeypatch.setattr(frappe, "get_doc", _get_doc, raising=False)
	monkeypatch.setattr(frappe, "generate_hash", lambda length=10: "h" * length, raising=False)
	monkeypatch.setattr(frappe, "log_error", lambda *a, **kw: None, raising=False)
	monkeypatch.setattr(frappe, "conf", {}, raising=False)
	monkeypatch.setattr(frappe, "enqueue", lambda *a, **kw: enqueued.append((a, kw)), raising=False)
	return types.SimpleNamespace(
		store=store, db=db, created=created, enqueued=enqueued, force_stops=force_stops
	)


def _scheduler(monkeypatch, disabled):
	import frappe.utils.scheduler as sched

	monkeypatch.setattr(sched, "is_scheduler_disabled", lambda: disabled)


def _row(env, uuid="u1", name="OPT-1", user="alice@example.com", status="Recording", started_at=0):
	env.db.rows[uuid] = {
		"name": name, "user": user, "owner": user, "status": status, "started_at": started_at,
	}


def _bg_wait(monkeypatch, seconds):
	from optimus import settings

	monkeypatch.setattr(
		settings, "get_config", lambda: types.SimpleNamespace(background_job_wait_seconds=seconds)
	)


class TestStart:
	def test_creates_recording_row_meta_and_activates_user(self, env):
		out = api.start(label="  checkout flow  ", notes="  click pay  ")

		fields = env.created[0].fields
		assert fields["status"] == "Recording"
		assert fields["title"] == "checkout flow"
		assert fields["notes"] == "click pay"
		assert fields["user"] == "alice@example.com"
		assert out["session_uuid"] == "h" * 16
		assert env.store.active["alice@example.com"] == out["session_uuid"]
		meta = env.store.meta[out["session_uuid"]]
		assert meta["docname"] == "OPT-0001"
		assert meta["capture_python_tree"] is True
		# Leaked capture and infra state of a previous request on this worker is cleared first.
		assert env.force_stops == ["capture", "infra"]

	def test_blank_notes_are_not_persisted_and_title_is_defaulted(self, env):
		out = api.start(label="   ", notes="   ")

		assert "notes" not in env.created[0].fields
		assert out["title"].startswith("Profiling session @ ")

	def test_overlong_label_is_trimmed_to_the_data_field_width(self, env):
		out = api.start(label="x" * 500)

		assert len(out["title"]) == 140

	def test_capture_python_tree_false_is_recorded(self, env):
		out = api.start(capture_python_tree=False)

		assert env.store.meta[out["session_uuid"]]["capture_python_tree"] is False

	def test_starting_twice_stops_the_previous_session_first(self, env, monkeypatch):
		_scheduler(monkeypatch, disabled=False)
		env.store.active["alice@example.com"] = "old-uuid"
		_row(env, uuid="old-uuid", name="OPT-OLD")

		out = api.start()

		assert env.db.rows["old-uuid"]["status"] == "Stopping"
		assert env.enqueued, "previous session's analyze was queued"
		assert env.store.active["alice@example.com"] == out["session_uuid"] != "old-uuid"


class TestStop:
	@pytest.mark.parametrize("bad", [123, ["u1"], {"a": 1}, True])
	def test_a_session_reference_that_is_not_text_is_refused(self, env, bad):
		with pytest.raises(api.frappe.ValidationError):
			api.stop(session_uuid=bad)

	def test_async_stop_marks_stopping_and_queues_analyze(self, env, monkeypatch):
		_scheduler(monkeypatch, disabled=False)
		env.store.active["alice@example.com"] = "u1"
		_row(env)
		published = []
		monkeypatch.setattr(api, "_publish_session_event", lambda *a, **kw: published.append((a, kw)))

		out = api.stop()

		# The other open Desk tabs learn about the stop from this event.
		assert published == [
			(("optimus_session_stopping",), {"session_uuid": "u1", "docname": "OPT-1", "user": "alice@example.com"})
		]
		assert out == {
			"stopped": True,
			"session_uuid": "u1",
			"docname": "OPT-1",
			"ran_inline": False,
			"status": None,
			"empty": False,
		}
		assert "alice@example.com" not in env.store.active
		assert env.db.rows["u1"]["status"] == "Stopping"
		assert env.enqueued[0][1]["now"] is False
		# In-flight capture and infra state is stopped so a later start on this worker sees none.
		assert env.force_stops == ["capture", "infra"]

	def test_inline_stop_returns_the_final_status_read_back_from_the_row(self, env, monkeypatch):
		frappe = api.frappe

		_scheduler(monkeypatch, disabled=True)
		env.store.active["alice@example.com"] = "u1"
		_row(env)

		def _inline_enqueue(*a, **kw):
			assert kw["now"] is True
			env.db.rows["u1"]["status"] = "Failed"

		monkeypatch.setattr(frappe, "enqueue", _inline_enqueue, raising=False)

		out = api.stop()

		assert out["ran_inline"] is True
		assert out["status"] == "Failed"

	def test_stop_of_a_session_with_no_row_does_not_queue_analyze(self, env, monkeypatch):
		_scheduler(monkeypatch, disabled=False)
		env.store.active["alice@example.com"] = "ghost"

		out = api.stop()

		assert out["stopped"] is True
		assert out["docname"] is None
		assert out["ran_inline"] is False
		assert env.enqueued == []

	def test_background_jobs_open_a_draining_window_and_status(self, env, monkeypatch):
		_scheduler(monkeypatch, disabled=False)
		_bg_wait(monkeypatch, 30)
		env.store.active["alice@example.com"] = "u1"
		env.store.pending["u1"] = ["job-1"]
		_row(env)

		monkeypatch.setattr(api.time, "time", lambda: 1000.0)
		# Record the status each commit makes durable: the enqueued analyze worker must not
		# read a stale "Stopping", so the new status has to be committed the moment it is set.
		steps, write = [], env.db.set_value

		def set_value(doctype, name, *args):
			write(doctype, name, *args)
			if isinstance(name, dict):
				steps.append("drain write")

		monkeypatch.setattr(env.db, "set_value", set_value)
		monkeypatch.setattr(api, "safe_commit", lambda: steps.append(env.db.rows["u1"]["status"]))
		api.stop()

		assert env.db.rows["u1"]["status"] == "Capturing Background Jobs"
		assert steps[steps.index("drain write") + 1] == "Capturing Background Jobs"
		# deadline = wait + 60s analyze grace
		assert env.store.draining["u1"] == 1090.0

	@pytest.mark.parametrize("inline", [False, True])
	@pytest.mark.parametrize("jobs_pending", [False, True])
	def test_a_force_stop_right_after_the_claim_stays_failed(self, env, monkeypatch, inline, jobs_pending):
		# The oversized inline case would replace the Force Stop reason with the cap's.
		_scheduler(monkeypatch, disabled=inline)
		_bg_wait(monkeypatch, 30)
		env.store.recordings = 51
		env.store.active["alice@example.com"] = "u1"
		_row(env)
		locked, read = [], env.db.get_value

		def get_value(*args, **kwargs):
			if kwargs.get("for_update"):
				locked.append(args[1:3])
			return read(*args, **kwargs)

		monkeypatch.setattr(env.db, "get_value", get_value)

		def force_stop(*args, **kwargs):
			env.db.rows["u1"].update(status="Failed", analyzer_warnings="force stopped")

		# The other request commits between the claim and the next write.
		if jobs_pending:
			env.store.pending["u1"] = ["job-1"]
			monkeypatch.setattr(env.store, "set_draining", force_stop)
		else:
			monkeypatch.setattr(api, "_publish_session_event", force_stop)

		out = api.stop()

		# Read under the row lock, so an older snapshot of the request cannot hide the Force Stop.
		assert ("OPT-1", "status") in locked
		assert env.db.rows["u1"]["status"] == "Failed"
		assert env.db.rows["u1"]["analyzer_warnings"] == "force stopped"
		assert env.enqueued == []
		assert out["stopped"] is True and out["ran_inline"] is True and out["status"] == "Failed"

	@pytest.mark.parametrize("jobs_pending", [False, True])
	def test_each_guarded_statement_of_stop_starts_a_fresh_transaction(self, env, monkeypatch, jobs_pending):
		# Publishing reads the row, which opens a snapshot. Under it a locked read or a
		# filtered write raises once another request has changed the row.
		_scheduler(monkeypatch, disabled=False)
		_bg_wait(monkeypatch, 30)
		if jobs_pending:
			env.store.pending["u1"] = ["job-1"]
		env.store.active["alice@example.com"] = "u1"
		_row(env)
		log = []
		read, write = env.db.get_value, env.db.set_value

		def get_value(*args, **kwargs):
			if kwargs.get("for_update"):
				log.append("locked read")
			return read(*args, **kwargs)

		def set_value(doctype, name, *args):
			if isinstance(name, dict):
				log.append("filtered write")
			write(doctype, name, *args)

		monkeypatch.setattr(env.db, "get_value", get_value)
		monkeypatch.setattr(env.db, "set_value", set_value)
		monkeypatch.setattr(api, "safe_commit", lambda: log.append("commit"))
		monkeypatch.setattr(api, "_publish_session_event", lambda *a, **kw: log.append("publish"))

		api.stop()

		log = log[log.index("publish"):]
		guarded = [i for i, step in enumerate(log) if step in ("filtered write", "locked read")]
		assert [log[i] for i in guarded] == ["filtered write"] * jobs_pending + ["locked read"]
		for i in guarded:
			assert (log[i - 1], log[i + 1]) == ("commit", "commit"), log

	def test_a_force_stop_that_conflicts_with_the_locked_read_is_read_again(self, env, monkeypatch):
		_scheduler(monkeypatch, disabled=False)
		env.store.active["alice@example.com"] = "u1"
		_row(env)
		read, attempts = env.db.get_value, []

		def get_value(doctype, filters, fieldname=None, **kwargs):
			if kwargs.get("for_update") and fieldname == "status":
				attempts.append(1)
				if len(attempts) == 1:
					env.db.rows["u1"]["status"] = "Failed"
					raise RuntimeError(1020, "Record has changed since last read")
			return read(doctype, filters, fieldname, **kwargs)

		monkeypatch.setattr(env.db, "get_value", get_value)

		out = api.stop()

		assert len(attempts) == 2
		assert env.enqueued == []
		assert out["status"] == "Failed"

	# A lock wait has already waited the whole timeout, so a click does not wait for another.
	@pytest.mark.parametrize("code, tries", [(1020, 3), (1205, 1)])
	@pytest.mark.parametrize("statement", ["filtered write", "locked read"])
	def test_stop_still_queues_analyze_when_a_conflict_does_not_clear(
		self, env, monkeypatch, statement, code, tries
	):
		_scheduler(monkeypatch, disabled=False)
		_bg_wait(monkeypatch, 30)
		env.store.pending["u1"] = ["job-1"]
		env.store.active["alice@example.com"] = "u1"
		_row(env)
		read, write, attempts, logged = env.db.get_value, env.db.set_value, [], []

		def conflict():
			attempts.append(1)
			raise RuntimeError(code, "conflict")

		def get_value(doctype, filters, fieldname=None, **kwargs):
			if statement == "locked read" and kwargs.get("for_update") and fieldname == "status":
				conflict()
			return read(doctype, filters, fieldname, **kwargs)

		def set_value(doctype, name, *args):
			if statement == "filtered write" and isinstance(name, dict):
				conflict()
			write(doctype, name, *args)

		monkeypatch.setattr(env.db, "get_value", get_value)
		monkeypatch.setattr(env.db, "set_value", set_value)
		monkeypatch.setattr(api.frappe, "log_error", lambda *a, **kw: logged.append(kw.get("title")))

		out = api.stop()

		assert len(attempts) == tries
		assert len(env.enqueued) == 1
		assert out["stopped"] is True and out["ran_inline"] is False
		assert len(logged) == 1

	def test_no_pending_jobs_means_no_draining_window(self, env, monkeypatch):
		_scheduler(monkeypatch, disabled=False)
		_bg_wait(monkeypatch, 30)
		env.store.active["alice@example.com"] = "u1"
		_row(env)

		api.stop()

		assert env.store.draining == {}
		assert env.db.rows["u1"]["status"] == "Stopping"

	def test_an_oversized_session_stopped_inline_is_failed_not_analyzed(self, env, monkeypatch):
		# stop() must hand the row to the inline cap check, or the cap has no doc to mark Failed.
		_scheduler(monkeypatch, disabled=True)
		env.store.recordings = 51
		env.store.active["alice@example.com"] = "u1"
		_row(env)

		out = api.stop()

		assert out["ran_inline"] is True and out["status"] == "Failed"
		assert env.db.rows["u1"]["status"] == "Failed"
		assert env.enqueued == []

	@pytest.mark.parametrize(
		("row", "expected"),
		[(("Ready", 0), True), (("Ready", 4), False), (("Failed", 0), False)],
	)
	def test_stop_flags_an_empty_inline_session(self, monkeypatch, row, expected):
		monkeypatch.setattr(api, "_require_profiler_user", lambda: "u")
		monkeypatch.setattr(api.session, "get_active_session_for", lambda user: "s")
		monkeypatch.setattr(api.ratelimit, "enforce_user_rate_limit", lambda *a, **kw: None)
		monkeypatch.setattr(api, "_stop_session", lambda user, active: ("doc", True))
		# Replace frappe.db wholesale rather than patching an attribute on it. On a real
		# bench frappe.db is an unbound LocalProxy, so touching an attribute dereferences
		# the unbound frappe.local and raises during setup. The CI stub exposes frappe.db
		# as a SimpleNamespace, so replacing the whole object works in both environments.
		monkeypatch.setattr(api.frappe, "db", types.SimpleNamespace(get_value=lambda *a, **kw: row))
		out = api.stop()
		assert out["status"] == row[0]
		assert out["empty"] is expected


class TestMarkStopping:
	def test_only_the_owner_can_stop_a_session(self, env):
		_row(env, user="bob@example.com")

		assert api._mark_stopping("alice@example.com", "u1") is None
		assert env.db.rows["u1"]["status"] == "Recording"

	@pytest.mark.parametrize("status", ["Stopping", "Capturing Background Jobs", "Analyzing", "Ready", "Failed"])
	def test_a_session_that_is_no_longer_recording_is_never_reopened_as_stopping(self, env, status):
		_row(env, status=status)

		assert api._mark_stopping("alice@example.com", "u1") is None
		assert env.db.rows["u1"]["status"] == status

	@pytest.mark.parametrize("status", ["Recording", "Ready"])
	def test_the_lock_is_released_by_a_commit_whether_or_not_the_row_was_claimed(self, env, monkeypatch, status):
		_row(env, status=status)
		commits = []
		monkeypatch.setattr(api, "safe_commit", lambda: commits.append(True))

		api._mark_stopping("alice@example.com", "u1")

		assert commits == [True]

	def test_the_row_is_locked_while_its_status_is_checked(self, env, monkeypatch):
		_row(env)
		locks = []
		real = env.db.get_value
		monkeypatch.setattr(
			env.db, "get_value", lambda *a, **kw: (locks.append(kw.get("for_update")), real(*a, **kw))[1]
		)

		assert api._mark_stopping("alice@example.com", "u1") == "OPT-1"
		assert locks == [True]


class TestStopAfterTheIdleExpiry:
	"""The pointer lives 10 minutes after the last request; the row stays Recording until the janitor."""

	def test_stop_without_a_pointer_stops_the_users_latest_recording_row(self, env, monkeypatch):
		_scheduler(monkeypatch, disabled=False)
		_row(env, "old", "OPT-OLD", started_at=1)
		_row(env, "new", "OPT-NEW", started_at=2)

		out = api.stop()

		assert out["stopped"] is True and out["expired"] is True
		assert out["session_uuid"] == "new" and out["docname"] == "OPT-NEW"
		assert env.db.rows["new"]["status"] == "Stopping"
		assert env.db.rows["old"]["status"] == "Recording"
		assert [kw["session_uuid"] for _, kw in env.enqueued] == ["new"]

	def test_the_latest_row_is_the_callers_own_not_a_newer_one_of_another_user(self, env, monkeypatch):
		_scheduler(monkeypatch, disabled=False)
		_row(env, "mine-old", "OPT-M1", started_at=1)
		_row(env, "mine-new", "OPT-M2", started_at=2)
		_row(env, "bobs", "OPT-B", user="bob@example.com", started_at=3)

		out = api.stop()

		assert out["session_uuid"] == "mine-new"
		assert env.db.rows["bobs"]["status"] == "Recording"

	def test_both_stop_paths_apply_the_stop_rate_limit_of_20_per_minute(self, env, monkeypatch):
		_scheduler(monkeypatch, disabled=False)
		limits = []
		monkeypatch.setattr(api.ratelimit, "enforce_user_rate_limit", lambda *a, **kw: limits.append((a, kw)))
		env.store.active["alice@example.com"] = "u1"
		_row(env, "u1", "OPT-1")
		api.stop()
		env.store.active.clear()
		_row(env, "u2", "OPT-2")
		api.stop()

		assert limits == [(("stop",), {"limit": 20, "seconds": 60})] * 2

	def test_an_empty_session_uuid_stops_the_active_session_and_clears_its_pointer(self, env, monkeypatch):
		_scheduler(monkeypatch, disabled=False)
		env.store.active["alice@example.com"] = "u1"
		_row(env)

		out = api.stop(session_uuid="")

		assert out["session_uuid"] == "u1" and "expired" not in out
		assert "alice@example.com" not in env.store.active

	def test_stop_with_the_session_uuid_stops_that_session(self, env, monkeypatch):
		_scheduler(monkeypatch, disabled=False)
		_row(env, "a", "OPT-A", started_at=1)
		_row(env, "b", "OPT-B", started_at=2)

		out = api.stop(session_uuid="a")

		assert out["session_uuid"] == "a" and out["expired"] is True
		assert env.db.rows["b"]["status"] == "Recording"

	def test_a_finished_session_is_not_reopened_and_nothing_is_queued(self, env, monkeypatch):
		_scheduler(monkeypatch, disabled=False)
		for status in ("Ready", "Stopping", "Analyzing"):
			_row(env, "a", "OPT-A", status=status)

			out = api.stop(session_uuid="a")

			assert out["stopped"] is False
			assert env.db.rows["a"]["status"] == status
		assert env.enqueued == []

	def test_a_session_stopped_between_the_lookup_and_the_lock_is_not_queued_again(self, env, monkeypatch):
		_scheduler(monkeypatch, disabled=False)
		_row(env, "a", "OPT-A")
		real = env.db.get_value
		stopped = []

		def janitor_wins_the_race(*args, **kw):
			if kw.get("for_update") and not stopped:
				env.db.rows["a"]["status"] = "Stopping"
				stopped.append(True)
			return real(*args, **kw)

		monkeypatch.setattr(env.db, "get_value", janitor_wins_the_race)

		out = api.stop(session_uuid="a")

		assert out["stopped"] is False
		assert env.enqueued == []

	def test_another_users_session_cannot_be_stopped_by_naming_its_uuid(self, env, monkeypatch):
		_scheduler(monkeypatch, disabled=False)
		_row(env, "theirs", "OPT-T", user="bob@example.com")

		assert api.stop(session_uuid="theirs") == {"stopped": False, "reason": "no active session"}
		assert env.db.rows["theirs"]["status"] == "Recording"
		assert env.enqueued == []

	def test_with_no_pointer_and_no_row_nothing_is_stopped(self, env):
		assert api.stop() == {"stopped": False, "reason": "no active session"}
		assert api.stop(session_uuid="ghost") == {"stopped": False, "reason": "no active session"}

	def test_stopping_an_expired_session_never_touches_the_session_active_in_another_tab(
		self, env, monkeypatch
	):
		# Tab 1 still shows A (expired); tab 2 started B. Stopping A must leave B recording.
		_scheduler(monkeypatch, disabled=False)
		_row(env, "A", "OPT-A", started_at=1)
		_row(env, "B", "OPT-B", started_at=2)
		env.store.active["alice@example.com"] = "B"
		live_stops = []
		monkeypatch.setattr(api, "_clear_active", lambda user: live_stops.append(user))

		out = api.stop(session_uuid="A")

		assert out["session_uuid"] == "A" and out["expired"] is True
		assert env.db.rows["A"]["status"] == "Stopping"
		assert env.db.rows["B"]["status"] == "Recording"
		assert env.store.active["alice@example.com"] == "B"
		assert live_stops == []
		assert [kw["session_uuid"] for _, kw in env.enqueued] == ["A"]

	def test_the_active_session_is_stopped_the_live_way_even_when_its_uuid_is_passed(self, env, monkeypatch):
		calls = []
		monkeypatch.setattr(api, "_stop_session", lambda user, active: calls.append((user, active)) or ("OPT-1", False))
		env.store.active["alice@example.com"] = "u1"

		out = api.stop(session_uuid="u1")

		assert calls == [("alice@example.com", "u1")]
		assert out["stopped"] is True and "expired" not in out

	def test_the_expired_path_is_rate_limited_before_any_lookup(self, env, monkeypatch):
		order = []
		monkeypatch.setattr(api.ratelimit, "enforce_user_rate_limit", lambda *a, **kw: order.append("limit"))
		real = env.db.get_value
		monkeypatch.setattr(env.db, "get_value", lambda *a, **kw: (order.append("lookup"), real(*a, **kw))[1])
		_row(env)
		_scheduler(monkeypatch, disabled=False)

		api.stop()

		assert order[0] == "limit" and "lookup" in order

	def test_a_rate_limited_expired_stop_does_not_reach_the_database(self, env, monkeypatch):
		def limited(*a, **kw):
			raise RuntimeError("rate limited")

		monkeypatch.setattr(api.ratelimit, "enforce_user_rate_limit", limited)
		_row(env)

		with pytest.raises(RuntimeError):
			api.stop()
		assert env.db.rows["u1"]["status"] == "Recording"


class TestEnqueueAnalyzeInlineCap:
	@pytest.mark.parametrize(
		"conf",
		[{}, {"optimus_inline_analyze_limit": "50"}],
		ids=["default", "string from set-config"],
	)
	def test_oversized_session_is_marked_failed_with_retry_guidance_and_not_analyzed(
		self, env, monkeypatch, conf
	):
		_scheduler(monkeypatch, disabled=True)
		monkeypatch.setattr(api.frappe, "conf", conf, raising=False)
		env.store.recordings = 51
		_row(env, status="Stopping")

		assert api._enqueue_analyze("u1", docname="OPT-1") is True

		assert env.db.rows["u1"]["status"] == "Failed"
		warning = env.db.rows["u1"]["analyzer_warnings"]
		assert "Retry Analyze" in warning
		# The message names the recording count, the limit and the way to fix it.
		assert "51" in warning and "50" in warning and "enable-scheduler" in warning
		assert env.enqueued == []

	@pytest.mark.parametrize("limit", [100, "100"], ids=["int", "string from set-config"])
	def test_site_config_can_raise_the_inline_cap(self, env, monkeypatch, limit):
		frappe = api.frappe

		_scheduler(monkeypatch, disabled=True)
		monkeypatch.setattr(frappe, "conf", {"optimus_inline_analyze_limit": limit}, raising=False)
		env.store.recordings = 51

		assert api._enqueue_analyze("u1", docname="OPT-1") is True

		assert env.enqueued[0][1]["now"] is True
		assert env.enqueued[0][1]["session_uuid"] == "u1"

	def test_inline_analyze_crash_is_swallowed_so_stop_does_not_500(self, env, monkeypatch):
		frappe = api.frappe

		_scheduler(monkeypatch, disabled=True)

		def _boom(*a, **kw):
			raise RuntimeError("analyze blew up")

		monkeypatch.setattr(frappe, "enqueue", _boom, raising=False)

		assert api._enqueue_analyze("u1") is True

	def test_scheduler_probe_failure_falls_back_to_the_async_queue(self, env, monkeypatch):
		import frappe.utils.scheduler as sched

		def _boom():
			raise RuntimeError("redis down")

		monkeypatch.setattr(sched, "is_scheduler_disabled", _boom)

		assert api._enqueue_analyze("u1") is False
		assert env.enqueued[0][1]["now"] is False


class TestStatusEndpoints:
	def test_status_inactive(self, env):
		assert api.status() == {"active": False}

	def test_status_active_returns_meta_fields(self, env):
		env.store.active["alice@example.com"] = "u1"
		env.store.meta["u1"] = {"docname": "OPT-1", "label": "flow", "started_at": "t0", "user": "x"}

		assert api.status() == {
			"active": True,
			"session_uuid": "u1",
			"docname": "OPT-1",
			"label": "flow",
			"started_at": "t0",
		}

	def test_get_active_session_returns_none_or_full_meta(self, env):
		assert api.get_active_session() is None
		env.store.active["alice@example.com"] = "u1"
		env.store.meta["u1"] = {"docname": "OPT-1"}

		assert api.get_active_session() == {"docname": "OPT-1"}


class TestDrainProgress:
	def test_the_endpoint_is_whitelisted(self):
		# The conftest frappe stub makes ``whitelist`` an identity decorator, so the only
		# way to prove the endpoint is exposed is the decorator in the source (the same AST
		# check ``test_api_gate_audit`` uses).
		tree = ast.parse(Path(api.__file__).read_text(encoding="utf-8"))
		fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "drain_progress")

		assert any(
			ast.unparse(dec.func if isinstance(dec, ast.Call) else dec) == "frappe.whitelist"
			for dec in fn.decorator_list
		)

	def test_reports_pending_jobs_and_remaining_window_without_the_grace(self, env, monkeypatch):
		_bg_wait(monkeypatch, 300)
		_row(env, status="Capturing Background Jobs")
		env.store.pending["u1"] = ["a", "b"]
		monkeypatch.setattr(api.time, "time", lambda: 1000.0)
		env.store.meta["u1"] = {"draining_until": 1000.0 + 60 + 120}

		out = api.drain_progress("u1")

		assert out["status"] == "Capturing Background Jobs"
		assert out["pending"] == 2
		assert out["remaining_seconds"] == 120
		assert out["window_seconds"] == 300

	def test_remaining_never_goes_negative_after_the_window_closes(self, env, monkeypatch):
		_bg_wait(monkeypatch, 300)
		_row(env, status="Analyzing")
		env.store.meta["u1"] = {"draining_until": time.time() - 500}

		assert api.drain_progress("u1")["remaining_seconds"] == 0

	def test_garbage_deadline_and_disabled_wait_degrade_to_none(self, env, monkeypatch):
		_bg_wait(monkeypatch, 0)
		_row(env, status="Ready")
		env.store.meta["u1"] = {"draining_until": "not-a-number"}

		out = api.drain_progress("u1")

		assert out["remaining_seconds"] is None
		assert out["window_seconds"] is None
		assert out["pending"] == 0

	def test_permission_gate_runs_before_any_store_read(self, env, monkeypatch):
		def denied(session_uuid):
			raise PermissionError(session_uuid)

		def no_read(*a, **kw):
			raise AssertionError("the store was read before the permission check")

		monkeypatch.setattr(api, "_require_session_permission", denied)
		monkeypatch.setattr(env.db, "get_value", no_read)
		monkeypatch.setattr(env.store, "get_session_meta", no_read, raising=False)
		with pytest.raises(PermissionError):
			api.drain_progress("u1")


class TestRetryAnalyze:
	@pytest.fixture(autouse=True)
	def _roles(self, env, monkeypatch):
		frappe = api.frappe
		from optimus import ai_jobs

		self.roles = ["Optimus User"]
		monkeypatch.setattr(frappe, "get_roles", lambda user=None: self.roles, raising=False)

		def _has_permission(doctype, ptype, name, user=None):
			owner = next((r["owner"] for r in env.db.rows.values() if r["name"] == name), None)
			if "System Manager" in self.roles:
				return True
			return ptype == "read" and owner == user

		def _prepare(docname, session_uuid, *, requested_by):
			row = env.db.rows[session_uuid]
			row.update(status="Stopping", analyzer_warnings=None)
			return True

		def _throw(msg, exc=None, **kw):
			raise (exc or frappe.ValidationError)(msg)

		monkeypatch.setattr(frappe, "has_permission", _has_permission, raising=False)
		monkeypatch.setattr(frappe, "session", types.SimpleNamespace(user="alice@example.com"), raising=False)
		monkeypatch.setattr(ai_jobs, "prepare_analyze_retry", _prepare)
		monkeypatch.setattr(frappe, "throw", _throw, raising=False)
		monkeypatch.setattr(api, "_", lambda m: m)

	def test_requires_a_session_uuid(self, env):
		frappe = api.frappe

		with pytest.raises(frappe.ValidationError, match="session_uuid is required"):
			api.retry_analyze("")

	def test_unknown_session_is_rejected(self, env):
		frappe = api.frappe

		with pytest.raises(frappe.DoesNotExistError, match="No Optimus Session found"):
			api.retry_analyze("missing")

	def test_other_users_failed_session_is_refused(self, env):
		frappe = api.frappe

		_row(env, user="bob@example.com", status="Failed")

		with pytest.raises(frappe.PermissionError):
			api.retry_analyze("u1")

		assert env.db.rows["u1"]["status"] == "Failed"

	def test_system_manager_may_retry_anyones_session(self, env, monkeypatch):
		_scheduler(monkeypatch, disabled=False)
		self.roles = ["System Manager"]
		_row(env, user="bob@example.com", status="Failed")

		assert api.retry_analyze("u1")["retried"] is True

	def test_an_oversized_session_retried_inline_is_failed_not_analyzed(self, env, monkeypatch):
		# retry_analyze must hand the row to the inline cap check, like stop() does.
		_scheduler(monkeypatch, disabled=True)
		env.store.recordings = 51
		_row(env, status="Failed")

		out = api.retry_analyze("u1")

		assert out["ran_inline"] is True and out["status"] == "Failed"
		assert "enable-scheduler" in env.db.rows["u1"]["analyzer_warnings"]
		assert env.enqueued == []

	def test_retry_refused_when_the_session_changed_before_the_reset(self, env, monkeypatch):
		frappe = api.frappe
		from optimus import ai_jobs

		monkeypatch.setattr(ai_jobs, "prepare_analyze_retry", lambda *a, **kw: False)
		_row(env, status="Failed")

		with pytest.raises(frappe.ValidationError, match="changed before Retry Analyze"):
			api.retry_analyze("u1")

		assert env.enqueued == []

	def test_inline_retry_reports_the_final_status(self, env, monkeypatch):
		frappe = api.frappe

		_scheduler(monkeypatch, disabled=True)
		_row(env, status="Failed")

		def _inline(*a, **kw):
			env.db.rows["u1"]["status"] = "Ready"

		monkeypatch.setattr(frappe, "enqueue", _inline, raising=False)

		out = api.retry_analyze("u1")

		assert out["ran_inline"] is True
		assert out["status"] == "Ready"

	def test_pdf_cache_clear_failure_does_not_block_the_retry(self, env, monkeypatch):
		from optimus import pdf_export

		def _boom(uuid):
			raise RuntimeError("fs")

		monkeypatch.setattr(pdf_export, "clear_cached_pdf", _boom)
		_scheduler(monkeypatch, disabled=False)
		_row(env, status="Failed")

		assert api.retry_analyze("u1")["retried"] is True


def test_require_profiler_user_does_not_recurse(monkeypatch):
	"""Regression: _require_profiler_user must not recurse into itself. Calls it
	directly and asserts it returns (within one stack frame)."""
	frappe = api.frappe

	# Stand-in frappe.session and get_roles so we don't need a real site
	monkeypatch.setattr(frappe, "session", types.SimpleNamespace(user="Administrator"), raising=False)
	monkeypatch.setattr(frappe, "get_roles", lambda u: ["Administrator"], raising=False)

	assert api._require_profiler_user() == "Administrator"


def test_require_profiler_user_throws_for_user_without_role(monkeypatch):
	frappe = api.frappe

	monkeypatch.setattr(frappe, "session", types.SimpleNamespace(user="alice@example.com"), raising=False)
	monkeypatch.setattr(frappe, "get_roles", lambda u: ["Sales User"], raising=False)

	with pytest.raises(Exception):
		api._require_profiler_user()
