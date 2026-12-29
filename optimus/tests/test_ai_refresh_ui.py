"""Execute the polling state machine, including reordered replies and navigation."""

import shutil
import subprocess
from pathlib import Path

import pytest


def test_refresh_form_handles_stale_progress_and_recovers_without_unlocking_unknown_work():
	node = shutil.which("node")
	if not node:
		pytest.skip("node not installed")
	source = Path(__file__).resolve().parents[1] / "optimus/doctype/optimus_session/optimus_session.js"
	script = r'''
const vm = require("node:vm"), fs = require("node:fs"), assert = require("node:assert/strict");
const pending = [], timers = [], alerts = [];
let route = ["Form", "Optimus Session", "fake-doc"];
const ctx = {
  __: (text, args=[]) => text.replace(/\{(\d+)\}/g, (_, n) => args[n]),
  setTimeout: (fn, ms) => { timers.push({fn, ms}); return timers.length; },
  clearTimeout: () => {},
  frappe: {
    ui: {form: {on: () => {}}}, router: {on: () => {}},
    get_route: () => route, call: args => pending.push(args),
    utils: {escape_html: value => String(value).replace(/[<>&]/g, "_")},
    show_alert: args => alerts.push(args),
  },
};
vm.createContext(ctx); vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
ctx._single_banner = () => ({attr: () => {}, find: () => ({on: () => {}})});
const buttons = new Map();
const frm = {
  doc: {name: "fake-doc", session_uuid: "fake-session", status: "Ready"},
  is_new: () => false, save_disabled: false, reloads: 0,
  disable_save(dirty) { this.save_disabled = true; this.set_dirty = dirty; }, enable_save() { this.save_disabled = false; },
  add_custom_button: (name, cb) => buttons.set(name, cb),
  remove_custom_button: name => buttons.delete(name), reload_doc() {this.reloads++;},
};
ctx.cur_frm = frm;
function reply(req, run, extra={}) { req.callback({message: {status:"ok", can_act:true, plan:null, refresh:run, ...extra}}); }
function run(id, seq, state, when) {return {run_id:id, seq, state, requested_at:when, done:1, failed:0,
  skipped:0, uncertain:0, blocked_uncertain:0, not_reached:0, usage:{tokens_reported:7,incomplete_attempts:0}};}
ctx.render_ai_buttons(frm);
assert.equal(pending[0].method, "optimus.api.ai_refresh_status");
reply(pending.shift(), run("a", 2, "running", 1));
assert.equal(frm.save_disabled, true);
assert.equal(frm.set_dirty, true, "holding Save must preserve the unsaved-edit indicator");
assert.equal(timers.at(-1).ms, 5000);
// A form refresh resets Frappe's Save flag. Reapply our own hold immediately.
frm.save_disabled = false;
ctx.render_ai_buttons(frm);
assert.equal(frm.save_disabled, true);
reply(pending.shift(), null, {status:"unknown"});
assert.equal(frm.save_disabled, true);
assert.equal(timers.at(-1).ms, 10000);
ctx.render_ai_buttons(frm);
const oldReply = pending.shift();
ctx.render_ai_buttons(frm);
// Resumed runs deliberately keep the original selection cutoff.
reply(pending.shift(), run("b", 1, "running", 1));
reply(oldReply, run("a", 9, "complete", 1));
assert.equal(frm.save_disabled, true);
assert.equal(frm._optimus_ai.run.run_id, "b");
// Stale snapshots of the same generation cannot move its state backwards.
ctx.render_ai_buttons(frm);
reply(pending.shift(), run("b", 0, "complete", 1));
assert.equal(frm.save_disabled, true);
ctx.render_ai_buttons(frm);
reply(pending.shift(), run("b", 3, "complete", 1));
assert.equal(frm.save_disabled, false);
assert.equal(frm.reloads, 1);
// Permission-based Save suppression belongs to Frappe, not this feature.
frm.save_disabled = true;
ctx.render_ai_buttons(frm);
reply(pending.shift(), run("c", 1, "running", 3));
ctx.render_ai_buttons(frm);
reply(pending.shift(), run("c", 2, "cancelled", 3));
assert.equal(frm.save_disabled, true);
// Navigation stops polling and late replies cannot repaint the old form.
ctx.render_ai_buttons(frm);
const departed = pending.shift();
route = ["List", "Optimus Session"];
reply(departed, run("d", 1, "running", 4));
assert.notEqual(frm._optimus_ai.run.run_id, "d");
const before = pending.length;
timers.at(-1).fn();
assert.equal(pending.length, before);
// A lost admission response with no committed run must eventually release our hold.
route = ["Form", "Optimus Session", "fake-doc"];
frm.save_disabled = false;
frm._optimus_ai.run = null;
frm._optimus_ai.busy = true;
ctx._ai_hold_save(frm, frm._optimus_ai);
ctx.render_ai_buttons(frm);
reply(pending.shift(), null);
assert.equal(frm.save_disabled, false);
// A form refresh during POST must also restore a hold reset by Frappe.
frm._optimus_ai.submitting = true;
frm._optimus_ai.held_save = true;
frm.save_disabled = false;
ctx.render_ai_buttons(frm);
assert.equal(frm.save_disabled, true);

// The first poll can fail while another process owns an unknown run.
const unknownFrm = {...frm, save_disabled:false, _optimus_ai:null, reloads:0};
ctx.cur_frm = unknownFrm;pending.length=0;
ctx.render_ai_buttons(unknownFrm);pending.shift().error();
assert.equal(unknownFrm.save_disabled,true,"initial unknown SQL state must hold Save");
unknownFrm.save_disabled=false;
ctx.render_ai_buttons(unknownFrm);
assert.equal(unknownFrm.save_disabled,true,"a form refresh must reapply the unknown-state hold");
reply(pending.shift(),null);
assert.equal(unknownFrm.save_disabled,false);
// Users can type into a form while background work runs. Keep those edits.
ctx.render_ai_buttons(unknownFrm);reply(pending.shift(),run("dirty-run",1,"running",3));
unknownFrm.is_dirty=()=>true;
ctx.render_ai_buttons(unknownFrm);reply(pending.shift(),run("dirty-run",2,"complete",3));
assert.equal(unknownFrm.reloads,0,"completion must not discard unsaved form content");
// Permission or workflow restrictions may change while our own hold is active.
for (const restriction of [{read_only:true}, {perm:[{write:0}]}]) {
  const restricted = {...frm, save_disabled:false, _optimus_ai:null, read_only:false, perm:[{write:1}]};
  pending.length=0;
  ctx.render_ai_buttons(restricted);reply(pending.shift(),run("permissions",1,"running",5));
  Object.assign(restricted,restriction);
  ctx.render_ai_buttons(restricted);reply(pending.shift(),run("permissions",2,"complete",5));
  assert.equal(restricted.save_disabled,true,"completion must respect current write restrictions");
}
'''
	out = subprocess.run([node, "-e", script, str(source)], text=True, capture_output=True)
	assert out.returncode == 0, out.stderr


