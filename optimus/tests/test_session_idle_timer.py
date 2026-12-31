# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""A recording session must not expire while one of its requests or jobs is still running.

The real session state and hooks run against a Redis stand-in whose keys expire on a fake clock.
"""

import datetime
import sys
import types

import pytest

from optimus import api, janitor, redis_keys, session, settings
from optimus import hooks_callbacks as hc
from optimus.tests.test_hooks_request_job_flow import env  # noqa: F401  (the shared fake)

frappe = hc.frappe

USER = "alice@example.com"
SID = "s1"
POINTER = redis_keys.session_active(USER)
START = datetime.datetime(2026, 10, 26, 12, 0)


class ClockRedis:
	"""Redis with expiry on a settable clock, read through a request-local cache like RedisWrapper."""

	def __init__(self):
		self.seconds = 0
		self.values = {}
		self.deadlines = {}
		self.commands = []  # what reached the server, in order
		self.before_expire = None

	def _live(self, key):
		if key in self.deadlines and self.seconds >= self.deadlines[key]:
			self.values.pop(key, None)
			del self.deadlines[key]
		return key in self.values

	def make_key(self, key):
		return key

	def set_value(self, key, value, expires_in_sec=None):
		self.commands.append(("set", key))
		self.values[key] = value
		self.deadlines.pop(key, None)
		if expires_in_sec:
			self.deadlines[key] = self.seconds + expires_in_sec
		frappe.local.cache[key] = value

	def get_value(self, key):
		if key in frappe.local.cache:
			return frappe.local.cache[key]
		self.commands.append(("get", key))
		if not self._live(key):
			return None
		frappe.local.cache[key] = self.values[key]
		return self.values[key]

	def delete_value(self, key):
		self.commands.append(("delete", key))
		self.values.pop(key, None)
		self.deadlines.pop(key, None)
		frappe.local.cache.pop(key, None)

	def expire_key(self, key, seconds):
		if self.before_expire:
			self.before_expire()
		self.commands.append(("expire", key))
		if not self._live(key):
			return 0
		self.deadlines[key] = self.seconds + seconds
		return 1

	def sadd(self, key, value):
		self.commands.append(("sadd", key))
		self.values.setdefault(key, set()).add(value)

	def smembers(self, key):
		self.commands.append(("smembers", key))
		return self.values.get(key, set()) if self._live(key) else set()


@pytest.fixture
def world(env, monkeypatch):  # noqa: F811
	"""A user recording session ``s1``, started at second 0."""
	redis = ClockRedis()
	recordings = []
	monkeypatch.setattr(hc, "session", session)
	monkeypatch.setattr(frappe, "cache", redis, raising=False)
	monkeypatch.setattr(frappe, "conf", {}, raising=False)

	def record_forced():
		recordings.append(f"rec-{len(recordings) + 1}")
		frappe.local._recorder = types.SimpleNamespace(uuid=recordings[-1])

	monkeypatch.setattr(hc._capture, "record_forced", record_forced)

	def new_request(user=USER, cmd=None):
		"""Fresh request-local state, as Frappe gives every request and job."""
		frappe.local = types.SimpleNamespace(form_dict={"cmd": cmd} if cmd else {}, response=None, cache={})
		frappe.session.user = user

	new_request()
	redis.set_value(POINTER, SID, expires_in_sec=session.SESSION_TTL_SECONDS)
	session.set_session_meta(SID, {"user": USER, "docname": "OS-1", "capture_python_tree": False})
	return types.SimpleNamespace(redis=redis, new_request=new_request, errors=env.errors)


def _begin(world, after_quiet=0, **request):
	world.redis.seconds += after_quiet
	world.new_request(**request)
	hc.before_request()


def _finish(world, took=0):
	world.redis.seconds += took
	hc.after_request()


def _pointer(world):
	world.new_request()
	return session.get_active_session_for(USER)


def _recordings():
	return session.get_recordings(SID)


def test_a_long_request_after_a_quiet_spell_keeps_the_session(world):
	_begin(world, after_quiet=9 * 60)
	_finish(world, took=90)

	assert _pointer(world) == SID
	_begin(world, after_quiet=1)
	_finish(world)
	assert len(_recordings()) == 2


def test_the_janitor_leaves_a_session_alone_while_its_request_runs(world, monkeypatch):
	claimed = []
	row = {"name": "OS-1", "session_uuid": SID, "user": USER}
	# Another test reloads the janitor against stub modules and leaves them on it.
	monkeypatch.setattr(janitor, "session", session)
	monkeypatch.setattr(janitor.frappe, "db", types.SimpleNamespace(get_all=lambda *a, **kw: [row]), raising=False)
	monkeypatch.setattr(janitor, "now_datetime", lambda: START)
	monkeypatch.setattr(janitor, "add_to_date", lambda value, **kw: value + datetime.timedelta(**kw))
	monkeypatch.setattr(api, "claim_for_stop", claimed.append)

	_begin(world, after_quiet=9 * 60)
	world.redis.seconds += 2 * 60  # the row is now 11 minutes old
	world.new_request(user="Administrator")
	janitor._sweep_stale_recording()

	assert claimed == []


def test_the_pill_says_recording_while_the_request_runs(world, monkeypatch):
	monkeypatch.setattr(api, "_require_profiler_user", lambda: USER)
	row = {"name": "OS-1", "session_uuid": SID, "status": "Recording", "started_at": START}
	monkeypatch.setattr(api.frappe, "get_all", lambda *a, **kw: [row], raising=False)
	monkeypatch.setattr(api, "get_datetime", lambda value: value)
	monkeypatch.setattr(api, "now_datetime", lambda: START + datetime.timedelta(minutes=11))
	monkeypatch.setattr(api, "add_to_date", lambda value, **kw: value + datetime.timedelta(**kw))

	_begin(world, after_quiet=9 * 60)
	world.redis.seconds += 2 * 60
	world.new_request()

	assert api.pill_state(session_uuid=SID)["phase"] == "recording"


def test_a_long_background_job_after_a_quiet_spell_keeps_the_session(world, monkeypatch):
	job = types.ModuleType("rq")
	job.get_current_job = lambda: None
	monkeypatch.setitem(sys.modules, "rq", job)
	world.redis.seconds += 9 * 60
	world.new_request()

	hc.before_job(method="app.tasks.sync", kwargs={"_profiler_session_id": SID})
	world.redis.seconds += 90

	assert _pointer(world) == SID


def test_a_request_with_the_standalone_recorder_running_also_keeps_the_session(world):
	world.redis.seconds += 9 * 60
	world.new_request()
	frappe.local._recorder = types.SimpleNamespace(uuid="desk-recorder")

	hc.before_request()
	world.redis.seconds += 90

	assert _pointer(world) == SID


def test_the_renewed_timer_is_the_session_owners_whoever_is_current(world):
	world.redis.seconds += 9 * 60
	world.new_request(user="Administrator")

	hc._renew_idle_timer(SID)
	world.redis.seconds += 90

	assert _pointer(world) == SID
	assert not [key for _, key in world.redis.commands if key == redis_keys.session_active("Administrator")]


def test_a_session_whose_metadata_is_gone_is_left_alone(world):
	world.new_request()
	del world.redis.commands[:]

	hc._renew_idle_timer("finished")

	assert world.redis.commands == [("get", redis_keys.session_meta("finished"))]
	assert world.errors == []


def test_a_stop_that_removes_the_pointer_first_is_not_undone(world):
	def stop():
		world.redis.before_expire = None
		world.redis.delete_value(POINTER)

	world.redis.before_expire = stop

	_begin(world)

	assert ("expire", POINTER) in world.redis.commands
	assert _pointer(world) is None


def test_a_job_recorded_after_stop_does_not_bring_the_pointer_back(world):
	world.redis.delete_value(POINTER)
	session.set_session_meta(SID, {"user": USER, "draining_until": 1e12, "capture_python_tree": False})
	world.new_request()

	hc.before_job(method="app.tasks.sync", kwargs={"_profiler_session_id": SID})

	assert frappe.local.optimus_session_id == SID
	assert _pointer(world) is None


def test_a_session_at_its_recording_cap_still_expires_under_traffic(world):
	frappe.conf["optimus_max_recordings_per_session"] = 1
	for _ in range(2):  # the second one is refused, which flags the cap
		_begin(world, after_quiet=1)
		_finish(world)

	for _ in range(3):
		_begin(world, after_quiet=4 * 60)
		_finish(world)

	assert _pointer(world) is None


@pytest.mark.parametrize(
	"request_args,enabled,skipped",
	[
		({"user": "bob@example.com"}, True, []),
		({"cmd": "optimus.api.pill_state"}, True, []),
		({}, False, []),
		({}, True, [USER]),
	],
	ids=["no-session", "optimus-own-call", "profiler-off", "skipped-user"],
)
def test_a_request_that_is_not_recorded_only_reads_the_pointer(world, monkeypatch, request_args, enabled, skipped):
	monkeypatch.setattr(settings, "is_enabled", lambda: enabled)
	monkeypatch.setattr(
		settings, "get_config", lambda: types.SimpleNamespace(skip_users=skipped, skip_request_paths=[])
	)
	world.new_request(**request_args)
	del world.redis.commands[:]

	hc.before_request()

	assert world.redis.commands == [("get", redis_keys.session_active(request_args.get("user", USER)))]


def test_a_recorded_request_pays_one_extra_redis_call_as_it_starts(world):
	world.new_request()
	del world.redis.commands[:]

	hc.before_request()

	assert world.redis.commands == [
		("get", POINTER),
		("get", redis_keys.session_meta(SID)),
		("expire", POINTER),
	]


def test_a_failed_renewal_still_records_the_request(world):
	def down():
		raise TimeoutError("redis is slow")

	world.redis.before_expire = down

	_begin(world)

	assert frappe.local._recorder.uuid == "rec-1"
	assert world.errors == ["optimus renew session idle timer"]
