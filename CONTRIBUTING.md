# Contributing to Optimus

Optimus is the Frappe performance profiler that Aerele maintains. It is an installable app
for Frappe v15 and v16. It is not a SaaS, and it has no separate frontend bundler. This
guide gives the day-to-day contribution steps.

## Local setup

```bash
# In your Frappe bench:
bench get-app https://github.com/aerele/optimus.git

# Optimus cannot install next to the legacy ``frappe_profiler`` app.
# If you have that app, uninstall it before ``install-app``:
bench --site <yoursite> uninstall-app frappe_profiler
bench --site <yoursite> install-app optimus
bench --site <yoursite> migrate
```

## Test gate

Each PR must pass the full test suite and `ruff check`:

```bash
# One time: install the test tools into the bench environment:
cd <bench-root> && env/bin/pip install pytest pytest-cov hypothesis Faker pdfplumber pypdf jsonschema 'ruff>=0.6,<1'

# Full suite:
cd <bench-root> && env/bin/python -m pytest apps/optimus/optimus/tests/ -q

# Lint:
env/bin/python -m ruff check apps/optimus/optimus/

# Coverage (needs pytest-cov; run from the app dir so pyproject.toml is read):
cd <bench-root>/apps/optimus && ../../env/bin/python -m pytest optimus/tests/ --cov --cov-report=term-missing:skip-covered
```

The `test_pdf_export.py` module can need a writable `logs/cssutils.log`. If a run fails on a
missing log file, create the directory for that file. CI runs this module. For a local run,
you can skip it with `--ignore=apps/optimus/optimus/tests/test_pdf_export.py`. Change this
as your bench setup needs.

The suite also holds a lint gate against tests that read a file of the repository
(`optimus/tests/test_lint_repo_reads.py`). The gate counts each read of a repo file, JSON
and data files too, not only source, JS, Markdown, HTML or CHANGELOG text. A new read fails
the gate, and the message gives the file and line. Test the behaviour instead. Docs and
CHANGELOG pins belong only in `test_docs_truth.py`.

A read can be correct, for example a data file that the code reads, or a contract between a
data file and the code. Mark such a read with
`# test-lint: repo-read-ok <reason of at least 3 words>` after the read on its line, or on a
separate line just above it. In the same PR, raise `MARKED_TOTAL` in
`optimus/tests/repo_reads_baseline.py`, so the reviewer sees each new waiver.

Security and redaction tests stay protected. This includes the source-level audits (API
gate, Redis, log, mask). A new audit of that kind takes a marker with a reason.

The `BASELINE` of the baseline module counts the reads that each file already has. When you
remove a read, lower its count. The failure message prints the line to paste or delete.
After a rebase, a red baseline can need the baseline owner to run the scan again and update
the counts. Never raise a count to hide a new read.

## Integration tests (real bench)

The unit suite above needs no site. On CI, it runs against a Frappe stub. The integration
suite at `optimus/tests_integration/` runs against a real bench, real MariaDB, real Redis
and real RQ. It finds regressions in the handoff between components, which the unit stubs
cannot reach.

In CI, `.github/workflows/integration.yml` uses `.github/helper/install.sh` to make a fresh
Frappe bench and install optimus. It uses Frappe v15 and v16. Then it runs the integration
modules. It runs on pull requests to `main` and `develop`, on push to `main` and `develop`,
daily at 04:00 UTC and on manual dispatch.

To run them locally:

```bash
cd <bench-root>
bench --site <your-site> run-tests --app optimus \
    --module optimus.tests_integration.test_install_smoke

bench --site <your-site> run-tests --app optimus \
    --module optimus.tests_integration.test_recording_lifecycle_e2e
```

To add an integration test, first read `optimus/tests_integration/README.md`. It gives the
harness pattern, the roadmap for the deferred tests and the "no flakiness" rule. An
integration test must justify its bench cost. Write a unit test instead when you can.

## Test layout

The unit tests are in `optimus/tests/`. When `frappe` is not installed, `optimus/tests/conftest.py`
installs a Frappe stub.

| Path | Contents |
|---|---|
| `optimus/tests/test_<analyzer>*.py` | Unit tests for one analyzer. |
| `optimus/tests/fixtures/` | Shared test data, for example JSON files with recordings. |
| `optimus/tests/test_frontend_assets.py` | Guards for the widget, the session form and list scripts, and the widget CSS. It runs `node --check` on the scripts. |
| `optimus/tests/browser/` | A manual check of the floating widget in real Chrome. CI does not run it. |
| `optimus/tests_integration/` | Tests that need a real bench. |

Remove private data from a new fixture before you commit it.

## Documentation

The user docs are in `docs/`. The site <https://aerele.github.io/optimus/> shows them.

- Give each topic one page. Add a new page to `nav` in `mkdocs.yml`.
- `optimus/tests/test_docs_truth.py` compares the docs with the code. It also checks links, headings and words.
- That test also pins some sentences to one page. If you move such a sentence, change `_PIN_HOME` in that file.
- `optimus/tests/test_docs_truth.py` checks the Playground.
- Before you change the sample report or an image, read [the sample guide](docs/samples/README.md) and [the image guide](docs/assets/README.md).

To build the site, use Python 3.11.5 or newer in a separate virtual environment. Run `pip install -r docs/requirements.txt`. Then run `scripts/build_docs.sh`. The build fails on each warning.

The `Docs` workflow builds the site on each pull request. It deploys the site only from `main`, on a push or on a manual run. A change that touches only the docs needs no version bump.

