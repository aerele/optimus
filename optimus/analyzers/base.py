# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Shared types for the analyzer pipeline.

Every analyzer is a pure function:

    analyze(recordings: list[dict], context: AnalyzeContext) -> AnalyzerResult

It reads recording dicts (enriched by analyze.py with formatted queries,
EXPLAIN output, normalized queries and copy counts) and returns an
AnalyzerResult with:
    actions: Optimus Action child rows (only per_action populates this)
    findings: Optimus Finding child rows
    aggregate: top-level dict data (e.g. top_queries, table_breakdown)
    warnings: non-fatal issues to surface in the report

Pure means no Frappe DB access, no Redis access, no I/O: analyzers operate only
on the data passed in. The orchestrator (analyze.py) merges and persists results.
"""

import logging
import math
import re
from dataclasses import dataclass, field
from typing import Any

from optimus.error_log_mask import HOOK_FRAME_SUFFIX
from optimus.redaction import SQL_TRUNCATION_MARKER

# The one shape of a Frappe DocType table name (``tab<DocType name>``) that raw SQL, the
# index advisor and the index generator may interpolate or emit. Use ``.fullmatch()``:
# ``$`` would let a trailing newline through.
TAB_TABLE_RE = re.compile(r"tab[A-Za-z0-9 _\-]+")

# ---------------------------------------------------------------------------
# Shared constants and helpers (Round 2 fixes #19 + #20)
# ---------------------------------------------------------------------------
# Severity sort order lower number is higher severity. Used by every
# analyzer when sorting its findings list. Moved here from per-module
# copies to keep the ordering consistent across the pipeline.
SEVERITY_ORDER: dict[str, int] = {"High": 0, "Medium": 1, "Low": 2}
# Where a missing or unrecognised severity sorts: after every known one.
UNKNOWN_SEVERITY_RANK: int = len(SEVERITY_ORDER)
# Start of an analyzer warning that says some data is missing. The report shows these
# warnings at the top, without the prefix; the other warnings are only stored.
MISSING_DATA_PREFIX = "Missing data: "


def row_get(row, key, default=None):
	"""``row[key]`` for a dict and ``getattr(row, key)`` for a document row: the one
	accessor for code that takes either shape (child rows, finding dicts)."""
	return row.get(key, default) if isinstance(row, dict) else getattr(row, key, default)


# The default "render durations in seconds above (ms)" threshold, used when the
# Optimus Settings / site-config value is unset. Single source for every Python
# resolver and formatter default below (the client-side picker in
# optimus_session.js keeps its own copy, being a different language).
DEFAULT_DISPLAY_THRESHOLD_MS = 1000.0


def _coerce_ms(ms) -> float:
	"""Coerce a duration input to a finite float of milliseconds. ``None`` /
	non-numeric / non-finite (inf, nan, overflow) all become ``0.0``. The single
	home of the ``float()`` + ``isfinite`` guard, shared by ``dur``,
	``humanize_duration_ms`` and ``_rolls_over_to_seconds`` (sign is preserved;
	callers that need a non-negative value clamp it themselves)."""
	try:
		v = float(ms) if ms is not None else 0.0
	except (TypeError, ValueError, OverflowError):  # OverflowError: float(10**400)
		v = 0.0
	if not math.isfinite(v):  # inf/nan would blow up round(); count as zero
		v = 0.0
	return v


def _rolls_over_to_seconds(ms, threshold_ms: float) -> bool:
	"""Whether ``ms`` renders as seconds (not milliseconds) at ``threshold_ms``.
	The single source of the ms-vs-seconds decision: ``humanize_duration_ms`` uses
	it to pick the unit and the renderer uses it to decide the ``.time-high``
	highlight, instead of string-sniffing the formatted output (which would break
	silently if the unit spelling ever changed). ``0`` threshold disables rollover;
	None / non-numeric / non-finite count as zero (stays ms)."""
	return bool(threshold_ms and round(abs(_coerce_ms(ms))) >= threshold_ms)


def humanize_duration_ms(ms, threshold_ms: float = DEFAULT_DISPLAY_THRESHOLD_MS, decimals: int = 0) -> str:
	"""Plain-text duration: "<n>ms" below ``threshold_ms``, "<n.nn>s" at or above
	(``0`` disables). The unit is decided from the whole-ms value so the same
	duration can't roll over in one place and stay ms in another at a different
	precision; ``decimals`` sets ms precision only. Arg order matches
	``time_format._format_duration_ms`` / ``report_context._ms_display``.
	``None`` / non-numeric / non-finite (inf, nan, overflow) format as zero."""
	v = _coerce_ms(ms)
	if _rolls_over_to_seconds(v, threshold_ms):
		# Whole-ms divide (matching the decision) so a raw float and the same value
		# re-parsed from "1235ms" text agree at rounding boundaries.
		text = f"{round(v) / 1000:.2f}s"
	else:
		text = f"{v:.{decimals}f}ms"
	# A value that rounds to zero keeps no sign: "0ms" / "0.00s", never "-0.00ms".
	unit = "ms" if text.endswith("ms") else "s"
	if text.startswith("-") and float(text[: -len(unit)]) == 0.0:
		text = text[1:]
	return text


# ---------------------------------------------------------------------------
# Structured durations: mark at analyze time, format once at render.
# ---------------------------------------------------------------------------
# The old approach baked a duration as plain text ("5234ms") and the renderer
# then fuzzily searched prose to convert it (the source of every comma / space /
# URL / HTML / hang edge). Instead, analyzers tag a duration with an invisible
# separator (U+2063) via ``dur()``; the report finds that exact marker and formats
# it once with ``humanize_duration_ms``. Exact-match, so nothing in the
# surrounding prose can be misread; and an un-replaced marker still reads as plain
# "5234ms" (the separator is invisible), so a stored title degrades gracefully.
#
# The marker is persisted into Optimus Finding.title / customer_description (that is
# what render reads back), so a row opened directly in the Frappe Desk shows the raw
# "5234ms" with a trailing invisible char rather than the rolled-over "5.23s"; only
# the rendered HTML report rolls it over. That is an accepted trade for keeping the
# analyzers pure and the rollover a pure render-time decision. Written as the \u2063
# escape (not the literal char) so the source carries no invisible whitespace: an
# editor that silently stripped a literal char would empty _DUR_SEP and turn the
# marker match into an unguarded "<n>ms" prose match, the exact bug this replaces.
_DUR_SEP = "\u2063"


def dur(ms, decimals: int = 0) -> str:
	"""Tag a duration for render-time formatting: ``dur(5234)`` -> ``"5234ms\u2063"``.
	Analyzers use this in place of ``f"{ms}ms"`` so the report is the only place a
	duration is turned into "5.23s" / "800ms" (see ``format_duration_markers``).
	The separator sits after "ms" so the marker still reads (and substring-matches)
	as plain "5234ms" if it is ever displayed unformatted. Trailing fractional zeros
	are dropped so a whole-ms value reads "800ms", not "800.0ms". Non-numeric /
	non-finite / negative input is emitted as "0ms" so the marker always carries a
	well-formed, non-negative, formattable number. The value is rounded to 0.01ms
	first so a title's dur(x) and its impact badge (built from
	estimated_impact_ms = round(x, 2)) decide the ms-vs-seconds rollover from the
	SAME number and can't disagree at a boundary (e.g. 999.495 -> both roll to
	1.00s, never title 999ms beside a 1.00s badge)."""
	v = _coerce_ms(ms)
	if v < 0:  # a duration is never negative; keep the marker well-formed
		v = 0.0
	v = round(v, 2)  # align with estimated_impact_ms = round(x, 2); see docstring
	text = f"{v:.{decimals}f}"
	if "." in text:
		text = text.rstrip("0").rstrip(".")
	return f"{text}ms{_DUR_SEP}"


_DUR_MARKER_RE = re.compile(r"(\d+(?:\.\d+)?)ms" + _DUR_SEP)


def _humanize_token(num_str: str, threshold_ms: float) -> str:
	"""Format a bare duration number ("1234" / "12.5", no unit, no thousands
	separators) at ``threshold_ms``, keeping the token's own decimal precision.
	Shared by the marker pass and the prose pass so both round identically."""
	dec = len(num_str.split(".")[1]) if "." in num_str else 0
	return humanize_duration_ms(float(num_str), threshold_ms, dec)


def format_duration_markers(text: str, threshold_ms: float) -> str:
	"""Replace every ``dur()`` marker in ``text`` with its formatted duration,
	using ``threshold_ms``. Exact-match on the invisible marker, so (unlike the
	prose reformatter) it can't be fooled by commas, URLs, HTML or huge input."""
	if not text or _DUR_SEP not in text:
		return text
	return _DUR_MARKER_RE.sub(lambda m: _humanize_token(m.group(1), threshold_ms), text)


