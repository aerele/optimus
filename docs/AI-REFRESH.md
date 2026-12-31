# Background AI refresh engine

Refresh AI suggestions queues optional work after the profiling result has
been saved. Analyze-time AI also starts only after the session is Ready. A
provider timeout, queue outage, cancellation or failed report replacement does
not roll back the saved profile. Regenerate Reports renders saved results
without contacting a provider.

The Desk form shows progress, cancellation, reported usage and uncertainty.
Manual refresh selects missing, incomplete and outdated suggestions by default. Cut-off answers stay eligible for a later manual retry, but never repeat within the same run or during an automatic missing-only refresh. The
confirmation shows the selected count and how many are incomplete; replacing current suggestions requires
an explicit checkbox. Refresh and an active line profiling pass exclude one another.
Auto-armed line profiling therefore takes precedence over automatic AI, with an
admission notice on the session. Normal line profiling completion attempts automatic missing-only AI admission after saving results and report work; manual Refresh AI remains available.

This is part of a staged integration. Recording/provider/source/privacy
hardening is included in this stack; final deployment and model acceptance
remain required before release.

## Durable state and duplicate delivery

Three private SQL DocTypes store the site admission mutex, refresh runs and
provider attempts. They grant no ordinary Desk/REST permissions. Records hold
identities, input hashes, fixed states and counts, never prompts, provider
responses or credentials. An active session reservation is unique; terminal
runs release it.

Shared transaction, SQL conflict, HTTP wait and interrupt rules live in
`optimus/sql_work.py`. Public progress and selection summaries live in
`optimus/ai_refresh_view.py`; the queued entry point remains
`optimus.ai_jobs.run_ai_refresh_slice` for existing deliveries.

