# Formal Verification Models (`docs/formal/`)

Small, high-signal TLA+ specifications for Anteroom's distributed lease and
marketplace job-locking protocols, where multi-machine timing, DB latency,
and crash/restart interleavings cannot be reliably covered by unit tests alone.

## Models

| Spec | Code Modeled | Key Invariants |
|---|---|---|
| `ProcessHandoff.tla` | `anteroom/server/anteroom/services/process_handoff.py` | `SingleLeaderExclusion`, `RunningImpliesDbLeaseUnexpired` (verifies `renewedAt` must be anchored to `callStarted` before `hold()`, not post-call `now`). |
| `MarketplaceJobLock.tla` | `services/native_marketplaces.py`, `services/marketplace_delist.py`, `services/api_job_lock.py`, `services/job_watchdog.py`, `services/listing_mode.py` | `MutualExclusion` (never concurrent List/Update/Save + Delist), `NoOrphanedLiveLease` (startup failure and cancellation cleanup), `PublishingHasActiveListJob`. |

## Running TLC Locally

Install `tla2tools.jar` (Java 17+) and run:

```bash
java -XX:+UseParallelGC -cp tla2tools.jar tlc2.TLC -config docs/formal/ProcessHandoff.cfg docs/formal/ProcessHandoff.tla
java -XX:+UseParallelGC -cp tla2tools.jar tlc2.TLC -config docs/formal/MarketplaceJobLock.cfg docs/formal/MarketplaceJobLock.tla
```
