# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""A new report deletes the report and PDF it replaces, after the commit, and no other file."""

import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from optimus import analyze, recording_bundle, session
from optimus.tests.fixtures.ai_refresh_journal import journal as _journal_fixture  # noqa: F401
from optimus.tests.test_ai_report_refresh import report  # noqa: F401

DOC = "fake-session-doc"
SESSION = "Optimus Session"
OLD_HTML, OLD_PDF, NEW_HTML = "/private/files/old.html", "/private/files/old.pdf", "/private/files/new.html"


class Row(dict):
	__getattr__ = dict.get


class Site:
	"""File rows and blobs, with Frappe's rules: ``delete_doc`` keeps the bytes when another row has
	the same content_hash; Frappe 15 removes them in on_trash, Frappe 16 after the commit."""

	def __init__(self, journal, fake, monkeypatch, major):
		self.db, self.major = journal.db, major
		self.db.rows.setdefault("File", {})
		self.blobs, self.deleted, self.after_commit = set(), [], []
		self.linked, self.fail_delete = set(), False
		self.logs = []
		fake.local.message_log = []
		self.local = fake.local
		get_doc, get_value = fake.get_doc, self.db.get_value

		def read_doc(table, name=None):
			return Row(self.files[name]) if table == "File" else get_doc(table, name)

		def read_value(*args, **kw):
			row = get_value(*args, **kw)
			return Row(row) if isinstance(row, dict) else row

		fake.get_doc, fake.get_all = read_doc, self.get_all
		fake.delete_doc = self.delete_doc
		monkeypatch.setattr(self.db, "get_value", read_value)
		self.db.commit, self.db.rollback = (lambda: None), (lambda: None)

		def transaction(operation, *, commit, rollback):
			with self.db.transaction():
				result = operation()
			while self.after_commit:
				self.after_commit.pop(0)()
			return result

		links = ModuleType("frappe.model.delete_doc")
		links.check_if_doc_is_linked = self.check_links
		links.check_if_doc_is_dynamically_linked = lambda doc: None
		monkeypatch.setitem(sys.modules, "frappe.model", ModuleType("frappe.model"))
		monkeypatch.setitem(sys.modules, "frappe.model.delete_doc", links)
		from optimus import artifacts

		monkeypatch.setattr(artifacts, "frappe", fake)
		if hasattr(artifacts, "sql_work"):
			monkeypatch.setattr(artifacts, "sql_work", SimpleNamespace(transaction=transaction))
			monkeypatch.setattr(artifacts.safe_call, "log_error_line", self.logs.append)

	def add(self, name, url, *, field="raw_report_file", content_hash=None, doc=DOC, doctype=SESSION):
		self.files[name] = {
			"name": name, "file_url": url, "content_hash": content_hash or f"hash-of-{url}", "is_private": 1,
			"attached_to_doctype": doctype, "attached_to_name": doc, "attached_to_field": field,
		}
		self.blobs.add(url)

	def get_all(self, table, *, filters, fields):
		name = filters["name"][1]
		return [Row(row) for row in self.db.rows[table].values()
			if row["name"] != name and row["file_url"] == filters["file_url"]]

	def check_links(self, doc):
		if doc["name"] in self.linked:
			self.local.message_log.append({"message": "Cannot delete"})
			raise RuntimeError("LinkExistsError")

	def delete_doc(self, table, name, *, ignore_permissions, delete_permanently):
		assert table == "File" and self.db.active
		row = self.files[name]

		def drop_bytes():
			rows = self.files.values()
			if not any(r.get("content_hash") == row["content_hash"] and r["name"] != name for r in rows):
				self.blobs.discard(row["file_url"])

		if self.fail_delete:
			self.local.message_log.append({"message": "Cannot delete"})
			raise RuntimeError("fake delete failure")
		drop_bytes() if self.major == 15 else self.after_commit.append(drop_bytes)
		del self.files[name]
		self.deleted.append(name)

	@property
	def files(self):
		return self.db.rows["File"]  # a rollback replaces the dict

	@property
	def names(self):
		return set(self.files)


