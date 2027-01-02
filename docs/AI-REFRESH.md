# Background AI refresh engine

Refresh AI suggestions puts optional work in a queue after Optimus saves the
profile result. Analyze-time AI also starts only after the session is Ready. A
provider timeout, a queue outage, a cancellation or a failed report replacement
does not roll back the saved profile. Regenerate Reports renders saved results
and does not contact a provider.

The Desk form shows progress, cancellation, reported usage and uncertainty. By
default, manual refresh selects missing, incomplete and outdated suggestions.
A later manual retry can select a cut-off answer again. The same run never
repeats it, and an automatic missing-only refresh never repeats it.

The confirmation shows the selected count and the number of incomplete
suggestions. To replace current suggestions, you must select an explicit
checkbox.

Refresh and an active line profiling pass exclude one another. Thus auto-armed
line profiling has priority over automatic AI, and the session shows an
admission notice. After a normal line profiling completion, Optimus saves the
results and does the report work. Then it tries the automatic missing-only AI
admission. Manual Refresh AI stays available.

## Durable state and duplicate delivery

Three private SQL DocTypes store the site admission mutex, the refresh runs and
the provider attempts. They give no ordinary Desk or REST permissions. Their
records hold identities, input hashes, fixed states and counts. They never hold
prompts, provider responses or credentials. An active session reservation is
unique, and a terminal run releases it.

The shared rules for transactions, SQL conflicts, HTTP waits and interrupts are
in `optimus/sql_work.py`. The public progress and selection summaries are in
`optimus/ai_refresh_view.py`. The queued entry point stays
`optimus.ai_jobs.run_ai_refresh_slice` for current deliveries.

Each journal transition starts a fresh transaction, and its first data read
locks the session row. Postgres HTTP paths first read and set the lock timeout
(see below). The caller passes the session name of the run, which it read
earlier in its own transaction. Thus no plain read comes before that lock. Then
the transition locks the run and the attempt, in that order.

The other reads come after the locks. There is one exception: the takeover in
an admission reads the active run first and then locks it by key. That is safe,
because each writer of that run locks the session row first, and the admission
holds that row.

On MariaDB 11.8, `innodb_snapshot_isolation` is on by default. With it, a lock
can fail with error 1020 ("Record has changed since last read"). This occurs
when a read view is open and another transaction changes that row before the
lock. The locks come first here, so this cannot occur. Each transition names
its session, and it treats a run of another session as missing.

Admission does not take range locks on journal runs. To begin an attempt, the
engine inserts a row and does no locking read of the missing key. Other
locking reads by key can still take a gap lock on MariaDB when a journal row is missing.

The worker recheck and the admission read the line profiling rows of the session
with a `FOR UPDATE` by filter. On MariaDB that locks a range of the parent index
of that child table. Thus a line profiling insert of another session can wait
until this short transaction ends.

Admission locks the session row first. When another writer holds that row for a
full lock wait timeout, the admission answers `busy` and does not try again.
User refresh (`scope` all) and analyze-time (`fixes_missing`) admissions then
take the site mutex with NOWAIT. When another admission holds the mutex, the
answer is an immediate `busy` refusal, never a wait or an error. Thus an
admission that waits on its own session never holds the mutex.

The shared site capacity count is a plain read after those locks. It counts only
live runs. A run whose lease or deadline passed cannot claim a slice or start a
call, so it holds no slot. A manual admission also counts the manual runs that
Optimus accepted from the requester in the limit window. It counts them under the
same mutex. The window is one hour by default, and
`optimus_rate_limits.refill_ai_suggestions` in site config can change it.

Both admission scopes serialize on the mutex, and each accepted admission
updates the mutex row. An older PostgreSQL REPEATABLE READ snapshot then fails
on that row (40001), and the engine tries it again. Thus the caps stay exact on
both databases.

Admission takes no lock on a range of runs, because such next-key locks caused
deadlocks in the workers of other sessions. The unique reservation decides
`already_running`. The engine refuses an insert that hits it, even when the
snapshot of the admission cannot see the other run.

A new attempt is an INSERT on its unique key, with no earlier read of that key.
A locking read of a missing key takes a gap lock on MariaDB, and two runs that
started at the same time then deadlocked. A duplicate key means that this run
already attempted the item, so the engine sends no second call.

The engine retries SQL conflicts as complete short transactions, at most three
in all, with a short delay. These conflicts are deadlocks, lock waits, snapshot
conflicts and serialization failures, either raw or as Frappe wraps them. On
MariaDB they are 1213, 1205 and 1020, and Frappe's `QueryDeadlockError` and
`QueryTimeoutError`. On Postgres they are 40001, 40P01 and 55P03. The engine does
not retry a Postgres statement timeout (57014). A retry never sends HTTP.

An admission does not retry a lock wait timeout (MariaDB 1205, Postgres 55P03).
It answers `busy`, so the request waits for one lock wait at most. Keep the
database wait below the request timeout of the web server. The engine does not
configure that server.

On MariaDB, the database wait is the `innodb_lock_wait_timeout` of the server.
The engine sets nothing there, because a session setting would stay on the
pooled connection after the transaction.

Postgres has no limit unless `lock_timeout` is set, and Frappe sets none. Thus
the admission transaction waits at most 30 seconds (`HTTP_LOCK_WAIT_SECONDS` in
`optimus/ai_jobs.py`). Its first statement reads the current limit
(`SHOW lock_timeout`). When there is no limit, or a longer one, it sets 30
seconds for itself (`SET LOCAL lock_timeout`, which ends with the transaction).
It keeps a stricter setting of the role, the database or the server. Neither
statement takes a snapshot.

Admissions on Postgres still retry deadlocks, 1020 and serialization failures.
Cancellation is also an HTTP path with the same limit, and a busy cancellation
answers `busy`. After its commit, the admission dispatches the run and takes the
session row with NOWAIT, because it already waited. Thus one click waits one
timeout at most. A busy dispatch leaves the committed intent pending, and the
response still says `queued`.

Worker transitions and settlement do retry a lock wait timeout. One such
operation can wait for up to three timeouts. A settlement that stops its tries
and then writes its failed outcome is two operations, so it can wait up to six.

The worker commits a Calling attempt before it contacts a provider. Then it
releases the journal and session locks during HTTP. The answer, the attempt
outcome and the run counters commit in one short transaction. That transaction
also adds the reported tokens to `ai_tokens_spent` on the session.

The session counter logs an error and continues. If its own statement fails,
it rolls back only the increment and logs `optimus ai spend`. The outcome then
commits without the increment. The `tokens_reported` of the run always keeps the
count, so it is the source to reconcile the session total.

Optimus counts `ai_refresh_count` once for each accepted user refresh, when the
admission inserts its reservation. A failed increment is logged as
`optimus ai refresh count`, and the admission still commits. A resume is a
click and counts one more time.

A refused admission counts nothing. This includes `busy`, a cap,
`already_running`, a session that is not Ready and a resume that is not possible.
An analyze-time `fixes_missing` run is not a click and counts nothing. No end of a run counts
anything: not complete, stopped, cancelled, interrupted,
abandoned, idle or disabled.

