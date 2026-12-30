app_name = "optimus"
app_title = "Optimus"
app_publisher = "Aerele Technologies"
app_description = "Flow-aware performance profiler for Frappe and ERPNext"
app_email = "hello@aerele.in"
app_license = "mit"
app_logo_url = "/assets/optimus/images/optimus_logo.png"  # optimus icon (optimus/public/images)

# Apps
# ------------------

required_apps = ["frappe"]

# Desk assets (Phase 5)
# ---------------------
# The floating start/stop widget is injected into every Desk page. The widget
# JS itself checks that the user is a System Manager before showing,
# so users without permission see nothing.

# v0.5.2: cache-buster is now the file's mtime + __version__ combined.
# Pre-v0.5.2 we used __version__ alone, which meant any JS/CSS change
# between releases shipped invisibly to browsers still holding the
# previous version's cached file (Frappe's dev server sends
# Cache-Control: max-age=43200, 12h). A real user report showed
# realtime-event code shipped in v0.5.2 was still running the v0.5.1
# HTTP-polling code in the browser because the cache-buster URL
# /assets/.../floating_widget.js?v=0.5.1 was unchanged the version
# wasn't bumped when JS was edited. Using mtime auto-invalidates on
# every file edit during development and still includes __version__
# so release-to-release upgrades invalidate cleanly on production
# (where mtimes are stable but version differs).
import os as _os

from optimus import __version__ as _frappe_profiler_version
from optimus.timing import JANITOR_INTERVAL_MINUTES as _JANITOR_INTERVAL_MINUTES


def _asset_version(relative_path: str) -> str:
	"""Return ``<__version__>.<mtime>`` for a file under public/, or just
	``<__version__>`` if the file can't be stat'd. The mtime component makes any
	JS/CSS edit auto-invalidate the browser cache without a manual __version__
	bump (stat'd at hooks.py import time, so a bench restart after a deploy
	captures the new mtime).
	"""
	try:
		full_path = _os.path.join(
			_os.path.dirname(__file__), "public", relative_path
		)
		mtime = int(_os.path.getmtime(full_path))
		return f"{_frappe_profiler_version}.{mtime}"
	except Exception:
		return _frappe_profiler_version


_widget_js_v = _asset_version("js/floating_widget.js")
_frontend_js_v = _asset_version("js/optimus_frontend.js")
_widget_css_v = _asset_version("css/floating_widget.css")
_pill_js_v = _asset_version("js/optimus_pill_state.js")

app_include_js = [
	# Pure pill state logic; must load before floating_widget.js.
	f"/assets/optimus/js/optimus_pill_state.js?v={_pill_js_v}",
	f"/assets/optimus/js/floating_widget.js?v={_widget_js_v}",
	# v0.5.0: browser-side metrics shim (fetch/XHR wrap + Web Vitals).
	# Loads after floating_widget.js so the widget is already in the DOM
	# when optimus_frontend.js reads its data-session-uuid attribute.
	f"/assets/optimus/js/optimus_frontend.js?v={_frontend_js_v}",
]
app_include_css = f"/assets/optimus/css/floating_widget.css?v={_widget_css_v}"

# Installation
# ------------

after_install = "optimus.install.after_install"
before_uninstall = "optimus.install.before_uninstall"
# Seeds the AI refresh admission mutex again if a rollback removed it (idempotent).
after_migrate = ["optimus.install.after_migrate"]

# Boot session
# ------------
# Attaches `optimus_enabled` to `frappe.boot` so the floating widget
# can hide itself when the master kill-switch is off. Without this,
# an admin who disables Optimus Settings still sees the widget
# which is a dead button (clicking Start does nothing because
# before_request short-circuits). See floating_widget.js for the
# corresponding client-side guard.
boot_session = "optimus.boot.boot_session"

