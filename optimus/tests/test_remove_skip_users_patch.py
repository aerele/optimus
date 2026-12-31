# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Tests for the remove_skip_users patch: the Skip Users setting is gone, so its stored value is
deleted and the operator is told how many users were on the list, never who they were."""

import importlib
import sys
import types
from pathlib import Path

import pytest

SKIP_USERS = ("Optimus Settings", "skip_users")
PATCH = "optimus.patches.v0_12_245.remove_skip_users"


@pytest.fixture
def site(monkeypatch):
	"""The patch against a fake ``tabSingles``: ``rows`` maps (doctype, field) to the stored value."""
	rows = {("Optimus Settings", "enabled"): "1", ("Other Settings", "skip_users"): "keep"}

	def get_singles_dict(doctype):
		return {field: value for (owner, field), value in rows.items() if owner == doctype}

	def delete(table, filters):
		assert table == "Singles"
		rows.pop((filters["doctype"], filters["field"]), None)

	stub = types.ModuleType("frappe")
	stub.db = types.SimpleNamespace(get_singles_dict=get_singles_dict, delete=delete)
	monkeypatch.setitem(sys.modules, "frappe", stub)
	sys.modules.pop(PATCH, None)
	yield types.SimpleNamespace(rows=rows, run=importlib.import_module(PATCH).execute)
	sys.modules.pop(PATCH, None)


def test_the_stored_list_is_deleted_and_only_its_size_is_printed(site, capsys):
	site.rows[SKIP_USERS] = "# bots\nbot@example.com\n\n  health@example.com \nbot@example.com\n"

	site.run()

	assert SKIP_USERS not in site.rows
	assert len(site.rows) == 2  # no other setting and no other doctype is touched
	out = capsys.readouterr().out
	assert out.count("\n") == 1
	assert "listed 2 user(s)" in out
	assert "@" not in out  # never a user name


def test_a_second_run_does_nothing(site, capsys):
	site.rows[SKIP_USERS] = "bot@example.com"
	site.run()
	capsys.readouterr()
	before = dict(site.rows)

	site.run()

	assert site.rows == before
	assert capsys.readouterr().out == ""


@pytest.mark.parametrize("stored", [None, "", "# nobody yet\n\n"])
def test_a_list_that_names_nobody_is_cleared_without_a_word(site, capsys, stored):
	site.rows[SKIP_USERS] = stored

	site.run()

	assert SKIP_USERS not in site.rows
	assert capsys.readouterr().out == ""


def test_a_site_that_never_set_the_field_is_fine(site, capsys):
	site.run()

	assert len(site.rows) == 2
	assert capsys.readouterr().out == ""


def test_the_patch_runs_before_the_model_sync():
	# A later patch that saves Optimus Settings drops the rows of removed fields, so the list
	# must be counted before any post_model_sync patch runs.
	# test-lint: repo-read-ok Frappe reads patches.txt to run it
	lines = (Path(__file__).resolve().parents[1] / "patches.txt").read_text().splitlines()
	assert lines.count(PATCH) == 1
	assert lines.index("[pre_model_sync]") < lines.index(PATCH) < lines.index("[post_model_sync]")
