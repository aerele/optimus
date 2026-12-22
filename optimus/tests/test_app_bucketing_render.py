# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""End-to-end render tests for per-app sub-grouping in the report."""

import json
import re
import types


def _fake_session_doc_with_findings(*findings_child_rows):
	doc = types.SimpleNamespace()
	doc.title = "Test session"
	doc.session_uuid = "test-uuid"
	doc.user = "alice@example.com"
	doc.status = "Ready"
	doc.started_at = "2026-04-14 10:00:00"
	doc.stopped_at = "2026-04-14 10:02:00"
	doc.notes = None
	doc.top_severity = "High"
	doc.total_duration_ms = 2000
	doc.total_query_time_ms = 500
	doc.total_queries = 20
	doc.total_requests = 2
	doc.summary_html = None
	doc.top_queries_json = "[]"
	doc.table_breakdown_json = "[]"
	doc.hot_frames_json = "[]"
	doc.session_time_breakdown_json = "{}"
	doc.total_python_ms = 100
	doc.total_sql_ms = 500
	doc.analyzer_warnings = None
	doc.v5_aggregate_json = "{}"
	doc.actions = []
	doc.findings = list(findings_child_rows)
	return doc


def _finding_row(*, finding_type="N+1 Query", title="t",
                 severity="Medium", impact=10.0,
                 callsite_filename="apps/myapp/foo.py", callsite_lineno=1):
	row = types.SimpleNamespace()
	row.finding_type = finding_type
	row.severity = severity
	row.title = title
	row.customer_description = "desc"
	row.affected_count = 1
	row.action_ref = ""
	row.estimated_impact_ms = impact
	row.technical_detail_json = json.dumps({
		"callsite": {
			"filename": callsite_filename,
			"lineno": callsite_lineno,
			"function": "f",
		},
	})
	return row


def test_single_app_renders_flat_without_wrapper():
	"""If every finding is in one app, don't wrap in "myapp (N findings)"
	just render flat. Avoids visual noise when there's nothing to
	disambiguate."""
	from optimus import renderer

	doc = _fake_session_doc_with_findings(
		_finding_row(title="A", callsite_filename="apps/myapp/a.py"),
		_finding_row(title="B", callsite_filename="apps/myapp/b.py"),
	)
	html = renderer.render(doc, recordings=[])

	# Findings present as cards.
	assert ">A<" in html
	assert ">B<" in html
	# NO app-bucket subsection wrapping (single app → flat render).
	# The Findings section itself is still a <details>, but no
	# <details class="subsection" open> with an <h3> inside it.
	assert 'class="app-bucket-name"' not in html, (
		"Single-app sessions must render flat; no app-bucket wrapper"
	)


def test_multiple_apps_each_in_own_bucket():
	"""Two apps → two subsection wrappers, each with its app name and
	finding count in the summary header."""
	from optimus import renderer

	doc = _fake_session_doc_with_findings(
		_finding_row(
			title="FindingA", impact=100.0,
			callsite_filename="apps/myapp/a.py",
		),
		_finding_row(
			title="FindingB", impact=50.0,
			callsite_filename="apps/other_app/b.py",
		),
	)
	html = renderer.render(doc, recordings=[])

	# Both app names appear as bucket headers.
	assert "myapp" in html
	assert "other_app" in html
	# Each gets its own subsection inside Findings.
	assert 'class="app-bucket-name"' in html, (
		"Multi-app sessions must use the app-bucket wrapper"
	)
	# Higher-impact app comes first (myapp at 100ms > other_app at 50ms).
	# Verify by string order in the rendered HTML.
	myapp_idx = html.find(">myapp<")
	other_idx = html.find(">other_app<")
	assert 0 < myapp_idx < other_idx, (
		f"myapp (higher impact) must render before other_app. "
		f"Positions: myapp={myapp_idx}, other_app={other_idx}"
	)


