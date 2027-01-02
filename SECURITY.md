# Security Policy

## Supported versions

| Version | Status |
|---|---|
| 0.12.x | Active development; security fixes ship in patch releases. |
| 0.11.x and earlier (`frappe_profiler` included) | Unsupported. |

## Reporting a vulnerability

**Do not file a public GitHub issue for security bugs.** Email `security@aerele.in` with:

- The affected Optimus version.
- Reproduction steps and a minimal proof-of-concept.
- The expected behaviour and the observed behaviour.
- Your preferred attribution name and GitHub handle, for the CHANGELOG credit. Write
  "anonymous" if you do not want a credit.

We aim to:

- **Acknowledge** new reports within **48 hours**.
- **Triage + assign severity** within **5 business days**.
- **Patch HIGH / CRITICAL** within **14 days** of triage.
- **Publish a CVE-style advisory** in the CHANGELOG after the patch ships. The advisory
  credits the reporter.

## Threat model

Optimus runs inside a Frappe bench process. Through the Frappe stack, it has full access to
the database and the filesystem. These surfaces are the most important security
considerations:

1. **Recordings persist sensitive data.** Captured HTTP recordings include raw SQL with
   parameter values, the request form_dict and the request headers. Optimus redacts
   known-sensitive keys (for example `password`, `api_key`, `token`, `secret`, `csrf`,
   `cookie`, `authorization`) at capture time and again at render time. Custom-named
   sensitive columns can still leak. Treat each exported report as admin-only.
2. **AI fix sends source code to an LLM.** When the AI fix feature is on, Optimus sends code
   snippets and normalised SQL to the provider. You turn on the feature in Optimus Settings ▸
   AI Fix Suggestions.

   It POSTs them to the configured `ai_base_url`. In Subscription mode, it passes them to a
   local CLI (Codex or Claude, see below) instead. The site operator chooses the endpoint
   (typically OpenAI / Anthropic / a self-hosted Ollama instance). The URL policy below
   rejects unsafe syntax and literal metadata addresses. Operators still control the
   destination and must enforce network egress restrictions.
3. **Write access to Redis lets an attacker run code.** Frappe stores cache values as Python
   pickles and unpickles them on read, with no signature. This applies to Frappe and to most
   Optimus keys. Keep Redis private.

   Optimus signs only one payload, the pyinstrument call tree, with HMAC-SHA256. The secret is
   `frappe.conf.encryption_key`. Analyze checks the signature before it unpickles the tree.
   But the Frappe cache unpickles the stored value before this check. Thus the signature does
   not stop an attacker who can write raw data to Redis.

   A site without an `encryption_key` writes and accepts unsigned trees. Per-request trees and
   sidecars expire 6 hours after capture (`RECORDING_DATA_TTL_SECONDS`), or when analysis
   removes them.
4. **Session actions share a permission gate and endpoints that change state require POST.**
   Refresh AI suggestions, Regenerate Reports, Retry Analyze and line profiling actions use
   `api._session_action_gate`. The caller needs the profiler role and read access. The caller
   also needs ownership or write permission. A read-only share does not permit these
   actions.

   The session form applies the same rule (`api.can_act_on_session`) to hide these buttons.
   The gate stays the authority.

   Endpoints that change state require POST, so Frappe applies its CSRF protection. AI and
   report actions count per-user fixed-window limits (`optimus/ratelimit.py`) after the
   permission checks. The defaults are:

   - `refill_ai_suggestions`: 6 per hour.
   - `regenerate_reports`: 30 per minute.
   - `retry_analyze`: 5 per minute.
   - `test_ai_connection` and `check_cli_session`: 10 per minute.
   - `download_pdf` and `export_session`: 20 per minute.
   - Session and line profiling starts: 10 per minute. Their stops: 20 per minute.
   - `retry_phase2_analyze`: 5 per minute.

   A batch contains at most 5 entries. It retries each distinct run once and uses the same
   per-run limit. A rate-limit refusal stops the batch. Recovery cancellation has no limit.
   You can override any of these limits in site_config, for example
   `"optimus_rate_limits": {"refill_ai_suggestions": [12, 3600]}`.

   The whitelisted AI surface is only what the Desk UI calls. A test fails the build when an
   AI endpoint has no Desk caller and no written reason.
5. **Source access uses a canonical allowlist.** Optimus reads only `.py`, `.js` and `.html`
   files under bench `apps/`, `env/` or soft-linked app roots. Sites, config, logs and
   archived directories stay denied, also in test mode. A missing or unknown root fails
   closed.

   When Optimus reads source for a report, it imports dotted paths of installed apps
   only. For other paths, it can inspect only modules that are already loaded. Server Script
   bodies need read permission for both the user who does the action and the session owner or
   refresh requester.

## Subscription (local CLI) mode

Subscription mode is off by default. It needs `developer_mode` and the
`optimus_allow_subscription_cli` site-config flag. It also needs Optimus Settings > AI Fix
Suggestions > Connection set to "Subscription (local CLI)".

Instead of an API key, each AI call runs a local CLI on the bench machine and uses the bench
user's own subscription. The Subscription CLI field chooses `codex exec` (ChatGPT) or
`claude -p` (a Claude subscription). The prompt (normalised SQL, source snippets, URLs,
parameters) goes through that CLI to OpenAI or Anthropic. So it leaves the host, as an
API-key call does.

The text below describes Codex. The Claude CLI backend section comes after the Codex
residual risks. The Connect button (`check_cli_session`) is for a System Manager only, with
a limit of 10 per minute per user.

What Optimus does to contain the CLI:

- The child process gets an allow-listed environment and a private scratch `HOME` and
  `TMPDIR`. Optimus removes the scratch tree afterwards. If a killed worker left a stale
  tree, the next run deletes it and logs the removal.

  Its `CODEX_HOME` is the operator's own `~/.codex` (the login they made in their own
  terminal with `codex login`). `HOME` is deliberately not the real home, so it does not
  expose `~/.ssh`, `~/.aws` and `~/.config`.

  Optimus keeps no token of its own. It never logs in, and it does not copy, merge, store or
  write back tokens. The codex CLI itself uses and refreshes its sign-in in place in
  `~/.codex`. Connect only runs `codex login status` against it. Optimus takes no lock
  against the codex in your own terminal.
- Codex also builds the model prompt from `~/.codex`. So Optimus passes
  `-c skills.include_instructions=false`. Without it, codex lists every skill under
  `~/.codex/skills` (name and description) in the prompt of the run, even with
  `--ignore-user-config`. We checked this with `codex debug prompt-input` on codex 0.166. A
  regression test renders the prompt and fails if a private skill appears.