Settlement uses the shared `sql_work` transaction discipline. The first try
commits what the transaction of the worker holds, so no read view from before
the call remains. On a conflict, also a full transaction rollback, the engine
rolls back and writes again, at most three tries in all. The `settled` bit of
the attempt makes a repeated write a no-op. Thus neither the provider call nor
the usage increment repeats. Settlement also retries a lock wait timeout and a
Postgres serialization failure.

Only this write takes locking reads, and its `settled` bit makes a retry safe.
After any other failure, the engine reads the `settled` bit again in a fresh
query. When the bit is set, the outcome is saved, even if the COMMIT reported an
error. When the engine cannot read it, it logs the outcome as unknown, and the
tokens can be recorded.

When the first write did not commit, a second write records the outcome with the
known tokens and without the answer. An answer that could not be saved becomes a
failure. The engine writes each other outcome (a failure, a skip, an uncertain
call) again as it was, with its kind. Thus an uncertain call stays uncertain and
a fatal kind still stops the run.

The engine writes each row after both writes ended, and each row has an
`outcome=`. This includes the rows of the counter and each write failure, with
`tries` and `tokens`. When the second write recorded the tokens, the rows of the
first write say `recorded by fallback`. Thus a person who reconciles from the
Error Log never adds those tokens twice.

When both writes fail, the error goes to the worker cleanup, which makes the
attempt uncertain. The last row of the cleanup also has `tokens=` and
`outcome=`. The RQ job timeout can fire during the writes, before an outcome is
saved. Then one `optimus ai refresh result storage` row has `tokens=`. It also
has this text: `outcome=unknown: the job timed out during the outcome write; the attempt
is now uncertain`. The timeout still stops the job.

RQ delivery is asynchronous, after commit, through the original enqueue function
of Frappe. Each run and slice has a deterministic job ID. The SQL claim is the
execution fence, even if RQ delivers a job twice. A committed dispatch intent
survives a Redis failure and stays pending until a worker claims it.

The next click of the session sends it again, on a best-effort basis. A click
that attaches to a queued run with a pending intent takes the session row with
NOWAIT and enqueues it. A busy row or an enqueue failure does not change the
answer of the click.

The recovery sweep does the same for each session. Both
send a slice at most once each 30 seconds. The engine dispatches a continuation
immediately, however soon its slice yields. There is no inline fallback.

## Failure, cancellation and recovery

A run goes from `queued` or `running` to `complete`, `stopped`, `cancelled` or `interrupted`.
Before the worker sends and before it saves, it checks the
requester, the session state, line profiling activity, the AI settings and the
input signature. A changed or deleted input cannot receive a stale answer.

The fingerprint of the finding and the Finding row lock guard a fix answer. Thus
an unrelated save of the session during the call does not discard it (a Desk
edit, a counter, a line profiling save). The Steps answer rewrites the session
notes, so any save of the session after the preparation makes it stale. The
engine still counts the reported usage of a late answer once, even when
cancellation stops the save of the answer.

Recovery marks the Calling attempt of a lost worker as uncertain. Expired leases
and total deadlines fence results immediately. A queued run past its lease or
deadline is dead too, so a late queue delivery cannot claim it. It cannot come
back to life beside a path that treated it as dead.

Recovery does not need the scheduler. The next admission of the session takes
over a run whose lease or deadline passed. In the same transaction, it ends that
run as interrupted, makes its open call uncertain and admits the new run.
Progress already shows such a run as interrupted (`stalled`).

The recovery sweep does the same for each session and redelivers lost
dispatches, but it only makes recovery faster. The scheduler runs the sweep
each minute. Each row is its own transaction and takes its session row with
NOWAIT. Thus the sweep skips a row that a dead transaction holds (`busy`), and
one failed row never stops the others.

A run with inconsistent journal rows does not hold its session. A cancel, the
sweep or a takeover releases it. Its open call counts as uncertain with unknown
usage, and one Error Log row names it.

Cancellation names its session. The engine refuses the run of another session
(`not_running`), and nothing changes. The engine never retries an unknown outcome
automatically.

Known usage that arrives later can reconcile the attempt. A new run skips an
uncertain attempt with the same input, unless the caller explicitly asks to
retry uncertain work. That retry can cause another provider charge.

An explicit resume keeps the original selection time, the cap and the included
sections. The cap is cumulative over the resume chain. The fix attempts of the
run and of each run that it resumed count against it. Thus a resume continues the
same refresh and does not give the cap again.

The resume carries saved Steps forward with no new call and no usage increment.
An unfinished report stays marked for regeneration. A chain has at most three
resumes, and you can resume a prior run only once. A deliberate new refresh is a
new request, and permission, rate and admission controls apply to it.

The engine does not retry a provider call automatically after a transport
failure. The limited parameter repair and the guardrail re-ask still apply
inside a call.

An authentication, endpoint-not-found, quota or configuration error
(`ai_fix.AI_FATAL_KINDS`) stops the run immediately. The next call would fail the
same way until the operator acts. Each other failure, also a rate limit, counts
toward three in a row, which also stop the run. A success resets that count.

A prompt that is too long for the context window of the model (`context`), or
that the provider refuses (`refused`), has its own kind. It never counts toward
the three in a row, because it says nothing about the prompt of the next finding.
The engine skips a finding that was refused before any request (`not_eligible`,
from `ai_fix.AI_SKIP_KINDS`), and does not count it as failed. The engine keeps
no list of its own, and reads those two lists.

Three slices in a row that could not start any item stop the run with
`no_progress`. A provider that you switch off during a run stops the run with
`disabled`.

The engine keeps known reported tokens for unusable responses and for failed
local writes. It marks missing or contradictory usage as incomplete, also a
reported zero against an absent report. A refusal before any request is a known
zero, proved by the call count. The engine counts each call that it starts, and
a failure without that proof has unknown usage. A cache count that Anthropic
reports as null is not a missing count.

Usage is information only. Optimus has no prepaid token wallet, and it cannot
reconcile an unknown provider bill without a later known response.

Cancellation and status reads use SQL without Redis. An attach to a current
refresh still works when the provider is disabled or worker discovery is down. A
new admission needs a worker that listens.

A worker interrupt stays an interrupt after the cleanup, and the logs use the
shared scrubbed AI log path. If SQL is fully unavailable, the committed Calling
intent stays for later recovery.

## One path at a time

The manual API and analyze-time enrichment both admit work into the SQL journal.
There is no synchronous provider path and no Redis refresh flag. A click on a
live reservation attaches to it and does not count a second refresh. The next
admission or the scheduler recovers an expired reservation, and never repeats
its unknown call automatically.

AI and line profiling serialize through the Session row. Both admissions change
the parent row, also automatic AI with no refresh-count increment. Thus
PostgreSQL rejects an older snapshot before it can miss an opposite admission.
Both AI scopes also lock the site capacity row with NOWAIT after their Session.
Line profiling does not hold the site mutex while it waits for a session.

