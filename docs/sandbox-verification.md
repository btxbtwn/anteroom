# Sandbox Verification & UI Feature Map

Give every agent a repeatable way to launch Anteroom offline, reach the exact screen it changed, and bring back desktop + phone visual evidence plus console/network error checks without touching real seller data. Run `python3 scripts/verify_change.py` (and follow [scripts/agent-skills/verify/SKILL.md](../scripts/agent-skills/verify/SKILL.md)) to select the exact sandbox mode, flows, and checks for a diff.

## 1. Boot the Sandbox

```bash
./sandbox.sh          # Local sandbox: API on 127.0.0.1:4319, UI on 127.0.0.1:5174
./sandbox.sh --hosted # Hosted sandbox (Supabase + Fly-shaped auth/storage locally)
```

`sandbox.sh` uses a throwaway directory, fake AI provider, in-memory Keychain, and refuses live publishing. Never point verification scripts at ports `4318` or `5173`.

## 2. Capture Evidence in One Command

```bash
# Inspect supported flows
node anteroom/scripts/capture-evidence.mjs --list-flows

# Capture desktop (1440x900) + phone (390x844) screenshots and evidence.json
node anteroom/scripts/capture-evidence.mjs \
  --url http://127.0.0.1:5174 \
  --flows today,inventory,editor \
  --out /tmp/anteroom-evidence
```

The script writes `<flow>-desktop.png`, `<flow>-phone.png`, and `evidence.json` (recording navigation errors, `console.error`, uncaught `pageerror`, and HTTP `>= 400` responses). It exits non-zero if any error is observed unless `--no-fail-on-error` is passed.

## 3. UI Feature Map

Top-level navigation uses the same labels on the desktop navigation rail and inside the phone drawer (`aria-label="Open navigation"`):

| Flow Key | Nav Button | What It Verifies |
|---|---|---|
| `today` | `Today` | Home Command Center: activity snapshot, seller goals, Needs Attention inbox |
| `assistant` | `Assistant` | In-app assistant thread and tool cards |
| `inventory` | `Inventory` | Inventory table, filters, bulk actions, and row status badges |
| `editor` | `Inventory` -> first seeded row | Listing editor, photos, general fields, and direct marketplace tabs |
| `analytics` | `Analytics` | Sales KPIs, offer analytics, and inventory aging tabs |
| `automations` | `Automations` | Auto-Relist rules/cadence, Scheduled Drafts, and post-sale settings |
| `settings` | `Settings` | Marketplace connections, AI providers, Chrome Bridge, and Agents/MCP |

## 4. Performance & Accessibility Evidence

- Web hotpath latency: `node anteroom/scripts/benchmark-web.mjs`
- Backend hotpath latency: `anteroom/.venv/bin/python anteroom/scripts/benchmark-hotpaths.py`
- Browser E2E & accessibility suite: `anteroom/e2e/accessibility.e2e.ts` (run via `./check.sh`)
