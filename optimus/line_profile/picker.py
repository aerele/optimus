# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Line profiling picker: turn phase-1 results into a candidate function list and
resolve free-form dotted paths typed by the customer.

Two responsibilities:
  * Curated list: walk the pyinstrument call trees from phase-1 actions,
    aggregate Python frames by dotted path and return the top-N candidates
    (cumulative_ms, hit_count, app, framework membership) for the form UI.
  * Free-form resolution: import a typed dotted path, walk attribute access
    and validate eligibility for ``line_profiler``. C-extensions / builtins
    (no ``__code__``), lambdas and Server Scripts (filename starts with
    ``<``) cannot be line-profiled.

Pure: no Frappe DB / Redis access.
"""

import importlib
import inspect
import os
from collections.abc import Collection

from optimus.analyzers.base import FRAMEWORK_APPS
from optimus.analyzers.call_tree import _is_pure_helper_frame, _same_file, _top_level_app

CANDIDATE_CAP = 30
# v0.7.x (P2): non-framework frames at/above this cumulative-ms are "recommended"
# the picker pre-ticks them so the real hot paths are one click to line-profile.
# Matches the auto_expand_min_ms default so "worth expanding" == "worth ticking".
RECOMMEND_MIN_MS = 50.0
# v0.13: surface hot frames from the top-N hottest action trees, not just the
# single hottest a flow often has several slow actions worth line-profiling
# (e.g. multiple slow background jobs). A per-tree budget keeps one giant tree
# (a long bg job) from filling the whole list and starving the others.
_MAX_TREES = 8
_MIN_TREE_MS = 50.0
_PER_TREE_CAP = 12
_TREE_TOTAL_CAP = 60  # overall cap for the multi-tree picker walk (independent
# of CANDIDATE_CAP, which the legacy _build_candidates_from_trees still uses)


# The installed Optimus package, by real path: a co_filename can reach it through a symlinked
# bench apps/ folder or an editable install, so it is compared after realpath, not by text.
_OPTIMUS_PACKAGE_DIR = os.path.realpath(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OWN_CODE_REASON = "Optimus's own code is not line-profiled"
UNRESOLVED_REASON = "The wrapped function cannot be resolved"


def is_optimus_code_file(filename) -> bool:
	"""True for a file inside the installed Optimus package (not a user app that is merely named like it).

	This takes the real file of LIVE code (an imported function's ``co_filename``), so it resolves
	symlinks and compares against the installed package. The report side
	(``optimus.analyzers.base.is_optimus_path``) takes the filename TEXT of a recorded stack frame,
	which may come from another machine, so it can only match the path shape. They stay separate on
	purpose: neither input fits the other rule. Change one, check the other."""
	if not isinstance(filename, str) or not filename or filename.startswith("<"):
		return False
	try:
		real = os.path.realpath(filename)
	except (OSError, ValueError):
		return False
	return real == _OPTIMUS_PACKAGE_DIR or real.startswith(_OPTIMUS_PACKAGE_DIR + os.sep)


class PickerError(Exception):
	"""Raised when free-form resolution fails (bad import, unknown attribute,
	empty path, or top-level-module-only). The form surfaces the message to
	the customer inline."""


def _is_synthetic_frame(function: str) -> bool:
	"""pyinstrument synthesizes nodes for ``<root>`` / ``<sql>`` and bracketed
	pseudo-frames like ``[finalize]``; none are real Python functions, so they
	cannot be line-profiled."""
	if not function:
		return True
	return function.startswith("<") or function.startswith("[")


def filter_out_ignored_apps(candidates, ignored_apps):
	"""Drop candidates whose owning ``app`` is on the Ignored Apps list.
	Returns ``(kept, dropped_count)``. The caller resolves and passes in the
	ignored set so the manual picker and auto-arm share one matching rule.
	"""
	ignored = frozenset(a for a in (ignored_apps or ()) if a)
	if not ignored:
		return list(candidates), 0
	kept = [c for c in candidates if c.get("app") not in ignored]
	return kept, len(candidates) - len(kept)


def _derive_module_path(filename: str) -> str:
	"""Build a Python module dotted path from a captured filename.

	Strips the ``apps/<app>/`` wrapper (and the duplicated package dir) and
	the ``.py`` suffix, then joins the remaining segments with dots. Returns
	"" when the filename can't be parsed (synthetic frames, stdlib paths).

	Leading ``.`` / ``..`` segments (relpath artifacts from pyinstrument's
	``file_path_short``) are dropped up front: left in, ``".".join`` would
	turn ``..`` into a leading dot (``"...pkg"``) that resolves as a broken
	relative import.
	"""
	if not filename:
		return ""
	parts = _below_app_root(filename)
	if not parts:
		return ""
	if len(parts) >= 2 and parts[0] == parts[1]:
		parts = parts[1:]
	# Strip .py from the last segment (handles .pyx and __init__.py too).
	if parts and parts[-1].endswith(".py"):
		parts[-1] = parts[-1][: -len(".py")]
	if parts and parts[-1] == "__init__":
		parts.pop()
	return ".".join(parts)


_LIBRARY_ROOTS = ("site-packages", "dist-packages")


def _below_app_root(filename: str) -> list[str]:
	"""Path segments from the app (or installed package) down, relpath dots dropped.

	The FIRST ``apps/<x>/<x>`` is the bench layout, so a bench checked out under
	a folder named ``apps`` still resolves. Without one, an installed library
	starts after its last ``site-packages``; else the first ``apps`` is the
	root. A path with none of these keeps every segment.
	"""
	parts = [p for p in (filename or "").replace("\\", "/").split("/") if p and p not in (".", "..")]
	for i in range(len(parts) - 2):
		if parts[i] == "apps" and parts[i + 1] == parts[i + 2]:
			return parts[i + 1 :]
	for i in range(len(parts) - 1, -1, -1):
		if parts[i] in _LIBRARY_ROOTS:
			return parts[i + 1 :]
	if "apps" in parts:
		return parts[parts.index("apps") + 1 :]
	return parts


def _derive_app(filename: str) -> str:
	"""Extract the Frappe app name from a filename.

	``apps/erpnext/erpnext/...`` → ``erpnext``. Falls back to the first
	non-empty segment when the path doesn't follow the bench layout.
	"""
	parts = _below_app_root(filename)
	return parts[0] if parts else ""


def _build_dotted_path(filename: str, function: str) -> str:
	"""Combine module path + function name. Function may already include
	a class qualifier (e.g. ``SalesInvoice.validate``); pass it through
	unchanged in that case.
	"""
	module = _derive_module_path(filename)
	if not module:
		# Fall back to just the function name; resolve_freeform will reject
		# it as a top-level module candidate so the user knows to type a
		# fuller path in the freeform textbox.
		return function or ""
	if not function:
		return module
	return f"{module}.{function}"


def _walk_tree(node: dict, hits: dict) -> None:
	"""Recursively walk a pyinstrument tree, accumulating per-function
	cumulative_ms and hit count into ``hits``. Keyed so frames with the same
	name in different modules don't collide.
	"""
	if not isinstance(node, dict):
		return

	function = node.get("function") or ""
	filename = node.get("filename") or ""
	kind = node.get("kind", "python")

	if (
		kind == "python"
		and not _is_synthetic_frame(function)
		# Drop framework plumbing/wrapper frames every request goes
		# through frappe.app.application, frappe.handler.handle,
		# frappe.utils.typing_validations.wrapper, frappe.recorder.record_sql,
		# frappe.model.document.save / fn / runner / composer, etc. These
		# always dominate the leaderboard but line-profiling them is
		# pointless for the user. Reuses the same filter the call_tree
		# analyzer applies to the Repeated Hot Frame leaderboard so the
		# picker shows the same shape of "actually optimizable" frames.
		and not _is_pure_helper_frame(node)
	):
		dotted = _build_dotted_path(filename, function)
		# Use the (filename, function) tuple as the dedup key so two
		# unrelated functions sharing a name (e.g. multiple ``validate``
		# methods across different modules) don't collapse into one
		# entry. The dotted_path is what the picker UI displays.
		key = (filename, function)
		entry = hits.get(key)
		if entry is None:
			hits[key] = {
				"dotted_path": dotted,
				"qualname": function,
				"file": filename,
				"lineno": int(node.get("lineno") or 0),
				"app": _derive_app(filename),
				"cumulative_ms": float(node.get("cumulative_ms") or 0),
				"hit_count": 1,
			}
		else:
			entry["cumulative_ms"] += float(node.get("cumulative_ms") or 0)
			entry["hit_count"] += 1

	for child in node.get("children") or []:
		_walk_tree(child, hits)


def _build_tree_indented_candidates(trees: list[dict]) -> list[dict]:
	"""Walk the top-N hottest action trees DFS, emitting candidates with a
	``depth`` field so the picker UI can indent parent/child hierarchies. Each
	hot action becomes its own depth-0 root; DFS pre-order means a parent lands
	before its children and each level is explored hottest-first.

	The top ``_MAX_TREES`` trees above ``_MIN_TREE_MS`` are each walked with a
	per-tree budget (so one giant tree can't fill the list), capped overall at
	``CANDIDATE_CAP``.
	"""
	if not trees:
		return []

	out: list[dict] = []
	seen: set[str] = set()  # dedup by dotted_path across all walked trees

	def walk(node, ua_depth, fw_depth, budget):
		"""Dual-depth DFS: ``ua_depth`` / ``fw_depth`` are the depths a user-app
		vs framework frame would get at this node. The emitted ``depth`` is the
		per-list depth, so each list's hierarchy renders flush-left in the dialog
		regardless of where the other list's frames sit in the absolute tree.
		"""
		if not isinstance(node, dict) or len(out) >= _TREE_TOTAL_CAP or budget[0] <= 0:
			return
		function = node.get("function") or ""
		filename = node.get("filename") or ""
		kind = node.get("kind", "python")
		# v0.13: bucket the frame by its owning app the SAME way the donut /
		# leaderboard do (``_top_level_app``). Frames that bucket to
		# ``[other]``: Python stdlib (``importlib/__init__.py``), third-party
		# site-packages, synthetic ``<...>`` frames are NOT the customer's
		# code (nor a Frappe framework app) and can't be usefully
		# line-profiled, so they must never appear in the picker. (The real
		# cost of a hot ``importlib.import_module`` is module loading, fixed by
		# lazy-importing in the user's own frame which DOES surface.)
		bucket = _top_level_app(function, filename)
		is_real = (
			kind == "python"
			and not _is_synthetic_frame(function)
			and not _is_pure_helper_frame(node)
			and bucket != "[other]"
		)
		next_ua = ua_depth
		next_fw = fw_depth
		# Emit BEFORE recursing so DFS pre-order parents land first.
		if is_real:
			dotted = _build_dotted_path(filename, function)
			if dotted and dotted in seen:
				# Same function already offered (a hot function often roots more
				# than one action tree) don't list it twice. Walk its children
				# at THIS depth so unique descendants still surface, then stop.
				for child in sorted(
					node.get("children") or [],
					key=lambda c: float((c or {}).get("cumulative_ms") or 0),
					reverse=True,
				):
					walk(child, ua_depth, fw_depth, budget)
				return
			if dotted:
				seen.add(dotted)
			app = bucket
			is_framework = app in FRAMEWORK_APPS
			my_depth = fw_depth if is_framework else ua_depth
			cml = round(float(node.get("cumulative_ms") or 0), 2)
			out.append({
				"dotted_path": dotted,
				"qualname": function,
				"file": filename,
				"lineno": int(node.get("lineno") or 0),
				"app": app,
				"cumulative_ms": cml,
				"hit_count": int(node.get("hit_count") or 1),
				"is_framework": is_framework,
				"depth": my_depth,
				# v0.7.x (P2): pre-tick the real hot paths user code above the
				# time threshold (the frames that become self-time findings).
				"recommended": (not is_framework) and cml >= RECOMMEND_MIN_MS,
			})
			budget[0] -= 1
			# Crossing back into the other list starts a fresh subtree
			# at depth 0 in that list; stay-in-list increments by 1.
			if is_framework:
				next_fw = fw_depth + 1
				next_ua = 0
			else:
				next_ua = ua_depth + 1
				next_fw = 0
		# Sort children by cumulative_ms desc so the hottest subtree
		# gets DFS-explored first - keeps the top of the picker list
		# focused on the slow paths even with the 30-row cap.
		children = sorted(
			node.get("children") or [],
			key=lambda c: float((c or {}).get("cumulative_ms") or 0),
			reverse=True,
		)
		for child in children:
			walk(child, next_ua, next_fw, budget)

	ranked = sorted(
		trees,
		key=lambda t: float((t or {}).get("cumulative_ms") or 0),
		reverse=True,
	)
	for tree in ranked[:_MAX_TREES]:
		if len(out) >= _TREE_TOTAL_CAP:
			break
		if float((tree or {}).get("cumulative_ms") or 0) < _MIN_TREE_MS:
			break  # ranked desc → everything after this is below the floor
		walk(tree, 0, 0, [_PER_TREE_CAP])
	return out


def _build_candidates_from_trees(trees: list[dict], findings: list[dict]) -> list[dict]:
	"""Aggregate candidates from per-action pyinstrument trees (``findings`` is
	an unused placeholder for future enrichment).

	Each candidate carries ``dotted_path`` (from filename + function name,
	best-effort: class methods may need a freeform correction), ``qualname``,
	``file`` / ``lineno``, ``app`` (from the ``apps/<app>/`` prefix),
	``cumulative_ms`` / ``hit_count`` (summed across trees) and
	``is_framework``.
	"""
	hits: dict = {}
	for tree in trees:
		_walk_tree(tree, hits)

	candidates = []
	for entry in hits.values():
		app = entry["app"] or (
			entry["dotted_path"].split(".", 1)[0] if "." in entry["dotted_path"] else ""
		)
		candidates.append({
			"dotted_path": entry["dotted_path"],
			"qualname": entry["qualname"],
			"file": entry["file"],
			"lineno": entry["lineno"],
			"app": app,
			"cumulative_ms": round(entry["cumulative_ms"], 2),
			"hit_count": entry["hit_count"],
			"is_framework": app in FRAMEWORK_APPS,
		})

	candidates.sort(key=lambda c: c["cumulative_ms"], reverse=True)
	return candidates[:CANDIDATE_CAP]


def _find_hottest_match(call_trees: list[dict], target_dotted_path: str) -> dict | None:
	"""Walk every node in every tree; among nodes whose derived dotted
	path equals ``target_dotted_path``, return the one with the highest
	``cumulative_ms``. ``None`` when no match exists (free-form pick that
	never appeared in phase 1, or wrong path).
	"""
	best: dict | None = None
	best_ms = -1.0

	def walk(node):
		nonlocal best, best_ms
		if not isinstance(node, dict):
			return
		function = node.get("function") or ""
		filename = node.get("filename") or ""
		kind = node.get("kind", "python")
		if kind == "python" and not _is_synthetic_frame(function):
			derived = _build_dotted_path(filename, function)
			if derived == target_dotted_path:
				ms = float(node.get("cumulative_ms") or 0)
				if ms > best_ms:
					best = node
					best_ms = ms
		for child in node.get("children") or []:
			walk(child)

	for tree in call_trees:
		walk(tree)
	return best


def _eligible_descent_children(node: dict, min_ms: float) -> list[dict]:
	"""Filter a node's children to those eligible for hot-chain descent. Drops
	synthetic and non-Python frames, pure-helper / ORM / wrapper boundaries
	(so the chain ends at framework code) and frames below the ms floor.
	"""
	out = []
	for child in node.get("children") or []:
		if not isinstance(child, dict):
			continue
		fn = child.get("function") or ""
		if (child.get("kind", "python") != "python"):
			continue
		if _is_synthetic_frame(fn):
			continue
		if _is_pure_helper_frame(child):
			continue
		if float(child.get("cumulative_ms") or 0) < min_ms:
			continue
		out.append(child)
	return out


def expand_hot_chain(
	call_trees: list[dict],
	picked_dotted_path: str,
	max_depth: int = 10,
	min_ms: float = 50.0,
) -> list[dict]:
	"""Return the hottest user-code descent path from ``picked_dotted_path``.

	Walks down phase-1's call tree following the single hottest user-code child
	at each level. Stops when the next hottest child would cross a
	``_is_pure_helper_frame`` boundary (frappe ORM / recorder / wrappers /
	document.py), has ``cumulative_ms < min_ms``, no Python child remains, or
	the chain reaches ``max_depth`` (when > 0). ``max_depth = 0`` means
	unlimited (walk to the leaf); ``min_ms = 0`` means every measurable child
	is eligible.

	Each output row is ``{dotted_path, qualname, file, lineno, cumulative_ms,
	depth}``; the picked frame is depth 0, each descendant depth+1. Returns
	``[]`` when the picked path doesn't appear in any tree.
	"""
	root = _find_hottest_match(call_trees, picked_dotted_path)
	if root is None:
		return []

	chain: list[dict] = [{
		"dotted_path": picked_dotted_path,
		"qualname": root.get("function") or "",
		"file": root.get("filename") or "",
		"lineno": int(root.get("lineno") or 0),
		"cumulative_ms": round(float(root.get("cumulative_ms") or 0), 2),
		"depth": 0,
	}]

	current = root
	depth = 0
	# v0.13.x: ``max_depth = 0`` → unbounded walk (stop on the other
	# eligibility predicates instead). Any positive value is the hard
	# cap on chain length.
	while max_depth <= 0 or depth < max_depth:
		eligible = _eligible_descent_children(current, min_ms)
		if not eligible:
			break
		hottest = max(
			eligible, key=lambda c: float(c.get("cumulative_ms") or 0)
		)
		depth += 1
		chain.append({
			"dotted_path": _build_dotted_path(
				hottest.get("filename") or "",
				hottest.get("function") or "",
			),
			"qualname": hottest.get("function") or "",
			"file": hottest.get("filename") or "",
			"lineno": int(hottest.get("lineno") or 0),
			"cumulative_ms": round(float(hottest.get("cumulative_ms") or 0), 2),
			"depth": depth,
		})
		current = hottest

	return chain


def deepest_instrumented_descendant(
	tree: dict,
	ancestor_qualname: str,
	instrumented_qualnames: Collection[str],
	files: dict[str, str | None] | None = None,
) -> str | None:
	"""Find ``ancestor_qualname``'s frame in a phase-1 tree, then return the
	deepest descendant qualname that is in ``instrumented_qualnames`` (other
	than the ancestor itself), or ``None``.

	Lets the analyzer/renderer detect transitive ancestry: when auto_expand
	instrumented A and C but not intermediate B, A's hot line shows ``B(...)``
	(not in the instrumented set) yet the tree records A → B → C, so this
	reports C.

	``files`` maps a name to its function's file: a frame of that name in another
	file is another function and does not match.
	"""
	if not isinstance(tree, dict) or not ancestor_qualname:
		return None

	def in_its_file(node: dict) -> bool:
		return files is None or _same_file(node, {"filename": files.get(node.get("function") or "")})

	def find_frame(node: dict) -> dict | None:
		if not isinstance(node, dict):
			return None
		if (node.get("function") or "") == ancestor_qualname and in_its_file(node):
			return node
		for child in node.get("children") or []:
			hit = find_frame(child)
			if hit is not None:
				return hit
		return None

	root = find_frame(tree)
	if root is None:
		return None

	best: tuple[int, str] | None = None  # (depth, qualname)

	def walk(node: dict, depth: int) -> None:
		nonlocal best
		if not isinstance(node, dict):
			return
		fn_name = node.get("function") or ""
		if (
			depth > 0
			and fn_name
			and fn_name != ancestor_qualname
			and fn_name in instrumented_qualnames
			and in_its_file(node)
			and (best is None or depth > best[0])
		):
			best = (depth, fn_name)
		for child in node.get("children") or []:
			walk(child, depth + 1)

	walk(root, 0)
	return best[1] if best else None


def _check_eligibility(obj) -> tuple[bool, str | None]:
	"""Return (eligible, reason). line_profiler can attach to functions
	with a real ``__code__`` object that aren't lambdas or runtime-eval'd
	code."""
	code = getattr(obj, "__code__", None)
	if code is None:
		return False, "C-extension or builtin (no __code__ attribute)"

	name = getattr(obj, "__name__", "")
	if name == "<lambda>":
		return False, "lambda functions cannot be line-profiled"

	filename = getattr(code, "co_filename", "") or ""
	if filename.startswith("<"):
		# Server Scripts compile via compile(source, '<server_script_...>', ...).
		return False, "Server Scripts cannot be line-profiled (no stable file)"

	return True, None


def _profile_target(obj):
	"""``(eligible, reason, code)`` for the function line_profiler would profile: ``obj`` with its
	``__wrapped__`` chain followed, as the worker does, so a decorated or Optimus-wrapped Frappe
	function resolves to its real file. A chain that cannot be followed makes the pick ineligible."""
	try:
		target = inspect.unwrap(obj)
		eligible, reason = _check_eligibility(target)
		code = getattr(target, "__code__", None)
	except Exception as exc:
		from optimus.line_profile.capture import _raise_if_interrupt

		_raise_if_interrupt(exc)
		return False, f"{UNRESOLVED_REASON} ({type(exc).__name__})", None
	if eligible and is_optimus_code_file(getattr(code, "co_filename", "")):
		return False, OWN_CODE_REASON, None  # no Optimus file path in the pick's metadata
	return eligible, reason, code


def resolve_freeform(dotted_path: str) -> dict:
	"""Resolve a free-form dotted path, with a fallback for apps whose
	importable module path doubles the app name. The picker derives the
	collapsed single-prefix form (``<app>.x``); some apps import only with the
	doubled prefix (``<app>.<app>.x``). Try the path as given, retry once with
	the app name doubled, then surface the original single-prefix error.
	"""
	try:
		return _resolve_freeform_exact(dotted_path)
	except PickerError:
		parts = (dotted_path or "").split(".")
		# Only attempt the doubled form when it isn't already doubled.
		if len(parts) >= 2 and parts[0] and parts[0] != parts[1]:
			try:
				return _resolve_freeform_exact(f"{parts[0]}.{dotted_path}")
			except PickerError:
				pass
		raise


def _resolve_freeform_exact(dotted_path: str) -> dict:
	"""Resolve a free-form dotted path to a function metadata dict.

	Returns a dict with the same shape as ``_build_candidates_from_trees``
	entries, plus ``eligible`` and (when ineligible) ``ineligible_reason``.

	Raises ``PickerError`` if the path is empty, points only at a module,
	or any prefix of it can't be imported / walked.
	"""
	if not dotted_path:
		raise PickerError("dotted path is empty")

	parts = dotted_path.split(".")
	if len(parts) < 2:
		raise PickerError(
			f"'{dotted_path}' looks like a top-level module need at least "
			"module.function (e.g. 'my_app.tasks.heavy_job')"
		)

	# Find the longest leading prefix that imports as a module.
	module = None
	module_parts = 0
	last_import_error: str | None = None
	for i in range(len(parts), 0, -1):
		candidate = ".".join(parts[:i])
		try:
			module = importlib.import_module(candidate)
			module_parts = i
			break
		except (ImportError, TypeError, ValueError) as exc:
			# A non-importable prefix just means "try a shorter one". Besides
			# ImportError (module not found), importlib raises TypeError for a
			# relative name a stored/curated dotted_path with a leading
			# "..." makes ".".join(parts[:i]) start with a dot ("...pkg"),
			# which importlib treats as a relative import requiring a package
			# and ValueError for an empty name. Treat all three as "this
			# prefix doesn't import" so a malformed path degrades to the clean
			# PickerError below (which the caller handles) rather than
			# escaping as a 500.
			last_import_error = str(exc)
			continue

	if module is None:
		raise PickerError(
			f"could not import any prefix of '{dotted_path}' "
			f"(last error: {last_import_error})"
		)

	if module_parts == len(parts):
		raise PickerError(
			f"'{dotted_path}' resolved to a module, not a function "
			"include the function name (e.g. 'json.dumps' rather than 'json')"
		)

	# Walk the remaining parts as attribute access on the resolved module.
	# Special-case the common pyinstrument shape: filename → module +
	# bare function name from a class method (e.g. validate is on
	# SalesInvoice). When direct getattr on the module fails for a
	# single-part suffix, scan classes in the module and substitute the
	# matching one. This lets the curated picker show "module.method"
	# labels and still resolve to the right callable when the user picks.
	obj = module
	remaining = parts[module_parts:]
	resolved_qualname_parts: list[str] = []

	for idx, attr in enumerate(remaining):
		try:
			obj = getattr(obj, attr)
			resolved_qualname_parts.append(attr)
		except AttributeError:
			# Try class-method search ONLY for the very next attribute on
			# a fresh module and only when there's exactly one matching
			# class anything else is too ambiguous to pick automatically
			# and the user should use the freeform textbox to disambiguate.
			if idx == 0 and len(remaining) == 1:
				import inspect as _inspect

				owners = []
				for member_name, member in vars(module).items():
					if not _inspect.isclass(member):
						continue
					if member.__module__ != module.__name__:
						continue  # imported, not defined here
					if attr in vars(member):
						owners.append((member_name, member))
				if len(owners) == 1:
					class_name, class_obj = owners[0]
					try:
						obj = getattr(class_obj, attr)
						resolved_qualname_parts.extend([class_name, attr])
						continue
					except AttributeError:
						pass
				if len(owners) > 1:
					choices = ", ".join(f"{cn}.{attr}" for cn, _ in owners)
					raise PickerError(
						f"'{attr}' is defined on multiple classes in "
						f"{module.__name__}: {choices}. Type the full "
						"path you want in the freeform textbox to disambiguate."
					)
			raise PickerError(
				f"attribute '{attr}' not found while resolving '{dotted_path}'"
			)

	qualname = ".".join(resolved_qualname_parts) if resolved_qualname_parts else ""
	# Rewrite dotted_path so downstream (LineProfiler.add_function et al.)
	# use the actual resolved path, not the user's possibly-class-omitting
	# input.
	rewritten = ".".join(parts[:module_parts] + resolved_qualname_parts)
	eligible, reason, code = _profile_target(obj)
	file_path = getattr(code, "co_filename", "<unknown>")
	lineno = getattr(code, "co_firstlineno", 0)

	return {
		"dotted_path": rewritten or dotted_path,
		"qualname": qualname,
		"file": file_path,
		"lineno": lineno,
		"app": parts[0],
		"cumulative_ms": 0.0,
		"hit_count": 0,
		"is_framework": parts[0] in FRAMEWORK_APPS,
		"eligible": eligible,
		"ineligible_reason": reason,
	}
