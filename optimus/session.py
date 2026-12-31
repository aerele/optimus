# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Redis state for the profiler session lifecycle (pure state management: no
business logic, DocType I/O or recorder coupling). Key shapes:

    profiler:active:<user_email>          → string session_uuid, with TTL
    profiler:session:<uuid>:meta          → hash {started_at, user, label}
    profiler:session:<uuid>:recordings    → set of recording UUIDs

The active key's TTL matches the recorder's auto-disable so a forgotten Stop
can't record forever. The meta and recordings keys have no TTL; they live
until the analyze pipeline finalizes the session and deletes them.
"""

import hashlib
import hmac
import json
import pickle
import time

import frappe

from optimus.timing import JOB_KEYS_TTL_SECONDS, SESSION_TTL_SECONDS

# Hard cap on the number of recordings registered against a single session.
# Prevents pathological flows from filling Redis. Configurable per site
# via site_config.json: optimus_max_recordings_per_session
MAX_RECORDINGS_PER_SESSION = 200

# Phase K hardening: every pickled pyinstrument tree we stash in
# Redis is preceded by a 32-byte HMAC-SHA256 signature computed with
# the site's encryption_key. ``unsign_blob`` rejects any blob whose
# signature doesn't match - so a Redis-poisoning attacker can't slip
# a malicious pickle in and trigger a deserialization RCE.
_SIG_LEN = 32  # SHA-256 digest size in bytes.

# v0.12.14: a 1-byte scheme version marker is inserted between the
# HMAC and the payload at sign time, so future signing-scheme bumps
# (HMAC-SHA512, AES-SIV, key-rotation tag, …) have an extension point
# without breaking blobs in flight. The version byte is COVERED BY
# THE HMAC tampering with it is detected. Backward compatibility on
# read is automatic: if the post-signature body's first byte is the
# current version marker, strip it; otherwise the body is a legacy
# pre-v0.12.14 payload. Pickle never uses ``\x01`` as a leading
# opcode (protocols 2-5 start with ``\x80``; protocol 0 with printable
# ASCII opcodes), so the marker can't collide with a legacy pickle
# payload's first byte.
_HMAC_SCHEME_V1 = 0x01


def _has_stable_hmac_secret() -> bool:
	"""True only when ``frappe.conf.encryption_key`` is set, the only secret
	guaranteed identical across HTTP / RQ / analyze workers on a site. When
	False, callers skip signing (and accept unsigned blobs on read): the
	per-process random fallback would produce blobs no other process can verify,
	silently breaking the recorder → analyze handoff.
	"""
	try:
		return bool(frappe.conf and frappe.conf.get("encryption_key"))
	except Exception:
		return False


def _hmac_secret() -> bytes:
	"""Site-local secret for blob signing: ``encryption_key`` if available, else
	a process-local random key in test environments (signed blobs then valid
	only within the current process). Callers needing a cross-process round-trip
	should check ``_has_stable_hmac_secret`` first."""
	try:
		key = frappe.conf.get("encryption_key") if frappe.conf else None
	except Exception:
		key = None
	if not key:
		# Test / unconfigured environment - synthesise a per-process
		# secret so sign/verify still round-trips within one worker.
		global _FALLBACK_SECRET
		try:
			return _FALLBACK_SECRET  # type: ignore[name-defined]
		except NameError:
			import os
			_FALLBACK_SECRET = os.urandom(32)
			return _FALLBACK_SECRET
	return key.encode("utf-8") if isinstance(key, str) else bytes(key)


def sign_blob(blob: bytes) -> bytes:
	"""Prepend an HMAC-SHA256 signature (plus a 1-byte scheme-version marker the
	signature covers) so ``unsign_blob`` can verify integrity before
	deserializing an opaque payload. When there's no stable shared secret, skip
	signing and return the raw blob (read's unsigned-blob fallback handles it).
	"""
	if not isinstance(blob, (bytes, bytearray)):
		raise TypeError(f"sign_blob expects bytes, got {type(blob).__name__}")
	if not _has_stable_hmac_secret():
		return bytes(blob)
	versioned = bytes([_HMAC_SCHEME_V1]) + bytes(blob)
	sig = hmac.new(_hmac_secret(), versioned, hashlib.sha256).digest()
	return sig + versioned


def unsign_blob(signed: bytes) -> bytes | None:
	"""Verify the HMAC-SHA256 prefix and return the payload, or ``None`` if it's
	missing / mismatched. Uses constant-time ``hmac.compare_digest`` so
	signature-stripping attacks don't leak timing. Handles two body shapes after
	the 32-byte signature: a versioned body starting with ``_HMAC_SCHEME_V1``
	(marker stripped) and a legacy raw-payload body (returned as-is).
	"""
	if not isinstance(signed, (bytes, bytearray)) or len(signed) < _SIG_LEN:
		return None
	sig, body = bytes(signed[:_SIG_LEN]), bytes(signed[_SIG_LEN:])
	expected = hmac.new(_hmac_secret(), body, hashlib.sha256).digest()
	if not hmac.compare_digest(sig, expected):
		return None
	# v0.12.14 disambiguation: a body starting with _HMAC_SCHEME_V1
	# is a versioned payload; strip the marker. A body starting with
	# anything else is a legacy pre-v0.12.14 raw payload. Pickle never
	# uses 0x01 as a leading opcode, so a legacy pickle payload's
	# first byte can never accidentally trigger the v1 branch.
	if body and body[0] == _HMAC_SCHEME_V1:
		return body[1:]
	return body


# v0.12.24: the 5 session-key helpers are aliases for the v0.12.0
# centralized ``optimus.redis_keys.session_*`` functions. Same byte-
# identical key strings as the pre-v0.12.24 local helpers (which were
# the last surviving inline f-strings outside ``redis_keys.py``).
# Existing call sites both inside this module and from tests
# (``session._meta_key(uuid)`` / ``session._jobs_key(sid)``) keep
# working unchanged through the module-level aliases.
from optimus import redis_keys as _redis_keys

_active_key = _redis_keys.session_active
_meta_key = _redis_keys.session_meta
_recordings_key = _redis_keys.session_recordings
_pending_jobs_key = _redis_keys.session_pending_jobs
_jobs_key = _redis_keys.session_jobs


def expire_key(key: str, ttl: int):
	"""Refresh a key's TTL, whichever RedisWrapper this bench runs.

	frappe v15's RedisWrapper has no ``expire_key``; it inherits redis-py's
	``expire``, which isn't wrapped and so needs the namespaced key ``make_key``
	builds. Calling ``expire_key`` blind raises AttributeError.
	"""
	cache = frappe.cache
	if hasattr(cache, "expire_key"):
		return cache.expire_key(key, ttl)

	return cache.expire(cache.make_key(key), ttl)


# ----- active session pointer (per-user) -----------------------------------


def get_active_session_for(user: str) -> str | None:
	"""Return the active profiler session UUID for the given user, or None."""
	if not user or user == "Guest":
		return None
	value = frappe.cache.get_value(_active_key(user))
	if isinstance(value, bytes):
		return value.decode()
	return value


def active_pointer_gone(user: str) -> bool:
	"""True only when Redis answers and holds no pointer; an unreachable Redis is not "gone"."""
	try:
		return frappe.cache.get(frappe.cache.make_key(_active_key(user))) is None  # nosemgrep: frappe-cache-breaks-multitenancy -- the key is built with make_key
	except Exception:
		return False


def set_active_session(user: str, session_uuid: str) -> None:
	"""Mark the user as currently recording into the given session.

	The active key carries a TTL so a forgotten Stop button auto-clears.
	"""
	from redis.exceptions import WatchError

	from optimus import redis_keys, safe_call

	active, phase2 = [frappe.cache.make_key(key) for key in (
		_active_key(user), redis_keys.lp_active(user),
	)]
	guard = safe_call.InterruptGuard(base=True)
	conflict = False
	try:
		with guard, frappe.cache.pipeline() as pipe:
			pipe.watch(active, phase2)
			if pipe.exists(active, phase2):
				conflict = True
			else:
				pipe.multi()
				pipe.set(active, pickle.dumps(session_uuid, protocol=4), ex=SESSION_TTL_SECONDS)
				pipe.execute()
	except WatchError:
		conflict = True
	finally:
		frappe.local.cache.pop(active, None)
	if guard.pending():
		raise guard.interrupt()
	if conflict:
		frappe.throw(frappe._("A profiling capture is already active. Stop it before starting another."))


def clear_active_session(user: str) -> None:
	"""Clear the active session pointer for the user.

	Idempotent safe to call when no session is active.
	"""
	frappe.cache.delete_value(_active_key(user))


CLEAR_ACTIVE_ATTEMPTS = 5


def clear_active_session_if(user: str, session_uuid: str) -> bool | None:
	"""Clear the user's pointer only while it still points at ``session_uuid``.

	True when cleared, False when it points elsewhere, None when every attempt lost a race.
	"""
	from redis.exceptions import WatchError

	key = frappe.cache.make_key(_active_key(user))
	# set_active_session writes protocol 4; Frappe 16's own set_value writes protocol 5.
	expected = {pickle.dumps(session_uuid, protocol=protocol) for protocol in (4, 5)}
	try:
		for _ in range(CLEAR_ACTIVE_ATTEMPTS):
			try:
				with frappe.cache.pipeline() as pipe:
					pipe.watch(key)
					if pipe.get(key) not in expected:
						return False
					pipe.multi()
					pipe.delete(key)
					pipe.execute()
					return True
			except WatchError:
				continue  # A request renewed or replaced the pointer; read it again.
	finally:
		frappe.local.cache.pop(key, None)
	return None


# ----- session metadata ----------------------------------------------------


def set_session_meta(session_uuid: str, meta: dict) -> None:
	"""Store session metadata (wrapped in the versioned envelope so
	``get_session_meta`` can detect schema drift; legacy bare-dict values still
	read back).

	Recognized keys (consumers may add more):
	  - session_uuid, docname, user, label, started_at  (set by api.start)
	  - cap_warning                                      (set by register_recording)
	  - capture_python_tree (bool)                       (set by api.start)

	``capture_python_tree`` is read by before_request / before_job to decide
	whether to set ``frappe.local._profiler_active_session_id``. When False, the
	pyinstrument capture and sidecar wraps stay inert; SQL recording proceeds.
	"""
	from optimus import redis_schema

	frappe.cache.set_value(_meta_key(session_uuid), redis_schema.wrap_value(meta))


def get_session_meta(session_uuid: str) -> dict | None:
	"""Return the session's metadata dict, unwrapping the envelope written by
	``set_session_meta`` (wrapped and legacy bare-dict shapes both handled).
	Returns ``None`` for missing keys."""
	from optimus import redis_schema

	raw = frappe.cache.get_value(_meta_key(session_uuid))
	payload, _version = redis_schema.unwrap_value(raw)
	if payload is None:
		return None
	# Defensive: payload should be a dict. A non-dict from a corrupt
	# write (or a future-version envelope where unwrap returned the
	# default=None) would crash callers expecting `.get(...)`. Normalize.
	return payload if isinstance(payload, dict) else None


# ----- session → recording UUIDs (set, append-only during recording) ------


def register_recording(
	session_uuid: str,
	recording_uuid: str,
	user: str | None = None,
) -> bool:
	"""Append a recording UUID to the session's recordings set (atomic SADD,
	safe across workers). Returns True if registered, False if the soft cap
	MAX_RECORDINGS_PER_SESSION is hit (the recording is dropped and a warning
	flag set on the session meta). Also refreshes the user's active-session TTL
	so a long flow doesn't expire mid-way; once traffic stops the key expires
	and the janitor cleans up.
	"""
	import frappe

	from optimus.settings import conf_int

	cap = conf_int("optimus_max_recordings_per_session", MAX_RECORDINGS_PER_SESSION)

	if recording_count(session_uuid) >= cap:
		# Set a one-time warning flag on the session meta
		meta = get_session_meta(session_uuid) or {}
		if not meta.get("cap_warning"):
			meta["cap_warning"] = (
				f"Hit the session recording cap ({cap}). "
				"Some recordings were dropped. Restart with a shorter flow."
			)
			set_session_meta(session_uuid, meta)
		return False

	frappe.cache.sadd(_recordings_key(session_uuid), recording_uuid)

	# Refresh the active-session TTL so long flows don't silently expire.
	# If the caller didn't pass a user, fall back to reading it from the
	# session meta one extra Redis roundtrip in exchange for a safer
	# default.
	if not user:
		meta = get_session_meta(session_uuid) or {}
		user = meta.get("user")
	if user:
		# v0.7.x: use Redis EXPIRE (no-op when the key has been
		# deleted) instead of SET, which would re-create a pointer
		# that the user just cleared via Stop. The pre-v0.7 bug:
		# an in-flight request whose ``after_request`` fired *just
		# after* Stop would re-create the active pointer with this
		# call, causing subsequent HTTP requests on the same worker
		# to keep being recorded into the (now-stopped) session and
		# the widget to silently flip back to Recording state.
		# EXPIRE returns 0 for a missing key no key resurrected.
		expire_key(_active_key(user), SESSION_TTL_SECONDS)

	return True


def get_recordings(session_uuid: str) -> list[str]:
	"""Return all recording UUIDs that belong to this session."""
	members = frappe.cache.smembers(_recordings_key(session_uuid)) or set()
	return sorted(m.decode() if isinstance(m, bytes) else m for m in members)


def recording_count(session_uuid: str) -> int:
	"""Return the count of recordings registered to this session."""
	return len(get_recordings(session_uuid))


# ----- web requests that have not ended ------------------------------------


def begin_request(session_uuid: str, recording_uuid: str) -> None:
	"""Note a recorded web request that has started. Best-effort."""
	try:
		frappe.cache.sadd(_redis_keys.session_in_flight(session_uuid), recording_uuid)
		_bound_ttl(_redis_keys.session_in_flight(session_uuid))
	except Exception:
		pass


def end_request(session_uuid: str, recording_uuid: str) -> None:
	try:
		frappe.cache.srem(_redis_keys.session_in_flight(session_uuid), recording_uuid)
	except Exception:
		pass


def open_requests(session_uuid: str) -> set[str]:
	"""Recording uuids of the web requests that have not ended."""
	members = frappe.cache.smembers(_redis_keys.session_in_flight(session_uuid)) or set()
	return {m.decode() if isinstance(m, bytes) else m for m in members}


def state_gone(session_uuid: str) -> bool:
	"""True only when Redis answers and holds no metadata: the session was analyzed and cleaned up."""
	try:
		return frappe.cache.get(frappe.cache.make_key(_meta_key(session_uuid))) is None  # nosemgrep: frappe-cache-breaks-multitenancy -- the key is built with make_key
	except Exception:
		return False


# ----- background jobs the flow enqueued (v0.6.0) --------------------------
# When a profiled flow calls frappe.enqueue, the __init__.py monkey-patch
# registers the returned RQ job id here. analyze.run waits (capped) for these
# to finish before gathering recordings and before_job keeps recording them
# even after Stop (see `draining_until` below) so they aren't lost.



def _bound_ttl(key: str) -> None:
	"""Best-effort expiry set once, so a chain of jobs cannot keep a dead session's keys alive."""
	try:
		r = _raw_redis()
		if r is None:
			expire_key(key, JOB_KEYS_TTL_SECONDS)
			return
		prefixed = frappe.cache.make_key(key)
		if r.ttl(prefixed) == -1:  # exists without an expiry (-2: gone)
			r.expire(prefixed, JOB_KEYS_TTL_SECONDS)
	except Exception:
		pass


