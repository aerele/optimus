# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Output verification for AI fix suggestions. Pure: no frappe import, no I/O.

``verify_fix`` parses the model's Markdown answer, finds every block the report would
render as code (fences at any indent, ``~~~`` and long fences, indented code blocks,
in any section), walks that code with ``ast`` for Frappe rule violations, checks the
**Fix** diff against the source lines that were actually shown (verbatim grounding)
and returns a list of ``Violation``. ``ai_fix`` re-asks once with ``reask_message(violations)`` and then
``apply_fallback`` strips code that still breaks a rule and appends profiler notes.

Tiers (``Violation.action``):

- ``block``: the answer is wrong, unsafe or fabricated as code (ungrounded or
  no-op diffs, raw SQL or DDL, formatted SQL, dropped permission checks, eval,
  pickle / marshal loads, shell commands, switching to Administrator, manual
  commits, process-wide caches, enqueue without ``enqueue_after_commit``), breaks
  a Frappe rule a pinned semgrep rule checks (translations, whitelist type hints,
  keyword ``orderby``, Single DocType helpers, ``db_set`` in hooks, child rows
  while iterating, module or request-proxy state, an unchecked ``has_permission``),
  or has the wrong shape (headings). One re-ask lists every block rule; code that
  still breaks one is stripped (a heading problem alone never strips code).
- ``truncated``: the answer was cut off. Never re-asked; its code is stripped.
- ``advise``: a convention no pinned semgrep rule checks (a dynamic import, index
  advice led by a metadata column). Never re-asked, never strips code: the
  fallback appends one profiler note.
- ``note``: an operator note (Customize Form, a truncated prompt, removed images,
  off-domain links or echoed data tags). Never re-asked, never strips code.
"""

from __future__ import annotations

import ast
import hashlib
import html
import io
import re
import textwrap
import tokenize
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace

from optimus import ai_prompts, ai_responses
from optimus.analyzers.base import FRAPPE_METADATA_COLUMNS

FIX_HEADINGS = ("Diagnosis", "Fix", "Why it works", "Verify")

BLOCK = "block"
TRUNCATED = "truncated"
ADVISE = "advise"
NOTE = "note"

RENDER_VALIDATION_CHARS = 262_144
RENDER_VALIDATION_ANSWERS = 128
VALIDATION_LIMITED = "validation-limited"

# Every code verify_fix / ai_fix can emit, with its tier.
CODE_ACTIONS: dict[str, str] = {
	# block: re-asked once, then the code is stripped.
	"ungrounded": BLOCK,
	"no-source-diff": BLOCK,
	"no-op-diff": BLOCK,
	"raw-sql": BLOCK,
	"raw-ddl": BLOCK,
	"sql-format-injection": BLOCK,
	"ignore-permissions": BLOCK,
	"allow-guest": BLOCK,
	"permission-downgrade": BLOCK,
	"eval-exec": BLOCK,
	"unsafe-deserialize": BLOCK,
	"shell-exec": BLOCK,
	"set-user-admin": BLOCK,
	"manual-commit": BLOCK,
	"multitenant-cache": BLOCK,
	"enqueue-without-after-commit": BLOCK,
	"headings": BLOCK,
	# block since D-SEMGREP (owner, plan-check cycle 2): every code a pinned semgrep
	# rule maps to is block.
	"untranslated": BLOCK,
	"whitelist-type-hints": BLOCK,
	"qb-orderby-positional": BLOCK,
	"single-doctype-value": BLOCK,
	"modify-not-saved": BLOCK,
	"child-modify-while-iterating": BLOCK,
	"module-state": BLOCK,
	"local-state": BLOCK,
	"unchecked-permission": BLOCK,
	"unbounded-write": BLOCK,
	"unverified-safety": BLOCK,
	"permission-behavior-change": BLOCK,
	"sql-semantics-dropped": BLOCK,
	"ineffective-loop-fix": BLOCK,
	"unverified-loop-fix": BLOCK,
	# truncated: never re-asked (the rewrite would be cut off too); code stripped.
	"truncated": TRUNCATED,
	# advise: a profiler note only; never re-asked, never strips code (no pinned semgrep rule).
	"dynamic-import": ADVISE,
	"metadata-index": ADVISE,
	"loop-query": ADVISE,
	# note: an operator note; never re-asked, never strips code.
	"customize-form-index": NOTE,
	"context-truncated": NOTE,
	"markdown-image": NOTE,
	"external-link": NOTE,
	"echoed-data-tag": NOTE,
	"unverified-structure": NOTE,
}
CODES: frozenset[str] = frozenset(CODE_ACTIONS)

# A block rule about the answer's format, not its code: it triggers the re-ask and
# a rewrite must fix it to be adopted, but on its own it never strips code.
_FORMAT_ONLY = frozenset({"headings"})


@dataclass(frozen=True)
class Violation:
	code: str
	detail: str = ""
	action: str = ""  # empty = the tier registered in CODE_ACTIONS

	def __post_init__(self):
		if not self.action:
			object.__setattr__(self, "action", CODE_ACTIONS.get(self.code, BLOCK))


def _v(code: str, detail: str = "") -> Violation:
	"""Build a Violation with the tier registered for ``code``."""
	return Violation(code, detail)


# --------------------------------------------------------------- markdown parsing
# A fence at ANY indent: a list-nested fence indented 4 or more spaces still renders
# as code, so it must be checked (and stripped) like a top-level one.
_FENCE_OPEN = re.compile(r"^([ \t]*)(`{3,}|~{3,})\s*([^`\s{]*)[^`]*$")
_INDENTED = re.compile(r"^(?: {4}|\t)")


@dataclass
class Block:
	info: str
	lines: list[str]
	start: int  # line index of the opening fence (first code line of an indented block)
	end: int  # line index of the closing fence (len(lines) when unclosed; last code line of an indented block)
	closed: bool
	fenced: bool = True


def _dedent(line: str, indent: str) -> str:
	"""``line`` without up to ``len(indent)`` leading whitespace characters."""
	n = 0
	while n < len(indent) and n < len(line) and line[n] in " \t":
		n += 1
	return line[n:]


def fenced_blocks(text: str) -> list[Block]:
	"""Fences of ``` or ~~~ (3 or more) at any indent, with an info string that may
	carry attributes (```python {linenos}); the closer is the same character, at least
	as long as the opener, at any indent, with no info string. Body lines lose the
	opener's indent."""
	out: list[Block] = []
	lines = text.splitlines()
	i = 0
	while i < len(lines):
		m = _FENCE_OPEN.match(lines[i])
		if not m:
			i += 1
			continue
		indent, fence, info = m.group(1), m.group(2), (m.group(3) or "").lower()
		closer = re.compile(r"^[ \t]*" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}\s*$")
		j = i + 1
		while j < len(lines) and not closer.match(lines[j]):
			j += 1
		out.append(Block(info, [_dedent(ln, indent) for ln in lines[i + 1 : j]], i, j, j < len(lines)))
		i = j + 1
	return out