- It runs `--sandbox read-only --ephemeral`. Optimus turns off (`--disable`) the tool
  features that could read a file or run a command. It passes only the feature names that
  the installed CLI lists. It also turns off each feature that looks like a capability and
  that the CLI reports as on.
- If Optimus cannot read `codex features list`, it refuses the run. It guesses nothing.
- On Linux, Optimus starts the child with `PR_SET_PDEATHSIG` (SIGKILL). So the kernel stops
  the child when the worker that started it dies. Optimus kills the whole process group when
  a call ends or times out.

  There are limits: the signal reaches only the direct child, not the processes that the
  child starts. Other platforms have no such call. Optimus logs an abandoned run
  (`exec_abandoned`).
- A pattern scrub removes secrets from the reply before Optimus stores it.

Residual risk, in plain words:

- The agent runs with `CODEX_HOME` set to your real `~/.codex`, which holds your live
  ChatGPT sign-in. So a prompt injection that gets past the tool list can read or replace
  that sign-in. It is the same sign-in that you use in your own terminal. `codex login`
  restores it. This is the deliberate cost of your real login instead of a separate Optimus
  login.
- Your own terminal shares your login. Rarely, an Optimus run can clash with your own codex
  on the in-place token refresh and sign your terminal session out. Then sign in again with
  `codex login`. Optimus cannot lock your terminal.

  A bulk run also spends your own plan usage and can use it up for a while. In this mode,
  Optimus caps a bulk refresh at a small number of findings. A usage-limit reply stops the
  run cleanly.
- Codex still sends a global `~/.codex/AGENTS.md` (or `AGENTS.override.md`) to the model as
  instructions in every run. Codex 0.166 has no `-c` key or `--disable` feature that turns
  this off, so Optimus cannot turn it off. We tried `project_doc_max_bytes`,
  `project_doc_fallback_filenames`, `project_root_markers` and `user_instructions`. The
  documentation says that `--ignore-user-config` and `--ignore-rules` cover only
  `config.toml` and exec-policy rules.

  The text of that file goes to OpenAI with the prompt. It can end up in a stored suggestion
  or in the shared report. Anyone who can write that file can use it for a prompt injection.
  Keep private or sensitive text out of `~/.codex/AGENTS.md` on a bench that uses this mode.
  The test `test_the_global_agents_md_never_reaches_the_prompt` is marked as an expected
  failure for this reason. It turns red when a newer codex fixes this.
- `~/.codex` holds more than the sign-in: `config.toml` (which can carry MCP server tokens),
  `sessions/` and `history.jsonl`. A prompt injection that reads files by absolute path can
  read all of it, not only `auth.json`.
- The tool list is a denylist. The installed CLI can add a new capability under a name that
  the fixed list and the regex do not match. That capability stays reachable.
  `--sandbox read-only` limits writes, not reads. So a prompt injection hidden in profiled
  data could ask the agent to read a file of the bench user. Examples are your codex
  sign-in, `site_config.json` and private files.
- A read-only agent can still read, by absolute path, any file that the bench user can read.
  Scratch `HOME` hides `~/.ssh`, `~/.aws` and `~/.config` from `HOME` and from relative
  paths, but not from an absolute path.
- The output scrub uses patterns. An encoded or split secret defeats it. It can also rewrite
  legitimate code that looks like a secret.
- Use this mode only on a developer bench and only with data you trust.
- We tested this mode with codex 0.164 to 0.165. We made the skills and AGENTS.md checks
  above on 0.166. Connect warns when the installed version is outside that range. Before you
  move to a newer version, check the isolation again (run the opt-in `OPTIMUS_LIVE_CODEX=1`
  test).

### Claude CLI backend

Claude uses the same gate, the same scratch tree and the same rules as above. It uses a real
terminal login that Optimus only points at. Optimus never logs in, copies, stores or writes
back that login. The prompt goes on stdin. The reply scrub, the truncation marker and the
process-group kill also apply. These things differ:

- The child's `CLAUDE_CONFIG_DIR` is the operator's own `~/.claude` for the
  `claude auth status` check and the run only. Any other probe gets an empty scratch
  directory. `HOME` is a scratch directory.

  Optimus removes `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` and `CLAUDE_CODE_OAUTH_TOKEN`,
  so the run stays on the subscription. The child also gets `DISABLE_TELEMETRY`,
  `DISABLE_AUTOUPDATER` and `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC`.
- Connect reports a connection only for `loggedIn` with `authMethod` `claude.ai`. It refuses
  an API-key login. It reads only those two fields of the status. The email, organisation
  and plan that the command also prints never reach the status, the stored message or the
  log.
- The run is
  `claude -p --output-format json --tools "" --strict-mcp-config --safe-mode --restricted --no-session-persistence --permission-prompts none`.
  `--tools ""` removes every tool. Claude has no feature list, so there is no probe that can
  fail.

  `--safe-mode` disables CLAUDE.md, skills, plugins, hooks and MCP. This closes the Claude
  counterpart of the Codex skills and AGENTS.md leak above: Optimus does not send a global
  `~/.claude/CLAUDE.md` to the model. `--restricted` ignores the user, project and local
  settings files. So an `apiKeyHelper` or `env` block there cannot swap the subscription for
  an API key.

  `--no-session-persistence` writes no transcript. Optimus never uses `--bare` (it skips the
  login), a bypass permission mode or `--max-budget-usd`.
- Claude reports failures inside its JSON result, often with exit code 0. Optimus accepts
  the reply only as one JSON object. It must have a text `result`, no `is_error`, a
  `subtype` of `success` and a `terminal_reason` of `completed` (or none). A refusal, an
  aborted stream or tool run, or a hook stop is a classified error, never a suggestion.
  Optimus keeps a reply that ran into the context window and marks it as cut off.

  Optimus classifies the failure from the HTTP status, then the terminal reason, then the
  message text. It never shows, stores or logs the raw output. Quota, auth, model and
  bad-request replies are fatal kinds, so a bulk run stops cleanly. Quota means a usage,
  credit or spend limit, or a 429 whose text says so. A plain 429 is a non-fatal rate limit.
  A too-long prompt (413) or a refusal fails only that one prompt.

  The failure log line carries the specific label, the HTTP status and a terminal reason
  from a fixed list. It never carries the result text.