## Selection, grounding and the Error Log

The run keeps the `gated` and `excluded` counts of the selection
(`AiSelection.gated` and `.excluded`), taken once at admission. Progress returns
them, and the AI refresh banner of the form shows each one that is not zero.

A background fix prompt gets the same grounding as the report analysis: the
hottest-line index from line profiling and the Slow Query index evidence. The
engine builds both once per slice, not once per finding. It logs a failure of
either once with the session, and the slice continues without it.

The title of each Error Log row that the engine writes starts with
`optimus ai refresh`. Each row has `docname` (the session), and `run_id` and
`attempt` where the engine knows them. A failed read of recovery candidates has
no session or run yet, so its row has neither `docname` nor `run_id`. Search the
Error Log for `optimus ai`.

| Title | When |
| --- | --- |
| `optimus ai refresh admission followup` | Admission committed, but a later step failed: the log rows of a run that was taken over, the dispatch, or the public status view. The SQL reservation stays authoritative. Read the status before you retry. |
| `optimus ai refresh admission` | A manual Refresh raised an error, for example an invalid site setting or a missing mutex row. The click answers `unknown`. |
| `optimus ai refresh status` | A status read failed. The form shows the refresh state as unknown. |
| `optimus ai refresh prepare` | The engine could not prepare one item. It records the item as skipped/not_sent with zero tokens, and the later items continue. |
| `optimus ai refresh worker` | A slice failed. It has `tokens` and `outcome` when the outcome write gave up. |
| `optimus ai refresh cleanup` | The cleanup of a failed slice failed, so its call stays for recovery. |
| `optimus ai refresh item` | The provider call of one item failed, or its reported token count is more than 2147483647 (`outcome=clamped`, with `tokens`). It has `attempt` and `item` (`fix` or `steps`), and a failure also has `kind`. |
| `optimus ai refresh result storage` | A write of an answer or an outcome failed. The settlement rows have `tries`, `tokens` and `outcome`. |
| `optimus ai refresh enqueue` | The engine could not give a slice to RQ, so the intent stays pending. |
| `optimus ai refresh worker availability` | Redis could not say if a worker listens, so the engine refuses new admissions. |
| `optimus ai refresh recovery` | A recovery row or a candidate read failed. A failed candidate read has no `docname` or `run_id`. |
| `optimus ai refresh release` | The engine released a run with an inconsistent journal row by force (takeover, cancel or sweep). |
| `optimus ai refresh selection` | The engine could not take the gated and excluded counts, so the run started with zero. |
| `optimus ai refresh evidence` | The engine could not read the Slow Query evidence, so the prompts had no index advice. |
| `optimus ai refresh discarded` | A signal that blocks a release: the engine did not save a paid answer, because its attempt is stale or fenced. |
| `optimus ai refresh duplicate blocked` | A signal that blocks a release: the journal stopped a second send or a second delivery. |
| `optimus ai refresh uncertain` | The outcome of a call is unknown. The job timeout cut it, or the transport could not tell if the provider got it. Or a takeover, the sweep, a cancel or the worker cleanup found it still Calling. It has `attempt` and `reason`. The engine never sends it again automatically, and its usage can be missing. |
| `optimus ai refresh report` | The report replacement failed after the answers committed. The previous report stays attached. Use Regenerate Reports after the refresh stops. |
| `optimus ai refresh ended` | A run ended `interrupted` (`reason` `lease_expired`, `deadline` or `worker_interrupted`), or it stopped for `no_progress`, `history_limit`, `disabled`, `phase2` or `permission`. It has `state` and `reason`. |

The section "Operating the engine" tells the state in which each title leaves the
run, and what to do.

The session counters write `optimus ai spend` and `optimus ai refresh count`. A
failure of the line profiling index writes
`optimus ai line profiling context`. A failed admission after analyze writes
`optimus ai admission after analyze`.

## Configuration and deployment

A normal Frappe migration installs the journal schema, the line profiling queue
fields and the admission mutex. A fresh installation and each migration seed the
same mutex. A patch that runs after model sync gives previously saved Settings a
manual refresh cap of 20 when the field was absent. An explicit zero stays
unlimited, except in Subscription (local CLI) mode, where each cap is at most 10
(see below).

Deploy the code and the schema before you route traffic to new callers. Restart
the web processes, the workers and the scheduler together through the normal
deployment process. Do not route work to a worker that runs older code. A
missing journal is an error, never permission to run without concurrency
controls.

A missing mutex row fails each admission closed, also an analyze-time run. The
admission raises `JournalUnavailable`, because the caps need the mutex. The error
names the repair command, which seeds the row again:
`bench --site <site> execute optimus.patches.v0_12_0.initialize_ai_refresh_store.execute`.
The seed is idempotent.

On Postgres, Frappe names an index after its column alone, and index names must
be unique in a schema. The Run and Attempt tables both index `session_name`, so
the second table to be created got no index. The same patch creates each missing
journal index under the name `<table>_<column>_index`. It does the same for the
line profiling run table. It leaves the table that already has the index as it
is.

Install, upgrade and each migrate run this patch. MariaDB names indexes per
table, and the patch changes nothing there.

| Site configuration | Default | Accepted values |
| --- | --- | --- |
| `optimus_ai_queue` | `long` | Lowercase queue name, 1 to 40 letters/digits/underscores/hyphens, with a letter first |
| `optimus_ai_slice_seconds` | 120 | Integer, 30 to 1800 |
| `optimus_ai_refresh_max_seconds` | 3600 | Integer, 60 to 86400 |
| `optimus_ai_max_active_refreshes` | 2 | Integer, 1 to 1000 |

The engine checks each setting, also the queue name, before admission. It rejects
an invalid configuration with the name of the setting. A string of digits counts
as its number, and `bench set-config` stores such a string without `-p`. Set the
numbers with `bench --site <site> set-config -p <key> <value>`. A custom queue
needs a worker that listens.

A setting can become invalid while a run is queued. Then the worker can fail
before it claims the run. The run stays queued, and repeated deliveries fail the
same way. It keeps its session reservation and its site capacity slot until its
lease or deadline expires.

Correct the setting that the error names. Then let the
next click or recovery sweep redeliver the pending slice. A queued lease lasts
1800 seconds unless the run deadline comes first.

Keep the scheduler enabled. A recovery sweep runs each minute, expires lost
leases and redelivers committed queue intents. The scheduler does not replace a
worker. Line profiling also needs a worker on `long`, even when AI uses a custom
queue. A disabled scheduler or the loss of all workers delays recovery. It never
enables synchronous AI or line profiling analysis in a web request.

Optimus Settings shows **Maximum findings per AI refresh** separately from **Max
auto-suggested findings per session**. The default is 20, and zero is unlimited
within the job deadline. In Subscription (local CLI) mode, zero and each value
above 10 become 10. Sensitivity profiles do not change the manual cap. **AI model
context window (tokens)** sets the current context-fit limit, and zero selects
the default of the provider or model. A failure of the Settings cache during the
seed prints a fixed instruction: clear the cache after the restart.

