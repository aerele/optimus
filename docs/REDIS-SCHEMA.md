# Optimus Redis schema

This document lists the Redis keys that Optimus writes. For each key, it gives the pattern, the value shape, the encoding, the TTL and the lifecycle. It also gives the version contract that lets value shapes change safely between releases.

Before you add a feature that uses Redis, read "For the next contributor" at the end. Its four steps show you what to do.

---

## 1. TL;DR

Optimus uses Redis for two types of data. The first type is **transient per-session state**: the recording lifecycle, the per-job hash and the line-profile run state. The second type is **cross-session caches**: settings, EXPLAIN results and the janitor backlog counter. The Frappe DocTypes in the site database (`Optimus Session`, `Optimus Finding` and others) are the durable record. Redis holds the temporary state.

AI refresh ownership, attempts, usage and dispatch intent are durable rows in a SQL journal. SQL also stores the ownership and the dispatch intent of line profiling analysis. RQ and Redis only make the delivery faster. They do not permit a second provider call, and they do not replace the SQL claim and ownership checks.

The CI SQL matrix tests concurrency on MariaDB 10.6, MariaDB 11.8 (snapshot isolation) and PostgreSQL 16. See [AI-REFRESH.md](AI-REFRESH.md) and `.github/workflows/ai-quality.yml`.

The key builders are in `optimus/redis_keys.py`. This file is the single source of truth for key names. The audit test `optimus/tests/test_redis_audit.py` fails CI in two cases:

- A `frappe.cache.*` call has an inline f-string key with an Optimus prefix on the same line.
- The tables in section 2 and `redis_keys.KEY_PATTERNS` are not the same.

The audit does not examine `optimus/tests/`, `optimus/tests_integration/` or `optimus/patches/`.

Two mechanisms work together to track the schema version:

1. The constant `optimus.redis_keys.SCHEMA_VERSION` (now `1`). Change it together with `optimus.redis_schema.SCHEMA_VERSION`.
2. The sentinel key `optimus:schema_version`. The app writes it at import. A future migration can read it at boot, find an upgrade and run a migrator for each version.

A versioned envelope (`optimus.redis_schema.wrap_value` / `unwrap_value`) is the optional contract for **new** changes of value shape. Session metadata, settings, onboarding and the other rows marked **enveloped** use it now. Readers still accept the legacy shapes that this document gives. The inventory is the current contract.

---

## 2. Key inventory

The tables show the key patterns in the standard placeholder form. Add a row when you add a new key. The audit test makes sure that the tables match `redis_keys.KEY_PATTERNS` exactly.

Two keys are not in the tables:

- `profiler:lp:<run_uuid>:sample_state` is a raw byte counter for the line-profile samples. The value `-1` shows that the input is incomplete. It expires after 24 hours. A builder exists in `redis_keys.py`, but `KEY_PATTERNS` does not list it.
- `optimus:errlog:<kind>:<digest>` limits how often `optimus/safe_call.py` writes a repeated log line. The value is `1`, and the TTL is the length of the limit window. `redis_keys.py` has no builder for it.

### 2.1 Per-session lifecycle (normal profile)

| Pattern | Value | Encoding | TTL | Notes |
|---|---|---|---|---|
| `profiler:active:<user>` | string (session UUID) | Frappe pickle | 10 min (`SESSION_TTL_SECONDS`) | Refreshed on every `register_recording`. Cleared by `api.stop` or by the janitor. When it expires the row stays `Recording` and `api.stop(session_uuid)` (or a bare Stop) stops it with `pointer=False`, returning `expired: true`. |
| `profiler:session:<session_uuid>:meta` | **enveloped** dict (v0.12.21+) | Frappe pickle around `{"_v": 1, "data": {session_uuid, docname, user, label, started_at, capture_python_tree, optional cap_warning, optional draining_until}}` | none (explicit delete) | Migrated to the v0.12.0 envelope in v0.12.21. `get_session_meta` unwraps; pre-v0.12.21 bare-dict writes still resolve via legacy-detection branch. A defensive `isinstance(dict)` check on the unwrapped payload normalises corrupt non-dict values to `None`. |
| `profiler:session:<session_uuid>:recordings` | set | raw UUIDs | none (explicit delete) | SADD per recording. |
| `profiler:session:<session_uuid>:pending_jobs` | set | raw RQ job IDs | 24 h (`JOB_KEYS_TTL_SECONDS`, set once, until cleanup) | SADD on enqueue, SREM on completion. |
| `profiler:session:<session_uuid>:jobs` | hash → JSON | **raw JSON** (Lua-written via `_raw_redis`) | 24 h (`JOB_KEYS_TTL_SECONDS`, set once, until cleanup) | See § 6 "Dual-encoding hazard". |