Every journal transition starts a fresh transaction and its first data read locks
the session row (Postgres HTTP paths read and set the lock timeout first, below).
The caller passes the run's session name, read earlier in its own
transaction, so no plain read comes before that lock. Then the transition locks
the run and the attempt, in that order. The other reads come after the locks,
except that an admission's takeover reads the active run first and then locks it
by key (safe: every writer of that run locks the session row first, which the
admission holds).
On MariaDB 11.8, `innodb_snapshot_isolation` is on by default. With it, a lock
taken after a read view has opened fails with error 1020 ("Record has changed
since last read") when another transaction changed that row in between.
Because the locks come first, that cannot happen here. Each transition names
its session, and a run of another session is treated as missing.

Admission avoids range locks on journal runs, and beginning an attempt inserts
without a locking read of its missing key. Other locking reads by key can still
take a gap lock on MariaDB when a journal row is missing. The worker's recheck reads
the session's line profiling rows with a `FOR UPDATE` by filter. On MariaDB that locks
a range of that child table's parent index, so another session's line profiling
insert can wait until this short transaction ends.

Admission locks the session row first. When another writer holds that row for
a whole lock wait timeout, the admission answers `busy` instead of trying again.
Both user refresh (`scope` all) and analyze-time (`fixes_missing`) admissions then
take the site mutex, with NOWAIT. When another admission holds the mutex, the answer is a
`busy` refusal at once, never a wait or an error. An admission that waits on its
own session therefore never holds the mutex. The shared site capacity
count is a plain read after those locks. It counts live runs only: a run whose
lease or deadline has passed can no longer claim a slice or begin a call, so it
holds no slot. Both admission scopes serialize on the
mutex, and each accepted admission updates the mutex row. An older PostgreSQL REPEATABLE READ
snapshot then fails on that row (40001) and is retried, so the caps stay exact
on both databases. Admission takes no lock on a range of runs: such next-key
locks deadlocked other sessions' workers. The unique reservation decides
`already_running`: an insert that hits it is refused, even when the admission's
snapshot could not see the other run.

A new attempt is an INSERT on its unique key, with no read of that key first.
A locking read of a missing key takes a gap lock on MariaDB, and two runs
beginning at once then deadlocked. A duplicate key means the item was already
attempted in this run, so no second call is sent.

SQL conflicts are retried as whole short transactions, at most three in all,
with a short delay. These are deadlocks, lock waits, snapshot conflicts and
serialization failures, raw or as Frappe wraps them. On MariaDB that means
1213, 1205 and 1020, and Frappe's `QueryDeadlockError` and
`QueryTimeoutError`. On Postgres it means 40001, 40P01 and 55P03. A Postgres
statement timeout (57014) is not retried. A retry never sends HTTP.

A lock wait timeout (MariaDB 1205, Postgres 55P03) is not retried by an
admission, which is an HTTP request. It answers `busy`, so the request waits
for one lock wait at most. Keep the database wait below the web server's request
timeout; the engine does not configure that server. On MariaDB
that is the server's `innodb_lock_wait_timeout`; the engine sets nothing there,
because a session-level setting would outlive the transaction on the pooled
connection. Postgres has no limit unless `lock_timeout` is set, and Frappe sets
none, so the admission's transaction waits at most 30 seconds
(`HTTP_LOCK_WAIT_SECONDS` in `optimus/ai_jobs.py`): its first statement reads
the current limit (`SHOW lock_timeout`), and when there is none, or a longer
one, it sets 30 seconds for itself (`SET LOCAL lock_timeout`, which ends with
the transaction); a stricter setting of the role, the database or the server
is kept. Neither statement takes a snapshot. Deadlocks, 1020 and serialization failures are still retried
there. Cancellation is an HTTP path too, with the same bound; a busy
cancellation answers `busy`. The dispatch an admission makes after its commit
takes the session row with NOWAIT, since the admission already waited, so one
click waits one timeout at most. A busy dispatch leaves the committed intent
pending, and the response still says `queued`. Worker transitions and settlement do retry a lock wait
timeout. One such operation can wait up to three timeouts. A settlement that
gives up and then writes its failed outcome is two operations, so it can wait
up to six.

The worker commits a Calling attempt before contacting a provider, then
releases journal/session locks during HTTP. The answer, the attempt outcome and
the run counters commit in one short transaction. That transaction also adds
the reported tokens to the session's `ai_tokens_spent` through #72's counter.
That counter is log-and-continue. If its own statement fails, only the
increment is rolled back and logged (`optimus ai spend`), and the outcome
commits without it. The run's `tokens_reported` always keeps the count, so it
is the source for reconciling the session total.

The refresh count (`ai_refresh_count`) is counted once per accepted user
refresh, when the admission inserts its reservation, through #72's counter
(savepoint, log and continue: a failed increment is logged as
`optimus ai refresh count` and the admission still commits). A resume is a
click and counts once more. A refused admission (`busy`, a cap, `already_running`,
a session that is not Ready, an unresumable or exhausted resume, or a Refresh
running beside it) counts nothing, and so does an analyze-time `fixes_missing`
run, which is no click. No ending of a run counts anything, whatever it had
answered: not complete, stopped, cancelled, interrupted, abandoned, idle or
disabled.

Settlement uses the shared `sql_work` transaction discipline. The first try commits
whatever the worker's transaction holds, so no read view from before the call
remains. A conflict, including a whole-transaction rollback, is rolled back and
the write tried again, three tries in all. The attempt's `settled` bit makes a
repeated write a no-op, so neither the provider call nor the usage increment
repeats. Settlement also retries a lock wait timeout and a Postgres
serialization failure. Only this write takes
locking reads, and its `settled` bit makes a retry safe. After any other
failure, the `settled` bit is read again in a fresh query. When it is set, the
outcome is saved even though the COMMIT reported an error. When it cannot be
read, the outcome is logged as unknown: its tokens may well be recorded, as #72
says. When the first write did not commit, a second write records the outcome
with the known tokens and without the answer: an answer that could not be saved
becomes a failure, and any other outcome (a failure, a skip, an uncertain call)
is written again as it was, with its kind, so an uncertain call stays uncertain
and a fatal kind still stops the run. Every row is
written once both writes have ended, and each carries an `outcome=`. That
includes the counter's own rows and each write's failure, with `tries` and
`tokens`. When the second write recorded the tokens, the first write's rows say
`recorded by fallback`. A reconciler reading the Error Log therefore never adds
those tokens twice. When both writes fail, the error reaches the worker
cleanup, which makes the attempt uncertain; its last row carries `tokens=` and
`outcome=` too. When the RQ job timeout fires during the writes, before an
outcome is saved, one `optimus ai refresh result storage` row carries `tokens=`
and `outcome=unknown: the job timed out during the outcome write; the attempt
is now uncertain`, and the timeout still stops the job.

RQ delivery is asynchronous, after commit, through Frappe's original enqueue
function. Each run/slice has a deterministic job ID; SQL claim is the execution
fence even if delivery is duplicated. A committed dispatch intent survives
Redis failure and remains pending until a worker claims it. The session's next
click sends it again, best effort: a click that attaches to a queued run whose
intent is still pending takes the session row with NOWAIT and enqueues it, and
neither a busy row nor an enqueue failure changes the click's answer. The sweep
does the same for every session. Either sends a slice at most once per 30
seconds; a continuation is dispatched at once, however soon its slice yields.
There is no inline fallback.

## Failure, cancellation and recovery

Runs move through queued/running to complete, stopped, cancelled or interrupted.
The worker rechecks the requester, session readiness, line profiling activity and
input signature before sending and before saving. A changed or deleted input
cannot receive a stale answer. A fix answer is guarded by the finding's own
fingerprint and the Finding row lock, so an unrelated save of the session
during the call (a Desk edit, a counter, a line profiling save) does not discard it;
the Steps answer rewrites the session's notes, so any save of the session since
it was prepared makes it stale. Reported usage from a late answer is still
accounted once, even when cancellation prevents saving the answer.

Recovery marks a lost worker's Calling attempt uncertain. Expired leases and total
deadlines fence results immediately, and a queued run past its lease or deadline
is dead too: a late queue delivery cannot claim it, so it cannot be revived
beside a path that treated it as dead. Recovery does not need the scheduler: the
session's next admission takes over a run whose lease or deadline has passed.
In the same transaction it ends that run as interrupted, makes its open call
uncertain and admits the new run. Progress already shows such a run as
interrupted (`stalled`). The recovery sweep does the same for every session and
redelivers lost dispatches, but it only speeds recovery up. Each row is its own
transaction and takes its session row with NOWAIT, so a row a dead transaction
holds is skipped (`busy`), and one failing row never stops the others. A run
whose journal rows are inconsistent is released by a cancel, the sweep or a
takeover instead of holding its session: its open call counts as uncertain with
unknown usage, and one Error Log row names it. Cancellation names its session;
another session's run is refused (`not_running`) and nothing changes. An
unknown outcome is never automatically retried.
Later known usage can reconcile the attempt. A new run skips an uncertain
attempt with the same input unless the caller explicitly requests retry of
uncertain work, which may incur another provider charge.

Explicit resumes preserve the original selection time, cap and included
sections. The cap is cumulative over the resume chain: the fix attempts of the
run and of every run it resumed count against it, so a resume continues the
same refresh and does not grant the cap again. Saved Steps are carried forward
without another call or usage increment; an unfinished report remains marked
for regeneration. There are at
most three resumes in a chain, and a prior run can be
resumed only once. A deliberate new refresh is a new request, subject to
permission, rate and admission controls. There is no automatic
provider retry after transport failure; the existing bounded parameter-repair
and guardrail re-ask behavior still applies inside a call.

The failure rules are #72's. An authentication, endpoint-not-found, quota or
configuration error (`ai_fix.AI_FATAL_KINDS`) stops the run at once, because
the next call would fail the same way until the operator acts. Any other
failure, a rate limit included, counts toward three in a row, which also stop
it; a success resets that streak. A prompt that does not fit the model's
context window (`context`) or that the provider refuses (`refused`) is recorded
under its own kind and never feeds the streak: it says nothing about the next
finding's prompt. A finding refused before any request (`not_eligible`, from
`ai_fix.AI_SKIP_KINDS`) is skipped, not failed. The engine keeps no list of
its own: it reads those two. Three slices in a row that could not begin any
item stop the run with `no_progress`. A provider switched off mid-run stops it
with `disabled`. Known reported tokens are kept for unusable
responses or failed local writes. Missing or contradictory usage is explicitly
incomplete, including reported zero versus an absent report. A refusal before
any request is a known zero, proven by the call count: the engine counts every
call it begins, and a failure without that proof is unknown usage. A cache
count Anthropic reports as null is not a missing one. Usage is
informational; Optimus has no prepaid token wallet and cannot reconcile an
unknown provider bill without a later known response.