# Match a raw-ms token ("<n>ms") baked into finding prose, reformatted at render
# (the threshold is a render-time setting). Guards keep it off non-durations: the
# look-behind/ahead reject URL chars (/ - = ? & #) so "?t=1500ms" and
# "query-2000ms-test" stay intact; "&" is NOT in the trailing set so an escaped
# "12418.3 ms&lt;/li&gt;" (no-frappe notes) still converts; "~"/":" are allowed
# ("~1500ms", "latency:1500ms"); trailing "." only when not "ms.<word>".
_URL_CHARS = r"\w.,/=?&#-"
# A thousands separator: comma, NBSP, narrow NBSP. Written with \u escapes
# (Python resolves them to the real characters) so the source carries no invisible
# whitespace. A plain ASCII space is deliberately NOT included: locale grouping
# uses NBSP / narrow NBSP, and a plain space is ambiguous in prose ("12 500ms" is
# usually a count followed by a duration, not 12,500ms), so grouping on it would
# mis-merge the two.
_THOUSANDS_SEP = "[,\u00a0\u202f]"
_SEP_STRIP_RE = re.compile(_THOUSANDS_SEP)
# Plain or thousands-grouped ("2,000", NBSP "2 000"): a grouped number matches
# WHOLE and its separators are stripped in _reformat, so it rolls over like
# "2000ms". "," / NBSP in _URL_CHARS-or-_THOUSANDS_SEP handle a leftover group of a
# non-Western grouping ("1,23,456ms"). A plain ASCII space is not a separator (see
# _THOUSANDS_SEP), so no digit+space look-behind is needed and, crucially, must not
# be used: it would wrongly skip a real duration after a count ("top 3 2400ms").
_NUM = r"(?:\d{1,3}(?:" + _THOUSANDS_SEP + r"\d{3})+|\d+)(?:\.\d+)?"
_MS_TOKEN_RE = re.compile(
	r"(?<![" + _URL_CHARS + r"])(" + _NUM + r")\s?ms(?![\w/=?#-])(?!\.\w)"
)
# Split HTML into text runs and whole tags so the rewrite never touches a tag's
# own contents (a "<n>ms" in an attribute would corrupt the markup). The body is
# [^<>]* (not [^>]*): excluding "<" keeps the split LINEAR on dense bare "<" (a
# pasted SQL WHERE clause); [^>]* was O(n^2) and silently hung the render worker.
_TAG_SPLIT_RE = re.compile(r"(<[^<>]*>)")


def _reformat_durations_in_text(text: str, threshold_ms: float) -> str:
	"""Reformat each "<n>ms" token in ``text`` at ``threshold_ms``, preserving the
	token's own decimal precision. Only text between HTML tags is rewritten (never
	a tag's contents), so it is safe over both plain finding titles and rendered
	notes/summary; already-seconds values and non-durations are left untouched."""
	if not text or "ms" not in text:
		return text

	def _sub(m):
		# Drop thousands separators, then share the marker pass's formatter.
		return _humanize_token(_SEP_STRIP_RE.sub("", m.group(1)), threshold_ms)

	# Even indices are the text runs between tags; odd indices are the tags.
	parts = _TAG_SPLIT_RE.split(text)
	for i in range(0, len(parts), 2):
		if "ms" in parts[i]:
			parts[i] = _MS_TOKEN_RE.sub(_sub, parts[i])
	return "".join(parts)


def format_durations(text: str, threshold_ms: float) -> str:
	"""Format every duration in ``text`` for display, once, at render. Two passes:
	exact ``dur()`` markers first, then the fuzzy prose scanner over the same text.
	The prose pass covers durations with no marker: a raw "<n>ms" the AI humanizer
	wrote into the "Steps to Reproduce" notes, or one stored in a finding title
	analyzed before dur() markers existed (so the title still agrees with its impact
	badge). Use it wherever the text is read from storage or is free prose. Text
	built fresh at render and known to be fully tagged (the render-time summary) can
	use ``format_duration_markers`` instead to skip the scanner."""
	return _reformat_durations_in_text(
		format_duration_markers(text, threshold_ms), threshold_ms
	)


# Path prefixes we treat as "framework" when picking a representative
# callsite for a query. The goal is to blame the user's business logic,
# not the frappe helper the query was routed through (get_value,
# get_all, db.count etc.). See the detailed explanation in
# analyzers/n_plus_one.py this is just a shared constant now.
#
# Intentionally narrower than FRAMEWORK_APPS below: walk_callsite uses
# this to pick a BLAME frame (skip frappe helpers, surface the caller).
# We don't skip erpnext/hrms/etc. here because when a user's app calls
# into erpnext, the deepest erpnext frame is still a legitimate blame
# target (user can at least refactor their calling pattern). The
# is_framework_callsite() FILTER (below) routes those into Observations
# separately, which is the right layer for the noise filter.
FRAMEWORK_PREFIXES: tuple[str, ...] = (
	"frappe/",
	"optimus/",
)

