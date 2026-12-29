"""Durable line profiling delivery and ownership.

SQL reserves each analysis generation before enqueue and fences every write.
Redis only delivers jobs. A crashed analysis requires a bounded explicit retry;
queue redelivery never repeats a claimed generation. No request runs analysis.
"""

import json
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import timedelta

import frappe
from frappe import _

from optimus import ai_fix, queue_protocol, safe_call, sql_work
from optimus import ai_refresh_store as store

TABLE = "Optimus Phase Two Run"
QUEUE_SECONDS = queue_protocol.QUEUE_SECONDS
JOB_SECONDS = 1500
LEASE_SECONDS = JOB_SECONDS + 120
# After the results are saved only the report step remains, so recovery needs not wait a full job lease.
RENDER_LEASE_SECONDS = 600
MAX_ATTEMPTS = 4
# An expired recording that has samples is retried on each janitor sweep while its sample count or
# admission is unavailable for a passing reason; this long past the run's start plus the recording
# bound it is failed, samples kept (they then expire by themselves after capture.DATA_TTL_SECONDS).
EXPIRED_RETRY_MINUTES = 60
# Refusals that clear by themselves: the next sweep may admit the run.
PASSING_REFUSALS = frozenset({"busy", "ai_refresh", "not_ready"})
EXPIRED_NOT_ANALYZED = (
	"Line profiling was left recording and then stopped, but its analysis could not start. "
	"Retry analysis while its captured input is available, or record a new pass."
)
# analyze_render_pending: Analyzing = results saved, report not attached yet; Ready = report update still owed.
JOURNAL_FIELDS = (
	"recording_user",
	"analyze_generation", "analyze_requested_by", "analyze_worker_token", "analyze_lease_until",
	"analyze_dispatch_at", "analyze_dispatch_pending", "analyze_attempts", "analyze_render_pending",
)
_RESULT_SAVE = ContextVar("optimus_phase2_result_save", default=False)
_CAPTURE_CREATION = ContextVar("optimus_phase2_capture_creation", default=None)


def runs_counted_by_limit(rows) -> int:
	"""Runs that use up phase2_max_runs_per_session; Failed runs hold no results."""
	return sum(1 for row in rows or []
		if (row.get("status") if isinstance(row, dict) else getattr(row, "status", None)) != "Failed")


def _at_run_cap(docname) -> bool:
	"""Rechecked under the parent lock: a retried Failed run counts again, so it needs a free slot."""
	from optimus.settings import get_config

	cap = get_config().phase2_max_runs_per_session
	rows = frappe.db.get_values(TABLE, {"parent": docname}, ["status"], as_dict=True)
	return cap > 0 and runs_counted_by_limit(rows) >= cap


@contextmanager
def capture_creation(parent, run_uuid, user):
	"""Allow only the new capture row admitted by the server under its lock."""
	token = _CAPTURE_CREATION.set((parent, run_uuid, user))
	try:
		yield
	finally:
		_CAPTURE_CREATION.reset(token)


def _validate_journal_row(row, before):
	if (not before and _CAPTURE_CREATION.get() == (row.get("parent"), row.get("run_uuid"), row.get("recording_user"))
		and row.get("recording_user") and row.get("status") == "Recording"
		and row.get("parenttype") == "Optimus Session" and row.get("parentfield") == "phase_2_runs"
		and not any(row.get(key) for key in (*JOURNAL_FIELDS[1:], "results_json", "warnings_json", "total_ms", "ended_at"))):
		return
	fields = JOURNAL_FIELDS
	if any(row.get(key) or before.get(key) for key in JOURNAL_FIELDS):
		fields += ("run_uuid", "parent", "parenttype", "parentfield", "picks_json", "started_at")
		if not _RESULT_SAVE.get():
			fields += ("status", "results_json", "warnings_json", "total_ms", "ended_at")
	if any((row.get(key) or None) != (before.get(key) or None) for key in fields):
		raise frappe.ValidationError(_("Line profiling analysis state is managed by the server."))


def validate_child_journal(doc):
	# REST can save a child before it saves the parent. Parent-only validation
	# would see the already-changed database row and miss the forged state.
	_validate_journal_row(doc, doc.get_doc_before_save() or {})


