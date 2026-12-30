# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Unit tests for the optimus.settings cached reader.

The reader is the single place analyzers and hooks resolve configuration:
threshold values, the enabled toggle, the tracked-apps allowlist. Tests pin
the precedence (DocType > site_config > default), the soft-fail behavior
(never crash a request) and the dataclass immutability that makes caching
safe.
"""

import sys
import types
from dataclasses import FrozenInstanceError

import pytest

# settings.py imports ``frappe`` lazily inside each function (see the
# NOTE at the top of optimus/settings.py), so a frappe stub
# isn't needed at module-load time. But a handful of tests below DO
# need ``frappe.cache.get_value`` to exist (so they can patch it). We
# install a per-test stub via an autouse fixture below that way the
# stub doesn't leak to other test files (was the leading source of the
# "80 failed" pollution: a module-level ``sys.modules["frappe"] = stub``
# replaced the real frappe for the entire pytest session).
from optimus import settings


@pytest.fixture(autouse=True)
def _frappe_stub(monkeypatch):
	"""Install a minimal frappe stub for the duration of each test. The
	conftest.py ``_sys_modules_fence`` would catch the swap and restore
	at teardown anyway, but monkeypatch.setitem makes the contract
	explicit and the auto-restore guaranteed."""
	stub = types.ModuleType("frappe")
	stub.cache = types.SimpleNamespace(
		get_value=lambda k, **kwargs: None,
		set_value=lambda k, v: None,
		delete_value=lambda k: None,
	)
	stub.conf = {}
	stub.db = types.SimpleNamespace(exists=lambda *a, **kw: False)
	stub.get_cached_doc = lambda *a, **kw: None
	monkeypatch.setitem(sys.modules, "frappe", stub)
	yield stub


class TestDefaults:
	def test_config_has_defaults_when_doctype_missing(self, monkeypatch):
		"""No DocType available → hardcoded defaults. This is the
		fresh-install / pre-migrate path, must not raise."""
		monkeypatch.setattr(settings, "_read_doctype_row", lambda: None)
		monkeypatch.setattr(settings, "_site_conf_fallback", lambda k: None)

		cfg = settings._resolve()
		assert cfg.enabled is True
		assert cfg.session_retention_days == 30
		assert cfg.tracked_apps == ()
		# v0.13.x: defaults seeded with every Frappe-organization-maintained
		# app (was empty pre-v0.13.x). Install hook also writes these to the
		# DocType on fresh installs. Sorted alphabetically for stability.
		assert cfg.ignored_apps == (
			"builder", "crm", "drive", "erpnext", "frappe",
			"helpdesk", "hrms", "insights", "lms", "payments", "wiki",
		)
		assert cfg.hide_framework_tables is True  # v0.6.x: default on.
		assert cfg.redundant_doc_threshold == 5
		# v0.5.2 round 4: bumped from 10 → 50 to cut 0ms "cache
		# looked up 20× from same callsite" noise that we can't
		# time (cache lookups are free individually). 50 matches
		# the High-severity boundary; anything below is too
		# ambiguous to emit at Medium.
		assert cfg.redundant_cache_threshold == 50
		assert cfg.redundant_perm_threshold == 10
		assert cfg.n_plus_one_min_occurrences == 10
		# v0.5.3: per-recording EXPLAIN / enrichment cap. Fallback
		# default is 2000 comfortable for most flows, with a clear
		# banner when truncation kicks in for heavier flows.
		assert cfg.max_queries_per_recording == 2000
		# Severity thresholds
		assert cfg.slow_query_threshold_ms == 200.0
		assert cfg.slow_hot_path_pct_threshold == 25.0
		assert cfg.slow_hot_path_min_ms == 200.0
		assert cfg.hot_line_high_pct == 50.0
		assert cfg.hot_line_high_min_ms == 100.0
		# Capture
		assert cfg.pyinstrument_sampler_interval_ms == 1.0
		assert cfg.min_action_duration_ms == 0.0
		# Line profiling
		assert cfg.phase2_max_runs_per_session == 10
		assert cfg.phase2_default_auto_expand is True
		assert cfg.auto_expand_max_depth == 10
		assert cfg.auto_expand_min_ms == 50.0
		# Skip lists default to empty tuple (immutable for caching).
		assert cfg.skip_request_paths == ()
		assert cfg.skip_users == ()

	def test_config_is_frozen(self):
		cfg = settings.OptimusConfig()
		with pytest.raises(FrozenInstanceError):
			cfg.enabled = False


class TestPrecedence:
	"""Precedence: DocType row > site_config.json > hardcoded default."""

	def test_doctype_wins_over_site_config(self, monkeypatch):
		monkeypatch.setattr(
			settings, "_read_doctype_row",
			lambda: {"redundant_doc_threshold": 7},
		)
		monkeypatch.setattr(
			settings, "_site_conf_fallback",
			lambda k: 3 if k == "redundant_doc_threshold" else None,
		)
		cfg = settings._resolve()
		assert cfg.redundant_doc_threshold == 7

	def test_site_config_wins_when_doctype_unset(self, monkeypatch):
		"""DocType returns 0 / None for the field → fall through to
		site_config. Tests the pattern of 'admin hasn't populated
		Settings but has legacy site_config overrides'."""
		monkeypatch.setattr(
			settings, "_read_doctype_row",
			lambda: {"redundant_doc_threshold": None},
		)
		monkeypatch.setattr(
			settings, "_site_conf_fallback",
			lambda k: 99 if k == "redundant_doc_threshold" else None,
		)
		cfg = settings._resolve()
		assert cfg.redundant_doc_threshold == 99

	def test_default_fallback_when_both_unset(self, monkeypatch):
		monkeypatch.setattr(
			settings, "_read_doctype_row",
			lambda: {"redundant_doc_threshold": None},
		)
		monkeypatch.setattr(settings, "_site_conf_fallback", lambda k: None)
		cfg = settings._resolve()
		assert cfg.redundant_doc_threshold == 5  # default