# v0.5.2: official Frappe-maintained apps. When a finding's BLAME
# frame resolves inside one of these apps, the user can't practically
# act on it fixes live upstream, not in their bench. The renderer
# routes these into the collapsed Observations subsection (see the
# split in renderer.py + redundant_calls / explain_flags / n_plus_one
# filters).
#
# Production trigger: a raw session on a Sales Invoice Save+Submit
# surfaced 10 "Redundant cache lookup: <hash> (106 times)" findings
# all landing in apps/erpnext/.../sales_invoice.py:300-321 a loop
# inside ERPNext that the application developer can't patch.
FRAMEWORK_APPS: frozenset[str] = frozenset({
	"frappe",
	"optimus",
	"erpnext",
	"payments",
	"hrms",
	"lms",
	"helpdesk",
	"insights",
	"crm",
	"builder",
	"wiki",
	"drive",
})

# Well-known third-party libs to catch even when sys.path manipulation bypasses
# site-packages/ (pyinstrument strips the prefix, so a lib arrives as
# ``pandas/core/frame.py``). Checked by is_framework_callsite() by matching the
# resolved app ROOT (first segment) NOT a substring anywhere because frappe's
# recorder strips the ``apps/`` prefix, so a user callsite is ``<app>/<app>/…`` and
# a stripped lib is ``<lib>/…``; a lib name DEEPER in a relative path is therefore
# the user's own submodule (``myapp/myapp/requests/…``), not the library and must
# stay actionable. (Bare names, matched like call_tree's _THIRD_PARTY_LIB_SEGMENTS,
# so the two surfaces agree. Out-of-bench absolute paths get a segment-anywhere
# fallback in is_framework_callsite for the top-segment-is-a-filesystem-prefix case.)
_THIRD_PARTY_LIB_NAMES: frozenset[str] = frozenset({
	# DB drivers / caches / queues / web servers
	"MySQLdb", "pymysql", "psycopg2", "redis", "celery", "rq",
	"werkzeug", "gunicorn", "urllib3", "requests", "httpx",
	# cloud / serialization / templating / sanitization
	"boto3", "botocore", "jinja2", "markupsafe", "bleach", "nh3",
	# data / imaging
	"pandas", "numpy", "openpyxl", "PIL",
	# parsing / crypto / dates / profiler
	"sqlparse", "cryptography", "pytz", "dateutil", "pyinstrument",
})

# v0.6.0: Frappe's framework-managed columns every `tab*` table has these.
# Frappe writes (most of) them on every save (`modified`, `modified_by`,
# `idx`), on insert (`creation`, `owner`), on submit/cancel (`docstatus`), or
# they're already auto-indexed (`name` is the PK; `parent` is auto-indexed on
# child tables). Suggesting an index on any of them is a write-cost trap the
# developer shouldn't be nudged into so every index-suggestion path
# (index_suggestions.py, table_breakdown.py's per-table candidates and the
# AI "suggest a fix" prompt) skips them.
#
# Mirrors `frappe.model.default_fields` + `frappe.model.optional_fields`.
# Analyzers are pure (no `import frappe`), so this is a hardcoded snapshot
# update it if Frappe adds a standard column.
FRAPPE_METADATA_COLUMNS: frozenset[str] = frozenset({
	# frappe.model.default_fields
	"name", "owner", "creation", "modified", "modified_by",
	"docstatus", "parent", "parentfield", "parenttype", "idx", "doctype",
	# frappe.model.optional_fields
	"_user_tags", "_comments", "_assign", "_liked_by", "_seen",
})


def is_frappe_metadata_column(name) -> bool:
	"""Case-insensitive membership test for ``FRAPPE_METADATA_COLUMNS``."""
	return bool(name) and str(name).strip().lower() in FRAPPE_METADATA_COLUMNS


# v0.6.0: Frappe's framework "meta" tables the ones that store the schema
# itself (DocType / DocField / Custom Field / Property Setter), the Single-
# doctype value store, the naming-series counters, the global-search index,
# the migration log and UI/dashboard/print configuration. `bench migrate`
# owns these tables' structure (including their indexes), they're tiny or
# write-on-every-customization and indexing them by hand via raw SQL is
# pointless (and would be clobbered on the next migrate). So no index-
# suggestion path proposes an index on a table in this set; the table
# breakdown still lists it (you may still want to know "30ms in tabSingles"),
# it just won't get index candidates.
#
# Curated snapshot content / log / queue tables (`tabFile`, `tabVersion`,
# `tabEmail Queue`, `tabCommunication`, `tabError Log`, …) are deliberately
# NOT here: those grow large and DO legitimately want application-chosen
# indexes.
FRAPPE_META_TABLES: frozenset[str] = frozenset({
	# DocType / schema definition
	"tabDocType", "tabDocField", "tabDocPerm", "tabCustom DocPerm",
	"tabDocType Action", "tabDocType Link", "tabDocType State",
	"tabDocType Layout", "tabModule Def",
	# Customization
	"tabCustom Field", "tabProperty Setter", "tabClient Script",
	"tabServer Script", "tabCustom HTML Block",
	# Single-doctype value store, naming series, global search
	"tabSingles", "tabSeries", "tab__global_search",
	# UI / dashboards / print configuration
	"tabWorkspace", "tabWorkspace Link", "tabWorkspace Shortcut",
	"tabWorkspace Chart", "tabWorkspace Quick List",
	"tabWorkspace Number Card", "tabWorkspace Custom Block",
	"tabDashboard", "tabDashboard Chart", "tabDashboard Chart Source",
	"tabNumber Card", "tabNumber Card Link",
	"tabPrint Format", "tabLetter Head",
	# App / migration bookkeeping
	"tabPatch Log", "tabInstalled Application", "tabInstalled Applications",
	"tabPackage", "tabPackage Import",
	# Misc framework config
	"tabRole", "tabRole Profile", "tabModule Profile",
})
_FRAPPE_META_TABLES_LOWER: frozenset[str] = frozenset(t.lower() for t in FRAPPE_META_TABLES)


def is_frappe_meta_table(name) -> bool:
	"""Case-insensitive membership test for ``FRAPPE_META_TABLES`` (backtick-tolerant)."""
	return bool(name) and str(name).strip().strip("`").lower() in _FRAPPE_META_TABLES_LOWER


# v0.6.x: framework-internal tables user/session/auth bookkeeping that
# every Frappe request touches via session.get_user / get_roles / etc.,
# irrespective of the app code. Distinct from FRAPPE_META_TABLES (= "Frappe
# owns the schema, no custom indexes survive a migrate"): these *are* real
# data tables, but app developers can't really change how often they're
# queried because the queries come from framework machinery. Surfaced via
# the "Hide framework / internal database tables" setting (default on).
FRAMEWORK_INTERNAL_TABLES: frozenset[str] = frozenset({
	"tabHas Role",
	"tabDefaultValue",
	"tabUser Social Login",
	"tabUser Role Profile",
	"tabBlock Module",
	"tabUser Email",
})
_FRAMEWORK_INTERNAL_TABLES_LOWER: frozenset[str] = frozenset(
	t.lower() for t in FRAMEWORK_INTERNAL_TABLES
)


