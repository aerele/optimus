// Node harness for optimus_pill_state.js. Run by tests/test_pill_state_js.py.
"use strict";
const assert = require("assert");
const path = require("path");
const Pill = require(path.join(__dirname, "..", "..", "public", "js", "optimus_pill_state.js"));

const T0 = 1_000_000;
const analyzing = (extra) => Object.assign({}, Pill.initialState(), { display: "analyzing", session_uuid: "s1", docname: "OS-1" }, extra);
const ev = (state, name, data, now) => Pill.reduceEvent(state, name, Object.assign({ session_uuid: "s1", docname: "OS-1" }, data), now || T0);
const tests = [];
const test = (name, fn) => tests.push([name, fn]);

test("ready event clears analyzing and toasts", () => {
	const r = ev(analyzing(), "optimus_session_ready");
	assert.strictEqual(r.state.display, "ready");
	assert.strictEqual(r.ui.label, "Report ready");
	assert.ok(r.alert);
});

test("failed event clears analyzing", () => {
	const r = ev(analyzing(), "optimus_session_failed");
	assert.strictEqual(r.ui.label, "Analyze failed");
	assert.strictEqual(r.alert.indicator, "red");
	assert.strictEqual(r.ui.tone, "failed");
});

test("phase 2 ready/failed clear analyzing and drop the run", () => {
	const s = analyzing({ phase2: true, run_uuid: "r1" });
	const ok = ev(s, "phase_2_run_ready", { run_uuid: "r1", parent: "OS-1" });
	assert.strictEqual(ok.state.display, "ready");
	assert.strictEqual(ok.state.run_uuid, null);
	const bad = ev(s, "phase_2_run_failed", { run_uuid: "r1", error: "boom" });
	assert.strictEqual(bad.state.display, "ready");
	assert.strictEqual(bad.alert.message, "Line profiling analyze failed: {0}");
	assert.deepStrictEqual(bad.alert.args, ["boom"]);
});

test("phase 2 ready with the report update owed says results saved", () => {
	const s = analyzing({ phase2: true, run_uuid: "r1" });
	const owed = ev(s, "phase_2_run_ready", { run_uuid: "r1", parent: "OS-1", render_pending: true });
	assert.strictEqual(owed.ui.label, "Line profiling results saved");
	assert.strictEqual(owed.alert.message, "Line profiling results saved. Use Regenerate Reports to update the report.");
	assert.strictEqual(owed.alert.indicator, "orange");
	const done = ev(s, "phase_2_run_ready", { run_uuid: "r1", parent: "OS-1", render_pending: false });
	assert.strictEqual(done.ui.label, "Line profiling report ready");
	assert.strictEqual(done.alert.indicator, "blue");
	const first = ev(analyzing(), "optimus_session_ready", { render_pending: true });
	assert.strictEqual(first.ui.label, "Report ready");
});

test("normal ready with no requests recorded says no data", () => {
	const empty = ev(analyzing(), "optimus_session_ready", { empty: true });
	assert.strictEqual(empty.ui.label, "No data");
	assert.strictEqual(empty.alert.message, "Profiling finished, but no requests were recorded");
	assert.strictEqual(empty.alert.indicator, "orange");
	const p2 = ev(analyzing({ phase2: true, run_uuid: "r1" }), "phase_2_run_ready", { run_uuid: "r1", parent: "OS-1", render_pending: true, empty: true });
	assert.strictEqual(p2.ui.label, "Line profiling results saved");
	assert.strictEqual(p2.alert.message, "Line profiling results saved. Use Regenerate Reports to update the report.");
	assert.strictEqual(p2.alert.indicator, "orange");
	const plain = ev(analyzing(), "optimus_session_ready", { empty: false });
	assert.strictEqual(plain.ui.label, "Report ready");
	assert.strictEqual(plain.alert.indicator, "blue");
});

test("late analyzing event after ready is ignored (reordered delivery)", () => {
	const done = ev(analyzing(), "optimus_session_ready", {}, T0).state;
	assert.strictEqual(ev(done, "optimus_session_analyzing", {}, T0 + 100), null);
	assert.strictEqual(ev(done, "optimus_progress", { percent: 40 }, T0 + 100), null);
});

test("a retry analyze after the stale window shows analyzing again", () => {
	const failed = ev(analyzing(), "optimus_session_failed", {}, T0).state;
	const r = ev(failed, "optimus_session_analyzing", {}, T0 + Pill.STALE_EVENT_WINDOW_MS + 1);
	assert.strictEqual(r.state.display, "analyzing");
});