def test_real_dialogs_preserve_opt_in_and_cancel_replies_cannot_regress_newer_state():
	node = shutil.which("node")
	if not node:
		pytest.skip("node not installed")
	source = Path(__file__).resolve().parents[1] / "optimus/doctype/optimus_session/optimus_session.js"
	script = r'''
const vm=require("node:vm"),fs=require("node:fs"),assert=require("node:assert/strict");
const requests=[],dialogs=[],buttons=new Map(),messages=[];
let dirty=false,cancel;
const ctx={__:(text,args=[])=>text.replace(/\{(\d+)\}/g,(_,n)=>args[n]),setTimeout:()=>1,clearTimeout:()=>{},
 frappe:{ui:{form:{on:()=>{}},Dialog:class {constructor(options){this.options=options;dialogs.push(this);}show(){}hide(){}}},
 router:{on:()=>{}},get_route:()=>["Form","Optimus Session","fake-doc"],call:r=>requests.push(r),
 utils:{escape_html:s=>String(s).replace(/</g,"&lt;").replace(/>/g,"&gt;")},show_alert:r=>messages.push(r),msgprint:r=>messages.push(r)}};
vm.createContext(ctx);vm.runInContext(fs.readFileSync(process.argv[1],"utf8"),ctx);
ctx._single_banner=()=>({find:()=>({on:(_event,handler)=>{cancel=handler;}})});
const frm={doc:{name:"fake-doc",session_uuid:"fake-session",status:"Ready"},is_new:()=>false,is_dirty:()=>dirty,
 add_custom_button:(name,fn)=>buttons.set(name,fn),remove_custom_button:name=>buttons.delete(name),
 disable_save(){this.save_disabled=true;},enable_save(){this.save_disabled=false;},reload_doc:()=>{}};
ctx.cur_frm=frm;ctx.render_ai_buttons(frm);
const plan={total:4,pending:0,selected:0,selected_all:4,steps:false,cap:20};
requests.shift().callback({message:{status:"ok",refresh:null,can_act:true,plan}});
assert.equal(frm._optimus_ai_enabled,true);
buttons.get("Refresh AI suggestions")();
const confirm=dialogs.pop();
confirm.options.primary_action({regenerate_all:false});assert.equal(requests.length,0);
confirm.options.primary_action({regenerate_all:true});
const admission=requests.shift();assert.equal(admission.args.regenerate_all,true);
assert.equal(admission.method,"optimus.api.refill_ai_suggestions");
const active={run_id:"run-a",scope:"all",state:"running",seq:1,requested_at:1,usage:{},retry_no:0};
admission.callback({message:{ok:true,refresh:active}});
cancel();const cancellation=requests.shift();
assert.equal(cancellation.args.run_id,"run-a");
// A later poll has already observed completion before the old cancel error.
ctx.render_ai_buttons(frm);
requests.shift().callback({message:{status:"ok",refresh:{...active,state:"interrupted",seq:3,
 uncertain:1,end_reason:"worker_interrupted"},can_act:true,plan}});
assert.equal(frm.save_disabled,false);
cancellation.error();
assert.equal(frm.save_disabled,false,"old cancel error cannot replace known newer SQL state");
assert.match(ctx._ai_end_message(frm._optimus_ai.run),/may have been billed/);
buttons.get("Resume AI refresh")();const resume=dialogs.pop();
const consent=resume.options.fields.find(f=>f.fieldname==="retry_uncertain");
assert.equal(consent.default,0);assert.equal(consent.hidden,false);
dirty=true;resume.options.primary_action({retry_uncertain:true});assert.equal(requests.length,0);
dirty=false;resume.options.primary_action({retry_uncertain:false});
const resumed=requests.shift();assert.equal(resumed.args.resume_from,"run-a");
assert.equal(resumed.args.retry_uncertain,false);
resumed.callback({message:{ok:true,refresh:{...active,run_id:"run-b"}}});
cancel();requests.shift().callback({message:{status:"refused",message:"Busy <retry>"}});
assert.equal(messages.at(-1),"Busy &lt;retry&gt;","escape cancellation refusal text");
assert.equal(requests[0].method,"optimus.api.ai_refresh_status","refusal still polls authoritative state");
requests.shift().callback({message:{status:"ok",refresh:{...active,run_id:"run-b"},can_act:false,plan}});
assert.equal(frm._optimus_ai_enabled,false,"read-only users cannot be offered AI spend from Regenerate Reports");
// With nothing to refresh (no plan total, no steps) the switch stays off even for a user who can act.
ctx.render_ai_buttons(frm);
requests.shift().callback({message:{status:"ok",refresh:{...active,run_id:"run-b",state:"complete",seq:4},can_act:true,
 plan:{...plan,total:0,selected_all:0,steps:false}}});
assert.equal(frm._optimus_ai_enabled,false,"an empty plan must not offer AI spend from Regenerate Reports");
// An incomplete current answer is included without opting in to replace good answers.
ctx.render_ai_buttons(frm);
requests.shift().callback({message:{status:"ok",refresh:{...active,run_id:"run-b",state:"complete",seq:4},can_act:true,
 plan:{...plan,pending:2,selected:2,selected_incomplete:2}}});
buttons.get("Refresh AI suggestions")();
const retry=dialogs.pop(), summary=retry.options.fields.find(f=>f.fieldname==="summary").options;
assert.match(summary,/Includes 2 incomplete or unconfirmed suggestion/);
assert.match(summary,/Completed current suggestions, blocked responses and answers awaiting local review will be kept/);
assert.match(summary,/uses provider tokens/);
assert.equal(retry.options.fields.find(f=>f.fieldname==="regenerate_all").default,0);
assert.equal(requests.length,0,"opening the dialog must not spend tokens");
retry.options.primary_action({regenerate_all:false});
assert.equal(requests.length,1);
assert.equal(requests[0].args.regenerate_all,false);

'''
	out = subprocess.run([node, "-e", script, str(source)], text=True, capture_output=True)
	assert out.returncode == 0, out.stderr


