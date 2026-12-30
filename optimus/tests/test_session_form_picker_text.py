# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""The line profiling picker dialog and start alert show escaped, correctly filled text.

Runs the real form script in node with a stubbed Frappe: the dialog's configuration and
the alert's message are captured and checked, so a lost escape or swapped {0}/{1} fails.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

SOURCE = Path(__file__).parents[1] / "optimus/doctype/optimus_session/optimus_session.js"

SCRIPT = r"""
const vm = require("node:vm"), fs = require("node:fs");
const MAP = {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;", "`": "&#x60;", "=": "&#x3D;"};
const out = {dialogs: [], alerts: [], indicators: [], hidden: 0, calls: []};
let reply = null, refused = false, held = null;
function Dialog(config) {
  out.dialogs.push(config);
  this.show = () => {};
  this.hide = () => { out.hidden++; };
  this.get_primary_btn = () => "primary button";
  this.$wrapper = {find: () => ({each: () => {}})};
}
const ctx = {
  __: (t, a = []) => t.replace(/\{(\d+)\}/g, (_, n) => a[n]),
  frappe: {ui: {form: {on: () => {}}, Dialog}, realtime: {on: () => {}},
    utils: {escape_html: (s) => String(s).replace(/[&<>"'`=]/g, (c) => MAP[c])},
    show_alert: (a) => out.alerts.push(a),
    call: (c) => {
      out.calls.push({method: c.method, btn: c.btn, hidden_before: out.hidden});
      const finish = () => {
        if (refused) c.error && c.error({}); else c.callback({message: reply});
        c.always && c.always({});
      };
      if (held) held.push(finish); else finish();
    }},
};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
const job = JSON.parse(process.argv[2]);
const frm = {doc: {session_uuid: "s1"}, dashboard: {add_indicator: (t) => out.indicators.push(t)}};
if (job.dialog) ctx.show_phase2_dialog(frm, job.dialog);
if (job.start) { reply = job.start; ctx.start_phase2(frm, [], true); }
if (job.run) {
  ctx.show_phase2_dialog(frm, {});
  reply = job.run.reply;
  refused = !!job.run.refused;
  const submit = () => out.dialogs.at(-1).primary_action({freeform: "my_app.api.slow", auto_expand: 1});
  if (job.run.twice) held = [];
  submit();
  if (job.run.twice) {
    submit();  // Ctrl+S again before the answer: the button's disabled state does not stop it
    out.calls_while_waiting = out.calls.length;
    held.shift()();
    held = null;
    submit();
  }
}
process.stdout.write(JSON.stringify(out));
"""

HOSTILE = "<img src=x onerror=alert(1)>"


def _run(job):
	node = shutil.which("node")
	if not node:
		pytest.skip("node not installed")
	result = subprocess.run(
		[node, "-e", SCRIPT, str(SOURCE), json.dumps(job)], capture_output=True, text=True, timeout=60
	)
	assert result.returncode == 0, result.stderr
	return json.loads(result.stdout)


def _field(dialog, name):
	return next(f for f in dialog["fields"] if f["fieldname"] == name)


def test_intro_marks_only_these_in_bold_and_leaves_no_placeholder():
	[dialog] = _run({"dialog": {}})["dialogs"]
	html = _field(dialog, "intro_html")["options"]
	assert "<strong>only these</strong> functions during your next reproduction" in html
	assert "{0}" not in html and "\x00" not in html


def test_empty_state_hint_is_escaped_text():
	[dialog] = _run({"dialog": {"diagnostic": {"hint": HOSTILE}}})["dialogs"]
	html = _field(dialog, "empty_state_html")["options"]
	assert "<img" not in html and "&lt;img" in html


def test_framework_label_gets_the_count():
	candidate = {"dotted_path": "frappe.a", "app": "frappe"}
	[dialog] = _run({"dialog": {"candidates": [candidate], "observations": [candidate, candidate]}})[
		"dialogs"
	]
	assert _field(dialog, "framework_section")["label"].startswith("+ 2 framework frames")


def _started(expansions, resolved=1):
	return {
		"run_uuid": "abcdef0123",
		"resolved_picks": [{"eligible": True}] * resolved,
		"expansions": expansions,
	}


def test_alert_fills_name_before_count_and_escapes_the_function_name():
	chain = {"original": f"app.mod.{HOSTILE}", "chain": [1, 2, 3]}
	[alert] = _run({"start": _started([chain, chain])})["alerts"]
	message = alert["message"]
	assert "<img" not in message
	assert "Auto-expanded &lt;img src&#x3D;x onerror&#x3D;alert(1)&gt; → 3 functions (+ 1 more)" in message


def test_alert_with_one_expansion_has_no_more_suffix():
	[alert] = _run({"start": _started([{"original": "app.mod.fn", "chain": [1, 2]}], resolved=2)})["alerts"]
	assert "started instrumenting 2 functions." in alert["message"]
	assert alert["message"].endswith("Auto-expanded fn → 2 functions")


def test_the_picker_closes_once_the_run_has_started():
	out = _run({"run": {"reply": _started([])}})

	assert out["calls"] == [
		{"method": "optimus.api.start_line_profile_pass", "btn": "primary button", "hidden_before": 0}
	]
	assert out["hidden"] == 1


@pytest.mark.parametrize("job", [{"refused": True}, {"reply": None}], ids=["refused", "empty reply"])
def test_the_picker_keeps_the_picks_when_the_run_does_not_start(job):
	assert _run({"run": job})["hidden"] == 0


def test_a_second_submit_waits_for_the_answer_to_the_first():
	out = _run({"run": {"twice": True, "refused": True}})

	assert out["calls_while_waiting"] == 1
	assert len(out["calls"]) == 2  # after a refused start the picks can be sent again

