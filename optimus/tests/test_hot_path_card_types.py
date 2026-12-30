# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""A Hook Bottleneck is a slow call-tree branch like a Slow Hot Path, so its card
gets the same source snippet handling."""

import pytest

from optimus.renderer.finding_enrichment import (
	_expand_self_time_snippets,
	_pin_slow_hot_path_to_related_hot_line,
)

HOT_PATH_TYPES = ["Slow Hot Path", "Hook Bottleneck"]


def _finding(finding_type, callsite, chain=None, impact=900.0):
	return {
		"finding_type": finding_type,
		"action_ref": "0",
		"estimated_impact_ms": impact,
		"technical_detail": {"callsite": callsite, "drilldown_chain": chain or []},
	}


def _wrapper_callsite():
	return {"filename": "my_app/sales.py", "lineno": 3, "function": "validate (Sales Invoice)"}


@pytest.mark.parametrize("finding_type", HOT_PATH_TYPES)
def test_card_is_pinned_to_a_related_hot_line(finding_type):
	snippet = [{"lineno": 9, "content": "	frappe.get_doc('Item', row.item_code)"}]
	related = _finding("N+1 Query", {"filename": "my_app/sales.py", "lineno": 9, "function": "validate",
		"source_snippet": snippet})
	card = _finding(finding_type, _wrapper_callsite())

	_pin_slow_hot_path_to_related_hot_line([related, card])

	callsite = card["technical_detail"]["callsite"]
	assert callsite["self_time_hot_line_pinned"] is True
	assert callsite["lineno"] == 9 and callsite["source_snippet"] == snippet


@pytest.mark.parametrize("finding_type", HOT_PATH_TYPES)
def test_card_without_a_deeper_frame_shows_the_def_line(tmp_path, finding_type):
	source = tmp_path / "sales.py"
	source.write_text("@cached\ndef validate(doc):\n	total = sum(doc.amounts)\n")
	card = _finding(finding_type, {"filename": str(source), "lineno": 1, "function": "validate"})

	_expand_self_time_snippets([card], file_cache={})

	callsite = card["technical_detail"]["callsite"]
	assert callsite["self_time_no_pinpoint"] is True
	assert callsite["lineno"] == 2
	assert [row["lineno"] for row in callsite["source_snippet"]] == [1, 2]


def test_other_finding_types_are_left_alone():
	card = _finding("Slow Query", _wrapper_callsite())

	_expand_self_time_snippets([card], file_cache={})

	assert "self_time_no_pinpoint" not in card["technical_detail"]["callsite"]