def code_blocks(text: str) -> list[Block]:
	"""Candidate code blocks, in text order: the fences above plus indented runs
	(outside any fence, a run of lines indented 4 spaces or a tab that starts the text
	or follows a blank line). The grammar only locates blocks: ``rendered_blocks``
	keeps an indented candidate only when the renderer shows it as code (a 4-space
	list continuation, for example, renders as a paragraph)."""
	fences = fenced_blocks(text)
	inside = {n for b in fences for n in range(b.start, b.end + 1)}
	lines = text.splitlines()
	out = list(fences)
	i = 0
	while i < len(lines):
		starts = (
			i not in inside and lines[i].strip() and _INDENTED.match(lines[i]) and (i == 0 or not lines[i - 1].strip())
		)
		if not starts:
			i += 1
			continue
		j = i
		while j < len(lines) and j not in inside and (not lines[j].strip() or _INDENTED.match(lines[j])):
			j += 1
		k = j
		while not lines[k - 1].strip():
			k -= 1
		body = [ln[4:] if ln.startswith("    ") else ln[1:] if ln.startswith("\t") else ln for ln in lines[i:k]]
		out.append(Block("", body, i, k - 1, True, fenced=False))
		i = j
	return sorted(out, key=lambda b: b.start)


def _rendered_code(text: str) -> list[str]:
	"""The text of every ``<pre>`` block the report renders for ``text``: PR-0c's
	``_markdown_to_safe_html`` is the reference for code a reader sees (ruling
	R-RENDERED). Imported lazily: this module stays pure."""
	from optimus.ai_code_html import rendered_code
	from optimus.renderer.finding_enrichment import _markdown_to_safe_html

	return rendered_code(_markdown_to_safe_html(text) or "")



def _line_set(lines) -> set[str]:
	return {" ".join(ln.split()) for ln in lines if ln.strip()}


def rendered_blocks(text: str) -> list[Block]:
	"""Every block the report shows as code: fenced candidates, indented candidates the
	renderer shows as ``<pre>``, and one extra block per rendered ``<pre>`` no candidate
	covers (a blockquoted fence, raw ``<pre>`` HTML, an indented run under a heading)."""
	raws = _rendered_code(text)
	pres = [_line_set(r.splitlines()) for r in raws]
	kept = [b for b in code_blocks(text) if b.fenced or any(_line_set(b.lines) <= p for p in pres if p)]
	covered = [_line_set(b.lines) for b in kept]
	extra = [
		Block("", [ln for ln in raw.splitlines() if ln.strip()], -1, -1, True, fenced=False)
		for raw, p in zip(raws, pres, strict=True)
		if p and not any(p <= c for c in covered)
	]
	return kept + extra


def _heading_re(name: str) -> re.Pattern:
	# **Fix**, **Fix**:, **Fix:** at a line start (up to 3 spaces of indent).
	return re.compile(r"^ {0,3}\*\*" + re.escape(name) + r":?\*\*", re.MULTILINE)


def heading_positions(text: str, names) -> dict[str, list[int]]:
	return {n: [m.start() for m in _heading_re(n).finditer(text)] for n in names}


def check_headings(text: str, names=FIX_HEADINGS, optional=()) -> list[Violation]:
	pos = heading_positions(text, names)
	bad = [n for n in names if n not in optional and len(pos[n]) != 1]
	bad += [n for n in optional if len(pos[n]) > 1]
	if not bad:
		order = [pos[n][0] for n in names if pos[n]]
		if order != sorted(order):
			bad.append("order")
		elif text.strip() and not text.lstrip().startswith("**" + names[0]):
			bad.append("text before " + names[0])
	return [_v("headings", ", ".join(bad))] if bad else []


def section(text: str, name: str, names) -> str:
	pos = heading_positions(text, names)
	if not pos.get(name):
		return ""
	start = pos[name][0]
	later = [p for n in names for p in pos[n] if p > start]
	return text[start : min(later) if later else len(text)]


# --------------------------------------------------------------- diff analysis
_LINENO_PREFIX = re.compile(r"^\s*(?:>>\s*)?\d+:\s?")


def _norm(s: str) -> str:
	return " ".join(_LINENO_PREFIX.sub("", s, count=1).split())


def _is_diff(b: Block) -> bool:
	if b.info in ("diff", "patch", "udiff"):
		return True
	body = [ln for ln in b.lines if ln.strip()]
	return bool(body) and all(ln[:1] in "+- @" for ln in body) and any(ln[:1] in "+-" for ln in body)


def diff_rows(b: Block) -> list[tuple[str, str]]:
	"""[(tag, code)] with tag in '+', '-', ' '. Untagged lines count as context."""
	rows = []
	for raw in b.lines:
		if raw.startswith(("+++", "---", "@@")):
			continue
		tag = raw[:1]
		if tag in "+-":
			rows.append((tag, raw[1:]))
		elif tag == " ":
			rows.append((" ", raw[1:]))
		else:
			rows.append((" ", raw))
	return rows


def check_grounding(blocks: list[Block], source_lines: list[str]) -> list[Violation]:
	src = [_norm(s) for s in source_lines]
	out: list[Violation] = []
	for b in blocks:
		if not _is_diff(b):
			continue
		rows = diff_rows(b)
		old = [c for t, c in rows if t in "- " and _norm(c) not in ("", "...", "…")]
		before = [_norm(c) for t, c in rows if t in "- " and _norm(c)]
		after = [_norm(c) for t, c in rows if t in "+ " and _norm(c)]
		if before == after:  # nothing added, removed or moved (a hoist is a move)
			out.append(_v("no-op-diff"))
		if old and not src:
			out.append(_v("no-source-diff"))
			continue
		pos, missing = 0, []
		for c in old:
			try:
				pos = src.index(_norm(c), pos) + 1
			except ValueError:
				missing.append(c.strip()[:60])
		if missing:
			out.append(_v("ungrounded", "; ".join(f"`{m}`" for m in missing[:3])))
	return out


# --------------------------------------------------------------- AST rules
_RAW_SQL = {
	"frappe.db.sql",
	"frappe.db.multisql",
	"frappe.db.sql_list",
	"frappe.db.sql_ddl",
	"frappe.local.db.sql",
	"frappe.local.db.multisql",
	"frappe.local.db.sql_list",
	"frappe.local.db.sql_ddl",
}
_CTRL_HOOKS = {"on_submit", "on_cancel", "after_insert", "on_update", "on_update_after_submit"}
_DDL_RE = re.compile(
	r"\b(?:ALTER\s+TABLE\b[^;]{0,4096}\bADD\s+(?:UNIQUE\s+)?(?:INDEX|KEY)|CREATE\s+(?:UNIQUE\s+)?INDEX)\b", re.I
)
_PERM_CALLS = ("frappe.get_list(", "has_permission(", "check_permission(", "frappe.client.get_list(")
_DESERIALIZE = {f"{module}.{method}" for module in ("pickle", "cPickle", "marshal", "dill") for method in ("load", "loads", "Unpickler")} | {"yaml.load", "yaml.load_all", "yaml.unsafe_load", "yaml.unsafe_load_all"}
_SHELL = {f"os.{method}" for method in (
	"system", "popen", "execv", "execve", "execvp", "execvpe", "execl", "execle", "execlp", "execlpe",
	"spawnl", "spawnle", "spawnlp", "spawnlpe", "spawnv", "spawnve", "spawnvp", "spawnvpe", "posix_spawn", "posix_spawnp",
)}
_DYNAMIC_IMPORT = {"__import__", "importlib.import_module"}
_SUBPROCESS_SINKS = {f"subprocess.{name}" for name in ("Popen", "run", "call", "check_call", "check_output", "getoutput", "getstatusoutput")}
_SINKS = _DESERIALIZE | _SHELL | _SUBPROCESS_SINKS | {"builtins.eval", "builtins.exec"}


