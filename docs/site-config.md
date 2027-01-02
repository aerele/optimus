# site_config.json

These keys are for operators. They go in `sites/<your-site>/site_config.json`, and all of them are optional. Most of them have no field in [Optimus Settings](configuration.md).

To set a key, run `bench --site <site> set-config -p <key> <value>`. The `-p` option keeps a number, a list or an object as its real type. Without it, bench stores a string. A stored string `"0"` turns on a switch that reads a true value.

For the four fields that also have a setting, see [which value wins](configuration.md#which-value-wins).

## Recording capacity

| Key | Default | Purpose |
|---|---|---|
| `optimus_max_recordings_per_session` | `200` | The limit of requests and background jobs in one session. At the limit, Optimus drops later recordings. The report does not show this. See [hard caps](operations.md#hard-caps). The value is a positive number. |
| `optimus_inline_analyze_limit` | `50` | With the scheduler off, the largest session that Optimus analyzes inside the Stop request. A larger session becomes `Failed`. The value is a positive number. |
| `optimus_rate_limits` | built-in limits | Per-user rate limits by action, as `{"action": [calls, seconds]}`. A wrong entry is ignored. |

The built-in rate limits are:

| Action | Calls | Seconds |
|---|---|---|
| `start` | 10 | 60 |
| `stop` | 20 | 60 |
| `start_line_profile_pass` | 10 | 60 |
| `stop_line_profile_pass` | 20 | 60 |
| `force_stop_phase2` | 20 | 60 |
| `retry_phase2_analyze` | 5 | 60 |
| `retry_analyze` | 5 | 60 |
| `regenerate_reports` | 30 | 60 |
| `download_pdf` | 20 | 60 |
| `export_session` | 20 | 60 |
| `submit_frontend_metrics` | 120 | 60 |
| `test_ai_connection` | 10 | 60 |
| `check_cli_session` | 10 | 60 |
| `refill_ai_suggestions` | 6 | 3600 |
| `refill_ai_requests` | 60 | 60 |

## Analyze pipeline

| Key | Default | Purpose |
|---|---|---|
| `optimus_explain_cache_ttl_seconds` | `3600` | How long analyze keeps `EXPLAIN` results in Redis for later runs. `0` turns this cache off. |
| `optimus_analyze_gc_collect` | `True` | Runs `gc.collect()` after analyze releases the call trees. |
| `optimus_analyze_nice` | `5` | Lowers the CPU priority of the analyze worker with `os.nice`. `0` turns it off. It does not apply to an inline analyze. |
| `optimus_singleflight_max_wait_seconds` | `600` | Only one analyze runs the heavy part at a time. Another one waits up to this many seconds, then continues. `0` turns this limit off. Two analyses can then run at the same time and use two times the memory. |
| `optimus_enrich_throttle_every` | `0` | Analyze sleeps after this many `EXPLAIN` calls. `0` turns the sleep off. |
| `optimus_enrich_throttle_sleep_ms` | `5` | The length of each sleep. |
| `optimus_tree_node_cap` | `500` | The largest number of nodes in the call tree of one action. Colder frames become one placeholder. |
| `optimus_tree_prune_threshold_pct` | `0.005` | Merges a frame that takes less than this share of the action time, or less than 2 ms, into a placeholder. |

## Line profiling

| Key | Default | Purpose |
|---|---|---|
| `optimus_phase2_overhead_budget_seconds` | `10` | The time budget of line tracing in one request or job. At the limit, the tracing stops and the run has partial data. `0` sets no limit. Do not use `0` on a busy site. |
| `optimus_phase2_auto_arm` | `False` | After each `Ready` session, Optimus starts a line profiling run on the recommended hot paths for the session user. The next flow of that user is then traced. |

## Security

| Key | Default | Purpose |
|---|---|---|
| `optimus_allow_unsigned_pickles` | `False` with an encryption key | Accepts call tree data in Redis without a signature. It weakens the HMAC protection. A site without an encryption key accepts such data by default. |
| `optimus_ai_allow_key_over_http` | `False` | Sends the API key over plain HTTP to a host that is not loopback. Use it only on a trusted network. Prefer HTTPS. |

## AI

See [AI setup](ai-setup.md), [AI fix suggestions](AI-FIXING.md) and [background refresh](AI-REFRESH.md).

| Key | Default | Purpose |
|---|---|---|
| `optimus_ai_reask` | `True` | Sends one more request when a suggestion breaks a block rule. `False` turns it off. |
| `optimus_ai_queue` | `long` | The queue of the AI refresh slices. A lowercase name of at most 40 characters. |
| `optimus_ai_max_active_refreshes` | `2` | The limit of active refreshes on the site, from 1 to 1000. |
| `optimus_ai_refresh_max_seconds` | `3600` | The run time limit of one refresh, from 60 to 86400. |
| `optimus_ai_slice_seconds` | `120` | The time of one slice of a refresh, from 30 to 1800. |
| `optimus_ai_max_output_tokens` | not set | The requested answer size, from 512 to 131072. |
| `optimus_ai_model_limits` | not set | Model capacities, as `{"Provider": {"model-id": [context_tokens, output_tokens]}}`. |
| `optimus_ai_thinking` | not set | A thinking mode, as `{"Provider": "mode"}`. Only a mode that the provider declares is accepted. |
| `optimus_claude_cli_model` | not set | The model alias for the Claude CLI. Optimus ignores `claude` and a wrong value. |
| `optimus_allow_subscription_cli` | `False` | Allows the subscription connection. The site also needs `developer_mode`. |

A wrong value in a refresh key stops the refresh with a message that names the key.

## Infrastructure analyzer

| Key | Default | Purpose |
|---|---|---|
| `optimus_infra_cpu_high_pct` | `85` | The CPU percent for Resource Contention. |
| `optimus_infra_cpu_critical_pct` | `95` | The CPU percent that makes the finding High. |
| `optimus_infra_rss_delta_high_mb` | `200` | The worker memory growth for Memory Pressure. |
| `optimus_infra_rss_delta_critical_mb` | `500` | The memory growth that makes the finding High. |
| `optimus_infra_swap_warn_mb` | `100` | The swap use for Memory Pressure, which is then High. |
| `optimus_infra_db_pool_high_ratio` | `0.9` | The ratio of connected threads to `max_connections` for DB Pool Saturation. |
| `optimus_infra_rq_backlog_warn` | `50` | The queue length for Background Queue Backlog. |

## N plus one and redundancy

| Key | Default | Purpose |
|---|---|---|
| `optimus_n_plus_one_threshold` | `10` | N+1 Minimum Occurrences, for a `Custom` profile with an empty field. |
| `optimus_n_plus_one_min_total_ms` | `20` | The minimum total time of an N+1 loop. |
| `optimus_redundant_doc_threshold` | `5` | Redundant get_doc Threshold, for a `Custom` profile with an empty field. |
| `optimus_redundant_cache_threshold` | `50` | Redundant Cache Lookup Threshold, for a `Custom` profile with an empty field. |
| `optimus_redundant_perm_threshold` | `10` | Redundant Permission Check Threshold, for a `Custom` profile with an empty field. |
| `optimus_redundant_high_multiplier` | `5` | A Redundant Call is High at this multiple of its threshold. |

## Keys with almost no effect

Optimus reads these two keys only when it cannot load the settings. Set the value in [Optimus Settings](configuration.md) instead.

| Key | Purpose |
|---|---|
| `optimus_sampler_interval_ms` | The fallback for **Sampler Interval (ms)**. |
| `optimus_session_retention_days` | The fallback for **Session Retention (days)** in the daily clean-up. Its default in this path is 90 days. |

## Runtime flags

The start dialog of the widget has one field, **Session label**. The widget always records the Python call tree. To set the other options, call `api.start` in Python.

| Flag | Default | Purpose |
|---|---|---|
| `label` | a label with the date and time | The session name. Optimus cuts it to 140 characters. |
| `capture_python_tree` | `True` | Records the Python call tree and the arguments that find redundant calls. With `False`, only SQL is recorded. |
| `notes` | empty | The text for **Steps to Reproduce / Notes** at the top of the report. Optimus sanitizes it before it shows it. You can also edit it on the session form. |

```python
from optimus import api

api.start(
    label="Sales Invoice with 50 items",
    capture_python_tree=True,
    notes="<p>Add 50 items to a new Sales Invoice, then click Save.</p>",
)
# run your flow in another browser tab
api.stop()
```

If the user already has an active session, `api.start` stops it first.