def is_framework_db_table(name) -> bool:
	"""True for tables that are noise in the "Time spent per database table"
	breakdown: schema/meta (``FRAPPE_META_TABLES``), user/session bookkeeping
	(``FRAMEWORK_INTERNAL_TABLES``) or ``information_schema.*``.
	Case-insensitive and backtick-tolerant."""
	if not name:
		return False
	norm = str(name).strip().strip("`").lower()
	if not norm:
		return False
	if norm in _FRAPPE_META_TABLES_LOWER:
		return True
	if norm in _FRAMEWORK_INTERNAL_TABLES_LOWER:
		return True
	if norm.startswith("information_schema."):
		return True
	return False


# Core Frappe/ERPNext tables that take many INSERT/UPDATE rows per business
# transaction (every submitted voucher, every stock move, …). An extra index
# on one of these costs write time across many flows even though a single
# profiling session may only show one write the report flags that so an
# index recommendation here is treated conservatively.
WRITE_HOT_TABLES: frozenset[str] = frozenset({
	# Accounting / stock ledgers written in bulk on every submit
	"tabGL Entry", "tabStock Ledger Entry", "tabPayment Ledger Entry",
	"tabSerial and Batch Bundle", "tabSerial and Batch Entry",
	"tabBin", "tabSerial No", "tabBatch", "tabRepost Item Valuation",
	# Framework write-on-save / high-churn log tables
	"tabVersion", "tabComment", "tabActivity Log", "tabNotification Log",
	"tabError Log", "tabScheduled Job Log", "tabEmail Queue", "tabEmail Queue Recipient",
	"tabDeleted Document", "tabAccess Log", "tabView Log",
})
_WRITE_HOT_TABLES_LOWER: frozenset[str] = frozenset(t.lower() for t in WRITE_HOT_TABLES)


def is_write_hot_table(name) -> bool:
	"""Case-insensitive membership test for ``WRITE_HOT_TABLES``."""
	return bool(name) and str(name).strip().strip("`").lower() in _WRITE_HOT_TABLES_LOWER


# Older sessions kept only this many characters of a Slow Query; the index advisor still
# treats a query this long as possibly cut short. Current sessions keep up to MAX_SQL_CHARS
# (below) and end a cut query with SQL_TRUNCATION_MARKER, which is_cut_query also recognises.
QUERY_TEXT_LIMIT = 500

# Upper bound on SQL kept per query by cap_sql. Keep in step with QUERY_TEXT_LIMIT above.
MAX_SQL_CHARS = 200_000
_cap_log = logging.getLogger(__name__)
_capped_total = 0


def is_cut_query(query: str) -> bool:
	"""True when ``query`` may be cut short: it carries the marker or is QUERY_TEXT_LIMIT long."""
	return isinstance(query, str) and (len(query) >= QUERY_TEXT_LIMIT or SQL_TRUNCATION_MARKER in query)


def _open_literal_start(head: str) -> int:
	"""Index where a quote still open at the end of ``head`` began, or -1 when none is."""
	quote, start, i = "", -1, 0
	while i < len(head):
		ch = head[i]
		if quote:
			if ch == "\\":
				i += 1
			elif ch == quote:
				quote = ""
		elif ch in "'\"`":
			quote, start = ch, i
		i += 1
	return start if quote else -1


def cap_sql(sql: str) -> str:
	"""Cut ``sql`` to ``MAX_SQL_CHARS`` and append a visible truncation note.

	A quoted literal left open by the cut is dropped, so half a value is never kept
	where the redaction pattern could not match it.
	"""
	global _capped_total
	if not isinstance(sql, str) or len(sql) <= MAX_SQL_CHARS:
		return sql
	head = sql[:MAX_SQL_CHARS]
	open_at = _open_literal_start(head)
	if open_at >= 0:
		head = head[:open_at]
	_capped_total += 1
	_cap_log.info("Optimus: capped an oversized query to %d of %d characters (%d so far)",
		len(head), len(sql), _capped_total)
	return f"{head}\n{SQL_TRUNCATION_MARKER} at {MAX_SQL_CHARS} of {len(sql)} characters]"


# The finding types whose fix is an index: explain_flags emits the four EXPLAIN ones,
# index_suggestions emits Missing Index. Their advice is deterministic
# (optimus/renderer/index_recipes.py) and never comes from the AI.
INDEX_FINDING_TYPES: frozenset[str] = frozenset({
	"Missing Index",
	"Full Table Scan",
	"Filesort",
	"Temporary Table",
	"Low Filter Ratio",
})


# ``<app>/<app>/``: what follows the bench's apps dir (apps/<app>/<app>/<module>/...).
_BENCH_APP_RE = re.compile(r"([^/]+)/\1/")


def cut_at_bench_apps(filename: str) -> str | None:
	"""The part of a ``/``-separated ``filename`` after the bench's ``apps/`` dir, or None
	when it has none. The last ``/apps/`` followed by ``<app>/<app>/`` (the bench layout)
	wins, else the last ``/apps/``. The plain last ``/apps/`` can be an ``apps`` package
	inside the app (``.../apps/myapp/myapp/apps/x.py`` would become ``x.py``, an unknown app
	root). A leading ``apps/`` counts as the bench dir. The one cut the call-tree app root,
	the redundant-call stack and the AI file labels share."""
	if filename.startswith("apps/"):
		filename = "/" + filename
	tails = []
	at = filename.find("/apps/")
	while at != -1:
		tails.append(filename[at + len("/apps/"):])
		at = filename.find("/apps/", at + 1)  # overlapping: an app named ``apps``
	if not tails:
		return None
	for tail in reversed(tails):
		if _BENCH_APP_RE.match(tail):
			return tail
	return tails[-1]


def _last_app_segment(norm: str) -> str | None:
	"""The ``<app>`` in a real ``apps/<app>/`` segment, or None.

	Boundary-anchored: on an absolute path the bench layout wins (the last ``/apps/``
	followed by ``<app>/<app>/``, see ``cut_at_bench_apps``), else the LAST ``/apps/``, so a
	bench nested under a folder also named ``apps``, or an app with an ``apps`` package, still
	resolves the real app; a
	name merely ending in ``apps`` (``webapps/module.py``) is not the bench dir.
	A mid-path ``/apps/`` in a RELATIVE path is a user subpackage, so
	``myapp/apps/foo.py`` returns None (caller falls back to the top segment).
	"""
	if not (norm.startswith("apps/") or norm.startswith("/")):
		return None
	# Absolute bench path: the real bench apps dir even when an ancestor directory is also
	# called 'apps' or the app has an ``apps`` package.
	tail = cut_at_bench_apps(norm)
	if tail is None:
		return None
	first = tail.split("/", 1)[0]
	return first or None