def _safe_yaml_loader(node, aliases):
	loader = next((kw.value for kw in node.keywords if kw.arg == "Loader"), None)
	if loader is None and len(node.args) >= 2:
		loader = node.args[1]
	return loader is not None and aliases.name(loader) in {"yaml.SafeLoader", "yaml.CSafeLoader"}


def _dotted(n) -> str:
	parts = []
	while isinstance(n, ast.Attribute):
		parts.append(n.attr)
		n = n.value
	if isinstance(n, ast.Name):
		parts.append(n.id)
	elif isinstance(n, ast.Call):
		parts.append(_dotted(n.func) + "()")
	return ".".join(reversed(parts))


_MEMOIZERS = {"functools.lru_cache", "functools.cache", "lru_cache"}
_EMPTY_CONTAINERS = {"dict", "set", "list", "collections.defaultdict", "collections.OrderedDict", "defaultdict", "OrderedDict"}
_MUTATORS = {"setdefault", "update", "append", "add", "__setitem__"}


def _memoizer_names(tree) -> set[str]:
	"""Local names bound to ``functools.lru_cache`` or ``functools.cache`` by an import."""
	out = set()
	for n in ast.walk(tree):
		if isinstance(n, ast.ImportFrom) and n.module == "functools" and not n.level:
			out.update(a.asname or a.name for a in n.names if a.name in ("lru_cache", "cache"))
		elif isinstance(n, ast.Import):
			for a in n.names:
				if a.name == "functools":
					out.update(f"{a.asname or a.name}.{m}" for m in ("lru_cache", "cache"))
	return out


def _module_caches(tree) -> list:
	"""Top-level ``NAME = {}`` style assignments that a function in the fragment writes to."""
	empty = {}
	for st in tree.body:
		if not (isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name)):
			continue
		v = st.value
		if (isinstance(v, ast.Dict | ast.List | ast.Set) and not getattr(v, "keys", getattr(v, "elts", None))) or (
			isinstance(v, ast.Call) and _dotted(v.func) in _EMPTY_CONTAINERS and not v.keywords
			and (not v.args or (_dotted(v.func).endswith("defaultdict") and len(v.args) == 1))
		):
			empty[st.targets[0].id] = st
	written = set()
	for fn in tree.body:
		if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
			continue
		for n in ast.walk(fn):
			if isinstance(n, ast.Subscript) and isinstance(n.ctx, ast.Store) and isinstance(n.value, ast.Name):
				written.add(n.value.id)
			elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in _MUTATORS:
				if isinstance(n.func.value, ast.Name):
					written.add(n.func.value.id)
	return [st for name, st in empty.items() if name in written]


def _is_flags(n) -> bool:
	return _dotted(n).split(".")[-1] == "flags"


def _is_ignore_permissions_flag(t) -> bool:
	"""True for an assignment target that sets ``<x>.flags.ignore_permissions``."""
	if isinstance(t, ast.Tuple | ast.List):
		return any(_is_ignore_permissions_flag(e) for e in t.elts)
	if isinstance(t, ast.Attribute):
		return t.attr == "ignore_permissions" and _is_flags(t.value)
	if isinstance(t, ast.Subscript):
		return _is_flags(t.value) and isinstance(t.slice, ast.Constant) and t.slice.value == "ignore_permissions"
	return False


def _sets_ignore_permissions_flag(call: ast.Call, name: str) -> bool:
	"""True for ``setattr(x.flags, "ignore_permissions", v)`` or ``x.flags.update({"ignore_permissions": v})``."""
	if name in ("setattr", "builtins.setattr") and len(call.args) >= 2:
		key = call.args[1]
		return _is_flags(call.args[0]) and isinstance(key, ast.Constant) and key.value == "ignore_permissions"
	if isinstance(call.func, ast.Attribute) and call.func.attr == "update" and _is_flags(call.func.value):
		return any(
			isinstance(a, ast.Dict) and any(isinstance(k, ast.Constant) and k.value == "ignore_permissions" for k in a.keys)
			for a in call.args
		)
	return False


def _parse(code: str):
	"""(tree, text_parsed, line_offset) or (None, '', 0). Tries the dedented code,
	then the code wrapped in a def; a hunk ending on a block opener gets a body."""
	code = textwrap.dedent(code.replace("\t", "    "))
	# The renderer can expose its own outer wrappers as literal code in a
	# nested list. Inspect the interior without stripping arbitrary source tags.
	outer = '<pre><code class="python language-python">'
	if code.startswith(outer) and code.rstrip().endswith("</code></pre>"):
		code = code[len(outer):].rstrip()[:-len("</code></pre>")]
	code = re.sub(r"(?m)^([ \t]*)<rest unchanged>[ \t]*$", r"\1pass", code)
	try:
		tokens = [t for t in tokenize.generate_tokens(io.StringIO(code).readline)
			if t.type not in {tokenize.COMMENT, tokenize.NEWLINE, tokenize.NL, tokenize.INDENT, tokenize.DEDENT, tokenize.ENDMARKER}]
		if tokens and tokens[-1].type == tokenize.OP and tokens[-1].string == ":":
			last = tokens[-1].line
			code += "\n" + " " * (len(last) - len(last.lstrip()) + 4) + "pass"
	except (tokenize.TokenError, IndentationError, SyntaxError):
		pass
	for cand, off in ((code, 0), ("def _f():\n" + textwrap.indent(code, "    "), 1)):
		try:
			return ast.parse(cand), cand, off
		except (SyntaxError, RecursionError):
			pass
	return None, "", 0


def _code_units(blocks: list[Block], source_lines: list[str], *, with_block=False):
	"""Yield (after_rows, minus_text) per code block. after_rows = [(code, is_new)]."""
	src = {_norm(s) for s in source_lines}
	for b in blocks:
		if _is_diff(b):
			rows = diff_rows(b)
			after = [(c, t == "+") for t, c in rows if t != "-"]
			minus = {_norm(c) for t, c in rows if t == "-"}
		else:  # a non-diff block: lines verbatim from the source are context
			after = [(ln, _norm(ln) not in src) for ln in b.lines]
			minus = set()
		yield (after, minus, b) if with_block else (after, minus)


def _fragment_changes_sql(after: list[tuple[str, bool]]) -> bool:
	"""Check call spans in fragments (e.g. an orphan else) that cannot form an AST.

	Tokenization distinguishes comments/strings and handles multi-line arguments.
	Removing indentation preserves line numbers and avoids fragment indent errors.
	"""
	text = "\n".join(line.lstrip() for line, _ in after)
	aliases = set(re.findall(r"(?m)^(\w+)\s*=\s*frappe\.(?:local\.)?db\s*(?:#.*)?$", text))
	tokens = []
	try:
		for token in tokenize.generate_tokens(io.StringIO(text).readline):
			if token.type in (tokenize.NAME, tokenize.OP, tokenize.STRING, tokenize.NUMBER):
				tokens.append(token)
	except (tokenize.TokenError, IndentationError, SyntaxError):
		pass  # tokens received before an unfinished expression still cover its opener
	for i, token in enumerate(tokens):
		if token.type != tokenize.NAME:
			continue
		j, name = i + 1, token.string
		while j + 1 < len(tokens) and tokens[j].string == "." and tokens[j + 1].type == tokenize.NAME:
			name += "." + tokens[j + 1].string
			j += 2
		head, _, tail = name.rpartition(".")
		if name not in _RAW_SQL and not (head in aliases and tail in ("sql", "multisql", "sql_list", "sql_ddl")):
			continue
		if j >= len(tokens) or tokens[j].string != "(":
			continue
		depth, end = 0, len(after)
		for k in range(j, len(tokens)):
			part = tokens[k]
			if part.type == tokenize.OP:
				depth += (part.string == "(") - (part.string == ")")
				if depth == 0:
					end = part.end[0]
					break
		if any(new for _, new in after[token.start[0] - 1:end]):
			return True
	return False