@pytest.mark.parametrize("outcome", ["success", "refused", "error"])
@pytest.mark.parametrize("return_before_reply", [False, True])
def test_navigation_during_admission_recovers_polling(outcome, return_before_reply):
	node = shutil.which("node")
	if not node:
		pytest.skip("node not installed")
	source = Path(__file__).resolve().parents[1] / "optimus/doctype/optimus_session/optimus_session.js"
	script = r"""
const vm=require('node:vm'),fs=require('node:fs'),assert=require('node:assert/strict');
const requests=[],timers=[],messages=[];let route=['Form','Optimus Session','doc'],onRoute;
const ctx={__:s=>s,setTimeout:fn=>{timers.push(fn);return timers.length;},clearTimeout:()=>{},
 frappe:{ui:{form:{on:()=>{}}},router:{on:(_e,fn)=>onRoute=fn},get_route:()=>route,
 call:r=>requests.push(r),utils:{escape_html:s=>s},show_alert:r=>messages.push(r),msgprint:r=>messages.push(r)}};
vm.createContext(ctx);vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),ctx);
ctx._single_banner=()=>({find:()=>({on:()=>{}})});
let dirty=false;
const frm={doc:{name:'doc',session_uuid:'uuid',status:'Ready'},is_new:()=>false,is_dirty:()=>dirty,
 disable_save(){this.save_disabled=true;},enable_save(){this.save_disabled=false;},
 add_custom_button:()=>{},remove_custom_button:()=>{},reload_doc(){throw Error('unsaved edits lost');}};
ctx.render_ai_buttons(frm);requests.shift().callback({message:{status:'ok',refresh:null,can_act:true,plan:null}});
ctx._refill_ai_call(frm,frm._optimus_ai,{});const admission=requests.shift();
assert.equal(admission.method,'optimus.api.refill_ai_suggestions');
route=['List','Optimus Session'];onRoute();dirty=true;
if(process.argv[3]==='true'){
 route=['Form','Optimus Session','doc'];ctx.render_ai_buttons(frm);
 assert.equal(requests.length,0,'returning before reply cannot start another request');
}
const run={run_id:'r',seq:1,state:'queued',requested_at:1,scope:'all',usage:{}};
const outcome=process.argv[2];
if(outcome==='error')admission.error();
else admission.callback({message:outcome==='success'?{ok:true,refresh:run}:{status:'refused',message:'busy'}});
assert.equal(frm._optimus_ai.submitting,false,'offscreen callbacks must complete submission bookkeeping');
if(process.argv[3]!=='true')assert.equal(messages.length,0,'offscreen callbacks must not display messages');
route=['Form','Optimus Session','doc'];ctx.render_ai_buttons(frm);
assert.equal(requests.at(-1).method,'optimus.api.ai_refresh_status');
requests.at(-1).callback({message:{status:'ok',refresh:{...run,state:'complete',seq:2},can_act:true,plan:null}});
assert.equal(frm.save_disabled,false);assert.equal(dirty,true);
// A response for a replaced form state must never change the new session.
dirty=false;ctx._refill_ai_call(frm,frm._optimus_ai,{});const old=requests.at(-1);
frm.doc={name:'other',session_uuid:'other-uuid',status:'Ready'};route=['Form','Optimus Session','other'];
ctx.render_ai_buttons(frm);const newer=frm._optimus_ai;
old.callback({message:{ok:true,refresh:run}});
assert.equal(frm._optimus_ai,newer);assert.equal(newer.run,null);
"""
	out = subprocess.run([node, "-e", script, str(source), outcome, str(return_before_reply).lower()], text=True, capture_output=True)
	assert out.returncode == 0, out.stderr


