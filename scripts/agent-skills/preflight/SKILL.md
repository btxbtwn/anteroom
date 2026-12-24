---
name: preflight
description: Front-load human decisions, hard-to-reverse technical choices, credentials/sign-ins, and turn-based design iteration before an autonomous build — use before starting a multi-step, multi-PR, or unattended task (followed by autopilot).
---

# Preflight

Pull every human bottleneck to the front of a project so `autopilot` can execute
the rest unattended without stalling, guessing, or reversing expensive work.

## When to run

Run `preflight` before any multi-PR, multi-component, schema-changing, or
unattended/overnight build. Skip it for small, clearly reversible 1-PR bug fixes.

## Step 1: Audit the four blocker buckets

Read the relevant code, specs (`ANTEROOM_SPEC.md`, `DESIGN.md`, `AGENTS.md`),
and the living checklist at
`scripts/agent-skills/autopilot/references/checklist.md`. Identify every item in
the task that falls into these four buckets:

1. **One-way doors**
   - Publishing/delisting invariants, billing or plan-enforcement switches,
     pricing/limits, public API or MCP contract breaks, destructive data
     deletion, external webhooks, or user-visible product direction changes.
2. **Hard-to-reverse technical decisions**
   - Alembic schema changes (must work on both SQLite and Postgres), Supabase
     RLS policies, shared web/iPhone `api_contract.py` shapes, Fly/Supabase
     connection budgets or replica routing, and auth/session boundaries.
3. **Human ("meat-proxy") prerequisites**
   - Credentials, API keys, or Vault secrets (collect via private secret prompt
     only — never in chat, logs, or commits), marketplace sign-ins or Chrome
     Bridge/Cloud sessions, Cloudflare `wrangler deploy`, Xcode Cloud / Chrome
     Web Store settings, or GitHub environment secrets.
4. **Turn-based creative and design iteration**
   - UI layout, visual hierarchy, copy/tone, `DESIGN.md` states, motion, or UX
     edge cases that are faster to settle in 1–2 quick interactive turns before
     writing production code.

## Step 2: Resolve all blockers in one tight round

- Present the concrete options and your recommended default for every open item
  across the four buckets.
- Keep questions short and bundled (prefer one round of decisions over dripping
  questions mid-build).
- Confirm all meat-proxy prerequisites are actually present/verified (not just
  assumed) before proceeding.

## Step 3: Write the signed-off Preflight Brief

Once the user signs off, record a concise **Preflight Brief** (in the linked
GitHub issue body or a short plan artifact) with:

- **Goal & out of scope:** What ships and what must stay untouched.
- **Locked decisions:** Resolved one-way doors and technical choices.
- **Verified prerequisites:** Credentials, sessions, or external setup confirmed
  ready.
- **Design/UX notes:** Approved layout, copy, or interaction rules (if any).
- **Done when:** Concrete, testable acceptance criteria.
- **Escalation triggers:** Anything that must pause `autopilot` and ask again.

Do not start unattended implementation until the Preflight Brief is approved.
Once approved, hand off to `autopilot`.
