# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Reading a session's call trees back, also the ones saved to a private File."""

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from optimus import analyze, call_tree_store, safe_call
from optimus.call_tree_store import CallTrees, is_overflow_marker, session_trees
from optimus.tests.call_tree_fakes import URL, FakeFiles, marker
from optimus.tests.gate_fakes import DOCNAME

TREE = {"function": "<root>", "cumulative_ms": 5, "children": [{"function": "fake_save", "children": []}]}
# How far down its stack a caller of the loader may be, in frames.
DEEP_STACK = 200
CUT = {"function": "<root>", "cumulative_ms": 5, "children": [], "_truncated": True}


@pytest.fixture
def files(monkeypatch):
	return FakeFiles().install(monkeypatch)


def test_a_tree_in_the_row_is_returned_without_a_file_lookup(files):
	assert CallTrees(DOCNAME).get(json.dumps(TREE)) == TREE
	assert files.lookups == 0


@pytest.mark.parametrize("content", [json.dumps(TREE), json.dumps(TREE).encode()], ids=["text", "bytes"])
def test_a_marker_gives_the_tree_of_the_file(files, content):
	files.add(content)

	assert CallTrees(DOCNAME).get(marker()) == TREE
	assert files.logged == []


@pytest.mark.parametrize(
	"url",
	[
		"/files/tree.json",
		"/private/files/",
		"/private/files/a/b.json",
		"/private/files/..\\b.json",
		"/private/files/tree.json?x=1",
		"/private/files/tree.json#x",
		"/private/files/tree\0.json",
	],
)
def test_a_changed_url_is_never_read(files, url):
	files.add(TREE, url)  # a row that would match, so only the URL check stops the read

	assert CallTrees(DOCNAME).get(marker(url)) is None
	assert files.lookups == 0 and len(files.logged) == 1


@pytest.mark.parametrize(
	"row",
	[
		{"docname": "another-session"},
		{"is_private": 0},
		{"doctype": "ToDo"},
	],
	ids=["other-session", "public", "other-doctype"],
)
def test_a_file_that_is_not_the_sessions_own_private_file_is_never_read(files, row):
	files.add(TREE, **row)

	assert CallTrees(DOCNAME).get(marker()) is None
	assert files.reads == [] and len(files.logged) == 1


@pytest.mark.parametrize(
	"content, reason",
	[
		("[1, 2]", "not_a_json_object"),
		("{broken", "JSONDecodeError"),
		("", "JSONDecodeError"),
		(None, "FileNotFoundError"),
	],
	ids=["list", "broken", "empty", "gone"],
)
def test_an_unreadable_file_gives_none_and_one_log_line(files, content, reason):
	files.add(content)

	assert CallTrees(DOCNAME).get(marker()) is None
	((message, dedupe_key),) = files.logged
	assert DOCNAME in message and reason in message
	assert DOCNAME in dedupe_key and reason in dedupe_key


def test_the_log_line_holds_no_file_content(files):
	files.add('{"fake-secret-frame": ')

	assert CallTrees(DOCNAME).get(marker()) is None
	assert "fake-secret" not in str(files.logged)


def test_a_missing_file_row_gives_none(files):
	assert CallTrees(DOCNAME).get(marker()) is None
	assert "file_not_bound_to_session" in files.logged[0][0]


@pytest.mark.parametrize("url", [None, 7, {"a": 1}])
def test_a_marker_without_a_text_url_gives_none(files, url):
	assert CallTrees(DOCNAME).get(marker(url)) is None
	assert files.lookups == 0 and len(files.logged) == 1


def test_no_session_name_never_looks_up_a_file(files):
	files.add(TREE, docname=None)  # an unattached File would match a lookup for no session

	assert CallTrees(None).get(marker()) is None
	assert files.lookups == 0


@pytest.mark.parametrize("file_size", [None, 1], ids=["size-on-the-row", "row-understates-the-size"])
def test_an_oversized_file_is_refused(files, monkeypatch, file_size):
	monkeypatch.setattr(analyze, "CALL_TREE_HARD_MAX_BYTES", len(json.dumps(TREE)) - 1)
	files.add(TREE, file_size=file_size)

	assert CallTrees(DOCNAME).get(marker()) is None
	assert "file_too_large" in files.logged[0][0]
	assert len(files.reads) == (0 if file_size is None else 1)  # a truthful size stops the read


def test_two_file_rows_with_one_url_are_read(files):
	files.add(TREE)
	files.add(TREE)

	assert CallTrees(DOCNAME).get(marker()) == TREE


