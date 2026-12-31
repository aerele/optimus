# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Header and request parameter values that Frappe and ERPNext keep beside a name the user
types. No list of names can say which of them are secret, so every value is masked, in
recorded SQL and in form data."""

import json

import pytest

from optimus import redaction
from optimus.redaction import redact_sensitive
from optimus.tests.test_sql_redaction_corpus import M, P, R, S, _sql_text, _version_data, check, run

QUOTES = ((M, "`"), (P, '"'))
# Ordinary names, custom names no name list knows, and listed ones.
HEADER_NAMES = (
	"X-Auth", "X-Master-Key", "Ocp-Apim-Subscription-Key", "X-API", "X-Pass", "X-Access-Code",
	"Content-Type", "Authorization",
)


def _both_dialects(statements):
	return [
		(dialect, sql.replace("`", quote), [kept.replace("`", quote) for kept in kept_list])
		for dialect, quote in QUOTES
		for sql, kept_list in statements
	]


@pytest.mark.parametrize("name", HEADER_NAMES)
@pytest.mark.parametrize(("dialect", "quote"), QUOTES)
def test_a_saved_header_is_masked_whatever_it_is_called(name, dialect, quote):
	update = f"UPDATE `tabWebhook Header` SET `modified`='KEEP1', `key`='{name}', `value`='{S}' WHERE `name`='h1'"
	insert = (
		"INSERT INTO `tabWebhook Header` (`name`, `key`, `value`, `parentfield`) "
		f"VALUES ('h1', '{name}', '{S}', 'webhook_headers')"
	)

	check(dialect, update.replace("`", quote), [S], [f"'{name}'", "'KEEP1'", "'h1'"])
	check(dialect, insert.replace("`", quote), [S], [f"'{name}'", "'h1'", "'webhook_headers'"])


STATEMENTS = [
	# bulk_insert
	(
		"INSERT INTO `tabWebhook Header` (`name`,`key`,`value`) VALUES "
		f"('h1','X-Tenant','{S}1'),('h2','Accept','{S}2') ON DUPLICATE KEY UPDATE `name`=`name`",
		["'h1'", "'h2'", "'X-Tenant'", "'Accept'"],
	),
	# bulk_update
	(
		"UPDATE `tabWebhook Header` SET `value`=CASE WHEN `name`='h1' THEN "
		f"'{S}1' WHEN `name`='h2' THEN '{S}2' ELSE `value` END WHERE `name` IN ('h1','h2')",
		["'h1'", "'h2'"],
	),
	("UPDATE `tabWebhook Header` SET `value`='" + S + "' WHERE `name`='h1'", ["'h1'"]),
	(f"UPDATE `tabWebhook Header` SET `value`='x{S}' WHERE `value`='{S}'", []),
	(f"SELECT `name` FROM `tabWebhook Header` WHERE `value`='{S}' AND `key`='X-Auth'", ["'X-Auth'"]),
	(f"SELECT `name` FROM `tabWebhook Header` WHERE '{S}'=`value` AND `parent`='KEEP1'", ["'KEEP1'"]),
	(f"SELECT `name` FROM `tabWebhook Header` WHERE `value` IN ('{S}','{S}2') LIMIT 1", []),
	(f"SELECT `name` FROM `tabWebhook Header` WHERE `value` LIKE '{S}%'", []),
	(f"SELECT `name` FROM `tabWebhook Header` WHERE (`key`, `value`) = ('X-Auth', '{S}')", []),
	(f"DELETE FROM `tabWebhook Header` WHERE `value`='{S}'", []),
	(f"DELETE FROM `tabWebhook Header` WHERE `parent`='KEEP1' AND `value` NOT IN ('{S}')", ["'KEEP1'"]),
	# joins and aliases
	(
		"SELECT `w`.`name` FROM `tabWebhook` `w` JOIN `tabWebhook Header` `h` ON `h`.`parent`=`w`.`name` "
		f"WHERE `w`.`webhook_doctype`='KEEP1' AND `h`.`value`='{S}'",
		["'KEEP1'"],
	),
	(f"SELECT 1 FROM `tabWebhook Header` WHERE `tabWebhook Header`.`value`='{S}'", []),
	# schema-qualified
	(f"UPDATE `_1abc`.`tabWebhook Header` SET `value`='{S}' WHERE `name`='h1'", ["'h1'"]),
	(f"SELECT 1 FROM `public`.`tabWebhook Header` AS h WHERE h.value = '{S}'", []),
	# the other tables that keep a value beside a name the user types
	(
		"INSERT INTO `tabSMS Parameter` (`name`,`parameter`,`value`,`header`) VALUES "
		f"('p1','authkey','{S}',0),('p2','route','{S}2',1)",
		["'p1'", "'authkey'", "'route'"],
	),
	(f"UPDATE `tabSMS Parameter` SET `parameter`='user', `value`='{S}' WHERE `name`='p1'", ["'user'"]),
	(f"UPDATE `tabQuery Parameters` SET `key`='audience', `value`='{S}' WHERE `name`='q1'", ["'audience'"]),
	(
		"INSERT INTO `tabCurrency Exchange Settings Details` (`name`,`key`,`value`) "
		f"VALUES ('c1','app_id','{S}')",
		["'c1'", "'app_id'"],
	),
]


@pytest.mark.parametrize(("dialect", "sql", "kept"), _both_dialects(STATEMENTS))
def test_every_value_in_a_statement_on_a_header_table_is_masked(dialect, sql, kept):
	check(dialect, sql, [S], kept)
	assert redaction.sql_names_hit(sql)
	assert S not in redaction.redact_sql_literals(sql)


def test_masked_text_is_exact():
	sql = f"UPDATE `tabWebhook Header` SET `key`='X-Auth', `value`='{S}' WHERE `name`='h1'"

	assert run(sql)[0] == f"UPDATE `tabWebhook Header` SET `key`='X-Auth', `value`={R} WHERE `name`='h1'"


@pytest.mark.parametrize(("table", "column"), [
	("tabWebhook Request Log", "headers"), ("tabIntegration Request", "request_headers"),
])
@pytest.mark.parametrize(("dialect", "quote"), QUOTES)
def test_headers_logged_as_one_json_text_are_masked(table, column, dialect, quote):
	headers = _sql_text(dialect, json.dumps({"X-Auth": S}, indent=1))
	insert = f"INSERT INTO `{table}` (`name`,`url`,`{column}`) VALUES ('r1','KEEP1',{{}})"
	update = f"UPDATE `{table}` SET `{column}`={{}} WHERE `name`='r1'"

	check(dialect, insert.replace("`", quote).format(headers), [S], ["'r1'", "'KEEP1'"])
	check(dialect, update.replace("`", quote).format(headers), [S], ["'r1'"])


def _deleted_webhook():
	rows = [{"doctype": "Webhook Header", "key": "X-Auth", "value": S}]
	return json.dumps({"doctype": "Webhook", "webhook_headers": rows}, indent=1, sort_keys=True)


def _version_of(field):
	return _version_data(row_changed=[[field, 0, "ab12", [["value", "old" + S, "new" + S]]]])


@pytest.mark.parametrize(("table", "doctype", "data"), [
	("tabDeleted Document", "Webhook", _deleted_webhook()),
	("tabVersion", "SMS Settings", _version_of("parameters")),
	("tabVersion", "Connected App", _version_of("query_parameters")),
	("tabVersion", "Currency Exchange Settings", _version_of("req_params")),
])
@pytest.mark.parametrize(("dialect", "quote"), QUOTES)
def test_the_copy_a_parent_keeps_of_those_rows_is_masked(table, doctype, data, dialect, quote):
	sql = f"INSERT INTO `{table}` (`name`,`ref_doctype`,`data`) VALUES ('v1','{doctype}',{{}})"
	sql = sql.replace("`", quote).format(_sql_text(dialect, data))

	check(dialect, sql, [S], ["'v1'", f"'{doctype}'"])
	assert redaction.sql_names_hit(sql)


@pytest.mark.parametrize("sql", [
	"UPDATE `tabSingles` SET `value`='KEEP1' WHERE `doctype`='System Settings' AND `field`='country'",
	"SELECT `name` FROM `tabDefaultValue` WHERE `defvalue`='KEEP1' AND `parent`='__default'",
	"UPDATE `tabItem Attribute Value` SET `attribute_value`='KEEP1', `value`='KEEP2' WHERE `name`='a'",
	"SELECT `value` FROM `tabProperty Setter` WHERE `value`='KEEP1'",
	"SELECT * FROM `tabWebhook Header` WHERE `parent`='HOOK' AND `parentfield`='webhook_headers'",
	"SELECT `name` FROM `tabWebhook Request Log` WHERE `webhook`='KEEP1'",
	"INSERT INTO `tabDeleted Document` (`name`,`data`) VALUES ('d1','{\"value\": \"KEEP1\"}')",
	"INSERT INTO `tabVersion` (`ref_doctype`,`data`) VALUES ('Quality Feedback','{\"parameters\": [\"value\", 1]}')",
])
def test_value_columns_of_other_tables_stay_byte_identical(sql):
	assert run(sql, M) == (sql, False)


@pytest.mark.parametrize(("dialect", "quote"), QUOTES)
def test_a_header_statement_cut_by_the_recorder_never_shows_the_value(dialect, quote):
	note = f"{redaction.SQL_TRUNCATION_MARKER} at 90 of 900 characters]"
	rows = f"INSERT INTO `tabWebhook Header` (`key`,`value`) VALUES ('X-A','{S}'),('X-B','{S}".replace("`", quote)
	after_a_value = f"UPDATE `tabWebhook Header` SET `value`='{S}'".replace("`", quote)

	for cut in (rows, f"{rows}\n{note}"):
		assert run(cut, dialect) == (redaction.OMITTED_SQL, True)
	assert S not in run(f"{after_a_value}\n{note}", dialect)[0]
	assert S not in run(f"{rows}'),\n{note}", dialect)[0]


def test_an_insert_without_a_column_list_masks_every_literal():
	out, all_masked = run(f"INSERT INTO `tabWebhook Header` VALUES ('h1','X-Auth','{S}')")

	assert all_masked and S not in out


def test_the_ai_gate_passes_a_header_statement_with_no_value():
	assert not redaction.sql_names_hit("SELECT * FROM `tabWebhook Header` WHERE `parent`='HOOK'")


def test_settings_extras_still_apply_on_a_header_table():
	sql = f"UPDATE `tabWebhook Header` SET `value`='{S}1', `pan_number`='{S}2'"

	assert S not in run(sql, extras=("pan_number",))[0]


# --- form data ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", HEADER_NAMES + ("app_id",))
@pytest.mark.parametrize(("doctype", "name_key"), [
	("Webhook Header", "key"),
	("SMS Parameter", "parameter"),
	("Query Parameters", "key"),
	("Currency Exchange Settings Details", "key"),
])
def test_a_saved_row_is_masked_whatever_it_is_called(doctype, name_key, name):
	row = {"doctype": doctype, name_key: name, "value": S}

	out = redact_sensitive({"doc": json.dumps({"rows": [row]})})

	assert json.loads(out["doc"])["rows"][0] == {
		"doctype": doctype, name_key: name, "value": f"<REDACTED:{name}>"
	}


@pytest.mark.parametrize(("field", "name_key"), [
	("webhook_headers", "key"),
	("parameters", "parameter"),
	("query_parameters", "key"),
	("req_params", "key"),
])
def test_rows_sent_without_a_doctype_are_masked(field, name_key):
	# REST create and update, and set_value of the parent, send the rows with no doctype.
	rows = [{name_key: "X-Tenant", "value": S}]
	payloads = (
		redact_sensitive({field: rows})[field],
		json.loads(redact_sensitive({field: json.dumps(rows)})[field]),
		redact_sensitive({"doctype": "Any", "name": "A", "fieldname": field, "value": rows})["value"],
	)

	for out in payloads:
		assert out == [{name_key: "X-Tenant", "value": "<REDACTED:X-Tenant>"}]
	assert rows[0]["value"] == S


def test_a_partial_header_row_is_masked():
	out = redact_sensitive({"webhook_headers": [{"name": "h1", "value": S}]})

	assert out == {"webhook_headers": [{"name": "h1", "value": "<REDACTED:value>"}]}


@pytest.mark.parametrize("payload", [
	{"parameters": [{"name": "region", "value": "south"}]},
	{"parameters": {"value": "south"}},
	{"fieldname": "parameters", "value": "south"},
	{"rows": [{"key": "Content-Type", "value": "application/json"}]},
	{"doctype": ["Webhook Header"], "value": "south"},
])
def test_other_rows_are_left_alone(payload):
	assert redact_sensitive(payload) == payload