def _nonliteral_tokens(text):
	try:
		return " ".join(t.string for t in tokenize.generate_tokens(io.StringIO(text).readline)
			if t.type not in {tokenize.STRING, tokenize.COMMENT})
	except (tokenize.TokenError, IndentationError, SyntaxError):
		return text


def _literal_keywords(call):
	"""Flatten literal **dicts; report computed arguments without evaluating code."""
	values, unknown = {}, False
	for keyword in call.keywords:
		if keyword.arg is not None:
			values[keyword.arg] = keyword.value
		elif isinstance(keyword.value, ast.Dict):
			for key, value in zip(keyword.value.keys, keyword.value.values, strict=True):
				if isinstance(key, ast.Constant) and isinstance(key.value, str):
					values[key.value] = value
				else:
					unknown = True
		else:
			unknown = True
	return values, unknown


def check_code(blocks: list[Block], source_lines: list[str]) -> list[Violation]:
	out: list[Violation] = []
	for after, minus, block in _code_units(blocks, source_lines, with_block=True):
		text = "\n".join(c for c, _ in after)
		new_idx = {i for i, (_, new) in enumerate(after) if new}
		if not new_idx:
			continue
		tree, parsed, off = _parse(text)
		if tree is None:
			from optimus.ai_fix_checks import View
			recovered = View(after, minus)
			if recovered.tree is not None:
				tree, parsed, off = recovered.tree, recovered.parsed, recovered.off
				out.append(_v("unverified-structure"))
		if tree is None:  # fallback: line regex over new lines only
			python_policy = re.search(
				r"\b(?:import|from|eval|exec|__import__|safe_exec|safe_eval|frappe|builtins|os|subprocess|pickle|marshal|dill|ignore_permissions|Administrator)\b", _nonliteral_tokens(text))
			if block.info not in {"sql", "bash", "sh", "shell", "json", "text"} or python_policy:
				out.append(_v("unverified-safety", "the proposed code could not be parsed"))
			if _fragment_changes_sql(after):
				out.append(_v("raw-sql", "unparseable block"))
			for i in sorted(new_idx):
				c = after[i][0]
				if _norm(c) and _norm(c) in minus:
					continue  # other rules still exempt moved lines
				if re.search(r"frappe\.db\.(?:commit|rollback)\s*\(", c):
					out.append(_v("manual-commit"))
			continue

		def introduced(node, *, include_moved=False, _off=off, _new=new_idx, _after=after, _minus=minus) -> bool:
			start = getattr(node, "lineno", 0) - 1 - _off
			end = getattr(node, "end_lineno", start + 1 + _off) - _off
			# A kept compound statement does not become new when its body changes.
			if isinstance(node, (ast.For, ast.AsyncFor, ast.While, ast.FunctionDef,
					ast.AsyncFunctionDef, ast.ClassDef)):
				end = start + 1
			return any(i in _new and (include_moved or _norm(_after[i][0]) not in _minus)
				for i in range(max(0, start), min(len(_after), end)))

		from optimus.ai_aliases import Aliases
		try:
			aliases = Aliases(tree)
		except (ValueError, RecursionError):
			out.append(_v("unverified-safety", "the code exceeds the static analysis budget"))
			continue
		if any(introduced(node, include_moved=True) for node in aliases.unsupported):
			out.append(_v("unverified-safety", "dynamic policy-sensitive imports"))
		parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
		memoizers = _memoizer_names(tree)
		for n in ast.walk(tree):
			if introduced(n, include_moved=True) and (
				aliases.dynamic(n) or isinstance(n, (ast.Name, ast.Attribute)) and aliases.ambiguous_policy(n, sinks=_SINKS)
			):
				out.append(_v("unverified-safety", "dynamic or ambiguous access to a protected API"))
			if isinstance(n, (ast.Name, ast.Attribute)) and isinstance(n.ctx, ast.Load) and introduced(n):
				identity = aliases.name(n)
				if identity in {"builtins.eval", "builtins.exec", "safe_exec", "safe_eval"}:
					out.append(_v("eval-exec", identity))
				elif identity in _SHELL or identity in _SUBPROCESS_SINKS:
					out.append(_v("shell-exec", identity))
				elif identity in _DESERIALIZE:
					# Safe YAML needs its call arguments; references alone cannot
					# prove the loader is constrained and are withheld.
					parent = parents.get(n)
					if identity not in {"yaml.load", "yaml.load_all"} or not (
						isinstance(parent, ast.Call) and parent.func is n and _safe_yaml_loader(parent, aliases)):
						out.append(_v("unsafe-deserialize", identity))
			if isinstance(n, ast.Call):
				name = aliases.call_name(n, _dotted)
				head, _, tail = name.rpartition(".")
				if (name in _MEMOIZERS or _dotted(n.func) in memoizers) and introduced(n):
					out.append(_v("multitenant-cache", name))
				if name in _RAW_SQL:
					# Moving a call is still proposed code. A retained opener does
					# not exempt new arguments; unchanged diff context stays allowed.
					if introduced(n, include_moved=True):
						a0 = n.args[0] if n.args else None
						if isinstance(a0, ast.Constant) and isinstance(a0.value, str):
							lit = a0.value
						elif isinstance(a0, ast.JoinedStr):
							lit = "".join(
								v.value for v in a0.values if isinstance(v, ast.Constant) and isinstance(v.value, str)
							)
						elif isinstance(a0, ast.Dict):  # frappe.db.multisql({"mariadb": "...", "postgres": "..."})
							lit = " ".join(
								v.value for v in a0.values if isinstance(v, ast.Constant) and isinstance(v.value, str)
							)
						else:
							lit = ""
						unsafe = (
							isinstance(a0, ast.JoinedStr)
							or (isinstance(a0, ast.BinOp) and isinstance(a0.op, (ast.Mod, ast.Add)))
							or (isinstance(a0, ast.Call) and getattr(a0.func, "attr", "") == "format")
						)
						if unsafe:
							out.append(_v("sql-format-injection", name))
						if _DDL_RE.search(lit):
							# check_prose_ddl reads source lines, so it misses a literal split over them
							out.append(_v("raw-ddl", name))
						else:
							out.append(_v("raw-sql", name))
				elif name in ("frappe.db.commit", "frappe.db.rollback") and introduced(n):
					out.append(_v("manual-commit"))
				elif name in ("frappe.enqueue", "frappe.enqueue_doc", "enqueue", "enqueue_doc") and introduced(n):
					kws, _unknown = _literal_keywords(n)
					if not (isinstance(kws.get("enqueue_after_commit"), ast.Constant)
						and kws["enqueue_after_commit"].value is True) and not (
						isinstance(kws.get("now"), ast.Constant) and kws["now"].value is True
					):
						out.append(_v("enqueue-without-after-commit", name))
				elif name in ("eval", "exec", "safe_exec", "safe_eval", "builtins.eval", "builtins.exec") and introduced(n):
					out.append(_v("eval-exec", name))
				elif name in ("frappe.db.get_value", "frappe.db.set_value") and introduced(n) and len(n.args) >= 2:
					a0, a1 = n.args[0], n.args[1]
					if (isinstance(a1, ast.Constant) and a1.value is None) or ast.dump(a0) == ast.dump(a1):
						if not (
							name.endswith("get_value") and len(n.args) > 2 and isinstance(n.args[2], (ast.List, ast.Tuple))
						):
							out.append(_v("single-doctype-value", name))
				elif tail == "orderby" and introduced(n) and len(n.args) >= 2:
					last = n.args[-1]
					if (isinstance(last, ast.Constant) and str(last.value).lower() in ("asc", "desc")) or _dotted(
						last
					).endswith((".desc", ".asc")):
						out.append(_v("qb-orderby-positional"))
				elif name in _DESERIALIZE and introduced(n) and not (name in {"yaml.load", "yaml.load_all"} and _safe_yaml_loader(n, aliases)):
					out.append(_v("unsafe-deserialize", name))
				elif (name in _SHELL or name.startswith("subprocess.")) and introduced(n):
					out.append(_v("shell-exec", name))
				elif name in _DYNAMIC_IMPORT and introduced(n):
					out.append(_v("dynamic-import", name))
				elif name == "frappe.set_user" and introduced(n):
					keywords, unknown = _literal_keywords(n)
					user = n.args[0] if n.args else keywords.get("username")
					if isinstance(user, ast.Constant) and user.value == "Administrator":
						out.append(_v("set-user-admin"))
					elif unknown or not (isinstance(user, ast.Constant) and isinstance(user.value, str)) and aliases.name(user) != "frappe.session.user":
						out.append(_v("unverified-safety", "computed user identity"))
				if introduced(n):
					keywords, unknown = _literal_keywords(n)
					value = keywords.get("ignore_permissions")
					if value is not None:
						if isinstance(value, ast.Constant):
							if value.value:
								out.append(_v("ignore-permissions"))
						else:
							out.append(_v("unverified-safety", "computed permission bypass"))
					persists = name in {"frappe.delete_doc", "frappe.rename_doc", "frappe.get_list"} or (
						isinstance(n.func, ast.Attribute) and n.func.attr in {"insert", "save", "submit", "cancel", "delete"})
					if unknown and persists:
						out.append(_v("unverified-safety", "unverified persistence arguments"))
				for k in n.keywords:
					if k.arg == "allow_guest" and isinstance(k.value, ast.Constant) and k.value.value and introduced(n):
						out.append(_v("allow-guest"))
				if (introduced(n) and isinstance(n.func, ast.Attribute) and n.func.attr in {"insert", "save", "delete"}
					and n.args):
					doc_like = isinstance(n.func.value, ast.Name) and n.func.value.id in {"doc", "self"}
					first = n.args[0]
					if isinstance(first, ast.Constant):
						# Any receiver may be a Document; a bare True there is ignore_permissions.
						if first.value is True or (doc_like and first.value):
							out.append(_v("ignore-permissions"))
					elif doc_like and n.func.attr != "delete":
						out.append(_v("unverified-safety", "computed persistence arguments"))
				if introduced(n) and _sets_ignore_permissions_flag(n, name):
					out.append(_v("ignore-permissions"))
			elif (
				isinstance(n, ast.Assign | ast.AnnAssign)
				and introduced(n)
				and any(_is_ignore_permissions_flag(t) for t in (n.targets if isinstance(n, ast.Assign) else [n.target]))
			):
				out.append(_v("ignore-permissions"))
			elif (isinstance(n, ast.Assign) and introduced(n)
				and isinstance(n.value, ast.Constant) and n.value.value == "Administrator"
				and any(aliases.name(t) == "frappe.session.user" for t in n.targets)):
				out.append(_v("set-user-admin"))
			elif isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef):
				arguments = [*n.args.posonlyargs, *n.args.args, *n.args.kwonlyargs]
				# A kept def line can gain a whitelist decorator or lose an argument
				# annotation on a later line. A body edit alone keeps the signature old.
				signature_changed = introduced(n) or any(introduced(a) for a in arguments)
				for d in n.decorator_list:
					dn = aliases.name(d.func if isinstance(d, ast.Call) else d) or _dotted(d.func if isinstance(d, ast.Call) else d)
					raw = _dotted(d.func if isinstance(d, ast.Call) else d)
					if (dn.split(".")[-1] in ("lru_cache", "cache") or raw in memoizers) and introduced(d):
						out.append(_v("multitenant-cache", dn))
					if dn == "frappe.whitelist" and (signature_changed or introduced(d)):
						untyped = [
							a.arg for a in arguments if a.arg not in ("self", "cls") and a.annotation is None
						]
						if untyped:
							out.append(_v("whitelist-type-hints", ", ".join(untyped)))
				if n.name in _CTRL_HOOKS and any(introduced(s) for s in ast.walk(n) if hasattr(s, "lineno")):
					body = ast.dump(n)
					sets = [
						s
						for s in ast.walk(n)
						if isinstance(s, ast.Assign)
						and any(
							isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == "self"
							for t in s.targets
						)
					]
					if sets and "attr='db_set'" not in body and "attr='save'" not in body:
						out.append(_v("modify-not-saved", n.name))
			elif (
				isinstance(n, ast.For)
				and _dotted(n.iter).startswith("self.")
				and any(
					isinstance(c, ast.Call)
					and _dotted(c.func) in ("self.remove", "self.append")
					and (introduced(n) or introduced(n.iter) or introduced(c))
					for c in ast.walk(n)
				)
			):
				out.append(_v("child-modify-while-iterating"))
		# Module-level state is provable only when the fragment itself shows module
		# scope (a top-level def or class next to the assignment).
		if off == 0 and any(isinstance(st, ast.FunctionDef | ast.ClassDef | ast.AsyncFunctionDef) for st in tree.body):
			for st in tree.body:
				if (
					isinstance(st, ast.Assign)
					and introduced(st)
					and _dotted(getattr(st.value, "func", st.value)).startswith(
						("frappe.get_", "frappe.db.", "frappe.cache", "frappe.qb", "frappe.local", "frappe.conf")
					)
				):
					out.append(_v("module-state", (ast.get_source_segment(parsed, st) or "")[:50]))
			for cache in _module_caches(tree):
				if introduced(cache):
					out.append(_v("multitenant-cache", cache.targets[0].id))
		# Hand-rolled state on frappe.local and overrides of the request proxies.
		for n in ast.walk(tree):
			if isinstance(n, ast.Assign | ast.AugAssign) and introduced(n):
				for t in n.targets if isinstance(n, ast.Assign) else [n.target]:
					base = t.value if isinstance(t, ast.Subscript) else t
					d = _dotted(base)
					if d.startswith("frappe.local.") or d in (
						"frappe.db",
						"frappe.qb",
						"frappe.session",
						"frappe.flags",
						"frappe.form_dict",
						"frappe.response",
					):
						out.append(_v("local-state", d))
		# Untranslated user-facing throw / msgprint.
		for n in ast.walk(tree):
			if (
				isinstance(n, ast.Call)
				and aliases.call_name(n, _dotted) in ("frappe.throw", "frappe.msgprint")
				and introduced(n)
				and n.args
				and isinstance(n.args[0], ast.Constant | ast.JoinedStr)
			):
				out.append(_v("untranslated", _dotted(n.func)))
	# Permission downgrade: a permission-bearing call in `-` lines with none after.
	for after, minus, block in _code_units(blocks, source_lines, with_block=True):
		after_code = [_strip_comment(_norm(c)) for c, _ in after]
		removed = [_strip_comment(line) for line in minus]
		after_text = " ".join(after_code)
		for p in _PERM_CALLS:
			if any(p in line for line in removed) and p not in after_text:
				out.append(_v("permission-downgrade", p.rstrip("(")))
		# Each removed check needs its own surviving check with the same arguments.
		if minus:
			before, kept = _hunk_checks(block, "+"), _hunk_checks(block, "-")
			for method, _args in sorted(before - kept):
				out.append(_v("permission-downgrade", method))
	return out