class TestSoftFail:
	def test_get_config_never_raises(self, monkeypatch):
		"""No matter what _resolve raises, get_config returns defaults."""
		def boom():
			raise RuntimeError("db gone")
		monkeypatch.setattr(settings, "_resolve", boom)
		# Defeat the cache path too.
		import frappe
		monkeypatch.setattr(
			frappe.cache, "get_value",
			lambda k: None, raising=False,
		)
		cfg = settings.get_config()
		assert cfg.enabled is True  # fail-open default

	def test_is_enabled_defaults_true_on_error(self, monkeypatch):
		"""If the settings read crashes, is_enabled must return True.
		Returning False would silently disable the profiler a very
		confusing support issue ('why isn't it recording anything?')."""
		def boom():
			raise RuntimeError("cache down")
		monkeypatch.setattr(settings, "get_config", boom)
		assert settings.is_enabled() is True

	def test_get_tracked_apps_returns_empty_tuple_on_error(self, monkeypatch):
		def boom():
			raise RuntimeError("cache down")
		monkeypatch.setattr(settings, "get_config", boom)
		assert settings.get_tracked_apps() == ()


class TestTrackedApps:
	def test_tracked_apps_normalized_to_tuple(self, monkeypatch):
		"""tracked_apps must be a tuple in the dataclass so it's
		hashable / immutable. Input from the DocType is a list the
		reader must convert."""
		monkeypatch.setattr(
			settings, "_read_doctype_row",
			lambda: {"tracked_apps": ["myapp", "another"]},
		)
		monkeypatch.setattr(settings, "_site_conf_fallback", lambda k: None)
		cfg = settings._resolve()
		assert isinstance(cfg.tracked_apps, tuple)
		assert cfg.tracked_apps == ("myapp", "another")