def _extract_app_segment(norm: str) -> str | None:
	"""Return the app name from a normalized filename, or None.

	Handles bench-relative (``apps/<app>/…``), pyinstrument short form
	(``<app>/…``) and absolute paths with or without ``apps/``. Returns the
	segment after the boundary-anchored ``apps/`` when present, else the first
	path segment; None when the path has no non-slash segment.
	"""
	if not norm:
		return None
	app = _last_app_segment(norm)
	if app:
		return app
	# v0.7.x: strip any leading slashes so absolute paths without
	# ``apps/`` (e.g. ``/Users/.../foo.py`` test fixtures) still
	# produce a non-empty segment instead of falling through to
	# ``_OTHER_APP_LABEL``. The first non-slash segment is a
	# reasonable best-effort app label; if the segment ends up
	# being a meaningless prefix (``Users``, ``tmp``), the row
	# still buckets under that label rather than disappearing
	# from the rendered Findings section.
	stripped = norm.lstrip("/")
	first = stripped.split("/", 1)[0]
	return first or None


def installed_apps_allowlist() -> frozenset[str] | None:
	"""The site's installed Frappe apps as a ground-truth allowlist for
	exclusion-mode classification, or None when frappe isn't importable (off-bench
	unit tests), in which case callers fall back to the hardcoded third-party
	heuristic. Never raises. Lets a real site classify application-vs-library from
	ground truth (an installed app named like a library, e.g. ``redis``, is the
	user's code; a real library that isn't installed is not)."""
	try:
		import frappe
		apps = frappe.get_installed_apps()
		return frozenset(apps) if apps else None
	except Exception:
		return None


def is_framework_callsite(
	filename: str | None,
	tracked_apps: tuple[str, ...] | None = None,
	installed_apps: frozenset[str] | None = None,
) -> bool:
	"""True if ``filename`` lives inside framework or third-party code
	that the application developer can't practically patch.

	Two modes:
	- Inclusion (``tracked_apps`` non-empty): framework UNLESS the callsite's app
	  is one of the tracked apps.
	- Exclusion (default): uses ``installed_apps`` as ground truth (an installed,
	  non-framework app is the developer's own code; everything else is
	  library/framework). When ``installed_apps`` is None (off-bench), falls back
	  to the built-in ``FRAMEWORK_APPS`` set plus a hardcoded third-party heuristic.

	Matching is on the resolved app ROOT (the ``apps/<app>/`` segment or top path
	segment), never a mid-path substring. Callers resolve ``tracked_apps`` and
	``installed_apps`` once and thread them in.
	"""
	if not filename:
		return False
	norm = filename.replace("\\", "/")

	# venv / system packages are always un-patchable library code checked in BOTH
	# modes (a vendored lib under a tracked app's own .venv is not that app's code,
	# so inclusion mode must not report it as an actionable user finding).
	if "site-packages/" in norm or "dist-packages/" in norm:
		return True

	# Server Scripts are the developer's own optimizable code and live in the
	# database, not in any app so they stay actionable in BOTH modes (and must
	# never be caught by the installed-apps allowlist below, whose set has no entry
	# for the synthetic ``<serverscript>`` filename).
	if norm.startswith("<serverscript") or norm.startswith("<server-script"):
		return False

	if tracked_apps:
		# Inclusion mode: framework UNLESS the app is in the allowlist.
		app = _extract_app_segment(norm)
		if app and app in tracked_apps:
			return False
		return True

	# Exclusion mode (default). Resolve the app ROOT (the boundary-anchored
	# ``apps/<app>/`` segment when present, else the top path segment) never a
	# mid-path substring, so a user submodule named like a framework app or library
	# (``mybiz/mybiz/crm/…``, ``myapp/myapp/requests/…``) is not misread.
	user_app = _last_app_segment(norm)
	app_root = user_app or norm.lstrip("/").split("/", 1)[0]

	# Framework / stock apps (frappe, erpnext, …) are never actionable, even though
	# they're installed so this check precedes the installed-apps allowlist.
	if app_root in FRAMEWORK_APPS:
		return True

	# Ground truth beats name-guessing: when the site's installed-apps allowlist is
	# available, an app root that IS an installed Frappe app is application code
	# (actionable) including an app deliberately named like a library (``redis``,
	# ``requests``). Anything else a real third-party library, an out-of-bench
	# checkout, a stray absolute/Windows path the developer can't patch → framework.
	if installed_apps:
		return app_root not in installed_apps

	# Off-bench fallback (frappe unavailable, e.g. pure-Python unit tests): the
	# hardcoded heuristic. A real ``apps/<app>/`` path whose app isn't a framework
	# app is the user's code; a known third-party lib name as the app root is
	# library; an out-of-bench absolute path matches a known lib as any segment.
	if user_app is not None:  # a real apps/<app>/ app, already known non-framework
		return False
	if app_root in _THIRD_PARTY_LIB_NAMES:
		return True
	if norm.startswith("/") and "/apps/" not in norm:
		return any(seg in _THIRD_PARTY_LIB_NAMES for seg in norm.split("/"))
	return False


def is_framework_callsite_str(
	callsite: str | None,
	tracked_apps: tuple[str, ...] | None = None,
	installed_apps: frozenset[str] | None = None,
) -> bool:
	"""``is_framework_callsite`` for the ``'filename:lineno'`` string form.

	A missing/empty callsite counts as framework (unattributable to the user's app).
	"""
	if not callsite:
		return True
	# The line number is always the trailing ':N' segment strip it to
	# recover the filename for the path classifier. Recorder stacks use
	# forward slashes, so a Windows drive-letter ':' isn't a concern.
	filename = callsite.rsplit(":", 1)[0] if ":" in callsite else callsite
	return is_framework_callsite(filename, tracked_apps, installed_apps)


# Recorder stacks are ``<app>/...``; absolute paths carry ``apps/<app>/`` or ``site-packages/``.
_OPTIMUS_PATH_RE = re.compile(r"^optimus/|(?:^|/)apps/optimus/|/(?:site|dist)-packages/optimus/")
_FRAPPE_PATH_RE = re.compile(r"(?:^|/)frappe/")


def is_optimus_path(filename: str | None) -> bool:
	"""True if ``filename`` is inside the Optimus app, not a user app's ``optimus/`` folder.

	This reads the filename TEXT of a recorded stack frame, which may come from another machine
	or an older session, so it cannot resolve real paths. Live code is checked the other way, by
	``optimus.line_profile.picker.is_optimus_code_file`` (realpath against the installed package).
	The two stay separate on purpose: change one rule, check the other."""
	if not isinstance(filename, str) or not filename:
		return False
	return bool(_OPTIMUS_PATH_RE.search(filename.replace("\\", "/")))


def is_frappe_path(filename: str | None) -> bool:
	"""True if ``filename`` is inside the Frappe app (matched on a path boundary)."""
	if not isinstance(filename, str) or not filename:
		return False
	return bool(_FRAPPE_PATH_RE.search(filename.replace("\\", "/")))


def _frame_filename(frame) -> str:
	"""A frame's filename with forward slashes, or "" for a malformed frame (not a dict, or a
	missing or non-string filename), so one bad frame is skipped instead of failing the walk."""
	if not isinstance(frame, dict):
		return ""
	filename = frame.get("filename")
	return filename.replace("\\", "/") if isinstance(filename, str) else ""