def register_pending_job(session_uuid: str, job_id: str) -> None:
	"""Record that the flow enqueued RQ job ``job_id``. Best-effort."""
	if not session_uuid or not job_id:
		return
	try:
		frappe.cache.sadd(_pending_jobs_key(session_uuid), job_id)
		_bound_ttl(_pending_jobs_key(session_uuid))
	except Exception:
		pass


def clear_pending_job(session_uuid: str, job_id: str) -> None:
	"""Drop a finished/expired job id from the pending set. Best-effort."""
	if not session_uuid or not job_id:
		return
	try:
		frappe.cache.srem(_pending_jobs_key(session_uuid), job_id)
	except Exception:
		pass


def get_pending_jobs(session_uuid: str) -> set[str]:
	"""Return the set of RQ job ids the flow enqueued (and that haven't been
	cleared as finished). Empty set if none / on any error."""
	if not session_uuid:
		return set()
	try:
		members = frappe.cache.smembers(_pending_jobs_key(session_uuid)) or set()
	except Exception:
		return set()
	return {m.decode() if isinstance(m, bytes) else m for m in members}


# ----- per-job terminal-status tracking (v0.7.x) ---------------------------
# A flow's enqueued jobs are tracked in two places: the pending-jobs SET above
# (pruned as jobs finish, drives analyze's wait) and the jobs HASH below
# (job_id -> JSON metadata, never pruned until session cleanup). analyze reads
# the hash to persist one Optimus Background Job row per enqueued job with its
# terminal status, so failed / timed-out jobs are reported instead of vanishing.
#
# Multi-worker safety (v0.7.x+): updates go through ``_atomic_merge_job_meta``,
# which uses a Redis Lua script to do HGET → decode → merge → encode → HSET in
# a single server-side step. Without that, two workers updating the same
# job_id's meta concurrently (e.g. after_job's ``set_job_recording`` racing
# analyze's ``_finalize_pending_statuses`` at the wait cap) can DROP fields
# via interleaved read-modify-write. The helper falls back to non-atomic
# read-modify-write for cache backends without ``.eval()`` (FakeCache in
# tests, exotic Redis variants) preserves existing behavior, sheds the
# multi-worker guarantee in those contexts.