@pytest.fixture(params=[15, 16])
def site(report, monkeypatch, request):  # noqa: F811
	site = Site(report.journal, report.fake, monkeypatch, request.param)
	site.add("old-html", OLD_HTML)
	site.add("old-pdf", OLD_PDF, field="raw_report_pdf_file")
	site.render = lambda: report.mod.render_report(DOC)
	site.report = report
	return site


def test_new_report_deletes_the_report_and_pdf_it_replaces(site):
	assert site.render()["regenerated"]
	assert site.names == {"created-file"}
	assert not site.blobs & {OLD_HTML, OLD_PDF}
	assert site.db.rows[SESSION][DOC]["raw_report_file"] == NEW_HTML


def test_files_that_were_not_the_replaced_value_stay(site):
	site.add("user-file", "/private/files/notes.pdf", field=None)
	site.add("older-report", "/private/files/older.html")
	site.add("other-session", "/private/files/other.html", doc="another-session")
	site.render()
	assert {"user-file", "older-report", "other-session"} <= site.names
	assert set(site.deleted) == {"old-html", "old-pdf"}


@pytest.mark.parametrize("change", [
	{"attached_to_field": None}, {"attached_to_name": "another-session"}, {"attached_to_doctype": "Note"},
])
def test_a_value_bound_to_something_else_is_not_deleted(site, change):
	site.files["old-html"].update(change)
	site.render()
	assert "old-html" in site.names and OLD_HTML in site.blobs


def test_a_file_bound_elsewhere_after_the_save_is_not_deleted(site, monkeypatch):
	from optimus import artifacts

	remove = artifacts._remove_if_unused

	def rebound(docname, field, name):
		site.files["old-html"]["attached_to_field"] = None
		remove(docname, field, name)

	monkeypatch.setattr(artifacts, "_remove_if_unused", rebound)
	site.render()
	assert "old-html" in site.names and OLD_HTML in site.blobs


def test_shared_bytes_stay_for_the_other_document(site):
	site.add("note-copy", OLD_HTML, doc="NOTE-1", doctype="Note", field="attachment")
	site.render()
	assert "old-html" not in site.names and "note-copy" in site.names
	assert OLD_HTML in site.blobs


@pytest.mark.parametrize("other_hash", ["different", ""])
def test_a_shared_url_that_core_would_not_protect_blocks_the_delete(site, other_hash):
	site.add("note-copy", OLD_HTML, doc="NOTE-1", doctype="Note", field="attachment")
	site.files["note-copy"]["content_hash"] = other_hash
	site.render()
	assert "old-html" in site.names and OLD_HTML in site.blobs


def test_identical_render_keeps_the_bytes_and_one_row(site):
	site.files["old-html"]["file_url"] = NEW_HTML
	site.files["old-html"]["content_hash"] = "same"
	site.blobs.add(NEW_HTML)
	site.db.rows[SESSION][DOC]["raw_report_file"] = NEW_HTML
	get_doc = site.report.fake.get_doc

	def with_hash(table, name=None):
		doc = get_doc(table, name)
		if isinstance(table, dict):
			doc["content_hash"] = "same"
		return doc

	site.report.fake.get_doc = with_hash
	site.render()
	assert site.names == {"created-file"} and NEW_HTML in site.blobs


def test_a_file_that_is_the_current_value_is_never_deleted(site):
	from optimus import artifacts

	artifacts.remove_replaced(DOC, {"raw_report_file": "old-html", "raw_report_pdf_file": "old-pdf"})
	assert site.names == {"old-html", "old-pdf"} and {OLD_HTML, OLD_PDF} <= site.blobs


def test_failed_save_deletes_nothing(site):
	site.report.state.fail_insert = True
	with pytest.raises(RuntimeError):
		site.render()
	assert site.names == {"old-html", "old-pdf"} and {OLD_HTML, OLD_PDF} <= site.blobs


def test_linked_file_stays_with_its_bytes(site):
	site.linked.add("old-html")
	assert site.render()["regenerated"]
	assert site.names == {"created-file", "old-html"} and OLD_HTML in site.blobs