Residual risk (Claude), in plain words:

- Your terminal claude shares the login, and a bulk run spends your own plan usage. Optimus
  caps a bulk run at 10 findings, and a usage-limit reply stops it. Claude serialises its
  own OAuth token refresh with a cross-process lock. So Claude, not Optimus, handles a clash
  with your terminal. A run that still loses is a failed call, not a wrong fix.

  Optimus adds no lock and does not retry a failed refresh. If you are ever signed out, run
  `claude` and sign in again.
- Unlike Codex, the Claude agent has no tool (`--tools ""`). `--restricted` also confines
  the built-in file tools of Claude to the working directory, a scratch folder. So the run
  is not meant to read other files of the bench user by absolute path, even if a file tool
  were ever available.

  The CLI still updates `~/.claude`: `.claude.json` (the global config, a separate file from
  `.credentials.json`), `sessions/`, backups, the plugin store and `history.jsonl` live
  there. With `--no-session-persistence`, Claude writes no transcript. We checked this on
  claude 2.1.316 for a call that Claude refused as not logged in.

  We did not verify two things, because each needs one billed call. First, that a real
  prompt leaves `history.jsonl` and `sessions/` unchanged. Second, that the subscription
  login survives `--safe-mode --restricted` end to end.
- Admin-managed (policy) settings, for example `/etc/claude-code/managed-settings.json`,
  still apply under `--safe-mode` and `--restricted` (per `claude --help`). A machine that
  has such a file can change the model, permissions or environment of the run. Optimus
  cannot override it.
- Claude mode supports Linux only. Optimus points at the plaintext login file
  `~/.claude/.credentials.json`. On macOS, Claude keeps the login in the Keychain. We did
  not test a Keychain lookup from the scratch `HOME`, and it can read as signed out. So
  Optimus does not support that platform.
- The environment switches above limit Anthropic account-level telemetry
  (`DISABLE_TELEMETRY`, `DISABLE_AUTOUPDATER`, `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC`).
  We cannot prove that they take effect without a network capture. So treat telemetry as not
  proven off.
- The isolation is correct only if the installed claude obeys `--tools ""`, `--safe-mode` and
  `--restricted`. We tested claude 2.1.312 to 2.1.316. Check again before you use a newer
  version.
- Anthropic's terms restrict automated use of a consumer Claude subscription. The Claude
  option is for your own personal use on your own developer machine. Use
  Connection = API Key for any shared, customer or product bench.

We discuss a follow-up: OS-level confinement (bwrap/landlock) instead of the denylist.

## API key handling

Optimus keeps the AI provider key out of every log. It stores the key in the encrypted
`ai_api_key` Password field of Optimus Settings. Before each completion, one SQL statement
reads the provider settings and the encrypted `__Auth` value together. If they do not match
the prepared provider, Optimus refuses the call before decryption. Thus a cached old endpoint
does not get a newly saved key. Optimus decrypts the bound key once per completion.

Logging and the Error Log hook also read the key when they need it to mask text.

For a provider that needs a key, the key must be plain printable ASCII. Optimus refuses a
key with any other character before it makes a request. Such a character is a space inside
the key, a pasted smart quote, a no-break space or a control character. The message names
the usual causes (a pasted smart quote, a stray space, a no-break space, a control
character). Optimus also refuses such a key when you save Optimus Settings, with the same
message.

The OpenAI-compatible provider needs no key (Ollama, LM Studio, vLLM). For this provider,
Optimus neither sends nor refuses such a key, and the request goes without one. It still
sends a key that it can send.

In the code of Optimus, the key exists only in these places:

- Local variables named `api_key` or `secret`. The traceback sanitizer of Frappe and the
  default denylist of Sentry both redact these names.
- For a moment, the `literals` parameter of `redaction.scrub_secrets`. That function moves
  the key into `secret` before it scrubs anything.
- `ai_fix._ApiKeyAuth`, a `requests` auth object with a masked `repr`. That object sets the
  header on the prepared request of the HTTP library. The headers of that request hold the
  key while Optimus sends it. The response keeps that request, and the `repr` of neither one
  shows its headers.

Apart from these places, Optimus never puts the key in a dict, a header dict, a request
body, an exception message or an exception chain.

Optimus scrubs the error reply of a provider before it shows the reply. It scrubs the key
that the request used. That is the only key that the provider got. So Optimus masks an echo
even if someone changed the key in Settings while the request ran. If the request carried no
key, Optimus scrubs the key stored in Optimus Settings. It scrubs each of these keys in its
raw form and in its JSON-escaped form.

Optimus keeps provider replies and scrubbed 404 URL details in `AiFixError.detail`. Only an
Administrator or a System Manager can see them, through `user_message`. Public exception
strings and AI logs omit those details. The connection form escapes administrator detail
before it shows it.

Optimus does not let the HTTP library follow a redirect (`allow_redirects=False`). The
library drops only a header named `Authorization` when it follows a redirect to another
host. So it would send the `x-api-key` header that Anthropic uses to the redirect target.

Optimus follows at most three 307 or 308 redirects itself. It does this only when the
address stays on the same host and port. The scheme must be the same, or it must change from
http to https on that host. It sends the same request again, and the same auth object
attaches the key.

Any other 3xx reply (a 301, 302 or 303, another host or port, a downgrade to http, a fourth
redirect) is an unexpected response. The message names its status. It also says: if the
Base URL redirects, change the Base URL to the final URL. This applies to a 301, 302 or
303, or a 307 or 308 to another host. Optimus never logs or shows the address that a
redirect points to.

Every Error Log row that the AI code writes goes through `optimus.ai_fix.log_ai_failure`.
That function writes an explicit message with no frame locals and scrubs secrets from it
(`optimus.redaction.scrub_secrets`). Optimus always calls it after it handled the failure.
So the Sentry hook of Frappe never gets the frames of the failed request, where the prepared
headers are.

Two tests keep it that way. `optimus/tests/test_ai_log_audit.py` fails if AI code calls
`frappe.log_error` directly or logs inside an `except` block.
`optimus/tests/test_ai_secret_canary.py` fails if a fake key reaches any log, traceback,
error-tracker payload or response in a failure scenario that it models.

`log_ai_failure` inserts the row at once, in the current transaction. On MariaDB, the Error
Log table is MyISAM, so MariaDB writes the row immediately and the row survives a rollback.
On Postgres, a later rollback of that transaction removes the row (a `frappe.throw` in the
same request, a background job that fails). A `frappe.db.after_rollback` callback finds that
the row is gone and queues the same scrubbed row in Redis. The scheduler of Frappe (every 15
minutes) or the next `bench migrate` then writes it.

