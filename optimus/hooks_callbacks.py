# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Frappe lifecycle hook callbacks (before/after request and job).

Wired via ``hooks.py``. They decide whether the current request/job belongs
to an active profiler session and, if so, activate ``frappe.recorder`` for
that request only (per-user isolation: other users' concurrent traffic is NOT
recorded). After the request, the new recording UUID is registered with the
session so the analyze pipeline can find every recording in a flow.

Activation uses ``frappe.recorder.record(force=True)`` (via ``capture.record_forced``) rather than
``frappe.recorder.start()`` (which would record every request from every
user). Frappe's own ``after_request`` runs before ours, so the recording is
already dumped to Redis by the time we register its UUID.
"""

import time

import frappe
import frappe.recorder  # imported at module top so function-local `import frappe.recorder` doesn't rebind `frappe` as a local variable (Python scope rule: any `import frappe.X` inside a function makes `frappe` a function-local for the entire scope, breaking earlier `frappe.local` reads caused by Python 3.14 stricter scope detection on a pre-existing pattern)

from optimus import capture as _capture
from optimus import method_path, safe_call, safe_commit, session
from optimus.timing import RECORDING_DATA_TTL_SECONDS

# v0.5.1: Skip-list for instrumentation-noise endpoints. Any HTTP request
# whose ``cmd`` starts with one of these prefixes is NOT recorded against
# the user's active profiler session, even though everything else about
# the request (auth, user, active session) would normally mean "record me".
#
# Why: these are the profiler's own widget-polling calls and Frappe's own
# Recorder doctype whitelisted methods. They fire during an active session
# but represent instrumentation overhead, not application work the user is
# trying to optimize. Capturing them pollutes:
#
#   - per_action rows (N extra "optimus.api.status" rows per session)
#   - top_queries / table_breakdown (queries from status polling / recorder
#     lookups obscure the real hot spots)
#   - the auto-generated "Steps to Reproduce" bullet list the widget
#     polls every ~2s while Recording, so a 30-second flow ends up with
#     a reproducer list that's 90% status polls
#   - total wall-clock / total query totals on the Optimus Session form
#
# Filtered at capture time (before_request) rather than at display time so
# ALL downstream analyzers see a clean recording list, not just auto-notes.
_IGNORED_CMD_PREFIXES = (
	# The profiler's own whitelisted API widget poll, metrics submit,
	# retry, fetch, etc. None of these represent real application work.
	"optimus.api.",
	# Frappe's built-in Recorder doctype. If the user has the Recorder UI
	# open in another tab while profiling (not uncommon devs often have
	# both tools handy), its whitelisted calls (export_data, delete,
	# get_request_details, pluck, start, stop) would otherwise be captured
	# and attributed to the profiling session. They're the recorder's own
	# plumbing, not user code.
	"frappe.core.doctype.recorder.recorder.",
)


def _has_live_recorder() -> bool:
	"""True when Frappe's own Recorder is already recording this request or job."""
	recorder = getattr(frappe.local, "_recorder", None)
	return recorder is not None and _capture.is_recording(recorder)


# Settings of a shared Frappe Recorder that degrade an Optimus recording, with the value Optimus needs.
_RECORDER_SETTINGS_WANTED = (("record_sql", 1), ("capture_stack", 1), ("profile", 0))


def _flag_sql_recording_off(recorder, recording_uuid) -> None:
	"""Remember a recording whose shared Frappe Recorder had SQL recording or stack capture off, or its
	profiler on (queries or call details are missing). Never raises: this is a footnote, so a Redis
	error must not lose the recording."""
	try:
		config = getattr(recorder, "config", None)
		if config is None:
			return
		degraded = [
			name
			for name, wanted in _RECORDER_SETTINGS_WANTED
			if bool(getattr(config, name, wanted)) != bool(wanted)
		]
		if not degraded:
			return
		from optimus import redis_keys

		frappe.cache.set_value(
			redis_keys.sql_off(recording_uuid), degraded, expires_in_sec=RECORDING_DATA_TTL_SECONDS
		)
	except Exception:
		frappe.log_error(title="optimus recorder settings note")


def _extract_cmd_from_request() -> str:
	"""Resolve the whitelisted-method name for the current HTTP request, or "" if none.

	Checks ``frappe.local.form_dict.cmd`` (legacy ``?cmd=foo.bar`` RPC) first,
	then parses ``/method/<name>`` out of ``frappe.local.request.path`` (modern
	``/api/method/...`` and ``/api/v2/method/...`` URLs, whose cmd is not set at
	before_request time). Returns "" when neither yields a cmd, which the caller
	treats as "don't skip".
	"""
	# Source 1: form_dict.cmd (legacy ?cmd=foo.bar, always set if present)
	try:
		form_dict = getattr(frappe.local, "form_dict", None)
		if isinstance(form_dict, dict):
			cmd = form_dict.get("cmd")
			if cmd and isinstance(cmd, str):
				return cmd
	except Exception:
		pass

	# Source 2: parse out of request.path for /api/method/<foo> and
	# /api/v2/method/<foo>. Both use the substring "/method/".
	try:
		request = getattr(frappe.local, "request", None)
		if request is None:
			return ""
		path = getattr(request, "path", "") or ""
		marker = "/method/"
		idx = path.find(marker)
		if idx < 0:
			return ""
		rest = path[idx + len(marker):]
		# Defensive: strip any trailing slash and query string (werkzeug
		# already strips the query from .path, but trailing slashes are
		# not uncommon on REST URLs).
		rest = rest.split("?", 1)[0].rstrip("/")
		return rest
	except Exception:
		return ""