test("events for another session are ignored", () => {
	assert.strictEqual(ev(analyzing(), "optimus_session_ready", { session_uuid: "other" }), null);
});

test("progress only repaints while analyzing", () => {
	assert.strictEqual(ev(Pill.initialState(), "optimus_progress", { percent: 5 }), null);
	assert.strictEqual(ev(analyzing(), "optimus_progress", { percent: 41.6 }).ui.label, "Analyzing 42%");
});

test("server ready clears a stuck analyzing pill (missed event)", () => {
	const r = Pill.reduceServer(analyzing(), { phase: "ready", scope: "session", session_uuid: "s1", docname: "OS-1" }, T0);
	assert.strictEqual(r.state.display, "ready");
	assert.strictEqual(r.ui.label, "Report ready");
});

test("a polled ready without requests says no data, like the event", () => {
	const srv = { phase: "ready", scope: "session", session_uuid: "s1", docname: "OS-1", empty: true };
	const r = Pill.reduceServer(analyzing(), srv, T0);
	assert.strictEqual(r.ui.label, "No data");
	assert.strictEqual(r.alert.message, "Profiling finished, but no requests were recorded");
	assert.strictEqual(r.alert.indicator, "orange");
});

test("server failed and phase 2 ready are mapped", () => {
	assert.strictEqual(Pill.reduceServer(analyzing(), { phase: "failed", scope: "session", session_uuid: "s1" }, T0).ui.label, "Analyze failed");
	const p2 = Pill.reduceServer(analyzing({ phase2: true }), { phase: "ready", scope: "phase2", session_uuid: "s1", run_uuid: "r1" }, T0);
	assert.strictEqual(p2.ui.label, "Line profiling report ready");
});

test("server idle clears analyzing, leaves stopping and phase 2 recording alone", () => {
	assert.strictEqual(Pill.reduceServer(analyzing(), { phase: "idle" }, T0).state.display, "inactive");
	assert.strictEqual(Pill.reduceServer(analyzing({ display: "stopping" }), { phase: "idle" }, T0), null);
	assert.strictEqual(Pill.reduceServer(analyzing({ display: "recording", phase2: true }), { phase: "idle" }, T0), null);
});

test("server analyzing never overrides a ready pill", () => {
	const ready = analyzing({ display: "ready" });
	assert.strictEqual(Pill.reduceServer(ready, { phase: "analyzing", scope: "session", session_uuid: "s1" }, T0), null);
});

test("reload recovery: inactive pill adopts an in-flight analyze, phase 2 included", () => {
	const r = Pill.reduceServer(Pill.initialState(), { phase: "analyzing", scope: "phase2", session_uuid: "s1", docname: "OS-1", run_uuid: "r1" }, T0);
	assert.strictEqual(r.state.display, "analyzing");
	assert.strictEqual(r.state.run_uuid, "r1");
	assert.strictEqual(r.ui.label, "Line profiling analyzing…");
});

test("stale recording snapshot is ignored once stopping/analyzing/ready", () => {
	for (const display of ["stopping", "analyzing", "ready"]) {
		assert.strictEqual(Pill.reduceServer(analyzing({ display }), { phase: "recording", session_uuid: "s1" }, T0), null);
	}
	assert.strictEqual(Pill.reduceServer(Pill.initialState(), { phase: "recording", session_uuid: "s1" }, T0).state.display, "recording");
});

test("a newer recording replaces a finished report from another session", () => {
	const r = Pill.reduceServer(analyzing({ display: "ready" }), { phase: "recording", scope: "session", session_uuid: "s2", docname: "OS-2" }, T0);
	assert.strictEqual(r.state.display, "recording");
	assert.strictEqual(r.state.session_uuid, "s2");
	assert.strictEqual(r.state.docname, "OS-2");
	assert.strictEqual(r.ui.label, "Recording");
	assert.strictEqual(Pill.reduceServer(analyzing({ display: "analyzing" }), { phase: "recording", session_uuid: "s2" }, T0), null);
});

test("a ready pill with no tracked session adopts a recording", () => {
	const r = Pill.reduceServer(analyzing({ display: "ready", session_uuid: null }), { phase: "recording", scope: "session", session_uuid: "s2", docname: "OS-2" }, T0);
	assert.strictEqual(r.state.display, "recording");
	assert.strictEqual(r.state.session_uuid, "s2");
});

test("a stopping pill ignores a recording reply for another session", () => {
	assert.strictEqual(Pill.reduceServer(analyzing({ display: "stopping" }), { phase: "recording", session_uuid: "s2" }, T0), null);
});