A row can be missing, or a hook can fail, in these cases:

- The write of the row failed.
- After a rollback, Optimus could not check that the row exists, or could not queue it
  again.
- Optimus could not register the rollback callback.
- A hook that runs after the insert failed, for example a broken Error Log notification. The
  row is then written, and a caller that logs the same error again writes a second row.

In these cases, Optimus writes one line to the `optimus` log (`logs/optimus.log`). The line
names only the error type. Its text is: "an AI Error Log row may not have been written or
re-queued, or a hook after the insert failed". Optimus logs it at error level, the lowest
level that the loggers of Frappe keep on a production site.

A row for an HTTP failure holds the provider, the call site and the status. It also holds
the error code of the provider (`provider_error=`), when the reply names a valid one. A
valid code has only lowercase words (letters joined by `_`, `.`, `:` or `-`) and at most 64
characters. Optimus leaves out any other value. It never logs the reply body, which can echo
the prompt.

That also applies when Optimus cannot write this row and the caller logs the error instead.
Then the row of the caller shows the status, the call site and `provider_error=`. It does
not show the message of the error, which can quote the reply.

For an unexpected error in the HTTP layer, Optimus logs its type and plain
`file:line:function` frames. It does not log local variables or the message of the error.

Frappe also writes Error Log rows itself (a snapshot of a server error, a failed background
job, any error in developer mode). Those rows go through an Error Log `before_insert` hook,
`optimus.error_log_mask`. Frappe runs the hook for every Error Log row, before `validate`,
the length check and the INSERT. It runs the hook when `frappe.log_error` inserts the row at
once. It also runs it when Frappe inserts the row later from its deferred-insert queue in
Redis. That occurs at bench migrate right after the patches, and every 15 minutes in the
scheduler.

The hook changes only these rows:

- A row from the AI code of Optimus (an `optimus/ai_fix.py` or `frappe_profiler/ai_fix.py`
  frame in its error, title or metadata).
- A row that holds the key stored in Optimus Settings (raw, JSON-escaped or repr-escaped).

In such a row, the hook masks the key and the key shapes that `scrub_secrets` knows. It also
masks the bare header value lines of the HTTP library frames. It masks them in `error`,
`method` (the title) and `metadata`. It moves a title longer than its 140-character column
in front of the error, as Frappe v16 does. It stores every other row, also a row of another
app, exactly as it was.

The hook normally reads the stored key once per Error Log insert. This is one SELECT on
`__Auth`, and a decrypt when a key is stored. It mutes the messages of Frappe during the
read, never caches the key and never raises. The one exception is an RQ job timeout. It
leaves the hook as a fresh exception, so the job still stops. When the hook cannot read the
key, only the AI frame check identifies a row to mask.

If the hook cannot mask such a row, it withholds that row. It replaces the error text
with "Optimus withheld this error text: it could not be masked. See logs/optimus.log for the
reason." It also replaces the title and the metadata when they hold an `ai_fix.py` frame or
the key. It keeps a title that holds neither, cut to 140 characters. It treats a row whose
AI check itself fails as an AI row.

Each failure, and each use of the fallback below, writes one line to the `optimus` log
(`logs/optimus.log`). The line names at most an exception type. The hook writes it the first
time that outcome happens in a process. Then it writes it every 1000th time, with its count.
So many failed inserts cannot fill the log, which Frappe rotates. The hook never writes an
Error Log row itself.

The module of the hook imports only the standard library at import time. An in-place upgrade
puts the new code on the filesystem that the processes use while they run. So a process of the
previous release that reads the new hooks resolves the hook without error. There, its import
of the rest of Optimus can fail, because the old modules are still loaded.

The hook then falls back to Frappe alone. It masks the stored key, raw, JSON-escaped or
repr-escaped, in `error`, `method` and `metadata`. It does not replace a key shorter than 8
characters. It does not mask the other key shapes or the value lines.

An image-based or rolling deployment is different. See the known limitations below for both,
and for when the hook takes effect.

Earlier releases with AI fix suggestions could store the key in plain text in the Error Log
after a failed AI call. See the API key advisory in `CHANGELOG.md` for the required key
rotation and cleanup (`optimus.maintenance`). See the next section to check a site at any
time.

An unexpected hook failure triggers one independent read of the stored key with Frappe
alone. The hook then withholds a row that holds that key, also in its JSON-escaped or
repr-escaped form, even without an AI frame. It withholds a row from the AI code whenever it
cannot mask the row. Unrelated rows stay unchanged.

The hook masks a quoted header value that is cut off before its end quote through the
end of that line. This includes keys that you rotated after that time.

## Detecting and cleaning a key leak

1. Revoke the key at the provider now. Create a new key there and revoke the old one.
   Backups, replicas, binlogs and bench log files keep the old text. Only revocation of the
   key makes those copies harmless.
2. Keep the OLD key in Optimus Settings until the scrub runs and the dry run is correct.
   Step 5 gives the correct values. The scrub searches the Error Log for the key stored there.
   Only then enter the new key (step 7).
3. Look in these places:

   - Error Log rows with titles that start with `optimus ai` (for example `optimus ai_fix`
     or `optimus ai refresh item`).
   - Rows that Frappe wrote itself for a server error or a failed background job, when the
     traceback passes through `optimus/ai_fix.py`.
   - A row titled "Optimus: Error Log key scrub did not run". It means that the migrate
     skipped the scrub or the scrub failed.
   - A row titled "Optimus: Error Log key scrub did not finish". It means that the scrub ran
     but could not process every row, left key-shaped values or could not read the stored
     key.

   Both rows name the reason (counts or an error type) and the command to run.
4. Count what the scrub would change:
   `bench --site <site> execute optimus.maintenance.scrub_error_log_secrets --kwargs "{'dry_run': True}"`.