def test_a_cut_tree_with_a_file_gives_the_full_tree(files):
	files.add(TREE)

	assert CallTrees(DOCNAME).get(json.dumps(CUT), URL) == TREE


def test_a_cut_tree_with_an_unreadable_file_gives_the_cut_tree(files):
	files.add(None)

	assert CallTrees(DOCNAME).get(json.dumps(CUT), URL) == CUT
	assert len(files.logged) == 1


def test_an_inline_tree_that_was_not_cut_never_reads_the_file(files):
	files.add({"function": "other"})

	assert CallTrees(DOCNAME).get(json.dumps(TREE), URL) == TREE
	assert files.lookups == 0


@pytest.mark.parametrize("content", [json.dumps(TREE), None], ids=["readable", "gone"])
def test_each_file_is_read_once_per_instance(files, content):
	files.add(content)
	trees = CallTrees(DOCNAME)

	assert trees.get(marker()) == trees.get(marker())
	assert len(files.reads) == 1 and len(files.logged) <= 1


def test_the_read_budget_stops_further_reads(files, monkeypatch):
	monkeypatch.setattr(call_tree_store, "OVERFLOW_READ_BUDGET_BYTES", len(json.dumps(TREE)) + 1)
	first = files.add(TREE, "/private/files/a.json")
	second = files.add(TREE, "/private/files/b.json")
	trees = CallTrees(DOCNAME)

	assert trees.get(marker(first)) == TREE
	assert trees.get(marker(second)) is None
	assert len(files.reads) == 1 and "read_budget_exceeded" in files.logged[0][0]


def test_bytes_of_a_refused_file_count_against_the_budget(files, monkeypatch):
	monkeypatch.setattr(call_tree_store, "OVERFLOW_READ_BUDGET_BYTES", len(json.dumps(TREE)) + 1)
	big = files.add({"x": "y" * 500}, "/private/files/a.json", file_size=1)  # the row understates it
	small = files.add(TREE, "/private/files/b.json")
	trees = CallTrees(DOCNAME)

	assert trees.get(marker(big)) is None
	assert trees.get(marker(small)) is None
	assert len(files.reads) == 1


class _JobTimeout(Exception):
	pass


@pytest.mark.parametrize("interrupt", [_JobTimeout, SystemExit, KeyboardInterrupt])
def test_a_job_timeout_or_worker_interrupt_is_raised_again(files, monkeypatch, interrupt):
	def stop(*args, **kwargs):
		raise interrupt("fake interrupt")

	monkeypatch.setattr(safe_call, "job_timeout_types", lambda: (_JobTimeout,))
	monkeypatch.setattr(call_tree_store.frappe, "get_all", stop)

	with pytest.raises(interrupt):
		CallTrees(DOCNAME).get(marker())


@pytest.mark.parametrize("raw", [None, "", "null", "[1]", "{broken", "7"])
def test_a_row_without_a_tree_gives_none(files, raw):
	assert CallTrees(DOCNAME).get(raw, URL) is None
	assert files.lookups == 0 and files.logged == []


def test_is_overflow_marker():
	assert is_overflow_marker(marker())
	for raw in (
		None,
		"",
		"{broken",
		"[1]",
		json.dumps(TREE),
		json.dumps(CUT),
		json.dumps({"_overflow": False}),
	):
		assert not is_overflow_marker(raw), raw


def _action(raw, overflow_file=None, duration_ms=0):
	return SimpleNamespace(call_tree_json=raw, call_tree_overflow_file=overflow_file, duration_ms=duration_ms)


def test_session_trees_reads_every_row_and_counts_the_unreadable_files(files):
	saved = files.add({"function": "from_file", "children": []})
	doc = SimpleNamespace(
		name=DOCNAME,
		actions=[
			_action(json.dumps({"root": {"function": "wrapped"}})),
			_action(marker(saved)),
			_action(marker("/private/files/gone.json")),
			_action(json.dumps(CUT), saved),
			_action(None),
			_action("{broken"),
			_action(json.dumps({"root": "not a node"})),
		],
	)

	trees, unreadable, over_budget = session_trees(doc)

	assert [t.get("function") for t in trees] == ["wrapped", "from_file", "from_file"]
	assert (unreadable, over_budget) == (1, 0)
	assert len(files.reads) == 1


def _node(**fields):
	return {"function": "fake_save", "filename": "apps/fake/fake/a.py", "lineno": 3, "children": [], **fields}


