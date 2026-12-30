# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Form-data rows that keep a secret under a value key, named by a field, key or
parameter column, are masked like the SQL masker masks them."""

import json

import pytest

from optimus.redaction import redact_sensitive


@pytest.mark.parametrize("row, secret", [
	({"fieldname": "api_key", "value": "S3CRET-A"}, "S3CRET-A"),
	({"key": "Authorization", "value": "Bearer sk_live_abc"}, "sk_live_abc"),
	({"parameter": "api_key", "value": "S3CRET-B"}, "S3CRET-B"),
	({"field": "api_secret", "value": "S3CRET-C"}, "S3CRET-C"),
	({"defkey": "smtp_password", "defvalue": "S3CRET-D"}, "S3CRET-D"),
])
def test_a_secret_named_by_its_row_is_masked(row, secret):
	out = redact_sensitive({"rows": [row]})

	assert secret not in json.dumps(out)
	name, value_key = list(row.values())[0], list(row)[1]
	assert out["rows"][0][value_key] == f"<REDACTED:{name}>"


def test_a_webhook_header_row_in_a_saved_doc_is_masked():
	doc = {"doctype": "Webhook", "webhook_headers": [{"key": "Authorization", "value": "Bearer sk_live_abc"}]}

	out = redact_sensitive({"doc": json.dumps(doc), "action": "Save"})

	assert "sk_live_abc" not in json.dumps(out)


@pytest.mark.parametrize("name", ["X-Auth", "Ocp-Apim-Subscription-Key"])
def test_a_secret_header_name_is_masked_in_a_webhook_header_row(name):
	row = {"doctype": "Webhook Header", "key": name, "value": "S3CRET-H"}

	out = redact_sensitive({"doc": json.dumps({"webhook_headers": [row]})})

	assert "S3CRET-H" not in json.dumps(out)


def test_an_ordinary_pair_is_left_alone():
	payload = {"rows": [{"key": "color", "value": "red"}, {"parameter": "limit", "value": 20}]}

	assert redact_sensitive(payload) == payload


def test_a_header_style_name_outside_a_webhook_header_row_is_left_alone():
	payload = {"rows": [{"doctype": "DocField", "key": "foreign_key", "value": "customer"}]}

	assert redact_sensitive(payload) == payload


def test_an_extra_key_from_settings_masks_its_pair():
	payload = {"rows": [{"key": "pan_number", "value": "ABCDE1234F"}]}

	out = redact_sensitive(payload, extra_keys=("pan_number",))

	assert out["rows"][0]["value"] == "<REDACTED:pan_number>"
	assert payload["rows"][0]["value"] == "ABCDE1234F"