def test_delete_failure_keeps_the_new_report_and_shows_no_message(site):
	site.fail_delete = True
	site.local.message_log.append({"message": "earlier"})
	assert site.render()["regenerated"]
	assert site.db.rows[SESSION][DOC]["raw_report_file"] == NEW_HTML
	assert site.names == {"created-file", "old-html", "old-pdf"}
	assert site.local.message_log == [{"message": "earlier"}]
	assert len(site.logs) == 2


def test_two_cleanups_of_one_file_are_harmless(site):
	from optimus import artifacts

	site.render()
	artifacts.remove_replaced(DOC, {"raw_report_file": "old-html", "raw_report_pdf_file": "old-pdf"})
	assert site.names == {"created-file"} and not site.logs


def test_new_recordings_snapshot_deletes_the_one_it_replaces(site, monkeypatch):
	old, new = "/private/files/old.json.gz", "/private/files/new.json.gz"
	site.add("old-snapshot", old, field="recordings_file")
	parent = site.db.rows[SESSION][DOC]
	parent["recordings_file"] = old
	rec = {"uuid": "r", "calls": []}
	commits = []
	db = SimpleNamespace(get_value=site.db.get_value,
		set_value=lambda table, name, field, value: site.db.rows[table][name].update({field: value}))
	monkeypatch.setattr(analyze, "frappe", SimpleNamespace(db=db, cache=SimpleNamespace(
		hget=lambda key, uuid: rec if key == analyze.RECORDER_REQUEST_HASH else None, get_value=lambda key: None)))
	monkeypatch.setattr(session, "get_session_meta", lambda uuid: {})
	monkeypatch.setattr(analyze, "_load_recordings_bundle", lambda doc: None)
	monkeypatch.setattr(recording_bundle, "encode_snapshot", lambda obj: (b"payload", False))

	def save(**kw):
		site.add("new-snapshot", new, field="recordings_file")
		return new

	def commit():
		assert "old-snapshot" in site.names
		commits.append(parent["recordings_file"])

	monkeypatch.setattr(analyze, "_save_report_file", save)
	monkeypatch.setattr(analyze, "safe_commit", commit)
	analyze._persist_recordings_file(DOC, "s", ["r"])
	assert commits == [new]
	assert "new-snapshot" in site.names and "old-snapshot" not in site.names
	assert new in site.blobs and old not in site.blobs


SCRIPT = r"""
const vm = require("node:vm"), fs = require("node:fs");
const used = [], buttons = {};
let answer;
const link = {click() { used.push(this.href); }};
const ctx = {__: (t) => t, setTimeout: () => {}, Blob: class {}, URL: {createObjectURL: () => "blob:x"},
  window: {open: () => ({})},
  document: {createElement: () => link, body: {appendChild() {}, removeChild() {}}},
  fetch: (url) => { used.push(url); return Promise.resolve({ok: true, text: () => ""}); },
  frappe: {ui: {form: {on() {}}}, realtime: {on() {}}, confirm: (text, yes) => yes(), show_alert() {},
    db: {get_value: () => answer()}}};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
ctx.render_download_buttons({is_new: () => false, add_custom_button: (label, fn) => { buttons[label] = fn; },
  doc: {name: "s", status: "Ready", raw_report_file: "/old.html"}});
(async () => {
  for (const reply of [() => Promise.resolve({message: {raw_report_file: "/new.html"}}), () => Promise.reject(new Error("offline"))]) {
    answer = reply;
    for (const label of ["Download Report", "Open Report"]) {
      buttons[label]();
      await new Promise((done) => setImmediate(done));
    }
  }
  process.stdout.write(JSON.stringify(used));
})();
"""


def test_a_form_opened_before_the_new_render_opens_the_current_report():
	node = shutil.which("node")
	if not node:
		pytest.skip("node not installed")
	source = Path(__file__).parents[1] / "optimus/doctype/optimus_session/optimus_session.js"
	result = subprocess.run([node, "-e", SCRIPT, str(source)], capture_output=True, text=True, timeout=60)
	assert result.returncode == 0, result.stderr
	assert json.loads(result.stdout) == ["/new.html", "/new.html", "/old.html", "/old.html"]
