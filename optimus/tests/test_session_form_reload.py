# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""A reload after a background action must not discard the Session form's unsaved edits."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

SOURCE = Path(__file__).parents[1] / "optimus/doctype/optimus_session/optimus_session.js"

# Runs the three actions on a clean and on an edited form, and prints what each did.
SCRIPT = r"""
const vm = require("node:vm"), fs = require("node:fs");
const calls = [], alerts = [];
let stopped = 0;
const ctx = {__: (t) => t, setInterval: () => 1, clearInterval: (id) => { if (id) stopped++; },
  frappe: {ui: {form: {on: () => {}}}, realtime: {on: () => {}}, utils: {escape_html: (s) => s},
    call: (c) => calls.push(c), confirm: (msg, yes) => yes(), show_alert: (a) => alerts.push(a.message)}};
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
for (const name of ["_phase2_armed_banner", "_phase2_not_armed_banner", "_single_banner", "_drain_banner",
                    "_drop_foreign_not_armed_banner", "_phase2_skipped_banner"]) ctx[name] = () => null;

function form(dirty, status, runs) {
  const frm = {reloads: 0, buttons: {}, is_new: () => false, is_dirty: () => dirty, reload_doc: () => { frm.reloads++; },
    doc: {session_uuid: "s", status, phase_2_runs: runs, __onload: {optimus_can_act: true}}};
  frm.add_custom_button = (label, fn) => { frm.buttons[label] = fn; return {removeClass: () => ({addClass: () => {}})}; };
  ctx.cur_frm = frm;
  return frm;
}
const actions = {
  stop: (dirty) => {
    const frm = form(dirty, "Ready", [{run_uuid: "r1", status: "Recording"}]);
    ctx.render_phase2_button(frm);
    frm.buttons["Stop Line Profiling Run"]();
    return [frm, {}];
  },
  force_stop: (dirty) => {
    const frm = form(dirty, "Ready", []);
    ctx.render_phase2_button(frm);
    frm.buttons["Force Stop Stuck Run"]();
    return [frm, {cleared_active_flag: true}];
  },
  drain: (dirty) => {
    const frm = form(dirty, "Capturing Background Jobs", []);
    ctx.render_drain_progress(frm);
    return [frm, {status: "Analyzing"}];
  },
};

const out = {};
for (const [name, act] of Object.entries(actions)) {
  for (const dirty of [false, true]) {
    const [frm, message] = act(dirty);
    alerts.length = stopped = 0;
    calls.pop().callback({message});
    out[`${name}:${dirty ? "dirty" : "clean"}`] = {reloads: frm.reloads, alerts: [...alerts], stopped};
  }
}
process.stdout.write(JSON.stringify(out));
"""

ACTIONS = ("stop", "force_stop", "drain")
KEPT = "The form was not reloaded because you have unsaved edits. Copy them, then reload the form to see the latest data."


@pytest.fixture(scope="module")
def runs():
	node = shutil.which("node")
	if not node:
		pytest.skip("node not installed")
	result = subprocess.run([node, "-e", SCRIPT, str(SOURCE)], capture_output=True, text=True, timeout=60)
	assert result.returncode == 0, result.stderr
	return json.loads(result.stdout)


@pytest.mark.parametrize("action", ACTIONS)
def test_a_clean_form_reloads(runs, action):
	assert runs[f"{action}:clean"]["reloads"] == 1
	assert KEPT not in runs[f"{action}:clean"]["alerts"]


@pytest.mark.parametrize("action", ACTIONS)
def test_an_edited_form_is_kept_and_says_so(runs, action):
	edited = runs[f"{action}:dirty"]
	assert edited["reloads"] == 0
	assert edited["alerts"][-1] == KEPT
	# Nothing may claim the edits or the results were saved: saving now can fail on a stale timestamp.
	assert not [a for a in edited["alerts"] if "saved." in a]


def test_an_edited_form_is_told_nothing_that_the_kept_edits_contradict(runs):
	# Force Stop with nothing stuck changes nothing, and Stop cannot refresh a form it does not reload.
	for action in ACTIONS:
		for alert in runs[f"{action}:dirty"]["alerts"]:
			assert "changed on the server" not in alert and "will refresh" not in alert


def test_stop_promises_the_refresh_only_on_a_clean_form(runs):
	assert "Line profiling stopped. Analyzing now." in runs["stop:dirty"]["alerts"]
	assert any("will refresh when ready" in alert for alert in runs["stop:clean"]["alerts"])


def test_the_drain_poll_stops_even_when_the_form_is_not_reloaded(runs):
	assert runs["drain:dirty"]["stopped"] == 1