Cancellation and polling read/write SQL without Redis. Attaching to an existing
refresh still works when the provider is disabled or worker discovery is down.
New admissions require a listening worker. Worker interrupts remain interrupts
after cleanup; logs use the shared scrubbed AI logging path. If SQL is entirely
unavailable, the committed Calling intent remains for later recovery.

## One path at a time

The manual API and analyze-time enrichment both admit work into the SQL journal.
There is no synchronous provider path or Redis refresh flag. An existing live
reservation attaches without a second refresh count. An expired reservation is
recovered by the next admission or the scheduler; its unknown call is never
repeated automatically.

AI and line profiling serialize through the Session row. Both admissions change the
parent, including automatic AI with no refresh-count increment, so PostgreSQL
rejects an older snapshot before it can miss an opposing admission. Both AI scopes
also lock the site capacity row with NOWAIT after their Session. Line profiling does not
hold the site mutex while waiting for a session.

## Selection, grounding and the Error Log

The run keeps the selection's `gated` and `excluded` counts
(`AiSelection.gated` and `.excluded`), taken once at admission. Progress returns
them and the form's AI refresh banner shows each one that is not zero. A background fix prompt gets the same
grounding as the report analysis: the line profiling hottest-line index and the
Slow Query index evidence. Both are built once per slice, not once per finding;
a failure of either is logged once with the session and the slice goes on
without it.

Every Error Log row the engine writes has a title that starts with
`optimus ai refresh` and carries `docname` (the session), `run_id` and `attempt`
where known. A failed recovery candidate read has no session or run yet, so its
row has neither `docname` nor `run_id`. Search the Error Log for `optimus ai`.

| Title | When |
| --- | --- |
| `optimus ai refresh admission followup` | Admission committed; a notification, dispatch or public status view failed. The SQL reservation remains authoritative. Poll status before retrying. |
| `optimus ai refresh prepare` | One item could not be prepared. It is recorded as skipped/not_sent with zero tokens; later items continue. |
| `optimus ai refresh worker` | A slice failed. Carries `tokens` and `outcome` when the outcome write gave up. |
| `optimus ai refresh cleanup` | The cleanup of a failed slice failed, so its call stays for recovery. |
| `optimus ai refresh item` | One item's provider call failed, or its reported token count exceeds 2147483647 (`outcome=clamped`, with `tokens`). Carries `attempt` and `item` (`fix` or `steps`); failures also carry `kind`. |
| `optimus ai refresh result storage` | An answer or outcome write failed; the settlement rows carry `tries`, `tokens` and `outcome`. |
| `optimus ai refresh enqueue` | A slice could not be handed to RQ; the intent stays pending. |
| `optimus ai refresh worker availability` | Redis could not say whether a worker listens; new admissions are refused. |
| `optimus ai refresh recovery` | A recovery row or candidate read failed; a candidate-read failure has no `docname` or `run_id`. |
| `optimus ai refresh release` | A run with an inconsistent journal row was force-released (takeover, cancel or sweep). |
| `optimus ai refresh selection` | The gated and excluded counts could not be taken; the run started with zero. |
| `optimus ai refresh evidence` | The Slow Query evidence could not be read; the prompts went without index advice. |
| `optimus ai refresh discarded` | A release-blocking signal: a paid answer was not saved because its attempt is stale or fenced. |
| `optimus ai refresh duplicate blocked` | A release-blocking signal: the journal stopped a second send or a second delivery. |
| `optimus ai refresh uncertain` | A call's outcome is unknown: the job timeout cut it, or a takeover, the sweep, a cancel or the worker cleanup found it still Calling. Carries `attempt` and `reason`. It is never sent again automatically and its usage may be missing. |
| `optimus ai refresh report` | Report replacement failed after answers committed. The previous report stays attached; use Regenerate Reports after the refresh stops. |
| `optimus ai refresh ended` | A run ended `interrupted` (`reason` `lease_expired`, `deadline` or `worker_interrupted`) or stopped for `no_progress`, `history_limit`, `disabled`, `phase2` or `permission`. Carries `state` and `reason`. |

What state each title leaves the run in, and what to do, is in "Operating the
engine".

The session counters keep #72's `optimus ai spend` and `optimus ai refresh count`,
and a line profiling index failure keeps `optimus ai line profiling context`.

## Configuration and deployment

Normal Frappe migration installs the journal schema, line profiling queue fields and
admission mutex. Fresh installation and every migration seed the same mutex. A post-model-sync
patch gives previously saved Settings a manual refresh cap of 20 when the
field was absent; an explicitly saved zero remains unlimited (except in Subscription (local CLI)
mode, where every cap is clamped to 10, see below). Deploy code and
schema before routing traffic to new callers. Restart web, workers and the
scheduler together through the normal deployment process.
Do not route work to a worker running older code. A missing journal is an error,
never permission to run without concurrency controls. A missing mutex row
fails a user refresh closed: admission raises `JournalUnavailable`, because the
caps need the mutex. The error names the repair, which seeds the row again:
`bench --site <site> execute optimus.patches.v0_12_0.initialize_ai_refresh_store.execute`.
The seed is idempotent. Analyze-time runs need only the session lock and the
unique reservation.

On Postgres, Frappe names an index after its column alone, and index names are
unique per schema. The Run and Attempt tables both index `session_name`, so the
second table to be created used to get no index. The same patch (run by install,
upgrade and every migrate) creates any journal index that is missing, under the
name `<table>_<column>_index`, and leaves the table that already has one alone.
MariaDB names indexes per table and is not touched.

