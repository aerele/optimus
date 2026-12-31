# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""A waiting analysis must let its worker run every other job, whatever the worker's queue order.

One worker is modelled the way RQ works: it takes the first job of the first queue, in its own
order, that has one, and runs one job at a time on a virtual clock. A new job goes to the end of
its queue. With multi-queue consumption, bench starts long workers as ``long,default,short``; a plain
``bench worker`` serves ``short,default,long``.
"""

import itertools
import sys
from types import ModuleType, SimpleNamespace

import frappe
import pytest

from optimus import analyze

ORDERS = ("long,default,short", "short,default,long", "default,long,short", "long,short,default", "long")
WAIT = 61  # not a multiple of the pause, so an overshoot shows


class Bench:
	def __init__(self, order):
		self.order = order.split(",")
		self.queues = {name: [] for name in self.order}
		self.now = 1000.0
		self.ids = itertools.count()
		self.pending = set()
		self.active = set()
		self.arrivals = []
		self.started = {}
		self.analyzed = []
		self.holds = []
		self.holder = None
		self.queue_full = False
		self.current = None

	def put(self, queue, name, duration=1.0, pending=False):
		job_id = f"site::{name}"
		self.queues[queue].append((job_id, lambda: self._work(job_id, name, duration)))
		self.active.add(job_id)
		if pending:
			self.pending.add(job_id)

	def _work(self, job_id, name, duration):
		self.started[name] = self.now
		self.sleep(duration)
		self.active.discard(job_id)

	def enqueue(self, method, queue="default", job_id=None, timeout=None, **kwargs):
		if self.queue_full:
			raise RuntimeError("Queue Overloaded")
		target = getattr(analyze, method.rsplit(".", 1)[-1])
		self.queues[queue].append((f"site::{job_id or next(self.ids)}", lambda: self._analyze(target, kwargs)))
		return SimpleNamespace(id=job_id)

	def _analyze(self, target, kwargs):
		before = self.now
		target(**kwargs)
		self.holds.append(self.now - before)

	def sleep(self, seconds):
		self.now += seconds
		while self.arrivals and self.arrivals[0][0] <= self.now:
			self.arrivals.pop(0)[1]()

	def at(self, delay, action):
		self.arrivals.append((self.now + delay, action))
		self.arrivals.sort(key=lambda item: item[0])

	def run(self, limit=2000):
		for _ in range(limit):
			queue = next((name for name in self.order if self.queues[name]), None)
			if queue:
				self.current = queue
				self.queues[queue].pop(0)[1]()
			elif self.arrivals:
				self.sleep(self.arrivals[0][0] - self.now)
			else:
				return
		raise AssertionError("the worker never became idle")


@pytest.fixture
def make_bench(monkeypatch):
	def make(order):
		bench = Bench(order)

		def acquire_flag(uuid):
			if bench.holder in (None, uuid):
				bench.holder = uuid
			return bench.holder == uuid

		monkeypatch.setattr(frappe, "enqueue", bench.enqueue, raising=False)
		monkeypatch.setattr(frappe, "log_error", lambda *a, **k: None, raising=False)
		monkeypatch.setattr(frappe, "local", SimpleNamespace(), raising=False)
		monkeypatch.setattr(frappe, "conf", {}, raising=False)
		monkeypatch.setattr(frappe, "db", SimpleNamespace(
			get_value=lambda dt, name, field=None, *a, **k: "PS" if field == "name" else "Stopping",
			set_value=lambda *a, **k: None,
		), raising=False)
		monkeypatch.setattr(analyze, "time", SimpleNamespace(
			time=lambda: bench.now, monotonic=lambda: bench.now, sleep=bench.sleep,
		))
		monkeypatch.setattr(analyze, "is_scheduler_disabled", lambda: False)
		monkeypatch.setattr(analyze, "safe_commit", lambda: None)
		monkeypatch.setattr(analyze, "_apply_nice", lambda: None)
		monkeypatch.setattr(analyze, "_publish_progress", lambda *a, **k: None)
		monkeypatch.setattr(analyze, "_take_singleflight", acquire_flag)
		monkeypatch.setattr(analyze, "_read_singleflight_holder", lambda: bench.holder)
		monkeypatch.setattr(analyze, "_touch_singleflight", lambda uuid: bench.holder == uuid)

		def release(uuid):
			if bench.holder == uuid:
				bench.holder = None

		monkeypatch.setattr(analyze, "_release_singleflight", release)
		monkeypatch.setattr(analyze, "_begin_analysis", lambda docname: bench.analyzed.append(
			(bench.now, bench.current)
		))
		monkeypatch.setattr(analyze.session, "get_pending_jobs", lambda uuid: set(bench.pending))
		monkeypatch.setattr(analyze.session, "clear_pending_job", lambda uuid, job: bench.pending.discard(job))
		monkeypatch.setattr(analyze, "_job_in_flight", lambda uuid, job, status=None: job in bench.active)
		monkeypatch.setattr(analyze, "_capture_job_terminal_status", lambda *a: None)
		monkeypatch.setattr(analyze, "_finalize_pending_statuses", lambda *a: None)
		monkeypatch.setattr("optimus.settings.get_config", lambda: SimpleNamespace(background_job_wait_seconds=WAIT))
		monkeypatch.setattr(analyze, "_worker_queues", lambda: list(bench.order), raising=False)
		monkeypatch.setattr(
			analyze, "_queued_job_ids", lambda queue: [job[0] for job in bench.queues[queue]], raising=False
		)
		return bench

	return make


CASES = [(order, queue) for order in ORDERS for queue in order.split(",")]


@pytest.mark.parametrize(("order", "queue"), CASES)
def test_the_jobs_an_analysis_waits_for_run_before_it(make_bench, order, queue):
	bench = make_bench(order)
	start = bench.now
	bench.enqueue("optimus.analyze.run", queue="long", session_uuid="S")
	for name in ("P1", "P2", "P3"):
		bench.put(queue, name, pending=True)
	bench.run()

	assert set(bench.started) == {"P1", "P2", "P3"}
	assert len(bench.analyzed) == 1
	assert max(bench.started.values()) < bench.analyzed[0][0]
	assert bench.analyzed[0][0] - start < 5  # three one-second jobs, no idle waiting between them


def test_work_on_two_later_queues_costs_one_parking(make_bench):
	bench = make_bench("long,default,short")
	bench.enqueue("optimus.analyze.run", queue="long", session_uuid="S")
	bench.put("default", "P1", pending=True)
	bench.put("short", "P2", pending=True)
	bench.run()
	assert len(bench.holds) == 3  # the first try, the parked job and the analysis


@pytest.mark.parametrize(("order", "queue"), CASES)
@pytest.mark.parametrize("reason", ["pending job", "single-flight"])
def test_an_unrelated_job_waits_at_most_one_poll(make_bench, order, queue, reason):
	bench = make_bench(order)
	if reason == "pending job":
		bench.pending.add("never-runs")
		bench.active.add("never-runs")
	else:
		bench.holder = "OTHER"
		bench.at(40, lambda: setattr(bench, "holder", None))
	bench.enqueue("optimus.analyze.run", queue="long", session_uuid="S")
	arrived = bench.now + 7.3
	bench.at(7.3, lambda: bench.put(queue, "U"))
	bench.run()

	assert bench.started["U"] - arrived <= 0.5
	assert len(bench.analyzed) == 1


@pytest.mark.parametrize("order", ORDERS)
def test_the_wait_still_ends_at_its_deadline(make_bench, order):
	bench = make_bench(order)
	start = bench.now
	bench.pending.add("never-runs")
	bench.active.add("never-runs")
	bench.enqueue("optimus.analyze.run", queue="long", session_uuid="S")
	bench.run()
	assert [when - start for when, _ in bench.analyzed] == [WAIT]


@pytest.mark.parametrize("order", ORDERS)
def test_two_waiting_analyses_do_not_chase_each_other(make_bench, order):
	"""Neither cuts the other's pause short."""
	bench = make_bench(order)
	bench.pending.add("never-runs")
	bench.active.add("never-runs")
	for uuid in ("A", "B"):
		bench.enqueue("optimus.analyze.run", queue="long", session_uuid=uuid)
	bench.run()
	assert len(bench.analyzed) == 2
	assert len(bench.holds) <= WAIT / analyze._BG_WAIT_THROTTLE_SECONDS + 4