def _should_skip_request() -> bool:
	"""Return True if the current HTTP request is profiler / Frappe-recorder
	instrumentation noise that should not be captured.

	Prefix-matches the resolved cmd against ``_IGNORED_CMD_PREFIXES``, then
	against user-configured ``skip_request_paths`` (matched on the full request
	path). Non-method URLs resolve to "" and fall through as 'not noise'. Any
	exception falls through to False so it can never break a request.
	"""
	cmd = _extract_cmd_from_request()
	if cmd:
		for prefix in _IGNORED_CMD_PREFIXES:
			if cmd.startswith(prefix):
				return True

	# v0.6.0 Round 6: also honor user-configured skip patterns from
	# Optimus Settings. Match against the FULL request path (not just
	# the cmd), so admins can skip non-method URLs too (e.g. their
	# health-check endpoint at /healthz).
	try:
		from optimus.settings import get_config
		patterns = get_config().skip_request_paths
		if patterns:
			path = ""
			try:
				request = getattr(frappe.local, "request", None)
				path = (getattr(request, "path", "") or "")
			except Exception:
				path = ""
			if path:
				for pat in patterns:
					if pat and path.startswith(pat):
						return True
	except Exception:
		pass

	return False


def _resolve_sampler_interval_ms() -> float:
	"""Resolve the pyinstrument sampler interval (ms): Optimus Settings, then the
	``optimus_sampler_interval_ms`` site_config key, then the hardcoded default.
	"""
	# Setting first (preferred path).
	try:
		from optimus.settings import get_config
		v = float(get_config().pyinstrument_sampler_interval_ms or 0)
		if v > 0:
			return v
	except Exception:
		pass
	# Legacy site_config fallback for pre-v0.6.0 deployments that tuned
	# this knob without saving the Single doc.
	try:
		v = frappe.conf.get("optimus_sampler_interval_ms")
		if v:
			return float(v)
	except Exception:
		pass
	return float(_capture.DEFAULT_SAMPLER_INTERVAL_MS)


def _should_skip_user(user: str | None) -> bool:
	"""Return True if the user is on the configured skip list (e.g. system bot
	users), excluding them from instrumentation even with an active session.
	"""
	if not user:
		return False
	try:
		from optimus.settings import get_config
		skip = get_config().skip_users
		return user in skip
	except Exception:
		return False


def _stop_leaked_profiler():
	"""Stop a sampler left running on this thread by a request or job that skipped its after hook."""
	try:
		if _capture.stop_leaked_profiler(frappe.local):
			safe_call.log_error_line(
				"optimus: stopped a Python profiler left running by an earlier request or job",
				dedupe_key="leaked profiler",
			)
	except Exception:
		pass


def _line_profile_new_user():
	"""Run the line profiling request hook again, for a user set after ``before_request``."""
	try:
		from optimus.line_profile.hooks import before_request_line_profile

		before_request_line_profile()
	except Exception:
		safe_call.log_hook_error("optimus auth line profile")


def before_request(*args, **kwargs):
	"""Activate the recorder if the current user has an active profiler session.

	Runs on every HTTP request; the hot path (no active session) is a single
	Redis GET (the active-session pointer) plus an early return, with no settings
	read. Other hooks may still read their own keys.

	Also an auth hook (``hooks.auth_hooks``): an API key, Basic or OAuth request
	gets its user only after ``before_request``, so this runs again for it and
	then starts line profiling, which is not an auth hook of its own.
	"""
	_stop_leaked_profiler()
	user_changed = False
	# A recording already on the request belongs to the earlier user.
	recording = getattr(frappe.local, "optimus_session_id", None)
	try:
		# v0.5.3: deferred sidecar-wrap install. The module-level
		# install in optimus/__init__.py skips when frappe
		# isn't fully initialized (to avoid breaking the bench test
		# runner's bootstrap see the rationale there). By the time
		# the first real before_request fires, frappe is guaranteed
		# to be up, so we lazy-install here. Idempotent via the
		# wrap's own `_profiler_original` marker.
		import optimus
		optimus._try_install_capture_wraps()

		# Round 2 fix #6: if the analyze pipeline itself is running (it
		# does DB writes to the Optimus Session doctype, which may
		# trigger nested queries), don't recursively activate recording
		# on those internal operations. The flag is set at the top of
		# analyze.run() and cleared in its finally block.
		if getattr(frappe.local, "optimus_analyzing", False):
			return

		user = getattr(frappe.session, "user", None)
		checked = getattr(frappe.local, "optimus_checked_user", None)
		user_changed = checked is not None and checked != user
		# Once per user, and never over a recording that has started.
		if checked == user or getattr(frappe.local, "optimus_session_id", None):
			return
		frappe.local.optimus_checked_user = user
		if not user or user == "Guest":
			return

		# The active-session pointer is the one Redis GET every request needs,
		# so it gates the settings reads below: a request without a session
		# reads no settings at all.
		session_uuid = session.get_active_session_for(user)
		if not session_uuid:
			return  # 99.9% of requests exit here

		# v0.5.2: master kill-switch. When an admin turns off Optimus Settings
		# Enabled nothing is recorded, even for a user whose pointer is still set.
		from optimus.settings import is_enabled
		if not is_enabled():
			return

		# v0.6.0 Round 6: admin-configured user skip list. A system bot user
		# with an active session (rare but possible via API token) doesn't get
		# profiled.
		if _should_skip_user(user):
			return

		# v0.5.1: Skip profiler / Frappe-recorder instrumentation noise.
		# Checked AFTER the active-session lookup (two Redis GETs gating a
		# string-prefix check is free) so there's zero cost on the 99.9%
		# path. See _IGNORED_CMD_PREFIXES for the full rationale.
		if _should_skip_request():
			return

		# Tag the request so after_request can pick it up.
		frappe.local.optimus_session_id = session_uuid

		# If frappe's own recorder already activated (someone has the
		# standalone Recorder UI running globally), piggyback on its
		# instance do NOT create a second Recorder because that would
		# overwrite frappe.local._recorder and orphan the first one's
		# SQL patch, corrupting both recordings.
		if _has_live_recorder():
			return

		# Force-activate the existing recorder for THIS request only.
		# We pass force=True so the recorder runs regardless of the
		# global RECORDER_INTERCEPT_FLAG, leaving the standalone
		# Recorder UI's flag untouched.
		# (frappe.recorder is imported at module top see comment there.)
		_capture.record_forced()
		frappe.local.optimus_owns_recorder = True

		# v0.5.1: snapshot infra metrics FIRST, BEFORE pyinstrument starts.
		# Pre-v0.5.1 the order was reversed: _start_pyi_session was called
		# here and THEN infra_capture.snapshot() ran which meant pyi
		# captured its own ~30ms SHOW GLOBAL STATUS / psutil work as part
		# of the user's action. A production report on a 47ms realtime
		# subscribe request showed 31ms (67%!) attributed to
		# optimus/infra_capture.py::_read_db in the call tree,
		# making it look like the profiler was the bottleneck.
		#
		# Moving the snapshot before _start_pyi_session means pyi never
		# samples the snapshot code path its first sample lands after
		# before_request returns, in the actual request handler. Fast
		# actions (<50ms) now show true user-code time instead of being
		# dominated by instrumentation overhead.
		try:
			from optimus import infra_capture
			frappe.local.optimus_infra_start = infra_capture.snapshot()
		except Exception:
			safe_call.log_hook_error("optimus infra start snapshot")

		# v0.3.0: gate the new pyinstrument + sidecar capture on the
		# session's capture_python_tree flag. Setting
		# _profiler_active_session_id is what activates the wraps
		# (they gate on its presence in their hot path). When the
		# flag is False we leave it unset and SQL-only capture proceeds.
		meta = session.get_session_meta(session_uuid) or {}
		if meta.get("capture_python_tree", True):
			frappe.local._profiler_active_session_id = session_uuid
			_capture._start_pyi_session(
				local_proxy=frappe.local,
				interval_ms=_resolve_sampler_interval_ms(),
			)
	except Exception:
		# Never let a profiler bug break a customer request. Log and move on.
		safe_call.log_hook_error("optimus before_request")
	finally:
		# Another user's line tracing would slow and skew that recording.
		if user_changed and not recording:
			_line_profile_new_user()