# Request lifecycle (normal profile)
# ---------------------------
# These hooks run AFTER frappe's own recorder hooks, so by the time
# `before_request` runs, frappe.recorder.record() has already been called
# (and is a no-op without the global flag). Our hook then decides per-user
# whether to force-activate the recorder for this request.
#
# For HTTP, after_request runs in application()'s finally BEFORE frappe.recorder.dump() (WSGI ClosingIterator), so the recorder hash isn't written yet data to attach must ride an Optimus sidecar key merged at analyze time, never an RMW of the recorder hash (jobs reverse the order: dump before after_job).

before_request = [
	"optimus.hooks_callbacks.before_request",
	"optimus.line_profile.hooks.before_request_line_profile",
]
# API key, Basic and OAuth requests get their user only after before_request, so the phase-1 hook
# runs again here. Never put a NEW dotted path here: Frappe calls these with no try on every
# request, and the cached hooks list can be newer than the code of a running worker.
auth_hooks = before_request[:1]
after_request = [
	"optimus.hooks_callbacks.after_request",
	"optimus.line_profile.hooks.after_request_line_profile",
]

# Background job lifecycle (line profiling)
# ----------------------------------
# These mirror the request hooks. The frappe.enqueue monkey-patch in
# optimus/__init__.py injects `_profiler_session_id` into job
# kwargs at enqueue time and `before_job` reads (and pops) it to decide
# whether to activate recording for this job.
#
# This is how a customer's "save Sales Invoice → submit" flow captures
# both the synchronous HTTP requests AND the background jobs that the
# submit triggers (GL postings, stock updates, etc.) under one session.

before_job = [
	"optimus.hooks_callbacks.before_job",
	"optimus.line_profile.hooks.before_job_line_profile",
]
after_job = [
	"optimus.hooks_callbacks.after_job",
	"optimus.line_profile.hooks.after_job_line_profile",
]

# Keep live sessions, recordings and Optimus's own Redis state (analyze lock, rate limits,
# error-log dedupe keys; all have a TTL) when a save calls frappe.clear_cache().
persistent_cache_keys = ["profiler:*", "optimus:*"]

# Janitor (Phase 6)
# -----------------
# Sweep stale Recording sessions (started but never explicitly stopped)
# and stuck Analyzing sessions (worker crashed mid-analyze) every 5 minutes.

scheduler_events = {
	"cron": {
		"* * * * *": ["optimus.ai_jobs.recover_pending", "optimus.line_profile.jobs.recover_pending"],
		f"*/{_JANITOR_INTERVAL_MINUTES} * * * *": [
			"optimus.janitor.sweep_stale_sessions",
		],
	},
	"daily": [
		"optimus.janitor.sweep_old_sessions",
	],
}

# File permission gate (Phase 6)
# ------------------------------
# Restrict File permission checks for raw reports and recordings to System
# Manager + the recording user (form load, REST, frappe.has_permission).
# Direct /private/files downloads bypass this hook: a parent Session
# read-sharee can still download the raw artifacts through Frappe's rule.

has_permission = {
	"File": "optimus.permissions.file_has_permission",
}

# v0.4.0: doc_events hooks.
# - User.validate auto-grants Optimus User to any user that has
#   System Manager. See install.on_user_role_change for the logic.
# - Error Log.before_insert masks the stored AI API key (and other key
#   shapes) in the Error Log rows from Optimus's AI code or holding the
#   key as Frappe inserts them, the rows Frappe's save_to_db takes from the
#   deferred-insert queue included; every other row is left as it was. See
#   optimus/error_log_mask.py.
doc_events = {
	"File": {
		"before_validate": "optimus.managed.protect_file",
		"before_insert": "optimus.managed.protect_file",
	},
	**{doctype: {
		"before_validate": "optimus.managed.protect_child",
		"before_insert": "optimus.managed.protect_child",
		"on_trash": "optimus.managed.protect_child",
	} for doctype in ("Optimus Action", "Optimus Finding", "Optimus Background Job", "Optimus Phase Two Run")},
	"User": {
		"validate": "optimus.install.on_user_role_change",
	},
	"Error Log": {
		"before_insert": "optimus.error_log_mask.mask_error_log",
	},
}
