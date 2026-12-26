---------------------------- MODULE SaleDelistFollowup ----------------------------
(*
 * TLA+ specification of Anteroom's post-sale auto-delist, pinned listing-ID
 * follow-up retries, and auto-adjust quantity protocol
 * (services/sale_delist_followup.py, services/marketplace_delist.py,
 *  services/sale_quantity_sync.py).
 *
 * Safety invariants checked:
 *   1. NeverDelistSoldMarket — follow-up never delists the marketplace where
 *      the sale occurred.
 *   2. OnlyPinnedListingIdDelisted — follow-up only delists the exact listing
 *      ID (generation) pinned when the sale was first seen; a relisted or
 *      replaced listing is alerted, never auto-delisted.
 *   3. NoUnauthorizedAutoDelist — every auto-delist executes only while the
 *      seller's `autodelist` toggle is ON, the order is still `paid`, and
 *      `remainingQty = 0`.
 *   4. AbsentNeverRecordedAsSale — finding a listing already absent marks it
 *      `absent` without creating or mutating a sale.
 *)
EXTENDS Integers, FiniteSets

CONSTANTS
    Markets,        \* e.g. {"ebay", "poshmark", "mercari"}
    MaxGen          \* e.g. 2 (allows modeling a relist after a sale)

Gens == 1..MaxGen

VARIABLES
    autodelistEnabled,      \* BOOLEAN: seller opt-in setting (default FALSE)
    autoAdjustQtyEnabled,   \* BOOLEAN: seller opt-in setting (default FALSE)
    remainingQty,           \* 0..1: stock left on the item
    saleStatus,             \* {"none", "paid", "cancelled", "refunded", "expired"}
    soldMarket,             \* Markets \cup {"none"}
    listingStatus,          \* [m \in Markets -> {"listed", "delisted", "absent"}]
    listingGen,             \* [m \in Markets -> Gens]
    pinnedGen,              \* [m \in Markets -> 0..MaxGen] (0 = unpinned)
    delistedByFollowup,     \* SUBSET (Markets \X Gens)
    unauthorizedDelist,     \* BOOLEAN: set TRUE if an invariant guard were violated
    listedQty               \* Quantity on live listings only

vars == <<autodelistEnabled, autoAdjustQtyEnabled, remainingQty, saleStatus,
          soldMarket, listingStatus, listingGen, pinnedGen,
          delistedByFollowup, unauthorizedDelist, listedQty>>

Init ==
    /\ autodelistEnabled = FALSE
    /\ autoAdjustQtyEnabled = FALSE
    /\ remainingQty \in {0, 1}
    /\ saleStatus = "none"
    /\ soldMarket = "none"
    /\ listingStatus = [m \in Markets |-> "listed"]
    /\ listingGen = [m \in Markets |-> 1]
    /\ pinnedGen = [m \in Markets |-> 0]
    /\ delistedByFollowup = {}
    /\ unauthorizedDelist = FALSE
    /\ listedQty = [m \in Markets |-> IF m = "mercari" THEN 1 ELSE remainingQty + 1]

\* Seller toggles opt-in automation settings at any time; follow-up re-reads before acting.
ToggleAutodelist ==
    /\ autodelistEnabled' = ~autodelistEnabled
    /\ UNCHANGED <<autoAdjustQtyEnabled, remainingQty, saleStatus, soldMarket,
                   listingStatus, listingGen, pinnedGen, delistedByFollowup,
                   unauthorizedDelist, listedQty>>

ToggleAutoAdjustQty ==
    /\ autoAdjustQtyEnabled' = ~autoAdjustQtyEnabled
    /\ UNCHANGED <<autodelistEnabled, remainingQty, saleStatus, soldMarket,
                   listingStatus, listingGen, pinnedGen, delistedByFollowup,
                   unauthorizedDelist, listedQty>>

\* A marketplace reports a paid sale on market `m`. Pins every OTHER currently listed
\* marketplace's listing generation (`pin_sale`).
DetectSale(m) ==
    /\ saleStatus = "none"
    /\ listingStatus[m] = "listed"
    /\ saleStatus' = "paid"
    /\ soldMarket' = m
    /\ listingStatus' = [listingStatus EXCEPT ![m] = "delisted"]
    /\ pinnedGen' = [x \in Markets |->
                        IF x # m /\ listingStatus[x] = "listed"
                        THEN listingGen[x]
                        ELSE 0]
    /\ UNCHANGED <<autodelistEnabled, autoAdjustQtyEnabled, remainingQty,
                   listingGen, delistedByFollowup, unauthorizedDelist,
                   listedQty>>

\* Order status can transition to cancelled, refunded, or age out past WINDOW (14 days).
SaleBecomesIneligible(nextStatus) ==
    /\ saleStatus = "paid"
    /\ nextStatus \in {"cancelled", "refunded", "expired"}
    /\ saleStatus' = nextStatus
    /\ UNCHANGED <<autodelistEnabled, autoAdjustQtyEnabled, remainingQty,
                   soldMarket, listingStatus, listingGen, pinnedGen,
                   delistedByFollowup, unauthorizedDelist, listedQty>>

\* Seller (or Auto-Relist) relists marketplace `m`, assigning a new listing ID/generation.
RelistMarket(m) ==
    /\ listingGen[m] < MaxGen
    /\ listingGen' = [listingGen EXCEPT ![m] = @ + 1]
    /\ listingStatus' = [listingStatus EXCEPT ![m] = "listed"]
    /\ UNCHANGED <<autodelistEnabled, autoAdjustQtyEnabled, remainingQty,
                   saleStatus, soldMarket, pinnedGen, delistedByFollowup,
                   unauthorizedDelist, listedQty>>