def after_request(*args, **kwargs):
	"""Register the dumped recording UUID with the active profiler session.

	Runs after `frappe.recorder.dump()` (which writes the recording into
	`RECORDER_REQUEST_HASH`). We just need to remember which session this
	recording belongs to.
	"""
	try:
		session_uuid = getattr(frappe.local, "optimus_session_id", None)
		if not session_uuid:
			return

		recorder = getattr(frappe.local, "_recorder", None)
		if recorder is None:
			return

		recording_uuid = getattr(recorder, "uuid", None)
		if not recording_uuid:
			return

		# Pass the current user so register_recording can refresh the
		# active-session TTL (Round 2 fix #2) without re-reading meta.
		user = getattr(frappe.session, "user", None)
		registered = session.register_recording(
			session_uuid, recording_uuid, user=user
		)
		_flag_sql_recording_off(recorder, recording_uuid)
		if not registered:
			# Cap hit the recording is in RECORDER_REQUEST_HASH but not
			# registered against our session. The cap_warning is already
			# written to session meta; log here so the drop is visible
			# in the error log / journalctl for debugging.
			safe_call.log_error_line(
				f"optimus: recording cap hit for session {session_uuid}, dropped {recording_uuid}",
				dedupe_key="recording cap hit",
			)
			_discard_dropped_recording(recorder, purge_stored=False)
	except Exception:
		safe_call.log_hook_error("optimus after_request")
	finally:
		dropped = getattr(frappe.local, "optimus_capture_dropped", False)
		# v0.3.0: dump pyinstrument session and sidecar log to Redis under
		# per-recording-UUID keys. Best-effort failures here log but
		# never break the request.
		recording_uuid_for_dump = getattr(
			getattr(frappe.local, "_recorder", None), "uuid", None
		)
		_dump_capture_state_to_redis(recording_uuid=recording_uuid_for_dump)

		# v0.5.0: write the infra diff to Redis for this recording.
		# Consumed by the infra_pressure analyzer at analyze time.
		try:
			start_snap = getattr(frappe.local, "optimus_infra_start", None)
			if start_snap and recording_uuid_for_dump and not dropped:
				from optimus import infra_capture
				end_snap = infra_capture.snapshot()
				from optimus import redis_keys
				frappe.cache.set_value(
					redis_keys.infra(recording_uuid_for_dump),
					infra_capture.diff(start_snap, end_snap),
					expires_in_sec=RECORDING_DATA_TTL_SECONDS,
				)
		except Exception:
			safe_call.log_hook_error("optimus infra end snapshot")

		# Stash a new doc's save-assigned name (vs the browser's "new-…" placeholder) on an Optimus sidecar key, not an RMW of the recorder hash (unwritten at after_request time for HTTP); analyze merges it back as resolved_target_doc. Best-effort.
		try:
			if session_uuid and recording_uuid_for_dump and not dropped:
				from optimus.renderer.doc_event_renderer import (
					resolve_target_doc_from_response,
				)
				resolved = resolve_target_doc_from_response(
					getattr(frappe.local, "form_dict", None),
					getattr(frappe.local, "response", None),
				)
				if resolved:
					from optimus import redis_keys
					frappe.cache.set_value(
						redis_keys.resolved_doc(recording_uuid_for_dump),
						resolved,
						expires_in_sec=RECORDING_DATA_TTL_SECONDS,
					)
		except Exception:
			safe_call.log_hook_error("optimus resolve target doc")

		# v0.5.0: correlation header for optimus_frontend.js. Must set
		# Access-Control-Expose-Headers or browsers will refuse to surface
		# the custom header to JavaScript, even for same-origin requests.
		#
		# Gated on `optimus_session_id` specifically (not just the
		# recorder UUID) the standalone Frappe Recorder UI may be
		# activated globally on this site, which sets frappe.local._recorder
		# and gives us a recording UUID, but THAT recording doesn't belong
		# to any profiler session. Injecting the header for non-session
		# traffic would:
		#   1. Pollute every response across the site with a useless header
		#   2. Cause optimus_frontend.js to buffer XHR timings tagged to
		#      a recording UUID that has no session to flush them to
		try:
			optimus_session_id = getattr(
				frappe.local, "optimus_session_id", None
			)
			if recording_uuid_for_dump and optimus_session_id and not dropped:
				# v0.5.3: pass the response object from the hook
				# kwargs (Frappe passes `response=response,
				# request=request` via run_after_request_hooks).
				# Required for v15 compat v15 doesn't stage
				# headers on frappe.local.response_headers, so
				# we set them directly on response.headers.
				_inject_correlation_header(
					recording_uuid_for_dump,
					response=kwargs.get("response"),
				)
		except Exception:
			safe_call.log_hook_error("optimus header injection")

		# Clear the per-request markers so they don't leak across requests
		# (frappe.local is per-request anyway, but explicit is good).
		_clear_drop_markers()
		if hasattr(frappe.local, "optimus_session_id"):
			del frappe.local.optimus_session_id
		if hasattr(frappe.local, "optimus_infra_start"):
			try:
				delattr(frappe.local, "optimus_infra_start")
			except AttributeError:
				pass