| Site configuration | Default | Accepted values |
| --- | --- | --- |
| `optimus_ai_queue` | `long` | Lowercase queue name, 1 to 40 letters/digits/underscores/hyphens, starting with a letter |
| `optimus_ai_slice_seconds` | 120 | Integer, 30 to 1800 |
| `optimus_ai_refresh_max_seconds` | 3600 | Integer, 60 to 86400 |
| `optimus_ai_max_active_refreshes` | 2 | Integer, 1 to 1000 |

Every setting, the queue name included, is checked before admission, and
invalid configuration is rejected with the setting's name. A string of digits
counts as its number, which is what `bench set-config` stores without `-p`; set
the numbers with `bench --site <site> set-config -p <key> <value>`. A custom
queue needs a listening worker.
If a setting becomes invalid while a run is queued, the worker can fail before
claiming it. The run stays queued and repeated deliveries fail the same way;
it keeps its session reservation until its lease or deadline expires, and a
run also keeps its site capacity slot until then. Correct the named setting, then let the next click or recovery sweep
redeliver the pending slice. A queued lease lasts 1800 seconds unless the run's
deadline comes first.

Invalid configuration is rejected. A custom queue needs a listening worker.
Keep the scheduler enabled: minute recovery sweeps expire lost leases and
redeliver committed queue intents. The scheduler does not replace a worker.
Line profiling additionally requires a worker on `long`, even when AI uses a custom
queue. Disabling the scheduler or losing all workers delays recovery; it never
enables synchronous AI or line profiling analysis in a web request.

Optimus Settings exposes **Maximum findings per AI refresh** (20 by default; zero is
unlimited within the job deadline, except in Subscription (local CLI) mode, where it and every
larger value become 10) separately from **Max auto-suggested findings per session**.
Sensitivity profiles do not change the manual cap. **AI model context window (tokens)**
exposes the existing context-fit limit; zero selects the provider/model default.
Settings cache failures during the seed print a fixed recovery instruction to
clear the cache after restart.
Manual and analyze-time `fixes_missing` runs share the site-wide active-run cap.
Manual runs additionally have a per-requester cap of two; automatic runs do not
consume that manual allowance. Each run reserves its own session. The item cap applies even to Regenerate all, and across a resume
chain; zero means unlimited within the run deadline and bounded history limit.

In Subscription (local CLI) mode the run is spent on your own ChatGPT plan, so the shared
admission step (`ai_fix.bulk_batch_cap`, used by the manual refresh, Regenerate all and the
automatic run after analyze) clamps the cap to `SUBSCRIPTION_BULK_MAX_FINDINGS` (10): zero
and any larger **Maximum findings per AI refresh** or **Max auto-suggested findings per session**
value both become 10, and the refresh plan shows the clamped number. A run resumed from before
the upgrade keeps the cap it was stored with; the usage-limit reply still stops it as a fatal
`quota` error.

Slices run on the `optimus_ai_queue` queue, `long` by default, which analysis
shares. A run holds one worker until its slice yields; an in-flight call can
outlast the slice budget. The default site cap allows two runs across both scopes, so a site with one worker has its profiled-flow
analyses wait behind a slice. Give the queue a worker of its own
(`optimus_ai_queue`, with a worker started for it) on a site that refreshes
often. When the shared site cap is full, analyze-time AI is declined with an
operator notice; the completed profile remains Ready.

The default slice budget is 120 seconds. A slice processes at least one item
when its remaining total budget permits, then queues a continuation. Each call
uses the smaller of the configured AI timeout and the remaining run budget,
with a five-second reserve. A call is not started below `min(15, AI timeout)`.
RQ's timeout is slice budget plus AI timeout plus 300 seconds; the SQL running
lease uses a 180-second margin. Queued leases last 1800 seconds. Socket read
timeouts measure inactivity, so worker time limits remain necessary.
Keep web and worker hosts synchronized with NTP: leases and deadlines use their
wall clocks, and clock skew can fence a worker early or delay recovery.

## Operating the engine

The three journal DocTypes have no permissions, so they have no Desk list or
report, even for a System Manager. Read them from the console or with SQL. The
inspection queries below only read. `recover_pending`, `cancel_refresh`, the
repair command, `bench migrate`, `bench trim-database` and `bench set-config`
write state or configuration; the draft-upgrade UPDATE also writes data.
Table names are `tab` plus the DocType name. The SQL is MariaDB's
(backticks); on Postgres use double quotes. A run's `lease_until`, `deadline`
and the other `*_epoch` columns are seconds since the epoch.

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

Use the attempt epochs to locate the call in the provider's usage page;
`tokens_reported` is what the journal knows, not proof of the provider's full charge.

### What you see, and what to do