@pytest.mark.parametrize(
	"tree",
	[
		_node(children="x"),
		_node(children={}),
		_node(children=[_node(children={})]),
		_node(children=[1]),
		_node(children=[_node(children=[None])]),
		_node(children=[_node(cumulative_ms="x")]),
		_node(children=[_node(cumulative_ms=float("nan"))]),
		_node(children=[_node(self_ms=float("inf"))]),
		_node(children=[_node(hit_count=[1])]),
		_node(children=[_node(cumulative_ms=True)]),
		_node(cumulative_ms=1e300),
		_node(cumulative_ms=1e-320),
		_node(children=[_node(function=5)]),
		_node(children=[_node(filename=["a"])]),
		_node(children=[_node(lineno="<img src=x>")]),
		_node(children=[_node(lineno=2.5)]),
		_node(children=[_node(lineno=10**30)]),
		_node(root="x"),
		_node(root={"children": "x"}),
		# Not a tree: the top node of every tree that is saved has a name and a list of children.
		{},
		{"error": "not a call tree"},
		{"function": "fake_save"},
		{"children": []},
		_node(function=None),
		_node(children=None),
		{"root": _node()},  # nothing saves a wrapped tree and no reader of the top node unwraps it
	],
)
def test_a_saved_tree_of_the_wrong_shape_is_unreadable(files, tree):
	files.add(tree)

	assert CallTrees(DOCNAME).get(marker()) is None
	((message, _key),) = files.logged
	assert "bad_tree_shape" in message


def _chain_json(depth):
	"""The JSON of ``depth`` nodes, each the child of the one before. Built as text, since a
	very deep structure cannot be dumped."""
	node = '{"function": "fake_save", "filename": "apps/fake/fake/a.py", "lineno": 3, "cumulative_ms": 900, "children": ['
	return node * depth + "]}" * depth


@pytest.mark.parametrize("depth", [call_tree_store.MAX_TREE_DEPTH + 1, 200_000], ids=["over", "far-over"])
def test_a_saved_tree_that_is_too_deep_is_unreadable(files, depth):
	files.add(_chain_json(depth))

	assert CallTrees(DOCNAME).get(marker()) is None
	assert len(files.logged) == 1


def _from_a_deep_stack(fn, frames=DEEP_STACK):
	"""``fn()`` called from ``frames`` more frames than the test's own, as a report render or a
	web request calls the loader from far down its stack."""
	return fn() if frames == 0 else _from_a_deep_stack(fn, frames - 1)


def _deepest_parsable():
	"""The deepest chain this Python parses at all, on an empty stack, up to the loader's limit.
	That is the limit itself from 3.12. 3.10 and 3.11 count the nesting of JSON against the
	recursion limit of 1000 and a node is two levels, so there it is just under 500. The
	analyzer writes with the same interpreter from a longer stack, so it cannot write a deeper
	one."""

	def parses(depth):
		try:
			with ThreadPoolExecutor(max_workers=1) as pool:
				pool.submit(json.loads, _chain_json(depth)).result()
		except RecursionError:
			return False
		return True

	depth = next(depth for depth in range(call_tree_store.MAX_TREE_DEPTH, 0, -1) if parses(depth))
	assert depth == call_tree_store.MAX_TREE_DEPTH if sys.version_info >= (3, 12) else 480 < depth < 500
	return depth


def _analyzer_writes(depth):
	"""The JSON the analyzer stores for a profile that is ``depth`` frames deep, or None when
	this Python cannot write it."""
	from optimus.analyzers import call_tree

	frame = None
	for _level in range(depth):
		children = [frame] if frame else []
		frame = SimpleNamespace(
			function="explode_bom", file_path="a.py", line_no=3, time=0.9, children=children
		)
	context = SimpleNamespace(
		session_uuid="u",
		docname=DOCNAME,
		warnings=[],
		findings=[],
		aggregate={},
		actions=[{"action_label": "a", "duration_ms": 900}],
	)
	try:
		call_tree.analyze([{"pyi_session": SimpleNamespace(root_frame=lambda: frame), "calls": []}], context)
	except RecursionError:
		return None
	written = context.actions[0].get("call_tree_json")
	return written if written and written.count('"function": "explode_bom"') == depth else None


def _chain_length(tree):
	"""How many nodes a tree that is one chain holds. No recursion."""
	length = 0
	while tree:
		length, tree = length + 1, next(iter(tree["children"]), None)
	return length


def test_the_deepest_tree_the_analyzer_writes_is_read_back_from_a_deep_stack(files):
	# The node cap keeps 500 frames. Python 3.10 and 3.11 cannot write them all.
	depth, written = next(
		(depth, written) for depth in range(501, 0, -1) if (written := _analyzer_writes(depth))
	)
	assert depth > 450
	files.add(written)

	from_file = _from_a_deep_stack(lambda: CallTrees(DOCNAME).get(marker()))
	from_row = _from_a_deep_stack(lambda: CallTrees(DOCNAME).get(written))

	assert _chain_length(from_file) == _chain_length(from_row) == depth
	assert files.logged == []


