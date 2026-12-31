// Copyright (c) 2026, Optimus contributors
// For license information, please see license.txt
//
// Optimus Session form script (Phase 5).
//
// Customizes the detail view to feel like a "report" rather than a raw
// data form. The customer-facing summary HTML is rendered prominently at
// the top, the analyzer findings are listed in a friendly format and the
// two report files get prominent download buttons (raw is gated to admins).

frappe.ui.form.on("Optimus Session", {
	refresh(frm) {
		render_status_indicator(frm);
		render_failure_reason(frm);
		render_phase2_progress(frm);
		render_drain_progress(frm);
		render_analyze_progress(frm);
		render_download_buttons(frm);
		render_retry_button(frm);
		render_force_stop_button(frm);
		render_regenerate_report_button(frm);
		render_findings_summary(frm);
		render_phase2_button(frm);
		render_ai_buttons(frm);
		subscribe_phase2_events(frm);
		subscribe_session_progress(frm);
	},
});

// Duration formatter matching the server-side rule (optimus.analyzers.base
// humanize_duration_ms): a value at or above the "render durations in seconds
// above (ms)" threshold reads as "1.50s", below it stays in ms. The threshold
// comes from frappe.boot (optimus.boot.boot_session) so the picker rolls over
// at the same point the report does. Defaults to 1000ms.
function optimus_fmt_ms(ms, decimals) {
	var v = Number(ms) || 0;
	var dec = decimals == null ? 0 : decimals;
	var t = frappe.boot && frappe.boot.optimus_large_duration_threshold_ms;
	// Only a missing value falls back to 1000; an explicit 0 disables the rollover.
	var threshold = t === undefined || t === null ? 1000 : t;
	// Decide the unit from the value rounded to whole milliseconds (matches the
	// server, independent of decimals), so a value that rounds up to a full
	// second reads as "1.00s", never "1000ms".
	var rounded = Math.round(Math.abs(v));
	// Convert from the whole-millisecond value (Math.round(v)/1000), matching the
	// server's UNIT decision. The final 2-decimal seconds can still differ from the
	// report by 0.01s on a whole-ms value ending in 5 (e.g. 1125ms -> 1.125s: this
	// picker's toFixed rounds half-away to "1.13s" while the report's Python %.2f
	// rounds half-to-even to "1.12s"). The picker is a live convenience; the report
	// HTML is the source of truth. Exact rounding parity isn't worth the FP fiddle.
	if (threshold && rounded >= threshold) {
		var secs = (Math.round(v) / 1000).toFixed(2);
		// Match the server + the ms branch below: a value that rounds to zero must
		// not keep a sign ("-0.00s" -> "0.00s"). Reachable only if the helper is
		// reused for a signed value with a threshold <= 1.
		if (secs.charAt(0) === "-" && Number(secs) === 0) secs = secs.slice(1);
		return secs + "s";
	}
	var text = v.toFixed(dec);
	// Match the server: a value that rounds to zero must not keep a sign
	// ("-0ms" -> "0ms"). Reachable only if the helper is reused for a signed value.
	if (text.charAt(0) === "-" && Number(text) === 0) text = text.slice(1);
	return text + "ms";
}

// A background completion must not discard edits typed while it was running.
function _reload_clean_form(frm) {
	if (frm.is_dirty && frm.is_dirty()) {
		frappe.show_alert({message: __("Background results are saved. Your unsaved edits were kept; reload after saving or discarding them."), indicator: "orange"});
		return;
	}
	frm.reload_doc();
}

// SQL progress is authoritative. Queue outages never imply completion.
function _ai_current(frm, state) {
	const route = frappe.get_route();
	return frm._optimus_ai === state && frm.doc.session_uuid === state.session_uuid &&
		route[0] === "Form" && route[1] === "Optimus Session" && route[2] === frm.doc.name;
}

function _ai_hold_save(frm, state) {
	if (!frm.save_disabled || state.held_save) {
		state.held_save = true;
		frm.disable_save(true);
	}
}

function _ai_release_save(frm, state) {
	const writable = !frm.read_only && (!frm.perm || (frm.perm[0] && frm.perm[0].write)) &&
		!(frappe.boot && frappe.boot.read_only);
	if (state.held_save && writable && frm.doc.session_uuid === state.session_uuid) frm.enable_save();
	state.held_save = false;
}

function _ai_stop(frm, state) {
	if (!state) return;
	clearTimeout(state.timer);
	state.epoch++;
	_ai_release_save(frm, state);
}

function render_ai_buttons(frm) {
	frm._optimus_ai_enabled = false;
	let state = frm._optimus_ai;
	if (!state || state.session_uuid !== frm.doc.session_uuid) {
		_ai_stop(frm, state);
		state = frm._optimus_ai = {session_uuid: frm.doc.session_uuid, epoch: 0, delay: 5000,
			run: null, busy: false, held_save: false, submitting: false, can_act: false};
		_single_banner(frm, "optimus-ai-progress", "", null);
	}
	if (frm.is_new()) return;
	if (!frm._optimus_ai_route_watch) {
		frm._optimus_ai_route_watch = true;
		frappe.router.on("change", () => {
			if (frm._optimus_ai && !_ai_current(frm, frm._optimus_ai)) _ai_stop(frm, frm._optimus_ai);
		});
		if (frappe.realtime) frappe.realtime.on("optimus_ai_refresh_admitted", (payload) => {
			const current = frm._optimus_ai;
			if (current && payload && payload.session_uuid === current.session_uuid && _ai_current(frm, current)) {
				_ai_poll(frm, current);
			}
		});
		if (typeof document !== "undefined") document.addEventListener("visibilitychange", () => {
			const current = frm._optimus_ai;
			if (!document.hidden && current && _ai_current(frm, current)) _ai_poll(frm, current);
		});
	}
	// Frappe may reset Save while refreshing the same form.
	if (state.busy || state.submitting || state.unknown) _ai_hold_save(frm, state);
	clearTimeout(state.timer);
	_ai_poll(frm, state);
}

function _ai_schedule(frm, state, delay) {
	clearTimeout(state.timer);
	state.timer = setTimeout(() => {
		if (_ai_current(frm, state)) _ai_poll(frm, state);
		else _ai_stop(frm, state);
	}, delay);
}

function _ai_unknown(frm, state, admission = false) {
	// Even the first failed poll can hide another process's active reservation.
	state.unknown = true;
	_ai_hold_save(frm, state);
	state.can_act = false;
	frm.remove_custom_button(__("Refresh AI suggestions"), __("AI"));
	frm.remove_custom_button(__("Resume AI refresh"), __("AI"));
	const text = admission ?
		__("Checking whether the AI refresh started. Save is paused until its status is confirmed; your edits are kept.") :
		__("AI refresh status is unavailable. Checking again; Save is paused to protect your edits and saved profiling results.");
	_ai_status_banner(frm, state, text, false, "orange");
	state.delay = Math.min(30000, state.delay * 2);
	_ai_schedule(frm, state, state.delay);
}

function _ai_poll(frm, state) {
	if (!_ai_current(frm, state)) return _ai_stop(frm, state);
	if (typeof document !== "undefined" && document.hidden) {
		clearTimeout(state.timer);
		state.needs_poll = true;
		return;
	}
	state.needs_poll = false;
	if (state.submitting) return _ai_schedule(frm, state, 5000);
	const epoch = ++state.epoch;
	let settled = false;
	frappe.call({
		method: "optimus.api.ai_refresh_status", args: {session_uuid: state.session_uuid},
		callback: (r) => {
			settled = true;
			if (!_ai_current(frm, state) || state.epoch !== epoch) return;
			const data = r && r.message;
			if (!data || data.status !== "ok") return _ai_unknown(frm, state);
			_ai_apply_status(frm, state, data);
		},
		error: () => {
			if (settled) return;
			settled = true;
			if (_ai_current(frm, state) && state.epoch === epoch) _ai_unknown(frm, state);
		},
		always: () => {
			if (!settled && _ai_current(frm, state) && state.epoch === epoch) {
				settled = true;
				_ai_unknown(frm, state);
			}
		},
	});
}