Manual and analyze-time `fixes_missing` runs share the site-wide cap of active
runs. Manual runs also have a cap of two per requester, and automatic runs do
not use that manual allowance. An accepted manual run also counts toward 6 per
hour per requester. The site configuration `optimus_rate_limits` can change this
limit. Each run reserves its own session.

The item cap also applies to Regenerate all, and across a resume chain. Zero
means unlimited within the run deadline and the history limit.

In Subscription (local CLI) mode, the run uses your own subscription plan
(ChatGPT or Claude). Thus the shared admission step (`ai_fix.bulk_batch_cap`)
sets the cap to at most `SUBSCRIPTION_BULK_MAX_FINDINGS` (10). Manual refresh,
Regenerate all and the automatic run after analyze use this step.

Zero and each
larger value of **Maximum findings per AI refresh** or **Max auto-suggested
findings per session** become 10. The refresh plan shows the limited number. A
resumed run keeps its stored cap, also a run that started before this limit. The
usage-limit reply still stops it as a fatal `quota` error.

Slices run on the `optimus_ai_queue` queue, `long` by default, which analysis
also uses. A run holds one worker until its slice yields, and a call in flight
can last longer than the slice budget. The default site cap allows two runs
across both scopes. Thus on a site with one worker, the analysis of a profiled
flow waits behind a slice.

On a site that refreshes often, set
`optimus_ai_queue` and start a worker for that queue. When the shared site cap is
full, the engine declines analyze-time AI with an operator notice. The completed
profile stays Ready.

The default slice budget is 120 seconds. A slice processes at least one item when
the total budget that is left allows it, and then it queues a continuation. Each
call uses the smaller of the configured AI timeout and the run budget that is
left, with a five-second reserve. The engine does not start a call below
`min(15, AI timeout)`.

The RQ timeout is the slice budget plus the AI timeout plus
300 seconds. The SQL lease of a slice that runs has a margin of 180 seconds. Queued
leases last 1800 seconds.

Socket read timeouts measure inactivity, so worker time limits are still
necessary. Keep the web and worker hosts synchronized with NTP. Leases and
deadlines use their wall clocks, and a clock difference can fence a worker early
or delay recovery.

## Operating the engine

The three journal DocTypes have no permissions, so they have no Desk list or
report, even for a System Manager. Read them from the console or with SQL. The
queries below only read. `recover_pending`, `cancel_refresh`, the repair command,
`bench migrate`, `bench trim-database` and `bench set-config` write state or
configuration. The draft-upgrade UPDATE also writes data.

Table names are `tab` plus the DocType name. The SQL is MariaDB SQL (backticks).
On Postgres, use double quotes. The `lease_until`, `deadline` and other `*_epoch`
columns of a run are seconds since the epoch.

```
bench --site <site> console
>>> frappe.get_all("Optimus AI Refresh Run", filters={"session_name": "<session name>"},
...     fields=["name", "state", "end_reason", "breaker_kind", "cancelled_by", "tokens_reported",
...             "usage_incomplete", "uncertain", "lease_until", "deadline"], order_by="creation desc")
>>> frappe.get_all("Optimus AI Refresh Attempt", filters={"run_id": "<run id>"},
...     fields=["kind", "target_name", "state", "error_kind", "started_at_epoch", "finished_at_epoch",
...             "tokens_reported", "usage_complete", "settled"])
```

```sql
-- active runs, and whether they have expired (run in: bench --site <site> mariadb)
SELECT name, session_name, requested_by, state, slice_no, dispatch_pending,
       lease_until <= UNIX_TIMESTAMP() OR deadline <= UNIX_TIMESTAMP() AS expired
FROM `tabOptimus AI Refresh Run` WHERE active_session IS NOT NULL;

-- the same on Postgres (bench --site <site> postgres): quote the table, and use
--   lease_until <= extract(epoch from now()) OR deadline <= extract(epoch from now()) AS expired

-- the last engine and session-spend Error Log rows
SELECT creation, method, reference_name, LEFT(error, 300) AS error
FROM `tabError Log` WHERE method LIKE 'optimus ai refresh%' OR method = 'optimus ai spend'
ORDER BY creation DESC LIMIT 50;
```

```sql
-- uncertain attempts (MariaDB)
SELECT run_id, kind, target_name, error_kind, started_at_epoch, finished_at_epoch,
       tokens_reported FROM `tabOptimus AI Refresh Attempt`
WHERE session_name = '<session name>' AND state = 'uncertain';
```

Use the attempt epochs to find the call on the usage page of the provider.
`tokens_reported` is what the journal knows. It does not prove the full charge of
the provider.

### What you see, and what to do

