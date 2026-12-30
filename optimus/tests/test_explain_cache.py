# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""The EXPLAIN plans ``analyze._enrich_recordings`` reuses: one per whole query in a run, and between
runs only when the site turns the shared cache on."""

from types import SimpleNamespace

import frappe
import pytest

from optimus import analyze, safe_call, settings
from optimus.dbdialect.base import NormalizedPlan, PlanTable

_TTL_KEY = "optimus_explain_cache_ttl_seconds"
_COLUMNS = ", ".join(f"`tabGL Entry`.`column_{i:02d}`" for i in range(40))
# Same SELECT list, far over 500 characters; only the WHERE clause differs.
_BY_VOUCHER = f"SELECT {_COLUMNS} FROM `tabGL Entry` WHERE `voucher_no` = 'SINV-0001'"
_BY_REMARKS = f"SELECT {_COLUMNS} FROM `tabGL Entry` WHERE `remarks` LIKE '%refund%'"


def _scan(_query):
	return NormalizedPlan(tables=[PlanTable(table="tabGL Entry", full_scan=True, rows_examined=5_000_000)])


def _index(_query):
	return NormalizedPlan(tables=[PlanTable(table="tabGL Entry", used_index="voucher_no", rows_examined=3)])


def _failed(_query):
	return NormalizedPlan(ok=False)


def _by_where(query):
	return _scan(query) if " like " in query.lower() else _index(query)


class _Cache(dict):
	def get_value(self, key):
		return self.get(key)

	def set_value(self, key, value, **kwargs):
		self[key] = value


@pytest.fixture
def env(monkeypatch):
	"""``env.run(plan_for, *queries)`` is one analyze run against a fake dialect. The site config and
	the shared cache live across runs."""
	cache = _Cache()
	conf = {}
	explained = []
	monkeypatch.setattr(analyze, "safe_commit", lambda: None)
	monkeypatch.setattr(analyze, "is_query_type", lambda q, _types: q.lstrip().upper().startswith("SELECT"))
	monkeypatch.setattr(analyze, "mark_duplicates", lambda recording: None)
	monkeypatch.setattr(frappe, "conf", conf, raising=False)
	monkeypatch.setattr(frappe, "cache", cache, raising=False)
	monkeypatch.setattr(settings, "get_config", lambda: SimpleNamespace(max_queries_per_recording=2000))

	def run(plan_for, *queries):
		explained.clear()

		def run_explain(query):
			explained.append(query)
			return plan_for(query)

		monkeypatch.setattr(analyze, "get_dialect", lambda: SimpleNamespace(run_explain=run_explain))
		calls = [{"query": q, "duration": 1.0} for q in queries]
		analyze._enrich_recordings([{"calls": calls}])
		return [call["explain_result"] for call in calls]

	return SimpleNamespace(run=run, cache=cache, conf=conf, explained=explained)


def _full_scan(result):
	return result[0]["full_scan"]


def test_queries_that_share_a_long_prefix_keep_their_own_plan(env):
	by_voucher, by_remarks = env.run(_by_where, _BY_VOUCHER, _BY_REMARKS)
	assert not _full_scan(by_voucher) and _full_scan(by_remarks)


def test_the_shared_cache_keeps_queries_with_a_long_common_prefix_apart(env):
	env.conf[_TTL_KEY] = 60
	env.run(_by_where, _BY_VOUCHER)
	(by_remarks,) = env.run(_by_where, _BY_REMARKS)
	assert _full_scan(by_remarks)
	assert len(env.cache) == 2


def test_names_that_differ_only_in_case_keep_their_own_plan(env):
	# Postgres quoted names are case-sensitive: these read two different columns.
	env.run(_scan, 'SELECT name FROM "tabX" WHERE "Status" = 1', 'SELECT name FROM "tabX" WHERE "status" = 1')
	assert len(env.explained) == 2


def test_queries_that_differ_only_in_whitespace_share_one_explain(env):
	env.run(_scan, "SELECT name FROM `tabX` WHERE a = 1", "SELECT  name\nFROM `tabX`   WHERE a = 1")
	assert len(env.explained) == 1


def test_a_query_with_a_lone_surrogate_still_gets_its_plan(env):
	(result,) = env.run(_scan, "SELECT name FROM `tabX` WHERE a = '\udcff'")
	assert _full_scan(result)


def test_the_shared_cache_is_off_by_default(env):
	query = "SELECT name FROM `tabGL Entry` WHERE voucher_no = 'SINV-0001'"
	(before,) = env.run(_scan, query)
	assert _full_scan(before) and env.cache == {}

	# The developer adds the suggested index and records the flow again.
	(after,) = env.run(_index, query)
	assert not _full_scan(after), "the report still shows the plan from before the index"


def test_a_failed_explain_is_not_reused_by_a_later_run_but_a_good_one_is(env):
	env.conf[_TTL_KEY] = "60"  # bench set-config without -p stores a string
	query = "SELECT name FROM `tabGL Entry` WHERE remarks = 'x'"
	(failed,) = env.run(_failed, query)
	assert failed == [] and env.cache == {}

	(good,) = env.run(_scan, query)
	assert env.explained and _full_scan(good)

	(reused,) = env.run(_index, query)
	assert not env.explained and _full_scan(reused)


def test_a_failed_explain_is_not_retried_in_the_same_run(env):
	query = "SELECT name FROM `tabGL Entry` WHERE remarks = 'x'"
	assert env.run(_failed, query, query) == [[], []]
	assert len(env.explained) == 1


def test_a_ttl_that_is_not_a_number_leaves_the_shared_cache_off_and_is_logged_once(env, monkeypatch):
	lines = []
	monkeypatch.setattr(safe_call, "_RECENT_LINES", {})
	monkeypatch.setattr(frappe, "logger", lambda name=None: SimpleNamespace(error=lines.append), raising=False)
	env.conf[_TTL_KEY] = "1h"
	query = "SELECT name FROM `tabGL Entry` WHERE remarks = 'x'"

	env.run(_scan, query)
	env.run(_scan, query)

	assert env.explained and set(env.cache) == set()
	assert lines == [f"optimus: the site config value of {_TTL_KEY} is not a number; the default is used"]