def protect_child_journal(doc):
	if any(doc.get(key) for key in JOURNAL_FIELDS):
		raise frappe.ValidationError(_("Line profiling analysis state is managed by the server."))


def validate_parent_journal(doc):
	"""Read-only metadata is a UI hint; reject forged state on every parent save.

	Queue transitions use SQL under ownership locks. Ordinary edits (including
	System Manager edits) may neither change nor remove that internal state.
	"""
	old = doc.get_doc_before_save()
	previous = {row.get("name"): row for row in (old.phase_2_runs or [])} if old else {}
	for row in doc.phase_2_runs or []:
		before = previous.pop(row.get("name"), {})
		_validate_journal_row(row, before)
	if any(any(row.get(key) for key in JOURNAL_FIELDS) for row in previous.values()):
		raise frappe.ValidationError(_("Line profiling analysis state is managed by the server."))


def retryable_runs(rows) -> list[str]:
	"""Run uuids a manual retry can still admit: a live analysis to attach to, or retries left,
	captured input present and, for a Failed run, room under the run limit."""
	from optimus.line_profile import capture
	from optimus.settings import get_config

	cap = get_config().phase2_max_runs_per_session
	at_cap = cap > 0 and runs_counted_by_limit(rows) >= cap
	unfinished = [row for row in rows or [] if row.run_uuid and row.status in ("Analyzing", "Failed")]
	live = {row.run_uuid for row in unfinished if is_live(row)}
	candidates = [row.run_uuid for row in unfinished if row.run_uuid not in live
		and (row.analyze_attempts or 0) < MAX_ATTEMPTS and not (at_cap and row.status == "Failed")]
	try:
		kept = capture.runs_with_input(candidates)
	except Exception:
		kept = set(candidates)  # Fail open: the form still loads and the retry endpoint rechecks the input.
	return [row.run_uuid for row in unfinished if row.run_uuid in live or row.run_uuid in kept]


def is_live(row, now=None) -> bool:
	"""An Analyzing run whose generation still holds its lease; a retry attaches to it."""
	return bool(row and row.get("status") == "Analyzing" and row.get("analyze_generation")
		and (row.get("analyze_lease_until") or 0) > (_now() if now is None else now))


class MissingInput(ValueError):
	"""Captured line profiling data expired or is malformed; do not save empty results."""


class InputChanged(ValueError):
	"""A concurrent capture completion changed the snapshot; retry after it ends."""


class Phase2Failed(RuntimeError):
	"""A fixed, body-free worker error; details use the scrubbed log boundary."""


def _now():
	return time.time()


def _stamp():
	from frappe.utils import now_datetime

	return now_datetime()


def _locked(docname, run_uuid, *, wait=True):
	parent = store.read_row("Optimus Session", docname, lock=True, wait=wait)
	row = frappe.db.get_value(TABLE, {"parent": docname, "run_uuid": run_uuid}, "*", as_dict=True, for_update=True, wait=wait)
	return parent, row


def _write(row, **values):
	frappe.db.set_value(TABLE, row["name"], values, update_modified=False)
	row.update(values)
	# Reject stale Desk saves that loaded the parent before this transition.
	sql_work.touch_session(frappe.db, row["parent"])


def _authorized(parent, user):
	from optimus.permissions import may_act_on_session, refresh_worker_permissions

	if not user or user == "Guest" or not frappe.db.get_value("User", user, "enabled"):
		return False
	refresh_worker_permissions(user, framework=frappe)
	if user != "Administrator" and not {"System Manager", "Optimus User"}.intersection(frappe.get_roles(user)):
		return False
	return may_act_on_session(
		user=user, owner=parent.get("owner") or "",
		can_read=bool(frappe.has_permission("Optimus Session", "read", parent["name"], user=user)),
		can_write=bool(frappe.has_permission("Optimus Session", "write", parent["name"], user=user)),
	)


def _force_stop_capture(docname, run_uuid, user):
	"""Fence only this user's still-recording generation under the parent lock."""
	parent, row = _locked(docname, run_uuid)
	if not parent or not row or row["status"] != "Recording":
		return False
	if (row.get("recording_user") or parent.get("user")) != user:
		return False
	_write(row, status="Failed", analyze_dispatch_pending=0,
		warnings_json=json.dumps(["Capture stopped by its recording user. Retry analysis while input is available, or record a new pass."]))
	return True