def test_idle_forms_stop_polling_but_busy_and_unknown_states_recover():
	node = shutil.which('node')
	if not node:
		pytest.skip('node not installed')
	source = Path(__file__).resolve().parents[1] / 'optimus/doctype/optimus_session/optimus_session.js'
	script = r'''
const vm=require('node:vm'),fs=require('node:fs'),assert=require('node:assert/strict');
for(const status of ['Ready','Failed','Recording','Analyzing']) {
 const pending=[], timers=[]; let route=['Form','Optimus Session','doc'];
 const ctx={__:x=>x,setTimeout:(fn,ms)=>{timers.push({fn,ms});return timers.length},clearTimeout:()=>{},
 frappe:{ui:{form:{on:()=>{}}},router:{on:()=>{}},get_route:()=>route,call:r=>pending.push(r),
 utils:{escape_html:String},show_alert:()=>{}}};
 vm.createContext(ctx);vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),ctx);
 ctx._single_banner=()=>null;
 const frm={doc:{name:'doc',session_uuid:'session',status},is_new:()=>false,
 remove_custom_button:()=>{},add_custom_button:()=>{},disable_save:()=>{},enable_save:()=>{}};
 ctx.render_ai_buttons(frm);assert.equal(pending.length,1);
 pending.shift().callback({message:{status:'ok',can_act:false,plan:null,refresh:null}});
 assert.equal(timers.length,0,'idle status must not create a background polling loop');
 ctx.render_ai_buttons(frm);assert.equal(pending.length,1,'explicit refresh still checks current status');
 pending.shift().callback({message:{status:'ok',can_act:false,plan:null,refresh:{run_id:'run',seq:1,state:'running',requested_at:1}}});
 assert.equal(timers.at(-1).ms,5000);timers.at(-1).fn();
 pending.shift().error();assert.equal(frm._optimus_ai.unknown,true);
 assert(timers.length>=2,'unknown work must retain recovery polling');
 route=['List','Optimus Session'];const count=pending.length;timers.at(-1).fn();
 assert.equal(pending.length,count,'route exit must stop further status reads');
}
'''
	result = subprocess.run([node, '-e', script, str(source)], capture_output=True, text=True)
	assert result.returncode == 0, result.stderr


