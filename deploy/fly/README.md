# Anteroom hosted API on Fly.io

For current production requirements and known deployment gaps, follow
[the Fly.io and Supabase operating guide](../../docs/hosted-production.md).
The incremental feature descriptions below include earlier rollout stages;
the hosted entry point's registered routes define the current API surface.

This deploys `anteroom.hosted:app`, not the desktop API. The cloud UI provides email-and-password accounts (sign in, create account, password reset) and private draft inventory, General listing fields and photos. `GET /api/health` is public; `/api/account` and every `/api/drafts` route
require a verified seller session. Job and marketplace routes are not exposed. Chrome, Keychain
and desktop timers do not run in this container.

## Automatic deploys

`.github/workflows/deploy-hosted.yml` deploys pushes to `main` once CI
passes on them, with a 45-minute cooldown between automatic deploys
(`vars.DEPLOY_COOLDOWN_MINUTES`, default `45`) so rapid merge bursts batch into
one rollout instead of replacing Machines and clearing `/tmp` photo caches on
every pull request (#2519). It ships the newest commit on `main`'s first-parent line, from
the commit whose CI started it up to the tip, that passed CI and has no notes
left in `changelog.d/` (the `Release Anteroom` commit the Version workflow
pushes next ships that code with its version). A later run never picks an
older commit, so CI runs that finish out of order or a re-run can never put
older code over newer code, and a busy stream of merges still deploys the
newest tested one (`.github/scripts/deploy-gate.py`). Automatic and scheduled
runs skip when production already runs that commit (or a descendant of it) or
deployed within the cooldown window; a twice-hourly scheduled sweep
(`17,47 * * * *`) ships accumulated batches once the cooldown ends. A manual
run (**Deploy hosted → Run workflow**) checks CI on the tip and `production-hold`
the same way, but bypasses the cooldown and already-deployed check so operators
can deploy or redeploy immediately. When no such commit exists it skips,
successfully and with a notice. Only runs that will deploy queue for the
one-at-a-time deploy slot, so a failed CI on `main` never displaces a waiting
deploy.

Then, in order, it:

1. checks that CI passed on every merge on `main` since the commit production
   runs, since CI on `main` checks only what each merge changed
   (`.github/scripts/wait-for-tested-code.py`). Production's commit is the
   last successful run's `Deployed commit` notice, looked for in the newest 300
   successful runs (skipped and deferred runs succeed too). When the notice
   is older than that, the run reads the version production reports and
   counts merges from the oldest commit on `main` at that version, which can
   only check more merges; if it cannot read or place that version it fails
   and deploys nothing. Only a repository whose deploys never recorded a
   commit checks the nearest merge alone. A failed merge stops every deploy until its CI passes
   on a re-run or the failure is fixed. When CI is still queued or running on
   one of those merges, the run ends there as **deferred** (a "Deploy
   deferred" notice naming the commits, nothing built, migrated or rolled
   out, no alert): each CI run on `main` that passes starts its own deploy
   run, so the one that finishes last ships. A run started by hand waits up
   to 40 minutes instead;
2. builds the image on Fly's remote builder and pushes it with the label
   `v<version>-<commit>` (`flyctl deploy --build-only --push`);
3. applies pending Alembic revisions with the migration login
   (`alembic upgrade head`, `sslmode=verify-full` against the bundled CA),
   retrying the first connection for a couple of minutes when the session
   pooler is full;
4. re-imports the shared category trees unless the database already holds
   exactly the rows of `anteroom/data/category-trees-seed.json.gz`
   (`category-trees.sh import --if-changed` compares them row for row);
5. deploys the image built in step 2 (`flyctl deploy --image`);
6. waits for `https://myanteroom.com/api/health` to report the new version
   and `/api/ready` to confirm the schema;
7. checks that every Machine in every process group (`flyctl machines list`)
   is started on the new image label, since the public URL reaches only the
   web Machines (`.github/scripts/check-fly-machines.py`);
8. records the commit it shipped as a `Deployed commit` notice.

Failed CI on any of those merges or a failed build stops the run before the database
changes, and a failed migration stops it before Fly is touched. Run it by hand from the Actions tab
(**Deploy hosted → Run workflow**) to redeploy `main`.

It uses the `production` GitHub environment, which only `main` may deploy
from:

| Name | Kind | Value |
| --- | --- | --- |
| `FLY_API_TOKEN` | environment secret | Fly deploy token scoped to this app (`fly tokens create deploy`) |
| `ANTEROOM_MIGRATION_DATABASE_URL` | environment secret | Migration login, session pooler (port 5432) URI |
| `SUPABASE_PUBLISHABLE_KEY` | repository variable | Public publishable key baked into the web build |

The migration URI stays in GitHub; Fly never receives it. Revisions that need
a drained database (see `docs/hosted-production.md`, section 4) still apply
automatically, so check for active work before merging one.

## Hosted release owner

The repository owner owns routine hosted releases. To hand off, set the repository variable
`HOSTED_RELEASE_OWNER` to the accepting operator's GitHub login before merging.
The owner follows **Deploy hosted** through seller verification and the first 15 minutes
of traffic. A failed deploy opens a GitHub issue mentioning that login with the candidate,
failed step, run attempt and this runbook. Enable mention notifications for that account.
An early main-CI blocker also opens one deduplicated read-only summary issue mentioning
that login (`Report hosted deploy blocker`, see
[docs/ci.md](../../docs/ci.md#hosted-deploy-blocker-report)).
The release repair bot can investigate separately.

**Before merge.** Keep routine releases automatic. For a migration that may block seller
writes, a scheduler handoff that may interrupt an external action, or a destructive schema
change, record the release owner's approval on the PR before queuing. Rehearse the change in
the hosted sandbox on disposable data from the previous schema. Exercise the previous web
and worker versions during migration. For scheduler changes, interrupt an in-flight sandbox
job and verify the resulting draft and job state, including that an uncertain marketplace
write is never sent again. Record the recovery choice and the baseline for affected routes.

**Seller verification.** Configure one confirmed, dedicated production seller with empty
inventory, no marketplace connections, no paired Chrome and no automations enabled.
Store its email, password and Supabase user UUID as the `HOSTED_SMOKE_ACCOUNT` JSON secret
(keys `email`, `password`, `user_id`) in GitHub's production environment. Grant ordinary
seller access. Each run verifies the account, reads inventory, saves a unique marker to
the same internal draft and reopens it. Leave this one draft in place between releases.
A failed readback after the traffic switch means the candidate may already be serving.
Check live version, Machine images and schema before deciding how to recover.

Create or replace that seller with Supabase's supported tools only: **Authentication → Users →
Add user** in the dashboard, or the Auth admin API, with the email marked confirmed. Do not
insert rows into `auth.users` or `auth.identities` by SQL: those tables are Supabase's own and
their shape changes between Auth versions. (The replacement made on 1 December 2026 was
inserted that way because sign-up is disabled and no admin key was at hand; treat that as a
one-off, and recreate the account through the dashboard if it ever misbehaves.) Generate the
password where it is stored, set the secret from standard input (`gh secret set
HOSTED_SMOKE_ACCOUNT --env production`), and keep the password, its hash and any session
token out of issues, pull requests, logs and chat. Use an address under `example.invalid` so
no mail can ever be sent to it. Before deleting test accounts in bulk, check this one is not
in the selection: without it every deploy fails at its last step, after the rollout.

**After rollout.** In Fly metrics and application logs, compare the first 15 minutes with
the preceding 15 minutes for HTTP 5xx, inventory and draft-save p95, database checkout
timeouts, and age of the oldest waiting draft job in the worker. Record the request counts
and both windows in the release issue or PR. Mark low-volume or unavailable measurements
explicitly. Investigate failed saves, persistent errors or an increasing queue immediately.
If sellers are affected, pause **Deploy hosted**, identify the previous compatible image,
and follow the rollback procedure below. Keep the owner assigned until seller readback and
worker progress recover. Re-enable deployments for the tested fix and verify that release.

## Rollback and expand/contract

Migrations run before the new image starts, and the image before it keeps
serving until the new one is healthy, so every revision must work with the
code one release behind it. Change the schema in two releases:

1. **Expand.** Add the new table, column or index (nullable or with a
   default) and ship the code that writes and reads it. Keep the old one in
   place.
2. **Contract.** Drop or rename the old column, table or constraint only in a
   later release, after the release that stopped using it is live. A
   destructive change always waits one release behind the code that stops
   using it. Any revision that drops a column, table or function in
   `upgrade()` (`op.drop_column`, `batch_op.drop_column`, `op.drop_table`, or
   raw SQL `DROP COLUMN` / `DROP TABLE` / `DROP FUNCTION`) must declare a
   module-level `CONTRACT_AFTER` naming the earlier PR or release that stopped
   using the object (for example, `CONTRACT_AFTER = "#1234"`). CI enforces this
   in `anteroom/server/tests/test_migration_locking.py`; dropping an index does
   not break older queries and does not require the marker.

To roll back the code, redeploy the previous image by its label. Labels are
`v<version>-<first 8 characters of the commit>`, as the **Build the image**
step prints (`flyctl releases --image --config deploy/fly/fly.toml` lists
recent ones):

```sh
fly deploy . --config deploy/fly/fly.toml --ha=false \
  --image registry.fly.io/peaceful-meadowstone-6944:v<previous version>-<commit>
```

Alembic revisions are not rolled back. The older image serves the expanded
schema because of the rule above, but `/api/ready` answers
`schema_mismatch` until a fixed release (a new commit on `main`) deploys, so
fix forward rather than downgrading the database. Pause automatic deploys
(disable the **Deploy hosted** workflow) while production runs a rolled-back
image, or the next push to `main` replaces it.

## Manual deploy

From the repository root, after signing in to Fly:

```sh
fly deploy . --config deploy/fly/fly.toml --remote-only --ha=false \
  --build-arg VITE_SUPABASE_PUBLISHABLE_KEY="$VITE_SUPABASE_PUBLISHABLE_KEY"
fly status --config deploy/fly/fly.toml
fly apps open /api/health --config deploy/fly/fly.toml
```

The Dockerfile path is relative to the configuration directory; the build
context is the repository root. The allowlist in `.dockerignore` excludes
local data, photos, databases, credentials, tests and the extension.

The configuration runs two process groups from one image. `app` (role `web`,
one performance CPU, 4 GB — raised from 2 GB as an incident mitigation on
2026-11-22, #1816) serves HTTPS with a health check and is kept running
(`auto_stop_machines = 'off'`, `min_machines_running = 1`). `worker` (role
`worker`, two shared CPUs, 4 GB (Fly caps a shared Machine at 2 GB per CPU) — raised from one CPU and 2 GB as an incident mitigation on
2026-11-29, #2377, pending the root cause in #2358) has no public service and runs the draft worker,
scheduled automations, offer checks, the job watchdog, sales sync, Plaid expense
sync, and cloud marketplace sale checks and promotions. Machines without
a service are never auto-stopped. Supabase's project URL is
public configuration. No database password, service-role key, provider key or
seller data is needed for this first deployment. Later hosted data routes
require the remaining cloud work in `docs/cloud-architecture.md`.

The root URL and built `/assets/` files serve the public sign-in UI. All data
routes require bearer authentication. Open `/api/health` to check the service.
The cloud build is a separate entry point, not the desktop interface.

## Region

The API runs in Fly's supported `sjc` (San Jose) region. Supabase is in AWS
us-west-2 (Oregon); a production `SELECT 1` measured about 27 ms on 2026-11-02.
Fly rejects new Seattle Machines because `sea` is deprecated, so do not set
`primary_region` to `sea` or try to clone the running Machine there.

Before changing regions, confirm the destination accepts new Machines and
measure database latency there. Keep the existing healthy Machine until a
replacement passes health checks. Changing `primary_region` alone does not
move a running Machine.

## Shutdown during deployments

Fly sends SIGTERM with a 300-second grace period. On the signal, the web
Machine keeps its listening socket open for 10 seconds (`hosted_server.CUTOVER_DRAIN_S`)
while answering with `Connection: close` so Fly's edge proxies finish
converging to the new Machine without hitting refused connections or 503s (#2519).
At the same time, the Machine releases its Mac and Chrome routes (and refuses to
re-claim them while draining, replaying late polls to the new Machine once it
claims them and returning `204` immediately on idle long-polls), the draft
worker stops claiming tasks, and Auto-Relist and scheduled publishing start no
new listing. A relist or scheduled publish already talking to a marketplace gets
up to 75 seconds to finish while this Machine keeps renewing the scheduler lease,
so the new Machine does not start its schedulers until the old one hands over.
Then the schedulers stop and the lease is released.
After the 10-second cutover drain, Uvicorn closes the listening socket and
allows active requests 120 seconds to finish. After that the
app waits, side by side, up to 120 seconds for the handoff and up to 120
seconds for the draft worker to save its current draft, then stops the
background loops (up to 20 seconds), which keeps the whole stop under 300
seconds (10 + 120 + 120 + 20 = 270 s). This also drains draft work whose browser has disconnected. Work that exceeds
the grace period remains protected by its expiring lease and is never marked
complete or replayed automatically. The seller must review the saved draft and
retry interrupted work. A new web version offers a Reload app button instead
of automatically reloading an open editor.

## Shared category trees

The six category trees are shared reference data, not seller rows. The runtime
role can only read them. Load or refresh them from the bundled seed with the
migration login, after migrations and whenever `data/category-trees-seed.json.gz`
changes:

```sh
export ANTEROOM_MIGRATION_DATABASE_URL='<migration login session-pooler URI>'
cd anteroom && ./scripts/category-trees.sh import --database-url-env ANTEROOM_MIGRATION_DATABASE_URL
```

The command takes the URL from that variable so it never appears in arguments or
output. It replaces both tables in one transaction. The web app offers category
pickers only once all six trees are complete.

Each seller's category search index is built in the background on first use and
kept in memory (about 250 MB on disk and up to roughly 575 MB while building).
Until it is ready, search uses the verified whole-word fallback. The worker
Machine that builds it has 4 GB (temporarily, #2377). One shared category index is needed before many sellers use the
web app at once.

## Backfill cache headers on stored photos

Older originals and thumbnails in the private `anteroom-photos` bucket
were uploaded with `Cache-Control: no-store`. The backfill lists objects
through the Storage API, then uses a same-key server-side copy to replace the
cache policy. The operator machine transfers zero photo bytes. Supabase
updates the backing S3 object and its Storage catalog through the copy
operation. Smart CDN can take up to 60 seconds to invalidate cached metadata.
[Supabase copy metadata fix](https://github.com/supabase/storage/pull/1111),
[Smart CDN](https://supabase.com/docs/guides/storage/cdn/smart-cdn).

Run from the operator machine with Anteroom's Python environment. Set
`SUPABASE_URL` and `SUPABASE_SERVER_SECRET_KEY` for that project in the
environment. The script uses the same secret API key as the hosted worker.

```sh
cd anteroom
.venv/bin/python scripts/backfill-storage-cache-control.py --limit 100
```

The default is a dry run. Test an apply on a throwaway private bucket with
`--bucket` first. Upload a small image with `no-store` as a signed-in test
seller. After the copy, check the Storage ID and owner. Use an authenticated
object GET to verify the cache header, MIME type and bytes. Fetch the same
fresh signed URL twice to check the CDN's cache status.

Use an unversioned bucket of immutable-key objects. Pause uploads, edits,
deletes and worker writes to the target bucket and drain in-flight writes for
the duration of an apply. A same-key copy is an upsert, so it can race with
deletion when writers are active.

```sh
# In the approved maintenance window, apply to the first 100 scanned objects.
.venv/bin/python scripts/backfill-storage-cache-control.py \
  --apply --limit 100 --checkpoint ~/.anteroom-photo-cache-cursor.json
# Resume with the same settings to scan the rest.
.venv/bin/python scripts/backfill-storage-cache-control.py \
  --apply --checkpoint ~/.anteroom-photo-cache-cursor.json
```

`--cache-control` defaults to `max-age=31536000`. `--batch-size` controls
the page size (100 by default, up to 1,000). The script copies one object at a
time and retries transient requests up to twice. A failure exits nonzero and
leaves the cursor at the last completed page. Rerunning skips objects that
already carry the target policy. `--limit` counts every scanned object,
including skips, and the counters reset each run. The script removes its
checkpoint when it reaches the end of the bucket. Keep the checkpoint private
because Supabase's opaque cursor can encode an object key.

## Postgres connection

Use separate migration and runtime logins. Apply the canonical Alembic history
with the migration login; never stamp a freshly created Supabase database or
replace the history with SQL copied into the dashboard.

The runtime login must be unprivileged with NOINHERIT, have no direct table
privileges, and be able to SET ROLE to `anteroom_seller`. Hosted work must use
`SellerDatabaseSession`, which sets the transaction role and verified owner.
Do not give Fly the migration account's password.

Use the transaction-pooler runtime URI (port `6543`) with `sslmode=verify-full` and
`sslrootcert=/app/supabase-prod-ca-2021.crt` on Fly. The image includes Supabase's
public root CA, downloaded over HTTPS from the same URL used by its dashboard:
https://supabase-downloads.s3-ap-southeast-1.amazonaws.com/prod/ssl/prod-ca-2021.crt
This is a public certificate, not a private key. Renew it if Supabase rotates
the issuer. Supply the runtime URI via Fly secrets as `ANTEROOM_DATABASE_URL`;
never put the URI or its password in fly.toml, source, logs or the frontend.

Keep the migration login on the session pooler (port `5432`).

The hosted process keeps a small SQLAlchemy pool (8 connections, 4 overflow)
to the transaction pooler and disables psycopg prepared statements. A new
client connection measured about 800 ms from San Jose; reusing one measured
about 70 ms, which was faster than session mode or a direct connection on
2026-11-03. The pool waits at most three seconds for a free connection. Desktop
and test processes still use `NullPool`. Supabase still enforces its own
connection limit. On that date the database reported 60 `max_connections` and
about 40 sessions already in `pg_stat_activity`, so this process stays within a
budget of 12. A second process needs its own budget before it is added.

The hosted API exposes only draft inventory and its General fields/photos. Full Mac inventory import and marketplace actions remain separate increments.

The migration-version table intentionally has RLS enabled without a permissive
policy: only its migration owner may read or change it. Supabase may report
this as an informational [RLS enabled without policy](https://supabase.com/docs/guides/database/database-linter?lint=0008_rls_enabled_no_policy)
notice. Do not add a client policy to silence that expected notice.

Revision `c8f4a2e9d613` revokes `anon`, `authenticated`, and `PUBLIC` table and
sequence grants on Anteroom's public tables and removes inherited default
privileges for the migration role. Keep the migration login as the role that
creates hosted tables so future tables do not inherit broad Supabase client
grants. `authenticated` keeps only `SELECT` on `seller_changes` until Realtime
Postgres Changes is removed after the iPhone app moves to Broadcast
(2026-12-20 target). See the [owner security
checklist](../../docs/hosted-production.md#owner-security-checklist).

## Cloud sign-in and drafts

The Docker build embeds Supabase's project URL from `[build.args]` and the
publishable key passed with `--build-arg`. Set `VITE_SUPABASE_PUBLISHABLE_KEY`
in your shell before deploying. The key is public browser configuration, but
keys are still kept out of the repository. Never use a service-role or secret
key there. The final image serves the cloud Vite bundle from `/app/web`.
Desktop builds still use `index.html`; cloud builds select `cloud.html` with
`ANTEROOM_HOSTED_BUILD=1`.

Configure Supabase Auth's Site URL and allowed Redirect URL to the Fly origin.
Sellers sign in with an email and password. New accounts confirm their email
first (Supabase's **Confirm email** stays on); a confirmation link only has to
be opened, after which the seller signs in with the password anywhere. Password
reset links use PKCE: open the link in the browser that asked for it, which is
why the Mac app sends resets to the default browser. Supabase
manages session storage and refresh; the backend independently verifies every
access token. API responses are not cached, and signed-out account UI state is
discarded. Uvicorn access logs are disabled so callback codes do not enter logs.
Supabase's default mail service is limited to 2 emails/hour; configure
Supabase Auth **Custom SMTP** with Resend (`smtp.resend.com`, port `465`/`587`,
username `resend`, sender `auth@myanteroom.com`) before public onboarding. See
[the Fly.io and Supabase operating guide](../../docs/hosted-production.md#operator-error-emails)
for Resend domain verification and Fly secrets (`ANTEROOM_RESEND_API_KEY`,
`ANTEROOM_EMAIL_FROM`, `ANTEROOM_ERROR_EMAIL_DAILY_LIMIT`).
Also turn on **Prevent use of leaked passwords** under **Authentication →
Sign In / Providers → Email → Password Requirements** (plan-dependent; see the
[owner security
checklist](../../docs/hosted-production.md#owner-security-checklist)).

Signed-in sellers can create a draft, edit its title and notes, explicitly save,
and reopen it. Inventory starts with the 100 most recently updated drafts and supports search and Load more. Saves
include the last server timestamp; a stale edit returns 409 and retains the
unsaved text until the seller reloads. Non-draft records are not exposed.

Draft text uses the seller-owned `conversations` table; General fields and photos use the canonical listing revisions and photo metadata. The request
contract accepts no owner, client-selected record ID, status, parent ID, file
path, history pointer or marketplace action. It starts no timers and does not expose settings or operational JSON. Only the current, same-owner, same-draft revision is used for General values. The remaining file and historical-reference audit still gates other capabilities.

The container's runtime directory is under the non-root user's home, not the
root-owned application source. It holds only ephemeral runtime directories in
this increment; draft data lives in Postgres. The API dependency refuses local
SQLite if the cloud database is missing.


## Seller email alerts

Seller alert delivery is off unless a seller opts in under Settings → Notifications.
The hosted worker checks due accounts for sales and listing alerts. The hosted
web process handles settings, test emails and signed one-click unsubscribe. Local
mode and sandboxes disable Resend delivery.

Enable delivery by configuring these variables on the hosted app so both
process roles receive them. Seller alerts use the same Resend API key as
operator email. Set the seller From address on a domain that key can send
from. The seller limit defaults to zero and covers test emails and automatic
alerts. Choose a limit that leaves room within the shared Resend quota for
operator and account email.

- `ANTEROOM_RESEND_API_KEY`
- `ANTEROOM_SELLER_EMAIL_FROM` (for example `Anteroom <alerts@myanteroom.com>`)
- `ANTEROOM_SELLER_EMAIL_REPLY_TO` (optional)
- `ANTEROOM_SELLER_EMAIL_DAILY_LIMIT` (rolling 24-hour maximum)
- `ANTEROOM_SELLER_EMAIL_UNSUBSCRIBE_SECRET` (at least 32 random bytes, shared across hosted processes)

The seller-scoped `anteroom_private.seller_email_address()` function must be
owned by a role that can read `auth.users.email` and `email_confirmed_at`. Check
on a throwaway hosted account with a verified address. On staging, set a small
daily limit and use **Send test email** to verify receipt, DKIM and the one-click
unsubscribe headers before enabling a production budget. Set the daily limit to zero to pause delivery. Anteroom
stores event references and send outcomes and omits message bodies and
destinations from its delivery records.

## Seller iPhone push notifications

Seller push is off unless a seller opts in under Settings → Notifications and
registers an iPhone. Notifications never run marketplace actions and keep
secrets out of the payload. Tokens are deleted on sign-out,
account deletion, and APNs invalid-token responses; the hosted worker checks
enabled sellers and sends through Apple's HTTP/2 APNs API.

Enable delivery with a token-based APNs key (`.p8`) for the app's bundle ID.
Set **Push Notifications** on the App ID for `com.btxbtwn.anteroom` in the Apple
Developer portal before archiving a build with push enabled.

- `ANTEROOM_APNS_KEY_ID` — APNs key ID (`AuthKey_<id>.p8` filename id)
- `ANTEROOM_APNS_TEAM_ID` — Apple Developer team ID
- `ANTEROOM_APNS_KEY_P8` — the `.p8` private key PEM contents
- `ANTEROOM_APNS_BUNDLE_ID` — optional, defaults to `com.btxbtwn.anteroom`
- `ANTEROOM_APNS_ENVIRONMENT` — `production` for TestFlight/App Store, `sandbox` for debug builds

The push scheduler starts only when all required values are set and sandbox mode
is off. Without them, Settings → Notifications reports push sending as
unavailable and preferences remain stored.

## Private draft photos and General fields

Apply the canonical Alembic head before deploying. Revision `c25ff7e26196`
creates a private `anteroom-photos` bucket on Supabase and restrictive owner
policies on `storage.objects`. On SQLite and ordinary Postgres, which do not
have Supabase's managed `storage` schema, the revision leaves storage unchanged.
Do not expose this bucket publicly or add service-role credentials to Fly.

Supply `SUPABASE_PUBLISHABLE_KEY` to the hosted process (the same public key
used by the browser build, through Fly secrets or deployment environment).
Storage calls use that public key and the request's verified seller JWT.
No elevated storage token is used. Objects live at
`<verified-user-id>/<server-created-draft-id>/<random-id>.jpg`.

Revision `3f6a9d2c7b14` lets the same bucket take listing videos
(`<verified-user-id>/<draft-id>/<random-id>.video`, MP4, MOV and the other
formats Etsy accepts) up to 150 MB, eBay's limit. Raise the Supabase project's
global upload limit (Storage settings) to at least 150 MB as well.

AI Studio calls Photoroom's Image Editing API. On hosted, set
`ANTEROOM_MANAGED_PHOTOROOM_KEY` (see **Managed Photoroom** below) so accounts
use Anteroom's Photoroom key with no per-seller setup. Without that secret,
sellers paste their own key into Settings → Providers (Vault slot
`photoroom-api-key`). The desktop Mac app always uses the seller's Keychain key.

Uploads are streamed with a 10 MB limit and accept JPEG, PNG and WebP up to
25 megapixels. The server normalizes orientation, strips metadata and resizes
to at most 2400 pixels before storing a JPEG. Each draft accepts 30 photos.
The parent draft is locked during attachment, so simultaneous requests cannot
exceed the count. A failed metadata commit triggers best-effort object cleanup;
rare failed cleanup can leave a private unreferenced object for later maintenance.
Photos save independently of the explicit Save draft action. Reads and removals
check both the seller and parent draft; image bytes require bearer authentication
and reach the browser as temporary blob URLs, revoked when the view closes.

General edits create canonical `ListingRevision` records and update `Listing`
inside the same optimistic timestamp transaction as title and notes. The API
accepts only typed General fields, never arbitrary listing JSON or history IDs.
Legacy revision pointers must match the same seller and draft before reading.
Desktop and cloud General editors share the field definition and section rules.
Search runs on seller-owned draft titles; Load more pages through 100 rows.
Active/sold inventory, importing Mac data, generation and marketplace tabs are
not enabled by this increment.

Before accepting public users, test in two real browser accounts: upload a photo,
save fields, reopen after reload, then confirm the other account cannot load or
remove the first account's photo. Automated tests exercise the same ownership
boundaries with real Postgres sessions; Storage HTTP transport is replaced locally.


## Account deletion

Revision `7c3e9a1d5b20` adds the private functions that let a seller delete
their own account (see [account deletion](../../docs/account-deletion.md)).
They delete from `auth.users` and `vault.secrets` and read `storage.objects` as
the migration account, so run migrations as `postgres` on Supabase as before. No
new secret is needed. If that account lacks those privileges, deletion answers
503 and deletes nothing; check with
`SELECT has_table_privilege('auth.users', 'DELETE')` as the migration account.


## Desktop Chrome connection

The hosted header offers Connect Chrome for Bridge 0.2.38 or later. This is a
browser-local consent flow, not a server credential or a marketplace job. Users
must load/reload the updated extension and refresh the page before connecting.
See [the protocol and manual test](../../docs/cloud-extension.md).


## Managed AI (hosted OpenRouter models)

Setting `ANTEROOM_MANAGED_OPENROUTER_KEY` via Fly secrets switches the hosted
web and iOS workspace to platform-managed OpenRouter models with zero
per-account provider setup:

```sh
fly secrets set --config deploy/fly/fly.toml \
  ANTEROOM_MANAGED_OPENROUTER_KEY="<openrouter-api-key>"
```

Optional overrides:

- `ANTEROOM_MANAGED_MODEL`: Default OpenRouter model slug for photo analysis, listing generation, size tags, assistant, and sold comps (defaults to `google/gemini-3.5-flash-lite`).
- `ANTEROOM_MANAGED_REASONING`: Reasoning effort for the default model (`minimal`, `low`, `medium`, `high`, `xhigh`, `max`, or `none`/`off` to omit; defaults to `minimal`).
- `ANTEROOM_MANAGED_FIELD_EDIT_MODEL`: OpenRouter model slug for chat edits and automatic marketplace/Etsy field fills (defaults to `anthropic/claude-haiku-5.5`).
- `ANTEROOM_MANAGED_MEASUREMENT_MODEL`: OpenRouter model slug for yardstick measurement reading (defaults to `openai/gpt-6.2-sol`).

When `ANTEROOM_MANAGED_OPENROUTER_KEY` is set, `/api/runtime` advertises the
`managed_ai` feature, hosted clients hide Settings → Providers and the composer
model picker, provider/key mutation endpoints reject writes with `403`, and all
hosted photo reading, drafting, field filling, measurement reading, comp search,
and assistant requests use the managed OpenRouter models without exposing the
key. The local desktop app is unaffected and continues to support local provider
sign-ins and API keys.


## Managed Photoroom (hosted AI Studio)

Setting `ANTEROOM_MANAGED_PHOTOROOM_KEY` via Fly secrets switches hosted AI
Studio to Anteroom's Photoroom account with zero per-seller Photoroom setup:

```sh
fly secrets set --config deploy/fly/fly.toml \
  ANTEROOM_MANAGED_PHOTOROOM_KEY="<photoroom-api-key>"
```

When that secret is set, `/api/runtime` advertises `managed_photoroom`, AI Studio
always uses the platform key (seller Vault Photoroom keys are ignored),
PUT/DELETE `/api/settings/photoroom` return `403`, and Settings does not offer a
Photoroom key field. The desktop Mac app is unaffected and keeps Keychain BYOK.
Edits are billed to the Photoroom account behind the managed key.

### Per-seller usage (beta invoicing)

When managed OpenRouter and/or Photoroom keys are set, each successful call is
recorded against the seller who made it. OpenRouter costs come from the
provider's `usage.cost`. Photoroom uses `ANTEROOM_PHOTOROOM_COST_USD` for a Plus
edit (default $0.10). A plain solid-background cutout uses the Basic endpoint
and costs one fifth of that rate (default $0.02).

Set `ANTEROOM_OPERATOR_USER_ID` to your Supabase user id, then export:

```sh
# JSON totals + events for the last 30 days
curl -sS -H "Authorization: Bearer <operator-access-token>" \
  "https://api.myanteroom.com/api/operator/usage"

# CSV for a date range
curl -sS -H "Authorization: Bearer <operator-access-token>" \
  "https://api.myanteroom.com/api/operator/usage?since=2026-11-01T00:00:00Z&until=2026-12-01T00:00:00Z&format=csv" \
  -o anteroom-api-usage.csv
```

Or via the CLI against a signed-in operator session:

```sh
anteroom api request GET /api/operator/usage --query format=csv
```

### Subscription tiers & Smart Credits

Hosted accounts default to the **Free** tier (10 distinct items listed/month, 25 one-time starter Smart Credits) unless assigned a paid or internal tier in `seller_plans` or matched by `ANTEROOM_UNLIMITED_EMAILS` (comma-separated emails; defaults to the two approved owner accounts). Local desktop accounts are never metered or limited.

All paid tiers include unlimited new items and cross-listing, plus core post-sale auto-delist and quantity sync. Monthly Smart Credit allowances are 50 for Lister, 400 for Growth, 900 for Pro, and 1,400 for Business. Growth uses the existing `starter` plan ID. Pro ($59.99/mo) and Business ($99.99/mo) also include marketplace growth automations (sharing, auto-offers, auto-relist/eBay auto-recreate, scheduled automations), Plaid expense sync, and MCP access.

The revised starter balance includes only Free-plan credits recorded after the ledger upgrade. It carries across months and plan changes. Refunds go back to the balance charged for the original action.

Yardstick measurement reads meter 4 Smart Credits (only when a yardstick photo is detected, refunded on failure) and standalone price-drop comp refreshes meter 2 Smart Credits (refunded on failure or empty results).

**Enforcement status:** Tier visibility, operator plan assignments (`seller_plans`), and monthly usage/refund metering (`plan_usage_events`) are active, while **cap enforcement is OFF by default** (`PLAN_LIMITS_ENFORCED = False` in `anteroom/server/anteroom/services/subscriptions.py`) across hosted web, iPhone/API, MCP, and background processing. No seller is blocked with HTTP `402` while enforcement is off, and there is no live environment flag to flip caps on without a release.

**Activation prerequisites** before a future release sets `PLAN_LIMITS_ENFORCED = True`:

1. **Working upgrade path:** Ship self-serve checkout/billing (or an explicitly approved upgrade flow) reachable directly from **Settings → Usage**, and ensure iPhone/API `402` guidance points sellers to a real path rather than a missing screen.
2. **Rollout approval & existing-account assignments:** Get explicit owner approval on rollout timing and assign any comped/paid plans for existing hosted beta accounts before enabling enforcement.
3. **Verified operator & owner rows:** Confirm `ANTEROOM_OPERATOR_USER_ID` is set on Fly and `GET /api/operator/plans` shows `plan_id = "unlimited"` rows in `seller_plans` for both approved owner UUIDs (so non-JWT paths such as MCP personal access tokens and background workers stay unlimited even if the migration's `auth.users` seed was skipped).
4. **Dedicated release PR:** Flip `PLAN_LIMITS_ENFORCED = True` only in that approved release PR with updated Settings copy and end-to-end upgrade verification. Update the plan price, trial, next renewal, refund and cancellation terms (`docs/billing-terms.md`, `billing_terms()` in `services/subscriptions.py`, and the web/iPhone term tests) in the same release so sellers see real billing terms before any payment.

Operators (`ANTEROOM_OPERATOR_USER_ID`) can inspect and assign plans:

```sh
# List assigned plans and current-month usage (includes limits_enforced status)
curl -sS -H "Authorization: Bearer <operator-access-token>" \
  "https://api.myanteroom.com/api/operator/plans"

# Assign a seller to a tier (free, lister, starter [Growth], pro, business, unlimited)
curl -sS -X PUT -H "Authorization: Bearer <operator-access-token>" \
  -H "Content-Type: application/json" \
  -d '{"plan_id":"pro","billing_interval":"monthly","note":"Beta subscriber"}' \
  "https://api.myanteroom.com/api/operator/plans/<seller-user-id>"
```

## Public landing analytics & search verification

Optional environment variables configure public-landing telemetry and HTML site-verification tags on `myanteroom.com`. All are off by default; when enabled, GA4 and Microsoft Clarity load **only** on the signed-out landing page (never inside signed-in seller workspaces, local dev, or sandboxes), and the hosted CSP widens only for the enabled provider(s):

- `ANTEROOM_GA4_MEASUREMENT_ID`: Google Analytics 4 measurement ID (`G-...`).
- `ANTEROOM_CLARITY_PROJECT_ID`: Microsoft Clarity project ID.
- `ANTEROOM_GOOGLE_SITE_VERIFICATION`: Optional `<meta name="google-site-verification">` token (if not using DNS TXT).
- `ANTEROOM_BING_SITE_VERIFICATION`: Optional `<meta name="msvalidate.01">` token (if not using DNS TXT or GSC import).
- `ANTEROOM_OPENAI_SITE_VERIFICATION`: Optional `<meta name="business-profile-verification">` token for ChatGPT Business Hub (if not using DNS TXT).

```sh
fly secrets set --config deploy/fly/fly.toml \
  ANTEROOM_GA4_MEASUREMENT_ID="G-XXXXXXXXXX" \
  ANTEROOM_CLARITY_PROJECT_ID="<clarity-project-id>"
```
