# optimus/infra_capture.py
# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Server-side infra capture primitives.

Balanced-tier metric set (~0.8ms per snapshot). Called from
hooks_callbacks before/after each recorded request/job; the diff is stored
under ``profiler:infra:<recording_uuid>`` and read by the infra_pressure
analyzer. Best-effort (a broken source degrades to None, never raises); no
background threads; no capture state persists past force_stop.
"""

import os

import frappe

from optimus import safe_call

# Counter-style metrics diff() subtracts start from end to produce deltas.
# Everything else is a gauge that passes through as the end value.
_COUNTER_KEYS = {
    "db_slow_queries_total",
}

_EXPECTED_KEYS = (
    "worker_rss_bytes",
    "worker_vms_bytes",
    "sys_cpu_percent",
    "sys_mem_available_bytes",
    "sys_mem_total_bytes",
    "sys_swap_used_bytes",
    "sys_load_avg_1min",
    "db_threads_connected",
    "db_threads_running",
    "db_max_connections",
    "db_slow_queries_total",
    "redis_instantaneous_ops_per_sec",
    "rq_queue_default",
    "rq_queue_short",
    "rq_queue_long",
)

# psutil.cpu_percent(interval=None) returns 0.0 on first call because it
# has no baseline to diff against. Prime it once per worker the first
# time snapshot() runs so subsequent calls return real values.
_cpu_primed = False

# The queue depth is read inside a recorded request, so a hung queue Redis may not hold it.
_QUEUE_TIMEOUTS = {"socket_timeout": 0.5, "socket_connect_timeout": 0.5}
_SENTINEL_SETTINGS = (
	"redis_queue_master_service",
	"redis_queue_sentinel_username",
	"redis_queue_sentinel_password",
	"redis_queue_master_username",
	"redis_queue_master_password",
)
_queue_clients: dict = {}


def snapshot() -> dict:
    """Point-in-time dict of all Balanced-tier infra metrics (~0.8ms). Every key
    in ``_EXPECTED_KEYS`` is present; failed sources yield None."""
    out = {k: None for k in _EXPECTED_KEYS}
    try:
        _read_process(out)
    except Exception:
        frappe.log_error(title="optimus infra_capture process")
    try:
        _read_system(out)
    except Exception:
        frappe.log_error(title="optimus infra_capture system")
    try:
        _read_loadavg(out)
    except Exception:
        frappe.log_error(title="optimus infra_capture loadavg")
    try:
        _read_db(out)
    except Exception:
        frappe.log_error(title="optimus infra_capture db")
    try:
        _read_redis(out)
    except Exception:
        frappe.log_error(title="optimus infra_capture redis")
    try:
        _read_rq(out)
    except Exception:
        frappe.log_error(title="optimus infra_capture rq")
    return out


def diff(start: dict, end: dict) -> dict:
    """Compute per-action metrics from two snapshots. ``_COUNTER_KEYS`` are
    subtracted (start from end); everything else passes through as the end
    value. Negative deltas clamp to 0."""
    out = {}
    for key in _EXPECTED_KEYS:
        end_val = end.get(key) if end else None
        if key in _COUNTER_KEYS:
            start_val = start.get(key) if start else None
            if end_val is None or start_val is None:
                out[key] = None
            else:
                delta = end_val - start_val
                out[key] = delta if delta >= 0 else 0
        else:
            out[key] = end_val
    return out


def _force_stop_inflight(local_proxy) -> None:
    """Clear any ``frappe.local.optimus_infra_start`` so a killed session's start
    snapshot can't leak into the next session on the same worker. Idempotent."""
    for attr in ("optimus_infra_start",):
        if hasattr(local_proxy, attr):
            try:
                delattr(local_proxy, attr)
            except AttributeError:
                pass


# ---------------------------------------------------------------------------
# Source readers
# ---------------------------------------------------------------------------


def _read_process(out: dict) -> None:
    import psutil

    proc = psutil.Process(os.getpid())
    mem = proc.memory_info()
    out["worker_rss_bytes"] = int(mem.rss)
    out["worker_vms_bytes"] = int(mem.vms)


def _read_system(out: dict) -> None:
    global _cpu_primed
    import psutil

    if not _cpu_primed:
        try:
            psutil.cpu_percent(interval=None)
        finally:
            _cpu_primed = True
    out["sys_cpu_percent"] = float(psutil.cpu_percent(interval=None))

    vm = psutil.virtual_memory()
    out["sys_mem_available_bytes"] = int(vm.available)
    out["sys_mem_total_bytes"] = int(vm.total)

    swap = psutil.swap_memory()
    out["sys_swap_used_bytes"] = int(swap.used)


