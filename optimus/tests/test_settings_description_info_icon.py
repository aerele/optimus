"""Settings fields show their description behind the small info icon, like ERPNext's settings pages."""

import json
from pathlib import Path

import pytest

DOCTYPES = Path(__file__).resolve().parents[1] / "optimus/doctype"
LAYOUT = {"Section Break", "Column Break", "Tab Break", "HTML", "Heading", "Button"}


def _fields(doctype):
	path = DOCTYPES / doctype / f"{doctype}.json"
	return json.loads(path.read_text())["fields"]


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
