# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Delete the stored value of the removed Skip Users setting.

Prints how many users were on the list (never their names), because they are recorded from now
on when they start a session. It runs before the model sync: a later patch that saves Optimus
Settings drops the rows of removed fields. The count would then be lost."""

import frappe

from optimus.settings import _parse_skip_list


def execute():
	stored = frappe.db.get_singles_dict("Optimus Settings").get("skip_users")
	users = set(_parse_skip_list(stored))
	if users:
		print(
			f"Optimus removed the Skip Users setting. It listed {len(users)} user(s), who are now recorded "
			"when they start a session. Use Skip Request Paths to leave out calls by address."
		)
	frappe.db.delete("Singles", {"doctype": "Optimus Settings", "field": "skip_users"})
