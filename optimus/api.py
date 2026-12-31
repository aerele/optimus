# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Whitelisted HTTP API for the profiler.

Endpoints the floating widget and custom integrations call. Decorated with
`@frappe.whitelist()`, reachable as `/api/method/optimus.api.<name>`.
"""

import html
import time
import uuid
from dataclasses import dataclass

import frappe
from frappe import _
from frappe.utils import add_to_date, get_datetime, now_datetime

from optimus import ratelimit, safe_call, safe_commit, session
from optimus.permissions import may_act_on_session
from optimus.timing import RECORDING_DATA_TTL_SECONDS, SESSION_TTL_SECONDS

# Roles allowed to call the profiler API. System Manager is always allowed
# (Frappe's superuser role); Optimus User is our dedicated role created
# on install via install.after_install. Adding Administrator explicitly
# because frappe.get_roles("Administrator") doesn't include "System Manager".
ALLOWED_ROLES = {"System Manager", "Optimus User", "Administrator"}


# Per-user rate limits (optimus.ratelimit), keyed by endpoint name and counted by the endpoint
# right after its gate passes (the gates themselves never count). A site can override any entry
# in site_config, for example "optimus_rate_limits": {"refill_ai_suggestions": [12, 3600]}.
# Read-only status polling and cancelling a background job are deliberately not limited.
_AI_LIMITS: dict[str, dict[str, int]] = {
	"refill_ai_suggestions": {"limit": 6, "seconds": 3600},
	"test_ai_connection": {"limit": 10, "seconds": 60},
	"check_cli_session": {"limit": 10, "seconds": 60},
}
_ACTION_LIMITS: dict[str, dict[str, int]] = {
	"start": {"limit": 10, "seconds": 60},
	"stop": {"limit": 20, "seconds": 60},
	"start_line_profile_pass": {"limit": 10, "seconds": 60},
	"stop_line_profile_pass": {"limit": 20, "seconds": 60},
	"retry_phase2_analyze": {"limit": 5, "seconds": 60},
	"regenerate_reports": {"limit": 30, "seconds": 60},
	"retry_analyze": {"limit": 5, "seconds": 60},
	"force_stop_session": {"limit": 5, "seconds": 60},
	"download_pdf": {"limit": 20, "seconds": 60},
	"export_session": {"limit": 20, "seconds": 60},
}


def _require_user() -> str:
	"""Return the calling user, or throw if Guest."""
	user = frappe.session.user
	if not user or user == "Guest":
		frappe.throw(_("You must be logged in to use the profiler."))
	return user


def is_profiler_user(user: str) -> bool:
	"""True when ``user`` may use the profiler. Shared by the API gate and boot."""
	if user == "Administrator":
		return True
	return bool(ALLOWED_ROLES & set(frappe.get_roles(user)))


def _require_profiler_user() -> str:
	"""Return the calling user, or throw if they lack the profiler role.

	HTTP-level enforcement of the widget's role check: without it any
	authenticated user could POST to start a session (the JS check is
	cosmetic).
	"""
	user = _require_user()
	if not is_profiler_user(user):
		frappe.throw(
			_("You need the Optimus User or System Manager role to use the profiler."),
			frappe.PermissionError,
		)
	return user


def _require_session_permission(session_uuid: str, permission_type: str = "read") -> str:
	"""Per-doc read gate for drain_progress, download_pdf, export_session and
	get_phase2_candidates. Session actions use _session_action_gate instead.
	Returns the resolved docname; throws when the ``session_uuid`` is missing
	or unknown, or when the caller lacks ``permission_type`` access.

	SECURITY: fails CLOSED. If ``has_permission`` itself raises, access is
	denied rather than downgraded to the role-only gate.
	"""
	if not session_uuid:
		frappe.throw(_("session_uuid is required"), frappe.ValidationError)
	docname = frappe.db.get_value(
		"Optimus Session", {"session_uuid": session_uuid}, "name"
	)
	if not docname:
		frappe.throw(
			_("No Optimus Session found for uuid {0}").format(html.escape(str(session_uuid))),
			frappe.DoesNotExistError,
			title=_("Optimus"),
		)
	check_failed = False
	allowed = False
	try:
		allowed = frappe.has_permission("Optimus Session", permission_type, docname)
	except Exception:
		check_failed = True
	if check_failed:
		safe_call.log_error_line(
			"optimus._require_session_permission: has_permission raised "
			f"for {docname} / {permission_type}; denying (fail-closed)",
			dedupe_key=f"has_permission raised for {permission_type}",
		)
		frappe.throw(
			_("You do not have permission to access this Optimus Session."),
			frappe.PermissionError,
		)
	if not allowed:
		frappe.throw(
			_("You do not have permission to access this Optimus Session."),
			frappe.PermissionError,
		)
	return docname


@dataclass(frozen=True)
class SessionRef:
	"""What a passed session gate hands the endpoint, so it never re-queries the row.

	``owner`` is the document owner (what the permission rule keys on). ``user`` is the session's
	recording-user field (equal to ``owner`` for sessions created by ``start()``). The acting user
	is ``frappe.session.user``, not a field here.
	"""

	docname: str
	session_uuid: str
	owner: str
	user: str
	status: str
	title: str | None


def can_act_on_session(doc) -> bool:
	"""Whether the session user passes ``_session_action_gate``'s permission check on ``doc``; fails closed."""
	engine_failed = False
	try:
		user = frappe.session.user
		allowed = False
		if is_profiler_user(user):
			can_read = frappe.has_permission("Optimus Session", "read", doc.name, user=user)
			can_write = frappe.has_permission("Optimus Session", "write", doc.name, user=user)
			allowed = may_act_on_session(
				user=user, owner=doc.owner or "", can_read=bool(can_read), can_write=bool(can_write)
			)
	except Exception:
		engine_failed = True
		allowed = False
	if engine_failed:
		safe_call.log_error_line(
			f"optimus.can_act_on_session: has_permission raised for {doc.name}; hiding session actions"
		)
	return bool(allowed)


def _session_action_gate(
	session_uuid: str,
	*,
	action: str,
	statuses: tuple[str, ...] = ("Ready",),
	status_hint: str | None = None,
) -> SessionRef:
	"""The one permission gate for actions that change an Optimus Session or spend AI tokens on it.

	Allowed when the caller has the profiler role, can read the session AND is its owner, a System
	Manager (write through the DocPerm) or a user it is shared with for editing
	(``permissions.may_act_on_session``, design decision D1). The Optimus Session DocPerm is
	unchanged: a plain Optimus User keeps read with if_owner and no write.

	Fails closed: if ``frappe.has_permission`` raises, the caller is denied. ``statuses`` lists the
	session statuses the action accepts; an empty tuple accepts any status. Status is checked only
	after permission, so a stranger learns nothing about the session. ``status_hint`` (translated,
	``{0}`` = the session's current status) replaces the default status-mismatch message.

	Writes nothing and counts no rate limit: the endpoint calls
	``ratelimit.enforce_user_rate_limit`` itself right after this returns. ``action`` is the
	endpoint name and labels the log line.
	"""
	user = _require_profiler_user()
	if not session_uuid:
		frappe.throw(_("session_uuid is required"), frappe.ValidationError, title=_("Optimus"))
	row = frappe.db.get_value(
		"Optimus Session",
		{"session_uuid": session_uuid},
		["name", "owner", "user", "status", "title"],
		as_dict=True,
	)
	if not row:
		frappe.throw(
			_("No Optimus Session found for uuid {0}").format(html.escape(str(session_uuid))),
			frappe.DoesNotExistError,
			title=_("Optimus"),
		)
	engine_failed = False
	try:
		can_read = frappe.has_permission("Optimus Session", "read", row["name"], user=user)
		can_write = frappe.has_permission("Optimus Session", "write", row["name"], user=user)
	except Exception:
		engine_failed = True
		can_read = can_write = False
	if engine_failed:
		try:
			frappe.logger("optimus").error(
				f"optimus._session_action_gate: has_permission raised for {row['name']} ({action}); denying"
			)
		except Exception:
			pass
	if not may_act_on_session(
		user=user, owner=row["owner"] or "", can_read=bool(can_read), can_write=bool(can_write)
	):
		frappe.throw(
			_(
				"You can't do this on this Optimus Session. Only its owner, a System Manager or "
				"a user it is shared with for editing can."
			),
			frappe.PermissionError,
			title=_("Optimus"),
		)
	if statuses and row["status"] not in statuses:
		if status_hint:
			message = status_hint.format(row["status"])
		else:
			message = _("This action needs a session in status {0}. This one is {1}.").format(
				", ".join(statuses), row["status"]
			)
		frappe.throw(message, frappe.ValidationError, title=_("Optimus"))
	return SessionRef(
		docname=row["name"],
		session_uuid=session_uuid,
		owner=row["owner"] or "",
		user=row["user"] or "",
		status=row["status"],
		title=row.get("title") or None,
	)


def _ai_unavailable_message(section: str | None) -> str:
	"""Translated reason an AI action can't run: the provider isn't configured (``section`` None),
	or the per-section toggle is off."""
	if section == "findings":
		return _(
			'AI fix suggestions on findings are turned off. Turn on "Fix suggestions on findings" '
			"under Optimus Settings ▸ AI."
		)
	if section == "humanize":
		return _('AI-written "Steps to Reproduce" is turned off. Turn it on under Optimus Settings ▸ AI.')
	from optimus import ai_fix
	from optimus.settings import get_config

	if not getattr(get_config(), "ai_enabled", False):
		# The Connect button is hidden while AI is off, so "click Connect" would mislead.
		return _("Enable AI fix suggestions under Optimus Settings ▸ AI.")
	if ai_fix.subscription_mode_active():
		backend = ai_fix.subscription_backend()
		return _(
			"{0} isn't ready. Ask a System Manager to open Optimus Settings, click "
			"Connect, and make sure developer_mode and optimus_allow_subscription_cli are set "
			"in the site config and that {1}."
		).format(
			backend.display if backend else _("The subscription CLI"),
			backend.terminal_login_text() if backend else _("the CLI you picked was signed in to in the bench user's own terminal"),
		)
	return _(
		"AI suggestions aren't configured. Turn them on under Optimus Settings ▸ AI and set a "
		"provider, a model and, if the provider needs one, an API key."
	)


def _ai_session_gate(session_uuid: str, *, section: str | None, action: str) -> SessionRef:
	"""``_session_action_gate`` for AI actions (Ready sessions only), then the AI availability
	check for ``section`` ("findings", "humanize", or None for the combined refresh), then the
	per-user rate limit for ``action`` (a key of ``_AI_LIMITS``). The limit is counted only for a
	caller who passed every earlier check, so denied or misconfigured calls never use up a user's
	budget."""
	ref = _session_action_gate(session_uuid, action=action)
	from optimus import ai_fix

	if not ai_fix.is_available():
		frappe.throw(_ai_unavailable_message(None), frappe.ValidationError, title=_("Optimus"))
	if section and not ai_fix.is_available(section=section):
		frappe.throw(_ai_unavailable_message(section), frappe.ValidationError, title=_("Optimus"))
	ratelimit.enforce_user_rate_limit(action, **_AI_LIMITS[action])
	return ref


def _phase2_run_gate(
	run_uuid: str, *, action: str, run_statuses: tuple[str, ...] = ()
) -> tuple[SessionRef, dict]:
	"""Resolve a line profiling run to its parent session and run ``_session_action_gate`` on it (a
	run_uuid is not self-authorizing). The parent's status is not constrained (develop never
	constrained it); ``run_statuses`` constrains the run row and is checked after permission.
	Returns the session ref and the run row ``{name, parent, status}``."""
	_require_profiler_user()
	if not isinstance(run_uuid, str) or not run_uuid or len(run_uuid) > 140:
		frappe.throw(_("run_uuid is required"), frappe.ValidationError, title=_("Optimus"))
	run = frappe.db.get_value(
		"Optimus Phase Two Run", {"run_uuid": run_uuid}, ["name", "parent", "status", "recording_user"], as_dict=True
	)
	session_uuid = frappe.db.get_value("Optimus Session", run["parent"], "session_uuid") if run else None
	if not run or not session_uuid:
		frappe.throw(
			_("Line profiling run {0} was not found.").format(html.escape(str(run_uuid))),
			frappe.DoesNotExistError,
			title=_("Optimus"),
		)
	ref = _session_action_gate(session_uuid, action=action, statuses=())
	if run_statuses and run["status"] not in run_statuses:
		frappe.throw(
			_("This line profiling run is {0}. This action needs it to be {1}.").format(
				run["status"], ", ".join(run_statuses)
			),
			frappe.ValidationError,
			title=_("Optimus"),
		)
	return ref, run