def test_app_bucket_header_shows_count_and_impact():
	"""Header reads "myapp · 2 findings · ~30ms" the meta numbers
	are visible so the user sees cost per app at a glance."""
	from optimus import renderer

	doc = _fake_session_doc_with_findings(
		_finding_row(title="A", impact=12.0, callsite_filename="apps/myapp/a.py"),
		_finding_row(title="B", impact=18.0, callsite_filename="apps/myapp/b.py"),
		# Another app so we get the wrapper.
		_finding_row(title="C", impact=5.0, callsite_filename="apps/other/c.py"),
	)
	html = renderer.render(doc, recordings=[])

	# myapp bucket: 2 findings, ~30ms total.
	assert "2 findings" in html, "Header must show plural count"
	# Impact rounded to whole ms.
	assert "30ms" in html, "Header must show ~30ms aggregate impact for myapp"


def test_singular_finding_header_uses_singular():
	from optimus import renderer

	doc = _fake_session_doc_with_findings(
		_finding_row(title="A", callsite_filename="apps/myapp/a.py"),
		# Second app so we get the wrapper.
		_finding_row(title="B", callsite_filename="apps/other/b.py"),
	)
	html = renderer.render(doc, recordings=[])

	# Cosmetic: "1 finding" not "1 findings".
	# One bucket header per app, each singular.
	assert len(re.findall(r"&middot; 1 finding\s", html)) == 2
	assert "1 findings" not in html


def test_finding_without_callsite_goes_to_other_bucket():
	"""An OBSERVATIONAL finding whose technical_detail has no callsite (e.g.
	infra-pressure observations) renders in the Observations section: it is
	inherently anchorless, so it is kept rather than dropped as noise."""
	from optimus import renderer

	# Build a finding with NO callsite in the detail.
	row = types.SimpleNamespace()
	row.finding_type = "Resource Contention"  # observational type
	row.severity = "Medium"
	row.title = "CPU saturated"
	row.customer_description = "desc"
	row.affected_count = 1
	row.action_ref = ""
	row.estimated_impact_ms = 0
	row.technical_detail_json = json.dumps({})

	doc = _fake_session_doc_with_findings(
		_finding_row(title="UserFinding", callsite_filename="apps/myapp/x.py"),
		row,
	)
	html = renderer.render(doc, recordings=[])

	# An observational finding with no callsite is inherently anchorless and
	# belongs in the Observations section, so it renders. (Actionable
	# no-callsite findings are still dropped, see
	# test_findings_with_no_callsite_are_suppressed_in_render.)
	assert "CPU saturated" in html


def test_observational_no_callsite_counted_in_issues_found():
	"""Regression (session 17 vs report 14): an anchorless observational finding
	is counted in the 'Issues found' total and the severity breakdown, not
	silently dropped, so the report total matches the session's finding count."""
	from optimus import renderer

	obs = types.SimpleNamespace()
	obs.finding_type = "Memory Pressure"
	obs.severity = "High"
	obs.title = "WorkerSwapObservation"
	obs.customer_description = "desc"
	obs.affected_count = 1
	obs.action_ref = ""
	obs.estimated_impact_ms = 0
	obs.technical_detail_json = json.dumps({"swap_active": True})

	from unittest.mock import patch

	doc = _fake_session_doc_with_findings(
		_finding_row(title="AnchoredActionable", finding_type="N+1 Query",
		             severity="High", callsite_filename="apps/myapp/x.py"),
		obs,
	)
	with patch("optimus.settings.get_ignored_apps", return_value=()):
		html = renderer.render(doc, recordings=[])

	assert "AnchoredActionable" in html          # actionable anchored finding
	assert "WorkerSwapObservation" in html       # observational anchorless finding surfaces
	# Both count toward the "Issues found" stat card: 2 high, not 1.
	assert "2 high-severity findings" in html


def test_observations_mixed_callsite_buckets_render():
	"""m1: when observations contain both an anchored and an anchorless finding,
	observational_findings_by_app has more than one bucket; both must render."""
	from optimus import renderer

	anchorless_obs = types.SimpleNamespace()
	anchorless_obs.finding_type = "Memory Pressure"
	anchorless_obs.severity = "Low"
	anchorless_obs.title = "AnchorlessObservation"
	anchorless_obs.customer_description = "desc"
	anchorless_obs.affected_count = 1
	anchorless_obs.action_ref = ""
	anchorless_obs.estimated_impact_ms = 0
	anchorless_obs.technical_detail_json = json.dumps({})

	doc = _fake_session_doc_with_findings(
		_finding_row(title="AnchoredObservation", finding_type="Repeated Hot Frame",
		             severity="Medium", callsite_filename="apps/myapp/hot.py"),
		anchorless_obs,
	)
	html = renderer.render(doc, recordings=[])

	assert "AnchoredObservation" in html
	assert "AnchorlessObservation" in html
	# Two buckets (length>1) render per-app headers, so the anchorless
	# observation surfaces under the "Other (no callsite)" bucket header.
	assert "Other (no callsite)" in html


