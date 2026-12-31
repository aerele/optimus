# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Which Frappe ORM call ran a query, and what to use instead when it runs in a loop."""

import re

from optimus.analyzers.base import _frame_filename, is_frappe_path, is_optimus_path

_API_FILE_RE = re.compile(r"(?:^|/)frappe/(?:__init__|database/[^/]+|model/document|model/delete_doc)\.py$")
_DATABASE_FILE_RE = re.compile(r"(?:^|/)frappe/database/[^/]+\.py$")
# Decorator frames between the user's line and the call itself.
_WRAPPERS = frozenset({"wrapper", "wrapped", "inner"})

_ALIASES = {
	"get_doc_str": "get_doc",
	"get_single": "get_doc",
	"get_values": "get_value",
	"get_values_from_single": "get_value",
	"get_singles_dict": "get_single_value",
	"sql_list": "sql",
	"multisql": "sql",
}
READS = frozenset({
	"get_value", "get_single_value", "get_all", "get_list", "exists", "count",
	"get_doc", "get_last_doc", "get_cached_doc", "get_cached_value", "reload",
})
# These run a document's hooks and checks, so no single call can replace the loop.
PER_DOCUMENT = frozenset({"insert", "save", "submit", "cancel", "delete", "delete_doc"})
WRITES = PER_DOCUMENT | {"set_value", "set_single_value", "db_set", "db.delete"}
_KNOWN = READS | WRITES | {"sql"}

_WRITE_SQL_RE = re.compile(r"\s*(?:insert|update|delete|replace)\b", re.I)


def is_write_sql(sql) -> bool:
	return isinstance(sql, str) and bool(_WRITE_SQL_RE.match(sql))


def frames_below(stack, callsite) -> list:
	"""The frames the user's line ``callsite`` (a frame of ``stack``) called, outermost first."""
	if not isinstance(stack, (list, tuple)):
		return []
	for i in range(len(stack) - 1, -1, -1):
		if stack[i] is callsite:
			return list(stack[i + 1:])
	return []


def orm_call(stack, callsite) -> str | None:
	"""The ORM call made at the user's line, "sql" or "qb" for direct SQL, else None."""
	if not isinstance(stack, (list, tuple)) or not any(frame is callsite for frame in stack):
		return None
	for frame in frames_below(stack, callsite):
		filename = _frame_filename(frame)
		function = frame.get("function") if filename else None
		if not isinstance(function, str):
			return None
		if is_optimus_path(filename) or function in _WRAPPERS:
			continue
		if not is_frappe_path(filename):
			return None
		if function == "execute_query":
			return "qb"
		if not _API_FILE_RE.search(filename):
			return None
		if function == "delete" and _DATABASE_FILE_RE.search(filename):
			return "db.delete"
		name = _ALIASES.get(function, function)
		return name if name in _KNOWN else None
	return "sql"


# Work Frappe does around a list read: loading the DocType, its columns or the user's permissions.
_SETUP_FILE_RE = re.compile(r"(?:^|/)frappe/(?:model/meta|permissions)\.py$")
_SETUP_FUNCTIONS = frozenset({
	"get_controller", "import_controller", "get_table_columns", "get_db_table_columns", "is_virtual_doctype",
})
# The frames between a write call and the document's own statement. Any other frame means that the
# statement belongs to a hook, a log, an attachment or another document.
_WRITE_PATH = _WRAPPERS | {
	"insert", "save", "_save", "submit", "_submit", "cancel", "_cancel", "db_insert", "db_update", "update_single",
	"delete", "delete_doc", "delete_from_table", "db_set", "set_value", "set_single_value", "execute_query", "sql",
}
_CHILD_ROW_RE = re.compile(r"\bparent(?:field|type)\b", re.I)
_DELETE_RE = re.compile(r"\s*delete\b", re.I)
_INSERT_RE = re.compile(r"\s*insert\b", re.I)
_LOADS_DOCUMENT = frozenset({"get_doc", "get_last_doc", "get_cached_doc", "get_cached_value", "reload"})


def is_own_statement(call: str | None, stack, callsite, sql) -> bool:
	"""True if ``call`` runs ``sql`` once for each document or lookup.

	One save of a document with 40 child rows, or of a settings page with 40 fields, runs one
	statement 40 times from one line. Such a statement is not the call's own."""
	if call not in READS | WRITES or not isinstance(sql, str):
		return False
	below = frames_below(stack, callsite)
	functions = {f.get("function") for f in below if isinstance(f, dict) and isinstance(f.get("function"), str)}
	if functions & _SETUP_FUNCTIONS or any(_SETUP_FILE_RE.search(_frame_filename(frame)) for frame in below):
		return False
	if call in _LOADS_DOCUMENT:
		return "load_from_db" in functions and not _CHILD_ROW_RE.search(sql)
	if call in READS:
		return True
	if not is_write_sql(sql) or functions - _WRITE_PATH or _CHILD_ROW_RE.search(sql):
		return False
	if call == "db.delete":
		return True
	if call in ("delete", "delete_doc"):
		return "delete_from_table" in functions
	if call in ("set_value", "set_single_value", "db_set"):
		return not _INSERT_RE.match(sql)  # a settings page gets one INSERT per field
	if "update_single" in functions:
		return bool(_DELETE_RE.match(sql))
	return bool(functions & {"db_insert", "db_update"})


