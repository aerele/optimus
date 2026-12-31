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


@pytest.mark.parametrize("name", ["X-Auth", "Ocp-Apim-Subscription-Key"])
@pytest.mark.parametrize("as_text", [False, True], ids=["rows", "rows as JSON text"])
def test_a_secret_header_sent_without_a_row_doctype_is_masked(name, as_text):
	# REST create and update of a Webhook send the child rows with no doctype.
	rows = [{"key": "Content-Type", "value": "application/json"}, {"key": name, "value": "S3CRET-R"}]
	payload = {"webhook_headers": json.dumps(rows) if as_text else rows}

	out = redact_sensitive(payload)["webhook_headers"]

	out = json.loads(out) if as_text else out
	assert [row["value"] for row in out] == ["<REDACTED:Content-Type>", f"<REDACTED:{name}>"]
	assert rows[1]["value"] == "S3CRET-R"


@pytest.mark.parametrize("value", ["not json", "[1, 2]", "", None, ["text"]])
def test_webhook_headers_of_another_shape_are_left_alone(value):
	assert redact_sensitive({"webhook_headers": value}) == {"webhook_headers": value}


@pytest.mark.parametrize("payload", [
	{"fieldname": "value", "value": "Bearer S3CRET-S"},
	{"fieldname": {"value": "Bearer S3CRET-S"}},
	{"fieldname": '{"value": "Bearer S3CRET-S"}'},
], ids=["one field", "a dict of fields", "a dict of fields as text"])
def test_set_value_on_a_webhook_header_row_is_masked(payload):
	# The request names the row, not its header, so the value could be any secret.
	out = redact_sensitive({"doctype": "Webhook Header", "name": "a1b2", **payload})

	assert "S3CRET-S" not in json.dumps(out)


@pytest.mark.parametrize("payload", [
	{"doctype": "Webhook Header", "name": "a1b2", "fieldname": "key", "value": "X-Tenant"},
	{"doctype": "Webhook Header", "name": "a1b2", "fieldname": {"key": "X-Tenant"}},
	{"doctype": "ToDo", "name": "a1b2", "fieldname": "value", "value": "buy milk"},
], ids=["renaming a header", "renaming with a dict", "another doctype"])
def test_other_set_value_calls_are_left_alone(payload):
	assert redact_sensitive(payload) == payload


@pytest.mark.parametrize("name", ["X-Auth", "Ocp-Apim-Subscription-Key"])
@pytest.mark.parametrize("as_text", [False, True], ids=["rows", "rows as JSON text"])
def test_set_value_of_a_webhooks_header_rows_is_masked(name, as_text):
	rows = [{"key": "Content-Type", "value": "application/json"}, {"key": name, "value": "S3CRET-W"}]
	payload = {
		"doctype": "Webhook", "name": "HOOK-1", "fieldname": "webhook_headers",
		"value": json.dumps(rows) if as_text else rows,
	}

	out = redact_sensitive(payload)["value"]

	out = json.loads(out) if as_text else out
	assert [row["value"] for row in out] == ["<REDACTED:Content-Type>", f"<REDACTED:{name}>"]
	assert rows[1]["value"] == "S3CRET-W"


def test_a_bulk_update_of_a_header_value_is_masked():
	# frappe.client.bulk_update names each row by docname, not by its header.
	docs = [
		{"doctype": "Webhook Header", "docname": "a1b2", "value": "S3CRET-B"},
		{"doctype": "ToDo", "docname": "t1", "value": "buy milk"},
		{"doctype": "Webhook Header", "docname": "c3d4", "key": "Content-Type", "value": "application/json"},
	]

	out = json.loads(redact_sensitive({"docs": json.dumps(docs)})["docs"])

	assert [row["value"] for row in out] == ["<REDACTED:value>", "buy milk", "<REDACTED:Content-Type>"]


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