def test_admission_event_wakes_idle_form_and_hidden_tab_waits_for_visibility():
	node = shutil.which('node')
	if not node:
		pytest.skip('node not installed')
	source = Path(__file__).resolve().parents[1] / 'optimus/doctype/optimus_session/optimus_session.js'
	script = r'''
const vm=require('node:vm'),fs=require('node:fs'),assert=require('node:assert/strict');
const requests=[], events=new Map(), domEvents=new Map(), timers=[];
let route=['Form','Optimus Session','doc'];
const ctx={__:x=>x,document:{hidden:false,addEventListener:(name,cb)=>domEvents.set(name,cb)},
 setTimeout:(fn,ms)=>{timers.push({fn,ms});return timers.length},clearTimeout:()=>{},
 frappe:{ui:{form:{on:()=>{}}},router:{on:()=>{}},realtime:{on:(name,cb)=>events.set(name,cb)},
 get_route:()=>route,call:r=>requests.push(r),utils:{escape_html:String},show_alert:()=>{}}};
vm.createContext(ctx);vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),ctx);
ctx._single_banner=()=>null;
const frm={doc:{name:'doc',session_uuid:'session',status:'Ready'},is_new:()=>false,
 remove_custom_button:()=>{},add_custom_button:()=>{},disable_save(){this.held=true},enable_save(){this.held=false}};
const reply=run=>requests.shift().callback({message:{status:'ok',can_act:false,plan:null,refresh:run}});
ctx.render_ai_buttons(frm);reply(null);assert.equal(timers.length,0);
events.get('optimus_ai_refresh_admitted')({session_uuid:'other'});assert.equal(requests.length,0);
events.get('optimus_ai_refresh_admitted')({session_uuid:'session'});assert.equal(requests.length,1);
reply({run_id:'a',seq:1,state:'queued',requested_at:1});assert(frm.held);assert.equal(timers.at(-1).ms,5000);
ctx.document.hidden=true;timers.at(-1).fn();assert.equal(requests.length,0);
events.get('optimus_ai_refresh_admitted')({session_uuid:'session'});assert.equal(requests.length,0);
ctx.document.hidden=false;domEvents.get('visibilitychange')();assert.equal(requests.length,1);
reply({run_id:'a',seq:2,state:'running',requested_at:1});assert(frm.held);
route=['List','Optimus Session'];events.get('optimus_ai_refresh_admitted')({session_uuid:'session'});
assert.equal(requests.length,0);
'''
	result = subprocess.run([node, '-e', script, str(source)], capture_output=True, text=True)
	assert result.returncode == 0, result.stderr


