// Optimus Playground: a guided tour of Optimus with sample data.
// Nothing here records, profiles or calls a server.
(function () {
	"use strict";

	// A label that Optimus shows. test_docs_truth.py finds each literal in the Optimus code,
	// so a changed label fails the test. Same shape as Frappe's __().
	function ui(text, args) {
		return args ? text.replace(/\{(\d+)\}/g, function (m, i) { return args[i]; }) : text;
	}
	// A field label of Optimus Settings. The test finds it in optimus_settings.json.
	function setting(text) {
		return text;
	}
	// A session status. The test finds it in optimus_session.json.
	function status(text) {
		return text;
	}
	// A label of Frappe Desk or ERPNext, not of Optimus.
	function desk(text) {
		return text;
	}
	// A finding type. The test finds it in optimus_finding.json.
	function findingType(text) {
		return text;
	}

	var KEY = "optimus-playground-step";
	var FINDINGS = "../samples/sample-report.html#findings";
	var PER_ACTION = "../samples/sample-report.html#per-action";
	var TOP_QUERIES = "../samples/sample-report.html#top-queries";
	var LINE_DRILLDOWN = "../samples/sample-report.html#line-drilldown";
	var INVOICE_FRAME = "sales-invoice.png";
	var SESSION = "Invoice submit";

	var PILL_CLASS = {
		inactive: "fp-state-inactive",
		recording: "fp-state-recording",
		stopping: "fp-state-stopping",
		analyzing: "fp-state-analyzing",
		ready: "fp-state-ready",
	};

	// The gap between a revealed control and the bottom of the screen.
	var REVEAL_GAP = 8;

	var reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
	var narrow = window.matchMedia("(max-width: 900px)");
	var timers = [];
	var current = 1;
	var reportId = "";
	var loaded = false;

	var byId = function (id) { return document.getElementById(id); };
	var stage = byId("stage");
	var screen = byId("screen");
	var report = byId("report");
	var frame = byId("sample");

	// Build an element. Text goes in as text, so no markup is ever parsed.
	function h(tag, attrs, children) {
		var node = document.createElement(tag);
		Object.keys(attrs || {}).forEach(function (name) {
			if (name === "onclick") node.addEventListener("click", attrs[name]);
			else if (attrs[name] !== false) node.setAttribute(name, attrs[name]);
		});
		[].concat(children === undefined ? [] : children).forEach(function (child) {
			if (child === null || child === false) return;
			node.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
		});
		return node;
	}

	// Go to the next step, from a control of the tour screen.
	function advance() {
		show(current + 1);
		byId("next").focus({ preventScroll: true });
	}

	// A control of the tour screen, for mouse and keyboard. It moves the tour on unless told otherwise.
	function target(className, text, onclick) {
		return h("button", { type: "button", class: className + " tour-target", onclick: onclick || advance }, text);
	}

	function btn(text, primary) {
		return h("span", { class: primary ? "btn primary" : "btn" }, text);
	}

	function later(fn, ms) {
		timers.push(window.setTimeout(fn, ms));
	}

	function every(fn, ms) {
		timers.push(window.setInterval(fn, ms));
	}

	function clearTimers() {
		timers.forEach(function (id) {
			window.clearTimeout(id);
			window.clearInterval(id);
		});
		timers = [];
	}

	// ---- the floating widget: the same element and classes as floating_widget.js ----

	var pill = h("button", { type: "button", id: "frappe-profiler-widget" }, [
		h("span", { class: "fp-dot", "aria-hidden": "true" }),
		h("span", { class: "fp-label" }),
		h("span", { class: "fp-elapsed", "aria-hidden": "true" }),
	]);
	var pillAdvances = false;
	pill.addEventListener("click", function () {
		if (pillAdvances) advance();
	});
	pill.style.cssText = [
		"position: fixed",
		"display: block !important",
		"visibility: visible !important",
		"opacity: 1 !important",
		"pointer-events: auto",
	].join("; ");
	stage.appendChild(pill);

	function setPill(state, label, elapsed, advances, lineProfiling) {
		var title = {
			inactive: ui("Start a profiling session"),
			recording: lineProfiling ? ui("Stop line profiling") : ui("Stop recording and analyze"),
			stopping: ui("Analysis in progress"),
			analyzing: ui("Analysis in progress"),
			ready: ui("Open the session"),
		}[state];
		pill.classList.remove.apply(pill.classList, Object.keys(PILL_CLASS).map(function (k) { return PILL_CLASS[k]; }));
		pill.classList.add(PILL_CLASS[state]);
		pill.classList.toggle("tour-target", !!advances);
		pill.querySelector(".fp-label").textContent = label;
		pill.querySelector(".fp-elapsed").textContent = elapsed || "";
		pill.title = title;
		pill.setAttribute("aria-label", label);
		if (state === "stopping" || state === "analyzing") pill.setAttribute("aria-disabled", "true");
		else pill.removeAttribute("aria-disabled");
		pillAdvances = !!advances;
		// A pill that does nothing on this step stays out of the tab order.
		if (advances) pill.removeAttribute("tabindex");
		else pill.setAttribute("tabindex", "-1");
		pill.style.setProperty("display", "block", "important");
	}

	function clock(seconds) {
		return Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0");
	}

	function recordingPill(from, advances) {
		var seconds = from;
		setPill("recording", ui("Recording"), clock(seconds), advances);
		if (reduced.matches) return;
		every(function () {
			seconds += 1;
			pill.querySelector(".fp-elapsed").textContent = clock(seconds);
		}, 1000);
	}

	// ---- parts of the Desk screen ----

	function head(title, chip, actions) {
		return h("div", { class: "head" }, [
			h("div", { class: "title" }, [
				h("h2", {}, title),
				chip ? h("span", { class: "chip" }, chip) : null,
			]),
			h("div", { class: "actions" }, actions || []),
		]);
	}

	function card(children, extra) {
		return h("div", { class: extra ? "card " + extra : "card" }, children);
	}

	function field(label, value) {
		return h("div", { class: "field" }, [h("span", {}, label), h("strong", {}, value)]);
	}

	// A screen reader needs the role on the element before it goes into the page.
	function toast(text, colour, role) {
		var node = h("div", { class: "toast " + colour, role: role || false }, text);
		stage.appendChild(node);
		return node;
	}

	// A dialog over the screen. It is a picture of a dialog, not a real one.
	function overlay(title, body, footer, extra) {
		var node = h("div", { class: "overlay" }, [
			h("div", { class: extra ? "dialog " + extra : "dialog" }, [
				h("h3", {}, title),
				h("div", { class: "dialog-body" }, body),
				h("div", { class: "dialog-foot" }, footer),
			]),
		]);
		stage.appendChild(node);
		document.body.classList.add("modal-open");
	}

	function panelDialog(title, body, footer) {
		return h("div", { class: "dialog inline" }, [
			h("h3", {}, title),
			h("div", { class: "dialog-body" }, body),
			h("div", { class: "dialog-foot" }, footer),
		]);
	}

	function deskHome() {
		screen.append(
			head(desk("Home"), ""),
			card([h("div", { class: "tiles" }, [
				h("span", {}, desk("Selling")),
				h("span", {}, desk("Stock")),
				h("span", {}, desk("Accounts")),
			])])
		);
	}

	function invoice(chip, actions) {
		screen.append(
			head(desk("Sales Invoice"), chip, actions),
			card([h("img", {
				src: INVOICE_FRAME,
				alt: "A Sales Invoice form with a customer, dates and a table of demo items.",
				width: "561",
				height: "730",
			})], "frame")
		);
	}

	var TABS = [ui("Overview"), ui("Findings"), ui("Recording"), ui("Line Profiling"), ui("Technical")];

	function sessionHead(extraActions, menu) {
		var actions = [btn(ui("Reports") + " ▾"), btn(ui("Regenerate Reports")), btn(ui("Line Profiling") + " ▾")]
			.concat(extraActions || []);
		screen.append(head(SESSION, status("Ready"), actions));
		if (menu) screen.append(menu);
	}

	function tabs(active, link) {
		screen.append(h("div", { class: "tabs" }, TABS.map(function (name) {
			if (name === link) return target("tab", name);
			return h("span", { class: name === active ? "tab active" : "tab" }, name);
		})));
	}

	function menu(group, items) {
		return h("div", { class: "menu" }, [h("span", { class: "menu-group" }, group)].concat(items));
	}

	function findingRow(severity, type, title) {
		return h("li", {}, [
			h("span", { class: "sev " + severity.toLowerCase() }, severity),
			h("span", { class: "type" }, type),
			h("span", { class: "what" }, title),
		]);
	}

	// The frame's document, or null when the frame does not show the sample report.
	function sampleDoc() {
		var doc = frame.contentDocument;
		return doc && doc.getElementById(reportId) ? doc : null;
	}

	// Scroll the report below its own sticky section menu, which would cover the heading.
	function placeReport() {
		var doc = sampleDoc();
		if (!doc) return;
		var view = frame.contentWindow;
		var menu = doc.querySelector("nav.nav-pills");
		var section = doc.getElementById(reportId);
		view.scrollTo(0, section.getBoundingClientRect().top + view.scrollY - (menu ? menu.offsetHeight : 0) - 8);
	}

	function reportLoaded() {
		loaded = true;
		var doc = sampleDoc();
		byId("failed").hidden = !!doc;
		if (!doc) return;
		// The CSP blocks a link that leaves the report, and the frame then shows an error page.
		doc.querySelectorAll('a[href]:not([href^="#"])').forEach(function (link) {
			link.removeAttribute("href");
		});
		window.setTimeout(function () {
			placeReport();
			// The browser scrolls this page to the section of a new report. Show the instruction again.
			if (!report.hidden) reveal();
		}, 0);
	}

	frame.addEventListener("load", reportLoaded);

	// A new frame: the same src in the old one could only scroll an error page.
	function reloadReport(url) {
		var fresh = frame.cloneNode(false);
		fresh.setAttribute("src", url);
		fresh.addEventListener("load", reportLoaded);
		loaded = false;
		byId("failed").hidden = true;
		frame.replaceWith(fresh);
		frame = fresh;
	}

	// The report loads on the first report step. Later steps only scroll it, or load it again if it is gone.
	function showReport(url, callout) {
		report.hidden = false;
		screen.hidden = true;
		pill.style.setProperty("display", "none", "important");
		byId("callout").textContent = callout;
		reportId = url.split("#")[1];
		if (!frame.getAttribute("src")) frame.setAttribute("src", url);
		else if (loaded && !sampleDoc()) reloadReport(url);
		else placeReport();
	}

	// ---- small screens ----

	// Bring the control of the step into view. The screen stops above the pill. On a small screen the page scrolls too.
	function reveal() {
		var node = stage.querySelector("[data-reveal]") || stage.querySelector(".tour-target");
		if (node && screen.contains(node)) {
			var under = node.getBoundingClientRect().bottom - screen.getBoundingClientRect().bottom + REVEAL_GAP;
			if (under > 0) screen.scrollTop += under;
		}
		if (!narrow.matches) return;
		var banner = document.querySelector(".banner").offsetHeight;
		var y = window.scrollY + byId("count").getBoundingClientRect().top - banner - 8;
		if (node) y = Math.max(y, window.scrollY + node.getBoundingClientRect().bottom - window.innerHeight + 8);
		window.scrollTo(0, y);
	}

	// ---- the steps ----

	// The number is for the reader and for test_docs_truth.py; the tour uses the order.
	function step(number, instruction, render) {
		return { number: number, instruction: instruction, render: render };
	}

	var STEPS = [
	step(1,
		"Open Desk as a System Manager. Click the grey " + ui("Profiler") + " pill in the bottom-right corner.",
		function () {
			deskHome();
			setPill("inactive", ui("Profiler"), "", true);
		}),
	step(2,
		"The " + ui("Start profiling session") + " dialog opens. The " + ui("Session label") + " is filled in for you. Click " + ui("Start") + ".",
		function () {
			deskHome();
			setPill("inactive", ui("Profiler"), "");
			overlay(ui("Start profiling session"), [
				h("p", { class: "label" }, ui("Session label")),
				h("p", { class: "input" }, SESSION),
				h("p", { class: "help" }, ui("Give this session a name you'll recognize later e.g. 'Sales Invoice flow with 50 items'. (up to 140 characters)")),
				h("div", { class: "optimus-start-note" }, [
					h("strong", {}, ui("Note:")),
					" " + ui("Recording adds ~1.5–2× wall-clock overhead per request while it's running. Only your traffic will be captured other users on this site are not affected. The session auto-stops after 10 minutes without activity, and stops recording once it reaches the per-session request limit. Captured data stays in Redis for up to 6 hours, until analysis completes."),
				]),
			], [target("btn primary", ui("Start"))]);
		}),
	step(3,
		"The pill is green and shows " + ui("Recording") + " with a timer. Optimus records your requests and their background jobs.",
		function () {
			deskHome();
			recordingPill(1);
			toast(ui("Profiler started: {0}", [SESSION]), "green");
		}),
	step(4,
		"Do the slow flow. Here, click " + desk("Save") + " and then " + desk("Submit") + " on a Sales Invoice.",
		function () {
			var save = target("btn primary", desk("Save"), function () {
				var submit = target("btn primary", desk("Submit"));
				save.replaceWith(submit);
				screen.querySelector(".chip").textContent = desk("Draft");
				submit.focus({ preventScroll: true });
				reveal();
			});
			invoice(desk("Not Saved"), [save]);
			recordingPill(24);
		}),
	step(5,
		"Click the pill one time to stop the session. The pill then shows “" + ui("Stopping…") + "”.",
		function () {
			invoice(desk("Submitted"));
			recordingPill(41, true);
		}),
	step(6,
		"The pill shows “" + ui("Stopping…") + "”, then " + ui("Analyzing {0}%", ["N"]) +
		" while Optimus reads the recordings. Next shows the result.",
		function () {
			invoice(desk("Submitted"));
			toast(ui("Profiler stopped analyzing session…"), "orange");
			var percent = 40;
			function analyze() {
				setPill("analyzing", ui("Analyzing {0}%", [percent]), "");
			}
			if (reduced.matches) {
				analyze();
				return;
			}
			setPill("stopping", ui("Stopping…"), "");
			later(function () {
				percent = 0;
				analyze();
				every(function () {
					percent = Math.min(96, percent + 8);
					analyze();
				}, 500);
			}, 1500);
		}),
	step(7,
		"The pill shows " + ui("Report ready") + " and the dialog " + ui("Optimus Session ready") + " opens. Click the session link.",
		function () {
			invoice(desk("Submitted"));
			setPill("ready", ui("Report ready"), ui("click to view"));
			overlay(ui("Optimus Session ready"), [
				h("p", {}, [
					ui("Profiling is complete. Your Optimus Session is ready.") + " ",
					target("optimus-session-link", SESSION),
				]),
			], [], "optimus-session-popup");
		}),
	step(8,
		"The session form opens on the " + ui("Overview") + " tab. " + ui("Status & Report") + " and " + ui("Totals") + " show the result.",
		function () {
			sessionHead();
			tabs(ui("Overview"), ui("Findings"));
			screen.append(
				card([
					h("h4", {}, ui("Performance issues")),
					h("p", { class: "badges" }, [
						h("strong", {}, ui("Findings") + ":"),
						h("span", { class: "sev high" }, "6 High"),
						h("span", { class: "sev medium" }, "7 Medium"),
						h("span", { class: "sev low" }, "5 Low"),
					]),
				]),
				card([
					h("h4", {}, ui("Status & Report")),
					h("div", { class: "fields" }, [
						field(ui("Status"), status("Ready")),
						field(ui("Top Severity"), "High"),
						field(ui("Report"), "/private/files/optimus_report_….html"),
					]),
				]),
				card([
					h("h4", {}, ui("Totals")),
					h("div", { class: "fields" }, [
						field(ui("Total Duration (ms)"), "19,370"),
						field(ui("Total Requests"), "82"),
						field(ui("Total Queries"), "1,132"),
						field(ui("Total Query Time (ms)"), "2,860"),
					]),
				])
			);
			setPill("ready", ui("Report ready"), ui("click to view"));
		}),
	step(9,
		"This is the " + ui("Findings") + " tab. Each finding has a severity and a type. Start with the High findings. " +
		"In this sample, the CPU and memory findings come from the busy recording host.",
		function () {
			sessionHead();
			tabs(ui("Findings"));
			screen.append(card([
				h("h4", {}, ui("Findings")),
				h("ul", { class: "findings" }, [
					findingRow("High", findingType("Slow Hot Path"), "In run_doc_method:process_item_selection, 78% of its wall time was spent in calculate_taxes_and_totals"),
					findingRow("High", findingType("Slow Hot Path"), "In frappe.desk.form.save.savedocs:Submit, 43% of its wall time was spent in run_before_save_methods"),
					findingRow("High", findingType("Resource Contention"), "System CPU > 85% on 82 of 82 actions"),
					findingRow("High", findingType("Memory Pressure"), "Worker memory grew by 1MB during session (swap active)"),
					findingRow("Medium", findingType("Network Overhead"), "2.10s network overhead on erpnext.stock.doctype.stock_settings.stock_settings.get_enable_stock_uom_editing"),
					findingRow("Low", findingType("Framework N+1"), "Framework query repeated 76× at stock/get_item_details.py:1484"),
				]),
			]));
			setPill("inactive", ui("Profiler"), "");
		}),
	step(10,
		"In " + ui("Reports") + ", click " + ui("Open Report") + ". Read the warning. Then click " + desk("Yes") + ".",
		function () {
			var open = target("item active", ui("Open Report"), function () {
				open.replaceWith(h("span", { class: "item active" }, ui("Open Report")));
				var yes = target("btn primary", desk("Yes"));
				screen.append(panelDialog(desk("Confirm"), [
					h("p", {}, ui("The report opens in a new tab and contains literal SQL values, request headers and stack traces. Do not share it externally without redacting it yourself. Continue?")),
				], [btn(desk("No")), yes]));
				yes.focus({ preventScroll: true });
				reveal();
			});
			sessionHead([], menu(ui("Reports"), [h("span", { class: "item" }, ui("Download Report")), open]));
			setPill("inactive", ui("Profiler"), "");
		}),
	step(11,
		"This is a sample report from a demo site. Here it shows the " + ui("Findings") + " section. Each code finding shows a file and a line.",
		function () {
			showReport(FINDINGS, "Findings: start with the High ones. The CPU and memory findings come from the busy recording host. Read the code under each title. Links out of the report are off in this tour.");
		}),
	step(12,
		"The per-action breakdown sorts the actions by duration. An action is one request or one background job.",
		function () {
			showReport(PER_ACTION, "Per-action breakdown: find the slow action first.");
		}),
	step(13,
		"The queries sections list the slow queries and their callsites. In this sample, the “your app” list is clear.",
		function () {
			showReport(TOP_QUERIES, "No query in the “your app” list took more than 10 ms. Scroll down for the slowest queries per action.");
		}),
	step(14,
		"The " + ui("Refresh AI suggestions") + " button shows when AI suggestions are on in Optimus Settings. " +
		"The " + status("Ready") + " session must also have an eligible finding or steps to rewrite. " +
		"Click " + ui("Queue refresh") + " to ask your AI provider.",
		function () {
			sessionHead([btn(ui("AI") + " ▾")], menu(ui("AI"), [
				h("span", { class: "item active" }, ui("Refresh AI suggestions")),
			]));
			screen.append(
				panelDialog(ui("Refresh AI suggestions"), [
					h("p", {}, ui("Current selection: {0} finding(s), plus {1} Steps to Reproduce rewrite. The worker rechecks eligibility; the finding limit for this refresh is {2}. Saved profiling results remain available.", [1, 1, 20]) +
						" " + ui("Includes {0} incomplete or unconfirmed suggestion(s). Completed current suggestions, blocked responses and answers awaiting local review will be kept. This retry uses provider tokens.", [0])),
					h("p", { class: "check" }, "☐ " + ui("Also replace current suggestions and responses awaiting review")),
				], [target("btn primary", ui("Queue refresh"))]),
				card([
					h("p", { class: "example" }, "Example, not produced by a model"),
					h("p", {}, "Read all the rows one time before the loop. Then look up each row in a dict."),
					h("pre", {}, "rows = frappe.get_all(\n\t\"Item Price\",\n\tfilters={\"item_code\": [\"in\", item_codes]},\n\tfields=[\"item_code\", \"price_list_rate\"],\n)\nrates = {row.item_code: row.price_list_rate for row in rows}"),
					h("p", { class: "help" }, "Optimus never applies code. Review each suggestion before you change your app."),
				], "suggestion")
			);
			setPill("inactive", ui("Profiler"), "");
		}),
	step(15,
		"In " + ui("Line Profiling") + ", " + ui("Run Line-Profile Pass") + " opens this dialog. It does not tick a framework function. " +
		"Tick the functions that you want. Then click " + ui("Run Line-Profile Pass") + ". The list leaves out the apps in " +
		setting("Ignored Apps") + ".",
		function () {
			sessionHead([], menu(ui("Line Profiling"), [
				h("span", { class: "item active" }, ui("Run Line-Profile Pass")),
			]));
			// The picker ticks no framework function, so each box starts clear.
			function row(path, meta) {
				return h("div", { class: "fp-row fp-leaf" }, [h("label", { class: "fp-rowline", "data-reveal": "" }, [
					h("span", { class: "fp-toggle fp-spacer" }),
					h("input", { type: "checkbox", class: "pick" }),
					h("span", { class: "path" }, path),
					h("span", { class: "optimus-picker-meta" }, meta),
				])]);
			}
			var run = target("btn primary", ui("Run Line-Profile Pass"), function () {
				if (screen.querySelector(".pick:checked")) {
					advance();
					return;
				}
				stage.querySelectorAll(".toast").forEach(function (node) { node.remove(); });
				toast(ui("Pick at least one function to line-profile."), "orange", "alert");
			});
			screen.append(
				panelDialog(ui("Line Profiling: Pick Functions to Line-Profile"), [
					h("p", {}, ui("Tick functions from the profile's top hot frames, or paste a dotted path below. Line profiling will instrument {0} functions during your next reproduction of the flow.", [ui("only these")])),
					h("h4", {}, ui("Hot frames (frappe / erpnext / framework code)")),
					h("div", { class: "fp-tree" }, [
						row("erpnext.controllers.stock_controller.run_before_save_methods", " (1.52s · 1× hits · erpnext)"),
						row("erpnext.controllers.selling_controller.process_item_selection", " (891.0ms · 1× hits · erpnext)"),
						row("erpnext.controllers.taxes_and_totals.calculate_taxes", " (45.0ms · 1× hits · erpnext)"),
					]),
					h("h4", {}, ui("Additional dotted paths")),
					h("p", { class: "input tall" }, ui("One dotted path per line")),
					h("label", { class: "check" }, [
						h("input", { type: "checkbox", checked: "" }),
						" " + ui("Auto-expand hot chain (recommended)"),
					]),
				], [run]),
				card([
					h("p", {}, "A new install adds the installed framework apps, such as frappe and erpnext, to " + setting("Ignored Apps") + "."),
					h("p", {}, "Then a site with no custom app can show " + ui("No curated functions available") + "."),
					h("p", {}, "In that case, type a dotted path, or remove the app from " + setting("Ignored Apps") + ". The demo site of the sample removed erpnext."),
				], "note")
			);
			setPill("inactive", ui("Profiler"), "");
		}),
	step(16,
		"The pill shows “" + ui("Line profiling recording…") + "”. In Desk, do the same flow again with the same user. " +
		"Here, click " + ui("Stop Line Profiling Run") + " or the pill.",
		function () {
			sessionHead([], menu(ui("Line Profiling"), [
				target("item", ui("Stop Line Profiling Run")),
			]));
			screen.append(card([
				h("p", {}, ui("🔬 Line profiling is armed. Re-run your flow now so the hot path(s) execute again, then click \"Stop Line Profiling Run\" above the report will then pinpoint the exact hot line(s). (Profiling has to re-execute your code; it can't replay the original run.)")),
			], "banner-card"));
			setPill("recording", ui("Line profiling recording…"), ui("click pill or form to stop"), true, true);
			toast(ui("Line profiling recording started instrumenting {0} functions. Reproduce your flow now, then click Stop on the floating widget.", [2]), "blue");
		}),
	step(17,
		"The pill shows “" + ui("Stopping line profiling…") + "”, then “" + ui("Line profiling analyzing…") +
		"”. At the end it shows “" + ui("Line profiling report ready") + "”.",
		function () {
			sessionHead();
			var states = [
				["stopping", ui("Stopping line profiling…"), ""],
				["analyzing", ui("Line profiling analyzing…"), ""],
				["ready", ui("Line profiling report ready"), ui("click to view")],
			];
			var items = states.map(function (s) { return h("li", {}, s[1]); });
			screen.append(card([h("ol", { class: "states" }, items)]));
			function mark(i) {
				setPill(states[i][0], states[i][1], states[i][2]);
				items.forEach(function (item, n) { item.classList.toggle("active", n === i); });
			}
			if (reduced.matches) {
				mark(states.length - 1);
				return;
			}
			mark(0);
			later(function () { mark(1); }, 1500);
			later(function () { mark(2); }, 3000);
		}),
	step(18,
		"The report now has a Line-Level Drilldown section, with hits and time for each line. Now install Optimus on your bench.",
		function () {
			showReport(LINE_DRILLDOWN, "Line-Level Drilldown: hits, total time and time per hit for each line.");
		}),
	];

	// ---- the tour ----

	function clamp(value) {
		var number = parseInt(value, 10);
		if (!(number >= 1)) return 1;
		return Math.min(number, STEPS.length);
	}

	function remembered() {
		try {
			return clamp(window.sessionStorage.getItem(KEY));
		} catch (e) {
			return 1;
		}
	}

	function remember(number) {
		try {
			window.sessionStorage.setItem(KEY, String(number));
		} catch (e) { /* the tour works without storage */ }
	}

	function show(number) {
		current = clamp(number);
		var item = STEPS[current - 1];
		clearTimers();
		stage.querySelectorAll(".overlay, .toast").forEach(function (node) { node.remove(); });
		document.body.classList.remove("modal-open");
		screen.replaceChildren();
		screen.hidden = false;
		screen.scrollTop = 0;
		report.hidden = true;
		byId("count").textContent = "Step " + current + " of " + STEPS.length;
		byId("instruction").textContent = item.instruction;
		byId("progress").style.width = (current / STEPS.length) * 100 + "%";
		// aria-disabled, not disabled: a disabled button would drop the keyboard focus.
		byId("back").setAttribute("aria-disabled", String(current === 1));
		byId("next").setAttribute("aria-disabled", String(current === STEPS.length));
		byId("more").hidden = current !== STEPS.length;
		item.render();
		reveal();
		remember(current);
	}

	byId("next").addEventListener("click", function () {
		if (current < STEPS.length) show(current + 1);
	});
	byId("back").addEventListener("click", function () {
		if (current > 1) show(current - 1);
	});
	byId("restart").addEventListener("click", function () {
		show(1);
		byId("next").focus({ preventScroll: true });
	});
	reduced.addEventListener("change", function () { show(current); });
	byId("controls").hidden = false;

	show(remembered());
})();