def test_a_waiting_analysis_lets_a_parked_one_have_its_turn(make_bench):
	bench = make_bench("long,default,short")
	bench.holder = "B-waits-for-this"
	bench.enqueue("optimus.analyze.return_to_run_queue", queue="default", job_id=f"{analyze._WAITING_JOB_ID}a", session_uuid="A")
	bench.enqueue("optimus.analyze.run", queue="long", session_uuid="B")
	bench.queues["long"].pop(0)[1]()
	assert bench.holds == [analyze._SINGLEFLIGHT_THROTTLE_SECONDS]
	assert [len(bench.queues[name]) for name in ("long", "default")] == [0, 2]


@pytest.mark.parametrize("order", ORDERS)
def test_the_heavy_phase_always_runs_from_the_long_queue(make_bench, order):
	"""A shared queue can also have a short-job worker, which must not be held by the analysis."""
	bench = make_bench(order)
	last = bench.order[-1]
	bench.enqueue("optimus.analyze.run", queue="long", session_uuid="S")
	bench.put(last, "P1", pending=True)
	bench.run()
	assert [queue for _, queue in bench.analyzed] == ["long"]


def test_a_parked_analysis_runs_in_place_when_the_long_queue_refuses_it(make_bench):
	bench = make_bench("long,default,short")
	bench.queue_full = True
	analyze.return_to_run_queue(session_uuid="S")
	assert len(bench.analyzed) == 1


