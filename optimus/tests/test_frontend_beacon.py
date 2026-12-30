# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Browser timings survive the page closing: a beacon holds about 64 KiB, and the browser may refuse it."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

SHIM = Path(__file__).parents[1] / "public/js/optimus_frontend.js"
BEACON_LIMIT = 64 * 1024

# Records Web Vitals and XHR rows through the real wraps, then closes the page (or runs the watchdog).
SCRIPT = r"""
const vm = require("node:vm"), fs = require("node:fs");
const [shim, options] = [process.argv[1], JSON.parse(process.argv[2])];
const listeners = {}, beacons = [], posts = [];
let observe, watchdog;
const read = (body) => {
  const {xhr, vitals} = JSON.parse(body);
  return {xhr: xhr.map((row) => Number(row.url.split("row=")[1])), vitals: vitals.map((v) => v.name)};
};
const win = {location: {pathname: "/app", search: ""},
  addEventListener: (name, fn) => { listeners[name] = fn; },
  fetch: () => Promise.resolve({status: 200,
    headers: {get: (k) => (k === "X-Optimus-Recording-Id" ? "0123456789abcdef0123456789abcdef" : "1234")}})};
class Blob { constructor(parts) { this.text = parts.join(""); this.size = Buffer.byteLength(this.text); } }
function PerformanceObserver(callback) { observe = callback; this.observe = () => {}; }
const navigator = {sendBeacon: (url, blob) => {
  beacons.push({size: blob.size, ...read(JSON.parse(blob.text).payload)});
  if (options.beacon === "throw") throw new TypeError("refused");
  return options.beacon !== "refuse";
}};
const ctx = {window: win, navigator, Blob, PerformanceObserver, TextEncoder,
  performance: {now: () => 0}, setInterval: (fn) => { watchdog = fn; return 1; },
  document: {getElementById: () => ({getAttribute: () => "s1"})},
  frappe: {session: {user: "u"}, csrf_token: "t", call: (c) => posts.push(read(c.args.payload))}};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(shim, "utf8"), ctx);
(async () => {
  observe({getEntries: () => [
    {entryType: "paint", name: "first-contentful-paint", startTime: 10},
    {entryType: "largest-contentful-paint", startTime: 20}]});
  for (let i = 0; i < options.rows; i++) {
    await win.fetch("/api/method/frappe.client.get?name=" + (options.name || "SINV-2026") + "&row=" + i);
  }
  if (options.watchdog) watchdog(); else listeners.beforeunload();
  process.stdout.write(JSON.stringify({beacons, posts, kept: win.optimus_frontend.getState().xhr_buffered}));
})();
"""


def _run(rows=500, beacon="accept", **options):
	node = shutil.which("node")
	if not node:
		pytest.skip("node not installed")
	options = json.dumps({"rows": rows, "beacon": beacon, **options})
	result = subprocess.run([node, "-e", SCRIPT, str(SHIM), options], capture_output=True, text=True, timeout=60)
	assert result.returncode == 0, result.stderr
	return json.loads(result.stdout)


@pytest.mark.parametrize("name", ["SINV-2026", "ம" * 40])
def test_a_full_buffer_is_split_between_the_beacon_and_a_post(name):
	out = _run(name=name)
	[beacon], [post] = out["beacons"], out["posts"]
	assert beacon["size"] <= BEACON_LIMIT
	# The beacon outlives the page more surely than the post, so it takes the vitals and the newest rows.
	assert beacon["vitals"] == ["fcp", "lcp"] and post["vitals"] == []
	assert post["xhr"] + beacon["xhr"] == list(range(500))
	assert out["kept"] == 0


def test_a_buffer_that_fits_goes_in_the_beacon_alone():
	out = _run(rows=20)
	assert [(b["xhr"], b["vitals"]) for b in out["beacons"]] == [(list(range(20)), ["fcp", "lcp"])]
	assert out["posts"] == []


def test_a_row_too_big_for_any_beacon_is_posted():
	out = _run(rows=1, name="x" * 70_000)
	assert [(b["xhr"], b["vitals"]) for b in out["beacons"]] == [([], ["fcp", "lcp"])]
	assert out["posts"] == [{"xhr": [0], "vitals": []}]


@pytest.mark.parametrize("beacon", ["refuse", "throw"])
@pytest.mark.parametrize("rows", [20, 500])
def test_a_beacon_the_browser_does_not_take_is_posted_whole(beacon, rows):
	out = _run(rows=rows, beacon=beacon)
	assert out["posts"] == [{"xhr": list(range(rows)), "vitals": ["fcp", "lcp"]}]


@pytest.mark.parametrize("rows, posted", [(100, 0), (101, 101)])
def test_the_watchdog_posts_a_buffer_over_a_hundred_rows(rows, posted):
	out = _run(rows=rows, watchdog=True)
	assert sum(len(p["xhr"]) for p in out["posts"]) == posted
	assert out["beacons"] == []