| You see | It means | What to do |
| --- | --- | --- |
| **Stuck**: a run is `queued` or `running` and `public_state` says `stalled`, or the query above shows `expired` | The worker died or lost its lease (`lease_until`), or the total `deadline` passed. The expired worker cannot save an answer; a late reply can still settle known usage. | Saved outcomes remain; check any uncertain call before retrying it. No cancellation is required for takeover. The session's next admission takes the run over and ends it as `interrupted` (`end_reason` `lease_expired` or `deadline`), its open call becomes `uncertain`. To clear sessions without a click, run `bench --site <site> execute optimus.ai_jobs.recover_pending`; it prints the counts `interrupted`, `dispatched`, `busy` and `failed`, and handles up to 100 runs per pass, so run it again until `interrupted` and `dispatched` are 0. No scheduler runs the sweep yet. |
| **Queued, never starts**: a run stays `queued` with `dispatch_pending` 1 | No worker claimed the slice: no worker listens on the queue (`optimus_ai_queue`), Redis is down, or invalid configuration stopped the worker before its claim. | Check worker logs for a named invalid setting and correct it; start a worker for that queue. The next click on the same run, or the sweep, sends the slice again, at most once per 30 seconds. See the `optimus ai refresh enqueue` row. |
| **Uncertain**: attempts with `state` `uncertain`, a run with `uncertain` above 0, or `end_reason` `uncertain` (the only items left were skipped because an uncertain attempt with the same input exists) | A call may have reached the provider and its outcome was never recorded. It is never repeated automatically; its usage is unknown. | Check the provider's usage page for the window. A new refresh skips the item while its input is unchanged. Only a deliberate retry of uncertain work (`retry_uncertain`) sends it again, and that can be billed twice. |
| **Cancelled**: `state` `cancelled`, `end_reason` `cancelled`, `cancelled_by` names the user | A user stopped it. A call already in flight is not interrupted: its known reported usage can still be settled once, and a successful answer is discarded (a `discarded` row, `reason=fenced`). | None. A cancelled run can be resumed once. |
| **Expired**: `state` `interrupted`, `end_reason` `lease_expired` or `deadline` | See Stuck. | A run ended this way can be resumed once. |
| **Incomplete usage**: `usage_incomplete` above 0 on the run, `usage_complete` 0 on an attempt | The provider's usage was missing, contradictory or unknown for that call, so the reported tokens may undercount. | Do not trust the run's token total for those attempts; compare with the provider's bill. |
| **Busy**: a click answers `{"status": "refused", "reason": "busy"}` | Another transaction holds the session row for a whole lock wait (the server's `innodb_lock_wait_timeout` on MariaDB; on Postgres 30 seconds at most, or a stricter `lock_timeout` setting), or another admission holds the site mutex. Nothing was started or counted. | Try again. If it stays busy, look for a long or dead transaction on that Optimus Session row (`SHOW PROCESSLIST` on MariaDB, `pg_stat_activity` on Postgres). |
| **Already running**: a click answers `{"status": "already_running", ...}` | The session has a live run; the answer carries its progress. | Nothing: the click attached to it. |
| **Refused**: `disabled`, `no_worker`, `queue_unavailable`, `not_ready`, `permission`, `phase2`, `site_cap`, `user_cap`, `not_resumable`, `already_resumed`, `retry_limit` | `disabled`: AI is off. `no_worker`: no worker listens on the queue. `queue_unavailable`: Redis could not say. `not_ready`: the session is not Ready. `permission`: the requester has no access to the session. `phase2`: a line profiling run is in progress. `site_cap`, `user_cap`: the site, or this requester, already has as many live user refreshes as the cap allows. A live run is `queued` or `running` with its lease and deadline not passed, so a dead worker holds its slot only until its lease or deadline expires. The last three refuse a resume. | Fix the cause named; none of them counts or bills. An error naming a site setting that is not a valid whole number raises instead of answering (see Configuration). |
| **Journal unavailable**: the error `AI refresh storage is not initialized` | The admission mutex row is missing (a rollback, or a failed install). A user refresh fails closed. | Run the repair command below. |
| **Inconsistent**: the error `Refresh journal ... is inconsistent` | A run's reservation or attempt row disagrees with the run. | Use the administrator cancellation command below: it releases the run, treats an open call as uncertain with unknown usage, and writes one `optimus ai refresh release` row. A takeover or the sweep does the same for an expired run. |

There is no cancel UI or public endpoint in this engine release. An administrator
with bench access can cancel a run with the command below. Substitute the Run
name, its exact Session name and the administrator's user id. `requested_by`
records who cancelled; it does not authenticate that person. This internal
function relies on the caller to authorize access, so only use it for a session
you are authorized to administer. The command writes and commits the cancellation.

```sh
bench --site <site> execute optimus.ai_jobs.cancel_refresh --kwargs '{"run_id":"<run id>","docname":"<session name>","requested_by":"<administrator user id>"}'
```

### Values you will find in the journal

| Column | Values |
| --- | --- |
| Run `state` | `queued`, `running`, then `complete`, `stopped`, `cancelled` or `interrupted`. Only `queued` and `running` reserve the session; an expired reservation can be taken over. |
| Run `end_reason` | `complete`; `uncertain` (nothing left but uncertain items); `breaker` (see `breaker_kind`); `deadline` (the total time was spent); `no_progress` (three slices in a row began no item); `disabled` (AI switched off mid-run); `not_ready`, `permission`, `phase2` (the session, the requester's access or a line profiling run changed); `history_limit` (more than 10000 attempts to weigh); `cancelled`; `lease_expired` and `deadline` (a run interrupted by a takeover or the sweep); `worker_interrupted` (the worker failed and its cleanup ended the run). |
| Run `breaker_kind` | The failure kind that stopped the run: `auth`, `quota`, `not_found` or `config` at once, or the kind of the third failure in a row (for example `rate_limited`, `timeout`, `server`, `transport`). `context` and `refused` never set it. |
| Run `cancelled_by` | The user id (normally the email) that cancelled; empty otherwise. |
| Attempt `state` | `calling`, then `succeeded`, `failed`, `skipped`, `uncertain` or `discarded`. `error_kind` is the failure kind (`not_eligible` or `deadline` for a skipped item). |

### Error Log title to state

| Title | The run is | What to do |
| --- | --- | --- |
| `optimus ai refresh worker` | `interrupted` with `end_reason` `worker_interrupted`, its open call `uncertain` (a failure before the claim leaves it `queued`; when the cleanup itself failed, see `cleanup`) | Read the row for the cause. The row's `tokens` and `outcome` say whether the call's usage is recorded. |
| `optimus ai refresh cleanup` | `queued` or `running`; cleanup failed, so an open call can remain Calling until recovery | After the lease or deadline expires, click Refresh or run the sweep: the takeover ends it. A click before expiry attaches to the run. |
| `optimus ai refresh item` | Going on; a fatal failure or third streak-counted failure stops it. A `clamped` row alone does not stop it. | Failures carry `kind`, `fatal` and `hint` (AI-FIXING section 6.5). For `outcome=clamped`, compare `tokens` with the journal: the session counter ignores a count above 2147483647, and the Steps display is capped at that bound. |
| `optimus ai refresh result storage` | Going on, or interrupted when both writes failed | Its `outcome` says: `committed on try N`, `committed: the error came after the COMMIT ...` or `recorded: ...` (the outcome and its tokens are saved; the write's error is still logged), `recorded by fallback` (the tokens are saved, the answer is not), `not committed after try N`, or `unknown` (the tokens may well be recorded; `unknown: the job timed out during the outcome write ...` when the job timeout cut the write). |
| `optimus ai refresh enqueue` | `queued`, intent pending | Redis or the queue is down; the intent is sent again by the next click or sweep. |
| `optimus ai refresh worker availability` | None started | New admissions answer `queue_unavailable` until Redis answers. |
| `optimus ai refresh recovery` | Other passes and rows can continue | A per-run failure names the run; a failed candidate read has no session or run id. Fix the reported database failure, then run the sweep again. |
| `optimus ai refresh release` | `cancelled` or `interrupted`, its open call `uncertain` with unknown usage | A journal row was inconsistent and the run was released rather than hold its session; the row names which row. Inspect the Attempt rows of the run. |
| `optimus ai refresh selection`, `optimus ai refresh evidence` | Going on | The counts were zero, or the prompts went without index advice. |
| `optimus ai refresh discarded`, `optimus ai refresh duplicate blocked` | Logging does not change state; a discarded late reply can belong to a terminal run | See the signals below. |
| `optimus ai refresh uncertain` | The attempt named by `attempt` became `uncertain`; a later known reply can settle it. The run normally becomes `cancelled` or `interrupted`; if worker cleanup failed, it can remain `running` until recovery | Check the provider's usage page for the call's window: its tokens may be missing from the run. A new refresh skips the item while its input is unchanged (see Uncertain above). |
| `optimus ai refresh ended` | `interrupted`, or `stopped` with the row's `reason` | `interrupted`: see Stuck and Expired above; a run can be resumed once. `no_progress`: three slices in a row could begin no item, because its input changed before each send or the journal refused the send (a `duplicate blocked` row); `history_limit`: more than 10000 attempts to weigh; `disabled`: AI was switched off; `phase2`, `permission`: a line profiling run started or the requester lost access. Fix the cause, then refresh again. |

### The release-blocking signals

Three things must be visible before the feature is released: a second provider
call that was prevented, a stale answer that was dropped, and a charge that
does not add up. Each of the first two is one Error Log row, written when it
happens (after the transaction that decided it ends), with `docname` (the
session), `run_id`, and `attempt` and `kind` where there is one.

- `optimus ai refresh duplicate blocked` (`signal=duplicate_blocked`): `reason=already_claimed`
  means RQ delivered a slice that was already claimed or already over, and the
  SQL claim refused it (`slice_no` is the delivered slice). `reason=already_attempted`
  means a second send of an item the run had already attempted was stopped by
  the attempt's unique key. No provider call was made either way. The first is
  ordinary when RQ redelivers; the second should not happen, because the
  selection skips attempted items, so treat each one as a bug to find.
- `optimus ai refresh discarded` (`signal=discarded`): a successful reply was
  not saved. `reason=fenced`: the worker no longer owns the run (cancelled,
  interrupted, or its lease or deadline passed). `reason=session_changed`: the
  session left Ready. `reason=input_changed`: the finding, or the session for a
  Steps answer, changed during the call, or the requester lost access, or a line profiling run
  started. `reason=settled`: the attempt already
  had an outcome. The tokens are still counted, except for a `fenced` reply whose run or
  attempt row is missing or belongs to another worker. That cannot happen
  without the journal rows being edited by hand. Such a row carries `tokens=`
  and is the only record of them: they are not charged, because without the
  attempt row nothing stops a second charge when a lost COMMIT acknowledgement
  makes settlement fall back. A few rows after cancels and edits are normal, a steady stream means workers lose their lease
  mid-call (check worker load and the AI request timeout).
- A charge that does not add up: run the reconciliation below.

### Reconciling the charge

Three numbers describe one session's AI tokens: the session's `ai_tokens_spent`,
the runs' `tokens_reported`, and the increments #72's counter logged as possibly dropped
(`optimus ai spend`, each with `amount=`; a statement-level counter failure
drops the increment from that transaction). The query lists, for every
session that has a run, the counter, the journal's total, candidate dropped amounts
and `other_sources = spent + dropped_increments - journal_tokens`. These are
triage figures, not proof of a lost or duplicate charge. Confirm the candidate
amounts against settlement outcomes before interpreting the difference; tokens
from analyze-time suggestions, the Steps rewrite and #72's own Refresh also
contribute because those paths do not use the journal.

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

The query includes only `savepoint_rollback=done` rows as candidates: that counter
statement rolled back to its savepoint, but the enclosing transaction may later
have rolled back and retried successfully. Cross-check the same session, run,
attempt and time window against `optimus ai refresh result storage`, especially
`outcome=committed on try N`, and the final Attempt row. For example, a failed
10-token increment followed by a successful settlement retry can leave a `done`
row even though the session was charged once. Exclude that candidate amount when
recomputing the difference; do not increment the counter just because the query
listed it. A `savepoint_rollback=failed` row means rollback to the savepoint failed;
the enclosing write may be retried, but the tokens are charged only if a later
write commits its increment. All retries can fail. An `unknown` outcome requires
checking the journal and provider usage before any manual adjustment.

After verifying the candidate amounts, read `other_sources`: **negative** means the session counter holds fewer tokens
than the journal reported and no `optimus ai spend` row explains it. Settlement
saves the counter, the attempt and the run in one transaction, so a failed
settlement does not cause this. Look for a spend row that was pruned (below), a
reply whose count is above 2147483647 (the counter ignores it; the engine logs an
`optimus ai refresh item` row with `outcome` `clamped`), or an
overwrite of `ai_tokens_spent` by hand. **Zero** means the verified figures balance;
it does not rule out offsetting errors. **Above zero** can be another source's
tokens or a double count. For an engine-only session, investigate a positive
difference after removing stale candidates; the raw query alone proves neither.

By default, Frappe prunes the Error Log after 14 days (`default_log_clearing_doctypes`), and
with it the spend rows, the two signal rows and the job-timeout
`optimus ai refresh result storage` row. When a timeout cuts the outcome write
before it commits, that result-storage row can be the only record of the reply's
known tokens. The journal is never pruned.
Reconcile within that window, or raise the Error Log retention in Log Settings.

The journal also checks itself: the query below
compares runs that have attempt rows: it returns a row when the run's
`tokens_reported` differs from the sum of its attempts. Its inner join does not
detect a nonzero run total with no remaining attempt rows; inspect such a run
separately if the journal has been edited or partially deleted.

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
  seeds the admission mutex row if it is missing, and on Postgres creates any
  journal index that is missing. It is idempotent and is also what install,
  upgrade and every `bench migrate` run. It cannot create the tables: that is
  `bench migrate`.
- **Rollback.** A release without the journal makes Frappe delete its DocType
  records (`remove_orphan_doctypes`) and `bench trim-database` then drops their
  tables. Do not run `trim-database` during a rollback you may undo: it drops
  the uncertain attempts that keep an unknown provider call from being sent
  again.
- **Settings.** `bench set-config` stores a string unless it is given `-p`. A
  string of digits is accepted as its number, but set numbers with
  `bench --site <site> set-config -p <key> <value>`. An out-of-range or
  non-numeric value makes an admission raise an error that names the setting.

If this site ran the earlier draft that used a nullable Long Int for
`ai_steps_tokens`, follow the draft-site upgrade note in CHANGELOG 0.12.70 before
migrating. That upgrade narrows the column to Int and can rebuild the Session table.

## Data retention

Nothing deletes the journal. A Run and its Attempts stay after the run ends,
after the session is swept by the retention janitor and after the session is
deleted. Each Run holds `requested_by`, and a cancelled one `cancelled_by`: user
ids, normally email addresses, that therefore outlive the session's own
retention. The rows hold no prompts, answers or credentials, only identities,
hashes, states and counts. Uncertain attempts must not be pruned while their
session exists, because that would erase the protection against repeating an
unknown call. The retention work of the security follow-up (#75) owns pruning
and the treatment of those ids; nothing here implements it.

## API compatibility and report recovery

`refill_ai_suggestions(session_uuid)` still accepts an existing session-only
request, but now returns `queued`, `already_running` or `refused` with SQL
progress or a fixed explanation. It no longer returns completed inline work.
`regenerate_all` explicitly includes current answers. `resume_from` identifies
a stopped run; `retry_uncertain` is explicit consent to possible duplicate
provider charges. Resume preserves the original selection time and cap.

`ai_refresh_status` requires session read permission and returns counts, states
and usage. Only an actor who may update the session receives a new selection
plan. `cancel_ai_refresh` requires the action gate and binds its run identity
to that session. Polling and cancellation are not rate-limited and do not need
Redis. New manual requests retain the per-user rate limit. Permission checks
always precede queue/provider activity.

A status-read failure is unknown, never proof of completion. Desk keeps Save
held until state becomes known, polls again with backoff, and rejects late
responses. Idle forms stop polling and wake on the committed refresh-admission
event, explicit refresh or tab visibility. Hidden tabs defer status reads until
visible. It releases only the Save hold it acquired. Completion does not
reload over unsaved edits. Save or discard those edits before reloading to see
new results; the server may reject an old form's save after background changes.

Report HTML is built outside SQL locks. The new private File, report reference,
PDF-reference invalidation and pending-render flags commit together after a
current session/worker check. The previous attachment survives a failed or
stale replacement. The replaced report and PDF files are deleted after that
commit; a file that cannot be deleted stays until its session is deleted. A pending
report can be repaired with Regenerate Reports, without repeating AI calls.
Retry Analyze atomically fences optional workers before resetting a Failed
session to Stopping; late AI usage can still be accounted without saving a
stale answer.

## Line profiling delivery

Stopping or retrying line profiling queues analysis on `long`. The response reports
`Analyzing` and `ran_inline: false`; a disabled scheduler never selects inline
compute. New analysis requires a worker listening on `long`; missing or unknown
worker availability refuses admission. A stopped Recording run becomes Failed
without spending an attempt and retains captured input for retry. Existing Failed
diagnostics and exhausted retry limits are preserved. Batch retry accepts at most five runs and uses each run's per-user
limit. A live generation is attached to, not restarted. Completed or Recording
runs cannot be retried through the analysis retry endpoint.

SQL child state stores each generation, requester, claim, dispatch intent and
lease. Parent and direct child saves cannot forge, reset or erase that internal state. There
are at most four admitted attempts per captured run, including the initial
attempt. A queued generation expires after 30 minutes; a claimed job has a
25-minute worker timeout and a 27-minute SQL lease. Queue redelivery is
throttled to 30 seconds and never repeats a claimed generation. After failure
or expiry, use explicit Retry; after the attempt limit, record a new pass.

Missing capture metadata is a failure, not a successful empty analysis. Valid
picks with no invocations still produce uninvoked-function diagnostics. Failed
analysis retains available Redis input for explicit retry; missing/expired
input requires a new capture. Findings and Ready commit together under the
current generation. A later render failure leaves those findings Ready and
marks the report pending. Regenerate Reports repairs that report without
repeating analysis. Old queued deliveries are adopted only while their row is
Analyzing and has no new generation. Replace old workers during deployment;
an already-running old process does not gain the new ownership checks.

Line profiling admission bounds PostgreSQL row waits and refuses a busy request without
retrying that wait. Dispatch and expiry scans use NOWAIT, leaving a busy row for
the next pass. A refused or attached request leaves the session timestamp alone.
After an ordinary result-commit error, the worker reads back its exact generation
and token before reporting failure. A committed result is never recomputed.
Successful completion queues missing-only automatic AI as the session owner;
a hard timeout leaves saved results and pending report state for recovery and
does not enqueue another AI run.

## Validation and remaining acceptance

Automated tests cover duplicate delivery, stale workers, cancellation during
HTTP, input/permission changes, durable send intent, settlement retries, lost
commit acknowledgement, unknown outcomes, failure limits, queue loss, resume
limits and secret-safe interrupts. AI Quality runs real transaction checks on
three databases: MariaDB 10.6, MariaDB 11.8 (snapshot isolation on) and
PostgreSQL 16. The tables are disposable and test-owned. The adapter shapes
them like a Frappe site. It builds the tables with Frappe's DDL rules
(indexes, unique columns, defaults) and raises errors the way
`frappe.db.sql` and `Document.insert` do. It also runs #72's real session
counters. The checks include regression probes for the deadlocks and 1020
conflicts above, on every leg, and they run the reconciliation query of the
runbook as written. The Postgres role must be a superuser (CI's `POSTGRES_USER`
is): one test sets `deadlock_timeout`. They do not replace Frappe document-hook
or end-user acceptance tests.

### CI triage

In the failed AI Quality `sql-journal` matrix leg, read the complete pytest result
summary (`-rA`), then the **Show database service logs on failure** step. Each leg
starts only its own database. Connection or health-check failures point to the
service; assertion failures name the transaction scenario to reproduce with
`OPTIMUS_TEST_SQL` and `OPTIMUS_TEST_SQL_SNAPSHOT` as set by that leg. If service
initialization fails before steps can run, use the job's **Initialize containers**
log. Reproduce only against a disposable database with the fixed test credentials;
the SQL adapter does not read a site's database configuration.

The scheduler recovers delivery intents; Regenerate Reports repairs pending attachments.
Journal retention is described under "Data retention". Final
model evaluations and both-database end-user/deployment acceptance remain
release requirements, not results established by these unit tests.

## Capture admission, bounded inputs and retention

Picks and source snapshots are resolved before SQL locks. Admission atomically
reserves the caller's capture flag with complete input. The hidden recording user
is immutable; stops and recovery target that actor and compare the current Redis
generation. This prevents an old request from stopping a newer capture. Legacy
rows without an actor use the parent recording user. Force Stop is rate-limited
and processes at most 100 owned Recording rows per call; repeat after examining
remaining state. It retains input because a retry may claim a fenced row.

Capture accepts at most 100 picks, 16 MiB of serialized source/input, 100,000
source lines, 10,000 sample batches and 250,000 sample records. Source files are
independently limited to 4 MiB. Sample appends use a bounded optimistic transaction
and a byte counter; overflow, repeated contention or an evicted list becomes an
explicit incomplete-input failure. New input keys expire after 24 hours and the
active flag 10 minutes after the last profiled request. The janitor expires any
run two hours after it started. Failed analysis can retry only while valid input
remains. Legacy keys may lack TTLs. Replace all workers on deployment: mixed old
and new sample writers cannot provide complete accounting and need a new pass.

A deleted Session loses its private AI journal in the same SQL transaction;
failed deletion restores that history. Late workers cannot save into the deleted
parent. Exact capture cleanup follows commit and logs counts if Redis fails.
Uncertain attempts are never pruned from a surviving Session. Restoring a deleted
profiling record does not resume deleted refresh jobs. Document saves reject
changes to worker-maintained token/count fields, including stale form overwrites.

The [security policy](../SECURITY.md) covers JSON-only persisted snapshots,
source/Server Script permissions, provider URL limits, default-off raw-value
consent and the accepted direct-download limitation. Migration adds the recording
actor and consent field, enables Settings history and prints endpoint-policy
guidance without decrypting credentials. Back up before deployment, migrate, then
replace web, worker and scheduler processes together through normal operations.
The migration does not repair historical snapshots, Versions or missing capture
input. Re-record where validation rejects old or corrupt input.

Completion status is distinct from prompt age. New missing/unknown stop reasons are retryable only through manual Refresh, like incomplete responses. Blocked responses and answers exceeding local validation limits are kept by default; the replacement checkbox explicitly includes them. Legacy successful answers without new status metadata remain current. Refresh generates a fresh answer; retained partial responses are not yet used for continuation.

Saved suggestions that add, move or change raw SQL are now locally classified as outdated, even at prompt version 4. Manual Refresh selects these affected answers while preserving other current answers; automatic missing-only runs do not retry them. Regenerated reports label them “Frappe API update needed” and withhold the code. The original stored answer and token usage remain intact. This check never calls the provider.


As of v0.12.80 the same local classification also catches reconstructable unbounded writes, ignored/new or behavior-changing permission checks, and lost literal query bounds/order in a paired SQL-to-ORM diff. These answers show “Safety review needed” and are eligible for manual Refresh only. Partial N+1 improvements receive an advisory and stay current. Classification and rendering preserve the original answer and usage, and never call a provider. See [AI-FIXING.md](AI-FIXING.md#visible-frappe-safety-checks-v01280) for the supported shapes and limits.


## Upgrade to 0.12.82

Run `bench migrate` before restarting web and queue workers. Two nullable fields
are additive: Attempt `send_certainty` and Session `auto_notes_sha256`. Existing
history is preserved. A failed timeout/transport attempt without certainty is
conservatively treated as unknown; new unknown sends are stored as `uncertain`,
which earlier pre-release workers already block. Do not run old pre-release
workers alongside new workers: they cannot apply the legacy-failure predicate or
the automatic consent/provenance rules. Stop old workers before upgrading and
restart all processes together after migration. Generic Session create permission
is removed from Optimus User; sites with a Custom DocPerm granting create must
remove that customization separately. The managed creation guard also refuses it.

`ai_auto_suggest` governs all automatic provider work. Its finding and Steps
section settings select the work independently. Automatic Steps require the
managed hash recorded after saving newly generated captured Steps. Every external
Session save revokes that provenance, even if the note text is unchanged. Retry
Analyze revokes it unless it generates a new captured note. Earlier humanized or
user-edited notes are kept; manual refresh can replace them. The send and save
transactions recheck current SQL consent. A toggle change can race the send check and leave one already admitted call
per active run; its result is discarded when the
save recheck fails, while reported tokens remain recorded.

Send certainty distinguishes `not_sent`, `known_response` and `sent_unknown`.
Read timeouts, broken reads and HTTP 502/504/520–524 may already have been billed.
They become `uncertain` and count once toward the three-failure breaker; an
interrupt alone does not increment it. Automatic follow-ups block unknown targets
even when their input hash changed. Manual refresh uses input hashes. Retrying an
unknown call requires the explicit duplicate-charge checkbox; the UI consults the
same bounded historical predicate as the worker. Its session count is historical,
not a claim about the current prompt selection.

A report-rendering failure marks analysis Failed; Retry Analyze recovers it.
Generated files are managed and private; see SECURITY.md for the sharing contract
and the framework's late physical-deletion rollback limitation.