| You see | It means | What to do |
| --- | --- | --- |
| **Stuck**: a run is `queued` or `running` and `public_state` says `stalled`, or the query above shows `expired` | The worker died or lost its lease (`lease_until`), or the total `deadline` passed. The expired worker cannot save an answer, but a late reply can still settle known usage. | Saved outcomes stay. Check any uncertain call before you retry it. A takeover needs no cancellation. The next admission of the session takes the run over and ends it as `interrupted` (`end_reason` `lease_expired` or `deadline`), and its open call becomes `uncertain`. The scheduler also runs the recovery sweep each minute. To clear sessions immediately without a click, run `bench --site <site> execute optimus.ai_jobs.recover_pending`. It prints the counts `interrupted`, `dispatched`, `busy` and `failed`, and it handles up to 100 runs per pass. Run it again until `interrupted` and `dispatched` are 0. |
| **Queued, never starts**: a run stays `queued` with `dispatch_pending` 1 | No worker claimed the slice. No worker listens on the queue (`optimus_ai_queue`), Redis is down, or an invalid configuration stopped the worker before its claim. | Check the worker logs for a named invalid setting and correct it. Start a worker for that queue. The next click on the same run, or the sweep, sends the slice again, at most once each 30 seconds. See the `optimus ai refresh enqueue` row. |
| **Uncertain**: attempts with `state` `uncertain`, a run with `uncertain` above 0, or `end_reason` `uncertain`. That `end_reason` means that the only items left were skipped because of an uncertain attempt with the same input. | A call can have reached the provider, and the engine did not record its outcome. The engine never repeats it automatically, and its usage is unknown. | Check the usage page of the provider for the time window. A new manual refresh skips the item while its input is unchanged. An automatic run skips it even when its input changed. Only a deliberate retry of uncertain work (`retry_uncertain`) sends it again, and the provider can bill that twice. |
| **Cancelled**: `state` `cancelled`, `end_reason` `cancelled`, `cancelled_by` names the user | A user stopped it. The engine does not interrupt a call in flight. It can still settle the known reported usage once, and it discards a successful answer (a `discarded` row, `reason=fenced`). | Nothing. You can resume a cancelled run once. |
| **Expired**: `state` `interrupted`, `end_reason` `lease_expired` or `deadline` | See Stuck. | You can resume such a run once. |
| **Incomplete usage**: `usage_incomplete` above 0 on the run, `usage_complete` 0 on an attempt | The usage of the provider for that call was missing, contradictory or unknown, so the reported tokens can be too low. | Do not trust the token total of the run for those attempts. Compare it with the bill of the provider. |
| **Busy**: a click answers `{"status": "refused", "reason": "busy"}` | Another transaction holds the session row for a full lock wait, or another admission holds the site mutex. The full lock wait is `innodb_lock_wait_timeout` of the server on MariaDB. On Postgres it is at most 30 seconds, or a stricter `lock_timeout` setting. Nothing was started or counted. | Try again. If it stays busy, look for a long or dead transaction on that Optimus Session row (`SHOW PROCESSLIST` on MariaDB, `pg_stat_activity` on Postgres). |
| **Already in progress**: a click answers `{"status": "already_running", ...}` | The session has a live run, and the answer has its progress. | Nothing: the click attached to it. |
| **Refused**: `disabled`, `no_worker`, `queue_unavailable`, `not_ready`, `permission`, `phase2`, `site_cap`, `user_cap`, `hourly_limit`, `not_resumable`, `already_resumed`, `retry_limit` | `disabled`: AI is off. `no_worker`: no worker listens on the queue. `queue_unavailable`: Redis could not say. `not_ready`: the session is not Ready. `permission`: the requester has no access to the session. `phase2`: a line profiling run is in progress. `site_cap`, `user_cap`: the site, or this requester, already has the maximum of live runs. A live run is `queued` or `running` with its lease and deadline not passed, so a dead worker holds its slot only until then. `hourly_limit`: the requester reached the limit of accepted manual runs in the limit window (one hour by default). The last three refuse a resume. | Correct the cause that the reason names. None of them counts or bills. An invalid site setting is not a refusal: the click answers `unknown`, and an `optimus ai refresh admission` row names the setting (see Configuration). |
| **Journal unavailable**: the error `AI refresh storage is not initialized` (the click answers `unknown`) | The admission mutex row is missing (a rollback, or a failed install). Each admission fails closed. | Run the repair command below. |
| **Inconsistent**: the error `Refresh journal ... is inconsistent` | The reservation or an attempt row of a run does not agree with the run. | Use the administrator cancellation command below. It releases the run, treats an open call as uncertain with unknown usage, and writes one `optimus ai refresh release` row. A takeover or the sweep does the same for an expired run. |

The Desk banner has a **Cancel AI refresh** button, which calls
`optimus.api.cancel_ai_refresh`. An administrator with bench access can also
cancel a run with the command below.

Substitute the Run name, its exact Session
name and the user id of the administrator. `requested_by` records who cancelled,
but it does not authenticate that person. This internal function relies on the
caller to authorize access. Use it only for a session that you are authorized to
administer. The command writes and commits the cancellation.

```sh
bench --site <site> execute optimus.ai_jobs.cancel_refresh --kwargs '{"run_id":"<run id>","docname":"<session name>","requested_by":"<administrator user id>"}'
```

### Values you will find in the journal

| Column | Values |
| --- | --- |
| Run `state` | `queued`, `running`, then `complete`, `stopped`, `cancelled` or `interrupted`. Only `queued` and `running` reserve the session, and a takeover can remove an expired reservation. |
| Run `end_reason` | `complete`. `uncertain`: only uncertain items are left. `breaker`: see `breaker_kind`. `deadline`: the total time was spent. `no_progress`: three slices in a row began no item. `disabled`: AI was switched off during the run. `not_ready`, `permission`, `phase2`: the session, the access of the requester or a line profiling run changed. `history_limit`: more than 10000 attempts to check. `render_failed`: the report replacement failed. `cancelled`. `lease_expired` and `deadline`: a takeover or the sweep interrupted the run. `worker_interrupted`: the worker failed and its cleanup ended the run. |
| Run `breaker_kind` | The failure kind that stopped the run. The kinds `auth`, `quota`, `not_found` and `config` stop it immediately. Otherwise, the value is the kind of the third failure in a row (for example `rate_limited`, `timeout`, `server`, `transport`). `context` and `refused` never set it. |
| Run `cancelled_by` | The user id (normally the email) that cancelled. It is empty otherwise. |
| Attempt `state` | `calling`, then `succeeded`, `failed`, `skipped`, `uncertain` or `discarded`. `error_kind` is the failure kind (`not_eligible` or `deadline` for a skipped item). |

### Error Log title to state

| Title | The run is | What to do |
| --- | --- | --- |
| `optimus ai refresh worker` | `interrupted` with `end_reason` `worker_interrupted`, its open call `uncertain` (a failure before the claim leaves it `queued`; when the cleanup itself failed, see `cleanup`) | Read the row for the cause. Its `tokens` and `outcome` tell if the usage of the call is recorded. |
| `optimus ai refresh cleanup` | `queued` or `running`. The cleanup failed, so an open call can stay Calling until recovery | After the lease or deadline expires, click Refresh or run the sweep, and the takeover ends it. A click before expiry attaches to the run. |
| `optimus ai refresh item` | It continues. A fatal failure, or a third counted failure, stops it. A `clamped` row alone does not stop it. | A failure has `kind`, `fatal` and `hint` (AI-FIXING section 6.5). For `outcome=clamped`, compare `tokens` with the journal: the session counter ignores a count above 2147483647, and the Steps display has the same upper limit. |
| `optimus ai refresh result storage` | It continues, or it is interrupted when both writes failed | Its `outcome` gives one of these values. `committed on try N` or `committed: the error came after the COMMIT ...` means that the outcome and its tokens are saved. `recorded: ...` means the same. The write error is still logged in each of these cases. `recorded by fallback`: the tokens are saved, the answer is not. `not committed after try N`. `unknown`: the tokens can be recorded. It reads `unknown: the job timed out during the outcome write ...` when the job timeout cut the write. |
| `optimus ai refresh enqueue` | `queued`, intent pending | Redis or the queue is down. The next click or sweep sends the intent again. |
| `optimus ai refresh worker availability` | None started | New admissions answer `queue_unavailable` until Redis answers. |
| `optimus ai refresh recovery` | Other passes and rows can continue | A failure of one run names the run. A failed candidate read has no session or run id. Correct the reported database failure, then run the sweep again. |
| `optimus ai refresh release` | `cancelled` or `interrupted`, its open call `uncertain` with unknown usage | A journal row was inconsistent, and the engine released the run. The row names which row. Check the Attempt rows of the run. |
| `optimus ai refresh selection`, `optimus ai refresh evidence` | It continues | The counts were zero, or the prompts had no index advice. |
| `optimus ai refresh discarded`, `optimus ai refresh duplicate blocked` | The log does not change the state. A discarded late reply can belong to a terminal run | See the signals below. |
| `optimus ai refresh uncertain` | The attempt that `attempt` names became `uncertain`, and a later known reply can settle it. The run normally becomes `cancelled` or `interrupted`. If the worker cleanup failed, it can stay `running` until recovery | Check the usage page of the provider for the time window of the call, because its tokens can be missing from the run. A new manual refresh skips the item while its input is unchanged (see Uncertain above). |
| `optimus ai refresh ended` | `interrupted`, or `stopped` with the `reason` of the row | `interrupted`: see Stuck and Expired above, and you can resume a run once. `no_progress`: three slices in a row could start no item. Its input changed before each send, or the journal refused the send (a `duplicate blocked` row). `history_limit`: there are more than 10000 attempts to check. `disabled`: AI was switched off. `phase2`, `permission`: a line profiling run started or the requester lost access. Correct the cause, then refresh again. |