5. Run it with `'dry_run': False`. Then run the dry run again right after it. If you just
   upgraded, run both after you restart the web server and the background workers. On an
   image-based or rolling deployment, run them after the rollout.

   The dry run after the real run must report these values: `changed` 0,
   `deleted_docs_changed` 0, `residual` 0, `failed` 0 and `key_unreadable` False. Every row
   that the scrub reads is then masked (see the known limitations below for the rows that it
   reads).

   The scrub reads only the Error Log and Deleted Document tables. It never reads or changes
   the deferred-insert queue of Frappe in Redis. The Error Log hook masks those records when
   Frappe inserts them.

   A real run first clears and reloads the hooks that Frappe caches, so the hook reaches
   every process after all of them run this release. Its `hooks_refreshed` result is True
   when the Redis key exists and the hooks of this process hold the Error Log hook. In
   developer mode, the scrub checks only the hooks of this process.

   `hooks_refreshed` is not one of the values above, and `failed` does not count a failed
   refresh. A dry run does not refresh the cached hooks and does not read the
   deferred-insert queue, so its `hooks_refreshed` is always False.

   If the `hooks_refreshed` of the real run is False, run `bench --site <site> clear-cache`
   after the restart. Do the same if you just upgraded and cannot run the scrub.

   Make sure that the hooks that the processes of the site read carry the Error Log hook. To
   do this, check that this command prints `optimus.error_log_mask.mask_error_log` under
   `before_insert`:
   `bench --site <site> execute frappe.get_doc_hooks | grep -o '"Error Log": {[^}]*}'`
   In developer mode, the command shows only the hooks of its own process.

   If it does not print this, a process of the previous release still runs or cached the old
   hooks. Restart or replace every such process, run `bench --site <site> clear-cache`, and
   check again.

   Each completed run of the scrub writes one line with its counts to the `optimus` log
   (`logs/optimus.log`). `key_unreadable` is True when Optimus Settings stores a key that
   Optimus cannot decrypt. This occurs when the `encryption_key` of the site changed, for
   example on a backup restored onto another site. Then the scrub cannot search for the key
   or mask it by value, and it counts one in `failed`.

   Restore the `encryption_key` of the site, or enter the OLD key again in Optimus Settings.
   The scrub searches for the key that leaked. Then run the scrub again. If the scrub
   cannot read Optimus Settings for another reason, `failed` counts one and `key_unreadable`
   stays False.

   On MariaDB, the scrub locks the Error Log while it scans it. The table is MyISAM, and
   each statement holds one window of 1000 rows. So on a large Error Log, run the scrub
   off-peak.

   Run it with `bench execute` or `bench --site <site> console`, never as a background job.
   It refuses to run inside a job, because the log of a failed job would store the unmasked
   rows that it reads.
6. Optional: delete the Optimus AI rows entirely (they can also hold prompt text: source
   code and SQL with literal values). Count them first:
   `bench --site <site> execute optimus.maintenance.purge_ai_error_logs --kwargs "{'dry_run': True}"`.
   Then run the same command with `'dry_run': False`.

   It deletes the rows with a frame in `optimus/ai_fix.py`, or in
   `frappe_profiler/ai_fix.py` from releases before the app was renamed, and their Deleted
   Document copies. On MariaDB, it locks the Error Log while it scans it too, so on a busy
   site run it off-peak.
7. Enter the new key in Optimus Settings.

What the scrub sends to the database: its search sends at most an 8-character fragment of
the stored key, never the whole key. It checks the full key in Python, and its UPDATEs carry
masked text. So the query logs of the database record at most that fragment of the stored
key.

A ROW-format binlog still records the before-image of each UPDATE, the row as it was.
Binlogs, replicas, bench `logs/` files and backups from before the upgrade still hold the
old text. This includes the backup that `bench update` takes when it starts. Treat bench log
files and binlogs from before the upgrade like backups. Only key rotation makes them
harmless.

The migrate patch that runs the scrub runs once per site. It never reads or changes the
Error Log queue in Redis. The Error Log hook masks the queued records when Frappe inserts
them: bench migrate right after the patches, and the scheduler every 15 minutes.

When the patch skips or cannot run the scrub, it clears and reloads the hooks that Frappe
caches, as a real scrub does first. So the queue insert of the migrate runs the hook. The
exception is a process of the previous release that caches the old hooks again in between.

On every path, the patch prints these two lines:

- A line that says that the queue needs no action. When Optimus cannot import
  `optimus.maintenance`, the line says that only key shapes can stay unmasked in rows,
  queued rows included, until it can.
- A last line that says to run the scrub after you restart the web server and the background
  workers. The reason is that the scrub also refreshes the cached hooks of Frappe. If you
  cannot run the scrub, the line says to run `bench --site <site> clear-cache` after the
  restart. If the refresh failed or was not attempted, the line first says that the migrate
  did not refresh the cached hooks.

Until the restart, the old processes can insert rows unmasked, or with only the stored key
masked. Run steps 4 and 5 again after the restart. This masks those rows in the table and
makes the hook reach every process.

Also run steps 4 and 5 by hand in these cases:

- After a downgrade to an earlier release and the upgrade back. The earlier release can
  write keys again, and the patch does not run twice.
- On a site where you uninstalled Optimus and installed it again. A new install marks every
  patch as done.
- On a site that ran `frappe_profiler` 0.6.x with AI fix suggestions and then installed
  Optimus fresh, for the same reason.

The passes of the scrub that find rows by an `ai_fix.py` frame and a secret marker also find
the rows with a `frappe_profiler/ai_fix.py` frame. A site that ran an earlier release and
then uninstalled Optimus still holds the rows. There, `bench execute optimus.maintenance...`
fails because the app is not installed on the site. If the app is still on the bench, run
the scrub from `bench --site <site> console` instead:

```python
from optimus.maintenance import scrub_error_log_secrets
scrub_error_log_secrets(dry_run=False)
scrub_error_log_secrets(dry_run=True)  # must report the values of step 5
```

Or install Optimus on the site again and run steps 4 and 5. If the site stores no key any
more, the scrub has no stored key to search for. Its passes that find rows by an `ai_fix.py`
frame and a secret marker still run, and `key_unreadable` is False there (no key is stored).
The Error Log hook does not run on a site without Optimus, because Frappe runs only the
hooks of the apps installed on the site.

## Known limitations

- **A Session read share also permits direct raw-artifact downloads.** For these raw files, the
  Optimus File hook permits File access only to the recording user or System Manager. This
  applies to the File form, REST calls against `File`, and `frappe.has_permission`.

  The `/private/files` route of Frappe bypasses that
  hook and accepts read permission on the parent Optimus Session. This affects
  `raw_report_file`, `raw_report_pdf_file` and `recordings_file`. The hidden
  `recordings_file` field has permlevel 0, so a Session REST response can disclose its URL.
  A hidden field is not an access control.

  A limit on URL visibility alone would not protect a URL that the recipient already knows.
  Do not use a Session read share to give sanitized-only access. Share a separately reviewed
  and sanitized export instead. This share contract is intentional. Guards on managed fields
  do not let a recipient make a second attachment binding to keep access after you revoke the
  share.