def _read_loadavg(out: dict) -> None:
    try:
        load = os.getloadavg()
        out["sys_load_avg_1min"] = float(load[0])
    except (AttributeError, OSError):
        # Windows lacks getloadavg; OSError can happen in containers
        # without /proc/loadavg.
        out["sys_load_avg_1min"] = None


def _read_db(out: dict) -> None:
    """DB connection / load counters, via the dialect adapter (portable across
    MariaDB / Postgres). The adapter runs inside this ``optimus/`` call path so
    ``is_profiler_own_query`` keeps its query out of findings."""
    from optimus.dbdialect import get_dialect

    snap = get_dialect().infra_snapshot()
    out["db_threads_connected"] = snap.threads_connected
    out["db_threads_running"] = snap.threads_running
    out["db_slow_queries_total"] = snap.slow_queries
    out["db_max_connections"] = snap.max_connections


def _read_redis(out: dict) -> None:
    # frappe.cache IS a redis.Redis subclass (RedisWrapper at
    # frappe/utils/redis_wrapper.py:38). There is no `.redis` child
    # attribute call info() directly on frappe.cache. An earlier
    # v0.5.0 version used `getattr(frappe.cache, "redis", None)` which
    # silently returned None in production (tests masked the bug
    # because the FakeCache mock matched the broken code exactly).
    info = frappe.cache.info("stats") or {}
    ops = info.get("instantaneous_ops_per_sec")
    if ops is not None:
        out["redis_instantaneous_ops_per_sec"] = int(ops)


def _queue_client():
	"""This process's own client of the queue Redis, with short timeouts and no retry. Frappe's
	shared one (``get_redis_conn``) has no timeout, not even on the ping that makes it; the
	settings and the login here are the ones it uses."""
	from redis import Redis

	conf = frappe.conf
	username = password = None
	if conf.get("use_rq_auth"):
		from frappe.utils import get_bench_id

		username, password = conf.get("rq_username") or get_bench_id(), conf.get("rq_password")
	elif os.environ.get("RQ_ADMIN_PASWORD"):
		username, password = "default", os.environ["RQ_ADMIN_PASWORD"]
	sentinel = conf.get("redis_queue_sentinel_enabled")
	where = conf.get("redis_queue_sentinels" if sentinel else "redis_queue")
	key = (bool(sentinel), str(where), username, password)
	if sentinel:
		key += tuple(str(conf.get(name)) for name in _SENTINEL_SETTINGS)
	client = _queue_clients.get(key)
	if client is None:
		client = _queue_clients[key] = (
			_sentinel_master(conf, username, password) if sentinel
			else Redis.from_url(where, username=username, password=password, **_url_timeouts(where))
		)
	return client


def _url_timeouts(url) -> dict:
	"""The limits for ``url``. redis-py before 5 takes no connect timeout for a unix socket,
	where ``socket_timeout`` covers the connect too."""
	if str(url).lower().startswith("unix://"):
		return {"socket_timeout": _QUEUE_TIMEOUTS["socket_timeout"]}
	return _QUEUE_TIMEOUTS


def _sentinel_master(conf, username, password):
	"""The queue's master behind Redis Sentinel, under the same limits."""
	from redis.backoff import NoBackoff
	from redis.retry import Retry
	from redis.sentinel import Sentinel

	sentinel_kwargs = {**_QUEUE_TIMEOUTS, "retry": Retry(NoBackoff(), 0)}
	for name in ("username", "password"):
		if conf.get(f"redis_queue_sentinel_{name}"):
			sentinel_kwargs[name] = conf.get(f"redis_queue_sentinel_{name}")
	sentinel = Sentinel(
		[tuple(node.split(":")) for node in conf.get("redis_queue_sentinels", [])],
		sentinel_kwargs=sentinel_kwargs,
		username=conf.get("redis_queue_master_username", username),
		password=conf.get("redis_queue_master_password", password),
		**_QUEUE_TIMEOUTS,
	)
	return sentinel.master_for(conf.get("redis_queue_master_service"))


def _read_rq(out: dict) -> None:
	"""Queue depths from the queue Redis, under this bench's queue names, over
	``_queue_client``: the first failure or timeout gives up.
	"""
	from frappe.utils import background_jobs
	from rq import Queue

	def _read() -> None:
		connection = _queue_client()
		for name in ("default", "short", "long"):
			queue = Queue(background_jobs.generate_qname(name), connection=connection)
			out[f"rq_queue_{name}"] = int(queue.count)

	def _report(error_type: str) -> None:
		safe_call.log_error_line(
			f"optimus: could not read the background queue depth ({error_type})", dedupe_seconds=3600
		)

	safe_call.best_effort(_read, None, on_error=_report)