# ---------------------------------------------------------------------------
# Background job hooks (Phase 2)
# ---------------------------------------------------------------------------
# These mirror the request hooks above but use the `_profiler_session_id`
# kwarg injected by the frappe.enqueue monkey-patch in __init__.py to
# decide whether to activate recording for this job.
#
# Hook order on each job (frappe loads first, our app loads after):
#
#   1. frappe.recorder.record       (frappe's own no-op without flag)
#   2. frappe.monitor.start         (frappe's own unrelated)
#   3. optimus.before_job   (ours may activate via force=True)
#   4. <method runs>
#   5. frappe.recorder.dump         (frappe's own dumps the recorder we activated)
#   6. frappe.monitor.stop          (frappe's own unrelated)
#   7. frappe.utils.file_lock.release_document_locks
#   8. optimus.after_job    (ours registers UUID with session)
#
# The kwargs dict is passed by reference from frappe.utils.background_jobs.execute_job,
# so popping `_profiler_session_id` here removes it from the dict that the
# user's method will receive. This is essential without popping, methods
# whose signatures don't include **kwargs would crash with an unexpected
# keyword argument error.


def _job_frame(method, kwargs):
	"""Identity of one job run: frappe passes the same kwargs dict to before_job and after_job."""
	return (method_path(method), id(kwargs))


def _enter_internal_job(method, kwargs):
	"""Flag the worker as inside an Optimus or foreign cron job, remembering the flag to restore
	at its end and which job pushed it."""
	local = frappe.local
	stack = getattr(local, "optimus_internal_job_stack", None)
	if stack is None:
		stack = local.optimus_internal_job_stack = []
	stack.append((_job_frame(method, kwargs), getattr(local, "optimus_internal_job", False)))
	local.optimus_internal_job = True


def _leave_internal_job(method, kwargs):
	"""Undo _enter_internal_job, but only for the job whose before_job pushed it, so a job run
	inline in a request leaves the request's own flag alone."""
	local = frappe.local
	stack = getattr(local, "optimus_internal_job_stack", None)
	if stack and stack[-1][0] == _job_frame(method, kwargs):
		local.optimus_internal_job = stack.pop()[1]


def _enter_outside_user_flow(method, kwargs):
	"""Flag the worker as outside the user's flow and drop the markers the method cannot take."""
	_enter_internal_job(method, kwargs)
	if isinstance(kwargs, dict):
		kwargs.pop("_profiler_session_id", None)
		kwargs.pop("_lp_session_id", None)


def _started_from_a_session(kwargs):
	"""True when the enqueue wrapper tagged this run from the user's request, or Frappe is
	retrying a tagged run (the retry no longer carries the marker)."""
	if isinstance(kwargs, dict) and kwargs.get("_profiler_session_id"):
		return True
	retry_state = _capture.job_retry_state(create=False)
	return bool(retry_state and retry_state.get("session_uuid"))