def _capture_candidates(user):
	query = """SELECT c.parent, c.run_uuid FROM `tabOptimus Phase Two Run` c
		INNER JOIN `tabOptimus Session` s ON c.parent = s.name
		WHERE c.status = 'Recording' AND (c.recording_user = %(user)s OR
			((c.recording_user IS NULL OR c.recording_user = '') AND s.user = %(user)s))
		ORDER BY c.creation, c.name LIMIT 100"""
	return frappe.db.multisql({"mariadb": query, "postgres": query.replace("`", '"')},
		{"user": user}, as_dict=True)


def stop_captures(captures, *, cleanup=False):
	"""Post-commit Redis compensation. A stale stop cannot delete a newer run."""
	from optimus.line_profile import capture
	cleared, failed = False, 0
	for run_uuid, user in captures:
		guard = safe_call.InterruptGuard(base=True)
		failure_type = None
		try:
			with guard:
				cleared = capture.stop_line_profile_pass(run_uuid, user) or cleared
				if cleanup:
					capture.cleanup_run(run_uuid)
		except Exception as exc:
			failure_type = type(exc).__name__
		if guard.pending():
			raise guard.interrupt()
		if failure_type:
			failed += 1
			_log("optimus ai line profiling capture recovery", RuntimeError(failure_type))
	return bool(cleared), failed


def force_stop_captures(user):
	"""Bounded recovery, including an orphaned Redis pointer with no SQL row."""
	from optimus.line_profile import capture
	_identity(user)
	_transaction(lambda: None)
	rows = _capture_candidates(user)
	active = capture.is_active(user, fresh=True)
	_transaction(lambda: None)
	stopped = []
	for row in rows:
		if _retry_sql(lambda: _force_stop_capture(row["parent"], row["run_uuid"], user)):
			stopped.append((row["run_uuid"], user))
	failed_rows = len(stopped)
	if active and (active, user) not in stopped:
		stopped.append((active, user))
	# An explicit retry may claim a Failed row as soon as the SQL commit
	# finishes. Keep input for that retry; its bounded TTL handles retention.
	cleared, cleanup_failed = stop_captures(stopped)
	return {"cleared_active_flag": cleared, "prior_run_uuid": active,
		"rows_marked_failed": failed_rows, "cleanup_failed": cleanup_failed}


def _admit(docname, session_uuid, run_uuid, requested_by, *, generation, now, from_recording=False, workers=True):
	"""Caller commits this reservation before dispatch, under the AI mutex."""
	reason = store.lock_phase2_parent(docname, now=now)
	if reason:
		return {"status": "refused", "reason": reason}
	parent, row = _locked(docname, run_uuid)
	if not row or parent.get("session_uuid") != session_uuid:
		return {"status": "refused", "reason": "not_found"}
	if not _authorized(parent, requested_by):
		return {"status": "refused", "reason": "permission"}
	if is_live(row, now):
		return {"status": "already_running", "run": row}
	if row["status"] not in ({"Recording"} if from_recording else {"Analyzing", "Failed"}):
		return {"status": "refused", "reason": "not_retryable"}
	attempts = row.get("analyze_attempts") or 0
	if type(attempts) is not int or not 0 <= attempts < MAX_ATTEMPTS:
		return {"status": "refused", "reason": "retry_limit"}
	if row["status"] == "Failed" and not from_recording and _at_run_cap(docname):
		return {"status": "refused", "reason": "run_limit"}
	if workers is not True:
		if row["status"] != "Failed":
			message = ("Line profiling needs a worker listening on the long queue. Start a worker and retry analysis while the captured input is available."
				if workers is False else "Line profiling worker availability could not be checked. Check Redis and the long queue worker, then retry analysis.")
			_write(row, status="Failed", analyze_dispatch_pending=0, warnings_json=json.dumps([message]))
		return {"status": "refused", "reason": "no_worker" if workers is False else "queue_unavailable"}
	_write(row, status="Analyzing", analyze_generation=generation, analyze_requested_by=requested_by,
		analyze_worker_token=None, analyze_attempts=attempts + 1, analyze_lease_until=now + QUEUE_SECONDS,
		analyze_dispatch_at=0, analyze_dispatch_pending=1, analyze_render_pending=0,
		**({"results_json": None} if row.get("analyze_render_pending") else {}))
	return {"status": "queued", "run": row}


