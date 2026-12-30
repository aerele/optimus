# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Regression tests for production-readiness disclosures.

Several caveats the data deserves (wall-clock sampler discount, frame-count
truncation, slow-query cap, etc.) must stay present in the rendered report.
This file guards against them silently disappearing again.
"""

import json
import re
from types import SimpleNamespace

import pytest

from optimus import renderer
from optimus.call_tree_fit import fit_call_tree


def _fake_doc(**fields):
	defaults = {
		"name": "PS-disclosure-test",
		"session_uuid": "test-uuid",
		"title": "disclosure test",
		"user": "tester@example.com",
		"status": "Ready",
		"started_at": "2026-05-19T00:00:00",
		"stopped_at": "2026-05-19T00:00:05",
		"total_duration_ms": 5000,
		"total_requests": 1,
		"total_queries": 0,
		"total_query_time_ms": 0,
		"analyze_duration_ms": 100,
		"top_severity": "None",
		"summary_html": "<p>summary</p>",
		"top_queries_json": "[]",
		"table_breakdown_json": "[]",
		"analyzer_warnings": None,
		"actions": [],
		"findings": [],
		"hot_frames_json": None,
		"session_time_breakdown_json": None,
		"total_python_ms": None,
		"total_sql_ms": None,
	}
	defaults.update(fields)
	return SimpleNamespace(**defaults)


def test_sampler_disclosure_phrase_in_rendered_html():
	"""The 'How to read this report' bullet calling out the wall-clock sampler
	must always be present, so a reader knows sub-interval functions can be
	under-counted."""
	doc = _fake_doc()
	html = renderer.render_raw(doc, recordings=[])
	assert "wall-clock sampler" in html
	# Interval is dynamic (Optimus Settings), but the phrase
	# "sampler at" + "ms intervals" should always be present.
	assert re.search(r"sampler at .+?ms interval", html), html[:5000]


def test_self_time_wall_clock_disclosure_present():
	"""Self-time-is-wall-clock callout in 'How to read this report'."""
	doc = _fake_doc()
	html = renderer.render_raw(doc, recordings=[])
	# Match either the glossary bullet or the Slow-Hot-Path disclaimer copy.
	assert "wall-clock self-time" in html or "self-time is wall-clock" in html


def _fitted_tree(prefix):
	"""A tree of 201 frames cut the way analyze cuts an oversized one; returns (json, kept)."""
	def frame(function, ms, children=()):
		return {
			"function": function, "filename": "apps/my_app/work.py", "lineno": 10, "self_ms": 0,
			"cumulative_ms": ms, "kind": "python", "children": list(children),
		}

	root = frame("<root>", 1000, [frame(f"{prefix}_{i}", 500 - i) for i in range(200)])
	fitted, captured, kept = fit_call_tree(root, 4_000)
	assert captured == 201 and 1 < kept < 201
	return fitted, kept


def _banner_text(files):
	"""The Hot frames note of a report with one fitted tree per entry of ``files`` (its overflow file
	URL, or None when the write failed), and the frames those trees keep."""
	trees = [_fitted_tree(f"f{i}") for i in range(len(files))]
	actions = [
		SimpleNamespace(
			event_type="Request", action_label=f"POST /api/method/do{i}", http_method="POST",
			path=f"/api/method/do{i}", duration_ms=1000, queries_count=0, query_time_ms=0,
			slowest_query_ms=0, call_tree_json=tree, call_tree_overflow_file=url, recording_uuid=f"r-{i}",
		)
		for i, ((tree, _kept), url) in enumerate(zip(trees, files, strict=True))
	]
	doc = _fake_doc(
		actions=actions,
		hot_frames_json=json.dumps([
			{"function": "my_app/work.py::do", "total_ms": 800, "occurrences": 1, "distinct_actions": 1,
			 "action_refs": [0]}
		]),
		total_python_ms=800,
		total_sql_ms=0,
		total_duration_ms=1000,
	)
	html = renderer.render_raw(doc, recordings=[])
	note = re.search(r"<strong>Note:</strong>(.*?)</p>", html, re.DOTALL).group(1)
	return " ".join(note.split()), sum(kept for _tree, kept in trees)


_CUT = (
	"The stored call trees of {actions} action(s) were too large and were cut to their slowest frames by "
	"total time: {kept} of {captured} frames are kept. The hot frames here were counted before the cut."
)


def test_frame_truncation_banner_says_what_a_fitted_tree_kept():
	"""Without it a reader cannot tell the call trees are partial."""
	text, kept = _banner_text(["/private/files/a.json", "/private/files/b.json"])

	assert text == _CUT.format(actions=2, kept=kept, captured=402) + (
		" Each full tree is attached to the Optimus Session as a file."
	)


@pytest.mark.parametrize("files, attached", [
	([None], ""),
	(["/private/files/a.json", None], " Full trees attached to the Optimus Session as files: 1 of 2."),
], ids=["write failed", "one of two"])
def test_frame_truncation_banner_promises_only_the_files_that_exist(files, attached):
	text, kept = _banner_text(files)

	assert text == _CUT.format(actions=len(files), kept=kept, captured=201 * len(files)) + attached


def test_slow_query_cap_banner_when_more_than_max_findings():
	"""When more than MAX_FINDINGS slow queries clear the threshold, the Top
	Queries section must surface a 'N more suppressed' note."""
	# 7 user-app queries above the 200ms default slow threshold;
	# MAX_FINDINGS = 5 so 2 should be flagged as suppressed.
	queries = []
	for i in range(7):
		queries.append({
			"query_duration_ms": 300 + i,  # all > 200ms default threshold
			"normalized_query": "select * from x where id = ?",
			"callsite": "apps/my_app/views.py:42 in my_app.views.do",
			"action_idx": 0,
			"recording_uuid": "r-1",
		})
	doc = _fake_doc(top_queries_json=json.dumps(queries))
	html = renderer.render_raw(doc, recordings=[])
	# Banner copy lives in the Top Queries section.
	assert "additional quer" in html, "suppressed-count banner missing"
	# exact suppressed count (7 - 5), in the bold value just before the label
	assert re.search(r"<strong>2</strong>\s*additional queries", html)