# Lua scripts. ``cjson`` ships with Redis's standard Lua sandbox; no extra
# setup needed. KEYS[1] = jobs hash key (pre-prefixed via make_key), ARGV[1]
# = job_id field, ARGV[2] = JSON-encoded dict of fields to merge.
_MERGE_JOB_META_LUA = """
local current = redis.call('HGET', KEYS[1], ARGV[1])
local meta = {}
if current then meta = cjson.decode(current) end
local new_fields = cjson.decode(ARGV[2])
for k, v in pairs(new_fields) do meta[k] = v end
redis.call('HSET', KEYS[1], ARGV[1], cjson.encode(meta))
return 1
"""

_SETDEFAULT_JOB_META_LUA = """
local current = redis.call('HGET', KEYS[1], ARGV[1])
local meta = {}
if current then meta = cjson.decode(current) end
local new_fields = cjson.decode(ARGV[2])
for k, v in pairs(new_fields) do
    if meta[k] == nil or meta[k] == '' then meta[k] = v end
end
redis.call('HSET', KEYS[1], ARGV[1], cjson.encode(meta))
return 1
"""


# Frappe's RedisWrapper.hget/hset wrap values in pickle.dumps / pickle.loads.
# Lua can't do pickle, so the Lua merge script stores plain JSON bytes; we
# need to read/write the bg-jobs hash on the SAME byte format. ``_raw_redis``
# returns a redis-py client that shares frappe.cache's connection pool but
# bypasses the pickle wrapper. Returns None in test contexts where
# ``frappe.cache`` is a FakeCache stand-in (no connection_pool); _read_job /
# _write_job then fall back to ``frappe.cache.hget`` / ``.hset`` directly,
# which is fine because FakeCache stores values as-is (no pickling) the
# encoding stays consistent within either environment.
_RAW_REDIS = None