# The Error Log hook's module. It reads the stored AI key on every Error Log
# insert, inside the user's ``frappe.log_error``: a query whose innermost
# non-Frappe frames are Optimus's and include this one is Optimus's own. The
# suffix comes from the module itself (it imports only the standard library),
# so a rename cannot leave this match behind.
_ERROR_LOG_HOOK_FRAME = HOOK_FRAME_SUFFIX


def _is_error_log_hook_frame(filename: str) -> bool:
	return filename.endswith(_ERROR_LOG_HOOK_FRAME)


def is_error_log_hook_query(stack: list | None) -> bool:
	"""True when a SQL call is the Error Log hook's own stored-key read: walking innermost
	to outermost, the hook's frame comes before any user frame. Narrower than
	``is_profiler_own_query``, which also counts every other Optimus frame as own."""
	if not stack:
		return False
	for frame in reversed(stack):
		filename = _frame_filename(frame)
		if not filename:
			continue
		if is_optimus_path(filename):
			if _is_error_log_hook_frame(filename):
				return True
			continue
		if is_frappe_path(filename):
			continue
		return False
	return False


# Optimus wrappers that only call one Frappe function, keyed by (file suffix, function): the Frappe
# functions each may wrap, or ANY_FRAPPE_FRAME for a target Frappe decorates. A query below such a
# frame is the caller's. Register a new monkey-patch here, or in tests/test_pass_through_registry.py SITES.
ANY_FRAPPE_FRAME = "*"
_OPTIMUS_PASS_THROUGH: dict[tuple[str, str], frozenset[str]] = {
	("optimus/capture.py", "wrapped"): frozenset({ANY_FRAPPE_FRAME}),
	("optimus/__init__.py", "_profiler_enqueue"): frozenset({"enqueue"}),
	("optimus/managed.py", "before_insert"): frozenset({"before_insert"}),
}


def _pass_through_targets(filename: str, function) -> frozenset[str] | None:
	"""The Frappe functions a pass-through wrapper frame wraps, or None for any other frame."""
	if not isinstance(function, str):
		return None
	for (suffix, name), targets in _OPTIMUS_PASS_THROUGH.items():
		if function == name and (filename == suffix or filename.endswith("/" + suffix)):
			return targets
	return None


# Optimus handlers that Frappe or the recorder calls from inside a user's own code (a save, a read,
# a permission check) and that issue SQL: the queries below them are Optimus's own although a developer's
# frame sits outside. Keyed like the pass-through table. Register a new such hook in hooks.py here, or
# in tests/test_hook_entry_registry.py EXCLUDED with a reason.
_OPTIMUS_HOOK_ENTRY_POINTS: frozenset[tuple[str, str]] = frozenset({
	("optimus/managed.py", "protect_file"),
	("optimus/managed.py", "protect_child"),
	("optimus/permissions.py", "file_has_permission"),
	(HOOK_FRAME_SUFFIX, "mask_error_log"),  # from the module itself, so a rename cannot leave it behind
	("optimus/install.py", "on_user_role_change"),
	("optimus/__init__.py", "_profiler_register"),
})


def _is_site_frame(filename: str, suffix: str) -> bool:
	return filename == suffix or filename.endswith("/" + suffix)


def _is_hook_entry_point(filename: str, function) -> bool:
	"""True for a frame of a registered hook entry point (``_OPTIMUS_HOOK_ENTRY_POINTS``)."""
	if not isinstance(function, str):
		return False
	return any(function == name and _is_site_frame(filename, suffix) for suffix, name in _OPTIMUS_HOOK_ENTRY_POINTS)


def _is_known_own_entry(frame: dict, filename: str) -> bool:
	"""True when an Optimus frame is a known place where Optimus code runs inside a user's flow: the
	Error Log hook, a registered hook entry point, or a registered pass-through wrapper."""
	function = frame.get("function")
	return (
		_is_error_log_hook_frame(filename)
		or _is_hook_entry_point(filename, function)
		or _pass_through_targets(filename, function) is not None
	)


def own_query_deciding_frame(frames) -> dict | None:
	"""The Optimus frame that makes a call Optimus's own, or None when the call is not its own.
	``frames`` runs innermost first and is read lazily so the walk ends at the deciding frame.
	A malformed frame (see ``_frame_filename``) is skipped."""
	inside = None  # function name of the Frappe frame just inside ("" when unnamed), else None
	for frame in frames:
		filename = _frame_filename(frame)
		if not filename:
			continue
		function = frame.get("function")
		if is_optimus_path(filename):
			targets = _pass_through_targets(filename, function)
			if _is_error_log_hook_frame(filename) or targets is None or inside is None:
				return frame
			if ANY_FRAPPE_FRAME not in targets and inside not in targets:
				return frame
			inside = None
			continue
		if not is_frappe_path(filename):
			return None
		inside = function if isinstance(function, str) else ""
	return None


def own_query_innermost_first(frames) -> bool:
	"""``is_profiler_own_query`` over an iterable of frames, innermost first."""
	return own_query_deciding_frame(frames) is not None


class KeptStack(list):
	"""A SQL call's stack that ``strip_own_calls`` judged suspicious and kept as the user's. Every later
	reader of the call (the analyzers, the per-action table, ``walk_callsite``) sees it as not Optimus's
	own, so the rule is not run again without the app lists. The mark lives in memory only: a recording
	loaded again is judged again."""


def is_profiler_own_query(stack: list | None) -> bool:
	"""True if a SQL call is Optimus's own work. ``stack`` is outermost-first; walk it
	innermost to outermost:
	- a ``frappe/`` frame: keep walking.
	- a pass-through wrapper frame (``_OPTIMUS_PASS_THROUGH``) right outside the Frappe
	  function it wraps: keep walking, the query is the caller's.
	- any other ``optimus/`` frame, the Error Log hook included: own.
	- any other frame: the user's.
	A stack with no deciding frame (only Frappe and pass-through frames) is not own.
	A stack that cannot be walked innermost first, any malformed frame in it, and a ``KeptStack``
	are not own. ``strip_own_calls`` adds the fail-safe check for a developer's code outside.
	"""
	return own_query_frame(stack) is not None


def _innermost_first(stack) -> list | None:
	"""``stack`` (outermost first) as a list read innermost first, or None when it cannot be walked."""
	if not stack or isinstance(stack, (str, bytes, dict, KeptStack)):
		return None
	try:
		return list(reversed(stack))
	except TypeError:
		return None


def own_query_frame(stack: list | None) -> dict | None:
	"""The Optimus frame that makes ``stack`` (outermost first) Optimus's own, else None."""
	frames = _innermost_first(stack)
	return None if frames is None else own_query_deciding_frame(frames)


