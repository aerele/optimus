# `optimus.tests_integration`: real-bench integration tests

This directory is a sibling of `optimus/tests/`. The unit suite
(`optimus/tests/`) runs against a Frappe stub in the pure-pytest CI workflow.
This directory holds the tests that need a **live Frappe bench** with a real
MariaDB, a real Redis and real RQ workers. In CI,
`.github/workflows/integration.yml` runs them against a bench that
`.github/helper/install.sh` makes. It runs them on Frappe 15, 15.83.0 and 16.

## Why a separate directory

The `conftest.py` of the unit suite installs a Frappe **stub** at collection
time, so that `from optimus import …` works without a bench. Integration tests
need the **real** Frappe. Under the stub, they would fail. Two sibling
directories keep the two suites apart:

* `pytest optimus/tests/` collects ONLY unit tests. The unit workflow never
  goes into the integration directory.
* `bench --site test_site run-tests --app optimus --module
  optimus.tests_integration.<name>` loads ONLY the integration module that you
  name.

## Running locally

You need a Frappe bench with optimus installed. Use a disposable site, because
some tests delete `Optimus Session` rows. The site needs `allow_tests` in its
configuration. The CI helper script makes a new bench. On a bench that you have,
run the commands directly:

```
cd ~/frappe-bench
bench --site optimus.local run-tests \
    --app optimus \
    --module optimus.tests_integration.test_install_smoke

bench --site optimus.local run-tests \
    --app optimus \
    --module optimus.tests_integration.test_recording_lifecycle_e2e
```

Each of these two modules completes in well under a minute on a warm bench.

To run all the modules in one command:

```
bench --site optimus.local run-tests --app optimus
```

This command runs every `FrappeTestCase` subclass under
`optimus/tests_integration/`. With no `--module`, Frappe imports every
`test_*.py` file in the app, and this includes `optimus/tests/`. It runs only
`unittest.TestCase` subclasses, such as `frappe.tests.utils.FrappeTestCase`. The
unit tests are plain pytest tests, so they do not run here.

But their imports must work. Therefore, first install the test dependencies into
the bench environment, as `.github/helper/install.sh` does. CI does not use this
command. It runs one `--module` command for each module.

## Fixtures (`conftest.py`)

`conftest.py` defines three pytest fixtures. `bench run-tests` uses the
`unittest` runner, so it does **not** apply them, and no current test module uses
them. Thus, a test must clean up its own data. `FrappeTestCase` rolls back only
at the end of each test class, and it does not undo committed rows.

* **`test_site`**: gives `frappe.local.site` (the site that the runner
  connected to). Tests rarely need it, but it is useful for a shell call such as
  `bench --site {test_site} …`.
* **`cleanup_session`**: autouse. In a pytest run, after every test, it
  hard-deletes the `Optimus Session` rows of the current user. It also clears the
  Redis active-session pointer of that user.

    This cleanup is an extra defence. `FrappeTestCase` rolls back only at the end
    of each test class, so DB rows can go from one test to the next. The analyze
    pipeline also writes through a background-worker connection that escapes the
    rollback. Redis has the same problem.

* **`seeded_session`**: a helper. It calls `api.start` and gives the
  `session_uuid`. At teardown, it calls `api.stop` and waits up to 60 s for the
  session to reach a terminal state (`Ready` / `Failed`).

## The "no flakiness" rule

A flaky integration test goes into **quarantine**. CI does not retry it.

If a test fails from time to time in CI:

1. Within 24 hours, add `@unittest.skip("quarantined: see #N")` on the test
   method. A pytest mark has no effect under `bench run-tests`.
2. If that test is the only test in its module, also remove the module from
   `INTEGRATION_MODULES`. `scripts/check_integration_log.py` fails a module in
   which all the tests are skipped.
3. File a GitHub issue with the CI logs. On failure, CI uploads them as the
   `integration-logs-<frappe>` artifact.
4. The next PR that comes through fixes the root cause. If the behaviour cannot
   be made deterministic, that PR removes the test.

Retry-on-failure is OFF. We want flakiness to show. We do not want to hide it.

## Adding a new integration test

Use the harness pattern of the current tests:

```python
# optimus/tests_integration/test_<feature>.py
import frappe
from frappe.tests.utils import FrappeTestCase


class TestMyFeature(FrappeTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        frappe.set_user("Administrator")  # or another fixture user

    def test_my_invariant(self):
        # Direct frappe.db / frappe.cache / api calls no mocks.
        ...
```

Add the new module to the `INTEGRATION_MODULES` list in the "Run the integration
suite" step of `.github/workflows/integration.yml`. Write one line for each
file. CI runs one `bench run-tests --module …` command for each line, and each
module writes its own log file.

## Extraction roadmap

The architecture review found seven high-ROI integration scenarios. Five are
done and two are deferred. Each one is a separate follow-up PR that uses the
harness above:

| Test | What it adds | Catches |
|---|---|---|
| ✓ `test_atomic_lua_merge_concurrent.py` (done in v0.12.1) | A concurrent test with a real Redis and real Lua. It checks the invariants of the three v0.7.x changes (the recording+status race, distinct job_ids, setdefault first-writer-wins, the fallback path) | Loss of fields when workers compete |
| ✓ `test_regenerate_reports_idempotent.py` (done in v0.12.4) | Calls `api.regenerate_reports` twice and compares the two HTML outputs byte by byte (it patches `renderer._now_iso` for determinism). Confirms that the attachment is on `raw_report_file` and that a change to a session field gives different HTML. Also confirms that sessions with status Failed still render again | The re-render path gives the same bytes on consecutive calls. A silent cache or non-determinism breaks roll-forward after an upgrade |
| ✓ `test_phase2_tool_orphan_recovery.py` (done in v0.12.5) | Leaks `sys.monitoring` tool 2 as `line_profiler` and calls `optimus._startup_probe_tool2()`. Asserts that the probe reclaims the leak (the tool is free and the events are clear). Also asserts that the probe respects the ownership of tools that are not line_profiler, and that it does nothing when tool 2 is free | The v0.7.x `fbf3179` fix holds after real worker restarts. Without it, a worker traces the lines of every later request, so the CPU peaks and the UI freezes |
| ✓ `test_safe_report_self_contained_on_real_bench.py` (done in v0.12.6) | Renders a session with `api.regenerate_reports` and reads the attached HTML file from disk. Asserts that there are no remote-fetch URLs (`src=https?:` / `<link href=https?:` / `@import` / `url(http`) and no `<script>` tags (inline or external). Also asserts that there are no references to bench-local assets (`/assets/`, `/files/`, `/api/method/`) | The self-containment canary holds when assets go through the real Frappe file_manager paths. The report must stay usable when you send it to someone |
| ✓ `test_janitor_sweeps_actually_delete.py` (done in v0.12.7) | Seeds Optimus Sessions with a set `started_at` and status, then runs `janitor.sweep_old_sessions`. Asserts that a 100-day Ready session is deleted, and that a Ready session at half of the retention period stays. Asserts that a 100-day Analyzing session stays, because only terminal states are deleted. Also asserts that attached File rows are deleted with their parent session | The daily retention cron really deletes (it does not only mark). Attached File rows do not become orphans. Active sessions stay, whatever their age |
| `test_file_permission_hook.py` (deferred, PR-0b) | A real-bench `has_controller_permissions` check on a File, for the PR-0b fix. The details are below this table | A future change in Frappe core to the loop of `has_controller_permissions` (on either version), or a change to the order of installed-app hooks. Such a change can silently bring back the "every File denied" regression on v16, or an "every File granted" leak on v15. Unit tests (which fake the loop) cannot see it |
| `test_session_gate_share_matrix.py` (deferred) | Seeds an Optimus Session that a plain Optimus User started. Then, under `frappe.set_user`, it calls `api._session_action_gate(uuid, action="regenerate_reports")` as six users. The first three are: the owner; a read-sharee (`frappe.share.add_docshare("Optimus Session", name, user, read=1)`); a write-sharee (`read=1, write=1`). The other three are: a System Manager; a stranger with the Optimus User role; the owner whom a User Permission restricts to a different session. It expects allow, deny, allow, allow, deny, deny. Then `api.regenerate_reports` as the owner attaches a report | A change in the Frappe permission engine (if_owner read, share rights, User Permission filters) that the unit fakes in `optimus/tests/gate_fakes.py` cannot see |

`test_file_permission_hook.py` covers these cases:

* a public non-Optimus File, for Guest or a stranger
* an Optimus Session report file, for System Manager, for the recording user and
  for a stranger
* a read-sharee (DocShare, not a role), who is denied the `recordings_file`
  snapshot

It asserts that the PR-0b fix holds against the real hook merge and
installed-app order of Frappe. The fix is
`optimus.permissions.file_has_permission` that defers with `_no_objection()`
(`True` on Frappe 16, `None` on Frappe 15), with `recordings_file` in
`_GATED_FIELDS`.

On a Frappe 15 bench it also asserts that the private File of another user stays
denied. There, it also asserts that an own, shared or public File is allowed.
The unit tests with a copied loop in
`optimus/tests/test_permissions_file_hook.py` are not enough.

Each deferred test is about 100-200 LOC. When you choose work, take the one with
the highest impact.

## Justification rule

Each integration test costs about 5 seconds of CI wall time. That is cheap
compared to the bench bootstrap. But integration tests are harder to debug than
unit tests, harder to keep deterministic, and they make contribution harder.

**Before you add an integration test, ask: can a unit test catch this?** If yes,
write the unit test instead. Use the integration suite only for behaviour that
really needs the handoff between components (Redis ↔ MariaDB ↔ RQ ↔ the hooks
of Optimus).