def _raw_redis():
	global _RAW_REDIS
	if _RAW_REDIS is not None:
		return _RAW_REDIS
	try:
		import redis

		pool = getattr(frappe.cache, "connection_pool", None)
		if pool is None:
			return None
		_RAW_REDIS = redis.Redis(connection_pool=pool)
		return _RAW_REDIS
	except Exception:
		return None


def _read_job(session_uuid: str, job_id: str) -> dict | None:
	try:
		r = _raw_redis()
		if r is not None:
			prefixed = frappe.cache.make_key(_jobs_key(session_uuid))
			raw = r.hget(prefixed, job_id)
		else:
			raw = frappe.cache.hget(_jobs_key(session_uuid), job_id)
	except Exception:
		return None
	if not raw:
		return None
	if isinstance(raw, bytes):
		raw = raw.decode()
	try:
		return json.loads(raw)
	except Exception:
		return None


def _write_job(session_uuid: str, job_id: str, meta: dict) -> None:
	try:
		r = _raw_redis()
		if r is not None:
			prefixed = frappe.cache.make_key(_jobs_key(session_uuid))
			r.hset(prefixed, job_id, json.dumps(meta))
		else:
			frappe.cache.hset(_jobs_key(session_uuid), job_id, json.dumps(meta))
	except Exception:
		pass


