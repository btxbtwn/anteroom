---------------------------- MODULE ProcessHandoff ----------------------------
(*
 * TLA+ specification of Anteroom's hosted scheduler lease handoff protocol
 * (anteroom/server/anteroom/services/process_handoff.py).
 *
 * Models two Fly Machines competing for a single Postgres-backed lease under
 * arbitrary DB call latency (up to STATEMENT_TIMEOUT), blue-green deploy drain,
 * and unexpected crashes.
 *
 * Key safety invariant:
 *   SingleLeaderExclusion — never two Machines running schedulers simultaneously.
 *
 * Crucial design requirement verified by this model:
 *   A Machine must anchor its local lease validity timestamp (`renewedAt[m]`)
 *   to when `hold()` STARTED (`callStarted[m]`), NOT when `hold()` returned.
 *   Recording `now` after a slow DB call lets a Machine keep running past
 *   Postgres's actual `expiresAt` while another Machine acquires the lease.
 *)
EXTENDS Integers, FiniteSets

CONSTANTS
    Machines,       \* Set of Fly Machine IDs, e.g. {"m1", "m2"}
    LeaseS,         \* Lease duration in ticks (30s -> 6 ticks of 5s)
    RenewS,         \* Renew interval in ticks (10s -> 2 ticks)
    MaxDbDelay,     \* Maximum DB latency before timeout (15s -> 3 ticks)
    MaxTime         \* Bounded horizon for finite-state TLC checking

ASSUME
    /\ LeaseS > RenewS + MaxDbDelay
    /\ RenewS >= 1
    /\ MaxDbDelay >= 1

VARIABLES
    clock,          \* Global monotonic time
    leaseOwner,     \* Machine currently holding DB lease, or "none"
    leaseExpires,   \* DB expiry timestamp of current lease
    running,        \* [m \in Machines -> BOOLEAN] schedulers currently active
    draining,       \* [m \in Machines -> BOOLEAN] Machine draining for deploy
    inFlight,       \* [m \in Machines -> BOOLEAN] hold() RPC currently in progress
    callStarted,    \* [m \in Machines -> Int] local clock when hold() started
    callOutcome,    \* [m \in Machines -> {"none", "held", "denied", "error"}]
    renewedAt       \* [m \in Machines -> Int] last confirmed lease anchor

vars == <<clock, leaseOwner, leaseExpires, running, draining,
          inFlight, callStarted, callOutcome, renewedAt>>

Init ==
    /\ clock = 0
    /\ leaseOwner = "none"
    /\ leaseExpires = 0
    /\ running = [m \in Machines |-> FALSE]
    /\ draining = [m \in Machines |-> FALSE]
    /\ inFlight = [m \in Machines |-> FALSE]
    /\ callStarted = [m \in Machines |-> 0]
    /\ callOutcome = [m \in Machines |-> "none"]
    /\ renewedAt = [m \in Machines |-> 0]

\* Step 1: Machine m starts calling hold(engine, name) and records callStarted[m] = clock.
StartHold(m) ==
    /\ ~inFlight[m]
    /\ ~draining[m]
    /\ inFlight' = [inFlight EXCEPT ![m] = TRUE]
    /\ callStarted' = [callStarted EXCEPT ![m] = clock]
    /\ callOutcome' = [callOutcome EXCEPT ![m] = "none"]
    /\ UNCHANGED <<clock, leaseOwner, leaseExpires, running, draining, renewedAt>>

\* Step 2: Postgres executes hold_process_lease(name, m, LeaseS) at current clock.
DbExecHold(m) ==
    /\ inFlight[m]
    /\ callOutcome[m] = "none"
    /\ clock - callStarted[m] <= MaxDbDelay
    /\ \/ /\ (leaseOwner = "none" \/ leaseOwner = m \/ leaseExpires <= clock)
          /\ leaseOwner' = m
          /\ leaseExpires' = clock + LeaseS
          /\ callOutcome' = [callOutcome EXCEPT ![m] = "held"]
       \/ /\ leaseOwner /= "none" /\ leaseOwner /= m /\ leaseExpires > clock
          /\ callOutcome' = [callOutcome EXCEPT ![m] = "denied"]
          /\ UNCHANGED <<leaseOwner, leaseExpires>>
       \/ /\ callOutcome' = [callOutcome EXCEPT ![m] = "error"]
          /\ UNCHANGED <<leaseOwner, leaseExpires>>
    /\ UNCHANGED <<clock, running, draining, inFlight, callStarted, renewedAt>>

