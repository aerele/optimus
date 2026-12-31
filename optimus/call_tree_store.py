# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Read a session's call trees back, also the ones that were saved to a File.

An action row holds its tree, or a tree cut to fit with the whole one in a private File, or
(sessions analyzed before 0.12.207) only a marker that points at the File. Every reader of
``call_tree_json`` that needs the tree goes through this module. A user with write access to
the File can replace its content, so the content is not trusted.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

import frappe

from optimus import safe_call

# How much saved tree JSON one ``CallTrees`` instance reads: one render, export or run.
OVERFLOW_READ_BUDGET_BYTES = 32 * 1024 * 1024
# How deep a tree read from a File may be. The analyzer's default node cap (500) keeps a tree
# below this. The recursive readers of a tree then stay well inside Python's recursion limit.
# Python 3.10 and 3.11 cannot parse or write JSON this deep, so there the parser stops first.
MAX_TREE_DEPTH = 600
_PRIVATE_PREFIX = "/private/files/"
_NUMBER_KEYS = ("cumulative_ms", "self_ms", "hit_count")
# Sizes outside this range can overflow a sum or a ratio of times.
_MIN_NUMBER, _MAX_NUMBER = 1e-100, 1e15
_OVER_BUDGET = "read_budget_exceeded"


class _Refused(Exception):
	"""Why a saved call tree is not used: a fixed reason for the log, never its content."""


class CallTrees:
	"""The call trees of one session. Each saved file is read at most once."""

	def __init__(self, docname: str | None):
		self.docname = docname
		self._saved: dict[str, dict | None] = {}
		self._budget_left = OVERFLOW_READ_BUDGET_BYTES
		self._over_budget: set[str] = set()

	def get(self, raw: str | None, overflow_url: str | None = None) -> dict | None:
		"""The call tree of one action row, or None when there is none to use. ``raw`` is the
		row's ``call_tree_json`` and ``overflow_url`` its ``call_tree_overflow_file``."""
		tree = _parse_row(raw)
		if tree is None:
			return None
		if tree.get("_overflow"):
			return self._saved_tree(tree.get("url"))
		if tree.get("_truncated") and overflow_url:
			full = self._saved_tree(overflow_url)
			if full is not None:
				return full
		return tree

	def over_budget(self, raw: str | None) -> bool:
		"""True when ``get`` left the File of this pointer row unread because the read budget
		had run out. Nothing is known to be wrong with that File."""
		tree = _parse_row(raw)
		return bool(tree and tree.get("_overflow")) and str(tree.get("url")) in self._over_budget

	def _saved_tree(self, url) -> dict | None:
		key = str(url)
		if key not in self._saved:
			self._saved[key] = self._read(url)
		return self._saved[key]

	def _read(self, url) -> dict | None:
		"""The tree in the File at ``url``, or None with one log line. A job timeout is raised
		again and an interrupt that is not an ``Exception`` is never caught."""
		tree = problem = None
		try:
			tree = self._load(url)
		except safe_call.job_timeout_types():
			raise
		except _Refused as exc:
			problem = str(exc)
		except Exception as exc:
			problem = type(exc).__name__
		if problem == _OVER_BUDGET:
			self._over_budget.add(str(url))
		if problem:
			safe_call.log_error_line(
				f"optimus: could not read a saved call tree of session {self.docname} ({problem})",
				dedupe_key=f"optimus call tree read {self.docname} ({problem})",
			)
		return tree

	def _load(self, url) -> dict:
		from optimus.managed import SESSION

		if not self.docname or not _is_private_file_url(url):
			raise _Refused("invalid_file_reference")
		# Only this session's own private File, so a changed URL cannot reach another one.
		names = frappe.get_all(
			"File",
			filters={
				"file_url": url,
				"is_private": 1,
				"attached_to_doctype": SESSION,
				"attached_to_name": self.docname,
			},
			pluck="name",
			limit_page_length=1,
		)
		if not names:
			raise _Refused("file_not_bound_to_session")
		file_doc = frappe.get_doc("File", names[0])
		_check_size(file_doc.file_size or 0, self._budget_left)
		content = file_doc.get_content()
		if isinstance(content, str):
			content = content.encode("utf-8")
		# The row's size can be wrong, so the bytes that were read count, used or not.
		budget, self._budget_left = self._budget_left, self._budget_left - len(content)
		_check_size(len(content), budget)
		tree = _parse_json(content)
		if not isinstance(tree, dict):
			raise _Refused("not_a_json_object")
		if not _has_tree_shape(tree):
			raise _Refused("bad_tree_shape")
		_check_text(tree)
		return tree


def is_overflow_marker(raw: str | None) -> bool:
	"""True when the row only points at the File that holds its tree."""
	tree = _parse_row(raw)
	return bool(tree and tree.get("_overflow"))


