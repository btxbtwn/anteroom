<!--
Closes is for an issue whose acceptance criteria this PR completes. Use one
closing keyword per issue ("Closes #12, closes #14"). Use "Refs #n" for partial
work and close a separately tracked sub-issue this PR completes. The Linked
issue check still requires a closing link.
-->
Closes #

## Summary

- Owner and owning thread:
- Scope and impact:
- Dependencies, rollout risk and current blocker:

## Kind

- [ ] Bug fix: root cause in one sentence below
- [ ] Feature
- [ ] Refactor: no behavior change, nothing else mixed in
- [ ] Docs / CI / repo hygiene

Root cause (bug fixes):

## Component

- [ ] Anteroom web / Mac app
- [ ] Hosted API
- [ ] iPhone app
- [ ] Chrome extension
- [ ] Webhook relay
- [ ] `list-this` skills
- [ ] CI / repo hygiene

## Verification

- [ ] `./check.sh` passes (same checks as CI for what changed)
- [ ] Changes `anteroom/`: adds a `changelog.d/<branch-slug>.md` note, and does not touch `VERSION` or `CHANGELOG.md`
- [ ] A test fails without this change and passes with it (name it below), or why none can
- [ ] Visible change: screenshots from `./sandbox.sh` at desktop and phone sizes below
- [ ] Schema change: Alembic revision included and tested against the previous release's database

- Tested head SHA, commands and results (link runs, receipts and screenshots):
- Review status at this head (link findings and their resolutions, or list what's open):

## Release

- Merged (commit and time):
- Verified live (deploy run, deployed commit and version, app and worker checks, draft save/reopen, and time):

## Invariants

- [ ] Does not publish or delist listings, or skip the seller's explicit confirmation
- [ ] Does not commit API keys, photos, diagnostics, or private exports
- [ ] Anteroom still binds to `127.0.0.1`