- Read access to an Optimus Session includes its HTML report, cached PDF and recordings
  through their private download URLs. A share is a disclosure decision by the sharer. After
  you revoke a share, the parent permission rule stops later access. Copies that the
  recipient already downloaded stay with the recipient.

  Core File form and REST permission checks, and the PDF-generation and JSON export APIs of
  Optimus, stay restricted to the recording user and System Managers. Session ownership
  governs action authorization. It can differ from the recording user that artifact API
  checks use. Overflow call-tree attachments have no managed attachment field and follow the
  ordinary parent rule of Frappe.
- Optimus removes SQL literals, SQL comments and Steps names before provider dispatch,
  unless the site enables raw-value consent. Capture-time redaction stays best effort. A
  shared session can disclose its captured business data.
- On PostgreSQL, a stored finding can hold literal values of the query in its plan, for
  example a finding that a version before v0.12.199 saved. A new report, the JSON export and
  the AI request keep only the structural fields of the plan. The database still holds the
  values. Each user who can read the session can see them in the form and through REST. This
  includes a user with a document share.
- **Regenerate Reports** makes a new report file without these values in the query plans. It
  does not remove the old report files and PDF files. They stay attached to the session, with
  their plan literals.
- To remove these values and files, delete the session, or let Session Retention delete it.
  Session Retention deletes permanently. A delete by a person, in the Desk or through REST,
  keeps a copy of the session in **Deleted Document**. The copy holds the plan literals, and
  the System Manager role can read and export it. Delete that copy too.
- A write share also permits Refresh AI suggestions, Regenerate Reports, Retry Analyze and
  line profiling. Normal document edits are limited to title and notes. Only the internal
  writers of Optimus handle session creation, identities, status, generated attachments,
  accounting and child rows.

  Guards protect changes to generated Files before core can move bytes. They include URL and
  content-hash aliases. Optimus User has no generic Session create permission. The File
  guard does these alias lookups on all File inserts and updates. The `content_hash` column
  of Frappe has no index. So this adds a File table query next to the upload deduplication
  lookup of the framework.
- The per-user limits on AI and report actions live in Redis. If Redis is down, the limiter
  refuses the action (fails closed). Frappe sessions need Redis anyway, so this changes
  nothing in practice.
- Public AI, dispatch and HTTP boundaries detach prompt, reply and URL frames from
  exceptions that escape them. Worker interrupts keep their interrupt behavior. This is not
  a universal sanitizer for a live stack that Sentry or another debugger captures on its own
  while a provider call runs. Source and business context can still appear in such
  diagnostics. The Error Log hook masks keys, not arbitrary prompt text.
- Keep `developer_mode` off in production. The framework validation of Settings can snapshot
  submitted form data while a new password is still plaintext. The check for an unsendable
  key at save can do the same. URL-policy checks at save warn. They do not throw an error.
  They strip URL authority credentials before Version history, but they do not remove framework
  validation snapshots.

  After you enter a key on a development site, follow the runbook and run
  `bench --site <site> execute optimus.maintenance.scrub_error_log_secrets --kwargs "{'dry_run': False}"`.
  The scrub can mask a newly saved current key. It cannot guarantee removal of an invalid
  key that was never saved. Restrict access to diagnostic files and use fake keys when you
  test validation failures.
- On MariaDB, an AI failure row survives any rollback (Error Log is a MyISAM table). On
  Postgres, the row is still lost in three cases. These are a rollback of only a savepoint,
  a lost database connection before the commit, and a failed COMMIT. No rollback callback
  runs in those cases, and no line goes to the `optimus` log. On a site with the scheduler
  off, a row queued after a rollback waits in Redis until the next `bench migrate` writes
  it.
- The Error Log hook takes effect in a process only after that process runs this release and
  reads hooks that carry the hook. On an in-place upgrade, the processes of the previous
  release still run until you restart the web server and the background workers. Until then,
  they can insert Error Log rows unmasked (while they read the old hooks). Or they can
  insert rows with only the stored key masked (after they read the new hooks).

  In the second case, the hook's import of the rest of Optimus can fail, because the old
  modules are still loaded. The hook then masks the stored key with Frappe alone, not the
  other key shapes or the value lines.

  Frappe caches the hooks of every app in Redis ("app_hooks"), and a restart does not clear
  them. A process of the previous release can cache the old hooks, without the Error Log
  hook, during or after the migrate. This can occur after the migrate clears the cache or
  after the refresh of the patch. It can also occur after the asset build of `bench update`.
  That build flushes the whole Redis cache of every site, after the migrate and before the
  restart. Then every process, processes started after the restart included, reads the old
  hooks until the cache is cleared again.

  So the normal case is to run steps 4 and 5 after the restart. A real run of the scrub
  clears and reloads the cached hooks. It also checks that the Redis key exists and that the
  hooks of this process hold the Error Log hook (`hooks_refreshed`). If you do not run them,
  or `hooks_refreshed` is False, run `bench --site <site> clear-cache` after the restart.
  Verify with
  `bench --site <site> execute frappe.get_doc_hooks | grep -o '"Error Log": {[^}]*}'`. The
  scrub run after the restart masks, in the table, the rows written while the hook was not
  fully active.
- In developer mode, Frappe keeps the hooks in each process, not in Redis. On v16, each
  process keeps a copy. On v15, each request loads them again from the modules that the
  process already imported. No process can cache old hooks for the others there. But the
  refresh, `hooks_refreshed` and the check in step 5 see only their own process. A process
  that started before the upgrade keeps the old hooks until it restarts, so restart every
  process.
- The fail-open behaviour described under "API key handling" applies to an in-place upgrade
  only. This is different for an image-based or rolling deployment (Docker, Kubernetes, or
  blue-green benches that share one `redis_cache`). There, the processes of the old image do
  not have the module of the hook. After Frappe caches the new hooks, those processes read
  them too. Frappe resolves the hook outside any error handling.

  So every Error Log insert in those processes fails, for every app, until you replace them.
  `frappe.log_error` raises, and a queued record is dropped. Nothing in this release can
  prevent this, because the old code runs there. Stop or replace every old web and worker
  process before you run the migrate. Then run steps 4 and 5 after the rollout.
