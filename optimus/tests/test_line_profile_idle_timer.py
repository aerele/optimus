# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""The idle timer of a line profiling run counts from the end of the last traced request or job.

The real hooks run against a Redis stand-in whose keys expire on a fake clock.
"""

import pickle
import types

import frappe
import pytest

from optimus import redis_keys
from optimus.line_profile import capture as cap
from optimus.line_profile import hooks as lp_hooks

USER = "alice@example.com"
RUN = "run-1"
IDLE = cap.SESSION_TTL_SECONDS
kinds = pytest.mark.parametrize("kind", ["request", "job"])


class FakeProfiler:
	def enable_by_count(self):
		pass

	def disable_by_count(self):
		pass

	def get_stats(self):
		return types.SimpleNamespace(timings={}, unit=1e-6)


class ClockRedis:
	"""Prefixed keys, pickled values, expiry on a settable clock."""

	def __init__(self):
		self.seconds = 0
		self.values = {}
		self.deadlines = {}
		self.commands = []  # what reached the server, in order
		self.down = False

	def make_key(self, key):
		return f"site|{key}".encode()

	def raw(self, key):
		if key in self.deadlines and self.seconds >= self.deadlines[key]:
			self.values.pop(key, None)
			del self.deadlines[key]
		return self.values.get(key)

	def store(self, run_uuid, user=USER, protocol=4):
		key = self.make_key(redis_keys.lp_active(user))
		self.values[key] = pickle.dumps(run_uuid, protocol=protocol)
		self.deadlines[key] = self.seconds + IDLE

	def remove(self, user=USER):
		key = self.make_key(redis_keys.lp_active(user))
		self.values.pop(key, None)
		self.deadlines.pop(key, None)

	def seconds_left(self, user=USER):
		key = self.make_key(redis_keys.lp_active(user))
		return self.deadlines[key] - self.seconds if self.raw(key) else None

	def get_value(self, key):
		self.commands.append("get")
		raw = self.raw(self.make_key(key))
		return pickle.loads(raw) if raw else None

	def expire_key(self, key, ttl):
		self.commands.append("expire")
		if self.raw(self.make_key(key)):
			self.deadlines[self.make_key(key)] = self.seconds + ttl

	def eval(self, script, numkeys, key, ttl, *expected):
		"""``_RENEW_OWN_RUN``; the script itself runs in tests_integration."""
		assert script == cap._RENEW_OWN_RUN and numkeys == 1
		self.commands.append("eval")
		if self.down:
			raise ConnectionError("synthetic Redis failure")
		if self.raw(key) not in expected:
			return 0
		self.deadlines[key] = self.seconds + ttl
		return 1


@pytest.fixture
def redis(monkeypatch):
	"""A user whose line profiling run started at second 0."""
	redis = ClockRedis()
	redis.logged = []
	monkeypatch.setattr(frappe, "cache", redis, raising=False)
	monkeypatch.setattr(frappe, "local", types.SimpleNamespace(cache={}), raising=False)
	monkeypatch.setattr(frappe, "session", types.SimpleNamespace(user=USER), raising=False)
	monkeypatch.setattr(frappe, "conf", {"optimus_phase2_overhead_budget_seconds": 0}, raising=False)
	monkeypatch.setattr(cap, "make_profiler", lambda run: FakeProfiler())
	monkeypatch.setattr(cap, "flush_samples", lambda run, samples: None)
	monkeypatch.setattr(lp_hooks.hooks_callbacks, "_should_skip_request", lambda: False, raising=False)
	monkeypatch.setattr(lp_hooks, "_log_capture_failure", lambda title, exc: redis.logged.append(title))
	redis.store(RUN)
	yield redis
	if getattr(frappe.local, "_lp_profiler", None) is not None:
		cap.decr_active_profilers()


def _begin(kind, user=USER):
	"""Start a request or job with fresh request-local state, as Frappe does. Return whether it is traced."""
	frappe.local = types.SimpleNamespace(cache={})
	frappe.session.user = user
	if kind == "request":
		lp_hooks.before_request_line_profile()
	else:
		lp_hooks.before_job_line_profile(kwargs={"_lp_session_id": RUN})
	return getattr(frappe.local, "_lp_profiler", None) is not None


def _end(kind):
	if kind == "request":
		lp_hooks.after_request_line_profile()
	else:
		lp_hooks.after_job_line_profile()


@kinds
def test_quiet_minutes_after_a_long_run_do_not_end_the_profiling(redis, kind):
	assert _begin(kind)
	redis.seconds += 9 * 60
	_end(kind)
	redis.seconds += 2 * 60

	assert _begin(kind)
	_end(kind)


@kinds
def test_a_long_run_after_quiet_minutes_does_not_end_the_profiling(redis, kind):
	redis.seconds += 9 * 60
	assert _begin(kind)
	redis.seconds += 90
	_end(kind)

	assert _begin(kind)
	_end(kind)


@kinds
def test_a_run_longer_than_the_timer_still_ends_the_profiling(redis, kind):
	_begin(kind)
	redis.seconds += IDLE
	_end(kind)

	assert redis.seconds_left() is None
	assert not _begin(kind)


@kinds
def test_a_run_stopped_meanwhile_is_not_brought_back(redis, kind):
	_begin(kind)
	redis.remove()
	_end(kind)

	assert redis.seconds_left() is None


@kinds
def test_a_newer_run_is_not_extended_by_a_request_of_the_old_one(redis, kind):
	_begin(kind)
	redis.store("run-2")
	redis.seconds += 60
	_end(kind)

	assert redis.seconds_left() == IDLE - 60


@kinds
def test_the_timer_restarted_is_the_run_owners_when_the_code_switched_user(redis, kind):
	redis.store("run-of-admin", user="Administrator")
	_begin(kind)
	redis.seconds += 60
	frappe.session.user = "Administrator"
	_end(kind)

	assert redis.seconds_left() == IDLE
	assert redis.seconds_left("Administrator") == IDLE - 60


@pytest.mark.parametrize("protocol", [4, 5])
def test_the_pointer_is_recognised_in_either_frappe_format(redis, protocol):
	redis.store(RUN, protocol=protocol)
	redis.seconds += 60

	cap.renew_own_run(RUN, USER)

	assert redis.seconds_left() == IDLE


@kinds
def test_a_failure_to_store_the_samples_still_restarts_the_timer(redis, monkeypatch, kind):
	def full(run, samples):
		raise cap.CaptureInputError("limit")

	monkeypatch.setattr(cap, "flush_samples", full)
	monkeypatch.setattr(cap, "mark_capture_incomplete", lambda run: None)
	_begin(kind)
	redis.seconds += 60
	_end(kind)

	assert len(redis.logged) == 1
	assert redis.seconds_left() == IDLE


@kinds
def test_a_failed_renewal_at_the_end_is_logged_and_not_raised(redis, kind):
	_begin(kind)
	redis.down = True
	_end(kind)

	assert redis.logged == ["line profiling active key renewal failed"]


@kinds
def test_a_traced_run_pays_one_redis_call_for_the_renewal_at_its_end(redis, kind):
	_begin(kind)
	del redis.commands[:]
	_end(kind)

	assert redis.commands == ["eval"]


@kinds
def test_a_user_who_is_not_profiling_pays_nothing_at_the_end(redis, kind):
	assert not _begin(kind, user="bob@example.com")
	del redis.commands[:]
	_end(kind)

	assert redis.commands == []
