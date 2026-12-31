# Copyright (c) 2026, Optimus contributors
# For license information, please see license.txt

"""Opt-in auto-arm of a line-profile pass after analyze.

When ``optimus_phase2_auto_arm`` is set in site_config, analyze arms a pass
on the recommended hot-path functions so the user re-runs the flow once to
get line data. Opt-in, admin-only, best-effort (never fails analyze).
"""

import inspect
import json
import types

import frappe
import pytest

from optimus import analyze
from optimus.tests.call_tree_fakes import FakeFiles, marker
from optimus.tests.gate_fakes import DOCNAME

pytestmark = pytest.mark.rq


class FakeCache:
	def __init__(self, store=None):
		self.store = dict(store or {})

	def get_value(self, k):
		return self.store.get(k)


class FakeDoc:
	def __init__(self, user="u@x.com", phase_2_runs=None, actions=None):
		self.name = DOCNAME
		self.user = user
		self.owner = user
		self.session_uuid = "sess-1"
		self._tables = {"phase_2_runs": list(phase_2_runs or []), "actions": list(actions or [])}
		self.flags = types.SimpleNamespace()
		self.saved = False

	@property
	def actions(self):
		return self._tables.get("actions")

	def get(self, key):
		return self._tables.get(key)

	def append(self, table, row):
		self._tables.setdefault(table, []).append(row)
		return row

	def save(self, *a, **k):
		self.saved = True


@pytest.fixture
def arm_env(monkeypatch):
	"""Wire _auto_arm_phase2's collaborators. Defaults: conf ON, user free,
	one recommended candidate, capture.start returns it eligible."""
	state = types.SimpleNamespace(
		conf={"optimus_phase2_auto_arm": True},
		doc=FakeDoc(),
		cache=FakeCache(),
		candidates=[{"dotted_path": "ugly_code.python.common.bg_recheck_users",
			"recommended": True}],
		start_calls=[],
		published=[],
		lock_calls=[],
		prepared=[], stopped=[], cleaned=[],
	)
	monkeypatch.setattr(frappe, "conf",
		types.SimpleNamespace(get=lambda k, d=None: state.conf.get(k, d)), raising=False)
	monkeypatch.setattr(frappe, "cache", state.cache, raising=False)
	monkeypatch.setattr(frappe, "get_doc", lambda *a, **k: state.doc, raising=False)
	monkeypatch.setattr(frappe, "as_json", lambda v: "[]", raising=False)
	monkeypatch.setattr(frappe, "publish_realtime",
		lambda *a, **k: state.published.append((a, k)), raising=False)
	monkeypatch.setattr(frappe, "log_error", lambda *a, **k: None, raising=False)
	monkeypatch.setattr(frappe, "logger",
		lambda: types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None),
		raising=False)
	monkeypatch.setattr(analyze, "safe_commit", lambda: None, raising=False)
	from optimus import api
	monkeypatch.setattr(api, "now_datetime", lambda: "2026-05-21 09:00:00")
	monkeypatch.setattr(api, "_lock_phase2_for_write", lambda docname: state.lock_calls.append(docname))
	monkeypatch.setattr(api, "_save_parent_bypassing_perms", lambda parent: parent.save())
	monkeypatch.setattr(frappe, "db", types.SimpleNamespace(rollback=lambda: None,
		get_value=lambda *a, **k: {"name": "PS-1", "user": state.doc.user}))

	# get_config → phase2_max_runs_per_session cap.
	import optimus.settings as settings_mod
	monkeypatch.setattr(settings_mod, "get_config",
		lambda: types.SimpleNamespace(phase2_max_runs_per_session=10), raising=False)

	# Patch the line_profile collaborators on the REAL (already-imported)
	# modules `from optimus.line_profile import capture` binds the package
	# attribute, so sys.modules swapping wouldn't take effect under bench.
	import optimus.line_profile.capture as cap_real
	import optimus.line_profile.jobs as jobs
	import optimus.line_profile.picker as picker_real
	monkeypatch.setattr(jobs, "_authorized", lambda parent, user: True)
	state.prepare_kwargs = []
	def _prepare(picks, **kwargs):
		state.prepared.append(picks)
		state.prepare_kwargs.append(kwargs)
		return picks
	monkeypatch.setattr(cap_real, "prepare_line_profile_picks", _prepare)
	monkeypatch.setattr(cap_real, "stop_line_profile_pass", lambda run, user: state.stopped.append((run, user)))
	monkeypatch.setattr(cap_real, "cleanup_run", lambda run: state.cleaned.append(run))

	def _start(session_uuid, run_uuid, user, picks=None, *, prepared=None):
		picks = prepared if prepared is not None else picks
		assert state.lock_calls == ["PS-1"], "auto-arm must reserve against concurrent AI first"
		state.start_calls.append({"picks": picks, "user": user})
		# Echo picks back as eligible (the resolved-meta shape).
		return [{"dotted_path": p["dotted_path"], "source": p.get("source", "curated"),
			"eligible": True} for p in picks]
	monkeypatch.setattr(cap_real, "start_line_profile_pass", _start, raising=False)
	monkeypatch.setattr(picker_real, "_build_tree_indented_candidates",
		lambda trees: state.candidates, raising=False)

	# Deterministic now_datetime for the appended row.
	import frappe.utils as futils
	monkeypatch.setattr(futils, "now_datetime", lambda: "2026-05-21 09:00:00", raising=False)

	return state