- Frappe masks the records that wait in its deferred-insert queue only when it inserts them.
  Until then, they stay unmasked in Redis. Frappe inserts them at the next scheduler run
  (every 15 minutes), or at the next `bench migrate` when the scheduler is off. The default
  cache Redis of Bench (`redis_cache`) saves nothing to disk.
- When a key is stored, each Error Log insert normally reads the stored AI key once (a
  SELECT on `__Auth`, and a decrypt). This applies to every app that writes a row. The hook
  needs the key to identify a row that holds it. On a site that stores no key, it reads no
  key (it checks the plain value of the Password field, the asterisks, first).

  While Optimus profiles a flow, it treats these reads as its own queries and leaves them
  out. It leaves them out of the per-table and per-action breakdowns and the index
  suggestions. It also leaves them out of the N+1 and slowest-query findings, and of the
  query count and query time.
- The Error Log hook is fail-closed for the rows of Optimus. It withholds a row from the AI
  code of Optimus whenever it cannot mask the row. This occurs when the mask step failed, the
  hook failed unexpectedly, or the process still runs the previous release and cannot import the
  mask module. It stores a row of another app exactly as it was.

  The hook first cuts each text field of a row that it masks to 65536 characters. It drops
  the final token, so a cut cannot keep part of a secret. An oversized field without a
  whitespace boundary can therefore keep only the cut notice.
- Optimus can log an AI failure again when it is already in the Error Log. Then it adds the
  context of the caller (title and `k=v` lines, scrubbed) to that row. Optimus appends it to
  the row already written. It does not write a second row.
- If you downgrade to a release without the Error Log hook, clear the cache of the site
  after the downgrade. `bench migrate` clears it, and after the restart run
  `bench --site <site> clear-cache`. Until the cached hooks are cleared, they still name the
  module of the hook. Frappe resolves it outside any error handling, so every Error Log
  insert fails (`frappe.log_error` raises, and a queued record is dropped).
- If the worker timeout of the web server interrupts a provider call (a `SystemExit` in the
  request), that call writes no Error Log row. The HTTP layer clears the interrupted frames
  from the exception before the exception leaves. So the prepared request headers do not
  travel with it. The code that scrubs a provider reply does the same. So do the code that
  builds a failure log message and the code that reads a redirect address. They also first
  unbind the reply, the unscrubbed message and the literals of the key, or the Base URL.
- The `residual` count of the scrub is masking-complete, not selection-complete. The scrub
  reads only the rows that its candidate filters select. These are rows with an `ai_fix.py`
  frame and a secret marker, and rows that hold the key stored in Optimus Settings. The
  Deleted Document copies of both are also included. It reports the rows that still hold a key
  after the mask step.

  It checks for the stored key first (raw, JSON-escaped or repr-escaped). Then it checks for
  a provider key shape at its real length, as a whole token. The shapes are the `sk-` keys
  (OpenAI, Anthropic, DeepSeek, Kimi, OpenRouter), Groq's `gsk_` and Google's `AIza`.

  So `residual` 0 proves that the rows read hold no current key and no known provider-shaped
  key. It does not prove that no key of any provider is left. A rotated key of another
  provider (Mistral, Cohere) has no shape that the scrub knows. The scrub does not count a
  row outside that selection, for example an older key in a row with no `ai_fix.py` frame
  and no marker.

  The historical frame-and-marker pass checks `error` (or the serialized `data` of a Deleted
  Document). A frame only in the title or metadata does not select a historical row, unless
  the stored-key search also finds it. Key rotation is what makes such a copy harmless.
- The scrub searches for the stored key by value only when the key has at least 16
  characters. Otherwise the fragment that it sends would be half the key. It masks the key
  by value only when it has at least 8 characters (a shorter literal would shred ordinary
  words). The scrub masks a shorter key, or a key no longer stored in Optimus Settings, only
  where the key sits in one of these places:

  - A header.
  - An API-key field (a str or bytes value).
  - A `Bearer` token.
  - A `bearer`, `basic` or `token` scheme in any case, followed by a token that holds a
    digit.
  - An `Authorization` header line (Bearer, Basic, Token, Key or ApiKey).
  - An `x-api-key` header line (`x-api-key: <key>`).
  - An `api-key` header line that holds a digit.
  - A header value quoted in an "Invalid header value" error.
  - A URL's credentials (the `user:password@` in front of the host).

## Cryptographic primitives

- HMAC-SHA256 (Python stdlib `hmac`) for the Redis-blob signature.
- `frappe.conf.encryption_key` for the HMAC secret.
- No bespoke crypto.
- Production code does not use `eval` or `exec`. Optimus imports modules by dotted path, for
  example to resolve source and line profiling picks.

## Recording and source input boundaries

Persisted `recordings_file` snapshots are JSON-only gzip. Each one must be a unique, private
File attached to the exact Session and field. The loader checks that binding again, and also
the session UUID, recording identities and query record shapes. It opens only a regular file
directly under the private-files directory of that site. It uses a directory descriptor and
no-follow/nonblocking flags.

The limits are 16 MiB compressed, 64 MiB expanded JSON, 4,000,000 nodes, depth 64 and 20,000
recordings. The loader refuses duplicate keys and nonfinite numbers. New snapshots obey the
same bounds and omit pickled trees and sidecars. Old JSON snapshots stay readable within
those bounds, but Optimus ignores their trees and sidecars.

Optimus reports a missing or corrupt snapshot through fixed, scrubbed diagnostics. Retry
Analyze can need a new capture after the live trees expire.

Optimus still verifies the HMAC of a live Redis tree before it unpickles the tree. This check
does not protect against an attacker who writes raw data to Redis (see point 3 of the Threat
model).

When the site has an `encryption_key`, `optimus_allow_unsigned_pickles` defaults to false.
An explicit true/1 override permits legacy unsigned data and weakens that boundary. Use it
only for a controlled transition and remove it promptly. A site without an encryption key keeps
the legacy default and cannot claim signed-tree protection. If Optimus cannot read the
configuration, it refuses unsigned data.

Persisted snapshots never use this override. Failure logs contain fixed reasons, not blobs
or recording identities. Protect Redis and the encryption key of the site.

Optimus reads at most 4 MiB from each source file, and it checks this before the cache
lookup. It checks Server Script permissions again, even for cached or previously saved
snippets. A missing list of installed apps closes the import boundary and writes one
type-only breadcrumb per process. A later permission change does not rewrite reports that
Optimus already generated. Operators control filesystem roots and app symlinks. These checks
do not sandbox an attacker who can replace the bench code or its directory layout.

## Provider transport and input privacy