_CHECK_TOKEN = re.compile(r"\b(has_permission|check_permission)\(|[()]")


def _strip_comment(line: str) -> str:
	"""Drop a trailing ``#`` comment that sits outside string literals."""
	quote, escaped = None, False
	for i, ch in enumerate(line):
		if escaped:
			escaped = False
		elif ch == "\\":
			escaped = True
		elif quote:
			quote = None if ch == quote else quote
		elif ch in "'\"":
			quote = ch
		elif ch == "#":
			return line[:i]
	return line


def _hunk_checks(block: Block, skip: str) -> Counter:
	"""Permission checks on one side of a diff. ``skip`` is the tag of the other side."""
	hunks = [[]]
	for line in block.lines:
		if line.startswith("@@"):
			hunks.append([])
		else:
			hunks[-1].append(line)
	out = Counter()
	for lines in hunks:
		rows = diff_rows(replace(block, lines=lines))
		out += _check_calls(" ".join(_strip_comment(_norm(c)) for tag, c in rows if tag != skip))
	return out


def _check_calls(code: str) -> Counter:
	"""Count of each (method, normalised arguments) permission check call in ``code``."""
	calls, opened = [], []
	for m in _CHECK_TOKEN.finditer(code):
		if m.group() != ")":
			opened.append((m.group(1), m.end()))
		elif opened:
			method, start = opened.pop()
			if method:
				calls.append((method, start, m.start()))
	# A call cut off by the end of the hunk runs up to the next cut-off call.
	end = len(code)
	for method, start in reversed(opened):
		if method:
			calls.append((method, start, end))
			end = start
	return Counter(
		(method, "".join(code[start:stop].split()).replace('"', "'").rstrip(",")) for method, start, stop in calls
	)


