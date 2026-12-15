# Formal Verification Models (`docs/formal/`)

Small, high-signal TLA+ specifications for Anteroom's distributed lease and
marketplace job-locking protocols, where multi-machine timing, DB latency,
and crash/restart interleavings cannot be reliably covered by unit tests alone.

## Models

| Spec | Code Modeled | Key Invariants |
|---|---|---|
| `ProcessHandoff.tla` | `anteroom/server/anteroom/services/process_handoff.py` | `SingleLeaderExclusion`, `RunningImpliesDbLeaseUnexpired` (verifies `renewedAt` must be anchored to `callStarted` before `hold()`, not post-call `now`). |
| `MarketplaceJobLock.tla` | `services/native_marketplaces.py`, `services/marketplace_delist.py`, `services/api_job_lock.py`, `services/job_watchdog.py`, `services/listing_mode.py` | `MutualExclusion` (never concurrent List/Update/Save + Delist), `NoOrphanedLiveLease` (startup failure and cancellation cleanup), `PublishingHasActiveListJob`. |
| `SaleDelistFollowup.tla` | `services/sale_delist_followup.py`, `services/marketplace_delist.py` | `NeverDelistSoldMarket`, `OnlyPinnedListingIdDelisted` (relisted IDs are alerted, never auto-delisted), `NoUnauthorizedAutoDelist` (requires `autodelist` ON, `paid` order, `remainingQty = 0`), `AbsentNeverRecordedAsSale`. |

## Post-Sale Delist Follow-Up Statechart

```mermaid
stateDiagram-v2
    [*] --> Listed: Item live on multiple markets
    Listed --> Pinned: Paid sale detected on soldMarket
    Pinned --> Delisted: autodelist=ON & paid & remainingQty=0 & listingId==pinnedId
    Pinned --> QtyAdjusted: autodelist=ON & autoAdjustQty=ON & remainingQty>0
    Pinned --> Absent: Marketplace reports listing already gone (never creates a sale)
    Pinned --> AlertOnly: Listing relisted (listingId!=pinnedId) or autodelist=OFF
    Pinned --> Stopped: Order cancelled, refunded, or older than 14d WINDOW
```

## Running TLC Locally

Run every TLA+ spec under `docs/formal/` via:

```bash
./anteroom/scripts/check-formal.sh
```

Or run TLC directly (Java 17+):

```bash
java -XX:+UseParallelGC -cp tla2tools.jar tlc2.TLC -config docs/formal/ProcessHandoff.cfg docs/formal/ProcessHandoff.tla
java -XX:+UseParallelGC -cp tla2tools.jar tlc2.TLC -config docs/formal/MarketplaceJobLock.cfg docs/formal/MarketplaceJobLock.tla
java -XX:+UseParallelGC -cp tla2tools.jar tlc2.TLC -config docs/formal/SaleDelistFollowup.cfg docs/formal/SaleDelistFollowup.tla
```
