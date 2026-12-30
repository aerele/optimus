# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""The report says which line profiling run its time budget cut short."""

import json

from optimus import renderer
from optimus.line_profile import persist
from optimus.tests.line_profile_rows import _fn, _run
from optimus.tests.test_report_a11y import _doc as _report_session

PARTIAL_NOTE = "Partial data: line tracing reached its time budget."


def test_the_report_says_which_run_the_time_budget_cut_short():
	rows = [_fn("app.mod.work", "work", "/x/app/mod.py", [(11, "heavy()", 3, 50.0)])]
	partial, whole = _run("r1", rows, 50.0), _run("r2", rows, 900.0)
	partial.warnings_json = json.dumps([persist.BUDGET_WARNING_PREFIX + " to avoid freezing the flow"])
	whole.warnings_json = json.dumps(["1 picked function(s) weren't exercised"])
	session = _report_session()
	session.phase_2_runs = [partial, whole]

	html = renderer.render_raw(session, recordings=[])

	assert html.count(PARTIAL_NOTE) == 1
	assert html.index("<strong>Run 1</strong>") < html.index(PARTIAL_NOTE) < html.index("<strong>Run 2</strong>")
