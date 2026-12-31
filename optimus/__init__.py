__version__ = "0.12.227"


def safe_commit() -> None:
	"""Commit pending changes, rolling back and re-raising if the SQL COMMIT
	itself fails (which ``frappe.db.commit()`` does not do on its own). Leaves
	the connection clean so the next statement doesn't fail with a confusing
	error far from the original cause.
	"""
	import frappe
	try:
		frappe.db.commit()
	except Exception:
		try:
			frappe.db.rollback()
		except Exception:
			# Rollback failing on top of commit failing is exceptionally
			# rare typically the connection is already gone. Swallow
			# the rollback exception so the original (more informative)
			# commit exception is what bubbles up.
			pass
		raise


# ---------------------------------------------------------------------------
# frappe.enqueue monkey-patch (Phase 2)
# ---------------------------------------------------------------------------
# We wrap frappe.utils.background_jobs.enqueue so that when a user with an
# active profiler session enqueues a background job, the session UUID rides
# along inside the job's kwargs as `_profiler_session_id`. The before_job
# hook in hooks_callbacks.py reads this key (and pops it before the method
# runs, so the method's signature isn't disturbed) and activates recording
# for the job.
#
# This is the only way to make background-job profiling work without forking
# frappe the worker process is a fresh interpreter that has no idea who
# enqueued the job, but RQ preserves kwargs verbatim across the queue boundary.
#
# Patched at app-import time. Idempotent via the `_profiler_patched` marker
# so re-imports during dev (e.g. `bench update`) don't double-wrap.
# ---------------------------------------------------------------------------


# Fallback positions of enqueue's flags among its positional args after `method`.
_ENQUEUE_POSITIONS = {"is_async": 3, "now": 5, "enqueue_after_commit": 6}