# --------------------------------------------------------------- index advice
_NEG = re.compile(
	r"\b(?:not|never|avoid|don'?t|no need|already|existing|skip|covered|primary[- ]key|instead of)\b|n't\b", re.I
)
_INDEX_PHRASE = re.compile(
	r"\b(?:add|create|recommend|composite|search)\b[^.\n]{0,40}\bindex\b|\bindex\s+(?:on|for)\b", re.I
)
_TUPLE = re.compile(r"\(\s*`?([A-Za-z_]\w*)`?(?:\s*,\s*`?[A-Za-z_]\w*`?)*\s*\)")
_BACKTICK = re.compile(r"`([A-Za-z_]\w*)`")
_ADD_INDEX = re.compile(r"add_index\(\s*['\"][^'\"]+['\"]\s*,\s*[\[(]\s*['\"]([A-Za-z_]\w*)", re.I)
_DDL_COLS = re.compile(
	r"(?:ADD\s+(?:UNIQUE\s+)?(?:INDEX|KEY)|CREATE\s+(?:UNIQUE\s+)?INDEX)[^(]{0,4096}?\(\s*`?([A-Za-z_]\w*)", re.I
)
_PROP_SETTER = re.compile(
	r"make_property_setter\(\s*['\"][^'\"]+['\"]\s*,\s*['\"]([A-Za-z_]\w*)['\"]\s*,\s*['\"]search_index", re.I
)


def check_metadata_index(text: str) -> list[Violation]:
	hits: list[str] = []
	for rx in (_ADD_INDEX, _DDL_COLS, _PROP_SETTER):  # code: first column only
		hits += [m.group(1) for m in rx.finditer(text)]
	for sent in re.split(r"(?<=[.!?])\s+|\n", text):  # prose: first column of the advised index
		phrase = _INDEX_PHRASE.search(sent)
		if not phrase or _NEG.search(sent):
			continue
		m = _TUPLE.search(sent[phrase.start() :]) or _BACKTICK.search(sent[phrase.end() :])
		if m:
			hits.append(m.group(1))
	bad = sorted({h.lower() for h in hits if h.lower() in FRAPPE_METADATA_COLUMNS})
	return [_v("metadata-index", ", ".join(f"`{b}`" for b in bad))] if bad else []


_CUSTOMIZE_INDEX = re.compile(
	r"customi[sz]e\s+form\b[^.\n]{0,80}\bsearch\s+index|search\s+index\b[^.\n]{0,80}\bcustomi[sz]e\s+form", re.I
)


def check_customize_form(text: str) -> list[Violation]:
	# Frappe v16 Customize Form has no Search Index option: correct it with a note.
	return [_v("customize-form-index")] if _CUSTOMIZE_INDEX.search(text) else []


def check_prose_ddl(text: str, blocks: list[Block]) -> list[Violation]:
	# Raw DDL in any rendered code block, whatever its info string (bash, console, json,
	# a `bench mariadb -e "ALTER TABLE ..."` line, ...), or in inline code in ``text``.
	for b in blocks:
		if _DDL_RE.search("\n".join(b.lines)):
			return [_v("raw-ddl", "code block")]
	for span in re.findall(r"`([^`\n]+)`", text):
		if _DDL_RE.search(span):
			return [_v("raw-ddl", "inline code")]
	return []


# --------------------------------------------------------------- links, images, echoed tags
# Every repeat is bounded: the reply is capped only by the max_tokens a provider honours,
# and unbounded runs made unclosed "[...](" text rescan the rest of the reply from every
# "[" (quadratic). A link text, URL or title past these bounds is not a real Markdown link;
# the renderer's sanitizer still drops any image and any off-allowlist href.
_MD_LINK = re.compile(
	r"(!?)\[([^\]\n]{0,1000})\]\(\s{0,64}<?([^)\s>]{1,2048})>?(?:\s{1,64}\"[^\"\n]{0,1000}\")?\s{0,64}\)"
)
_AUTOLINK = re.compile(r"<(https?://[^>\s]{1,4096})>")
_DATA_TAG = re.compile(r"</?data-[0-9a-f]{6}\b[^>]{0,4096}>", re.I)


def _link_allowed(url: str) -> bool:
	"""Whether the report keeps this href: PR-0c's public matcher decides (its host
	allowlist), on the entity-decoded href the renderer will see. The note and the
	rendered link differ only in the safe direction: a raw-HTML anchor gets no note
	but the sanitizer drops its off-allowlist href anyway, and a link inside inline
	code gets a note although it never renders as a link. Imported lazily: this
	module stays pure."""
	from optimus.renderer.finding_enrichment import ai_link_allowed

	return ai_link_allowed(html.unescape(url))