def test_auto_arm_does_not_capture_over_a_concurrent_ai_refresh(arm_env, monkeypatch):
	from optimus import api
	def refused(*a):
		raise RuntimeError("fake active AI refresh")
	monkeypatch.setattr(api, "_lock_phase2_for_write", refused)
	analyze._auto_arm_phase2("PS-1", _ctx())
	assert not arm_env.start_calls and not arm_env.doc.saved


def _ctx():
	return types.SimpleNamespace(session_uuid="sess-1")


class TestAutoArmPhase2:
	def test_armed_when_enabled_with_recommended_picks(self, arm_env):
		analyze._auto_arm_phase2("PS-1", _ctx())
		assert len(arm_env.start_calls) == 1
		assert arm_env.start_calls[0]["picks"] == [
			{"dotted_path": "ugly_code.python.common.bg_recheck_users", "source": "curated"}
		]
		# A Recording row was appended.
		runs = arm_env.doc.get("phase_2_runs")
		assert len(runs) == 1 and runs[0]["status"] == "Recording"
		assert arm_env.doc.saved is True

	def test_publishes_armed_alert_with_count(self, arm_env):
		"""On arm, the user gets a realtime alert telling them to re-run + Stop
		(auto-arm happens async during analyze, off-form)."""
		analyze._auto_arm_phase2("PS-1", _ctx())
		assert len(arm_env.published) == 2
		assert arm_env.published[0][0][1]["event_id"] == arm_env.published[1][0][1]["event_id"]
		args, kwargs = arm_env.published[0]
		event = args[0] if args else kwargs.get("event")
		assert event == "optimus_phase2_armed"
		payload = (args[1] if len(args) > 1 else kwargs.get("message")) or {}
		assert payload.get("count") == 1

	def test_noop_when_disabled(self, arm_env):
		arm_env.conf["optimus_phase2_auto_arm"] = False
		analyze._auto_arm_phase2("PS-1", _ctx())
		assert arm_env.start_calls == []
		assert arm_env.published == []  # no alert when nothing armed

	def test_noop_when_no_recommended_candidates(self, arm_env):
		arm_env.candidates = [{"dotted_path": "x.y", "recommended": False}]
		analyze._auto_arm_phase2("PS-1", _ctx())
		assert arm_env.start_calls == []

	def test_noop_without_an_error_when_no_recommended_function_is_eligible(self, arm_env, monkeypatch):
		"""Every recommended function can be ineligible (for example Optimus's own code): auto-arm
		arms nothing and records no failure; the manual path still raises the error to the user."""
		import optimus.ai_fix as ai_fix
		import optimus.line_profile.capture as cap_real

		failures = []
		monkeypatch.setattr(ai_fix, "log_ai_failure", lambda *a, **k: failures.append(a))

		def none_eligible(picks, **kwargs):
			arm_env.prepared.append(picks)
			raise cap_real.NoEligiblePickError("No selected function can be line-profiled: x")

		monkeypatch.setattr(cap_real, "prepare_line_profile_picks", none_eligible)
		analyze._auto_arm_phase2("PS-1", _ctx())
		assert arm_env.prepared, "the picks were prepared, then skipped"
		assert failures == []
		assert arm_env.start_calls == [] and arm_env.published == [] and arm_env.lock_calls == []
		assert arm_env.doc.get("phase_2_runs") in (None, []) and arm_env.doc.saved is not True

	def test_the_skip_is_logged_at_debug_with_the_session_and_the_reason(self, arm_env, monkeypatch):
		import optimus.line_profile.capture as cap_real

		lines = []
		log = types.SimpleNamespace(**{
			level: (lambda text, _level=level: lines.append((_level, text)))
			for level in ("debug", "info", "warning", "error")
		})
		monkeypatch.setattr(frappe, "logger", lambda *a, **k: log, raising=False)

		def none_eligible(picks, **kwargs):
			raise cap_real.NoEligiblePickError("No selected function can be line-profiled: x")

		monkeypatch.setattr(cap_real, "prepare_line_profile_picks", none_eligible)
		analyze._auto_arm_phase2("PS-1", _ctx())
		assert [level for level, _text in lines] == ["debug"]
		assert "sess-1" in lines[0][1]
		assert "every recommended function was ineligible" in lines[0][1]
		assert "Optimus's own code" in lines[0][1]

	def test_a_failing_logger_does_not_break_the_skip(self, arm_env, monkeypatch):
		import optimus.line_profile.capture as cap_real

		def broken(*a, **k):
			raise RuntimeError("no logger")

		monkeypatch.setattr(frappe, "logger", broken, raising=False)

		def none_eligible(picks, **kwargs):
			raise cap_real.NoEligiblePickError("x")

		monkeypatch.setattr(cap_real, "prepare_line_profile_picks", none_eligible)
		analyze._auto_arm_phase2("PS-1", _ctx())
		assert arm_env.start_calls == []

	def test_another_capture_error_is_still_logged_as_a_failure(self, arm_env, monkeypatch):
		import optimus.ai_fix as ai_fix
		import optimus.line_profile.capture as cap_real

		failures = []
		monkeypatch.setattr(ai_fix, "log_ai_failure", lambda *a, **k: failures.append(a))

		def too_big(picks):
			raise cap_real.CaptureError("Selected source exceeds the capture size limit.")

		monkeypatch.setattr(cap_real, "prepare_line_profile_picks", too_big)
		analyze._auto_arm_phase2("PS-1", _ctx())
		assert [a[0] for a in failures] == ["optimus ai auto-arm line profiling"]
		assert arm_env.start_calls == []

	def test_noop_when_over_run_cap(self, arm_env, monkeypatch):
		import optimus.settings as settings_mod
		monkeypatch.setattr(settings_mod, "get_config",
			lambda: types.SimpleNamespace(phase2_max_runs_per_session=2))
		arm_env.doc._tables["phase_2_runs"] = [{"run_uuid": "a"}, {"run_uuid": "b"}]
		analyze._auto_arm_phase2("PS-1", _ctx())
		assert arm_env.start_calls == []

	def test_failed_runs_do_not_use_up_the_run_cap(self, arm_env, monkeypatch):
		import optimus.settings as settings_mod
		monkeypatch.setattr(settings_mod, "get_config",
			lambda: types.SimpleNamespace(phase2_max_runs_per_session=2))
		arm_env.doc._tables["phase_2_runs"] = [{"run_uuid": "a", "status": "Failed"}, {"run_uuid": "b", "status": "Ready"}]
		analyze._auto_arm_phase2("PS-1", _ctx())
		assert len(arm_env.start_calls) == 1

	def test_zero_cap_means_unlimited(self, arm_env, monkeypatch):
		"""``phase2_max_runs_per_session = 0`` means no cap: auto-arm fires
		even with many existing runs."""
		import optimus.settings as settings_mod
		monkeypatch.setattr(settings_mod, "get_config",
			lambda: types.SimpleNamespace(phase2_max_runs_per_session=0))
		# Way over the legacy default of 10 would normally block.
		arm_env.doc._tables["phase_2_runs"] = [
			{"run_uuid": f"r{i}"} for i in range(25)
		]
		analyze._auto_arm_phase2("PS-1", _ctx())
		# Arm fired the cap didn't block.
		assert arm_env.start_calls, "cap = 0 must let auto-arm fire"

	def test_noop_when_user_busy(self, arm_env):
		arm_env.cache.store["profiler:lp:active:u@x.com"] = "some-run"
		analyze._auto_arm_phase2("PS-1", _ctx())
		assert arm_env.start_calls == []

	def test_never_raises(self, arm_env, monkeypatch):
		# Force an internal error; _auto_arm_phase2 must swallow it.
		monkeypatch.setattr(frappe, "get_doc", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")), raising=False)
		analyze._auto_arm_phase2("PS-1", _ctx())  # must not raise

	def test_ignored_app_candidates_are_dropped(self, arm_env, monkeypatch):
		"""A recommended candidate whose app is on the Ignored Apps list must
		not be auto-armed (same filter the manual picker applies)."""
		import optimus.settings as settings_mod
		monkeypatch.setattr(settings_mod, "get_config",
			lambda: types.SimpleNamespace(phase2_max_runs_per_session=10,
				ignored_apps=("ignored_app",)))
		arm_env.candidates = [
			{"dotted_path": "ignored_app.tasks.slow", "app": "ignored_app",
				"recommended": True},
			{"dotted_path": "my_app.tasks.slow", "app": "my_app",
				"recommended": True},
		]
		analyze._auto_arm_phase2("PS-1", _ctx())
		assert len(arm_env.start_calls) == 1
		armed = [p["dotted_path"] for p in arm_env.start_calls[0]["picks"]]
		assert armed == ["my_app.tasks.slow"]  # ignored_app dropped


class TestAutoArmChoosesAndSkips:
	def frames(self, arm_env, count):
		arm_env.candidates = [
			{"dotted_path": f"my_app.mod.f{i}", "cumulative_ms": 100 + i, "recommended": True}
			for i in range(count)
		]

	def test_arms_the_hottest_hundred_without_refusing(self, arm_env):
		self.frames(arm_env, 150)
		analyze._auto_arm_phase2("PS-1", _ctx())
		picks = arm_env.start_calls[0]["picks"]
		assert [p["dotted_path"] for p in picks] == [f"my_app.mod.f{i}" for i in range(149, 49, -1)]

	def test_prepares_as_server_chosen(self, arm_env):
		analyze._auto_arm_phase2("PS-1", _ctx())
		assert arm_env.prepare_kwargs == [{"server_chosen": True}]

	def test_one_malformed_path_neither_refuses_the_batch_nor_takes_a_slot(self, arm_env):
		self.frames(arm_env, 100)
		arm_env.candidates.insert(0, {"dotted_path": "bare_name", "cumulative_ms": 9999, "recommended": True})
		arm_env.candidates.insert(0, {"dotted_path": "a..b", "cumulative_ms": 9998, "recommended": True})
		analyze._auto_arm_phase2("PS-1", _ctx())
		picks = arm_env.start_calls[0]["picks"]
		assert len(picks) == 100 and all(p["dotted_path"].startswith("my_app.") for p in picks)

	def nothing(self, arm_env, monkeypatch, skipped):
		import optimus.line_profile.capture as cap_real
		from optimus import ai_fix, safe_call
		lines, failures = [], []
		monkeypatch.setattr(safe_call, "log_line", lambda message, **kw: lines.append((message, kw)))
		monkeypatch.setattr(ai_fix, "log_ai_failure", lambda *a, **k: failures.append(a))

		def refuse(picks, **kwargs):
			raise cap_real.NoEligibleSource("No selected function has eligible source.", skipped)

		monkeypatch.setattr(cap_real, "prepare_line_profile_picks", refuse)
		return lines, failures

	def test_nothing_capturable_logs_the_first_reasons_and_publishes_them(self, arm_env, monkeypatch):
		skipped = [{"function": f"my_app.mod.f{i}", "reason": f"reason {i}"} for i in range(7)]
		lines, failures = self.nothing(arm_env, monkeypatch, skipped)
		analyze._auto_arm_phase2("PS-1", _ctx())
		assert not arm_env.start_calls and not failures
		assert len(lines) == 1
		message, kwargs = lines[0]
		assert kwargs == {"level": "error"}
		assert "none of 1 hot function(s)" in message and "reason 0" in message and "reason 2" in message
		assert "reason 3" not in message and "my_app" not in message and "/" not in message
		event = arm_env.published[0][0]
		assert event[0] == "optimus_phase2_not_armed"
		assert event[1]["skipped_count"] == 7 and len(event[1]["skipped"]) == 7

	def test_nothing_capturable_because_of_own_code_alone_stays_quiet(self, arm_env, monkeypatch):
		from optimus.line_profile.picker import OWN_CODE_REASON
		skipped = [{"function": "optimus.analyze.run", "reason": OWN_CODE_REASON}]
		lines, failures = self.nothing(arm_env, monkeypatch, skipped)
		analyze._auto_arm_phase2("PS-1", _ctx())
		assert not arm_env.start_calls and not failures and not lines and not arm_env.published

	def test_a_capture_error_that_is_not_nothing_capturable_is_not_hidden(self, arm_env, monkeypatch):
		import optimus.line_profile.capture as cap_real

		def broken(picks, **kwargs):
			raise cap_real.CaptureError("Line profiling is unavailable.")

		monkeypatch.setattr(cap_real, "prepare_line_profile_picks", broken)
		from optimus import ai_fix
		seen = []
		monkeypatch.setattr(ai_fix, "log_ai_failure", lambda label, exc: seen.append(exc))
		analyze._auto_arm_phase2("PS-1", _ctx())
		assert not arm_env.start_calls and not arm_env.published
		assert [str(exc) for exc in seen] == ["Line profiling is unavailable."], "the real failure is logged"

	def test_a_partial_skip_is_logged_below_error(self, arm_env, monkeypatch):
		import optimus.line_profile.capture as cap_real
		from optimus import safe_call
		lines = []
		monkeypatch.setattr(safe_call, "log_line", lambda message, **kw: lines.append((message, kw)))
		monkeypatch.setattr(cap_real, "start_line_profile_pass", lambda *a, **k: [
			{"dotted_path": "my_app.mod.good", "source": "curated", "eligible": True},
			{"dotted_path": "my_app.mod.bad", "source": "curated", "eligible": False, "ineligible_reason": "r"}])
		analyze._auto_arm_phase2("PS-1", _ctx())
		assert len(lines) == 1 and lines[0][1] == {"level": "info"}
		assert "skipped 1 hot function(s)" in lines[0][0] and "my_app" not in lines[0][0]

	def test_the_alert_lists_skipped_functions_and_the_run_row_keeps_them(self, arm_env, monkeypatch):
		import optimus.line_profile.capture as cap_real
		def start(session_uuid, run_uuid, user, picks=None, *, prepared=None):
			return [{"dotted_path": "my_app.mod.good", "source": "curated", "eligible": True},
				{"dotted_path": "my_app.mod.bad", "source": "curated", "eligible": False,
					"ineligible_reason": "it is longer than 5000 lines"}]
		monkeypatch.setattr(cap_real, "start_line_profile_pass", start)
		monkeypatch.setattr(frappe, "as_json", json.dumps, raising=False)
		analyze._auto_arm_phase2("PS-1", _ctx())
		payload = arm_env.published[0][0][1]
		assert payload["skipped"] == [{"function": "my_app.mod.bad", "reason": "it is longer than 5000 lines"}]
		assert payload["skipped_count"] == 1 and payload["count"] == 1
		stored = json.loads(arm_env.doc.get("phase_2_runs")[0]["picks_json"])
		assert {"dotted_path": "my_app.mod.bad", "source": "curated", "eligible": False,
			"ineligible_reason": "it is longer than 5000 lines"} in stored


def test_run_calls_auto_arm_after_ready():
	src = inspect.getsource(analyze.run)
	assert "_auto_arm_phase2" in src
	# Must be after the Ready status write.
	ready_idx = src.find('"status", "Ready"')
	assert ready_idx != -1 and src.find("_auto_arm_phase2", ready_idx) != -1


def test_auto_arm_rechecks_run_cap_after_taking_the_admission_lock(arm_env, monkeypatch):
	from optimus import api, settings
	monkeypatch.setattr(settings, "get_config", lambda: types.SimpleNamespace(phase2_max_runs_per_session=1))
	def locked(*a):
		arm_env.lock_calls.append("PS-1")
		arm_env.doc._tables["phase_2_runs"] = [{"run_uuid": "concurrent-pass"}]
	monkeypatch.setattr(api, "_lock_phase2_for_write", locked)
	analyze._auto_arm_phase2("PS-1", _ctx())
	assert not arm_env.start_calls and not arm_env.doc.saved


def test_the_cap_recheck_under_the_lock_also_ignores_failed_runs(arm_env, monkeypatch):
	from optimus import api, settings
	monkeypatch.setattr(settings, "get_config", lambda: types.SimpleNamespace(phase2_max_runs_per_session=1))
	def locked(*a):
		arm_env.lock_calls.append("PS-1")
		arm_env.doc._tables["phase_2_runs"] = [{"run_uuid": "concurrent-pass", "status": "Failed"}]
	monkeypatch.setattr(api, "_lock_phase2_for_write", locked)
	analyze._auto_arm_phase2("PS-1", _ctx())
	assert len(arm_env.start_calls) == 1


def test_auto_arm_prepares_before_lock_and_persists_actor(arm_env, monkeypatch):
	from optimus import api
	def lock(*args):
		assert arm_env.prepared
		arm_env.lock_calls.append("PS-1")
	monkeypatch.setattr(api, "_lock_phase2_for_write", lock)
	analyze._auto_arm_phase2("PS-1", _ctx())
	assert arm_env.doc.get("phase_2_runs")[0]["recording_user"] == arm_env.doc.user


@pytest.mark.rq
def test_auto_arm_preserves_worker_timeout_after_saved_profiling(arm_env, monkeypatch):
	JobTimeoutException = pytest.importorskip("rq.timeouts", exc_type=ImportError).JobTimeoutException
	original = JobTimeoutException("fake timeout")
	def fail(*args):
		raise original
	monkeypatch.setattr(frappe, "get_doc", fail)
	with pytest.raises(JobTimeoutException) as caught:
		analyze._auto_arm_phase2("PS-1", _ctx())
	assert caught.value is not original and caught.value.__context__ is None
	assert not arm_env.start_calls


def test_auto_arm_save_failure_cleans_its_capture(arm_env, monkeypatch):
	def fail(*a, **kw):
		raise ValueError("simulated save failure")
	monkeypatch.setattr(arm_env.doc, "save", fail)
	analyze._auto_arm_phase2("PS-1", _ctx())
	assert len(arm_env.stopped) == 1
	assert arm_env.stopped[0][1] == arm_env.doc.user
	assert arm_env.cleaned == [arm_env.stopped[0][0]]


def test_auto_arm_rechecks_capturing_users_permission(arm_env, monkeypatch):
	from optimus.line_profile import jobs
	monkeypatch.setattr(jobs, "_authorized", lambda parent, user: False)
	analyze._auto_arm_phase2("PS-1", _ctx())
	assert not arm_env.start_calls and not arm_env.doc.saved


def test_auto_arm_reads_a_tree_that_was_saved_to_a_file(arm_env, monkeypatch):
	import optimus.line_profile.picker as picker_real

	tree = {"function": "<root>", "children": [{"function": "bg_recheck_users", "children": []}]}
	FakeFiles().install(monkeypatch).add(tree)
	arm_env.doc = FakeDoc(actions=[types.SimpleNamespace(call_tree_json=marker(), call_tree_overflow_file=None)])
	seen = []
	monkeypatch.setattr(picker_real, "_build_tree_indented_candidates",
		lambda trees: seen.append(trees) or arm_env.candidates)

	analyze._auto_arm_phase2("PS-1", _ctx())

	assert seen == [[tree]] and len(arm_env.start_calls) == 1