def _claim(docname, run_uuid, generation, worker_token, *, now):
	parent, row = _locked(docname, run_uuid)
	if not (
		parent and parent["status"] == "Ready" and row and row["status"] == "Analyzing"
		and generation and row.get("analyze_generation") == generation
		and not row.get("analyze_worker_token") and queue_protocol.lease_alive(row.get("analyze_lease_until"), now)
	):
		return None
	if not _authorized(parent, row.get("analyze_requested_by")):
		_write(row, status="Failed", analyze_dispatch_pending=0,
			warnings_json=json.dumps(["Line profiling analysis refused: permission changed. Recheck session access."]))
		return None
	_write(row, analyze_worker_token=worker_token, analyze_dispatch_pending=0, analyze_lease_until=now + LEASE_SECONDS)
	return {**row, "session_uuid": parent["session_uuid"]}


def _owns(row, run, now):
	return bool(row and row["status"] == "Analyzing" and run.get("analyze_worker_token")
		and queue_protocol.owner_matches(row.get("analyze_worker_token"), run["analyze_worker_token"], row.get("analyze_lease_until"), now)
		and row.get("analyze_generation") == run["analyze_generation"])


def _complete(run, *, now, persist):
	parent, row = _locked(run["parent"], run["run_uuid"])
	if not (
		_owns(row, run, now) and not row.get("analyze_render_pending") and parent and parent["status"] == "Ready"
		and parent.get("session_uuid") == run["session_uuid"]
		and _authorized(parent, row.get("analyze_requested_by"))
	):
		return False
	# The callback must not commit: the findings and child outcome are one unit.
	token = _RESULT_SAVE.set(True)
	try:
		persist()
	finally:
		_RESULT_SAVE.reset(token)
	# The pending flag marks saved results; Ready is set by _finish once the report is attached.
	_write(row, analyze_dispatch_pending=0, analyze_render_pending=1, analyze_lease_until=now + RENDER_LEASE_SECONDS)
	return True


def _finish(run, *, render_failed):
	"""Flip this generation's saved run to Ready; False if it is not ours or already done."""
	_parent, row = _locked(run["parent"], run["run_uuid"])
	ours = (row and row.get("analyze_render_pending") and row.get("analyze_generation") == run["analyze_generation"]
		and row.get("analyze_worker_token") == run["analyze_worker_token"])
	if ours and row["status"] == "Ready" and not render_failed:
		# Recovery completed the run while this render was still live; the report did get attached.
		_write(row, analyze_render_pending=0)
		return False
	if not (ours and row["status"] == "Analyzing"):
		return False
	_write(row, status="Ready", ended_at=_stamp(), analyze_render_pending=int(render_failed))
	return True


def _fail(run, *, now, reason):
	_parent, row = _locked(run["parent"], run["run_uuid"])
	if not _owns(row, run, now) or row.get("analyze_render_pending"):
		return False
	message = (
		"Line profiling samples changed during analysis. Wait for capture requests to finish, then retry analysis."
		if reason == "input_changed" else
		"Line profiling input is missing or invalid. Record a new line-profile pass."
		if reason == "input_missing" else
		"Line profiling analysis failed or was interrupted. Retry analysis while its captured input is available."
	)
	_write(row, status="Failed", analyze_dispatch_pending=0, warnings_json=json.dumps([message]))
	return True


def _completed(run):
	"""Read back this worker's committed outcome after a lost acknowledgement."""
	parent, row = _locked(run["parent"], run["run_uuid"])
	return bool(parent and parent.get("session_uuid") == run["session_uuid"] and row
		and (row["status"] == "Ready" or row.get("analyze_render_pending"))
		and row.get("analyze_generation") == run["analyze_generation"]
		and row.get("analyze_worker_token") == run["analyze_worker_token"])


def _save_results(run, persist):
	guard = safe_call.InterruptGuard(base=True)
	failure = None
	try:
		with guard:
			return _retry_sql(lambda: _complete(run, now=_now(), persist=persist))
	except Exception as exc:
		failure = exc
	if guard.pending():
		failure = persist = None
		raise guard.interrupt()
	# Do not recompute or retry persistence after an ambiguous ordinary failure.
	# The exact committed generation is authoritative; a failed read stays failed.
	if _retry_sql(lambda: _completed(run)):
		return True
	raise failure