def _atomic_merge_job_meta(
	session_uuid: str, job_id: str, fields: dict, *, setdefault: bool = False
) -> None:
	"""Atomic Redis-side merge of ``fields`` onto a per-job meta hash field,
	closing the multi-worker read-modify-write race. ``setdefault=True``
	preserves existing values (so a later call doesn't clobber the enqueue
	timestamp). None values are filtered so ``error=None`` won't nuke a real
	error already stored. Falls back to non-atomic read-modify-write on backends
	without ``.eval()`` (FakeCache in tests); best-effort, never raises."""
	if not session_uuid or not job_id:
		return
	fields = {k: v for k, v in fields.items() if v is not None}
	if not fields:
		return
	script = _SETDEFAULT_JOB_META_LUA if setdefault else _MERGE_JOB_META_LUA
	try:
		# Frappe's RedisWrapper prefixes every key with ``<db_name>|`` via
		# ``make_key`` in its overridden hset / hget methods. ``.eval`` is
		# inherited from redis-py and does NOT prefix automatically, so the
		# script would write to an unprefixed key that ``_read_job`` /
		# ``_write_job`` can never find. Pre-prefix here so Lua and the
		# fallback path target the same Redis key.
		prefixed = frappe.cache.make_key(_jobs_key(session_uuid))
		frappe.cache.eval(script, 1, prefixed, job_id, json.dumps(fields))
		_bound_ttl(_jobs_key(session_uuid))
		return
	except Exception:
		# Fall through to the non-atomic path. Loses the multi-worker safety
		# guarantee, but preserves existing behavior on backends without Lua
		# (FakeCache in tests, any Redis variant that rejects scripting).
		pass
	meta = _read_job(session_uuid, job_id) or {}
	if setdefault:
		for k, v in fields.items():
			if not meta.get(k):  # treats empty string + None as "absent"
				meta[k] = v
	else:
		meta.update(fields)
	_write_job(session_uuid, job_id, meta)
	_bound_ttl(_jobs_key(session_uuid))


