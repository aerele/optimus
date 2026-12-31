"""Resolve generated files by their private, exact parent/field binding."""

import frappe
from frappe import _

from optimus import safe_call, sql_work
from optimus.managed import ARTIFACT_FIELDS, SESSION


def artifact_name(docname, field, url):
	"""The File row that Optimus bound to this session's field, or None."""
	if field not in ARTIFACT_FIELDS or not url:
		return None
	return frappe.db.get_value(
		"File",
		{
			"file_url": url,
			"attached_to_doctype": SESSION,
			"attached_to_name": docname,
			"attached_to_field": field,
			"is_private": 1,
		},
		"name",
	)


def artifact_file(docname, field, url):
	name = artifact_name(docname, field, url)
	return frappe.get_doc("File", name) if name else None


def read_artifact(docname, field, url):
	file = artifact_file(docname, field, url)
	if file:
		try:
			return file.get_content()
		except (FileNotFoundError, OSError):
			pass
	frappe.throw(_("The session artifact is missing. Regenerate the report or retry analysis."))


def remove_replaced(docname, replaced):
	"""Delete the files a committed save has replaced: ``{field: File name}``, read by
	``artifact_name`` under the session lock before the save.

	Call it after that commit, never before: Frappe 15 removes the bytes inside the
	transaction. Best effort, one transaction per file: a failure is logged, the file then
	stays until the session is deleted, and the caller's result stands."""
	for field, name in replaced.items():
		if name:
			safe_call.best_effort(
				lambda field=field, name=name: _remove_quietly(docname, field, name), None,
				on_error=lambda kind: safe_call.log_error_line(
					f"optimus: a replaced session file could not be deleted ({kind})"),
			)


def _remove_quietly(docname, field, name):
	"""A refusal by Frappe must not reach the user as a message about a report that was saved."""
	log = getattr(frappe.local, "message_log", None)
	before = len(log) if isinstance(log, list) else None
	done = False
	try:
		sql_work.transaction(
			lambda: _remove_if_unused(docname, field, name),
			commit=frappe.db.commit, rollback=frappe.db.rollback,
		)
		done = True
	finally:
		current = getattr(frappe.local, "message_log", None)
		if not done and before is not None and isinstance(current, list):
			del current[before:]


def _remove_if_unused(docname, field, name):
	from frappe.model.delete_doc import check_if_doc_is_dynamically_linked, check_if_doc_is_linked

	# The writers of these fields hold this lock, so the current values cannot change below.
	session = frappe.db.get_value(SESSION, docname, sorted(ARTIFACT_FIELDS), as_dict=True, for_update=True)
	file = frappe.db.get_value("File", {
		"name": name, "attached_to_doctype": SESSION, "attached_to_name": docname,
		"attached_to_field": field, "is_private": 1,
	}, ["file_url", "content_hash"], as_dict=True)
	if not session or not file:
		return
	sharing = frappe.get_all("File", filters={"file_url": file.file_url, "name": ["!=", name]},
		fields=["content_hash", "attached_to_doctype", "attached_to_name", "attached_to_field"])
	# Core keeps the bytes only for a row with the same content_hash.
	if any(row.content_hash != file.content_hash for row in sharing):
		return
	# An identical render reuses the URL: the row may go only when the new one is bound to it.
	for current, url in session.items():
		if url == file.file_url and (SESSION, docname, current) not in {
			(row.attached_to_doctype, row.attached_to_name, row.attached_to_field) for row in sharing
		}:
			return
	# delete_doc checks links after on_trash, too late for the bytes on Frappe 15.
	doc = frappe.get_doc("File", name)
	check_if_doc_is_linked(doc)
	check_if_doc_is_dynamically_linked(doc)
	frappe.delete_doc("File", name, ignore_permissions=True, delete_permanently=True)