Base URLs permit HTTP(S). This includes loopback and LAN models. Optimus rejects credentials in
the authority, query strings, fragments, control characters and ambiguous hosts or ports. It
also rejects literal link-local, metadata, unspecified and multicast addresses, also as
mapped IPv4. It validates the URL before it sends, and again at each redirect hop. It
permits only the same-origin 307 or 308 policy.

The validation does no DNS lookup or probe. DNS rebinding, or a hostname that resolves to a
metadata address, needs operator egress controls. This is not a general SSRF sandbox. Do not
put credentials in URL paths. Only trusted System Managers should configure AI.

Optimus withholds keys over non-loopback plain HTTP. Prefer HTTPS, or a keyless local
provider. `optimus_ai_allow_key_over_http: true` is an explicit operator override for a
trusted network. Prompts sent over HTTP are still unencrypted.

When you change the effective provider or endpoint, Optimus clears an unchanged stored key.
It keeps a newly entered key for that destination. Path case is significant. A save of an
invalid URL shows a warning, and the read-only migration patch prints fixed guidance.
Validation at call time refuses the request. Test connection has a limit of 60 seconds.

AI is disabled by default. `ai_send_raw_values` is also off: the prompt boundary removes SQL
literals and comments, minimizes Steps routes and labels, and omits the session title.
Optimus does not rewrite stored profiling data. An explicit opt-in permits business values,
and Optimus still redacts sensitive columns. Optimus confirms the opt-in from SQL before
each call, so a cached consent cannot silently stay after you revoke it.

This is minimization, not anonymization: source code, finding titles, function, file and
schema names can reveal business information. Type exclusions and section switches reduce
disclosure. When you disable AI, Optimus makes no new provider calls. You cannot recall
requests that Optimus already sent. Optimus versions each consent change in Settings.

## Capture ownership and journal retention

Line profiling prepares bounded picks and source before SQL admission. It records the user
who actually captures, and it reserves the Redis input and the active flag atomically. Stops
compare the exact active generation. Retry Analyze and Force Stop commit their SQL fence
before they stop only the related capture. A failed or interrupted start cleans up its own
generation.

New capture inputs expire after 24 hours. Legacy keys can have no TTL. A mix of old and new
sample writers requires a new capture. Missing, corrupt, evicted or over-budget input fails
explicitly. Valid zero-hit captures stay valid. See [refresh operations](docs/AI-REFRESH.md)
for bounds.

Private AI journals contain identities, hashes, states and counts. They never contain
prompts, provider replies or credentials. Optimus keeps uncertain history while its Session
exists, so a later refresh cannot silently repeat an unknown provider outcome. When you
delete a Session, Optimus removes its journal in the same SQL transaction and fences late
answers. Exact-run capture cleanup occurs after commit. A cleanup failure produces
counts-only logging.

Deletion ends this retry history. A restored profiling record is not a way to resume deleted
jobs. Ordinary Session saves cannot replace the usage counters that workers maintain. These
counters are for information. They are not a wallet or a spend balance that the provider
enforces.


## Generated artifacts and retention

PDF generation loads only the exact private File bound to its Session and field. It renders
outside parent locks. Then it checks the current Ready session and HTML reference again
under lock before it publishes. If another publisher already made a valid cache, Optimus
uses it again. Optimus removes user-controlled pdfkit meta options on Frappe 15 and 16, also
after HTML normalization. PDF images must use raster data URLs.

Optimus removes external resource attributes, SVG references and CSS URL/import channels.
This stops the use of the privileged downloader's private images or cookies to fill a shared
cache. Optimus serializes stylesheets without comments. It withholds styles that contain
markup or entity openers, so later framework parses cannot rebuild resources. It normalizes
declarations and keeps whether the original had a doctype. It sanitizes notes and legacy
stored summaries before safe HTML rendering.

Retention commits each parent independently. A failed deletion rolls back its rows and
after-commit Redis callbacks, then logs a fixed diagnostic. Retention then continues with
the siblings.

The Frappe version sets the time of the physical file delete:

- On v15.130.0, and on v16 before v16.55.0, Frappe deletes the file before the SQL commit. So
  a late File or commit failure can restore a File row after its bytes are gone.
- On v16.55.0 and later, Frappe deletes the file after the SQL commit. A rollback keeps the
  File row and the bytes. If the file delete fails after the commit, the file can stay on disk
  without a File row.

Loaders report missing artifacts in a controlled way. The next sweep tries again to delete a
restored parent. Superseded generated reports stay attached until normal retention.

Pre-release sites that allowed generic Session creation should review historical Sessions
and File bindings before they rely on share revocation. Earlier v15 code could create a
second attachment binding to a Session that the recipient owned. New guards prevent the
creation or change of such bindings. They do not infer which historical Sessions were
fabricated, and they do not automatically delete copies that already exist.

Review duplicate artifact URLs across parents. Remove unauthorized pre-release Sessions
through normal document deletion. A permission change cannot undo a share or a download of
data that was already disclosed.


## AI source and endpoint boundaries

Optimus saves code suggestions for human review. It never applies or executes them
automatically. Automatic AI work can update suggestions and Steps to Reproduce. An explicit
user edit revokes the provenance for automatic Steps replacement.

Before an AI request, Optimus checks source windows and line-profile line text for the
configured key, credential-shaped text and sensitive literal assignments. If it detects a
credential, or if the check fails, it withholds source grounding and requires prose-only
advice. This is a bounded minimization check. It is not a general proof that arbitrary code
contains no secrets. Keep credentials in protected configuration. SQL literals and comments
follow the separate raw-value consent policy.

Endpoint validation classifies legacy numeric IPv4 spellings without DNS. So hexadecimal,
octal and shortened metadata or link-local addresses cannot bypass the literal-address
block. This does not make those spellings trusted loopback for cleartext key transport.
Private LAN endpoints stay supported.

Frontend metrics accept at most 512 KiB, with bounded depth and node counts and a per-user
request limit (default 120/minute). Permission checks run first. PDF generation requires
POST and the normal permission and rate checks. When a batch line profiling retry fails,
Optimus returns a fixed recovery message. It does not return the exception text.

Migrate automatically tries the bounded historical Error Log key scrub. Large histories,
stored keys that cannot be decrypted and unknown rotated-key literals still need the
operator procedure above. A mandatory journal-seed failure stops installation. Optimus does
not hide it as a successful install. Run migrate and restart web and worker processes before
you admit AI work after an upgrade.