def record_job(session_uuid: str, job_id: str, method: str) -> None:
	"""Record an enqueued RQ job's identity + method so analyze can report its
	terminal status later. Idempotent: a later call (e.g. before_job's
	defensive re-record after the enqueue patch) won't clobber the original
	method or enqueued_at. Best-effort."""
	if not session_uuid or not job_id:
		return
	try:
		from frappe.utils import now_datetime

		enqueued_at = str(now_datetime())
	except Exception:
		enqueued_at = None
	fields = {"method": method or "", "enqueued_at": enqueued_at}
	_atomic_merge_job_meta(session_uuid, job_id, fields, setdefault=True)


def record_enqueued_job(
	session_uuid: str, job_id: str, method: str, parent_recording_uuid: str | None = None
) -> None:
	"""Record an enqueued job as Queued with its parent recording, set-if-absent."""
	if not session_uuid or not job_id:
		return
	try:
		from frappe.utils import now_datetime

		enqueued_at = str(now_datetime())
	except Exception:
		enqueued_at = None
	fields = {
		"method": method or "",
		"enqueued_at": enqueued_at,
		"status": "Queued",
		"parent_recording_uuid": parent_recording_uuid,
	}
	_atomic_merge_job_meta(session_uuid, job_id, fields, setdefault=True)