def _log(title, failure):
	ai_fix.log_ai_failure(title, failure)
	_transaction(lambda: None)


def _identity(*values):
	if any(not isinstance(value, str) or not value or len(value) > 140 for value in values):
		raise ValueError("Invalid line profiling identity")


def request(docname, session_uuid, run_uuid, requested_by, *, from_recording=False):
	"""Gated callers admit one durable generation; SQL survives queue failure."""
	_identity(docname, session_uuid, run_uuid, requested_by)
	_transaction(lambda: None)
	workers = _workers_listening(docname)
	_transaction(lambda: None)  # Finish any availability log/settings read view before admission locks.
	def admission():
		sql_work.bound_http_lock_wait(frappe.db)
		return _admit(docname, session_uuid, run_uuid, requested_by,
			generation=uuid.uuid4().hex, now=_now(), from_recording=from_recording, workers=workers)
	try:
		out = _retry_sql(admission, retry_lock_waits=False)
	except Exception as exc:
		if not store.is_lock_unavailable(exc):
			raise
		out = {"status": "refused", "reason": "busy"}
	if out["status"] in {"queued", "already_running"}:
		_notify({**out["run"], "session_uuid": session_uuid}, "phase_2_run_analyzing")
		_dispatch(out["run"])
	response = {
		"run_uuid": run_uuid, "session_uuid": session_uuid, "ran_inline": False,
		"status": "Analyzing" if out["status"] in {"queued", "already_running"} else "Refused",
		"reason": out.get("reason"),
	}
	if response["status"] == "Refused":
		response["message"] = {
			"no_worker": _("Line profiling needs a worker listening on the long queue. Start a worker and retry analysis."),
			"queue_unavailable": _("Line profiling worker availability could not be checked. Check Redis and the long queue worker, then retry analysis."),
			"busy": _("The session is busy. Wait a moment and retry line profiling analysis."),
			"retry_limit": _("This line profiling run has reached its four-attempt limit. Record a new line-profile pass."),
			"permission": _("Your permission to update this session changed. Recheck session access."),
			"ai_refresh": _("Wait for the AI refresh to finish or cancel it before retrying line profiling."),
			"not_ready": _("The session is no longer Ready. Reload it before retrying line profiling."),
			"not_retryable": _("This line profiling run cannot be retried in its current state. Reload the session."),
			"not_found": _("This line profiling run is no longer available. Reload the session."),
		}.get(out.get("reason"), _("Line profiling analysis could not start. Reload the session to check its status."))
	return response


def _workers_listening(docname):
	from frappe.utils.background_jobs import get_queue, get_workers

	from optimus.analyze import _run_ai_step

	listening, failed = _run_ai_step(lambda: bool(get_workers(queue=get_queue("long"))),
		title="optimus ai line profiling worker availability", docname=docname)
	return None if failed else listening


def _prepare_dispatch(run, *, now):
	parent, row = _locked(run["parent"], run["run_uuid"], wait=False)
	if not (parent and row and row["status"] == "Analyzing" and row.get("analyze_dispatch_pending")
		and not row.get("analyze_worker_token") and row.get("analyze_generation")
		and row.get("analyze_generation") == run.get("analyze_generation")
		and (row.get("analyze_lease_until") or 0) > now
		and queue_protocol.dispatch_due(row.get("analyze_lease_until"), row.get("analyze_dispatch_at"), now, store.DISPATCH_INTERVAL)):
		return None
	_write(row, analyze_dispatch_at=now)
	return {**row, "session_uuid": parent["session_uuid"]}


def _enqueue(run):
	enqueue = getattr(frappe.enqueue, "__wrapped__", frappe.enqueue)
	_transaction(lambda: enqueue(
		"optimus.line_profile.analyzer.run_analyze", queue="long", timeout=JOB_SECONDS,
		is_async=True, enqueue_after_commit=True, deduplicate=True,
		job_id=f"optimus-phase2-{run['analyze_generation']}",
		session_uuid=run["session_uuid"], run_uuid=run["run_uuid"], generation=run["analyze_generation"],
	))


