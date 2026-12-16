# Hosted database isolation (cloud step 1d)

Revision `f1c84a9d7b32` follows the ownership revision. On Postgres it enables
row-level security on all 45 seller tables and gives the restricted
`anteroom_seller` role SELECT, INSERT, UPDATE and DELETE privileges. A
restrictive policy requires `user_id` to match the transaction's verified
seller UUID in `request.jwt.claims`. Missing claims and the reserved local
owner match no records. The two public taxonomy tables have read-only policies
and the restricted role can only SELECT them. SQLite schema and local sessions
are unchanged.

The design follows [PostgreSQL row security](https://www.postgresql.org/docs/current/ddl-rowsecurity.html)
and [transaction-local role selection](https://www.postgresql.org/docs/current/sql-set-role.html).
Restrictive policies are ANDed with permissive ones, so another permissive
policy cannot widen the owner check for a normal database role.

## How hosted code uses it

Future hosted routes must use `get_seller_db`, which takes only the verified
identity placed in request state by the session middleware. Hosted workers
must construct `SellerDatabaseSession(user_id=verified_account_uuid, bind=engine)`
explicitly for each job. Never use desktop `SessionLocal` in hosted work.

Every transaction switches to `anteroom_seller` and sets the seller claim on
that transaction's connection. Both settings disappear on commit or rollback,
including when the pool gives the connection to a different seller. ORM
inserts receive that seller's ID; explicit owner changes and writes through
raw SQL are checked by the database too. Bulk SQL inserts must supply the
seller ID: their local-owner default is rejected.

The session refuses SQLite, the local owner, and a database role with
superuser/BYPASSRLS powers or ownership of public database objects. It also
checks that all seller tables have active restrictive row policies before
running a seller query, refusing an incomplete migration. This is a
guard against an incorrect deployment, not a sandbox for untrusted SQL. The
server must continue to use parameterized queries and never accept raw SQL
from clients.

## Roles and deployment

The migration account needs permission to create a NOLOGIN role, grant role
membership, manage policies and grant table privileges. An existing
`anteroom_seller` role must already be unprivileged with NOLOGIN and NOINHERIT;
the migration refuses an
unsafe role instead of silently altering a role used by another database.
No production database or credentials are provisioned by this change.

Use a separate runtime login which can SET ROLE to `anteroom_seller` and has no
direct seller-table privileges; keep migration credentials out of the hosted
runtime. The migration grants membership to its operator; runtime membership
must also be provisioned before deployment. Table owners and superusers bypass
RLS for migrations and local administration, so the restricted transaction role
is mandatory. Direct Supabase client access stays denied unless an explicit
permissive policy is added; Realtime authorization is still pending.

The role is cluster-wide and may serve more than one database. Downgrade removes
this database's policies and grants, but keeps the role and its memberships.

## Validation and remaining work

Postgres tests use two sellers and the local owner, exercising ORM reads,
relationship loads, raw SQL without filters, writes, owner spoofing, missing
claims, pool reuse, savepoints, and refusal of a table-owning runtime role.
They also upgrade populated ownership-era data and check every seller table's
policy. SQLite ownership and snapshot tests still run on the Mac path.

This increment adds no hosted listing routes and starts no cloud jobs. Existing
desktop requests and background timers remain local. Before exposing hosted
writes, parent/child references must also enforce matching owners, with tests
for cross-seller references. Photo/settings file scoping,
account import, Realtime policies and client sign-in also remain to be built.

## Seller-specific keys (cloud step 1e)

Revision `a4a9eee52599` scopes external and seller-chosen unique keys to
`user_id`: observed category schemas and nodes, diagnostic observations,
eBay offer rules, offer floors, the field registry and marketplace order
lines. Copy-request receipts and photo fingerprints use composite primary
keys `(user_id, request_id)` and `(user_id, checksum)`. Receipt lookups query
inside the existing seller session, so its row policy selects the seller's
receipt even when another account supplied the same request ID. Generated
record IDs remain globally unique.

The partial unique index for an eBay action in `sending` state now applies
per seller. It still prevents two concurrent eBay writes from one account;
one seller no longer holds that lock for every other shop. This change does
not enable hosted marketplace actions or alter approval requirements.

The migration retains rows and replaces only constraints and the partial
index on Postgres, preserving row policies and grants. SQLite rebuilds the
affected tables. Legacy adoption follows SQLite's documented
[table-rebuild procedure](https://www.sqlite.org/lang_altertable.html#otheralter):
it temporarily disables foreign-key enforcement on the migration connection,
checks references before commit and restores enforcement before returning the
connection. The existing pre-migration snapshot remains the recovery path;
downgrading these keys would risk discarding another seller's records and is
refused.

Tests upgrade a populated database from revision `9664651bec7c`, compare every
seeded record and the resulting schema, and prove identical keys are accepted
for two owners while duplicates within an owner are rejected. Real restricted
Postgres sessions also verify independent copy receipts, fingerprints and eBay
locks. Same-owner parent/child constraints remain the next migration; hosted
listing routes must stay closed until those are in place.

## Ownership of parent/child records (cloud step 1f)

Revision `b295f60b1610` adds a composite `(user_id, parent_id)` foreign key
alongside each of the 34 existing single-column foreign keys. Seven parent
tables gain a matching `(user_id, id)` unique constraint. These guards apply
to SQLite as well as Postgres and therefore also protect administrative SQL,
not just sessions running under row-level security.

The original foreign keys retain their existing deletion actions. A deleted
listing still clears optional sale and copy-receipt links while preserving
those records' owners, and existing cascades still remove dependent rows.
The composite guards are `DEFERRABLE INITIALLY DEFERRED`, checking the final
transaction state after the original delete actions. Updating a parent owner
alone is rejected; an administrative import can explicitly transfer a whole
graph in one transaction. Ordinary hosted sessions cannot transfer owners.
This uses standard [Postgres foreign-key constraints](https://www.postgresql.org/docs/16/ddl-constraints.html).

ORM relationships have explicit owner-aware joins and synchronize only the
parent record ID. Assigning a relationship cannot silently overwrite a
child's owner. Queries that infer a join from table foreign keys should use
the mapped relationship or an explicit ON clause, since both the existing
reference and its ownership guard now connect the tables.

Before adding constraints, the migration checks all 34 relationships. A
missing parent or mismatched owner refuses the upgrade without reassigning or
deleting records. The existing snapshot/recovery path applies. Postgres adds
constraints in place and retains its policies and grants. Legacy SQLite
adoption skips constraints already present on newly created tables.

Tests exercise SQL inserts and updates on every relationship, parent owner
changes, explicit graph transfers, ORM loading and deletion, optional links,
cascades, populated previous-release upgrades and refusal of mismatched old
data. Restricted Postgres sessions also attempt each cross-seller reference.

This covers durable relationships already declared as foreign keys. Historical
and operational IDs stored without foreign keys still need an audit before
hosted write routes are enabled: revision pointers and approved revision IDs,
assistant thread IDs, automation run IDs, copy source IDs and IDs embedded in
JSON. Their retention/deletion semantics must be settled before adding
constraints. File scoping, account import and client sign-in remain pending.

## Client role grants (#2520)

Revision `c8f4a2e9d613` revokes table and sequence privileges from `anon`,
`authenticated`, and `PUBLIC` on every Anteroom table in the `public` schema
(including `alembic_version`). Row security blocked their rows before, but
`TRUNCATE` is not governed by RLS, so direct grants were a defense-in-depth
gap. The only retained client grant is `SELECT` on `seller_changes` for
`authenticated`: Supabase Realtime Postgres Changes reads the seller's own
change feed with that role until the installed iPhone app moves fully to
Broadcast (target 2026-12-20, revision `26c67b32452c`); the existing
restrictive owner and connected-app policies still limit it to the seller's
rows. Supabase's `auth`, `storage`, `realtime`, and `vault` schemas are
deliberately untouched.

The revision also revokes inherited `ALTER DEFAULT PRIVILEGES` for future
tables and sequences created by the migration role in `public`, guarded to
Postgres and idempotent. If a deploy uses a different role than the one holding
Supabase's public defaults, apply the same revoke for that role. New public
tables should still be created with explicit `REVOKE ALL ... FROM PUBLIC,
anon, authenticated` for clarity. `anteroom_api` operator grants and
`anteroom_seller` row-secured grants are unchanged. The Postgres security test
`test_postgres_client_role_grants.py` verifies that no direct client privileges
remain on any public application table or sequence, that new tables inherit no
default grants, and that Realtime keeps its read-only `seller_changes` grant.

## Workspace membership & multi-seller roadmap (#2357 / #2365)

Hosted Anteroom is evolving from a single-login-per-tenant model toward optional
multi-seller workspaces where two or more consented Anteroom accounts can
collaborate on shared inventory while keeping distinct shop profiles and
verified marketplace connections.

To preserve the existing row-level security foundation without rewriting every
table policy:

- **`user_id` remains the tenant (`workspace_id`)** on all `SellerOwned` tables.
  An item never changes tenant across shop handoffs; its history, listings, and
  sales stay inside the same workspace.
- **`actor_user_id` (authenticated login) vs. `workspace_id`:** Personal surfaces
  — encrypted Vault secrets (`secret_read` / `secret_write`), account deletion
  fencing, per-login email alerts, Chrome/Mac `device_routes`, and personal MCP
  tokens — will key on `actor_id()` rather than `workspace_id` so one workspace
  member cannot read another member's credentials or delete the workspace
  owner's account (#2561).
- **Non-negotiable invariants:**
  1. Every `user_id` table in `Base.metadata` must enforce `ENABLE ROW LEVEL SECURITY`
     with a non-tautological `RESTRICTIVE` policy (with `anteroom_seller` never
     owning tables), verified continuously by the dynamic isolation test matrix in
     `anteroom/server/tests/test_workspace_isolation_matrix.py`.
  2. Ordinary hosted sessions can never transfer row ownership (`user_id`) or
     read/write rows belonging to another workspace.
  3. Each marketplace connection belongs to one authorizing member and one shop;
     credentials are never shared across logins, and every write verifies the
     expected seller account identity before mutating a marketplace.
