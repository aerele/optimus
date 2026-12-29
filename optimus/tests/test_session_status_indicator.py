# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""The Session form's header badge agrees with a line profiling run that is still going."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

SOURCE = Path(__file__).parents[1] / "optimus/doctype/optimus_session/optimus_session.js"

SCRIPT = r"""
const vm = require("node:vm"), fs = require("node:fs");
const ctx = {__: (t) => t, frappe: {ui: {form: {on: () => {}}}, realtime: {on: () => {}}}};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
const cases = {
  ready_idle: ["Ready", []],
  ready_failed_run: ["Ready", [{status: "Failed"}]],
  ready_analyzing_run: ["Ready", [{status: "Ready"}, {status: "Analyzing"}]],
  ready_recording_run: ["Ready", [{status: "Recording"}]],
  failed_session_with_live_run: ["Failed", [{status: "Analyzing"}]],
  analyzing_session: ["Analyzing", [{status: "Analyzing"}]],
  no_runs_field: ["Ready", undefined],
};
const out = {};
for (const [name, [status, runs]] of Object.entries(cases)) {
  let seen = null;
  const doc = {status};
  if (runs !== undefined) doc.phase_2_runs = runs;
  ctx.render_status_indicator({is_new: () => false, doc, page: {set_indicator: (label, color) => { seen = [label, color]; }}});
  out[name] = seen;
}
process.stdout.write(JSON.stringify(out));
"""


def _badges():
	node = shutil.which("node")
	if not node:
		pytest.skip("node not installed")
	result = subprocess.run([node, "-e", SCRIPT, str(SOURCE)], capture_output=True, text=True, timeout=60)
	assert result.returncode == 0, result.stderr
	return json.loads(result.stdout)


def test_ready_session_shows_a_live_line_profiling_run():
	out = _badges()
	assert out["ready_analyzing_run"] == ["Line profile analyzing", "gray"]
	assert out["ready_recording_run"] == ["Line profile recording", "gray"]


def test_other_sessions_keep_their_own_status():
	out = _badges()
	assert out["ready_idle"] == ["Ready", "blue"]
	assert out["ready_failed_run"] == ["Ready", "blue"]
	assert out["no_runs_field"] == ["Ready", "blue"]
	assert out["failed_session_with_live_run"] == ["Failed", "red"]
	assert out["analyzing_session"] == ["Analyzing", "orange"]


STOP_SCRIPT = r"""
const vm = require("node:vm"), fs = require("node:fs");
const ctx = {__: (t) => t, frappe: {ui: {form: {on: () => {}}}, realtime: {on: () => {}}, utils: {escape_html: (s) => s}}};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
ctx._phase2_armed_banner = () => {};
const restyled = [];
const button = {removeClass: (c) => { restyled.push(c); return button; }, addClass: (c) => { restyled.push(c); return button; }};
const labels = [];
const frm = {is_new: () => false, is_dirty: () => false,
  doc: {session_uuid: "s", status: "Ready", __onload: {optimus_can_act: true},
        phase_2_runs: [{run_uuid: "run-a", status: "Recording"}]},
  add_custom_button: (label) => { labels.push(label); return button; }};
ctx.render_phase2_button(frm);
process.stdout.write(JSON.stringify({labels, restyled}));
"""


def test_stop_button_keeps_the_default_style():
	node = shutil.which("node")
	if not node:
		pytest.skip("node not installed")
	result = subprocess.run([node, "-e", STOP_SCRIPT, str(SOURCE)], capture_output=True, text=True, timeout=60)
	assert result.returncode == 0, result.stderr
	out = json.loads(result.stdout)
	assert "Stop Line Profiling Run" in out["labels"]
	assert out["restyled"] == [], "the Stop button must not be recoloured (no btn-warning)"