def test_actionable_no_callsite_does_not_inflate_issues_found():
	"""Complement: an ACTIONABLE finding with no callsite is dropped as noise,
	so it must NOT inflate the 'Issues found' count or severity breakdown."""
	from unittest.mock import patch

	from optimus import renderer

	act_no_cs = types.SimpleNamespace()
	act_no_cs.finding_type = "N+1 Query"  # actionable type
	act_no_cs.severity = "High"
	act_no_cs.title = "ActionableNoCallsite"
	act_no_cs.customer_description = "desc"
	act_no_cs.affected_count = 1
	act_no_cs.action_ref = ""
	act_no_cs.estimated_impact_ms = 10
	act_no_cs.technical_detail_json = json.dumps({})

	doc = _fake_session_doc_with_findings(
		_finding_row(title="AnchoredActionable", finding_type="N+1 Query",
		             severity="High", callsite_filename="apps/myapp/x.py"),
		act_no_cs,
	)
	with patch("optimus.settings.get_ignored_apps", return_value=()):
		html = renderer.render(doc, recordings=[])

	assert "AnchoredActionable" in html            # the anchored one renders
	assert "ActionableNoCallsite" not in html      # the no-callsite actionable one is dropped
	# Only the anchored finding counts: 1 high, not 2.
	assert "1 high-severity finding" in html
	assert "2 high-severity" not in html


def test_observations_also_bucketed_by_app():
	"""The Observations subsection must get the same per-app wrapper
	when it contains findings from multiple frameworks (frappe + erpnext)."""
	from unittest.mock import patch as _patch

	from optimus import renderer

	# Framework N+1 (observational) findings from two different
	# framework apps, so we get multiple buckets inside Observations.
	frappe_obs = _finding_row(
		finding_type="Framework N+1",
		title="Framework loop in frappe",
		impact=40.0,
		callsite_filename="frappe/model/document.py",
	)
	erpnext_obs = _finding_row(
		finding_type="Framework N+1",
		title="Framework loop in erpnext",
		impact=20.0,
		callsite_filename="apps/erpnext/erpnext/foo.py",
	)
	doc = _fake_session_doc_with_findings(frappe_obs, erpnext_obs)

	# v0.13.x: the default seed (frappe + erpnext in ignored_apps) would
	# filter these test fixtures out. Override to () so the test exercises
	# the multi-app bucket case independent of the new default.
	with _patch("optimus.settings.get_ignored_apps", return_value=()):
		html = renderer.render(doc, recordings=[])

	# Both framework observations present.
	assert "Framework loop in frappe" in html
	assert "Framework loop in erpnext" in html
	# Both app names appear as bucket headers within Observations.
	assert "frappe" in html
	assert "erpnext" in html


# --------------------------------------------------------------------------
# v0.6.x: "Ignored Apps" exclusion list drop findings whose blame app is in
# Optimus Settings ▸ Apps ▸ Ignored Apps, from BOTH the actionable section
# and Observations. Surfaces a "(N hidden)" note on the report.
# --------------------------------------------------------------------------

from unittest.mock import patch  # noqa: E402


def _three_apps_doc():
	from optimus import renderer  # noqa: F401 exercised via render
	return _fake_session_doc_with_findings(
		_finding_row(title="FrappeFinding", callsite_filename="frappe/model/document.py"),
		_finding_row(title="ErpnextFinding", callsite_filename="apps/erpnext/erpnext/x.py"),
		_finding_row(title="MyappFinding", callsite_filename="apps/myapp/myapp/foo.py"),
	)


