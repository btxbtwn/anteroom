# Fly.io and Supabase operating guide

Reviewed against official documentation on 2026-11-02, with measurements from
the San Jose Machine on 2026-11-03. Requirements below are not all claims of
completion. The audit table says what has been measured or implemented.
For interaction targets and live test history, see [responsiveness](responsiveness.md).

## 1. Isolate and size the work

Fly process groups run on separate Machines and can scale independently.
Use the existing `app` group for interactive API and device control, and add a
worker group for durable draft work and scheduled jobs only after the cost
below is approved. Separate event-loop threads inside one Python process still
share its CPU and memory. This is our application of
[Fly's process-group model](https://docs.fly.io/launch/processes).

Shared Fly CPUs can burst, but their documented sustained baseline is 6.25%
per vCPU after credit is depleted. Performance CPUs have a full CPU quota.
See [CPU performance](https://docs.fly.io/machines/cpu-performance).

The 0.1.695 Machine is `shared-cpu-1x` with 2 GB in `sjc` (id `8d1d23ce0264e8`).
On 2026-11-03 its one-minute load was 19 shortly after restart and about 6
later, on one vCPU, with about 1.2 GB of memory free. About 26% of `/proc/stat`
ticks since boot were steal. The cgroup `nr_throttled` counter was 0, so that
sample does not by itself prove CFS quota exhaustion.

Mac and Chrome commands are seller-scoped. The process the device is polling
records a private route and keeps the command payload in memory. Another
process forwards once to that machine's private address. A failed forward is
not retried, so an uncertain marketplace action is not sent again. The route
table is `anteroom_private.device_routes`. Until that migration is applied, a
single process keeps using its local relays. A worker process must not be
started before the migration and `ANTEROOM_PROCESS_TOKEN` exist.

Direct marketplace jobs record their owner on the job row. On Fly
(`FLY_MACHINE_ID` set) the Machine running a job holds a 30-second lease on it
and renews it every 5 seconds from one thread. Another Machine's watchdog, Check,
Reset and Mark treat the job as running until that lease lapses, and only then
mark it interrupted with its result unconfirmed; nothing is retried or queued
again. Cancel sets the row's `cancel_requested`; the owner picks it up with its
next renewal, so a Cancel that reaches another Machine stops the job within
about 5 seconds. One server process per Machine is assumed: a restarted Machine
does not wait out its own earlier lease. The Mac writes no lease and keeps
liveness in memory.

Scheduled work on two Machines with role `all` (or two workers): draft and
assistant tasks are claimed with fenced leases; automation slots by a unique
run per slot, and a waiting run by an atomic status change; a timed promotion
round by an atomic change of its due time; each promotion send re-checks its
journal under the seller's advisory lock; eBay offer sends reserve their rule
atomically; sale rows are unique per order line. Still not claimed across
Machines: an automation run still `running` after 20 minutes can be requeued by
another Machine and continue its unacted items there (regenerations and
approval requests only, never marketplace writes); a Machine starting up marks
another Machine's in-flight eBay offer or promotion round unknown or
interrupted and pauses that rule (conservative, never resent); and sale reads
can run on both, costing duplicate reads only. Run one role `all` or `worker`
Machine until these are claimed.

**Not deployed, pending cost approval.** Prices are Fly's published monthly
rates for continuous Machines in the cheapest US regions (`iad` / `ewr`) as of
2026-11-03. San Jose uses a regional multiplier; confirm it on
[Fly's pricing page](https://fly.io/pricing) before accepting a number.

| Option | Shape | Published monthly cost | Why it is or is not enough |
| --- | --- | --- | --- |
| Current | 1× shared-cpu-1x, 2 GB | $12.70 | Load of 6–19 on one vCPU. |
| A | Add a second shared-cpu-1x, 2 GB worker | about $25.40 | Each shared CPU still settles near 6.25% after burst. |
| B | Replace the Machine with performance-1x, 2 GB | $33.00 | One full core. HTTP and workers still share the process. |
| C | Keep the shared web Machine and add a performance-1x, 2 GB worker | about $45.70 | Separates interactive traffic from generation and gives the worker a full core. |

The seller approved option B on 2026-11-03. On 2026-11-11 the seller approved
adding a worker Machine (about $13 a month more than option B), which reverses
option C: sellers' pages kept 33% of the CPU in the 2026-11-09 sample
(inventory and Suggestions rebuilds), so the serving Machine keeps the full
core and the worker takes the shared one.

| Process group | Role | Machine | Runs |
| --- | --- | --- | --- |
| `app` | `web` | performance-1x, 4 GB | Seller requests, Mac and Chrome connections, direct marketplace jobs, Chrome sale checks and promotion rounds (`chrome` lease) |
| `worker` | `worker` | shared-cpu-2x, 4 GB (temporary, [#2377](https://github.com/btxbtwn/anteroom/issues/2377)) | Drafts, assistant answers, automations, eBay offers, the job watchdog, sales sync, Plaid expense sync, and cloud marketplace sale checks and promotions (`schedulers` lease) |

**Incident mitigation (2026-11-22, [#1816](https://github.com/btxbtwn/anteroom/issues/1816)):** the web
Machine's Python process was OOM-killed twice the same evening at about 1.9 GB
RSS on the approved 2 GB shape, so Fly had no healthy candidate and
myanteroom.com hung. The live web Machine was raised to 4 GB that night, and
`deploy/fly/fly.toml` matches it so the next deploy does not shrink RAM. This
is a temporary capacity stopgap; the root-cause memory spike still needs a fix
before treating 4 GB as the long-term size.

**Incident mitigation (2026-11-29, [#2377](https://github.com/btxbtwn/anteroom/issues/2377)):** the 2 GB
worker Machine was kernel OOM-killed four times in under three hours (03:56–04:03
and 06:22 UTC, v0.1.1297), with as little as 305 MiB available between kills.
The owner accepted raising it to 4 GB, which roughly doubles that Machine's
cost. It takes two shared CPUs: Fly allows a shared Machine at most 2048 MB
per CPU, and the first attempt with one CPU was refused at rollout. This is a temporary stopgap: what the worker
spawns and holds, especially after a deploy and during concurrent cloud
marketplace runs, is tracked in [#2358](https://github.com/btxbtwn/anteroom/issues/2358),
and the size should come back down once that is measured and fixed.

Remaining gaps for [#1816](https://github.com/btxbtwn/anteroom/issues/1816):

- Seller approval for the 4 GB allocation is pending confirmation. The live
  resize and recovery are recorded in the
  [incident update](https://github.com/btxbtwn/anteroom/issues/1816#issuecomment-7089572227);
  the documented capacity approval above covers the 2 GB shape.
- Repeat the reconnect workload that exhausted the 2 GB Machine and record
  web process RSS before and after the load, whether any OOM kill occurs, and
  whether health stays passing throughout. Record sustained CPU, database
  time, query count, and p95 latency under concurrent load. The reported health
  check after the resize does not establish those results.

Chrome sale checks and promotion rounds stay on the web Machine because they
list sellers from the Chrome tabs connected to their own process
(`hosted_browser_relay.ready_sellers`); on the worker that list would be empty.
`process_handoff.lead` holds each lease separately and releases them only after
every set has stopped. If the draft loop stops outside shutdown, `/api/health`
immediately returns 503 (`worker_stopped`) to fail `[checks.worker_alive]`
(which gates blue-green deploys and marks the Machine unhealthy, but does not
itself restart a running Machine). To trigger a Fly restart, `hosted.py`'s done
callback calls `HostedServer.exit_on_worker_failure` (`anteroom/hosted_server.py`),
which drains leases, stops uvicorn, and exits non-zero (`sys.exit(1)`).

A web process queues drafts and leaves them to the worker group; it never
claims one. The worker answers forwarded Mac and Chrome calls on the private
network and has its own health check, so blue-green deploys wait for it. If
long runs of generation exhaust the shared CPU's burst credit, drafts slow
down but pages do not; move the worker to performance then.

### Pressure readings in the logs

Every hosted process (`services/worker_pressure.py`, #2358) logs:

- `hosted process started role=…` at start and `hosted process stopped role=… reason=signal|worker_failed`
  on a normal stop. A start line with no stop line before it means the previous
  process was killed, for example by the kernel's OOM killer.
- `worker pressure …` every 5 s for the first two minutes after start (startup
  memory climbs then, and a deploy starts every scheduler at once), then once a
  minute: the process's RSS, available memory, CPU
  steal since the last line, its child processes by program (`node:3/420mb` is
  three Node cloud runners using 420 MB), cloud runner operations running and
  waiting by kind, the photo bytes held by waiting operations, the oldest wait,
  running drafts and catalog index builds.
- `cloud runner done kind=… marketplace=… outcome=… wait_ms=… run_ms=… payload_kb=… peak_rss_mb=…`
  for each finished cloud runner operation. `wait_ms` is the wait for a runner slot.

These lines hold only fixed names and numbers: no seller, listing, cookie,
photo or error text. Reading them costs one `/proc` scan a minute and no
database or network I/O. Where `/proc` is absent (macOS), memory fields read `-`.

### External hosted watchdog (GCP, #2373)

`deploy/gcp-watchdog/watchdog.py` runs outside Fly.io as a Google Cloud Run Job
triggered every 5 minutes by Cloud Scheduler (`deploy/gcp-watchdog/deploy.sh`),
paired with a Google Cloud Monitoring external HTTPS uptime check on
`https://myanteroom.com/api/ready` and a Cloud Monitoring alert policy on job
failures. It is strictly read-only against production: it uses a read-only Fly
token (`GET /v1/apps/peaceful-meadowstone-6944/machines`), public `/api/health`
and `/api/ready` probes, Resend send-only mail, and a GitHub `issues:write`
token. No credential in the job can change capacity, restart Machines, read
Postgres, or act on listings.

- **Verified Fly capture (2026-12-03):** live `GET /v1/apps/peaceful-meadowstone-6944/machines`
  confirmed `state`, `config.metadata.fly_process_group` (`app`, `worker`),
  `image_ref.tag`, `checks` (`servicecheck-00-http-8080`, `worker_alive`), and
  integer millisecond `events[].timestamp` match `.github/scripts/hosted-health-signal.py`.
- **Watched signals and thresholds:**
  - `oom_kill`, `unexpected_exit`: immediate `act_now` email (Resend) + deduplicated GitHub issue (`hosted-watchdog` label).
  - `health_check_failing`, `not_running`, `endpoint_unhealthy` (`/api/health`), `readiness_failing` (`/api/ready`), `fly_api_unreachable`: `watch` GitHub issue on first snapshot (capped at 3 new watch issues per run), escalating to `act_now` email once persisting for 2 minutes (`120 s`) across snapshots.
  - **Daily proof that alerts arrive:** sends one daily Resend heartbeat if no alert email succeeded in the last 24 hours; if Resend fails on any alert or heartbeat, opens/updates `alert_delivery_broken:watchdog` on GitHub and exits non-zero so GCP Cloud Monitoring also alerts by email.
  - Closed GitHub issues stay closed on the same release and reopen only when the signal recurs on a newer release.
- **Still not watched by this job:** live `fly logs` stream parsing (`work_stalled`, `restart_without_stop` — Machine `exit` events cover OOM kills and crashes instead), memory pressure before a kill, Supabase plan limits, and monthly restore drills (tracked as follow-ups in #2373).

`.github/scripts/hosted-health-signal.py` (#2430, part of #2373) remains usable
as a standalone read-only CLI on saved captures:

```bash
python3 .github/scripts/hosted-health-signal.py \
  --machines earlier.json --machines latest.json --logs logs.txt --known state.json
```

`--machines` takes `flyctl machines list --json` output, or
`{"captured_at": "<ISO time>", "machines": [...]}`; `--logs` takes `fly logs`
text or JSON lines; `--known` takes the `state` of an earlier report.

| Signal | Read from | Reported when | Urgency |
|---|---|---|---|
| `oom_kill` | Machine `exit` event | `oom_killed` and not a requested stop, in the last 24 h | act now |
| `unexpected_exit` | Machine `exit` event | not a requested stop (a deploy or operator stop is requested), in the last 24 h | act now |
| `restart_without_stop` | `hosted process started` lines | the same Machine starts twice with no `stopped` line between | act now |
| `worker_failed` | `hosted process stopped … reason=worker_failed` | each time | act now |
| `health_check_failing` | Machine `checks` | a check is `critical`; act now once it is critical in every snapshot across 2 minutes | watch, then act now |
| `not_running` | Machine `state` | not `started`; same 2-minute rule | watch, then act now |
| `work_stalled` | `worker pressure` and `cloud runner done` lines | the newest reading (under 10 minutes old) has `oldest_wait_s` of 300 or more and that Machine finished no runner operation in the 5 minutes before it | watch |

One signal is one kind for one process role (`oom_kill:worker`), with a count.
Given `--known`, something already reported gives no new signal, a new
occurrence updates the same one, and a signal marked closed reopens only on a
different image tag. At most 3 new watch signals open per run (`--max-new`);
the rest wait for the next run, and act-now signals are never held back. The
report holds kinds, roles, counts, times and the image tag only. Exit 1 means
something new needs acting on now.

Not checked, and not watched:

- The shape of Fly's exit event (`request.exit_event` with `oom_killed` and
  `requested_stop`) and of `fly logs --json` lines was taken from Fly's
  published API description and flyctl, and tested on made-up data only. Check
  both against a real capture before a watch relies on them.
- The 2-minute, 5-minute and 10-minute values are #2373's starting points, not
  measured ones.
- A stall covers cloud runner operations only. Queued drafts and other
  background tasks have no age in the logs, and a process that stops logging
  altogether is not detected from logs (its health check is).
- Memory pressure before a kill, Supabase limits, and whether alert mail
  arrives (#2373).

## 2. Use database connections deliberately

[Supabase's connection guide](https://supabase.com/docs/guides/database/connecting-to-postgres)
recommends a direct connection for a persistent backend such as a Fly Machine,
and session pooling for an IPv4-only network. Transaction pooling is aimed at
short-lived clients.

From this Machine on 2026-11-03, `SELECT 1` through the current transaction
pooler (port 6543, `sslmode=verify-full`) took 719–880 ms on a new connection
and about 70 ms when the connection was reused. Session mode on port 5432 took
about 160–240 ms reused. A direct connection took about 240 ms reused.
On 2026-11-11 the same reused `SELECT 1` took about 24 ms in every mode
(transaction pooler 24.5, session pooler 24.4, direct over IPv6 23.4), and a
transaction of start, seller role, one query and commit about 95 ms. That cost
is the distance from San Jose to Oregon, not the pooler. The hosted processes
therefore keep the transaction pooler, which also absorbs the second set of
client connections while blue-green deploys overlap, and reuse connections,
with prepared statements still disabled. Each process has its own pool (8 plus
4 overflow); the pooler multiplexes them onto its server connections.
Supabase recommends a direct connection for persistent servers; revisit that
only if the pooler measures slower or a feature needs session state. Desktop and test processes keep
`NullPool`.

The same sample reported `max_connections` 60 and 40 rows in
`pg_stat_activity`. Live two-seller generate traffic exhausted the earlier 5-connection
budget (`4` plus `1` overflow, 1s wait) with QueuePool timeouts. The hosted
process now budgets 8 plus 4 overflow and waits up to 3s (`database.py`;
`ANTEROOM_DB_POOL_SIZE`, `ANTEROOM_DB_MAX_OVERFLOW` and
`ANTEROOM_DB_POOL_TIMEOUT` override them). Generate/assistant
SSE open a short session only to enqueue, then stream. A second process needs
its own budget inside the remainder. Do not raise the pool to one connection
per seller.

Transaction-local `set_config` for the seller role still runs at the start of
every transaction. The isolation check runs once per pooled connection. Keep
the unprivileged runtime login, certificate verification, and the separate
migration login. Do not bypass row security.

The same statement sets `statement_timeout = 15s` and
`idle_in_transaction_session_timeout = 30s` for the seller transaction
(`services/hosted_database.py`), so a runaway query, a long lock wait or a
transaction left open across a wait cannot keep a pooled connection
indefinitely. The longest seller read measured is the inventory list, about
2 s; the longest legitimate pause inside a transaction is one Storage call,
capped at 20 s. Migrations use their own login and are unaffected. When a
seller sees `canceling statement due to statement timeout` or a connection
closed for idle-in-transaction, fix the code holding the transaction rather
than raising these.

The client side has deadlines too (`POSTGRES_NETWORK_DEADLINES` in
`database.py`): a 10 s connect timeout, TCP keepalives after 10 s idle (3
probes 5 s apart) and a 20 s `tcp_user_timeout`. On 2026-11-26 connections
between Fly and the pooler intermittently stopped delivering packets. Without
these deadlines a thread waited until Postgres ended the idle transaction
(30 s), until the connect gave up, or until the kernel abandoned the socket
after about 15 minutes, which left automations hours overdue (#2266). Before
blaming the code when a connection closes for idle-in-transaction, check
`TCPAbortOnTimeout` and `TCPTimeouts` in `/proc/net/netstat` on the Machine.

The seller policies read the signed-in seller through a
scalar subquery, so Postgres evaluates it once per statement (an InitPlan)
instead of parsing the claims JSON for every row a scan visits.

Inventory, suggestions and sales totals read the stored generated
`listing_revisions.inventory_fields` projection. The complete marketplace
forms remain in `listing_json`; routine inventory reads must not extract their
small fields from that large document. Large PostgreSQL values can be compressed
or stored out of line ([TOAST](https://www.postgresql.org/docs/current/storage-toast.html)).
Production 0.1.706 still exhausted the pool during two concurrent generations;
several full-form JSON facet queries were active for about 16 seconds without
blocking locks. Do not treat the CPU upgrade or refresh coalescing as proof of
two-reseller readiness.

Editor reads must share the existing `/screen` request on a cold open as well
as navigation prefetch. Fetch marketplace forms on tab intent or selection;
never warm every marketplace again after each listing revision. JSON route
dependencies use FastAPI's `scope="function"` to return connections before
sending responses. Fully materialized screen DTOs close the session before
encoding too. Streaming routes retain their separate, short enqueue sessions.
The regression holds three editor responses open with a three-connection pool
while another draft saves. This proves response delivery cannot reserve that
pool; production generation and latency still require a live browser run.

On 2026-11-25 pool snapshots showed five or six marketplace preflights for one
listing holding connections together, 0.5–3.6 s each: the editor, the marketplace
panel, the iPhone and every save or live update asked separately, and each request
built the whole answer on its own request session. The preflight answers every
marketplace in one response, and requests for the same seller, listing and revision
that arrive while one is being built wait for that build
(`native_marketplaces.shared_preflight`) without a session of their own. The build
uses one short worker session and outlives a caller that disconnects; finished
results are not kept.

The 0.1.713 production browser run still reproduced pool exhaustion. Its first
error stack showed repeated full inventory reconciliation and suggestion
calculations from several open tabs, including notes parsing and quantity
derivation while transactions remained open. Hosted inventory and suggestion
reads therefore share one build per seller and view; so does the still-listed
sale alert (#2103), which every open screen polls. Completed snapshots are
validated with the seller's complete change-feed vector on each request.
The active draft-ID set is checked too, so durable task changes made by worker
SQL invalidate busy suggestions even without a feed notification. Lease renewal
timestamps and queued-to-running transitions do not change that set.
Time-dependent suggestions also refresh after at most 60 seconds. A change
during a build leaves that result uncached. Waiting tabs hold neither a database connection nor a
worker thread; the build owns its session and survives a tab disconnect.
The completed cache retains at most 64 seller/view entries for memory usage,
without limiting requests, sellers or generation tasks. Results never cross
seller accounts, and errors are not cached.

The 0.1.714 browser run reached a separate editor failure without reproducing
pool errors: a late conversation or default-package read cancelled the pending
notes autosave. The deterministic hosted browser regression delays the initial
screen read, types before it completes, and verifies the saved note plus
untouched SKU/flaws. Detail edits now live with their QueryClient and draft ID,
overlay only changed fields on incoming reads, and finish after the editor
unmounts. Saves merge against loaded notes and retain managed metadata; failed
edits remain available for retry. This still requires a production rerun.

Production 0.1.740 exhausted the pool again on 2026-11-06 at 01:43 UTC, and
every listing read from the web editor failed during it. Sampling
`pg_stat_activity` on 0.1.741 showed the promotion scheduler `idle in
transaction` for up to 139 s after a `listing_promotions` read: a share or
offer check read the listing, then waited on Chrome with that transaction
open. Each such wait holds one of the 12 connections for as long as Chrome
takes. The check and the scheduler's like-feed read and read gap now commit
first. `services/chrome_wait_connections.py` records which asyncio task holds
each pooled connection. A Chrome wait (`ReplyWaits.register_wait`) that starts
while its task still holds one logs the call site once in production and fails
the test suite. Tests that replace Chrome above `register_wait` with a mock do
not exercise the check. Not yet measured after deploy: whether the pool stays
clear with automations running alongside two sellers' editors.

Async route handlers that took a request session were a second cause: 62
`async def` handlers ran their queries on the event loop, where a pool wait
stalls every other request, and several kept the transaction open across eBay,
Etsy or Chrome calls (direct List/Update preflight, Check, Delist, imports).
Those handlers now take no request session: each database step runs through
`database.in_worker_session`, a short session on a worker thread that closes
before the next external wait. Handlers that only read are plain `def`. Two
backend tests stop this returning: one fails on any new `async def` handler that
depends on `get_db`/`get_seller_db`, and an autouse fixture fails a test whose
async handler checks out a connection on the event loop. Neither check has
exceptions: every handler has been converted. Async hosted routes that stream a
request body use `hosted_database.in_seller_session`, which keeps
`get_seller_db`'s checks on a worker-thread session. A test holds eight concurrent slow external waits on a
one-connection pool without a timeout. Not yet measured after deploy.

Production 0.1.848 exhausted the pool again on 2026-11-09 at 02:24 UTC
(`GET /api/sourcing`, then most page reads at 3–20 s). Sampling
`pg_stat_activity` showed no long holder: Postgres sessions were idle or
`idle in transaction` on `ClientRead` for about 0.1 s, so connections were
spent on round trips, not on queries. Four `py-spy dump`s of the process showed
2–3 connections in every sample writing draft progress
(`background_tasks.append_events`), beside 5–7 page requests and the
schedulers, on one vCPU at load 1.1–1.5. Each running draft or assistant answer
wrote its progress every 0.25 s in a transaction of about seven round trips
(begin, seller `set_config`, lease check, sequence read, the same lease check
again in `before_flush`, insert, commit), while open streams read it only
every 0.5 s. Writers and readers now share `background_tasks.EVENT_INTERVAL`
(0.5 s) and a leased worker session checks its lease once per write: about
12 round trips a second per running draft instead of 28. Not yet measured
after deploy: whether page reads stay under the pool timeout with two sellers
generating. The stream reader's own poll (about five round trips every 0.5 s
per open stream) is the next cost of the same kind.

Open streams now read only when Postgres says there is something new
(`services/task_signals.py`). Triggers on `background_task_events` (insert) and
`background_tasks` (status change) call `pg_notify('anteroom_task_events',
<task id>)`, which Postgres delivers when the writing transaction commits,
through the transaction pooler as well. The notice carries only the task id.
Each hosted process keeps one connection that runs `LISTEN`
on a thread and wakes the streams in that process that follow the task. The
stream then reads through its own seller session as before, so row security
still decides what it sees, and the durable journal still serves a resume. The
transaction pooler cannot `LISTEN`, so the listener uses the session pooler on
the same host: `ANTEROOM_DATABASE_URL` with port 6543 changed to 5432 (any
other URL is used as it is), with the same login. `LISTEN` touches no table, so
the restricted `anteroom_api` login can run it; it costs one session-mode
connection per process, so one for `app` and one for `worker` (twice that while
a blue-green deploy overlaps). The
listener connects with a 10 s deadline and TCP keepalives, checks an idle
connection every 30 s, and reconnects with backoff from 1 to 30 s. A stream
that hears nothing reads again after 10 s anyway, so a lost notice only delays
an update. While the listener is down, streams read every 0.5 s as before, and
every stream reads once when it reconnects. `/api/health` reports
`progress_listener` (`listening`, `reconnects`), and a lost connection logs a
warning with the error's type only.

The writer also lost a round trip: one insert numbers its events after the
task's last one, instead of reading the highest number first.

Measured on local Postgres 16 in a test (`test_task_signals.py` scenario, 20 s
windows, one open stream, counting `BEGIN`, statements and `COMMIT`/`ROLLBACK`
on the engine; the once-per-connection isolation check excluded):

| Open stream | Before | After |
| --- | --- | --- |
| Idle (task queued or between writes) | 8.5 round trips/s | 0.5 round trips/s (the 10 s fallback) |
| Draft writing every 0.5 s, writer plus one stream | about 22 round trips/s (writer 12, from its six statements a write; stream 10 measured) | 20 round trips/s (writer 10, stream reads once per write) |

At about 24 ms a round trip from the Machine, an idle stream went from about
0.2 s of pooled-connection time per second to about 0.01 s. Not yet measured
after deploy: whether Supabase's session pooler accepts the listener (until it
does, `/api/health` shows `listening: false` and streams poll as before), and
pool use with several sellers following drafts.

The draft worker waits on the same listener instead of polling the queue
(#2511). From 2026-11-25 to 2026-12-01 `pg_stat_statements` counted 1.48
million claim queries for 266 tasks: the idle worker asked every 0.25 s, about
65% of all idle transactions. A trigger on inserting a queued task (revision
`b7d40e2a95c1`) now calls `pg_notify('anteroom_task_queued', '')`, delivered at
commit, so the `worker` process claims a task the `app` process queued at once;
the process that commits a task also wakes its own worker. An idle worker reads
the queue again after 10 s anyway, which bounds a lost notice and the sweep that
settles expired leases, and every 0.5 s while its listener is down. Idle claims
therefore drop from about 3 to 0.1 a second per worker. Not yet measured after
deploy: the claim count in `pg_stat_statements`, and `progress_listener` in the
`worker` Machine's `/api/health`.

The same incident had a CPU cost as well. Samples a few minutes after the
error found all 12 connections `idle in transaction` for 1 to 7 s between
ordinary reads while the process waited for the CPU, and a 30-second py-spy
sample put about 88% of the one vCPU in the API process and 9% in the catalog index worker,
with 33% in the inventory and Suggestions snapshot rebuilds, about 19% in
generation's form preparation and 8% in the catalog index rebuild. Some
listings stored up to 3 MB of `_native_forms` (saved marketplace form
definitions with every option), and each form build and preflight deep-copied
the whole listing, forms included, inside its transaction: once per form,
then once more per marketplace in preflight. A 2 MB form takes about 0.6 s to
copy. Snapshots now share the saved forms read-only
(`native_contract.copy_listing`), and a test fails if form preparation or
preflight copies them or changes them. Remaining: each read still decodes the
full revision JSON, the snapshot rebuilds and catalog index still compete for
the same CPU, and the pool has not been re-measured after deploy.

Production 0.1.910 stalled again on 2026-11-11 at 03:22 UTC, right after the
seller pressed List everywhere on one item: page reads took 30–110 s and
`GET .../marketplace-listings` hit the pool timeout, while the Machine's CPU
stayed under 40%. The requests were waiting for a thread, not the CPU.
`asyncio.to_thread`, which `database.in_worker_session` and every other
async hand-off use, runs on the event loop's default pool, and asyncio sizes
that pool from the CPU count: five threads on one vCPU (`py-spy dump` showed
`asyncio_0`–`asyncio_4`). Each direct marketplace start holds one of them while
`approved_photos.capture` downloads and re-uploads every photo to Storage, so
four or five starts at once left every other database step queued. Plain `def`
routes were unaffected only because FastAPI gives them 40 threads of their own.
The request loop and every `BackgroundLoop` now get a 40-thread pool
(`background_loop.give_threads`); `tests/test_loop_threads.py` holds 12
blocking calls at once on a one-CPU count. Not yet measured after deploy:
whether List everywhere with several marketplaces stays clear of the pool
timeout. Storage refusals still reach the seller as "Could not upload or load
the photo" without Supabase's status in any log, and the operator error emails
failed with `SMTPDataError` during this incident, so the pool-timeout holder
snapshot was not delivered.

Session verification ran on that same pool, so every async request's sign-in
check queued behind database steps waiting up to the pool timeout and behind
photo copies, the Mac's and Chrome's heartbeats included. It now has four
threads of its own (`hosted.AUTH_THREADS`); `tests/test_auth_threads.py`
signs a seller in while every loop thread is blocked. The loop pool stays at
40 rather than the 12 pooled connections plus a few: its threads also wait on
Storage, Chrome replies and providers, which hold no connection, and a smaller
pool brought back the 0.1.910 stall. FastAPI's 40-thread limiter for plain
`def` routes is left as is for the same reason, and because `/api/health` and
`/api/ready` are plain routes that must answer while page reads wait for a
connection. Not yet measured after deploy: sign-in latency while the pool is
exhausted.

Machines reach each other's `/internal/` routes at
`http://[FLY_PRIVATE_IP]:8080` on the private network
(`device_routes.local_base_url`), which does not pass through Fly's proxy. The
proxy adds `Fly-Client-IP` to every request it forwards from the internet, so
any `/internal/` request carrying that header answers 404 before the process
token is checked. A leaked `ANTEROOM_PROCESS_TOKEN` alone therefore cannot
reach a seller's Chrome or Mac from outside. Do not route internal calls
through the public hostname or `<app>.fly.dev`.

## 3. Keep traffic and refresh costs proportional to useful work

Fly's HTTP concurrency type is `requests`, which is what
[Fly's concurrency guide](https://docs.fly.io/apps/concurrency) recommends for
web services. There is no hard limit. The soft limit is Fly's default of 20
until a second Machine exists to absorb overflow; with one Machine and no hard
limit, crossing the soft limit does not reject traffic.

Lease renewal does not publish the `listings` topic. Saves, completion,
failure and cancellation still do.

Private photos stay private. A thumbnail cache and Realtime fan-out have not
been re-measured in this change.

Live updates use Realtime **Broadcast**, not Postgres Changes. A trigger on
`seller_changes` sends each topic to the private channel
`seller-changes:<user id>` once the save commits (revision `26c67b32452c`);
a policy on `realtime.messages` lets a signed-in device join only its own
seller's channel, and no client can send on it. Postgres Changes made Realtime
poll the database about twice a second while any device was signed in, at
~12 ms of database CPU per poll whether or not anything changed: 19% of all
database time by 2026-11-20. Broadcast streams instead and makes no polls.
iPhone builds from before the switch still use Postgres Changes, so
`seller_changes` stays in the `supabase_realtime` publication and keeps its
`seller_subscriber` policy until the installed iPhone app uses Broadcast.
The target is 2026-12-20: only after confirming that the installed app uses
Broadcast should a new revision remove the table from the publication and
drop the policy. If the app still uses Postgres Changes on that date, defer
the removal.

Chat image messages hold at most one upload per seller and four across the
Machine (each can hold about 170 MB while it is parsed; four fit the 2 GB
Machine's measured free memory). A message that cannot get a slot within 10 s
answers 429 (same seller) or 503 (Machine busy) with `Retry-After`; nobody
waits behind another seller's 120-second upload. Images are written to Storage
before the draft row is locked and the task is queued; a failed queue deletes
them again.

New generate, chat and assistant submissions take a token from a per-seller
bucket: 120 at once, refilled at one a second. This is abuse protection, not a
quota; selecting a hundred drafts and generating them all fits in the burst.
Resuming a stream does not count. The bucket lives in each process, so a second
Machine would double the effective allowance; that is acceptable while one
Machine serves traffic.

Uvicorn's access log stays off because sign-in callbacks carry one-time codes
in the URL. The hosted app logs one line per request instead: method, matched
route template (`/api/conversations/{conv_id}/messages`, or `-` when no route
matched, such as a refused session), status and milliseconds. It never logs the
path as sent, a query string, a header or a body.

## 4. Deploy and recover without losing work

`/api/health` is liveness and remains the Fly check. `/api/ready` reads the
database's Alembic revision (through `anteroom_private.schema_revision()`,
since the runtime login cannot read `alembic_version`) with a one-second local
statement timeout. It answers 503 `unavailable` when Postgres cannot be
reached and 503 `schema_mismatch` when the revision is not the one this build
was made for. It is not the Fly check while only one Machine can take traffic:
a database blip or the old Machine seeing the new schema mid-deploy must not
stop the proxy from routing, or restart the only Machine in a loop. The deploy
workflow instead waits for `/api/ready` after the new version is live and
fails the run if it never becomes ready. A model outage does not fail
`/api/health`.

Because nothing outside calls `/api/ready`, the web process watches it itself
where error emails are on (`services/database_watch.py`): every 30 seconds,
with a 10-second deadline, and after two minutes of continuous failure one
"Hosted database unreachable" email to the operator, then one "reachable
again" email. The outage email goes even though the mail budget (kept in the
same database) cannot be read; a failed send is tried again after five
minutes. The database 503s carry `X-Anteroom-Reason: database_unavailable`;
the web and iPhone apps then check `/api/ready` and, while it fails, say
"Can't reach your data right now — retrying" instead of loading forever.

`migrations/env.py` sets `lock_timeout = '5s'` on the migration connection.
`ANTEROOM_MIGRATION_LOCK_TIMEOUT` overrides it. The test suite sets `0`
because its workers migrate fresh databases in parallel. The hosted
workflow runs `alembic -x retry_lock_timeouts=1 upgrade head`. It retries a
rolled-back PostgreSQL lock failure (`55P03`) after 10, 20 and 40 seconds.
Each backoff starts after Alembic has released its transaction and connection.
A lock failure after a commit (including an Alembic autocommit block), any
other error, or a fourth lock failure stops the deploy before the Fly rollout.
For persistent contention, retry after traffic quiets.

Revisions after `e3bea75f1b9b` that build an index on an
existing table must use `op.create_index(..., postgresql_concurrently=True)`
inside `with op.get_context().autocommit_block():`
(`tests/test_migration_locking.py` enforces it). A concurrent build that fails
leaves an `INVALID` index; drop it before retrying.

Deploys use Fly's `bluegreen` strategy: the new Machine starts, passes its
health check and takes traffic before the old one is stopped, so a deploy
never leaves no Machine to answer. Before this, the single Machine was stopped
first; on 2026-11-07 a deploy with open streams answered 503 for 2 min 15 s
(the old process drained requests for up to 120 s before the new one booted),
and an idle one for about 20 s. The two Machines overlap for a few minutes per
deploy; no Machine runs continuously beyond the one approved.

During the overlap, each scheduler set runs only on the Machine holding its
process lease (`anteroom_private.process_leases`, revision `e5b81d27c4a6`),
because each treats work in progress at its startup as cut off: the
`schedulers` lease (on `worker`/`all`) gates automations, eBay offers, the job
watchdog, sales sync, Plaid expense sync, and cloud marketplace sale checks and
promotions; the separate `chrome` lease (on `web`/`all`) gates Chrome sale
checks and Chrome promotion rounds (`hosted.py`). Drafts are claimed row by row
and run on either worker Machine. Each lease lasts 30 s and is renewed every
10 s (`services/process_handoff.py`).

Fly sends SIGTERM with a 300-second grace period. On the signal
(`anteroom.hosted_server`) the web Machine keeps its listening socket open for
10 s (`hosted_server.CUTOVER_DRAIN_S`) and adds `Connection: close` to responses
while Fly's edge proxies finish converging away from it, preventing cutover
`ECONNREFUSED` / 503s (#2519); the `worker` role has no public proxy service
and skips that delay, and a crashed worker (`worker_failed`) skips it too.
At once on SIGTERM, the old Machine releases its Mac and Chrome routes (and
refuses new claims while draining, so late polls `fly-replay` to the new
Machine or receive an immediate `204` instead of holding a long-poll), stops
claiming drafts, and Auto-Relist and scheduled publishing start no new listing. A relist or
scheduled publish already talking to a marketplace gets up to 75 s
(`process_handoff.DRAIN_GRACE_S`) to finish while the old Machine keeps
renewing the lease; then it stops its schedulers and releases the lease, so
the new Machine takes it over within about 10 s
(at once when nothing was running). After the 10-second cutover drain, Uvicorn
closes the listening socket and allows active requests 120 seconds; then the
app waits for the handoff and the current draft (up to 120 seconds each, side
by side) and stops background loops (20 s), staying under 300 s. Work past that
window keeps its lease and is not marked complete or replayed.

The server listens on one dual-stack socket: IPv4 for Fly's proxy and IPv6 for
the private network. Until 2026-11-07 it listened on IPv4 only, so
`http://[FLY_PRIVATE_IP]:8080` refused connections and no Machine could have
forwarded a Mac or Chrome command to another. `ANTEROOM_PROCESS_TOKEN` must be
set (staged with `fly secrets set --stage`) before the first blue-green
deploy, or a command that reaches the Machine not holding the device fails
during the overlap. See
[deployment strategies](https://docs.fly.io/launch/deploy) and
[health checks](https://docs.fly.io/reference/health-checks).

Apply Alembic revision `b6e2c4a81f09` with the migration login before starting
a second process. The runtime Machines do not have the migration password.
Apply `ca4d82e917f6` before deploying a build that reads `inventory_fields`.
It computes the projection for existing revisions and keeps future writes
consistent in the database, including Mac imports and direct SQL updates.
It needs a table lock; its five-second Postgres lock timeout refuses to wait
behind long transactions. Check for active work and allow reads to drain before
applying it rather than extending that timeout on a busy system.

The Supabase plan, backup restore, Auth SMTP, and storage egress were not
re-checked from the dashboard in this change. The Free plan can pause and has
no downloadable managed backup; do not describe production as backed by a paid
plan until the dashboard says so.
[Database backups exclude Storage objects](https://supabase.com/docs/guides/platform/backups).

## 5. Prove readiness with the intended workload

Automated tests cover lease notifications, the connection pool choice, route
ownership, seller denial of the route table, forwarded inference, and a single
forward of a marketplace request that is not retried. They do not replace a
live generation.

500 open sessions and 500 simultaneous generations are different tests. Neither
has been run. There is no separate staging app in this change, so that load
was not pointed at production.

## 6. Bridge approval key

The hosted API signs every command it relays to the seller's Chrome (List,
Update, Save draft, result checks, Delist, Cancel, shares and offers,
and the reads of sales, likes, imports and sign-in status), and binds
the photos relayed with a List. Anteroom Bridge 0.2.68 and later
run none of them without that signature (0.2.56 to 0.2.67, writes only), so a
script on the Anteroom page cannot list, change or delete a listing, swap its
photos, or read the seller's marketplace data on its own. See [the Bridge protocol](cloud-extension.md#signed-approvals).

The private key is the Fly secret **`ANTEROOM_BRIDGE_SIGNING_KEY`**: an ECDSA
P-256 key in PKCS#8 PEM. Generate it once, on a trusted computer, and never
commit it:

```bash
openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out bridge-signing.pem
fly secrets set ANTEROOM_BRIDGE_SIGNING_KEY="$(cat bridge-signing.pem)" --stage
openssl pkey -in bridge-signing.pem -pubout | sed '1d;$d' | tr -d '\n'; echo
```

The last command prints the public key. Put that one line in
`BRIDGE_APPROVAL_PUBLIC_KEY` in `anteroom-extension/background/cloud-approvals.js`.
The two must be a pair: a Bridge with another key, or none, refuses every write
from the web and tells the seller why. Keep the PEM file in the team's password
manager, not on disk. Every API Machine needs the same secret.

Roll out in this order, because installed Bridges update days after a release:

1. Set the secret (staged, as above).
2. Deploy the API. It signs every command only for a Bridge that declares
   `marketplace.signed_commands`, and writes only for one that declares
   `marketplace.signed_approvals`, so Bridges already installed keep working
   unchanged.
3. Release the Bridge with the matching public key. From then on, that Bridge
   refuses any relayed command without a valid approval.

Rotating the key is the same three steps. Approvals last five minutes, so a
Bridge released with the new key refuses writes signed with the old one: deploy
the API with the new secret first, then release the Bridge promptly. Without the
secret the API logs a warning for each command and sends it unsigned, which a
current Bridge refuses.

### Bridge remote config key

Safe, non-executable Bridge parameters (Poshmark query version strings and
emergency marketplace kill-switches, served from `GET /api/bridge-config`) use a
**separate** ECDSA P-256 keypair (`ANTEROOM_BRIDGE_CONFIG_SIGNING_KEY` on Fly
and `BRIDGE_CONFIG_PUBLIC_KEY` in `anteroom-extension/background/bridge-config.js`)
so config publishing never carries command-approval authority:

```bash
openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out bridge-config-signing.pem
fly secrets set ANTEROOM_BRIDGE_CONFIG_SIGNING_KEY="$(cat bridge-config-signing.pem)" --stage
openssl pkey -in bridge-config-signing.pem -pubout | sed '1d;$d' | tr -d '\n'; echo
```

Keep the private key off the Mac; when unset or offline, the Bridge safely runs
with its bundled defaults. Optional overrides live in `ANTEROOM_BRIDGE_CONFIG_JSON`
(with a required monotonic integer `rev` of 2 or more, or `ANTEROOM_BRIDGE_CONFIG_REV`; optional `min_bridge`/`max_bridge`, and `cfg`).

## 7. App sign-in for MCP (Claude, ChatGPT, Gemini)

Apps connect to `https://myanteroom.com/api/mcp` by signing in through Supabase
Auth's OAuth 2.1 server (beta, all plans). Anteroom is only the protected
resource: `/.well-known/oauth-protected-resource` names the Supabase project as
the authorization server, and an unauthenticated `/api/mcp` answers `401` with
a `WWW-Authenticate: Bearer resource_metadata="…"` challenge. Supabase issues the
app ordinary project JWTs with an extra `client_id` claim. The API accepts those
on `/api/mcp` only, and `mcp_oauth_connections` holds what each app may reach
and whether the seller turned it off.

Supabase settings (dashboard, or `[auth.oauth_server]` in `config.toml`):

1. **Authentication → URL Configuration → Site URL**: `https://myanteroom.com`.
2. **Authentication → OAuth Server**: turn on the OAuth 2.1 server, set the
   **Authorization Path** to `/oauth/consent`, and allow **dynamic client
   registration** (Claude, ChatGPT and Gemini register themselves).
3. The project must sign with asymmetric keys (ES256 or RS256), as the hosted
   API already requires.
4. **Authentication → Providers → Email**: keep **Secure email change** on and
   turn on **Secure password change**. A connected app's token is an ordinary
   session token to Supabase Auth itself; these make a password or email change
   need the seller's recent sign-in or email confirmation, so an app cannot take
   over the account.
5. **Authentication → Sign In / Providers → Email → Password Requirements**:
   turn on **Prevent use of leaked passwords** (also labelled **Leaked password
   protection**). This is plan-dependent; see the [owner security
   checklist](#owner-security-checklist).

A new app starts with **Marketplaces** at No access, and an app approved before
that area existed reads as No access too. Only when the seller sets it in
Settings → Agents (or on the approval page) can the app save marketplace drafts
(`save_marketplace_draft`) or also publish, update live listings and delist
(`publish_listing`, `send_unsent_edits`, `delist_listing`), each call naming
its marketplaces and carrying `confirm` (AGENTS.md, **Invariant**). These run
the same services as the app's own buttons. A connected app's request carries no
seller browser session, so its jobs use the seller's eBay and Etsy tokens, a
cloud session, or the seller's own Chrome through the hosted browser relay; when
none is connected the tool answers with the refusal the app would show (for
example, Connect Chrome first). Jobs it starts record `requested_by` =
`mcp:<app name>`.

App access is fail-closed: a token whose `client_id` has no explicit consent
approval row in `mcp_oauth_connections` is refused with `403` on `/api/mcp`.
Anteroom does not auto-provision a connection or read access for an unknown
app. The `/oauth/consent` page records the seller's chosen permissions before
Supabase authorizes the app, and existing connections with recorded rows keep
working. Once Supabase supports RFC 8707 resource indicators, also validate the
token audience against `https://myanteroom.com/api/mcp`; tokens carrying
`client_id` remain restricted to `/api/mcp` only.

Storage, Realtime and the change feed refuse any JWT with a `client_id` claim
(restrictive policies in revision `138d3602d2e2`), so an app cannot read or
delete photos directly. Its photo work through `/api/mcp` runs on the server key.

`POST /api/mcp/photo-uploads/{id}` is the one MCP path that carries no seller
session: `create_photo_upload_url` gives an assistant a single-use link for one
listing, and the request authenticates with that link's secret in
`X-Upload-Token` (only its SHA-256 is stored, revision `e4b8c2a91d07`). The
link is spent by `anteroom_private.consume_mcp_photo_upload` before the body is
read, expires after 15 minutes, and its photo is written on the server key
under that seller's own folder. Failed attempts are rate limited per client IP.

Roll out in this order: deploy the API first, so a token carrying `client_id`
is already refused everywhere but `/api/mcp`, then turn on the OAuth server. Try
it on Anteroom Staging before production. Turning the OAuth server off stops new
sign-ins; apps already signed in keep their tokens until they expire (an hour),
unless the seller disconnects them in Settings → Agents.

For official Google Connected Apps Platform submission, set
`ANTEROOM_GOOGLE_CONNECTED_APPS_VERIFICATION` to the JSON challenge object
issued by Google Connected Console; `GET /.well-known/google-connected-apps`
serves it unauthenticated with `200 OK` (`404` when unset).

## Owner security checklist

These settings belong in the owner's Supabase dashboard and GitHub environment,
not in the repository. Confirm them on the project that serves hosted
production (and staging) before public onboarding.

- **Leaked-password protection (plan-dependent).** In the Supabase dashboard,
  open **Authentication → Sign In / Providers → Email**, expand **Password
  Requirements** (the exact menu label varies by dashboard version), turn on
  **Prevent use of leaked passwords** / **Leaked password protection**, and
  save. Supabase checks new passwords against the HaveIBeenPwned Pwned
  Passwords API; this is available on the Pro plan and above. If the project's
  plan does not include it, record the gap and upgrade before public
  onboarding, and keep a strong minimum length and character requirement in
  the meantime. Do not mark the checklist item done until the dashboard shows
  the setting enabled.
- **Client-role table grants.** Revision `c8f4a2e9d613` revokes `anon`,
  `authenticated`, and `PUBLIC` table and sequence privileges on every Anteroom
  table in `public` (including `alembic_version`). Hosted API traffic uses
  `anteroom_api`; seller sessions use `anteroom_seller` with row security. The
  only retained client grant is `SELECT` on `seller_changes` for
  `authenticated`, which Supabase Realtime Postgres Changes needs until the
  installed iPhone app moves fully to Broadcast (target 2026-12-20, revision
  `26c67b32452c`). Supabase's `auth`, `storage`, `realtime`, and `vault`
  schemas are not touched. The revision also removes inherited default
  privileges for tables and sequences created by the migration role in
  `public`. If the deploy uses a different role than the one that holds
  Supabase's public default grants, revoke those defaults for that role too.
  After the deploy, Supabase Security Advisor should report no
  `anon`/`authenticated` grants or TRUNCATE warnings on Anteroom tables, and
  draft saves, photo uploads and live changes should still pass the release
  smoke checks.
- **Auth and storage toggles.** Keep **Confirm email**, **Secure email
  change**, and **Secure password change** on, and keep the
  `anteroom-photos` bucket private. Never put a service-role key on Fly.

## Audit

| Priority | State on 2026-11-03 | Still required |
| --- | --- | --- |
| 1: Remove avoidable load | Lease renewal no longer publishes `listings`. Saves and terminal task states still do. Seller A inventory list is about 1.3k drafts / 565 KB and took 7–71 s on 0.1.702. The list endpoint now closes its seller session before encoding that body. | Page or slim the inventory payload so the encode/send itself is cheap; measure again under generate. |
| 2: Size and separate execution | Routing across processes is implemented and tested. One shared CPU idle load about 0.17 after the 0.1.702 deploy. | Set `ANTEROOM_PROCESS_TOKEN` and apply `b6e2c4a81f09` before a second Machine. Cost options above are unchanged. |
| 3: Tune database access | Hosted pool is 8 plus 4 overflow, 3 s wait. SSE and inventory list release before long waits/bodies. On 0.1.708: inventory list ~2.1 s; idle draft GET p50/p95 571/698 ms; under two generates, overlapping draft GET p50/p95 1.8/5.8 s; QueuePool still timed out once—stack was suggestions nested settings while native form refreshes held checkouts across eBay/Chrome waits. Native `editor_form` now rollbacks before those waits. | Re-measure two concurrent generates after deploy; expect no QueuePool errors. Do not raise the pool further. |
| 4: Operational readiness | Request concurrency is explicit. Readiness exists and is not the only Machine's routing check. Seller asked to keep the existing database password (no rotation). | Dashboard review of plan, backups, Auth delivery, leaked-password protection, and storage egress. |
| 5: Release load | Partial on 0.1.702. Seller A Mac ChatGPT connected (`gpt-6.1-sol`). Two generate streams returned keepalives while draft reads continued. QueuePool still timed out under that overlap. One Mac worker still serves one hosted account. | Second seller ChatGPT on another Mac. Sustained session with zero QueuePool errors. Only then add a Machine (token + migration first). |

## Operator error emails

Every distinct error in the hosted app is captured for operator email to
`ccanizares@myanteroom.com` by
`anteroom/server/anteroom/services/error_alerts.py`, switched on by
`ANTEROOM_ERROR_EMAIL = '1'` in `deploy/fly/fly.toml`. Mail actually goes out
only once `ANTEROOM_ERROR_EMAIL_DAILY_LIMIT` is set as a Fly secret to a
positive daily allowance (it defaults to `0` and is not set in the repo).
Sandboxes and the Mac app never send.

**What is reported:** every WARNING and ERROR log from Anteroom, uvicorn and asyncio; a
route's unhandled exception and any 4xx or 5xx response (with method, route template,
Fly request id and seller id); uncaught thread and process exceptions; failed
draft tasks and generations; and browser crashes, unhandled promise rejections
and render failures from the web app (`POST /api/error-reports`, signed-in only).
Handled query and mutation failures use that endpoint too, even when the screen
shows its own error message. Marketplace offer preview refusals include the
scrubbed marketplace reason; all jobs transitioning to failed are logged.
Promotion checks report enabled rules more than 30 minutes overdue, including
previously connected sellers whose Chrome has disconnected. This monitoring
remembers sellers within the scheduler process; after a restart it starts
monitoring a seller when their capable Chrome connects again. A stopped process
cannot report its own outage. Reading the automation list also reports overdue
rules, even after a restart before Chrome reconnects. Background reports carry
the seller execution id.

Marketplace reporting applies to every operation through the Chrome bridge,
hosted Chrome reads, and direct eBay and Etsy API clients: listing, saving
drafts, updates, delisting, imports, sales reads, form inspection, offers and
other API operations. Rejected replies and unconfirmed results are logged even
inside HTTP 200 responses, including nested action results and individual bulk
API failures. Reports keep the operation, marketplace, error code and scrubbed
marketplace message; they never include the request payload, photos or order
records. Reporting does not retry an operation or change its result.
Form-fill entries marked failed, invalid, not found or uncertain are reported
even if another field succeeds. Entered values and selectors are excluded.

**Each email:** a subject with environment, severity, exception type and
message; then severity, time, fingerprint, occurrence count, code location,
logger, request, browser, release, Machine/region/process, the message, the
exception, the stack trace, and the same report as JSON. Credentials are masked
by `services/redaction.py` and SQL parameter values are removed.

**Noise control:** reports group by severity and fingerprint (exception type
plus code path, or call site and message shape). New errors are eligible
immediately and repeat errors batch hourly. Warnings batch hourly during a
rolling upgrade and every 24 hours after lifecycle activation.
Each message contains at most 20 groups; remaining groups stay pending. The
outbox keeps the latest scrubbed report and occurrence count for each group.

**Budget:** set `ANTEROOM_ERROR_EMAIL_DAILY_LIMIT` as a Fly secret (it is not
set in `deploy/fly/fly.toml`) to an operator-selected allowance within your
Resend plan's daily limit (for example, below 100/day on Resend Free, leaving
headroom for Supabase Auth emails, or higher on Resend Pro).
Its default is zero (`services/error_alerts.py`): retain reports without sending
until an allowance is configured.
Every delivery attempt, including failed or uncertain attempts, reserves one slot
in the rolling 24-hour budget before network activity. A quarter of the budget
(at least one slot) is reserved for errors. A shared 60/hour ceiling also
applies. Accounting and backoff live in `error_email_state`. Pending groups
and issue history live in `error_email_groups`. Both survive restarts and
are locked transactionally across Machines. Outbound HTTP requests never
hold a database connection. Only the API role can access this operator table;
seller and Supabase client roles have no access.

**Provider refusals:** a Resend `429` with `daily_quota_exceeded` or
`monthly_quota_exceeded` pauses all senders for 24 hours, retaining pending
reports. Other `429` rate-limit responses honor `Retry-After` (at least 5
minutes, capped at 1 hour). Permanent `4xx` errors (`401`/`403` invalid API key
or unverified sender domain, `422` validation errors) wait an hour; `5xx`,
timeouts, and a missing `ANTEROOM_RESEND_API_KEY` wait five minutes. No
shutdown flush bypasses the budget. If the process dies during a send, its
reservation remains charged; a 120-second lease prevents another sender from
immediately repeating it. An uncertain delivery can be repeated after lease
expiry, still charged against the budget.

**Seller feedback:** the MCP tool `send_feedback` (`services/mcp_feedback_tools.py`)
saves each item to the seller's `mcp_feedback` table (row security on), then,
on hosted with `ANTEROOM_ERROR_EMAIL = '1'` and outside a sandbox, emails it
to the same operator inbox as "Anteroom Feedback". It takes one slot from the
same rolling budget, leaves the quarter kept for errors, waits while the relay
is paused, and a relay refusal pauses every sender the same way. The send runs
after the call's database session closes, waits at most 15 seconds (10 per
SMTP step) and records `sent`, `failed` or `not_sent` on the row; a send that
finishes after the call answered is still recorded. Feedback is never retried.
Items with `delivery <> 'sent'` are read from Supabase when the relay is back.
The email holds the masked message, kind, seller id, token or app name, release,
environment and listing ID: no listing contents, photos, buyer data or tokens.
Each seller can send five an hour. The Mac app never sends: it saves the item
and gives the assistant a `mailto:` link to `support@myanteroom.com`.

**Operator status:** set `ANTEROOM_OPERATOR_USER_ID` to the operator's verified
Supabase user UUID. Only that signed-in seller sees Settings → General → Error
emails, showing budget use, pending occurrence count, the safe delivery failure,
last relay acceptance and next eligible attempt. `/api/error-reports/delivery`
returns no global mail details to other sellers. No report bodies are returned.
The request path still hands scrubbed reports to a bounded in-memory queue;
abrupt termination before persistence or a full queue can omit an email report.
Original application logs remain the diagnostic source; the status includes
the process's queue-drop count.

Promotion schedulers record a reason when a round is over 30 minutes late and
the observed reason changes. A busy job, a disconnected Chrome route, an
unclaimed round, a failed scheduler pass and a late start have separate labels.
The previous successful tick is scoped to this seller and scheduling process.
A restart or diagnostic-cache eviction resets that history. A settings read
before a known tick can report an overdue round with an unknown cause.

**Operator triage.** Complete the
[two-phase lifecycle rollout](error-email-storage.md#lifecycle-rollout)
before enabling triage. Use the operator's Supabase access token for the group API.
List responses default to open groups, most recently seen first. Use
`status=resolved` or `status=muted` for other groups, `sort=count` for
highest occurrence count first, and `limit`/`offset` to page through results.
See [error-mail storage](error-email-storage.md) for release ordering and
deployment details.

```bash
base='https://myanteroom.com/api/error-reports/groups'
# OPERATOR_ACCESS_TOKEN is the operator's current Supabase access token.
auth="Authorization: Bearer ${OPERATOR_ACCESS_TOKEN}"
curl -fsS -H "$auth" "$base?status=open&severity=ERROR&sort=count"

group="$base/ERROR/REPLACE_WITH_FINGERPRINT"
curl -fsS -X POST -H "$auth" "$group/resolve"
curl -fsS -X POST -H "$auth" -H 'Content-Type: application/json' \
  -d '{"duration_hours":168,"note":"Investigating recurring failure"}' "$group/mute"
curl -fsS -X POST -H "$auth" -H 'Content-Type: application/json' \
  -d '{"duration_hours":null}' "$group/mute"
curl -fsS -X POST -H "$auth" "$group/reopen"
```

Resolve records the running server release by default. To specify a release,
send JSON such as `{"resolved_release":"1.2.3"}`. Same, older, or unknown
releases keep the issue quiet. A newer comparable release reopens it.

**Delivery:** Resend HTTPS API (`POST https://api.resend.com/emails`,
redirects disabled so the bearer key is never forwarded), authenticated by the
Fly secret `ANTEROOM_RESEND_API_KEY`. No static egress IPs or SMTP relay rules
are needed across Fly regions.

- Verify `myanteroom.com` in Resend (SPF + DKIM DNS records).
- Set Fly secrets on `peaceful-meadowstone-6944`:
  - `ANTEROOM_RESEND_API_KEY` — Resend API key scoped to sending on `myanteroom.com`.
  - `ANTEROOM_ERROR_EMAIL_DAILY_LIMIT` — rolling 24-hour cap (keep headroom for Supabase Auth on Free's 100/day cap).
  - Optional: `ANTEROOM_EMAIL_FROM` (defaults to `alerts@myanteroom.com`), `ANTEROOM_OPERATOR_EMAIL` (defaults to `ccanizares@myanteroom.com`).

**Supabase Auth Custom SMTP (Resend):** Supabase's built-in Auth mailer is
rate-limited to 2 emails/hour and must be replaced before public onboarding. In
the Supabase dashboard (**Authentication → SMTP Settings**), enable **Custom
SMTP** with Resend on the same verified `myanteroom.com` domain:

- **Host:** `smtp.resend.com`
- **Port:** `465` (SSL) or `587` (STARTTLS)
- **Username:** `resend`
- **Password:** a Resend API key scoped to sending on `myanteroom.com`
- **Sender email:** `auth@myanteroom.com` (Sender name: `Anteroom`)
- Review **Authentication → Rate Limits** (`rate_limit_email_sent`) to match
  your Resend tier's sending allowance.

**Not covered:** the Mac app (its errors stay in Settings → Logs), the iPhone
app, the Chrome extension, the webhook relay, and errors that code catches
without logging outside the shared request, query, mutation and job paths.
Device failures returned to a hosted job are covered by the failed-job report;
standalone device crashes still need device-side reporting.

A response is slow after 5 seconds, except on routes that wait on something outside
Anteroom by design. `services/request_timing.py` names each by method and route
template: 60 seconds for one Chrome, cloud runner or AI provider check, 300 seconds
for marketplace commands, imports and AI model or photo work. Long polls add their own
wait. A relayed command or cloud execution is also allowed its caller's deadline plus
5 seconds; its slow line carries `deadline_s`. A new route that waits on an outside
service belongs in that table, or its normal waits reach the operator's warning email.

Slow response lines and failed request diagnostics use cumulative milliseconds across
this request's worker threads. `db_pool_wait_ms` times queue retrieval;
`db_acquire_ms` also includes opening a new DB connection when necessary.
`db_held_ms` spans acquisition through pool return and `db_sql_ms` measures driver
execution. For category tree cache misses, `db_read_ms` includes fetching and
materializing rows, and `encode_ms` covers building, encoding and hashing the response.
Overlapping phases are not additive. An absent field means the phase was not observed.
