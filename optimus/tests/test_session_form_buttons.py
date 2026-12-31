# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Session action buttons follow the server's can_act decision (form onload optimus_can_act)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from optimus import api

SOURCE = Path(__file__).parents[1] / "optimus/doctype/optimus_session/optimus_session.js"

SCRIPT = r"""
const vm = require("node:vm"), fs = require("node:fs");
let handlers;
const ctx = {__: (t, a = []) => t.replace(/\{(\d+)\}/g, (_, n) => a[n]),
  frappe: {ui: {form: {on: (doctype, h) => { handlers = h; }}}, realtime: {on: () => {}}, utils: {escape_html: (s) => s}}};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
let banner, hint;
ctx._phase2_armed_banner = (frm, html) => { banner = html; };
ctx._single_banner = (frm, id, cls, html) => { if (id === "optimus-phase2-retry-hint") hint = html; return null; };
const retryable = ["run-a", "run-b"];
const onloads = {allowed: {optimus_can_act: true, optimus_phase2_retryable: retryable},
  spent: {optimus_can_act: true, optimus_phase2_retryable: []}, unlisted: {optimus_can_act: true}, refused: {optimus_can_act: false}, empty: {}, missing: undefined};
const out = {};
for (const [status, runs] of [["Ready", [{run_uuid: "run-a", status: "Failed"}, {run_uuid: "run-b", status: "Failed"}]],
                              ["Ready", [{run_uuid: "run-c", status: "Recording"}]], ["Failed", []]]) {
  for (const [name, onload] of Object.entries(onloads)) {
    const labels = [];
    banner = hint = undefined;
    const doc = {session_uuid: "s", status, phase_2_runs: runs};
    if (onload !== undefined) doc.__onload = onload;
    const frm = {is_new: () => false, is_dirty: () => false, doc,
      add_custom_button: (label) => { labels.push(label); return {removeClass: () => ({addClass: () => {}})}; }};
    ctx.render_retry_button(frm); ctx.render_regenerate_report_button(frm); ctx.render_phase2_button(frm);
    out[`${status}:${runs.map((r) => r.status).join(",")}:${name}`] = {labels, banner: banner || null, hint: hint || null};
  }
}
// Frappe reuses the form wrapper: a note left by a Ready session must go when another session opens.
const open = (status, name) => ctx.render_phase2_button({is_new: () => name === "new", is_dirty: () => false,
  doc: {session_uuid: name, status, phase_2_runs: [{run_uuid: "run-x", status: "Failed"}], __onload: onloads.spent},
  add_custom_button: () => ({removeClass: () => ({addClass: () => {}})})});
out.reused = {};
for (const [status, name] of [["Recording", "other"], ["Failed", "other"], ["Ready", "new"]]) {
  open("Ready", "first");
  const before = hint;
  open(status, name);
  out.reused[`${status}:${name}`] = {before, after: hint};
}
// Force Stop: every status a session can have, then a new form.
out.force = {};
for (const status of ["Recording", "Stopping", "Capturing Background Jobs", "Analyzing", "Ready", "Failed"]) {
  for (const [name, onload] of Object.entries(onloads)) {
    const labels = [];
    const doc = {session_uuid: "s", status, phase_2_runs: []};
    if (onload !== undefined) doc.__onload = onload;
    ctx.render_force_stop_button({is_new: () => false, doc, add_custom_button: (label) => labels.push(label)});
    out.force[`${status}:${name}`] = labels;
  }
}
const fresh = [];
ctx.render_force_stop_button({is_new: () => true, doc: {status: "Recording", __onload: onloads.allowed},
  add_custom_button: (label) => fresh.push(label)});
out.force["new form"] = fresh;
// A click: the confirmation, the call and what happens to the form afterwards.
out.clicks = {};
for (const [name, status, dirty] of [["recording", "Recording", false], ["analyzing", "Analyzing", false], ["unsaved", "Stopping", true]]) {
  const seen = {confirm: null, calls: [], reloads: 0, alerts: []};
  let click;
  ctx.frappe.confirm = (message, yes) => { seen.confirm = message; yes(); };
  ctx.frappe.call = (opts) => { seen.calls.push([opts.method, opts.args]); opts.callback({message: {stopped: true}});
    if (opts.always) opts.always(); };
  ctx.frappe.show_alert = (alert) => seen.alerts.push(alert.message);
  ctx.render_force_stop_button({is_new: () => false, is_dirty: () => dirty, reload_doc: () => { seen.reloads += 1; },
    doc: {session_uuid: "s", status, __onload: onloads.allowed}, add_custom_button: (label, fn) => { click = fn; },
    remove_custom_button: () => {}});
  click();
  out.clicks[name] = seen;
}
// One request at a time for each session. The fake server answers only when told to.
out.guard = [];
{
  const sent = [];
  let click, yes, shown;
  ctx.frappe.confirm = (message, confirmed) => { yes = confirmed; };
  ctx.frappe.call = (opts) => sent.push(opts);
  ctx.frappe.show_alert = () => {};
  const frm = {is_new: () => false, is_dirty: () => false, reload_doc: () => {},
    add_custom_button: (label, fn) => { shown = true; click = fn; }, remove_custom_button: () => { shown = false; }};
  // Frappe reuses the form object, and every open or refresh clears the buttons and renders them again.
  const open = (session_uuid) => {
    shown = false;
    frm.doc = {session_uuid, status: "Analyzing", __onload: onloads.allowed};
    ctx.render_force_stop_button(frm);
  };
  const confirm = () => { click(); yes(); };
  // Frappe runs callback on a success only, then always. A refusal and a lost connection run always too.
  const answer = (index, message) => {
    const opts = sent[index];
    if (!opts) return;
    if (message) opts.callback({message});
    if (opts.always) opts.always();
  };
  const step = (name) => out.guard.push([name, sent.map((opts) => opts.args.session_uuid).join(""), shown]);
  open("a"); click(); yes(); yes(); step("two confirms");
  open("a"); step("refresh while in flight");
  open("b"); confirm(); step("another session sends");
  open("a"); step("back while still in flight");
  answer(0); step("refused");
  confirm(); step("sends again after a refusal");
  answer(2); confirm(); step("sends again after a lost connection");
  // The form of "b" stays stale after its success, as it does with unsaved edits.
  open("b"); answer(1, {stopped: true}); step("stopped");
  answer(3); step("an answer for another session");
  open("b"); confirm(); step("sends again after a success");
}
out.refresh = [];
for (const name of Object.keys(ctx).filter((key) => /^(render|subscribe)_/.test(key))) ctx[name] = () => out.refresh.push(name);
handlers.refresh({});
process.stdout.write(JSON.stringify(out));
"""