def before_job(method=None, kwargs=None, **rest):
	"""Activate the recorder if this job belongs to an active profiler session."""
	_stop_leaked_profiler()
	try:
		# v0.5.3: same deferred-install path as before_request. A job
		# worker process boots independently of the web request path,
		# so it needs its own chance to finalize wrap installation
		# after frappe is fully ready.
		import optimus
		optimus._try_install_capture_wraps()

		if optimus.is_internal_job(method, kwargs):
			# Jobs it queues must not join a session, and a job queued before the
			# untagged rule still carries a marker its method cannot accept.
			_enter_outside_user_flow(method, kwargs)
			return

		if kwargs is None:
			return
		if not isinstance(kwargs, dict):
			# Unexpected frappe should always pass a dict. Log once so
			# we can debug if it ever happens in practice.
			safe_call.log_hook_error(
				"optimus before_job unexpected kwargs",
				message=f"kwargs type: {type(kwargs).__name__}, method: {method}",
			)
			return

		if optimus.is_scheduled_job(method) and not _started_from_a_session(kwargs):
			# Another app's cron fired by the scheduler: its child jobs must not join a
			# session either. One the user started carries the marker and is recorded.
			from optimus.settings import is_enabled
			if is_enabled() and not getattr(frappe.local, "optimus_analyzing", False):
				_enter_outside_user_flow(method, kwargs)
			return

		# Pop our marker so the user's method doesn't see it. This MUST
		# happen regardless of whether we proceed to activate recording
		# (kill-switch included): if we leave the marker in kwargs, the user's
		# method will be called with an unexpected keyword argument and crash.
		session_uuid = kwargs.pop("_profiler_session_id", None)
		retry_state = _capture.job_retry_state(create=False)
		if not session_uuid and retry_state:
			# Frappe re-runs a deadlocked job with the marker already popped.
			session_uuid = retry_state.get("session_uuid")
		if not session_uuid:
			return  # an untagged job reads no settings

		# v0.5.2: honor the master kill-switch (after the pop above).
		from optimus.settings import is_enabled
		if not is_enabled():
			return

		if getattr(frappe.local, "optimus_analyzing", False):
			return
		# Created only now: a job that records nothing leaves no state behind.
		if retry_state is None:
			retry_state = _capture.job_retry_state(create=True)
		if retry_state is not None:
			retry_state["session_uuid"] = session_uuid

		# v0.7.x+: record this job's method + Running/started_at in the
		# session's jobs hash BEFORE the user/active-session gates so the
		# bg-jobs report shows it even when we don't activate the recorder
		# for it (orphan case: ``active != session_uuid`` because the user
		# started a new session after Stop, but the old session's job is
		# still in flight). Also fixes the ``enqueue_after_commit=True``
		# blank-method bug: the enqueue patch can't record the method when
		# ``frappe.enqueue`` returns None for deferred dispatch, so before_job
		# is the first reliable site that has BOTH the method arg and the
		# real RQ job id (via ``rq.get_current_job()``). Stash the session
		# on frappe.local so after_job can find it even if the active-session
		# gate below short-circuits.
		_track_bg_job_started(session_uuid, method)
		frappe.local.optimus_bg_session_uuid = session_uuid

		# frappe.set_user(user) was already called by execute_job before
		# this hook fires, so frappe.session.user is the originating user.
		user = getattr(frappe.session, "user", None)
		if not user or user == "Guest":
			return

		# v0.6.0 Round 6: honor the configured user skip list for jobs
		# too. A bot user that runs scheduled jobs via API token should
		# stay out of every capture path.
		if _should_skip_user(user):
			return

		# Verify the session is still recordable for this user. The active
		# pointer matches while the session is running. After Stop the
		# pointer is cleared, but the session keeps a short "draining"
		# window during which jobs the flow enqueued are still recorded
		# (analyze.run waits for them) but ONLY when the user has NO
		# active session, so a late job never bleeds into a *different*
		# session the user started after stopping this one. If the user
		# started a brand-new session (active != session_uuid and not
		# None), drop this stale job recording.
		active = session.get_active_session_for(user)
		if active != session_uuid and not (active is None and session.is_draining(session_uuid)):
			return

		# All checks passed activate the recorder for this job.
		frappe.local.optimus_session_id = session_uuid
		if retry_state and retry_state.get("lock_events"):
			# Lock events recorded by the attempt Frappe is retrying.
			frappe.local.optimus_lock_events = retry_state["lock_events"]
			if retry_state.get("lock_events_truncated"):
				frappe.local.optimus_lock_events_truncated = True

		# Same clobber protection as before_request: if the standalone
		# recorder already activated (global flag + frappe's own
		# before_job hook), piggyback on its instance.
		if _has_live_recorder():
			return

		# (frappe.recorder is imported at module top see comment there.)
		_capture.record_forced()
		frappe.local.optimus_owns_recorder = True

		# v0.5.1: snapshot BEFORE _start_pyi_session mirrors the order
		# fix in before_request. See the rationale comment there.
		try:
			from optimus import infra_capture
			frappe.local.optimus_infra_start = infra_capture.snapshot()
		except Exception:
			safe_call.log_hook_error("optimus infra start snapshot (job)")

		# v0.3.0: gate the new pyinstrument + sidecar capture on the
		# session's capture_python_tree flag. Mirrors before_request.
		meta = session.get_session_meta(session_uuid) or {}
		if meta.get("capture_python_tree", True):
			frappe.local._profiler_active_session_id = session_uuid
			_capture._start_pyi_session(
				local_proxy=frappe.local,
				interval_ms=_resolve_sampler_interval_ms(),
			)
	except Exception:
		safe_call.log_hook_error("optimus before_job")


def after_job(method=None, kwargs=None, result=None, **rest):
	"""Register the dumped recording UUID with the active profiler session."""
	_leave_internal_job(method, kwargs)
	try:
		session_uuid = getattr(frappe.local, "optimus_session_id", None)
		if not session_uuid:
			return

		recorder = getattr(frappe.local, "_recorder", None)
		if recorder is None:
			return

		recording_uuid = getattr(recorder, "uuid", None)
		if not recording_uuid:
			return

		user = getattr(frappe.session, "user", None)
		registered = session.register_recording(
			session_uuid, recording_uuid, user=user
		)
		_flag_sql_recording_off(recorder, recording_uuid)
		if not registered:
			safe_call.log_error_line(
				f"optimus: recording cap hit for session {session_uuid}, dropped job {recording_uuid}",
				dedupe_key="recording cap hit",
			)
			_discard_dropped_recording(recorder, purge_stored=True)
	except Exception:
		safe_call.log_hook_error("optimus after_job")
	finally:
		dropped = getattr(frappe.local, "optimus_capture_dropped", False)
		recording_uuid_for_dump = getattr(
			getattr(frappe.local, "_recorder", None), "uuid", None
		)
		_dump_capture_state_to_redis(recording_uuid=recording_uuid_for_dump)

		# v0.5.0: write the infra diff to Redis for this job's recording.
		# No correlation header to inject background jobs have no HTTP
		# response and no browser to correlate with.
		try:
			start_snap = getattr(frappe.local, "optimus_infra_start", None)
			if start_snap and recording_uuid_for_dump and not dropped:
				from optimus import infra_capture
				end_snap = infra_capture.snapshot()
				from optimus import redis_keys
				frappe.cache.set_value(
					redis_keys.infra(recording_uuid_for_dump),
					infra_capture.diff(start_snap, end_snap),
					expires_in_sec=RECORDING_DATA_TTL_SECONDS,
				)
		except Exception:
			safe_call.log_hook_error("optimus infra end snapshot (job)")

		# v0.6.0: this job ran drop its RQ id from the session's
		# pending-jobs set so analyze.run's wait can end early. Best-effort.
		# v0.7.x+: also write terminal status + ended_at + duration_ms from
		# here, while the RQ record is still alive. Falls back to the
		# bg-session stash set in before_job so orphan jobs (whose recorder
		# we never activated, leaving ``optimus_session_id`` unset) still
		# get their terminal status recorded on the originating session.
		try:
			from rq import get_current_job

			_rq_job = get_current_job()
			_rq_jid = getattr(_rq_job, "id", None) if _rq_job is not None else None
			_su = getattr(frappe.local, "optimus_session_id", None) or getattr(
				frappe.local, "optimus_bg_session_uuid", None
			)
			if _rq_jid and _su:
				session.clear_pending_job(_su, _rq_jid)
				# v0.7.x: link this job to the recording it produced so the
				# report can join the captured query data to the job's row.
				if recording_uuid_for_dump and not dropped:
					session.set_job_recording(_su, _rq_jid, recording_uuid_for_dump)
				# v0.7.x+: authoritative terminal-status write see the
				# helper's docstring for why this beats the analyze-time
				# RQ re-fetch (which silently drops GC'd job records).
				_track_bg_job_finished(_su, _rq_jid)
		except Exception:
			pass

		_clear_drop_markers()
		if hasattr(frappe.local, "optimus_session_id"):
			del frappe.local.optimus_session_id
		if hasattr(frappe.local, "optimus_bg_session_uuid"):
			try:
				delattr(frappe.local, "optimus_bg_session_uuid")
			except AttributeError:
				pass
		if hasattr(frappe.local, "optimus_bg_job_start_mono"):
			try:
				delattr(frappe.local, "optimus_bg_job_start_mono")
			except AttributeError:
				pass
		if hasattr(frappe.local, "optimus_infra_start"):
			try:
				delattr(frappe.local, "optimus_infra_start")
			except AttributeError:
				pass


