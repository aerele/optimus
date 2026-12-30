# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Capture-time redaction patch on ``frappe.recorder.Recorder`` (installed at
``optimus/__init__.py:_patch_recorder``).

  * ``Recorder.__init__``: after the original runs, ``self.form_dict`` and
    ``self.headers`` are walked through ``redaction.redact_sensitive`` so raw
    passwords / cookies never reach ``dump()``.
  * ``Recorder.register``: ``data["query"]`` runs through
    ``redaction.redact_sql_literals`` before being appended to ``self.calls``.

The patch is idempotent (re-imports during ``bench update`` don't double-wrap)
and respects ``optimus.settings``'s ``sensitive_sql_columns`` /
``sensitive_form_keys`` extras.
"""

from __future__ import annotations

import pytest

import optimus  # noqa: F401 triggers _patch_recorder at import-time


class _StubRecorder:
	"""The Recorder shape the patch wraps, for runs without a bench."""

	def __init__(self, *args, snapshot=None, **kwargs):
		self.calls = []
		# Frappe's Recorder fills these inside __init__, so the wrapper must mask after the
		# original runs. Callers that prefill the fields themselves pass no snapshot.
		if snapshot is not None:
			self.form_dict, self.headers = snapshot

	def register(self, data):
		self.calls.append(data)


def _install_stub_recorder(monkeypatch):
	"""Put a fresh stub Recorder on frappe.recorder and wrap it with the production patch."""
	import frappe.recorder as rec

	monkeypatch.setattr(rec, "Recorder", type("Recorder", (_StubRecorder,), {}), raising=False)
	optimus._patch_recorder()
	return rec.Recorder


@pytest.fixture(autouse=True)
def _stub_recorder(monkeypatch):
	"""Patch a stub Recorder when frappe.recorder is only the conftest stub."""
	import frappe.recorder as rec

	if not hasattr(rec, "Recorder"):
		_install_stub_recorder(monkeypatch)


@pytest.fixture
def stub_recorder(monkeypatch):
	"""The wrapped stub Recorder, also on a bench.

	Frappe's real ``Recorder.__init__`` reads ``frappe.cache`` and resets ``form_dict`` and
	``headers`` from the live request, so snapshot tests on it fail without a site. The stub
	fills those fields from ``snapshot`` inside its own ``__init__``, as Frappe does, and the
	wrapper under test is the production one.
	"""
	return _install_stub_recorder(monkeypatch)


def _Recorder():
	"""Return the monkey-patched Recorder class. Skip the test if Frappe's
	recorder isn't importable (running pytest outside the bench)."""
	try:
		from frappe.recorder import Recorder

		return Recorder
	except ImportError:
		pytest.skip("frappe.recorder unavailable in this Python env")


class TestPatchInstalled:
	def test_patch_is_idempotent(self):
		"""Running _patch_recorder a second time MUST NOT double-wrap.
		Mirrors the _patch_enqueue idempotency guarantee that re-imports
		during ``bench update`` rely on."""
		Recorder = _Recorder()
		first_register = Recorder.register
		first_init = Recorder.__init__
		optimus._patch_recorder()
		assert Recorder.register is first_register
		assert Recorder.__init__ is first_init


# ---------------------------------------------------------------------------
# Recorder.register redacts sensitive SQL literals before storing the call.
# ---------------------------------------------------------------------------


class _FakeRecorderInstance:
	"""Minimal stand-in for a Recorder instance we only need a ``calls``
	list for the original ``register`` to append to."""

	def __init__(self):
		self.calls: list[dict] = []


class TestRegisterRedaction:
	def test_redacts_password_in_query(self):
		Recorder = _Recorder()
		fake = _FakeRecorderInstance()
		data = {
			"query": "UPDATE `tabUser` SET password='hunter2' WHERE name='Administrator'",
			"duration": 1.0,
			"stack": [],
		}
		# Call the patched register as an unbound method on the fake instance.
		Recorder.register(fake, data)
		assert fake.calls, "register should still forward to original (calls list grows)"
		stored_query = fake.calls[0]["query"]
		assert "hunter2" not in stored_query, f"raw password leaked: {stored_query!r}"
		assert "'<REDACTED>'" in stored_query

	def test_passes_non_sensitive_query_through(self):
		Recorder = _Recorder()
		fake = _FakeRecorderInstance()
		data = {"query": "SELECT name FROM `tabUser` WHERE enabled=1", "duration": 0.5}
		Recorder.register(fake, data)
		assert fake.calls[0]["query"] == "SELECT name FROM `tabUser` WHERE enabled=1"

	@pytest.mark.parametrize("data", [None, ["SELECT 1"], 7])
	def test_non_dict_data_passes_through_without_crash(self, data, monkeypatch):
		"""Data that is not a dict has no ``query`` to mask: the wrapper hands the very same object to
		the original ``register``, adds no crash, and logs no "SQL redaction could not run" line."""
		from optimus import safe_call

		logged = []
		monkeypatch.setattr(safe_call, "log_error_line", lambda message, **kw: logged.append(message))
		Recorder = _Recorder()
		fake = _FakeRecorderInstance()
		Recorder.register(fake, data)
		assert len(fake.calls) == 1
		assert fake.calls[0] is data
		assert logged == []


# ---------------------------------------------------------------------------
# Recorder.__init__ redacts form_dict + headers as the recorder snapshots them.
# ---------------------------------------------------------------------------
# The stub fills the snapshot fields inside __init__, as Frappe does. Calling the patched
# initializer therefore exercises the production wrapper without a Frappe request or site.


def _init_snapshot(Recorder, form_dict, headers):
	return Recorder(snapshot=(form_dict, headers))


class TestInitRedaction:
	def test_form_dict_with_sensitive_keys_redacted(self, stub_recorder):
		recorder = _init_snapshot(stub_recorder, {"password": "hunter2", "username": "alice"}, {})
		assert recorder.form_dict == {"password": "<REDACTED:password>", "username": "alice"}

	def test_headers_with_authorization_redacted(self, stub_recorder):
		recorder = _init_snapshot(stub_recorder, {}, {"Authorization": "Bearer abc.def.ghi", "User-Agent": "curl/8.1"})
		assert recorder.headers == {"Authorization": "<REDACTED:Authorization>", "User-Agent": "curl/8.1"}


# ---------------------------------------------------------------------------
# Settings-driven extras propagate into the patched paths.
# ---------------------------------------------------------------------------


class TestSettingsDrivenExtras:
	def test_extra_form_keys_take_effect(self, monkeypatch, stub_recorder):
		"""A changed setting reaches the next Recorder snapshot without a restart."""
		import types

		from optimus import settings

		cfg = types.SimpleNamespace(sensitive_form_keys=(), sensitive_sql_columns=())
		monkeypatch.setattr(settings, "get_config", lambda: cfg)
		form = {"internal_reference": "form-secret", "name": "Alice"}
		headers = {"internal_reference": "header-secret", "User-Agent": "curl/8.1"}
		before = _init_snapshot(stub_recorder, form, headers)
		assert before.form_dict == form
		assert before.headers == headers

		cfg.sensitive_form_keys = ("internal_reference",)
		after = _init_snapshot(stub_recorder, form, headers)
		assert after.form_dict == {"internal_reference": "<REDACTED:internal_reference>", "name": "Alice"}
		assert after.headers == {"internal_reference": "<REDACTED:internal_reference>", "User-Agent": "curl/8.1"}

	def test_extra_sql_columns_take_effect(self, monkeypatch):
		"""Add a custom column via OptimusConfig.sensitive_sql_columns; the
		patched register must redact it on the next call."""
		import types

		from optimus import settings as _settings

		def _fake_get_config():
			return types.SimpleNamespace(
				sensitive_form_keys=(),
				sensitive_sql_columns=("bank_account",),
			)

		monkeypatch.setattr(_settings, "get_config", _fake_get_config, raising=False)

		Recorder = _Recorder()
		fake = _FakeRecorderInstance()
		data = {"query": "SELECT * FROM acc WHERE bank_account='1234567890'", "duration": 0.1}
		Recorder.register(fake, data)
		stored = fake.calls[0]["query"]
		assert "1234567890" not in stored, f"extras-driven redaction missed: {stored!r}"
		assert "'<REDACTED>'" in stored

	def test_config_read_that_records_sql_does_not_recurse(self, monkeypatch):
		"""On a config cache miss get_config queries the DB, and the recorder registers those queries too."""
		import types

		from optimus import settings as _settings

		Recorder = _Recorder()
		fake = _FakeRecorderInstance()
		calls = []

		def _fake_get_config():
			calls.append(1)
			Recorder.register(fake, {"query": "SELECT name FROM `tabDocType`", "duration": 0.1})
			return types.SimpleNamespace(sensitive_form_keys=(), sensitive_sql_columns=("bank_account",))

		monkeypatch.setattr(_settings, "get_config", _fake_get_config, raising=False)

		Recorder.register(fake, {"query": "SELECT * FROM acc WHERE bank_account='1234567890'", "duration": 0.1})
		assert len(calls) == 1
		assert len(fake.calls) == 2
		assert "1234567890" not in fake.calls[1]["query"]