SESSION_ACTIONS = {"Regenerate Reports", "Retry Analyze", "Run Line-Profile Pass", "Stop Line Profiling Run"}
VIEWERS = ("refused", "empty", "missing")


def _render():
	node = shutil.which("node")
	if not node:
		pytest.skip("node not installed")
	result = subprocess.run([node, "-e", SCRIPT, str(SOURCE)], capture_output=True, text=True, timeout=60)
	assert result.returncode == 0, result.stderr
	return json.loads(result.stdout)


def _session_actions(labels):
	return {label for label in labels if label in SESSION_ACTIONS or label.startswith("Retry ")}


def test_viewer_without_can_act_gets_no_session_actions():
	out = _render()
	for section in ("reused", "force", "clicks", "guard", "refresh"):
		out.pop(section)
	for key, rendered in out.items():
		if key.rsplit(":", 1)[1] in VIEWERS:
			assert _session_actions(rendered["labels"]) == set(), key
	for viewer in VIEWERS:
		assert "Force Stop Stuck Run" in out[f"Ready:Failed,Failed:{viewer}"]["labels"]


def test_viewer_of_a_recording_run_gets_a_note_not_the_stop_instructions():
	out = _render()
	for viewer in VIEWERS:
		banner = out[f"Ready:Recording:{viewer}"]["banner"]
		assert banner == "Line profiling is recording on this session. The session owner can stop it."
	assert "Stop Line Profiling Run" in out["Ready:Recording:allowed"]["banner"]