# Known benign false positive: a developer's custom analyzer (the ``optimus_analyzers`` hook) that calls an
# Optimus helper issuing SQL is kept and logged at ERROR as noise. It loses no data.
def _developer_code_outside(frames: list, deciding, tracked_apps, installed_apps) -> bool:
	"""True when, walking outward from ``deciding`` (innermost-first ``frames``), a developer-app frame
	comes before any known place Optimus runs inside a user's flow (``_is_known_own_entry``). Optimus
	and Frappe frames are skipped, and so is any other framework or library frame."""
	started = False
	for frame in frames:
		if not started:
			started = frame is deciding
			if not started:
				continue
		filename = _frame_filename(frame)
		if not filename:
			continue
		if is_optimus_path(filename):
			if _is_known_own_entry(frame, filename):
				return False
			continue
		if is_frappe_path(filename):
			continue
		if not is_framework_callsite(filename, tracked_apps, installed_apps):
			return True
	return False


def own_query_verdict_innermost_first(
	frames: list,
	tracked_apps: tuple[str, ...] | None = None,
	installed_apps: frozenset[str] | None = None,
) -> tuple[dict | None, bool]:
	"""``(deciding Optimus frame or None, suspicious)`` for ``frames`` read innermost first.

	A call is suspicious when the rule marks it Optimus's own but the deciding frame is not a known
	place Optimus runs inside a user's flow and a developer's code is outside it: a genuine own issuer
	(a job, the capture and analyze code) has only framework frames outside, so this is more likely a
	wrapper forwarding the user's query that is missing from ``_OPTIMUS_PASS_THROUGH``. Callers keep a
	suspicious call. Without app lists no developer frame can be told apart, so nothing is suspicious."""
	deciding = own_query_deciding_frame(frames)
	if deciding is None:
		return None, False
	if not (tracked_apps or installed_apps):
		return deciding, False
	return deciding, _developer_code_outside(frames, deciding, tracked_apps, installed_apps)


def own_query_verdict(
	stack: list | None,
	tracked_apps: tuple[str, ...] | None = None,
	installed_apps: frozenset[str] | None = None,
) -> tuple[dict | None, bool]:
	"""``own_query_verdict_innermost_first`` for ``stack`` (outermost first); a stack that cannot be
	walked, and a ``KeptStack``, have no verdict."""
	frames = _innermost_first(stack)
	if frames is None:
		return None, False
	return own_query_verdict_innermost_first(frames, tracked_apps, installed_apps)


# Set on a recording by ``strip_own_calls``: how many of its calls were dropped as Optimus's own. The
# strip can run before the renderer (the analysis, the light loader), so the count rides on the recording.
# It also persists into the recordings snapshot (the analysis strips the same recording the snapshot saves,
# so the snapshot's calls are already stripped), and a refreshed report's footer note reads it from there:
# without it the note would say nothing (pinned by test_analyze_fetch).
OWN_EXCLUDED_KEY = "_optimus_own_excluded"


@dataclass
class OwnStripResult:
	"""What ``strip_own_calls`` did: the calls it dropped and the suspicious ones it kept, each with the
	Optimus frame that decided it (``dropped_frames`` and ``suspicious_frames`` line up with the calls)."""

	dropped_calls: list = field(default_factory=list)
	dropped_frames: list = field(default_factory=list)
	suspicious_calls: list = field(default_factory=list)
	suspicious_frames: list = field(default_factory=list)

	@property
	def dropped(self) -> int:
		return len(self.dropped_calls)

	@property
	def suspicious(self) -> int:
		return len(self.suspicious_calls)


def strip_own_calls(
	recording: dict,
	tracked_apps: tuple[str, ...] | None = None,
	installed_apps: frozenset[str] | None = None,
) -> OwnStripResult:
	"""Drop Optimus's own SQL calls from ``recording["calls"]`` and add their number to
	``recording[OWN_EXCLUDED_KEY]``. A suspicious call (see ``own_query_verdict``) is kept, its stack
	marked a ``KeptStack`` so no later reader hides it, and reported in the result."""
	result = OwnStripResult()
	calls = recording.get("calls")
	if not isinstance(calls, list) or not calls:
		return result
	kept = []
	for call in calls:
		frame, suspicious = own_query_verdict(
			call.get("stack") if isinstance(call, dict) else None, tracked_apps, installed_apps
		)
		if frame is None:
			kept.append(call)
		elif suspicious:
			call["stack"] = KeptStack(call["stack"])
			kept.append(call)
			result.suspicious_calls.append(call)
			result.suspicious_frames.append(frame)
		else:
			result.dropped_calls.append(call)
			result.dropped_frames.append(frame)
	if result.dropped_calls:
		recording["calls"] = kept
		recording[OWN_EXCLUDED_KEY] = recording.get(OWN_EXCLUDED_KEY, 0) + result.dropped
	return result


def strip_profiler_own_calls(
	recording: dict,
	tracked_apps: tuple[str, ...] | None = None,
	installed_apps: frozenset[str] | None = None,
) -> int:
	"""``strip_own_calls`` returning only how many calls it dropped."""
	return strip_own_calls(recording, tracked_apps, installed_apps).dropped


def walk_callsite(stack: list | None) -> dict | None:
	"""Return the deepest non-framework frame that issued a query, or None.

	The recorder builds ``stack`` outermost-to-innermost; we walk from innermost
	outward and return the first frame not inside a framework directory
	(``frappe/`` or Optimus). Returns a dict with ``filename``, ``lineno``,
	``function``. Falls back to the innermost frame when every frame is in
	``frappe/`` or a pass-through wrapper (so legitimate framework queries still
	surface), but returns None when the query is Optimus's own
	(``is_profiler_own_query``), even inside a user's flow.
	"""
	if not isinstance(stack, (list, tuple)) or not stack or is_profiler_own_query(stack):
		return None

	for frame in reversed(stack):
		filename = _frame_filename(frame)
		lineno = frame.get("lineno") if filename else None
		if not filename or lineno is None:
			continue
		# v0.5.1: substring (not startswith) matches bench and absolute
		# path shapes in addition to pyinstrument's short form. See the
		# matching fix in is_profiler_own_query for context.
		if is_optimus_path(filename) or is_frappe_path(filename):
			continue
		return frame

	# Pure frappe/* fallback: return the deepest frame so legitimate
	# framework queries (migrations, fixtures, background tasks) still
	# produce a finding.
	last = stack[-1] if isinstance(stack[-1], dict) else None
	if last and _frame_filename(last) and last.get("lineno") is not None:
		return last
	return None


def user_callsite(
	stack: list | None,
	tracked_apps: tuple[str, ...] | None = None,
	installed_apps: frozenset[str] | None = None,
) -> dict | None:
	"""Deepest frame in the developer's own code (no framework fallback), or None."""
	for frame in reversed(stack or []):
		if not isinstance(frame, dict):
			continue
		filename = frame.get("filename") or ""
		if not filename or frame.get("lineno") is None:
			continue
		if is_framework_callsite(filename, tracked_apps=tracked_apps, installed_apps=installed_apps):
			continue
		return frame
	return None


def walk_callsite_str(stack: list | None) -> str | None:
	"""String-form convenience wrapper: 'filename:lineno' or None."""
	frame = walk_callsite(stack)
	if not frame:
		return None
	return f"{frame.get('filename', '?')}:{frame.get('lineno', '?')}"