def _save_parent_bypassing_perms(parent) -> None:
	"""Persist a line-profile parent Optimus Session. Ownership is
	enforced by the caller's _session_action_gate / _phase2_run_gate before this runs,
	so the DocType write-perm is bypassed here."""
	parent.flags.ignore_validate_update_after_submit = True
	from optimus.managed import save_session

	save_session(parent)
	safe_commit()


def _lock_phase2_for_write(docname: str, *, allow_failed: bool = False) -> None:
	"""Serialize line profiling admission with AI until the caller saves its run row."""
	from optimus import ai_refresh_store

	# End the permission/configuration snapshot before taking current locks.
	safe_commit()
	reason = ai_refresh_store.lock_phase2_parent(docname, allow_failed=allow_failed, now=time.time())
	if reason:
		frappe.db.rollback()
		frappe.throw(
			_("Wait for the AI refresh to finish or cancel it before starting line profiling.")
			if reason == "ai_refresh" else _("The session is no longer ready for line profiling."),
			frappe.ValidationError,
		)


@frappe.whitelist(methods=["POST"])
def start(
	label: str = "",
	capture_python_tree: bool = True,
	notes: str = "",
) -> dict:
	"""Begin a profiling session for the calling user.

	If the user already has an active session, it is stopped first (marked
	`Stopping`, Redis pointer cleared), making start() idempotent: clicking
	Start twice never produces two parallel sessions.

	Args:
	    label: Human-readable session label.
	    capture_python_tree: When True (default), pyinstrument captures a
	        Python call tree per recording and sidecar wraps capture
	        frappe.get_doc / cache.get_value / has_permission argument
	        identities. When False, only the SQL recorder runs.
	    notes: Free-form "steps to reproduce" / context text rendered at the
	        top of the report; also editable on the Optimus Session form.
	"""
	user = _require_profiler_user()
	ratelimit.enforce_user_rate_limit("start", **_ACTION_LIMITS["start"])

	# v0.3.0: clear any in-flight capture state from a previous request
	# on this worker BEFORE we look at session state, so leaked state
	# from a concurrent request doesn't influence the new session.
	from optimus import capture

	capture._force_stop_inflight_capture(local_proxy=frappe.local)

	# v0.5.0: mirror for infra capture.
	from optimus import infra_capture

	infra_capture._force_stop_inflight(frappe.local)

	# If the user is already recording, gracefully stop the previous one.
	previous = session.get_active_session_for(user)
	if previous:
		_stop_session(user, previous)

	session_uuid = frappe.generate_hash(length=16)
	now = now_datetime()
	title = (label or "").strip() or f"Profiling session @ {now.strftime('%Y-%m-%d %H:%M:%S')}"
	# Session name is a Data field (varchar 140) cap here so a long label from a
	# direct API call is cleanly trimmed instead of silently truncated by the DB.
	title = title[:140]

	# Create the DocType row in Recording state.
	doc_fields = {
		"doctype": "Optimus Session",
		"session_uuid": session_uuid,
		"title": title,
		"user": user,
		"status": "Recording",
		"started_at": now,
	}
	# v0.5.0: persist steps-to-reproduce / notes captured at start time.
	notes_clean = (notes or "").strip()
	if notes_clean:
		doc_fields["notes"] = notes_clean
	# Caller passed _require_profiler_user; the profiler creates their own
	# session, which regular users have no create-perm for.
	from optimus.managed import save_session

	doc = save_session(frappe.get_doc(doc_fields), insert=True)

	# Store metadata in Redis (used by the analyze pipeline later).
	session.set_session_meta(
		session_uuid,
		{
			"session_uuid": session_uuid,
			"docname": doc.name,
			"user": user,
			"label": title,
			"started_at": now.isoformat(),
			"capture_python_tree": bool(capture_python_tree),
		},
	)

	# Flip the user's active flag last once this is set, the next
	# request from this user will start being recorded.
	try:
		session.set_active_session(user, session_uuid)
	except BaseException:
		# The Redis admission precedes the SQL commit. A refused Phase 1
		# must leave neither a Session row nor its metadata behind.
		frappe.db.rollback()
		session.delete_session_state(session_uuid)
		raise

	return {
		"session_uuid": session_uuid,
		"docname": doc.name,
		"title": title,
		"started_at": now.isoformat(),
	}


@frappe.whitelist(methods=["POST"])
def stop(session_uuid: str | None = None) -> dict:
	"""End the calling user's profiling session.

	Clears the Redis active pointer, marks the row ``Stopping`` and either
	enqueues the analyze job or runs it inline (scheduler-aware fallback, see
	``_enqueue_analyze``).

	The active session is stopped when ``session_uuid`` is omitted or names it.
	Any other session (its pointer expired after 10 minutes without activity, or
	the user started a new one in another tab) is stopped by its own Recording
	row; the active session and its pointer are never touched on that path.

	Returns a dict with ``stopped``, ``session_uuid``, ``docname``,
	``ran_inline``, ``expired`` (True only when a session whose pointer had
	expired was stopped), and, only when ran_inline is True, the final ``status``
	(``Ready`` or ``Failed``) and ``empty`` (a Ready session with no recorded
	requests). The widget uses ran_inline + status + empty to pick its
	terminal state (Analyzing / Report ready / No data / Analyze failed).
	"""
	user = _require_profiler_user()
	if not (isinstance(session_uuid, str) or session_uuid is None):
		frappe.throw(_("Invalid session reference"), frappe.ValidationError)
	session_uuid = session_uuid or None
	active = session.get_active_session_for(user)
	if active and session_uuid in (None, active):
		return _stop_active(user, active)
	return _stop_expired(user, session_uuid)


# Both paths act only on the caller's own rows (``_mark_stopping`` and
# ``_latest_recording_uuid`` filter on the user), so Stop needs no share-aware gate.
def _stop_active(user: str, active: str) -> dict:
	ratelimit.enforce_user_rate_limit("stop", **_ACTION_LIMITS["stop"])

	docname, ran_inline = _stop_session(user, active)
	return _stop_result(active, docname, ran_inline)


def _stop_expired(user: str, session_uuid: str | None) -> dict:
	"""Stop the user's Recording row whose pointer is gone, naming it or taking the latest."""
	ratelimit.enforce_user_rate_limit("stop", **_ACTION_LIMITS["stop"])
	session_uuid = session_uuid or _latest_recording_uuid(user)
	docname, ran_inline = _stop_session(user, session_uuid, pointer=False) if session_uuid else (None, False)
	if not docname:
		return {"stopped": False, "reason": "no active session"}
	return {**_stop_result(session_uuid, docname, ran_inline), "expired": True}


def _latest_recording_uuid(user: str) -> str | None:
	return frappe.db.get_value(
		"Optimus Session",
		{"user": user, "status": "Recording"},
		"session_uuid",
		order_by="started_at desc",
	)


def _stop_result(session_uuid: str, docname: str | None, ran_inline: bool) -> dict:
	# v0.5.0: when analyze runs inline, the session is already finalized
	# by the time we return. Read the actual status so the widget can
	# transition to the right terminal state otherwise a failed
	# inline analyze would show "Report ready" to the user despite the
	# session being marked Failed server-side.
	final_status = None
	empty = False
	if ran_inline and docname:
		try:
			final_status, total_requests = frappe.db.get_value(
				"Optimus Session", docname, ["status", "total_requests"]
			)
			empty = final_status == "Ready" and not total_requests
		except Exception:
			final_status = None

	return {
		"stopped": True,
		"session_uuid": session_uuid,
		"docname": docname,
		"ran_inline": ran_inline,
		"status": final_status,
		"empty": empty,
	}


def _stop_session(user: str, session_uuid: str, pointer: bool = True) -> tuple[str | None, bool]:
	"""Clear the active pointer (unless ``pointer`` is False: it then names a
	different session or none), mark the row Stopping and enqueue (or
	inline-run) the analyze job.

	Returns ``(docname, ran_inline)``: docname is None if no row matched;
	ran_inline is True when the session is already finalized (analyze ran
	synchronously, the inline cap marked it Failed, or a Force Stop did right
	after the claim and nothing was queued), False when analyze will run async.
	"""
	# v0.3.0: stop any in-flight pyinstrument session and clear capture
	# state on this worker before flipping the active flag, so a previous
	# in-flight capture from the same worker doesn't leak into a new
	# session started immediately after.
	from optimus import capture

	capture._force_stop_inflight_capture(local_proxy=frappe.local)

	# v0.5.0: clear any leaked infra start snapshot from a previous
	# session on the same worker.
	from optimus import infra_capture

	infra_capture._force_stop_inflight(frappe.local)

	if pointer:
		_clear_active(user)
	docname = _mark_stopping(user, session_uuid)
	if not docname:
		return None, False

	# v0.5.1: notify any open widgets on this user's session that
	# we're transitioning out of Recording. Second, third, fourth
	# tabs will all switch their displays simultaneously without
	# polling. The stop-click itself runs on ONE tab; the others
	# learn about the stop via this event.
	_publish_session_event(
		"optimus_session_stopping",
		session_uuid=session_uuid,
		docname=docname,
		user=user,
	)

	# v0.6.0: if the flow enqueued background jobs, keep the session
	# accepting their recordings for a bounded window after Stop (the
	# active pointer was just cleared). analyze.run waits for these jobs
	# to finish before gathering recordings, so they aren't lost. The
	# draining deadline is the analyze wait + a grace margin covering the
	# analyze run itself. No-op when the wait is disabled (=0) or nothing
	# was enqueued.
	try:
		from optimus.settings import get_config

		wait_seconds = int(getattr(get_config(), "background_job_wait_seconds", 0) or 0)
		if wait_seconds > 0 and session.get_pending_jobs(session_uuid):
			session.set_draining(session_uuid, time.time() + wait_seconds + 60)
			# v0.13: surface the post-stop background-job capture as its own
			# status otherwise the session sits at "Stopping" for the whole
			# drain window (up to background_job_wait_seconds, default 300s) and
			# looks stuck. analyze.run keeps it here through the drain, then
			# flips to "Analyzing" once the jobs finish / the window closes.
			# Committed at once, so the enqueued analyze worker can't read a
			# stale "Stopping" if the request transaction commits late.
			_in_own_transaction(lambda: frappe.db.set_value(
				"Optimus Session", {"name": docname, "status": "Stopping"}, "status", "Capturing Background Jobs"
			))
	except Exception:
		frappe.log_error(title="optimus set draining window")

	# Nothing is left to analyze then. The inline cap must not replace the reason either.
	if _force_stopped_since_claim(docname):
		return docname, True

	# v0.5.0: inline safety cap + scheduler fallback are both inside
	# _enqueue_analyze now, so every inline-path caller (stop,
	# retry_analyze, janitor) gets the same protection uniformly.
	ran_inline = _enqueue_analyze(session_uuid, docname=docname)
	return docname, ran_inline


def _force_stopped_since_claim(docname: str) -> bool:
	"""True when a Force Stop ended the session after Stop claimed it, read under the row lock.

	False when the read fails. Stop then queues analyze, which rechecks the status under its own
	lock, so the session is not left in Stopping with nothing queued."""
	try:
		status = _in_own_transaction(
			lambda: frappe.db.get_value("Optimus Session", docname, "status", for_update=True)
		)
	except Exception:
		frappe.log_error(title="optimus stop status recheck")
		return False
	return status == "Failed"


def _in_own_transaction(operation):
	"""Commit, then run ``operation`` in a short transaction of its own, retrying a conflict.

	Publishing the stop event reads the row. Under that older snapshot a locked read or a filtered
	write raises once another request has changed the row."""
	from optimus import sql_work

	return sql_work.retry(
		operation,
		framework=frappe,
		retry_lock_waits=False,  # a click does not wait out a second lock timeout
		transaction=lambda op: sql_work.transaction(op, commit=safe_commit, rollback=frappe.db.rollback),
	)


