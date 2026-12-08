# Anteroom Version 1 Specification (Archived)

This document preserves the original Version 1 local-only, Xiaomi MiMo–focused scope, proposed repository layout, and milestone checklist originally written in `ANTEROOM_SPEC.md`. Current product architecture (Mac app, hosted web API on Fly.io + Supabase, iPhone SwiftUI app, multi-provider AI, and Chrome Bridge) lives in [ANTEROOM_SPEC.md](../../ANTEROOM_SPEC.md) and [docs/cloud-architecture.md](../cloud-architecture.md).

## Original Version 1 Objective (Historical)

Create a purpose-built local web application intended for one user that lets the seller:

1. Add product photos and optional notes.
2. Chat with Xiaomi MiMo (`mimo-v2.5` for multimodal photo analysis, `mimo-v2.5-pro` for synthesis, chat, and revisions) about the item.
3. Generate, revise, edit, and validate a complete listing (`docs/json-contract.md`).
4. Confirm and execute direct marketplace listing actions via eBay/Etsy APIs and the Chrome extension.

## Original Version 1 Confirmed Stack & Security Notes (Historical)

- Local-only single-user FastAPI + SQLite + React/TypeScript web app on `http://127.0.0.1:4318`.
- Xiaomi MiMo API with macOS Keychain storage (replacing the key originally posted in chat, which had to be rotated).
- Do not add Redis, MongoDB, Celery, Docker, or a cloud backend in version 1.

## Original Proposed Repository Structure (Historical)

```text
anteroom/
├── src/ (main.tsx, app/, api/, components/, features/, styles/, types/)
├── server/anteroom/ (main.py, config.py, database.py, models/, repositories/, services/, providers/, routes/)
└── tests/ (server/, frontend/)
```

## Original Version 1 Implementation Milestones (Historical)

- **Milestone 1 (Contracts and Foundation):** Create `anteroom/`, add FastAPI, React, SQLite, health endpoints, listing schema, and generated frontend types.
- **Milestone 2 (Settings and MiMo):** Add Keychain settings, MiMo connection test, multimodal analysis, Pro synthesis, and streaming chat.
- **Milestone 3 (Listing Workspace):** Add library, photo tray, chat, structured editor, JSON editor, validation, and revision history.
- **Milestone 4 (Extension Connection):** Add pairing, authenticated WebSocket, heartbeat, reconnect, durable jobs, and acknowledgements.
- **Milestone 5 (Direct Listing):** Add List, Update, and Save draft per marketplace with read-back and `unknown` recovery via Check.
- **Milestone 6 (Recovery and Polish):** Add Check, Reset, cancellation, event history, listing links, diagnostics, and documentation.

## Original Non-Goals for Version 1 (Historical)

Several Version 1 non-goals later shipped in subsequent milestones:

- Multi-user accounts, cloud hosting, and hosted background workers (`docs/cloud-architecture.md`, Fly.io + Supabase)
- Native iPhone/iPad app (`anteroom-ios/`, SwiftUI)
- Multiple AI providers beyond Xiaomi MiMo (ChatGPT/Codex, Claude, Cursor, user-supplied AI API keys)

**Enduring non-goals** that still apply:

- Automatic publication without explicit seller confirmation (outside the four strictly scoped opt-in exceptions documented in `AGENTS.md`).
- LibreChat or T3 Code fork/integration.
- Native Messaging unless browser-based photo upload fails.

## Original Version 1 Completion Criteria (Historical)

Version 1 was complete when a single local seller could start the app, configure a rotated MiMo key, upload/reorder photos, generate and revise a listing, edit structured fields or JSON, pass validation, connect the extension, confirm List on one marketplace with read-back, recover lost/failed actions via Check without duplicates, and confirm nothing published without explicit confirmation.