def _signed_tree_blob(last_session, recording_uuid: str):
	"""The signed, size-capped pickle of the pyinstrument session, or None to store nothing.

	Sessions of an unknown shape are pickled as they are and stored only if they fit.
	A tree that cannot fit even thinned is replaced by a small marker, so analyze can
	report it as too large to keep, and logs one line per hour.
	"""
	from optimus import safe_call
	from optimus.session import _has_stable_hmac_secret, sign_blob

	if last_session is None:
		return None
	blob, info = _capture.pickle_pyi_session(last_session)
	if blob is None:
		# No uuid in the text: the line is the same for every request, so it logs once per hour.
		safe_call.log_error_line(
			f"optimus: a Python call tree did not fit {_capture.TREE_MAX_BYTES} bytes even thinned; not stored",
			dedupe_seconds=3600,
		)
		return sign_blob(_capture.dropped_tree_blob())
	signed = sign_blob(blob)
	try:
		frappe.logger().debug(
			f"optimus pyi dump: {recording_uuid} "
			f"({'signed' if _has_stable_hmac_secret() else 'unsigned'}, {len(signed)} bytes, "
			f"{(info or {}).get('samples')} samples, 1 in {(info or {}).get('every', 1)})"
		)
	except Exception:
		pass
	return signed


def _dump_capture_state_to_redis(recording_uuid: str | None) -> None:
	"""Serialize the in-flight pyinstrument session and sidecar list to Redis.

	Called from after_request / after_job after the recorder dumped its own SQL
	recording. Writes ``profiler:tree:<uuid>`` (HMAC-signed pickle of
	pyi.last_session) and ``profiler:sidecar:<uuid>`` (list[dict]), both with a
	RECORDING_DATA_TTL_SECONDS TTL.

	SECURITY: the pickle is HMAC-SHA256 signed with the site's ``encryption_key``
	so analyze refuses to unpickle a poisoned blob (Redis-poisoning RCE guard).
	Best-effort: failures log but never break the request.
	"""
	if not recording_uuid:
		# No recorder ran, or the handler removed it (frappe.recorder.do_not_record): nothing
		# to dump, but a profiler this request started must still be stopped.
		if getattr(frappe.local, "optimus_pyinstrument", None) is not None:
			_capture._force_stop_inflight_capture(local_proxy=frappe.local)
		_clear_capture_locals()
		return

	if getattr(frappe.local, "optimus_capture_dropped", False):
		# Over the cap: nothing will read these. Stop the profiler too, or the next
		# request on this thread cannot start its own.
		_capture._force_stop_inflight_capture(local_proxy=frappe.local)
		_clear_capture_locals()
		return

	prof = getattr(frappe.local, "optimus_pyinstrument", None)
	if prof is not None:
		try:
			prof.stop()
			tree_blob = _signed_tree_blob(prof.last_session, recording_uuid)
			if tree_blob is not None:
				from optimus import redis_keys
				frappe.cache.set_value(
					redis_keys.tree(recording_uuid),
					tree_blob,
					expires_in_sec=RECORDING_DATA_TTL_SECONDS,
				)
		except Exception:
			safe_call.log_hook_error("optimus pyi dump")

	sidecar = getattr(frappe.local, "optimus_sidecar", None)
	if sidecar:
		try:
			# If the sidecar was truncated, append a marker entry so the
			# analyze pipeline can surface a warning even if the
			# truncation flag itself is lost across the Redis hop.
			payload = list(sidecar)
			if getattr(frappe.local, "optimus_sidecar_truncated", False):
				payload.append({"_truncated": True})
			from optimus import redis_keys
			frappe.cache.set_value(
				redis_keys.sidecar(recording_uuid),
				payload,
				expires_in_sec=RECORDING_DATA_TTL_SECONDS,
			)
		except Exception:
			safe_call.log_hook_error("optimus sidecar dump")

	lock_events = getattr(frappe.local, "optimus_lock_events", None)
	if lock_events:
		try:
			# In-band truncation marker, as for the sidecar.
			payload = list(lock_events)
			if getattr(frappe.local, "optimus_lock_events_truncated", False):
				payload.append({"_truncated": True})
			from optimus import redis_keys
			frappe.cache.set_value(
				redis_keys.lock_events(recording_uuid),
				payload,
				expires_in_sec=RECORDING_DATA_TTL_SECONDS,
			)
		except Exception:
			safe_call.log_hook_error("optimus lock events dump")

	_clear_capture_locals()