function _ai_apply_status(frm, state, data) {
	const run = data.refresh;
	const old = state.run;
	if (run && old && ((run.run_id === old.run_id && run.seq < old.seq) ||
		(run.run_id !== old.run_id && run.requested_at < old.requested_at))) {
		return _ai_schedule(frm, state, 5000);
	}
	if ((!run && state.busy && old) || (run && !["queued", "running", "complete", "stopped", "cancelled", "interrupted"].includes(run.state))) {
		return _ai_unknown(frm, state);
	}
	const was_busy = state.busy;
	state.unknown = false;
	state.run = run;
	state.busy = !!run && ["queued", "running"].includes(run.state);
	state.can_act = !!data.can_act;
	state.plan = data.plan;
	state.session_uncertain_count = data.session_uncertain_count || 0;
	frm._optimus_ai_enabled = state.can_act && !!state.plan && !!(state.plan.total || state.plan.steps);
	state.delay = 5000;
	if (state.busy) _ai_hold_save(frm, state);
	else _ai_release_save(frm, state);
	frm.remove_custom_button(__("Refresh AI suggestions"), __("AI"));
	frm.remove_custom_button(__("Resume AI refresh"), __("AI"));
	if (state.can_act && !state.busy && frm.doc.status === "Ready") {
		const plan = state.plan;
		if (plan && (plan.total || plan.steps)) render_ai_refill_button(frm, state);
		if (run && run.scope === "all" && ["stopped", "interrupted", "cancelled"].includes(run.state) && run.retry_no < 3) {
			frm.add_custom_button(__("Resume AI refresh"), () => _ai_resume_dialog(frm, state), __("AI"));
		}
	}
	_ai_progress_banner(frm, state);
	if (was_busy && !state.busy && run) {
		frappe.show_alert({message: __("AI refresh finished. Saved profiling results are retained."),
			indicator: run.state === "complete" ? "green" : "orange"});
		_reload_clean_form(frm);
	}
	// Refresh/navigation/realtime events check again when the session changes.
	// Idle forms must not perpetually read the journal in background tabs.
	if (state.busy) _ai_schedule(frm, state, 5000);
	else clearTimeout(state.timer);
}

function _ai_error_guidance() {
	const manager = frappe.user && frappe.user.has_role && frappe.user.has_role("System Manager");
	return manager ? __("Search the Error Log for titles starting with optimus ai before retrying.") :
		__("Ask your administrator to check AI errors for this session before retrying.");
}

function _ai_progress_banner(frm, state) {
	const run = state.run;
	if (!run) return _single_banner(frm, "optimus-ai-progress", "", null);
	const labels = {queued: __("Queued"), running: __("Running"), complete: __("Complete"),
		stopped: __("Stopped"), interrupted: __("Interrupted"), cancelled: __("Cancelled")};
	const usage = run.usage || {};
	let text = __("AI refresh: {0}. Saved {1}, failed {2}, skipped {3}, uncertain {4}, not reached {5}. Reported tokens: {6}.",
		[labels[run.state], run.done || 0, run.failed || 0, run.skipped || 0,
			Math.max(run.uncertain || 0, run.blocked_uncertain || 0), run.not_reached || 0, usage.tokens_reported || 0]);
	if (usage.incomplete_attempts) text += " " + __("Provider usage is incomplete; these counts are not an exact bill.");
	if (run.failed) text += " " + __("Saved suggestions are kept.") + " " + _ai_error_guidance();
	if (run.gated) text += " " + __("{0} finding(s) were not sent to the AI. Where the report shows them, it gives Optimus's own advice.", [run.gated]);
	if (run.excluded) text += " " + __("{0} finding(s) left out: their type is listed under Excluded finding types in Optimus Settings.", [run.excluded]);
	if (run.render_pending) text += " " + (_can_act(frm)
		? __("Saved answers still need a report update. Use Regenerate Reports after the refresh stops.")
		: __("Saved answers still need a report update. Ask the session owner to regenerate the report."));
	if (run.end_reason) text += " " + _ai_end_message(run, frm);
	if (state.busy) text += " " + __("Save is paused while AI updates this session; your edits are kept. Cancel the refresh to resume editing safely.");
	_ai_status_banner(frm, state, text, state.busy && state.can_act, "blue");
}

function _ai_status_banner(frm, state, text, cancel, color) {
	const html = '<span role="status" class="optimus-ai-status-text">' + frappe.utils.escape_html(text) + '</span>' +
		' <button type="button" class="btn btn-xs btn-default optimus-ai-cancel"' + (cancel ? '' : ' style="display:none"') + '>' +
		frappe.utils.escape_html(__("Cancel AI refresh")) + '</button>';
	const banner = _single_banner(frm, "optimus-ai-progress", "form-message " + color, html, ($b) => {
		$b.find(".optimus-ai-status-text").text(text);
		$b.find(".optimus-ai-cancel").toggle(!!cancel).prop("disabled", !!state.cancelling);
	});
	if (!banner) return;
	const button = banner.find(".optimus-ai-cancel");
	const element = button[0];
	if ((element && state.cancel_element === element) || (!element && state.cancel_bound)) return;
	state.cancel_element = element;
	state.cancel_bound = true;
	// Keep the same button across polls. Remember the generation on pointer/key
	// down so a late click cannot cancel a newer run that replaced this one.
	button.on("pointerdown keydown", () => { state.cancel_intent = state.run && state.run.run_id; });
	button.on("click", () => {
		if (!_ai_current(frm, state) || !state.busy || !state.can_act || state.cancelling || !state.run) return;
		const run_id = state.run.run_id;
		const intent = state.cancel_intent;
		state.cancel_intent = null;
		if (intent && intent !== run_id) return;
		state.cancelling = true;
		if (button.prop) button.prop("disabled", true);
		const epoch = ++state.epoch;
		let settled = false;
		const finish = (r, failed) => {
			if (settled) return;
			settled = true;
			state.cancelling = false;
			if (!_ai_current(frm, state) || state.epoch !== epoch || !state.run || state.run.run_id !== run_id) return;
			if (r && r.message && r.message.status === "refused") {
				frappe.msgprint(frappe.utils.escape_html(r.message.message || __("Cancellation could not be confirmed.")));
			}
			if (failed) _ai_unknown(frm, state);
			else _ai_poll(frm, state);
		};
		frappe.call({
			method: "optimus.api.cancel_ai_refresh", args: {session_uuid: state.session_uuid, run_id},
			callback: (r) => finish(r, false), error: (r) => finish(r, true),
			always: (r) => finish(r, true),
		});
	});
}

function _ai_end_message(run, frm) {
	if (run.end_reason === "breaker") return __("Repeated provider errors or a provider limit stopped this run. Check the provider configuration.") + " " + _ai_error_guidance();
	if (run.end_reason === "deadline") return __("The refresh time limit was reached.");
	if (run.end_reason === "render_failed") return _can_act(frm)
		? __("Report update could not be confirmed. Reload the session; use Regenerate Reports if needed.")
		: __("Report update could not be confirmed. Reload the session, or ask the session owner to regenerate the report.");
	if (["uncertain", "lease_expired", "worker_interrupted"].includes(run.end_reason)) return __("An interrupted call may have been billed. It will not be repeated automatically.");
	if (run.end_reason === "history_limit") return __("Refresh history reached its safety limit. Ask an administrator to review the retained attempts.");
	if (run.end_reason === "not_ready") return __("The session changed and is no longer Ready for AI work.");
	if (run.end_reason === "permission") return __("The requesting user no longer has permission.");
	if (run.end_reason === "phase2") return __("A line profiling run prevented further AI work.");
	return "";
}

// Shared single-banner mechanism for the in-form status banners (analyze
// "preparing report" and background-jobs drain). Frappe's frm.set_intro and
// frm.dashboard.set_headline both route to layout.js show_message, which APPENDS
// a fresh .form-message on every non-null call rather than replacing the previous
// one (layout.js: $html ... appendTo(this.message)), so driving either from a
// per-tick event stacked one bar per tick instead of updating one. This keeps a
// single element found and removed by `idClass` (which must be unique to this
// banner) and rewrites its contents in place, returning it so the caller can tag
// it. Pass html=null to remove it. `extraClasses` update on reuse so a new state
// receives the current theme classes; `update($b)` patches a reused element in
// place instead of rewriting its HTML. The element is prepended to
// .form-layout, outside .form-message-container, so Frappe's own show_message()
// clearing on each refresh never removes it.
function _single_banner(frm, idClass, extraClasses, html, update, attrs) {
	const root = frm.$wrapper;
	if (!root || !root.length) return null;
	if (html == null) {
		root.find("." + idClass).remove();
		return null;
	}
	let $b = root.find("." + idClass);
	const existing = !!$b.length;
	if (!$b.length) {
		const cls = extraClasses ? idClass + " " + extraClasses : idClass;
		$b = $('<div class="' + cls + '"></div>');
		// Set before the content is inserted so a live region announces it.
		if (attrs) $b.attr(attrs);
		const $host = root.find(".form-layout").first();
		($host.length ? $host : root).prepend($b);
	}
	$b.attr("class", extraClasses ? idClass + " " + extraClasses : idClass);
	if (existing && update) update($b);
	else $b.html(html);
	return $b;
}

// Analyze "preparing report" banner, tagged with its session. Pass html=null to remove it.
function _progress_banner(frm, html, update) {
	const $b = _single_banner(frm, "optimus-analyze-banner", "optimus-status", html, update);
	if ($b) $b.attr("data-optimus-session", frm.doc.session_uuid || "");
}