### The release-blocking signals

Three things must be visible before the release of the feature. They are a
prevented second provider call, a dropped stale answer and a charge that does not
add up. Each of the first two is one Error Log row. The engine writes it after
the transaction that decided it ends, with `docname` (the session), `run_id`, and
`attempt` and `kind` where there is one.

- `optimus ai refresh duplicate blocked` (`signal=duplicate_blocked`):
  `reason=already_claimed` means that RQ delivered a slice that was already
  claimed or already over. The SQL claim refused it (`slice_no` is the
  delivered slice). `reason=already_attempted` means that the unique key of the
  attempt stopped a second send of an item. The engine made no provider call in
  either case. The first is normal when RQ redelivers. The second should not
  happen, because the selection skips attempted items, so treat each one as a bug.
- `optimus ai refresh discarded` (`signal=discarded`): the engine did not save a
  successful reply. `reason=fenced`: the worker no longer owns the run (it was
  cancelled or interrupted, or its lease or deadline passed).
  `reason=session_changed`: the session left Ready. `reason=input_changed`: the
  finding (or the session, for a Steps answer) changed during the call. The
  engine also gives this reason when the requester lost access, an AI setting
  was switched off or a line profiling run started.
  `reason=settled`: the attempt already had an outcome.
- The engine still counts the tokens, except for a `fenced` reply whose run or
  attempt row is missing or belongs to another worker. This occurs when someone
  deletes the session during the call, or edits the journal rows by hand. Such a
  row has `tokens=` and is the only record of them. The engine does not charge
  them, because without the attempt row nothing stops a second charge after a
  lost COMMIT acknowledgement. A few rows after cancels and edits are normal. A
  steady stream means that workers lose their lease during a call (check the
  worker load and the AI request timeout).
- A charge that does not add up: run the reconciliation below.

### Reconciling the charge

Three numbers describe the AI tokens of one session. The first is its
`ai_tokens_spent`, and the second is the `tokens_reported` of its runs. The third
is the increments that the counter logged as possibly dropped (`optimus ai spend`,
each with `amount=`). A failed counter
statement drops the increment from that transaction.

For each session that has a run, the query lists the counter, the journal total
and the candidate dropped amounts. It also lists
`other_sources = spent + dropped_increments - journal_tokens`. These figures help
you to find problems. They do not prove a lost or duplicate charge. Before you
interpret the difference, confirm the candidate amounts against the settlement
outcomes.

All current AI calls go through the journal. Thus `other_sources` can include
tokens from an earlier release that did not use the journal.

```sql
-- reconcile (MariaDB)
SELECT s.name AS session, COALESCE(s.ai_tokens_spent, 0) AS spent, j.tokens AS journal_tokens,
       COALESCE(d.amount, 0) AS dropped_increments,
       COALESCE(s.ai_tokens_spent, 0) + COALESCE(d.amount, 0) - j.tokens AS other_sources
FROM `tabOptimus Session` s
JOIN (SELECT session_name, SUM(tokens_reported) AS tokens
      FROM `tabOptimus AI Refresh Run` GROUP BY session_name) j ON j.session_name = s.name
LEFT JOIN (SELECT reference_name,
                  SUM(CAST(REGEXP_SUBSTR(REGEXP_SUBSTR(error, 'amount=[0-9]+'), '[0-9]+') AS UNSIGNED)) AS amount
           FROM `tabError Log` WHERE method = 'optimus ai spend' AND reference_doctype = 'Optimus Session'
             AND error LIKE '%savepoint_rollback=done%'
           GROUP BY reference_name) d ON d.reference_name = s.name
ORDER BY other_sources;
```

```sql
-- reconcile (PostgreSQL)
SELECT s.name AS session, COALESCE(s.ai_tokens_spent, 0) AS spent, j.tokens AS journal_tokens,
       COALESCE(d.amount, 0) AS dropped_increments,
       COALESCE(s.ai_tokens_spent, 0) + COALESCE(d.amount, 0) - j.tokens AS other_sources
FROM "tabOptimus Session" s
JOIN (SELECT session_name, SUM(tokens_reported) AS tokens
      FROM "tabOptimus AI Refresh Run" GROUP BY session_name) j ON j.session_name = s.name
LEFT JOIN (SELECT reference_name,
                  SUM(CAST(substring(error from 'amount=([0-9]+)') AS bigint)) AS amount
           FROM "tabError Log" WHERE method = 'optimus ai spend' AND reference_doctype = 'Optimus Session'
             AND error LIKE '%savepoint_rollback=done%'
           GROUP BY reference_name) d ON d.reference_name = s.name
ORDER BY other_sources;
```

The query takes only `savepoint_rollback=done` rows as candidates. That counter
statement rolled back to its savepoint, but the outer transaction can later
have rolled back and then succeeded on a retry. Compare the same session, run,
attempt and time window with `optimus ai refresh result storage`. Look especially
for `outcome=committed on try N`. Also compare the final Attempt row.

For example, a failed 10-token increment, then a successful settlement retry, can
leave a `done` row, although the session was charged once. Exclude that candidate
amount when you compute the difference again. Do not increment the counter only
because the query listed it.

A `savepoint_rollback=failed` row means that the rollback to the savepoint failed.
The engine can retry the outer write, but the tokens are charged only if a
later write commits its increment. All retries can fail. For an `unknown` outcome,
check the journal and the provider usage before you adjust anything by hand.

After you verify the candidate amounts, read `other_sources`:

- **Negative** means that the session counter holds fewer tokens than the journal
  reported, and no `optimus ai spend` row explains it. Settlement saves the
  counter, the attempt and the run in one transaction, so a failed settlement does
  not cause this. Look for a pruned spend row (below). Also look for a reply with a
  count above 2147483647, and for an overwrite of `ai_tokens_spent` by hand. The
  counter ignores such a large count, and the engine logs an `optimus ai refresh item` row with
  `outcome` `clamped`.
- **Zero** means that the verified figures balance. It does not exclude errors
  that cancel each other.
- **Above zero** can be tokens from an earlier release or a double count. Remove
  the stale candidates first, then investigate. The raw query alone proves neither.