def _publish_session_event(
	event_name: str,
	*,
	session_uuid: str,
	docname: str | None,
	user: str,
	**extra,
) -> None:
	"""Publish to the recording user's Desk tabs and authorized open forms.
	The persisted session determines the recipient; ``user`` is retained for
	call compatibility and may identify a different action actor.
	Event names: optimus_session_{stopping,analyzing,ready,failed}.

	All events carry ``session_uuid`` and ``docname`` so a widget with
	multiple open tabs can match the session it tracks. Best-effort: publish
	failures are swallowed, never interrupting the caller."""
	payload = {"session_uuid": session_uuid, "docname": docname}
	payload.update(extra)
	try:
		from optimus.realtime import publish_session_event
		publish_session_event(event_name, payload)
	except Exception:
		# Don't log realtime is best-effort, the widget falls back
		# to its on-visibility-change status fetch.
		pass


def _clear_active(user: str) -> None:
	"""Remove the user's active session pointer from Redis.

	Idempotent; safe to call even if no session is active. Once this
	returns, no further requests from this user will activate recording.
	"""
	session.clear_active_session(user)


def _mark_stopping(user: str, session_uuid: str) -> str | None:
	"""Move the user's session row from Recording to Stopping.

	Returns the docname, or None when there is no such row or it already left
	Recording (the janitor or another tab got there first, or it is finished): a
	finished session must never be flipped back and analyzed again.
	"""
	return claim_for_stop({"session_uuid": session_uuid, "user": user})


def claim_for_stop(filters: str | dict) -> str | None:
	"""Atomically move one Optimus Session row from Recording to Stopping.

	The row is locked while its status is checked, so of several callers (a Stop
	click, the janitor) exactly one gets the docname and goes on to queue analyze.
	"""
	row = frappe.db.get_value("Optimus Session", filters, ["name", "status"], for_update=True, as_dict=True)
	if not row or row.get("status") != "Recording":
		safe_commit()  # release the lock
		return None

	frappe.db.set_value(
		"Optimus Session",
		row["name"],
		{"status": "Stopping", "stopped_at": now_datetime()},
	)
	safe_commit()
	return row["name"]


def _enqueue_analyze(session_uuid: str, docname: str | None = None) -> bool:
	"""Enqueue analyze on the long queue, or run it inline when no worker
	will consume it (scheduler disabled).

	Inline analyze has a recording-count safety cap
	(``optimus_inline_analyze_limit``, default 50) to stay within gunicorn's
	request timeout. When the cap is exceeded and ``docname`` is given, the
	session is marked Failed with an actionable message and analyze is NOT
	run. Passing ``docname`` (all production callers do) enables that cap;
	None skips it.

	Returns True if the session is already finalized (Ready or Failed) by
	return: analyze ran synchronously or was rejected by the cap. Returns
	False when the job was pushed to the async queue (session still Stopping).
	Inline failures are caught here so the caller doesn't return a 500.
	"""
	from frappe.utils.scheduler import is_scheduler_disabled

	run_inline = False
	try:
		run_inline = bool(is_scheduler_disabled())
	except Exception:
		frappe.log_error(title="optimus scheduler check")

	if run_inline:
		# Inline cap check refuse huge sessions that would exceed
		# gunicorn's request timeout. Only applied when docname is
		# provided (all production callers provide it).
		if docname:
			from optimus.settings import conf_int

			cap = conf_int("optimus_inline_analyze_limit", 50)
			try:
				count = session.recording_count(session_uuid)
			except Exception:
				count = 0
			if count > cap:
				# IMPORTANT: the field is `analyzer_warnings` (plural,
				# with -s). An earlier v0.5.0 version wrote to a
				# phantom `analyze_error` field which doesn't exist
				# on the doctype, causing MariaDB to raise 'Unknown
				# column' and the stop API to return 500. The test
				# suite missed this because FakeDB.set_value accepted
				# any field name as a no-op.
				try:
					frappe.db.set_value(
						"Optimus Session",
						docname,
						{
							"status": "Failed",
							"analyzer_warnings": (
								f"Scheduler is disabled and this session "
								f"has {count} recordings, exceeding the "
								f"inline analyze cap of {cap}. "
								f"Re-enable the scheduler "
								f"(bench enable-scheduler) and click "
								f"Retry Analyze on this session's form view."
							),
						},
					)
					safe_commit()
				except Exception:
					frappe.log_error(
						title="optimus inline cap mark Failed"
					)
				# The session is finalized (Failed). Return True so
				# the caller treats it like any other inline result.
				return True

		safe_call.log_error_line(
			f"optimus: scheduler disabled; running analyze "
			f"inline for session {session_uuid}. Caller will block "
			f"until analyze completes.",
			dedupe_key="scheduler disabled; running analyze inline",
		)
		try:
			frappe.enqueue(
				"optimus.analyze.run",
				queue="long",
				session_uuid=session_uuid,
				now=True,
			)
		except Exception:
			# analyze.run already marked the session Failed and
			# re-raised. Swallow here so the caller returns 200 the
			# caller reads the final status off the doc and reports
			# it to the widget.
			frappe.log_error(
				title=f"optimus inline analyze {session_uuid}"
			)
		return True

	# Enqueue analyze on the async "long" queue. NOTE (v0.7.x): we deliberately
	# do NOT dedup with a stable job_id + is_job_enqueued guard. That guard
	# stranded sessions at "Stopping": a worker OOM-killed mid-analyze leaves a
	# zombie STARTED job, is_job_enqueued then returns True, the enqueue is
	# skipped and nothing transitions the session out of "Stopping" (retry hits
	# the same guard; no janitor sweep covered it). Concurrent-analyze RAM is
	# already bounded by analyze.run's single-flight, so a rare duplicate from a
	# double-Stop is harmless; a permanent strand is not. The janitor's
	# _sweep_stale_stopping is the durable backstop.
	frappe.enqueue(
		"optimus.analyze.run",
		queue="long",
		session_uuid=session_uuid,
		now=False,
	)
	return False


@frappe.whitelist()
def status() -> dict:
	"""Return whether the calling user has an active profiling session."""
	user = _require_profiler_user()
	active = session.get_active_session_for(user)
	if not active:
		return {"active": False}

	meta = session.get_session_meta(active) or {}
	return {
		"active": True,
		"session_uuid": active,
		"docname": meta.get("docname"),
		"label": meta.get("label"),
		"started_at": meta.get("started_at"),
	}


# Older in-flight sessions are treated as dead and not shown on reload.
_PILL_RESYNC_WINDOW_MINUTES = 60
_PILL_TRANSIENT_STATUSES = ("Stopping", "Capturing Background Jobs", "Analyzing")


@frappe.whitelist()
def pill_state(session_uuid: str | None = None, run_uuid: str | None = None) -> dict:
	"""State of the caller's own tracked session (or latest in-flight analyze) for the pill."""
	user = _require_profiler_user()
	if not all(isinstance(v, str) or v is None for v in (session_uuid, run_uuid)):
		frappe.throw(_("Invalid session reference"), frappe.ValidationError)
	active = session.get_active_session_for(user)
	if active and (not session_uuid or session_uuid == active):
		return _pill_state_recording(active)
	# A tracked session other than the active one is looked up exactly while it analyzes or has
	# ended (the widget then stops it). Anything else yields: a line profiling run cannot record alongside it.
	if session_uuid:
		tracked = _pill_state_for(user, session_uuid, run_uuid, active)
		if active and tracked.get("phase") not in ("analyzing", "ended"):
			return _pill_state_recording(active)
		return tracked
	return _pill_state_lp_recording(user) or _pill_state_in_flight(user, active)


def _pill_state_recording(active: str) -> dict:
	meta = session.get_session_meta(active) or {}
	return {
		"phase": "recording",
		"scope": "session",
		"session_uuid": active,
		"docname": meta.get("docname"),
		"label": meta.get("label"),
		"started_at": meta.get("started_at"),
	}


def _pill_state_lp_recording(user: str) -> dict | None:
	"""The caller's own line profiling run that is still recording, if any."""
	from optimus.line_profile import capture as _lp_capture

	run_uuid = _lp_capture.is_active(user, fresh=True)
	if not run_uuid:
		return None
	run = frappe.get_all(
		"Optimus Phase Two Run",
		filters={"parenttype": "Optimus Session", "run_uuid": run_uuid, "status": "Recording"},
		fields=["parent"],
		limit=1,
	)
	if not run:
		return None
	docname = run[0]["parent"]
	session_uuid = frappe.db.get_value("Optimus Session", docname, "session_uuid")
	return _pill_payload("phase2", session_uuid, docname, "Recording", run_uuid)


def _pill_state_for(user: str, session_uuid: str, run_uuid: str | None, active: str | None) -> dict:
	row = frappe.get_all(
		"Optimus Session",
		filters={"session_uuid": session_uuid, "user": user},
		fields=["name", "session_uuid", "status", "started_at"],
		limit=1,
	)
	if not row:
		return {"phase": "idle"}
	docname, status = row[0]["name"], row[0]["status"]
	if not run_uuid:
		return _pill_payload("session", session_uuid, docname, status, ended=_row_ended(user, row[0], active))
	run = frappe.get_all(
		"Optimus Phase Two Run",
		filters={"parent": docname, "parenttype": "Optimus Session", "run_uuid": run_uuid},
		fields=["status"],
		limit=1,
	)
	if not run:
		return {"phase": "idle"}
	return _pill_payload("phase2", session_uuid, docname, run[0]["status"], run_uuid)


def _pill_state_in_flight(user: str, active: str | None) -> dict:
	"""Latest own session still analyzing, else an own phase-2 run still analyzing."""
	cutoff = add_to_date(now_datetime(), minutes=-_PILL_RESYNC_WINDOW_MINUTES)
	rows = frappe.get_all(
		"Optimus Session",
		filters={"user": user, "modified": [">", cutoff]},
		fields=["name", "session_uuid", "status", "started_at"],
		order_by="modified desc",
		limit=20,
	)
	if not rows:
		return {"phase": "idle"}
	for row in rows:
		ended = _row_ended(user, row, active)
		if row["status"] in _PILL_TRANSIENT_STATUSES or ended:
			return _pill_payload("session", row["session_uuid"], row["name"], row["status"], ended=ended)
	runs = frappe.get_all(
		"Optimus Phase Two Run",
		filters={
			"parenttype": "Optimus Session",
			"parent": ["in", [r["name"] for r in rows]],
			"status": "Analyzing",
		},
		fields=["parent", "run_uuid"],
		limit=1,
	)
	if not runs:
		return {"phase": "idle"}
	parent = next(r for r in rows if r["name"] == runs[0]["parent"])
	return _pill_payload(
		"phase2", parent["session_uuid"], parent["name"], "Analyzing", runs[0]["run_uuid"]
	)


def _row_ended(user: str, row: dict, active: str | None) -> bool:
	"""A Recording row whose pointer has expired: older than the pointer's lifetime and confirmed gone.

	The pointer read that backs ``active`` swallows Redis errors, so a missing pointer alone
	never proves the session ended; an unreadable Redis answers "not ended".
	"""
	if row["status"] != "Recording" or not row.get("started_at"):
		return False
	if get_datetime(row["started_at"]) > add_to_date(now_datetime(), seconds=-SESSION_TTL_SECONDS):
		return False
	if active and active != row["session_uuid"]:
		return True
	return session.active_pointer_gone(user)


def _pill_payload(scope: str, session_uuid, docname, status, run_uuid=None, ended=False) -> dict:
	if status == "Ready":
		phase = "ready"
	elif status == "Failed":
		phase = "failed"
	elif status == "Recording":
		# A line profiling run records; a session row alone is not proof of a live recording.
		phase = "recording" if run_uuid else ("ended" if ended else "idle")
	else:
		phase = "analyzing"
	out = {"phase": phase, "scope": scope, "session_uuid": session_uuid, "docname": docname}
	if run_uuid:
		out["run_uuid"] = run_uuid
	if phase == "ended":
		out["cap_hit"] = bool((session.get_session_meta(session_uuid) or {}).get("cap_warning"))
	return out


@frappe.whitelist()
def get_active_session() -> dict | None:
	"""Return full metadata for the calling user's active session, or None."""
	user = _require_profiler_user()
	active = session.get_active_session_for(user)
	if not active:
		return None
	return session.get_session_meta(active)


