---------------------------- MODULE SaleDelistFollowup ----------------------------
(*
 * TLA+ specification of Anteroom's post-sale auto-delist, pinned listing-ID
 * follow-up retries, and auto-adjust quantity protocol
 * (services/sale_delist_followup.py, services/marketplace_delist.py).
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
    remainingQty,           \* 0..2: stock left on the item
    saleStatus,             \* {"none", "paid", "cancelled", "refunded", "expired"}
    soldMarket,             \* Markets \cup {"none"}
    listingStatus,          \* [m \in Markets -> {"listed", "delisted", "absent"}]
    listingGen,             \* [m \in Markets -> Gens]
    pinnedGen,              \* [m \in Markets -> 0..MaxGen] (0 = unpinned)
    delistedByFollowup,     \* SUBSET (Markets \X Gens)
    unauthorizedDelist,     \* BOOLEAN: set TRUE if an invariant guard were violated
    absentCreatedSale       \* BOOLEAN: must remain FALSE

vars == <<autodelistEnabled, autoAdjustQtyEnabled, remainingQty, saleStatus,
          soldMarket, listingStatus, listingGen, pinnedGen,
          delistedByFollowup, unauthorizedDelist, absentCreatedSale>>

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
    /\ absentCreatedSale = FALSE

\* Seller toggles opt-in automation settings at any time; follow-up re-reads before acting.
ToggleAutodelist ==
    /\ autodelistEnabled' = ~autodelistEnabled
    /\ UNCHANGED <<autoAdjustQtyEnabled, remainingQty, saleStatus, soldMarket,
                   listingStatus, listingGen, pinnedGen, delistedByFollowup,
                   unauthorizedDelist, absentCreatedSale>>

ToggleAutoAdjustQty ==
    /\ autoAdjustQtyEnabled' = ~autoAdjustQtyEnabled
    /\ UNCHANGED <<autodelistEnabled, remainingQty, saleStatus, soldMarket,
                   listingStatus, listingGen, pinnedGen, delistedByFollowup,
                   unauthorizedDelist, absentCreatedSale>>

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
                   absentCreatedSale>>

\* Order status can transition to cancelled, refunded, or age out past WINDOW (14 days).
SaleBecomesIneligible(nextStatus) ==
    /\ saleStatus = "paid"
    /\ nextStatus \in {"cancelled", "refunded", "expired"}
    /\ saleStatus' = nextStatus
    /\ UNCHANGED <<autodelistEnabled, autoAdjustQtyEnabled, remainingQty,
                   soldMarket, listingStatus, listingGen, pinnedGen,
                   delistedByFollowup, unauthorizedDelist, absentCreatedSale>>

\* Seller (or Auto-Relist) relists marketplace `m`, assigning a new listing ID/generation.
RelistMarket(m) ==
    /\ listingGen[m] < MaxGen
    /\ listingGen' = [listingGen EXCEPT ![m] = @ + 1]
    /\ listingStatus' = [listingStatus EXCEPT ![m] = "listed"]
    /\ UNCHANGED <<autodelistEnabled, autoAdjustQtyEnabled, remainingQty,
                   saleStatus, soldMarket, pinnedGen, delistedByFollowup,
                   unauthorizedDelist, absentCreatedSale>>

\* Follow-up executes a confirmed auto-delist on pinned market `m`.
\* Re-reads `autodelistEnabled`, `saleStatus`, `remainingQty`, and exact pinned ID.
FollowupAutoDelist(m) ==
    /\ autodelistEnabled = TRUE
    /\ saleStatus = "paid"
    /\ remainingQty = 0
    /\ m # soldMarket
    /\ listingStatus[m] = "listed"
    /\ pinnedGen[m] > 0
    /\ listingGen[m] = pinnedGen[m]
    /\ listingStatus' = [listingStatus EXCEPT ![m] = "delisted"]
    /\ delistedByFollowup' = delistedByFollowup \cup {<<m, listingGen[m]>>}
    /\ unauthorizedDelist' =
        (unauthorizedDelist \/ ~autodelistEnabled \/ saleStatus # "paid" \/ remainingQty > 0)
    /\ UNCHANGED <<autodelistEnabled, autoAdjustQtyEnabled, remainingQty,
                   saleStatus, soldMarket, listingGen, pinnedGen,
                   absentCreatedSale>>

\* When stock remains (`remainingQty > 0`) and `autoAdjustQtyEnabled`, follow-up
\* adjusts quantity on other live marketplaces without delisting them.
FollowupAdjustQuantity(m) ==
    /\ autodelistEnabled = TRUE
    /\ autoAdjustQtyEnabled = TRUE
    /\ saleStatus = "paid"
    /\ remainingQty > 0
    /\ m # soldMarket
    /\ listingStatus[m] = "listed"
    /\ pinnedGen[m] > 0
    /\ listingGen[m] = pinnedGen[m]
    /\ UNCHANGED <<autodelistEnabled, autoAdjustQtyEnabled, remainingQty,
                   saleStatus, soldMarket, listingStatus, listingGen,
                   pinnedGen, delistedByFollowup, unauthorizedDelist,
                   absentCreatedSale>>

\* Follow-up checks market `m` and discovers the listing is already gone on the marketplace.
\* Records it as `absent` without creating a sale or recording a delist.
RecordAlreadyAbsent(m) ==
    /\ saleStatus = "paid"
    /\ m # soldMarket
    /\ listingStatus[m] = "listed"
    /\ listingStatus' = [listingStatus EXCEPT ![m] = "absent"]
    /\ UNCHANGED <<autodelistEnabled, autoAdjustQtyEnabled, remainingQty,
                   saleStatus, soldMarket, listingGen, pinnedGen,
                   delistedByFollowup, unauthorizedDelist, absentCreatedSale>>

Next ==
    \/ ToggleAutodelist
    \/ ToggleAutoAdjustQty
    \/ \E m \in Markets : DetectSale(m)
    \/ \E s \in {"cancelled", "refunded", "expired"} : SaleBecomesIneligible(s)
    \/ \E m \in Markets : RelistMarket(m)
    \/ \E m \in Markets : FollowupAutoDelist(m)
    \/ \E m \in Markets : FollowupAdjustQuantity(m)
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
    /\ absentCreatedSale \in BOOLEAN

NeverDelistSoldMarket ==
    \A p \in delistedByFollowup : p[1] # soldMarket

OnlyPinnedListingIdDelisted ==
    \A p \in delistedByFollowup : pinnedGen[p[1]] = p[2] /\ p[2] > 0

NoUnauthorizedAutoDelist ==
    /\ ~unauthorizedDelist
    /\ (remainingQty > 0 => delistedByFollowup = {})

AbsentNeverRecordedAsSale ==
    ~absentCreatedSale

=============================================================================