// Slim progress strip: only the text span is a live region (the bar is not), so ticks of
// the bar do not re-announce. Percent is clamped to 0-100 and the bar is patched in place.
function _analyze_progress_strip(frm, percent, description) {
	const pct = Number.isFinite(percent) ? Math.max(0, Math.min(100, Math.round(percent))) : null;
	const desc = description || __("Analyzing…");
	const text = pct !== null ? __("Preparing report {0}% · {1}", [pct, desc]) : desc;
	const lead = '<i class="fa fa-spinner fa-spin" aria-hidden="true"></i> ' + frappe.utils.escape_html(text);
	const bar = pct !== null
		? '<span class="optimus-status-bar" role="progressbar" aria-valuemin="0" aria-valuemax="100"' +
			' aria-label="' + frappe.utils.escape_html(text) + '" aria-valuenow="' + pct + '">' +
			'<span style="width:' + pct + '%"></span></span>'
		: "";
	const html = '<span class="optimus-status-text" role="status" aria-live="polite">' + lead + "</span>" + bar;
	_progress_banner(frm, html, ($b) => {
		const $bar = $b.find(".optimus-status-bar");
		if (!!$bar.length !== (pct !== null)) return $b.html(html);
		$b.find(".optimus-status-text").html(lead);
		if (pct === null) return;
		$bar.attr({"aria-valuenow": pct, "aria-label": text}).children().css("width", pct + "%");
	});
}

// Clear a stale analyze banner on refresh / navigation. The banner is prepended
// to .form-layout, which Frappe reuses across sessions of this doctype (in-app
// navigation keeps one frm and one $wrapper), so a banner painted for session A
// outlives the move to another form. It must be dropped on refresh unless the
// shown form is that same session still analyzing, so three cases clear it: a new
// unsaved form (is_new, which never emits progress to self-correct), a
// Ready / Failed session and a different Analyzing session (which would otherwise
// show session A's stale percentage until its own first tick). Live progress
// repaints the banner via the optimus_progress handler, so clearing here never
// hides current progress. The ready / failed handlers also remove it but are
// gated by mine(p) and never fire for the form you navigate to.
function render_analyze_progress(frm) {
	const root = frm.$wrapper;
	if (!root || !root.length) return;
	const $b = root.find(".optimus-analyze-banner");
	if (!$b.length) return;
	const owns_live_analyze =
		!frm.is_new() &&
		frm.doc.status === "Analyzing" &&
		$b.attr("data-optimus-session") === frm.doc.session_uuid;
	if (!owns_live_analyze) {
		_progress_banner(frm, null);
	}
}

// Show a live headline on the form while analyze is running (the floating
// widget shows the same progress, but if you're sitting on the Profiler
// Session form you shouldn't have to stare at a static "Analyzing" status
// especially when AI fix suggestions are being generated, which can take
// a while). Cleared + reloaded when the session reaches Ready / Failed.
function _new_session_event(frm, payload) {
	if (!payload.event_id) return true;
	const seen = frm._optimus_realtime_ids || (frm._optimus_realtime_ids = new Set());
	if (seen.has(payload.event_id)) return false;
	seen.add(payload.event_id);
	if (seen.size > 128) seen.delete(seen.values().next().value);
	return true;
}

function subscribe_session_progress(frm) {
	if (frm.is_new()) return;
	if (frm._progress_subscribed) return;
	frm._progress_subscribed = true;

	const mine = (p) => p && p.session_uuid === frm.doc.session_uuid && _new_session_event(frm, p);
	const reload = () => {
		const session_uuid = frm.doc.session_uuid;
		setTimeout(() => {
			if (frm.doc.session_uuid === session_uuid) _reload_clean_form(frm);
		}, 800);
	};

	frappe.realtime.on("optimus_progress", (p) => {
		if (!mine(p)) return;
		_analyze_progress_strip(frm, p.percent, p.description);
	});
	frappe.realtime.on("optimus_session_ready", (p) => {
		if (!mine(p)) return;
		_progress_banner(frm, null);
		frappe.show_alert(p.empty
			? { message: __("No requests were recorded"), indicator: "orange" }
			: { message: __("Report ready"), indicator: "green" });
		reload();
	});
	frappe.realtime.on("optimus_session_failed", (p) => {
		if (!mine(p)) return;
		_progress_banner(frm, null);
		frappe.show_alert({ message: __("Analysis failed"), indicator: "red" });
		reload();
	});
	// v0.7.x: auto-arm fires server-side during analyze (off-form). Tell the
	// user a pass is armed and what to do next; the reload re-runs
	// render_phase2_button → the in-form banner + Stop button appear.
	frappe.realtime.on("optimus_phase2_armed", (p) => {
		if (!p || p.docname !== frm.doc.name || !_new_session_event(frm, p)) return;
		// A run is armed now: an earlier "No line profiling run was started" notice is stale.
		_phase2_not_armed_banner(frm, null);
		const fns = (p.functions || []).join(", ");
		frappe.show_alert(
			{
				message: __(
					"Line profiling armed for {0} hot path(s){1}. Re-run your flow, then click Stop Line Profiling Run to capture the exact lines.",
					[p.count || 0, fns ? " (" + frappe.utils.escape_html(fns) + ")" : ""]
				) + _phase2_skipped_text(p.skipped || [], p.skipped_count),
				indicator: "orange",
			},
			12
		);
		reload();
	});
	// Auto-arm found nothing it could capture: no run row exists, so show the reasons here.
	frappe.realtime.on("optimus_phase2_not_armed", (p) => {
		if (!p || p.docname !== frm.doc.name || !_new_session_event(frm, p)) return;
		const skips = p.skipped || [];
		_phase2_not_armed_banner(frm, skips);
		frappe.show_alert(
			{
				message: __("No line profiling run was started: none of the hot functions could be captured.") +
					_phase2_skipped_text(skips, p.skipped_count),
				indicator: "orange",
			},
			12
		);
	});
}

function render_ai_refill_button(frm, state) {
	frm.add_custom_button(__("Refresh AI suggestions"), () => {
		if (!_ai_current(frm, state) || state.busy || state.submitting) return;
		if (frm.is_dirty && frm.is_dirty()) return frappe.msgprint(__("Save or discard your edits before starting an AI refresh."));
		const plan = state.plan;
		const description = (all) => frappe.utils.escape_html(
			__("Current selection: {0} finding(s), plus {1} Steps to Reproduce rewrite. The worker rechecks eligibility; the finding limit for this refresh is {2}. Saved profiling results remain available.",
				[all ? plan.selected_all : plan.selected, plan.steps ? 1 : 0, plan.cap || __("unlimited")])
			+ (all ? "" : " " + __("Includes {0} incomplete or unconfirmed suggestion(s). Completed current suggestions, blocked responses and answers awaiting local review will be kept. This retry uses provider tokens.", [plan.selected_incomplete || 0])));
		const dialog = new frappe.ui.Dialog({title: __("Refresh AI suggestions"), fields: [
			{fieldtype: "HTML", fieldname: "summary", options: description(false)},
			{fieldtype: "Check", fieldname: "retry_uncertain", default: 0,
				hidden: !state.session_uncertain_count,
				label: __("Repeat calls with unknown outcomes, accepting possible duplicate provider charges")},
			{fieldtype: "Check", fieldname: "regenerate_all", default: 0,
				label: __("Also replace current suggestions and responses awaiting review"), onchange: () => {
					dialog.fields_dict.summary.df.options = description(!!dialog.get_value("regenerate_all"));
					dialog.refresh_field("summary");
				}},
		], primary_action_label: __("Queue refresh"), primary_action: (values) => {
			if (!values.regenerate_all && !plan.selected && !plan.steps) return frappe.msgprint(__("No missing, incomplete or outdated suggestions need a refresh."));
			dialog.hide();
			_refill_ai_call(frm, state, {regenerate_all: !!values.regenerate_all, retry_uncertain: !!values.retry_uncertain});
		}});
		dialog.show();
	}, __("AI"));
}

function _ai_resume_dialog(frm, state) {
	if (!_ai_current(frm, state) || state.busy || state.submitting) return;
	const run = state.run;
	const uncertain = run.uncertain || run.blocked_uncertain || state.session_uncertain_count;
	const dialog = new frappe.ui.Dialog({title: __("Resume AI refresh"), fields: [
		{fieldtype: "HTML", fieldname: "summary", options: frappe.utils.escape_html(__("Resume the original selection and cap. Already saved answers will be kept."))},
		{fieldtype: "Check", fieldname: "retry_uncertain", default: 0, hidden: !uncertain,
			label: __("Repeat calls with unknown outcomes, accepting possible duplicate provider charges")},
	], primary_action_label: __("Queue resume"), primary_action: (values) => {
		dialog.hide();
		_refill_ai_call(frm, state, {resume_from: run.run_id, retry_uncertain: !!values.retry_uncertain});
	}});
	dialog.show();
}