def test_every_recursive_reader_handles_the_deepest_readable_tree(files):
	from optimus import renderer
	from optimus.line_profile import picker

	files.add(_chain_json(_deepest_parsable()))
	tree = _from_a_deep_stack(lambda: CallTrees(DOCNAME).get(marker()))

	assert tree is not None
	callsite = {"filename": "apps/fake/fake/a.py", "function": "fake_save"}
	for read in (
		lambda: picker._build_tree_indented_candidates([tree]),
		lambda: picker.expand_hot_chain([tree], "fake.a.fake_save"),
		lambda: renderer._walk_drilldown_chain(tree, callsite),
		lambda: renderer._render_call_tree_node(tree, 900),
	):
		assert _from_a_deep_stack(read)
	assert (
		_from_a_deep_stack(lambda: picker.deepest_instrumented_descendant(tree, "fake_save", {"fake_save"}))
		is None
	)


def _overflows(*args, **kwargs):
	raise RecursionError("fake: maximum recursion depth exceeded")


@pytest.mark.parametrize("where", ["lookup", "content", "parse", "shape", "text"])
def test_a_recursion_error_anywhere_in_the_loader_gives_the_unreadable_result(files, monkeypatch, where):
	files.add(TREE)
	if where == "lookup":
		monkeypatch.setattr(call_tree_store.frappe, "get_all", _overflows)
	elif where == "content":
		monkeypatch.setattr(call_tree_store.frappe, "get_doc", _overflows)
	elif where == "parse":
		real = json.loads
		monkeypatch.setattr(
			call_tree_store,
			"json",
			SimpleNamespace(loads=lambda text: _overflows() if "fake_save" in str(text) else real(text)),
		)
	else:
		monkeypatch.setattr(
			call_tree_store, "_has_tree_shape" if where == "shape" else "_check_text", _overflows
		)

	assert CallTrees(DOCNAME).get(json.dumps(CUT), URL) == CUT  # the row's own tree stays in use
	assert CallTrees(DOCNAME).get(marker()) is None
	assert all("RecursionError" in message for message, _key in files.logged) and len(files.logged) == 2


def _with_headroom(headroom, fn):
	"""``fn()`` called about ``headroom`` frames short of the recursion limit: ``("returned",
	value)``, or ``("raised", None)`` when a RecursionError came out of it."""
	outcome = []

	def down():
		try:
			height = down() + 1
		except RecursionError:
			return 0
		if height == headroom and not outcome:
			try:
				outcome.append(("returned", fn()))
			except RecursionError:
				outcome.append(("raised", None))
		return height

	down()
	return outcome[0]


@pytest.mark.parametrize("row", [marker(), json.dumps(CUT)], ids=["pointer-row", "cut-row"])
def test_the_loader_lets_no_recursion_error_out_near_the_recursion_limit(files, row):
	files.add(TREE)

	escaped = [
		headroom
		for headroom in range(4, 60)
		if _with_headroom(headroom, lambda: CallTrees(DOCNAME).get(row, URL))[0] == "raised"
	]

	assert escaped == []


