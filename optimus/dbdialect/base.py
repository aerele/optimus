# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Database-dialect abstraction for the Optimus analysis engine.

Every dialect-specific EXPLAIN / index / plan operation lives behind the
``Dialect`` interface; analyzers consume the normalized dataclasses below
instead of raw EXPLAIN rows, so MariaDB and PostgreSQL are both supported.
``optimus.dbdialect.get_dialect()`` returns the adapter for the active
``frappe.db.db_type``. This module is dialect-neutral (no SQL); the SQL lives
in ``mariadb.py`` / ``postgres.py``.
"""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from contextlib import nullcontext
from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# Coercion helpers (shared by the adapters). Lifted from explain_flags so the
# adapters and the analyzer agree on how to read driver-variant numerics:
# certain drivers / EXPLAIN FORMAT variants return Decimal/str/None where an
# int/float is expected and a bare `>` comparison would crash.
# ---------------------------------------------------------------------------

def to_int(val) -> int:
	"""Coerce a plan numeric (MariaDB `rows`, PG `Plan Rows`) to int. Returns
	0 on any failure (None, unparseable string, unexpected type)."""
	if val is None:
		return 0
	if isinstance(val, bool):
		return int(val)
	if isinstance(val, int):
		return val
	try:
		if isinstance(val, float):
			return int(val)
		try:
			return int(val)
		except (TypeError, ValueError):
			return int(float(val))
	except (TypeError, ValueError, OverflowError):
		# OverflowError: float("inf"); ValueError: float("nan") or garbage.
		return 0


def to_float(val):
	"""Coerce a plan float (MariaDB `filtered`, PG-derived selectivity) to
	float. Returns None on failure or a non-finite value (nan/inf) so a
	threshold check can cleanly skip."""
	if val is None:
		return None
	try:
		out = float(val)
	except (TypeError, ValueError, OverflowError):
		return None
	return out if math.isfinite(out) else None


def to_int_or_none(val):
	"""Coerce an infra metric (a SHOW GLOBAL STATUS value) to int, returning
	None for an absent/unparseable value so a missing metric stays None (the
	InfraSnapshot 'absent' sentinel) rather than silently reading as 0."""
	if val is None:
		return None
	try:
		return int(val)
	except (TypeError, ValueError):
		return None


# ---------------------------------------------------------------------------
# Postgres plan nodes. Expression keys (Filter, Index Cond, Output and the like) print the
# query's literal values, so only these structural keys leave the plan.
# ---------------------------------------------------------------------------

PG_TABLE_ROWS_KEY = "Estimated Table Rows"  # added by Optimus from pg_class, not a plan key
PG_PLAN_KEYS = frozenset({
	"Node Type", "Relation Name", "Alias", "Index Name", "Scan Direction", "Parallel Aware",
	"Startup Cost", "Total Cost", "Plan Rows", "Plan Width", "filtered", PG_TABLE_ROWS_KEY,
})


def structural_plan_row(row):
	"""A Postgres plan node (a dict with ``Node Type``) cut to its structural keys; anything
	else, a MariaDB EXPLAIN row included, is returned unchanged."""
	if isinstance(row, dict) and "Node Type" in row:
		return {key: value for key, value in row.items() if key in PG_PLAN_KEYS}
	return row


# ---------------------------------------------------------------------------
# Normalized shapes the analyzers consume (dialect-blind).
# ---------------------------------------------------------------------------

@dataclass
class PlanTable:
	"""One table's access pattern, normalized across dialects. Maps to a
	MariaDB EXPLAIN row OR a Postgres plan-tree scan node."""

	table: str
	full_scan: bool = False               # MariaDB type=='ALL'; PG 'Seq Scan'
	sort_without_index: bool = False      # MariaDB 'Using filesort'; PG a 'Sort' node
	temp_used: bool = False               # MariaDB 'Using temporary'; PG HashAggregate/Materialize
	used_index: str | None = None         # MariaDB `key`; PG Index Scan 'Index Name'
	rows_examined: int = 0                # MariaDB `rows`; PG 'Plan Rows', or the table size for a Seq Scan
	selectivity_pct: float | None = None  # MariaDB `filtered`; PG-derived, else None
	rows_out: int | None = None           # PG 'Plan Rows' (rows the node returns); None on MariaDB
	raw: dict = field(default_factory=dict)  # dialect blob: report's explain detail + LLM context


@dataclass
class NormalizedPlan:
	tables: list = field(default_factory=list)   # list[PlanTable]
	ok: bool = True                              # False → EXPLAIN failed/unsupported; analyzers skip
	raw: object = None                           # full raw EXPLAIN output for the report
	reason: str = ""                             # safe, query-free explanation when declined


def prepare_explain_query(query: str) -> str:
	"""Accept one recorded statement, with at most one trailing terminator.

	EXPLAIN only prefixes the first statement in a compound query. Reject every
	remaining semicolon, including those in strings/comments, rather than guess
	at quoting rules that vary with the database's configuration. Missing these
	advisory plans is preferable to replaying a recorded write.
	"""
	query = query.strip()
	if query.endswith(";"):
		query = query[:-1].rstrip()
	if not query or ";" in query:
		raise ValueError(
			"EXPLAIN skipped: only one SQL statement is supported; semicolons inside "
			"literals or comments are also declined."
		)
	return query


@dataclass
class IndexInfo:
	name: str
	columns: list                  # ordered by sequence-in-index
	unique: bool = False
	leftmost: str | None = None    # columns[0] if any the col a b-tree accelerates a single-col filter on
	eligible: bool = True
	reason: str = ""
	usable_prefix: tuple[str, ...] = ()  # Full leading key parts before a prefix/expression part.


@dataclass
class InfraSnapshot:
	threads_connected: int | None = None
	threads_running: int | None = None
	slow_queries: int | None = None       # None on Postgres without pg_stat_statements
	max_connections: int | None = None


# ---------------------------------------------------------------------------
# The dialect interface.
# ---------------------------------------------------------------------------

class Dialect(ABC):
	"""Per-database adapter. Analyzers call these; they never see raw SQL."""

	name: str = "base"

	# Whether Frappe's own query optimizer (``recorder._optimize_query`` /
	# ``DBOptimizer``) can run on this database. That optimizer fetches table
	# stats with MariaDB-only introspection (``DESCRIBE`` / ``SHOW INDEX FROM``),
	# so on Postgres it raises a syntax error that ABORTS the whole transaction
	# (Postgres poisons the txn on any failed statement every later query then
	# fails until rollback). The index-suggestions analyzer gates on this flag so
	# it never invokes the optimizer on a dialect that can't run it. True by
	# default (MariaDB); Postgres overrides to False until a PG-native table-stats
	# provider exists.
	supports_query_optimizer: bool = True

	@abstractmethod
	def run_explain(self, query: str) -> NormalizedPlan:
		"""Run a plan-only EXPLAIN (NEVER one that executes the statement) and
		return the normalized plan. ``ok=False`` on any failure."""

	@abstractmethod
	def existing_indexes(self, table: str) -> list:
		"""``list[IndexInfo]`` for ``table`` (empty on failure / no DB)."""

	@abstractmethod
	def column_types(self, table: str) -> dict:
		"""``{column: data_type_lower}`` for ``table`` (empty on failure)."""

	@abstractmethod
	def index_ddl(self, table: str, column: str, is_text_col: bool) -> str:
		"""A single-column ADD-INDEX / CREATE INDEX statement (the operator-
		facing suggestion text)."""

	@abstractmethod
	def infra_snapshot(self) -> InfraSnapshot:
		"""Live DB connection / load counters; any field may be ``None``."""

	def statement_time_limit(self, seconds: float):
		"""Cap each statement's run time on this connection while the block runs (no-op by default)."""
		return nullcontext()

	def is_statement_timeout(self, error: Exception) -> bool:
		"""True when ``error`` came from a statement_time_limit cap."""
		return False

	# Shared, non-abstract type classification (overridable per dialect).
	def prefix_required(self, data_type: str) -> bool:
		"""True when indexing this column type needs a key-length prefix
		(MariaDB TEXT/BLOB). False on Postgres (no prefix syntax)."""
		return False

	def unindexable(self, data_type: str) -> bool:
		"""True when a plain b-tree index can't be suggested for this type
		(json / geometry and friends)."""
		return False

	def is_text_type(self, data_type: str) -> bool:
		"""True for a column the index advice treats as text: MariaDB indexes it only
		with a key-length prefix, Postgres stores the whole value in the index."""
		return self.prefix_required(data_type)