class TestIgnoredApps:
	"""'Ignored Apps' exclusion list whose findings are dropped from the
	report. Mirrors the tracked_apps wiring."""

	def test_default_seeds_framework_apps(self):
		# v0.13.x: default seeded with every Frappe-organization-maintained
		# app so a typical custom-app operator doesn't see Frappe-org noise
		# on day one. The dataclass default + _DEFAULTS must agree (the
		# no-bench fallback path reads the dataclass; the resolve path
		# reads _DEFAULTS).
		_expected = (
			"builder", "crm", "drive", "erpnext", "frappe",
			"helpdesk", "hrms", "insights", "lms", "payments", "wiki",
		)
		assert settings.OptimusConfig().ignored_apps == _expected
		assert settings._DEFAULTS["ignored_apps"] == _expected

	def test_resolves_from_row(self, monkeypatch):
		monkeypatch.setattr(
			settings, "_read_doctype_row",
			lambda: {"ignored_apps": ["frappe", "optimus"]},
		)
		monkeypatch.setattr(settings, "_site_conf_fallback", lambda k: None)
		cfg = settings._resolve()
		assert isinstance(cfg.ignored_apps, tuple)
		assert cfg.ignored_apps == ("frappe", "optimus")

	def test_falls_through_to_defaults_when_absent_in_row(self, monkeypatch):
		# v0.13.x: when the DocType row hasn't populated ignored_apps
		# (pre-v0.6.x Single, or a row from before the install hook ran),
		# resolve falls through to the seeded defaults so the no-bench /
		# pre-migrate path matches the post-install behaviour.
		monkeypatch.setattr(settings, "_read_doctype_row", lambda: {"enabled": True})
		monkeypatch.setattr(settings, "_site_conf_fallback", lambda k: None)
		assert settings._resolve().ignored_apps == (
			"builder", "crm", "drive", "erpnext", "frappe",
			"helpdesk", "hrms", "insights", "lms", "payments", "wiki",
		)

	def test_emptied_table_ignores_no_app(self, monkeypatch):
		monkeypatch.setattr(settings, "_read_doctype_row", lambda: {"ignored_apps": ()})
		monkeypatch.setattr(settings, "_site_conf_fallback", lambda k: None)
		assert settings._resolve().ignored_apps == ()

	def test_get_ignored_apps_returns_empty_on_error(self, monkeypatch):
		def _boom():
			raise RuntimeError("no config")
		monkeypatch.setattr(settings, "get_config", _boom)
		assert settings.get_ignored_apps() == ()


class TestHideFrameworkTables:
	"""'Hide framework / internal database tables' Check (default True). When
	on, the renderer drops framework/internal tables from the 'Time spent per
	database table' section."""

	def test_default_is_true(self):
		assert settings.OptimusConfig().hide_framework_tables is True
		assert settings._DEFAULTS["hide_framework_tables"] is True

	def test_resolves_explicit_false(self, monkeypatch):
		monkeypatch.setattr(
			settings, "_read_doctype_row",
			lambda: {"hide_framework_tables": False},
		)
		monkeypatch.setattr(settings, "_site_conf_fallback", lambda k: None)
		assert settings._resolve().hide_framework_tables is False

	def test_resolves_to_default_when_absent_in_row(self, monkeypatch):
		# Pre-v0.6.x Single (field doesn't exist yet) → defaults to True.
		monkeypatch.setattr(settings, "_read_doctype_row", lambda: {"enabled": True})
		monkeypatch.setattr(settings, "_site_conf_fallback", lambda k: None)
		assert settings._resolve().hide_framework_tables is True