@frappe.whitelist()
def drain_progress(session_uuid: str) -> dict:
	"""Live progress of the post-Stop background-job capture, for the form's
	"Capturing Background Jobs (N left)" headline. Returns the current session
	status plus the number of the flow's jobs still pending in Redis; ``pending``
	drops to 0 as they finish and ``status`` flips to ``Analyzing`` once
	``analyze.run`` takes over the drained recordings."""
	_require_session_permission(session_uuid)
	status = frappe.db.get_value(
		"Optimus Session", {"session_uuid": session_uuid}, "status"
	)
	# Window remaining: set_draining stored deadline = stop + wait_seconds + 60
	# (60s grace for the analyze run itself); subtract the grace to get the
	# bg-wait window the user actually sits through (≈ background_job_wait_seconds
	# at the start, counting down to 0). The session can't stay here past it.
	meta = session.get_session_meta(session_uuid) or {}
	remaining = None
	until = meta.get("draining_until")
	if until:
		try:
			remaining = max(0, int(float(until) - time.time()) - 60)
		except (TypeError, ValueError):
			remaining = None
	try:
		from optimus.settings import get_config

		window = int(getattr(get_config(), "background_job_wait_seconds", 0) or 0)
	except Exception:
		window = 0
	return {
		"status": status,
		"pending": len(session.get_pending_jobs(session_uuid)),
		"remaining_seconds": remaining,
		"window_seconds": window or None,
	}


# ---------------------------------------------------------------------------
# v0.5.0: frontend metrics receiver
# ---------------------------------------------------------------------------

SOFT_CAP_FRONTEND_XHR = 1000
SOFT_CAP_FRONTEND_VITALS = 200


# v0.12.0: keys centralized in optimus.redis_keys. The two local helpers
# kept their original names + signatures so call sites don't churn, but
# now delegate to the canonical builders. Future PRs can inline the
# calls; for now this keeps the api.py diff localized.
def _frontend_xhr_key(session_uuid: str) -> str:
	from optimus import redis_keys

	return redis_keys.frontend_xhr(session_uuid)


def _frontend_vitals_key(session_uuid: str) -> str:
	from optimus import redis_keys

	return redis_keys.frontend_vitals(session_uuid)


MAX_FRONTEND_PAYLOAD_BYTES = 512 * 1024
MAX_FRONTEND_ENTRY_BYTES = 4 * 1024
MAX_FRONTEND_PAYLOAD_NODES = 32_000


def _encode_frontend_rows(rows, soft_cap):
	"""JSON-encode the newest ``soft_cap`` dict rows that fit one Redis entry; count the rest as dropped."""
	import json

	rows = rows or []
	encoded = []
	for row in rows[-soft_cap:]:
		text = json.dumps(row, default=str) if isinstance(row, dict) else None
		if text is not None and len(text.encode("utf-8")) <= MAX_FRONTEND_ENTRY_BYTES:
			encoded.append(text)
	return encoded, min(len(rows), soft_cap) - len(encoded)


def _frontend_payload_bounded(value):
	"""Bound parsed RPC dictionaries without expanding unbounded containers."""
	import json
	from itertools import chain
	stack, nodes, used = [iter((value,))], 0, 0
	try:
		while stack:
			try:
				item = next(stack[-1])
			except StopIteration:
				stack.pop()
				continue
			nodes += 1
			used += 4  # Conservative container/separator/quoting overhead.
			if nodes > MAX_FRONTEND_PAYLOAD_NODES or len(stack) > 12:
				return False
			if isinstance(item, dict):
				stack.append(iter(chain(item.keys(), item.values())))
			elif isinstance(item, list):
				stack.append(iter(item))
			elif item is None or isinstance(item, (str, bool, int, float)):
				if isinstance(item, str) and len(item) > MAX_FRONTEND_PAYLOAD_BYTES:
					return False
				used += len(json.dumps(item, ensure_ascii=False, allow_nan=False).encode("utf-8"))
			else:
				return False
			if used > MAX_FRONTEND_PAYLOAD_BYTES:
				return False
	except (ValueError, TypeError, RecursionError, UnicodeError):
		return False
	return True


def _mask_frontend_urls(rows: list[dict], field: str) -> list[dict]:
	"""``rows`` with each row's URL ``field`` masked, so no secret query value reaches Redis."""
	from optimus.redaction import redact_url_field
	from optimus.redaction_extras import form_key_extras

	extra_keys = form_key_extras()
	return [redact_url_field(row, field, extra_keys) for row in rows]


@frappe.whitelist(methods=["POST"])
def submit_frontend_metrics(payload: str) -> dict:
	"""Receive a batch of frontend metrics (XHR timings + Web Vitals) as a
	JSON string (sendBeacon sends a raw Blob, so parsing is explicit).

	Stored as two Redis lists per session, appended via atomic RPUSH + LTRIM
	so concurrent submits (stop-time frappe.call vs a beforeunload beacon)
	don't lose entries; LTRIM enforces the soft cap (newest survive).

	Redis keys: profiler:frontend:<uuid>:{xhr,vitals} (JSON-encoded entries).
	"""
	user = _require_profiler_user()

	ratelimit.enforce_user_rate_limit("submit_frontend_metrics", limit=120, seconds=60)
	if isinstance(payload, str) and (len(payload) > MAX_FRONTEND_PAYLOAD_BYTES or
		len(payload.encode("utf-8", errors="replace")) > MAX_FRONTEND_PAYLOAD_BYTES):
		return {"accepted": False, "reason": "payload too large"}

	try:
		if isinstance(payload, str):
			data = frappe.parse_json(payload)
		else:
			data = payload
	except Exception:
		return {"accepted": False, "reason": "invalid json"}

	if not isinstance(data, dict) or not _frontend_payload_bounded(data):
		return {"accepted": False, "reason": "invalid payload"}
	if any(not isinstance(data.get(key) or [], list) for key in ("xhr", "vitals")):
		return {"accepted": False, "reason": "invalid payload"}

	session_uuid = data.get("session_uuid")
	if not isinstance(session_uuid, str) or not session_uuid or len(session_uuid) > 140:
		return {"accepted": False, "reason": "missing session_uuid"}

	# Ownership check: only the user who owns the session can write to
	# its frontend blob. Silent-drop on missing meta because a
	# beforeunload beacon can legitimately arrive after the session has
	# already been stopped and its meta deleted no log spam.
	meta = session.get_session_meta(session_uuid) or {}
	if not meta or meta.get("user") != user:
		return {"accepted": False, "reason": "session not found"}

	# Client-side tail-preferring cap so a single oversized submit
	# doesn't push MAX entries through Redis only to have them trimmed.
	import json as _json

	# Mask secret URL query values first; then one bad row is dropped (and counted) without
	# costing the rest of the batch.
	xhr_rows, vitals_rows = data.get("xhr"), data.get("vitals")
	if isinstance(xhr_rows, list):
		xhr_rows = _mask_frontend_urls(xhr_rows[-SOFT_CAP_FRONTEND_XHR:], "url")
	if isinstance(vitals_rows, list):
		vitals_rows = _mask_frontend_urls(vitals_rows[-SOFT_CAP_FRONTEND_VITALS:], "page_url")
	xhr, xhr_dropped = _encode_frontend_rows(xhr_rows, SOFT_CAP_FRONTEND_XHR)
	vitals, vitals_dropped = _encode_frontend_rows(vitals_rows, SOFT_CAP_FRONTEND_VITALS)

	xhr_key = _frontend_xhr_key(session_uuid)
	vitals_key = _frontend_vitals_key(session_uuid)

	# Atomic append: RPUSH + LTRIM. Each entry is JSON-encoded as a
	# Redis list element. frappe.cache.rpush accepts one value at a
	# time we loop, which is O(n) round trips but fine at the
	# submission sizes we cap at (≤ 1000 XHRs, ≤ 200 vitals per call).
	if xhr:
		for entry in xhr:
			try:
				frappe.cache.rpush(xhr_key, entry)
			except Exception:
				frappe.log_error(title="optimus frontend rpush (xhr)")
		# Tail-preferring trim: keep the last N entries.
		try:
			frappe.cache.ltrim(xhr_key, -SOFT_CAP_FRONTEND_XHR, -1)
			session.expire_key(xhr_key, RECORDING_DATA_TTL_SECONDS)
		except Exception:
			frappe.log_error(title="optimus frontend ltrim (xhr)")

	if vitals:
		for entry in vitals:
			try:
				frappe.cache.rpush(vitals_key, entry)
			except Exception:
				frappe.log_error(title="optimus frontend rpush (vitals)")
		try:
			frappe.cache.ltrim(vitals_key, -SOFT_CAP_FRONTEND_VITALS, -1)
			session.expire_key(vitals_key, RECORDING_DATA_TTL_SECONDS)
		except Exception:
			frappe.log_error(title="optimus frontend ltrim (vitals)")

	# Report the current post-merge sizes so the client can confirm.
	try:
		xhr_count = frappe.cache.llen(xhr_key) or 0
	except Exception:
		xhr_count = 0
	try:
		vitals_count = frappe.cache.llen(vitals_key) or 0
	except Exception:
		vitals_count = 0

	return {
		"accepted": True,
		"xhr_count": xhr_count,
		"vitals_count": vitals_count,
		"dropped": xhr_dropped + vitals_dropped,
	}


def _read_frontend_data(session_uuid: str) -> dict:
	"""Read the submit_frontend_metrics Redis lists back into the dict shape
	the frontend_timings analyzer expects. Bad JSON entries are silently
	skipped (the analyzer handles partial data).
	"""
	import json as _json

	xhr_key = _frontend_xhr_key(session_uuid)
	vitals_key = _frontend_vitals_key(session_uuid)

	def _decode_list(key):
		try:
			raw = frappe.cache.lrange(key, 0, -1) or []
		except Exception:
			return []
		out = []
		for item in raw:
			if isinstance(item, bytes):
				item = item.decode("utf-8", errors="replace")
			try:
				out.append(_json.loads(item))
			except Exception:
				continue
		return out

	return {
		"xhr": _decode_list(xhr_key),
		"vitals": _decode_list(vitals_key),
	}


@frappe.whitelist()
def health() -> dict:
	"""Health/metrics endpoint for ops scrapers: counts by session status and
	analyze-pipeline performance over the last 24 hours. Aggregate counts
	only, no session contents. Permission: any profiler user.
	"""
	_require_profiler_user()
	return {
		"by_status": _session_count_by_status(),
		"by_top_severity_ready": _session_count_by_severity(),
		"last_24h": _session_perf_24h(),
	}


# The health aggregates go through frappe.qb (the query builder), not raw SQL
# and not get_all aggregate-strings: Frappe v16 rejects "count(name) as x" as a
# field string and the get_all ``{'COUNT': 'name'}`` dict form returns a
# dialect-specific key (``COUNT(`name`)``). qb with explicit ``.as_()`` aliases
# is the one portable form (MariaDB + Postgres). Imports are local so api.py
# still imports under the unit-test frappe stub (which has no query builder);
# health() is unit-tested by mocking these three helpers.

def _session_count_by_status() -> dict:
	"""``{status: count}`` across all sessions."""
	from frappe.query_builder.functions import Count

	s = frappe.qb.DocType("Optimus Session")
	rows = (
		frappe.qb.from_(s)
		.select(s.status, Count(s.name).as_("cnt"))
		.groupby(s.status)
	).run(as_dict=True)
	return {r["status"]: int(r["cnt"]) for r in rows}


def _session_perf_24h() -> dict:
	"""Analyze-pipeline perf over the last 24h for Ready sessions. Cutoff is
	computed in Python (no MariaDB-only ``NOW() - INTERVAL``)."""
	from frappe.query_builder.functions import Avg, Count, Max

	cutoff = add_to_date(now_datetime(), days=-1)
	s = frappe.qb.DocType("Optimus Session")
	rows = (
		frappe.qb.from_(s)
		.select(
			Count(s.name).as_("cnt"),
			Avg(s.analyze_duration_ms).as_("avg_ms"),
			Max(s.analyze_duration_ms).as_("max_ms"),
		)
		.where((s.status == "Ready") & (s.stopped_at > cutoff))
	).run(as_dict=True)
	agg = rows[0] if rows else {}
	return {
		"sessions_ready": int(agg.get("cnt") or 0),
		"analyze_avg_ms": round(float(agg.get("avg_ms") or 0), 2),
		"analyze_max_ms": round(float(agg.get("max_ms") or 0), 2),
	}