class TestIgnoredAppsFilter:
	def test_empty_ignored_apps_renders_all_findings(self):
		from optimus import renderer

		# v0.13.x: the default seed (frappe + erpnext) would filter the
		# fixture findings out. The test's intent is "empty ignored_apps
		# = nothing filtered" so override the setting to () explicitly.
		with patch("optimus.settings.get_ignored_apps", return_value=()):
			html = renderer.render(_three_apps_doc(), recordings=[])
		assert "FrappeFinding" in html
		assert "ErpnextFinding" in html
		assert "MyappFinding" in html
		# No "(N hidden)" note when nothing was filtered.
		assert "hidden from ignored apps" not in html

	def test_findings_in_ignored_apps_are_dropped_from_report(self):
		from optimus import renderer

		with patch("optimus.settings.get_ignored_apps",
		           return_value=("frappe", "erpnext")):
			html = renderer.render(_three_apps_doc(), recordings=[])

		assert "FrappeFinding" not in html
		assert "ErpnextFinding" not in html
		assert "MyappFinding" in html  # myapp survives
		# The "(N hidden)" note renders with the ignored app names (sorted).
		assert "hidden from ignored apps" in html
		assert "<code>erpnext</code>" in html and "<code>frappe</code>" in html

	def test_singular_word_when_one_finding_hidden(self):
		import re

		from optimus import renderer

		with patch("optimus.settings.get_ignored_apps",
		           return_value=("erpnext",)):
			html = renderer.render(_three_apps_doc(), recordings=[])

		assert "ErpnextFinding" not in html
		assert "FrappeFinding" in html and "MyappFinding" in html
		# "1 finding hidden" singular noun, not "1 findings".
		assert re.search(r">\s*1\s*</strong>\s*finding\b", html)
		assert "1 findings hidden" not in html

	def test_unknown_app_in_ignored_list_drops_nothing(self):
		# If an admin lists an app that doesn't appear in any finding,
		# the filter is a no-op (and there's no spurious "(0 hidden)" note).
		from optimus import renderer

		with patch("optimus.settings.get_ignored_apps",
		           return_value=("not_an_app_xyzq",)):
			html = renderer.render(_three_apps_doc(), recordings=[])
		assert "FrappeFinding" in html and "ErpnextFinding" in html and "MyappFinding" in html
		assert "hidden from ignored apps" not in html

	def test_findings_with_no_callsite_are_suppressed_in_render(self):
		"""Findings whose blame app resolves to ``_OTHER_APP_LABEL`` (no resolvable
		callsite) are suppressed from the rendered Findings section: the 'Other
		(no callsite)' bucket is dropped entirely, so even unfiltered no-callsite
		rows don't appear in the HTML."""
		from optimus import renderer

		uncallsite = types.SimpleNamespace()
		uncallsite.finding_type = "N+1 Query"
		uncallsite.severity = "Medium"
		uncallsite.title = "NoCallsiteFinding"
		uncallsite.customer_description = "desc"
		uncallsite.affected_count = 1
		uncallsite.action_ref = ""
		uncallsite.estimated_impact_ms = 10
		uncallsite.technical_detail_json = json.dumps({})
		doc = _fake_session_doc_with_findings(uncallsite,
			_finding_row(title="FrappeFinding", callsite_filename="frappe/handler.py"))

		with patch("optimus.settings.get_ignored_apps",
		           return_value=("frappe",)):
			html = renderer.render(doc, recordings=[])

		assert "FrappeFinding" not in html
		# v0.7.x: dropped along with the 'Other (no callsite)' bucket.
		assert "NoCallsiteFinding" not in html

	def test_severity_counts_reflect_the_kept_set(self):
		# The "Issues found" stat card sums to the kept count, not the total.
		# Build 3 high-severity findings (one per app); ignore frappe+erpnext;
		# the card should show "1" (myapp survives) not "3".

		from optimus import renderer

		doc = _fake_session_doc_with_findings(
			_finding_row(title="F", severity="High", callsite_filename="frappe/x.py"),
			_finding_row(title="E", severity="High", callsite_filename="apps/erpnext/erpnext/x.py"),
			_finding_row(title="M", severity="High", callsite_filename="apps/myapp/myapp/x.py"),
		)
		with patch("optimus.settings.get_ignored_apps",
		           return_value=("frappe", "erpnext")):
			html = renderer.render(doc, recordings=[])
		# Only "M" survives; the Issues-found stat card's value is "1".
		assert re.search(
			r'Issues found</div>\s*<div class="kpi-value[^"]*">1</div>\s*<div class="kpi-sub">1 high</div>',
			html,
		)
		assert "3 high" not in html
