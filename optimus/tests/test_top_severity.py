# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""top_severity counts only the findings the report renders.

An ACTIONABLE finding with no callsite is dropped from the report, so it does
not set Top Severity. An OBSERVATIONAL finding (Memory Pressure, Repeated Hot
Frame, ...) is inherently anchorless yet still renders in the Observations
section, so it DOES set Top Severity: a session whose only finding is a High
resource observation must not show "None".
"""

import json

from optimus.analyze import _compute_top_severity
from optimus.tests.test_renderer_structure_snapshot import _finding


def _memory_pressure(severity="High"):
	f = _finding(finding_type="Memory Pressure", severity=severity, title="Worker memory grew by 0MB (swap active)")
	f.technical_detail_json = json.dumps({"swap_active": True, "rss_delta_bytes": 0})
	return f


def _actionable_no_callsite(severity="High"):
	"""An actionable type (Slow Hot Path) stripped of its callsite."""
	f = _finding(finding_type="Slow Hot Path", severity=severity, title="hot path, no anchor")
	f.technical_detail_json = json.dumps({})
	return f


def test_observational_without_callsite_sets_severity():
	# A High Memory Pressure is inherently anchorless but renders in
	# Observations, so it sets Top Severity rather than being hidden as "None".
	assert _compute_top_severity([_memory_pressure("High")]) == "High"


def test_actionable_without_callsite_does_not_set_severity():
	# An actionable finding with no anchor is dropped from the report, so it
	# does not set Top Severity.
	assert _compute_top_severity([_actionable_no_callsite()]) == "None"


def test_rendered_finding_wins_over_hidden_actionable_higher_one():
	# A High actionable finding with no callsite is hidden; a rendered Medium wins.
	assert _compute_top_severity([_actionable_no_callsite("High"), _finding(severity="Medium")]) == "Medium"


def test_rendered_high_finding():
	assert _compute_top_severity([_finding(severity="Low"), _finding(severity="High")]) == "High"


def test_no_findings():
	assert _compute_top_severity([]) == "None"