def _session_count_by_severity() -> dict:
	"""``{top_severity: count}`` for Ready sessions; NULL/'' → 'None'."""
	from frappe.query_builder.functions import Count

	s = frappe.qb.DocType("Optimus Session")
	rows = (
		frappe.qb.from_(s)
		.select(s.top_severity, Count(s.name).as_("cnt"))
		.where(s.status == "Ready")
		.groupby(s.top_severity)
	).run(as_dict=True)
	return {(r["top_severity"] or "None"): int(r["cnt"]) for r in rows}


# v0.4.0: onboarding toast state endpoints. Used by floating_widget.js
# to decide whether to render the one-time onboarding toast.
# v0.12.0: key construction moved to optimus.redis_keys.onboarding_seen.
# The TTL constant stays here as the policy lever bump from the 1-year
# default if a real complaint surfaces. The PREFIX constant is gone; the
# read/write sites below call redis_keys.onboarding_seen(user) directly.
ONBOARDING_CACHE_TTL_SECONDS = 365 * 24 * 60 * 60  # 1 year


@frappe.whitelist()
def check_onboarding_seen() -> dict:
	"""Has the current user dismissed the onboarding toast?

	Also returns True if the user has any existing Ready Optimus Session
	row (they're an experienced user; suppress the toast).
	"""
	user = _require_user()
	# Suppress for experienced users anyone with at least one Ready session
	try:
		existing = frappe.db.count(
			"Optimus Session",
			filters={"user": user, "status": "Ready"},
		)
		if existing and existing > 0:
			return {"seen": True}
	except Exception:
		pass
	# v0.12.13: onboarding_seen is the second value migrated to the
	# v0.12.0 versioned envelope. ``unwrap_value`` returns either the
	# wrapped payload (new-shape writers, v0.12.13+) or the legacy bare
	# value (pre-v0.12.13 writers strings like "1"). Both shapes
	# are truthy, so ``bool(payload)`` resolves the dismissed flag
	# regardless of which writer set it.
	from optimus import redis_keys, redis_schema

	raw = frappe.cache.get_value(redis_keys.onboarding_seen(user))
	payload, _version = redis_schema.unwrap_value(raw)
	return {"seen": bool(payload)}


@frappe.whitelist(methods=["POST"])
def mark_onboarding_seen() -> dict:
	"""Mark the onboarding toast as dismissed for the current user."""
	user = _require_user()
	from optimus import redis_keys, redis_schema

	frappe.cache.set_value(
		redis_keys.onboarding_seen(user),
		redis_schema.wrap_value("1"),
		expires_in_sec=ONBOARDING_CACHE_TTL_SECONDS,
	)
	return {"seen": True}


@frappe.whitelist(methods=["POST"])
def download_pdf(session_uuid: str) -> dict:
	"""Return the URL of the report PDF, generating it on first call.

	Permission: recording user, System Manager, or Administrator.
	Mirrors retry_analyze / export_session permission gating.
	"""
	user = _require_profiler_user()
	if not session_uuid:
		frappe.throw(_("session_uuid is required"))
	_require_session_permission(session_uuid, "read")

	row = frappe.db.get_value(
		"Optimus Session",
		{"session_uuid": session_uuid},
		["name", "user", "status"],
		as_dict=True,
	)
	if not row:
		frappe.throw(_("No Optimus Session found for uuid {0}").format(html.escape(str(session_uuid))))
	if row["status"] != "Ready":
		frappe.throw(_("Cannot generate PDF for session in '{0}' state").format(row['status']))

	roles = set(frappe.get_roles(user))
	if (
		row["user"] != user
		and "System Manager" not in roles
		and user != "Administrator"
	):
		frappe.throw(
			_("You can only download PDFs for your own sessions."),
			frappe.PermissionError,
		)

	ratelimit.enforce_user_rate_limit("download_pdf", **_ACTION_LIMITS["download_pdf"])

	from optimus import pdf_export

	url = pdf_export.get_or_generate_pdf(session_uuid)
	return {"file_url": url}


def _export_index_advice(findings: list[dict], tables) -> None:
	"""An export carries the deterministic index advice the report
	shows, never the analyzer's stored raw DDL (``suggested_ddl``) or the retired index AI
	output (a table's ``ai_index``; finding ``llm_fix_json`` is never exported). Mutates in
	place. Each index-family finding gains ``index_advice`` from
	``recipe_enrichment.export_advice``, the advice step the report runs too:
	``route``, ``doctype``, ``table``, ``columns``, ``index_name``, ``text`` and ``code``,
	the report's fix-hint prose and code, ``unknown`` (no verdict: Optimus could not
	tell, or the advisor failed) and ``sort_stays`` ("stays" or "may stay" when a Filesort or
	Temporary Table code leaves the sort or the temporary table in place, or may, else ""),
	or None when the advisor has nothing to say. With
	advice, its ``technical_detail.fix_hint`` is that same text, and its ``title`` and
	``customer_description`` are the report's (``finding_display``: no "Add index" title
	next to a no-code advice). When the advisor raises, the finding carries the report's
	failure note (``RECIPE_FAILED_HINT``, route no_code, no code) and the failures are
	logged once, as a render logs them. Each table's ``recommended_index`` goes through the
	same advisor. One per-export evidence lookup (memoised per table) and one per-export
	query parser (memoised per query) serve both, as in the report."""
	from optimus.analyzers.base import INDEX_FINDING_TYPES
	from optimus.renderer import recipe_enrichment
	from optimus.safe_call import best_effort
	from optimus.settings import read_tracked_apps

	tracked = read_tracked_apps()
	lookup = recipe_enrichment.make_evidence_lookup()
	parser = recipe_enrichment.make_query_parser()
	failed = 0
	errors: list = []
	for f in findings:
		detail = f.get("technical_detail")
		if f.get("finding_type") in INDEX_FINDING_TYPES:
			advice, advice_failed = recipe_enrichment.export_advice(
				f, evidence_lookup=lookup, tracked_apps=tracked, parser=parser, errors=errors,
			)
			failed += advice_failed
			f["index_advice"] = advice
			if advice is not None and isinstance(detail, dict):
				# The report's prose in the report's slot: the analyzer's stored hint ("Add an
				# index on ...") must never sit next to a no_code advice.
				detail["fix_hint"] = advice["text"]
			f.update(recipe_enrichment.finding_display(f, advice))
		if isinstance(detail, dict):
			detail.pop("suggested_ddl", None)
	tables = [t for t in (tables if isinstance(tables, list) else []) if isinstance(t, dict)]
	for t in tables:
		t.pop("ai_index", None)
	table_stats = best_effort(
		lambda: recipe_enrichment.apply_table_recipes(
			tables, evidence_lookup=lookup, tracked_apps=tracked, errors=errors,
		),
		None,
	)
	failed += (table_stats or {}).get("failed", 0)
	recipe_enrichment.log_recipe_failures(failed, where="export", errors=errors)
	lookup.log_unlisted_failures()


@frappe.whitelist()
def export_session(session_uuid: str) -> dict:
	"""Export an Optimus Session as a structured JSON blob for programmatic
	consumption (no HTML parsing): the full session with all child rows, top
	queries, table breakdown and finding technical details.

	Index advice is the report's deterministic advice (``index_advice`` on each
	index-family finding, the table's ``recommended_index``); the analyzer's raw DDL and
	the retired index AI output are not exported.

	Permission: recording user or System Manager only (mirrors the report
	download gate); other users get a permission error.
	"""
	import json

	user = _require_profiler_user()
	if not session_uuid:
		frappe.throw(_("session_uuid is required"))
	_require_session_permission(session_uuid, "read")

	row = frappe.db.get_value(
		"Optimus Session",
		{"session_uuid": session_uuid},
		"name",
		as_dict=True,
	)
	if not row:
		frappe.throw(_("No Optimus Session found for uuid {0}").format(html.escape(str(session_uuid))))

	doc = frappe.get_doc("Optimus Session", row["name"])

	# Permission gate (same logic as retry_analyze)
	roles = set(frappe.get_roles(user))
	if doc.user != user and "System Manager" not in roles and user != "Administrator":
		frappe.throw(_("You can only export your own sessions."), frappe.PermissionError)

	ratelimit.enforce_user_rate_limit("export_session", **_ACTION_LIMITS["export_session"])

	def _parse_json_field(value):
		if not value:
			return []
		try:
			return json.loads(value)
		except Exception:
			return []

	findings = [
		{
			"idx": f.idx,
			"finding_type": f.finding_type,
			"severity": f.severity,
			"title": f.title,
			"customer_description": f.customer_description,
			"technical_detail": _parse_json_field(f.technical_detail_json),
			"estimated_impact_ms": f.estimated_impact_ms,
			"affected_count": f.affected_count,
			"action_ref": f.action_ref,
		}
		for f in (doc.findings or [])
	]
	table_breakdown = _parse_json_field(doc.table_breakdown_json)
	_export_index_advice(findings, table_breakdown)

	return {
		"schema_version": 1,
		"exported_at": frappe.utils.now_datetime().isoformat(),
		"session": {
			"session_uuid": doc.session_uuid,
			"title": doc.title,
			"user": doc.user,
			"status": doc.status,
			"started_at": str(doc.started_at) if doc.started_at else None,
			"stopped_at": str(doc.stopped_at) if doc.stopped_at else None,
			"total_duration_ms": doc.total_duration_ms,
			"total_requests": doc.total_requests,
			"total_queries": doc.total_queries,
			"total_query_time_ms": doc.total_query_time_ms,
			"analyze_duration_ms": getattr(doc, "analyze_duration_ms", None),
			"top_severity": getattr(doc, "top_severity", None),
			"analyzer_warnings": doc.analyzer_warnings,
			# v0.3.0 fields
			"total_python_ms": getattr(doc, "total_python_ms", None),
			"total_sql_ms": getattr(doc, "total_sql_ms", None),
			# v0.13: AI token usage (cumulative spend + refresh count + steps)
			"ai_tokens_spent": getattr(doc, "ai_tokens_spent", None),
			"ai_refresh_count": getattr(doc, "ai_refresh_count", None),
			"ai_steps_tokens": getattr(doc, "ai_steps_tokens", None),
		},
		"actions": [
			{
				"idx": a.idx,
				"action_label": a.action_label,
				"event_type": a.event_type,
				"http_method": a.http_method,
				"path": a.path,
				"recording_uuid": a.recording_uuid,
				"duration_ms": a.duration_ms,
				"queries_count": a.queries_count,
				"query_time_ms": a.query_time_ms,
				"slowest_query_ms": a.slowest_query_ms,
				# v0.3.0: include the call tree (or its overflow marker)
				"call_tree": _parse_json_field(getattr(a, "call_tree_json", None)),
			}
			for a in (doc.actions or [])
		],
		"findings": findings,
		"top_queries": _parse_json_field(doc.top_queries_json),
		"table_breakdown": table_breakdown,
		# v0.3.0 top-level aggregates
		"hot_frames": _parse_json_field(getattr(doc, "hot_frames_json", None)),
		"session_time_breakdown": _parse_json_field(
			getattr(doc, "session_time_breakdown_json", None)
		),
	}


