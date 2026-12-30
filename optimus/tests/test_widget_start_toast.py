# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""The widget's "Profiler started" toast shows the session title as plain text (show_alert renders HTML)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

JS = Path(__file__).parents[1] / "public/js"
WIDGET = JS / "floating_widget.js"
PILL_STATE = JS / "optimus_pill_state.js"

# Starts a session from the widget's dialog, on a report page, and prints the default label and the toasts.
SCRIPT = r"""
const vm = require("node:vm"), fs = require("node:fs");
const [widget, pillState, report, typed] = process.argv.slice(1);
function sink() {
  return new Proxy(function () {}, {
    get: (t, k) => (k === "then" ? undefined : k === Symbol.toPrimitive ? () => "" : sink()),
    set: () => true, apply: () => sink(), construct: () => sink(),
  });
}
const stub = (own) => new Proxy(own, {get: (t, k) => (k in t ? t[k] : sink())});
const listeners = {}, alerts = [];
let dialog = null;
const element = () => stub({style: {}, addEventListener: (name, fn) => { listeners[name] = fn; }});
const document = stub({readyState: "complete", body: stub({appendChild: () => {}}),
  getElementById: () => null, createElement: element});
const entities = {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"};
const frappe = stub({
  session: {user: "u@example.com"},
  boot: {optimus_can_profile: true},
  get_route: () => ["query-report", report],
  show_alert: (a) => alerts.push(a.message),
  utils: stub({escape_html: (s) => s.replace(/[&<>"]/g, (c) => entities[c])}),
  ui: {Dialog: function (opts) {
    dialog = opts;
    Object.assign(this, {show: () => {}, hide: () => {}, get_value: () => "", disable_primary_action: () => {}});
  }},
  call: (opts) => {
    if (opts.method === "optimus.api.start") {
      opts.callback({message: {session_uuid: "s-1", docname: "SESS-1", title: opts.args.label}});
    }
    return sink();
  },
});
// Frappe's __ fills {0} without escaping.
const __ = (text, args) => (args || []).reduce((out, value, i) => out.replace("{" + i + "}", () => String(value)), text);
const ctx = {document, frappe, __, window: stub({}), console, localStorage: sink(),
  setTimeout: () => 0, setInterval: () => 0, clearInterval: () => {}};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(pillState, "utf8"), ctx);
vm.runInContext(fs.readFileSync(widget, "utf8"), ctx);
listeners.click();
const label = dialog.fields.find((f) => f.fieldname === "label").default;
dialog.primary_action({label: typed || label});
process.stdout.write(JSON.stringify({label, alerts}));
"""


def _start(report="Stock Ledger", typed=""):
	node = shutil.which("node")
	if not node:
		pytest.skip("node not installed")
	result = subprocess.run(
		[node, "-e", SCRIPT, str(WIDGET), str(PILL_STATE), report, typed], capture_output=True, text=True, timeout=60
	)
	assert result.returncode == 0, result.stderr
	return json.loads(result.stdout)


def test_a_report_name_in_the_default_label_is_escaped():
	out = _start(report="<img src=x onerror=alert(1)>")
	assert "<img src=x onerror=alert(1)>" in out["label"]
	assert len(out["alerts"]) == 1
	assert "<img" not in out["alerts"][0]
	assert "&lt;img src=x onerror=alert(1)&gt;" in out["alerts"][0]


@pytest.mark.parametrize("typed, shown", [
	("Sales Invoice submit", "Sales Invoice submit"),
	('<b>"A" & B</b>', "&lt;b&gt;&quot;A&quot; &amp; B&lt;/b&gt;"),
	("cost $& {0}", "cost $&amp; {0}"),
])
def test_the_typed_title_reads_as_typed(typed, shown):
	assert _start(typed=typed)["alerts"] == ["Profiler started: " + shown]