class TestLargeDurationThresholdResolution:
	"""The "Render durations in seconds above (ms)" field, resolved end-to-end.

	These drive the REAL ``_read_doctype_row`` coercion + ``_resolve`` (via a
	stubbed Single doc), not a hand-built OptimusConfig. That is the path a stored
	0 used to be silently coerced to 1000 on: ``_read_doctype_row`` mapped 0 → None
	and ``_float`` then returned the default, so the feature's advertised "set it
	to 0 to keep milliseconds" switch did nothing. Tests that build the config
	directly can't see that, which is why it slipped through.
	"""

	def _use_single(self, stub, fields):
		"""Point the frappe stub at a Single doc carrying ``fields``."""
		stub.db = types.SimpleNamespace(exists=lambda *a, **kw: True)
		stub.get_doc = lambda *a, **kw: dict(fields)

	def test_stored_zero_disables_rollover_end_to_end(self, _frappe_stub, monkeypatch):
		self._use_single(
			_frappe_stub,
			{"config_profile": "Custom", "large_duration_threshold_ms": 0},
		)
		monkeypatch.setattr(settings, "_site_conf_fallback", lambda k: None)
		assert settings._resolve().large_duration_threshold_ms == 0.0

	def test_stored_value_is_honoured(self, _frappe_stub, monkeypatch):
		self._use_single(
			_frappe_stub,
			{"config_profile": "Custom", "large_duration_threshold_ms": 500},
		)
		monkeypatch.setattr(settings, "_site_conf_fallback", lambda k: None)
		assert settings._resolve().large_duration_threshold_ms == 500.0

	def test_missing_value_falls_through_to_default(self, _frappe_stub, monkeypatch):
		# Field genuinely absent (fresh Single) → 1000 default, rollover on.
		self._use_single(_frappe_stub, {"config_profile": "Custom"})
		monkeypatch.setattr(settings, "_site_conf_fallback", lambda k: None)
		assert settings._resolve().large_duration_threshold_ms == 1000.0

	def test_named_profile_overrides_stored_zero(self, _frappe_stub, monkeypatch):
		# Under a named profile the preset wins, so a stray 0 in the field is
		# ignored (Recommended → 1000). Only "Custom" reads the stored field.
		self._use_single(
			_frappe_stub,
			{"config_profile": "Recommended", "large_duration_threshold_ms": 0},
		)
		monkeypatch.setattr(settings, "_site_conf_fallback", lambda k: None)
		assert settings._resolve().large_duration_threshold_ms == 1000.0


class TestDisplayThresholdMs:
	"""``display_threshold_ms`` is the single accessor boot and the AI-fix context
	read the seconds-rollover threshold through, so the "unreadable → 1000"
	fallback lives in exactly one place instead of being re-implemented per caller.
	"""

	def test_preserves_zero(self, monkeypatch):
		monkeypatch.setattr(
			settings, "get_config",
			lambda: types.SimpleNamespace(large_duration_threshold_ms=0.0),
		)
		assert settings.display_threshold_ms() == 0.0

	def test_fails_open_to_default_on_read_error(self, monkeypatch):
		def boom():
			raise RuntimeError("cache down")

		monkeypatch.setattr(settings, "get_config", boom)
		assert settings.display_threshold_ms() == 1000.0


class TestOptFloatCoercion:
	"""_opt_float coerces the stored large_duration_threshold_ms without ever
	raising, so a blank/whitespace/non-numeric value falls through to the default
	instead of throwing ValueError out of _read_doctype_row and crash-resetting the
	WHOLE config (tracked apps, AI settings, profile, retention) on every read."""

	def test_missing_and_blank_become_none(self):
		assert settings._opt_float(None) is None
		assert settings._opt_float("") is None

	def test_whitespace_and_non_numeric_become_none_not_raise(self):
		# These are the cases the old ``not in (None, "")`` guard let through to a
		# bare float(), which raised and reset the config.
		assert settings._opt_float(" ") is None
		assert settings._opt_float("abc") is None

	def test_explicit_zero_is_preserved(self):
		# 0 disables the seconds rollover, so it must survive as 0.0, not None.
		assert settings._opt_float("0") == 0.0
		assert settings._opt_float(0) == 0.0

	def test_numeric_values_coerce_to_float(self):
		assert settings._opt_float("500") == 500.0
		assert settings._opt_float(1000.0) == 1000.0


@pytest.mark.parametrize("value,expected", [
	(500, 500), ("500", 500), (None, 50), ("", 50), ("abc", 50), ("5.5", 50),
	(0, 50), ("0", 50), (-3, 50), ("-3", 50), (float("inf"), 50), (float("nan"), 50),
])
def test_conf_int_reads_positive_ints_and_defaults_the_rest(monkeypatch, value, expected):
	import frappe

	monkeypatch.setattr(frappe, "conf", {"some_cap": value}, raising=False)
	assert settings.conf_int("some_cap", 50) == expected


@pytest.mark.parametrize("value", [0, "0", -3, None, ""])
def test_conf_int_logs_nothing_for_a_number_it_does_not_use(monkeypatch, value):
	import frappe

	from optimus import safe_call

	lines = []
	monkeypatch.setattr(safe_call, "log_error_line", lambda *a, **k: lines.append(a))
	monkeypatch.setattr(frappe, "conf", {"some_cap": value}, raising=False)

	assert settings.conf_int("some_cap", 50) == 50 and lines == []