@frappe.whitelist(methods=["POST"])
def retry_analyze(session_uuid: str) -> dict:
	"""Retry the analyze job for a Failed session.

	Lets the session owner, a System Manager or a write-sharee (``_session_action_gate``) recover
	from transient analyzer errors (worker crash, DB timeout, ...) without a Frappe console. The
	session must be Failed; any other status is refused with a clear message.
	"""
	ref = _session_action_gate(session_uuid, action="retry_analyze", statuses=("Failed",))
	ratelimit.enforce_user_rate_limit("retry_analyze", **_ACTION_LIMITS["retry_analyze"])

	from optimus import ai_jobs
	if not ai_jobs.prepare_analyze_retry(ref.docname, ref.session_uuid, requested_by=frappe.session.user):
		frappe.throw(_("The session changed before Retry Analyze. Reload it and try again."),
			frappe.ValidationError, title=_("Optimus"))

	# Clear the cached PDF so the next download regenerates from the fresh HTML.
	try:
		from optimus import pdf_export

		pdf_export.clear_cached_pdf(ref.session_uuid)
	except Exception:
		pass

	# The scheduler-aware enqueue helper, so retry also works where the scheduler is
	# disabled (a bare frappe.enqueue would push to a queue no worker consumes). Passing docname
	# lets the inline cap mark the session Failed with a clear message when it is too large.
	ran_inline = _enqueue_analyze(ref.session_uuid, docname=ref.docname)

	# Read back the final status if inline analyze ran (same contract as stop()).
	final_status = None
	if ran_inline:
		try:
			final_status = frappe.db.get_value("Optimus Session", ref.docname, "status")
		except Exception:
			final_status = None

	return {
		"retried": True,
		"session_uuid": ref.session_uuid,
		"docname": ref.docname,
		"ran_inline": ran_inline,
		"status": final_status,
	}


# The statuses a session can stick in: Recording and the ones analyze still works on. The session
# form keeps the same list (optimus_session.js).
_FORCE_STOP_STATUSES = ("Recording", *_PILL_TRANSIENT_STATUSES)


@frappe.whitelist(methods=["POST"])
def force_stop_session(session_uuid: str) -> dict:
	"""Mark a stuck session as Failed so that Retry Analyze applies. What was captured is kept.

	Needs no scheduler and no worker. Refused only while an analysis is processing the captured
	data, which is when it holds the single-flight flag. A run that only waits, for background jobs
	or for another analysis, can be stopped. Permission: ``_session_action_gate``, as for Retry
	Analyze.
	"""
	ref = _session_action_gate(
		session_uuid,
		action="force_stop_session",
		statuses=_FORCE_STOP_STATUSES,
		status_hint=_("Force Stop only ends a session that has not finished. This one is {0}."),
	)
	ratelimit.enforce_user_rate_limit("force_stop_session", **_ACTION_LIMITS["force_stop_session"])

	from optimus import ai_jobs, analyze

	if analyze.is_singleflight_holder(ref.session_uuid):
		frappe.throw(
			_("This session is still being analyzed. If it does not finish, try again in {0} minutes.").format(
				analyze._SINGLEFLIGHT_TTL_SECONDS // 60
			),
			frappe.ValidationError, title=_("Optimus"),
		)
	if not ai_jobs.force_stop_session(ref.docname, ref.session_uuid,
			requested_by=frappe.session.user, statuses=_FORCE_STOP_STATUSES):
		frappe.throw(_("The session changed before Force Stop. Reload it and try again."),
			frappe.ValidationError, title=_("Optimus"))
	analyze._publish_session_event("optimus_session_failed", session_uuid=ref.session_uuid, docname=ref.docname)
	return {"stopped": True, "session_uuid": ref.session_uuid, "docname": ref.docname, "status": "Failed"}


def _render_session_report(docname: str) -> dict:
	"""Render saved answers and atomically replace the report; caller authorizes access.

	No provider call is made. A failed or stale replacement keeps the previous
	report and PDF reference. RQ timeouts still terminate the worker.
	"""
	from optimus import analyze as _analyze_mod
	from optimus.report_refresh import render_report

	out, failed = _analyze_mod._run_ai_step(
		lambda: render_report(docname), title="optimus ai regenerate report", docname=docname,
	)
	if failed:
		frappe.throw(
			_("Report update could not be confirmed. Saved results are retained. Reload the session and use Regenerate Reports if needed."),
			frappe.ValidationError, title=_("Optimus"),
		)
	return out




@frappe.whitelist(methods=["POST"])
def regenerate_reports(session_uuid: str) -> dict:
	"""Re-render the HTML report from stored session data without re-running any analyzer (fast,
	idempotent). Use it when the template or renderer changed and you want the new UI on an
	already-analyzed session.

	Each call replaces the report File attachment and clears the cached PDF. Allowed on Ready or
	Failed sessions; any other status is refused with the long-standing message that names
	retry_analyze (pinned by the real-bench integration test). Permission:
	``_session_action_gate`` (the owner, a System Manager or a user the session is shared with for
	editing); then the per-user limit. Uses saved AI answers without making new
	provider calls. Use Refresh AI suggestions to request new answers.
	"""
	ref = _session_action_gate(
		session_uuid,
		action="regenerate_reports",
		statuses=("Ready", "Failed"),
		status_hint=_("regenerate_reports requires the session to be in a terminal state (Ready or Failed); this one is '{0}'. Wait for analyze to finish, or use retry_analyze to restart a stuck pipeline."),
	)
	from optimus import ai_jobs
	if ai_jobs.active_refresh(ref.docname):
		frappe.throw(_("Wait for the AI refresh to finish or cancel it before regenerating reports."), frappe.ValidationError)
	ratelimit.enforce_user_rate_limit("regenerate_reports", **_ACTION_LIMITS["regenerate_reports"])
	out = _render_session_report(ref.docname)
	return {
		"regenerated": bool(out.get("regenerated")),
		"session_uuid": ref.session_uuid,
		"docname": ref.docname,
		"recordings_available": out["recordings_available"],
		"actions_total": out["actions_total"],
	}


def _require_system_manager(denied_message: str) -> str:
	"""The profiler user, after refusing anyone who is not a System Manager (or
	Administrator) with ``denied_message``. Optimus Settings itself is System-Manager-only."""
	user = _require_profiler_user()
	if "System Manager" not in set(frappe.get_roles(user)) and user != "Administrator":
		frappe.throw(denied_message, frappe.PermissionError, title=_("Optimus"))
	return user


@frappe.whitelist(methods=["POST"])
def test_ai_connection() -> dict:
	"""Probe the configured AI provider. System-Manager-only (Optimus Settings itself is
	System-Manager-only) and limited per user. Returns ``{"ok": bool, "message": str,
	"model": str}``; never raises on a provider failure (the detail is in ``message``)."""
	_require_system_manager(_("Only a System Manager can test the AI connection."))
	ratelimit.enforce_user_rate_limit("test_ai_connection", **_AI_LIMITS["test_ai_connection"])
	from optimus import ai_fix

	return ai_fix.test_connection()


@frappe.whitelist(methods=["POST"])
def check_cli_session() -> dict:
	"""Read-only check that the selected local CLI (Codex or Claude) is installed and that the
	operator is signed in to it in their own terminal (the real ``~/.codex`` / ``~/.claude``
	login), for the Connect button in Optimus Settings. Never logs in and keeps no token.
	System-Manager-only and limited per user. Returns ``ai_fix._cli_session_status()`` and stores its message in the
	read-only ``ai_subscription_status`` field (best effort)."""
	_require_system_manager(_("Only a System Manager can check the CLI session."))
	ratelimit.enforce_user_rate_limit("check_cli_session", **_AI_LIMITS["check_cli_session"])
	from optimus import ai_fix

	status = ai_fix._cli_session_status()

	def store():
		text = f"{(status.get('message') or '')[:100]} ({_('checked')} {frappe.utils.now_datetime():%Y-%m-%d %H:%M})"
		frappe.db.set_single_value("Optimus Settings", "ai_subscription_status", text, update_modified=False)
		safe_commit()

	safe_call.best_effort(store, None)
	return status


@frappe.whitelist()
def ai_capabilities() -> dict:
	"""The per-section LLM toggles, for the Optimus Session form to decide
	which AI buttons to show. Any logged-in profiler user no Profiler
	Settings read permission needed (the server still enforces the toggles).
	Returns ``{enabled, findings, indexes, humanize}`` (all bools);
	``indexes`` is always False since index advice stopped using the AI."""
	_require_profiler_user()
	from optimus.settings import get_config
	cfg = get_config()
	return {
		"enabled": bool(getattr(cfg, "ai_enabled", False)),
		"findings": bool(getattr(cfg, "ai_suggest_findings", True)),
		"indexes": False,
		"humanize": bool(getattr(cfg, "ai_humanize_steps", True)),
	}


def _refresh_flag(value) -> bool:
	if type(value) is bool:
		return value
	if type(value) is int and value in (0, 1):
		return bool(value)
	if isinstance(value, str) and value.lower() in {"0", "1", "true", "false"}:
		return value.lower() in {"1", "true"}
	frappe.throw(_("Refresh options must be true or false."), frappe.ValidationError)


@frappe.whitelist(methods=["POST"])
def refill_ai_suggestions(
	session_uuid: str, regenerate_all: bool | str | int = False,
	resume_from: str | None = None, retry_uncertain: bool | str | int = False,
) -> dict:
	"""Admit optional AI work. The response describes a queued run, not completed answers.

	The existing route and session argument remain supported. By default only
	missing/outdated fixes are selected; replacing current answers is explicit.
	An existing reservation attaches without depending on Redis availability.
	"""
	ref = _session_action_gate(session_uuid, action="refill_ai_suggestions")
	from optimus import ai_jobs, analyze
	from optimus.settings import get_config

	regenerate_all, retry_uncertain = _refresh_flag(regenerate_all), _refresh_flag(retry_uncertain)
	if resume_from is not None and (not isinstance(resume_from, str) or not resume_from or len(resume_from) > 140):
		frappe.throw(_("Invalid refresh run."), frappe.ValidationError)
	current = ai_jobs.attach_refresh(ref.docname)
	if current:
		return {"ok": True, "status": "already_running", "session_uuid": ref.session_uuid, "refresh": current}
	ratelimit.enforce_user_rate_limit("refill_ai_requests", limit=60, seconds=60)
	cfg = get_config()

	def start_refresh():
		try:
			return ai_jobs.start_refresh(
				docname=ref.docname, session_uuid=ref.session_uuid, requested_by=frappe.session.user,
				regenerate_all=regenerate_all, cap=cfg.ai_refresh_max_findings,
				include_fixes=bool(cfg.ai_suggest_findings), include_steps=bool(cfg.ai_humanize_steps),
				resume_from=resume_from, retry_uncertain=retry_uncertain,
			)
		except ai_jobs.StopRefresh as exc:
			return {"status": "refused", "reason": exc.reason}

	out, failed = analyze._run_ai_step(start_refresh, title="optimus ai refresh admission", session_uuid=ref.session_uuid)
	if failed:
		out = {"status": "unknown"}
	out.update(ok=out["status"] in {"queued", "already_running"}, session_uuid=ref.session_uuid)
	if out["status"] == "refused":
		out["message"] = ai_jobs.admission_message(out.get("reason"))
	return out


@frappe.whitelist()
def ai_refresh_status(session_uuid: str) -> dict:
	"""Read SQL progress even during a queue outage. No per-user polling limit."""
	user = _require_user()
	docname = _require_session_permission(session_uuid)
	from optimus import ai_jobs, analyze

	def status_view():
		refresh = ai_jobs.refresh_state(docname)
		doc = frappe.get_doc("Optimus Session", docname)
		can_write = frappe.has_permission("Optimus Session", "write", docname, user=user)
		can_act = is_profiler_user(user) and may_act_on_session(
			user=user, owner=doc.owner or "", can_read=True,
			can_write=bool(can_write),
		)
		busy = bool(refresh and refresh["state"] in {"queued", "running", "unknown"})
		plan = ai_jobs.refresh_plan(doc) if can_act and not busy and doc.status == "Ready" else None
		return {"status": "ok", "refresh": refresh, "can_act": can_act, "plan": plan,
			"session_uncertain_count": len(ai_jobs.uncertain_attempts(docname))}

	out, failed = analyze._run_ai_step(status_view, title="optimus ai refresh status", session_uuid=session_uuid)
	return {"status": "unknown", "refresh": None, "can_act": False, "plan": None} if failed else out


@frappe.whitelist(methods=["POST"])
def cancel_ai_refresh(session_uuid: str, run_id: str) -> dict:
	"""Cancel only the specified run of an authorized parent, without Redis."""
	ref = _session_action_gate(session_uuid, action="cancel_ai_refresh", statuses=())
	from optimus import ai_jobs
	from optimus import ai_refresh_store as store

	if (not isinstance(run_id, str) or not run_id or len(run_id) > 140
		or frappe.db.get_value(store.RUN, {"name": run_id, "session_name": ref.docname}, "name") != run_id):
		frappe.throw(_("No matching AI refresh was found for this session."), frappe.ValidationError)
	out = ai_jobs.cancel_refresh(run_id, docname=ref.docname, requested_by=frappe.session.user)
	if out["status"] == "cancelled":
		return {"status": "ok", "refresh": out["refresh"]}
	return {**out, "message": ai_jobs.admission_message(out.get("reason"))}