def check_markup(text: str) -> list[Violation]:
	out: list[Violation] = []
	for m in _MD_LINK.finditer(text):
		if m.group(1):
			out.append(_v("markdown-image"))
		elif not _link_allowed(m.group(3)):
			out.append(_v("external-link", m.group(3)[:60]))
	for m in _AUTOLINK.finditer(text):
		if not _link_allowed(m.group(1)):
			out.append(_v("external-link", m.group(1)[:60]))
	if _DATA_TAG.search(text):
		out.append(_v("echoed-data-tag"))
	return out


def _neutralise_markup(text: str) -> str:
	"""Drop images and strip echoed data tags. Links stay as written: PR-0c's sanitizer
	drops an href outside its allowlist when the report renders; the note says so."""
	text = _MD_LINK.sub(lambda m: m.group(2) if m.group(1) else m.group(0), text)
	return _DATA_TAG.sub("", text)


# --------------------------------------------------------------- entry points
def _truncation(blocks: list[Block], finish_reason: str | None) -> list[Violation]:
	if (finish_reason or "").lower() in ("length", "max_tokens"):
		return [_v("truncated", "output limit")]
	if blocks and not blocks[-1].closed:
		return [_v("truncated", "unclosed code fence")]
	return []


def can_validate(text: str) -> bool:
	"""Bound AST/regex work without changing or discarding the received text.

	Long answers use literal rendering and explicit fences, so Markdown's recursive
	parser is unnecessary. Complex Markdown remains available for ordinary replies.
	"""
	if len(text) <= ai_responses.MARKDOWN_CHARS:
		return True
	if len(text) > ai_responses.VALIDATION_CHARS:
		return False
	lines = text.splitlines()
	if any(len(line) > 4096 for line in lines):
		return False
	blocks = fenced_blocks(text)
	if len(blocks) > 64 or sum(sum(len(line) + 1 for line in b.lines) for b in blocks) > 131072:
		return False
	inside = {n for b in blocks for n in range(b.start, b.end + 1)}
	# Avoid ambiguous nested/indented Markdown in the long-answer grammar.
	return not any(line.startswith((" ", "\t", ">")) and line.strip() for n, line in enumerate(lines) if n not in inside)


def _stored_sql_violations(text: str) -> list[Violation]:
	"""Recheck saved proposed code without invalidating unrelated good answers.

	No source is needed for diff additions; removed lines and unchanged context
	are excluded. A non-diff replacement block is all proposed code. Restrict the
	check to Fix so quoted original code in Diagnosis does not make it outdated.
	Use the same bounded parser as generation, without storing or sending text.
	"""
	if not isinstance(text, str) or "sql" not in text or not can_validate(text):
		return []
	fix = section(text, "Fix", FIX_HEADINGS) or text
	blocks = fenced_blocks(fix) if len(text) > ai_responses.MARKDOWN_CHARS else rendered_blocks(fix)
	return _dedupe([v for v in check_code(blocks, []) if v.code == "raw-sql"])


def _stored_policy_violations(text: str) -> list[Violation]:
	"""Reclassify only provable new safety violations; no source or provider I/O.

	Historical SQL checks retain their contract. Other comparative checks require
	before/after evidence in a diff; literal unbounded writes also cover full code.
	"""
	if not isinstance(text, str) or not can_validate(text):
		return []
	fix = section(text, "Fix", FIX_HEADINGS) or text
	if not re.search(r"```|~~~|<pre\b|<code\b|(?m:^(?: {4}|\t))", fix, re.I):
		return check_prose_ddl(fix, [])
	from optimus.ai_fix_checks import check_changes

	blocks = fenced_blocks(fix) if len(text) > ai_responses.MARKDOWN_CHARS else rendered_blocks(fix)
	comparative_codes = {"ignore-permissions", "set-user-admin", "enqueue-without-after-commit"}
	comparative_details = {"computed user identity", "computed permission bypass", "unverified persistence arguments", "computed persistence arguments"}
	out = []
	for block in blocks:
		# Historical full blocks have no evidence of which policy choices
		# were introduced. Generation uses the source-aware check above.
		for violation in check_code([block], []):
			relative = violation.code in comparative_codes or (
				violation.code == "unverified-safety" and violation.detail in comparative_details)
			if (violation.code in {"raw-sql", "raw-ddl", "eval-exec", "unsafe-deserialize", "shell-exec", "unverified-safety"} or relative) and (
				not relative or block.info in {"diff", "patch"}
			):
				out.append(violation)
	# A proven raw-SQL block already withholds all saved code. Avoid another
	# complete AST/alias pass over the same answer just to add more blockers.
	if any(v.code == "raw-sql" for v in out):
		return _dedupe([v for v in out if v.action == BLOCK])
	out += check_prose_ddl(fix, blocks)
	out += check_changes(blocks, [], stored=True)
	return _dedupe([v for v in out if v.action == BLOCK])


def _verify_fix(text: str, *, source_lines: list[str], finish_reason: str | None = None, finding_type: str | None = None) -> list[Violation]:
	"""Every rule the fix answer ``text`` breaks, given the source lines that were
	shown to the model. A truncated answer returns only the truncation violation."""
	text = text or ""
	blocks = fenced_blocks(text)
	out = _truncation(blocks, finish_reason)
	if out:
		return out  # never re-ask a cut-off answer: the re-ask would be cut off too
	out += check_headings(text)
	fix = section(text, "Fix", FIX_HEADINGS) or text
	every = fenced_blocks(text) if len(text) > ai_responses.MARKDOWN_CHARS else rendered_blocks(text)
	out += check_grounding(every, source_lines)
	out += check_code(every, source_lines)  # lines verbatim from the shown source are context
	from optimus.ai_fix_checks import check_changes, check_loop_changes

	out += check_changes(every, source_lines)
	if finding_type == "N+1 Query":
		fix_blocks = fenced_blocks(fix) if len(text) > ai_responses.MARKDOWN_CHARS else rendered_blocks(fix)
		out += check_loop_changes(fix_blocks, source_lines)
	# Generation must get the full check even when called from an active render.
	out += _stored_policy_violations(text)
	out += check_prose_ddl(fix, every)
	out += check_metadata_index(text)
	out += check_customize_form(text)
	out += check_markup(text)
	return _dedupe(out)



def _html_checked(check, *args, **kwargs):
	from optimus.ai_aliases import AnalysisLimitExceeded
	from optimus.ai_code_html import InvalidCodeHTML
	try:
		return check(*args, **kwargs)
	except (InvalidCodeHTML, AnalysisLimitExceeded, RecursionError):
		return [_v("unverified-safety", "the rendered code structure could not be checked")]


def stored_sql_violations(text):
	return _html_checked(_stored_sql_violations, text)


@dataclass
class _RenderBudget:
	chars: int
	answers: int
	memo: dict[str, tuple[Violation, ...]]


_render_budget: ContextVar[_RenderBudget | None] = ContextVar("optimus_render_budget", default=None)