function _refill_ai_call(frm, state, options) {
	if (!_ai_current(frm, state) || state.busy || state.submitting) return;
	if (frm.is_dirty && frm.is_dirty()) return frappe.msgprint(__("Save or discard your edits before starting an AI refresh."));
	state.submitting = true;
	const submission = state.submission = {};
	state.epoch++; // invalidate a status response sent before this request
	clearTimeout(state.timer);
	_ai_hold_save(frm, state);
	function finish_submission() {
		if (state.submission !== submission) return false;
		state.submission = null;
		state.submitting = false;
		// Frappe reuses this form after navigation. Finish request bookkeeping
		// offscreen too, then reconcile with SQL when the user returns.
		if (!_ai_current(frm, state)) {
			state.unknown = true;
			return false;
		}
		return true;
	}
	_ai_status_banner(frm, state, __("Requesting AI refresh. Save is paused until admission is confirmed; your edits are kept."), false, "blue");
	function settle(r, failed) {
		if (!finish_submission()) return;
		const data = r && r.message;
		// Frappe always() can pass parsed exc_type before error() sees the XHR. Its timeout
		// handlers skip error(), so always() must also finish bookkeeping.
		const rejected = failed && r && (r.status === 429 || r.status === 417 ||
			["ValidationError", "PermissionError", "RateLimitExceededError"].includes(r.exc_type));
		if (!failed && data && data.ok && data.refresh) {
			_ai_apply_status(frm, state, {refresh: data.refresh, can_act: true, plan: null});
		} else if (rejected || (!failed && data && data.status === "refused")) {
			state.busy = false;
			state.unknown = false;
			_ai_release_save(frm, state);
			_ai_progress_banner(frm, state);
			const message = (data && data.message) || (rejected ?
				__("AI refresh was not started. Wait and try again; your edits are kept.") : __("AI refresh could not start."));
			frappe.msgprint(frappe.utils.escape_html(message));
			_ai_poll(frm, state);
		} else {
			// A lost response or server failure can follow a committed admission.
			state.busy = true;
			_ai_unknown(frm, state, true);
		}
	}
	frappe.call({
		method: "optimus.api.refill_ai_suggestions",
		args: {session_uuid: state.session_uuid, ...options},
		callback: (r) => settle(r, false),
		error: (r) => settle(r, true),
		always: (r) => settle(r, true),
	});
}

// v0.6.0: Phase-2 line-profile picker.
//
// Adds a "Run Line-Profile Pass" custom button when the session is Ready.
// Clicking opens a dialog that fetches curated candidates (top hot frames
// from phase-1) plus a free-form textbox for dotted paths the user types.
// Submission posts to api.start_line_profile_pass; realtime events drive
// the form's line profiling history child table updates.
// The "armed" banner. Same in-place mechanism as the
// analyze banner (see _single_banner); frm.set_intro appended a duplicate on every
// refresh while a pass was Recording. Uses Frappe's native orange form-message
// theme. Pass html=null to remove it.
function _phase2_armed_banner(frm, html) {
	_single_banner(frm, "optimus-phase2-armed", "form-message orange", html);
}

// Set by the controller's onload with the same rule as api._session_action_gate.
function _can_act(frm) {
	return !!(frm.doc.__onload && frm.doc.__onload.optimus_can_act);
}

const PHASE2_SKIPPED_IN_ALERT = 3;
// A long dotted path has no break opportunity of its own; let it wrap instead of widening the page.
const PHASE2_WRAP = "overflow-wrap:anywhere";
// The notice colours differ by theme; keep the path readable on both.
const PHASE2_CODE_STYLE = ' style="color:inherit;background:none;padding:0"';

function _phase2_skipped_item(item) {
	const name = frappe.utils.escape_html(item.function);
	return item.reason ? __("{0} ({1})", [name, frappe.utils.escape_html(item.reason)]) : name;
}

// A short, HTML-escaped alert summary from [{function, reason}]: the first few full paths and a count.
function _phase2_skipped_text(items, total) {
	if (!items.length) return "";
	const count = Math.max(total || items.length, items.length);
	const shown = items.slice(0, PHASE2_SKIPPED_IN_ALERT).map(_phase2_skipped_item).join(", ");
	const more = count - Math.min(items.length, PHASE2_SKIPPED_IN_ALERT);
	const text = more > 0
		? __("Skipped {0} function(s): {1} and {2} more. The session form lists them all.", [count, shown, more])
		: __("Skipped {0} function(s): {1}.", [count, shown]);
	return ' <span style="' + PHASE2_WRAP + '">' + text + "</span>";
}

// A collapsed <details> holding every skipped function: the full path and, when there is one, the reason.
function _phase2_skipped_details(summary, items) {
	const rows = items.map(function (item) {
		const reason = item.reason ? " " + __("({0})", [frappe.utils.escape_html(item.reason)]) : "";
		return "<li><code" + PHASE2_CODE_STYLE + ">" + frappe.utils.escape_html(item.function) + "</code>" + reason + "</li>";
	});
	return '<details style="' + PHASE2_WRAP + '"><summary>' + summary + "</summary><ul>" + rows.join("") + "</ul></details>";
}

function _phase2_run_skips(row) {
	let picks = [];
	try {
		picks = JSON.parse(row.picks_json || "[]");
	} catch (e) { /* a run row without readable picks has nothing to show */ }
	return (Array.isArray(picks) ? picks : [])
		.filter((p) => p && p.eligible === false)
		.map((p) => ({ function: String(p.dotted_path || ""), reason: p.ineligible_reason || "" }));
}

// The notice for the newest Line Profiling run, only when that run skipped functions, so a
// later clean run does not leave a stale notice. It stays after the "armed" alert is gone.
function _phase2_skipped_banner(frm) {
	const rows = frm.doc.phase_2_runs || [];
	const row = rows[rows.length - 1];
	const skips = row ? _phase2_run_skips(row) : [];
	if (!skips.length) {
		_single_banner(frm, "optimus-phase2-skipped", "form-message", null);
		return;
	}
	const summary = __("Line profiling run {0} could not include {1} function(s).", [
		frappe.utils.escape_html(String(row.run_uuid).slice(0, 8)),
		skips.length,
	]);
	_single_banner(frm, "optimus-phase2-skipped", "form-message", _phase2_skipped_details(summary, skips), null, {
		role: "status",
	});
}

// Shown when automatic line profiling started no run at all, so no run row can hold the reasons.
function _phase2_not_armed_banner(frm, skips) {
	if (!skips || !skips.length) {
		_single_banner(frm, "optimus-phase2-notarmed", "form-message", null);
		return;
	}
	const summary = __("No line profiling run was started: none of the {0} hot function(s) could be captured.", [
		skips.length,
	]);
	const $b = _single_banner(
		frm, "optimus-phase2-notarmed", "form-message", _phase2_skipped_details(summary, skips), null,
		{ role: "status" }
	);
	// Tagged with its session, like the analyze banner: Frappe reuses this wrapper across sessions.
	if ($b) $b.attr("data-optimus-session", frm.doc.session_uuid || "");
}

// Drop a notice painted for another session; a plain re-render of the same session keeps it.
function _drop_foreign_not_armed_banner(frm) {
	const root = frm.$wrapper;
	if (!root || !root.length) return;
	const $b = root.find(".optimus-phase2-notarmed");
	if ($b.length && $b.attr("data-optimus-session") !== (frm.doc.session_uuid || "")) {
		_phase2_not_armed_banner(frm, null);
	}
}