_LABELS = {
	"sql": "frappe.db.sql()",
	"qb": "the query builder",
	"db.delete": "frappe.db.delete()",
	**{n: f"frappe.db.{n}()" for n in ("get_value", "get_single_value", "exists", "count", "set_value", "set_single_value")},
	**{n: f"frappe.{n}()" for n in ("get_all", "get_list", "get_doc", "get_last_doc", "get_cached_doc", "get_cached_value", "delete_doc")},
	**{n: f"doc.{n}()" for n in ("reload", "db_set", "insert", "save", "submit", "cancel", "delete")},
}

_FETCH_ROWS = (
	"Collect the names first, fetch all rows with one frappe.get_all() and an \"in\" filter, "
	"and look each row up in a dict inside the loop."
)
_SET_MANY = (
	"If every row gets the same value, one frappe.db.set_value() with a filter does it. For different "
	"values, collect them and call frappe.db.bulk_update() once after the loop (Frappe 15.50 or later). It does not clear the "
	"document cache, so clear it for these records."
)
_IN_JOB = "If the user does not need the result at once, move the loop to a background job."

_ADVICE = {
	"get_value": _FETCH_ROWS,
	"get_all": "Replace the loop's calls with one frappe.get_all() and an \"in\" filter, then group the rows in a dict.",
	"get_list": (
		"Replace the loop's calls with one frappe.get_list() and an \"in\" filter, then group the rows in a "
		"dict. Keep get_list: get_all skips the user's permission checks."
	),
	"exists": "Fetch the existing names once with frappe.get_all(..., pluck=\"name\") and an \"in\" filter, and check against a set.",
	"count": "Count all groups in one query with the query builder (Count and groupby), and look the numbers up in a dict.",
	"get_doc": (
		"If the loop only reads some fields, fetch them with one frappe.get_all() and an \"in\" filter. It does "
		"not load child tables: they need one more on the child DocType. Keep frappe.get_doc() where the loop changes the document."
	),
	"get_cached_doc": f"The cache only helps from the second read of a record. {_FETCH_ROWS}",
	"get_cached_value": f"The cache only helps from the second read of a record. {_FETCH_ROWS}",
	"reload": "Reload a document only when something outside this code changed it. Otherwise remove the call.",
	"set_value": _SET_MANY,
	"set_single_value": "Keep the value in a variable and write it once after the loop.",
	"db_set": f"{_SET_MANY} Neither call runs the document's before_change and on_change hooks.",
	"db.delete": "Collect the names and use one frappe.db.delete() with an \"in\" filter.",
	"insert": (
		"Each insert runs the document's checks and hooks. If these rows do not need them, frappe.db.bulk_insert() "
		f"writes all rows at once, but your code must set each name and the default values. {_IN_JOB}"
	),
	"save": (
		"Each save runs the document's checks and hooks. If only plain fields change and these can be skipped, "
		f"frappe.db.bulk_update() writes all rows at once (Frappe 15.50 or later). It does not clear the "
		f"document cache. {_IN_JOB}"
	),
	"submit": f"Each document must run its own checks and hooks, so this loop cannot become one query. {_IN_JOB}",
	"delete_doc": (
		"Each document gets its own link checks, hooks and permission check. "
		"One frappe.db.delete() with an \"in\" filter is faster but skips all of them and leaves child rows, "
		f"attachments and links behind, so use it only for plain records. {_IN_JOB}"
	),
}
_ADVICE["get_last_doc"] = (
	"If the filters are the same each time, read it once before the loop. Otherwise fetch the rows with one "
	"frappe.get_all() and an \"in\" filter, and keep the newest row for each key."
)
_ADVICE["get_single_value"] = "Settings do not change inside the loop, so read them once before it."
_ADVICE["cancel"] = _ADVICE["submit"]
_ADVICE["delete"] = _ADVICE["delete_doc"]

_READ_ONCE = "The query is the same every time. Unless the loop changes this data, read it once before the loop."
_CACHED = {
	"get_value": " For a lookup by name, frappe.get_cached_value() also avoids the query.",
	"get_doc": " If the code only reads the document, frappe.get_cached_doc() also avoids the query.",
}
_BY_NAME_RE = re.compile(r"\bwhere\s+(?:[`\"][^`\"]+[`\"]\.)?[`\"]?name[`\"]?\s*=", re.I)
_LOCK_RE = re.compile(r"\bfor\s+update\b", re.I)


def loop_advice(call: str | None, where: str, sql: str, *, same_query: bool) -> str | None:
	"""The "How to fix" text for ``call`` repeated in a loop at ``where``, or None if unknown."""
	if call not in _LABELS:
		return None
	write = is_write_sql(sql)
	if call in PER_DOCUMENT:
		return f"The code at {where} handles one document at a time with {_LABELS[call]}. {_ADVICE[call]}"
	start = f"The code at {where} calls {_LABELS[call]} again and again. "
	if not write and _LOCK_RE.search(sql):
		return start + (
			"Each call also locks the row. If the loop needs the locks, keep them and make the loop short. "
			"Otherwise read the rows once, without the lock."
		)
	if same_query and not write and call not in ("reload", "get_last_doc"):
		return start + _READ_ONCE + (_CACHED.get(call, "") if _BY_NAME_RE.search(sql) else "")
	if call in ("sql", "qb"):
		if write:
			return start + "Collect the rows and write them with one statement after the loop."
		return start + "Fetch all rows in one query, with one frappe.get_all() and an \"in\" filter or a JOIN, and look them up in a dict."
	return start + _ADVICE[call]


REDUNDANT_DOC_HINT = (
	"Load the document once before the loop. If the code only reads it, frappe.get_cached_doc() "
	"also avoids the repeated load."
)
