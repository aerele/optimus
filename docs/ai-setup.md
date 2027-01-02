# Set up AI fix suggestions

AI fix suggestions are optional. They are off by default. With the switch off, Optimus sends nothing to an AI provider.

With the switch on, Optimus can do two things:

- Suggest a fix for an eligible finding.
- Rewrite the captured actions in **Steps to Reproduce** into a flow that a person can read.

Optimus never applies code. Index advice does not use AI. Optimus builds it from the DocType metadata and the real indexes. See [index advice](AI-FIXING.md#23-index-suggestion-removed).

All the settings are on the **AI Fix Suggestions** tab of **Optimus Settings**. Only a System Manager can change them.

## Choose a connection

**Connection** has two values:

- **API Key** (default): Optimus calls a provider over HTTP with your key.
- **Subscription (local CLI)**: Optimus runs the Codex CLI or Claude CLI on your own machine. It is for developer benches only.

## Choose a provider

In API Key mode, set **Provider**. A blank **Model** uses the default of the provider.

| Provider | Default model | API key |
|---|---|---|
| `Anthropic` (default) | `claude-sonnet-4-6` | Necessary |
| `OpenAI` | `gpt-4.1-mini` | Necessary |
| `Kimi (Moonshot)` | `kimi-k2-0905-preview` | Necessary |
| `DeepSeek` | `deepseek-flash` | Necessary |
| `OpenAI-compatible` | None. Set **Base URL** and **Model**. | Optional |

Use `OpenAI-compatible` for a server that you run, for example Ollama, LM Studio or vLLM. The data then stays on your network. See [local-LLM recipes](AI-FIXING.md#6-keep-data-on-box-local-llm-recipes).

The Aerele managed provider is temporarily disabled. You cannot select it. See [the Aerele section](AI-FIXING.md#10-aerele-managed-provider-temporarily-disabled).

For the URLs and the protocol of each provider, see [where the request goes](AI-FIXING.md#4-where-the-request-goes).

## Connect with an API key

1. Open **Optimus Settings** and the **AI Fix Suggestions** tab.
2. Tick **Enable AI Fix Suggestions**.
3. Set **Connection** to **API Key**.
4. Set **Provider**.
5. Enter the **API Key**.
6. For `OpenAI-compatible`, set **Base URL** and **Model**.
7. Click **Save**.
8. Click **Test AI connection**.

The result is "AI connection OK" or "AI connection failed". See [the connectivity probe](AI-FIXING.md#24-connectivity-probe-test-ai-connection-button).

Optimus stores the key encrypted. If you change the provider or the endpoint, Optimus clears a key that you did not change.

## Connect with a subscription CLI

This mode needs `developer_mode` and `optimus_allow_subscription_cli`. Do not use it on a shared or customer bench. Use an API key there.

1. Install the CLI for the bench user.
2. Sign in to it in your own terminal (`codex login`, or run `claude`).
3. Set the two site flags:

```bash
bench --site <site> set-config developer_mode 1
bench --site <site> set-config optimus_allow_subscription_cli 1
```

4. Restart the bench, or run `bench clear-cache`.
5. Tick **Enable AI Fix Suggestions**.
6. Set **Connection** to **Subscription (local CLI)**.
7. Set **Subscription CLI** to **Codex CLI** or **Claude CLI**.
8. Click **Save**.
9. Click **Connect (check {cli})**. The button shows the name of your CLI.

Optimus keeps no token of its own and never signs in for you. Your prompts go to OpenAI or Anthropic, as in API Key mode. A run counts against the usage limit of your plan.

Claude CLI is for your own personal use on your own developer machine only. For the details, see [Codex CLI](AI-FIXING.md#64a-subscription-mode-local-codex-cli) and [Claude CLI](AI-FIXING.md#64b-subscription-mode-local-claude-cli). For errors, see [troubleshooting](AI-FIXING.md#65-troubleshooting).

## Choose what the AI writes

Under **Use the LLM for**, these switches control the two outputs:

- **Fix suggestions on findings**: eligible finding fixes. If you turn it off, a new report omits the fix blocks.
- **Humanized "Steps to Reproduce"**: the rewrite of the steps. If you turn it off, Optimus sends no new request. A saved note stays.

**Index recommendations (DB-tables breakdown, retired)** is read-only and has no effect.

## Protect your data

- **Send raw values to the AI provider** is off by default. Optimus then omits SQL literals and comments, and the document names and session title of the Steps.
- Source code, finding titles and schema names still go to the provider. These can contain private information.
- **Excluded finding types** takes one type on each line. The match is exact and case-sensitive. A line that starts with `#` is a comment. Optimus builds no request for these types.
- If you cannot accept the disclosure, turn AI off.
- Optimus keeps a version history of the settings changes.

Captured request data stays in Redis until the analysis is complete. Call trees and timings also expire 6 hours after capture.

For the full list of the fields that leave your host, see [what data leaves the host](AI-FIXING.md#2-what-data-leaves-the-host). For the residual risks, see the [security policy](https://github.com/aerele/optimus/blob/main/SECURITY.md).

## Automatic runs

**Run AI suggestions automatically after profiling** is on by default. It has an effect only when AI is on. After a session is **Ready**, Optimus queues the run in the background. A failed AI run does not damage the saved profiling result.

**Max auto-suggested findings per session** is the limit of one automatic run. The default is 5. Optimus picks by severity and impact. The value `0` means all eligible findings.

In subscription mode, each bulk run has a limit of 10 findings. A larger value, or `0`, becomes 10.

If you turn the automatic option off, Optimus sends nothing until you click **Refresh AI suggestions**.

## Background worker

AI work runs in a background job. A worker must listen on the AI queue. The default queue is `long`. You can change it with `optimus_ai_queue` in [site_config.json](site-config.md). For the deployment details, see [configuration and deployment](AI-REFRESH.md#configuration-and-deployment).

## Refresh or cancel suggestions

You must be the owner, a System Manager, or a user with a share for edits. The session status must be **Ready**.

1. Open the session and save your edits.
2. Click **AI**, then **Refresh AI suggestions**.
3. To replace current suggestions, tick **Also replace current suggestions and responses awaiting review**.
4. Click **Queue refresh**.

The **AI** button shows only when AI is on and there is an eligible finding or steps to rewrite. By default, the refresh takes missing, incomplete and outdated suggestions. **Maximum findings per AI refresh** limits one refresh. The default is 20.

The form shows a banner with the counts. It tells how many findings Optimus did not send to the AI, and how many are excluded. Save is paused while the run works.

- Click **Cancel AI refresh** to stop the run. Saved answers stay.
- Click **Resume AI refresh** to continue a manual refresh that stopped, was interrupted or was cancelled. You can resume a refresh 3 times.
- If the banner says that the report needs an update, use **Regenerate Reports**.

A call with an unknown outcome can already be billed. Optimus does not repeat it on its own. The dialog shows a box if you want to repeat such calls.

For the states and the recovery rules, see [failure, cancellation and recovery](AI-REFRESH.md#failure-cancellation-and-recovery). For errors in a run, see [errors and refresh](AI-FIXING.md#52-errors-refresh-ai-suggestions-and-the-analyze-time-step).

## Eligible finding types

Optimus asks the AI only about these finding types:

- Hot Line
- N+1 Query
- Redundant Call
- Slow Background Job
- Slow Query

Optimus can also skip one finding of these types, for example a hot line in framework code. The report then shows a note. See [eligible finding types](AI-FIXING.md#5-eligible-finding-types).

## AI settings fields

| Field | Default | Purpose |
|---|---|---|
| Enable AI Fix Suggestions | Off | The main switch. |
| Connection | `API Key` | API key or local subscription CLI. |
| Provider | `Anthropic` | The wire format and the provider. |
| Base URL | Empty | The address of an `OpenAI-compatible` server. |
| Model | Empty | Empty uses the provider default. |
| AI model context window (tokens) | `0` | `0` uses the provider default. |
| API Key | Empty | Encrypted, one for each site. |
| Subscription CLI | `Codex CLI` | Codex CLI or Claude CLI. |
| CLI path (optional) | Empty | The full path of the CLI. Empty finds it on `PATH`. |
| Subscription status | Read-only | The result of the last **Connect** check. |
| Fix suggestions on findings | On | See [Choose what the AI writes](#choose-what-the-ai-writes). |
| Humanized "Steps to Reproduce" | On | See [Choose what the AI writes](#choose-what-the-ai-writes). |
| Index recommendations (retired) | Read-only | No effect. |
| Run AI suggestions automatically after profiling | On | See [Automatic runs](#automatic-runs). |
| Max auto-suggested findings per session | `5` | The limit of one automatic run. |
| Maximum findings per AI refresh | `20` | The limit of one manual refresh. |
| Excluded finding types | Empty | One type on each line. |
| Send raw values to the AI provider | Off | Sends SQL literals and document names. |
| Request timeout (seconds) | `60` | The limit of one call, from 10 to 600. Start a local model at `180`. |

[Optimus Settings](configuration.md) describes the other tabs.