def _dispatch(run):
	guard = safe_call.InterruptGuard(base=True)
	failure = None
	try:
		with guard:
			pending = _retry_sql(lambda: _prepare_dispatch(run, now=_now()), retry_lock_waits=False)
			if pending:
				_enqueue(pending)
	except Exception as exc:
		failure = exc
	if guard.pending():
		failure = None
		raise guard.interrupt()
	if failure is not None:
		if store.is_lock_unavailable(failure):
			return  # Durable intent remains pending for a later scheduler pass.
		_log("optimus ai line profiling enqueue", failure)


def _legacy_generation(docname, session_uuid, run_uuid):
	"""Adopt only an old queued delivery, never a completed/claimed generation."""
	reason = store.lock_phase2_parent(docname, now=_now())
	if reason:
		return None
	parent, row = _locked(docname, run_uuid)
	if not row or row["status"] != "Analyzing" or row.get("analyze_generation"):
		return None
	out = _admit(docname, session_uuid, run_uuid, parent.get("owner"), generation=uuid.uuid4().hex, now=_now())
	return out.get("run", {}).get("analyze_generation")


def run(session_uuid, run_uuid, *, generation=None):
	"""Worker entry. Analysis is pure work between a committed claim and save."""
	from optimus.analyze import queue_analyze_time_ai
	from optimus.line_profile import analyzer, capture

	_identity(session_uuid, run_uuid)
	if generation is not None:
		_identity(generation)
	guard = safe_call.InterruptGuard(base=True)
	run_row = failure = None
	previous = getattr(frappe.local, "optimus_analyzing", False)
	frappe.local.optimus_analyzing = True
	try:
		with guard:
			docname = frappe.db.get_value("Optimus Session", {"session_uuid": session_uuid}, "name")
			_transaction(lambda: None)
			if not docname:
				return
			if generation is None:
				generation = _retry_sql(lambda: _legacy_generation(docname, session_uuid, run_uuid))
				if not generation:
					return
			run_row = _retry_sql(lambda: _claim(docname, run_uuid, generation, uuid.uuid4().hex, now=_now()))
			if not run_row:
				return
			if run_row["session_uuid"] != session_uuid:
				raise Phase2Failed("Line profiling session changed")
			_notify(run_row, "phase_2_run_analyzing")
			results, result, total_ms = analyzer._compute_run(docname, run_uuid)
			_transaction(lambda: None)
			saved = _save_results(run_row, lambda: analyzer._persist_run(
				docname, run_uuid, results, result, total_ms,
			))
			if saved:
				# This is outside the result transaction. Failure cannot revert a
				# completed generation; even an ambiguous COMMIT is fenced by Ready.
				from optimus.analyze import _run_ai_step
				_run_ai_step(lambda: _postprocess(run_row), title="optimus ai line profiling postprocess", docname=docname)
				_run_ai_step(lambda: capture.cleanup_run(run_uuid), title="optimus ai line profiling input cleanup", docname=docname)
				queue_analyze_time_ai(docname)
	except Exception as exc:
		failure = exc
	finally:
		frappe.local.optimus_analyzing = previous
	if failure is not None or guard.pending():
		cleanup_error = None
		try:
			with guard:
				frappe.db.rollback()
				if run_row:
					changed = _retry_sql(lambda: _fail(run_row, now=_now(),
						reason="input_changed" if isinstance(failure, InputChanged) else "input_missing" if isinstance(failure, MissingInput) else "failed"))
					if changed:
						_notify(run_row, "phase_2_run_failed")
		except Exception as exc:
			cleanup_error = exc
		try:
			with guard:
				if failure is not None:
					_log("optimus ai line profiling worker", failure)
				if cleanup_error is not None:
					_log("optimus ai line profiling recovery", cleanup_error)
		except Exception:
			# SQL state (or its lease expiry) remains the visible recovery path.
			# A logging outage must never replace a pending hard interrupt.
			pass
		finally:
			failure = cleanup_error = run_row = result = results = None
		if guard.pending():
			raise guard.interrupt()
		raise Phase2Failed("Line profiling analysis failed; saved profiling results are retained")


def _render(run):
	from optimus.report_refresh import render_report

	render_report(run["parent"])


