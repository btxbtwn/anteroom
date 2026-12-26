---------------------------- MODULE MarketplaceJobLock ----------------------------
(*
 * TLA+ specification of Anteroom's direct marketplace job leasing,
 * cross-machine advisory locking, watchdog recovery, and seller truth precedence
 * (services/native_marketplaces.py, services/marketplace_delist.py,
 *  services/api_job_lock.py, services/job_watchdog.py, services/listing_mode.py).
 *
 * Safety invariants checked:
 *   1. MutualExclusion — at most one active job per marketplace; never a
 *      concurrent delist alongside any active marketplace list/update/save job.
 *   2. NoOrphanedLiveLease — no failed/completed job stays live in memory.
 *   3. NoBlindDoublePublish — cannot enter "publishing" from "unknown" without
 *      an intervening confirmed check or seller reset/mark.
 *   4. MonotonicSellerTruth — a seller mark committed after a check opened is
 *      never overwritten by a stale check result.
 *)
EXTENDS Integers, FiniteSets

CONSTANTS
    Markets,        \* e.g. {"ebay", "poshmark"}
    Machines        \* e.g. {"m1", "m2"}

RecordStates == {"not_saved", "draft", "publishing", "published", "unknown"}

VARIABLES
    recState,       \* [m \in Markets -> RecordStates]
    activeJob,      \* [m \in Markets -> {"none", "list", "check"}]
    delistActive,   \* BOOLEAN (delist holds exclusive lock over all markets)
    jobOwner,       \* [m \in Markets -> Machines \cup {"none"}]
    delistOwner,    \* Machines \cup {"none"}
    liveInMem,      \* [mach \in Machines -> SUBSET (Markets \cup {"delist"})]
    sellerMarkGen,  \* [m \in Markets -> Nat] monotonic seller truth generation
    checkMarkSnap   \* [m \in Markets -> Int] sellerMarkGen captured at _open_check

vars == <<recState, activeJob, delistActive, jobOwner, delistOwner,
          liveInMem, sellerMarkGen, checkMarkSnap>>

Init ==
    /\ recState = [m \in Markets |-> "not_saved"]
    /\ activeJob = [m \in Markets |-> "none"]
    /\ delistActive = FALSE
    /\ jobOwner = [m \in Markets |-> "none"]
    /\ delistOwner = "none"
    /\ liveInMem = [mach \in Machines |-> {}]
    /\ sellerMarkGen = [m \in Markets |-> 0]
    /\ checkMarkSnap = [m \in Markets |-> -1]

\* Open a direct List job under listing_mode.guard (cross-machine advisory lock).
\* Refused when recState[m] = "unknown", another job is active on m, or delistActive.
OpenList(mach, m) ==
    /\ ~delistActive
    /\ activeJob[m] = "none"
    /\ recState[m] \in {"not_saved", "draft"}
    /\ activeJob' = [activeJob EXCEPT ![m] = "list"]
    /\ jobOwner' = [jobOwner EXCEPT ![m] = mach]
    /\ liveInMem' = [liveInMem EXCEPT ![mach] = @ \cup {m}]
    /\ recState' = [recState EXCEPT ![m] = "publishing"]
    /\ UNCHANGED <<delistActive, delistOwner, sellerMarkGen, checkMarkSnap>>

\* If startup fails after claim (Bug B1), cleanup MUST release lease + fail job atomically.
StartupFailureCleanup(mach, m) ==
    /\ activeJob[m] = "list"
    /\ jobOwner[m] = mach
    /\ m \in liveInMem[mach]
    /\ activeJob' = [activeJob EXCEPT ![m] = "none"]
    /\ jobOwner' = [jobOwner EXCEPT ![m] = "none"]
    /\ liveInMem' = [liveInMem EXCEPT ![mach] = @ \ {m}]
    /\ recState' = [recState EXCEPT ![m] = "not_saved"]
    /\ UNCHANGED <<delistActive, delistOwner, sellerMarkGen, checkMarkSnap>>

\* List job finishes with confirmed published OR uncertain unknown.
FinishList(mach, m, outcome) ==
    /\ outcome \in {"published", "unknown"}
    /\ activeJob[m] = "list"
    /\ jobOwner[m] = mach
    /\ m \in liveInMem[mach]
    /\ activeJob' = [activeJob EXCEPT ![m] = "none"]
    /\ jobOwner' = [jobOwner EXCEPT ![m] = "none"]
    /\ liveInMem' = [liveInMem EXCEPT ![mach] = @ \ {m}]
    /\ recState' = [recState EXCEPT ![m] = outcome]
    /\ UNCHANGED <<delistActive, delistOwner, sellerMarkGen, checkMarkSnap>>

\* Open an exclusive Delist job: requires NO active marketplace jobs anywhere.
OpenDelist(mach) ==
    /\ ~delistActive
    /\ \A m \in Markets : activeJob[m] = "none"
    /\ delistActive' = TRUE
    /\ delistOwner' = mach
    /\ liveInMem' = [liveInMem EXCEPT ![mach] = @ \cup {"delist"}]
    /\ UNCHANGED <<recState, activeJob, jobOwner, sellerMarkGen, checkMarkSnap>>

FinishDelist(mach, m) ==
    /\ delistActive
    /\ delistOwner = mach
    /\ "delist" \in liveInMem[mach]
    /\ delistActive' = FALSE
    /\ delistOwner' = "none"
    /\ liveInMem' = [liveInMem EXCEPT ![mach] = @ \ {"delist"}]
    /\ recState' = [recState EXCEPT ![m] = IF @ = "published" THEN "not_saved" ELSE @]
    /\ UNCHANGED <<activeJob, jobOwner, sellerMarkGen, checkMarkSnap>>

