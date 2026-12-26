---------------------------- MODULE ProcessHandoff ----------------------------
(*
 * TLA+ specification of Anteroom's hosted scheduler lease handoff protocol
 * (anteroom/server/anteroom/services/process_handoff.py).
 *
 * Models two Fly Machines competing for a single Postgres-backed lease under
 * bounded end-to-end DB call latency, blue-green deploy drain,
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
    MaxDbDelay,     \* Model bound incl. transport, distinct from 5s SQL timeout
    DrainGrace,     \* 75s -> 15 ticks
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
    drainUntil,     \* [m \in Machines -> Int] -1 normal, otherwise shutdown deadline
    inFlight,       \* [m \in Machines -> BOOLEAN] hold() RPC currently in progress
    callStarted,    \* [m \in Machines -> Int] local clock when hold() started
    callOutcome,    \* [m \in Machines -> {"none", "held", "denied", "error"}]
    renewedAt       \* [m \in Machines -> Int] last confirmed lease anchor

vars == <<clock, leaseOwner, leaseExpires, running, drainUntil,
          inFlight, callStarted, callOutcome, renewedAt>>

\* Once stopped, the old renewal anchor cannot affect a future start.
\* Only running schedulers need the exact drain deadline. Deadlines beyond
\* the horizon are equivalent for every step explored by TLC.
StateView ==
    <<clock, leaseOwner, leaseExpires, running, inFlight, callStarted, callOutcome,
      [m \in Machines |-> IF running[m] THEN renewedAt[m] ELSE 0],
      [m \in Machines |-> IF drainUntil[m] = -1 THEN -1
                          ELSE IF ~running[m] THEN 0
                          ELSE IF drainUntil[m] > MaxTime THEN MaxTime + 1
                          ELSE drainUntil[m]]>>

Init ==
    /\ clock = 0
    /\ leaseOwner = "none"
    /\ leaseExpires = 0
    /\ running = [m \in Machines |-> FALSE]
    /\ drainUntil = [m \in Machines |-> -1]
    /\ inFlight = [m \in Machines |-> FALSE]
    /\ callStarted = [m \in Machines |-> 0]
    /\ callOutcome = [m \in Machines |-> "none"]
    /\ renewedAt = [m \in Machines |-> 0]

\* Step 1: Machine m starts calling hold(engine, name) and records callStarted[m] = clock.
StartHold(m) ==
    /\ ~inFlight[m]
    /\ drainUntil[m] = -1 \/ (running[m] /\ clock < drainUntil[m])
    /\ inFlight' = [inFlight EXCEPT ![m] = TRUE]
    /\ callStarted' = [callStarted EXCEPT ![m] = clock]
    /\ callOutcome' = [callOutcome EXCEPT ![m] = "none"]
    /\ UNCHANGED <<clock, leaseOwner, leaseExpires, running, drainUntil, renewedAt>>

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
    /\ UNCHANGED <<clock, running, drainUntil, inFlight, callStarted, renewedAt>>

ClearCall(m) ==
    /\ inFlight' = [inFlight EXCEPT ![m] = FALSE]
    /\ callStarted' = [callStarted EXCEPT ![m] = 0]
    /\ callOutcome' = [callOutcome EXCEPT ![m] = "none"]

\* Lost request or reply. A committed lease survives a lost reply.
TimeoutHold(m) ==
    /\ inFlight[m] /\ clock - callStarted[m] = MaxDbDelay
    /\ ClearCall(m)
    /\ running' = [running EXCEPT ![m] = @ /\ clock - renewedAt[m] < LeaseS - RenewS]
    /\ UNCHANGED <<clock, leaseOwner, leaseExpires, drainUntil, renewedAt>>

\* Step 3: hold() returns to Machine m; Machine updates renewedAt[m] := callStarted[m]
\* (conservative lower bound on Postgres's leaseExpires - LeaseS).
FinishHold(m) ==
    /\ inFlight[m]
    /\ callOutcome[m] /= "none"
    /\ ClearCall(m)
    /\ IF callOutcome[m] = "held" THEN
           /\ renewedAt' = [renewedAt EXCEPT ![m] = callStarted[m]]
           /\ running' = [running EXCEPT ![m] = IF (drainUntil[m] = -1 \/ running[m]) /\ (clock - callStarted[m] < LeaseS - RenewS)
                                                THEN TRUE ELSE FALSE]
       ELSE IF running[m] /\ (callOutcome[m] = "denied" \/ clock - renewedAt[m] >= LeaseS - RenewS) THEN
           /\ running' = [running EXCEPT ![m] = FALSE]
           /\ UNCHANGED renewedAt
       ELSE
           UNCHANGED <<running, renewedAt>>
    /\ UNCHANGED <<clock, leaseOwner, leaseExpires, drainUntil>>

\* Step 4: Machine m stops schedulers locally if local safety window elapsed.
LocalTimeoutStop(m) ==
    /\ running[m]
    /\ clock - renewedAt[m] >= LeaseS - RenewS
    /\ running' = [running EXCEPT ![m] = FALSE]
    /\ UNCHANGED <<clock, leaseOwner, leaseExpires, drainUntil, inFlight, callStarted, callOutcome, renewedAt>>

\* Crash and immediate restart with the same machine ID and no local state.
CrashRestart(m) ==
    /\ running[m] \/ inFlight[m] \/ drainUntil[m] # -1
    /\ ClearCall(m)
    /\ running' = [running EXCEPT ![m] = FALSE]
    /\ renewedAt' = [renewedAt EXCEPT ![m] = 0]
    /\ drainUntil' = [drainUntil EXCEPT ![m] = -1]
    /\ UNCHANGED <<clock, leaseOwner, leaseExpires>>

\* While outstanding work finishes, renew existing schedulers only.
BeginDrain(m) ==
    /\ drainUntil[m] = -1
    /\ drainUntil' = [drainUntil EXCEPT ![m] = clock + DrainGrace]
    /\ UNCHANGED <<clock, leaseOwner, leaseExpires, running, inFlight, callStarted, callOutcome, renewedAt>>

\* Work may become idle early. A final renewal may finish after the deadline.
StopOnDrain(m) ==
    /\ drainUntil[m] # -1 /\ running[m] /\ ~inFlight[m]
    /\ running' = [running EXCEPT ![m] = FALSE]
    /\ UNCHANGED <<clock, leaseOwner, leaseExpires, drainUntil, inFlight, callStarted, callOutcome, renewedAt>>

ReleaseOnDrain(m) ==
    /\ drainUntil[m] # -1 /\ ~inFlight[m]
    /\ ~running[m]
    /\ leaseOwner = m
    /\ leaseOwner' = "none"
    /\ leaseExpires' = 0
    /\ UNCHANGED <<clock, running, drainUntil, inFlight, callStarted, callOutcome, renewedAt>>

\* Step 6: Advance global clock while honoring local timeout bounds.
Tick ==
    /\ clock < MaxTime
    /\ \A m \in Machines : inFlight[m] => clock - callStarted[m] < MaxDbDelay
    /\ \A m \in Machines : (running[m] /\ drainUntil[m] # -1 /\ ~inFlight[m]) => clock < drainUntil[m]
    /\ \A m \in Machines : ~(running[m] /\ (clock + 1) - renewedAt[m] >= LeaseS)
    /\ clock' = clock + 1
    /\ UNCHANGED <<leaseOwner, leaseExpires, running, drainUntil, inFlight, callStarted, callOutcome, renewedAt>>

Next ==
    \/ Tick
    \/ \E m \in Machines :
        \/ StartHold(m)
        \/ DbExecHold(m)
        \/ FinishHold(m)
        \/ LocalTimeoutStop(m)
        \/ TimeoutHold(m)
        \/ CrashRestart(m)
        \/ BeginDrain(m)
        \/ StopOnDrain(m)
        \/ ReleaseOnDrain(m)

Spec == Init /\ [][Next]_vars

\* ---- Safety Invariants ----

BoundedHold ==
    \A m \in Machines : inFlight[m] => clock - callStarted[m] <= MaxDbDelay

NoStartDuringDrain ==
    [][\A m \in Machines : (drainUntil[m] # -1 /\ ~running[m]) => ~running'[m]]_vars

SingleLeaderExclusion ==
    \A m1, m2 \in Machines : (running[m1] /\ running[m2]) => m1 = m2

RunningImpliesDbLeaseUnexpired ==
    \A m \in Machines : running[m] => (leaseOwner = m /\ clock < leaseExpires)

=============================================================================