# Redundant Call findings carry technical_detail[CALLSITE_WALK_KEY] = CALLSITE_WALK_FIXED.
# The value names the order walk_callsite receives the sidecar stack in: capture records
# it innermost-first and redundant_calls reverses it to outermost-first before walking.
# A finding without this exact value was built by the older walk, which passed the
# innermost-first stack unreversed, so its callsite may be the outer hook. Stored findings
# carry the value, so it never changes.
CALLSITE_WALK_KEY = "callsite_walk"
CALLSITE_WALK_FIXED = "outermost_first"


# ---------------------------------------------------------------------------
# Filename display helper (v0.5.1)
# ---------------------------------------------------------------------------
# Used by analyzers that embed filenames in user-visible finding TITLES.
#
# Frappe's DocType Data field caps at 140 characters. Apps with deeply-
# nested module paths push titles over that limit and crash the analyze
# pipeline with CharacterLengthExceededError. A production session on
# jewellery_erpnext hit this with an N+1 title:
#
#   Same query ran 65× at jewellery_erpnext/jewellery_erpnext/jewellery_
#   erpnext/doctype/parent_manufacturing_order/parent_manufacturing_order
#   .py:503
#
# That's 144 chars just past the 140 limit. Shortening the filename to
# its last 2 path segments yields:
#
#   Same query ran 65× at parent_manufacturing_order/parent_manufacturing
#   _order.py:503
#
# ~90 chars well under the limit and still uniquely identifies the
# file for navigation. The full absolute path remains in the finding's
# technical_detail_json so the developer can jump to it directly.
#
# Analyzers should use this for TITLES only; customer_description and
# technical_detail_json can keep the full path for disambiguation.


# ---------------------------------------------------------------------------
# v0.5.3: "Projected after fix" timing heuristics
# ---------------------------------------------------------------------------
# Per-finding-type speedup factors. Applied to the CURRENT average per-query
# time to estimate what the same query would cost after the recommended
# fix. These are ceiling estimates a real fix could do better or worse,
# but they give the developer a rough sense of "is this worth my afternoon".
#
# Derivations:
#   Full Table Scan: scan O(N) → index lookup O(log N). For N=10k-10M the
#                    ratio is ~20×. Use 0.05.
#   Missing Index:   same the suggestion IS to add an index.
#   Filesort:        sort cost is O(N log N); with an index-ordered read,
#                    the sort disappears but the read cost remains. Typical
#                    observed speedup on Frappe DocTypes is ~3×. Use 0.30.
#   Temporary Table: materialization cost goes away when a covering index
#                    supports the GROUP BY / DISTINCT. ~2× speedup. Use 0.50.
#   Low Filter Ratio: the fix is selectivity, so projected_time ≈ current ×
#                    (filtered% / 100). Special-cased in explain_flags
#                    not a simple factor.
#   N+1 Query:       N queries × avg → 1 batched query ≈ 2 × avg. Computed
#                    directly in n_plus_one, not via this table.
_POST_FIX_SPEEDUP: dict[str, float] = {
	"Full Table Scan": 0.05,
	"Missing Index": 0.05,
	"Filesort": 0.30,
	"Temporary Table": 0.50,
}

# Minimum projected time per query. Even a perfect index lookup costs
# client/server round-trip + plan time, which is typically ~0.3-0.5ms on
# a warm MariaDB connection. Don't project below this floor otherwise
# the report claims "projected 0.0ms" which is nonsense.
POST_FIX_FLOOR_MS = 0.3


def project_post_fix_ms(
	finding_type: str,
	current_avg_ms: float,
	filtered_pct: float | None = None,
) -> float | None:
	"""Return the projected per-query time after applying the finding's suggested
	fix, or None if the finding type isn't one we project.

	``filtered_pct`` is used only for "Low Filter Ratio" findings (EXPLAIN's
	``filtered`` column, 0-100: the % of examined rows surviving the WHERE).
	"""
	if current_avg_ms <= 0:
		return None

	if finding_type == "Low Filter Ratio":
		if filtered_pct is None or filtered_pct <= 0:
			return None
		factor = max(0.01, filtered_pct / 100.0)
		return max(POST_FIX_FLOOR_MS, round(current_avg_ms * factor, 2))

	factor = _POST_FIX_SPEEDUP.get(finding_type)
	if factor is None:
		return None
	return max(POST_FIX_FLOOR_MS, round(current_avg_ms * factor, 2))


def percentile(values: list[float], pct: int) -> float:
	"""Linear-interpolated percentile of ``values`` (``pct`` in [0, 100]).
	Returns 0.0 for an empty list. No numpy dependency.
	"""
	if not values:
		return 0.0
	s = sorted(values)
	k = (len(s) - 1) * pct / 100.0
	f = int(k)
	c = min(f + 1, len(s) - 1)
	return s[f] + (s[c] - s[f]) * (k - f)


def short_filename(filename: str, keep_segments: int = 2) -> str:
	"""Return the last ``keep_segments`` path components of ``filename``.

	Examples::

	    short_filename("frappe/model/document.py")        → "model/document.py"
	    short_filename("/abs/apps/frappe/frappe/x.py")     → "frappe/x.py"
	    short_filename("")                                 → ""
	"""
	if not filename:
		return ""
	norm = filename.replace("\\", "/")
	parts = [p for p in norm.split("/") if p]
	if not parts:
		return ""
	if len(parts) <= keep_segments:
		return "/".join(parts)
	return "/".join(parts[-keep_segments:])


@dataclass
class AnalyzerResult:
	"""Output from a single analyzer."""

	actions: list[dict] = field(default_factory=list)
	findings: list[dict] = field(default_factory=list)
	aggregate: dict[str, Any] = field(default_factory=dict)
	warnings: list[str] = field(default_factory=list)


@dataclass
class AnalyzeContext:
	"""Shared state across the analyzer pipeline. Accumulates each analyzer's
	outputs; the orchestrator calls ``merge()`` after each analyzer.
	"""

	session_uuid: str
	docname: str

	actions: list[dict] = field(default_factory=list)
	findings: list[dict] = field(default_factory=list)
	aggregate: dict[str, Any] = field(default_factory=dict)
	warnings: list[str] = field(default_factory=list)
	# time.monotonic() value by which the whole analysis must finish; None means no limit.
	deadline: float | None = None

	def merge(self, result: AnalyzerResult) -> None:
		"""Fold an analyzer's output into the context."""
		if result.actions:
			self.actions.extend(result.actions)
		if result.findings:
			self.findings.extend(result.findings)
		if result.aggregate:
			self.aggregate.update(result.aggregate)
		if result.warnings:
			self.warnings.extend(result.warnings)


def phase2_run_display_status(run) -> str:
	"""Status to show for a Phase 2 run: Failed wins, persisted results mean Ready, else the stored status."""
	status = (getattr(run, "status", "") or "").strip()
	if status == "Failed":
		return "Failed"
	results_json = getattr(run, "results_json", None)
	# "[]" (finished, no hot lines) still counts as done; unset/empty means not persisted yet.
	if results_json not in (None, ""):
		return "Ready"
	return status or "Analyzing"