def _postprocess(run):
	guard = safe_call.InterruptGuard(base=True)
	failure = None
	try:
		with guard:
			_render(run)
	except Exception as exc:
		failure = exc
	if guard.pending():
		failure = None
		raise guard.interrupt()
	if failure is not None:
		_log("optimus ai line profiling report", failure)
	if _retry_sql(lambda: _finish(run, render_failed=failure is not None)):
		_notify({**run, "analyze_render_pending": failure is not None}, "phase_2_run_ready")


def _notify(run, event):
	from optimus.line_profile.analyzer import _publish

	_publish(event, {
		"session_uuid": run["session_uuid"], "run_uuid": run["run_uuid"],
		"parent": run["parent"], "user": run.get("analyze_requested_by"),
		"render_pending": bool(run.get("analyze_render_pending")),
		**({"error": "Analysis did not finish. Open the session for details and Retry Analyze."} if event == "phase_2_run_failed" else {}),
	})


def _recover(docname, run_uuid, *, now):
	_parent, row = _locked(docname, run_uuid, wait=False)
	if not row or row["status"] != "Analyzing" or not row.get("analyze_generation"):
		return False
	if (row.get("analyze_lease_until") or 0) > now:
		return False
	if row.get("analyze_render_pending"):
		# Results were saved; only the report step stalled, so complete the run.
		_write(row, status="Ready", ended_at=_stamp(), analyze_render_pending=1)
		return "Ready"
	_write(row, status="Failed", analyze_dispatch_pending=0, warnings_json=json.dumps([
		"Line profiling analysis expired before completion. Retry analysis while its captured input is available."
	]))
	return "Failed"  # _recover returns False (untouched), "Ready" (saved results kept) or "Failed".


def recover_pending():
	"""Bounded scheduler scan. Keep input for explicit retries, never rerun work."""
	from optimus.analyze import _run_ai_step
	from optimus.journal_schema import ready

	if not ready(frappe, {TABLE: JOURNAL_FIELDS}):
		return
	_result, failed = _run_ai_step(_recover_pending, title="optimus ai line profiling queue recovery")
	if failed:
		raise Phase2Failed("Line profiling queue recovery failed; committed work is retained")


def _recover_pending():
	now = _now()
	rows = frappe.get_all(TABLE, filters={"status": "Analyzing", "analyze_generation": ["is", "set"],
		"analyze_lease_until": ["<=", now]},
		fields=["parent", "run_uuid", "analyze_generation", "analyze_requested_by"], order_by="analyze_lease_until asc", limit_page_length=100)
	_transaction(lambda: None)
	for row in rows:
		if not row.get("analyze_generation"):
			continue  # The legacy janitor handles jobs queued before this upgrade.
		try:
			changed = _retry_sql(lambda: _recover(row["parent"], row["run_uuid"], now=_now()), retry_lock_waits=False)
		except Exception as exc:
			if store.is_lock_unavailable(exc):
				continue
			raise
		if changed:
			row["session_uuid"] = frappe.db.get_value("Optimus Session", row["parent"], "session_uuid")
			if changed == "Ready":
				safe_call.log_error_line(
					f"optimus line profiling run {row['run_uuid']} completed by recovery; report update pending",
					dedupe_key="line profiling run completed by recovery",
				)
				_notify({**row, "analyze_render_pending": 1}, "phase_2_run_ready")
			elif changed == "Failed":
				_notify(row, "phase_2_run_failed")
	# Separate scans prevent many live workers from hiding undelivered jobs.
	rows = frappe.get_all(TABLE, filters={"status": "Analyzing", "analyze_dispatch_pending": 1,
		"analyze_lease_until": [">", now]}, fields=["parent", "run_uuid", "analyze_generation"],
		order_by="analyze_dispatch_at asc", limit_page_length=100)
	_transaction(lambda: None)
	for row in rows:
		_dispatch(row)