By default, Frappe prunes the Error Log after 14 days
(`default_log_clearing_doctypes`). That removes the spend rows, the two signal
rows and the job-timeout `optimus ai refresh result storage` row. When a timeout
cuts the outcome write before its commit, that row can be the only record of the
known tokens of the reply. Optimus does not prune the journal by age. Reconcile
within 14 days, or raise the Error Log retention in Log Settings.

The journal also checks itself. The query below compares runs that have attempt
rows. It returns a run when its `tokens_reported` differs from the sum of its
attempts. Its inner join does not find a nonzero run total with no attempt rows
left. Check such a run separately if someone edited or partly deleted the journal.

```sql
-- self-check (MariaDB)
SELECT r.name AS run, r.tokens_reported, a.tokens AS attempts_tokens
FROM `tabOptimus AI Refresh Run` r
JOIN (SELECT run_id, SUM(tokens_reported) AS tokens FROM `tabOptimus AI Refresh Attempt` GROUP BY run_id) a
  ON a.run_id = r.name
WHERE a.tokens <> r.tokens_reported;
```

### Repair, rollback and the settings

- **Repair.** `bench --site <site> execute optimus.patches.v0_12_0.initialize_ai_refresh_store.execute`
  seeds the admission mutex row if it is missing. On Postgres it also creates each
  missing journal index. It is idempotent, and install, upgrade and each
  `bench migrate` also run it. It cannot create the tables: use `bench migrate`
  for that.
- **Rollback.** A release without the journal makes Frappe delete its DocType
  records (`remove_orphan_doctypes`), and `bench trim-database` then drops their
  tables. Do not run `trim-database` during a rollback that you can undo. It drops
  the uncertain attempts that stop an unknown provider call from a second send.
- **Settings.** `bench set-config` stores a string unless you give it `-p`. The
  engine accepts a string of digits as its number, but set numbers with
  `bench --site <site> set-config -p <key> <value>`. An out-of-range or
  non-numeric value makes an admission fail with an error that names the setting.

A site can have run the earlier draft that used a nullable Long Int for
`ai_steps_tokens`. Then follow the draft-site upgrade note in CHANGELOG 0.12.70
before you migrate. That upgrade changes the column to Int and can rebuild the
Session table.

## Data retention

Optimus does not prune the journal by age. A Run and its Attempts stay after the
run ends.

When you delete a session, Optimus deletes its Runs and Attempts in the same
transaction. The retention janitor deletes old Ready and Failed sessions in the
same way, unless the retention period is zero.

Each Run holds `requested_by`, and a cancelled one holds `cancelled_by`. These are
user ids, usually email addresses. They stay as long as the session exists. The
rows hold no prompts, answers or credentials, only identities, hashes, states and
counts.

Do not prune uncertain attempts while their session exists. That would remove the
protection against a second send of an unknown call.

## API compatibility and report recovery

`refill_ai_suggestions(session_uuid)` accepts a request with only the session. It
returns `queued`, `already_running`, `refused` or `unknown`, with SQL progress or a
fixed explanation. It does not return finished inline work.

`regenerate_all`
explicitly includes the current answers. `resume_from` names a stopped run.
`retry_uncertain` is explicit consent to possible duplicate provider charges. A
resume keeps the original selection time and cap.

`ai_refresh_status` needs read permission on the session and returns counts,
states and usage. Only a person who can update the session receives a new
selection plan. `cancel_ai_refresh` needs the action gate and binds its run
identity to that session. Status reads and cancellation have no rate limit and do
not need Redis. A manual request is limited to 60 per minute per user. Permission
checks always come before queue or provider activity.

A failed status read is unknown, never proof of completion. The Desk form holds
Save until it knows the state, reads again with backoff and rejects late
responses. Idle forms stop the reads. They start again on the committed
refresh-admission event, on an explicit refresh or when the tab becomes visible.
Hidden tabs delay status reads until they are visible.

The form releases only the Save hold that it took. A completion does not reload
over unsaved edits. Save or discard those edits before you reload to see new
results. The server can reject a save from an old form after background changes.

Optimus builds the report HTML outside SQL locks. After a check of the current
session and worker, one commit writes the changes. These are the new private
File, the report reference, the PDF-reference invalidation and the pending-render
flags. The previous
attachment survives a failed or stale replacement. Old File records stay for
normal retention.

Regenerate Reports can repair a pending report without new AI calls. Retry
Analyze atomically fences optional workers before it resets a Failed session to
Stopping. The engine can still account for late AI usage, but it does not save a
stale answer.

## Line profiling delivery

A stop or a retry of line profiling queues analysis on `long`. The response
reports `Analyzing` and `ran_inline: false`. A disabled scheduler never selects
inline compute.

A new analysis needs a worker that listens on `long`. A missing or unknown worker
availability refuses admission. A stopped Recording run then becomes Failed with
no attempt spent, and keeps its captured input for a retry. Optimus keeps the
current Failed diagnostics and the exhausted retry limits.

A batch retry accepts at most five runs. Each retry in a batch uses the
single-run retry limit of the user. A rate-limit refusal stops the batch. A
click attaches to a live generation and does not restart it. The analysis
retry endpoint cannot retry Completed or Recording runs.

The SQL child state stores each generation, requester, claim, dispatch intent and
lease. Parent saves and direct child saves cannot forge, reset or erase that
internal state.

A captured run has at most four admitted attempts, and the first is one of
them. A queued generation expires after 30 minutes. A claimed job has a
25-minute worker timeout and a 27-minute SQL lease. Queue redelivery has a limit
of once each 30 seconds and never repeats a claimed generation. After failure or
expiry, use explicit Retry. After the attempt limit, record a new pass.

Missing capture metadata is a failure, not a successful empty analysis. Valid
picks with no calls still give diagnostics for the functions that did not run. A
failed analysis keeps the available Redis input for an explicit retry. Missing or
expired input needs a new capture.

The findings commit first, together with a pending-report mark, under the current
generation. The run stays Analyzing until the report is attached, and then it
becomes Ready. A render failure leaves those findings Ready and keeps the report
pending. If the worker stops after the commit, recovery sets the run to Ready
when the 10-minute report lease expires. Regenerate Reports repairs that report
and does not repeat the analysis.

Optimus adopts an old queued delivery only while its row is Analyzing and has no
new generation. Replace old workers during deployment. A process that already
runs does not get the new ownership checks.

Line profiling admission limits PostgreSQL row waits and refuses a busy request,
and it does not retry that wait. Dispatch and expiry scans use NOWAIT and leave a
busy row for the next pass. Most refused requests do not change the session
timestamp. An attached request changes it only when it sends a pending dispatch
intent that is due. A `no_worker` or `queue_unavailable` refusal that marks a
run Failed changes it.

After an ordinary error on the result commit, the worker reads back its exact
generation and token before it reports a failure. It never computes a committed
result again. A successful completion queues missing-only automatic AI as the
session owner. A hard timeout leaves the saved results and the pending report
state for recovery, and does not queue another AI run.

## Validation and remaining acceptance

Automated tests cover duplicate delivery, stale workers and cancellation during
HTTP. They cover input and permission changes, durable send intent, settlement
retries and lost commit acknowledgement. They also cover unknown outcomes,
failure limits, queue loss, resume limits and secret-safe interrupts.

