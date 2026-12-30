# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""DDL in a ``frappe.db`` call is blocked when the statement is split over several
source lines, where the line-based DDL check cannot read it."""

import json

import pytest

from optimus import ai_guardrails, ai_prompts
from optimus.renderer import finding_enrichment
from optimus.tests.test_renderer_structure_snapshot import _finding

SPLIT_DDL = [
	'frappe.db.sql("ALTER TABLE `tabSales Invoice` ADD "\n    "INDEX `idx_customer` (customer)")',
	'frappe.db.sql("ALTER TABLE `tabX`\\nADD INDEX idx (c)")',
	'frappe.db.sql("CREATE " "INDEX idx ON `tabX` (c)")',
	'frappe.db.sql_ddl("ALTER TABLE `tabX` ADD "\n    "UNIQUE KEY idx (c)")',
	'frappe.db.sql(f"ALTER TABLE `tab{doctype}` ADD "\n    f"INDEX idx (c)")',
]


def _answer(code: str) -> str:
	return (
		"**Diagnosis**\nThe query scans the table.\n\n**Fix**\n"
		f"```python\n{code}\n```\n\n**Why it works**\nAn index helps.\n\n**Verify**\nRun it again.\n"
	)


@pytest.mark.parametrize("code", SPLIT_DDL)
def test_a_new_answer_with_split_ddl_is_blocked(code):
	violations = ai_guardrails.verify_fix(_answer(code), source_lines=[])

	assert "raw-ddl" in {v.code for v in ai_guardrails.reaskable(violations)}


@pytest.mark.parametrize("code", SPLIT_DDL)
def test_a_stored_answer_with_split_ddl_is_withheld(code):
	stored = {"suggestion": _answer(code), "prompt_version": ai_prompts.PROMPT_VERSION}

	assert ai_prompts.fix_state(stored)[0] == ai_prompts.FIX_OUTDATED
	finding = finding_enrichment._finding_to_dict(_finding(llm_fix_json=json.dumps(stored)))
	assert "raw-ddl" in finding["llm_fix"]["policy_codes"]
	assert "frappe.db.sql" not in finding["llm_fix"]["suggestion_html"]
	assert "Code withheld" in finding["llm_fix"]["suggestion_html"]