def _discard_dropped_recording(recorder, purge_stored: bool) -> None:
	"""Keep a recording the session cap dropped out of Redis.

	Frappe's Recorder entries have no TTL, so a dropped one would never expire.
	Only a recorder Optimus started is touched: a borrowed one belongs to the
	Recorder UI. Turning ``_recording`` off makes the later HTTP dump a no-op, so the
	recorder is cleaned up here (a leftover cProfile blocks every later Recorder); a
	job was already dumped by then, so its entry is deleted (``purge_stored``).
	"""
	frappe.local.optimus_capture_dropped = True
	if not getattr(frappe.local, "optimus_owns_recorder", False):
		return
	from frappe.recorder import RECORDER_REQUEST_HASH, RECORDER_REQUEST_SPARSE_HASH

	recorder._recording = False
	recorder.cleanup()  # dump() now skips the cProfile disable and SQL unpatch it ends with
	if purge_stored:
		for name in (RECORDER_REQUEST_HASH, RECORDER_REQUEST_SPARSE_HASH):
			try:
				frappe.cache.hdel(name, recorder.uuid)
			except Exception:
				pass


def _clear_drop_markers() -> None:
	for attr in ("optimus_capture_dropped", "optimus_owns_recorder", "optimus_checked_user"):
		if hasattr(frappe.local, attr):
			delattr(frappe.local, attr)


def _clear_capture_locals() -> None:
	"""Clear all capture state from frappe.local. Idempotent."""
	for attr in (
		"optimus_pyinstrument",
		"optimus_sidecar",
		"optimus_sidecar_truncated",
		"optimus_lock_events",
		"optimus_lock_events_truncated",
		"_profiler_active_session_id",
		"_profiler_in_wrap",
	):
		if hasattr(frappe.local, attr):
			try:
				delattr(frappe.local, attr)
			except AttributeError:
				pass


# ---------------------------------------------------------------------------
# Background-job status tracking: authoritative writes from the worker
# ---------------------------------------------------------------------------
# The worker knows things analyze cannot recover from RQ later (a GC'd job
# record, the method of an ``enqueue_after_commit`` job), so the hooks write
# the job's status from inside the job:
#
#   * The enqueue wrapper pre-assigns a ``job_id`` to ``enqueue_after_commit``
#     jobs (frappe returns None for those) and records the job as "Queued"
#     with its method and parent recording.
#   * before_job calls ``_track_bg_job_started``: method (set-if-absent),
#     status "Running" and started_at.
#   * after_job calls ``_track_bg_job_finished`` in its finally block while the
#     RQ record is still alive: terminal status, ended_at and duration_ms.
#
# analyze's ``_capture_job_terminal_status`` stays as the fallback for jobs the
# hooks could not cover (worker SIGKILL on timeout). Its persist-time loop only
# runs for rows still without a status or still "Queued".
#
# Late-finish DocType fallback:
# ``analyze._bg_wait_for_pending_jobs`` is capped at ``_MAX_BG_JOB_WAIT_SECONDS``.
# At the cap, ``_finalize_pending_statuses`` labels a still-active job "Running"
# (started) or "Queued" (waiting), ``_persist`` writes the Optimus Background
# Job rows from that snapshot and ``_cleanup_redis`` deletes the jobs hash.
# When the job finishes later, ``_track_bg_job_finished`` also updates the
# persisted row if the session is Ready/Failed and the row is still
# None/"Queued"/"Running" (or a Stopped "Never ran" placeholder), via
# ``frappe.db.set_value`` + commit. It never overwrites a terminal status and
# runs in a separate try/except from the Redis write.
#
# Both helpers are best-effort: any failure is swallowed so a tracking bug
# can never break the user's actual job.


def _track_bg_job_started(session_uuid: str, method) -> None:
	"""Record this RQ job's method and mark it Running with started_at = now,
	stashing a monotonic baseline on ``frappe.local`` for the duration calc in
	``_track_bg_job_finished``.

	Called from ``before_job`` before the user/active-session gates so even
	orphan jobs get a status in the session's bg-jobs list. Idempotent (uses
	``setdefault`` for method), so safe when the enqueue patch already recorded it.
	"""
	try:
		from rq import get_current_job

		rq_job = get_current_job()
		job_id = getattr(rq_job, "id", None) if rq_job is not None else None
		if not job_id:
			return
		# frappe.enqueue accepts a callable too extract its name so the
		# row's Method column doesn't render "<function foo at 0x…>".
		method_str = method if isinstance(method, str) else getattr(method, "__name__", str(method))
		session.record_job(session_uuid, job_id, method_str)
		from frappe.utils import now_datetime

		session.set_job_status(
			session_uuid,
			job_id,
			status="Running",
			started_at=str(now_datetime()),
		)
		# Worker processes are single-job-at-a-time so this can't leak across
		# jobs; the after_job clear is belt-and-braces.
		frappe.local.optimus_bg_job_start_mono = time.monotonic()
	except Exception:
		# Tracking failure must never break the user's job.
		pass