AI Quality runs real transaction checks on three databases: MariaDB 10.6,
MariaDB 11.8 (snapshot isolation on) and PostgreSQL 16. The tables are disposable
and test-owned. The adapter shapes them like a Frappe site. It builds the tables
with the DDL rules of Frappe (indexes, unique columns, defaults). It raises errors
the way `frappe.db.sql` and `Document.insert` do. It also runs the real session
counters.

The checks include regression probes for the deadlocks and 1020 conflicts above,
on each leg. They also run the reconciliation query of this page as written. The
Postgres role must be a superuser (CI's `POSTGRES_USER` is), because one test
sets `deadlock_timeout`. These checks do not replace Frappe document-hook tests or
end-user acceptance tests.

### CI triage

In the failed `sql-journal` matrix leg of AI Quality, read the complete pytest
result summary (`-rA`). Then read the **Show database service logs on failure**
step. Each leg starts only its own database.

A connection or health-check failure points to the service. An assertion failure
names the transaction scenario to reproduce with `OPTIMUS_TEST_SQL` and
`OPTIMUS_TEST_SQL_SNAPSHOT`, set as that leg sets them. If the service cannot
start before the steps run, use the **Initialize containers** log of the job.
Reproduce only against a disposable database with the fixed test credentials. The
SQL adapter does not read the database configuration of a site.

The scheduler recovers delivery intents, and Regenerate Reports repairs pending
attachments. The section "Data retention" describes journal retention. Final model
evaluations and end-user and deployment acceptance on both databases are still
release requirements. These unit tests do not give those results.

## Capture admission, bounded inputs and retention

Optimus resolves picks and source snapshots before the SQL locks. Admission
atomically reserves the capture flag of the caller with the complete input. The
hidden recording user is immutable. Stops and recovery act for that user and
compare the current Redis generation. Thus an old request cannot stop a newer
capture. Legacy rows without this user use the recording user of the parent.

Force Stop has a rate limit and processes at most 100 owned Recording rows per
call. Check the state that is left, then repeat the call. Force Stop keeps the
input, because a retry can claim a fenced row.

A capture accepts at most 100 picks, 16 MiB of serialized source and input,
100,000 source lines, 10,000 sample batches and 250,000 sample records. Each
source file has a separate limit of 4 MiB. One atomic Redis script appends each
sample batch and keeps a byte counter. An overflow or an evicted list becomes an
explicit incomplete-input failure.

New input keys expire after 24 hours. The active flag expires 10 minutes after the
last profiled request. The janitor expires a Recording run two hours after it
started. A failed analysis can retry only while valid input remains.

Legacy keys
can have no TTL. Replace all workers on deployment. Old and new sample writers
together cannot give complete accounting, so you need a new pass.

A deleted Session loses its private AI journal in the same SQL transaction, and a
failed deletion restores that history. Late workers cannot save into the deleted
parent. Exact capture cleanup follows the commit and logs counts if Redis fails.
Optimus never prunes uncertain attempts from a Session that survives. A restore of
a deleted profile record does not resume deleted refresh jobs. Document saves
reject changes to the token and count fields that the workers maintain, also a
stale form overwrite.

The [security policy](https://github.com/aerele/optimus/blob/main/SECURITY.md)
covers JSON-only persisted snapshots, source and Server Script permissions,
provider URL limits, default-off raw-value consent and the accepted
direct-download limitation. The migration adds the recording user field and the
consent field, enables Settings history and prints endpoint-policy guidance
without decryption of credentials.

Make a backup before deployment, migrate, then replace the web, worker and
scheduler processes together through normal operations. The migration does not
repair historical snapshots, Versions or missing capture input. Record again
where validation rejects old or corrupt input.

Completion status is different from prompt age. You can retry a new missing or
unknown stop reason only with a manual Refresh, like an incomplete response.
Optimus keeps blocked responses and answers over the local validation limits by
default, and the replacement checkbox explicitly includes them. A successful
legacy answer without the new status metadata stays current. Refresh generates a
fresh answer. It does not yet use a kept partial response to continue.

A local check marks saved suggestions that add, move or change raw SQL as
outdated, even at prompt version 4. A manual Refresh selects these answers and
keeps the other current answers. Automatic missing-only runs do not retry them.
Regenerated reports label them “Frappe API update needed” and do not show the
code. The stored answer and the token usage stay as they are. This check never
calls the provider.

The same local check also finds unbounded writes that it can reconstruct. It finds
ignored, new or changed permission checks. It also finds lost literal query bounds
or order in a paired SQL-to-ORM diff. These answers show “Safety review needed” and only a
manual Refresh can select them. Partial N+1 improvements get an advisory and stay
current. The check keeps the original answer and usage, and never calls a
provider.

See [the Frappe safety checks](AI-FIXING.md#visible-frappe-safety-checks-v01280)
for the supported shapes and limits.

## Upgrade to 0.12.82

Run `bench migrate` before you restart the web and queue workers. Two new nullable
fields are additive: Attempt `send_certainty` and Session `auto_notes_sha256`.
Optimus keeps the current history. It treats a failed timeout or transport attempt
without certainty as unknown. It stores a new unknown send as `uncertain`, which
earlier pre-release workers already block.

Do not run old pre-release workers beside new workers. They cannot apply the
legacy-failure rule or the automatic consent and provenance rules. Stop the old
workers before the upgrade, and restart all processes together after the
migration.

The upgrade removes the generic Session create permission from Optimus User. A
site with a Custom DocPerm that grants create must remove that customization
separately. The managed creation guard also refuses it.

`ai_auto_suggest` controls all automatic provider work. Its finding and Steps
section settings select the work independently. Automatic Steps need the managed
hash that Optimus records after it saves a new captured Steps note. Each external
Session save revokes that provenance, even if the note text is unchanged. Retry
Analyze revokes it unless it generates a new captured note. Automatic runs keep
earlier humanized notes and user edits, and a manual refresh can replace them.

The send and save transactions check the current SQL consent again. A setting
change can occur at the same time as the send check. Then at most one call per
active run is already admitted. Its result is discarded when the save check fails,
and the reported tokens stay recorded.

Send certainty has three values: `not_sent`, `known_response` and `sent_unknown`.
The provider can already have billed a read timeout, a broken read or HTTP
502/504/520–524. Such a call becomes `uncertain` and counts once toward the
three-failure breaker. An interrupt alone does not increment the breaker.

Automatic follow-ups block unknown targets, even when their input hash changed. A
manual refresh uses input hashes. To retry an unknown call, you must select the
explicit duplicate-charge checkbox. The form reads the same limited history rule
as the worker. Its session count is historical, not a claim about the current
prompt selection.

A failure of the report render marks the analysis Failed, and Retry Analyze
recovers it. Optimus manages the generated files and keeps them private. See
SECURITY.md for the sharing contract and the late physical-deletion rollback
limitation of the framework.
