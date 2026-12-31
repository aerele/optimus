# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""A fake File doctype behind ``call_tree_store``: rows that ``get_all`` filters by equality
and documents whose content is read from memory."""

import json
from types import SimpleNamespace

from optimus import call_tree_store, safe_call
from optimus.tests.gate_fakes import DOCNAME

URL = "/private/files/optimus_call_tree_SESS-1_action_1.json"


class FakeFiles:
	def __init__(self):
		self.rows: dict[str, dict] = {}
		self.lookups = 0
		self.reads: list[str] = []
		self.logged: list[tuple[str, str]] = []

	def add(
		self, content, url=URL, *, docname=DOCNAME, is_private=1, doctype="Optimus Session", file_size=None
	):
		"""A File row. ``content`` of None is a row whose file is gone from disk. A dict or
		list is stored as JSON."""
		if isinstance(content, (dict, list)):
			content = json.dumps(content)
		name = f"FILE-{len(self.rows) + 1}"
		self.rows[name] = {
			"file_url": url,
			"is_private": is_private,
			"attached_to_doctype": doctype,
			"attached_to_name": docname,
			"content": content,
			"file_size": len(content or "") if file_size is None else file_size,
		}
		return url

	def _get_all(self, doctype, filters=None, pluck=None, **kwargs):
		assert doctype == "File" and pluck == "name"
		self.lookups += 1
		return [name for name, row in self.rows.items() if all(row[k] == v for k, v in filters.items())]

	def _get_doc(self, doctype, name):
		assert doctype == "File"
		row = self.rows[name]

		def get_content():
			self.reads.append(name)
			if row["content"] is None:
				raise FileNotFoundError("fake: no such file")
			return row["content"]

		return SimpleNamespace(file_size=row["file_size"], get_content=get_content)

	def install(self, monkeypatch) -> "FakeFiles":
		monkeypatch.setattr(
			call_tree_store, "frappe", SimpleNamespace(get_all=self._get_all, get_doc=self._get_doc)
		)
		monkeypatch.setattr(
			safe_call,
			"log_error_line",
			lambda message, *, dedupe_key=None, **kw: self.logged.append((message, dedupe_key)),
		)
		return self


def marker(url=URL) -> str:
	"""What an action row holds when its tree was only saved to a File."""
	return json.dumps({"_overflow": True, "url": url})