def _track_bg_job_finished(session_uuid: str, job_id: str) -> None:
	"""Write the terminal status + ended_at + duration_ms while the RQ job record
	is still alive. Two write paths:

	1. Redis jobs hash (primary): analyze reads this at persist time.
	2. Optimus Background Job DocType row (late-finish fallback): if analyze has
	   already finalized the session and deleted the jobs hash, update the
	   persisted row directly so a late completion still shows without re-analyze.

	Status comes from ``sys.exc_info()``: a ``JobTimeoutException`` class name maps
	to "Timeout", any other exception to "Failed", none to "Completed". Each write
	path has its own try/except so one failure never suppresses the other. The
	whole thing is guarded so a tracking bug can't break the job.
	"""
	# Compute terminal status + timing once; both write paths reuse them.
	try:
		import sys

		exc_type, exc_value, _ = sys.exc_info()
		if exc_type is None:
			status, error = "Completed", None
		else:
			# Match on the class name (not isinstance) so we don't have to
			# import rq.timeouts at the worker hot path and so vendored
			# / re-exported variants still match.
			name = exc_type.__name__
			status = "Timeout" if name == "JobTimeoutException" else "Failed"
			error = f"{name}: {exc_value}"
		from frappe.utils import now_datetime

		ended_at = str(now_datetime())
		start_mono = getattr(frappe.local, "optimus_bg_job_start_mono", None)
		duration_ms = None
		if start_mono is not None:
			try:
				duration_ms = round((time.monotonic() - start_mono) * 1000, 2)
			except Exception:
				duration_ms = None
	except Exception:
		# Couldn't even compute the terminal state bail rather than write
		# half-baked data anywhere.
		return

	# Primary path: Redis jobs hash. Picked up by analyze if still mid-wait.
	try:
		session.set_job_status(
			session_uuid,
			job_id,
			status=status,
			error=error,
			ended_at=ended_at,
			duration_ms=duration_ms,
		)
	except Exception:
		pass

	# Late-finish fallback: update the persisted DocType row if analyze has
	# already finalized this session and its jobs hash is gone. See the
	# comment block above for the wait-cap rationale.
	try:
		docname = frappe.db.get_value(
			"Optimus Session",
			{"session_uuid": session_uuid},
			"name",
		)
		if not docname:
			return  # session not yet persisted Redis path is the only path
		session_status = frappe.db.get_value("Optimus Session", docname, "status")
		if session_status not in ("Ready", "Failed"):
			return  # analyze still mid-wait; let it pick up the Redis write
		child_name = frappe.db.get_value(
			"Optimus Background Job",
			{"parent": docname, "job_id": job_id},
			"name",
		)
		if not child_name:
			return  # no row was persisted for this job don't INSERT a phantom
		cur_status, cur_error = frappe.db.get_value(
			"Optimus Background Job", child_name, ["status", "error"]
		)
		never_ran = cur_status == "Stopped" and (cur_error or "").startswith("Never ran")
		if cur_status not in (None, "", "Queued", "Running") and not never_ran:
			return  # idempotency: don't clobber a fresher Completed / Failed
		frappe.db.set_value(
			"Optimus Background Job",
			child_name,
			{
				"status": status,
				"ended_at": ended_at,
				"duration_ms": duration_ms,
				"error": error,
			},
		)
		safe_commit()
	except Exception:
		# DocType update failure must NOT break the worker and must NOT
		# suppress the Redis write (which is in a separate try above).
		pass


# ---------------------------------------------------------------------------
# v0.5.0: correlation header for frontend metrics
# ---------------------------------------------------------------------------
# The X-Optimus-Recording-Id header is read by the browser-side
# optimus_frontend.js shim to tie each XHR timing back to a specific
# server recording. Without the Access-Control-Expose-Headers entry,
# browsers refuse to surface custom response headers to JavaScript
# even for same-origin requests it's the most common frontend
# instrumentation failure mode.


_CORRELATION_HEADER_NAME = "X-Optimus-Recording-Id"
_EXPOSE_HEADER_NAME = "Access-Control-Expose-Headers"


def _inject_correlation_header(recording_uuid: str, response=None) -> None:
	"""Attach X-Optimus-Recording-Id to the response and expose it via
	Access-Control-Expose-Headers (browsers hide custom headers from JS
	otherwise, even same-origin). Called from after_request during an active
	session. Idempotent and safe in non-HTTP contexts (no-op without a response
	or ``frappe.local.response_headers``). Writes the v16 staged-headers dict when
	present and, for v15, directly to ``response.headers``.
	"""
	# v16 path: write to the staged dict if Frappe exposes it.
	headers = getattr(frappe.local, "response_headers", None)
	if headers is not None:
		headers[_CORRELATION_HEADER_NAME] = recording_uuid
		try:
			existing = headers.get(_EXPOSE_HEADER_NAME) or ""
		except Exception:
			existing = ""
		# Token-by-token check, NOT a substring ``in`` check. A naive
		# ``in`` would falsely match when another app has already
		# added "X-Optimus-Recording-Id-Legacy" or similar our real
		# header would then NOT be appended, the browser would refuse
		# to surface it to JavaScript and the entire frontend
		# correlation feature would silently break. Split on commas
		# and compare case-insensitively.
		tokens = {t.strip().lower() for t in existing.split(",") if t.strip()}
		if _CORRELATION_HEADER_NAME.lower() not in tokens:
			merged = (
				existing + ", " + _CORRELATION_HEADER_NAME
				if existing
				else _CORRELATION_HEADER_NAME
			)
			headers[_EXPOSE_HEADER_NAME] = merged

	# v15 path (AND harmless belt-and-braces on v16): write directly
	# to response.headers when the Response object is available. This
	# covers v15 where the staging dict does not exist and doesn't
	# hurt v16 where the staged values will be ``update()``'d onto
	# the same response.headers later anyway (setting twice is a
	# no-op for the same key).
	if response is not None:
		r_headers = getattr(response, "headers", None)
		if r_headers is None:
			return
		try:
			r_headers[_CORRELATION_HEADER_NAME] = recording_uuid
		except Exception:
			return
		try:
			existing = r_headers.get(_EXPOSE_HEADER_NAME) or ""
		except Exception:
			existing = ""
		tokens = {t.strip().lower() for t in existing.split(",") if t.strip()}
		if _CORRELATION_HEADER_NAME.lower() not in tokens:
			merged = (
				existing + ", " + _CORRELATION_HEADER_NAME
				if existing
				else _CORRELATION_HEADER_NAME
			)
			try:
				r_headers[_EXPOSE_HEADER_NAME] = merged
			except Exception:
				pass