def _analyzer_trees():
	"""Trees as the product writes them: a real pyinstrument session with SQL leaves, then the
	placeholder nodes of the pruner and the node cap, then both ways of cutting a tree."""
	pytest.importorskip("pyinstrument")
	from pyinstrument import Profiler

	from optimus.analyzers import call_tree
	from optimus.call_tree_fit import fit_call_tree

	def leaf():
		end = time.perf_counter() + 0.03
		while time.perf_counter() < end:
			pass

	def branch():
		leaf()

	profiler = Profiler(interval=0.001)
	profiler.start()
	branch()
	leaf()
	profiler.stop()
	stack = [{"filename": "apps/fake/fake/a.py", "function": "leaf", "lineno": 3}]
	calls = [{"duration": 2.5, "normalized_query": "SELECT ?", "stack": stack}] * 3 + [
		{"duration": 1, "stack": []}
	]
	full = call_tree.reconcile(profiler.last_session, calls, 90)
	written = json.dumps(full, default=str)
	capped = call_tree._soft_cap_nodes(call_tree._prune(json.loads(written), 90, 0.9), 3)
	return {
		"full": written,
		"capped": json.dumps(capped, default=str),
		"fitted": fit_call_tree(json.loads(written), len(written) // 2)[0],
		"hard-truncated": analyze._hard_truncate_tree(written),
	}


def test_the_trees_the_analyzer_writes_pass_the_shape_check(files):
	trees = _analyzer_trees()
	assert '"<sql>"' in trees["full"] and '"lineno": null' in trees["full"]
	assert "more frames omitted" in trees["capped"] or "[other:" in trees["capped"]
	assert json.loads(trees["hard-truncated"])["_truncated"]

	for number, (kind, written) in enumerate(trees.items()):
		url = files.add(written, f"/private/files/{number}.json")
		assert CallTrees(DOCNAME).get(marker(url)) == json.loads(written), kind
	assert files.logged == []


def test_a_tree_in_the_row_is_not_walked(files):
	row = {"function": "<root>", "children": "x"}  # our own code writes the rows

	assert CallTrees(DOCNAME).get(json.dumps(row)) == row


@pytest.mark.parametrize(
	"content",
	[
		json.dumps(_node(function="bad \ud800")),
		json.dumps(_node(children=[_node(filename="bad \udfff")])),
		json.dumps(_node(query_normalized=["bad \ud800"])),
		json.dumps(_node(**{"bad \ud800": 1})),
		b'{"function": "\xed\xa0\x80", "children": []}',
	],
	ids=["function", "filename", "in-a-list", "a-key", "raw-bytes"],
)
def test_a_saved_tree_with_text_that_is_not_utf_8_is_unreadable(files, content):
	files.add(content)

	assert CallTrees(DOCNAME).get(marker()) is None
	((message, _key),) = files.logged
	assert "UnicodeEncodeError" in message and "bad" not in message


@pytest.mark.parametrize("ensure_ascii", [True, False], ids=["escaped", "raw"])
def test_a_saved_tree_with_non_ascii_text_is_read(files, ensure_ascii):
	tree = _node(function="caf\u00e9 \U0001f680")
	files.add(json.dumps(tree, ensure_ascii=ensure_ascii).encode("utf-8"))

	assert CallTrees(DOCNAME).get(marker()) == tree


def _two_files(files, monkeypatch, budget_for=1):
	"""Two saved trees of the same size and a read budget that fits ``budget_for`` of them."""
	fast = files.add(_node(function="fast"), "/private/files/fast.json")
	slow = files.add(_node(function="slow"), "/private/files/slow.json")
	size = len(json.dumps(_node(function="fast")))
	monkeypatch.setattr(call_tree_store, "OVERFLOW_READ_BUDGET_BYTES", size * budget_for)
	return fast, slow


def test_a_tree_left_unread_by_the_budget_is_told_apart_from_an_unreadable_one(files, monkeypatch):
	fast, slow = _two_files(files, monkeypatch)
	gone = files.add(None, "/private/files/gone.json", file_size=0)
	trees = CallTrees(DOCNAME)

	assert trees.get(marker(slow))["function"] == "slow"
	assert trees.get(marker(fast)) is None and trees.get(marker(gone)) is None

	assert trees.over_budget(marker(fast))
	assert not trees.over_budget(marker(slow)) and not trees.over_budget(marker(gone))
	assert not trees.over_budget(json.dumps(TREE)) and not trees.over_budget(None)


def test_session_trees_spends_the_budget_on_the_slowest_actions_first(files, monkeypatch):
	fast, slow = _two_files(files, monkeypatch)
	doc = SimpleNamespace(
		name=DOCNAME, actions=[_action(marker(fast), duration_ms=10), _action(marker(slow), duration_ms=900)]
	)

	trees, unreadable, over_budget = session_trees(doc)

	assert [t["function"] for t in trees] == ["slow"]
	assert (unreadable, over_budget) == (0, 1)


def test_session_trees_keeps_the_order_of_the_actions(files, monkeypatch):
	fast, slow = _two_files(files, monkeypatch, budget_for=2)
	doc = SimpleNamespace(
		name=DOCNAME, actions=[_action(marker(fast), duration_ms=10), _action(marker(slow), duration_ms=900)]
	)

	trees, _unreadable, _over_budget = session_trees(doc)

	assert [t["function"] for t in trees] == ["fast", "slow"]


def test_the_smallest_trees_the_analyzer_writes_are_read(files):
	from optimus.analyzers import call_tree

	leaf_only = SimpleNamespace(function="leaf", file_path="a.py", line_no=None, time=0.0, children=[])
	written = [call_tree._empty_root(), call_tree._walk_pyi_frame(leaf_only)]
	for number, tree in enumerate(written):
		url = files.add(tree, f"/private/files/small_{number}.json")

		assert CallTrees(DOCNAME).get(marker(url)) == tree
	assert files.logged == []