\* Step 3: hold() returns to Machine m; Machine updates renewedAt[m] := callStarted[m]
\* (conservative lower bound on Postgres's leaseExpires - LeaseS).
FinishHold(m) ==
    /\ inFlight[m]
    /\ callOutcome[m] /= "none"
    /\ inFlight' = [inFlight EXCEPT ![m] = FALSE]
    /\ callOutcome' = [callOutcome EXCEPT ![m] = "none"]
    /\ IF callOutcome[m] = "held" THEN
           /\ renewedAt' = [renewedAt EXCEPT ![m] = callStarted[m]]
           /\ running' = [running EXCEPT ![m] = IF ~draining[m] /\ (clock - callStarted[m] < LeaseS - RenewS)
                                                THEN TRUE ELSE FALSE]
       ELSE IF running[m] /\ (callOutcome[m] = "denied" \/ clock - renewedAt[m] >= LeaseS - RenewS) THEN
           /\ running' = [running EXCEPT ![m] = FALSE]
           /\ UNCHANGED renewedAt
       ELSE
           UNCHANGED <<running, renewedAt>>
    /\ UNCHANGED <<clock, leaseOwner, leaseExpires, draining, callStarted>>

\* Step 4: Machine m stops schedulers locally if local safety window elapsed.
LocalTimeoutStop(m) ==
    /\ running[m]
    /\ clock - renewedAt[m] >= LeaseS - RenewS
    /\ running' = [running EXCEPT ![m] = FALSE]
    /\ UNCHANGED <<clock, leaseOwner, leaseExpires, draining, inFlight, callStarted, callOutcome, renewedAt>>

\* Step 5: Graceful drain stops schedulers BEFORE releasing the DB lease.
BeginDrain(m) ==
    /\ ~draining[m]
    /\ draining' = [draining EXCEPT ![m] = TRUE]
    /\ running' = [running EXCEPT ![m] = FALSE]
    /\ UNCHANGED <<clock, leaseOwner, leaseExpires, inFlight, callStarted, callOutcome, renewedAt>>

ReleaseOnDrain(m) ==
    /\ draining[m]
    /\ ~running[m]
    /\ leaseOwner = m
    /\ leaseOwner' = "none"
    /\ leaseExpires' = 0
    /\ UNCHANGED <<clock, running, draining, inFlight, callStarted, callOutcome, renewedAt>>

\* Step 6: Advance global clock while honoring local timeout bounds.
Tick ==
    /\ clock < MaxTime
    /\ \A m \in Machines : ~(running[m] /\ (clock + 1) - renewedAt[m] >= LeaseS)
    /\ clock' = clock + 1
    /\ UNCHANGED <<leaseOwner, leaseExpires, running, draining, inFlight, callStarted, callOutcome, renewedAt>>

Next ==
    \/ Tick
    \/ \E m \in Machines :
        \/ StartHold(m)
        \/ DbExecHold(m)
        \/ FinishHold(m)
        \/ LocalTimeoutStop(m)
        \/ BeginDrain(m)
        \/ ReleaseOnDrain(m)

Spec == Init /\ [][Next]_vars

\* ---- Safety Invariants ----

SingleLeaderExclusion ==
    \A m1, m2 \in Machines : (running[m1] /\ running[m2]) => m1 = m2

RunningImpliesDbLeaseUnexpired ==
    \A m \in Machines : running[m] => (leaseOwner = m /\ clock < leaseExpires)

=============================================================================