test("a line profiling report yields to a newer recording", () => {
	const r = Pill.reduceServer(analyzing({ display: "ready", phase2: true, run_uuid: "r1" }), { phase: "recording", scope: "session", session_uuid: "s2", docname: "OS-2" }, T0);
	assert.strictEqual(r.state.display, "recording");
	assert.strictEqual(r.state.phase2, false);
	assert.strictEqual(r.state.session_uuid, "s2");
});

test("reload recovery: a line profiling recording comes back with its run", () => {
	const r = Pill.reduceServer(Pill.initialState(), { phase: "recording", scope: "phase2", session_uuid: "s1", docname: "OS-1", run_uuid: "r1" }, T0);
	assert.strictEqual(r.state.display, "recording");
	assert.strictEqual(r.state.phase2, true);
	assert.strictEqual(r.state.run_uuid, "r1");
	assert.strictEqual(r.ui.label, "Line profiling recording…");
	const p1 = Pill.reduceServer(Pill.initialState(), { phase: "recording", scope: "session", session_uuid: "s1" }, T0);
	assert.strictEqual(p1.state.phase2, false);
	assert.strictEqual(p1.state.run_uuid, null);
});

test("duplicate ready (event then poll) toasts once", () => {
	const first = ev(analyzing(), "optimus_session_ready");
	const again = Pill.reduceServer(first.state, { phase: "ready", scope: "session", session_uuid: "s1", docname: "OS-1" }, T0 + 1);
	assert.strictEqual(again.alert, null);
});

test("hard stop clears a transient pill", () => {
	assert.strictEqual(Pill.reduceHardStop(analyzing()).ui.label, "Check report");
	assert.strictEqual(Pill.reduceHardStop(analyzing()).ui.tone, "stale");
	const noDoc = Pill.reduceHardStop(analyzing({ docname: null }));
	assert.strictEqual(noDoc.state.display, "inactive");
	assert.strictEqual(Pill.reduceHardStop(analyzing({ display: "ready" })), null);
});

test("poll backoff grows, caps, and hard stop is bounded", () => {
	const delays = [0, 1, 2, 3, 20].map(Pill.nextDelay);
	assert.strictEqual(delays[0], Pill.POLL.baseMs);
	assert.ok(delays[1] > delays[0] && delays[2] > delays[1]);
	assert.strictEqual(delays[4], Pill.POLL.maxMs);
	assert.ok(!Pill.pollExpired(Pill.POLL.hardStopMs - 1));
	assert.ok(Pill.pollExpired(Pill.POLL.hardStopMs));
	// Total requests before the hard stop stay modest.
	let t = 0, n = 0;
	while (!Pill.pollExpired(t)) { t += Pill.nextDelay(n++); }
	assert.ok(n < 60, "too many polls: " + n);
});

test("pollAction: stop, wait, expire and fetch", () => {
	const hs = Pill.POLL.hardStopMs;
	assert.strictEqual(Pill.pollAction("ready", 0, false), "stop");
	assert.strictEqual(Pill.pollAction("inactive", hs, true), "stop");
	assert.strictEqual(Pill.pollAction("analyzing", 0, true), "wait");
	assert.strictEqual(Pill.pollAction("analyzing", hs + 1, true), "wait");
	assert.strictEqual(Pill.pollAction("analyzing", hs, false), "expire");
	assert.strictEqual(Pill.pollAction("analyzing", hs - 1, false), "fetch");
	assert.strictEqual(Pill.pollAction("stopping", 0, false), "fetch");
	assert.strictEqual(Pill.pollAction("stopping", hs, false), "expire");
});

test("a resynced phase 2 failure has no placeholder text", () => {
	const r = Pill.reduceServer(analyzing({ phase2: true }), { phase: "failed", scope: "phase2", session_uuid: "s1", run_uuid: "r1" }, T0);
	assert.ok(!r.alert.message.includes("see session"));
	assert.ok(!r.alert.message.includes("undefined"));
});

test("resetState drops the session but keeps the finished-uuid memory", () => {
	const done = ev(analyzing(), "optimus_session_ready").state;
	const r = Pill.resetState(done);
	assert.strictEqual(r.display, "inactive");
	assert.strictEqual(r.session_uuid, null);
	assert.deepStrictEqual(r.terminal, done.terminal);
});