def set_job_recording(session_uuid: str, job_id: str, recording_uuid: str) -> None:
	"""Link a job to the recording it produced (so the report can join to the
	captured query data). Best-effort."""
	if not session_uuid or not job_id or not recording_uuid:
		return
	_atomic_merge_job_meta(session_uuid, job_id, {"recording_uuid": recording_uuid})


def set_job_status(session_uuid: str, job_id: str, **fields) -> None:
	"""Merge terminal-status fields (status, error, started_at, ended_at,
	duration_ms, …) onto a tracked job. Best-effort."""
	_atomic_merge_job_meta(session_uuid, job_id, fields)


def get_jobs(session_uuid: str) -> list[dict]:
	"""Return every tracked job as a dict (each carries ``job_id``). Empty list
	if none / on any error."""
	if not session_uuid:
		return []
	try:
		r = _raw_redis()
		if r is not None:
			prefixed = frappe.cache.make_key(_jobs_key(session_uuid))
			raw = r.hgetall(prefixed) or {}
		else:
			raw = frappe.cache.hgetall(_jobs_key(session_uuid)) or {}
	except Exception:
		return []
	jobs: list[dict] = []
	for k, v in raw.items():
		jid = k.decode() if isinstance(k, bytes) else k
		if isinstance(v, bytes):
			v = v.decode()
		try:
			meta = json.loads(v)
		except Exception:
			meta = {}
		meta["job_id"] = jid
		jobs.append(meta)
	return jobs


# ----- post-Stop "draining" window (v0.6.0) --------------------------------
# Stop clears the active-session pointer immediately (so the UI shows
# "stopped/analyzing"), but a draining deadline on the session keeps before_job
# accepting recordings until the flow's background jobs finish (capped).


def set_draining(session_uuid: str, until_ts: float) -> None:
	"""Keep accepting job recordings for this session until ``until_ts``
	(a unix timestamp). Stored on the session meta dict (no separate TTL
	meta lives until the analyze pipeline deletes it)."""
	if not session_uuid:
		return
	meta = get_session_meta(session_uuid) or {}
	try:
		meta["draining_until"] = float(until_ts)
	except (TypeError, ValueError):
		return
	set_session_meta(session_uuid, meta)


def is_draining(session_uuid: str) -> bool:
	"""True while the session is in its post-Stop draining window."""
	if not session_uuid:
		return False
	meta = get_session_meta(session_uuid) or {}
	until = meta.get("draining_until")
	if not until:
		return False
	try:
		return time.time() < float(until)
	except (TypeError, ValueError):
		return False


# ----- cleanup -------------------------------------------------------------


def delete_session_state(session_uuid: str) -> None:
	"""Delete all Redis state for a finalized session.

	Called by the analyze pipeline once the session has been persisted to
	the `Optimus Session` DocType. Idempotent.
	"""
	frappe.cache.delete_value(_meta_key(session_uuid))
	frappe.cache.delete_value(_recordings_key(session_uuid))
	# v0.6.0: pending-jobs set (the draining_until flag lives inside the
	# meta hash, deleted above).
	frappe.cache.delete_value(_pending_jobs_key(session_uuid))
	# v0.7.x: per-job metadata hash (terminal statuses) persisted to the
	# Optimus Background Job child table by analyze before this runs.
	frappe.cache.delete_value(_jobs_key(session_uuid))
	frappe.cache.delete_value(_redis_keys.session_in_flight(session_uuid))
	# v0.5.0: clean up the frontend metrics Redis lists written by
	# api.submit_frontend_metrics. Pre-v0.5.1 used a single JSON dict
	# at profiler:frontend:<uuid> (deleted below for forward compat with
	# sessions created just before this upgrade). v0.5.1+ uses two
	# atomic Redis lists to avoid a GET-merge-SET race.
	#
	# Per-recording infra keys (profiler:infra:<recording_uuid>) are
	# cleaned up alongside RECORDER_REQUEST_HASH entries when analyze
	# walks the recording UUIDs, so no separate sweep here.
	from optimus import redis_keys
	frappe.cache.delete_value(redis_keys.frontend_legacy(session_uuid))
	frappe.cache.delete_value(redis_keys.frontend_xhr(session_uuid))
	frappe.cache.delete_value(redis_keys.frontend_vitals(session_uuid))