def test_owner_keeps_every_session_action():
	out = _render()
	ready = set(out["Ready:Failed,Failed:allowed"]["labels"])
	assert {"Regenerate Reports", "Run Line-Profile Pass", "Retry next 2 line profiling runs"} <= ready
	assert "Stop Line Profiling Run" in out["Ready:Recording:allowed"]["labels"]
	assert {"Retry Analyze", "Regenerate Reports"} <= set(out["Failed::allowed"]["labels"])


def test_owner_gets_no_retry_for_runs_the_server_cannot_retry():
	out = _render()
	labels = out["Ready:Failed,Failed:spent"]["labels"]
	assert not [label for label in labels if "line profiling" in label.lower() and label.startswith("Retry")]
	assert "Run Line-Profile Pass" in labels


def test_owner_is_told_why_spent_runs_have_no_retry():
	out = _render()
	assert out["Ready:Failed,Failed:spent"]["hint"] == (
		"2 line profiling run(s) cannot be retried: the captured data is gone, the retry limit is reached, "
		"or the session is at its run limit. Record a new line-profile pass, or a new session if it is at the run limit."
	)
	assert out["Ready:Failed,Failed:allowed"]["hint"] is None
	assert out["Ready:Failed,Failed:refused"]["hint"] is None


def test_the_retry_note_is_cleared_when_another_session_opens():
	for key, seen in _render()["reused"].items():
		assert seen["before"] and seen["after"] is None, key


def test_retry_stays_offered_when_the_server_sent_no_retryable_list():
	labels = _render()["Ready:Failed,Failed:unlisted"]["labels"]
	assert "Retry next 2 line profiling runs" in labels
	assert "Retry Line Profiling Analyze (run-a)" in labels


def test_force_stop_is_offered_only_in_statuses_that_can_stick_to_those_who_can_act():
	offered = {key for key, labels in _render()["force"].items() if "Force Stop Session" in labels}
	assert offered == {
		f"{status}:{who}" for status in api._FORCE_STOP_STATUSES for who in ("allowed", "spent", "unlisted")
	}


def test_force_stop_sends_one_request_at_a_time_for_each_session():
	assert _render()["guard"] == [
		# step, sessions sent so far, button shown
		["two confirms", "a", False],
		["refresh while in flight", "a", False],
		["another session sends", "ab", False],
		["back while still in flight", "ab", False],
		["refused", "ab", True],
		["sends again after a refusal", "aba", False],
		["sends again after a lost connection", "abaa", False],
		["stopped", "abaa", False],
		["an answer for another session", "abaa", False],
		["sends again after a success", "abaab", False],
	]


def test_refresh_renders_the_force_stop_button():
	assert "render_force_stop_button" in _render()["refresh"]


def test_force_stop_confirms_by_status_calls_the_server_and_keeps_unsaved_edits():
	clicks = _render()["clicks"]
	for name, seen in clicks.items():
		assert seen["calls"] == [["optimus.api.force_stop_session", {"session_uuid": "s"}]], name
	assert clicks["recording"]["confirm"] == (
		"Use Stop on the floating widget if you can: it gives you the report directly. Force Stop ends the "
		"recording and marks the session as Failed. What was captured is kept and Retry Analyze builds the report."
	)
	assert clicks["analyzing"]["confirm"] == (
		"Use this only if the session makes no progress. It is marked as Failed. What was captured is kept "
		"and Retry Analyze builds the report."
	)
	assert clicks["recording"]["reloads"] == clicks["analyzing"]["reloads"] == 1
	assert clicks["unsaved"]["reloads"] == 0
	assert any("unsaved edits were kept" in alert for alert in clicks["unsaved"]["alerts"])
