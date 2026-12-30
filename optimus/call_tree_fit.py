# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Fit an oversized call tree into the size an action row stores inline.

The report shows Python frames only, so they are the last thing to go: first long SQL text is
cut, then the SQL leaves go, then the coldest Python frames of the whole tree.
"""

from __future__ import annotations

import json

SQL_TEXT_MAX_CHARS = 200


def fit_call_tree(tree: dict, max_chars: int) -> tuple[str, int, int]:
	"""``(json, Python frames captured, Python frames kept)``, the JSON shorter than
	``max_chars``. ``tree`` is changed in place."""
	_cut_sql_text(tree)
	out = json.dumps(tree)
	if len(out) < max_chars:
		captured = len(_python_frames(tree))
		return out, captured, captured
	_drop_sql_leaves(tree)
	frames = _python_frames(tree)
	captured = kept = len(frames)
	out = json.dumps(tree)
	while len(out) >= max_chars and kept > 1:
		# Estimate how many fit from the size so far, always at least one fewer.
		kept = min(kept - 1, max(1, int(kept * max_chars / len(out) * 0.9)))
		pruned = _keep_hottest(tree, frames, kept)
		pruned.update(_truncated=True, _captured_frames=captured, _kept_frames=kept)
		out = json.dumps(pruned)
	return out, captured, kept


def _python_frames(tree: dict) -> list[tuple[float, dict]]:
	"""``(rank, node)`` for each Python frame, a parent before its children. The rank is the
	frame's cumulative time, never above its parent's, so the hottest N frames form a tree."""
	frames, stack = [], [(float("inf"), tree)]
	while stack:
		limit, node = stack.pop()
		rank = min(limit, float(node.get("cumulative_ms") or 0)) if frames else limit
		frames.append((rank, node))
		stack.extend((rank, c) for c in reversed(node.get("children") or []) if c.get("kind") != "sql")
	return frames


def _cut_sql_text(tree: dict) -> None:
	stack = [tree]
	while stack:
		node = stack.pop()
		stack.extend(node.get("children") or [])
		text = node.get("query_normalized")
		if text and len(text) > SQL_TEXT_MAX_CHARS:
			node["query_normalized"] = text[:SQL_TEXT_MAX_CHARS] + "..."


def _drop_sql_leaves(tree: dict) -> None:
	for _rank, node in _python_frames(tree):
		node["children"] = [c for c in node.get("children") or [] if c.get("kind") != "sql"]


def _keep_hottest(tree: dict, frames: list, keep: int) -> dict:
	"""A copy of ``tree`` with the ``keep`` hottest frames; each cut leaves one summary node."""
	hottest = sorted(frames, key=lambda f: f[0], reverse=True)[:keep]  # stable: a parent stays first
	copies = {id(node): {**node, "children": []} for _rank, node in hottest}
	for _rank, node in hottest:
		children = node.get("children") or []
		kept = [copies[id(c)] for c in children if id(c) in copies]
		omitted = [c for c in children if id(c) not in copies]
		if omitted:
			omitted_ms = sum(c.get("cumulative_ms") or 0 for c in omitted)
			kept.append({
				"function": f"[{len(omitted)} more frames omitted]",
				"filename": "",
				"lineno": 0,
				"self_ms": omitted_ms,
				"cumulative_ms": omitted_ms,
				"kind": "python",
				"children": [],
			})
		copies[id(node)]["children"] = kept
	return copies[id(tree)]
