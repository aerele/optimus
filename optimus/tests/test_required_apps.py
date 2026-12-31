# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Installing Optimus must not depend on the GitHub API."""

import pytest

from optimus import hooks


@pytest.mark.parametrize("app", hooks.required_apps)
def test_a_required_app_names_its_organisation(app):
	"""Frappe before 15.99 and 16.5 looks a bare name up through the GitHub API, and the install fails when that is refused."""
	organisation, slash, name = app.partition("/")
	assert organisation and slash and name and "/" not in name


def test_frappe_is_a_required_app():
	assert "frappe/frappe" in hooks.required_apps