## Pre-commit

Install the hook once for each clone:

```bash
pip install pre-commit
pre-commit install
```

`.pre-commit-config.yaml` runs `ruff check --fix` on each commit. It does not include a
format check, on purpose. A full reformat is a separate, deliberate commit.

## Branch and commit conventions

- **Branch names** have the form `<type>/<short-description>`: `feat/sticky-nav`,
  `fix/em-dash-sweep`, `chore/rate-limit`.
- **Commit messages** follow Conventional Commits. Put the changed area in the scope, for
  example `fix(security):`. This example shows the shape of a message:
  ```
  feat(report): sticky nav-pills + GitHub-Light syntax theme

  - Drop K.1 / K.3 / K.4 reverts; keep K.0 (highlighting) + K.2.
  - Adjust hot-line opacity for the new bg.
  - All tests pass; ruff clean.
  ```
- **No `Co-Authored-By: Claude`** trailer.
- Put one sprint in one commit when the changes are coherent. When the changes cut across
  concerns, make one commit for each concern.

## Before you open a pull request

1. Run the full test suite and `ruff check`. See [Test gate](#test-gate).
2. Run `node --check optimus/public/js/<file>.js` on each file in that folder that you change.
3. Run `node --check` also on each DocType script that you change.
4. For each user-visible change, increase `__version__` in `optimus/__init__.py`.
5. Add a `CHANGELOG.md` entry under a heading for the new version: `## [x.y.z] - yyyy-mm-dd`.
6. For a new analyzer, do the steps in [Add a built-in analyzer](docs/architecture.md#add-a-built-in-analyzer).
7. Obey the interface contract in `optimus/analyzers/base.py`.

The asset URLs use `__version__` and the file modification time as the cache-buster.

## Memory and plans

Maintainers keep a local memory and plan folder (outside this repo) to track work across
sessions. External contributors do not need to use these files. They are maintainer
artifacts.

## Frozen surfaces

These areas stay stable on purpose. Do NOT change them without a separate design discussion:

- **Capture pipeline** (`capture.py`, `infra_capture.py`, `analyze.py`): bug fixes only. Put
  new behaviour at render time (the `renderer/` package, `report_context.py`).
- **DocType field schemas**: additive changes only. A column removal requires a versioned
  patch in `optimus/patches/v0_X_Y/`.
- **Public API surface** in `api.py`: the floating widget and external CLIs depend on the
  whitelisted endpoints.

## The local subscription CLI transport (Codex and Claude)

The local subscription CLIs (Codex and Claude) are a transport, not a provider. The
Subscription CLI field (`ai_subscription_cli`, "Codex CLI" or "Claude CLI") picks the
backend. `_cli_backend(cfg)` maps it to a `_CliBackend` (`_CodexBackend` or `_ClaudeBackend`
in `ai_fix.py`). It reads a never-saved field as Codex, on the live side and the snapshot
side alike. `_provider_config` puts its `backend` key in the provider identity.

A backend is data (binary name, install shapes, copy, env switches) plus the callables that
really differ (login check, argv, reply reader, error classifier). The shared
`_call_local_cli` path keeps the gate, sandbox, run, scrub, truncation, deadline and the
Codex auth retry. The bulk cap is also generic (see below). Both backends use your real
terminal login (`~/.codex` or `~/.claude`). They keep no token of their own. They are for
development only, behind the same two flags.

To add a third CLI, add a new backend class, its Select option and its tests. A test keeps
the Select options equal to `_CLI_BACKENDS`. The Claude backend reports failures in its JSON
result with any exit code. So its `read_reply` raises a classified `AiFixError` and never
falls back to raw stdout.

`_provider_config` returns a synthetic `protocol == "subscription"` provider. It is
deliberately not in `_PROVIDER_DEFAULTS` or the `ai_provider` Select. `ai_connection_type`
chooses it, and `_dispatch_call` routes it to `_call_local_cli`. `developer_mode` and the
`optimus_allow_subscription_cli` site flag gate it.

This is the one exception to "never add per-provider branches". Keep its branch inside these
places only:

- Provider resolution.
- Availability.
- The connectivity test.
- The dispatch layer.
- `_call_local_cli`.
- The helpers that these call.
- The Settings validator.

The one other place that knows about it is the generic bulk admission bound,
`ai_fix.bulk_batch_cap`. `ai_jobs.start_refresh` and `ai_refresh_view.refresh_plan` call it.
It is the shared cap mechanism, not a provider branch. In this mode, it clamps every bulk
run to `SUBSCRIPTION_BULK_MAX_FINDINGS`.

## Areas that welcome contribution

- UX polish in `renderer/` (panels, layout, accessibility).
- New analyzers in `analyzers/`. Each one is a pure function that reads the analyze context
  and emits findings.
- Test coverage gaps, especially for rare data shapes.
- Documentation, CHANGELOG entries and README clarifications.

## Bug reports

Open an issue at <https://github.com/aerele/optimus/issues>. Include these items:

- The `__version__` value from `optimus/__init__.py`.
- The browser console lines that start with `[optimus]`. The widget writes no console messages
  by default. See [Turn on widget messages](docs/troubleshooting.md#turn-on-widget-messages).
- The related Error Log entries from the site.
- For a false finding, the **Technical Detail (JSON)** field (`technical_detail_json`) of the finding.

Remove private data before you post. The technical detail can hold SQL and file paths.

## Reporting security issues

See [SECURITY.md](SECURITY.md) for the disclosure steps. **Do not file public issues for
security bugs.**