function render_phase2_button(frm) {
	if (frm.is_new() || frm.doc.status !== "Ready") {
		// Not a Ready session (or unsaved): drop any armed banner left in the
		// reused form wrapper by a session that was mid-Recording.
		_phase2_armed_banner(frm, null);
		_single_banner(frm, "optimus-phase2-skipped", "form-message", null);
		_phase2_not_armed_banner(frm, null);
		_single_banner(frm, "optimus-phase2-retry-hint", "form-message orange", null);
		return;
	}
	_drop_foreign_not_armed_banner(frm);
	_phase2_skipped_banner(frm);

	// If there's an in-flight Recording row, surface Stop as the primary
	// affordance that's what the user is looking for after they've
	// reproduced their flow.
	var recording = (frm.doc.phase_2_runs || []).find(function (r) {
		return r.status === "Recording";
	});

	// Session actions follow the server gate; Force Stop Stuck Run only clears the caller's own captures.
	const can_act = _can_act(frm);
	// A live run makes an earlier "no run was started" notice stale. Without one the notice stays:
	// the reload after the Ready event must not wipe it the moment it appears.
	if (recording) _phase2_not_armed_banner(frm, null);
	if (recording && !can_act) {
		_phase2_armed_banner(frm, __("Line profiling is recording on this session. The session owner can stop it."));
	} else if (recording) {
		frm.add_custom_button(
			__("Stop Line Profiling Run"),
			function () {
				frappe.call({
					method: "optimus.api.stop_line_profile_pass",
					args: { run_uuid: recording.run_uuid },
					freeze: true,
					freeze_message: __("Stopping line profiling..."),
					callback: function () {
						frappe.show_alert({
							message: __(
								"Line profiling stopped. Analyzing now the report section will refresh when ready."
							),
							indicator: "blue",
						});
						frm.reload_doc();
					},
				});
			},
			__("Line Profiling")
		);

		// v0.7.x: a Recording pass does nothing until the flow re-executes and
		// the pass is stopped. Auto-arm (and the picker) leave users staring at
		// a Stop button with no context spell out the two steps.
		// One in-place banner; set_intro appended a duplicate on every refresh in
		// this Frappe version (see _single_banner).
		_phase2_armed_banner(
			frm,
			__(
				"🔬 Line profiling is armed. Re-run your flow now so the hot path(s) execute again, then click \"Stop Line Profiling Run\" above the report will then pinpoint the exact hot line(s). (Profiling has to re-execute your code; it can't replay the original run.)"
			)
		);
	} else {
		// A Ready run can still need a report after a file/render failure.
		const rows = frm.doc.phase_2_runs || [];
		const saving = rows.some(row => row.status === "Analyzing" && row.analyze_render_pending);
		const pending = rows.some(row => row.status === "Ready" && row.analyze_render_pending);
		_phase2_armed_banner(frm, saving ? __("Line profiling results are saved. Saving the report...")
			: pending ? (can_act ? __("Line profiling results are saved. Use Regenerate Reports to update the report.")
				: __("Line profiling results are saved. Ask the session owner to regenerate the report.")) : null);
	}

	// Retrying attaches to live work or queues a bounded new generation.
	// Analyzing with saved results (pending flag) is only waiting for its report, so Retry would discard them.
	// The server lists the runs a retry can still admit.
	// Without that list Retry stays offered, and the server rechecks the run.
	const retryable = frm.doc.__onload && frm.doc.__onload.optimus_phase2_retryable;
	const unfinished = (frm.doc.phase_2_runs || []).filter(row =>
		(row.status === "Analyzing" && !row.analyze_render_pending) || row.status === "Failed");
	const stuck_runs = unfinished.filter(row => !retryable || retryable.includes(row.run_uuid));
	const spent = can_act ? unfinished.length - stuck_runs.length : 0;
	_single_banner(frm, "optimus-phase2-retry-hint", "form-message orange", spent ? frappe.utils.escape_html(
		__("{0} line profiling run(s) cannot be retried: the captured data is gone, the retry limit is reached, or the session is at its run limit. Record a new line-profile pass, or a new session if it is at the run limit.", [spent])) : null);
	const clean_form = () => {
		if (!frm.is_dirty()) return true;
		frappe.msgprint(__("Save or discard your changes before queueing line profiling analysis."));
		return false;
	};
	if (can_act && stuck_runs.length >= 2) {
		const batch = stuck_runs.slice(0, 5);
		frm.add_custom_button(__("Retry next {0} line profiling runs", [batch.length]), () => {
			if (!clean_form()) return;
			frappe.call({
				method: "optimus.api.retry_phase2_analyzes_batch",
				args: {run_uuids: batch.map(row => row.run_uuid)},
				callback(r) {
					const tally = ((r && r.message) || {}).tallies || {};
					const refused = (tally.Failed || 0) + (tally.Skipped || 0) + (tally.Refused || 0);
					frappe.show_alert({
						message: __("Line profiling: {0} queued or running; {1} refused or failed.",
							[tally.Analyzing || 0, refused]),
						indicator: refused ? "orange" : "blue",
					});
					_reload_clean_form(frm);
				},
			});
		}, __("Line Profiling"));
	}
	(can_act ? stuck_runs : []).forEach(row => {
		frm.add_custom_button(__("Retry Line Profiling Analyze ({0})", [row.run_uuid.slice(0, 8)]), () => {
			if (!clean_form()) return;
			frappe.call({
				method: "optimus.api.retry_phase2_analyze",
				args: {run_uuid: row.run_uuid},
				callback(r) {
					const accepted = r && r.message && r.message.status === "Analyzing";
					frappe.show_alert({
						message: accepted ? __("Line profiling analysis is queued or running. Results will appear when it finishes.")
							: frappe.utils.escape_html((r && r.message && r.message.message) || __("Line profiling admission was not confirmed. Reload the session to check its status.")),
						indicator: accepted ? "blue" : "orange",
					});
					_reload_clean_form(frm);
				},
			});
		}, __("Line Profiling"));
	});

	if (can_act) {
		frm.add_custom_button(__("Run Line-Profile Pass"), function () {
			open_phase2_picker(frm);
		}, __("Line Profiling"));
	}

	// Recovery hatch: force-clear a stuck phase-2 active flag if a
	// previous run never reached Stop (worker crash, tab close, etc.).
	// Idempotent safe to click when nothing is stuck.
	frm.add_custom_button(__("Force Stop Stuck Run"), function () {
		frappe.confirm(
			__(
				"Clear any in-flight line profiling active flag for your user and mark stuck Recording rows as Failed? Use this if the picker keeps reporting 'line profiling already active'."
			),
			function () {
				frappe.call({
					method: "optimus.api.force_stop_phase2",
					callback: function (r) {
						var msg = r && r.message ? r.message : {};
						frappe.show_alert({
							message: msg.cleared_active_flag
								? __("Line profiling flag was set; {0} rows marked Failed.", [msg.rows_marked_failed || 0])
								: __("Line profiling flag was already clear; {0} rows marked Failed.", [msg.rows_marked_failed || 0]),
							indicator: "blue",
						});
						frm.reload_doc();
					},
				});
			}
		);
	}, __("Line Profiling"));
}

function open_phase2_picker(frm) {
	// First fetch the candidate list from the API. We wait for the data
	// before opening the dialog so the MultiCheck field populates with
	// real options rather than rendering empty and re-rendering later.
	frappe.call({
		method: "optimus.api.get_phase2_candidates",
		args: { session_uuid: frm.doc.session_uuid },
		freeze: true,
		freeze_message: __("Loading hot frames from the profile..."),
		callback: function (r) {
			var data = r.message || {};
			if (!data.line_profiler_available) {
				frappe.msgprint({
					title: __("line_profiler not installed"),
					message: __(
						"Line profiling needs the line_profiler package. Install it via <code>bench pip install line_profiler</code> and restart."
					),
					indicator: "red",
				});
				return;
			}
			show_phase2_dialog(frm, data);
		},
	});
}