def expire_legacy(docname, run_uuid, *, status, cutoff, samples=False):
	"""Recheck stale candidates under locks, without spoiling a newer retry.

	A Recording run that captured samples is not failed: it returns "analyze" so
	the caller can stop capture and queue analysis, as the Stop button does. An
	unknown sample count (samples=None) returns "retry" and leaves the run for the
	next sweep. Both give way to Failed once the run is EXPIRED_RETRY_MINUTES past expiry.
	That Failed run says its analysis could not start (EXPIRED_NOT_ANALYZED) and its Redis
	samples are not deleted, so Retry Analyze works while they last (their own TTL); only a
	run known to have no samples fails with the "record a new pass" text and is cleaned up.
	"""
	_parent, row = _locked(docname, run_uuid)
	if (not row or row["status"] != status or row.get("analyze_generation")
		or not row.get("modified") or row["modified"] >= cutoff):
		return False
	if status not in {"Recording", "Analyzing"}:
		return False
	if status == "Analyzing" and row.get("results_json"):
		_write(row, status="Ready", ended_at=_stamp(), analyze_render_pending=1)
		return True
	has_input = status == "Recording" and samples is not False
	if has_input and not _gave_up(row, cutoff):
		return "analyze" if samples else "retry"
	if has_input:
		_log_gave_up(run_uuid)
	message = (
		EXPIRED_NOT_ANALYZED if has_input else
		"Line profiling recording expired. Record a new line-profile pass and stop it after reproducing the flow."
		if status == "Recording" else
		"Line profiling analysis timed out or crashed. Retry analysis while its captured input is available."
	)
	_write(row, status="Failed", warnings_json=json.dumps([message]))
	return True


def _gave_up(row, cutoff):
	"""Whether the run began more than the recording bound plus EXPIRED_RETRY_MINUTES ago.

	started_at is set once when the run starts; a row's modified moves whenever its parent
	session is saved, so it would restart the clock. Legacy rows without it use modified.
	"""
	return (row.get("started_at") or row["modified"]) < cutoff - timedelta(minutes=EXPIRED_RETRY_MINUTES)


def _log_gave_up(run_uuid):
	"""One deduplicated ERROR line (Frappe drops lower levels in production); outside any except."""
	from optimus.safe_call import log_error_line

	log_error_line(f"optimus line profiling run {run_uuid} expired and was failed without analysis; its samples are kept for Retry Analyze")


def _fail_expired(docname, run_uuid):
	"""Fail a still-Recording expired run that analysis would not take; its samples stay."""
	_parent, row = _locked(docname, run_uuid)
	if not row or row["status"] != "Recording":
		return False
	_log_gave_up(run_uuid)
	_write(row, status="Failed", analyze_dispatch_pending=0, warnings_json=json.dumps([EXPIRED_NOT_ANALYZED]))
	return True


def analyze_expired(docname, run_uuid, *, cutoff):
	"""Analyze what an expired recording captured, as Stop does.

	Capture stops first. A refusal that will not clear by itself fails the run
	but keeps its samples, so a user who can act can retry while they last. A
	passing refusal (PASSING_REFUSALS) leaves the run Recording for the next sweep
	until it is EXPIRED_RETRY_MINUTES past expiry.
	"""
	from optimus.line_profile import capture

	parent = frappe.db.get_value("Optimus Session", docname, ["session_uuid", "user"], as_dict=True) or {}
	user = frappe.db.get_value(TABLE, {"parent": docname, "run_uuid": run_uuid}, "recording_user") or parent.get("user")
	session_uuid = parent.get("session_uuid")
	if not (user and session_uuid):
		_retry_sql(lambda: _fail_expired(docname, run_uuid))
		return {"status": "Refused", "reason": "not_found"}
	capture.stop_line_profile_pass(run_uuid, user)
	try:
		out = request(docname, session_uuid, run_uuid, user, from_recording=True)
	except Exception:
		_retry_sql(lambda: _fail_expired(docname, run_uuid))
		raise
	if out["status"] == "Refused" and not _will_clear(docname, run_uuid, out, cutoff):
		_retry_sql(lambda: _fail_expired(docname, run_uuid))
	return out


def _will_clear(docname, run_uuid, out, cutoff):
	if out.get("reason") not in PASSING_REFUSALS:
		return False
	row = frappe.db.get_value(TABLE, {"parent": docname, "run_uuid": run_uuid}, ["modified", "started_at"], as_dict=True)
	return bool(row) and not _gave_up(row, cutoff)


def _transaction(operation):
	return sql_work.transaction(operation, commit=frappe.db.commit, rollback=frappe.db.rollback)


def _retry_sql(operation, *, retry_lock_waits=True):
	return sql_work.retry(operation, transaction=_transaction, framework=frappe, retry_lock_waits=retry_lock_waits)