def test_an_unknown_worker_keeps_the_long_queue_and_the_pause(make_bench, monkeypatch):
	bench = make_bench("long,default,short")

	def unknown():
		raise ConnectionError("redis down")

	monkeypatch.setattr(analyze, "_worker_queues", unknown)
	bench.put("default", "U")
	bench.holder = "OTHER"
	assert analyze._acquire_singleflight("S", "PS", None) is False
	assert bench.now == 1000.0 + analyze._SINGLEFLIGHT_THROTTLE_SECONDS
	assert len(bench.queues["long"]) == 1


def test_the_worker_queues_and_their_jobs_are_read_from_rq(monkeypatch):
	"""RQ is replaced by the few names used, so this also runs where RQ is not installed."""

	class Connection:
		def hget(self, key, field):
			return {("rq:worker:w1", "queues"): b"bench-1:long,bench-1:default"}[key, field]

	class Queue:
		def __init__(self, name, connection):
			self.name = name

		def get_job_ids(self):
			return {"bench-1:default": ["site::a", "site::b"]}[self.name]

	job = SimpleNamespace(connection=Connection(), worker_name="w1")
	rq = ModuleType("rq")
	rq.Queue = Queue
	rq.Worker = SimpleNamespace(redis_worker_namespace_prefix="rq:worker:")
	rq.get_current_job = lambda: job
	rq_utils = ModuleType("rq.utils")
	rq_utils.as_text = bytes.decode
	monkeypatch.setitem(sys.modules, "rq", rq)
	monkeypatch.setitem(sys.modules, "rq.utils", rq_utils)
	monkeypatch.setattr("frappe.utils.background_jobs.generate_qname", lambda queue: f"bench-1:{queue}", raising=False)
	assert analyze._worker_queues() == ["long", "default"]
	assert analyze._queued_job_ids("default") == ["site::a", "site::b"]