function show_phase2_dialog(frm, data) {
	var primary = data.candidates || [];
	var framework = data.observations || [];

	// Phase K v0.7 GA: build a collapsible <details> tree from the
	// flat DFS pre-order candidate list. Each candidate's ``depth``
	// field tells us where to nest it; the stack-based walk re-builds
	// parent-child structure in one pass. Browser-native <details>
	// handles expand/collapse - no custom toggle JS needed. Children
	// start collapsed (closed <details>) so the user sees just the
	// top-level entries by default and drills in on demand.
	function build_tree_html(candidates) {
		if (!candidates.length) return "";
		var roots = [];
		var stack = [{depth: -1, children: roots}];
		candidates.forEach(function (c) {
			var depth = c.depth || 0;
			while (stack[stack.length - 1].depth >= depth) stack.pop();
			var node = {c: c, children: []};
			stack[stack.length - 1].children.push(node);
			stack.push({depth: depth, children: node.children});
		});

		function esc(s) {
			return frappe.utils.escape_html(String(s == null ? "" : s));
		}
		function meta(c) {
			return (
				" <span class='optimus-picker-meta'>(" +
				optimus_fmt_ms(c.cumulative_ms || 0, 1) + " &middot; " +
				(c.hit_count || 0) + "&times; hits &middot; " +
				esc(c.app) +
				")</span>"
			);
		}
		function row(node) {
			var c = node.c;
			var dotted = esc(c.dotted_path);
			// v0.7.x (P2): pre-tick the recommended hot paths so the user can
			// run a line-profile pass in one click without hunting for them.
			var cb = (
				"<input type='checkbox' class='fp-pick'" +
				" data-pick=\"" + dotted + "\"" +
				(c.recommended ? " checked" : "") +
				" onclick='event.stopPropagation()'" +
				" style='margin-right:6px;vertical-align:middle;'>"
			);
			var body = cb +
				"<span class='fp-pick-label' " +
				"style='font-family:var(--font-mono);font-size:0.85em;'>" +
				dotted + "</span>" + meta(c);

			// Every row leads with a fixed-width disclosure cell (.fp-toggle):
			// a chevron for expandable rows, an invisible spacer for leaves.
			// This keeps a row's checkbox flush at its OWN depth, so a
			// top-level (depth-0) leaf never renders indented as though it
			// were nested under the preceding sibling <details>. Depth is
			// conveyed purely by DOM nesting (.fp-children), not per-row pad.
			if (node.children.length === 0) {
				return (
					"<div class='fp-row fp-leaf'>" +
					"<label class='fp-rowline'>" +
					"<span class='fp-toggle fp-spacer'></span>" +
					body + "</label>" +
					"</div>"
				);
			}
			var inner = node.children.map(row).join("");
			return (
				"<details class='fp-row'>" +
				"<summary class='fp-summary'>" +
				"<span class='fp-toggle'></span>" +
				"<label class='fp-rowline' " +
				"onclick='event.stopPropagation()'>" +
				body + "</label>" +
				"</summary>" +
				"<div class='fp-children'>" +
				inner +
				"</div>" +
				"</details>"
			);
		}
		return (
			"<div class='fp-tree' style='max-height:340px;" +
			"overflow-y:auto;border:1px solid var(--border-color, #e5e7eb);" +
			"border-radius:4px;padding:8px 12px;'>" +
			roots.map(row).join("") +
			"</div>"
		);
	}

	// When there are no user-app frames at all (vanilla ERPNext or a
	// site without custom apps), the framework list IS the primary
	// list the customer is profiling erpnext / frappe code. Promote
	// it to default-expanded so the dialog shows usable candidates
	// instead of an empty primary section.
	var no_user_app = primary.length === 0 && framework.length > 0;

	var fields = [
		{
			fieldname: "intro_html",
			fieldtype: "HTML",
			options:
				"<p style='margin-bottom:8px;'>" +
				frappe.utils.escape_html(__(
					"Tick functions from the profile's top hot frames, or paste a dotted path below. Line profiling will instrument {0} functions during your next reproduction of the flow.",
					["\u0000"]
				)).replace("\u0000", "<strong>" + frappe.utils.escape_html(__("only these")) + "</strong>") +
				"</p>",
		},
	];

	// Phase K v0.7 GA: when the picker has zero curated candidates, show
	// a yellow callout explaining why (no actions / no call trees / all
	// filtered) instead of a silently empty dialog. The diagnostic dict
	// is populated by api.get_phase2_candidates; older callers without
	// it fall back to a generic message.
	if (primary.length === 0 && framework.length === 0) {
		var diag = data.diagnostic || {};
		var hint = diag.hint || __(
			"No curated picks were found. Use the freeform textbox below to type the dotted path of the function you want to profile."
		);
		fields.push({
			fieldname: "empty_state_html",
			fieldtype: "HTML",
			options: (
				"<div class='optimus-picker-empty'>" +
				"<strong>" + frappe.utils.escape_html(__("No curated functions available")) + "</strong><br>" +
				"<span class='optimus-picker-empty-hint'>" +
				frappe.utils.escape_html(hint) +
				"</span><br><br>" +
				"<code class='optimus-picker-empty-diag'>" +
				"actions=" + (diag.action_count || 0) +
				" &middot; with_tree=" + (diag.actions_with_call_tree_json || 0) +
				" &middot; parsed=" + (diag.trees_parsed_ok || 0) +
				" &middot; pre_filter=" + (diag.raw_candidates_before_filter || 0) +
				"</code></div>"
			),
		});
	}

	if (primary.length) {
		fields.push({
			fieldname: "curated_section",
			fieldtype: "Section Break",
			label: __("Hot frames from your apps"),
			description: __(
				"Click a row's chevron to expand its nested calls. Tick the boxes you want to line-profile."
			),
		});
		fields.push({
			fieldname: "curated_html",
			fieldtype: "HTML",
			options: build_tree_html(primary),
		});
	}

	if (framework.length) {
		fields.push({
			fieldname: "framework_section",
			fieldtype: "Section Break",
			label: no_user_app
				? __("Hot frames (frappe / erpnext / framework code)")
				: __(
					"+ {0} framework frames (frappe / erpnext) actionable for customizations or framework-level fixes",
					[framework.length]
				),
			collapsible: !no_user_app,
			collapsible_depends_on: no_user_app ? "" : "0",
		});
		fields.push({
			fieldname: "framework_html",
			fieldtype: "HTML",
			options: build_tree_html(framework),
		});
	}

	fields.push({
		fieldname: "section_break_freeform",
		fieldtype: "Section Break",
		label: __("Additional dotted paths"),
	});
	fields.push({
		fieldname: "freeform",
		fieldtype: "Small Text",
		label: __("One dotted path per line"),
		description: __(
			"e.g. <code>my_app.tasks.heavy_helper</code>. Paths that can't be imported are rejected before line profiling starts. Use this when the curated list above doesn't surface the function you want, or to disambiguate a class method."
		),
	});
	fields.push({
		fieldname: "section_break_options",
		fieldtype: "Section Break",
	});
	// v0.6.0 Round 6: default reads from Optimus Settings via the
	// candidates endpoint, so admins can flip the dialog default
	// without code changes.
	var auto_expand_default = data && data.default_auto_expand !== false ? 1 : 0;
	fields.push({
		fieldname: "auto_expand",
		fieldtype: "Check",
		label: __("Auto-expand hot chain (recommended)"),
		default: auto_expand_default,
		description: __(
			"For each curated pick, walks the profile's call tree downward following the hottest user-code child until it hits an ORM call or framework wrapper. The run instruments the entire chain so you see exactly which descendant line is the time sink no need to re-pick and re-record level by level."
		),
	});

	var d = new frappe.ui.Dialog({
		title: __("Line Profiling: Pick Functions to Line-Profile"),
		size: "large",
		fields: fields,
		primary_action_label: __("Run Line-Profile Pass"),
		primary_action: function (values) {
			var picks = [];
			// Phase K v0.7 GA: collect ticked checkboxes from the
			// custom HTML trees (curated + framework). The legacy
			// MultiCheck arrays (values.curated / values.framework_picks)
			// no longer exist - the dialog now uses an HTML field
			// per section and selected state lives on the DOM.
			d.$wrapper.find(".fp-tree input.fp-pick:checked").each(function () {
				var path = $(this).data("pick");
				if (path) picks.push({ dotted_path: String(path), source: "curated" });
			});
			(values.freeform || "")
				.split("\n")
				.map(function (line) {
					return line.trim();
				})
				.filter(function (line) {
					return line.length > 0;
				})
				.forEach(function (path) {
					picks.push({ dotted_path: path, source: "freeform" });
				});

			if (!picks.length) {
				frappe.msgprint(__("Pick at least one function to line-profile."));
				return;
			}

			var auto_expand = values.auto_expand !== 0;
			d.hide();
			start_phase2(frm, picks, auto_expand);
		},
	});

	d.show();
}

function start_phase2(frm, picks, auto_expand) {
	frappe.call({
		method: "optimus.api.start_line_profile_pass",
		args: {
			session_uuid: frm.doc.session_uuid,
			picks: JSON.stringify(picks),
			auto_expand: auto_expand ? 1 : 0,
		},
		callback: function (r) {
			if (!r || !r.message) return;
			var run_uuid = r.message.run_uuid;
			var resolved = r.message.resolved_picks || [];
			var instrumented = resolved.filter(function (p) { return p.eligible; }).length;
			var expansions = r.message.expansions || [];

			var msg = (instrumented === 1
				? __("Line profiling recording started instrumenting 1 function. Reproduce your flow now, then click Stop on the floating widget.")
				: __("Line profiling recording started instrumenting {0} functions. Reproduce your flow now, then click Stop on the floating widget.", [instrumented]));
			if (expansions.length) {
				// Show the first expansion inline so the dev sees what was
				// added; remaining expansions appear in the form's run row.
				var first = expansions[0];
				// show_alert renders HTML, and translation arguments are not escaped.
				var expanded = [frappe.utils.escape_html(first.original.split(".").pop()), first.chain.length];
				msg += " " + (expansions.length > 1
					? __("Auto-expanded {0} → {1} functions (+ {2} more)", expanded.concat(expansions.length - 1))
					: __("Auto-expanded {0} → {1} functions", expanded));
			}
			const skips = resolved.filter(function (p) { return !p.eligible; }).map(function (p) {
				return { function: String(p.dotted_path || ""), reason: p.ineligible_reason || "" };
			});
			_phase2_not_armed_banner(frm, null);
			frappe.show_alert({ message: msg + _phase2_skipped_text(skips, skips.length), indicator: "blue" });
			frm.dashboard.add_indicator(
				__("Line profiling recording run {0}...", [run_uuid.slice(0, 8)]),
				"blue"
			);
		},
		error: function (xhr) {
			// Frappe surfaces validation errors through frappe.throw they
			// already render as a modal; we just re-enable the button.
		},
	});
}

// Listen for phase-2 realtime events on this session and refresh the form
// so the Line Profiling Runs child table picks up status transitions without the
// user having to reload manually.
function subscribe_phase2_events(frm) {
	if (frm.is_new()) return;
	if (frm._phase2_subscribed) return;
	frm._phase2_subscribed = true;

	["phase_2_run_recording", "phase_2_run_analyzing", "phase_2_run_ready", "phase_2_run_failed"].forEach(
		function (event) {
			frappe.realtime.on(event, function (payload) {
				if (!payload || payload.session_uuid !== frm.doc.session_uuid) return;
				if (!_new_session_event(frm, payload)) return;
				if (event === "phase_2_run_ready") {
					frappe.show_alert({
						message: payload.render_pending
							? (_can_act(frm) ? __("Line profiling results saved. Use Regenerate Reports to update the report.")
								: __("Line profiling results saved. Ask the session owner to regenerate the report."))
							: __("Line profiling report ready"),
						indicator: payload.render_pending ? "orange" : "green",
					});
				} else if (event === "phase_2_run_failed") {
					frappe.show_alert({
						message: __("Line profiling analyze failed: {0}", [payload.error || "unknown"]),
						indicator: "red",
					});
				}
				_reload_clean_form(frm);
			});
		}
	);
}

