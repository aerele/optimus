"""Settings fields show their description behind the small info icon, like ERPNext's settings pages."""

import json
from pathlib import Path

import pytest

DOCTYPES = Path(__file__).resolve().parents[1] / "optimus/doctype"
LAYOUT = {"Section Break", "Column Break", "Tab Break", "HTML", "Heading", "Button"}


def _fields(doctype):
	path = DOCTYPES / doctype / f"{doctype}.json"
	return json.loads(path.read_text())["fields"]  # test-lint: repo-read-ok Frappe loads this doctype JSON


@pytest.mark.parametrize("doctype", ["optimus_settings", "optimus_tracked_app"])
def test_every_described_field_uses_the_info_icon(doctype):
	missing = [
		f["fieldname"]
		for f in _fields(doctype)
		if f["fieldtype"] not in LAYOUT and f.get("description") and not f.get("show_description_on_click")
	]
	assert not missing, f"set show_description_on_click on {missing} so the description sits behind the info icon"


def test_section_intro_text_stays_inline():
	"""A section's own text is layout, not a field description, so it is not turned into an icon."""
	flagged = [f["fieldname"] for f in _fields("optimus_settings") if f["fieldtype"] in LAYOUT and f.get("show_description_on_click")]
	assert not flagged


def _by_name(doctype):
	return {f["fieldname"]: f for f in _fields(doctype)}


def test_paragraphs_the_field_descriptions_cover_are_gone():
	"""These section intros only repeated what the field descriptions say; their one unique fact moved into a field."""
	fields = _by_name("optimus_settings")
	repeated = {
		"skip_description", "capacity_description", "display_filters_description",
		"thresholds_description", "severity_description", "phase2_description",
	}
	assert not repeated & set(fields)
	assert "admin endpoints are always skipped" in fields["skip_request_paths"]["description"]


def test_paragraphs_no_field_description_covers_stay():
	"""The two Apps lists have no field descriptions of their own, so their paragraphs stay."""
	fields = _by_name("optimus_settings")
	for name in (
		"apps_description_tracked", "apps_description_ignored",
	):
		assert fields[name]["fieldtype"] == "HTML", name


def test_preset_description_says_it_updates_the_other_fields():
	fields = _by_name("optimus_settings")
	assert not {
		"redaction_description", "sensitivity_description", "ai_description", "ai_privacy_description",
	} & set(fields)
	text = fields["config_profile"]["description"]
	assert "updates all the other fields" in text
	assert "Custom" in text


def test_the_skip_users_field_and_its_column_are_gone():
	assert not {"skip_users", "column_break_skip"} & set(_by_name("optimus_settings"))


def test_field_order_matches_the_fields():
	# test-lint: repo-read-ok Frappe loads this doctype JSON
	doc = json.loads((DOCTYPES / "optimus_settings" / "optimus_settings.json").read_text())
	assert set(doc["field_order"]) == {f["fieldname"] for f in doc["fields"]}
	assert len(doc["field_order"]) == len(set(doc["field_order"]))