### 2.2 Per-recording artefacts

| Pattern | Value | Encoding | TTL | Notes |
|---|---|---|---|---|
| `profiler:tree:<recording_uuid>` | bytes | **HMAC-signed pickle** | `RECORDING_DATA_TTL_SECONDS` (6 h, until cleanup) | 32-byte HMAC-SHA256 prefix + pickled pyinstrument `Profiler.last_session`, compacted (equal frame strings and stacks shared) and at most 1 MiB (`capture.TREE_MAX_BYTES`); a longer tree is thinned by time and carries `optimus_thinned`, and one that cannot fit is replaced by a one-key marker (`{"optimus_tree_dropped": "too_large"}`, `capture.TREE_DROPPED_KEY`) that analyze reports as too large to keep. See § 7 "HMAC envelope". |
| `profiler:sidecar:<recording_uuid>` | list[dict] | Frappe pickle | `RECORDING_DATA_TTL_SECONDS` (6 h, until cleanup) | Argument-log entries; optional `{"_truncated": True}` tail marker. |
| `profiler:infra:<recording_uuid>` | dict | Frappe pickle | `RECORDING_DATA_TTL_SECONDS` (6 h, until cleanup) | CPU / RAM / DB / RQ delta. |
| `profiler:sql_off:<recording_uuid>` | list of setting names | Frappe pickle | `RECORDING_DATA_TTL_SECONDS` (6 h, until cleanup) | `after_request` or `after_job` sets it when a shared Frappe Recorder has `record_sql` off, `capture_stack` off or `profile` on. The list names those settings. Older workers stored `True`, which `analyze` reads as `record_sql`. `analyze` turns the count into one report warning. |
| `profiler:resolved_doc:<recording_uuid>` | dict | Frappe pickle | `RECORDING_DATA_TTL_SECONDS` (6 h, until cleanup) | A created doc's save-assigned `{doctype, name}`, written by `after_request` and merged onto the recording as `resolved_target_doc` at analyze time. |
| `profiler:lock_events:<recording_uuid>` | list[dict] | Frappe pickle | `RECORDING_DATA_TTL_SECONDS` (6 h, until cleanup) | DB lock-contention events (deadlocks / lock-wait timeouts) captured by `optimus.capture`'s class-level `Database.sql` patch; read into `rec["lock_events"]` by the lock_contention analyzer. Each entry: `kind`, `normalized_query`, `error` (first line only), `caller_stack` (the user callsite plus a short tail), `duration_ms`, `time`. |

### 2.3 Frontend metrics (v0.5.0+ split lists)

| Pattern | Value | Encoding | TTL | Notes |
|---|---|---|---|---|
| `profiler:frontend:<session_uuid>:xhr` | list | JSON strings (not pickled) | `RECORDING_DATA_TTL_SECONDS` (6 h, set via `expire_key`) | LTRIM'd to 1000 entries. |
| `profiler:frontend:<session_uuid>:vitals` | list | JSON strings (not pickled) | `RECORDING_DATA_TTL_SECONDS` (6 h, until cleanup) | LTRIM'd to 200 entries. |
| `profiler:frontend:<session_uuid>` | dict (legacy) | Frappe pickle | none | Pre-v0.5.1 combined shape. No code writes this any more; `delete_session_state` cleans it as a safety net for in-flight benches. |

### 2.4 line-profile run state

| Pattern | Value | Encoding | TTL | Notes |
|---|---|---|---|---|
| `profiler:lp:active:<user>` | string (run UUID) | Frappe pickle | `SESSION_TTL_SECONDS` | Refreshed on every profiled request or job; the janitor clears it two hours after the run started. Mutually exclusive with `profiler:active:<user>` at the API level. |
| `profiler:lp:<run_uuid>:picks` | pickled JSON string (a list) | Frappe pickle | 24 h (`DATA_TTL_SECONDS`, until `cleanup_run`) | One metadata entry for each picked function, with its `dotted_path`. |
| `profiler:lp:<run_uuid>:source` | pickled JSON string (an object) | Frappe pickle | 24 h (`DATA_TTL_SECONDS`, until `cleanup_run`) | Dotted paths → `[{lineno, content}]`. |
| `profiler:lp:<run_uuid>:samples` | list | raw JSON entries (Lua `RPUSH`) | 24 h (`DATA_TTL_SECONDS`, until `cleanup_run`) | Each entry is one batch: a list of line records with `hits` and `total_us`. |
| `profiler:lp:budget_hit:<run_uuid>` | string ("1") | Frappe pickle | 3600s | Sample-budget exceeded flag. |