def test_admission_refusals_and_frappe_always_recover_save_and_bookkeeping():
	node = shutil.which("node")
	if not node:
		pytest.skip("node not installed")
	source = Path(__file__).resolve().parents[1] / "optimus/doctype/optimus_session/optimus_session.js"
	script = r'''
const vm=require('node:vm'),fs=require('node:fs'),assert=require('node:assert/strict');
const requests=[], messages=[], banners=[];
let manager=false;
const ctx={__:(s,args=[])=>s.replace(/\{(\d+)\}/g,(_,n)=>args[n]),setTimeout:()=>1,clearTimeout:()=>{},
 frappe:{ui:{form:{on:()=>{}}},router:{on:()=>{}},get_route:()=>['Form','Optimus Session','doc'],
 call:r=>requests.push(r),utils:{escape_html:String},msgprint:r=>messages.push(r),user:{has_role:()=>manager}}};
vm.createContext(ctx);vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),ctx);
ctx._single_banner=(frm,id,cls,html)=>{banners.push(html);return null;};
const frm={doc:{name:'doc',session_uuid:'session',status:'Ready'},is_dirty:()=>false,
 disable_save(){this.save_disabled=true;},enable_save(){this.save_disabled=false;},remove_custom_button:()=>{}};
ctx.cur_frm=frm;
function reset(){requests.length=0;frm.save_disabled=false;frm._optimus_ai={session_uuid:'session',epoch:0,delay:5000,busy:false,can_act:true};}
for(const refusal of [{status:429},{status:417},{exc_type:'ValidationError'}]){
 reset();ctx._refill_ai_call(frm,frm._optimus_ai,{});const req=requests.shift();
 assert.match(banners.at(-1),/Save is paused/);req.error(refusal);req.always(refusal);
 assert.equal(frm._optimus_ai.submitting,false);assert.equal(frm._optimus_ai.unknown,false);
 assert.equal(frm.save_disabled,false);assert.equal(requests.length,1);
 assert.match(messages.at(-1),/not started/);
}
for(const failure of [undefined,{status:500},{exc_type:'QueryTimeoutError'},{exc_type:'QueryDeadlockError'}]){
 reset();ctx._refill_ai_call(frm,frm._optimus_ai,{});const req=requests.shift();
 req.always(failure);assert.equal(frm._optimus_ai.submitting,false);assert.equal(frm.save_disabled,true);
 assert.equal(frm._optimus_ai.unknown,true);assert.match(banners.at(-1),/Checking whether/);
}
assert.doesNotMatch(ctx._ai_end_message({end_reason:'breaker'}),/Error Log/);
assert.match(ctx._ai_end_message({end_reason:'breaker'}),/administrator/);
reset();ctx._ai_poll(frm,frm._optimus_ai);const poll=requests.shift();
poll.always({exc_type:'QueryTimeoutError'});poll.error();
assert.equal(frm._optimus_ai.delay,10000,'always/error must back off only once');
manager=true;assert.match(ctx._ai_end_message({end_reason:'breaker'}),/Error Log/);
'''
	out = subprocess.run([node, "-e", script, str(source)], text=True, capture_output=True)
	assert out.returncode == 0, out.stderr


def test_progress_banner_reports_the_findings_the_selection_left_out():
	"""The run's ``gated`` and ``excluded`` counts reach the user, for automatic and manual runs."""
	node = shutil.which("node")
	if not node:
		pytest.skip("node not installed")
	source = Path(__file__).resolve().parents[1] / "optimus/doctype/optimus_session/optimus_session.js"
	script = r'''
const vm=require('node:vm'),fs=require('node:fs'),assert=require('node:assert/strict');
let banner;
const ctx={__:(s,args=[])=>s.replace(/\{(\d+)\}/g,(_,n)=>args[n]),
 frappe:{ui:{form:{on:()=>{}}},utils:{escape_html:String}}};
vm.createContext(ctx);vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),ctx);
ctx._single_banner=(_frm,_id,_cls,html)=>{banner=html;return null;};
function text(run){ctx._ai_progress_banner({},{busy:false,run:{state:'complete',...run}});return banner;}
const gated=/5 finding\(s\) were not sent to the AI\. Where the report shows them/, excluded=/2 finding\(s\) left out: their type is listed under Excluded finding types/;
for(const scope of ['all','fixes_missing']){
 const both=text({scope,gated:5,excluded:2});
 assert.match(both,gated);assert.match(both,excluded);
}
assert.match(text({gated:5,excluded:0}),gated);assert.doesNotMatch(banner,/Excluded finding types/);
assert.match(text({gated:0,excluded:2}),excluded);assert.doesNotMatch(banner,/not sent to the AI/);
for(const none of [{gated:0,excluded:0},{}])assert.doesNotMatch(text(none),/not sent to the AI|Excluded finding types/);
'''
	out = subprocess.run([node, "-e", script, str(source)], text=True, capture_output=True)
	assert out.returncode == 0, out.stderr