function render_retry_button(frm) {
	if (frm.is_new()) return;
	if (frm.doc.status !== "Failed") return;
	if (!_can_act(frm)) return;

	frm.add_custom_button(__("Retry Analyze"), () => {
		frappe.confirm(
			__("Re-run the analyze pipeline for this session?"),
			() => {
				frappe.call({
					method: "optimus.api.retry_analyze",
					args: { session_uuid: frm.doc.session_uuid },
					callback: (r) => {
						const data = r.message || {};
						if (data.retried) {
							frappe.show_alert({
								message: __("Analyze retry enqueued"),
								indicator: "orange",
							});
							setTimeout(() => _reload_clean_form(frm), 2000);
						} else {
							frappe.show_alert({
								message: data.reason || __("Retry skipped"),
								indicator: "gray",
							});
						}
					},
				});
			},
		);
	});
}

// The statuses a session can stick in, the same list as _FORCE_STOP_STATUSES in optimus/api.py.
const _FORCE_STOP_STATUSES = ["Recording", "Stopping", "Capturing Background Jobs", "Analyzing"];

// Sessions whose Force Stop request is not answered yet. One request at a time for each.
const _force_stopping = new Set();

// Marks a stuck session as Failed so that Retry Analyze applies.
function render_force_stop_button(frm) {
	if (frm.is_new()) return;
	if (!_FORCE_STOP_STATUSES.includes(frm.doc.status)) return;
	if (!_can_act(frm)) return;
	if (_force_stopping.has(frm.doc.session_uuid)) return;

	frm.add_custom_button(__("Force Stop Session"), () => {
		const message = frm.doc.status === "Recording"
			? __("Use Stop on the floating widget if you can: it gives you the report directly. Force Stop ends the recording and marks the session as Failed. What was captured is kept and Retry Analyze builds the report.")
			: __("Use this only if the session makes no progress. It is marked as Failed. What was captured is kept and Retry Analyze builds the report.");
		frappe.confirm(message, () => _force_stop(frm));
	});
}

function _force_stop(frm) {
	const session_uuid = frm.doc.session_uuid;
	// A double click on Yes gets here twice before the dialog has closed.
	if (_force_stopping.has(session_uuid)) return;
	_force_stopping.add(session_uuid);
	frm.remove_custom_button(__("Force Stop Session"));
	let stopped = false;
	frappe.call({
		method: "optimus.api.force_stop_session",
		args: { session_uuid },
		callback: (r) => {
			if (!(r.message && r.message.stopped)) return;
			stopped = true;
			frappe.show_alert({
				message: __("Session marked as Failed. Use Retry Analyze to build the report."),
				indicator: "orange",
			});
			_reload_clean_form(frm);
		},
		// Runs after a success, a refusal and a lost connection.
		always: () => {
			_force_stopping.delete(session_uuid);
			// Bring the button back for a later try, unless another session is open by now.
			if (!stopped && frm.doc.session_uuid === session_uuid) render_force_stop_button(frm);
		},
	});
}

// v0.5.3: Regenerate Reports button. Re-renders the safe + raw HTML
// from the stored session data without re-running the analyzer. Shown
// on Ready / Failed sessions. Typical use: the report template was
// upgraded (e.g. noise filters or exec summary added) and the admin
// wants existing sessions to reflect the new layout or the original
// render crashed and a fix was deployed.
function render_regenerate_report_button(frm) {
	if (frm.is_new()) return;
	// Only makes sense once the session has content to render.
	if (!["Ready", "Failed"].includes(frm.doc.status)) return;
	if (!_can_act(frm)) return;

	frm.add_custom_button(__("Regenerate Reports"), () => {
		let message = __(
			"Re-render the report from stored session data. This does not re-run the analyzer and does not call the AI provider; saved AI suggestions are kept as they are."
		);
		// The Refresh AI suggestions button exists only on a Ready session with AI enabled.
		if (frm.doc.status === "Ready" && frm._optimus_ai_enabled) {
			message += " " + __(
				"For new or updated AI suggestions use AI > Refresh AI suggestions (available when AI is enabled and the session is Ready)."
			);
		}
		frappe.confirm(
			message,
			() => {
				frappe.call({
					method: "optimus.api.regenerate_reports",
					args: { session_uuid: frm.doc.session_uuid },
					freeze: true,
					freeze_message: __("Regenerating the report…"),
					callback: (r) => {
						const data = (r && r.message) || {};
						if (data.regenerated) {
							const rec = data.recordings_available;
							const total = data.actions_total;
							let msg = __("Reports regenerated.");
							if (total && rec < total) {
								msg += " "
									+ __(
										"Only {0} of {1} recordings were available (others expired from Redis); per-query drill-down may be partial.",
										[rec, total],
									);
							}
							frappe.show_alert({
								message: msg,
								indicator: "green",
							});
							setTimeout(() => _reload_clean_form(frm), 1500);
						} else {
							frappe.show_alert({
								message: __("Regeneration skipped"),
								indicator: "gray",
							});
						}
					},
				});
			},
		);
	});
}

// Parent-level, NON-status hint that an additive phase-2 line-profile drill-down
// is still computing. The session's own `status` intentionally stays "Ready" (the
// phase-1 report is rendered and available and a session can have many phase-2
// passes) this just resolves the "parent Ready but a line profiling run says Analyzing"
// confusion without flapping the real status. Driven by the already-loaded child
// rows, so no extra round-trip; cleared automatically on the next refresh once the
// run finishes (the phase_2_run_ready realtime event reloads the form).
function render_phase2_progress(frm) {
	if (frm.is_new()) return;
	// Recording runs have their own armed banner.
	const in_flight = (frm.doc.phase_2_runs || []).filter((r) => r.status === "Analyzing");
	if (!in_flight.length) return;
	frm.dashboard.add_indicator(
		in_flight.length === 1
			? __("Line profiling analyzing… (1 run in progress)")
			: __("Line profiling analyzing… ({0} runs in progress)", [in_flight.length]),
		"orange"
	);
}

// Why a Failed session failed, as plain text. set_intro shows a string with no element
// as text, so the reason is wrapped in one: the escaped entities then render as characters
// and line breaks survive. A refresh clears the intro, so each refresh sets it once.
// The server stores English sentences; each fixed one is matched here and shown translated,
// and the Retry hint goes only to users who can act. Letters, digits and "_" of any script
// are allowed in the error type, as Python allows them in a class name.
const _ANALYZE_FAILED = /^Analysis failed \(([\p{L}\p{N}_]{1,80})\)\. Details are in the Error Log under 'optimus ai analyze'\.$/u;
const _ANALYZE_CAP = /^Scheduler is disabled and this session has (\d+) recordings, exceeding the inline analyze cap of (\d+)\. Re-enable the scheduler \(bench enable-scheduler\) and click Retry Analyze on this session's form view\.$/;
const _JANITOR_TIMEOUT = "Analyze job timed out, crashed, or its analyze heartbeat lapsed (the optimus log names a failed or yielded heartbeat). The session owner, or anyone who can edit it, can use Retry Analyze; saved reports and retained input are kept.";
const _SNAPSHOT_UNSAVED = "Recording snapshot could not be saved. Redis input was retained for Retry Analyze (up to 7 days); do not clear Recorder data.";
const _FORCE_STOPPED = new RegExp("^Force Stop was used while this session was (" + _FORCE_STOP_STATUSES.join("|") + "), so no new report was made\\.$");

function _retry_hint(can_act) {
	return can_act
		? __("Use Retry Analyze to run it again while its captured input is available.")
		: __("Ask the session owner to run Retry Analyze.");
}

// The status named inside a reason, translated. One literal call each, so the string can be extracted.
function _stuck_status_label(status) {
	return {
		"Recording": __("Recording"),
		"Stopping": __("Stopping"),
		"Capturing Background Jobs": __("Capturing Background Jobs"),
		"Analyzing": __("Analyzing"),
	}[status];
}

function _failure_reason_text(warnings, can_act) {
	const failed = _ANALYZE_FAILED.exec(warnings);
	if (failed) {
		// The Error Log is readable by System Manager only.
		const where = frappe.user && frappe.user.has_role && frappe.user.has_role("System Manager")
			? __("Analysis failed ({0}). Details are in the Error Log under 'optimus ai analyze'.", [failed[1]])
			: __("Analysis failed ({0}). Ask a system administrator to check the Error Log.", [failed[1]]);
		return where + " " + _retry_hint(can_act);
	}
	const cap = _ANALYZE_CAP.exec(warnings);
	if (cap) {
		return __("Scheduler is disabled and this session has {0} recordings, exceeding the inline analyze cap of {1}. Re-enable the scheduler (bench enable-scheduler).", [cap[1], cap[2]]) +
			" " + _retry_hint(can_act);
	}
	const forced = _FORCE_STOPPED.exec(warnings);
	if (forced) {
		return __("Force Stop was used while this session was {0}, so no new report was made.", [_stuck_status_label(forced[1])]) +
			" " + _retry_hint(can_act);
	}
	if (warnings === _JANITOR_TIMEOUT) {
		return __("Analyze job timed out, crashed, or its analyze heartbeat lapsed (the optimus log names a failed or yielded heartbeat). Saved reports and retained input are kept.") +
			" " + _retry_hint(can_act);
	}
	if (warnings === _SNAPSHOT_UNSAVED) {
		return __("Recording snapshot could not be saved. Redis input was retained for up to 7 days; do not clear Recorder data.") +
			" " + _retry_hint(can_act);
	}
	return warnings;
}