### 2.5 Cross-session and app-level

| Pattern | Value | Encoding | TTL | Notes |
|---|---|---|---|---|
| `profiler:onboarding_seen:<user>` | **enveloped** string (v0.12.13+) | Frappe pickle around `{"_v": 1, "data": "1"}` | 1 year (`ONBOARDING_CACHE_TTL_SECONDS`) | Dismissed-toast marker. Migrated to the v0.12.0 envelope in v0.12.13. The reader (`check_onboarding_seen`) uses `unwrap_value` so legacy bare-string writes from pre-v0.12.13 still resolve. |
| `profiler:explain:<cache_key>` | **enveloped** list[dict] (v0.12.17+) | Frappe pickle around `{"_v": 1, "data": [<row>, ...]}` | TTL via `optimus_explain_cache_ttl_seconds` site_config (default 3600s) | EXPLAIN result hash; persists across sessions. Migrated to the v0.12.0 envelope in v0.12.17. Reads accept legacy bare-list shape for backward compat with pre-v0.12.17 writers. |
| `optimus:analyze:inflight` | string (holder's session uuid) | Frappe pickle, written by a raw `SET NX EX` | 300s (`_SINGLEFLIGHT_TTL_SECONDS`) | Single-flight guard; heartbeated by the live analyze; auto-clears on worker death. Taken only when free (`SET NX EX`, so two racing analyses cannot both take it), renewed with `EXPIRE` while held, and always read from Redis after dropping it from the job's `frappe.local.cache` (that cache lives for the whole RQ job, so a cached holder goes stale). |
| `optimus:retention_backlog` | **enveloped** integer (v0.12.13+) | Frappe pickle around `{"_v": 1, "data": <int>}` | 25 h (`RETENTION_BACKLOG_TTL_SECONDS`) | Janitor backlog counter when daily sweep hits its per-run cap. Migrated to the v0.12.0 envelope in v0.12.13. Write-only inside the app operator dashboards reading directly from Redis see the envelope shape. |
| `optimus_settings_cached` | **enveloped** dataclass dict (v0.12.11+) | Frappe pickle around `{"_v": 1, "data": {...}}` | 60 seconds (invalidated after the settings save commits) | No shared-cache fill from an uncommitted write transaction; failed reads are not cached. Each request or job also memoizes the resolved config on `frappe.local` for at most 60 seconds (only a Redis hit or a config written to Redis; `settings.invalidate_config()` clears both). Pre-prefix legacy name; kept as-is to avoid a one-shot cache miss on upgrade. **First value migrated to the v0.12.0 versioned envelope (v0.12.11).** Reads still accept legacy bare-dict shape for backward compat with pre-v0.12.11 writers. |
| `optimus:schema_version` | integer | Frappe pickle | none | v0.12.0+ sentinel. Written at app import. See § 4. |
| `optimus:ratelimit:<action>:<window>:<user>` | integer counter | raw (`INCR`, then `EXPIRE` when the counter is new or has no TTL) | `<window>` seconds (armed by the call that opens the window; a counter found without a TTL is re-armed) | Per-user fixed-window rate limit for mutating endpoints (`optimus/ratelimit.py`). Keyed only on action, window length and user, so no request field can open a fresh bucket. Written through `frappe.cache.make_key` (site-prefixed). Override limits in site_config `optimus_rate_limits`. |
| `optimus:ai_refresh:<session_uuid>` | none (not used) | none | none | No code writes or reads this key now. The builder `redis_keys.ai_refresh_inflight` and its `KEY_PATTERNS` entry stay. The SQL journal controls the admission of an AI refresh (see [AI-REFRESH.md](AI-REFRESH.md)). |

---

## 3. The versioning contract

`SCHEMA_VERSION` is **one integer**. It stands for the wire shape of every value that Optimus writes. The baseline in v0.12.0 is `1`.

### When to bump

Increase `SCHEMA_VERSION` in both `optimus/redis_keys.py` and `optimus/redis_schema.py` when one of these changes occurs. The two values must always be equal.

* You add or remove a field of a persisted dict (for example, a `capture_phase2_too` flag in `session_meta`).
* You change the encoding of a list or hash (for example, the jobs hash from JSON to msgpack).
* You change the HMAC envelope contract for `profiler:tree:*`.
* You change the meaning of a TTL in a way that affects readers.

A key rename, a new key, or a helper change that gives the same string needs no increase. These changes break nothing.

### How to wrap a new value shape

If the new shape of a value breaks readers, wrap the payload with `optimus.redis_schema.wrap_value`. Do this before you give it to `frappe.cache.set_value`:

```python
from optimus import redis_keys, redis_schema

frappe.cache.set_value(
    redis_keys.session_meta(uuid),
    redis_schema.wrap_value({"session_uuid": uuid, "docname": …}),
)
```

The wrapper returns `{"_v": SCHEMA_VERSION, "data": payload}`.

### How to read a (possibly-wrapped) value

Read the value with `unwrap_value`:

```python
raw = frappe.cache.get_value(redis_keys.session_meta(uuid))
payload, observed_version = redis_schema.unwrap_value(raw, default={})
if observed_version is None:
    # Legacy un-wrapped value payload is the bare dict (or whatever
    # the previous shape was). Code should still work on the old shape
    # OR have a migration path.
    ...
elif observed_version == redis_schema.SCHEMA_VERSION:
    # Current shape; use payload directly.
    ...
else:
    # `unwrap_value` already emitted a `redis.schema_drift` telemetry
    # event; payload is the caller's `default`. Future code can detect
    # and migrate; today the caller treats it as missing.
    ...
```

The comment in this example about a `redis.schema_drift` telemetry event is not correct. `unwrap_value` returns the default and records nothing.

### What the unwrap helper does NOT do

* The helper does not migrate the value in place. Each value shape has its own migration rules, and one helper for all of them would be a god-function. If the version is different, the helper returns the default. Future code can read the legacy form with a migrator for that key.
* The helper does not rewrite the value on read. A later change can add a rewrite on first read. For now, current values keep their shape until they expire or a caller deletes them.

---

## 4. The schema-version sentinel

At app import, `optimus.redis_schema.write_schema_sentinel()` writes the current `SCHEMA_VERSION` to the `optimus:schema_version` key. `optimus/__init__.py` calls it after the startup patches. The write is best-effort: a Redis error must not stop the app load.

On a new bench, the first boot writes the sentinel.

On an upgrade from a release before v0.12.0, the key does not exist at the first boot. `read_schema_sentinel()` then returns `None`, and the write sets the key to `1`. Future migration code can detect this change and run one-time migrators.

At present, the code only writes the sentinel. Nothing reads it. When a real schema change ships, a startup hook will compare the sentinel with `SCHEMA_VERSION` and start the migrators.

---

## 5. TTL discipline

Most keys have an explicit TTL, set with `frappe.cache.set_value(..., expires_in_sec=N)` or `expire_key()`. These keys are special cases:

* `profiler:session:<uuid>:meta` / `:recordings` / `:pending_jobs` / `:jobs`: `delete_session_state` deletes them after a successful analysis. The keys `:pending_jobs` and `:jobs` also get a 24-hour expiry (`JOB_KEYS_TTL_SECONDS`). The daily janitor `sweep_old_sessions` removes leftover state of sessions with no row. It does the same for `Ready` sessions after a grace period of 1 hour. A `Failed` session with a row keeps its state. After a snapshot write failure, the janitor removes that state after 7 days.
* `profiler:lp:<uuid>:picks` / `:source` / `:samples`: `cleanup_run` deletes them, and they also expire after 24 hours. The 5-minute janitor `sweep_stale_sessions` runs `_sweep_stale_phase2_runs`, which expires old runs. It calls `cleanup_run` for a `Recording` run that has no samples. A failed analysis keeps its input for a retry.
* `profiler:explain:<cache_key>`: a read-through cache that all sessions share. Its TTL is 3600 s by default. Set `optimus_explain_cache_ttl_seconds` in the site config to change it. The value `0` turns this shared cache off.
* `optimus_settings_cached`: it expires after 60 seconds. The `on_update` handler of Optimus Settings also clears it after the save commits.

`optimus:schema_version` has no TTL. The app writes it again at every start (see section 4). `bench clear-cache` does not clear `profiler:*` or `optimus:*` keys.

### Clear a stuck analyze lock

`optimus:analyze:inflight` expires 300 s after the last heartbeat of its holder. Thus a dead worker releases it without help. `bench clear-cache` does not delete it.

To clear it sooner, delete the key from the cache Redis of the site. The key has the site prefix, so find it first:

```
redis-cli -p <redis_cache port> --scan --pattern '*optimus:analyze:inflight'
redis-cli -p <redis_cache port> DEL '<the key printed above>'
```

Do this only when no analysis runs. The next analyze then takes the lock again.

The 1-year TTL of `profiler:onboarding_seen:<user>` is the policy control. To change it, edit `ONBOARDING_CACHE_TTL_SECONDS` in `api.py` when the user research changes.

---

## 6. The dual-encoding hazard

`profiler:session:<uuid>:jobs` is the one hash that uses **raw JSON** on purpose, not the pickle wrapper of Frappe. The v0.7.x trilogy (`a356f64` → `0e4a270` → `f30f44e`) added an atomic Lua script, `_MERGE_JOB_META_LUA`. In one server-side step, it does HGET → cjson.decode → merge → cjson.encode → HSET.

Lua cannot read or write Python pickle. Thus the values are JSON bytes. The code reads and writes them through `_raw_redis()` in `session.py`, which does not use the pickle wrapper.

**The hazard**: a direct `frappe.cache.hset(jobs_key, job_id, …)` call pickles the value, because `RedisWrapper.hset` of Frappe pickles values. The hash then holds JSON values and pickle values. The next `hgetall` returns bad data.

**The rule**: every read and write of `profiler:session:<uuid>:jobs` MUST go through `session._raw_redis()` or the Lua script. The `_atomic_merge_job_meta` / `_read_job` / `_write_job` helpers already do this. Do not add a new write path.

A change in v0.13.0 or later can remove this hazard. It removes the pickle fallback of Frappe, so that every write goes through Lua. That work is deferred.

---

## 7. The HMAC envelope

`profiler:tree:<recording_uuid>` is the one place where Optimus writes signed pickle bytes. The envelope is:

```
[ 32-byte HMAC-SHA256 signature ][ pickle.dumps(pyinstrument.Profiler.last_session) ]
```

The diagram does not show the scheme marker. Since v0.12.14, one byte (`\x01`) is between the signature and the pickle, and the signature covers it. If the site has no `encryption_key`, Optimus writes the pickle without a signature. See [HMAC-ENVELOPE.md](HMAC-ENVELOPE.md).

The signature uses `frappe.conf.encryption_key`. See `optimus.session.sign_blob` / `unsign_blob`. The read side is `analyze._deserialize_tree`, which `analyze._fetch_recordings` calls.

**Secret drift**: if `encryption_key` changes, the signature check fails. By default, analyze then logs the failure and does not load the tree.

Analyze tries an unsigned read only in two cases. In the first case, `optimus_allow_unsigned_pickles` is on. In the second case, that setting is not set and the site has no `encryption_key`. The unsigned read tries the full blob, then the blob without its first 32 bytes. These two attempts cannot read a v1 blob that fails the signature check.

**Known limitation**: the envelope carries no version of the payload shape. The v0.12.14 marker versions only the signing scheme. If the shape of `pyinstrument.Profiler.last_session` changes (new or renamed fields), readers unpickle the bytes into the old shape. Code that reads the new fields then fails.

**Future migration path**: a later change can add a version of the payload shape. The sentinel key infrastructure from v0.12.0 is the base for that change.

---

## 8. For the next contributor

To add a feature that uses Redis, do these four steps:

1. **Add a builder to `optimus/redis_keys.py`.**
    - Select a name (for example, `feature_state(uuid)`).
    - Use this pattern: `def feature_state(uuid: str) -> str: return f"profiler:feature:{uuid}"`.
    - Add a docstring (1-3 sentences) for the value shape, encoding, TTL and lifecycle.
    - Add the placeholder pattern to `KEY_PATTERNS` (for example, `"profiler:feature:<uuid>"`).

2. **Add the key to § 2 above.**
    - Add one row to the table of the correct subsection.
    - If you forget, the audit test `test_redis_keys_match_documented_schema` fails.

3. **Set the TTL.**
    - For per-session or per-recording data, use `RECORDING_DATA_TTL_SECONDS` (`optimus/timing.py`). Also delete the key in `delete_session_state` / `cleanup_run`.
    - For caches that sessions share, use an explicit `expires_in_sec` or a manual invalidation hook.
    - If neither applies, write the policy in this document.

4. **If the value SHAPE can change, wrap it.** Use `optimus.redis_schema.wrap_value` on write and `unwrap_value` on read. Most new keys are simple strings, hashes of IDs or write-once lists, and do not need this.

The audit test, the schema sentinel and the version rule give the safety net. They work only if every key goes through `redis_keys.py`.