def _enqueue_positions(fn) -> dict:
	"""Flag positions read from ``fn``'s signature, so a reordered frappe enqueue stays correct."""
	positions = dict(_ENQUEUE_POSITIONS)
	try:
		import inspect

		kinds = (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
		names = [p.name for p in inspect.signature(fn).parameters.values() if p.kind in kinds]
		for name in positions:
			if name in names:
				positions[name] = names.index(name) - 1
	except (TypeError, ValueError):
		pass
	return positions


def _enqueue_flag(name, args, kwargs, default=False, positions=_ENQUEUE_POSITIONS):
	"""Value of an enqueue flag passed by keyword or by position."""
	if name in kwargs:
		return kwargs[name]
	pos = positions[name]
	return args[pos] if len(args) > pos else default


def _is_synchronous_enqueue(args, kwargs, positions=_ENQUEUE_POSITIONS) -> bool:
	"""True when frappe.enqueue will run the method inline instead of queueing it."""
	if _enqueue_flag("now", args, kwargs, positions=positions):
		return True
	# frappe still honours the legacy ``async=`` keyword over ``is_async``.
	if "async" in kwargs:
		is_async = kwargs["async"]
	else:
		is_async = _enqueue_flag("is_async", args, kwargs, True, positions)
	if is_async:
		return False
	try:
		import frappe

		return not getattr(frappe, "in_test", False)
	except ImportError:
		return False


_OPTIMUS_PREFIX = "optimus."
_RUN_SCHEDULED_JOB = "frappe.core.doctype.scheduled_job_type.scheduled_job_type.run_scheduled_job"


def method_path(method) -> str:
	if isinstance(method, str):
		return method
	return f"{getattr(method, '__module__', '')}.{getattr(method, '__qualname__', '')}"


def is_scheduled_job(method) -> bool:
	"""True for the scheduler's cron runner, whichever app's job it runs."""
	return method_path(method) == _RUN_SCHEDULED_JOB


def is_internal_job(method, kwargs=None) -> bool:
	"""True for a job Optimus runs for itself: an ``optimus.`` method, or a cron whose
	``job_type`` is one. Tagging one with the user's *next* session would record it there."""
	path = method_path(method)
	if path.startswith(_OPTIMUS_PREFIX):
		return True
	return path == _RUN_SCHEDULED_JOB and str((kwargs or {}).get("job_type", "")).startswith(_OPTIMUS_PREFIX)


def _is_scheduler_enqueue(method, local) -> bool:
	"""A cron queued with no web request and no running job is not part of the user's flow.
	``bench execute`` and the console look the same, and are left out too."""
	return (
		method_path(method) == _RUN_SCHEDULED_JOB
		and getattr(local, "request", None) is None
		and getattr(local, "job", None) is None
	)


def _outside_user_flow(method, kwargs, local) -> bool:
	if getattr(local, "optimus_internal_job", False) or getattr(local, "optimus_analyzing", False):
		return True
	return is_internal_job(method, kwargs) or _is_scheduler_enqueue(method, local)


def _live_bg_session(session_uuid, user, _profiler_session):
	"""The job's own session if still active or draining, else None (never resurrect a finished one)."""
	if not session_uuid or not _profiler_session.get_session_meta(session_uuid):
		return None
	if _profiler_session.get_active_session_for(user) == session_uuid:
		return session_uuid
	return session_uuid if _profiler_session.is_draining(session_uuid) else None


def _enqueue_session_for(user, _profiler_session):
	"""Session for a job enqueued now: the one being recorded, else a live inherited one, else the user's."""
	import frappe

	local = getattr(frappe, "local", None)
	inherited = getattr(local, "optimus_session_id", None) if local is not None else None
	if not inherited and local is not None:
		bg_uuid = getattr(local, "optimus_bg_session_uuid", None)
		inherited = _live_bg_session(bg_uuid, user, _profiler_session)
	return inherited or _profiler_session.get_active_session_for(user)


def _preassign_deferred_job_id(args, kwargs, _bg, positions=_ENQUEUE_POSITIONS):
	"""Give an after-commit job a known id and return its RQ id, else None."""
	try:
		if not _enqueue_flag("enqueue_after_commit", args, kwargs, positions=positions):
			return None
		# frappe may skip a deduplicated job, so its id cannot be tracked.
		if kwargs.get("deduplicate"):
			return None
		if not kwargs.get("job_id"):
			import frappe

			kwargs["job_id"] = frappe.generate_hash(length=20)
		return _bg.create_job_id(kwargs["job_id"])
	except Exception:
		return None


def _track_enqueued_job(session_uuid, job_id, method) -> None:
	"""Register an enqueued job as pending and record its parent recording."""
	import frappe

	from optimus import session as _profiler_session

	_profiler_session.register_pending_job(session_uuid, job_id)
	method_str = method if isinstance(method, str) else getattr(method, "__name__", str(method))
	parent = getattr(getattr(frappe.local, "_recorder", None), "uuid", None)
	_profiler_session.record_enqueued_job(session_uuid, job_id, method_str, parent)


def _warn_untracked_job(job, deferred_job_id, session_uuid, exc) -> None:
	"""Log a tracking failure as one deduplicated ERROR line, never into the caller's transaction.

	The line names the error class only, so a failed Redis connection does not leak its host.
	"""
	try:
		from optimus.safe_call import log_error_line

		error_type = type(exc).__name__
		try:
			job_id = getattr(job, "id", None) or deferred_job_id
		except Exception:
			job_id = deferred_job_id
		log_error_line(
			f"optimus: could not track job {job_id} for session {session_uuid}: {error_type}",
			dedupe_key=f"could not track a job ({error_type})",
		)
	except Exception:
		pass


def _patch_enqueue():
	"""Install the enqueue wrapper. No-ops when frappe isn't installed (e.g.
	running analyzer unit tests from a plain Python interpreter)."""
	try:
		import frappe
		import frappe.utils.background_jobs as _bg
	except ImportError:
		# Frappe isn't available we're probably running unit tests
		# or a standalone script. Nothing to patch.
		return

	if getattr(_bg.enqueue, "_profiler_patched", False):
		return

	_original_enqueue = _bg.enqueue
	_positions = _enqueue_positions(_original_enqueue)

	def _profiler_enqueue(method, *args, **kwargs):
		active = None
		tagging_error = None
		synchronous = _is_synchronous_enqueue(args, kwargs, _positions)
		try:
			# Lazy import to avoid circular dependency on app init.
			from optimus import session as _profiler_session

			user = getattr(frappe.session, "user", None) if hasattr(frappe, "session") else None
			if user and user != "Guest" and not _outside_user_flow(method, kwargs, getattr(frappe, "local", None)):
				active = _enqueue_session_for(user, _profiler_session)
				# Inline calls would pass the marker to the method as a kwarg.
				if active and not synchronous:
					# Inject our marker into the job kwargs. The before_job
					# hook will pop it before the method runs.
					kwargs["_profiler_session_id"] = active

				# Phase-2: independently propagate the line-profile run
				# UUID. A user can only have phase-1 OR phase-2 active at
				# any time (enforced at the API), but the two flags are
				# read-decoupled here so neither layer needs to know about
				# the other.
				try:
					from optimus.line_profile import capture as _lp_capture

					lp_active = _lp_capture.job_marker(user)
					if lp_active and not synchronous:
						kwargs["_lp_session_id"] = lp_active
				except Exception:
					# line_profiler not installed, or any other failure
					# phase 2 stays off for this job; phase 1 (if active)
					# still rides along.
					pass
		except Exception as exc:
			# Never break enqueue. The profiler is best-effort by design.
			tagging_error = type(exc).__name__
		if tagging_error:
			from optimus import safe_call

			safe_call.log_error_line(
				f"optimus: could not decide whether to tag an enqueued job ({tagging_error}); it runs untagged"
			)

		# enqueue_after_commit returns None, so pick the id ourselves.
		deferred_job_id = None
		if active and not synchronous:
			deferred_job_id = _preassign_deferred_job_id(args, kwargs, _bg, _positions)

		job = _original_enqueue(method, *args, **kwargs)

		# v0.6.0: register the RQ job id with the session so analyze waits
		# for it to finish before gathering recordings so jobs that get
		# picked up by a worker shortly after Stop aren't lost. `job` is
		# None for `now=True` inline jobs (nothing async to wait for). Never
		# track our own analyze job (it would deadlock the wait on itself).
		try:
			if active and not synchronous:
				job_id = getattr(job, "id", None) or deferred_job_id
				if job_id:
					_track_enqueued_job(active, job_id, method)
		except Exception as exc:
			_warn_untracked_job(job, deferred_job_id, active, exc)

		return job

	_profiler_enqueue._profiler_patched = True
	_profiler_enqueue.__wrapped__ = _original_enqueue

	# Patch BOTH locations: the canonical module attribute AND the
	# frappe.enqueue re-export at frappe/__init__.py:1590. They reference
	# the same function but Python module imports create separate bindings.
	_bg.enqueue = _profiler_enqueue
	frappe.enqueue = _profiler_enqueue


_patch_enqueue()


# ---------------------------------------------------------------------------
# frappe.recorder monkey-patch capture-time redaction (v0.7.x+)
# ---------------------------------------------------------------------------
# The Frappe recorder snapshots ``frappe.local.form_dict`` + ``request.headers``
# at ``Recorder.__init__`` and stores each ``frappe.db.sql`` call's
# post-substitution query string at ``Recorder.register``. Both writes land
# in Redis (``RECORDER_REQUEST_HASH``) verbatim, then get persisted into the
# ``Optimus Session`` DocType's JSON blobs at analyze. Customers who export
# the report or back up their DB have, in effect, exfiltrated raw passwords /
# tokens / cookies.
#
# Pre-v0.7.x+ the renderer ran ``_redact_sensitive`` / ``_redact_sql_literals``
# at render time as a last line of defense. That left a window where raw
# values existed in Redis + on disk. The architecture review (Critical Risk
# #1) called this out; this patch closes it by redacting at the earliest
# point we control when the Recorder captures.
#
# Patch surface:
#   - ``Recorder.__init__``: after the original sets ``self.form_dict`` /
#     ``self.headers``, walk them via ``redaction.redact_sensitive`` so the
#     values reach ``dump()`` already scrubbed.
#   - ``Recorder.register(data)``: before ``_original_register(data)``,
#     replace ``data["query"]`` with its redacted form so the SQL string
#     stored in ``self.calls`` never carried the original literal.
#
# Idempotent via the ``_profiler_patched`` marker (same pattern as
# ``_patch_enqueue``). Wrapped in ``try/except`` at every layer so a patch
# failure never breaks a customer's request degrades gracefully back to
# the renderer's defense-in-depth redaction.


def _failed_request_value():
	"""What a request field holds when its redaction failed. The literal of
	``redaction.OMITTED_COUNT_KEY`` is spelled out: this path runs when that module is broken."""
	return {"_optimus": "<REDACTED:redaction failed>", "_optimus_omitted": 1}


def _patch_recorder_config(_rec):
	"""Make ``RecorderConfig.retrieve`` return Frappe's defaults while Optimus forces its own
	recorder (``capture.record_forced`` sets ``frappe.local.optimus_forcing``). Frappe caches the
	Recorder UI's settings for 10 minutes and reads them even for a forced recorder; the
	stored settings are never touched. No-op when the shape is not Frappe 16's.
	"""
	config = getattr(_rec, "RecorderConfig", None)
	original = config.__dict__.get("retrieve") if config is not None else None
	if not isinstance(original, classmethod):
		return
	if getattr(original.__func__, "_profiler_patched", False):
		return

	def _retrieve(cls):
		import frappe

		if getattr(frappe.local, "optimus_forcing", False):
			return cls()
		return original.__func__(cls)

	_retrieve._profiler_patched = True
	config.retrieve = classmethod(_retrieve)


def _omit_unredacted_query(data):
	"""Last resort when redaction itself could not run: store no SQL instead of the raw text.
	The constants are imported here, not at the top, so a broken redaction module cannot stop the
	patch from loading; if even that import fails the query is emptied."""
	if not isinstance(data, dict) or data.get("query") is None:
		return
	try:
		from optimus.redaction import LITERALS_MASKED_KEY, OMITTED_SQL
	except Exception:
		data["query"] = ""
		return
	data["query"] = OMITTED_SQL
	data[LITERALS_MASKED_KEY] = True


def _omit_capture_fields(recorder):
	"""The redaction module could not be imported: store no request fields rather than raw ones."""
	if getattr(recorder, "form_dict", None) is not None:
		recorder.form_dict = _failed_request_value()
	if getattr(recorder, "headers", None) is not None:
		recorder.headers = _failed_request_value()
	try:
		import logging

		logging.getLogger("optimus").error("Optimus redaction module unavailable; request fields omitted")
	except Exception:
		pass


def _patch_recorder():
	"""Install capture-time redaction on Frappe's recorder. Idempotent via the
	``_profiler_patched`` marker; best-effort so a patch failure never breaks
	the request. Sensitive-list settings are read inside each wrap so changes
	to ``sensitive_sql_columns`` / ``sensitive_form_keys`` take effect on the
	next request without a bench restart.
	"""
	try:
		import frappe.recorder as _rec
	except ImportError:
		# Frappe isn't available running unit tests in a plain Python
		# interpreter. Match _patch_enqueue's silent no-op.
		return

	_patch_recorder_config(_rec)

	Recorder = getattr(_rec, "Recorder", None)
	if Recorder is None:
		return  # frappe shape changed; degrade gracefully

	# Defensive: skip if either method is missing (future Frappe version).
	if not hasattr(Recorder, "register") or not hasattr(Recorder, "__init__"):
		return
	if getattr(Recorder.register, "_profiler_patched", False):
		return  # already patched (idempotent re-import)

	_original_init = Recorder.__init__
	_original_register = Recorder.register

	from optimus.safe_call import best_effort

	def _settings_extras():
		from optimus.settings import get_config

		cfg = get_config()
		return (
			tuple(cfg.sensitive_form_keys or ()),
			tuple(cfg.sensitive_sql_columns or ()),
		)

	def _log_extras_failed(name):
		from optimus.redaction_extras import log_extras_failed

		log_extras_failed(name)

	def _read_extras():
		"""Read the live sensitive-list settings. Falls back to empty extras
		(defaults still apply) if settings can't be loaded."""
		import frappe

		# A config cache miss reads settings from the DB, and those queries re-enter register.
		if getattr(frappe.local, "optimus_reading_extras", False):
			return ((), ())
		frappe.local.optimus_reading_extras = True
		failed = []
		try:
			extras = best_effort(_settings_extras, None, on_error=failed.append)
		finally:
			frappe.local.optimus_reading_extras = False
		if extras is not None:
			return extras
		# The defaults still apply. Logged outside the handler; a logging failure is dropped.
		best_effort(lambda: _log_extras_failed(failed[0]), None)
		return ((), ())

	def _profiler_init(self, *args, **kwargs):
		_original_init(self, *args, **kwargs)
		if getattr(self, "cmd", None) is not None and not isinstance(self.cmd, str):
			self.cmd = ""
		# Each field is masked in its own pass: if one fails, the other still runs, and the failed
		# field keeps a placeholder, never its raw value. Our scrubber never breaks the request, and
		# neither does logging a failure of it. An RQ job timeout is the exception: best_effort raises
		# it again (the field then still holds its placeholder), so the job stops.
		try:
			from optimus import redaction
			from optimus.redaction_log import log_capture_failure
		except Exception:
			_omit_capture_fields(self)
			return
		failures = []
		path, cmd = getattr(self, "path", None), getattr(self, "cmd", None)
		# Any shape is walked, not only a dict, and fails closed to a marker. Both fields hold a
		# placeholder until their own pass has run, so an RQ job timeout raised anywhere below
		# leaves neither raw.
		raw = {name: getattr(self, name, None) for name in ("form_dict", "headers")}
		for name, value in raw.items():
			if value is not None:
				setattr(self, name, _failed_request_value())
		extra_keys = best_effort(
			lambda: _read_extras()[0], (), on_error=lambda name: failures.append(("settings", name))
		)
		flags = {
			"form_dict": {
				"mask_key": redaction.is_key_bearing_endpoint(path, cmd),
				"mask_code": redaction.is_oauth_callback(path, cmd),
			},
			"headers": {"header": True},
		}
		done = []
		for field, value in raw.items():
			if value is None:
				continue
			walked = best_effort(
				lambda: redaction.redact_sensitive_walk(value, extra_keys=extra_keys, **flags[field]),
				None,
				on_error=lambda name: failures.append((field, name)),
			)
			if walked is not None:
				done.append((field, *walked))
		raw = value = None
		omitted = sum(walk.omitted for _, _, walk in done)
		for field, value, _ in done:
			if omitted and isinstance(value, dict):
				value[redaction.OMITTED_COUNT_KEY] = omitted
				omitted = 0
			setattr(self, field, value)
		if omitted:
			# Neither is a dict: keep the count in a dict that holds the redacted value.
			field, value, _ = done[0]
			setattr(self, field, {redaction.OMITTED_COUNT_KEY: omitted, "_optimus_value": value})
		for field, name in failures:
			best_effort(lambda: log_capture_failure(field, name), None)

	def _mask_query(data):
		"""Mask ``data["query"]`` in place; any failure raises and the caller omits the query."""
		from optimus.dbdialect import redaction_dialect
		from optimus.redaction import LITERALS_MASKED_KEY, redact_sql_fail_closed
		from optimus.redaction_log import log_redaction_failure

		_, extra_cols = _read_extras()
		query = data.get("query") if isinstance(data, dict) else None
		if isinstance(query, str):
			data["query"], masked = redact_sql_fail_closed(
				query, extra_columns=extra_cols, dialect=redaction_dialect(), on_error=log_redaction_failure
			)
			if masked:
				data[LITERALS_MASKED_KEY] = True
		elif query is not None:
			_omit_unredacted_query(data)
		return True

	def _log_query_omitted(error_name):
		def _write():
			from optimus import safe_call

			safe_call.log_error_line(f"optimus: SQL redaction could not run ({error_name}); query omitted")

		best_effort(_write, None)

	def _profiler_register(self, data):
		# Fail closed: any ordinary failure stores no SQL and logs one line. An RQ job timeout is
		# raised again by best_effort and the query is never recorded.
		if not best_effort(lambda: _mask_query(data), False, on_error=_log_query_omitted):
			_omit_unredacted_query(data)
		return _original_register(self, data)

	_profiler_init._profiler_patched = True
	_profiler_init.__wrapped__ = _original_init
	_profiler_register._profiler_patched = True
	_profiler_register.__wrapped__ = _original_register

	Recorder.__init__ = _profiler_init
	Recorder.register = _profiler_register


_patch_recorder()


# ---------------------------------------------------------------------------
# sys.monitoring tool-2 startup probe (v0.7.x+) Critical Risk #3
# ---------------------------------------------------------------------------
# On Python 3.12+ line_profiler claims sys.monitoring.PROFILER_ID (tool 2).
# If a worker died mid line profiling without running its after_request finally
# (or hit the pre-6f66a43 teardown bug), tool 2 stays owned by
# "line_profiler" process-globally and the next request to that worker
# inherits the orphan AND gets line-traced. The pre-arm self-heal in
# optimus/line_profile/hooks.py covers Phase 2 paths but only fires when
# the NEXT Phase 2 request runs; every interim request between worker
# boot and that Phase 2 fire pays the line-trace tax.
#
# This probe runs ONCE at app-import (between _patch_recorder and
# _try_install_capture_wraps) and:
#
#   * Auto-reclaims tool 2 when it's owned by "line_profiler" the
#     worker-respawn-after-crash case and LOGS the recovery so the
#     event is visible in journalctl + Error Log.
#   * Logs LOUDLY when tool 2 is owned by an unknown component (third-
#     party profiler / debugger / future Python change), but does NOT
#     touch the tool. Phase 2 will conflict; the operator decides.
#   * Silent (and a no-op) on Python < 3.12 (no sys.monitoring) or when
#     nobody owns tool 2.
#
# Best-effort everywhere never raises out of the import path.


def _startup_probe_tool2() -> None:
	"""Detect a leaked sys.monitoring tool 2 at app-import: reclaim it when
	line_profiler owns it (worker crashed mid-run), log loudly when an unknown
	component does. Best-effort; never raises out of the import path."""
	try:
		import sys

		mon = getattr(sys, "monitoring", None)
		if mon is None:
			return  # Python < 3.12 nothing to probe
		pid = mon.PROFILER_ID
		owner = mon.get_tool(pid)
		if owner is None:
			return  # happy path: nobody owns it

		# Resolve a usable logger. Pre-frappe-init contexts (some bench
		# bootstrap modes, plain pytest) won't have frappe.logger ready;
		# degrade gracefully to print so the warning is still visible.
		try:
			import frappe

			log = frappe.logger("optimus").error
		except Exception:
			log = print

		if owner == "line_profiler":
			log(
				"optimus._startup_probe_tool2: reclaiming line_profiler "
				"orphan on sys.monitoring tool 2 (worker died mid line profiling). "
				"Auto-released; next line profiling run starts clean."
			)
			try:
				mon.set_events(pid, 0)
				mon.free_tool_id(pid)
			except Exception:
				pass
		else:
			log(
				f"optimus._startup_probe_tool2: sys.monitoring tool 2 is "
				f"already owned by {owner!r} at app-import. Line profiling will "
				f"conflict; check for a third-party profiler / debugger."
			)
	except Exception:
		# Probe failure must never break app load. Best-effort log + return.
		try:
			import frappe

			frappe.log_error(title="optimus._startup_probe_tool2")
		except Exception:
			pass


_startup_probe_tool2()


# v0.3.0: install sidecar wraps for redundant-call detection.
# Idempotent safe to call multiple times. Wraps are activation-gated
# at call time so they're no-ops for non-recording users.
#
# Both layers are wrapped in try/except: the install itself, AND the
# logging fallback. In test contexts that stub `frappe` with a minimal
# fake module (e.g. test_enqueue_patch.py), `install_wraps()` may raise
# because `frappe.permissions` / `frappe.utils.redis_wrapper` aren't
# present, AND `frappe.log_error` may not exist either. Both failures
# are silent the v0.2.0 enqueue patch above uses the same defensive
# pattern (`pass` on any exception) for the same reason.
#
# v0.5.3: we ONLY install at module-import if frappe is already
# fully loaded (i.e. `frappe._`: the translation function is
# available). Otherwise the install is deferred. This guards against
# the bench test runner importing optimus during its own
# bootstrap, while `frappe/__init__.py` is still executing in that
# state a later call to `frappe.get_doc(...)` through our wrap hits
# `frappe.utils.nestedset` which does `from frappe import _` at
# module-top and blows up with
# ``ImportError: cannot import name '_' from 'frappe'``. Deferring
# means the wraps install on first hook invocation (before_request /
# before_job) via the installer in ``hooks_callbacks``, by which
# time frappe is fully initialized.



def _try_install_file_input_guard() -> bool:
	from optimus.managed import install_file_input_guard
	return install_file_input_guard()


def _try_install_capture_wraps() -> bool:
	"""Install the sidecar wraps. Returns True if installed, False if deferred
	(frappe still bootstrapping) or errored. Idempotent (the capture module
	guards against double-wrap).
	"""
	try:
		import frappe
	except ImportError:
		# No frappe at all (unit-test Python interpreter). No-op.
		return False

	# Frappe bootstrap in progress? The `_` translator is the last
	# thing frappe/__init__.py defines that nestedset imports
	# if it's missing, wrap-install could cascade into a partial-
	# init ImportError. Defer until hooks fire.
	if not hasattr(frappe, "_"):
		return False

	_try_install_file_input_guard()

	try:
		from optimus import capture

		capture.install_wraps()
		return True
	except Exception:
		try:
			frappe.log_error(title="optimus capture.install_wraps")
		except Exception:
			pass  # never let a logging failure break app load
		return False


# Best-effort: install now if frappe is ready; otherwise the
# before_request / before_job hooks will trigger the deferred install
# on first request.
_try_install_capture_wraps()


# ---------------------------------------------------------------------------
# v0.12.0: Redis schema-version sentinel
# ---------------------------------------------------------------------------
# Write the current SCHEMA_VERSION to ``optimus:schema_version`` at app
# import so future migration paths can detect upgrades. Idempotent
# overwrites the sentinel on every boot. Best-effort: a Redis hiccup
# must never break app load, same discipline as ``_startup_probe_tool2``
# and ``_try_install_capture_wraps`` above. See
# :mod:`optimus.redis_schema` for the contract.
def _write_schema_sentinel() -> None:
	try:
		from optimus import redis_schema

		redis_schema.write_schema_sentinel()
	except Exception:
		# Sentinel write isn't strictly required for normal operation
		# (no read path uses it yet). Silently degrade.
		pass


_write_schema_sentinel()