@frappe.whitelist()
def get_installed_apps_for_tracking() -> list[str]:
	"""Return the bench's installed apps for the Optimus Settings ▸ Tracked
	Apps autocomplete, excluding ``optimus`` itself. System-Manager-only.
	"""
	if "System Manager" not in (frappe.get_roles() or []):
		frappe.throw(
			_("Only System Manager can list installed apps for the "
			"Optimus Settings picker.")
		)
	apps = frappe.get_installed_apps() or []
	return [app for app in apps if app != "optimus"]


@frappe.whitelist()
def get_config_profiles() -> dict:
	"""Return the named Sensitivity Profile presets (from
	``optimus.settings._PROFILES``) for the Optimus Settings form's
	``config_profile`` handler to fill threshold fields. System-Manager-only.
	"""
	if "System Manager" not in (frappe.get_roles() or []):
		frappe.throw(
			_("Only System Manager can read the Optimus sensitivity profiles.")
		)
	from optimus import settings
	# Plain dict of dicts JSON-serializable as-is for the whitelist response.
	return {name: dict(values) for name, values in settings._PROFILES.items()}


# ---------------------------------------------------------------------------
# Line profiler API
# ---------------------------------------------------------------------------
# Three whitelisted endpoints that the Optimus Session form's "Line profiling:
# Line Profile" section calls into:
#
#   get_phase2_candidates(session_uuid) populate the curated picker
#   start_line_profile_pass(session_uuid, picks) begin a line profiling run
#   stop_line_profile_pass(run_uuid) end the run, enqueue analyze
#
# Line profiling implementation lives in optimus.line_profile.*
# this surface is the thin transport layer.


def _picker_empty_hint(action_count, with_tree, parsed_ok, candidate_count, ignored_apps_filtered=0):
	"""Map the picker's empty-state counter triple to a human-readable reason,
	shown in the dialog when the curated list is empty so the operator can
	self-diagnose."""
	if action_count == 0:
		return (
			"This session has no recorded actions. Nothing to "
			"line-profile - capture a session that exercises the "
			"slow flow first."
		)
	if with_tree == 0:
		return (
			"None of this session's actions carry a captured call "
			"tree. Most common cause: this session was analyzed "
			"before the Sprint-1 HMAC fix loaded. Run ``bench "
			"restart`` and capture a new session. Existing Ready "
			"sessions can be repaired only by re-running analyze."
		)
	if parsed_ok == 0:
		return (
			"Actions carry call trees but none parsed as valid "
			"JSON. Check the bench log for 'Failed to deserialize "
			"pyi tree' or 'optimus analyze' error entries."
		)
	if candidate_count and ignored_apps_filtered >= candidate_count:
		# Built, but all dropped as Ignored Apps.
		return (
			f"Call trees loaded, but all {ignored_apps_filtered} candidate "
			"frame(s) belong to apps on your Ignored Apps list, so none are "
			"offered here. Remove that app from Optimus Settings › Ignored "
			"Apps (keep at least one entry clearing the list restores the "
			"framework-app defaults), or type the function you want below."
		)
	if candidate_count == 0:
		return (
			"Call trees loaded but every frame was filtered out as "
			"framework plumbing. The session may be too short or "
			"hit only framework code. Use the textbox below to type "
			"the function you want."
		)
	return ""


@frappe.whitelist()
def get_phase2_candidates(session_uuid: str) -> dict:
	"""Return the curated candidate list for the line profiling picker UI.

	Parses each action's ``call_tree_json`` and builds a top-30 list of
	user-app frames (framework apps surfaced separately as "observations").
	The response also carries a ``diagnostic`` dict the dialog renders as a
	callout when both lists are empty, explaining why.
	"""
	import json as _json

	from optimus.line_profile import capture as _lp_capture
	from optimus.line_profile import picker as _lp_picker

	_require_profiler_user()
	# SECURITY: ownership gate a line profiling read exposes the session's captured
	# call-tree internals (function names, file paths). Without this, any Optimus
	# User holding another user's session_uuid could read it.
	parent_docname = _require_session_permission(session_uuid, "read")

	doc = frappe.get_doc("Optimus Session", parent_docname)

	trees = []
	for action in (doc.actions or []):
		raw = action.call_tree_json
		if not raw:
			continue
		try:
			tree = _json.loads(raw)
		except (TypeError, ValueError):
			continue
		# pyinstrument trees are stored either as the full session shape
		# (``{root: {...}}``) or just the root node.
		if isinstance(tree, dict) and "root" in tree:
			tree = tree["root"]
		trees.append(tree)

	# Phase K v0.7 GA: tree-indented DFS picker - parents land in the
	# list before their children, each row tagged with ``depth`` so
	# the JS dialog can render hierarchy via indented labels.
	candidates = _lp_picker._build_tree_indented_candidates(trees)
	# Pre-filter count for the diagnostic/hint captured before the ignored
	# filter reassigns ``candidates`` below.
	raw_candidate_count = len(candidates)

	# Drop candidates whose app is on the Ignored Apps list the report
	# already excludes those apps, so offering them here would be inconsistent.
	try:
		from optimus.settings import get_ignored_apps
		_ignored_apps = get_ignored_apps()
	except Exception:
		_ignored_apps = ()
	candidates, ignored_apps_filtered = _lp_picker.filter_out_ignored_apps(
		candidates, _ignored_apps
	)

	# v0.6.0 Round 6: surface the configured auto-expand default so the
	# picker dialog ticks/un-ticks its checkbox per Optimus Settings.
	try:
		from optimus.settings import get_config
		default_auto_expand = bool(get_config().phase2_default_auto_expand)
	except Exception:
		default_auto_expand = True

	action_count = len(doc.actions or [])
	actions_with_tree = sum(
		1 for a in (doc.actions or []) if a.call_tree_json
	)
	trees_parsed_ok = len(trees)

	return {
		"session_uuid": session_uuid,
		"docname": parent_docname,
		"candidates": [c for c in candidates if not c["is_framework"]],
		"observations": [c for c in candidates if c["is_framework"]],
		"line_profiler_available": _lp_capture.is_line_profiler_available(),
		"default_auto_expand": default_auto_expand,
		"diagnostic": {
			"action_count": action_count,
			"actions_with_call_tree_json": actions_with_tree,
			"trees_parsed_ok": trees_parsed_ok,
			"raw_candidates_before_filter": raw_candidate_count,
			"ignored_apps_filtered": ignored_apps_filtered,
			"hint": _picker_empty_hint(
				action_count,
				actions_with_tree,
				trees_parsed_ok,
				raw_candidate_count,
				ignored_apps_filtered=ignored_apps_filtered,
			),
		},
	}


@frappe.whitelist(methods=["POST"])
def start_line_profile_pass(session_uuid: str, picks: str | list, auto_expand: bool = True) -> dict:
	"""Begin a line-profile run on a finished session.

	``picks`` is a JSON-encoded (or parsed) list of ``{dotted_path, source}``
	entries. When ``auto_expand`` is true (default), each curated pick is
	walked down phase-1's call tree (``picker.expand_hot_chain``) so the run
	instruments the full hot chain; free-form picks pass through unchanged.

	Gated by ``_session_action_gate`` (Ready session; owner, System Manager or write-sharee). The
	run instruments the caller's own requests, so ``user`` is the caller.
	"""
	import json as _json
	import uuid as _uuid

	from optimus.line_profile import capture as _lp_capture
	from optimus.line_profile import picker as _lp_picker

	ref = _session_action_gate(session_uuid, action="start_line_profile_pass")
	ratelimit.enforce_user_rate_limit("start_line_profile_pass", **_ACTION_LIMITS["start_line_profile_pass"])
	user = frappe.session.user
	parent_docname = ref.docname

	# The picks arg often arrives as a string from JS accept both shapes.
	if isinstance(picks, str):
		if len(picks) > 64000:
			frappe.throw(_("The selected function list is too large."), frappe.ValidationError, title=_("Optimus"))
		try:
			picks_list = _json.loads(picks)
		except (_json.JSONDecodeError, RecursionError):
			frappe.throw(_("picks must be a JSON list of {dotted_path, source} entries."), frappe.ValidationError, title=_("Optimus"))
	else:
		picks_list = picks
	if not isinstance(picks_list, list) or not picks_list:
		frappe.throw(_("Provide at least one function to line-profile."), frappe.ValidationError, title=_("Optimus"))
	try:
		_lp_capture.validate_picks(picks_list)
	except _lp_capture.CaptureError as exc:
		frappe.throw(str(exc), frappe.ValidationError, title=_("Optimus"))

	# Coerce auto_expand from the JS payload (frappe.call sends "true"/"false"
	# strings; whitelisted view fns accept Python types when available).
	if isinstance(auto_expand, str):
		auto_expand = auto_expand.lower() in ("true", "1", "yes")
	auto_expand = bool(auto_expand)

	# Phase-1 must not be active for the same user phase 1 and line profiling
	# read separate Redis flags but only one can be active at a time.
	if session.get_active_session_for(user):
		frappe.throw(
			_("You currently have a profiling session recording. Stop it before starting a line profiling run."),
			frappe.ValidationError,
			title=_("Optimus"),
		)


	# Reject if the user already has a line profiling run in flight elsewhere.
	if _lp_capture.is_active(user, fresh=True):
		frappe.throw(_("You already have a line profiling run active."), frappe.ValidationError, title=_("Optimus"))

	# Auto-expand curated picks via phase-1's call tree. Curated picks come
	# in as {dotted_path, source: "curated"}; the expansion adds their hot
	# user-code descendants up to the framework boundary. Free-form picks
	# (source != "curated") aren't expanded we don't know if they appeared
	# in phase 1 at all.
	expansions: list[dict] = []
	server_expanded: set[str] = set()
	if auto_expand:
		# Load the phase-1 call trees once so expand_hot_chain can search
		# across all action recordings for the hottest match.
		parent_doc = frappe.get_doc("Optimus Session", parent_docname)
		trees: list[dict] = []
		for action in (parent_doc.actions or []):
			raw = action.call_tree_json
			if not raw:
				continue
			try:
				tree = _json.loads(raw)
			except (TypeError, ValueError):
				continue
			if isinstance(tree, dict) and "root" in tree:
				tree = tree["root"]
			trees.append(tree)

		seen: set[str] = set()
		# v0.6.0 Round 6: auto-expand depth + min-ms thresholds now read
		# from Optimus Settings (cached) rather than baked into the
		# helper's defaults. Resolved once outside the loop.
		from optimus.settings import get_config as _get_config
		try:
			_cfg = _get_config()
			# v0.13.x: 0 is the "unlimited" sentinel (depth = walk to
			# leaves; min_ms = no minimum to follow). The ``or DEFAULT``
			# fallback only fires when the cfg attr is genuinely missing
			# (legacy pickled OptimusConfig from a pre-v0.13.x bench), so
			# read with a sentinel and check explicitly.
			_max_depth = getattr(_cfg, "auto_expand_max_depth", None)
			_max_depth = int(_max_depth) if _max_depth is not None else 10
			_min_ms = getattr(_cfg, "auto_expand_min_ms", None)
			_min_ms = float(_min_ms) if _min_ms is not None else 50.0
		except Exception:
			_max_depth, _min_ms = 10, 50.0

		expanded_picks: list[dict] = []
		for entry in picks_list:
			dotted = entry.get("dotted_path") or ""
			source = entry.get("source", "freeform")
			# Free-form picks pass through unchanged; we keep them as-is so
			# the resolver can still flag import errors inline.
			if source != "curated":
				if dotted and dotted not in seen:
					seen.add(dotted)
					expanded_picks.append(entry)
				continue
			chain = _lp_picker.expand_hot_chain(
				trees, dotted, max_depth=_max_depth, min_ms=_min_ms,
			)
			if not chain:
				# Picked function wasn't in any phase-1 call tree (rare
				# the picker UI sources from those same trees). Pass it
				# through so the resolver can still attempt it.
				if dotted and dotted not in seen:
					seen.add(dotted)
					expanded_picks.append(entry)
				continue
			# Track that the chain came from this curated pick so the form
			# can show "instrumented N functions: validate → ... → ..."
			expansions.append({
				"original": dotted,
				"chain": [c["dotted_path"] for c in chain],
			})
			for chain_entry in chain:
				cdp = chain_entry["dotted_path"]
				if chain_entry["depth"] > 0:
					server_expanded.add(cdp)
				if cdp and cdp not in seen:
					seen.add(cdp)
					expanded_picks.append({
						"dotted_path": cdp,
						"source": "curated" if chain_entry["depth"] == 0 else "auto_expand",
					})
		picks_list = expanded_picks
		if not picks_list:
			frappe.throw(_("Provide at least one function to line-profile."), frappe.ValidationError, title=_("Optimus"))

	run_uuid = _uuid.uuid4().hex
	try:
		prepared = (_lp_capture.prepare_line_profile_picks(picks_list, server_expanded=frozenset(server_expanded))
			if server_expanded else _lp_capture.prepare_line_profile_picks(picks_list))
	except _lp_capture.CaptureError as exc:
		frappe.throw(str(exc), frappe.ValidationError, title=_("Optimus"))

	_lock_phase2_for_write(parent_docname)
	_session_action_gate(session_uuid, action="start_line_profile_pass")
	parent = frappe.get_doc("Optimus Session", parent_docname)
	_refuse_at_run_cap(parent)
	resolved = _persist_phase2_capture(parent, parent_docname, session_uuid, run_uuid, user, prepared)

	from optimus.realtime import publish_session_event
	publish_session_event("phase_2_run_recording", {
		"session_uuid": session_uuid,
		"docname": parent_docname,
		"run_uuid": run_uuid,
		"user": user,
	})

	return {
		"run_uuid": run_uuid,
		"session_uuid": session_uuid,
		"docname": parent_docname,
		"resolved_picks": resolved,
		"expansions": expansions,
		"auto_expanded": bool(auto_expand and expansions),
	}


