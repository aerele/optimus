# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Hook Bottleneck on real pyinstrument profiles.

pyinstrument names a method by its bare ``co_name`` (``run_method``), so doc events are told apart by
the file of the frame that called ``run_method``. The fake sources are compiled under those file names.
"""

import sys
import time
from types import SimpleNamespace

import frappe
import pytest

from optimus import settings
from optimus.analyzers import call_tree
from optimus.analyzers.base import AnalyzeContext

pyinstrument = pytest.importorskip("pyinstrument")

_BENCH = "/home/erp/bench/apps"

_DOCUMENT_SRC = """
class Document:
	def __init__(self, hook):
		self._hook = hook

	def run_method(self, method):
		return self._hook(self, method)
"""

# What Frappe 16's recorder does to Document.run_method, once per process.
_RECORDER_SRC = """
def wrap(original):
	def run_method(doc, method):
		return original(doc, method)

	return run_method
"""

_CALLER_SRC = """
def call(doc):
	return doc.run_method("validate")
"""

_HOOK_SRC = """
def validate_credit_limit(doc, method=None):
	busy(0.06)
"""

_ITEMS_SRC = """
def update_items(doc, method=None):
	rebuild_prices()
	sync_stock()


def rebuild_prices():
	busy(0.1)


def sync_stock():
	busy(0.08)
"""


def _busy(seconds):
	deadline = time.perf_counter() + seconds
	while time.perf_counter() < deadline:
		pass


def _load(source, relative_path):
	namespace = {"busy": _busy}
	exec(compile(source, f"{_BENCH}/{relative_path}", "exec"), namespace)
	return namespace


@pytest.fixture(autouse=True)
def _bench(monkeypatch):
	"""The app roots are on ``sys.path`` as on a bench, so pyinstrument shortens a frame's file to
	``frappe/model/document.py``. Only ``my_app`` frames can carry a finding, so the walker looks
	past every other caller."""
	app_roots = [f"{_BENCH}/{app}" for app in ("frappe", "my_app", "other_app", "my_frappe")]
	monkeypatch.setattr(sys, "path", app_roots + sys.path)
	monkeypatch.setattr(frappe, "conf", {}, raising=False)
	monkeypatch.setattr(settings, "get_config", lambda: SimpleNamespace(
		tracked_apps=("my_app",), slow_hot_path_pct_threshold=25.0, slow_hot_path_min_ms=20,
	))
	monkeypatch.setattr(call_tree, "installed_apps_allowlist", lambda: None)


def _findings(caller_path, hook, action_label, recorder):
	document = _load(_DOCUMENT_SRC, "frappe/frappe/model/document.py")["Document"]
	if recorder:
		wrap = _load(_RECORDER_SRC, "frappe/frappe/recorder.py")["wrap"]
		document.run_method = wrap(document.run_method)
	call = _load(_CALLER_SRC, caller_path)["call"]

	profiler = pyinstrument.Profiler(interval=0.001)
	profiler.start()
	try:
		call(document(hook))
	finally:
		profiler.stop()
	session = profiler.last_session

	context = AnalyzeContext(session_uuid="t", docname="t")
	context.actions = [{"action_label": action_label, "duration_ms": session.duration * 1000}]
	return call_tree.analyze([{"pyi_session": session, "calls": []}], context).findings


@pytest.mark.parametrize("recorder", [False, True], ids=["plain", "recorder"])
@pytest.mark.parametrize(
	"caller_path, finding_type",
	[
		("frappe/frappe/model/document.py", "Hook Bottleneck"),
		("frappe/frappe/model/naming.py", "Hook Bottleneck"),
		("frappe/frappe/model/delete_doc.py", "Hook Bottleneck"),
		("frappe/frappe/model/rename_doc.py", "Hook Bottleneck"),
		("frappe/frappe/handler.py", "Slow Hot Path"),
		("frappe/frappe/api/v2.py", "Slow Hot Path"),
		("frappe/frappe/desk/form/load.py", "Slow Hot Path"),
		("frappe/frappe/www/printview.py", "Slow Hot Path"),
		("other_app/other_app/api.py", "Slow Hot Path"),
		("my_frappe/my_frappe/model/document.py", "Slow Hot Path"),
	],
)
def test_only_frappe_document_code_makes_a_run_method_a_doc_event(caller_path, finding_type, recorder):
	hook = _load(_HOOK_SRC, "my_app/my_app/overrides/sales_invoice.py")["validate_credit_limit"]
	findings = _findings(caller_path, hook, "frappe.desk.form.save.savedocs", recorder)
	assert [f["finding_type"] for f in findings] == [finding_type], [f["title"] for f in findings]
	assert "validate_credit_limit" in findings[0]["title"]


def test_hook_bottleneck_text_names_a_doc_event_handler():
	hook = _load(_HOOK_SRC, "my_app/my_app/overrides/sales_invoice.py")["validate_credit_limit"]
	(finding,) = _findings("frappe/frappe/model/document.py", hook, "Submit Sales Invoice", False)
	assert finding["title"].startswith(
		"In Submit Sales Invoice, the doc event handler validate_credit_limit took "
	)
	assert "ran as part of a doc event" in finding["customer_description"]


@pytest.mark.parametrize("recorder", [False, True], ids=["plain", "recorder"])
def test_a_form_button_still_reports_its_slow_callees(recorder):
	update_items = _load(_ITEMS_SRC, "my_app/my_app/selling/sales_order.py")["update_items"]
	findings = _findings("frappe/frappe/handler.py", update_items, "run_doc_method:update_items", recorder)
	assert [f["finding_type"] for f in findings] == ["Slow Hot Path", "Slow Hot Path"]
	titles = " | ".join(f["title"] for f in findings)
	assert "rebuild_prices" in titles and "sync_stock" in titles
