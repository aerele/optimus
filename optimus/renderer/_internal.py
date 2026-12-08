# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""HTML report renderer for an Optimus Session.

Renders one admin-scoped report with full data (raw SQL literals, request
headers, form data, full stack traces), gated to System Manager plus the
recording user via the File permission hook (permissions.py:file_has_permission).
The template is loaded straight from disk (not Frappe's Jinja env) so the
renderer is unit-testable without a running site.
"""

import functools
import json
import logging
import os
import re
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup

from optimus.ai_guardrails import render_validation_budget
from optimus.analyzers.base import (
	DEFAULT_DISPLAY_THRESHOLD_MS,
	OWN_EXCLUDED_KEY,
	SEVERITY_ORDER,
	format_duration_markers,
	format_durations,
	installed_apps_allowlist,
	strip_own_calls,
)

# Sensitive-data redaction lives in ``optimus/redaction.py`` (pure
# functions, no Frappe imports) so the recorder-patch path in
# ``optimus/__init__.py`` can run them at CAPTURE time before raw
# values reach Redis or the persisted DocType JSON. The renderer calls
# them as defense-in-depth (catches older sessions written under the
# pre-patch contract, plus any code path where the patch didn't fire).
# Settings-driven extras: ``OptimusConfig.sensitive_sql_columns`` /
# ``sensitive_form_keys`` (additive never replaces the defaults).
from optimus.dbdialect import redaction_dialect
from optimus.redaction import is_key_bearing_endpoint as _is_key_bearing_endpoint
from optimus.redaction import is_oauth_callback as _is_oauth_callback
from optimus.redaction import redact_call_queries as _redact_call_queries_base
from optimus.redaction import redact_sensitive as _redact_sensitive_base
from optimus.redaction import redact_sql_literals as _redact_sql_literals_base
from optimus.redaction_log import log_redaction_drift, log_redaction_failure

# v0.10.0+: Pygments syntax highlighting + the diff-block helpers moved to
# ``optimus/renderer/syntax.py``. They're imported here under the same
# names so existing call sites in this file resolve unchanged. The lazy
# import of Pygments still happens on first call to ``_ensure_pygments``,
# so the import-time cost story is preserved.
from optimus.renderer.syntax import (
	_ensure_pygments,
	_highlight_all_snippets,
	_highlight_diff_html,
	_highlight_python_block_cached,
	_highlight_python_snippet,
)


def _settings_extras() -> tuple[tuple[str, ...], tuple[str, ...]]:
	"""Read the live ``sensitive_form_keys`` / ``sensitive_sql_columns`` extras
	from Optimus Settings. Falls back to empty tuples on any error (the
	``optimus.redaction`` defaults still apply)."""
	from optimus.redaction_extras import form_key_extras

	try:
		from optimus.settings import get_config

		columns = tuple(getattr(get_config(), "sensitive_sql_columns", ()) or ())
	except Exception:
		columns = ()
	return (form_key_extras(), columns)


def _redact_sensitive(payload, mask_key=False, mask_code=False, header=False):
	"""Redact sensitive keys from ``payload`` via
	``optimus.redaction.redact_sensitive``, reading the live extra-keys
	list from settings."""
	extra_keys, _ = _settings_extras()
	return _redact_sensitive_base(
		payload, extra_keys=extra_keys, mask_key=mask_key, mask_code=mask_code, header=header
	)


def _redact_request_fields(rec: dict) -> None:
	"""Mask ``rec``'s form_dict and headers in place: sensitive names, URL query secrets, and the
	bare ``key`` of a key-bearing endpoint (reset and share links)."""
	if isinstance(rec.get("form_dict"), dict):
		rec["form_dict"] = _redact_sensitive(
			rec["form_dict"],
			mask_key=_is_key_bearing_endpoint(rec.get("path"), rec.get("cmd")),
			mask_code=_is_oauth_callback(rec.get("path"), rec.get("cmd")),
		)
	if isinstance(rec.get("headers"), dict):
		rec["headers"] = _redact_sensitive(rec["headers"], header=True)


def _redact_sql_literals(sql_str: str) -> str:
	"""Redact SQL literals in ``sql_str`` via
	``optimus.redaction.redact_sql_literals``, reading the live
	extra-columns list from settings."""
	_, extra_cols = _settings_extras()
	return _redact_sql_literals_base(sql_str, extra_columns=extra_cols, dialect=redaction_dialect())


def _redact_call_queries(calls) -> None:
	"""Mutate ``calls`` in place, redacting each query's SQL literals via
	``optimus.redaction.redact_call_queries`` with the live extra columns."""
	_, extra_cols = _settings_extras()
	counts = _redact_call_queries_base(
		calls, extra_columns=extra_cols, dialect=redaction_dialect(), on_error=log_redaction_failure
	)
	log_redaction_drift(counts)


# Slow Query SQL longer than this many characters renders in a collapsed <details>.
SQL_COLLAPSE_CHARS = 2000


def redact_finding_sql(findings) -> None:
	"""Redact the full SQL a Slow Query card shows, one finding at a time.

	Fails closed: a finding whose SQL cannot be redacted (a regex error or a
	non-string value) loses its SQL block instead of showing it raw.
	"""
	dialect = redaction_dialect()
	for finding in findings:
		detail = finding.get("technical_detail")
		if finding.get("finding_type") != "Slow Query" or not isinstance(detail, dict):
			continue
		if not detail.get("normalized_query"):
			continue
		try:
			_, extra_cols = _settings_extras()
			sql = detail["normalized_query"]
			if not isinstance(sql, str):
				raise TypeError(f"query is {type(sql).__name__}, not str")
			detail["normalized_query"] = _redact_sql_literals_base(
				sql, extra_columns=extra_cols, strict=True, dialect=dialect
			)
		except Exception as error:
			logging.getLogger(__name__).warning(
				"Slow Query SQL dropped from the report, redaction failed: %s", type(error).__name__
			)
			detail.pop("normalized_query", None)


# v0.10.0+: source-file I/O + the bounded LRU cache moved to
# optimus/renderer/source.py. The imports below re-introduce them under
# the same names so the legacy call sites in this file resolve unchanged.
# v0.12.8+: call-tree rendering moved to its own submodule. The names
# are re-imported here so existing call sites inside ``_internal.py``
# (and the package ``__init__.py``'s dir-walk re-export) keep resolving
# unchanged.
from optimus.renderer.call_tree_renderer import (
	_CALL_TREE_HARD_CAP,
	_CALL_TREE_MAX_DEPTH,
	_CT_OTHER_RE,
	_ct_is_other_frame,
	_ct_is_sql_leaf,
	_ct_is_user_frame,
	_render_call_tree_node,
	_render_call_tree_panel,
)

# v0.12.10+: doc-event lifecycle binding + per-DocType breakdown moved
# to its own submodule. Same shim pattern.
from optimus.renderer.doc_event_renderer import (
	_KIND_CONTROLLER_OVERRIDE,
	_KIND_DOC_EVENTS_HOOK,
	_LIFECYCLE_EVENTS,
	_SEVERITY_RANK,
	_attach_action_context,
	_build_doc_event_breakdown,
	_build_doc_event_hook_index,
	_doc_event_hook_index,
	_doctype_from_controller_path,
	_extract_target_doc,
	_finding_hook_events,
	_finding_lifecycle_bindings,
	_module_from_filename,
)

# v0.12.16+: finding-enrichment phase 1 (low-coupling subset) moved
# to its own submodule. Re-imported here so call sites resolve
# unchanged. The HIGH-coupling subset (_finding_to_dict family +
# AST walker + chain attachers) stays in _internal.py pending a
# focused future PR with proper coupling-graph design.
from optimus.renderer.finding_enrichment import (
	_GROUPING_SEVERITY_RANK,
	_SQL_REDFLAG_FINDING_TYPES,
	_action_ref_key,
	_ai_links_by_action,
	_assign_finding_ids,
	_attach_drilldown_chains,
	_attach_representative_callsites,
	_expand_self_time_snippets,
	_find_call_line_in_function_body,
	_find_node_in_tree,
	_find_node_path_in_tree,
	_finding_to_dict,
	_group_findings_by_root_cause,
	_markdown_to_safe_html,
	_normalize_callsite,
	_pin_slow_hot_path_to_related_hot_line,
	_retarget_phase1_callsites_to_drilldown_leaf,
	_root_cause_key,
	_walk_ancestor_chain,
	_walk_drilldown_chain,
)

# v0.12.12+: Line-Level Drilldown panel + per-function tables moved
# to its own submodule. ``_build_line_drilldown_callsite_index`` is
# semi-public (analyze.py calls it via ``renderer.X`` through the
# package shim); the rest are internal helpers re-imported so legacy
# resolvers keep working.
from optimus.renderer.line_drilldown import (
	_build_line_drilldown_callsite_index,
	_build_phase2_callsite_index,
	_make_line_drilldown_lookup,
	_make_phase2_lookup,
	_phase2_invoked,
	_render_line_drilldown_panel,
	_render_phase2_diff_table,
	_render_phase2_function_table,
	_render_phase2_panel,
)
from optimus.renderer.queries_per_action import build_queries_per_action

# render-time deterministic recipes (index advice, Hot Line gate notes).
from optimus.renderer.recipe_enrichment import (
	apply_finding_recipes,
	apply_table_recipes,
	count_ai_tokens,
	log_recipe_failures,
	make_evidence_lookup,
	make_query_parser,
	make_refresh_check,
	mark_outdated_ai_fixes,
)
from optimus.renderer.source import (
	_FILE_CACHE_MAX_ENTRIES,
	_SNIPPET_TRUNCATE_CHARS,
	_BoundedFileCache,
	_path_within_bench,
	_read_source_snippet,
	_resolve_source_path,
)

# v0.12.23+: source-resolution helpers (dotted-path → (abs_file, lineno,
# func_name) + display helpers) moved to optimus/renderer/source_resolution.py
# as prep for finding_enrichment phase 3. Same back-import shim so call
# sites resolve unchanged through renderer.X.
from optimus.renderer.source_resolution import (
	_action_dotted_entry,
	_action_entry_callsite,
	_bench_relative_display,
	_resolve_dotted_to_code,
	_resolve_frame_key_to_callsite,
	_skip_decorators_to_def,
)

# v0.10.0+: duration + datetime formatting helpers moved to
# optimus/renderer/time_format.py. Reintroduced under the same names.
from optimus.renderer.time_format import (
	_format_datetime_display,
	_format_duration_ms,
	_get_server_timezone,
)

# v0.10.0+: donut chart + hot-frames table + frame-name redaction moved to
# optimus/renderer/visualization.py. All four are PUBLIC (passed into the
# template context as helpers) so the package __init__.py also re-exports
# them the imports here keep the symbols available at this module's
# namespace for callers that resolve via ``optimus.renderer._internal.X``.
from optimus.renderer.visualization import (
	_DONUT_COLORS,
	build_donut_data,
	build_donut_svg,
	build_hot_frames_table,
	redact_frame_name,
)

# v0.10.0+: this module lives at ``optimus/renderer/_internal.py``; the
# templates directory is ``optimus/templates/`` (one level up from the
# package). The pre-split path was ``os.path.dirname(__file__) + "/templates"``,
# which worked because the old monolithic ``renderer.py`` lived next to
# ``templates/``. Resolve via the parent dir so the package-aware path
# still points at the same on-disk template files.
_TEMPLATES_DIR = os.path.join(
	os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "templates"
)


# v0.6.0 Round 7: safe-mode redaction removed. _safe_url, redact_sensitive,
# _SENSITIVE_FIELD_PATTERNS and the URL-docname/QS denylist all lived
# here. The product now ships one admin-scoped report, so the
# defense-in-depth redaction layer is gone. See product_thesis_self_hosted.md
# memory for the rationale.


@functools.lru_cache(maxsize=1)
def _get_jinja_env() -> Environment:
	"""Build and cache the Jinja environment. Autoescape is on for HTML so
	user-provided strings (action labels, finding titles) can't inject markup."""
	return Environment(
		loader=FileSystemLoader(_TEMPLATES_DIR),
		autoescape=select_autoescape(["html"]),
		trim_blocks=True,
		lstrip_blocks=True,
	)


# Duration formatting lives in analyzers/base.py: analyzers tag durations with
# dur(). Stored text that can predate markers or be free prose (finding
# titles/descriptions read from the DB, the notes, the legacy stored summary) uses
# format_durations() (exact tags first, then a prose fallback for marker-less
# durations). The render-time summary is rebuilt fresh every render (always
# tagged), so it uses format_duration_markers() (exact tags only). Both run once.


def _finalize_prose(text: str, threshold_ms: float, *, scan: bool = True) -> str:
	"""Format durations, THEN sweep em dashes - always in that order. The reverse
	leaves a hyphen the prose scanner's URL guard skips, stranding a raw "<n>ms"
	while its badge shows seconds. ``scan=True`` also runs the fuzzy prose scanner,
	for stored / free-text that may hold un-tagged durations (finding titles read
	from the DB, notes, the legacy stored summary); ``scan=False`` formats only exact
	dur() markers, for freshly built fully-tagged text (the render-time summary), so a
	threshold literal like "&gt;200ms" is left alone. One home for the
	format-before-em-dash invariant so the four call sites can't drift out of order."""
	if not text:
		return text
	fmt = format_durations if scan else format_duration_markers
	return fmt(text, threshold_ms).replace("—", "-")


def _sanitize_report_html(value):
	"""Preserve rich notes on older v15 while excluding resource-bearing tags."""
	from frappe.utils.html_utils import sanitize_html

	try:
		return sanitize_html(value, always_sanitize=True, disallowed_tags=["meta", "link"])
	except TypeError as exc:
		if "disallowed_tags" not in str(exc):
			raise
	# Old v15 lacks the keyword. Sanitize before parsing, strip resource tags,
	# then sanitize the serialized DOM again to retain the fail-closed boundary.
	from bs4 import BeautifulSoup

	cleaned = sanitize_html(value, always_sanitize=True)
	soup = BeautifulSoup(cleaned, "html.parser")
	for tag in soup.find_all(["meta", "link"]):
		tag.decompose()
	return sanitize_html(str(soup), always_sanitize=True)


def _has_renderable_callsite(f: dict) -> bool:
	"""True when the finding has a callsite file (a filename in its callsite).

	Reports only whether a source anchor exists, not whether the finding is
	dropped: the keep/drop decision lives in ``_survives_callsite_filter``,
	which keeps inherently-anchorless observational findings.
	"""
	detail = f.get("technical_detail") or {}
	callsite = detail.get("callsite") or {}
	return bool((callsite.get("filename") or "").strip())


def _survives_callsite_filter(f: dict) -> bool:
	"""Whether a finding survives the render-time callsite cull.

	Kept when it has a renderable callsite, OR it is an observational
	(non-actionable) finding type that is inherently anchorless and belongs in
	the Observations section (Memory Pressure, Repeated Hot Frame and the other
	observation-only types). Actionable findings still require an anchor: an
	un-anchored actionable finding is the "Other (no callsite)" noise the user
	opted to suppress in v0.7.x, so it is still dropped.

	This is the single source of truth for the callsite cull, shared by the
	render filter and ``_compute_top_severity`` so the report and the session's
	stored Top Severity can't drift on the callsite decision. Two unrelated
	drops applied separately in ``render`` (the "Function Not Invoked" filter
	and the ignored-apps filter) are not mirrored here.
	"""
	return _has_renderable_callsite(f) or f.get("finding_type") not in _ACTIONABLE_FINDING_TYPES


def _own_excluded_of(recording: dict) -> int:
	"""How many of a recording's calls were dropped as Optimus's own (``OWN_EXCLUDED_KEY``)."""
	count = recording.get(OWN_EXCLUDED_KEY)
	return count if isinstance(count, int) and not isinstance(count, bool) and count > 0 else 0


def _own_excluded_note(count: int) -> str | None:
	"""The informational footer line for the queries left out as Optimus's own, or None for none.
	It is not a warning: a normal session hides many. It is there so a wrongly hidden query shows."""
	if count <= 0:
		return None
	from frappe import _

	if count == 1:
		return _("1 query from Optimus's own code was excluded from this report")
	return _("{0} queries from Optimus's own code were excluded from this report").format(count)


@render_validation_budget()
def render(
	session_doc: Any,
	recordings: list[dict] | None = None,
	*,
	generated_at: str | None = None,
) -> str:
	"""Render an Optimus Session to standalone HTML (inline CSS, no external
	assets or JavaScript). Permission gating is the caller's responsibility.

	Args:
	    session_doc: the Optimus Session DocType row; provides totals,
	        summary_html and the actions/findings child rows.
	    recordings: the in-memory recordings list (required); provides raw
	        SQL, headers, form_dict and full stack traces for the drill-down.
	    generated_at: ISO timestamp; defaults to now().

	Returns the self-contained HTML string.
	"""
	if recordings is None:
		raise ValueError("recordings list is required")

	template = _get_jinja_env().get_template("report.html")

	# Build the per-action drill-down structure. We pair each Profiler
	# Action child row with its source recording so the template can show
	# full SQL / headers / form_dict for that action.
	recordings_by_uuid: dict[str, dict] = {}
	own_excluded = 0
	if recordings:
		from optimus.settings import own_query_app_lists

		own_tracked_apps, own_installed_apps = own_query_app_lists()
		for r in recordings:
			uid = r.get("uuid")
			if not uid:
				continue
			rec_copy = dict(r)
			# Phase K hardening: scrub sensitive-keyed values from
			# form_dict + headers before they reach the rendered HTML.
			_redact_request_fields(rec_copy)
			# Phase K hardening (v0.7 GA polish): best-effort SQL
			# parameter redaction over each call's query string. The
			# recorder bakes parameter values into the raw SQL; we
			# strip the literals in ``WHERE password = '...'`` shapes
			# so an exported report doesn't leak credentials.
			if isinstance(rec_copy.get("calls"), list):
				rec_copy["calls"] = [
					dict(c) if isinstance(c, dict) else c
					for c in rec_copy["calls"]
				]
				strip_own_calls(rec_copy, own_tracked_apps, own_installed_apps)
				_redact_call_queries(rec_copy["calls"])
			own_excluded += _own_excluded_of(rec_copy)
			recordings_by_uuid[uid] = rec_copy

	# `idx` = the action's original position matches a finding's `action_ref`
	# (which is the action index as a string) so the Background-jobs section
	# can tally findings per job even after the min-duration filter below.
	actions = [
		dict(_action_to_dict(a), idx=i) for i, a in enumerate(session_doc.actions or [])
	]
	# v0.6.0 Round 6: Optimus Settings ▸ Min Action Duration declutters
	# the per-action breakdown by hiding sub-threshold actions from the
	# table only. The DocType row is still persisted (queryable via
	# API), so admins can lift the threshold without losing data.
	try:
		from optimus.settings import get_config as _get_config
		_min_action_ms = float(_get_config().min_action_duration_ms or 0)
	except Exception:
		_min_action_ms = 0.0
	if _min_action_ms > 0:
		actions = [
			a for a in actions
			if (a.get("duration_ms") or 0) >= _min_action_ms
		]
	# v0.6.x: per-action entry-point source location + ±1-line snippet,
	# shown under each row in the per-action breakdown and RQ Jobs
	# sections. One shared file-line cache so a cluster of actions in the
	# same source file reads it once. Done before build_background_jobs so
	# the job dicts can copy the resolved callsite off the action dict.
	_entry_src_cache: dict[str, list[str] | None] = {}
	for _a in actions:
		_a["entry_callsite"] = _action_entry_callsite(_a, cache=_entry_src_cache)
	# v0.6.0 Round 2: per-render file cache for the lazy snippet read in
	# _finding_to_dict. A session with a dozen findings clustered in 2-3
	# source files reads each file once instead of once per finding.
	# Phase K hardening: bounded LRU (cap 50 entries) so a session that
	# touches 100+ unique source files doesn't retain unbounded memory
	# until GC.
	_finding_file_cache = _BoundedFileCache()
	all_findings = [
		_finding_to_dict(f, _finding_file_cache)
		for f in (session_doc.findings or [])
	]
	_assign_finding_ids(all_findings, session_doc.findings or [])
	# Tokens every stored AI fix cost, counted before any filter or hide step below drops
	# a finding (the tables' retired index-AI tokens are added where the tables are read).
	_ai_fix_tokens = count_ai_tokens(all_findings, [])
	# v0.6.x: SQL "red flag" findings carry no callsite derive a
	# representative one (the hottest user-app frame that ran the offending
	# query) from the recordings so their smoking-gun block can render too.
	_attach_representative_callsites(all_findings, recordings or [], file_cache=_finding_file_cache)
	# Drop ACTIONABLE findings whose callsite has no file:line: they have no
	# anchor for the reader pre-v0.7 they bucketed as "Other (no callsite)" and
	# the user opted to suppress that noise. Filtered AFTER
	# ``_attach_representative_callsites`` so SQL red-flag findings that DID get
	# a representative callsite survive. OBSERVATIONAL types (Memory Pressure,
	# Repeated Hot Frame and the other observation-only types) are inherently
	# anchorless and are KEPT here so they reach the Observations section. The
	# "Issues found" total, severity counts, Summary and observations all derive
	# from this same ``all_findings`` so the sections stay mutually consistent.
	all_findings = [f for f in all_findings if _survives_callsite_filter(f)]
	# v0.7.x: "X was picked but never invoked during line profiling" is non-actionable
	# noise it just means the replay didn't exercise that pick. The Line-Level
	# Drilldown already notes uninvoked picks in one concise line. Drop these
	# globally at render so existing reports declutter on regenerate too (the
	# analyzer no longer emits them for new runs); global so they also leave the
	# severity counts / observations with no phantom rows.
	all_findings = [f for f in all_findings if f.get("finding_type") != "Function Not Invoked"]
	# v0.7.x: line-drilldown callsite index built once and reused for the
	# Jinja lookup the template uses for cross-link callouts ("Line-Level
	# Drilldown: hottest line N - Mms / X hits"). The smoking-gun
	# retargeting reads drill-down chains (not line-drilldown) and is
	# wired in after _attach_drilldown_chains populates them on the
	# findings.
	_line_drilldown_index = _build_line_drilldown_callsite_index(session_doc)
	# v0.6.x: which document each save/submit action touched and which
	# doc-event lifecycle hook each slow function fired in.
	_attach_action_context(actions, all_findings, recordings_by_uuid)
	# v0.7.x: VSCode Dark+ syntax highlighting for every source_snippet
	# we'll render. Done once, in place, after all snippets are attached.
	# Adds a ``content_html`` field to each line dict; the template (or
	# the line-prof renderer) uses it via ``| safe`` with a graceful
	# fallback to plain ``content`` if Pygments failed.
	_highlight_all_snippets(actions, all_findings)
	# v0.7.x J.13: render-time em-dash sweep over analyzer-baked prose.
	# The analyzer wrote em dashes into customer_description, llm_fix HTML,
	# session.notes_html and summary_html during analyse-time (pre-J.12).
	# Replace at render time so existing reports get the hyphen treatment
	# without requiring a Retry Analyze.
	def _strip_em(s):
		if isinstance(s, str) and "—" in s:
			return s.replace("—", "-")
		return s
	# NOTE: finding title / customer_description are em-dash-swept AFTER their
	# durations are formatted (see the format_durations loop below), not here: a
	# raw "5234ms—" must roll over first, because the sweep turns the em dash into
	# a hyphen and the prose reformatter then skips a "ms" glued to a hyphen (its
	# URL guard). Only the llm_fix HTML blocks (never duration-formatted) are swept
	# here.
	for _f in (all_findings or []):
		if not isinstance(_f, dict):
			continue
		_lf = _f.get("llm_fix")
		if isinstance(_lf, dict):
			for _k in ("diagnosis_html", "patch_html", "rationale_html", "verify_html", "description_html", "code_html", "why_html"):
				if _k in _lf:
					_lf[_k] = _strip_em(_lf[_k])
	# v0.6.x: "Ignored Apps" drop findings whose blame app is in the
	# admin's exclusion list, BEFORE anything downstream sees the list
	# (doc-event breakdown, background-jobs tally, exec summary, severity
	# counts, the actionable/observational split, bucketing). The "Issues
	# found" stat card then shows the kept count + a small "(N hidden)"
	# note from the context vars below.
	try:
		from optimus.settings import get_ignored_apps as _get_ignored
		ignored_apps = tuple(sorted({a for a in (_get_ignored() or ()) if a}))
	except Exception:
		ignored_apps = ()
	ignored_findings_count = 0
	if ignored_apps:
		_ignored_set = set(ignored_apps)
		_kept = []
		for _f in all_findings:
			if _app_from_finding(_f) in _ignored_set:
				ignored_findings_count += 1
				continue
			_kept.append(_f)
		all_findings = _kept

	# v0.6.x: re-group the slow lifecycle findings by DocType → event for the
	# "Doc-event lifecycle" section (consumes the hook_events/target_doc that
	# _attach_action_context just attached).
	doc_event_breakdown = _build_doc_event_breakdown(all_findings)

	# v0.7.x J.11: enrich finding callsite function names with the DocType
	# suffix for display. Runs AFTER _build_doc_event_breakdown because
	# that function parses ``callsite.function`` against the lifecycle
	# event vocabulary (``validate``, ``on_submit``, ...) suffixing
	# before classification would break the match.
	for _f in (all_findings or []):
		if not isinstance(_f, dict):
			continue
		_detail = _f.get("technical_detail")
		if not isinstance(_detail, dict):
			continue
		_td = _detail.get("target_doc")
		_dt = _td.get("doctype") if isinstance(_td, dict) else None
		if not _dt:
			continue
		_cs = _detail.get("callsite")
		if isinstance(_cs, dict):
			_cs_fn = _cs.get("function") or ""
			if _cs_fn and " (" not in _cs_fn:
				_cs["function"] = f"{_cs_fn} ({_dt})"

	# v0.6.0: the "RQ Jobs" section the captured background-job
	# recordings, surfaced on their own (they also stay in the per-action
	# table). Derived from the persisted action rows; uses all findings
	# (actionable + observational) for the per-job findings tally.
	background_jobs = build_background_jobs(
		actions, recordings_by_uuid, all_findings,
		tracked_jobs=getattr(session_doc, "background_jobs", None),
	)

	try:
		top_queries = json.loads(session_doc.top_queries_json or "[]")
	except Exception:
		top_queries = []
	# The slowest-queries leaderboard is user-app-only and skips
	# trivially-fast queries. New sessions are already filtered by the
	# top_queries analyzer; re-applying it here means sessions captured
	# before that change also get scoped down when regenerated.
	top_queries = _filter_top_queries_for_display(top_queries)
	# Phase K hardening: best-effort SQL parameter redaction over the
	# slow-queries leaderboard (mirrors the recordings-side redaction).
	_redact_call_queries(top_queries)
	# B.DI4 compute slow-threshold + suppressed-finding count from the
	# loaded leaderboard. Render-time so it picks up the latest Settings
	# value without needing analyze to re-run.
	from optimus.analyzers.top_queries import (
		_resolve_slow_query_threshold as _resolve_slow_q_threshold,
	)
	from optimus.analyzers.top_queries import (
		count_suppressed_findings as _count_suppressed_slow_findings,
	)
	try:
		_top_queries_slow_threshold_ms = float(_resolve_slow_q_threshold()[0])
	except Exception:
		_top_queries_slow_threshold_ms = 200.0
	_top_queries_suppressed_count = _count_suppressed_slow_findings(
		top_queries, _top_queries_slow_threshold_ms
	)
	try:
		table_breakdown = json.loads(session_doc.table_breakdown_json or "[]")
	except Exception:
		table_breakdown = []
	# v0.6.x: a per-section LLM toggle being off is a hard disable drop any
	# previously-generated AI output for that section so re-rendering an older
	# session (analyzed while it was on) doesn't show the block. (Humanized
	# notes live in Optimus Session.notes a plain HTML field so they're
	# not stripped here; turning that section off stops new generation, but an
	# already-humanized note stays until the session is re-analyzed.)
	try:
		from optimus.settings import get_config as _get_cfg
		_cfg = _get_cfg()
		_ai_findings_on = getattr(_cfg, "ai_suggest_findings", True)
		_hide_framework_tables = getattr(_cfg, "hide_framework_tables", True)
		# v0.6.x: snapshot the render-affecting settings so the footer can
		# stamp THIS file with the values that were in effect. Saved HTML
		# only re-renders on Regenerate Reports / Retry Analyze the stamp
		# means a user opening an old file can immediately tell whether the
		# settings they expect are actually baked in.
		# Already resolved on the config (explicit 0 preserved, missing → 1000),
		# so read it straight. Guard a present-but-None value too: float(None)
		# would raise inside this broad try/except and silently reset the ENTIRE
		# render_config (AI toggles, hide-framework, tracked/ignored apps, profile)
		# to defaults for this render, not just the threshold. Snapshotted below as
		# the single threshold the whole render uses.
		_t = getattr(_cfg, "large_duration_threshold_ms", 1000.0)
		_large_duration_threshold_ms = DEFAULT_DISPLAY_THRESHOLD_MS if _t is None else float(_t)
		render_config = {
			"hide_framework_tables": _hide_framework_tables,
			"tracked_apps": tuple(getattr(_cfg, "tracked_apps", ()) or ()),
			"ignored_apps": tuple(getattr(_cfg, "ignored_apps", ()) or ()),
			"ai_suggest_findings": _ai_findings_on,
			"min_action_duration_ms": float(
				getattr(_cfg, "min_action_duration_ms", 0.0) or 0.0
			),
			"large_duration_threshold_ms": _large_duration_threshold_ms,
			# v0.7.x: which Sensitivity Profile drove the thresholds for this render.
			"config_profile": getattr(_cfg, "config_profile", "Custom"),
		}
	except Exception:
		_ai_findings_on = True
		_hide_framework_tables = True
		_large_duration_threshold_ms = DEFAULT_DISPLAY_THRESHOLD_MS
		render_config = {
			"hide_framework_tables": True,
			"tracked_apps": (),
			"ignored_apps": (),
			"ai_suggest_findings": True,
			"min_action_duration_ms": 0.0,
			"large_duration_threshold_ms": DEFAULT_DISPLAY_THRESHOLD_MS,
			"config_profile": "Custom",
		}
	# v0.6.x: Jinja-callable that formats a duration with the configured
	# threshold. Closures over the resolved threshold so templates can just
	# write {{ fmt_ms(action.duration_ms) }} (no threshold arg needed).
	def _fmt_ms(v, decimals: int = 0) -> str:
		return _format_duration_ms(v, _large_duration_threshold_ms, decimals)
	# Reformat the raw-ms durations the analyzers baked into finding titles and
	# descriptions so they honour large_duration_threshold_ms and match the
	# impact badge (also rendered from raw ms), even on reports regenerated
	# without re-analyzing after the setting changed.
	for _f in all_findings:
		# Titles / descriptions are read back from STORED finding rows, which may
		# have been analyzed before dur() markers existed (raw "<n>ms" text), so
		# _finalize_prose runs the prose fallback (scan=True) too. It also enforces
		# the format-before-em-dash order so a marker-less legacy duration still rolls
		# over to match the impact badge (_build_findings computes that from the raw
		# number).
		if _f.get("title"):
			_f["title"] = _finalize_prose(_f["title"], _large_duration_threshold_ms)
		if _f.get("customer_description"):
			_f["customer_description"] = _finalize_prose(
				_f["customer_description"], _large_duration_threshold_ms
			)
	# The tables' retired index-AI output cost tokens too, counted before it is hidden below.
	_ai_fix_tokens += count_ai_tokens([], table_breakdown)
	if not _ai_findings_on:
		for _f in all_findings:
			_f["llm_fix"] = None
	# deterministic index advice fills the existing fix-hint / code / table-card
	# slots from ONE advisor and one per-render evidence lookup, retired AI output
	# (index-family and Framework N+1 suggestions, table ``ai_index``) is hidden and
	# gated Hot Lines get their note. Render time, so regenerating an older session
	# picks it up.
	_installed_apps = installed_apps_allowlist()
	_evidence_lookup = make_evidence_lookup()
	_recipe_errors: list = []
	_finding_recipe_stats = apply_finding_recipes(
		all_findings, evidence_lookup=_evidence_lookup,
		tracked_apps=render_config["tracked_apps"], installed_apps=_installed_apps,
		parser=make_query_parser(), errors=_recipe_errors,
	)
	mark_outdated_ai_fixes(all_findings, refresh_check=make_refresh_check())
	redact_finding_sql(all_findings)

	# v0.6.x: drop framework/internal db tables from the "Time spent per
	# database table" section schema/meta (DocType/DocField/…), user-
	# session bookkeeping (User/Has Role/DefaultValue/…) and information_
	# schema.*. The note under the section's intro reports the count so the
	# total stays honest. Scope is intentional: top-queries leaderboard /
	# per-action drill-down / full recordings keep their raw data.
	hidden_db_tables_count = 0
	if _hide_framework_tables:
		from optimus.analyzers.base import is_framework_db_table
		_kept_tb = []
		for _t in table_breakdown:
			if isinstance(_t, dict) and is_framework_db_table(_t.get("table")):
				hidden_db_tables_count += 1
				continue
			_kept_tb.append(_t)
		table_breakdown = _kept_tb
	# Table cards are advised after the hide filter, so hidden framework tables cost no
	# evidence queries (the recipe stage grew with session size).
	_table_recipe_stats = apply_table_recipes(
		table_breakdown, evidence_lookup=_evidence_lookup, tracked_apps=render_config["tracked_apps"],
		errors=_recipe_errors,
	)
	log_recipe_failures(
		_finding_recipe_stats["failed"] + _table_recipe_stats["failed"], errors=_recipe_errors,
	)
	_evidence_lookup.log_unlisted_failures()

	# Sort all findings: highest severity first, then highest impact.
	all_findings.sort(
		key=lambda f: (
			SEVERITY_ORDER.get(f["severity"], 3),
			-(f["estimated_impact_ms"] or 0),
		)
	)

	# v0.5.2: split findings into two buckets per user feedback
	# ("In Findings what to fix, Show only the valid fixes").
	#
	# ACTIONABLE: findings with a concrete fix the user can ship
	# add an index, refactor a loop, trim a response. These go into
	# the main "Findings what to fix" section so the list reads
	# as a punchlist.
	#
	# OBSERVATIONS: informational findings that surface signal but
	# don't prescribe a fix the user can act on (framework N+1 where
	# the loop lives inside Frappe, system-level CPU/memory/queue
	# pressure, repeated hot frames that need further investigation).
	# These go into a separate "Observations" section still
	# visible for users who want the full picture, but no longer
	# cluttering the action list.
	actionable_findings = [
		f for f in all_findings if f["finding_type"] in _ACTIONABLE_FINDING_TYPES
	]
	observational_findings = [
		f for f in all_findings if f["finding_type"] not in _ACTIONABLE_FINDING_TYPES
	]
	# Back-compat: some template paths still reference `findings`.
	# Point it at the actionable list so the main section shows
	# only the punchlist. Observations are exposed separately.
	findings = actionable_findings

	# v0.3.0: load donut + hot frames data from the new fields. Each
	# helper degrades to empty/None if the field is missing (old session).
	try:
		_breakdown = json.loads(getattr(session_doc, "session_time_breakdown_json", None) or "{}")
	except Exception:
		_breakdown = {}
	try:
		_hot_frames_raw = json.loads(getattr(session_doc, "hot_frames_json", None) or "[]")
	except Exception:
		_hot_frames_raw = []

	donut_slices = build_donut_data(_breakdown)
	donut_svg = build_donut_svg(donut_slices)  # v0.4.0: PDF fallback
	# (hot_frames_rows is built below after tracked_apps is read so the
	# raw rows can be split by framework-app first.)

	def _redact_for_template(node):
		return redact_frame_name(node)

	def _from_json(s):
		try:
			return json.loads(s) if s else {}
		except Exception:
			return {}

	# v0.5.0: infra_pressure + frontend_timings aggregates. One JSON field
	# holds both. Empty fallbacks let sessions captured before v0.5.0
	# render cleanly after the upgrade the new panels just don't appear.
	try:
		v5 = json.loads(getattr(session_doc, "v5_aggregate_json", None) or "{}")
	except Exception:
		v5 = {}

	# v0.5.0: pre-sanitize session.notes before the template uses |safe.
	# The field was upgraded from plain Text to Text Editor in v0.5.0,
	# which means `{{ session.notes | safe }}` would render stored HTML
	# verbatim a stored-XSS sink if any existing row has script content
	# (plain-text before, live HTML after).
	#
	# CRITICAL: pass always_sanitize=True. Without it, Frappe's
	# sanitize_html has TWO fast-paths that skip bleach:
	#   1. if is_json(html) → returns unchanged  (bypassable with
	#      notes = '{"x":"<script>alert(1)</script>"}' valid JSON
	#      containing a script tag)
	#   2. if BeautifulSoup.find() returns nothing → returns unchanged
	# Both paths would leak raw input to |safe in the template.
	# always_sanitize=True forces nh3/bleach to run on every input.
	notes_html = getattr(session_doc, "notes", None) or ""
	if notes_html:
		try:
			notes_html = _sanitize_report_html(notes_html)
		except Exception:
			# If sanitize_html blows up for any reason (unexpected input
			# type, nh3/bleach internal error), fall back to HTML-escaping
			# via html.escape so the report NEVER renders unsanitized
			# user input - safe by default.
			import html as html_mod
			notes_html = html_mod.escape(html_mod.unescape(notes_html))
		# The Steps-to-Reproduce list bakes raw-ms durations at analyze time (e.g.
		# "Submit Delivery Note: 12418.3 ms") and the AI humanizer writes free-text
		# durations, so reformat with the prose fallback and strip em dashes. Order
		# (format then sweep) is enforced by _finalize_prose.
		notes_html = _finalize_prose(notes_html, _large_duration_threshold_ms)

	# v0.5.2: Analyzer warnings are stored as a newline-joined string
	# (see analyze.py). Split into a list of non-empty bullets for the
	# collapsible "Analyzer notes" section at the bottom of the report
	# so they render as a clean <ul> instead of a wall of text.
	warnings_raw = getattr(session_doc, "analyzer_warnings", None) or ""
	analyzer_warnings = [
		line.strip()
		for line in warnings_raw.split("\n")
		if line.strip()
	]

	# v0.5.3: If any warning starts with the TRUNCATED marker, surface
	# it in its own prominent banner at the top of the report rather
	# than burying it in the collapsed Analyzer Notes section. Users
	# read an 8s Submit report without noticing the "566 queries were
	# truncated" warning because it sat below the fold then debugged
	# based on an incomplete picture. The banner forces the visibility
	# that the severity of the situation deserves.
	truncation_banner = None
	for w in analyzer_warnings:
		if w.startswith("⚠ TRUNCATED:"):
			truncation_banner = w
			break

	# v0.5.2: sub-group findings by top-level app so the report reads
	# "myapp (3 findings, ~420ms)" → 3 cards, instead of a flat list
	# mixing myapp + erpnext + frappe callsites. Tracked-apps order
	# wins (user's mental model: my apps first), then remaining apps
	# by total impact, then the "Other (no callsite)" tail bucket (observations only).
	try:
		from optimus.settings import get_tracked_apps
		tracked_apps = get_tracked_apps()
	except Exception:
		tracked_apps = ()
	# v0.6.x: attach a call-tree drill-down chain to each finding that has a
	# callsite + an action_ref. Walks the action's pyinstrument tree from the
	# finding's origin function down to the deepest user-code frame. Lets
	# non-LLM users see the same actionable chain the AI narrative produces.
	_attach_drilldown_chains(all_findings, actions, tracked_apps=tracked_apps)
	# Pin a Slow Hot Path card to the exact hot line inside its deepest user
	# frame, using the related N+1 / slow-query finding's callsite. A hot path
	# whose time is in DB calls otherwise shows only the function signature or a
	# call line, because the call tree holds framework internals with no user
	# line. Persisted findings survive re-render, so this must run before the two
	# fallbacks below (its marker suppresses them).
	_pin_slow_hot_path_to_related_hot_line(
		all_findings, file_cache=_finding_file_cache
	)
	# v0.7.x: self-time hot paths with no deeper user frame AND no related hot
	# line fall back to the function signature + a Line-Level Drilldown note
	# (Phase-1 can't pinpoint a compute-only leaf line).
	_expand_self_time_snippets(all_findings, file_cache=_finding_file_cache)
	# v0.7.x: re-anchor each finding's smoking-gun snippet on the deepest
	# user-code frame of its drill-down chain (when the chain points at a
	# different function than the wrapper). Must run AFTER
	# _attach_drilldown_chains so the chains exist; the bucketed views
	# below share these dicts by reference so the new callsite is visible
	# everywhere the finding renders.
	_retarget_phase1_callsites_to_drilldown_leaf(
		all_findings, file_cache=_finding_file_cache,
	)
	# v0.7.x: collapse findings that share a deepest-user-code anchor
	# into one primary card with the others attached as sub_findings.
	# Runs AFTER smoking-gun retargeting + drill-down attachment so
	# the root-cause key resolution can use either source. The
	# actionable bucket and the observational bucket are grouped
	# independently (don't merge an observational into an actionable
	# group's sub-list or vice versa). Severity counts and the
	# Executive Summary downstream then see the de-duplicated list.
	findings = _group_findings_by_root_cause(findings)
	actionable_findings = findings
	observational_findings = _group_findings_by_root_cause(observational_findings)
	findings_by_app = _bucket_findings_by_app(findings, tracked_apps)
	observational_findings_by_app = _bucket_findings_by_app(
		observational_findings, tracked_apps, suppress_no_callsite_bucket=False
	)
	_ai_links = _ai_links_by_action(findings_by_app + observational_findings_by_app)

	# v0.6.x: prioritise custom-app rows in each of the 4 main listing
	# sections (per-action, top-queries, background-jobs, hot-frames).
	# Each list is split into a custom-app primary + a framework-app
	# secondary; the template renders the primary in the main <table>
	# and the framework list inside a collapsed <details class="subsection">.
	# Sort order WITHIN each bucket is preserved (existing duration sort).
	#
	# v0.7.x: the per-action split now keys off the admin's
	# ``Tracked Apps`` allowlist exclusively. When Tracked Apps is
	# configured, only actions whose entry resolves to a tracked app
	# land in the main table everything else is in the collapsed
	# framework subsection. When Tracked Apps is empty (default), the
	# split is skipped and ALL actions stay in the main table. This
	# fixes a UX regression where every HTTP action that hit a Frappe
	# endpoint (``/api/method/frappe.client.save``,
	# ``/api/method/frappe.desk.form.save.savedocs``: i.e. the actions
	# the user actually clicked Save / Submit for) was hidden in the
	# framework subsection, leaving only background jobs in the main
	# Per-Action Breakdown table.
	if tracked_apps:
		actions, actions_framework = _split_by_framework_app(
			actions,
			lambda a: (a.get("entry_callsite") or {}).get("_abs") or _action_dotted_entry(a),
			tracked_apps,
		)
	else:
		actions_framework = []
	# v0.7.x: link each action to the findings whose ``action_ref``
	# matches its ``idx``. The per-action row in the template uses
	# this to embed the full finding card (severity badge, smoking
	# gun, drill-down, AI fix, root-cause sub_findings) directly
	# inside the action's sub-row same structure as the Findings
	# section, scoped to that action. Findings without an action_ref
	# (e.g. infra observations, SQL red flags) are skipped they
	# still appear in their respective top-level sections.
	_findings_by_action_ref: dict[str, list] = {}
	for _f in actionable_findings:
		_ref = _action_ref_key(_f.get("action_ref"))
		if _ref:
			_findings_by_action_ref.setdefault(_ref, []).append(_f)
	for _a in list(actions) + list(actions_framework):
		_ref = _action_ref_key(_a.get("idx"))
		_a["ai_suggestion_links"] = _ai_links.get(_ref, [])
		_a["related_findings"] = _findings_by_action_ref.get(
			_ref, [],
		)
	# v0.7.x: same linkage for RQ Jobs rows. Jobs carry the
	# original action ``idx`` (set in ``build_background_jobs``) so
	# they look up against the same per-action-ref map. With this
	# the BG row macro embeds the same finding cards as action_row,
	# scoped to the job.
	for _job in (
		list(background_jobs.get("jobs", []) or [])
		+ list(background_jobs.get("jobs_framework", []) or [])
	):
		_ref = _action_ref_key(_job.get("idx"))
		_job["ai_suggestion_links"] = _ai_links.get(_ref, [])
		_job["related_findings"] = _findings_by_action_ref.get(
			_ref, [],
		)
	top_queries, top_queries_framework = _split_by_framework_app(
		top_queries,
		lambda q: q.get("callsite"),
		tracked_apps,
	)
	_bg_jobs_custom, _bg_jobs_framework = _split_by_framework_app(
		background_jobs.get("jobs") or [],
		lambda j: (j.get("entry_callsite") or {}).get("_abs")
		or (j.get("method") or "").split(".", 1)[0],
		tracked_apps,
	)
	background_jobs["jobs"] = _bg_jobs_custom
	background_jobs["jobs_framework"] = _bg_jobs_framework
	background_jobs["framework_count"] = len(_bg_jobs_framework)
	# Hot-frames classification reads the analyzer's `function` key
	# (shape: ``"<short_path>::<func>"`` from _redacted_module_key), which
	# `build_hot_frames_table` strips on the way to `display_name`. So split
	# the raw rows first, then build each table separately.
	_hf_raw_custom, _hf_raw_framework = _split_hot_frames(_hot_frames_raw, tracked_apps)
	hot_frames_rows = build_hot_frames_table(_hf_raw_custom, is_hot=True)
	hot_frames_rows_framework = build_hot_frames_table(_hf_raw_framework, is_hot=False)

	# v0.5.2 round 3: executive summary top 3 most-impactful findings
	# stated in plain English, rendered in a card at the top of the
	# report. A non-developer (e.g. a project manager) reading this
	# should be able to decide "do we have a problem" in 30 seconds
	# without scrolling past the first screen.
	# v0.7.x Phase H: the v0.5.2 `executive_summary` data layer was
	# orphaned after the TL;DR hero (Phase B) + Action plan (Phase C)
	# took over its on-page responsibilities. The function is left in
	# the module for back-compat (existing test fixtures call it
	# directly) but is no longer wired into render_raw's context.
	tldr = _compose_tldr(
		all_findings,
		session_doc,
		large_duration_threshold_ms=_large_duration_threshold_ms,
		actions=list(actions) + list(actions_framework),
	)
	# Phase K.5: nested-<details> call-tree panel for the slowest
	# action. Empty string when no action carries a call_tree_json.
	call_tree_html = _render_call_tree_panel(
		list(actions) + list(actions_framework),
		threshold_ms=_large_duration_threshold_ms,
	)
	# B.DI2 aggregate frame-truncation across actions so the Hot Frames
	# banner can show "captured X frames, only top N shown" without making
	# the reader hunt through analyzer_warnings.
	frame_truncation = _aggregate_frame_truncation(
		list(actions) + list(actions_framework)
	)
	# v0.7.x redesign Phase C: Recommended Action plan + waterfall.
	# Action plan: top-3 highest-impact ACTIONABLE findings, verb-led
	# titles. Feed it the pre-split actionable list, NOT all_findings
	# else an observation-only finding (Framework N+1, infra pressure)
	# can sort into "Fix these first" with an "est. saving", directly
	# contradicting its own "usually not something you can change" body.
	# Waterfall: top-8 actions by duration, horizontal bars scaled
	# to the displayed slice's max so short actions stay visible.
	action_plan = _build_action_plan(
		actionable_findings,
		large_duration_threshold_ms=_large_duration_threshold_ms,
	)
	# Waterfall spans both tracked-apps + framework actions; the
	# split below is for the per-action breakdown table. The reader
	# wants to see ALL slow actions in the timeline, framework
	# included.
	waterfall_rows = _build_waterfall(
		list(actions) + list(actions_framework),
		all_findings,
		large_duration_threshold_ms=_large_duration_threshold_ms,
	)

	# v0.7.x: build the Summary section's HTML at render time. Pre-v0.7.x
	# this was baked into ``session_doc.summary_html`` at analyze time, so
	# template-shape changes (e.g. <p> → <ul>) only applied to sessions
	# re-analyzed after the change ``regenerate_reports`` re-renders the
	# template but doesn't re-run analyzers (see the docstring on
	# ``_filter_top_queries_for_display`` below for the same pattern).
	# Building at render time means the bullet shape always matches the
	# current code, on every regenerate. The analyze-time write to
	# ``summary_html`` still happens for backwards compatibility but the
	# template now ignores it.
	from optimus.analyze import _build_summary_html
	from optimus.analyzers.base import AnalyzeContext as _SummaryCtx
	_summary_ctx = _SummaryCtx(
		session_uuid=getattr(session_doc, "session_uuid", "") or "",
		docname=getattr(session_doc, "name", "") or "",
	)
	_summary_ctx.actions = list(actions) + list(actions_framework)
	_summary_ctx.findings = all_findings
	summary_html_rendered = _build_summary_html(
		_summary_ctx,
		int(getattr(session_doc, "total_queries", 0) or 0),
		recordings,
	)
	# The render-time summary is freshly composed and fully dur()-tagged, so format
	# the exact markers only (scan=False): a threshold literal like "&gt;200ms" is
	# left untouched by the scanner.
	if summary_html_rendered:
		summary_html_rendered = _finalize_prose(
			summary_html_rendered, _large_duration_threshold_ms, scan=False
		)

	# The template falls back to the STORED session.summary_html only when the
	# render-time summary is empty (legacy / edge sessions), so only finalize it when
	# it will actually be shown, not on every normal render. Like the render-time
	# summary it is _build_summary_html output (dur()-tagged), so format the exact
	# markers only (scan=False): scanning it would rewrite the fixed "(&gt;200ms)"
	# threshold caption to "(&gt;0.20s)" under a custom threshold <= 200 (the ";" in
	# "&gt;" is not a URL-guard char), the very corruption the render-time path avoids.
	stored_summary_html = getattr(session_doc, "summary_html", None) or ""
	if stored_summary_html:
		try:
			stored_summary_html = _sanitize_report_html(stored_summary_html)
		except Exception:
			import html as html_mod
			stored_summary_html = html_mod.escape(html_mod.unescape(stored_summary_html))
	if not summary_html_rendered and stored_summary_html:
		stored_summary_html = _finalize_prose(
			stored_summary_html, _large_duration_threshold_ms, scan=False
		)

	context = {
		"session": session_doc,
		"stored_summary_html": stored_summary_html,
		"actions": actions,
		# v0.6.x: framework-app actions, rendered in a collapsed sub-block
		# below the primary per-action table. Empty → no sub-block.
		"actions_framework": actions_framework,
		# v0.6.0: background jobs the profiled flow enqueued (focused view;
		# they also appear in `actions`). Falsy `.count` → the template omits
		# the section. Note: ``background_jobs.jobs`` now holds only custom-app
		# jobs; framework-app jobs live in ``background_jobs.jobs_framework``.
		"background_jobs": background_jobs,
		# v0.6.x: slow lifecycle findings re-grouped by DocType → event. Falsy
		# `.count` → the template omits the section.
		"doc_event_breakdown": doc_event_breakdown,
		"analyzer_warnings": analyzer_warnings,
		"ai_fix_tokens": _ai_fix_tokens,
		"truncation_banner": truncation_banner,
		"own_excluded_note": _own_excluded_note(own_excluded),
		"findings_by_app": findings_by_app,
		"observational_findings_by_app": observational_findings_by_app,
		# v0.5.2: "findings" holds actionable items only (shown in
		# "Findings what to fix"); "observational_findings" the rest.
		# "all_findings" is the full list the "Issues found" stat card
		# shows that total and a severity breakdown of it, so its big
		# number, its sub-line and the Summary prose all agree.
		"findings": findings,
		"observational_findings": observational_findings,
		"all_findings": all_findings,
		"top_queries": top_queries,
		# v0.6.x: framework-callsite top queries (typically empty because
		# top_queries is already filtered at analyze time AND render time;
		# the split is wired for consistency with the other 3 sections).
		"top_queries_framework": top_queries_framework,
		# B.DI4 surfaced through to report_data so the template can
		# render a "X more slow queries suppressed" banner when the 5-cap
		# clipped legitimate findings out of the list.
		"top_queries_suppressed_count": _top_queries_suppressed_count,
		"top_queries_slow_threshold_ms": _top_queries_slow_threshold_ms,
		# B.DI2 frame-truncation banner data for the Hot Frames section.
		"frame_truncation": frame_truncation,
		"table_breakdown": table_breakdown,
		"recordings_by_uuid": recordings_by_uuid,
		"queries_per_action": build_queries_per_action(
			list(actions) + list(actions_framework), recordings_by_uuid, tracked_apps
		),
		"generated_at": generated_at or _now_iso(),
		"server_tz": _get_server_timezone(),
		# Format datetimes per the site's System Settings (drops microseconds).
		"fmt_dt": _format_datetime_display,
		# v0.6.x: duration formatter that honours large_duration_threshold_ms
		# from Optimus Settings. Above the threshold → "5.23s"; below → "ms"
		# (with caller-chosen decimals to preserve %.1f / %.2f precision).
		"fmt_ms": _fmt_ms,
		# Slow Query SQL longer than this renders collapsed.
		"sql_collapse_chars": SQL_COLLAPSE_CHARS,
		# Severity breakdown of ALL findings feeds the "Issues found" stat
		# card's sub-line (which sums to the card's total).
		"severity_counts": {
			"High": sum(1 for f in all_findings if f["severity"] == "High"),
			"Medium": sum(1 for f in all_findings if f["severity"] == "Medium"),
			"Low": sum(1 for f in all_findings if f["severity"] == "Low"),
		},
		# v0.6.x: the "Ignored Apps" exclusion list, plus how many findings
		# this render dropped surfaced as a small note next to the stat
		# card so the missing-bucket count is honest. Empty/zero → no note.
		"ignored_apps": ignored_apps,
		"ignored_findings_count": ignored_findings_count,
		# v0.6.x: how many framework/internal db tables the "Time spent per
		# database table" section dropped surfaced as a small note in that
		# section. Zero → no note.
		"hidden_db_tables_count": hidden_db_tables_count,
		# v0.3.0 additions
		"donut_slices": donut_slices,
		"hot_frames_rows": hot_frames_rows,
		# v0.6.x: framework-app hot frames, rendered in a collapsed sub-block
		# below the primary hot-frames table. Empty → no sub-block.
		"hot_frames_rows_framework": hot_frames_rows_framework,
		"redact_frame_name": _redact_for_template,
		"from_json": _from_json,
		# v0.4.0 additions
		"donut_svg": donut_svg,
		# v0.5.0 additions
		"infra_timeline": v5.get("infra_timeline") or [],
		"infra_summary": v5.get("infra_summary") or {},
		"frontend_xhr_matched": v5.get("frontend_xhr_matched") or [],
		"frontend_vitals_by_page": v5.get("frontend_vitals_by_page") or {},
		"frontend_orphans": v5.get("frontend_orphans") or [],
		"frontend_summary": v5.get("frontend_summary") or {},
		"notes_html": notes_html,  # sanitized, safe to pass through |safe
		# v0.7.x J.16 (renamed from phase2_html): the Line-Level Drilldown
		# panel pre-rendered server-side so the template only needs a
		# single ``{{ line_drilldown_html | safe }}`` include instead of
		# growing by 100+ lines of new markup.
		"line_drilldown_html": _render_line_drilldown_panel(
			session_doc, threshold_ms=_large_duration_threshold_ms
		),
		# v0.7.x J.16 (renamed from phase2_for_callsite): cross-link a
		# finding's callsite to its hottest line-drilldown line when the
		# same function was instrumented. Helper rather than raw dict
		# because Jinja can't build tuple keys for the basename +
		# function lookup.
		"line_drilldown_for_callsite": _make_line_drilldown_lookup(_line_drilldown_index),
		# v0.6.x: snapshot of the render-affecting settings, stamped in the
		# report footer so a user opening a saved HTML file can immediately
		# tell which toggles were in effect when it was rendered. (Saved
		# files are static; Optimus Settings changes only affect future
		# renders.)
		"render_config": render_config,
		# v0.7.x: render-time-built Summary HTML (see note above the
		# ``_build_summary_html`` call). The template prefers this over
		# the stored ``session.summary_html``.
		"summary_html": summary_html_rendered,
		# v0.7.x redesign Phase B: TL;DR hero single composed headline
		# keyed off the highest-impact finding, with `<span class="hot">`
		# inline emphases (rendered as Markup so Jinja autoescape leaves
		# them intact).
		"tldr": tldr,
		# Phase K.5: nested-<details> call-tree panel for the slowest
		# action. Empty string when no action carries a call_tree_json;
		# template ``{% if %}`` guards the section.
		"call_tree_html": call_tree_html,
		# v0.7.x redesign Phase C: top-3 verb-led action plan steps.
		# Empty list → template hides the section.
		"action_plan": action_plan,
		# v0.7.x redesign Phase C: top-8 actions by duration, scaled to
		# the displayed slice's max. Empty list → template hides.
		"waterfall_rows": waterfall_rows,
	}

	# v0.7.x Phase J.1 contract-shape adapter. Exposes the 19-key dict
	# per template_variable_contract.md under a single ``report_data``
	# namespace; Phase J.2 migrated every template section to read from
	# it instead of the flat legacy keys.
	from optimus.report_context import build_report_context as _build_report_context
	context["report_data"] = _build_report_context(session_doc, context)

	# v0.7.x Phase J.3 drop the now-unused legacy top-level keys.
	# Template grep confirms zero remaining references; the adapter has
	# already consumed them (the pop runs AFTER build_report_context).
	# Keys kept: session, fmt_dt/fmt_ms, generated_at/server_tz, severity_counts,
	# ignored_apps, ignored_findings_count, hidden_db_tables_count, donut_*,
	# truncation_banner, analyzer_warnings, recordings_by_uuid,
	# line_drilldown_for_callsite, redact_frame_name, from_json - all
	# directly used by template markup or finding_card cross-link.
	for _legacy_key in (
		"notes_html", "summary_html", "line_drilldown_html",
		"waterfall_rows",
		"hot_frames_rows", "hot_frames_rows_framework",
		"top_queries", "top_queries_framework",
		"top_queries_suppressed_count", "top_queries_slow_threshold_ms",
		"frame_truncation",
		"table_breakdown",
		"infra_summary", "infra_timeline",
		"frontend_vitals_by_page", "frontend_xhr_matched",
		"frontend_orphans", "frontend_summary",
		"doc_event_breakdown", "queries_per_action",
		"actions", "actions_framework",
		"background_jobs",
		"findings", "findings_by_app",
		"observational_findings", "observational_findings_by_app",
		"all_findings",
		"tldr", "action_plan",
		"render_config",
	):
		context.pop(_legacy_key, None)

	return template.render(**context)


def _e(text: object) -> str:
	"""HTML-escape small alias to keep the line profiling builder readable."""
	import html as _html
	return _html.escape("" if text is None else str(text))


# v0.12.12+: _build_line_drilldown_callsite_index / _make_line_drilldown_lookup
# (and their pre-v0.7.x aliases _build_phase2_callsite_index / _make_phase2_lookup)
# moved to optimus/renderer/line_drilldown.py. Re-imported at the top of
# this module.


# v0.12.26+: _find_call_line_in_function_body +
# _retarget_phase1_callsites_to_drilldown_leaf moved to
# optimus/renderer/finding_enrichment.py (phase 3). Re-imported
# at the top of this module so call sites resolve unchanged.

# v0.12.16+: _GROUPING_SEVERITY_RANK / _root_cause_key /
# _group_findings_by_root_cause moved to
# optimus/renderer/finding_enrichment.py. Re-imported at the top of
# this module so call sites resolve unchanged.
# v0.12.12+: _phase2_invoked / _render_phase2_function_table /
# _render_phase2_diff_table / _render_line_drilldown_panel (+ alias
# _render_phase2_panel) moved to optimus/renderer/line_drilldown.py.
# Re-imported at the top of this module.

def render_raw(session_doc: Any, recordings: list[dict]) -> str:
	"""Render the admin-scoped report. Requires the in-memory recordings list
	(raw SQL, headers, form_dict and full stack traces are not stored on the
	DocType).
	"""
	from optimus.renderer.source import server_script_readers

	with server_script_readers(getattr(session_doc, "owner", None)):
		return render(session_doc, recordings)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _action_to_dict(child: Any) -> dict:
	"""Flatten an Optimus Action child row to a plain dict. Normalises legacy
	``event_type = "Background Job"`` to ``"RQ Job"`` at read time so older
	sessions still surface the RQ-Jobs section. Readers that compare
	``event_type == "RQ Job"`` (RQ-Jobs section, waterfall, source resolution
	inputs) rely on this mapping.
	"""
	_event_type = child.event_type or ""
	if _event_type == "Background Job":
		_event_type = "RQ Job"
	_label = child.action_label or ""
	# Same normalisation for the analyzer-baked label prefix.
	if _label.startswith("Job: "):
		_label = "RQ " + _label
	# v0.7.x: BG-job recordings captured before per_action._label
	# learned the "RQ Job: <short>" form fall through to the HTTP
	# path and end up with action_label = "GET <dotted.python.path>".
	# When the action IS classified as an RQ Job (here, or via J.12
	# normalisation above), the leaked HTTP verb misleads the METHOD
	# column AND finding titles. Recover the canonical form at render
	# time from the path's last segment.
	if _event_type == "RQ Job" and not _label.startswith("RQ Job:"):
		_path = child.path or ""
		if _path:
			_short = _path.split(".")[-1] if "." in _path else _path
			_label = f"RQ Job: {_short}"
	return {
		"action_label": _label,
		"event_type": _event_type,
		"http_method": child.http_method or "",
		"path": child.path or "",
		"recording_uuid": child.recording_uuid or "",
		"duration_ms": child.duration_ms or 0,
		"queries_count": child.queries_count or 0,
		"query_time_ms": child.query_time_ms or 0,
		"slowest_query_ms": child.slowest_query_ms or 0,
		# v0.6.x: the per-action pyinstrument tree (Long Text). Carried into
		# the dict so render-time helpers (drill-down walker, etc.) can look
		# up the call chain without re-reading the child row.
		"call_tree_json": getattr(child, "call_tree_json", "") or "",
	}


# ---------------------------------------------------------------------------
# v0.6.0: "RQ Jobs" report section render-time only (the pipeline is
# frozen). Derived purely from the persisted Optimus Action rows that have
# event_type == "RQ Job" (one per captured job recording), enriched
# with the live recording's SQL when it's still in Redis.
# ---------------------------------------------------------------------------

_BG_JOB_TOP_QUERIES = 5


def _clean_job_method(action_label, path, recording) -> str:
	"""The most human-readable name for a background-job action. Strips the
	``"RQ Job: "`` / ``"Job: "`` label prefix, else falls back to the job
	method path, then the recording's ``cmd``, then a generic placeholder."""
	label = (action_label or "").strip()
	if label:
		# Accept both the new ``"RQ Job: <method>"`` prefix and the legacy
		# ``"Job: <method>"`` from sessions captured before the J.12 rename.
		for prefix in ("RQ Job: ", "Job: "):
			if label.startswith(prefix):
				return label[len(prefix):].strip() or label
		return label
	p = (path or "").strip()
	if p:
		return p
	if recording:
		return (recording.get("cmd") or recording.get("path") or "").strip() or "RQ Job"
	return "RQ Job"


def _tracked_row_get(row, key, default=None):
	"""Read a key from a tracked-job row, tolerating both a plain dict (test
	fixtures) and a Frappe child Document (``session_doc.background_jobs``)."""
	if row is None:
		return default
	if isinstance(row, dict):
		return row.get(key, default)
	return getattr(row, key, default)


def _triggered_by(tracked_row, action_by_uuid, recordings_by_uuid) -> dict | None:
	"""The action that enqueued a job as ``{label}``, or None if unknown."""
	parent = (_tracked_row_get(tracked_row, "parent_recording_uuid") or "").strip()
	action = action_by_uuid.get(parent) if parent else None
	if not action:
		return None
	if action.get("event_type") == "RQ Job":
		rec = recordings_by_uuid.get(parent) if recordings_by_uuid else None
		label = "job " + _clean_job_method(action.get("action_label"), action.get("path"), rec)
	else:
		label = action.get("action_label") or action.get("path") or ""
	label = label.strip()
	return {"label": label} if label else None


def build_background_jobs(actions, recordings_by_uuid, findings=None, tracked_jobs=None) -> dict:
	"""Build the "RQ Jobs" section payload from the action dicts, merged with
	the persisted per-job terminal-status rows so failed / timed-out /
	still-running jobs are reported instead of vanishing.

	``actions`` are ``_action_to_dict`` output plus an ``idx`` key.
	``recordings_by_uuid`` enriches each job with its slowest queries while the
	recording is still in Redis (~10 min TTL; otherwise the section renders from
	the action rows alone). ``tracked_jobs`` are the persisted ``Optimus
	Background Job`` rows, linked by ``recording_uuid``; a job with only a
	tracked row (no captured action) still appears with its status and error but
	no query data. Pure, no I/O.

	Returns ``{jobs, count, total_ms, total_queries, any_findings_counted,
	status_counts}``.
	"""
	findings_by_idx: dict[str, int] = {}
	for f in (findings or []):
		ref = (f.get("action_ref") or "").strip()
		if ref:
			findings_by_idx[ref] = findings_by_idx.get(ref, 0) + 1
	any_findings_counted = bool(findings_by_idx)

	tracked_list = list(tracked_jobs or [])
	tracked_by_uuid: dict[str, Any] = {}
	for row in tracked_list:
		ruuid = (_tracked_row_get(row, "recording_uuid") or "").strip()
		if ruuid:
			tracked_by_uuid[ruuid] = row

	action_by_uuid = {a.get("recording_uuid"): a for a in (actions or []) if a.get("recording_uuid")}
	jobs: list[dict] = []
	matched_uuids: set[str] = set()
	for a in (actions or []):
		if a.get("event_type") != "RQ Job":
			continue
		uuid = a.get("recording_uuid") or ""
		rec = recordings_by_uuid.get(uuid) if recordings_by_uuid else None
		idx = a.get("idx")
		if any_findings_counted and idx is not None:
			findings_count = findings_by_idx.get(str(idx), 0)
		else:
			findings_count = None

		top_queries = None
		if rec:
			calls = rec.get("calls") or []
			ranked = sorted(calls, key=lambda c: (c.get("duration") or 0), reverse=True)
			top_queries = [
				{
					"index": c.get("index"),
					"duration": c.get("duration") or 0,
					"query": c.get("query") or "",
					"exact_copies": c.get("exact_copies") or 0,
					"normalized_copies": c.get("normalized_copies") or 0,
				}
				for c in ranked[:_BG_JOB_TOP_QUERIES]
			]

		# A captured RQ-Job action ran and produced a recording → its terminal
		# status is Completed unless the tracked row says otherwise (older
		# sessions recorded before job-tracking have no tracked row).
		trow = tracked_by_uuid.get(uuid) if uuid else None
		if uuid:
			matched_uuids.add(uuid)

		jobs.append({
			"method": _clean_job_method(a.get("action_label"), a.get("path"), rec),
			"recording_uuid": uuid,
			"duration_ms": a.get("duration_ms") or 0,
			"queries_count": a.get("queries_count") or 0,
			"query_time_ms": a.get("query_time_ms") or 0,
			"slowest_query_ms": a.get("slowest_query_ms") or 0,
			"findings_count": findings_count,
			"top_queries": top_queries,
			"recording_available": rec is not None,
			"entry_callsite": a.get("entry_callsite"),  # pre-computed in render()
			# v0.7.x: keep the original action index so render() can
			# attach ``related_findings`` (the actual list of finding
			# objects, not just the count) for embedding in the row.
			"idx": idx,
			"status": (_tracked_row_get(trow, "status") or "Completed") if trow else "Completed",
			"error": _tracked_row_get(trow, "error") if trow else None,
			"triggered_by": _triggered_by(trow, action_by_uuid, recordings_by_uuid),
		})

	# Append every tracked job that produced no captured action (failed, timed
	# out, still running, or below the action threshold): status + error +
	# timing, but no query data. The user requires that no enqueued job is
	# missed from the report.
	for row in tracked_list:
		ruuid = (_tracked_row_get(row, "recording_uuid") or "").strip()
		if ruuid and ruuid in matched_uuids:
			continue
		jobs.append({
			"method": _tracked_row_get(row, "method") or "RQ Job",
			"recording_uuid": ruuid,
			"duration_ms": _tracked_row_get(row, "duration_ms") or 0,
			"queries_count": 0,
			"query_time_ms": 0,
			"slowest_query_ms": 0,
			"findings_count": None,
			"top_queries": None,
			"recording_available": False,
			"entry_callsite": None,
			"idx": None,
			"status": _tracked_row_get(row, "status") or "Running",
			"error": _tracked_row_get(row, "error"),
			"triggered_by": _triggered_by(row, action_by_uuid, recordings_by_uuid),
		})

	jobs.sort(key=lambda j: -(j.get("duration_ms") or 0))
	status_counts: dict[str, int] = {}
	for j in jobs:
		st = j.get("status") or "Running"
		status_counts[st] = status_counts.get(st, 0) + 1
	return {
		"jobs": jobs,
		"count": len(jobs),
		"total_ms": sum(j.get("duration_ms") or 0 for j in jobs),
		"total_queries": sum(j.get("queries_count") or 0 for j in jobs),
		"any_findings_counted": any_findings_counted,
		"status_counts": status_counts,
	}


# v0.12.16+: _normalize_callsite moved to
# optimus/renderer/finding_enrichment.py. Re-imported at the top of
# this module so call sites resolve unchanged.


# v0.12.26+: _finding_to_dict + _SQL_REDFLAG_FINDING_TYPES +
# _attach_representative_callsites + _markdown_to_safe_html +
# _expand_self_time_snippets moved to
# optimus/renderer/finding_enrichment.py (phase 3). Re-imported
# at the top of this module so call sites resolve unchanged.

# v0.12.23+: source-resolution helpers (_action_dotted_entry,
# _skip_decorators_to_def, _resolve_dotted_to_code, _bench_relative_display,
# _action_entry_callsite, _resolve_frame_key_to_callsite) moved to
# optimus/renderer/source_resolution.py. Re-imported at the top of this
# module so call sites resolve unchanged.


# ---------------------------------------------------------------------------
# v0.5.2 round 3: Executive summary
# ---------------------------------------------------------------------------
# A one-paragraph TL;DR at the top of the report that a non-developer
# (product manager, ops lead, customer) can read in 30 seconds and walk
# away knowing (1) is the session slow, (2) what's the biggest problem,
# (3) how much of the time it accounts for. Surfaces the top 3 most-
# impactful actionable findings as plain-English bullets.
#
# v0.7.x: ``_build_executive_summary`` stays as the data layer (pace,
# top-3 bullets, infra_note feeds the upcoming Action plan section);
# the *headline* portion of the original "At a glance" card was
# replaced template-side by ``_compose_tldr`` below a hero block
# composing one sentence keyed on the single highest-impact finding.


# Mapping from analyzer finding_type to a short category slug used by
# _compose_tldr for branch selection. Anything not in the map falls
# through to the verbatim-title branch safe default.
_CATEGORY_FOR_FINDING_TYPE: dict[str, str] = {
	"N+1 Query": "n_plus_one",
	"Framework N+1": "n_plus_one",
	"Hook Bottleneck": "slow_hook",
	"Slow Hot Path": "slow_path",
	"Hot Line": "hot_line",
	"Slow Query": "slow_query",
	"Missing Index": "missing_index",
	"Full Table Scan": "full_table_scan",
	"Redundant Call": "redundant_call",
	"Repeated Hot Frame": "repeated_hot_frame",
	"Filesort": "filesort",
	"Temporary Table": "temp_table",
	"Low Filter Ratio": "low_filter",
	"Lock Contention": "lock_contention",
}

# Ascending order for sorted() High first. NOT the same as the
# `> max` _SEVERITY_RANK constant defined earlier in this module
# (which uses {High:3, Medium:2, Low:1} for max-of comparisons).
# Named distinctly to avoid the shadowing collision that broke
# `_build_doc_event_breakdown`'s severity-max merge.
_TLDR_SEVERITY_ORDER = {"High": 0, "Medium": 1, "Low": 2}


def _category_for(finding_type: str | None) -> str:
	"""Map a finding_type string to a TL;DR category slug, or 'other'."""
	return _CATEGORY_FOR_FINDING_TYPE.get(finding_type or "", "other")


# Verb-led action titles per finding category. Strings are short
# imperative phrases the user reads the title alone and knows what
# to do next. Fallback: the finding's own title (verbatim).
_ACTION_VERB_FOR_FINDING_TYPE: dict[str, str] = {
	"N+1 Query": "Eliminate the N+1 query",
	"Framework N+1": "Eliminate the N+1 query (framework code)",
	"Hook Bottleneck": "Speed up the doc-event hook",
	"Slow Hot Path": "Optimise the hot call path",
	"Hot Line": "Tune the single hottest line",
	"Missing Index": "Add a database index",
	"Slow Query": "Speed up the slow query",
	"Full Table Scan": "Eliminate the full-table scan",
	"Filesort": "Avoid the filesort",
	"Temporary Table": "Avoid the temporary table",
	"Low Filter Ratio": "Narrow the WHERE clause",
	"Redundant Call": "Cache the repeated call",
	"Repeated Hot Frame": "Investigate the recurring hot frame",
	"Lock Contention": "Resolve the lock contention",
}


def _action_verb_for(finding_type: str | None) -> str | None:
	"""Return a short verb-led action title for a finding_type, or None when
	unknown (callers fall back to the finding's own title)."""
	return _ACTION_VERB_FOR_FINDING_TYPE.get(finding_type or "")


def _build_action_plan(
	findings: list[dict],
	large_duration_threshold_ms: float = DEFAULT_DISPLAY_THRESHOLD_MS,
	max_steps: int = 3,
) -> list[dict]:
	"""Top-N action plan steps from the highest-impact findings.

	Sort: severity DESC, then estimated_impact_ms DESC; zero-impact findings
	stay eligible. Empty input gives an empty list. Returns dicts shaped for
	the template's `.action-step` row::

	    {"n": int, "title": str, "desc": str, "gain_ms": float,
	     "gain_label": str, "callsite": "file:lineno" or None}
	"""
	if not findings:
		return []

	def _sort_key(f: dict):
		return (
			_TLDR_SEVERITY_ORDER.get(f.get("severity") or "", 9),
			-float(f.get("estimated_impact_ms") or 0),
		)
	ranked = sorted(findings, key=_sort_key)[:max_steps]

	out: list[dict] = []
	for i, f in enumerate(ranked, start=1):
		ftype = f.get("finding_type") or ""
		# A render-only label wins: a Missing Index with no index code is never "Add a
		# database index" (recipe_enrichment.apply_finding_recipes).
		verb = f.get("action_title") or _action_verb_for(ftype)
		title = verb or (f.get("title") or "Investigate this finding")
		desc = (f.get("customer_description") or "").strip()
		if not desc:
			# Fall back to the finding's title prose when no
			# customer description is available better than empty.
			desc = (f.get("title") or "").strip()
		callsite = None
		detail = f.get("technical_detail") or {}
		cs = detail.get("callsite") if isinstance(detail, dict) else None
		if isinstance(cs, dict):
			fname = cs.get("filename")
			lineno = cs.get("lineno")
			if fname and lineno:
				callsite = f"{fname}:{lineno}"
		# v0.7.x J.11: append the DocType suffix to the action-plan step
		# callsite so the `.callsite` line under each step reads
		# `ugly_code/python/common.py:13 (Sales Invoice)`. The
		# detail.target_doc was attached by _attach_action_context earlier
		# in the render flow; falls back to bare callsite when no doctype.
		_td_dt = None
		_td_obj = (detail.get("target_doc") if isinstance(detail, dict) else None) or {}
		if isinstance(_td_obj, dict):
			_td_dt = _td_obj.get("doctype")
		if _td_dt and callsite and " (" not in callsite:
			callsite = f"{callsite} ({_td_dt})"
		out.append({
			"n": i,
			"title": title,
			"desc": desc,
			"gain_ms": float(f.get("estimated_impact_ms") or 0),
			"gain_label": "est. saving",
			"callsite": callsite,
			"finding_type": ftype,
		})
	return out


def _build_waterfall(
	actions: list[dict],
	findings: list[dict],
	large_duration_threshold_ms: float = DEFAULT_DISPLAY_THRESHOLD_MS,
	max_rows: int = 8,
) -> list[dict]:
	"""Top-N actions by duration as a horizontal-bar waterfall. Empty input
	gives an empty list. Returns dicts::

	    {"name": str, "duration_ms": float, "pct": float,
	     "hot": bool, "bg": bool}

	`pct` is scaled to the displayed slice's max duration (not the session
	total, which would make sub-second actions invisible). `hot` = the action
	has a High-severity linked finding (via `action_ref`); `bg` = it is a
	background job (event_type == "RQ Job").
	"""
	if not actions:
		return []

	# Build action_ref → high-severity-count once.
	high_refs: set[str] = set()
	for f in (findings or []):
		if (f.get("severity") or "") == "High":
			ref = str(f.get("action_ref") or "").strip()
			if ref:
				high_refs.add(ref)

	def _duration(a: dict) -> float:
		return float(a.get("duration_ms") or 0)

	sorted_actions = sorted(
		(a for a in actions if _duration(a) > 0),
		key=_duration,
		reverse=True,
	)[:max_rows]
	if not sorted_actions:
		return []

	max_ms = _duration(sorted_actions[0]) or 1.0

	out: list[dict] = []
	for a in sorted_actions:
		dur = _duration(a)
		idx = str(a.get("idx", "")).strip()
		is_bg = (a.get("event_type") or "") == "RQ Job"
		is_hot = idx in high_refs
		# Name: action_label or the dotted path.
		name = (
			a.get("action_label")
			or a.get("path")
			or a.get("method")
			or "?"
		)
		out.append({
			"name": str(name),
			"duration_ms": dur,
			"pct": round((dur / max_ms) * 100.0, 1) if max_ms else 0.0,
			"hot": is_hot,
			"bg": is_bg,
		})
	return out


_ORM_DOCTYPE_PATTERNS = [
	# frappe.get_doc("User", ...) / frappe.get_cached_doc("User", ...) /
	# frappe.db.get_value("User", ...) / frappe.get_all("User", ...) / frappe.db.exists("User", ...) etc.
	re.compile(r"""frappe\.(?:db\.)?(?:get_doc|get_cached_doc|get_value|get_all|get_list|exists|get_single)\s*\(\s*['"]([A-Z][A-Za-z _]+)['"]"""),
]


def _doctype_from_orm_call(src_line: str | None) -> str | None:
	"""Pull a DocType name out of common Frappe ORM call literals:
	``frappe.get_doc("User", ...)`` -> ``"User"``. None when the line isn't a
	recognised ORM call.
	"""
	if not src_line:
		return None
	s = str(src_line)
	for pat in _ORM_DOCTYPE_PATTERNS:
		m = pat.search(s)
		if m:
			return m.group(1).strip() or None
	return None


def _action_verb_from_label(action_label: str | None) -> str | None:
	"""``"frappe.desk.form.save.savedocs:Submit"`` -> ``"Submit"``: the part
	after the final colon (any doctype suffix stripped), or ``None``.
	"""
	if not action_label or ":" not in action_label:
		return None
	tail = action_label.rsplit(":", 1)[-1].strip()
	# Strip any J.8/J.9 doctype suffix "(Sales Invoice)" off the verb.
	if " (" in tail:
		tail = tail.split(" (", 1)[0].strip()
	return tail or None


def _savings_phrase(pct: float) -> str:
	"""Fuzzy-round an impact fraction (``pct`` = impact_ms / action_duration_ms,
	0..1) into a human phrase: "by roughly half" / "two-thirds" / "a third"
	near common fractions, else "by roughly N%".
	"""
	if pct is None or pct <= 0:
		return ""
	if pct >= 0.65:
		return "by roughly two-thirds"
	if 0.40 <= pct < 0.65:
		return "by roughly half"
	if 0.20 <= pct < 0.40:
		return "by roughly a third"
	return f"by roughly {pct * 100:.0f}%"


# v0.12.8: call-tree rendering moved to ``optimus.renderer.call_tree_renderer``.
# The names (_CALL_TREE_*, _CT_OTHER_RE, _ct_is_*, _render_call_tree_node,
# _render_call_tree_panel) are re-imported at the top of this module so call
# sites resolve unchanged. The original definitions used to live here.


def _aggregate_frame_truncation(actions: list[dict]) -> dict:
	"""Sum captured / kept frames across actions whose call-tree was truncated.

	Returns ``{"captured": int, "kept": int, "actions_affected": int,
	"keep_limit": int}``; ``actions_affected == 0`` means no truncation
	occurred (template hides the banner).
	"""
	captured = 0
	kept = 0
	affected = 0
	keep_limit = 0
	for a in actions or []:
		raw = a.get("call_tree_json") if isinstance(a, dict) else None
		if not raw:
			continue
		try:
			tree = json.loads(raw)
		except Exception:
			continue
		if not isinstance(tree, dict) or not tree.get("_truncated"):
			continue
		c = int(tree.get("_captured_frames") or 0)
		k = int(tree.get("_kept_frames") or 0)
		if c <= 0:
			continue
		captured += c
		kept += k
		affected += 1
		if k > keep_limit:
			keep_limit = k
	return {
		"captured": captured,
		"kept": kept,
		"actions_affected": affected,
		"keep_limit": keep_limit,
	}


def _compose_tldr(
	findings: list[dict],
	session_doc: Any,
	large_duration_threshold_ms: float = DEFAULT_DISPLAY_THRESHOLD_MS,
	actions: list[dict] | None = None,
) -> dict:
	"""Compose the TL;DR hero block from the single highest-impact finding
	(severity desc, then impact desc), with impact / loop-count / hook-name
	highlighted via ``<span class="hot">``. Empty ``findings`` gives the
	clean-session branch. Uses ``Markup.format`` (not f-strings) so the spans
	survive Jinja autoescape.

	Returns ``{"label": str, "headline_markup": Markup, "sub_markup": Markup}``.
	"""
	def _fmt(v):
		return _format_duration_ms(v, large_duration_threshold_ms)

	total_ms = float(getattr(session_doc, "total_duration_ms", 0) or 0)
	total_queries = int(getattr(session_doc, "total_queries", 0) or 0)
	total_actions = int(getattr(session_doc, "total_requests", 0) or 0)

	if not findings:
		# Clean-session branch no signal red.
		return {
			"label": "Clean session",
			"headline_markup": Markup(
				"Nothing to fix in this session - total {duration} across "
				"{actions} operation{plural}, all under threshold."
			).format(
				duration=_fmt(total_ms),
				actions=total_actions,
				plural="s" if total_actions != 1 else "",
			),
			"sub_markup": Markup(
				"Total active time: {duration} "
				"<small class=\"scope-tag\">consolidated &middot; session</small> "
				"&middot; {actions} operations &middot; {queries} DB queries."
			).format(
				duration=_fmt(total_ms),
				actions=total_actions,
				queries=total_queries,
			),
		}

	# Sort by severity DESC then impact_ms DESC be defensive even
	# though the upstream sort usually already has this order.
	def _sort_key(f: dict):
		return (
			_TLDR_SEVERITY_ORDER.get(f.get("severity") or "", 9),
			-float(f.get("estimated_impact_ms") or 0),
		)
	top = sorted(findings, key=_sort_key)[0]

	finding_type = top.get("finding_type") or ""
	category = _category_for(finding_type)
	impact_ms = float(top.get("estimated_impact_ms") or 0)
	affected = int(top.get("affected_count") or 0)
	title = top.get("title") or ""
	severity = top.get("severity") or "?"

	impact_html = _fmt(impact_ms)

	# v0.7.x J.15: rich Hot Line branch narrative two-sentence
	# headline that names the target DocType being fetched, the loop
	# count, the action it's slowing and the expected savings.
	# Falls through to a slimmer sentence when any of those are missing.
	if category == "hot_line" and affected:
		_detail = (top.get("technical_detail") or {})
		_cs = _detail.get("callsite") or {}
		_target_doctype = None
		# Find the hot line in the source snippet and parse a DocType
		# literal off it.
		_target_lineno = _cs.get("lineno") if isinstance(_cs, dict) else None
		for _sl in (_cs.get("source_snippet") or []):
			if isinstance(_sl, dict) and _sl.get("lineno") == _target_lineno:
				_target_doctype = _doctype_from_orm_call(_sl.get("content"))
				break
		# Find the action this finding belongs to + compute savings.
		_action_label_human = None
		_savings = None
		_ref = (top.get("action_ref") or "").strip()
		if _ref.isdigit() and actions:
			_idx = int(_ref)
			for _a in actions:
				if isinstance(_a, dict) and _a.get("idx") == _idx:
					_a_dt = (_a.get("target_doc") or {}).get("doctype") if isinstance(_a.get("target_doc"), dict) else None
					_verb = _action_verb_from_label(_a.get("action_label"))
					if _a_dt and _verb:
						_action_label_human = f"{_a_dt} {_verb}"
					elif _verb:
						_action_label_human = _verb
					_a_ms = float(_a.get("duration_ms") or 0)
					if _a_ms > 0:
						_savings = _savings_phrase(impact_ms / _a_ms)
					break
		if _target_doctype and _action_label_human and _savings:
			headline = Markup(
				"One line of code is responsible for "
				"<span class=\"hot\">~{impact}</span> of this session "
				" a <strong>{target}</strong> document fetched "
				"<span class=\"hot\">{n} times inside a loop</span> that "
				"should only run once. Fix it and the "
				"<strong>{label}</strong> drops {savings}."
			).format(
				impact=impact_html,
				target=_target_doctype,
				n=affected,
				label=_action_label_human,
				savings=_savings,
			)
		else:
			# Slimmer fallback when ORM target / action context isn't
			# available (e.g. legacy data, framework call).
			headline = Markup(
				"One line of code is responsible for "
				"<span class=\"hot\">~{impact}</span> of this session "
				" same line ran <span class=\"hot\">{n} times "
				"inside a loop</span>. Tune that line and most of the "
				"cost goes away."
			).format(impact=impact_html, n=affected)
	elif category == "n_plus_one" and affected:
		# User vs Framework N+1 by the stable ``finding_type`` (present on every
		# stored finding, unlike the newer ``impact_scope_label``), so re-rendering
		# an old user N+1 isn't mislabelled as unfixable framework code.
		_detail = top.get("technical_detail") or {}
		if finding_type == "Framework N+1":
			# Framework N+1: informational the loop lives inside Frappe, not the
			# user's code. It can still win the hero slot (highest-impact signal),
			# but it must NEVER be called "the single biggest win": that contradicts
			# the finding body's own "rarely something you can change" framing.
			# affected_count here is the cumulative total the title shows.
			headline = Markup(
				"Frappe's own code ran the same query <span class=\"hot\">{n}×"
				"</span> this session <span class=\"hot\">~{impact}</span> "
				"total. That loop lives in framework code, so it's usually not "
				"something you can change; shown here for transparency."
			).format(n=affected, impact=impact_html)
		else:
			# User (loop-scoped) N+1. The "ran N× in a row" count is the per-request
			# loop size, not affected_count (the loop's TOTAL hit count, kept on the
			# same set as estimated_impact_ms so per-hit math stays correct). Use
			# loop_count so the hero matches the finding title.
			_loop_n = int(_detail.get("loop_count") or 0) or affected
			# When the loop spans requests, loop_count is the PEAK single-request
			# size hedge ("up to") and name the spread so the per-request count and
			# the cumulative impact reconcile (as the title/card do).
			_run = int(_detail.get("run_count") or 0)
			_upto = "up to " if _run > 1 else ""
			_spread = f" across {_run} requests" if _run > 1 else ""
			headline = Markup(
				"One line of code is responsible for <span class=\"hot\">~"
				"{impact}</span> of this session same query ran "
				"<span class=\"hot\">{upto}{n}× inside a loop</span>{spread}. "
				"Removing the redundant round-trips is the single biggest "
				"win here."
			).format(impact=impact_html, upto=_upto, n=_loop_n, spread=_spread)
	elif category == "slow_hook":
		headline = Markup(
			"<span class=\"hot\">{impact}</span> is spent inside a "
			"doc-event hook the slowest hook this session. {title}"
		).format(impact=impact_html, title=title)
	elif category in ("slow_query", "missing_index", "full_table_scan"):
		headline = Markup(
			"A single query took <span class=\"hot\">{impact}</span> "
			" {title}"
		).format(impact=impact_html, title=title)
	elif category == "redundant_call":
		if affected:
			headline = Markup(
				"Same call repeated <span class=\"hot\">{n}×</span> "
				" {impact} of this session. {title}"
			).format(n=affected, impact=impact_html, title=title)
		else:
			headline = Markup(
				"<span class=\"hot\">{impact}</span> in redundant work "
				"{title}"
			).format(impact=impact_html, title=title)
	elif category == "lock_contention":
		# No ms to reclaim, so no "0ms" badge.
		headline = Markup("{title}").format(title=title)
	else:
		# Fallback verbatim title with the impact called out.
		headline = Markup(
			"<span class=\"hot\">{impact}</span> &middot; {title}"
		).format(impact=impact_html, title=title)

	same_sev_count = sum(
		1 for f in findings if (f.get("severity") or "") == severity
	)
	# v0.7.x J.15: when every finding of the top severity points at the
	# same callsite filename, append "all in <file>" to the sub-line so
	# the reader sees the single hot file at a glance. Multi-file or
	# missing-callsite cases fall through with no suffix.
	_sev_filenames = set()
	for _f in findings:
		if (_f.get("severity") or "") != severity:
			continue
		_d = _f.get("technical_detail")
		if not isinstance(_d, dict):
			continue
		_c = _d.get("callsite")
		if isinstance(_c, dict):
			_fname = _c.get("filename")
			if _fname:
				_sev_filenames.add(_fname)
	_all_in = ""
	if len(_sev_filenames) == 1:
		_only = next(iter(_sev_filenames))
		_all_in = Markup(", all in <code>{file}</code>").format(file=_only)
	sub = Markup(
		"Total active time: {duration} "
		"<small class=\"scope-tag\">consolidated &middot; session</small> "
		"&middot; {actions} operations &middot; {queries:,} DB queries "
		"&middot; {n} {severity_lc}-severity finding{plural}{all_in}."
	).format(
		duration=_fmt(total_ms),
		actions=total_actions,
		queries=total_queries,
		n=same_sev_count,
		severity_lc=severity.lower(),
		plural="s" if same_sev_count != 1 else "",
		all_in=_all_in,
	)

	return {
		"label": "The headline",
		"headline_markup": headline,
		"sub_markup": sub,
	}


def _build_executive_summary(
	*,
	findings: list[dict],
	session_doc: Any,
	v5: dict,
	large_duration_threshold_ms: float = DEFAULT_DISPLAY_THRESHOLD_MS,
) -> dict:
	"""Return a dict shaped for the template's exec-summary card:
	``{"headline": Markup, "bullets": list[str], "show": bool}``. ``show`` is
	False (card hidden) when there's nothing to summarize, e.g. a clean session.
	"""
	total_ms = getattr(session_doc, "total_duration_ms", 0) or 0
	total_queries = getattr(session_doc, "total_queries", 0) or 0
	total_actions = getattr(session_doc, "total_requests", 0) or 0

	# Headline describes the session at a glance.
	if total_ms >= 5000:
		pace = "slow"
	elif total_ms >= 2000:
		pace = "moderate"
	else:
		pace = "fast"

	queries_per_action = (
		round(total_queries / total_actions, 1) if total_actions else 0
	)
	# v0.7.x: honour the timing rule for the headline duration. The
	# helper returns Markup (always for ms / s / "0ms" branches), so
	# we build the headline as Markup.format(...) that escapes the
	# plain-string args while passing the Markup duration through
	# unchanged, keeping the <span class="time-high">…</span> intact
	# under Jinja autoescape.
	duration_html = _format_duration_ms(total_ms, large_duration_threshold_ms)
	headline = Markup(
		"This session took {duration} across {actions} operation{plural} "
		" {queries} database queries, ~{qpa} per operation."
	).format(
		duration=duration_html,
		actions=total_actions,
		plural="s" if total_actions != 1 else "",
		queries=int(total_queries),
		qpa=queries_per_action,
	)

	# Pull the top 3 findings by estimated_impact_ms (already sorted
	# globally by severity+impact, but we want PURE impact order for
	# the exec view). No finding = no bullet = no card.
	top_findings = sorted(
		findings,
		key=lambda f: -(f.get("estimated_impact_ms") or 0),
	)[:3]

	bullets = []
	total_impact = sum(f.get("estimated_impact_ms") or 0 for f in top_findings)
	for f in top_findings:
		impact = f.get("estimated_impact_ms") or 0
		title = f.get("title") or "Finding"
		# v0.6.x: append the target document and the doc-event lifecycle hook
		# when known, so the bullet says e.g. "… Sales Invoice SINV-1
		# (during the validate hook)" instead of just the action name.
		_detail = f.get("technical_detail") or {}
		_td = _detail.get("target_doc") or {}
		_hevs = _detail.get("hook_events") or []
		if _td.get("doctype"):
			title += ": " + _td["doctype"] + (" " + _td["name"] if _td.get("name") else "")
		if _hevs:
			title += " (during the " + str(_hevs[0].get("event") or "") + " hook)"
		bullets.append({
			"text": title,
			"impact_ms": round(impact, 0),
			"severity": f.get("severity") or "Low",
		})

	# Infra signal if swap was active or memory grew >50MB, call it out.
	infra_summary = v5.get("infra_summary") or {}
	rss_delta_mb = round((infra_summary.get("rss_delta") or 0) / 1_000_000, 0)
	swap_mb = infra_summary.get("swap_peak_mb") or 0
	infra_note = None
	if rss_delta_mb and abs(rss_delta_mb) >= 50:
		direction = "grew" if rss_delta_mb > 0 else "shrank"
		infra_note = f"Worker memory {direction} by {abs(int(rss_delta_mb))}MB during the session."
	if swap_mb and swap_mb >= 100:
		s = f"Swap was active ({int(swap_mb)}MB)"
		infra_note = f"{infra_note} {s}." if infra_note else s + "."

	show = bool(bullets or infra_note)
	return {
		"headline": headline,
		"bullets": bullets,
		"infra_note": infra_note,
		"total_impact_ms": round(total_impact, 0),
		"pace": pace,
		"show": show,
	}


# ---------------------------------------------------------------------------
# v0.5.2: Per-app sub-grouping inside Findings and Observations
# ---------------------------------------------------------------------------
# Each finding carries a ``technical_detail.callsite.filename`` set by the
# analyzers (when they can resolve a blame frame). We bucket findings by
# their top-level app segment so the report reads as:
#
#   Findings what to fix
#     ▸ myapp (3 findings, ~420ms)
#         N+1 in ...
#         Missing index on ...
#     ▸ custom_invoicing (1 finding, ~60ms)
#         Full table scan on ...
#
# This is what the user asked for so "the framework and other 1 party
# app's scripts can be easily avoided and focus on their custom app".


_OTHER_APP_LABEL = "Other (no callsite)"

# v0.5.2 round 4: finding types that legitimately have no code-location
# callsite because they describe scope-level timing ("56% of savedocs
# Submit was in on_submit") rather than a specific line. When the no-
# callsite bucket is made up ENTIRELY of these, we rename it from the
# undersell "Other (no callsite)" → "Request hotspots" so the user
# understands it's where request time actually went.
_HOTPATH_FINDING_TYPES: frozenset[str] = frozenset({
	"Slow Hot Path",
	"Hook Bottleneck",
	"Slow Frontend Render",
})

_HOTPATH_BUCKET_LABEL = "Request hotspots"


def _filter_top_queries_for_display(queries: list) -> list:
	"""Trim the slowest-queries leaderboard to user-app callsites that cleared
	the ``TOP_QUERY_FLOOR_MS`` floor, mirroring ``analyzers.top_queries`` so a
	re-rendered old session gets the same scoping. The per-action breakdown
	still shows every query.
	"""
	from optimus.analyzers.base import is_framework_callsite_str
	from optimus.analyzers.top_queries import TOP_QUERY_FLOOR_MS

	try:
		from optimus.settings import get_tracked_apps
		tracked = tuple(get_tracked_apps() or ())
	except Exception:
		tracked = ()

	out: list = []
	for q in queries or []:
		if not isinstance(q, dict):
			continue
		# v0.7.x M5 renamed ``duration_ms`` → ``query_duration_ms`` on the
		# top-queries leaderboard. Accept both so a session captured before
		# the rename still rehydrates correctly.
		_dur = q.get("query_duration_ms") or q.get("duration_ms") or 0
		if _dur < TOP_QUERY_FLOOR_MS:
			continue
		if not is_framework_callsite_str(q.get("callsite"), tracked):
			out.append(q)
	return out


def _is_framework_app(filename_or_app, tracked_apps: tuple[str, ...] = ()) -> bool:
	"""Adapter around ``analyzers.base.is_framework_callsite`` accepting a
	callsite filename, a bare app name (``"frappe"``), or a dotted module path
	(``"frappe.desk.form.save.savedocs"``); the latter two are normalised to
	``"<app>/x.py"`` first. Falsy input returns ``False`` (treated as user
	code). ``tracked_apps``, when populated, flips the classifier to inclusion
	mode (framework = anything not in the allowlist)."""
	if not filename_or_app:
		return False
	val = str(filename_or_app).strip()
	if not val:
		return False
	norm = val.replace("\\", "/")
	if "/" not in norm:
		# Bare app name OR dotted module path take the first dotted
		# segment (the top-level package) and synthesise a path so the
		# substring checks against ``<app>/`` fire.
		first = norm.split(".", 1)[0]
		val = f"{first}/x.py"
	from optimus.analyzers.base import is_framework_callsite
	return is_framework_callsite(val, tracked_apps=tracked_apps or None)


def _split_hot_frames(rows, tracked_apps: tuple[str, ...] = ()):
	"""Split hot-frame rows into ``(custom, framework)``; rows without ``is_framework`` use the key."""
	custom, framework = [], []
	legacy = []
	for r in rows or []:
		flag = r.get("is_framework") if isinstance(r, dict) else None
		if flag is None:
			legacy.append(r)
		else:
			(framework if flag else custom).append(r)
	if legacy:
		l_custom, l_framework = _split_by_framework_app(
			legacy, lambda r: (r.get("function") or "").split("::", 1)[0], tracked_apps
		)
		custom += l_custom
		framework += l_framework
	return custom, framework


def _split_by_framework_app(rows, app_key, tracked_apps: tuple[str, ...] = ()):
	"""Split a list into ``(custom, framework)`` preserving order within each.
	``app_key`` is a callable ``row → str | None`` that returns either a
	filename or a bare app name; ``_is_framework_app`` classifies."""
	custom, framework = [], []
	for r in (rows or []):
		try:
			val = app_key(r)
		except Exception:
			val = None
		(framework if _is_framework_app(val, tracked_apps) else custom).append(r)
	return custom, framework


def _app_from_finding(finding: dict) -> str:
	"""Return the top-level app name for a finding, or ``_OTHER_APP_LABEL``.
	Inspects ``technical_detail.callsite.filename`` with the same
	boundary-sensitive split as the framework classifier. Normalises both the
	dict and legacy string callsite forms so an un-normalized finding won't
	crash direct callers.
	"""
	from optimus.analyzers.base import _extract_app_segment

	detail = finding.get("technical_detail") or {}
	callsite_raw = detail.get("callsite")
	callsite = _normalize_callsite(callsite_raw) or {}
	filename = (callsite.get("filename") or "").replace("\\", "/")
	app = _extract_app_segment(filename)
	return app or _OTHER_APP_LABEL


def _bucket_findings_by_app(
	findings: list[dict],
	tracked_apps: tuple[str, ...] = (),
	*,
	suppress_no_callsite_bucket: bool = True,
) -> list[dict]:
	"""Group findings by app into ordered buckets, each
	``{"app": str, "findings": list, "count": int, "total_impact_ms": float}``.

	Order: tracked apps first (in the admin's configured order), then other
	apps by total estimated impact desc, then the ``_OTHER_APP_LABEL`` (no
	resolvable callsite) tail bucket. That tail bucket is emitted only when
	``suppress_no_callsite_bucket`` is False (the observational breakdown); the
	actionable breakdown keeps it True so anchorless actionable noise stays
	suppressed.
	"""
	if not findings:
		return []

	buckets: dict[str, list[dict]] = {}
	for f in findings:
		app = _app_from_finding(f)
		buckets.setdefault(app, []).append(f)

	# v0.5.2 round 4: if the no-callsite bucket is entirely hot-path
	# findings (Slow Hot Path / Hook Bottleneck / Slow Frontend Render),
	# re-bucket it under the "Request hotspots" label. Mixed buckets
	# keep the "Other (no callsite)" label so we're never misleading
	# about what's inside.
	no_callsite = buckets.get(_OTHER_APP_LABEL)
	if no_callsite and all(
		f.get("finding_type") in _HOTPATH_FINDING_TYPES
		for f in no_callsite
	):
		buckets[_HOTPATH_BUCKET_LABEL] = buckets.pop(_OTHER_APP_LABEL)

	# Preserve tracked-apps ordering at the top.
	seen = set()
	ordered: list[str] = []
	for app in tracked_apps:
		if app in buckets and app not in seen:
			ordered.append(app)
			seen.add(app)

	# Remaining apps sorted by total impact (most painful first),
	# then alphabetically for stable ordering when impacts tie.
	def _impact(app: str) -> float:
		return sum(f.get("estimated_impact_ms") or 0 for f in buckets[app])

	_TAIL_BUCKETS = (_OTHER_APP_LABEL, _HOTPATH_BUCKET_LABEL)
	remainder = [
		a for a in buckets
		if a not in seen and a not in _TAIL_BUCKETS
	]
	remainder.sort(key=lambda a: (-_impact(a), a))
	ordered.extend(remainder)

	# Tail buckets user-app findings come first.
	# "Request hotspots" (hot-path findings that lost their callsite to
	# pyinstrument's collapsing but are still typed) is kept; the
	# generic "Other (no callsite)" bucket is suppressed entirely for the
	# actionable breakdown (v0.7.x): findings binned there are the residue of
	# analyzer paths that couldn't attach a representative callsite, noise
	# without an actionable file:line. The OBSERVATIONAL breakdown passes
	# ``suppress_no_callsite_bucket=False`` so inherently-anchorless observations
	# (Memory Pressure, Repeated Hot Frame) still render as a tail bucket.
	if _HOTPATH_BUCKET_LABEL in buckets:
		ordered.append(_HOTPATH_BUCKET_LABEL)
	if not suppress_no_callsite_bucket and _OTHER_APP_LABEL in buckets:
		ordered.append(_OTHER_APP_LABEL)

	out = []
	for app in ordered:
		bucket_findings = buckets[app]
		# Findings inside each bucket keep severity/impact ordering
		# from the caller (they've already been sorted globally).
		out.append({
			"app": app,
			"findings": bucket_findings,
			"count": len(bucket_findings),
			"total_impact_ms": sum(
				f.get("estimated_impact_ms") or 0 for f in bucket_findings
			),
		})
	return out


def _now_iso() -> str:
	from datetime import datetime

	try:
		from frappe.utils import now_datetime

		now = now_datetime()
	except Exception:
		now = datetime.now()
	return now.strftime("%Y-%m-%d %H:%M:%S")


# v0.10.0+: duration + datetime formatting moved to
# optimus/renderer/time_format.py see top-of-file import.


# ---------------------------------------------------------------------------
# v0.3.0: call tree, donut and hot frames helpers
# ---------------------------------------------------------------------------

HARDCODED_ALLOWED_PREFIXES = ("frappe.", "erpnext.", "payments.", "hrms.")


# v0.5.2: finding types that carry a concrete, user-actionable fix.
# These render in the main "Findings what to fix" section.
# Everything else (framework-level, system-level, informational)
# renders in a separate "Observations" section below so the action
# list stays tight.
#
# Rule of thumb: if the customer_description ends with a specific
# next step the user can ship in a single PR (add THIS index,
# refactor THIS loop, trim THIS response), it belongs here. If the
# finding is an observation about the system or framework where the
# user has no direct code change to make, it's an Observation.
_ACTIONABLE_FINDING_TYPES = frozenset({
	# SQL all have concrete DDL / refactor guidance
	"N+1 Query",
	"Missing Index",
	"Full Table Scan",
	"Filesort",
	"Temporary Table",
	"Low Filter Ratio",
	"Slow Query",
	# Python hot paths in user code
	"Slow Hot Path",       # narrowed by call_tree filter to user frames
	"Hook Bottleneck",     # user's own doc-event hook is slow
	"Slow Background Job", # BG-job fallback finding (v0.7.x)
	"Redundant Call",      # v0.5.2: framework callsites already filtered
	# Frontend user can trim responses / optimize JS
	"Slow Frontend Render",
	"Heavy Response",
	# v0.6.0 line profiler
	"Hot Line",            # one source line concentrates the function's time
	"Lock Contention",     # user callsites only
})
# Observation-only finding types (informational, no direct fix):
#   Framework N+1 loop inside frappe/*
#   Repeated Hot Frame function repeated across actions; needs
#                               investigation, not a shippable fix
#   Resource Contention system CPU sustained high
#   Memory Pressure worker RSS growth / swap
#   DB Pool Saturation infra-level
#   Background Queue Backlog infra-level
#   Network Overhead client/proxy territory, not user code


# v0.10.0+: redact_frame_name + build_donut_data + build_donut_svg +
# build_hot_frames_table + the _DONUT_COLORS palette moved to
# optimus/renderer/visualization.py. Imported at the top of this file.
# (Dead code that was moved to optimus/renderer/visualization.py has been removed here.
# _DONUT_COLORS / redact_frame_name / build_donut_data / build_donut_svg /
# build_hot_frames_table now live in optimus/renderer/visualization.py and are
# re-imported at the top of this file.)


# (build_donut_svg / build_hot_frames_table removed they live in
# optimus/renderer/visualization.py and are re-imported at the top
# of this file.)