test("reducers never mutate their input", () => {
	const s = analyzing();
	const frozen = JSON.stringify(s);
	ev(s, "optimus_session_ready");
	Pill.reduceServer(s, { phase: "idle" }, T0);
	assert.strictEqual(JSON.stringify(s), frozen);
});

const recording = (extra) => Object.assign({}, Pill.initialState(), { display: "recording", active: true, session_uuid: "s1", docname: "OS-1" }, extra);
const ended = (extra) => Object.assign({ phase: "ended", scope: "session", session_uuid: "s1", docname: "OS-1", cap_hit: false }, extra);

test("an ended recording turns into a stop of that session, with no alert", () => {
	const r = Pill.reduceServer(recording(), ended(), T0);
	assert.strictEqual(r.state.display, "stopping");
	assert.strictEqual(r.state.active, false);
	assert.strictEqual(r.ui.label, "Stopping…");
	assert.strictEqual(r.alert, null);
	assert.deepStrictEqual(r.effect, { stop: "s1", capHit: false });
});

test("an ended session found on page load is stopped too, and its uuid comes from the server", () => {
	const r = Pill.reduceServer(Pill.initialState(), ended({ session_uuid: "s9", cap_hit: true }), T0);
	assert.strictEqual(r.state.session_uuid, "s9");
	assert.deepStrictEqual(r.effect, { stop: "s9", capHit: true });
});

test("ended is ignored while stopping, analyzing, ready or line profiling", () => {
	for (const extra of [{ display: "stopping" }, { display: "analyzing" }, { display: "ready" }, { phase2: true }]) {
		assert.strictEqual(Pill.reduceServer(recording(extra), ended(), T0), null, JSON.stringify(extra));
	}
});

test("ended for another session than the tracked one is ignored", () => {
	assert.strictEqual(Pill.reduceServer(recording(), ended({ session_uuid: "s2" }), T0), null);
});

test("an ended session is auto-stopped at most once", () => {
	const first = Pill.reduceServer(recording(), ended(), T0);
	const reverted = Object.assign({}, first.state, { display: "recording" });
	const again = Pill.reduceServer(reverted, ended(), T0);
	assert.strictEqual(again.effect, undefined);
	assert.strictEqual(again.state.display, "inactive");
	assert.strictEqual(again.alert, null);
	assert.strictEqual(Pill.reduceServer(Pill.initialState(), ended(), T0).effect.stop, "s1");
	assert.strictEqual(Pill.reduceServer(Pill.resetState(first.state), ended(), T0), null);
});

test("recordingCheckAction: fetch only for a visible phase 1 recording", () => {
	assert.strictEqual(Pill.recordingCheckAction("recording", false, false), "fetch");
	assert.strictEqual(Pill.recordingCheckAction("recording", false, true), "wait");
	assert.strictEqual(Pill.recordingCheckAction("recording", true, false), "stop");
	for (const d of ["inactive", "stopping", "analyzing", "ready"]) {
		assert.strictEqual(Pill.recordingCheckAction(d, false, false), "stop", d);
	}
	assert.strictEqual(Pill.RECORDING_CHECK_MS, 60000);
});

test("every pill label and message goes through Frappe's translation, templates keep their args apart", () => {
	const seen = [];
	globalThis.__ = (text, args) => { seen.push(text); return "T:" + (args ? text.replace(/\{(\d+)\}/g, (m, i) => args[i]) : text); };
	try {
		const progress = ev(analyzing(), "optimus_progress", { percent: 41.6 });
		assert.strictEqual(progress.ui.label, "T:Analyzing {0}%".replace("{0}", "42"));
		assert.ok(seen.includes("Analyzing {0}%"), "the key keeps its placeholder");
		const failed = ev(analyzing({ phase2: true }), "phase_2_run_failed", { error: "boom" });
		assert.strictEqual(failed.alert.message, "T:Line profiling analyze failed: {0}");
		assert.deepStrictEqual(failed.alert.args, ["boom"]);
		assert.strictEqual(failed.ui.elapsed, "T:click to view");
		const hard = Pill.reduceHardStop(analyzing());
		assert.ok(hard.ui.label.startsWith("T:") && hard.alert.message.startsWith("T:"));
		assert.strictEqual(Pill.reduceHardStop(analyzing({ docname: null })).ui.label, "T:Profiler");
	} finally {
		delete globalThis.__;
	}
});

let failed = 0;
for (const [name, fn] of tests) {
	try { fn(); console.log("ok   " + name); } catch (e) { failed++; console.log("FAIL " + name + "\n" + e.stack); }
}
process.exit(failed ? 1 : 0);