def _run_pick_entry(resolved: dict) -> dict:
	entry = {"dotted_path": resolved["dotted_path"], "source": resolved.get("source", "freeform")}
	if not resolved.get("eligible"):
		entry.update(eligible=False, ineligible_reason=str(resolved.get("ineligible_reason") or ""))
	return entry


def _persist_phase2_capture(parent, parent_docname, session_uuid, run_uuid, user, prepared):
	"""Publish prepared input and save its actor under the caller's admission lock."""
	from optimus import ai_fix as _ai_fix
	from optimus.line_profile import capture as _lp_capture
	from optimus.line_profile.jobs import capture_creation
	guard = _ai_fix._InterruptGuard(base=True)
	failure = None
	try:
		with guard:
			resolved = _lp_capture.start_line_profile_pass(
				session_uuid=session_uuid, run_uuid=run_uuid, user=user, prepared=prepared,
			)
			parent.append("phase_2_runs", {
				"run_uuid": run_uuid, "recording_user": user,
				"status": "Recording", "started_at": now_datetime(),
				"picks_json": frappe.as_json([_run_pick_entry(r) for r in resolved]),
			})
			with capture_creation(parent_docname, run_uuid, user):
				_save_parent_bypassing_perms(parent)
	except Exception as exc:
		failure = exc
	if guard.pending() or failure is not None:
		_cleanup_failed_capture(run_uuid, user, guard)
		if guard.pending():
			failure = prepared = None
			raise guard.interrupt()
		if isinstance(failure, _lp_capture.CaptureError):
			frappe.throw(str(failure), frappe.ValidationError, title=_("Optimus"))
		raise failure

	return resolved


def _cleanup_failed_capture(run_uuid, user, guard):
	"""Compensate only this admission, even if Redis lost its acknowledgement.
	SQL/Redis cannot commit together. A hard process death leaves a bounded
	active TTL; explicit force-stop recovers the orphan. An ambiguous SQL commit
	may leave a Recording row whose missing input is reported as Failed later.
	"""
	from optimus import ai_fix as _ai_fix
	from optimus.line_profile import capture
	for action in (frappe.db.rollback, lambda: capture.stop_line_profile_pass(run_uuid, user),
		lambda: capture.cleanup_run(run_uuid)):
		failure_type = None
		try:
			with guard:
				action()
		except Exception as exc:
			# Cleanup cannot hide the original failure. No captured data in logs.
			failure_type = type(exc).__name__
		if failure_type:
			try:
				with guard:
					_ai_fix.log_ai_failure("optimus ai line profiling admission cleanup", RuntimeError(failure_type))
			except Exception:
				pass  # The caller still reports the admission failure.


@frappe.whitelist(methods=["POST"])
def force_stop_phase2() -> dict:
	"""Recover only the caller's captures, with locked status and identity checks."""
	from optimus.line_profile.jobs import force_stop_captures

	user = _require_profiler_user()
	ratelimit.enforce_user_rate_limit("force_stop_phase2", **_ACTION_LIMITS["stop_line_profile_pass"])
	return force_stop_captures(user)


@frappe.whitelist(methods=["POST"])
def stop_line_profile_pass(run_uuid: str) -> dict:
	"""Stop capture and queue durable line profiling analysis; never compute inline."""
	ref, _run = _phase2_run_gate(run_uuid, action="stop_line_profile_pass", run_statuses=("Recording",))
	ratelimit.enforce_user_rate_limit("stop_line_profile_pass", **_ACTION_LIMITS["stop_line_profile_pass"])
	from optimus.line_profile import capture as _lp_capture
	from optimus.line_profile import jobs as _lp_jobs

	_lp_capture.stop_line_profile_pass(run_uuid, _run.get("recording_user") or ref.user)
	return _phase2_admission_result(_lp_jobs.request(
		ref.docname, ref.session_uuid, run_uuid, frappe.session.user, from_recording=True,
	))


@frappe.whitelist(methods=["POST"])
def retry_phase2_analyze(run_uuid: str) -> dict:
	"""Queue a bounded retry, or attach to its current live analysis generation.

	Permissions and the per-user limit precede admission. Analyzing means
	queued or running; completion arrives through the saved row/realtime event.
	"""
	ref, _run = _phase2_run_gate(run_uuid, action="retry_phase2_analyze", run_statuses=("Analyzing", "Failed"))
	from optimus.line_profile import capture as _lp_capture
	from optimus.line_profile import jobs as _lp_jobs

	# Every refusal comes before the rate limit, so it costs no budget.
	if _run["status"] == "Failed":
		# A retried Failed run counts toward the limit again, so it needs a free slot.
		_refuse_at_run_cap(frappe.get_doc("Optimus Session", ref.docname))
	state = frappe.db.get_value("Optimus Phase Two Run", {"run_uuid": run_uuid},
		["status", "analyze_generation", "analyze_lease_until", "analyze_attempts"], as_dict=True)
	# A live analysis attaches whatever its attempts or input.
	if not _lp_jobs.is_live(state):
		if state and (state.get("analyze_attempts") or 0) >= _lp_jobs.MAX_ATTEMPTS:
			_phase2_admission_result({"status": "Refused", "reason": "retry_limit"})
		if not _phase2_input_present(_lp_capture, run_uuid):
			frappe.throw(_("This line profiling run's captured data is gone. Record a new line-profile pass."),
				frappe.ValidationError, title=_("Optimus"))
	ratelimit.enforce_user_rate_limit("retry_phase2_analyze", **_ACTION_LIMITS["retry_phase2_analyze"])
	return _phase2_admission_result(_lp_jobs.request(ref.docname, ref.session_uuid, run_uuid, frappe.session.user))


def _phase2_input_present(capture, run_uuid: str) -> bool:
	"""Fail open like the form: an unreadable Redis lets the retry through to the job's own check."""
	try:
		return bool(capture.runs_with_input([run_uuid]))
	except Exception:
		return True


def _refuse_at_run_cap(parent) -> None:
	from optimus.line_profile.jobs import runs_counted_by_limit
	from optimus.settings import get_config

	cap = get_config().phase2_max_runs_per_session
	if cap > 0 and runs_counted_by_limit(parent.phase_2_runs) >= cap:
		frappe.throw(
			_(
				"This session already has {0} line profiling runs, the most allowed. "
				"Record a new session, or raise Line Profiling: Max Runs per Session in Optimus Settings."
			).format(cap),
			frappe.ValidationError, title=_("Optimus"))


def _phase2_admission_result(out: dict) -> dict:
	if out["status"] == "Refused":
		messages = {
			"no_worker": _("Line profiling needs a worker listening on the long queue. Start a worker and retry analysis."),
			"queue_unavailable": _("Line profiling worker availability could not be checked. Check Redis and the long queue worker, then retry analysis."),
			"ai_refresh": _("Wait for the AI refresh to finish or cancel it before retrying line profiling."),
			"not_ready": _("Line profiling requires a Ready session. Wait for profiling analysis to finish."),
			"not_retryable": _("This line profiling run is no longer retryable. Reload the session."),
			"retry_limit": _("Line profiling retry limit reached. Record a new line-profile pass."),
			"run_limit": _(
				"This session is at its line profiling run limit. "
				"Record a new session, or raise Line Profiling: Max Runs per Session in Optimus Settings."
			),
			"permission": _("Session permissions changed. Reload the session before retrying."),
		}
		frappe.throw(messages.get(out.get("reason"), _("The line profiling run is unavailable. Reload the session.")),
			frappe.ValidationError, title=_("Optimus"))
	return out


@frappe.whitelist(methods=["POST"])
def retry_phase2_analyzes_batch(run_uuids: str | list) -> dict:
	"""Batch variant of ``retry_phase2_analyze``: retries a list of
	``run_uuid``s in a single server round-trip instead of N client calls.

	At most five entries are accepted; duplicate runs are retried once.
	Each retry uses the single-run per-user limit. A rate limit refusal stops the
	batch; other per-run failures are isolated. The response carries a per-run
	status list plus an aggregate tally."""
	import json as _json

	from optimus.ai_fix import _InterruptGuard

	_require_profiler_user()

	# Accept JSON-encoded list (Frappe's whitelisted-API arg marshalling
	# stringifies lists when they cross the request boundary) OR a real
	# Python list when called from another server-side helper.
	if isinstance(run_uuids, str):
		try:
			run_uuids = _json.loads(run_uuids)
		except (TypeError, ValueError):
			frappe.throw(_("run_uuids must be a JSON array of run-uuid strings."), frappe.ValidationError, title=_("Optimus"))
	if not isinstance(run_uuids, (list, tuple)) or not run_uuids:
		frappe.throw(_("run_uuids must be a non-empty list of run-uuid strings."), frappe.ValidationError, title=_("Optimus"))

	if len(run_uuids) > 5:
		frappe.throw(_("Retry at most 5 line profiling runs per request."), frappe.ValidationError, title=_("Optimus"))

	seen: set[str] = set()
	results: list[dict] = []
	for run_uuid in run_uuids:
		if not isinstance(run_uuid, str) or not run_uuid.strip():
			results.append({"run_uuid": run_uuid, "status": "Skipped",
			                "error": "empty / non-string run_uuid"})
			continue
		if run_uuid in seen:
			continue
		seen.add(run_uuid)
		failure_kind = None
		guard = _InterruptGuard(base=True)
		try:
			with guard:
				results.append(retry_phase2_analyze(run_uuid))
		except frappe.RateLimitExceededError:
			raise
		except Exception as exc:
			failure_kind = type(exc).__name__
			# Keep exception text out of the RPC response.
			results.append({
				"run_uuid": run_uuid,
				"status": "Failed",
				"error": _("Line profiling retry could not be confirmed. Reload the run before retrying; ask your administrator if it keeps failing."),
			})
		if guard.pending():
			raise guard.interrupt()
		if failure_kind and failure_kind not in {"ValidationError", "PermissionError", "DoesNotExistError"}:
			safe_call.log_error_line(f"Optimus line profiling retry failed ({failure_kind}).")

	# Quick aggregate for the UI to render a single message.
	tallies = {"Ready": 0, "Failed": 0, "Analyzing": 0, "Skipped": 0}
	for r in results:
		st = r.get("status") or "Failed"
		tallies[st] = tallies.get(st, 0) + 1

	return {
		"count": len(results),
		"tallies": tallies,
		"results": results,
	}