\* Open a read-only Check on an unknown record under listing_mode.guard, snapshotting sellerMarkGen.
OpenCheck(mach, m) ==
    /\ ~delistActive
    /\ activeJob[m] = "none"
    /\ recState[m] = "unknown"
    /\ activeJob' = [activeJob EXCEPT ![m] = "check"]
    /\ jobOwner' = [jobOwner EXCEPT ![m] = mach]
    /\ liveInMem' = [liveInMem EXCEPT ![mach] = @ \cup {m}]
    /\ checkMarkSnap' = [checkMarkSnap EXCEPT ![m] = sellerMarkGen[m]]
    /\ UNCHANGED <<recState, delistActive, delistOwner, sellerMarkGen>>

\* Settle a Check under listing_mode.guard: if seller marked after check opened, supersede!
SettleCheck(mach, m, outcome) ==
    /\ outcome \in {"published", "not_saved", "unknown"}
    /\ activeJob[m] = "check"
    /\ jobOwner[m] = mach
    /\ m \in liveInMem[mach]
    /\ activeJob' = [activeJob EXCEPT ![m] = "none"]
    /\ jobOwner' = [jobOwner EXCEPT ![m] = "none"]
    /\ liveInMem' = [liveInMem EXCEPT ![mach] = @ \ {m}]
    /\ recState' = [recState EXCEPT ![m] =
            IF sellerMarkGen[m] /= checkMarkSnap[m] THEN @ ELSE outcome]
    /\ checkMarkSnap' = [checkMarkSnap EXCEPT ![m] = -1]
    /\ UNCHANGED <<delistActive, delistOwner, sellerMarkGen>>

\* Seller marks listed/not_listed under listing_mode.guard even while a read-only Check is awaiting a result.
SellerMark(m, newState) ==
    /\ newState \in {"published", "not_saved"}
    /\ ~delistActive
    /\ activeJob[m] \in {"none", "check"}
    /\ sellerMarkGen[m] < 2
    /\ recState' = [recState EXCEPT ![m] = newState]
    /\ sellerMarkGen' = [sellerMarkGen EXCEPT ![m] = @ + 1]
    /\ UNCHANGED <<activeJob, delistActive, jobOwner, delistOwner, liveInMem, checkMarkSnap>>

\* Machine crash loses its in-memory live set; watchdog interrupts lapsed leases.
MachineCrash(mach) ==
    /\ liveInMem[mach] /= {}
    /\ liveInMem' = [liveInMem EXCEPT ![mach] = {}]
    /\ UNCHANGED <<recState, activeJob, delistActive, jobOwner, delistOwner, sellerMarkGen, checkMarkSnap>>

WatchdogInterruptMarket(m) ==
    /\ activeJob[m] /= "none"
    /\ jobOwner[m] /= "none"
    /\ m \notin liveInMem[jobOwner[m]]
    /\ activeJob' = [activeJob EXCEPT ![m] = "none"]
    /\ jobOwner' = [jobOwner EXCEPT ![m] = "none"]
    /\ recState' = [recState EXCEPT ![m] = IF @ = "publishing" THEN "unknown" ELSE @]
    /\ checkMarkSnap' = [checkMarkSnap EXCEPT ![m] = -1]
    /\ UNCHANGED <<delistActive, delistOwner, liveInMem, sellerMarkGen>>

WatchdogInterruptDelist ==
    /\ delistActive
    /\ delistOwner /= "none"
    /\ "delist" \notin liveInMem[delistOwner]
    /\ delistActive' = FALSE
    /\ delistOwner' = "none"
    /\ UNCHANGED <<recState, activeJob, jobOwner, liveInMem, sellerMarkGen, checkMarkSnap>>

Next ==
    \/ WatchdogInterruptDelist
    \/ \E mach \in Machines :
        \/ OpenDelist(mach)
        \/ MachineCrash(mach)
        \/ \E m \in Markets :
            \/ OpenList(mach, m)
            \/ StartupFailureCleanup(mach, m)
            \/ FinishList(mach, m, "published")
            \/ FinishList(mach, m, "unknown")
            \/ FinishDelist(mach, m)
            \/ OpenCheck(mach, m)
            \/ SettleCheck(mach, m, "published")
            \/ SettleCheck(mach, m, "not_saved")
            \/ SettleCheck(mach, m, "unknown")
    \/ \E m \in Markets :
        \/ WatchdogInterruptMarket(m)
        \/ SellerMark(m, "published")
        \/ SellerMark(m, "not_saved")

Spec == Init /\ [][Next]_vars

\* ---- Safety Invariants ----

MutualExclusion ==
    /\ delistActive => \A m \in Markets : activeJob[m] = "none"
    /\ \A m \in Markets : (activeJob[m] = "none") <=> (jobOwner[m] = "none")

NoOrphanedLiveLease ==
    /\ \A mach \in Machines, m \in Markets :
        (m \in liveInMem[mach]) => (activeJob[m] /= "none" /\ jobOwner[m] = mach)
    /\ \A mach \in Machines :
        ("delist" \in liveInMem[mach]) => (delistActive /\ delistOwner = mach)

PublishingHasActiveListJob ==
    \A m \in Markets : (recState[m] = "publishing") =>
        activeJob[m] = "list"

NoBlindDoublePublish ==
    [][\A m \in Markets : recState[m] = "unknown" => recState'[m] # "publishing"]_vars

MonotonicSellerTruth ==
    [][\A m \in Markets :
        (activeJob[m] = "check" /\ activeJob'[m] = "none" /\
         sellerMarkGen[m] # checkMarkSnap[m]) => recState'[m] = recState[m]]_vars

=============================================================================