EligibleDelist(m) ==
    /\ autodelistEnabled = TRUE
    /\ saleStatus = "paid"
    /\ remainingQty = 0
    /\ m # soldMarket
    /\ listingStatus[m] = "listed"
    /\ pinnedGen[m] > 0
    /\ listingGen[m] = pinnedGen[m]

FollowupAutoDelist(m) ==
    /\ EligibleDelist(m)
    /\ listingStatus' = [listingStatus EXCEPT ![m] = "delisted"]
    /\ delistedByFollowup' = delistedByFollowup \cup {<<m, listingGen[m]>>}
    /\ unauthorizedDelist' =
        (unauthorizedDelist \/ ~autodelistEnabled \/ saleStatus # "paid" \/ remainingQty > 0)
    /\ UNCHANGED <<autodelistEnabled, autoAdjustQtyEnabled, remainingQty,
                   saleStatus, soldMarket, listingGen, pinnedGen,
                   listedQty>>

\* One unit sold. Model the in-place sync to other live targets selected at
\* detection. Mercari already lists one; its sold-side relist is out of scope.
AdjustQuantity(m) ==
    /\ autodelistEnabled /\ autoAdjustQtyEnabled
    /\ saleStatus = "paid" /\ remainingQty > 0
    /\ m # soldMarket /\ m # "mercari"
    /\ listingStatus[m] = "listed"
    /\ listingGen[m] = pinnedGen[m]
    /\ listedQty[m] > remainingQty
    /\ listedQty' = [listedQty EXCEPT ![m] = remainingQty]
    /\ UNCHANGED <<autodelistEnabled, autoAdjustQtyEnabled, remainingQty,
                   saleStatus, soldMarket, listingStatus, listingGen,
                   pinnedGen, delistedByFollowup, unauthorizedDelist>>

\* An already-gone response to the same pinned delist attempt.
RecordAlreadyAbsent(m) ==
    /\ EligibleDelist(m)
    /\ listingStatus' = [listingStatus EXCEPT ![m] = "absent"]
    /\ UNCHANGED <<autodelistEnabled, autoAdjustQtyEnabled, remainingQty,
                   saleStatus, soldMarket, listingGen, pinnedGen,
                   delistedByFollowup, unauthorizedDelist, listedQty>>

Next ==
    \/ ToggleAutodelist
    \/ ToggleAutoAdjustQty
    \/ \E m \in Markets : DetectSale(m)
    \/ \E s \in {"cancelled", "refunded", "expired"} : SaleBecomesIneligible(s)
    \/ \E m \in Markets : RelistMarket(m)
    \/ \E m \in Markets : FollowupAutoDelist(m)
    \/ \E m \in Markets : AdjustQuantity(m)
    \/ \E m \in Markets : RecordAlreadyAbsent(m)

Spec == Init /\ [][Next]_vars

\* --- Safety Invariants ---

TypeOK ==
    /\ autodelistEnabled \in BOOLEAN
    /\ autoAdjustQtyEnabled \in BOOLEAN
    /\ remainingQty \in {0, 1}
    /\ saleStatus \in {"none", "paid", "cancelled", "refunded", "expired"}
    /\ soldMarket \in Markets \cup {"none"}
    /\ listingStatus \in [Markets -> {"listed", "delisted", "absent"}]
    /\ listingGen \in [Markets -> Gens]
    /\ pinnedGen \in [Markets -> 0..MaxGen]
    /\ unauthorizedDelist \in BOOLEAN
    /\ listedQty \in [Markets -> 1..2]
    /\ delistedByFollowup \subseteq (Markets \X Gens)

NeverDelistSoldMarket ==
    \A p \in delistedByFollowup : p[1] # soldMarket

OnlyPinnedListingIdDelisted ==
    \A p \in delistedByFollowup : pinnedGen[p[1]] = p[2] /\ p[2] > 0

NoUnauthorizedAutoDelist ==
    /\ ~unauthorizedDelist
    /\ (remainingQty > 0 => delistedByFollowup = {})

AbsentNeverRecordedAsSale ==
    [][\A m \in Markets :
        (listingStatus[m] # "absent" /\ listingStatus'[m] = "absent") =>
            UNCHANGED <<saleStatus, soldMarket, remainingQty, delistedByFollowup>>]_vars

AuthorizedAbsence ==
    [][\A m \in Markets :
        (listingStatus[m] # "absent" /\ listingStatus'[m] = "absent") =>
            (autodelistEnabled /\ saleStatus = "paid" /\ remainingQty = 0 /\
             m # soldMarket /\ listingStatus[m] = "listed" /\ listingGen[m] = pinnedGen[m])]_vars

AuthorizedQuantityChange ==
    [][\A m \in Markets : listedQty'[m] # listedQty[m] =>
        (autodelistEnabled /\ autoAdjustQtyEnabled /\ saleStatus = "paid" /\
         m # soldMarket /\ m # "mercari" /\ listingStatus[m] = "listed" /\
         listingGen[m] = pinnedGen[m] /\ remainingQty > 0 /\ listedQty'[m] = remainingQty /\
         UNCHANGED <<listingStatus, listingGen>>)]_vars

=============================================================================