function _failure_intro_html(text) {
	return '<div class="optimus-failure-reason">' + frappe.utils.escape_html(text).replace(/\n/g, "<br>") + "</div>";
}

// Relies on Frappe clearing the intro on refresh: call it from refresh only, never from a realtime handler.
function render_failure_reason(frm) {
	if (frm.is_new() || frm.doc.status !== "Failed" || !frm.doc.analyzer_warnings) return;
	frm.set_intro(_failure_intro_html(_failure_reason_text(frm.doc.analyzer_warnings, _can_act(frm))), "red");
}

function render_status_indicator(frm) {
	if (frm.is_new()) return;
	const status = frm.doc.status || "Recording";
	const colors = {
		Recording: "green",
		Stopping: "orange",
		"Capturing Background Jobs": "orange",
		Analyzing: "orange",
		Ready: "blue",
		Failed: "red",
	};
	// A Ready session whose line profiling run is still going shows that, so the
	// header agrees with the run row and the floating pill.
	const live_run = status === "Ready"
		&& (frm.doc.phase_2_runs || []).find((run) => run.status === "Recording" || run.status === "Analyzing");
	if (live_run) {
		frm.page.set_indicator(
			live_run.status === "Recording" ? __("Line profile recording") : __("Line profile analyzing"),
			"gray"
		);
		return;
	}
	frm.page.set_indicator(status, colors[status] || "gray");
}

function _fmt_drain_window(secs) {
	if (secs == null) return null;
	if (secs <= 0) return __("almost done");
	if (secs >= 60) return __("~{0} min", [Math.ceil(secs / 60)]);
	return __("~{0}s", [secs]);
}

// " · up to ~Xm" suffix for the drain banner (or "" if the window is unknown).
function _drain_suffix(d) {
	const secs = d.remaining_seconds != null ? d.remaining_seconds : d.window_seconds;
	const win = _fmt_drain_window(secs);
	return win ? " · " + __("up to {0}", [win]) : "";
}

// Background-jobs drain banner (orange variant). Takes plain text (escaped here); null removes it.
function _drain_banner(frm, html) {
	const safe = html === null ? null : frappe.utils.escape_html(html);
	_single_banner(
		frm,
		"optimus-drain-banner",
		"optimus-status optimus-status-warn",
		safe === null ? null : '<span class="optimus-status-text" role="status" aria-live="polite">' + safe + "</span>",
		($b) => $b.find(".optimus-status-text").html(safe)
	);
}

// While the session drains the flow's background jobs after Stop, poll the
// pending count + remaining window and show a live "Capturing background
// jobs… N left · up to ~Xm" intro so it doesn't look stuck at "Stopping".
// Reloads the form once the status moves on (analyze.run takes over → Analyzing).
function render_drain_progress(frm) {
	if (frm._optimus_drain_timer) {
		clearInterval(frm._optimus_drain_timer);
		frm._optimus_drain_timer = null;
	}
	if (frm.is_new() || frm.doc.status !== "Capturing Background Jobs") {
		// Clear any stale banner left over from a soft refresh after the status
		// already moved on.
		_drain_banner(frm, null);
		return;
	}

	const stop = () => {
		clearInterval(frm._optimus_drain_timer);
		frm._optimus_drain_timer = null;
	};
	const tick = () => {
		// Stop polling if the user navigated away from this form (no clean
		// per-form unload hook in Frappe cur_frm is the active form).
		if (window.cur_frm !== frm) {
			stop();
			return;
		}
		frappe.call({
			method: "optimus.api.drain_progress",
			args: { session_uuid: frm.doc.session_uuid },
			callback: (r) => {
				const d = (r && r.message) || {};
				if (d.status && d.status !== "Capturing Background Jobs") {
					stop();
					_drain_banner(frm, null);
					frm.reload_doc();
					return;
				}
				const n = d.pending != null ? d.pending : 0;
				// One self-managed banner updated in place set_intro /
				// set_headline both APPEND a dismissible .form-message in this
				// Frappe version, so polling them stacked a new bar each tick.
				_drain_banner(
					frm,
					__("⏳ Capturing background jobs… {0} left{1}", [n, _drain_suffix(d)])
				);
			},
			error: () => {
				// Persistent 403/500 → stop polling so we don't hammer the
				// server forever; a form refresh re-establishes the poll.
				stop();
			},
		});
	};
	tick();
	frm._optimus_drain_timer = setInterval(tick, 4000);
}

function render_download_buttons(frm) {
	if (frm.is_new()) return;
	if (frm.doc.status !== "Ready") return;

	// v0.6.0 Round 7: safe-mode reporting removed. Single admin-scoped
	// report the raw HTML plus a lazy-generated PDF. Server-side
	// permission gating still applies (Optimus User role + per-File
	// permission hook).
	if (frm.doc.raw_report_file) {
		frm.add_custom_button(
			__("Download Report"),
			() => {
				frappe.confirm(
					__(
						"The report will be saved to your downloads folder and contains literal SQL values, request headers and stack traces. Do not share it externally without redacting it yourself. Continue?",
					),
					() => {
						// Programmatic <a download="..."> click forces
						// the browser to save the file rather than navigate
						// to it. window.open serves the HTML inline because
						// the file's Content-Type is text/html that's the
						// "Open Report" flow below; this button needs a
						// real save-to-disk.
						const link = document.createElement("a");
						link.href = frm.doc.raw_report_file;
						link.download = "";
						document.body.appendChild(link);
						link.click();
						document.body.removeChild(link);
					},
				);
			},
			__("Reports"),
		);

		frm.add_custom_button(
			__("Open Report"),
			() => {
				frappe.confirm(
					__(
						"The report opens in a new tab and contains literal SQL values, request headers and stack traces. Do not share it externally without redacting it yourself. Continue?",
					),
					() => {
						// Frappe serves /private/files/*.html with
						// Content-Disposition: attachment, which triggers a
						// download dialog instead of rendering inline. Fetch
						// the content, wrap it in a blob URL with the right
						// MIME type and window.open that blob URLs are
						// not governed by the original response's
						// Content-Disposition, so the browser renders the
						// HTML inline. Works because the report HTML is
						// self-contained (no external asset references); see
						// product-thesis "safe report" guarantee.
						const showError = (message) =>
							frappe.show_alert({
								message: message,
								indicator: "red",
							});
						fetch(frm.doc.raw_report_file, {
							credentials: "same-origin",
						})
							.then((r) => {
								if (!r.ok) {
									throw new Error("HTTP " + r.status);
								}
								return r.text();
							})
							.then((html) => {
								const blob = new Blob([html], {
									type: "text/html",
								});
								const url = URL.createObjectURL(blob);
								const win = window.open(url, "_blank");
								if (!win) {
									showError(
										__("Pop-up blocked; allow pop-ups for this site to open the report inline."),
									);
									URL.revokeObjectURL(url);
									return;
								}
								// Revoke the blob URL once the new tab has had
								// a chance to load it. The tab keeps a DOM
								// reference to the rendered content
								// independent of the URL.
								setTimeout(
									() => URL.revokeObjectURL(url),
									60000,
								);
							})
							.catch(() => {
								showError(
									__("Could not load the report; try Download Report instead."),
								);
							});
					},
				);
			},
			__("Reports"),
		);
	}
}

function render_findings_summary(frm) {
	if (frm.is_new()) return;
	if (!frm.doc.findings || frm.doc.findings.length === 0) return;

	// Add a small color-coded badge dashboard above the form fields.
	const high = frm.doc.findings.filter((f) => f.severity === "High").length;
	const medium = frm.doc.findings.filter((f) => f.severity === "Medium").length;
	const low = frm.doc.findings.filter((f) => f.severity === "Low").length;

	const badges = [];
	if (high) badges.push(`<span class="indicator-pill red">${high} High</span>`);
	if (medium) badges.push(`<span class="indicator-pill orange">${medium} Medium</span>`);
	if (low) badges.push(`<span class="indicator-pill blue">${low} Low</span>`);

	if (badges.length === 0) return;

	frm.dashboard.add_section(
		`<div style="padding: 8px 0; font-size: 0.9rem;">
			<strong>${__("Findings")}:</strong> ${badges.join(" ")}
		</div>`,
		__("Performance issues"),
	);
}