@contextmanager
def render_validation_budget():
	"""Bound saved-answer checks for one report; nested renders share its budget."""
	if _render_budget.get() is not None:
		yield
		return
	token = _render_budget.set(_RenderBudget(RENDER_VALIDATION_CHARS, RENDER_VALIDATION_ANSWERS, {}))
	try:
		yield
	finally:
		_render_budget.reset(token)


def stored_policy_violations(text):
	budget = _render_budget.get()
	if budget is None or not isinstance(text, str):
		return _html_checked(_stored_policy_violations, text)
	key = hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()
	if key not in budget.memo:
		if len(text) > budget.chars or budget.answers < 1:
			result = (_v(VALIDATION_LIMITED, "report validation budget reached"),)
		else:
			budget.chars -= len(text)
			budget.answers -= 1
			result = tuple(_html_checked(_stored_policy_violations, text))
		budget.memo[key] = result
	return list(budget.memo[key])


def render_limited(violations) -> bool:
	return any(v.code == VALIDATION_LIMITED for v in violations)


def verify_fix(text, *, source_lines, finish_reason=None, finding_type=None):
	return _html_checked(_verify_fix, text, source_lines=source_lines, finish_reason=finish_reason, finding_type=finding_type)


def _dedupe(vs: list[Violation]) -> list[Violation]:
	"""One violation per code (the first detail wins), so the stored code list and the
	re-ask carry each rule once."""
	seen, out = set(), []
	for v in vs:
		if v.code not in seen:
			seen.add(v.code)
			out.append(v)
	return out


def reaskable(violations: list[Violation]) -> list[Violation]:
	"""The block violations: the only ones a re-ask lists and adoption counts."""
	return [v for v in violations if v.action == BLOCK]


def strips_code(violations: list[Violation]) -> bool:
	"""Whether ``apply_fallback`` removes the answer's code: a residual block rule
	about the code, or a truncated answer."""
	return any(
		v.action == TRUNCATED or (v.action == BLOCK and v.code not in _FORMAT_ONLY) for v in violations
	)


def _rule_line(v: Violation) -> str:
	tmpl = ai_prompts.RULE_TEXT.get(v.code, v.code)
	if v.detail:
		return tmpl.replace("{detail}", v.detail)
	return re.sub(r"\s*\(\{detail\}\)|\{detail\}", "", tmpl)


def reask_message(violations: list[Violation]) -> str:
	"""The single combined re-ask: header, one rule line per block violation, footer."""
	lines = ["- " + _rule_line(v) for v in reaskable(violations)]
	return ai_prompts.REASK_HEADER + "\n".join(lines) + ai_prompts.REASK_FOOTER


_CODE_REMOVED = "_(code removed, see the profiler note below)_"


def strip_code(text: str, blocks: list[Block] | None = None) -> str:
	"""Replace every located code block (default: all ``code_blocks`` candidates) with
	one placeholder line; blocks the grammar cannot locate are left to
	``_neutralise_rendered_code``."""
	lines = text.splitlines()
	for b in reversed([b for b in (code_blocks(text) if blocks is None else blocks) if b.start >= 0]):
		lines[b.start : b.end + 1] = [_CODE_REMOVED]
	return "\n".join(lines)


def _code_key(line: str) -> str:
	# a line's text without tags, markup and spacing, so a source line matches its rendering
	from optimus.ai_code_html import code_key

	return code_key(line)


def _neutralise_rendered_code(text: str, unlocated: list[list[str]] = ()) -> str:
	"""After ``strip_code``: the code the grammar could not locate (``unlocated``: a
	blockquoted fence, raw ``<pre>`` HTML, an indented run under a heading) and any
	``<pre>`` the report would still render become the placeholder; blockquote markers
	and indents are dropped, raw ``<pre>`` / ``<code>`` / ``<details>`` escaped and the
	fences that exposes stripped. Last resort (never reached by the tested shapes): the
	body becomes the placeholder. The result renders no ``<pre>``."""
	from optimus.ai_code_html import InvalidCodeHTML
	try:
		raws = [raw.splitlines() for raw in _rendered_code(text)]
	except InvalidCodeHTML:
		return _CODE_REMOVED
	if not raws and not unlocated:
		return text
	code = {_code_key(ln) for block in [*unlocated, *raws] for ln in block} - {""}
	remaining = set(code)
	lines: list[str] = []
	for ln in text.splitlines():
		ln = re.sub(r"^\s*(?:>\s?)+", "", ln).lstrip()
		if _code_key(ln) in code:
			remaining.discard(_code_key(ln))
			if lines and lines[-1] == _CODE_REMOVED:
				continue
			ln = _CODE_REMOVED
		lines.append(ln)
	if remaining:
		return _CODE_REMOVED
	text = re.sub(r"<(/?)(pre|code|details)\b", r"&lt;\1\2", "\n".join(lines), flags=re.I)
	text = strip_code(text)
	return _CODE_REMOVED if _rendered_code(text) else text


def apply_fallback(text: str, violations: list[Violation]) -> str:
	"""Final answer: strip the code when a block rule about the code still holds (or
	the answer was cut off), add one note listing the advise rules when the code is
	kept, neutralise links, images and echoed data tags, and append one profiler
	note per problem."""
	if any(v.code in {"ineffective-loop-fix", "unverified-loop-fix"} for v in violations):
		# The old explanation and numerical claim describe rejected code as well.
		# Retain the received answer privately, but display no unsupported speedup.
		text = ai_prompts.LOOP_FIX_FALLBACK
	if len(text) > ai_responses.MARKDOWN_CHARS:
		# This path is rendered literally, never fed back to the Markdown parser.
		if strips_code(violations):
			return ai_responses.unavailable_note("incomplete") if any(v.code == "truncated" for v in violations) else "Suggested code withheld because it failed validation. The received answer is retained privately."
		return text + "".join("\n\nProfiler note: " + _rule_line(v) for v in violations)
	codes = {v.code for v in violations}
	notes: list[str] = []
	stripped = strips_code(violations)
	if stripped:
		blocks = rendered_blocks(text)
		text = _neutralise_rendered_code(strip_code(text, blocks), [b.lines for b in blocks if b.start < 0])
		if "truncated" in codes:
			why = "was cut off at the output limit."
		else:
			rules = [_rule_line(v) for v in violations if v.action == BLOCK and v.code not in _FORMAT_ONLY]
			why = "broke these Frappe rules: " + " ".join(rules[:2])
			if len(rules) > 2:
				why += f" And {len(rules) - 2} more; see docs/AI-FIXING.md, Guardrail tiers."
		notes.append(f"the suggested code was removed because it {why} Treat the fix as a direction only.")
	advise = [v for v in violations if v.action == ADVISE and v.code != "metadata-index"]
	if advise and not stripped:
		notes.append("change the suggested code before you apply it: " + " ".join(_rule_line(v) for v in advise))
	if "metadata-index" in codes:
		cols = next(v.detail for v in violations if v.code == "metadata-index")
		notes.append(f"ignore any advice to index {cols}: Frappe writes these on every save or already indexes them.")
	if codes & {"markdown-image", "external-link", "echoed-data-tag"}:
		text = _neutralise_markup(text)
	for code in sorted(codes):
		if CODE_ACTIONS.get(code) == NOTE:
			notes.append(ai_prompts.RULE_TEXT[code])
	for n in notes:
		text = text.rstrip() + "\n\n> **Profiler note:** " + n
	return text