def slowest_first(actions) -> list:
	"""The action rows by duration, so the read budget goes to the slowest ones."""
	return sorted(actions, key=lambda action: getattr(action, "duration_ms", None) or 0, reverse=True)


def session_trees(doc) -> tuple[list[dict], int, int]:
	"""``(trees, unreadable, over_budget)``. ``trees`` holds every call tree of the session
	with its ``root`` wrapper removed. ``unreadable`` counts the actions whose saved tree could
	not be read and ``over_budget`` those left unread because the read budget ran out."""
	reader = CallTrees(doc.name)
	actions = list(doc.actions or [])
	# Read the slowest actions first, then list the trees in the order of the actions.
	loaded = {
		id(action): reader.get(
			getattr(action, "call_tree_json", None), getattr(action, "call_tree_overflow_file", None)
		)
		for action in slowest_first(actions)
	}
	trees: list[dict] = []
	unreadable = over_budget = 0
	for action in actions:
		tree = loaded[id(action)]
		if tree is None:
			raw = getattr(action, "call_tree_json", None)
			if reader.over_budget(raw):
				over_budget += 1
			else:
				unreadable += is_overflow_marker(raw)
			continue
		if "root" in tree:
			tree = tree["root"]
		if isinstance(tree, dict):
			trees.append(tree)
	return trees, unreadable, over_budget


def _parse_json(text):
	"""``json.loads`` that does not depend on how deep the caller's stack is.

	Python 3.10 and 3.11 count the nesting of JSON against the recursion limit, two levels for
	each node of a tree. A tree that was written from a short stack can then fail to parse from
	a longer one. A new thread starts with an empty stack, so that is where it is tried again."""
	try:
		return json.loads(text)
	except RecursionError:
		with ThreadPoolExecutor(max_workers=1) as pool:
			return pool.submit(json.loads, text).result()


def _check_text(tree) -> None:
	"""Raise ``UnicodeEncodeError`` for a string anywhere in ``tree`` that does not encode as
	UTF-8. A lone surrogate would stop the report and the export. The walk is iterative, so depth
	cannot stop it."""
	stack = [tree]
	while stack:
		value = stack.pop()
		if isinstance(value, str):
			value.encode("utf-8")
		elif isinstance(value, dict):
			stack.extend(value)  # the keys
			stack.extend(value.values())
		elif isinstance(value, list):
			stack.extend(value)


def _parse_row(raw) -> dict | None:
	try:
		tree = _parse_json(raw) if raw else None
	except (TypeError, ValueError, RuntimeError):  # RecursionError is a RuntimeError
		return None
	return tree if isinstance(tree, dict) else None


def _is_private_file_url(url) -> bool:
	if not isinstance(url, str) or not url.startswith(_PRIVATE_PREFIX):
		return False
	name = url.removeprefix(_PRIVATE_PREFIX)
	return bool(name) and not any(char in name for char in ("/", "\\", "?", "#", "\0"))


def _has_tree_shape(tree: dict) -> bool:
	"""True when a File holds a tree and every node of it holds what the readers of a tree rely
	on. A bad tree is refused, not repaired. The walk is iterative, so depth cannot stop it."""
	# The top node of every saved tree has a name and a list of children. An object without
	# them would read as a tree in which the finding's function calls nothing.
	if not isinstance(tree.get("function"), str) or not isinstance(tree.get("children"), list):
		return False
	stack = [(tree, 1)]
	if "root" in tree:  # the wrapper that session_trees removes
		stack.append((tree["root"], 1))
	while stack:
		node, depth = stack.pop()
		if depth > MAX_TREE_DEPTH or not _is_node(node):
			return False
		stack.extend((child, depth + 1) for child in node.get("children") or [])
	return True


def _is_node(node) -> bool:
	if not isinstance(node, dict):
		return False
	lineno = node.get("lineno")
	return (
		isinstance(node.get("function"), str | None)
		and isinstance(node.get("filename"), str | None)
		and isinstance(node.get("children"), list | None)
		# The line number is printed in the report, so it must be a whole number.
		and (lineno is None or (type(lineno) is int and _is_number(lineno)))
		and all(node.get(key) is None or _is_number(node[key]) for key in _NUMBER_KEYS)
	)


def _is_number(value) -> bool:
	"""An int or float (not a bool) of a usable size. NaN and infinity fail the range check."""
	return type(value) in (int, float) and (value == 0 or _MIN_NUMBER <= abs(value) <= _MAX_NUMBER)


def _check_size(size: int, budget_left: int) -> None:
	from optimus.analyze import CALL_TREE_HARD_MAX_BYTES

	if size > CALL_TREE_HARD_MAX_BYTES:
		raise _Refused("file_too_large")
	if size > budget_left:
		raise _Refused(_OVER_BUDGET)
