# Changelog

Every change to Anteroom, newest first. Anteroom bumps its patch version
on each merged pull request, so a version here is one change. The app reads this
file: Settings → General → About → What's new.

Entry format: `## <version> — <YYYY-MM-DD>` followed by bullets.

## 0.1.1709 — 2026-12-26

- Improved reliability of catalog cache automated tests.

## 0.1.1708 — 2026-12-26

- Cache marketplace category trees and dropdown options on the device with `ETag` revalidation so reloading the listing editor skips re-downloading unchanged catalog data.

## 0.1.1707 — 2026-12-26

- Sped up AI Studio photo saves and reduced storage usage by reusing the saved studio image directly instead of re-downloading, re-encoding, and uploading a duplicate copy.

## 0.1.1706 — 2026-12-26

- Speed up scheduled draft publishing checks when multiple due drafts are queued or waiting for Chrome to reconnect.

## 0.1.1705 — 2026-12-26

- Cache parsed listing-rule markdown files and comp-research prompt templates in memory and split long Anthropic system prompts at the static-rules boundary so cross-item prompt caching hits without changing any prompt text.

## 0.1.1704 — 2026-12-26

- Reduce hosted server memory use by evicting idle cached seller reads and shutting down stopped background worker thread pools.

## 0.1.1703 — 2026-12-26

- Speed up scheduled and dry-run automations by processing non-regenerate items in 25-item batches with preloaded item data and a single database commit per batch.

## 0.1.1702 — 2026-12-26

- Speed up multi-photo uploads and photo reordering by batching photo inserts and order updates into constant database round-trips.

## 0.1.1701 — 2026-12-26

- Renaming or deleting an inventory label across many items now saves updates in batches instead of one database write per item.

## 0.1.1700 — 2026-12-26

- Improved test reliability and developer diagnostics by enforcing deterministic, fast test patterns in CI and local checks.

## 0.1.1699 — 2026-12-26

- Sped up macOS release builds by packaging the standalone Connector in parallel with the desktop app and caching Python dependencies.

## 0.1.1698 — 2026-12-26

- Reduced background database load for seller push notification checks by scoping attention queries to enabled alert types and consolidating delivery lookups.

## 0.1.1697 — 2026-12-26

- Hosted inventory, Today, analytics, and sales ledger reads now use ETag conditional requests (`304 Not Modified`) and cached serialized JSON so unchanged polls and tab switches skip re-serialization and transfer zero response body.

## 0.1.1696 — 2026-12-26

- Bulk edit preview now batch-preloads conversations, active tasks/jobs, marketplace states, and current revisions in 5 constant queries instead of 6 queries per item, and avoids deep-copying read-only `_native_forms` blobs during validation.

## 0.1.1695 — 2026-12-26

- Reject invalid item and marketplace prices before saving changes or sending an update.
- Keep Poshmark activity history accurate when older records use different time zones.
- Recheck agent access when a scheduled listing is due and report when all selected marketplaces already sold the item.
- Verify eBay updates against the price chosen for eBay and prevent duplicate quantity adjustments during recovery.
- Keep failed edits and photo uploads recoverable, and show errors when settings or listing details cannot load.

## 0.1.1694 — 2026-12-26

- Speed up batch and single price markdowns by preloading listing data in bulk, avoiding full revision history scans, and committing once with per-item savepoints.

## 0.1.1693 — 2026-12-26

- Batch promotion previews (`POST /api/promotions/preview`) into fixed database sessions and queries so reviewing many items at once stays fast.

## 0.1.1692 — 2026-12-26

- Speed up post-sale stock checks and auto-delist classification by batching remaining-stock database lookups across incoming sales.

## 0.1.1691 — 2026-12-26

- Speed up bulk Needs Attention dismiss, resolve, and restore actions from MCP assistants by batching database writes into a single transaction.

## 0.1.1690 — 2026-12-26

- Sped up saving listing edits and applying assistant suggestions by reading only the current revision instead of loading every historical revision.

## 0.1.1689 — 2026-12-26

- Skip redundant database settings checks during sale-check cooldown windows to keep background polling lighter and faster.

## 0.1.1688 — 2026-12-25

- Batched category tree and schema database lookups during catalog search and draft category selection so generating listings needs far fewer database round trips.

## 0.1.1687 — 2026-12-25

- Desktop `GET /api/conversations` now caches its pre-serialized JSON response and supports `ETag` / `304 Not Modified` invalidated immediately on SQLite commits, external DB changes (`PRAGMA data_version`), or settings edits.

## 0.1.1686 — 2026-12-25

- Stabilized MCP batch crop storage-error test against concurrent worker execution order.

## 0.1.1685 — 2026-12-25

- Batch per-rule database preloads in Auto-Relist floor-refresh discovery to reduce lock hold time and query round-trips.

## 0.1.1684 — 2026-12-25

- Sped up scheduled Auto-Relist cadence passes by reusing eligible candidates computed during schedule sync instead of re-querying each due listing individually.

## 0.1.1683 — 2026-12-25

- Speed up order sync, order recovery, and unmatched sale reconciliation by batching marketplace listing lookups instead of querying per sale line.

## 0.1.1682 — 2026-12-25

- Sped up bundle preview, creation, viewing, and component edits by batching per-item database queries.

## 0.1.1681 — 2026-12-25

- Made bulk scheduling and bulk unscheduling drafts much faster by batching database lookups and cadence reflow into a single transaction.

## 0.1.1680 — 2026-12-25

- Reduce database round-trips during automatic eBay offer sweeps by skipping ineligible rules before opening per-rule sessions and combining policy approval and waterfall step checks into a single session.

## 0.1.1679 — 2026-12-25

- Speed up eBay and Etsy order sync and recovery by batching sale-amount database lookups and updates per page instead of opening separate database sessions for each order.

## 0.1.1678 — 2026-12-25

- Scope per-item label cost lookups (such as MCP `get_listing`) to only the item's label pool and any transitively overlapping pools instead of loading revision and sale rows for the entire labelled inventory.

## 0.1.1677 — 2026-12-25

- Sped up the Auto-Relist preview by batch-loading candidate readiness data instead of querying each listing separately.

## 0.1.1676 — 2026-12-25

- Bulk copy preview (`batch_preview`) now batch-preloads conversations, active tasks/jobs, marketplace states, revision IDs, and photos in 6 constant queries without loading full `listing_json` blobs.

## 0.1.1675 — 2026-12-25

- Reduced background database work in the promotion scheduler and offer like-event filtering so automated sharing and offers stay responsive under load.

## 0.1.1674 — 2026-12-25

- Faster batch draft generation over MCP by preloading readiness checks and photo roles in constant queries instead of per-item lookups.

## 0.1.1673 — 2026-12-25

- Speed up local and automated code-quality verification checks.

## 0.1.1672 — 2026-12-25

- Speed up automated backend test startup by caching migrated SQLite templates across runs and deferring unused app imports.

## 0.1.1671 — 2026-12-25

- Speed up batch photo crops and local multi-photo uploads through MCP while keeping hosted uploads within seller limits.

## 0.1.1670 — 2026-12-25

- Fetch and decode multiple listing photos concurrently in MCP `get_listing_photos` calls instead of sequentially.

## 0.1.1669 — 2026-12-25

- Reduce local check memory usage on lower-RAM computers by capping concurrent test and build workers automatically.

## 0.1.1668 — 2026-12-25

- Keep hosted background workers within memory limits by enforcing a process-wide cloud runner concurrency cap, loading listing photos only after a runner slot is acquired, and bounding concurrent cloud sale checks.

## 0.1.1667 — 2026-12-25

- Faster response to hosted reliability issues via optional operator error-alert webhooks.

## 0.1.1666 — 2026-12-25

- Speed up local app setup by creating the Python environment with hardlinked packages and offline-first frontend installs.

## 0.1.1665 — 2026-12-25

- iPhone-only development checks now avoid unrelated server tests when only standalone tooling changes.

## 0.1.1664 — 2026-12-25

- Bulk delete preview now batch-preloads item, job, task, bundle, sale, and marketplace state in constant queries instead of 8 queries per item, cutting 300-item previews from ~2,400 SQL queries to ~8.

## 0.1.1663 — 2026-12-25

- Reduce local test and build memory usage by capping frontend test workers on lower-RAM machines and enabling incremental TypeScript builds.

## 0.1.1662 — 2026-12-25

- Speed up eBay offer previews by batching database checks and preview saves across all selected listings.

## 0.1.1661 — 2026-12-25

- Speed up marketplace import page matching and duplicate detection across Poshmark, Mercari, Depop, eBay, and Etsy by batching ownership/rejection lookups and using exact length and LCS upper bounds before sequence matching.

## 0.1.1660 — 2026-12-25

- Speed up loading and bulk-dismissing pending automation approvals by batching database lookups instead of querying per item.

## 0.1.1659 — 2026-12-25

- Reduce idle database write traffic from hosted error-alert polling so background alert checks stay read-only when no alerts are due.

## 0.1.1658 — 2026-12-25

- Sped up opening and saving listings on the web by eliminating redundant database round trips.

## 0.1.1657 — 2026-12-25

- Speed up loading the Home Command Center and Needs Attention inbox by reusing preloaded listing, marketplace, and session data and skipping hidden alert categories.

## 0.1.1656 — 2026-12-25

- Inventory CSV export now reads compact indexed listing fields instead of full marketplace form JSON blobs, cutting export time and peak memory on large shops.

## 0.1.1655 — 2026-12-25

- Bulk marketplace preview (`list`, `delist`, `relist`, `update`, `not_listed`) now batch-preloads conversations, revisions, photos, videos, and marketplace listings in constant queries instead of 6–12 queries per item.

## 0.1.1654 — 2026-12-25

- Batch database reads and writes when saving offer floor prices so bulk floor updates complete faster.

## 0.1.1653 — 2026-12-25

- Support prebuilt hosted sandbox serving in `hosted-sandbox.sh` to speed up hosted browser CI checks.

## 0.1.1652 — 2026-12-25

- Run phone Safari checks in parallel so browser regressions can be caught sooner.

## 0.1.1651 — 2026-12-25

- Validate the `Origin` header on `/api/mcp` requests on both hosted Anteroom and the Mac app, rejecting disallowed browser origins with `403 Forbidden` while continuing to allow non-browser MCP clients.

## 0.1.1650 — 2026-12-25

- Sped up inventory loading, Home/Needs Attention, and sales sync by batching unchanged order-sync reads with zero no-op writes, removing duplicate whole-shop reads and SAVEPOINT round trips, reading compact stored listing fields in desktop facets and price-drift checks, and adding composite indexes for sale sync, cover photos, duplicate photo checks, and latest-job lookups.

## 0.1.1649 — 2026-12-25

- Emit structured JSON audit logs (`anteroom.mcp.audit`) for every MCP `tools/call` invocation with seller ID, caller auth type, token/OAuth ID and label, tool name, target conversation IDs, permission result, outcome, and duration without logging secrets or listing payloads.

## 0.1.1648 — 2026-12-24

- Back hosted MCP and photo-upload failed-auth rate limiting with a shared PostgreSQL table (`anteroom_private.mcp_auth_failures`) and bounded cleanup so brute-force limits hold consistently across multiple Fly.io replicas without blocking the async event loop.

## 0.1.1647 — 2026-12-24

- Add per-seller token-bucket rate limits (general RPC + tighter sub-limits for photo, draft-creation, vision, and marketplace tools) and per-seller in-flight concurrency caps on `POST /api/mcp`.

## 0.1.1646 — 2026-12-24

- Improved public search and AI-assistant discoverability on myanteroom.com with full homepage metadata, a dedicated `/mcp` guide for Claude/ChatGPT/Gemini integrations, and `/llms-full.txt`.

## 0.1.1645 — 2026-12-24

- Ant (the business assistant) can now display inline metric strips, bar charts, and clickable listing tables alongside its answers for sales comparisons, brand rankings, and inventory lookups.

## 0.1.1644 — 2026-12-24

- Added Thrift Vintage Fashion (`thriftvintagefashion.com`) to the background wholesale sourcing catalog sync and MCP sourcing tools (`supplier="thriftvintage"`).

## 0.1.1643 — 2026-12-24

- Show calendar dates for backup and price-drop timestamps older than a week, fix singular/plural counts across bulk and import views, and keep previous rows visible while paging imports or switching analytics periods.

## 0.1.1642 — 2026-12-24

- Pin hosted MCP OAuth discovery metadata, `WWW-Authenticate` challenges, and photo upload links to the canonical public origin instead of trusting arbitrary `Host` headers.

## 0.1.1641 — 2026-12-24

- Added a direct **Update live marketplaces…** handoff after Bulk Edit and Mark Down so you can push saved changes to live listings in bulk without re-selecting them, and updated the copy to stop telling you to update each listing one by one.

## 0.1.1640 — 2026-12-24

- Bounded Depop publish `shop_before` snapshots to a single head page with short-TTL per-seller caching and 24-hour TTL pruning of unsettled `shop_before` journal payloads.
- Cached Depop shop pages per seller during import so listing price lookups resume from the last cursor instead of rescanning from page 1 for every listing.

## 0.1.1639 — 2026-12-24

- Listing forms now warn when another draft, active, or sold item uses the same inventory SKU. Open the match, clear the SKU, or keep it and save as usual.

## 0.1.1638 — 2026-12-24

- Stabilized mobile browser checks for Poshmark custom sizing and listing edit flags so releases are not blocked by teardown races.

## 0.1.1637 — 2026-12-24

- Added a check that resetting a custom description restores the default sections and keeps them after reopening Settings.

## 0.1.1636 — 2026-12-23

- Replaced generic sparkle icons on AI Studio, draft generation, field fill, and Ant fix actions with action-specific icons and tightened UI design rules.

## 0.1.1635 — 2026-12-22

- Ask Ant opens with a brief transition that respects reduced motion. New replies are easier to spot when chat is minimized.

## 0.1.1634 — 2026-12-19

- Keep the business assistant's cached shop snapshot slim and load full listing details only when a lookup asks for them, avoiding retaining every listing's JSON across sellers.

## 0.1.1633 — 2026-12-19

- Build chat and generation marketplace forms from one shared snapshot with cached editor definitions and no forced Mercari quote refresh, while explicit Reload fields still refreshes live choices.

## 0.1.1632 — 2026-12-19

- Keep large eBay image-search bodies out of decoded JS strings, validate base64 incrementally over bytes, and stream the extracted image upstream to cut relay memory copies.

## 0.1.1631 — 2026-12-19

- Poll marketplace sign-in status less often with backoff, and resolve each relay poll in one Directory request without expiry alarm work.

## 0.1.1630 — 2026-12-19

- Load the hosted workspace, sign-in, landing and connector pages on demand, lazy-load the liquid-glass engine and Settings terminal/description-builder chunks, and stop idle preloading editor/chat code so signed-out and first-paint downloads stay light while sidebar pages still open instantly.

## 0.1.1629 — 2026-12-19

- Speed up shop snapshots and inventory lists by reading only each listing's latest photo-analysis size and only Auto-Relist floor history for currently live listings.

## 0.1.1628 — 2026-12-19

- Refresh inventory and home data once per marketplace action or bulk price drop instead of after every selected listing and read-only check.
- Upload hosted photos and bulk-upload folders with bounded concurrency with a request deadline, upload-slot busy retries, and persisted selected photo order, start generating each folder's draft as soon as its photos finish, and keep photo rotation errors in file order.

## 0.1.1627 — 2026-12-19

- Keep hosted Needs Attention checks, device relays and long-running draft workers bounded over long uptimes so they do not slow down or grow in memory.

## 0.1.1626 — 2026-12-19

- Stop hidden listing editors from refreshing photos, marketplace forms, conversation and settings data while another page is open, and refresh them when the listing is shown again.

## 0.1.1625 — 2026-12-19

- Stop chat and listing editors from refetching full messages and listing payloads every second while a draft is generating, and share one jobs query per open draft.

## 0.1.1624 — 2026-12-19

- Speed up hosted measurements and size-tag reads from saved photos, the API inventory summary, price-drop previews on hosted shops, and hosted open-tab checks.

## 0.1.1623 — 2026-12-19

- Keep hosted Needs Attention and the iPhone attention badge fast by caching the inbox like Today, and keep the "waiting for Chrome" alert cheap when many drafts are due.

## 0.1.1622 — 2026-12-19

- Keep inventory sorting, sidebar filters and search responsive on large shops.

## 0.1.1621 — 2026-12-18

- Ignore harmless browser resize notices while checking pages for errors.

## 0.1.1620 — 2026-12-18

- Keep hosted release checks running through brief GitHub connectivity interruptions.

## 0.1.1619 — 2026-12-18

- Warn in Needs Attention before active Poshmark listings reach the 60-day visibility cliff.
- Alert when Poshmark self-sharing has stayed paused for more than a day, and clear the alert once sharing resumes.

## 0.1.1618 — 2026-12-18

- Remove Buyer Inbox, its incoming-offer rule cards, and its background message polling from the app; other automations and Etsy listings are unchanged.

## 0.1.1617 — 2026-12-18

- Keep Mercari and Depop scheduled listings working when the Anteroom tab is closed, reloaded, or frozen, because the Bridge background worker now polls the hosted relay with its own scoped token while Chrome stays open.

## 0.1.1616 — 2026-12-18

- Show a Needs Attention notice and optional email alert when a scheduled listing is still waiting for Chrome, and recover the web relay promptly when the tab comes back online.

## 0.1.1615 — 2026-12-18

- Let connected agents turn on Auto-Relist floor refresh and set a marketplace's incoming buyer offer rule (shared floor, counter band, and below-band action) from the automation tools.

## 0.1.1614 — 2026-12-18

- Make the public FAQ, comparison, cross-listing, and llms.txt pages load on the hosted site instead of answering 500.
- Keep the listing viewer from crashing when a keyboard event has no key.
- Stop buyer inbox background refreshes from flooding error alerts, and fix eBay buyer message reads so they stay within eBay's page limit.

## 0.1.1613 — 2026-12-18

- Mercari Smart Pricing minimums above 95% of the listing price are now caught before listing, and Auto-Relist turns Smart Pricing off instead of leaving a delisted item's replacement refused.
- Failed marketplace listings now show the marketplace's own refusal reason in Needs Attention and when checking an item, instead of only "Mercari refused the listing."

## 0.1.1612 — 2026-12-17

- Flag listings for editing, add an optional reason, and filter Inventory to your flagged items. Flag or clear a whole selection at once from the bulk actions menu.

## 0.1.1611 — 2026-12-17

- Add opt-in per-marketplace offer rules for incoming buyer offers on eBay, Poshmark, Mercari and Depop, saved paused by default and turned on only after you confirm what the rule will do.
- Matching offers create a waiting approval card with a recommended Accept, Counter at your floor, or Decline action and the reason for it; nothing is sent to the marketplace until you confirm.
- Offers below your counter band follow your decline or leave-unanswered choice, missing or invalid floors create no recommendation, and every rule decision is recorded quietly in the item conversation.

## 0.1.1610 — 2026-12-17

- Match wholesale sourcing lots by garment type so t-shirts and blank tops use tee/top comps instead of flannels, and flag when a projection falls back to the store-wide average.
- Extract walkthrough video keyframes for wholesale sourcing lots on hosted Anteroom so agents and sellers can visually audit lot condition and piece mix.

## 0.1.1609 — 2026-12-17

- Accept, decline or counter incoming buyer offers directly from the Buyer Inbox on eBay, Poshmark, Mercari and Depop, with explicit confirmation naming the item, marketplace and amount.
- Counter offers must stay at or above the saved offer floor, above the buyer's offer and no higher than the listing price; invalid counters are refused before anything is sent to the marketplace.
- Each offer action is journaled before the marketplace call, sent at most once, and unknown outcomes ask you to check the marketplace instead of retrying automatically.

## 0.1.1608 — 2026-12-17

- See buyer messages and incoming offers from your connected marketplaces in one seller-scoped Buyer Inbox, grouped by item with unread counts, offer floor and estimated fees/profit, and a link to the listing.
- Reply to buyers from the inbox with optional quick replies or an AI draft grounded in listing facts and seller notes. Every reply needs confirmation, is journaled before sending, and is never retried automatically.
- Buyer names, messages and offers stay seller-scoped and never appear in logs, analytics, exports or MCP responses.
- iPhone push alerts tell you about new buyer offers and messages without including buyer names, message text or offer amounts.
- Signing out with an expired session no longer counts an unconfirmed push-device cleanup as done; the next signed-in account on that phone removes the stale registration.
- Listing-at-offer-floor push alerts compare each saved floor with its matching live marketplace listing and that marketplace's own price.

## 0.1.1607 — 2026-12-17

- Recorded append-only per-item attribution events (`item_events`), photo upload metadata (`uploaded_by`, `upload_surface`, EXIF `taken_at` without GPS, and preserved filenames), and approval decision actors (`decided_by`).

## 0.1.1606 — 2026-12-17

- Get optional iPhone push notifications for sales and their post-sale results, sold items still listed, marketplace reconnects, Auto-Relist gaps, failed jobs, approvals, price-floor hits, and returns needing restock.
- Notifications open the relevant item, approval, or connection, never run a marketplace action, and carry no buyer details or message text. Turning push off, revoking notification permission, signing out, or deleting the account removes this iPhone's token.

## 0.1.1605 — 2026-12-17

- Auto-relist on Poshmark and Mercari now relists old listings whose price has cents at or below your price floor using a whole-dollar price, instead of stopping with an "Enter a whole-dollar price" relist gap.

## 0.1.1604 — 2026-12-17

- Keep long lists on the Automations page compact and scrollable instead of stretching the page.

## 0.1.1603 — 2026-12-17

- Stop failed Poshmark share and bundle attempts from showing as “Publish error” in Needs attention, and clear corrected listing errors automatically.

## 0.1.1602 — 2026-12-17

- Refactored eBay and Etsy API clients to read and refresh OAuth tokens from per-connection credential slots and verify the active connection row on every request.

## 0.1.1601 — 2026-12-17

- Improve keyboard focus visibility on sidebar listing rows and add arrow-key navigation to status tabs, segmented controls, and the editor's marketplace rail.
- Fix missing and doubled accessible names on multi-select buttons, the sidebar Select/Done toggle, marketplace logos paired with text, and notification regions.
- Increase contrast on warning and error text across light and dark themes so status chips and alerts stay readable.
- Point eBay category load errors at the Reload fields button, remove repeated Goals empty-state wording, and use "Choose…" as the empty placeholder for searchable selects.

## 0.1.1600 — 2026-12-17

- Sales records search now waits until you pause typing and keeps the current rows visible while matches load.
- Bulk photo edits start loading draft photos immediately instead of waiting for schedules first.
- Opening a listing from the inventory table starts preparing it on hover, and promotion floor prices load faster for multi-item selections.

## 0.1.1599 — 2026-12-17

- Added deployment-wide `ANTEROOM_EBAY_ENV` host switching with fail-closed validation, relay environment verification at startup, sandbox multi-account eBay connection support, and an isolated `[env.sandbox]` webhook relay configuration.

## 0.1.1598 — 2026-12-17

- Discarding edits for one marketplace now keeps General and your other marketplace edits intact.
- Retrying the same listing preparation or sold-comps lookup no longer charges Smart Credits twice.
- Auto-Relist can now refresh listings after a full cycle at your price floor. Set daily limits and review items when sold prices are too low.

## 0.1.1597 — 2026-12-17

- Keep the Mac app responsive after a sale by moving post-sale auto-delist database work off the main event loop.
- Prevent listing edits from staying stuck at "Saving…" indefinitely when a long-running task is active, surfacing Retry and Discard instead.
- Preserve existing listing-only sale records during partial incremental order-history syncs.
- Require `application/json` Content-Type and validate `Mcp-Session-Id` headers on the `/api/mcp` endpoint.
- Remove the retired "Other" US shipping option from Depop dropdown reference docs.

## 0.1.1596 — 2026-12-17

- Point the eBay form error at **Reload fields**, explain Goals once on Today, and show "Choose…" on empty Condition, Size, and Color fields instead of "Search".

## 0.1.1595 — 2026-12-16

- Scheduled and direct marketplace listings now retry brief hosted photo-storage glitches when preserving approved photos, and say when photo storage is unavailable instead of telling you to review intact photos.

## 0.1.1594 — 2026-12-16

- Tighten hosted database permissions so only the Anteroom API can read, change, or empty shop records.
- Add the owner checklist step to reject known-leaked passwords for hosted sign-in.

## 0.1.1593 — 2026-12-16

- Searching inventory from an agent now filters and paginates in the database, so large shops only load the page they return.

## 0.1.1592 — 2026-12-16

- Bulk edit now covers every field in the listing editor: department, package weight and dimensions, inventory location, each marketplace’s category, and marketplace item specifics, with per-listing explanations when a field or value does not apply.
- Change prices in bulk with a fixed price or a percentage or dollar change, and apply a shipping preset from the sidebar.
- List, delist, relist, update and mark items not listed in bulk from the sidebar on hosted web as well as the Mac app, with explicit marketplace selection, seller confirmation, and per-item and per-marketplace results. Closing a running batch keeps it going, and a failed relist says when a listing was taken down and could not be put back up.
- Promotions and offers are easier to find in the bulk actions menu.

## 0.1.1591 — 2026-12-16

- The inventory table and listings sidebar now remember the status tab, filters, sort, search and scroll position after opening an item, hiding the sidebar or reloading.

## 0.1.1590 — 2026-12-16

- Warn on Today when a marketplace with live listings has not had a successful sale check recently, showing how many live items are at risk and how to reconnect.

## 0.1.1589 — 2026-12-16

- Marketplace descriptions the seller has not edited now follow the General description when saving, updating, or generating, while an edited marketplace description stays and shows a Copy General description action when it differs.

## 0.1.1588 — 2026-12-16

- Keep photo uploads and AI Studio Apply from reporting photo storage as temporarily unavailable when a dropped connection is retried after the photo was already saved.

## 0.1.1587 — 2026-12-16

- Put a draft on hold with a short reason like "Needs model photo" from Schedule… in the editor, on the web and iPhone. A held draft shows "On hold" in your inventory, can't be marked Ready to list or scheduled until you clear the hold, and putting a scheduled draft on hold unschedules it. You no longer need to edit the title to keep it from going out.
- Connected AI agents see when a draft is on hold, can put a draft on hold or clear it, and can't publish or schedule a held draft.

## 0.1.1586 — 2026-12-16

- Dress-shirt and numeric sizes keep their title size once, eBay Chest Size stores the full chest measurement instead of a flat pit-to-pit value, blank marketplace sizes block sending, and men's neck sizes match their letter equivalents across marketplaces.

## 0.1.1585 — 2026-12-16

- Keep Analytics open quickly when switching back to it from another page, keeping your selected view and filters.
- Stop Analytics from refreshing or failing over other pages while you are on a different page.

## 0.1.1584 — 2026-12-16

- Updating a live Mercari listing now sends the selling fee Mercari asks for, so saved edits reach Mercari again.

## 0.1.1583 — 2026-12-16

- Depop's review panel now shows both Package size and Garment size blockers, with a fix button for each correct field, and clears each warning as soon as a saved edit fixes it.
- Depop package size errors now show choice labels and weight limits instead of raw codes such as `under_1lb`; an old size with no matching choice asks the seller to select a valid one.

## 0.1.1582 — 2026-12-16

- Keep an open listing in sync with Anteroom's last save after generation finishes, so your first edit saves instead of asking you to reload.

## 0.1.1581 — 2026-12-16

- Draft generation saves no longer hold the draft task's row lock while they finish their non-lease work, so lease renewals and concurrent saves don't wait on each other during bulk generation.

## 0.1.1580 — 2026-12-16

- Generated listings now default Mercari shipping to buyer pays, keep the Mercari shipping label consistent with the selected label and package weight, and set Poshmark Smart Sell and Mercari Smart Pricing from consistent seller defaults instead of varying between generated items.

## 0.1.1579 — 2026-12-16

- Show each marketplace's quantity in the inventory table when it differs from the item's quantity.

## 0.1.1578 — 2026-12-16

- Isolated the wholesale sourcing backend test fixture so other tests cannot leave rows behind.

## 0.1.1577 — 2026-12-16

- Show plan price, trial length, next renewal, refund terms and a one-step cancellation path in Settings and on iPhone before any checkout.
- Add a Plan & usage screen to iPhone Settings with the current plan and Smart Credit and listing usage.

## 0.1.1576 — 2026-12-16

- Editing a listing's condition (or normalizing Depop condition labels) no longer forces a marketplace field reload on Depop, Poshmark, or Mercari.

## 0.1.1575 — 2026-12-16

- Match Mercari brands carrying common trailing suffixes (such as Outfitters, Sportswear, Apparel, Clothing, Company, Co., and Inc.) to the corresponding Mercari catalog brand instead of defaulting to No Brand.

## 0.1.1574 — 2026-12-16

- Give every page one page heading (Today, Automations and listings no longer repeat their name under the top bar), use the standard page width on Today, and show Today's phone metric cards two per row.

## 0.1.1573 — 2026-12-16

- Reload a marketplace's saved fields on iPhone when they're out of date, so List works again.

## 0.1.1572 — 2026-12-16

- Warn in the editor and in MCP validation when a draft has no photo of the whole item and its cover is a measurement or tag photo, and suggest a later whole-item photo as the cover. Nothing is blocked or published.

## 0.1.1571 — 2026-12-16

- Stop an AI agent's scheduled publish when its Marketplaces access is removed before the scheduled time.

## 0.1.1570 — 2026-12-16

- Keep seller-only and assistant notes out of buyer-visible listing fields such as Poshmark's Other Info, and flag them before a listing can be scheduled.

## 0.1.1569 — 2026-12-16

- Apps you connect to Anteroom (Claude, ChatGPT, Gemini) must now be approved on the connect page or in Settings → Agents before they can read your listings or analytics.

## 0.1.1568 — 2026-12-16

- Keep your chosen Mercari shipping label when the package changes, or switch to the closest label Mercari offers and tell you; a missing label stays an error until chosen.

## 0.1.1567 — 2026-12-16

- Keep shirt-only fields like neckline and sleeve off pants and other bottoms drafts, and fill eBay's Type for them automatically.

## 0.1.1566 — 2026-12-16

- Fixed Depop condition values on generated and saved drafts so display labels like "Used - Good" are saved as Depop's canonical condition slugs while preserving explicit blank clears.

## 0.1.1565 — 2026-12-16

- Read measurements now flags a value far outside the usual range for the garment and its tagged size (for example, a pit-to-pit under about 14" on a women's size 8 or M) as "Check by hand" with the read value and the reason, instead of filling it in silently.

## 0.1.1564 — 2026-12-16

- Combine two or more inventory items into one local bundle draft with linked components, combined measurements and cost shares, marketplace compatibility checks, bundle sale reconciliation, and confirmed unbundling.

## 0.1.1563 — 2026-12-16

- MCP drafts created with a folder or bin placeholder title (such as A7-1) no longer keep that placeholder through generation or copy it into marketplace titles.

## 0.1.1562 — 2026-12-16

- Use one consistent set of text sizes across screens so labels, counters, photo badges and empty states match.

## 0.1.1561 — 2026-12-16

- Delete drafts with only inactive jobs or unlisted marketplace history through MCP, with clear reasons when a live listing, sale, running job, or unconfirmed action blocks deletion.

## 0.1.1560 — 2026-12-16

- Show an error under Price when you enter a negative price or a value outside the marketplace's price limits.

## 0.1.1559 — 2026-12-16

- Keep duplicate-item suggestions reliable when a catalog has many similar pairs.

## 0.1.1558 — 2026-12-16

- Scoped hosted Vault secrets, actor email lookups, account deletion, and device routes to the authenticated actor (`actor_id`) in preparation for multi-seller workspaces.

## 0.1.1557 — 2026-12-16

- Men's dress shirts no longer show a false "sizes do not match" error when their neck size matches the marketplace's letter size.
- Older listings with leftover marketplace fields no longer show those fields as blocking validation errors; they are reported as warnings instead.

## 0.1.1556 — 2026-12-16

- Join the sale-returns and Etsy-eligibility migration heads so hosted deploy and upgrades can run again.

## 0.1.1555 — 2026-12-16

- Lower OpenRouter AI costs by routing to the cheapest fast provider (`sort: price` with a throughput floor) and keeping photo-analysis system prompts static for better prompt caching.

## 0.1.1554 — 2026-12-16

- Sales records now let you record a return with its reason, refund, return shipping cost, returned condition, and restock location or unsellable choice; restocked items return to active inventory, return shipping is recorded as an expense, refunded/cancelled orders reopen automatically and appear in Needs attention until reviewed.

## 0.1.1553 — 2026-12-16

- Stop showing already-live or sold listings in Scheduled Drafts, and clear **Ready to list** when a draft is published manually.
- Keep a draft's publish schedule when saving without changing any fields.
- Cancel a draft's publish schedule immediately on hosted Anteroom when adding, reordering, or deleting its photos.
- Mark restored revisions as **restore** in hosted History instead of **user form**.
- Return accurate Etsy eligibility for modern and vintage drafts in hosted inventory lists.

## 0.1.1552 — 2026-12-16

- When a garment has no brand label but its care tag shows an RN number, listing generation now looks the number up and fills in the brand (for example, RN# 98516 is Coldwater Creek). Numbers shared by several brands or not on file stay Unbranded instead of guessing.

## 0.1.1551 — 2026-12-16

- Show Labels once in the listing's inventory details, under Cost of goods, instead of twice.

## 0.1.1550 — 2026-12-16

- Pause post-sale delist retries while a marketplace connection is signed out, and resume them after reconnecting.

## 0.1.1549 — 2026-12-16

- A bulk edit on a copied or hosted draft now lists and saves only the fields you changed.

## 0.1.1548 — 2026-12-16

- Improved Today snooze button accessible name and replaced native browser validation bubbles on the Today goal form with inline validation errors.
- Fixed PhotoTray to keep the lightbox on the current photo if deletion fails, disable duplicate delete clicks with `role="alert"` errors, and show already-uploaded photos immediately after a connection drop.
- Cleared stale Chrome sign-in error text in Connections once the marketplace session confirms signed in.

## 0.1.1547 — 2026-12-16

- Keep operator error alerts delivering after the error-email storage transition window.

## 0.1.1546 — 2026-12-15

- Add the read-only `get_sourcing_lot_photos` MCP tool so connected agents can visually inspect wholesale sourcing lot photos and optional walkthrough video keyframes as resized images.

## 0.1.1545 — 2026-12-15

- Relax the hosted `/api/marketplace-sales/still-listed` time-window cache TTL from 60 seconds to 30 minutes and pause idle 60-second client polling while live updates are subscribed (#3027).

## 0.1.1544 — 2026-12-15

- Add a dynamic multi-seller isolation test matrix generated from `Base.metadata` covering every `user_id` table, 3-seller Storage/Realtime/device-route isolation, and updated workspace isolation documentation.

## 0.1.1543 — 2026-12-15

- Keep hosted inventory snapshots cached across promotion sharing and offer rounds, batch `/api/marketplace-sales` reads with per-seller snapshot caching, and narrow MCP finance SKU lookups to small inventory fields to reduce hosted database egress (#2984).

## 0.1.1542 — 2026-12-15

- Automation approvals can now be dismissed locally without touching a marketplace, and a reviewed set of pending approvals can be dismissed or approved in bulk with one explicit confirmation per item and named marketplace.

## 0.1.1541 — 2026-12-15

- Seller email alerts can now include an opt-in weekly business review on your chosen weekday, time and timezone. It covers sales and profit, goals and pace, sell-through and stale inventory, missing data, duplicate candidates, price-floor hits, unresolved returns and offers, and Needs attention, saves the report in an Assistant thread, calls no marketplace, and emails once per week.

## 0.1.1540 — 2026-12-15

- Analytics now has a Tax summary by year or quarter with gross sales, refunds, fees, shipping, COGS or inventory purchases, operating expenses mapped to common US and Canadian lines, unsold inventory cost, optional 1099-K reconciliation, warnings for missing figures, and a CSV export.

## 0.1.1539 — 2026-12-15

- An expired or failed marketplace sign-in stops showing an error after 15 minutes instead of leaving Home asking for sign-in indefinitely.
- AI listing generations that never ran (stopped while queued or expired unclaimed) or failed now refund their 5 Smart Credits in the period they were charged; stopping a running generation keeps the charge.
- Depop style, age and source tags accept both labels and native form values and are stored as one canonical label, so `Utility`/`techwear` and `00s`/`y2k` no longer fail validation.

## 0.1.1538 — 2026-12-15

- Add public server-rendered AEO pages (`/cross-listing`, `/compare`, `/faq`), `/llms.txt`, and `SoftwareApplication` / `FAQPage` JSON-LD structured data on `myanteroom.com`.

## 0.1.1537 — 2026-12-15

- Items automatically moved to Finished after a marketplace sale now reopen when that sale is cancelled or refunded.
- eBay 409 conflict responses on refunds, shipments, and offers are now treated as uncertain instead of definite failures, preventing accidental repeats before checking eBay.
- Operator error alerts that recur after 24 hours now send immediately instead of waiting behind the hourly repeat digest gate.

## 0.1.1536 — 2026-12-15

- Verify the signed-in Poshmark, Depop, and Mercari account before Chrome extension and Poshmark Cloud listing, update, draft, and delist actions, add the missing owner check on Depop delists, and block Depop from silently falling back to a default ship-from address when a listing's stock location ZIP does not match any saved Depop address.

## 0.1.1535 — 2026-12-15

- Update approvals now show common-field changes against every targeted marketplace's last-sent revision, with marketplace-specific before values when those revisions differ.

## 0.1.1534 — 2026-12-15

- Update approvals now show every saved change since each marketplace was last sent, including earlier unsent edits and scheduled runs, before you confirm.

## 0.1.1533 — 2026-12-15

- Fixed eBay marketplace form checks reporting Starting bid as missing on fixed-price listings, and aligned Mercari and Poshmark form missing-field checks with values List fills automatically from General and Settings.
- Updated MCP `search_inventory` to derive each item's effective active/sold/draft status from live and sold marketplace records, include `ready_to_list` and validation readiness fields, and exclude `publishing` drafts when `unscheduled_only` is set.
- Normalized common garment tag size abbreviations (`SML`, `SM`, `MED`, `MD`, `LRG`, `LG`, `XSM`, `XLG`, etc.) to standard letter sizes across all marketplaces.
- Collapsed repeated internal spaces in item labels so purchase expenses attach consistently and labels appear once in the picker.

## 0.1.1532 — 2026-12-15

- Scheduled price drops and field changes on live listings now wait in Automations for your Update approval, showing what changed and each marketplace's price, then send once per named marketplace.

## 0.1.1531 — 2026-12-15

- Retry a draft generation that OpenRouter temporarily refuses because too many requests are in flight, waiting only for a valid bounded Retry-After and leaving real credit or key failures alone.
- Tell the seller to try again later when OpenRouter's temporary in-flight wait is too long or retries are exhausted, without changing the saved draft.

## 0.1.1530 — 2026-12-15

- Default Mercari pricing rules now use Mercari's flat 10% fee with no fixed $0.50 charge, and the Mercari note says so.
- A delist that finds the listing already sold on that marketplace records it as ended by that sale instead of a failed delist.
- A Poshmark listing with only some units sold is not treated as ended or deleted; the delist reports a refusal for review while remaining units are still for sale.
- Auto-Relist and bulk Relist leave a marketplace down (for review) instead of publishing a replacement when the old listing has already sold there.
- Mercari listings paused as inactive can be delisted again, and a Mercari listing that is already gone reports as already deleted.
- AI assistants see Anteroom as the starter of scheduled, auto-relist, and after-sale jobs instead of being told the seller started them.
- Added a regression test proving a scheduled publish with no recorded confirmation never runs.

## 0.1.1529 — 2026-12-15

- Hardened Anteroom's engineering guardrails with inline lint/type suppression ratchets, a one-command sandbox visual evidence capture CLI, a TLA+ formal model for post-sale auto-delist follow-ups, agent rule ablation support, and actionable outcome-loop check promotion recommendations.

## 0.1.1528 — 2026-12-15

- You can now delete unsold drafts that were previously listed and unlisted or failed to publish, from the sidebar, bulk select, or the listing editor's menu. Deletion uses a two-step review and confirmation, warns when a private marketplace draft may still exist, and continues to block sold or live items so sales records and active listings stay protected.

## 0.1.1527 — 2026-12-15

- Emit `<meta name="business-profile-verification">` for `ANTEROOM_OPENAI_SITE_VERIFICATION` to match ChatGPT Business Hub's HTML verification tag.

## 0.1.1526 — 2026-12-15

- Etsy: deleting a saved Etsy draft in Etsy no longer blocks listing or saving a new draft—Anteroom now clears the deleted draft and creates a replacement automatically.

## 0.1.1525 — 2026-12-15

- Updated frontend build dependencies to Vite 8.4.3 and patched the `ws` security advisory (`GHSA-37g9-w4hg-h9qr`).

## 0.1.1524 — 2026-12-15

- Support optional environment-driven Google Analytics 4, Microsoft Clarity, and search-engine verification meta tags on the signed-out `myanteroom.com` landing page without loading analytics inside signed-in seller workspaces.

## 0.1.1523 — 2026-12-15

- Update frontend build dependencies to patch a WebSocket security advisory and keep Vite current.

## 0.1.1522 — 2026-12-15

- Fixed recurring and small-percentage automated price drops stalling instead of stepping down toward the price floor.

## 0.1.1521 — 2026-12-15

- Render the desktop **List everywhere…** toolbar button with Liquid Glass styling to match the other primary Liquid Glass buttons.

## 0.1.1520 — 2026-12-15

- Consolidated overlapping MCP write tools (`manage_expense`, `manage_attention_items`, `manage_label`, `review_import_match`, and `read_listing_details`) so full-access MCP connections stay under clients' 64-tool limit without losing any functionality.

## 0.1.1519 — 2026-12-15

- Bulk photo uploads started while an empty draft is open now discard that blank draft once the new drafts are created.

## 0.1.1518 — 2026-12-15

- Allow overriding global labels on individual items during bulk upload, with a one-click reset back to the global labels.

## 0.1.1517 — 2026-12-14

- Clarified bilingual `S/P` (`Small / Petit`) tags in size-tag reading and listing generation so regular Small garments are no longer misclassified as Petite.
- Fixed Depop material validation to recognize materials stored under `depop_specifics.attributes.material` without false warnings.
- Allowed valid women's bottoms waist-inch/numeric/letter and men's dress-shirt neck/letter pairings across marketplaces in listing validation.
- Cleared stale eBay Best Offer auto-accept and minimum-offer thresholds when price drops or auto-relist lower a listing's price below them.
- Fixed MCP `edit_listing` to merge partial `direct_category_ids` updates instead of overwriting other marketplaces' saved categories.

## 0.1.1516 — 2026-12-14

- Show clear seller-facing messages when eBay refuses a listing due to a monthly selling limit, minimum selling requirements, policy rules, or an invalid UPC/EAN/ISBN, and keep expected eBay selling-limit refusals out of operator error alerts.
- Separate hosted error alerts for eBay HTTP 400, 403, and 404 refusals by actual HTTP status without labeling local validation errors as upstream HTTP failures.

## 0.1.1515 — 2026-12-14

- Keep the original eBay listing live during Auto-Relist when saved photos cannot be read or preserved, and reuse the preserved photo copies on the replacement listing without re-copying.

## 0.1.1514 — 2026-12-14

- Quiet noisy operator error alerts for expected offer-automation states (recognized listing-ineligible/removed/sold offer previews, expected overdue blockers such as disconnected Chrome, and transient background like/sales feed network blips) while keeping full activity logs and alerting on genuine failures.

## 0.1.1513 — 2026-12-14

- Refuse eBay and Etsy writes when no active marketplace connection record exists in Anteroom, instead of failing open.

## 0.1.1512 — 2026-12-14

- Fixed hosted Chrome relay cross-loop reads double-reporting timeouts and stopped task cancellations during deploys or user cancellations from raising spurious bridge errors.
- Stopped disconnected Etsy account lookups and already-deleted Etsy delist checks from logging error alerts.
- Filtered expected validation/conflict API refusals, offline connection drops, and benign browser ResizeObserver notices out of automatic browser crash reports.

## 0.1.1511 — 2026-12-14

- Added a **Categories** menu to Today → Needs attention so sellers can hide alert types they do not want in their inbox or badge count (such as Unsent edits) and restore them at any time.

## 0.1.1510 — 2026-12-14

- Prepare Anteroom's hosted MCP server for Google Connected Apps review with concise, client-agnostic tool descriptions and optional `/.well-known/google-connected-apps` domain verification.

## 0.1.1509 — 2026-12-14

- Stop logging a background task error when a seller cancels an in-flight hosted draft chat reply.
- Record aborted hosted upload connections (`ClientDisconnect`) cleanly as client disconnects instead of unhandled server errors.

## 0.1.1508 — 2026-12-14

- Imported eBay item specifics with category-ID prefixes (such as Dress Length and Skirt Length) are read properly instead of being dropped when listing or auto-relisting.
- eBay Auto-Relist now verifies required item specifics and SKU ownership before ending a live listing, keeping the original listing up if a field is missing or another eBay item already uses that SKU.
- Invalid Depop measurements and unsupported Depop category sizes are refused before scheduling, opening a Depop job, or ending a listing in Auto-Relist.

## 0.1.1507 — 2026-12-14

- Keep the full tagged jeans size in General, including Juniors and waist × inseam, and fill each marketplace's closest size in its own fields.

## 0.1.1506 — 2026-12-14

- Added the read-only `export_inventory_csv` MCP tool so connected agents can export inventory CSVs with labels, SKUs, statuses, and listing/sold dates directly from Anteroom.

## 0.1.1505 — 2026-12-14

- Rotating a photo now turns it right away in the photo tray and lightbox, coalesces rapid clicks into a single save, and defers background cleanup and thumbnail uploads so edits finish much faster.

## 0.1.1504 — 2026-12-14

- Added MCP tools (`create_expense`, `update_expense`, and `delete_expense`) so authorized agents can record, edit, and remove business expenses, gated behind a new `Read and write` level for Analytics in Settings → Agents.

## 0.1.1503 — 2026-12-14

- Flag live listings that Auto-Relist has stepped down to their configured price floor, with an **At price floor** filter in the sidebar and inventory table plus row/editor indicators and a Relist review shortcut.
- When regenerating a listing at its price floor (single or bulk), compute the restart price suggestion from the original listing price while respecting your configured floor so you can review the new price and relist to restart Auto-Relist.

## 0.1.1502 — 2026-12-14

- Accept common near-miss photo analysis JSON shapes (null optional text, string flaws, numeric/null measurements) so draft generation completes more reliably instead of failing with malformed photo evidence.
- Log the sanitized failing schema path when photo analysis output is rejected, and avoid sending duplicate operator error reports for the same failed generation.

## 0.1.1501 — 2026-12-14

- Scheduled publishes now wait for a concurrent background action on the same marketplace to finish before starting instead of failing immediately with "Another action is running".

## 0.1.1500 — 2026-12-14

- Fixed Depop preflight and validation rejecting native US package size IDs (`under_4oz`, `under_12oz`, `under_1lb`) and corrupting lowercase IDs (`small`, `medium`, `large`), so fixing Package size on the Depop form clears the review banner.
- Refreshed marketplace preflight checks immediately after saving Item Details, stock location, photos, field defaults, or ships-from ZIP settings so resolved review banners clear without reloading.

## 0.1.1499 — 2026-12-13

- Keep the listing editor form steady when editing a single field instead of remounting the feedback bar or refetching the full marketplace form.

## 0.1.1498 — 2026-12-11

- Depop Auto-Relist keeps the original listing live if Depop no longer offers the replacement’s saved size.

## 0.1.1497 — 2026-12-11

- Keep confirmed delists from showing up as listed or triggering sold-item alerts because of an old imported link.

## 0.1.1496 — 2026-12-11

- Depop now flags a measurement that isn't a number, such as "Short sleeve" in Sleeve length, before you mark a draft Ready to list or schedule it, instead of failing when the scheduled publish reaches Depop.

## 0.1.1495 — 2026-12-11

- Gemini-based assistants (such as Antigravity) can connect to the Anteroom MCP again; they failed every request with an "enum cannot be empty" error. To turn off the Auto-Relist price drop, assistants now send "none".

## 0.1.1494 — 2026-12-11

- Poshmark One Size clothing drafts now automatically use Poshmark's custom `One Size` option when a category has no built-in One Size choice instead of failing validation.
- EU women's numeric sizes (such as `36`) now map to their US equivalents on eBay, Poshmark, and Mercari and validate cleanly alongside the tagged EU size.
- Apparel generation no longer places hoodies and other clothing garments into Accessories categories.
- Tagless generated drafts now default empty brand fields to `Unbranded` (`Other` on Depop), and lowercase `one size` tags are capitalized to `One Size`.
- MCP `search_inventory` now includes `scheduled_status` and `scheduled_publish_at` with an `unscheduled_only` filter, and brand-only edits no longer force unnecessary marketplace form reloads.

## 0.1.1493 — 2026-12-11

- Moved the Bulk generation progress button out of the bottom-right corner into the top bar on desktop and a top strip on phone so it no longer overlaps Ant's chat controls.

## 0.1.1492 — 2026-12-11

- Stopped Needs Attention, inventory badges, and MCP listing reads from flagging unsent edits when only private fields (labels, cost), internal field locks, or another marketplace's specifics changed.

## 0.1.1491 — 2026-12-11

- Added Raghouse Wholesale (`raghouse.com`) full-catalog sweeps to the background sourcing scraper and MCP sourcing tools (`search_sourcing_lots` now supports `raghouse`, `papercrane`, or `all`).

## 0.1.1490 — 2026-12-11

- Added subtle optical glass motion to the photo lightbox controls, minimized Ask Ant launcher, Generate with Ant and landing CTAs, and segmented view switchers (Draft/Active/Sold, Photo Editor tools, and Analytics chart metrics).

## 0.1.1489 — 2026-12-11

- Connected AI assistants with Marketplaces access can now inspect and configure Anteroom automations (Auto-Relist rules and cadence, Scheduled Draft Publishing cadence, promotion automations, eBay auto-offers, and post-sale delist / auto-adjust quantity settings) and schedule drafts onto your daily publishing cadence queue.

## 0.1.1488 — 2026-12-11

- Keep eBay all-listings automatic offers enabled when a single listing gets an unconfirmed send result or an interrupted send on restart, blocking only that listing until checked in Seller Hub.

## 0.1.1487 — 2026-12-11

- Stopped showing the temporary "Refreshing choices…" banner during background marketplace form refreshes so listing fields no longer jump up and down.

## 0.1.1486 — 2026-12-11

- Add age- and margin-adjusted offer guidance (buy outright vs. target offer, walk-away max, and estimated landed ROI at offer) to MCP wholesale sourcing lot projections and the PaperCrane sourcing skill.

## 0.1.1485 — 2026-12-11

- Added a read-only `check_marketplace_status` MCP tool so AI assistants can check and settle uncertain marketplace listings before publishing, matching Anteroom's Check button.
- Included Chrome Bridge connection status and running extension version in `get_account_settings` over MCP so outdated or disconnected Bridge extensions are visible immediately.

## 0.1.1484 — 2026-12-09

- Show per-marketplace listing history (listed, relisted, delisted, and sold dates) on each marketplace form in the listing editor.

## 0.1.1483 — 2026-12-09

- Added read-only wholesale sourcing tools (`get_sourcing_profile`, `search_sourcing_lots`, and `get_sourcing_lot`) to Anteroom MCP along with a background PaperCrane Wholesale catalog sync so connected AI agents can rank active wholesale bundles against your sourced (`COG > 0`) store performance.

## 0.1.1482 — 2026-12-09

- Fixed MCP `edit_listing` silently reverting updates to marketplace fields that were already locked by a previous edit.

## 0.1.1481 — 2026-12-09

- Keep the marketplace draft link when a direct draft save or publish ends unconfirmed, so Check can verify it and clearing the alert won't create a duplicate draft.

## 0.1.1480 — 2026-12-09

- Stop injecting 8,000 characters of listing copy, pricing, and dropdown rules into the photo-analysis vision call so image readings stay focused on `PHOTO_EVIDENCE_SCHEMA`.
- Remove all-caps prompt boosters and the unused Extractor/Verifier persona ritual from `skills/list-this/SKILL.md` while preserving all marketplace, evidence, and formula rules.

## 0.1.1479 — 2026-12-09

- Fixed Mercari waist sizes (e.g. 32–52 in.) being rewritten to smaller waist labels like "25 in." when saving or normalizing drafts.

## 0.1.1478 — 2026-12-09

- Editing an unrelated field on a listing no longer locks auto-copied Depop measurements or triggers a false Depop measurements validation warning.

## 0.1.1477 — 2026-12-09

- Keep the listing chat system prompt stable across multi-step field edits and enable OpenRouter Anthropic prompt caching so hosted edits reuse cached context faster.
- Use minimal reasoning effort on quick mechanical calls (such as category selection and JSON repairs) when a higher reasoning effort is configured, and raise MiMo photo analysis output budget to 8,192 tokens.

## 0.1.1476 — 2026-12-09

- Flag missing or blank Poshmark sizes (`inventoryRows`) during draft validation and in `get_marketplace_form` instead of silently passing them.

## 0.1.1475 — 2026-12-09

- Log sanitized server-side error metadata (provider, model, operation, error type, and HTTP status) when a hosted AI provider call fails, without exposing credentials or prompt contents.

## 0.1.1474 — 2026-12-09

- Keep automatic eBay offers enabled when a single listing is rejected (such as an eBay 409 conflict) and finish in-flight eBay offers before a server deploy restarts the worker so they are not left unconfirmed.
- Reuse the cached Mercari session during automatic offer scans instead of re-initializing on every listing, reducing mid-round Mercari browser checks and sign-out pauses.

## 0.1.1473 — 2026-12-09

- Tell the sold-comps research model its actual search budget (4 sold / 2 active searches) instead of mismatched 8 / 4 estimates so searches finish cleanly without being cut off.

## 0.1.1472 — 2026-12-09

- Keep keyboard focus inside the bulk upload dialog when tabbing past the Labels input while label suggestions are open.

## 0.1.1471 — 2026-12-09

- Prevent Depop publishing failures caused by sleeve styles like "Long sleeve" being filled into Depop's numeric sleeve-length measurement field.
- Recover Mercari delisting automatically when Mercari evicts a persisted GraphQL query hash (`UpdateItemStatusMutation`).
- Stop flagging unchanged live marketplaces with false "unsent edits" alerts after Auto-Relist drops the price on another marketplace.
- Defer Auto-Relist cleanly when another automation job is temporarily using the marketplace slot instead of creating a failed relist alert in Needs Attention.

## 0.1.1470 — 2026-12-09

- Fixed hosted seller email alerts and test emails failing on Postgres with a temporary cloud data error when checking the daily send budget.

## 0.1.1469 — 2026-12-09

- Speeds up pricing automation previews, marketplace listing sheets, Home and Attention loading, Inventory loading, Analytics, and Sales records by removing per-item N+1 database queries and redundant duplicate-item scanning.
- Makes the Inventory analytics tab, breakdown search, Inventory table scrolling, and large brand pickers respond faster with less DOM work.

## 0.1.1468 — 2026-12-09

- Removed unused frontend stylesheets, unreachable UI modules, and dead backend and Chrome Bridge helpers with no behavior changes.
- Consolidated duplicated cadence scheduling, AI provider, settings, MCP tool schema, API client, photo review, and Chrome Bridge helpers into shared modules.

## 0.1.1467 — 2026-12-09

- Speed up CI and local checks by caching Alembic schema metadata and per-revision template databases, applying non-durable Postgres test settings, scaling backend CI to 4 shards, caching Playwright browsers with 4 internal shards, splitting minimal Python extras, and running independent frontend/code-health checks in parallel.

## 0.1.1466 — 2026-12-09

- Prevent transient `main` CI flakes from stalling hosted deploys when a later commit's push CI runs and passes the failed checks, harden mobile WebKit hit-target layout checks against drawer transitions, and deduplicate hosted deploy failure alert issues.

## 0.1.1465 — 2026-12-09

- Cleaned up nested borders, redundant status badges, uppercase headers, and technical jargon across Today, Expenses, Automations, and Settings.

## 0.1.1464 — 2026-12-08

- Resume automatic offers, recent-like backfills, and mid-relist replacement publishes immediately when Chrome / Anteroom Bridge reconnects after a disconnect.

## 0.1.1463 — 2026-12-08

- Added end-to-end request correlation IDs across Anteroom and the webhook relay for faster troubleshooting, centralized default-safe feature flags for safer hosted rollouts, and expanded automated static, differential, mutation, formal, and instruction-eval checks.

## 0.1.1462 — 2026-12-08

- Replaced the remaining "Vendoo import" order label in the Sales Ledger with "Imported sale".

## 0.1.1461 — 2026-12-08

- Fix marketplace action startup cleanup and request-cancellation handling so failed or interrupted listing, check, and delist starts cannot deadlock a marketplace slot.
- Prevent duplicate hosted scheduler runs during temporary database delays and harden cross-machine locking for marketplace checks, resets, marks, and scheduled-draft edits.
- Require strict boolean confirmations across scheduled-draft, auto-relist, and price-push inputs, enforce runtime write permits and AI streaming total deadlines, and report dead hosted schedulers or inconsistent job states in health checks and operator alerts.

## 0.1.1460 — 2026-12-08

- Added a social preview image (`og:image`), `sitemap.xml`, `apple-touch-icon.png`, `favicon.ico`, legal page SEO metadata, a branded 404 page for unknown browser URLs, and immutable browser caching for hashed frontend assets on myanteroom.com.

## 0.1.1459 — 2026-12-08

- Removed the experimental **Use Vendoo** workflow, Vendoo Chrome extension permissions and handlers, and remaining Vendoo references from Anteroom.

## 0.1.1458 — 2026-12-08

- Bulk listing now opens a full label history dropdown when you click the **Labels** field (showing recent, item, expense-linked, and colored labels) and notes when a chosen label automatically calculates Cost of goods.
- Retired the legacy **Box** field and **Analytics → Boxes** tab in favor of label-linked inventory purchase expenses, automatically migrating any existing bought boxes into inventory purchase expenses and item labels without double-counting Cash P&L.

## 0.1.1457 — 2026-12-08

- Expand automated test coverage across pricing rules, profit and loss accounting, post-sale auto-delisting, scheduled drafts, mobile button tap targets, and release checks so regressions are caught before shipping.

## 0.1.1456 — 2026-12-08

- Tighten automated safety, authentication, and network-timeout checks across the app, browser bridge, and webhook relay to prevent hung requests and regressions before release.
- Trim and sync the listing-generation instructions with current marketplace options so generated drafts stay within prompt limits and use valid Depop, Poshmark, and eBay values.

## 0.1.1455 — 2026-12-08

- Show a live, dismissible **Getting started** checklist on **Today** (with live status for AI, marketplaces, and creating or importing your first listings) that can be reopened anytime from **Settings → General** on both web and Mac.
- Improve Mac onboarding: stop auto-dismissing the first-run guide on open, remove Brave Search from first-run steps, add direct eBay/Etsy setup, stop opening Vendoo when connecting Chrome, and show actionable feedback if Anteroom Bridge doesn't connect.
- Mark unconnected marketplaces as **Not connected** with a direct connect button in the listing editor and **List everywhere…**, and explain why **List…** waits on a blank draft.
- Improve **Settings → Connections** and sign-up: place **Anteroom Bridge** above browser marketplaces when disconnected, detect non-Chrome browsers, show neutral **Waiting for sign-in in Chrome** status with focus re-check, gate Poshmark Cloud sign-in on Chrome sign-in, prevent popup-blocked eBay/Etsy OAuth, add a dedicated **Check your email** sign-up screen with password visibility toggle, and surface inline hints for partial Etsy defaults and missing eBay Business Policies.
- Add a clear photo dropzone and discoverable **Generate with Ant** action on blank drafts, link missing-AI errors directly to **Settings → Providers**, default hosted Providers to an API-key provider, add starter CTAs to empty Inventory/Sidebar/Assistant views, and standardize extension naming to **Anteroom Bridge**.

## 0.1.1454 — 2026-12-08

- Fixed men's bottoms size normalization (`31 x 30` → waist `31` + eBay inseam) and Mercari waist size matching (`31` → `31 in.`) so eBay, Mercari, and Depop sizes populate cleanly during draft generation without mis-matching disjoint kids' size ranges.
- Ensured listing weight always determines Depop package size over a conflicting model-guessed tier when unlocked.
- Improved Mercari and Depop brand lookup so `"Polo by Ralph Lauren"` resolves to `"Polo Ralph Lauren"` instead of unbranded/`Other`.
- Cleaned up generated listing copy by replacing `"Measurements: See photos"` placeholders on marketplace tabs when concrete measurements exist, collapsing duplicate words in titles, deduplicating identical flaw bullets, and tightening photo-analysis rules for missing buttons, detail close-ups, and handwritten tag names.

## 0.1.1453 — 2026-12-08

- Poshmark Auto-Relist keeps your live listing up if Smart Sell is enabled and the replacement has no positive Lowest Price.

## 0.1.1452 — 2026-12-08

- Added daily **Relist cadence** and scheduled relist slots for Auto-Relist (Poshmark, Mercari, and Depop) so sellers can spread relists evenly across their chosen hours and active days, see upcoming scheduled relists, and skip individual slots with automatic reflow.

## 0.1.1451 — 2026-12-07

- Scheduled drafts and Auto-Relist rules now wait cleanly while the Chrome extension is disconnected—without failing scheduled drafts or burning Auto-Relist daily caps and backoffs—and resume automatically once Chrome reconnects.
- Mixed multi-channel scheduled drafts publish ready API/Cloud channels while deferring disconnected Bridge channels, and on reconnect select only the never-attempted scheduled channels (at most once each, with the original revision and selection) while leaving already-listed and excluded channels untouched.
- Reconnecting the Chrome extension on Mac or the web now immediately checks unconfirmed removals, retries eligible post-sale delists and quantity/Mercari relist syncs, and catches up on due scheduled drafts, Auto-Relist rules, sale checks, and promotion rounds.

## 0.1.1450 — 2026-12-07

- Auto-Relist checks for stale listings every 30 minutes instead of every 5, skips a marketplace while its Chrome, cloud session or eBay connection is not available, and Auto-Relist and offer rules stop re-reading your whole shop when nothing changed, so the hosted service uses far less database traffic while idle.

## 0.1.1449 — 2026-12-07

- Categories load faster right after an update: Anteroom reads them from its own copy instead of downloading them again from the database.

## 0.1.1448 — 2026-12-07

- Desktop MCP reports generation as running until marketplace field saves finish, so agents can safely edit or regenerate after completion.

## 0.1.1447 — 2026-12-07

- Added a maintenance tool to enable caching for older hosted photos and thumbnails.

## 0.1.1446 — 2026-12-07

- Simplified the release and merge-lane checks to queue pull requests automatically once CI and linked-issue checks pass.

## 0.1.1445 — 2026-12-06

- Keep listing dropdowns in view when their fields receive focus.

## 0.1.1444 — 2026-12-06

- Trim repository agent instructions and remove redundant per-component notes without changing app behavior.

## 0.1.1443 — 2026-12-06

- Preview updated plans and Smart Credit allowances in Settings → Usage. Every paid plan includes unlimited manual and bulk cross-listing.

## 0.1.1442 — 2026-12-06

- Get optional email alerts for sales, sold items still listed, marketplace sign-ins, and Auto-Relist problems. Choose instant alerts or a daily digest and preview your email in Settings → Notifications on the web and iPhone.

## 0.1.1441 — 2026-12-06

- Reject malformed non-finite numbers cleanly on the desktop API and require strict boolean confirmation on direct marketplace actions.

## 0.1.1440 — 2026-12-06

- Add opt-in GitHub Merge Queue support behind `MERGE_QUEUE_ENABLED` for eligible organization repositories (kept off on `btxbtwn/anteroom`).

## 0.1.1439 — 2026-12-06

- Bump `filelock` to `>=4.3.0` to address security advisories reported by `pip-audit`.

## 0.1.1438 — 2026-12-06

- Anteroom on the web no longer asks its database for new work several times a second while nothing is waiting. Drafts and assistant answers still start right away.

## 0.1.1437 — 2026-12-06

- The listing assistant never makes up a SKU. Generating, regenerating, filling empty fields and chat keep every SKU you or an import saved, including marketplace SKUs you left blank. Chat, the business assistant and the automations it drafts can only use a SKU you typed yourself.

## 0.1.1436 — 2026-12-05

- Flag a mismatched General size when a numeric women’s jeans tag is recorded.

## 0.1.1435 — 2026-12-05

- Edit SKU, labels, cost of goods, and quantity directly below Marketplaces. General now shows the Anteroom logo.

## 0.1.1434 — 2026-12-04

- Load hosted listing photos and kept thumbnails directly through reused short-lived Storage CDN links instead of proxying image bytes through the API server, while preserving per-seller device caching and automatic fallback.

## 0.1.1433 — 2026-12-04

- Read freshly uploaded photos from the web Machine's local cache over Fly's private network before downloading them from cloud storage in background jobs.

## 0.1.1432 — 2026-12-04

- Photo thumbnails on myanteroom.com appear faster after you upload a photo and after the app updates.

## 0.1.1431 — 2026-12-04

- Added a server-signed remote config endpoint (`/api/bridge-config`) and dedicated extension verifier for safe, non-executable Anteroom Bridge parameters (Poshmark query version tokens and emergency marketplace kill-switches) with bundled offline defaults and per-operation pinning.

## 0.1.1430 — 2026-12-04

- Moved Depop condition and color normalization to the Anteroom server and seller-facing marketplace error copy to the web app so future mapping or wording updates no longer require an Anteroom Bridge extension release.

## 0.1.1429 — 2026-12-04

- Guard hosted background loops and open-tab refreshes against unexpected database egress, and avoid unnecessary background database work on idle accounts.

## 0.1.1428 — 2026-12-04

- Reduce stored hosted photo file sizes using optimized progressive JPEG encoding and a 2048px maximum dimension.

## 0.1.1427 — 2026-12-04

- Prevent brief 503 errors during hosted updates by keeping the old server open for a short drain window while traffic shifts to the new one, and batch rapid consecutive hosted deploys into fewer updates.

## 0.1.1426 — 2026-12-04

- Stabilize the hosted assistant shop-snapshot idle-deadline test so CI runner pauses no longer trip its timeout.

## 0.1.1425 — 2026-12-04

- Speed up sandbox browser verification during releases by running desktop, phone, and WebKit checks across parallel runners with two shards each.

## 0.1.1424 — 2026-12-04

- Speed up database verification during releases by reusing the pre-migrated test template across the remaining hosted test suites.

## 0.1.1423 — 2026-12-04

- Verify saved Vendoo edits survive a reload without competing navigation.

## 0.1.1422 — 2026-12-04

- Speed up hosted browser verification during releases by running desktop and phone checks in parallel.

## 0.1.1421 — 2026-12-04

- Faster internal checks for interface and browser-extension updates; no change to how Anteroom works.

## 0.1.1420 — 2026-12-04

- Faster, more reliable internal releases and update checks; no change to how Anteroom works.

## 0.1.1419 — 2026-12-04

- Faster internal testing and builds; no change to how Anteroom works.

## 0.1.1418 — 2026-12-04

- Faster internal testing and builds; no change to how Anteroom works.

## 0.1.1417 — 2026-12-04

- Open `myanteroom.com` tabs now reconnect automatically when Anteroom Bridge installs or updates in Chrome, without needing a manual page refresh.

## 0.1.1416 — 2026-12-04

- Added an external Google Cloud hosted watchdog (`deploy/gcp-watchdog/`) and Cloud Monitoring uptime alert setup for `#2373` so Fly OOM kills, Machine exits, failing health/readiness checks, and broken alert mail reach the operator from outside Fly.io.

## 0.1.1415 — 2026-12-03

- Cut repeated hosted shop refreshes during draft generation, marketplace jobs, and automated promotion rounds so open tabs stay responsive and use much less database bandwidth.

## 0.1.1414 — 2026-12-03

- Clicking **Review duplicates** in Today → Needs attention now opens a side-by-side comparison popup showing both flagged listings' photos and details, where you can merge them, mark them as not duplicates, or open either listing instead of navigating to Listings settings.

## 0.1.1413 — 2026-12-03

- Inventory search no longer reports sold-out items as live on the marketplace where they sold.

## 0.1.1412 — 2026-12-03

- Clicking the current page in the navigation rail now keeps that page open.

## 0.1.1411 — 2026-12-03

- Upload hosted photos to cloud storage with long-lived CDN cache headers instead of `no-store`, so photos are served from cache instead of re-downloaded every time. Videos stay uncached.

## 0.1.1410 — 2026-12-03

- Hosted Inventory, Analytics and Sales Ledger read fewer rows when building your shop. Profit & Loss shares repeated requests for the same report.

## 0.1.1409 — 2026-12-03

- Fixed Poshmark order-history imports double-counting selling fees (e.g. $5.90 instead of $2.95, or 40% instead of 20%) and automatically refresh affected settled Poshmark orders on the next sync.

## 0.1.1408 — 2026-12-03

- Hosted operator alert, database watch, and feedback emails now deliver through Resend's HTTPS API instead of Google Workspace SMTP, with documented Resend Custom SMTP setup for Supabase Auth.

## 0.1.1407 — 2026-12-03

- Attach inventory purchase expenses to an inventory label to automatically calculate rolling-average cost of goods across tagged drafts, active listings, and sold items, with residual splitting after manual overrides.
- Show linked label cost pools, live per-item cost, and warnings on Business Expenses, Item Details, Inventory Analytics, and MCP tools, and keep linked expenses updated when renaming a label.

## 0.1.1406 — 2026-12-03

- Hosted listing generation and scheduled automations now cache per-seller learned field options in memory and read compact listing projections instead of full listing documents, cutting repeated database transfers.

## 0.1.1405 — 2026-12-03

- Make Anteroom MCP server instructions, tool descriptions, and hosted setup prompts explicitly state that the MCP connects to the seller's hosted Anteroom account (myanteroom.com) only, not the Mac desktop app.

## 0.1.1404 — 2026-12-03

- Add `crop_listing_photos` to Anteroom MCP so connected AI assistants can apply centered preset crops (such as `1:1` square), custom single-photo crop boxes, or crop resets without dropping rotations or AI Studio edits, and include photo dimensions and crop status in `get_listing_photos`.

## 0.1.1403 — 2026-12-03

- Keep all three browser checks on the same runner image while retaining their individual results and diagnostics.

## 0.1.1402 — 2026-12-02

- Fixed Anteroom Bridge's Chrome Web Store link and automated store release ID (`pdpgcemeaaldpbncpaejkoebenjfdofe`) so Chrome Web Store releases and install links reach the published extension.
- Stopped cancelling in-review Chrome Web Store submissions when newer changes land, and stopped prompting web sellers to update Bridge before a required capability is missing.

## 0.1.1401 — 2026-12-02

- Preparing a saved listing reads its learned marketplace fields once, reducing hosted database traffic.

## 0.1.1400 — 2026-12-02

- Listing generation no longer searches sold and live comps unless you turn on **Sold and live comps during generation** in Settings → Listings → Comps. It starts off. On the Mac it uses your own AI provider. Hosted plans can't turn it on yet because it will cost extra Smart Credits, and that rate is still being reviewed. **Search sold comps** in Regenerate still works whenever you click it.

## 0.1.1399 — 2026-12-01

- Test mobile accessibility for custom listing formulas with the feature explicitly enabled.

## 0.1.1398 — 2026-12-01

- Updates reach myanteroom.com sooner on busy days: a release no longer fails just because its final checks were still waiting in line.

## 0.1.1397 — 2026-12-01

- No change to the app: the step that starts a finished change's final tests no longer runs after results that cannot have made anything ready.

## 0.1.1396 — 2026-12-01

- Sales on your online account no longer write item titles into the server logs.

## 0.1.1395 — 2026-12-01

- The separate Marketplaces page is gone. Each marketplace's **Import** button now sits on its row in Settings → Connections and opens a full-screen importer for that marketplace, with a Back button to return. Settings search finds "Import from eBay" (and Etsy, Poshmark, Mercari, Depop) too.
- Settings → Connections on the web shows Anteroom Bridge's live status with Connect and Disconnect, the same connection as the account menu, and it keeps carrying your marketplace actions whichever page you open.
- Recovering older eBay and Etsy orders is now under Settings → Connections → After a sale → Recover older orders.
- Sales reporting stays in Analytics and eBay offers in Automations; the eBay and Etsy seller dashboards and the sale calendar were removed.

## 0.1.1394 — 2026-12-01

- Removed the Save draft button from a listing's marketplace actions on web, Mac, and iPhone.

## 0.1.1393 — 2026-12-01

- Fill more marketplace fields after generating a listing: eBay's required item specifics such as Format, Book Title and Unit Quantity are now filled from your photos, quotes that differ only in capitals or spacing count, and one marketplace failing no longer stops the others from being filled.

## 0.1.1392 — 2026-12-01

- When a garment has measurements but no size tag, Anteroom uses one estimated size in the title and across marketplaces and explains the estimate in the description.

## 0.1.1391 — 2026-12-01

- Unresolved Auto-Relist failures, unconfirmed marketplace relist outcomes, and failed scheduled automation runs now appear in Home's Needs Attention list and clear automatically once resolved.

## 0.1.1390 — 2026-12-01

- Stop expected waits on marketplaces, Chrome and AI photo work from being reported as slow, so those warnings no longer crowd the error emails. Slow screens and saves are still reported after 5 seconds.

## 0.1.1389 — 2026-12-01

- Show marketplace review issues only in the upper review header instead of repeating them below, with **Fix with Ant** placed next to each **Fix** field button.

## 0.1.1388 — 2026-12-01

- Catch conflicting sizes across General, eBay, Poshmark, Mercari, and Depop during draft validation before scheduling or listing.

## 0.1.1387 — 2026-12-01

- Clear scheduled draft publishing errors once the listing is live on every marketplace it failed on, and show plain-language failure messages instead of "down, needs relist".
- Add an **Open listing →** button (matching Home's Needs attention) to Scheduled draft publishing rows and publish history entries.

## 0.1.1386 — 2026-12-01

- Make custom title and description formulas opt-in in Settings, using the general formulas automatically when off and never blocking listing edits on formula validation.

## 0.1.1385 — 2026-12-01

- Speed up loading wholesale boxes by reading only items assigned to a box instead of every item in the shop.

## 0.1.1384 — 2026-12-01

- General now offers numeric apparel sizes such as 12. When eBay cannot represent a women's jeans tag size, the Size field explains what to check.

## 0.1.1383 — 2026-12-01

- Skip redundant background post-sale delist follow-up reads on hosted accounts when no listings, sales, or settings changed and no retry is due.

## 0.1.1382 — 2026-12-01

- Your hosted account's Chrome relay no longer attempts database timing writes for promotion previews and like checks that don't belong to a listing job, avoiding unnecessary database errors.

## 0.1.1381 — 2026-12-01

- Keep the account-settings tests aligned with Depop and Mercari connecting through Chrome and Poshmark supporting Cloud.

## 0.1.1380 — 2026-12-01

- Replace deleted or already-published Depop drafts automatically when Depop answers HTTP 404 instead of failing on every retry.

## 0.1.1379 — 2026-12-01

- Hosted warnings and errors now reach server logs with credentials and private diagnostic values removed, making problems easier to investigate.

## 0.1.1378 — 2026-12-01

- Show which listings need marketplace fields faster when you browse inventory.

## 0.1.1377 — 2026-12-01

- Default Poshmark pricing rules now use the $2.95 flat fee on sales under $15 and 20% from $15 up, with the fee note updated to match.

## 0.1.1376 — 2026-12-01

- Anteroom agents now show Depop publishing through Chrome and report the separate Cloud sign-in for sales checks, imports, and delists.

## 0.1.1375 — 2026-12-01

- Depop now uses your connected Chrome for sales checks, imports, and delisting. Saved Depop Cloud sign-ins are removed, and Settings shows one Chrome sign-in row each for Depop and Mercari. Poshmark can still connect in Cloud.

## 0.1.1374 — 2026-12-01

- Etsy category suggestions use the General category and the item's type to keep everyday clothes out of Swimwear, Pajamas and Kids' Clothing.

## 0.1.1373 — 2026-12-01

- Show active inventory filters as removable chips under the status tabs with a Clear all action, and name active filters and search queries in empty lists with a Clear filters button in both the sidebar and inventory table.

## 0.1.1372 — 2026-12-01

- Show renamed listing titles in the sidebar right away without reloading the whole inventory list, and restore the previous title if saving fails.

## 0.1.1371 — 2026-12-01

- Add previous and next item controls (and `K`/`J` or `Alt+↑`/`Alt+↓` shortcuts) to the listing editor header so you can step through the current sidebar tab, search, and filters on phone and desktop without going back to the list.

## 0.1.1370 — 2026-12-01

- Hiding the listings sidebar keeps your selected listings intact and keeps any running bulk regenerate or price-drop batch visible with its **Stop batch** button at the top of the workspace.

## 0.1.1369 — 2026-11-30

- An open Anteroom tab no longer reloads your whole shop every minute while background sale and promotion checks find nothing new.
- Saving amounts on a sale that hasn't settled yet no longer asks you to reload the record just because Anteroom checked your orders again.

## 0.1.1368 — 2026-11-30

- Your hosted account's timed sharing, offer and auto-relist checks now read only what they need from each listing, so they use far less of the hosted database's bandwidth. When and what they send is unchanged.

## 0.1.1367 — 2026-11-30

- Say where each item is stocked. Add your stock locations under Settings → Listings, pick one in Item Details, and its listings ship from that ZIP. With two or more locations, an item needs one before it can be listed, and eBay's item location is checked before anything goes live.

## 0.1.1366 — 2026-11-30

- An open Anteroom tab no longer re-reads your whole shop on a timer while live updates are connected; changes still show right away, and the timer comes back if live updates drop.
- Home, Analytics, the sales overview and the sales ledger answer a repeat visit with nothing changed without re-reading every item and sale.
- While you make many changes in a row, such as a bulk photo upload, the sidebar refreshes at most every 5 seconds and Home, Analytics and the sales ledger at most every 15 seconds, and always once more after your last change.
- A sale you edit or remove in the sales ledger updates in the list at once.

## 0.1.1365 — 2026-11-30

- Added an automatic daily publishing cadence for scheduled drafts: set a daily limit, time window, and active days on Automations, then choose either Cadence or Specific time when scheduling drafts so queued drafts fill slots automatically and reflow when drafts are unscheduled, edited, sold, or deleted.

## 0.1.1364 — 2026-11-30

- Updating a Depop listing that has more than 8 photos no longer ends as a failed update. Depop still gets the first 8, and the photos section still shows which ones.

## 0.1.1363 — 2026-11-30

- AI assistants can now create untitled drafts for listing generation so generated titles are written from the photos instead of keeping a placeholder title, and can unlock seller-locked fields on existing drafts before regenerating.

## 0.1.1362 — 2026-11-30

- Fixed tapping **Looks right** on Poshmark's closest-match category hint on a phone so it clears the hint and keeps the category instead of being intercepted by the **Fill Category with Ant** button's touch target.

## 0.1.1361 — 2026-11-30

- Refuse price pushes, automation approvals, and live auto-relist runs with 403 in sandbox mode before reaching marketplace code, while keeping local price edits and auto-relist dry runs working.

## 0.1.1360 — 2026-11-30

- Remove Suggestions from the sidebar, inventory rows, empty state, and iPhone inventory.

## 0.1.1359 — 2026-11-30

- Fix profit calculations so orders without a recorded shipping label cost never count buyer-paid shipping as profit, and show when fees or shipping costs are missing on Today and Analytics.
- Align Analytics and Sales records date ranges with your local time zone and add a Today period filter so Today and Analytics match for evening sales.

## 0.1.1358 — 2026-11-30

- Normalize spelled-out letter sizes (such as XLARGE, X-LARGE, EXTRA LARGE, and XXLARGE) to standard abbreviations (XL, XXL) when reading size tags.

## 0.1.1357 — 2026-11-30

- Fix the browser-check configuration tests so they pass on Macs as well as release build servers.

## 0.1.1356 — 2026-11-30

- Center the item and trim excess padding when you use Remove background on its own in AI Studio.

## 0.1.1355 — 2026-11-30

- An AI agent's listing check now includes each marketplace's saved form, so a draft it calls ready is no longer refused when you schedule it.
- When a marketplace form stops a draft from being scheduled, the message now names the marketplace, for example "Mercari: Shipping label…".

## 0.1.1354 — 2026-11-30

- Generating drafts and changing a category no longer re-reads the whole eBay category list each time, so drafts tie up the database less while many are generating.

## 0.1.1353 — 2026-11-30

- Anteroom clears eligible older copies of hosted listings after keeping the 20 most recent unreferenced versions. Versions needed for publishing, sale handling, and price history stay available.

## 0.1.1352 — 2026-11-30

- AI assistants connected to Anteroom can ask each draft to read its size tag and measurements from its saved photos before it generates, like Bulk upload's read buttons. Only blank Item Details fields are filled, a conflicting tag saves nothing, and each draft reports how its reads went.

## 0.1.1351 — 2026-11-30

- A new draft that comes out of generation with no weight now takes the weight its Mercari package already has, instead of stopping on "Weight is required". A weight you set yourself is never replaced, and no weight is guessed when the package has none.

## 0.1.1350 — 2026-11-30

- Stop a Poshmark offer automation from re-reading a listing Poshmark reports as removed on every round: it is noted once in the automation's log as "Poshmark reports this listing was removed" and checked again a day later. Nothing is sent and the listing's status is not changed.

## 0.1.1349 — 2026-11-30

- Filter the Listings sidebar, Inventory table, and iPhone inventory by multiple marketplaces an item is not listed on at the same time (for example, not listed on Mercari and Depop together), alongside Listed on and Not listed anywhere.
- Surface every failed or unconfirmed marketplace publish in Home → Needs attention without letting another failure hide it, and add a Needs action filter and row tag in the inventory to find failed listings quickly.

## 0.1.1348 — 2026-11-30

- Show eBay listing errors once instead of repeating the same message with raw parameter indices.

## 0.1.1347 — 2026-11-30

- Stop showing a false Chrome sign-in warning before Chrome connects, and close active marketplace sign-in toasts as soon as sign-in recovers.

## 0.1.1346 — 2026-11-30

- Add a read-only check that tells a hosted worker out-of-memory kill, unexpected exit, restart or stall apart from saved Fly data and logs. Nothing runs it or sends alerts yet.

## 0.1.1345 — 2026-11-30

- Opening inventory right after an update no longer makes the same photo thumbnail several times at once, so photos and drafts load with less waiting.

## 0.1.1344 — 2026-11-30

- Ask your connected agent to review a saved draft against its item photos and show the evidence for each field.

## 0.1.1343 — 2026-11-30

- Finished changes reach the app sooner: a change that has passed its checks and review now starts its final tests on its own.

## 0.1.1342 — 2026-11-29

- Mercari Auto-Relist checks that each replacement draft is ready before taking down the original. If Mercari refuses a draft, the original stays up and other eligible listings can still relist.
- If a marketplace never confirms an Auto-Relist delete, Anteroom checks the old listing before reporting anything. It no longer reports the listing as left up while that check runs. If Mercari shows the original is gone, Auto-Relist keeps the saved replacement draft for you to publish.

## 0.1.1341 — 2026-11-29

- Record which verified eBay or Etsy account owns each listing and sale, retain ended listing IDs after delist or relist, and refuse signing in as a different seller while an account is connected.

## 0.1.1340 — 2026-11-29

- Photo previews, publishing and AI readings on the web no longer download the same photo from storage again each time, so they start sooner.

## 0.1.1339 — 2026-11-29

- The inventory list, Suggestions and sales figures load faster and use less cloud data: they no longer download every item's full notes and the whole sales ledger each time they refresh, and the sales figures are reused until your listings or sales actually change.

## 0.1.1338 — 2026-11-29

- Speed up connected AI agent inventory searches by reading compact stored item fields instead of every listing's full document.
- Speed up the Home page and Needs Attention inbox by checking only each item's latest failed job and avoiding full-table photo and listing scans during duplicate detection.

## 0.1.1337 — 2026-11-29

- Saving an unchanged listing reuses its current revision. Opening revision history loads only what the list shows.

## 0.1.1336 — 2026-11-29

- Show marketplace listing, update, and delist errors in plain English instead of raw JSON payloads, API error codes, or internal field names.
- Add direct action buttons on marketplace errors so you can jump straight to the field to edit, open Settings → Connections, reconnect, check unconfirmed results, or retry from Anteroom.

## 0.1.1335 — 2026-11-29

- Operator error groups now show observed seven-day occurrences, affected seller counts, releases and a code-only stack sample even after email delivery.

## 0.1.1334 — 2026-11-29

- Reuse full-size photos you already opened on the web and iPhone instead of downloading them again every time.

## 0.1.1333 — 2026-11-29

- Hosted updates go out on their own again after each change, and can be paused in one step when something needs checking first.

## 0.1.1332 — 2026-11-29

- Keep checks for likes and scheduled promotions from reading your whole job history.

## 0.1.1331 — 2026-11-29

- Choose whether Anteroom may count which generated fields you change, in Settings → Listings → Help improve listings on the web. It stays off unless you turn it on, never records your photos, listing text, chats or the values you enter, and turning it off deletes the counts.

## 0.1.1330 — 2026-11-29

- Set up Promoted Listings on the eBay form and confirm the ad rate when you list or update.

## 0.1.1329 — 2026-11-29

- The Depop jeans form shows the available US package sizes and the suggested size.
- Enter flat measurements on Depop drafts in inches or centimeters, or use the measurements from Item Details.
- Save a Depop listing link copied from the app.

## 0.1.1328 — 2026-11-29

- Bulk upload and regenerate review dialogs now trap keyboard focus, close with Escape (dismissing enlarged photos first), use shared buttons and inputs, and label the cost field **Cost of goods**.

## 0.1.1327 — 2026-11-29

- Confirm before removing AI keys, signing out of AI providers, revoking agent tokens, disconnecting agent apps, forgetting assistant memories, or deleting business expenses.
- Add an Undo toast when deleting a shipping preset so you can restore it right away.
- Show a clear notice when copying text to the clipboard fails.
- Clarify Settings → Agents to lead with what connected AI apps can do, remove the unavailable Hosted marketplace browser placeholder in Settings → Experimental, and capitalize "eBay" properly in Settings → Listings.

## 0.1.1326 — 2026-11-29

- On iPhone, a new Today tab shows what needs attention, with a badge counting it, plus today's summary and your goals.

## 0.1.1325 — 2026-11-29

- The listing form gets more room: Ant waits as an "Ask Ant" button on a listing you haven't chatted in, opens at once, and stays minimized once you minimize it.
- The listing's actions sit in one row above the form: List everywhere is the main button, and Delist everywhere is in the "…" menu, apart from List.
- Scheduling a draft opens from **Schedule…** with the listing's actions, and only shows on drafts that aren't live.
- Each marketplace's "…" menu groups Mark as listed, Mark as sold and Mark as not listed under **Tracking**, and **Mark as sold…** is now the one way to record a sale.

## 0.1.1324 — 2026-11-29

- Catch a missing release note in a pull request's first checks, before the long test run.

## 0.1.1323 — 2026-11-29

- Show a package's pounds next to its ounces in Item Details on the web and iPhone, so a 1 lb 2 oz package no longer reads as 2 oz and matches the Mercari package.

## 0.1.1322 — 2026-11-29

- Record how much memory the hosted background worker uses and what it is running, so the cause of its restarts can be found.

## 0.1.1321 — 2026-11-29

- Inventory: show the load failure reason and a Retry button when listings fail to load, stack the Overview list cleanly on phones without horizontal scrolling, and open Price inconsistency details in a tap-accessible popover.

## 0.1.1320 — 2026-11-29

- The privacy policy now says what happens to feedback your AI app sends to Anteroom: it is kept with your account, and on myanteroom.com it is also emailed to the Anteroom team.

## 0.1.1319 — 2026-11-29

- New listings now check every photo for flaws, including back, inside and tag photos and the area around the buttons. Each stain, mark or fray goes on its own line in the description, with where it is and how many marks there are, instead of being skipped or merged into "one spot".

## 0.1.1318 — 2026-11-29

- Anteroom checks unconfirmed listing actions in the background and shows when it needs Chrome or your help. A lost delist reply triggers a read of the original listing.

## 0.1.1317 — 2026-11-29

- Anteroom opens on Today so you can see what needs attention before the daily numbers. Failed alert actions and goal deletions show an error, and deleting a goal asks you to confirm.

## 0.1.1316 — 2026-11-29

- On iPhone, you can mark an item sold and set, change or cancel a draft's scheduled publish from Manage marketplaces.
- Editing a scheduled draft on the web or iPhone now unschedules it right away.

## 0.1.1315 — 2026-11-29

- Checking marketplace connections with Chrome disconnected no longer sends an operator error email.

## 0.1.1314 — 2026-11-29

- See what connecting eBay unlocks, with quieter calendar and template actions and clearer marketplace loading states.

## 0.1.1313 — 2026-11-29

- Catch Mercari Smart Pricing minimums that meet or exceed the listing price before listing, and turn Smart Pricing off when an auto-relist price drop reaches its floor.
- Retry Mercari offer-preview checks when Mercari returns a temporary error.

## 0.1.1312 — 2026-11-29

- Turn on Check draft fields with Jev in Settings → Experimental to catch and correct evidence-backed mistakes in generated marketplace fields.

## 0.1.1311 — 2026-11-29

- Goals on Home now show a pace line on each progress bar where an even pace would put you, and say whether you're ahead of pace, on pace or under pace. Hover the badge to see how far ahead or short you are.

## 0.1.1310 — 2026-11-29

- eBay Collar Style is read from the collar in your photos, so point-collar and snap shirts are no longer marked "Button-Down" just because they are button-down shirts.

## 0.1.1309 — 2026-11-29

- Etsy categories for men's and women's clothing now stay under Men's or Women's Clothing: button-downs no longer land in Kids', sweatshirts in Baby, pants in Pajamas or tops in Swimwear.

## 0.1.1308 — 2026-11-29

- Slow and failed hosted requests record database timing, including how long the connection was held. Category tree responses also measure encoding.

## 0.1.1307 — 2026-11-29

- Field messages in the listing editor are in plain words: "Ant is editing this field…", "Saving once Ant finishes…", and a category with no exact match says so.
- A field whose choices didn't load has its own **Reload** button, and the "Reference choices" labels are gone.
- Poshmark's Smart Sell is a switch beside Listing Price.

## 0.1.1306 — 2026-11-29

- Inventory and Suggestions use less bandwidth when other parts of your shop change. Suggestions update listing ages without downloading the inventory again.

## 0.1.1305 — 2026-11-29

- Auto-Relist now shows when settings are loading and lets you retry if they fail to load. Choose conditions and labels from searchable lists, and read clearer activity updates.
- Mercari Auto-Relist shows why it’s paused and whether it’s set to resume when available.

## 0.1.1304 — 2026-11-29

- A failed-listing alert you resolve in Needs attention stays resolved after Anteroom's next inventory check, and comes back only when a new attempt fails.

## 0.1.1303 — 2026-11-29

- Turning on Delist the other marketplaces or Auto-adjust quantity now asks first and says what will happen; turning them off doesn't ask.
- Disconnecting a marketplace account now asks first and says what stops working.
- Settings → Connections groups sale detection and the post-sale settings under After a sale, uses plainer descriptions, and keeps the extension folder and Tailscale under Advanced.

## 0.1.1302 — 2026-11-29

- See your automations and approvals before offer activity, with readable dates and approval instructions on phones.

## 0.1.1301 — 2026-11-29

- Overdue promotion rounds report the observed blocker and last successful scheduler tick when the blocker changes.

## 0.1.1300 — 2026-11-29

- Listing generation now always writes a new title instead of sometimes leaving the starting "Draft listing" title.

## 0.1.1299 — 2026-11-29

- If finishing an eBay or Etsy sign-in is interrupted, you can open the same approval link again instead of starting over from Connections.

## 0.1.1298 — 2026-11-29

- Mercari no longer asks you to fix a saved shipping label while it waits for package-specific rates.

## 0.1.1297 — 2026-11-29

- Large category pickers release their database connection before preparing the response, leaving it available for other requests.

## 0.1.1296 — 2026-11-29

- Added **Inventory** to the desktop navigation rail in the same position as the phone menu, and named the update button when the rail is open.

## 0.1.1295 — 2026-11-28

- Kept the **Analytics → Sales records** filter bar on a single row at 1280px and wider desktop viewports while keeping the phone **Filters** toggle.

## 0.1.1294 — 2026-11-28

- Browser checks run desktop and phone projects separately so changes can be verified sooner.

## 0.1.1293 — 2026-11-28

- On iPhone, photos you add no longer say they didn't upload when they did.

## 0.1.1292 — 2026-11-28

- Surface failed and retried automated browser checks on release runs so regressions are caught faster.

## 0.1.1291 — 2026-11-28

- Stop a stuck test-report upload from holding up new Anteroom releases for hours.

## 0.1.1290 — 2026-11-28

- Starting a new listing while inventory is still loading now opens on Draft and appears in the inventory list right away.

## 0.1.1289 — 2026-11-27

- Mercari saves no longer fail with "Mercari changed its listing form" when Mercari briefly misses a request; Anteroom sends it once more.

## 0.1.1288 — 2026-11-27

- Keep streaming chat replies pacing smoothly from the first chunk, even when frames paint slowly.

## 0.1.1287 — 2026-11-27

- The phone accessibility check now tests the sale calendar’s tap targets after the navigation drawer closes.

## 0.1.1286 — 2026-11-27

- Hosted updates are less likely to be held up by a test of AI agent form reads that ran out of time on busy build machines.

## 0.1.1285 — 2026-11-27

- Keep hosted Smart Credit and Free monthly listing caps in preview (non-enforced) mode while continuing to track usage until self-serve plan upgrades are available, with updated Settings → Usage copy.

## 0.1.1284 — 2026-11-27

- A backend test that checks an AI agent's marketplace form no longer fails depending on which hosted Chrome test ran before it.

## 0.1.1283 — 2026-11-26

- Add hosted subscription tiers (Free, Lister, Starter, Pro, Business) with unified monthly Smart Credits for AI listing generation and AI Studio edits, unlimited manual and bulk cross-listing on all paid tiers, and a Plan & Smart Credits view in Settings → Usage.

## 0.1.1282 — 2026-11-26

- Keep cloud pages and scheduled automations from stalling for 30 seconds to 15 minutes when a connection to the cloud database stops answering. Anteroom now drops that connection within seconds and opens a fresh one.

## 0.1.1281 — 2026-11-26

- Settings → Usage now lets you pick the last 30 days or a calendar month, charts what you spent each day (with a table of the same numbers), lists which AI models and photo edits the money went on, and downloads every charge as a CSV.

## 0.1.1280 — 2026-11-26

- Stop Anteroom's own pre-release checks from failing at random on the test that covers finishing a relist or scheduled publish during an update.

## 0.1.1279 — 2026-11-26

- Chat replies now flow in at a steady pace with each new word fading in, instead of jumping forward a chunk at a time. With reduced motion on, text simply appears as it arrives.
- On the iPhone, a reply being written no longer shows raw `**` or half-written links, and tables are drawn as tables instead of rows of `|` characters.
- On a phone, the message box rests at one line and grows as you type, and replies are set in larger 16px text.
- The Assistant's messages line up with its message box.
- Copying a table from a reply now pastes into a spreadsheet as cells.

## 0.1.1278 — 2026-11-26

- Plain background removal now uses Photoroom’s lower-cost API, including when you choose a solid background color.

## 0.1.1277 — 2026-11-26

- See your account’s OpenRouter calls, Photoroom edits, and costs for the last 30 days in Settings → Usage on the web.

## 0.1.1276 — 2026-11-26

- Keep small buttons and inline text buttons easy to tap on phones by centering their 44-point touch target without enlarging dense desktop controls.

## 0.1.1275 — 2026-11-26

- Depop drafts, publishing, edits, relists, and offers use your signed-in Chrome. Depop Cloud still handles sales checks, imports, and standalone delists.
- Depop Cloud keeps your saved sign-in when Depop returns an access block, so you can distinguish a blocked request from an expired session.

## 0.1.1274 — 2026-11-25

- Connecting eBay or Etsy on the web no longer fails with "not started here" when Anteroom updates while you are signing in.
- An eBay or Etsy sign-in link now works for 15 minutes, as long as the relay keeps it, and can't be used twice.

## 0.1.1273 — 2026-11-25

- An update to myanteroom.com no longer cuts off an Auto-Relist or scheduled publish that is already running, so a listing is no longer left down by a deploy. A running one gets up to 75 seconds to finish, and the next ones wait for the new version.

## 0.1.1272 — 2026-11-25

- Keep expected MCP connection checks out of operator error emails.

## 0.1.1271 — 2026-11-25

- Mercari Auto-Relist no longer deletes a live Mercari listing first. Mercari could refuse the replacement after the delete and leave the item off Mercari, so Auto-Relist now leaves Mercari listings up with their price unchanged and says so in the Auto-relist log. Poshmark, eBay and Depop Auto-Relist, and listing or delisting on Mercari yourself, work as before.

## 0.1.1270 — 2026-11-25

- An Auto-Relist that stops before the old listing is deleted now records the try as failed and puts back the price it lowered, so the listing is relisted again on a later pass instead of being skipped for good.

## 0.1.1269 — 2026-11-25

- Check remaining stock for new eBay and Etsy sales on the web and apply your post-sale automation settings.
- Keep sales syncing when an event repeatedly fails or another seller's check is slow.

## 0.1.1268 — 2026-11-25

- Fixed duplicate entries in the sale tracker when Anteroom checks the same sale in two places at once.

## 0.1.1267 — 2026-11-25

- With Delist the other marketplaces on, the delist right after a sale keeps to the listings the sale left up: a listing you put up again after the sale is left alone, and the delist stops if the order is refunded or cancelled or you turn the setting off partway.

## 0.1.1266 — 2026-11-25

- Refuse AI agent tool calls that have no declared permission entry, and log a warning if background photo cleanup fails after an agent call.

## 0.1.1265 — 2026-11-25

- Retry sale events on the Mac after a temporary error so sale alerts and delist-after-sale can still run.
- Keep the Mac connected to its existing sale inbox when Keychain access returns.

## 0.1.1264 — 2026-11-25

- Fix Chrome form refreshes from the web asking to update Anteroom Bridge when the extension already supports form reads.
- Ignore invalid listing links and encode listing IDs in API requests so a bad link cannot trigger unexpected requests.
- Clear a previous account's saved workspace and photo thumbnails from a shared browser after a session expires while the tab is closed, and remove other accounts' cached thumbnails on sign-in.

## 0.1.1263 — 2026-11-25

- Keep operator email moving when a diagnostic report contains malformed text or fails to save.
- Space out operator email retries during SMTP outages and stop stalled sends before another worker can retry them.

## 0.1.1262 — 2026-11-25

- Guard database updates against dropping tables, columns, or functions before the previous hosted release stops using them.

## 0.1.1261 — 2026-11-25

- Resume cloud sale checks and scheduled promotions automatically after a temporary database outage.

## 0.1.1260 — 2026-11-25

- Update hosted deployment, process-lease, error-alert, and webhook-relay documentation to match current server behavior.

## 0.1.1259 — 2026-11-25

- AI assistants connected to Anteroom can now start generating the drafts they name, like Generate or Bulk upload's Create and generate. Generation stops at a saved draft and never publishes.

## 0.1.1258 — 2026-11-25

- AI assistants connected to Anteroom can now read a listing's size tag and its yardstick measurements from its saved photos, like the Read size tags and Read measurements buttons in Item Details, and save them to Item Details before generating.

## 0.1.1257 — 2026-11-25

- Let a connected AI agent reload a draft's marketplace form, like Reload choices in the editor, so drafts it fixes can be listed or scheduled.

## 0.1.1256 — 2026-11-25

- When auto-relist drops a price, the new price now also saves as the item's General price. Other marketplaces keep their own prices.

## 0.1.1255 — 2026-11-25

- The Sales Tracker opens faster and no longer ties up the cloud database while it loads: it reads each sold item's SKU and quantity instead of its full marketplace forms.

## 0.1.1254 — 2026-11-25

- Opening a listing checks what each marketplace still needs once for all of them, so several open screens no longer tie up the server while a listing loads.

## 0.1.1253 — 2026-11-25

- When Anteroom's cloud database can't be reached, the website and iPhone app now say "Can't reach your data right now — retrying" instead of loading forever, and reload on their own once it's back.
- The operator now gets one email when the cloud database stays unreachable for two minutes, and one when it's reachable again.

## 0.1.1252 — 2026-11-25

- Keep web app updates from stalling on a test that timed out on busy build machines.

## 0.1.1251 — 2026-11-25

- Draft rows and listing threads show a Scheduled tag with the publish date and time in your local time.

## 0.1.1250 — 2026-11-25

- With Anteroom open in several tabs or devices, the "sold but still listed" alert now loads once for all of them instead of each screen holding a database connection, so pages stop failing with "Cloud data is temporarily unavailable".

## 0.1.1249 — 2026-11-25

- Auto-relist price drops on Poshmark and Mercari now land on whole dollars (rounded down), so relists no longer fail with "Enter a whole-dollar price".

## 0.1.1248 — 2026-11-25

- Saving or listing on Depop, Mercari or Poshmark from the web no longer hangs on "Waiting for Chrome to confirm" when the action is started in the background: it now reaches Chrome instead of being turned away before it starts.

## 0.1.1247 — 2026-11-25

- Depop Auto-Relist checks the replacement’s package size before taking down the old listing and waits for a busy publish slot to clear.

## 0.1.1246 — 2026-11-25

- Kids letter sizes no longer stay stuck on Depop Other when Depop uses ages instead (Youth L becomes 14 years).

## 0.1.1245 — 2026-11-25

- Inventory no longer shows Sellwild as a marketplace logo or filter. Anteroom cannot list or delist there; that history stays in the import only.

## 0.1.1244 — 2026-11-25

- Mark Ready to list when Depop Source or Age is saved as a list (like Preloved) and when Mercari’s shoebox answer comes from your saved default.

## 0.1.1243 — 2026-11-25

- Clear the false Depop warning for measurements copied from Item Details.

## 0.1.1242 — 2026-11-25

- Poshmark's Listing Price must be in whole dollars. Auto-Relist leaves the current listing live if the replacement price has cents.

## 0.1.1241 — 2026-11-25

- Open the Sales Tracker and Today quickly however many recent sales you have, without slowing down the rest of the app while they load.

## 0.1.1240 — 2026-11-24

- Refresh all five marketplace forms and get Mercari prepaid shipping quotes from connected agents.
- Preview Auto-Relist rules, due listings, and readiness from connected agents without running relists.

## 0.1.1239 — 2026-11-24

- Pull request checks run the long backend and browser tests once, when a change is queued to merge, instead of on every push.

## 0.1.1238 — 2026-11-24

- Give Chrome and Cloud their own sign-in buttons in Connections, and show the result as soon as a cloud test finishes.
- Explain when to use Chrome or Cloud beside each sign-in button.

## 0.1.1237 — 2026-11-24

- Keep listing guidelines out of agent and catalog responses.

## 0.1.1236 — 2026-11-24

- A category your AI agent changes on a listing now saves; before, Anteroom kept the old category on listings whose marketplace forms had been loaded.

## 0.1.1235 — 2026-11-24

- Jewelry and other items in a correct three-level category no longer show a category error; a category that still has subcategories is flagged instead.

## 0.1.1234 — 2026-11-24

- See marketplace validation issues at the top of the listing editor and use Fix to jump straight to the field.
- Use Fix with Ant to ask the AI listing assistant to correct flagged fields in your draft.
- Ant has a small pixel-art avatar that dances when it appears and hops when work starts.

## 0.1.1233 — 2026-11-24

- Retired the Sourcing tab, wholesale box buy-list, and item scouting tool.
- Moved **Boxes you bought** into **Analytics → Boxes** so you can keep recording wholesale boxes and tracking what their listings earn back.

## 0.1.1232 — 2026-11-24

- Claude, ChatGPT and other assistants connected to Anteroom can now add photos to a listing: send a few photos in the chat, or, for assistants that can run commands, upload them straight from your computer with a single-use link that expires after 15 minutes.
- Assistants can also make any photo the cover photo. Nothing is published; you still review and send the listing in Anteroom.

## 0.1.1231 — 2026-11-24

- On iPhone, a Needs attention refresh that was still loading no longer undoes a Resolve, Snooze or Restore you just tapped.

## 0.1.1230 — 2026-11-24

- When Mercari or another marketplace asks for a browser check, Anteroom says so instead of reporting you signed out, keeps your saved sign-in and offer rules on, and stops instead of sending the same request into the check again.

## 0.1.1229 — 2026-11-24

- Mercari no longer connects in Cloud. Mercari's site blocks requests from Anteroom's servers, so Mercari sales checks, delists and offers sent from the cloud were failing. Every Mercari action now runs in your connected Chrome, and saved Mercari cloud sign-ins are removed.

## 0.1.1228 — 2026-11-24

- When a marketplace blocks, limits or signs you out while Anteroom reviews offers for several items, the review stops at that item and marks the rest "Not checked" instead of asking the marketplace about each one.

## 0.1.1227 — 2026-11-24

- Retrying a draft after an error no longer reads the photos, picks the category or fills marketplace fields again when the photos and Item Details haven't changed, so a retry costs less.
- Regenerate reuses the photo reading when the photos and Item Details haven't changed. Changing a photo or the Item Details still reads the photos again.

## 0.1.1226 — 2026-11-24

- Box Scout no longer reads Poshmark's search, which Poshmark doesn't allow. It prices boxes from your own sales and eBay's sold listings, and says that Poshmark sales aren't checked.
- Box Scout no longer shows Poshmark asking prices or caps its estimate at them.

## 0.1.1225 — 2026-11-24

- Star the items you care about from the inventory list, the inventory table or the item editor, on the web and the iPhone app, and use the new Favorites filter to see only them. Starring never changes a marketplace and doesn't move the item in Recent activity.
- AI agents connected to Anteroom can star or unstar items with the new set_favorite tool, and search_inventory can return only your favorites.

## 0.1.1224 — 2026-11-24

- Your AI agent can now see which items have edits not yet sent to their live marketplaces and what changed field by field, and put an item back to the version that's live, keeping your labels and cost. It never contacts a marketplace.
- Your AI agent can list your labels with how many items wear each, and rename or delete a label across your whole inventory.
- Your AI agent can mark two items as not duplicates so that pair never comes back.

## 0.1.1223 — 2026-11-24

- Fix Anteroom updates failing to start after another pair of changes each added a database step at the same time.

## 0.1.1222 — 2026-11-24

- Your AI assistant can send feedback to the Anteroom team for you: a bug, a feature request, a question or something confusing. It shows you the message first. On myanteroom.com it is emailed to the team; on the Mac app it is saved and the assistant gives you an email link to send it yourself.

## 0.1.1221 — 2026-11-24

- Fix Anteroom updates failing to start after two more changes each added a database step at the same time.

## 0.1.1220 — 2026-11-24

- Filling marketplace fields after a new draft costs less AI time: it now reads only the listing rules that apply to those fields, not the title, description and pricing formulas.

## 0.1.1219 — 2026-11-24

- Importing a listing from Mercari now brings over everything Mercari has for it: its category, condition, size, brand (or No brand), who pays shipping, ship on your own or Mercari's shipping label, package weight and size, ships-from ZIP, and Smart Pricing with its minimum price. Updating that listing from Anteroom afterwards no longer turns Smart Pricing on or switches who pays shipping.

## 0.1.1218 — 2026-11-24

- Listings that Import all holds because they look like an item you already have now stay on the import screen after a reload and on your other devices, until you link them, import them as new, or mark them **Not the same item**.
- Your AI assistant can list those look-alikes and confirm or reject each one through Anteroom's MCP connector. Confirming links the listing to your existing item exactly like **Link to this item**; nothing is listed, changed or delisted on any marketplace.

## 0.1.1217 — 2026-11-24

- When your AI assistant schedules a listing, the publish that runs at that time now shows it was started by that assistant, and the assistant's status check says who scheduled it.

## 0.1.1216 — 2026-11-24

- Connected AI agents (Claude, ChatGPT and others) can now look up your orders, your profit and loss for a period, your business expenses and a snapshot of your inventory, with the same numbers Anteroom shows. They only read; buyer details are never shared.

## 0.1.1215 — 2026-11-24

- Importing a listing from Depop now brings over its category, department, both colors, style, age, source, material and other details, package size or shipping price, worldwide shipping, boost and hashtags, so its Depop tab matches the listing on Depop.

## 0.1.1214 — 2026-11-24

- Fix Anteroom updates failing to start after two changes each added a database step at the same time.

## 0.1.1213 — 2026-11-24

- On the website, a Depop, Poshmark or other marketplace price you set yourself now shows in that marketplace's form instead of the main price.

## 0.1.1212 — 2026-11-24

- Your AI assistant (Claude, ChatGPT, Gemini, Cursor) can now save marketplace drafts, list, send your saved edits to live listings and delist through Anteroom's MCP connector, but only if you allow it. Each token and connected app has a new **Marketplaces** setting in Settings → Agents: **No access** (the default, also for every assistant you already connected), **Save drafts**, or **Publish, update and delist**. The assistant must name each marketplace and confirm every publish, update and delist, can schedule a listing with Scheduled Draft Publishing, and can check how each action went. Anteroom shows which assistant started a running action.

## 0.1.1211 — 2026-11-24

- Needs attention alerts can now be resolved, not only snoozed. **Resolve** hides an alert until something changes, like another sale or a new error, so a sold item still listed elsewhere always comes back when it sells again.
- A possible duplicate can be marked **Not duplicates**: that pair is never flagged again, and either listing can still be flagged against a different one. Settings → Similar items stops suggesting the pair too.
- **Dismiss** is now **Snooze 7 days**, and resolved alerts have their own **Resolved** list with **Restore**.
- The iPhone app has Needs attention under More, with the same Resolve, Snooze and Restore.
- Assistants connected over MCP can resolve alerts and restore resolved ones.

## 0.1.1210 — 2026-11-24

- Your AI agent can now look up each marketplace's categories, the fields a category asks for and the values they accept, read the form a listing shows for one marketplace, check your region, currency and connected marketplaces, and read your listing rules before it writes or edits a draft. These lookups only read: nothing is published or changed.

## 0.1.1209 — 2026-11-24

- The privacy policy now explains what Claude, ChatGPT or Gemini can see and change when you connect them to Anteroom, and how to disconnect them.

## 0.1.1208 — 2026-11-24

- Importing a listing from eBay now brings over its color, department, size type, package weight and dimensions, shipping, payment and return policies, item location, offer settings, format and duration, subtitle, second category, lot size, private listing, charity and UPC, so the eBay tab matches the listing on eBay. Updating an imported listing keeps the video it already has on eBay.
- When eBay doesn't say which category an imported listing is in, Anteroom takes it from the listing's inventory offer, or tells you to choose one, instead of saving an empty category.

## 0.1.1207 — 2026-11-24

- Set the Depop category from listing chat, even when the draft's old category is no longer recognized.

## 0.1.1206 — 2026-11-24

- Importing a listing from Poshmark now brings over everything Poshmark has for it: its category, both colors, style tags, original price, sizes and size group (including listings with several sizes), quantity type, shipping discount, availability, Smart Sell, cost, SKU and other info, so its Poshmark tab matches Poshmark and an update sends the same values back.

## 0.1.1205 — 2026-11-24

- Importing a listing from Etsy now also brings over its category path, primary and secondary colors, condition (when Etsy has one), and package weight and size, so the Etsy tab matches the listing on Etsy.

## 0.1.1204 — 2026-11-24

- Auto-relist checks access to Depop drafts before removing a live listing. It pauses the rest of a marketplace's batch if the connection needs attention, the marketplace is limiting requests, or a replacement fails to confirm.

## 0.1.1203 — 2026-11-24

- Cheap items no longer fail to list on Poshmark because Smart Sell's Lowest Price was below Poshmark's fee. Anteroom leaves Smart Sell off when the lowest offer wouldn't cover the fee, and the Poshmark tab tells you before you list when a Lowest Price you set doesn't cover Poshmark's fee and your shipping discount.

## 0.1.1202 — 2026-11-24

- Saving a listing no longer rewrites its title: a title that already names the size (Large, Men's L, 11/30, S (6-7)) stays as written, and a title you type is kept exactly as you typed it. Changing the size still updates it in the title.

## 0.1.1201 — 2026-11-24

- Listing on Poshmark an item that has no Poshmark category now stops before anything is sent and asks you to choose one, instead of failing with "needs more details".

## 0.1.1200 — 2026-11-24

- Explain when Mercari blocks a hosted offer check and record which request was refused.

## 0.1.1199 — 2026-11-24

- Keep active Poshmark listings from showing up as sold comps when a search result includes the seller’s Sold Listings count.

## 0.1.1198 — 2026-11-24

- Open the original listing with View when Anteroom cannot confirm that it was delisted.

## 0.1.1197 — 2026-11-24

- Edit photos across selected drafts with Photoroom. Review cover photos or pick individual photos, then apply the same edit in one batch.

## 0.1.1196 — 2026-11-24

- Bulk drafts keep their place in line while the worker is processing your drafts.
- Inventory refreshes less often while drafts finish and photo edits save, and keeps the correct status for drafts still generating.
- Keep working in other drafts while AI Studio finishes editing your photos.

## 0.1.1195 — 2026-11-24

- AI assistants connected to Anteroom can now view a listing's photos, so they can check its fields against the tags, flaws and measurements in them.

## 0.1.1194 — 2026-11-24

- On myanteroom.com, a draft's General view now shows Ready to list & schedule publish, so you can schedule a listing from the listing itself.

## 0.1.1193 — 2026-11-24

- AI Studio Apply no longer fails when photo storage briefly drops a connection

## 0.1.1192 — 2026-11-24

- Changing only a listing's labels, notes or cost no longer rewrites its title to add the size.

## 0.1.1191 — 2026-11-24

- In AI Studio, optionally tell Photoroom what to keep and what to leave out (for example keep the shirt, leave out a ruler or mannequin stand) when removing the background.

## 0.1.1190 — 2026-11-24

- Load photo previews as you scroll through a large folder upload.

## 0.1.1189 — 2026-11-24

- Auto-relist no longer skips listings with open or unconfirmed buyer offers, so due listings relist again (including on Mercari). An open offer on a relisted listing ends with the old listing.

## 0.1.1188 — 2026-11-24

- Claude and ChatGPT now show Anteroom's tools by plain names, like "Search inventory" or "Delete draft listing", when they ask before running one.

## 0.1.1187 — 2026-11-24

- Hosted browser checks skip an unused browser install, and simulated slow chat replies only run when the current turn requests them.

## 0.1.1186 — 2026-11-23

- Behind the scenes: two assistant chat checks that sometimes failed for no real reason no longer hold up updates.

## 0.1.1185 — 2026-11-23

- Auto-Relist no longer raises a listing's price when pricing rules are on. A relist now changes only that marketplace's price, and a relist that couldn't delist leaves your saved prices as they were.

## 0.1.1184 — 2026-11-23

- Behind the scenes: an iPhone Safari check that sometimes failed for no real reason no longer holds up updates.

## 0.1.1183 — 2026-11-23

- Drawing a mark on a photo no longer highlights text beside it, so a quick second mark is no longer dragged away and lost.

## 0.1.1182 — 2026-11-23

- Checking sales on a listing that was just deleted now says it wasn't found, instead of showing a server error.

## 0.1.1181 — 2026-11-23

- The Assistant greets you by name: set what Anteroom should call you in Settings → Assistant, and it says "Good evening, <name>" on the web and iPhone.

## 0.1.1180 — 2026-11-23

- When an agent's change to Anteroom times out, it is no longer saved afterwards, so trying again doesn't make a second draft.
- If deleting a draft on your Mac doesn't go through, its photos and videos are no longer removed anyway.

## 0.1.1179 — 2026-11-23

- When the cloud runner is busy, Connect in Cloud for Mercari and Depop now gives up within seconds so you can try again, instead of checking your sign-in after the page has stopped waiting.

## 0.1.1178 — 2026-11-23

- On iPhone, a seller outside the US now searches their own eBay site's categories instead of picking from eBay US's list.

## 0.1.1177 — 2026-11-23

- Auto-Relist works through a long backlog a little at a time, so scheduled listings and automations no longer wait hours behind it.

## 0.1.1176 — 2026-11-23

- An agent connecting to Anteroom on your Mac over Tailscale now needs its MCP access token, so the permissions you chose for that token always apply.

## 0.1.1175 — 2026-11-23

- A Pixelate, blur, arrow or other mark drawn quickly on a photo is no longer sometimes lost when you let go.

## 0.1.1174 — 2026-11-23

- Move the page buttons (Today, Assistant, Sourcing, Analytics, Marketplaces, Automations, Settings) out of the bottom of the listings sidebar into a slim rail on the left edge. Rest the mouse on it to see page names, or pin it open with the pin button or the [ key, and the page moves over to make room.

## 0.1.1173 — 2026-11-23

- Connect Claude, ChatGPT or Gemini to Anteroom by signing in: add Anteroom as a custom connector, approve it, and choose what it can do. Manage or disconnect connected apps in Settings → Agents.

## 0.1.1172 — 2026-11-23

- On iPhone and other phones, pages fill the screen in one color, without the darker bands above the header and behind the browser's toolbar.

## 0.1.1171 — 2026-11-23

- Keep the photo and crop handles visible while a new preview renders.

## 0.1.1170 — 2026-11-23

- Run due relists on phone shows a clear connection message and refreshes the auto-relist log when the request drops, while still skipping listings with known or unverified buyer offers.

## 0.1.1169 — 2026-11-23

- Connect Mercari in Cloud now works when Chrome is signed in to Mercari, instead of asking you to sign in again.

## 0.1.1168 — 2026-11-23

- Hosted beta usage of Anteroom's OpenRouter and Photoroom accounts is recorded per seller so each account can be invoiced the exact API cost.

## 0.1.1167 — 2026-11-23

- Fixed photo analysis failing when the AI left the optional slab label blank as null.

## 0.1.1166 — 2026-11-23

- Keep a simulated timeout from interrupting MCP authentication checks in CI.

## 0.1.1165 — 2026-11-23

- Retry hosted deployments when a short-lived database lock interrupts a schema update.

## 0.1.1164 — 2026-11-23

- Etsy listing settings reuse recent profile reads to reduce repeat requests and tell you when to wait and try again if requests are rate limited.

## 0.1.1163 — 2026-11-23

- Assistants connected to Anteroom (MCP) no longer see marketplaces you already delisted, marked not listed or sold on as live.

## 0.1.1162 — 2026-11-23

- Needs Attention no longer keeps "A delist did not finish" once every marketplace it failed on has been delisted, marked not listed, or marked sold.

## 0.1.1161 — 2026-11-23

- Choose what each MCP access token can do in Settings → Agents: no access, read, or read and write for listings and for Needs Attention, and read access to analytics. Changes apply to the token's next request, and new tokens start read-only.
- An AI assistant whose token has Needs Attention set to read and write can dismiss alerts you've already handled, and bring them back. Dismissing only hides the alert in Anteroom; it never changes a listing or a marketplace.

## 0.1.1160 — 2026-11-23

- Hosted AI Studio can use Anteroom's Photoroom key automatically (`ANTEROOM_MANAGED_PHOTOROOM_KEY`), with no per-account Photoroom setup.

## 0.1.1159 — 2026-11-23

- Fix “Run due relists” showing “That automation is gone” on the web.

## 0.1.1158 — 2026-11-23

- Dismissing a Needs attention alert responds right away instead of waiting for the whole Today page to rebuild

## 0.1.1157 — 2026-11-23

- Show the same Getting things ready startup screen in the Mac app as on the web.

## 0.1.1156 — 2026-11-23

- Prevent scheduled drafts from publishing items that have already sold, and unschedule drafts when photos or active pricing rules change.
- Harden auto-relist reliability with retry backoff, scheduler throttling, eBay 30-day cycle tracking, and floor-price preservation.
- Clamp Poshmark community-share and follow delays to safe bounds and keep cloud session sign-outs from pausing Chrome-side rules.
- Preserve Plaid connection tokens when bank revocation fails transiently, default clothing and thrift expenses to "Other", and support categorized refunds and credits.
- Rate-limit failed MCP token attempts, cap JSON-RPC batch size and timeouts, defer hosted photo deletions outside DB sessions, stream large listing videos from disk, upload opaque AI Studio photos as JPEG, carry pricing rules and presets in account imports, and push generation feedback filtering into SQL.

## 0.1.1155 — 2026-11-23

- Copy an Anteroom setup prompt for Claude, Codex, Google Antigravity, Cursor, or any other MCP client from Settings → Agents.

## 0.1.1154 — 2026-11-23

- Fix Today failing to load when a marketplace needs you to sign in again.

## 0.1.1153 — 2026-11-23

- Give the hosted web app 4 GB of memory to reduce the risk of outages during memory spikes.

## 0.1.1152 — 2026-11-23

- Reduce the memory Today needs to show recent listing failures.

## 0.1.1151 — 2026-11-23

- Explain when Mercari requires a browser check during Cloud sign-in and how to retry the Cloud connection.

## 0.1.1150 — 2026-11-23

- Give the model one clear format for including evidence quotes when filling marketplace fields.

## 0.1.1149 — 2026-11-23

- Regenerate now asks whether to delist the item from the marketplaces where it's live, and delists only if you say so.

## 0.1.1148 — 2026-11-23

- Anteroom now offers a reload if the opening screen gets stuck while the web app loads.

## 0.1.1147 — 2026-11-23

- Edit photos with AI Studio, powered by Photoroom: remove the background onto white or any colour, add a natural shadow, show clothing on a ghost mannequin or as a flat lay, or put it on a virtual model with your choice of model, scene and pose. Apply it to one photo or several at once, on the Mac and on the web. Add your Photoroom API key in Settings → Providers.
- Revert to original undoes any AI Studio edit; your upload is always kept.
- New free photo tools: flip, one-tap filters (Vivid, Crisp, Warm, Cool, B&W, Studio clean), a border in any colour, arrows, boxes, circles and text labels to point out flaws, and blur or pixelate to hide names, addresses and barcodes.
- Add a listing video on the web too. Videos play in the editor and go to Poshmark, eBay and Etsy when you list or update.

## 0.1.1146 — 2026-11-22

- Opt-in Scheduled Draft Publishing: mark validated drafts Ready to list and schedule single or bulk publishing to named marketplaces, with automatic unscheduling on edit, failure alerts, and audit history.
- Opt-in Unattended Auto-Relist & eBay Auto-Recreate: per-marketplace rules for Poshmark, eBay, Mercari, and Depop (off by default) with 30-day minimum cycles, eBay GTC recreate timing (~30 minutes before renewal), daily caps up to 100/day, optional price drops with floors, listing filters, active buyer offer skipping, and atomic tracked listing ID replacement.
- Waterfall Offers & Poshmark Private Bundle Offers: configure multi-step escalating offer sequences across eBay, Poshmark, Mercari, and Depop, plus Poshmark single- and multi-item private bundle offers after buyer like activity pauses with optional custom first comments.
- Upgraded Poshmark Sharing & Automatic Follows: added Posh Party (9a/12p/4p/7p PT) and Community share modes, a 24-hour intensity schedule, an 8,000/day share cap, and automatic reciprocal follows, active-seller follows, unfollows (capped at 1,000/day), and opt-in Live Show unsubscribes.
- Opt-in Auto-Adjust Quantity & 60-Day Sale Detection Tracker: automatically decrement remaining inventory across live marketplaces (and relist single-quantity listings on Mercari with atomic ID tracking) when multi-quantity items sell, plus a unified 60-day sale tracker showing SKUs, timestamps, per-marketplace outcomes, retry state, errors, and one-click retry.

## 0.1.1145 — 2026-11-22

- Connect up to two banks or credit cards through Plaid and automatically import up to two years of expenses.

## 0.1.1144 — 2026-11-22

- See which items are generating in a bulk upload, retry a failed item, and open each draft for review.
- Rate AI-generated listings and see recent feedback in Settings.
- Carry slab grades and certification numbers into eBay coin listing payloads.
- Choose your seller country for regional eBay offers, Canadian Poshmark, and local Depop prices and shipping.

## 0.1.1143 — 2026-11-22

- In the assistant, and in a listing's chat in the Mac app, a message you send while an answer is still being written now goes straight in: it cuts that answer off, keeping what it already wrote, and is answered next. Press Ctrl/⌘+Enter, or the queue button on a phone, to queue it for afterwards instead.
- Queued chat messages stay put when you switch listings, close the chat or reload the page, and each one can be sent now, edited or removed. Messages with images can be queued too.

## 0.1.1142 — 2026-11-22

- Set pricing rules in Settings → Listings: pick a main price and let each marketplace's price follow it, with typical-fee offsets, your own percent and dollar adjustments, and .99 or whole-dollar endings (Poshmark always uses whole dollars). Prices you type on a marketplace stay yours.
- See a Price inconsistency warning, and filter for it, when a marketplace price has drifted from your pricing rules; Apply pricing rules fixes it in Anteroom without sending anything.
- Save shipping presets with a package size, weight, marketplace shipping choices and a plain-English rule for when to use each one. Generation picks the matching preset for you, and you can apply one with a click in the editor or in Bulk Edit.
- Turn on a missing-SKU warning to flag items without a SKU in your listings, the inventory table and the listing's checks.
- Filter labels both ways: include some labels and exclude others at the same time, in your listings and in the inventory table.
- Listings that are still up on a marketplace but not for sale now show as Inactive instead of looking sold or deleted, with their own filter.
- When you list, relist or update several items at once, choose how their marketplace text is handled: keep it as is, shorten only what runs over a marketplace's limit, or have AI write each marketplace its own title and description.

## 0.1.1141 — 2026-11-22

- Add a remote and local Streamable HTTP MCP server (`/api/mcp`) with seller-scoped access tokens in Settings → Agents and copy-ready setup for Claude, ChatGPT, and Gemini.
- Add a Today command center with today's sales and automation snapshot, configurable profit/sales/listing/sell-through goals with pacing, and a Needs Attention inbox with 7-day dismiss and restore.

## 0.1.1140 — 2026-11-22

- Connect Mercari and Depop in Cloud so listing actions, inventory imports, sales checks, and offers can run with Chrome closed.
- Test marketplace cloud sign-ins in Connections and resume eligible automations when you reconnect.

## 0.1.1139 — 2026-11-22

- Track business expenses and mileage, import expenses from a spreadsheet, and export a cash or accrual profit and loss report.
- Compare units listed and sell-through with the preceding period in Analytics.

## 0.1.1138 — 2026-11-22

- When your connection drops while the listing chat is answering on the web, the chat reconnects and shows the saved reply instead of a "connection dropped" error.

## 0.1.1137 — 2026-11-22

- Pace hosted cloud recent-likes checks with randomized jitter (4–7 minutes by default, configurable via `ANTEROOM_CLOUD_LIKE_CHECK_INTERVAL_S`) plus startup stagger, bound cloud scheduler DB steps, and record the cloud command type in `cloud_session_audit` decrypt events.

## 0.1.1136 — 2026-11-22

- Moving from Mac to Anteroom cloud now restores missing labels for the same Vendoo item and keeps any labels you already saved or cleared in the cloud.
- Copying provider keys to your account also preserves any keys you save on the web while the copy runs.

## 0.1.1135 — 2026-11-22

- Deleting a hosted account now also stops late writes to its Poshmark cloud session records.

## 0.1.1134 — 2026-11-22

- On iPhone, tapping a listing in Inventory opens it again.

## 0.1.1133 — 2026-11-22

- Styles the listing writer picks for Etsy are kept once Etsy's form is saved with the listing, so List sends them.
- One generated Etsy tag longer than Etsy allows no longer deletes all of the listing's Etsy tags; only that tag is left out.

## 0.1.1132 — 2026-11-22

- Improve automatic yardstick and wooden folding-ruler detection on single-stick, dark-wood, striped, and plaid measurement photos while rejecting non-ruler garments and fixing edge-clipping coordinates.

## 0.1.1131 — 2026-11-22

- Upgrade hosted managed AI to Gemini 3.5 Flash Lite (minimal reasoning) by default, Claude Haiku 5.5 for chat edits and marketplace field fills, and GPT-6.2 Sol for yardstick measurements, and recover cleanly when reasoning-only retries hit models that require reasoning.

## 0.1.1130 — 2026-11-22

- Keep bulk photo uploads and measurement reads on the active account session, cancel stale reads cleanly when you reorder photos or close the dialog, and avoid stalling on slow upload connections.

## 0.1.1129 — 2026-11-22

- Improve automated checks for saving Mercari brand choices and retrying shipping options.

## 0.1.1128 — 2026-11-22

- Keep assistant answers, draft chat, and photo uploads responsive while other sellers run large batches of listing generations.
- Pace scheduled Chrome sale checks, limit promotion database work without holding up other sellers during Chrome waits, and reuse upstream connections so hosted pages stay snappy with multiple sellers online.
- Prevent one seller's direct marketplace job or heavy Etsy traffic from delaying other sellers.

## 0.1.1127 — 2026-11-22

- Add opt-in Poshmark Cloud sessions for hosted accounts so Poshmark listing, updates, delisting, sales checks, inventory imports, and promotions can run in the cloud while Chrome is closed (enabled via `ANTEROOM_CLOUD_MARKETPLACES=poshmark`).

## 0.1.1126 — 2026-11-22

- The business assistant answers faster, keeps prompts smaller on large shops, and can run several lookups in a single turn.
- Business assistant lookups now support `median()` and suggest the closest matching brand, category, size, or store when a filter matches nothing.

## 0.1.1125 — 2026-11-21

- Attaching photos in the listing chat composer on a draft with no photos yet now uploads them as the listing's photos and starts listing generation instead of leaving the draft with zero photos.

## 0.1.1124 — 2026-11-21

- Show a first-run onboarding checklist on hosted web before a seller creates their first listing, guiding marketplace connections (eBay, Etsy, and optional Chrome Bridge), AI setup when bringing your own key, and creating the first draft.

## 0.1.1123 — 2026-11-21

- Hosted: deleting an edited draft photo now removes both its edited file and original source photo from storage.

## 0.1.1122 — 2026-11-21

- Hosted account migration now enforces per-seller upload slot fairness during photo normalization so one migrating seller cannot starve other sellers' photo uploads, and retries HTTP 429 automatically.

## 0.1.1121 — 2026-11-21

- iPhone and iPad Settings now include a Connections screen to connect, reconnect, or disconnect eBay and Etsy accounts directly via OAuth.

## 0.1.1120 — 2026-11-21

- Rolling back to packaged Mac builds older than `0.1.1054` (before the `anteroom.db` database rename) is now refused with an explanation instead of opening an empty inventory.

## 0.1.1119 — 2026-11-21

- Hosted web Settings → Connections now shows the "Delist the other marketplaces" auto-delist toggle alongside sale detection, matching desktop.

## 0.1.1118 — 2026-11-21

- Hosted web (`myanteroom.com`) now includes SEO, canonical, Open Graph, and Twitter Card metadata along with a public `/robots.txt`.

## 0.1.1117 — 2026-11-21

- Hosted web and iPhone sign-in screens now offer a "Resend confirmation email" button after signup confirmation or when signing in before confirming an email address.

## 0.1.1116 — 2026-11-21

- Hosted database deploys now repair an invalid `ix_listing_promotions_rule_recent` index left behind by an interrupted concurrent index build instead of failing subsequent deploys.

## 0.1.1115 — 2026-11-21

- iPhone inventory rows now mark marketplaces where an item sold as Sold instead of Listed and exclude them from live marketplaces while keeping Sold-tab marketplace filtering working.

## 0.1.1114 — 2026-11-21

- Pace hosted bulk photo uploads without blocking concurrent model reads, retry temporary upload-slot waits automatically (canceling cleanly if photos change or the dialog closes), and handle varied JSON formats when locating yardstick tiles.

## 0.1.1113 — 2026-11-21

- Add per-marketplace Inventory tabs on web and iOS with desktop spreadsheet inline editing, phone Quick Edit sheet, and seller-confirmed List actions.

## 0.1.1112 — 2026-11-21

- When Mercari says an item is no longer available, Delist now records that listing as already gone instead of failing, and shows it as Already gone with Mercari's words. It is never counted as a sale, and Anteroom doesn't guess who removed it.
- After a sale, a delist that didn't go through is tried again automatically for two weeks, until each marketplace confirms it, when Delist the other marketplaces is on. eBay and Etsy sales on the web app now start that delist too. It only ever retries the listings the sale left up: a listing you relisted after the sale is never delisted on its own, and turning the setting off stops it right away. eBay and Etsy are retried even while Chrome is away.
- A red alert in the sidebar lists every sold item still listed on another marketplace, including sales you recorded or imported from Vendoo (those are never delisted automatically), and the sale notice on the item says why each delist failed.

## 0.1.1111 — 2026-11-21

- Keeps live listings under the Active tab (and preserves Active/Draft tab counts) while a background marketplace job runs on them, on both web and iPhone.

## 0.1.1110 — 2026-11-21

- Leave Etsy's When was it made? blank when the only date is a range on both sides of Etsy's vintage cutoff, such as eBay's 2000-2009, and say why in the Etsy tab, instead of calling the item vintage.

## 0.1.1109 — 2026-11-21

- Enabled Settings → Help on the web app with hosted-appropriate how-to guides (filtering desktop-only topics) and added a Support and legal section with direct support, privacy, and terms links.

## 0.1.1108 — 2026-11-21

- Directs sellers to install or update Anteroom Bridge directly from the Chrome Web Store across the hosted web app, desktop Settings, onboarding checklist, and macOS setup instructions.

## 0.1.1107 — 2026-11-21

- Wholesale box sourcing now defaults to your configured ships-from ZIP (or prompts for your 5-digit US ZIP code) instead of defaulting to New Orleans, LA (`70115`).

## 0.1.1106 — 2026-11-21

- Published public Terms of Service (`/terms`), updated the Privacy Policy (`/privacy`) and webhook relay privacy page to document self-serve account deletion, service providers, and support/privacy contact addresses, and linked them from the web landing, sign-in, account menu, and iOS app.

## 0.1.1105 — 2026-11-21

- Make hosted error-alert recipient configurable via `ANTEROOM_OPERATOR_EMAIL` and replace remaining founder-specific URLs and placeholder ZIP codes in server metadata.

## 0.1.1104 — 2026-11-21

- Enforced pixel-count and dimension limits across cached photo thumbnails, photo-edit previews, and ruler measurement photo decoding so oversized images cannot spike server or Mac memory.

## 0.1.1103 — 2026-11-21

- Hosted category search now shares the public marketplace category index across accounts instead of rebuilding and storing a separate copy per seller, speeding up draft generation and reducing memory use.

## 0.1.1102 — 2026-11-21

- Added per-seller rate limiting to hosted measurement and size-tag photo reads, automation drafts and manual runs, and browser error reports so one busy or stuck session cannot flood shared capacity.

## 0.1.1101 — 2026-11-21

- Capped the hosted error-email outbox at 500 pending groups with an overflow counter, batched queued alert writes into one transaction, and prioritized real errors ahead of warning bursts.

## 0.1.1100 — 2026-11-21

- Added per-device rate limiting to the Cloudflare relay's eBay research endpoint so one busy or runaway client cannot exhaust shared eBay API quota for other sellers.

## 0.1.1099 — 2026-11-21

- Hosted background worker now exits with a non-zero status if its draft loop stops unexpectedly so Fly automatically restarts it instead of leaving queued drafts and assistant answers stalled.

## 0.1.1098 — 2026-11-21

- Hosted scheduled automations now run with bounded per-process seller concurrency so bursts of due accounts stay smooth without saturating database connections.

## 0.1.1097 — 2026-11-21

- Keep Smart Pricing turned on or off as saved when you edit or clear the minimum price on an older Mercari draft.

## 0.1.1096 — 2026-11-21

- Crop and rotate photos or revert to the original from the photo viewer. The tone and background adjustment panels have been removed.

## 0.1.1095 — 2026-11-21

- Offer activity now says how many offers went out on each marketplace and what the marketplace confirmed, instead of "Not available" for Poshmark and Depop.
- Add an Offer log on the Automations page that lists every offer sent on eBay, Poshmark, Mercari and Depop, newest first.

## 0.1.1094 — 2026-11-21

- Use the eBay Year Manufactured to fill Etsy's When was it made, so vintage items no longer show "May not qualify" for Etsy.

## 0.1.1093 — 2026-11-21

- Promote selected or all active eBay listings at one ad rate from Marketing → Advertising.

## 0.1.1092 — 2026-11-21

- Moving your listings from the Mac to your Anteroom account carries over the Vendoo label names saved on older listings, even when Item Details is blank.

## 0.1.1091 — 2026-11-21

- Operators can resolve, mute, and reopen error groups. Errors that return on a newer release alert again, and warnings arrive in a daily digest.

## 0.1.1090 — 2026-11-21

- Show Depop’s duplicate-SKU error when Depop reports it. Keep uncertain publishes blocked from retrying while you check the result.
- Clear the saved Depop draft link when a save check confirms the draft is missing.

## 0.1.1089 — 2026-11-21

- Add the clothing Size tag field and Read size tags to the bulk Regenerate review dialog, matching bulk upload so sellers can enter, check or read tag sizes from saved photos before rewriting listings.

## 0.1.1088 — 2026-11-21

- Etsy draft generation uses the selected category’s choices and leaves unavailable options out of the draft.

## 0.1.1087 — 2026-11-21

- Build your description formula by dragging attributes into the order you want, dragging them out to remove them, or using the add, move, and remove controls.

## 0.1.1086 — 2026-11-21

- Let listing chat see and edit the General tab's Measurements (in) fields (garment type, garment measurements, and other measurements) directly.

## 0.1.1085 — 2026-11-21

- Select suggested listings and regenerate them together from the Suggestions page.

## 0.1.1084 — 2026-11-21

- Measure browser checks so future CI changes can keep the same test coverage.

## 0.1.1083 — 2026-11-21

- Open Mercari listing forms and checks for older drafts saved with a Smart Pricing toggle.

## 0.1.1082 — 2026-11-21

- Stop bulk Regenerate from failing when category lookup times out under load.

## 0.1.1081 — 2026-11-21

- Mercari checks “No brand / Not sure” when there’s no matching brand. You or the agent can change it directly, and choosing a brand clears the checkbox.

## 0.1.1080 — 2026-11-21

- Mercari no longer says "The form's category or dependent choices changed" on every listing once a shoebox answer is saved as a default.
- Reload fields appears when a reload fails for that marketplace or Mercari shipping choices could not load.

## 0.1.1079 — 2026-11-21

- Always fill Depop's Source, Age and Style when filling marketplace fields, instead of leaving them blank.
- Ask chat no longer says it finished a field without actually saving a value.
- A message queued in chat now sends once the listing finishes its background work, instead of waiting forever.

## 0.1.1078 — 2026-11-21

- Fix Poshmark refusing a listing as an invalid inventory status when its Availability was saved as "For Sale".

## 0.1.1077 — 2026-11-21

- Generated listings now always use the defaults you saved (Etsy who made it, what it is and renewal; Mercari ships-from ZIP, shipping label and shoebox answer) instead of the model picking its own. A value you set on a listing yourself still wins.

## 0.1.1076 — 2026-11-21

- Generating a listing now fills Etsy's attributes (sleeve length, neckline, pattern and the rest) from the photos and your notes, and fills them again when you change the Etsy category. Only answers the evidence supports are kept, and attributes you set yourself are left alone.

## 0.1.1075 — 2026-11-20

- Keep clicking between pages and drafts responsive under load by prioritizing active navigation and saves ahead of background prefetches and thumbnails, canceling stale prefetches when you switch pages, and collapsing the listing editor's opening reads into a single request.
- Eliminate database pool exhaustion and unexpected 500 errors during busy cloud sessions by reusing open database sessions for seller settings, releasing route connections as soon as handlers finish, caching active device routes briefly, moving hosted promotion scheduling off the request loop, committing listing edits in a single transaction, and returning retryable 503 responses (with SSE retry) on transient cloud database hiccups.

## 0.1.1074 — 2026-11-20

- Store normalized listing hashes on saved revisions so inventory loading compares drafts without reading full marketplace forms from the database.
- Reduce redundant queries when loading inventory analytics and suggestions.

## 0.1.1073 — 2026-11-20

- Keep eBay and Etsy listing-mode checks off the request event loop so marketplace calls stay responsive.
- Stop routine multi-machine routing, bot probes, and third-party supplier rate limits from flooding operator warning alerts.

## 0.1.1072 — 2026-11-20

- Live updates between your devices now arrive by push instead of the database checking for changes twice a second, which frees database time for everything else.

## 0.1.1071 — 2026-11-20

- Anteroom stays responsive while Sourcing checks in the background whether your buy list needs a refresh.

## 0.1.1070 — 2026-11-20

- Default hosted managed AI and Google Gemini providers to Gemini 3.1 Flash Lite (`google/gemini-3.1-flash-lite`) for faster, lower-cost listings.

## 0.1.1069 — 2026-11-20

- List, Save draft and Update wait until the listing has loaded, instead of saying "Fill in the listing first." on a slow connection.
- The business assistant answers on large shops while Anteroom is busy, instead of failing on a database timeout.

## 0.1.1068 — 2026-11-20

- The Mac app's sandbox smoke check keeps an older installed Anteroom on throwaway data instead of the seller's own data folder.

## 0.1.1067 — 2026-11-20

- Fill Depop condition and colors from the general listing details when not set on Depop, keep weight-based Depop package sizes during generation, and stop flagging inherited Depop, Mercari, and Poshmark fields as empty.
- Match general letter sizes like S and M to Mercari's ranged regular sizes instead of leaving Size blank or selecting Tall.
- Stop marking Mercari forms stale when an under-1 lb item's zero pounds or package casing is normalized, and remove the contradictory "unavailable" warning on unconfirmed Mercari brands.
- Avoid holding a database session while loading local skill rules during native field finishing.

## 0.1.1066 — 2026-11-20

- Bulk upload keeps going when one folder's draft can't be started: the drafts already made still generate, the folders after it are still added, and the message names the folder to add again.

## 0.1.1065 — 2026-11-20

- Keep marketplace form schemas out of the listing database payload and prevent database pool timeouts during category lookups and listing publishes.
- Refuse Depop offer previews when no eligible likers exist instead of reporting a server error.

## 0.1.1064 — 2026-11-20

- Keep concurrent listing generations from timing out while saving marketplace fields by reusing fresh saved forms instead of reloading unchanged marketplaces, avoiding deep copies of saved forms during validation rechecks, and retrying brief database hiccups on background task heartbeats.

## 0.1.1063 — 2026-11-20

- Speed up marketplace form loading by running eBay schema reads in parallel, releasing database connections before marketplace waits, and caching public Mercari shipping quotes and marketplace choice lists across reloads.
- Automatically reload stale or unavailable marketplace fields when you open a marketplace tab or change its category or dependent choices, and recover cleanly from transient network drops ("Load failed") when reloading fields.

## 0.1.1062 — 2026-11-20

- Harden hosted upload limits, account deletion ordering, assistant proposal locking, and network/log security safeguards.

## 0.1.1061 — 2026-11-20

- Fix hosted deploys that get stuck waiting for CI after a rebase merge.

## 0.1.1060 — 2026-11-20

- Improve backend reliability and responsiveness during photo editing, background draft generation, and multi-seller automations by releasing database transactions before external photo I/O, replacing global photo and automation locks with scoped locks, and capping concurrent background worker jobs.

## 0.1.1059 — 2026-11-20

- Finish renaming a Vendoo database file only when an update was clearly in progress, and leave mixed leftover files alone so listing data is not attached by mistake.
- Refuse to start that rename when an Anteroom database sidecar is already present, and check the whole rename plan before moving any file.

## 0.1.1058 — 2026-11-20

- Import all your active listings from a marketplace in one step. Listings that look like items already in Anteroom wait for you to link them or import them as new, so nothing is duplicated, and nothing on the marketplace is changed.

## 0.1.1057 — 2026-11-20

- Keep unsent chat and assistant drafts when switching between listings or conversations, clearing them only when sent.
- Make checked checkboxes visible in dark mode and keep sign-in, password reset, and connector screens scrollable on short or landscape mobile screens.
- Keep mobile confirmation dialog buttons at a full 44px touch target, improve keyboard focus rings and error contrast, and show clear error notices when creating, renaming, or deleting a listing fails.

## 0.1.1056 — 2026-11-20

- Choose Automatic or Manual in the Etsy Renewal options dropdown, save a default for new listings, and send your selection to Etsy on create and update.

## 0.1.1055 — 2026-11-20

- Harden macOS release packaging, Chrome Bridge extension packaging, and hosted build checks.

## 0.1.1054 — 2026-11-20

- Rename remaining internal Vendoo Studio and Vendoo extension identifiers, files, and local storage paths to Anteroom while preserving existing local databases, Keychain secrets, browser settings, and Chrome extension installs.

## 0.1.1053 — 2026-11-20

- Show the item's title instead of "Untitled item" in the Marketplace activity tray on hosted accounts.

## 0.1.1052 — 2026-11-20

- Choose which sections a generated description includes. The current formula stays on, and you can add or remove sections such as fit, material, trend, and care.

## 0.1.1051 — 2026-11-20

- Lower OpenRouter sold-comps research costs by using Perplexity search restricted to resale marketplaces, with tighter per-side search limits (4 sold, 2 active).

## 0.1.1050 — 2026-11-20

- Keep Sales, Analytics, the calendar and boxes from downloading your whole shop again on every refresh when nothing changed, which cuts the hosted database traffic.

## 0.1.1049 — 2026-11-20

- Hosted web and iOS accounts can now use a platform-managed OpenRouter Gemini Flash model (`ANTEROOM_MANAGED_OPENROUTER_KEY`, defaulting to `google/gemini-3.8-flash`) automatically, hiding provider setup and model pickers on hosted while keeping local desktop provider sign-ins unchanged.

## 0.1.1048 — 2026-11-20

- Remove the developer-only marketplace page inspection from Anteroom Bridge so the Chrome Web Store package carries only seller features.

## 0.1.1047 — 2026-11-20

- Update the privacy policy to describe sale detection, delisting after a sale, scheduled shares and offers, and exactly which account and order details Anteroom keeps.

## 0.1.1046 — 2026-11-20

- Bulk upload in the Mac app and on the web can read each item's size from the size tag in its photos with **Read size tags**. It fills only blank sizes, keeps a size you typed, and asks you to check a tag that is missing, unreadable or shows two sizes.
- The size you enter in bulk upload in the Mac app and on the web is now the listing's Size, not a line in its notes.
- Notes for measurements and sizes read from photos no longer name the AI provider or model.
- Keep the confirmed tag size consistent with marketplace size choices and the listing title.
- Keep a saved Mercari size when regenerating from a different tag size.
- Read clothing size tags from photos when making bulk listings on iPhone, with editable sizes and checks for unclear tags.
- See and edit a saved tag size in the iPhone listing editor before generating a draft.
- Keep saved iPhone draft edits when updating, save cleared size and item details, and leave unchanged tag sizes alone.
- Check a photo-read size again after removing a photo, and keep measurement reading notes accurate when values are already filled.
- Keep size-tag reading results when reordering photos or choosing a different cover.
- Restore later unsaved edits after saving notes, and preserve unresolved size warnings when a reread is interrupted.
- Keep size-tag photo selection stable when regrouping photos, and avoid restoring older listing details over changes saved elsewhere.
- Keep size mismatch warnings when rereading finds no tag or fails; a new reading or a manual size edit can resolve them.
- Keep older unsaved iPhone edits available for review when they cannot be restored safely, with a choice to use or discard the kept copy.

## 0.1.1045 — 2026-11-20

- Keep your saved Depop package size when preparing a listing, even when its saved weight suggests a different package.
- Let choosing Depop's clothing Size replace an old blank size, and identify a cleared required clothing size before listing.

## 0.1.1044 — 2026-11-20

- Poshmark's Condition now shows the listing's condition instead of staying empty and counting as a missing field.
- Mercari's Brand now explains when a brand isn't in Anteroom's copy of Mercari's brand list: listing checks Mercari's current list and uses No brand only if Mercari doesn't have it.

## 0.1.1043 — 2026-11-20

- A Depop listing that went live no longer shows "Depop refused the request (HTTP 404)". When Depop's publish status can't be read, Anteroom finds the new listing in your shop, or asks you to add its link.
- A link you add with Mark as listed stays put, even if an earlier result check answers afterwards.

## 0.1.1042 — 2026-11-20

- When an assistant answer is slow, Anteroom now records how long each step took (waiting its turn, reading your shop, each model reply, each lookup and saving), so a slow answer can be traced to the step that held it up.

## 0.1.1041 — 2026-11-20

- Inventory now has three tabs, Active, Sold and Draft, and opens on Active. The Open and Failed tabs are gone.
- Anything that isn't live or sold appears under Draft: new drafts, listings still sending to a marketplace, failed sends (still labelled Failed on the row) and delisted items. Every item sits under exactly one tab, on the web and on iPhone.
- Starting a new listing switches to Draft so it shows up right away, and a listing you have open keeps its row if it sells or goes live while you're editing.

## 0.1.1040 — 2026-11-20

- Slow suggestion and Chrome-reply reports now show which read or wait took time without recording private details.

## 0.1.1039 — 2026-11-20

- When you add several folders at once and one of them can't be uploaded (for example, it has more than 20 photos), the other folders are still added and generated, and the message names the folder that failed.

## 0.1.1038 — 2026-11-20

- Offer automations wait a day before checking a listing again when Depop can't find it at its saved link or Mercari won't allow an offer to likers on it, instead of retrying it every 15 minutes. A newer like, or a new price on the Mercari listing, checks it again right away, and refusals across most of a rule's listings keep being checked.
- A like that an offer automation has already checked no longer makes it check the same listing again every minute, for example a liked Poshmark listing that has just sold.

## 0.1.1037 — 2026-11-20

- The listings sidebar shows a marketplace an item sold on as sold, instead of still listed there.

## 0.1.1036 — 2026-11-19

- When you've set a listing's Size yourself, regenerating it keeps every marketplace's size and the title on your size, instead of leaving the AI's size there. Marketplace sizes you set yourself stay as they are, and a size a marketplace doesn't offer is left for you to choose.

## 0.1.1035 — 2026-11-19

- Your Mercari, Poshmark, Depop and eBay answers are no longer erased when a marketplace's fields can't be loaded during generation. That marketplace asks you to reload its fields before listing instead.

## 0.1.1034 — 2026-11-18

- Stopping a listing chat no longer reports its rejected save as a new chat error.

## 0.1.1033 — 2026-11-18

- The assistant handles waits for sales history and calculations for analytics and boxes without losing its connection to your shop data.

## 0.1.1032 — 2026-11-18

- When a full-size photo cannot load, the photo viewer now says so and offers Retry, instead of showing an empty picture with only its label.

## 0.1.1031 — 2026-11-18

- When Mercari doesn't offer your saved shipping label, the note on the Mercari tab now says List uses USPS Ground Advantage instead, and that Mercari refuses the listing if it offers neither.

## 0.1.1030 — 2026-11-18

- Mark as listed no longer suggests an old link Anteroom delisted, or any link while a marketplace action is unconfirmed, and pasting a link to a listing Anteroom delisted now asks you to confirm it is still live.

## 0.1.1029 — 2026-11-18

- Tell apart provider sign-in on your Mac and its connection to your Anteroom account, and keep opening your account separate from copying listings.
- Keep bulk-upload details when measurement reading cannot reach your Mac, with clearer connection guidance.

## 0.1.1028 — 2026-11-18

- The assistant reads your shop faster before it answers: sales figures for every date range now share one read of your sales, sale events and ad spend.

## 0.1.1027 — 2026-11-18

- Error emails for database timeouts now name the part of Anteroom that hit them, so different problems no longer share one email group.

## 0.1.1026 — 2026-11-18

- Delist now has tests showing that a listing another app already removed reads Delisted while the sale and Sold status stay, and that a sign-in problem, timeout or unclear answer never counts as removed.

## 0.1.1025 — 2026-11-18

- After an Anteroom update, the web no longer tells you to update Anteroom Bridge before Chrome has reconnected. It asks you to connect Chrome instead.

## 0.1.1024 — 2026-11-18

- Steadier automated checks for reading sales in the background.

## 0.1.1023 — 2026-11-18

- Fix two checks that could fail at random when they test that a delist waits for a sale undo. No change to the app.

## 0.1.1022 — 2026-11-18

- A marketplace form no longer jumps while Anteroom re-checks its fields after a change, so tapping a photo right after reordering opens it.

## 0.1.1021 — 2026-11-18

- Show a clear background-removal error if the Mac cannot provide an image mask.

## 0.1.1020 — 2026-11-18

- Slow inventory reports now show which read step took time, helping diagnose delays without recording listing details.

## 0.1.1019 — 2026-11-18

- Keep required checks from passing when an affected test group did not run, and run every check group when a changed file's impact is unknown.

## 0.1.1018 — 2026-11-18

- Keep safe database failure details in error reports when saved account credentials cannot be read or updated, without exposing credentials.

## 0.1.1017 — 2026-11-18

- The sale calendar now says "1 item" and "1 sale event" instead of "1 items" and "1 sale events".

## 0.1.1016 — 2026-11-18

- Refuse to restore an empty file or another program's database over your Anteroom data.

## 0.1.1015 — 2026-11-18

- Deleting a draft you had edited no longer fails with "Cloud data is temporarily unavailable" in your online account, alone or in a bulk delete.

## 0.1.1014 — 2026-11-18

- Delisting a duplicate listing you linked no longer makes Anteroom forget its own listing that is still live on that marketplace.

## 0.1.1013 — 2026-11-18

- Save your answer to Mercari’s “Will your item fit in a shoebox?” as the default for new listings, with the same bookmark as Shipping label. A listing that already has its own Yes or No keeps it.

## 0.1.1012 — 2026-11-18

- Mercari no longer says the Shipping label is required and empty when your saved label is shown. It says List will use your saved label if Mercari offers it for the package, and asks you to choose one when Mercari doesn't offer it.

## 0.1.1011 — 2026-11-18

- Sold and active price research spends fewer paid web searches: each search only looks for its own kind of listing, and OpenRouter research stops after eight searches.
- Generation records now count the web searches each research call ran, so search fees can be told apart from model costs.

## 0.1.1010 — 2026-11-18

- Steadier automated checks for listing generation, so a test-only crash no longer blocks updates.

## 0.1.1009 — 2026-11-17

- Slow inventory loads in the cloud app now record where the time went, so they can be tracked down and fixed.

## 0.1.1008 — 2026-11-17

- Photos turned in the folder upload preview keep that rotation when their drafts are created.

## 0.1.1007 — 2026-11-17

- Deleting a sale you recorded corrects the item's Sold status and reopens items finished automatically. Items you finished by hand stay finished, as do older finished items whose original choice was not recorded.
- Undoing a sale while a delist is being recorded no longer brings back the Sold mark the undo removed.

## 0.1.1006 — 2026-11-17

- Delisting a new marketplace listing that fails or is still running no longer brings an old, already deleted listing link back as live, so a retry cannot delete the wrong listing or allow a duplicate.

## 0.1.1005 — 2026-11-17

- A new confirmed marketplace listing no longer appears Delisted because of an old listing link, and Anteroom refuses to list it a second time.
- Delisting that new listing no longer brings the old link back as live, and a sale of the new listing counts toward marking the item sold.

## 0.1.1004 — 2026-11-16

- Chat history explains why a chat could not be deleted and tells you to stop or finish an active answer before trying again.

## 0.1.1003 — 2026-11-16

- Sale calendar results use “sale” and “day” for a single result, and invalid time zones show a plain instruction you can correct.

## 0.1.1002 — 2026-11-16

- An unfinished automation now says its price-drop amount is not set instead of showing “null” as a price or percentage.

## 0.1.1001 — 2026-11-16

- Setup instructions now name the supported Chrome marketplaces and the New listing control you can use to start a draft.

## 0.1.1000 — 2026-11-16

- Bulk marketplace instructions explain which actions can run together and what Stop leaves unfinished. A refused markdown no longer claims a price was saved.
- Clearing recent errors now describes the empty list accurately; earlier problems remain in the log file.

## 0.1.999 — 2026-11-16

- Photo errors stay visible inside the enlarged viewer, so a refused reorder no longer hides its recovery instruction behind the photo.

## 0.1.998 — 2026-11-16

- If removing a photo fails, the error now appears beside your photos. The photo stays available to try again, and retry clears the old error.

## 0.1.997 — 2026-11-16

- Damaged backup restores show recovery instructions instead of a traceback, and use a fresh staging file so an old staging link cannot overwrite the current database.

## 0.1.996 — 2026-11-16

- A Depop listing stays unconfirmed until its product link is known, so Anteroom can check it and delist the right item. Check result can recover the link without listing it again.
- Older Depop results without a product link show as unconfirmed and can be checked without listing the item again.

## 0.1.995 — 2026-11-16

- Help and generated-listing instructions now point to the tabs and actions you can use, and scheduled automations explain which changes save automatically.
- Sourcing keeps outdated cart links disabled after an update fails and explains how to rebuild them.
- Sourcing describes its operating allowance consistently as a cost per sold piece.
- Bulk edit reviews show individual changed fields, and supplier and sale-amount errors give clearer instructions.
- Listing history explains which fields are protected from automatic edits without exposing internal field names.

## 0.1.994 — 2026-11-16

- Sandbox setup no longer checks or displays the Claude account signed in on your machine.

## 0.1.993 — 2026-11-16

- Local checks now stop their temporary Postgres server before removing its files, including when tests fail or are interrupted.

## 0.1.992 — 2026-11-16

- Keep box and sales pages from reserving an extra database connection while checking imported sales.

## 0.1.991 — 2026-11-16

- Depop offer checks still skip listings with several sizes, while recording that expected skip without raising an operator error.

## 0.1.990 — 2026-11-16

- Settings now shows when eBay has refused its saved sign-in, and the listing editor keeps the reason you need to reconnect.

## 0.1.989 — 2026-11-16

- Confirming an automation change the assistant suggested no longer fails just because the automation ran or was paused in the meantime.

## 0.1.988 — 2026-11-16

- See recorded offer activity for today, this week, this month or custom dates, with confirmed recipient offers kept separate from requests, bulk jobs and unknown outcomes.
- See when offer-to-sale conversion data is unavailable instead of an unsupported conversion rate.

## 0.1.987 — 2026-11-16

- Improved automated checks that keep operator error reports private.

## 0.1.986 — 2026-11-16

- Older Depop shipping errors now open Package size and explain when to check your shipping address in Depop.

## 0.1.985 — 2026-11-16

- Offer-check error reports now identify which marketplace read failed, helping diagnose refusals without changing prices or sending offers.

## 0.1.984 — 2026-11-16

- Depop sign-in checks no longer wait on page JavaScript, and a failed reconnect says the sign-in was not confirmed. Timed-out sign-in requests are removed before a retry. Sales-check errors say what failed separately from your sign-in status.

## 0.1.983 — 2026-11-16

- Keep new error alerts prompt and combine repeated errors into hourly emails, while preserving every queued occurrence and giving warning summaries a turn.

## 0.1.982 — 2026-11-16

- Keep safe diagnostic details when eBay category fields fail to load, so the failure can be investigated.

## 0.1.981 — 2026-11-16

- Mercari offer checks now wait out its explicit eligibility cooldown before reading the same listing again, while keeping the refusal in activity.
- Expected Mercari cooldowns no longer trigger error alerts from the Chrome transport while remaining visible in activity and logs.

## 0.1.980 — 2026-11-16

- Speed up recent-activity lookups used by scheduled offers.

## 0.1.979 — 2026-11-16

- Opening the Account menu, or clicking into another field, while the Assistant is still loading no longer has the Assistant's message box take focus and close the menu.

## 0.1.978 — 2026-11-16

- Stopping a listing while it finishes its marketplace fields no longer reports an error or asks you to retry.

## 0.1.977 — 2026-11-16

- Backend tests on a Mac's local Postgres now run in UTC, like the hosted database.

## 0.1.976 — 2026-11-16

- Confirming an older assistant suggestion for an automation no longer undoes changes you made to that automation since; you're asked to ask again instead.

## 0.1.975 — 2026-11-16

- Keep the hosted server's request log working when another log handler is attached first.

## 0.1.974 — 2026-11-16

- Keep connection-release checks reliable on busy test runners without changing the app’s connection limits.

## 0.1.973 — 2026-11-16

- Keep successful Chrome relay polls within the expected wait out of slow-response alerts, while still warning on excessive waits and failures.

## 0.1.972 — 2026-11-15

- Keep all queued error reports while reading only the groups needed for reporting and email delivery, instead of downloading the whole backlog each time.

## 0.1.971 — 2026-11-14

- Read Assistant price history without loading the large saved marketplace forms for every revision.

## 0.1.970 — 2026-11-14

- Show why an Assistant answer stopped when you return to the conversation, while keeping any answer already written.
- Keep Assistant questions from failing while checking a large shop's listing sizes and price history.

## 0.1.969 — 2026-11-14

- Check that saved notes finish reloading while other drafts generate, including when the editor read is slow.

## 0.1.968 — 2026-11-14

- On the web, the send queue and listing activity checks skip loading full listing copies they do not use.

## 0.1.967 — 2026-11-14

- Anteroom stays responsive while it checks how many are left on eBay or Etsy after a sale.

## 0.1.966 — 2026-11-14

- On the web, one seller's long automation, such as regenerating many drafts, no longer delays other sellers' scheduled automations.

## 0.1.965 — 2026-11-14

- Applying changes the assistant suggested no longer overwrites edits you made to a listing after it suggested them; that listing is skipped and you can ask again.

## 0.1.964 — 2026-11-14

- Asking the assistant to change one part of an automation, like its time or its price drop, now keeps the rest of it (which listings it touches, its marketplaces), and a paused automation stays paused.

## 0.1.963 — 2026-11-14

- Keep concurrent draft generation from tying up database connections with repeated category work, so progress and draft saves can keep moving.

## 0.1.962 — 2026-11-14

- Keep starting generations and sending draft messages from tying up database connections while checking your AI provider.

## 0.1.961 — 2026-11-14

- Keep an item photo as the listing's cover after you add a photo on one marketplace's form.

## 0.1.960 — 2026-11-14

- Fix two app checks that failed when run on a Mac.

## 0.1.959 — 2026-11-14

- Reduce database data transferred when refreshing inventory while keeping quantity corrections, restocks and sold status intact.

## 0.1.958 — 2026-11-12

- Group repeated marketplace offer-preview refusals across listings so one problem does not flood error emails. Keep the listing details and failure reason in each report.

## 0.1.957 — 2026-11-12

- Add a load test that measures how quickly pages open and edits save while several sellers generate drafts, run against the local sandbox only.

## 0.1.956 — 2026-11-12

- Keep newer price edits when an older markdown is confirmed. Review the listing again before lowering a price that changed on another screen.

## 0.1.955 — 2026-11-12

- Send each new Anteroom Bridge version to the Chrome Web Store for review automatically, so Chrome can update it without a Mac app release.

## 0.1.954 — 2026-11-12

- Keep normal empty Chrome relay polls out of slow-response error emails, while still reporting failures and excessive waits.

## 0.1.953 — 2026-11-12

- Anteroom and Anteroom Connector are now notarized by Apple, so a fresh download opens without Control-clicking.
- The first time the new version starts, macOS may ask once for your Mac password so Anteroom can keep your saved sign-ins. Choose Always Allow; later updates won't ask.
- If Anteroom 0.1.947 or earlier says an update does not match its signing identity, open Settings → About → Previous versions and install the update marked for 0.1.947 and earlier. After that, updates install normally.

## 0.1.952 — 2026-11-12

- Generation timings now include each ChatGPT or Claude call made through your computer, so slow steps can be found and fixed.

## 0.1.951 — 2026-11-12

- Add each item's size tag when creating bulk listings on Mac, web and iPhone.

## 0.1.950 — 2026-11-12

- Generating a listing, chatting about it and filling marketplace fields no longer freeze the rest of the app while they save, so other drafts, pages and Chrome stay responsive.

## 0.1.949 — 2026-11-12

- Drafts no longer fail with a database timeout while looking up your past items of the same brand.

## 0.1.948 — 2026-11-12

- Sign into ChatGPT from My Account → Settings → Providers in the desktop app, without switching to This Mac's Listings.
- Subscription messages on the web and iPhone now say "computer" instead of "Mac".

## 0.1.947 — 2026-11-12

- On the web, a draft or assistant answer you are watching no longer checks the cloud database twice a second while nothing is happening, which leaves more room for your pages to load while drafts generate.
- Saving draft progress takes one fewer trip to the database.

## 0.1.946 — 2026-11-12

- When eBay tells Anteroom your eBay account was deleted, Anteroom now deletes what it kept from that account (sign-in, saved eBay policies, eBay listing links, eBay offer rules and action receipts). Your items, photos and sales records stay.

## 0.1.945 — 2026-11-12

- Moving a Mac into an online account no longer keeps a photo locked while it uploads, so the account stays responsive during a move.

## 0.1.944 — 2026-11-12

- The online account keeps checking sign-ins quickly while other work is busy, so the Mac and Chrome stay connected.

## 0.1.943 — 2026-11-12

- Anteroom Bridge no longer asks Chrome for debugger access. The developer-only tool that recorded a marketplace's own requests is gone with it.

## 0.1.942 — 2026-11-12

- iPhone builds and unit tests use Xcode Cloud, with TestFlight releases started manually after local iPhone and iPad checks.

## 0.1.941 — 2026-11-12

- The website only updates once every change since the last update has passed its tests, and a queued update is no longer dropped.

## 0.1.940 — 2026-11-11

- Asking chat to set a SKU now saves it. Chat still can't make up a SKU on its own.

## 0.1.939 — 2026-11-11

- Renaming a listing in the same save as an Item Details change keeps the new name.

## 0.1.938 — 2026-11-11

- Reading eBay or Etsy stock after a sale no longer fails partway on the hosted app.

## 0.1.937 — 2026-11-11

- Chat on the Mac no longer drops a reply while it is still looking at your photos.

## 0.1.936 — 2026-11-11

- On the website, listings that are no longer drafts no longer offer Add Photos, which could not work there; they say photos can be added while a listing is a draft, as the iPhone app does.

## 0.1.935 — 2026-11-11

- A photo added after deleting others now goes at the end instead of jumping ahead and becoming the cover.

## 0.1.934 — 2026-11-11

- Keep pages fast while drafts generate: hosted drafts and scheduled work now run on their own server.

## 0.1.933 — 2026-11-11

- Anteroom Bridge checks that a Mercari listing is yours and still on sale before it delists it, and keeps its saved sign-in and approvals away from web pages.
- Anteroom Bridge now needs Chrome 120 or later, asks for two fewer site permissions, and describes what it does more plainly in Chrome.

## 0.1.932 — 2026-11-11

- Keep the web app responsive while the assistant answers, photos upload or are deleted, and pages load.
- Keep Etsy and eBay signed in when two parts of Anteroom refresh the sign-in at the same moment.
- Tell you the draft worker is unavailable instead of waiting forever when a draft task never starts.

## 0.1.931 — 2026-11-11

- If eBay times out or reports a conflict while creating or publishing a listing, Anteroom now asks you to check eBay instead of treating it as safe to list again, so a listing is never doubled.
- eBay offers wait out a short eBay rate limit instead of failing, and say plainly when eBay is limiting requests or having trouble.
- An eBay account-closure notice no longer briefly holds up the web app while it forgets that account.
- eBay and relay calls reuse open connections, so they start faster.

## 0.1.930 — 2026-11-11

- The web app stays smooth while drafts generate: it saves its offline copy of your inventory at most once a second instead of after every update.
- A chat, assistant answer or listing generation whose connection silently dies now reconnects after 20 seconds instead of waiting forever.
- Saving a field, starting a chat and finishing a send no longer reload your whole inventory each time. A saved price shows in the list right away.
- The web app opens in your chosen light or dark theme again; the browser had been blocking the script that sets it.

## 0.1.929 — 2026-11-11

- Automations never offer to delist or relist an item on a marketplace where it may have just sold, even when its stock can't be read.
- A marketplace recording that fails for an unexpected reason now shows what went wrong instead of stopping silently.
- Online, category search no longer stays stuck when building its index hangs.
- Fixing a garbled listing now follows your own title and description formulas from Settings.

## 0.1.928 — 2026-11-11

- Anteroom Bridge 0.2.68 runs only the photos Anteroom approved for a listing, and needs Anteroom's signed approval for every action from the web, including reading your sales, likes and imports and cancelling a listing.

## 0.1.927 — 2026-11-11

- Install the exact, verified package versions everywhere, including first-time setup.

## 0.1.926 — 2026-11-11

- Very large photos are turned away with a clear message instead of slowing Anteroom down, on the Mac and online.
- Scout photo checks no longer pause the rest of the app while the photos are read.
- Online, Scout photos are stored the same way as listing photos: resized and without location data.
- An eBay message image that is too large to open now says so instead of failing with a server error.
- Downloading photos from a link no longer freezes the app when the website's address is slow to look up.

## 0.1.925 — 2026-11-11

- When ChatGPT or Claude on your Mac can't finish a request, Anteroom now says why (usage limit, signed out, stopped responding, rejected) instead of always asking you to wake your Mac.
- Web searches through ChatGPT or Claude on your Mac get the same ten minutes as other searches instead of stopping after five.
- Claude, Gemini, xAI, Mistral and OpenRouter keys now retry a busy or briefly failing request a couple of times before giving up, and no longer resend a rejected request.
- Claude keys reuse cached prompts, so repeated listing steps cost less and start faster, and Claude's web search uses its newer, more focused search on current models.
- OpenRouter only sends listing requests to hosts that follow Anteroom's listing format.

## 0.1.924 — 2026-11-11

- Item details you type no longer undo a category or delist record Anteroom saved to the same listing a moment earlier.
- Reloading for an update, or leaving the page, now saves item details you just typed instead of dropping them.

## 0.1.923 — 2026-11-11

- Offers to likers on Mercari no longer re-check listings nobody can get an offer on every 15 minutes. Anteroom re-checks them once a day, since Mercari has no likes feed to watch, which cuts thousands of daily Mercari requests.

## 0.1.922 — 2026-11-11

- Remote access over Tailscale now only lets in your own Tailscale account, not other people or tagged devices on your tailnet.
- Only the Anteroom Bridge extension can talk to Anteroom; other Chrome extensions are refused.
- The app only offers updates that are newer than the version you have.

## 0.1.921 — 2026-11-11

- Keep the web app from switching back to older code when updates finish out of order, and refresh category lists whenever they differ from the ones that ship.

## 0.1.920 — 2026-11-11

- Offers to likers on Depop and Poshmark no longer re-check listings nobody can get an offer on every 15 minutes. Anteroom waits for a new like (it watches the likes feed every minute) and re-checks those listings once a week in case a like was missed, which cuts thousands of daily Depop requests.

## 0.1.919 — 2026-11-11

- Sales checks on Depop, Poshmark and Mercari now stop at orders Anteroom already has, and re-read your whole order history every six hours, so they send far fewer requests.

## 0.1.918 — 2026-11-11

- Group warning emails into hourly digests, keep pending error reports across restarts, and pause delivery when Google rejects mail for exceeding its quota.
- Show the operator when email delivery is paused and how much of the configured daily email budget has been used.

## 0.1.917 — 2026-11-11

- The app no longer stalls for everyone when you list one item on several marketplaces at once.

## 0.1.916 — 2026-11-11

- Keep edits made while chat is working and save them when it finishes, so field reloads are no longer blocked by a failed save.

## 0.1.915 — 2026-11-11

- List on another marketplace while one is still listing, instead of waiting for it to finish.

## 0.1.914 — 2026-11-11

- Depop offers to likers now say "Depop has nobody to send an offer to on this listing" for listings without likers, or whose likers already have an offer, instead of Depop's confusing "Does the product have variants" refusal.

## 0.1.913 — 2026-11-11

- Reloading marketplace fields on the website now saves the rebuilt form and clears outdated category warnings.

## 0.1.912 — 2026-11-11

- Use Anteroom Connector for Mac to connect your ChatGPT and Claude subscriptions to the web app and iPhone without installing the full desktop app. Pause new requests or quit from its menu-bar icon.

## 0.1.911 — 2026-11-11

- Listing generation leaves SKU blank unless you supply one, and chat keeps your existing SKU.

## 0.1.910 — 2026-11-11

- Reload fields on any marketplace tab to refresh its saved category choices without changing your answers.

## 0.1.909 — 2026-11-11

- Use your Mac’s signed-in ChatGPT or Claude subscription to generate listings from the web app or iPhone. Keep your Mac awake, online, and Anteroom open; subscription credentials stay on your Mac.

## 0.1.908 — 2026-11-11

- Load eBay fields automatically when saved category choices are out of date.

## 0.1.907 — 2026-11-11

- Enter cost of goods when completing sale details so the missing sale data warning can clear.

## 0.1.906 — 2026-11-11

- Blend the mobile status area into the screen and keep the Chat and Listing switch centered.

## 0.1.905 — 2026-11-10

- Group repeated error emails about different jobs or listings into one, so a few failures no longer use up the hourly email limit.

## 0.1.904 — 2026-11-10

- Edit on a marketplace error now puts the cursor in that field, not on its Ask chat button.

## 0.1.903 — 2026-11-10

- Automatic offer preview error emails now include the selected discount, minimum price and timing, so a refusal can be investigated without retrying the offer.

## 0.1.902 — 2026-11-10

- Reduce database load during marketplace photo uploads by reading only approved photo metadata instead of decoding the full listing snapshot for every image.

## 0.1.901 — 2026-11-10

- When Depop refuses to list because of shipping, the fix button now opens Package size instead of offering to edit a "National shipping" field that doesn't exist. The message also says why: Depop doesn't offer the package size you chose for this item, or your Depop account has no ship-from address to use.

## 0.1.900 — 2026-11-10

- Show Depop listing errors after a previous delist and expand the marketplace's exact reply.
- Remove the repeated Chrome extension text from marketplace forms.
- Scroll to and highlight fields when choosing Edit from a marketplace error.

## 0.1.899 — 2026-11-10

- Start every selected regeneration without waiting for editor refreshes after clearing the listings.

## 0.1.898 — 2026-11-10

- Add a public privacy policy page at myanteroom.com/privacy for the Chrome Web Store listing.

## 0.1.897 — 2026-11-10

- Marketplace error emails include safe action timing, retry-safety facts and selected offer or Smart Sell inputs to help diagnose refusals without exposing listing contents.

## 0.1.896 — 2026-11-10

- iPhone: leaving a new draft keeps unsaved edits before checking whether the blank draft can be removed.
- iPhone: Review in editor and Done close the listing assistant and reload the saved draft.
- iPhone: returning from another tab keeps the editor's unsaved changes.

## 0.1.895 — 2026-11-10

- Updates to myanteroom.com now wait until every check has passed on the exact code being shipped.

## 0.1.894 — 2026-11-10

- Include connection checkout locations and hold times in hosted database timeout emails, and show the database failure behind readiness errors.

## 0.1.893 — 2026-11-10

- A listing you delist from every marketplace now moves to Drafts and is labeled Inactive, even when the Vendoo import also named a marketplace Anteroom can't delist, such as Sellwild.

## 0.1.892 — 2026-11-10

- Fixed a build error that stopped the latest updates from reaching myanteroom.com.

## 0.1.891 — 2026-11-10

- iPhone: after generating, the listing assistant says what it filled ("Title, description and 8 item details filled") with a button back to the editor, instead of showing the raw listing JSON.
- iPhone: a draft with photos and no description shows a Generate listing button under its photos. It starts right away, asking first only when it would replace a title you saved. Regenerate appears once there is something to regenerate, and generating shows a spinner while it connects.
- iPhone: tapping + and then going back without adding anything no longer leaves an empty "New Listing" draft behind, and the editor no longer says "Saved" beside a Save button that already shows it; it says "Unsaved changes" only while you have some.
- iPhone: measurements sit above Shipping, with Notes & Labels last. Category remains first in the General form.
- iPhone: each marketplace tab has its own List or Update button (for example "List on eBay"), which still asks you to confirm first. It names any field the marketplace needs before listing, and tapping a field takes you to it. Marketplaces show in one order everywhere: eBay, Poshmark, Mercari, Depop, Etsy.
- iPhone: List everywhere shows each marketplace's logo, lists every missing field in full and opens it when tapped, and its List button no longer turns black on black when nothing is picked.
- iPhone: editor fields show examples instead of a "0" that looked like a value or a placeholder that repeated the label, package weight and dimensions get a row each, the last field clears the tab bar, and a live listing explains that photos can be added only while it is a draft.

## 0.1.890 — 2026-11-10

- Backend fixes no longer wait for unchanged frontend builds, and test-only changes skip unrelated browser runs. Dependency security checks run when Python dependencies change and every day.

## 0.1.889 — 2026-11-10

- Keep a completed chat reply from showing a connection error when the connection closes.

## 0.1.888 — 2026-11-10

- When Poshmark refuses a listing because Smart Sell's Lowest Price is too low, Anteroom now says so and offers Edit Lowest Price, instead of a vague "Invalid Input Error".
- A listing that fails after being delisted now shows the failure and its reason, not just "Delisted".

## 0.1.887 — 2026-11-10

- Show item names in the queue tray when marketplace jobs have no shared title.

## 0.1.886 — 2026-11-10

- Measurements sit beside item details; notes and labels move to the end of the General form.
- "Ask chat" is now a small chat button beside each field's name. It shows when you point at or tap into the field, so the form is easier to read.
- Measurement boxes are blank until you fill them, instead of showing sample numbers that looked like real ones.
- Jeans, pants, shorts and skirts open their measurements on the right type instead of Top.
- Etsy's status in the marketplace list now fits ("May not qualify"); point at it to read the reason.

## 0.1.885 — 2026-11-10

- Confirmed delists wait in the activity tray while another marketplace action runs, so you can move on to other items.

## 0.1.884 — 2026-11-10

- Anteroom now follows your device's light or dark setting until you pick a theme, and a saved theme no longer flips back to dark while the app loads.
- The sign-in screen is simpler: no all-caps label, and Sign in is the main button.
- One ships-from ZIP in Settings → Listings now covers eBay, Mercari and Depop. A ZIP you saved for eBay carries over.
- Detect sales shows off, with what to do, until the marketplace is connected or signed in; your choice comes back once it is.
- Saved templates load with a placeholder row and no longer need a Reload button.
- On phones, settings switches sit at the end of their row.
- The empty listing pane says what to do next in one line.
- Sourcing shows an error with Try again when your buy list can't be built, instead of loading forever.
- Gray labels in light mode are a little darker, so they're easier to read.

## 0.1.883 — 2026-11-10

- Analytics uses the same names on both tabs: Revenue, Profit, Items sold, Median days to sell and Sell-through, with the period shown next to the figures.
- Amounts on Analytics always show cents and the currency symbol ($68.00, not "USD 68").
- Analytics says exactly which amounts are missing, such as "shipping you paid (8)", once, with a button to show those sales, instead of a yellow warning on every sale.
- On a phone, Analytics shows the figures first: period, Filters and Export sit on one row.
- Analytics no longer repeats its title under the tabs.

## 0.1.882 — 2026-11-10

- Slow responses and price-save timeouts now leave diagnostic reports, even when the price finishes saving.

## 0.1.881 — 2026-11-10

- iPhone: the tab bar shows each tab's name and no longer stays shrunk after you leave a listing.
- iPhone: Inventory's first tab is now "Open" (everything not sold), as on the web; VoiceOver says "1 listing" instead of "1 listings".
- iPhone: the Filters menu lists marketplaces as checkmarked rows without blank gaps, and Sort is split into "Sort by" and "Order" so the whole menu fits.
- iPhone: status text, warnings and the selected inventory tab are easier to read in light mode, and the inventory tabs and rows keep their full words at the largest text sizes.
- iPhone: on marketplace forms, "Show more", "See title options" and "Add custom item specific" look like links, a choice list that didn't load (such as eBay's policies) shows one message with Retry instead of repeating under every field, and an item listed on a marketplace without a saved category says so.
- iPhone: Business Assistant answers keep their paragraphs, lists and code blocks.
- iPhone: Analytics uses the same figure names as Sales records (Revenue, Profit, Items sold, Median days to sell, Sell-through), shows money with cents, and has an easier-to-read chart. Sales records shows figures first, with 7, 30 and 90 day ranges, and Export moved to a menu at the top.
- iPhone: Settings lists Appearance, Selling and Account before About, with explanations under each group, and Automations say when one waits for your approval and leave out empty "Last run — · Next —" lines.

## 0.1.880 — 2026-11-10

- On a phone, the web app now opens on your inventory list instead of an empty "Select a listing" screen.
- While your listings load, the sidebar and inventory table show placeholder rows instead of saying you have no listings, and the counts wait until they are known.
- New listing no longer leaves an empty "New Listing" draft behind: if you leave it without adding a photo or typing anything, it is removed.
- The "All" tab is now called "Open": it holds your drafts and active listings, and sold listings stay under Sold.

## 0.1.879 — 2026-11-10

- Listings made with an OpenRouter model finish sooner: Anteroom now asks OpenRouter for the fastest host serving your chosen model, instead of whichever one it picks. Your model and settings stay the same.

## 0.1.878 — 2026-11-10

- Opening a listing that already has its copy no longer offers Generate, which would overwrite it: chat invites questions and edits, Regenerate asks first, and on a phone the listing opens on its form.
- List everywhere is the editor's main button; Delist everywhere sits apart from it at the bottom.
- List everywhere names each missing field in full, and clicking one opens that field on its marketplace's form.
- In Select mode, actions stay off until you pick a listing, Delete is the only red action, and the less common ones sit under More.

## 0.1.877 — 2026-11-10

- Keep chat from showing a loading indicator during listing actions or opening automatically when empty.

## 0.1.876 — 2026-11-10

- See whether an offer request was accepted, a Depop batch completed, or Mercari confirmed recipient offers, without mistaking likes for delivered offers.
- Check interrupted Depop jobs without sending them again, and check every listing fairly without changing price floors or repeat-offer safeguards.

## 0.1.875 — 2026-11-10

- Stopping a hosted draft no longer reports rejected cleanup saves as crashes. Workers still cannot save after losing ownership of a draft.

## 0.1.874 — 2026-11-10

- Email handled web errors, failed jobs, marketplace offer refusals and warnings, so failures do not disappear from the operator error reports.
- Report overdue offer checks for sellers seen by the running scheduler, including when their Chrome disconnects.
- Include errors from all marketplace operations in email reports, including listing, updating, delisting, imports, sales checks and browser reads, even when the error arrives inside a successful web response.
- Include marketplace form-field failures even when the rest of the job succeeds, without emailing entered field values.

## 0.1.873 — 2026-11-10

- The iPhone app and the web app now read listings, photos and saves through one shared definition, so they stay in step with each other and with Anteroom's server.
- Saving a listing in the Mac app now reports whether it is ready to send, as the web app already expected.

## 0.1.872 — 2026-11-09

- Generating a listing no longer fails when the AI wraps its photo reading in an extra layer or writes a size or measurement as a number.

## 0.1.871 — 2026-11-09

- Filling marketplace fields is faster when a required field has no supporting evidence: Anteroom now asks the model once more for it instead of twice, then shows it as a field to fill.

## 0.1.870 — 2026-11-09

- A brief database hiccup during an automatic sharing or offer round no longer leaves that round stuck as unfinished in the activity log.

## 0.1.869 — 2026-11-09

- Generating listings for several drafts at once no longer fails with a database timeout while the AI fixes or finishes a listing.

## 0.1.868 — 2026-11-09

- When the hosted app briefly can't reach its database or sign-in keys, the error report now says why, so these outages can be traced and fixed.

## 0.1.867 — 2026-11-09

- Opening a draft or preparing its marketplace forms no longer ties up the web app's database connections, which could make other pages fail with an error while a listing with large saved forms was open.

## 0.1.866 — 2026-11-09

- A generated draft no longer leaves eBay Size and Size Type empty when the listing's own size answers them.
- A brand Depop does not list shows as Other on the Depop form, the way it posts, instead of blocking the draft.

## 0.1.865 — 2026-11-09

- Show each word of an assistant reply as it arrives, instead of a paragraph at a time, with a caret where it is writing.
- Press Esc in the message box to stop a reply, and keep what the listing assistant had already written when you stop it.
- Screen readers hear once when a reply finishes, not every word.
- On the iPhone, the assistant no longer pulls you back to the bottom while you read, keeps the partial answer when you stop it, and keeps Stop next to the message box.

## 0.1.864 — 2026-11-09

- Save Who made it and What is it as defaults for new listings with the little save button on the Etsy tab.

## 0.1.863 — 2026-11-09

- Delisting an item everywhere now moves it to Drafts, even when you had marked a marketplace as listed.

## 0.1.862 — 2026-11-09

- Use eBay's shopping-bag web mark on the marketplace rail so the logos line up evenly.

## 0.1.861 — 2026-11-09

- The marketplace tabs no longer show yellow "Check this answer against photo or seller evidence" warnings under filled-in required fields, and those notes no longer hold up listing.

## 0.1.860 — 2026-11-09

- Chat edits no longer fail with "Native option lookup did not finish" when the assistant names the fields it will change in a slightly different format, and plain answers to questions come straight back.

## 0.1.859 — 2026-11-09

- Generated descriptions can now use the full 1,000 characters. They were cut at 918 to leave room for a title on Depop, which Depop no longer gets.

## 0.1.858 — 2026-11-09

- Keep pages like Sourcing loading on the web while drafts are generating, instead of failing with a database timeout.

## 0.1.857 — 2026-11-09

- Keep the listing assistant from repeatedly asking which fields to edit and failing before it answers.

## 0.1.856 — 2026-11-09

- Closing the web app while it is still loading no longer shows up as a server error.

## 0.1.855 — 2026-11-09

- A seller stopping an assistant answer or draft task is no longer reported as a lost task lease.

## 0.1.854 — 2026-11-09

- Show Listed, Delisted, or Not listed on each marketplace rail row.

## 0.1.853 — 2026-11-09

- The web eBay and Etsy workspaces no longer fail with "Secure credential storage is temporarily unavailable" or slow every other screen while Anteroom is busy.

## 0.1.852 — 2026-11-09

- Stopping a draft task no longer reports a task crash when its worker notices the revoked lease.

## 0.1.851 — 2026-11-09

- Unsent edits now appear in the inventory filter on the website.

## 0.1.850 — 2026-11-09

- Fixed Regenerate showing “Not Found” on the web when loading price suggestions or researching sold prices.

## 0.1.849 — 2026-11-09

- Stay on the current listing when refreshing the page, including on phones.

## 0.1.848 — 2026-11-08

- Fix sourcing refreshes failing because a required provider dependency was missing from the hosted app.

## 0.1.847 — 2026-11-08

- Reject incomplete photo-analysis responses instead of losing tag text and uncertainty details.
- Keep unsupported material, age, fit and condition guesses out of listing instructions.

## 0.1.846 — 2026-11-08

- Errors in the hosted app, from the server, background work and the web page, are now emailed to the operator with the error, where it happened, which request and seller it affected, and its stack trace. Repeats are grouped so one problem does not flood the inbox.

## 0.1.845 — 2026-11-08

- On the web and iPhone browser, reopening Anteroom shows your inventory and pages right away from your last visit, then refreshes them. Signing out erases what was kept on the device.

## 0.1.844 — 2026-11-08

- Find the Vendoo switch under Settings → Experimental, alongside a coming-soon hosted marketplace browser option.

## 0.1.843 — 2026-11-08

- Use Liquid Glass pills for the iPhone inventory status filters, with a clear selected state and room for larger text.

## 0.1.842 — 2026-11-08

- Sourcing, Automations, Marketplaces, Analytics and Settings open with their data already loaded, with no spinner or placeholder first.

## 0.1.841 — 2026-11-08

- The Etsy tab now follows Etsy's own listing form: Photo & video, Category, Item details, Item options, Pricing & shipping, How it's made and Settings, with your category's Etsy attributes.
- Pick the Etsy category on the Etsy tab. Your pick stays put when the listing is generated again.
- A price or tags you change on the Etsy tab are now what Etsy gets, without changing General.

## 0.1.840 — 2026-11-08

- A category set on General now fills the closest Poshmark, Mercari and Depop category when no exact match exists, instead of leaving it blank. That marketplace tab shows "Suggested: check it" until you pick a category or press Looks right.
- Kids' sets and gloves no longer land in Mercari's Fragrance or Cleaning categories, and Etsy no longer picks Pet Supplies for women's tops, dresses or men's hats.

## 0.1.839 — 2026-11-08

- The General form now follows the order you fill it in: category, then title, condition, size and brand, then price, description, colors and department, and shipping.
- Cost, SKU and quantity sit under More details at the bottom, folded until you open it. Its heading still shows how many are filled.
- The iPhone app's General form uses the same order.

## 0.1.838 — 2026-11-08

- Choosing a category on the General form on iPhone or the web app now fills the matching category on eBay, Poshmark, Mercari, Depop and Etsy, as it already did on the Mac.

## 0.1.837 — 2026-11-08

- See which marketplaces need the Chrome extension during setup and beside marketplace actions. Create and generate drafts without connecting Chrome.

## 0.1.836 — 2026-11-08

- Fixed Scout an item showing “Not Found” on the web.

## 0.1.835 — 2026-11-08

- Sourcing retries brief supplier rate limits and avoids unnecessary catalog requests.

## 0.1.834 — 2026-11-08

- Inventory on phones scrolls to the screen edge behind Safari's floating controls, with the profile button beside the header actions.

## 0.1.833 — 2026-11-08

- Inventory thumbnails load ahead of scrolling so upcoming items show their photos sooner.

## 0.1.832 — 2026-11-08

- Signed in, Anteroom now opens on the assistant, on the web and on iPhone.
- The assistant's home screen greets you by time of day, centers the greeting with the message box below it on desktop (cursor ready) or docked at the bottom on phones, offers four example questions, and on desktop lists your three most recent chats.
- Chat history now opens from a History button beside New chat instead of always taking a column, and groups chats under Today, Yesterday, Previous 7 days and Older.

## 0.1.831 — 2026-11-08

- Settings now opens General by default on the web.

## 0.1.830 — 2026-11-08

- Open "Mark down prices" in a fraction of the time: it reads only the small price fields it needs, in a few queries, instead of every saved version of every sold item.
- Load photo tiles faster in the iPhone editor: their size is now kept after it is first made, so it is not rebuilt from the full photo after each update.
- Download marketplace forms and brand lists compressed, and reuse connections to photo storage.

## 0.1.829 — 2026-11-08

- On iPhone, listings open faster: the cover photo shows at once, and photos are kept on the phone between launches.
- On iPhone, marketplace tabs such as Depop and eBay load in the background as soon as a listing opens.
- On iPhone, Mark down prices opens with the stale listings already shown, and usually with their suggested prices filled in.

## 0.1.828 — 2026-11-08

- Marketplace logos are readable at small sizes: Etsy and Depop show their one-letter marks, and eBay's logo is no longer squeezed into a tiny square.
- Hovering a listing in the sidebar no longer draws its buttons over the title.
- The inventory table gives titles the spare width, wraps them to two lines, and no longer repeats the sidebar's search box.
- The Marketplaces page names each marketplace once, shows one Connect button, and the sale calendar says less.
- Automations always show their on/off switch, with "Draft" or "Needs eBay" under it when it can't be turned on, and descriptions are no longer cut off. The eBay offers row now says "No listings chosen" instead of "No listings yet".
- The chats search box reads "Search" instead of a cut-off "Search cha".
- On the phone web app, the account button sits in the page header instead of its own row.

## 0.1.827 — 2026-11-08

- Anteroom now shows a loading screen as soon as you open it, with a reload option if your workspace takes longer to open or cannot load.

## 0.1.826 — 2026-11-08

- A saved cost of goods of $0 now counts as recorded in missing sale data, even before the other sale amounts are entered.

## 0.1.825 — 2026-11-08

- Pushing a new price onto a live listing from the command line now names the one marketplace to update and carries the same confirmation as every other live-listing change. It no longer picks the live marketplaces by itself.
- iPhone CI installs XcodeGen with the job's GitHub token so the download stops failing when shared runners hit unauthenticated rate limits.

## 0.1.824 — 2026-11-08

- Relisting an item now makes it fresh again: "Listed N days ago", the stale filter, the Stalest sort and Suggestions count from the new listing instead of the original one, on the web and iPhone.

## 0.1.823 — 2026-11-08

- Analytics no longer shows a box for sales missing data; find them in Sales records instead.

## 0.1.822 — 2026-11-08

- When a marketplace is busy listing another item, List, Update and Save draft now wait their turn and start on their own, instead of showing "Another action is running". The marketplace shows "Waiting for …" with a Cancel button.
- A new activity button at the top of the window shows marketplace work across all your items: what's running, what's waiting and anything that didn't start.

## 0.1.821 — 2026-11-08

- When the server restarts mid-read, the message now points to the Read measurements button by its current name.

## 0.1.820 — 2026-11-08

- A relisted item that sold more than once keeps its earlier sale. When a marketplace order arrives, Anteroom now replaces only the Vendoo or Mark as sold record from within a week of it, instead of the nearest one no matter how old.

## 0.1.819 — 2026-11-08

- Keep the web app from freezing and showing "Cloud data is temporarily unavailable" when Chrome is slow to answer.

## 0.1.818 — 2026-11-08

- Open Suggestions from the sidebar to review older listings worth relisting, see why they are recommended, and return to your search and place after reviewing a listing.

## 0.1.817 — 2026-11-08

- Show skipped automatic offer attempts by listing in Activity, with Depop’s sanitized response and distinct explanations for refused previews and missing recipients instead of assuming there are no eligible likers.
- Retry interrupted downloads of pinned build and security-check tools without bypassing their checksums or any tests.

## 0.1.816 — 2026-11-08

- Make the Anteroom logo at the top of the sidebar larger.

## 0.1.815 — 2026-11-08

- Order the By marketplace list in Analytics by whatever the chart shows, items sold or revenue.

## 0.1.814 — 2026-11-08

- The marketplace list beside a listing's form no longer slides around when dragged on an iPad.

## 0.1.813 — 2026-11-08

- Mercari's Shipping label list loads again when the listing answered the shoebox question with "Yes".
- Depop's Age is always filled in: Modern unless the listing names a decade.
- On iPad and iPhone, press and hold a photo, then drag it to reorder; the photo viewer can also move a photo or leave it off a marketplace.

## 0.1.812 — 2026-11-08

- The Anteroom icon now shows on the browser tab for myanteroom.com.

## 0.1.811 — 2026-11-08

- Listing rows in the sidebar show the asking price and how many units are on hand.
- eBay, Etsy and Depop logos in listing rows are now large enough to read.

## 0.1.810 — 2026-11-08

- Let iPads and other touch screens delete, rename and copy a listing from the sidebar with the ⋯ button.

## 0.1.809 — 2026-11-08

- Read from photos in bulk upload reads every item at once instead of two at a time, so a box of items finishes in minutes instead of half an hour.
- A photo reading cut off by an app update or restart is tried once more instead of showing "Reading failed: 500".
- Each item's note now names the AI model that read its yardstick photos, so you can tell when a different photo model would read them better.

## 0.1.808 — 2026-11-08

- Let DeepSeek and other OpenRouter listing models search repeatedly for sold comparisons during listing generation.

## 0.1.807 — 2026-11-08

- On the web, listing photos you've already seen appear right away when you scroll your inventory, even after reloading the page or after an Anteroom update.

## 0.1.806 — 2026-11-08

- Anteroom now shows a Beta tag next to its name.

## 0.1.805 — 2026-11-08

- Marketplace refusals now explain the problem in plain words, like "Etsy needs to know who made this item", with the marketplace's own reply tucked under Details.
- Ask chat appears on a refusal only when chat can fix it by changing the listing, and it now works while chat is busy by joining the queue. It is on iPhone too.
- Anteroom now warns before you list on Etsy when Who made it? or When was it made? is empty, and reads every way those answers are saved.
- Chat names fields the way the form labels them and no longer answers in codes or field keys.

## 0.1.804 — 2026-11-08

- The Anteroom logo has new sunset colors, from violet to amber, on the sidebar, browser tab, Mac app, iPhone app and Chrome extension.
- The logo's arches now fade softly at the bottom instead of ending in a hard line.

## 0.1.803 — 2026-11-08

- Listing generation no longer stops with "HTTP 500" when Anteroom restarts for an update mid-generation; it keeps reconnecting until the draft finishes.

## 0.1.802 — 2026-11-08

- Etsy's eligibility note now shows once instead of twice with different wording.

## 0.1.801 — 2026-11-08

- **Read from photos** is now called **Read measurements** in bulk upload, Regenerate review and the iPhone app.
- A single listing can read its measurements too: press **Read measurements** under Measurements to see what the yardstick in its photos reads, then **Fill in** to add those to the blank fields. Nothing is saved until you do. This works on the Mac and on myanteroom.com.

## 0.1.800 — 2026-11-08

- Analytics, Sales records and units sold count a sale once when it was kept from Vendoo and the marketplace's own order for it also arrived, and when an eBay order line was saved twice.

## 0.1.799 — 2026-11-08

- Etsy and eBay sales no longer appear twice when an old Vendoo import or your Mark as sold of the same sale exists. The marketplace's record is kept, with your cost of goods and any amounts you typed, and existing duplicates are removed when you update.

## 0.1.798 — 2026-11-08

- When Anteroom is briefly unavailable, such as during an update, screens on the web and iPhone keep loading and catch up once it's back instead of asking you to tap Try again.
- On iPhone, a screen that couldn't load tries again by itself when you come back to the app.

## 0.1.797 — 2026-11-08

- Regenerate on the web now rewrites listings that are already live on marketplaces, instead of failing with "Only an unsent draft can be removed from this workspace". Their marketplace links are kept.

## 0.1.796 — 2026-11-08

- The iPhone app now runs on iPad too: the tabs open as a sidebar, and Inventory keeps your listings beside the one you're editing.
- Unsaved edits now stay when you open another listing or switch tabs, and come back when you return to that listing.

## 0.1.795 — 2026-11-08

- Keep the web app and iPhone app answering while Anteroom updates, instead of showing errors for up to a few minutes.

## 0.1.794 — 2026-11-08

- Recording a sale on an item that has already sold is refused, so the same sale can no longer be saved twice.
- Sales you recorded yourself can now be deleted from Sales records.

## 0.1.793 — 2026-11-08

- The Anteroom logo now shows at the top of the sidebar.
- The Anteroom logo now shows on the browser tab at myanteroom.com.

## 0.1.792 — 2026-11-08

- Sales records no longer lists a sold item a second or third time when clearing its other marketplace listings reported them as sold, so its count matches Analytics.

## 0.1.791 — 2026-11-08

- Make listing rows in the sidebar larger, with bigger photos and text, and keep every row the same height.

## 0.1.790 — 2026-11-08

- Bulk Regenerate's review window on the web now shows each listing's photos, including the enlarged view.
- The review window now fills in each listing's current SKU, cost of goods, labels and measurements instead of starting blank.
- Photos in eBay variations now show on the web.

## 0.1.789 — 2026-11-08

- Selecting listings on iPhone responds right away instead of lagging behind each tap, even with a large inventory.

## 0.1.788 — 2026-11-08

- Read from photos works again on myanteroom.com: the web app now ships the measuring tool instead of saying the measure-this skill is missing. Box Scout's sourcing refresh gets its files there too.

## 0.1.787 — 2026-11-08

- Show only icons in the iPhone app's tab bar.

## 0.1.786 — 2026-11-08

- The iPhone Assistant answers again instead of failing with "Something went wrong (500)".

## 0.1.785 — 2026-11-08

- Connecting eBay or Etsy now finishes back in the Anteroom that started it, so a sign-in link someone else sends you can't hand them your account. Update Anteroom to connect eBay or Etsy.

## 0.1.784 — 2026-11-08

- Box videos from store pages are only opened as MP4, MOV or WebM files, so a crafted video can't make the Mac reach other addresses.

## 0.1.783 — 2026-11-07

- Listings and pages no longer go blank or freeze while Anteroom waits on Chrome, eBay, Etsy or the AI.
- Sending offers, promotions, automations, updates and photo uploads no longer tie up the app while they wait.

## 0.1.782 — 2026-11-07

- The Mac app's sandbox mode no longer writes to your real log file or reads your Keychain.

## 0.1.781 — 2026-11-07

- The database check no longer reports a false problem with a database from an earlier version: it now lists the updates Anteroom applies on its next start and only flags gaps those updates do not cover.

## 0.1.780 — 2026-11-07

- The backup taken just before a database upgrade is no longer cleared out by newer backups from the same day, so going back to an earlier version restores your data from right before the upgrade.

## 0.1.779 — 2026-11-07

- A listing no longer stays stuck on Generating when the AI stops answering: after 5 quiet minutes Anteroom stops waiting, names the AI and the step that stalled, and the listing is ready to retry.
- Chat and the business assistant end the same way when the AI goes quiet, instead of spinning until a restart.
- A Keychain prompt nobody answers, or a Claude process that stops responding, no longer holds up Anteroom.

## 0.1.778 — 2026-11-07

- Bulk listing on iPhone: choose photos for many items at once, group each item's photos, set the box, cost and labels every draft shares, and each item's SKU and measurements (typed or read from yardstick photos). Arrange and turn photos before creating, then create the drafts or create and generate them, the same as on desktop.

## 0.1.777 — 2026-11-07

- Poshmark's Size now shows the size List will send: a tag such as Large (12/14) or Waist 32 lands on Poshmark's own spelling, a 3XL tee lands in Big & Tall, and a kids' size lands in the boys' or girls' group the listing names.

## 0.1.776 — 2026-11-07

- Buttons, switches and charts use plain black and white instead of bright blue, on the web and iPhone.
- Listing status shows as a small colored dot beside the word, so the inventory list is calmer.
- The assistant's example questions are a simple list instead of floating bubbles.

## 0.1.775 — 2026-11-07

- On iPhone, New listing opens a draft right away. You no longer type a title first; the AI writes it.

## 0.1.774 — 2026-11-07

- On iPhone, the chat composer and tab bar use the system glass look, and the tab bar shrinks while you scroll.

## 0.1.773 — 2026-11-07

- Add photos from the Files app on iPhone, next to Camera and Library.

## 0.1.772 — 2026-11-07

- On a phone, the listing editor now matches the iPhone app: the form uses the full screen width, and you switch between General and each marketplace from a picker at the top instead of a sidebar.

## 0.1.771 — 2026-11-07

- Filter your inventory to sold listings that are missing sale details, such as fees, the sale price or the sale date, from the Filters menu.

## 0.1.770 — 2026-11-07

- The iPhone's inventory Sort menu now has the same choices as the web app: Stalest, Freshest and Date Sold (Newest), which opens the Sold tab.

## 0.1.769 — 2026-11-07

- Listings on the web open again instead of showing "Operational fields cannot be supplied".

## 0.1.768 — 2026-11-07

- Offers to likers and sharing no longer log "connect Chrome first" while Chrome is just reconnecting, such as right after an update. A scheduled round waits up to 10 minutes for Chrome instead of being used up; if Chrome stays disconnected longer, Activity still says so.

## 0.1.767 — 2026-11-07

- The Listings section of an offers or sharing automation loads quickly instead of spinning when you have hundreds of items.

## 0.1.766 — 2026-11-07

- myanteroom.com now tells you when Chrome is running an older Anteroom Bridge than the site, so fixes such as Depop offers on marked-down items reach your Chrome instead of failing quietly.

## 0.1.765 — 2026-11-07

- Chrome now runs a listing, update, delist, share or offer from the web only when Anteroom's server signed that exact action, so nothing else on the page can trigger one.
- Chrome asks you to approve your Anteroom account again every 30 days.

## 0.1.764 — 2026-11-07

- A screen that fails to load now shows a Reload button instead of a blank window, and Anteroom reloads itself once when an update replaced its files.
- Text you typed in a listing field is saved when you close or switch the listing, hide the app or reload, and Anteroom asks before leaving while an edit is still saving. Automatic update reloads wait until your edits are saved.
- Typing in the inventory search no longer slows down the open listing and its chat.
- Anteroom checks for changes less often while it is in the background or receiving live updates, and refreshes the inventory less often while a send is running.
- Bulk Regenerate and bulk price changes read a few listings at a time instead of all at once.
- Stopping a generation no longer puts an old chat message back in the message box, and cancelling discovery stops the request right away.
- When Chrome fails partway through a marketplace action, Anteroom no longer says nothing reached the marketplace.

## 0.1.763 — 2026-11-07

- eBay and Etsy sales now fill in their own amounts: eBay records the sale price, shipping the buyer paid, eBay's fees, refunds and eBay shipping labels; Etsy records the sale price, shipping the buyer paid and refunds. Older sales without amounts are filled in a few at a time.
- Amounts you entered yourself are never replaced, and your cost of goods is kept.

## 0.1.762 — 2026-11-07

- Keep a marketplace action running when another server checks on it, and let Cancel reach it from any server.

## 0.1.761 — 2026-11-07

- Listings on the web open again instead of showing "This listing didn't load" when they have blank fields or are sold out.

## 0.1.760 — 2026-11-07

- The Mac app and the web app now install the exact, verified package versions that were tested, so each update ships what was checked.

## 0.1.759 — 2026-11-07

- On myanteroom.com, Inventory's Date Sold (Newest) now puts your newest sales first, in the same order as Analytics.

## 0.1.758 — 2026-11-07

- Listing links in Assistant answers open the listing again, instead of a blank Inventory page in a new tab.

## 0.1.757 — 2026-11-07

- Keep the hosted app from switching off the check that catches database connections held while waiting on Chrome.

## 0.1.756 — 2026-11-07

- Listing, delisting, checking results and importing listings no longer tie up the cloud database while Chrome, eBay or Etsy answers, so other pages keep loading during those actions.

## 0.1.755 — 2026-11-07

- On the web, one seller's slow image upload no longer holds up everyone else's chat messages.
- Sending a chat image no longer locks the draft while the image is being stored.
- Very rapid repeated generate or chat requests now get a short "try again" instead of piling up, without limiting normal use.
- Tighten private server-to-server access and add request logs that never include links, sign-in codes or message contents.
- Database updates during a deploy now give up quickly instead of stalling the app, and a deploy checks the database is on the expected version.

## 0.1.754 — 2026-11-07

- Delete your Anteroom account from the web app's account menu or the iPhone's Settings. Your listings, photos, records, settings and stored sign-ins are removed; listings that are live on marketplaces stay there.

## 0.1.753 — 2026-11-06

- Add a landing page at myanteroom.com for visitors who are not signed in, showing how one listing fills eBay, Poshmark, Mercari, Depop and Etsy.

## 0.1.752 — 2026-11-06

- The inventory table on the web and the iPhone badges now show where imported listings are live, sold or delisted, instead of "Not listed" everywhere.

## 0.1.751 — 2026-11-06

- Keep the web app's listings loading while sharing and offer automations wait on Chrome. Those waits no longer tie up the database connections your pages need.

## 0.1.750 — 2026-11-06

- When a listing can't load, the editor now says so and offers Retry instead of showing empty labels, notes, measurements and photos. On iPhone, a listing that didn't load can no longer be saved over with blank fields.

## 0.1.749 — 2026-11-06

- "Needs N fields" on the marketplace tabs, in List everywhere and in the inventory now also counts required fields you haven't filled yet, before you list anything, not only the fields a marketplace rejected. Hover the count, or open List everywhere on the iPhone, to see which fields.

## 0.1.748 — 2026-11-06

- The Inventory table shows each listing's price on every marketplace it is live on, beside its status. A price that differs from the item price stands out, and a dash means Anteroom doesn't know that marketplace's price yet.
- The iPhone inventory list shows the same per-marketplace prices on its marketplace badges.

## 0.1.747 — 2026-11-06

- Send Depop offers to likers on marked-down items: the offer's discount now comes off the sale price buyers see, so Depop no longer turns them down.

## 0.1.746 — 2026-11-06

- Set up, edit and turn on eBay offers, Poshmark sharing and offers to likers from the iPhone, with the same settings and checks as the web.
- On the web, Connect eBay in eBay offers now opens eBay's sign-in page.

## 0.1.745 — 2026-11-06

- Link the eBay and Etsy listings you already have to their Anteroom items, and link every suggested match on an import page at once, so the inventory table shows where each item is live.

## 0.1.744 — 2026-11-06

- The Sold tab's Date Sold order now matches the sales in Analytics. Clearing an item's other marketplaces after it sold no longer moves it to the top.

## 0.1.743 — 2026-11-06

- Listings in the sidebar and suggestions are now links. Cmd-click (Ctrl-click on Windows) opens one in a new tab, and right-clicking offers "Open in new tab". A plain click still opens it in place.

## 0.1.742 — 2026-11-06

- The listing's ⋯ menu now sits beside Regenerate, so the actions at the bottom of the marketplace list end flush with the bottom.

## 0.1.741 — 2026-11-06

- Sorting by Date Sold (Newest) opens the Sold tab and lists every sale newest first.

## 0.1.740 — 2026-11-05

- List an item again on a marketplace you delisted it from, on the web and the iPhone app.

## 0.1.739 — 2026-11-05

- Analytics now opens on how you're doing: revenue, profit, items sold, average days to sell and sell-through for the period, each compared with the period before.
- See items sold or revenue per week, and sales by marketplace, above your sales records.
- Search, period, marketplace, show and sort now sit in one toolbar, and the period and marketplace also set the figures and charts.
- Figures that can't be worked out from what you recorded say "Not enough data" instead of showing zero.
- The iPhone app shows the same figures and weekly chart on Sales records.

## 0.1.738 — 2026-11-05

- See your whole inventory as a table: one row per listing and one column per marketplace, showing whether it is listed, a draft, sold, failed or needs fields fixed, with a link to the live listing. Click a cell to open that marketplace's form.
- Each listing now appears once in the sidebar; its suggestion ("Ready to generate", "Needs review") shows on its own row.
- On iPhone, each inventory row shows its status on every marketplace, and suggestions show on the listing's own row.

## 0.1.737 — 2026-11-05

- When the window is wide enough, the listing chat is its own column beside the form, and you can drag its edge to resize it. On narrower windows it floats in the corner, where you can make it larger or minimize it. Anteroom remembers your choice.
- Every marketplace tab now shows a check when the listing is ready for that marketplace, or how many required fields it still needs.
- Listing photos are larger in the editor, on the web and on iPhone.
- List everywhere now opens a picker: each marketplace shows whether it is ready, needs fields, is listed or sold. Pick the ones you want or use Select all ready, then press List. Nothing is picked for you.
- On iPhone, the form picker shows each marketplace's readiness, and List everywhere is in the listing's actions menu with the same picker.

## 0.1.736 — 2026-11-05

- Automations is now one list: scheduled price drops, relists and regenerates, eBay offers, Poshmark sharing and offers to likers each get a row with their type, when they run, last and next run, an on/off switch and a menu.
- New automation asks which kind first, then shows that kind's form in the same side panel; Edit opens the same panel filled in.
- eBay offers is a row instead of a block of settings, with Connect eBay right on the row when eBay isn't connected.
- Each kind's explanation is down to one line.
- Sharing and offers to likers still save off, turn on only when you switch them on, and turn off again after any edit. Every listing, relist or delist still waits for your approval per item and marketplace.
- The iPhone app shows the same single list, including eBay offers, sharing and offers to likers with their on/off state, and New asks which kind first.

## 0.1.735 — 2026-11-05

- Starting a listing from the web no longer freezes Anteroom while it copies the photos, and the copies are made several at a time. Chrome also gets longer to finish a listing step before Anteroom stops waiting, so a slow Depop or Poshmark upload is no longer cancelled partway.

## 0.1.734 — 2026-11-05

- The page buttons at the bottom of the sidebar now show their names when the sidebar is wide enough, and a tooltip names each one when it is narrow.
- Sourcing, Settings and Automations now share one readable page width; Marketplaces and Analytics use a wider one for their tables and calendars.
- Shorter help text on Sourcing, Marketplaces, the sale calendar and Settings, on the web and on iPhone.

## 0.1.733 — 2026-11-05

- Fixed a background error when a draft was deleted while Anteroom was checking for new likes.

## 0.1.732 — 2026-11-05

- Listing on Poshmark, Mercari and Depop from the web now reaches Chrome. Before, the listing sent to Chrome carried every marketplace's saved form, which made it too large for the Bridge, so Chrome never started and Anteroom waited until it gave up. Checking whether Chrome finished a listing now works from the web too, and a command Chrome refuses fails right away instead of hanging.

## 0.1.731 — 2026-11-05

- Listing on several marketplaces at once from the web no longer hangs on "Waiting for Chrome to confirm": Chrome now runs each marketplace's action side by side instead of one after another.

## 0.1.730 — 2026-11-05

- Sellwild and Vinted are gone from Anteroom: no tabs, settings, List/Update/Delist, import, or sales checks for either. Existing listings stay in your inventory; only eBay, Etsy, Poshmark, Mercari and Depop remain as direct marketplaces.

## 0.1.729 — 2026-11-05

- Listing from the web no longer breaks when several marketplaces run at once: a listing waiting on Chrome no longer holds a database connection, which caused "Request failed: 500". Cancel now stops a listing that is waiting on Chrome right away, Chrome stays connected while the Anteroom tab is in the background, and the chat button shows "Poshmark: Listing…" instead of an internal step name.

## 0.1.728 — 2026-11-05

- While the Mac app shows your account, this Mac's own listings stop checking sales, delisting after a sale, and running price drops, promotions, eBay offers and sourcing on their own, so nothing happens twice. Switching back to This Mac's Listings turns them on again.

## 0.1.727 — 2026-11-04

- Choose Use Vendoo in Settings to send private drafts for review in Vendoo. Turning it off restores direct marketplace actions; the two workflows never run together.

## 0.1.726 — 2026-11-04

- Etsy order recovery and the automatic Etsy order check now record paid, completed, cancelled and refunded Etsy orders. Before, every Etsy order was skipped, so missing Etsy sales never came back.

## 0.1.725 — 2026-11-04

- Etsy sales now appear in Anteroom even when Etsy's sale notification is missed: Anteroom checks your last 7 days of Etsy orders every few minutes, the same way it already does for eBay.

## 0.1.724 — 2026-11-04

- Manual General edits now carry through to marketplace forms without regeneration. Native-form saves keep the reconciled values instead of restoring stale generated copies, while deliberate marketplace edits remain independent. Hosted saves apply the same seller-edit rules.

## 0.1.723 — 2026-11-04

- Listing field checks are advisory. Sellers can confirm List despite missing fields, stale category or size choices, or eligibility warnings. Anteroom submits the attempt and shows the marketplace's rejection so sellers can edit and retry.
- Duplicate listing protection, seller ownership, approved photos, and checks for an uncertain previous publication remain enforced.

## 0.1.722 — 2026-11-04

- Retry once when OpenRouter returns thinking without an answer during photo analysis or marketplace field filling.

## 0.1.721 — 2026-11-04

- Draft generation reuses freshly loaded marketplace choices while filling fields, avoiding repeated form requests.

## 0.1.720 — 2026-11-03

- Sales, marketplace-listing, and copy-preview/result reads release their database connections before sending the response or refreshing account data in the background.

## 0.1.719 — 2026-11-03

- Hosted catalog indexing runs in a lower-priority process so tokenization does not share the API's Python interpreter. Completed indexes remain private to the seller and are published only after the build succeeds.

## 0.1.718 — 2026-11-03

- Marketplace validation reuses one photo read across all marketplaces and avoids copying large listing snapshots twice before preparing a form.

## 0.1.717 — 2026-11-03

- Inventory refreshes reuse the status calculations already needed for sale summaries, reducing repeated database reads and note parsing.

## 0.1.716 — 2026-11-03

- Correcting a Poshmark size or switching size systems now saves the selected size-group ID, so a displayed group name cannot keep a valid corrected size blocked by validation.
- The sizing-system buttons follow the same editing lock as the size controls.
- Typing a custom size no longer resets when listing activity refreshes.

## 0.1.715 — 2026-11-03

- Notes and measurements typed while a listing loads stay visible and save correctly. Moving to another draft lets the pending save finish, and retrying keeps your edits and the listing's other saved details.

## 0.1.714 — 2026-11-03

- Open tabs share inventory and suggestion results until your account data changes, so refreshing the same lists does not repeatedly rebuild them while you work on other drafts.

## 0.1.713 — 2026-11-03

- Opening and editing several listings shares the initial screen reads and loads marketplace forms when you use their tabs, instead of repeatedly loading every form in the background.
- Editor, catalog and marketplace responses return their database connections before sending data, leaving connections available for other listings and sellers.

## 0.1.712 — 2026-11-03

- Inventory releases its database connection before calculating sale totals and missing sale details, keeping draft generation and other screens responsive during refreshes.

## 0.1.711 — 2026-11-03

- Marketplace form refreshes during listing generation no longer keep a cloud database connection open while waiting on eBay or Chrome

## 0.1.710 — 2026-11-03

- A marketplace you turn off under Settings → Where you list no longer shows on your listings, Vinted included, on the Mac, web and iPhone.

## 0.1.709 — 2026-11-03

- Picking the same answer on the eBay form as in General (like Department) now counts as your answer, so List no longer asks you to check it against the photos.

## 0.1.708 — 2026-11-03

- Inventory, suggestions and sales totals read small saved fields without repeatedly unpacking every marketplace form, leaving the database available for draft generation and edits.

## 0.1.707 — 2026-11-03

- Your inventory list no longer keeps a cloud database connection open while the app sends the full list

## 0.1.706 — 2026-11-03

- Live updates finish the current screen read before refreshing newer changes, so simultaneous drafts do not repeatedly restart the same inventory requests.

## 0.1.705 — 2026-11-03

- Release database connections before ranking inventory suggestions so other drafts can keep loading while ranking runs.
- Use the approved performance CPU for the hosted app while retaining 2 GB of memory.

## 0.1.704 — 2026-11-03

- Recorded the 0.1.702 hosted deploy measurements and left the database password unchanged

## 0.1.703 — 2026-11-03

- Open every marketplace form (eBay, Poshmark, Mercari, Depop and Sellwild) much faster on the web: a form now checks your saved details with a single database read instead of about sixty.
- Mercari, Depop and Poshmark forms no longer download their full brand and category lists for every listing. Each list downloads once and is reused.
- The eBay form loads its category rules, policies and item locations at the same time instead of one after another.
- Marketplace forms now start loading in the background as soon as a listing opens on the web, and when you point at a marketplace tab.
- On the Mac, loading a form no longer holds up the rest of the app.
- Listing thumbnails load faster on the web, stay cached in your browser, and retry on their own when a download fails, instead of staying blank.
- Vinted's categories now load once and are reused for every listing, and start loading when you point at the Vinted tab.
- The Vinted, Etsy and General tabs read only the listing's newest version instead of every saved version.
- After the first open, your eBay policies and locations, Sellwild address/discounts/package, and Vinted categories open from a saved copy right away and refresh quietly in the background.

## 0.1.702 — 2026-11-03

- Listing generation releases its database connection while ChatGPT on your Mac is working

## 0.1.701 — 2026-11-03

- Anteroom Bridge 0.2.46 can read your Poshmark, Mercari, Depop, Sellwild and Vinted listings in Chrome for importing into your account on the web.
- Run your approved sharing and offer rules from connected Chrome on the web, with the same minimums, limits and protection against sending twice.
- Private chat checks that a draft belongs to your account before reading an image upload, without keeping a database connection open while you upload or wait for an answer.
- Check Chrome marketplace sales on the web while your browser is connected, with separate settings and check schedules for each seller.
- Import listings from your connected Chrome marketplaces on the web, choose which shops detect sales, and manage sharing and offer rules on desktop or phone.
- Generation and assistant progress no longer hold a cloud database connection open the whole time they wait
- Mac and Chrome connection checks no longer talk to the database on the web request loop

## 0.1.700 — 2026-11-03

- Sale records now ask for the same amounts as Mark as sold, with the same names, and use the item's Cost of Goods, so a sale entered on the form no longer shows missing refunds or item cost.

## 0.1.699 — 2026-11-03

- Sort sold items by their latest sale, including sales Anteroom recorded from the marketplaces, so a new eBay sale shows at the top of Sold.
- Show the marketplace where an item sold in its own blue color on the listing form.

## 0.1.698 — 2026-11-03

- Pick the General category from a dropdown: click through the levels or search, instead of typing the path.
- The General form now reads in order: Item (category, department, brand), Listing, Condition & details, Pricing, Shipping, then Inventory.
- SKU, Cost and Package dimensions appear once on the General tab instead of twice. The Box picker sits under Notes & Labels and shows the cost a blank Cost uses.
- On iPhone, the General form uses the same order and category picker, and SKU, Cost and Package dimensions appear once.

## 0.1.697 — 2026-11-03

- Generating a listing no longer refreshes every open listing each time the draft renews its lease. Saved changes, completion, failure and cancellation still update other devices.
- The website reuses its database connection instead of opening a new one for every read.
- A Mac or Chrome command stays on the server that computer is connected to, so another server can be added later without mixing accounts.

## 0.1.696 — 2026-11-03

- Fill in the eBay, Poshmark, Mercari, Depop and Sellwild forms yourself without generating a listing first.

## 0.1.695 — 2026-11-03

- Look up eBay notification orders through the same verified order reader as catch-up, preventing duplicate sales from differing notification IDs and preserving recorded amounts.
- Keep a connected Chrome tab present during long marketplace reads with a separate heartbeat, instead of reporting it disconnected while it is busy.

## 0.1.694 — 2026-11-03

- Count an eBay sale once when notifications and order recovery use different forms of its line ID, while keeping amounts you already entered.
- Move fully sold listings into the web app's Sold inventory when their sales arrive; keep partially sold stock Active.

## 0.1.693 — 2026-11-03

- Keep running web draft generations alive when slow database work blocks their execution loop.
- Speed up eBay offer status by loading inventory data in bulk instead of making extra database queries for every listing.

## 0.1.692 — 2026-11-03

- Remember approved Chrome accounts across tab closures, browser restarts and Bridge updates, reconnect automatically after temporary unavailability, and revoke approval when signing out or disconnecting.

## 0.1.691 — 2026-11-03

- Detect eBay and Etsy sale notifications on the web while the app is closed, and catch up recent eBay orders automatically.

## 0.1.690 — 2026-11-03

- Keep the Mac's AI connection responsive while slow web requests are running, and improve diagnostics for failed draft generation.

## 0.1.689 — 2026-11-03

- Fix website Chrome connections dropping the sales-history capability, preventing marketplace orders from reaching the shared account used by the website and iPhone.

## 0.1.688 — 2026-11-03

- Speed up web inventory, filters and sales checks by reading saved listing fields without repeatedly parsing large marketplace forms.
- Keep slow marketplace checks from interrupting draft generation or its lease renewal.

## 0.1.687 — 2026-11-03

- Fix a Chrome network-rule limit that prevented marketplace requests and sales reads across the Bridge.

## 0.1.686 — 2026-11-02

- Generate independent drafts concurrently across accounts and devices, including overlapping batches, without locking unrelated inventory work.
- Let the Mac ChatGPT worker handle concurrent model calls and make iPhone bulk regeneration concurrent.
- Set McMaster-Carr and NextMaster as ongoing responsiveness references for the web, Mac and iPhone apps, with explicit performance targets and load verification.

## 0.1.685 — 2026-11-02

- Your account now lives behind a profile button, with Connect Anteroom Extension and Sign out inside.

## 0.1.684 — 2026-11-02

- Show the Missing sale data badge on sold inventory in the web app, and clear it after you record the missing amounts.

## 0.1.683 — 2026-11-02

- Let concurrent website requests share Supabase database connections through transaction pooling, with session-dependent prepared statements disabled.

## 0.1.682 — 2026-11-02

- Retry temporary sales-history failures, refresh Mercari's session for each check, and explain marketplace sign-in, browser-check and rate-limit failures while keeping saved sales.

- Catch up recent eBay orders every five minutes while the workspace is open so missed sale notifications do not leave orders out of the ledger.

## 0.1.681 — 2026-11-02

- Remove the website's five-connection cap so concurrent draft requests can use the connections available from Supabase.

## 0.1.680 — 2026-11-02

- Remove Send to Vendoo and Grailed from Anteroom so listings use direct marketplace connections.
- The Chrome Bridge no longer runs on Vendoo or requests access to Vendoo and Grailed.

## 0.1.679 — 2026-11-02

- Analytics' missing sales data list now matches the Missing sale data filter in Sales records, including marketplace orders without amounts, and a sale drops off once you fill it in.
- Open sales records from that list to see every sale with missing data across all time.

## 0.1.678 — 2026-11-02

- Opening listing panels together no longer blocks web draft generation while they load your settings.

## 0.1.677 — 2026-11-02

- On the web, Sourcing now refreshes your buy list in the background every few hours, like the Mac app, without waiting for you to open the Sourcing page.

## 0.1.676 — 2026-11-02

- Generating a web draft no longer ties up the editor while photos, AI answers, or marketplace categories are loading.

## 0.1.675 — 2026-11-02

- The Mac app can now connect your ChatGPT sign-in to web draft generation.

## 0.1.674 — 2026-11-02

- Keep imported Vendoo sales in Sales records without rereading Vendoo's sale notes after the first archive.
- Read orders and available amounts from Depop, Poshmark, Mercari and Sellwild, preserving seller corrections and reporting orders whose amounts cannot be read.

## 0.1.673 — 2026-11-02

- Keep draft generation available while the photo catalog rebuilds, and release database connections between generation steps.
- Wait for all selected photos to finish uploading before enabling Generate listing.
- Stop requesting the desktop setup-guide endpoint when signed in on the web.
- Offer a reload when a web update arrives, so it does not reload an open draft automatically.
- Make Clear listing available from the web editor's More listing actions menu.
- Give running draft work time to finish during a web deployment before stopping the worker.
- Refresh generated listing fields in the web editor without rejecting internal category-search metadata.
- Use ChatGPT on a connected, signed-in Mac for web generation, with ChatGPT credentials kept on the Mac.

## 0.1.672 — 2026-11-02

- Remove Facebook Marketplace: no Facebook tab, Check on Facebook, sign-in row or sale checks. Past Facebook sales stay in Sales records and Analytics.

## 0.1.671 — 2026-11-02

- Assistant answers on the web keep their progress across a disconnected tab. If a server restart interrupts an answer, you can retry the saved question.

## 0.1.670 — 2026-11-02

- Open web listings with fewer separate requests for the form, photos and conversation.

## 0.1.669 — 2026-11-02

- Keep the app responsive while preparing large marketplace category menus and repairing generated listing details.
- Stop the hosted sandbox's private database when the sandbox closes, so repeated test runs keep working.

## 0.1.668 — 2026-11-02

- Open a listing on the web faster: pointing at it in the list starts loading its form and photos, and opening another listing no longer reloads your whole account.

## 0.1.667 — 2026-11-02

- Reduce database work when loading your jobs list, while keeping saved listing copies available for jobs.

## 0.1.666 — 2026-11-02

- Remove the Usage page from the sidebar, the phone menu and the iPhone app. Type /usage-limits in a chat to see how much of your plan is left.

## 0.1.665 — 2026-11-02

- Make sale amounts, fees, profit and dates easier to scan, with search, date presets, sorting and filters for missing data, reviews and losses.
- Keep sales totals and CSV exports in sync with the selected filters across every page.
- Simplify Inventory analytics periods, search and rank breakdowns together, and jump straight to inventory that needs attention.

## 0.1.664 — 2026-11-02

- On the web, Settings → Connections now asks you to update Anteroom Bridge when it is too old to check marketplace sign-in, instead of saying Chrome is not connected.

## 0.1.663 — 2026-11-02

- On the web, starting an eBay or Etsy sign-in, or loading their listing settings, no longer freezes Anteroom while the server is busy, and sign-in errors no longer blame the relay when the relay isn't the problem.

## 0.1.662 — 2026-11-02

- Behind the scenes, retired panels and unused interface helpers have been removed, and the unused-code check now runs without exceptions.

## 0.1.661 — 2026-11-02

- Show imported Vendoo sale amounts, fees and profit in Sales records and sales CSV exports, without counting matching marketplace orders twice.
- Flag sold items with a Missing sale data badge so I can see which amounts still need adding.
- Correct imported sale amounts and missing sale dates directly in Anteroom, without going back to Vendoo.

## 0.1.660 — 2026-11-02

- Behind the scenes, draft editing, listing repair, measurements and marketplace jobs have clearer type contracts so more mistakes are caught before an update ships.

## 0.1.659 — 2026-11-02

- Show a clear failed-read message instead of crashing when Chrome returns a blank Facebook listing error.

## 0.1.658 — 2026-11-02

- The job list loads faster by fetching only the details it displays and reading job progress together.

## 0.1.657 — 2026-11-02

- Behind the scenes, listing rules and save operations are separated from database queries, so more architectural mistakes are caught before an update ships.

## 0.1.656 — 2026-11-02

- Behind the scenes, unused backend helpers and old protocol definitions have been removed, and new unused code is now caught without a baseline of exceptions.

## 0.1.655 — 2026-11-02

- After a restart, a finished one-time task is marked completed or paused without crashing the scheduler or repeating its actions.

## 0.1.654 — 2026-11-02

- Listings, photos and marketplace forms on the web no longer stall for 30 seconds and fail with "Request failed: 500" while background work runs

## 0.1.653 — 2026-11-02

- On the web, Connect Chrome now says whether the Bridge is missing, wasn't approved, or is too old to list, and the note closes when you click away.

## 0.1.652 — 2026-11-02

- Facebook is in your account on the web, as in the Mac app: link an item that is already on Facebook, and check it on Facebook through Chrome. Update Anteroom Bridge to 0.2.45 to check Facebook listings.

## 0.1.651 — 2026-11-02

- Settings → Connections in your account now shows whether Chrome is signed in to Poshmark, Mercari, Depop, Sellwild, Vinted and Facebook, with Sign in for each, as the Mac app does. Update Anteroom Bridge to 0.2.44 to see them.

## 0.1.650 — 2026-11-02

- Sellwild is in your account on the web: its form, with your Sellwild address, discounts and package read through Chrome, and List, Update and Delist, each still asking you to confirm. Update Anteroom Bridge to 0.2.43 to load your Sellwild choices.

## 0.1.649 — 2026-11-02

- Vinted is in your account on the web: its tab, its own categories and brands read through Chrome, and List, Update and Delist, each still asking you to confirm. Update Anteroom Bridge to 0.2.42 to load Vinted's choices.

## 0.1.648 — 2026-11-02

- Prevent a new release on main from incorrectly blocking another pull request's changelog check.

## 0.1.647 — 2026-11-02

- Listing, updating, saving drafts and delisting on Poshmark, Mercari and Depop from your account now reach Chrome, instead of waiting until they time out.

## 0.1.646 — 2026-11-02

- An earlier Anteroom Bridge in Chrome keeps listing, updating and delisting until a change actually needs the newer one, so you no longer have to update Chrome after every Anteroom update.

## 0.1.645 — 2026-11-01

- Load listing photos faster on the web and iPhone, and stop them reloading when you scroll back.

## 0.1.644 — 2026-11-01

- The web app no longer stalls with "Request failed: 500" when a listing with many photos opens

## 0.1.643 — 2026-11-01

- On the web, Settings → Connections now opens your marketplace accounts, so you can connect eBay and Etsy there. It used to show the AI provider settings instead.

## 0.1.642 — 2026-11-01

- Opening one marketplace tab after another on the web no longer stalls the app, or signing in, for half a minute.

## 0.1.641 — 2026-11-01

- eBay draft repair no longer repeats an optional-field value that already failed or sends duplicate repairs for the same field.

## 0.1.640 — 2026-11-01

- Sourcing now works on the web: your budget, ZIP and other settings, and the boxes worth buying, are kept with your account.

## 0.1.639 — 2026-11-01

- List, update and delist on Poshmark, Mercari and Depop from the web app, through Chrome on your computer with Anteroom Bridge 0.2.40. Each one still asks you to confirm first.

## 0.1.638 — 2026-11-01

- Prepare the web app to send your approved Poshmark, Mercari, Depop, Sellwild and Vinted actions to Chrome on your computer.

## 0.1.637 — 2026-11-01

- The Etsy tab now works on the web, and you can list, update and delist on Etsy from there. Each one still asks you to confirm first.

## 0.1.636 — 2026-11-01

- List, update and delist on eBay from the web app. Each one still asks you to confirm first.

## 0.1.635 — 2026-11-01

- Light mode is easier to read: sidebar labels and icons are darker, hovering a sidebar row shows clearly, and warnings, errors and success messages use darker colors that stand out on white.

## 0.1.634 — 2026-11-01

- Behind the scenes: the design rules now say when a phone-style picker is allowed, so long marketplace option lists keep your phone's own picker.

## 0.1.633 — 2026-11-01

- Moving your Mac into your account copies photos faster: they shrink to web size first and upload a few at a time. A photo that can't be read is left out and listed in the summary, instead of stopping the move.

## 0.1.632 — 2026-11-01

- Moving your Mac into your account no longer makes your other devices reload over and over. They update once, when the move finishes.

## 0.1.631 — 2026-11-01

- Your account now takes photos up to 50 megapixels, like full-size camera photos, so moving your Mac no longer stops at one. Large photos also upload faster.

## 0.1.630 — 2026-11-01

- Keep stock counts working when an older saved listing has no date.
- Make internal checks stricter about missing listing details and account values.

## 0.1.629 — 2026-11-01

- The bulk marketplace and share or offer dialogs, the bulk upload box picker and the setup guide's provider picker now use Anteroom's own menus, radio buttons and checkboxes, so they look and work like the rest of the app.

## 0.1.628 — 2026-11-01

- Menus, checkboxes and choices in the eBay tools, marketplace imports, eBay offers and the sharing and offer rules now match the rest of the app.

## 0.1.627 — 2026-11-01

- Your account now lives at myanteroom.com, and sign-in emails come from signin@myanteroom.com. Sign in once more after updating.

## 0.1.626 — 2026-11-01

- The Mac app can move your listings into your account. Choose Sign in, enter your email and password, and Anteroom copies this Mac's listings, photos, history, settings and provider keys, so you see them on the web and iPhone too. This Mac keeps its own copy as a backup, and its automations pause so they run once, from your account. If a move stops, run it again to pick up where it left off. Reconnect eBay and Etsy in your account afterwards.

## 0.1.625 — 2026-11-01

- eBay offers now work on the web: preview and send offers to interested buyers, and turn on automatic offers, from the eBay Offers tab or Automations.

## 0.1.624 — 2026-11-01

- Changes you make on the web, the Mac app or your iPhone now show up on your other devices right away, without refreshing.

## 0.1.623 — 2026-11-01

- Behind the scenes: a new automatic check keeps Anteroom's look consistent, so new screens use the same colors, labels and controls as the rest of the app.

## 0.1.622 — 2026-11-01

- With the listing chat open on a wide window, the form now makes room for it instead of running underneath, so no field is hidden behind the chat.
- The Notes box no longer shows Anteroom's internal settings (such as a chosen category) as if they were your notes.

## 0.1.621 — 2026-11-01

- The web app now has the Marketplaces page: your eBay dashboard, inbox, orders, marketing, listings and research, your Etsy shop, orders and listings, imports from eBay and Etsy, and sale alerts.

## 0.1.620 — 2026-11-01

- A cleaner, more consistent look across Anteroom: every page uses the same tabs, headings and cards, marketplace colors appear only in their logos, missing figures no longer show in large type, Automations uses proper checkboxes and menus with real marketplace names, and drafts in the sidebar are no longer highlighted in orange.

## 0.1.619 — 2026-11-01

- Accounts now use an email and password. Create an account on the web, confirm your email, then sign in anywhere. Forgot your password? Reset it by email. If you used to sign in by email link, choose Forgot password once to set a password.
- The Mac app can open your account: choose Sign in, or Account › My Account in the menu bar, to see the same listings as on the web. Account › This Mac's Listings goes back. The app reopens on whichever you used last.

## 0.1.618 — 2026-11-01

- Keep listing-rule loading from freezing the app and make category searches use less memory.
- Keep hosted photo loads from blocking settings and other requests.

## 0.1.617 — 2026-11-01

- On the web, you can now connect your eBay and Etsy accounts in Settings → Connections, set eBay and Etsy listing defaults, and fill in the eBay tab with your own categories, policies and locations.

## 0.1.616 — 2026-10-31

- The web app now has the Assistant. Each account has its own conversations and answers, and attached images stay private to that conversation.

## 0.1.615 — 2026-10-31

- The web app now has the Automations page. Scheduled price drops and field edits run on the web, Regenerate runs as a normal draft, and anything that would list or delist waits for your approval.

## 0.1.614 — 2026-10-31

- On the web, listings now have the Mercari tab, with Mercari's own fields, categories and shipping choices.

## 0.1.613 — 2026-10-31

- The web app now has the Usage page. It shows each AI provider's limits for your account; Claude sign-in usage stays in the Mac app.

## 0.1.612 — 2026-10-31

- Keep draft preparation and sales suggestions safe when a saved version, sale price or weekday recommendation is missing.

## 0.1.611 — 2026-10-31

- Behind the scenes, Chrome connection and draft-send handling now live together in a service, making future fixes easier to check without changing how listings work.

## 0.1.610 — 2026-10-31

- Try the hosted web workspace and iPhone drafts safely on local sample accounts, with no cloud account or keys. Automatic tests now check the hosted workspace and the packaged Mac app before release.

## 0.1.609 — 2026-10-31

- Pants and jeans no longer get a Size or Size Type on Sellwild, or a Size Type on Vinted, since those forms have no such fields. Listings that already had one are cleaned up, so the "This field is not provided by the selected marketplace form" warning goes away.
- The Sellwild tab no longer shows a "Reload Sellwild choices" link. Your address, discounts and packages still load on their own after you sign in.

## 0.1.608 — 2026-10-31

- The Poshmark and Depop forms on the web can now be edited, including opening their category pickers. Web requests also stay within the database connection limit.

## 0.1.607 — 2026-10-31

- Improve checks that catch data-handling mistakes before an app update.

## 0.1.606 — 2026-10-31

- The eBay, Etsy, Poshmark, Depop and Mercari tabs now show only their own category. They no longer show the category Vendoo saved, which could be out of date after you changed the general category. Drafts you already have keep the category each tab showed.

## 0.1.605 — 2026-10-31

- The project now lives at github.com/btxbtwn/anteroom. Updates, release downloads and help links point there; old links keep working.

## 0.1.604 — 2026-10-31

- Behind the scenes: new automatic checks catch type mistakes, code that nothing uses any more, and code in the wrong layer before a change ships. Nothing changes in the app.

## 0.1.603 — 2026-10-31

- On the web, Edit fields can now change the shared, eBay and Depop categories of several listings at once, picked from Anteroom's category lists, and drafts generated on the web get the same category matching as the Mac app.

## 0.1.602 — 2026-10-31

- A marketplace that said it needs a field, like Vinted asking for a category, stops saying so once you or chat change that field. Press List to check it again.

## 0.1.601 — 2026-10-31

- New sandbox mode for trying changes safely: `./sandbox.sh` runs Anteroom on sample listings with a stand-in AI, never goes online, and refuses to list, delist or update anything on a marketplace.
- Two copies of Anteroom can run side by side: the web port now follows `VENDOO_STUDIO_WEB_PORT` as the API port follows `VENDOO_STUDIO_PORT`.

## 0.1.600 — 2026-10-31

- Changing the general category now sets each marketplace tab's category from that marketplace's own list. When a marketplace has no match, its old category is cleared so you pick one there, instead of it keeping the category from before.

## 0.1.599 — 2026-10-31

- On the web, Regenerate rewrites a listing from its photos and item details again, and you can select several listings and regenerate them together, with an optional price drop first. Clear works on the web too.

## 0.1.598 — 2026-10-31

- On the web, select listings and choose Delete to remove unsent drafts in one go. You review the list first, and anything already sent, still generating, or changed since you reviewed it is left alone.

## 0.1.597 — 2026-10-31

- Etsy's "What is it?" is answered from the Etsy category when it is missing, so List no longer stops on it.
- Etsy List works again when When made is filled on the Etsy tab. It used to say When made was missing.

## 0.1.596 — 2026-10-30

- If an update breaks something, Settings → About → Previous versions lets you go back to an earlier build. When that build used an older database layout, Anteroom restores your backup from that time and keeps a backup of your current data.

## 0.1.595 — 2026-10-31

- Finish saving Etsy drafts with category details instead of stopping before the photos with an incomplete-listing message.

## 0.1.594 — 2026-10-31

- Vinted errors now tell you which field to adjust and why, including titles rejected for too many capital letters.

## 0.1.593 — 2026-10-31

- Show the marketplace photo-limit warning once instead of repeating it around the photos.

## 0.1.592 — 2026-10-30

- The listing agent now sees which marketplace fields are required and rechecks remaining required answers before finishing. It still leaves unsupported facts blank for review.
- Changing another marketplace's price no longer adds optional Etsy answers, including on vintage items. Empty optional Etsy fields no longer block a draft.

## 0.1.591 — 2026-10-30

- Review and save field, tag and label changes across multiple items on the web, with stale-review and queued-work checks before each save.

## 0.1.590 — 2026-10-30

- Importing a Depop listing keeps its price again. Depop stopped including the price on a listing's details, so Anteroom now reads it from your Depop shop list.

## 0.1.589 — 2026-10-30

- Etsy maker and manufacture-date answers now survive chat saves when their field names are normalized.

## 0.1.588 — 2026-10-30

- The listing agent can use photo-supported custom answers when a marketplace field allows text, instead of leaving required fields blank because its suggestions do not fit.

## 0.1.587 — 2026-10-30

- eBay offers now clearly show when offers for all current and future listings are enabled, instead of keeping the blue Enable button. Changing the discount or minimum offers Save offer settings.

## 0.1.586 — 2026-10-30

- See your inventory Suggestions on the web, including items needing review and stale listings to mark down. Items with generation or chat still queued stay out of the feed.

## 0.1.585 — 2026-10-30

- An offer round no longer says "between None% and None% off" when a marketplace's offer limits leave no discount to send on a listing; it says so plainly.

## 0.1.584 — 2026-10-30

- Select multiple items on the web to make separate draft copies or review and save price markdowns, with checks for changed listings and work still in progress.

## 0.1.583 — 2026-10-30

- Change your web app theme and sidebar listing names in General settings, read what changed in each release, and reload the current web version from About.

## 0.1.582 — 2026-10-30

- Open Listings settings on the web to manage templates, labels, shipping defaults and formulas, and review or merge duplicate items in your own inventory.

## 0.1.581 — 2026-10-30

- Keep marketplace choices, package and shipping defaults, listing formulas and hidden-field choices in your web account, with working save and restore controls.

## 0.1.580 — 2026-10-30

- Keep marketplace answers when editing prices, clear old corrections with a draft reset, and make listing generation and required-field checks more reliable. Preserve the packaged libraries needed to analyze photos.

## 0.1.579 — 2026-10-30

- Edit Poshmark and Depop drafts in the web app with the same form fields, category choices and saved values as desktop, without opening Chrome just to load the form.

## 0.1.578 — 2026-10-30

- Attach images to listing chat in the web app. Images stay private, remain with the conversation after reload, and are removed when you delete the draft.

## 0.1.577 — 2026-10-30

- Offer and share rounds now say why a marketplace refused a listing, in its own words, instead of only "Mercari refused the request."

## 0.1.576 — 2026-10-30

- Depop offers now go to a listing with a single eligible liker. Those were skipped with "Depop's send-offer preview changed".

## 0.1.575 — 2026-10-30

- Depop offer rounds now say "Nobody who liked this Depop listing can get an offer right now" for listings without likes, or whose likers cannot get an offer, instead of "HTTP 400" or "Anteroom needs an update".

## 0.1.574 — 2026-10-30

- Show Generate and listing chat in the web editor when the hosted draft worker is running, and recognize your connected AI provider.

## 0.1.573 — 2026-10-30

- Connect your own AI API keys in the web app’s Providers settings, choose models and listing order, and keep credentials encrypted in your account.

## 0.1.572 — 2026-10-30

- Depop offers to likers send again. Depop stopped including the price on its listing details, so every listing was skipped with "Depop's listing price changed"; Anteroom now reads the price from Depop's own offer screen.
- Poshmark offers to likers no longer fail with "Invalid shipping discount" on listings that already have a shipping discount. With no extra discount chosen, the offer keeps the listing's own, as Poshmark's offer form does.

## 0.1.571 — 2026-10-30

- Crop, rotate and adjust your photos in the web editor, preview changes before saving, and reset to the original.

## 0.1.570 — 2026-10-30

- Continue bringing desktop tools into the web workspace, with private account settings, photos, reports, CSV exports and independent draft copies.
- Keep cloud AI keys encrypted and draft work separate for each seller, including work that continues after a browser disconnects.

## 0.1.569 — 2026-10-30

- Depop keeps the size that its own form spells differently, so a 36 waist is shown and sent as 36" instead of leaving the size blank.

## 0.1.568 — 2026-10-30

- Make Retry save recover your unsaved edits when a listing changes in the background, and tell you which field needs review if both copies changed it.

## 0.1.567 — 2026-10-30

- Remove repeated yellow “Check this answer” reminders from optional marketplace fields.

## 0.1.566 — 2026-10-30

- Ask chat about a field or name it in your message: only the fields the agent is editing are temporarily locked, with an “Agent editing” label. Other fields stay editable, and your unrelated corrections are preserved when chat saves.

## 0.1.565 — 2026-10-30

- Let the listing assistant search large marketplace dropdowns on demand when writing or refining a draft.

## 0.1.564 — 2026-10-30

- Keep eBay size, size type, and waist answers when field names are normalized, and stop restarting category filling for those spelling changes.
- Keep listing fields editable while the agent works, so you can make manual corrections without stopping chat.

## 0.1.563 — 2026-10-30

- Vinted and Sellwild stay signed in after you quit Anteroom: the next time a listing needs their categories or account choices, Anteroom reuses your saved sign-in and loads them without asking you to sign in again. Signing out on the marketplace's own page still signs Anteroom out.

## 0.1.562 — 2026-10-30

- Refilling marketplace fields keeps answers already verified from your photos or notes. An empty or broken AI reply no longer wipes existing answers, and unchanged forms no longer create extra saves.

## 0.1.561 — 2026-10-30

- Open cloud inventory reliably after the server wakes from sleep.

## 0.1.560 — 2026-10-30

- Editing a listing no longer repeatedly restarts category filling or clears filled answers just because a marketplace form is waiting to refresh.

## 0.1.559 — 2026-10-30

- Open your cloud inventory in the same Anteroom workspace as the desktop app, with listing fields, private photos, notes, and version history.

## 0.1.558 — 2026-10-30

- Fix Mercari offer checks failing with HTTP 400 on every listing by supplying the required item ID type.

## 0.1.557 — 2026-10-30

- Listing chat can read every enabled marketplace form's current fields and complete choices, including optional fields, categories, brands and dependent options. Repairs save to that marketplace's own fields and explain when a connection is needed to load choices.

## 0.1.556 — 2026-10-30

- Analytics counts a sold item's sale once per unit again. When an item sold on one marketplace and the seller cleared its other listings, each marketplace that then read sold was counted as another sale, so the month's total read higher than the sales made (79 vs 55). Only reports within the item's unit count now count; every real order and Vendoo sale still does.

## 0.1.555 — 2026-10-30

- Check recent Poshmark and Depop likes about every minute while Anteroom is running, so new likers can receive offers sooner. Keep price minimums and pause controls, and check all offer rules and eBay eligibility every 15 minutes. Turn existing Poshmark and Depop offer rules back on after reviewing the faster checks.

## 0.1.554 — 2026-10-30

- Explain which Chrome Bridge to load when using the local and web apps, and how to restore local marketplace actions after testing a standalone web Bridge.

## 0.1.553 — 2026-10-30

- Analytics counts each sale once. A listing marked sold on another marketplace after the item already sold was counted as a second sale, so the month's sold total read higher than the sales you made. Rows already recorded that way stop counting; the sales ledger keeps them. A sale Anteroom verifies from an import now keeps the date it sold instead of the day the check ran.

## 0.1.552 — 2026-10-30

- Preview a cloud draft with Poshmark’s live fields and choices through your connected Chrome browser, using the same form as the Mac app.

## 0.1.551 — 2026-10-29

- Depop styles saved through chat stay selected instead of being replaced by another automatic field fill.


## 0.1.550 — 2026-10-29

- I can remove Depop Age, Source, and Style chips and choose replacements. Cleared selections stay empty across marketplace forms instead of bringing back the old answer.

## 0.1.549 — 2026-10-30

- Analytics counts current inventory by item again. A sold item with more than one sale, or one with stock left and a sale already recorded, was counted more than once, so the sold total in "Current inventory" read higher than the Sold tab in Inventory.

## 0.1.548 — 2026-10-30

- Connect the web app to Anteroom Bridge in desktop Chrome, approve the browser connection, and disconnect it when you sign out.

## 0.1.547 — 2026-10-30

- Set one optional minimum price for Poshmark, Mercari, and Depop offers across current and future listings. Existing offer rules pause for review before sending without individual minimums.

## 0.1.546 — 2026-10-29

- Vinted and Sellwild now recognise when I finish signing in and reload my choices automatically, instead of keeping the sign-in prompt on screen.


## 0.1.545 — 2026-10-30

- Find your online drafts in Inventory, edit their General listing fields, and add private photos that stay with your draft when you reopen it.

## 0.1.544 — 2026-10-30

- Sign in on the web to create, save, and reopen private drafts with a title and notes. Changes made on another device are protected from accidental overwrites.

## 0.1.543 — 2026-10-30

- Opening an item reads its own live listings, so a sale shows while you look at it instead of waiting for that shop's next check. Anteroom detects sales on the marketplaces themselves and no longer counts Vendoo's sale records, so a claim from an import is checked live instead of believed. Every sale Anteroom finds is attached to the item it read, and that listing is then left alone: it cannot be delisted, updated or listed again, and Delist the other marketplaces still skips it. A sale also outranks an earlier failed send, which no longer hides it.

## 0.1.542 — 2026-10-29

- Send eBay offers across all current and future listings with one discount and an optional minimum price.

## 0.1.541 — 2026-10-30

- Protect cloud database setup information and verify its encrypted connection before online sync is enabled.

## 0.1.540 — 2026-10-29

- Open listings and switch marketplace forms faster, keep editing while changes save, and switch inventory filters without loading every thread on screen.

## 0.1.539 — 2026-10-29

- Manage eBay automatic offers from Automations alongside the other marketplaces.

## 0.1.538 — 2026-10-30

- Keep each seller’s photos, listing history, sales links, and automation records tied to their own account as we prepare online sync.

## 0.1.537 — 2026-10-30

- Make stalled-send recovery checks reliable by testing background database work with separate connections, as the app does.

## 0.1.536 — 2026-10-29

- Start loading listing photo thumbnails when you hover, focus, or touch a listing, so they can appear sooner when you open it.

## 0.1.535 — 2026-10-30

- Prepare separate seller accounts so saved categories, copy requests, and marketplace actions do not block another seller using the same identifiers.

## 0.1.534 — 2026-10-29

- Updates install again: downloading one no longer stops with "The update's code signature is damaged or does not match Anteroom's signing identity".

## 0.1.533 — 2026-10-29

- Give Anteroom more time to open while a large database is backed up during startup.

## 0.1.532 — 2026-10-29

- Regeneration keeps your saved choices, including deliberately cleared fields, and preserves marketplace field names while preparing the draft.
- Generation records model-call timing and reported token usage, with cost estimates clearly labelled. Repairs use provider-supported structured responses, and live quality checks save only isolated local drafts.

## 0.1.531 — 2026-10-29

- Prepare Sellwild listings with Chrome closed: sign in inside Anteroom to load your shipping address, discounts, and default package, then reload those choices after signing in.

## 0.1.530 — 2026-10-29

- Listing edits reject stale saves, and direct marketplace actions keep the exact photos you approved even if you change them later.
- Correcting an inventory quantity before a sale removes the mistaken stock count. Reducing a quantity after a partial sale keeps the established stock history safe.
- Marketplace forms follow their supplied row widths and disable editing consistently while saving or generating. Typed answers stay in the editor during refreshes.
- Merging duplicate items creates a new listing revision and preserves the earlier listing history.
- Anteroom rejects requests from untrusted websites, masks secrets in terminal errors, and checks that updates match the installed app's signing identity.
- Database upgrades stop safely if Anteroom cannot save a recovery backup first. Marketplace sign-in tokens expire automatically in the relay, and CI checks Python dependencies and relay failures.
- Vinted category and brand choices can use a private sign-in window in the Anteroom Mac app without opening Chrome.

## 0.1.529 — 2026-10-29

- Added protections that keep hosted seller accounts from reading or changing another seller’s listings and shop history. Access across devices is still being built.

## 0.1.528 — 2026-10-29

- A saved marketplace form stops asking you to reload its fields when nothing about the listing changed. An answer the listing left empty, a setting switched off, and an untouched dropdown were each being read as a change, which held back drafts on eBay, Mercari, Poshmark and Depop.
- An empty answer is reported once. A marketplace's own check and its form no longer both explain the same missing price, description or condition, and a policy taken from your account says so instead of reading as an empty required field.

## 0.1.527 — 2026-10-29

- Listings, chats and page buttons prepare their next screen as you hover, focus or touch them, so opening a saved conversation can show it immediately. Listing search and selection redraw fewer rows, and opening an item no longer reads all its saved revisions.

## 0.1.526 — 2026-10-29

- Marketplace forms stop flagging fields that are already answered. A row the listing filled under another spelling, or that eBay fills from the listing's own brand, size, colour and department, no longer shows an error, so eBay, Poshmark, Mercari and Sellwild drafts that were ready to list stop being held back.
- The start bid, the return policy and fields a marketplace form no longer has are no longer treated as blocking. They are shown as a note instead, like the other details the marketplace fills in when you list.

## 0.1.525 — 2026-10-29

- Listing repairs keep unrelated fields and your saved choices intact. Chat can recall relevant older item details, and generation follows the same canonical rules throughout.
- Generation reports when fields are still incomplete instead of counting an unfinished draft as ready.

## 0.1.524 — 2026-10-29

- Prepared existing drafts, photos, jobs, sales and shop history for seller accounts by recording their owner, while keeping your Mac’s data intact. Signing in and sharing listings across devices are still to come.

## 0.1.523 — 2026-10-29

- Anteroom loads less code at startup, keeps listing search responsive while filtering, and reads inventory cover photos more efficiently.

## 0.1.522 — 2026-10-29

- eBay forms open when the saved condition ID and the condition name mean the same thing, instead of getting stuck asking you to reload their fields.

## 0.1.521 — 2026-10-29

- Listing generation reads every uploaded photo, refreshes its analysis when photos change, and keeps newer seller edits safe while background fields finish.

## 0.1.520 — 2026-10-29

- Opening a marketplace form checks its saved requirements in Anteroom without contacting Chrome or changing the listing’s categories. Live marketplace verification stays with the seller-confirmed List action.

## 0.1.519 — 2026-10-29

- Older drafts open their marketplace forms again. Forms saved before posting compared marketplace brand and condition stored the General answers, so they looked changed even when nothing had changed.

## 0.1.518 — 2026-10-29

- Mercari’s categories, brands, conditions and grouped sizes now load in Anteroom with Chrome closed. Shipping labels and current prices load directly from Mercari after you answer the package questions.

## 0.1.517 — 2026-10-29

- Inventory refreshes use less memory and load faster by reading quantities without loading every saved version of every listing.

## 0.1.516 — 2026-10-29

- Marketplace forms open again for drafts whose category path was saved before posting normalizes it. Saved forms no longer look stale, and their fields are not cleared by that normalization.

## 0.1.515 — 2026-10-29

- Added the first account foundation for using Anteroom across devices: a separate hosted API can verify a seller’s Supabase session. Sign-in screens and access to listings across devices are still to come.

## 0.1.514 — 2026-10-29

- ChatGPT can now generate listings with long rule sets without the “System messages are not allowed” error.

## 0.1.513 — 2026-10-29

- Creating a listing uses the marketplaces’ own forms instead of fetching Vendoo category fields or preparing Vendoo fields in the background. Vendoo preparation runs only when you choose Send.

## 0.1.512 — 2026-10-29

- ChatGPT generation now sends listing rules as developer messages, fixing the “System messages are not allowed” error.

## 0.1.511 — 2026-10-29

- Depop now includes the missing Tops categories, including T-shirts, with their department-specific sizes and fields available while Chrome is closed. Brand choices are available locally, and style, age and source choices use Depop’s own values.

## 0.1.510 — 2026-10-29

- Vinted's Category field now opens Vinted's category picker. It had been showing the shared category path as a text box, so the picker never appeared.

## 0.1.509 — 2026-10-29

- eBay minimum offer and auto-accept edits stay visible after you click out of the field.

## 0.1.508 — 2026-10-29

- Large listing requests no longer exceed ChatGPT’s instructions-string limit. Request errors now distinguish oversized context from sign-in problems.

## 0.1.507 — 2026-10-29

- Marketplace fields stop showing warnings from an older revision, and refreshed dropdown choices appear after category fields refill. Warnings stay with the field they describe.
- Saved Vinted sizes are no longer flagged just because a reference list omits them. The Draft count matches the listings visible in the working list.

## 0.1.506 — 2026-10-29

- Poshmark's categories and size groups load in Anteroom with Chrome closed. Saved shipping-discount choices are retained; unavailable account choices are identified rather than guessed.
- Captured Depop categories, fields and dropdown choices load directly in Anteroom with Chrome closed. Uncaptured categories stay incomplete rather than using guessed fields.

## 0.1.505 — 2026-10-29

- Manage saved labels in Settings → Inventory: add, delete, restore and choose colors. Remove a selected label with its ×, and find older inventory labels in the dropdown beyond the first twelve suggestions. Deleting a suggestion keeps labels assigned to items.

## 0.1.504 — 2026-10-29

- Reopen saved marketplace forms with Chrome closed, keeping their dropdown choices and layout. Changed categories still need fresh choices before listing.
- Vinted's Category field is now a picker: drill through or search Vinted's own category list instead of typing a path.

## 0.1.503 — 2026-10-29

- eBay listings no longer go out with the Condition blank while the form shows one. Wording like “Pre-Owned - Good” was understood by the row on screen but not when the listing was saved, so it sent no condition at all and warned “eBay needs condition, and it is empty” under a field that looked filled. What the form shows is now what is sent, and if eBay's list for that category has no matching grade, the warning says which wording could not be matched instead of claiming the field is empty.

## 0.1.502 — 2026-10-29

- Mercari's category picker now opens the subcategories under Pants and other parent categories, including when searching.

## 0.1.501 — 2026-10-29

- Mercari's Size picker now shows the size the listing will actually send. A tag that reads “S” where Mercari only lists “S (4-6)” left the Size box looking filled with a value Mercari has no id for, so listing refused it while the form seemed answered. The picker now shows Mercari's own “S (4-6)”, and leaving it untouched saves that size. A stale size left from another category still shows as a problem instead of being swapped for a different one.

## 0.1.500 — 2026-10-29

- Show each marketplace error once, with an Ask chat option to fix category and form issues without listing the item.

## 0.1.499 — 2026-10-29

- Listing forms pair shorter fields in two columns so you can review more at once. All sections stay visible, descriptions and photos keep the full row, and narrow editors use one column.

## 0.1.498 — 2026-10-29

- Removed the Unsent chips from listing rows and the filter bar; find pending edits under Filters → Unsent edits.

## 0.1.497 — 2026-10-29

- Search Vinted brands directly in the listing form and choose a matching brand.

## 0.1.496 — 2026-10-29

- Categories are required before listing. The listing agent uses the fields and choices from each loaded native form, checks item answers against photo or seller evidence, and keeps drafts incomplete when forms or required facts are missing.

## 0.1.495 — 2026-10-28

- Marketplace forms show readable warnings without CLI commands, including shipping, photo and listing requirements across every marketplace.

## 0.1.494 — 2026-10-28

- Depop listings that showed shipping filled in still failed to publish with “national shipping”. Two causes, both fixed. When Depop's parcel list named no price, the draft was saved without a national shipping cost, so Depop counted that as unanswered even though the package size was there; it now writes a cost every time, and free shipping is written as 0.00 rather than dropped as if it were blank. And a draft saved before that fix kept telling Depop it was missing shipping long after the form showed it; publishing now writes the draft once more and lets Depop recount before declining, instead of refusing an item whose shipping you already chose.
- Depop's photo warning now sits in its own Photos area, above the pictures, instead of under the description. List's line beside the button no longer repeats it, and the CLI command it carried is gone from both: it was a note to a terminal, not something to read on a phone. The same holds for any other field a marketplace's form shows: an answer about it is read under that field, and only the rest stay beside List.

## 0.1.493 — 2026-10-28

- Repricing an item used to leave its Best Offer prices behind, so the form held an auto-accept price above the offer minimum and eBay refused the listing with “This Offer is not available”. Auto-accept and Minimum now follow the new price, on eBay and in Poshmark's Smart Sell floor, and they clear once an item is too cheap to carry them. A Best Offer price you typed yourself is kept as it is, and an item you turned Best Offer off for stays off.
- A price is now always whole dollars, which is what the offer prices are worked out from.

## 0.1.492 — 2026-10-28

- List everywhere now leaves a marketplace out when its form still needs an answer. Mercari's shoebox question, shipping label, package weight, and ship-from ZIP are checked before it is offered, so Anteroom no longer starts a Mercari listing that its own form would refuse.
- Two copies of the Chrome extension used to take turns on the connection, closing each other every half second. That is what made a marketplace form fail to load with “Chrome could not read the marketplace form” and a listing check end as “Check did not finish.” Anteroom now keeps the copy that is running its own extension and tells the extra one to stand down, Settings → Connections says when more than one copy is loaded, and a form read that loses its reply is asked for once more before it fails. A connected extension also no longer reloads itself over and over after an Anteroom update, and the error names the Chrome call that failed.

## 0.1.491 — 2026-10-27

- Marking an item as listed now puts it back on the marketplace list even when Anteroom had already given up on the publish. Before, if a Depop publish took too long to confirm, Anteroom set the item back to a draft, and telling it you had listed it yourself afterwards left that draft in place, so the marketplace never showed the item as listed anywhere.

## 0.1.490 — 2026-10-27

- Sign in with ChatGPT now uses OpenAI's official sign-in for apps. Sign in once more in Settings → Providers: approve Anteroom in your browser and leave token sharing on, and listings keep running on your ChatGPT plan. Plan usage now shows in ChatGPT → Settings → Usage instead of in Anteroom.
- Chrome reconnected every half second while one listing was being checked, so the app sat loading and the check ended with “Check did not finish”. A reconnect used to repeat the whole start-up handshake each time — re-queueing interrupted sends and asking Chrome to check listings again — while the extension reset its retry delay on every attempt. Now only a Chrome that stays connected sets things going, a connection that keeps dropping waits longer each time, and a socket that closes early is written to the log instead of vanishing.

## 0.1.489 — 2026-10-27

Anteroom's backend can now run on Postgres as well as SQLite. Every query, JSON read, upsert and schema migration goes through one layer that speaks both, so the hosted API can share one database while this Mac keeps using its own file. Nothing about listing changes, and an existing SQLite database opens exactly as before.

## 0.1.488 — 2026-10-28

- On a marketplace tab, what List would still tell you about a field now appears under that field, as soon as the listing has a value there. Poshmark's color answer (“Poshmark does not list Navy, so that color is left off”) shows under Color, its title and description limits under those boxes, and its price answer under Price. The same notes stay beside List, which is what holds List.
- **Edit** beside one of those notes now opens that marketplace's form at the field the note names — Poshmark's color answer opens Poshmark's Color, its size answer opens its Size — instead of the General form. A refused Mercari List names its own fields (sizeId, categoryId, name), and those open Mercari's Size, Category and Title.
- Generating a listing now knows which colors Poshmark lists, so it writes the closest one instead of a shade Poshmark silently leaves off.

## 0.1.487 — 2026-10-28

- Vinted listing failed with “Reconnect Vinted in Anteroom first” even while you were signed in. Anteroom looked for Vinted’s security token in a form the page no longer uses, so every Vinted action stopped before it asked Vinted anything. It also never renewed the one-hour pass Vinted hands out, even though Chrome keeps your sign-in for a week. **List**, **Update**, **Delist**, Import and sale checks on Vinted now read the token, renew the hour in the background, and ask Vinted for English names so your saved category, condition, size, colour, brand and package size match. **Reconnect Vinted** now says whether it found your sign-in, and who as, instead of leaving the old message in place.

## 0.1.486 — 2026-10-27

- A listing that comes back empty now asks the model again with reasoning turned off. DeepSeek sometimes spent its whole reply thinking and stopped before writing anything, so chat said “Listing generation returned no text” and the draft stayed blank. The retry writes the listing, and if the model still answers with nothing the message says how much it thought and why it stopped instead of repeating that generic line.

## 0.1.484 — 2026-10-28

- The category picker now shows the whole path in the field instead of cutting it off at “Wo…”, and its panel stays on screen and scrolls rather than being clipped by the form. The panel shows where you are as a breadcrumb you can click, searches every category by any part of its path, and marks the saved category so you can see its siblings.

## 0.1.483 — 2026-10-27

- A Depop draft now carries the package size it needs to be posted. Anteroom quoted Depop's shipping when it published but not when it saved the draft, so a draft could be saved without the one field Depop requires, and List left you with a draft Depop never published. Saving and publishing now use the same quote, and a draft that comes back without it is named instead of saved.
- A Depop publish job Depop ends without posting now says so, in Depop's own words, and leaves the row on Draft so you can List again. A job Depop has accepted but not started yet is waited for instead of being called a failure, so a queued listing no longer turns into Unconfirmed.
- Depop takes a SKU once. A new draft whose SKU another listing already holds is saved again without it and says so; a draft that already stores that SKU asks you to clear it on Depop. Pasting your own Depop link works too: the address bar shows it ending in `/manage`, and Anteroom now accepts that and keeps the public address.

## 0.1.482 — 2026-10-28

- Items no longer show a marketplace as "Sold here" when nothing sold there. Vendoo records a sale date of 1970 for a marketplace listing that never sold, and Anteroom was reading it as a real sale: that marketplace could not be delisted, the item could not be listed again, and its relist warning never appeared. Those dates are now ignored, and a real sale date still counts the same as before.

## 0.1.481 — 2026-10-28

- The Mercari Shipping fields now offer to remember themselves: a bookmark beside **Ships from** and **Shipping label** saves that ZIP or carrier as the default for every new listing, and pressing the filled bookmark stops using it.

## 0.1.480 — 2026-10-28

- Hovering a listing no longer opens a marketplace status popover. The logos under each listing already show where it is live.

## 0.1.479 — 2026-10-28

- A live listing with edits you haven’t sent stays under Active and wears an **unsent** tag instead of appearing under Draft. **Filters → Unsent edits** still collects them, with a count beside Filters for the tab you’re viewing, and the Filters badge no longer counts the selected tab.

## 0.1.478 — 2026-10-28

- Category fields now read as one path, with an arrow between each level: Women → Jeans, or Women → Global & Traditional Wear → Kilts.
- Choosing a category opens the same department-and-group picker on every marketplace form, one level at a time, instead of a long dropdown. The saved category stays visible if the marketplace no longer offers it, so you can replace it rather than lose it.
- Poshmark’s Category and Subcategory keep their own control, with an arrow between them so the next choice reads as a step.

## 0.1.477 — 2026-10-28

- Listing forms are easier to read: fields stop at a comfortable width instead of stretching across a wide window, section headings stand out from field labels, labels and marketplace statuses are larger, and the description box has more room between lines.
- Fields that take several choices say how many they allow in the empty box ("Choose up to 3"), and the count appears once you pick something.
- The inventory list shows three suggestions with "Show all" for the rest, the search box reads "Search listings" instead of cutting off, the status tabs no longer cut off "Active", and the marketplace logos under each listing are larger.

## 0.1.476 — 2026-10-28

- The Depop tab now follows Depop’s sell page: the description placeholder, the 1,000-character counter and the hashtag counter, US$ on the price, your shipping address, and suggested package sizes. List sends the same package size Depop’s page would. Worldwide shipping’s price appears, with US$, only when you turn that offer on.
- The Sellwild tab shows the fee and what you earn, your discounts with none picked until you choose one, and packages grouped the way Sellwild groups them. A vehicle still shows Vehicle Shipping and no package. A discount you pick is applied after the listing is live.

## 0.1.475 — 2026-10-28

- OpenRouter now has its own mark and keeps the model names OpenRouter gives them, in Settings and the model picker.
- OpenRouter has a Reasoning setting with the levels the listing model supports. Default leaves the choice to OpenRouter.

## 0.1.474 — 2026-10-27

- The Poshmark tab now matches the rest of Poshmark’s create-listing page. Quantity is Single Item or Multi Item, separate from Size. Category and Subcategory sit side by side: the category starts with Women, Men, Kids, Home, Pets, or Electronics, and a chosen category reads like “Women Jeans.” Sizes can be US, AU, EU, or UK. Availability includes Drops, with a drop time within 7 days. Listing Price shows the Smart Sell badge, Discounted Shipping, and Your Earnings.

## 0.1.473 — 2026-10-28

- The eBay tab follows eBay's Create listing page. Item specifics stay in eBay's order, with Show more for the rest. You get a subtitle and custom label under title options, a second category, scheduling, this listing's own policies and item location, charity, and one custom item specific. An auction shows its duration and bids instead of an item price.

## 0.1.472 — 2026-10-27

- On the Mercari tab, package weight is one question, "How heavy will the package be?", with pounds and ounces side by side. Length, width and height stay hidden until you say the item will not fit in a shoebox, and you can skip them. Once the item has a price, Smart pricing shows as on, with a suggested lowest price.

## 0.1.471 — 2026-10-28

- Each flaw in a description is on its own line, so a list of flaws is easy to scan. A description formula you wrote yourself stays as you wrote it.

## 0.1.470 — 2026-10-28

- Depop, Mercari, Poshmark, Sellwild, and eBay now show this item's photos where that marketplace's own page does. You can reorder them and pick which ones that marketplace gets, up to its limit. Depop stays JPEG and PNG.

## 0.1.469 — 2026-10-28

- Category on the marketplace tabs starts with its own dropdown for the department (Men, Women, Kids and so on), then the group, then the item, one step at a time as on Depop, Poshmark and Mercari.

## 0.1.468 — 2026-10-28

- Depop offer previews recognize the currency in Depop's current listing data, so a US dollar listing is no longer skipped because its currency could not be read.

## 0.1.467 — 2026-10-28

- The Poshmark tab now matches Poshmark’s create-listing page for every category: the same headings and hints, categories in Poshmark’s order (with Global & Traditional Wear as its own group), the same size tabs and sizes, one Color field for up to two colors, and the price panel’s Listing Price, Automate Offers, Lowest Price, Original Price and Shipping Discount. Listing SKU, Cost Price and Other Info sit under Additional Details, and Cost Price can be changed here.

## 0.1.466 — 2026-10-28

- The Sellwild tab now shows your Shipping From address at the top of Item Shipping (and under Vehicle Shipping for vehicles), the same address Sellwild’s page shows and List uses. Change it in Sellwild’s Address Book. Package weight and size sit side by side in one row, as on Sellwild, and Depop’s Size and Quantity are narrow side by side, as on Depop.

## 0.1.465 — 2026-10-28

- With Prepaid label, the Mercari tab now asks what Mercari’s label picker asks: the package weight in pounds and ounces, whether it fits in a shoebox, and its length, width and height when it doesn’t. They start from Item Details, the labels offered follow them, and List sends what you set there.

## 0.1.464 — 2026-10-28

- When you pick a different category for a marketplace, on its tab or by asking chat, Anteroom fills that category’s new fields the same way it does after generating, choosing only from that marketplace’s own choices. Only the marketplace you changed is filled, and fields you set or locked are left alone.

## 0.1.463 — 2026-10-28

- The Depop tab has Depop’s “Boost your listing” switch, off unless you turn it on (Depop charges an extra 12% fee when a boosted item sells). Update sends it to the live listing. Depop drafts can’t hold Boost, so List posts the item and then turns Boost on with one update of that new listing.

## 0.1.462 — 2026-10-28

- A List everywhere button at the bottom of the marketplace list lists the item on every marketplace that's ready, after one confirmation that names them. Marketplaces still missing details are left out and named so you can finish them.

## 0.1.461 — 2026-10-28

- The listing form now takes the whole window, so fields are easier to read. The chat is a pop-up in the bottom-right corner: minimize it to a small button that still shows what it's working on and marks new replies, and press ⌘J to open or close it. It opens by itself when you ask about a field or start a new listing.

## 0.1.460 — 2026-10-27

- On multi-choice fields the hint and the number chosen share one line under the field (for example 1/4), and Clear is an × inside the field instead of a link underneath.
- A scheduled price drop counts its waiting period from the time the task ran, so the next step down comes when it should.

## 0.1.459 — 2026-10-27

- Mercari’s Size list is grouped under Mercari’s own headings (Standard, Petite, Inch and so on), as on Mercari.
- On the Sellwild tab you can type the package weight and box size, as on Sellwild’s page. They start from Item Details, and List sends what you set there.

## 0.1.458 — 2026-10-27

- The Mercari tab now matches Mercari’s own sell page: the same sections (Product info, Shipping, Pricing, Smart pricing), fields and wording in the same order, every category Mercari offers in its order — including a category’s “All …” choice — and sizes under Mercari’s size groups. Brand has “No brand / Not sure” as a choice, and you can set the ZIP an item ships from. Size type, the separate No brand switch and the package weight rows are gone from this tab.

## 0.1.457 — 2026-10-27

- The Sellwild tab now matches Sellwild’s own sell page: the same sections (Add a Title, Name Your Price, Add Details, Item Shipping), its field names, its category list in the same order, and its packages, with weight and box sides shown only for the packages that ask for them. Vehicles show Vehicle Information instead of packaging. Pets > Adoption, which Sellwild does not offer, is gone, and an Irregular Parcel now asks for the packed weight like it does on Sellwild.

## 0.1.456 — 2026-10-27

- After generating a listing, Anteroom now fills each marketplace’s category fields it can tell from the photos and details, such as Depop’s Type and Fit for jeans or eBay’s Rise, choosing only from that marketplace’s own choices. Fields you set or locked are left alone, anything it can’t tell stays empty, and chat lists what it filled.

## 0.1.455 — 2026-10-27

- The Depop tab is laid out like Depop’s sell page: the same headings (Description, Info, Enhance your listing, Item price, Shipping), Size and Quantity side by side, and Depop’s own hint under each field.

## 0.1.454 — 2026-10-27

- The Depop tab now matches Depop’s own sell page for every category: the same fields in the same order, with Depop’s names and choices. Retired categories and fields such as the empty “Sizing” row are gone, Color is one field that takes up to two colors, and the hashtags Anteroom adds show under Description instead of in a separate field.

## 0.1.453 — 2026-10-27

- The Sync button and the green Ready badge are gone from the listing toolbar. Nothing needs checking by hand: List and Delist report their own results, and a sale still delists the item everywhere else. When an eBay or Etsy sale is for an item with more than one in stock, Anteroom now reads what's left right away, so it knows whether to delist the rest. A List or Update that stalls is checked as soon as Anteroom gives up on it.

## 0.1.452 — 2026-10-27

- A listing's actions are easier to find. Regenerate, Record a sale and Delist everywhere sit together at the bottom of the marketplace list, with sync status and the More menu below them. History is at the end of the form, and the empty bar above the form is gone.
- Marketplaces say Listed instead of Live. Each marketplace's bar shows its name with View listing beside it, and Update only appears once you've changed the listing since it was last sent there.

## 0.1.451 — 2026-10-27

- eBay, Poshmark, Mercari, Depop and Sellwild tabs now show exactly the fields that marketplace’s own form has, in its order. Anteroom no longer adds its own Size, Size Grouping, price or offer rows to them, so pants and jeans no longer show Size twice on Depop, and Price sits where the marketplace puts it.

## 0.1.450 — 2026-10-27

- Changing a field on a marketplace form keeps you where you are. Saving no longer jumps back to a field you opened with an Edit button, and the box above the form no longer shrinks and grows back on each save, so the form stops moving under you.
- Edit buttons for a missing category now open that marketplace's own form at its category, instead of General.

## 0.1.449 — 2026-10-27

- The listing assistant no longer writes "Does Not Apply". A field that doesn't fit the item is left empty, and Anteroom remembers you don't need to fill it.

## 0.1.448 — 2026-10-27

- List, update and save drafts on several marketplaces at the same time instead of one after another. Bulk List and Update now work on up to three items at once. Two items on the same marketplace still take turns, and Delist still waits for listings to finish.

## 0.1.447 — 2026-10-27

- Clicking a listing no longer opens a tab. Anteroom shows one listing at a time, and the listing's name appears in the title bar. Use the **+** beside the listings search to start a new listing.

## 0.1.446 — 2026-10-27

- Marketplace forms are cleaner: the “This category’s fields are showing” line, the notes about where each marketplace’s choices come from, and the Refresh choices and Show all fields buttons are gone. A line only appears while a form loads or when it could not be loaded.

## 0.1.445 — 2026-10-27

- Depop offers now use its bulk send to eligible likers, for offers you approve and rules you turn on. Anteroom waits for Depop to finish, respects your floor and Depop's price limit, and stops without resending if the result is unclear. Rules stay off until you enable them. The earlier recording sent to only one buyer; this uses Depop's separate bulk flow.

## 0.1.444 — 2026-10-27

- Regenerate and the three-dot menu now sit beside History, Sync, and Ready in a single, tidier listing header.
- Listing forms and the left sidebar open wider by default, with a narrower chat panel. You can still drag the dividers to suit your screen.

## 0.1.443 — 2026-10-27

- Removed the “Unsent edits” tag from the listing header and the “unsent” tag from sidebar listings.

## 0.1.442 — 2026-10-27

- Nothing changes in the app. A check that Anteroom runs on every change, that a stuck send fails and the next one in line still goes out, no longer fails at random.

## 0.1.441 — 2026-10-27

- Listing forms stay on screen while you edit. Changing a price, brand, condition, format, or shipping choice no longer reloads the form. Choosing a category, or an update that sets the category, is what changes it. The form shows the fields every listing on that marketplace has, plus the fields that category needs, such as size and attributes. Turning on Depop worldwide shipping shows its fee without a reload, and switching eBay's format or Mercari's shipping method shows or hides those rows in place.
- Category on a listing form is a grouped dropdown. Pick a group, then keep picking until the last category in that branch.
- The listing assistant can choose a category too. It picks the last category in that branch, the same way the category list does, and the form updates to the fields that category needs.
- Each marketplace form has its own category list. The category on General fills the matching last category on those forms, and they then show the fields that category needs.

## 0.1.440 — 2026-10-27

- Offers to likers now work on Mercari, sent by you or by a rule you turn on. Anteroom asks Mercari whether the listing can take an offer and what range it allows, sends whole-dollar offers inside that range and never below your floor, sends each one once, and pauses the rule if Mercari's answer is lost, it limits requests, or you are signed out.

## 0.1.439 — 2026-10-27

- When Anteroom watches you send an offer by hand on Mercari or Depop, it now keeps only that site's own requests and skips its analytics, so a long session no longer fills up before the offer is sent.

## 0.1.438 — 2026-10-27

- General fills every marketplace form. A title, description, brand, size, or department you change on one marketplace stays on that marketplace, and eBay's Size and Department can be edited on the eBay form.

## 0.1.437 — 2026-10-27

- When Anteroom watches you send an offer or save a draft by hand to learn a marketplace's requests, it now keeps what it saw even if the request that started it is interrupted. Only one of these recordings runs at a time.

## 0.1.436 — 2026-10-27

- Settings → Listings → **Send to Vendoo** can be turned off. While it is off, Anteroom does not call Vendoo: nothing is sent, imported, opened in the draft browser, or synced. You list on each marketplace directly, and nothing publishes until you confirm it.
- Vendoo-only controls hide while it is off: linking a draft, opening a listing in Vendoo, discard, relist, duplicate Vendoo links, Vendoo label IDs, sync from Vendoo, Vendoo API logs, and the send-to-Vendoo setup. Labels, photos, chat, listing forms, history, and marketplace accounts stay. Turn the switch back on when you want Vendoo again.

## 0.1.435 — 2026-10-27

- Photos in a listing, pictures in chat, and covers in the sidebar are shown small, so Anteroom uses far less memory and the Mac spends less time catching up.
- A listing you are not looking at stops checking for updates until you come back to it.

## 0.1.434 — 2026-10-27

- Anteroom can now watch while you send one offer to likers by hand on Mercari or Depop, so it can learn how each site sends offers. It keeps only the shape of the requests, never prices, items or your account details. This is the step that lets Mercari and Depop offer rules turn on.

## 0.1.433 — 2026-10-26

- Labels are yours now, not Vendoo's. Items imported from Vendoo sometimes showed a code like `g8MHWF7K…` instead of the label's name. Settings → Listings → Inventory → **Vendoo label IDs** → **Convert to names** saves every label as its name, and each Vendoo import does the same for the items it brings in. A code Vendoo has no name for stays on the item and is listed there, so no label is lost.
- Analytics shows sales by label, with your label colors.
- Find items listed twice: Settings → Listings → **Similar items** lists pairs that share a photo or SKU, or have matching titles with the same brand and size. Open both to compare, keep one and merge the other into it (its marketplace links, sales and labels move over and it goes to Finished), or mark them as different. Nothing is deleted or delisted.

## 0.1.432 — 2026-10-27

- **Update…** now works on live Mercari, Vinted and Sellwild listings, both on an item and in the bulk **Update** action. Anteroom edits the listing that is already up instead of making you delist and relist, so it keeps its likes, views, listing age and photos. It changes only what you edited, never lists a draft or creates a second listing, and reads the listing back afterwards to make sure the change stuck. Sellwild may hold an edited listing for review.

## 0.1.431 — 2026-10-27

- Every marketplace form now shows its photos at the top: the photos that marketplace gets, in order, and how many it takes. Untick a photo, drag to reorder, or add photos for that marketplace only (a stock photo for eBay, a collage for Depop); **Reset to item photos** goes back. List, Save Draft and Update send that form's photos. Items you have not changed still send all their photos.
- Video is no longer a separate button at the bottom of the form. On eBay, Etsy and Poshmark, add a video in the same photos, by dropping or choosing the file the same way as a photo; each form says what that marketplace accepts. Depop, Mercari, Vinted and Sellwild take no video from their websites, so their forms offer none.

## 0.1.430 — 2026-10-26

- Automations has a new **Sharing and offers to likers** section. Set up a Poshmark sharing schedule: which listings, the order, how fast, the times of day and a daily cap of up to 6,000 shares. Every share and every skipped listing shows in the activity log.
- Make an offer rule for Poshmark likers: the discount, which listings it covers, a floor you set for each listing, listings to leave out, and how long or how many likes a listing needs first. Each round only offers to people who liked a listing since the last offer, and never below your floor.
- Nothing runs until you turn a schedule or rule on, and **Pause all** stops them. If Poshmark starts limiting you, or Anteroom cannot tell whether an offer or share went through, the rule pauses and that listing waits for you to check it; Anteroom never sends it again on its own.
- Mercari and Depop offer rules can be set up, but stay off until Anteroom has learned how those sites send offers.

## 0.1.429 — 2026-10-27

- Your Facebook Marketplace listings now show under Marketplaces, including the ones Vendoo listed there. Press **Check on Facebook** to see whether one is still live, pending or sold; Anteroom only looks, and nothing on Facebook changes.
- Turn on **Detect sales** for Facebook in Settings → Connections to have Anteroom notice when a Facebook listing is marked sold. It is off until you turn it on, and it reads a few listings at a time every 20 to 40 minutes, because Facebook watches closely for automated visits.
- Anteroom can't delete Facebook listings yet. Delete them on Facebook, then choose **Mark as not listed**. Delisting the other marketplaces after a sale leaves Facebook for you and says so.

## 0.1.428 — 2026-10-27

- Multiple-choice fields, such as Occasion, Theme, Season, and Features, show the selected values inside the field. Extra values wrap onto another line in that same field.

## 0.1.427 — 2026-10-26

- Share Poshmark listings to your followers, one or many at a time: select items in the sidebar and choose **Share / offers**. You review each item and confirm once; shares go out a few seconds apart and stop at the first limit Poshmark reports.
- Send a Poshmark offer to everyone who liked a listing. Set the lowest price you accept for each listing first: an offer below it is never sent, and Poshmark's own minimum discount is shown in the review. Choose a shipping discount, or none, for each offer.
- If Anteroom or Chrome stops before a share or offer is confirmed, it shows as needing a check and is never sent again on its own. Mercari, Depop, Etsy, Vinted and Sellwild tools are not added yet; what each marketplace offers is listed in the parity notes.

## 0.1.426 — 2026-10-26

- Edit fields for selected items now also changes condition, primary and secondary color, tags, and the shared, eBay and Depop categories. Categories are picked from the same searches the item editor uses, and you review every change before it is saved.
- **Marketplaces** for selected items gains **Update**: it writes each item's saved listing onto the listings already live on the eBay, Etsy, Poshmark and Depop you tick. You review and confirm first; items run one at a time, each marketplace once, and a failed update leaves the live listing as it was. Nothing is listed or taken down.
- **Mark as not listed** works on many items at once. Only Anteroom's record changes; the marketplace is not contacted.
- Delete selected items from Anteroom after reviewing them. Nothing is delisted, and an item still live on a marketplace is left out until you delist it or mark it not listed.
- Choose when a listing counts as stale (15 to 120 days) and give labels colors, under Settings → Listings → Inventory.

## 0.1.425 — 2026-10-26

- Updating a live Depop listing no longer fails with “Depop did not keep the updated price” when Depop's reply simply leaves the price out. After saving, Anteroom reads the listing again the way Depop's edit page does, waits a few seconds if Depop is slow to show the change, and only then reports which of the price, category or size Depop did not keep.

## 0.1.424 — 2026-10-26

- A sale Anteroom detects now turns the item Sold in Inventory and counts in Analytics, without waiting for Vendoo. An item with more than one unit stays Active and shows how many have sold, such as "1 of 3 sold". A sale Vendoo already recorded is counted once.
- Mark as sold now asks where it sold, when, and for how much, including shipping and fees, and saves it under Sales records. For a sale in person or anywhere else, choose **Other / in person**, or use **Record a sale** in the Marketplaces panel. Afterwards Anteroom offers to delist the item from your other marketplaces; nothing is delisted unless you confirm.

## 0.1.423 — 2026-10-26

- You can now import your active Poshmark, Mercari, Depop, Sellwild and Vinted listings into Anteroom from each marketplace's page, using your sign-in in Chrome. Anteroom shows what it found first, opens items you already have instead of copying them, and asks before linking a listing to an item that looks the same. Importing only reads the marketplace; nothing there is changed, published or delisted.

## 0.1.422 — 2026-10-26

- Add a listing video on eBay and Etsy, the same way as on Poshmark: upload it on that marketplace's form, then Save Draft or List. eBay takes one MP4 or MOV up to 150 MB and List waits until eBay has processed it; Etsy takes one video of 3 to 15 seconds. Anteroom checks that the marketplace kept the video, never uploads the same file twice, and will not list with a video the marketplace blocked or could not process. Clear video removes it.
- Depop, Mercari, Vinted and Sellwild don't accept listing videos from their websites, so their forms have no video picker.

## 0.1.421 — 2026-10-26

- Photos can now be edited in the listing editor: open a photo and press **Edit**. Crop to a square or another marketplace shape, rotate and straighten, adjust exposure, brightness and contrast, or remove the background and put white or any colour behind the item. Background removal runs on your Mac; the photo is not uploaded anywhere. Your original photo is always kept, and **Reset to original** brings it back. Marketplaces, Vendoo sends and Etsy drafts get the edited photo, and editing a photo means a pending automation approval or reviewed Vendoo send has to be reviewed again.

## 0.1.420 — 2026-10-26

- List one eBay item in several sizes or colors. Under Marketplaces → eBay, choose what the variations differ by (eBay offers the choices it allows for the category), then give each variation its own quantity, and optionally its own SKU, price and photos. Save draft keeps it private on eBay and checks what eBay saved; List publishes it as one listing. eBay sells variations at a fixed price without offers.
- Update changes the quantities, prices and photos of a live listing with variations, and Delist ends the whole listing. Selling one size no longer counts the item as sold out: Sync reads what is left of each variation.

## 0.1.419 — 2026-10-26

- Anteroom now refuses an update whose signature is missing or damaged, so an update can no longer lose access to your saved sign-ins. Releases are ready to be signed with an Apple Developer ID certificate; once that is set up, updates stop asking for your Mac password.

## 0.1.418 — 2026-10-26

- Depop drafts now keep everything Anteroom sends: category, size, condition, brand, photos, location and shipping. Anteroom no longer sends a blank SKU, which made Depop quietly keep only the description and price, and it waits until Depop has finished processing new photos before adding them.
- Changing a listing's Depop category now moves it everywhere Anteroom stores it, so the next update to the live listing uses the new category and its own sizes instead of the old ones. A size picked for the old category is cleared.
- Updating a live Depop listing sends the same fields Depop's own edit page sends. If Depop refuses, the item's error shows Depop's reply and which fields were sent, with addresses and sign-in details hidden.

## 0.1.417 — 2026-10-26

- Saving an eBay draft no longer stops after eBay saves the offer with “eBay did not confirm the listing”. Check finds an auction draft whose reply was lost, and saving again reuses it.

## 0.1.416 — 2026-10-26

- Items you listed directly on a marketplace no longer show **Unsent edits** just because Vendoo still has an older copy. The chip now means the live marketplace listings are behind: press **Update** under Marketplaces to clear it. Discard is hidden on those items, so it can no longer roll a regenerated listing back to Vendoo's version.

## 0.1.415 — 2026-10-26

- eBay listings are now made only from an item in Inventory, with List… under Marketplaces, the same as every other marketplace. The eBay page no longer has its own Create draft and Publish on eBay forms. Importing from eBay, updating inventory price and quantity, and editing a live listing are still there.

## 0.1.414 — 2026-10-26

- List on eBay as an auction. Choose the auction length eBay offers for the category, a starting bid, and an optional reserve and Buy It Now. Fixed price stays Good 'Til Cancelled, and auctions sell one item without offers.
- Save an eBay draft without listing it. eBay keeps it out of sight of buyers, Anteroom checks the format, duration and prices eBay saved, and List publishes that same draft.

## 0.1.413 — 2026-10-26

- Select items in the sidebar and choose List / delist to list, delist or relist them on the marketplaces you name. You review what happens to each item and confirm once; items then run one at a time, each marketplace once. An item already live is never taken down by List, a marketplace where it sold is left alone, and a failed item is shown instead of retried.

## 0.1.412 — 2026-10-26

- Save selected listing fields as reusable templates. Apply one with a before-and-after review, or create a separate local draft with its own SKU and quantity. Manage templates in Settings → Listings; photos, videos and marketplace links stay with the original item.

## 0.1.411 — 2026-10-26

- Upload, preview, select and clear a Poshmark listing video shorter than 15 seconds. Save Draft checks that Poshmark kept it, and List waits for video processing before publishing.
- Marketplace actions wait for your latest field edit to finish saving, so Save Draft uses the revision you just edited.

## 0.1.410 — 2026-10-26

- Listing again on Depop keeps the category, size, colour, brand, photos, measurements, and shipping on the draft you already saved.
- Moving a live Depop listing to another category sends the listing Depop already has, including its photos and shipping.
- When Depop refuses a listing, the message includes what Depop said.

## 0.1.409 — 2026-10-26

- Listing again on Depop fills the draft you already saved, including category, size, colour, brand, and photos.
- Choosing no brand on Mercari clears a brand that was already on the draft.
- Leaving SKU empty keeps it empty in Anteroom. eBay still needs its own inventory key, and that key is not saved as your SKU.

## 0.1.408 — 2026-10-26

- Add Poshmark sizes to an inventory list, including custom sizes, with a separate quantity and SKU for each. The rows fit the editor panel, and saved drafts check every size and SKU.
- Mercari accepts its own No Brand response instead of reporting a mismatch after you clear a brand.
- Check compares Mercari and Depop against the full revision sent, including shipping and size, and keeps the number of photos sent with the action.
- Direct listing progress names the marketplace and action instead of calling it a Vendoo draft. Poshmark updates check all saved fields, including inventory.

## 0.1.407 — 2026-10-26

- Scheduled listing, delisting and relisting now wait for your review of each item and named marketplace. Changed drafts, photos or links need a new review, and failed marketplace actions stay visible without automatic retries. List never takes down a live listing; choose Relist explicitly.

## 0.1.406 — 2026-10-26

- Save a private Poshmark draft, reuse it, and review shipping discounts, availability, cost, quantity, and private notes before listing. Later edits keep the revision already sent so Check verifies the right copy.
- Choose Mercari prepaid labels or ship on your own, with the correct shipping payer checked on the saved draft.
- Set Depop worldwide shipping separately from the item price, including free shipping or turning it off.
- Edit Sellwild category, condition, and USPS packaging in its form; its description is optional.
- Clear eBay automatic offer amounts without bringing them back, edit condition notes, and use native numeric limits and free-text choices.

## 0.1.405 — 2026-10-26

- eBay accepts Size when Size Type matches. A Medium in Regular is no longer blocked with “Choose Size for the selected parent aspects.”
- Mercari can be listed with no brand. Choose No brand on the Mercari form, clear the Mercari brand from the command line or the assistant, and the brand on General stays. A brand Mercari does not list is left off instead of stopping the listing.
- When Mercari has the same size in more than one group, such as several M (8-10), Anteroom uses the Mercari size type if you set one, and otherwise the size type on the item, such as Petite, Plus, or Tall. With no size type at all, it uses the regular or standard group. If it still cannot tell them apart, the message names the groups.
- Depop keeps the fields and photos on the draft, including after the eight-photo limit, and listing again finishes that draft instead of starting another. When more than one draft matches, Anteroom uses the draft it already saved, and otherwise the same draft each time.
- Changing the category on a live Depop listing updates the product type, colour, and the title Depop builds from them, and keeps every photo already on the listing. If this item has no measurements, the ones on Depop stay. If Depop gives the listing a new link, that link is kept.

## 0.1.404 — 2026-10-26

- Save private Mercari, Depop and Etsy drafts from the listing form without publishing. Draft links show which edits still need saving.
- Mercari categories, brands, sizes and shipping labels now come from Mercari, with current label prices, a choice of who pays shipping, and Smart Pricing with a floor price. Vendoo sign-in is no longer needed for direct Mercari listings. Offer settings are no longer shown as off without checking them.
- Reopening a listing keeps the choices you cleared and the quantity you entered. Send SKU and quantity to Depop, and edit Poshmark quantity, original price and SKU without generated defaults replacing your picks.

## 0.1.403 — 2026-10-26

- Marketplace form edits stay where you put them: Depop style, size, SKU, category, photos, and package dimensions no longer snap back. Each marketplace price follows the item price unless you set that marketplace's own price. Depop can be updated in place, including measurements from the item, and a jacket is no longer filed as a vest. Ship-from stays blank until you save your own location.
- Bottoms now use each marketplace's own sizes: waist and inseam, women's 0–24, and Petite, Plus, or Tall. eBay Best Offer can be turned on, with an auto-accept price and a minimum offer that has to sit below it and below the item price.
- Each marketplace form shows only the fields that marketplace uses for this item's category, department, and condition, and a field with a fixed list opens as that marketplace's own choices. Show all fields opens everything else. Hidden values stay saved.
- Checking men's or women's from the photos works from the command line on its own, and can write that department onto the draft.

## 0.1.402 — 2026-10-26

- Automations lets you schedule a one-time job or a daily or weekly one: delist, relist, regenerate, or drop the price by a dollar amount or a percent, with a floor. A repeating 10% steps down the original price (90%, then 80%, then 70%) and stops at the floor. A one-time drop stays on the first step. That choice lives on the task, so you can switch a task between each cycle and a one-time drop.
- If a relist fails on one marketplace, the others still go back up. The failed ones are tried again, and anything still down is marked “down, needs relist” in the run history and in `anteroom errors list`.
- A task that regenerates a listing waits for your approval before it publishes. Approve publishes it on the marketplaces that task names. You can turn that off for a task when you want the regenerated listing to publish on its own.
- A rule can wait until an item has been listed for a number of days. That date comes from the first successful publish or the Vendoo listing date, and the day a marketplace row was backfilled is used only when nothing earlier is on record. Preview shows the date and where it came from. Sold items are left alone, and each run is kept in the history. A dry run is marked as a dry run.
- You can ask the assistant to set one up and confirm it before it is saved. Nothing runs until you confirm the actions and the marketplaces by name.

## 0.1.401 — 2026-10-26

- Select inventory items and choose Copy items to review separate names, SKUs, quantities, photos and costs. See each result, stop after the current item, and continue or retry the remaining copies without creating duplicates when a reply is lost.

## 0.1.400 — 2026-10-26

- Copy an inventory item into a separate local draft, with a new SKU and quantity and optional photos or cost. Photos stay independent, and marketplace links and sales history stay with the original. Review the item’s details before listing the copy.

## 0.1.399 — 2026-10-26

- Select inventory items and choose Edit fields to review price, cost, quantity, title, description, brand, size or SKU changes together. Add, remove or replace labels in the same review; changed or busy items are skipped, and saved edits stay in Anteroom until you choose a marketplace action.

## 0.1.398 — 2026-10-26

- Record sales amounts, refunds, fees and costs directly in Analytics, with separate currency totals and a review reminder when an order changes. Download inventory and sales CSV files without Vendoo; blank amounts remain unknown.

## 0.1.397 — 2026-10-26

- eBay earnings and listing performance now recognize items imported or linked directly in Anteroom. See original selling fees alongside net proceeds, quantity-adjusted item costs and profit; missing or duplicate links explain what needs review.

## 0.1.396 — 2026-10-26

- List on Vinted saves a draft in the background, the same way as Depop and Mercari, then publishes it only after you confirm List. No Vinted tab opens. If Chrome loses the reply, Check result reads Vinted and does not create it again. You can paste the draft link.
- Detect sales for Vinted is in Settings → Connections with the other Chrome marketplaces. A sale there gets the same notice. Delist the other marketplaces still leaves the place it sold up.

## 0.1.395 — 2026-10-26

- Settings → Listings calls the marketplace checklist Where you list, and Settings → Connections calls the sign-ins Accounts.
- The ships-from ZIP and eBay’s inventory location point at each other. Search finds both from “zip”.
- The live Vendoo request log is marked Troubleshooting.

## 0.1.394 — 2026-10-26

- Sign in to Vinted from Settings → Connections, the same way as Depop and Sellwild. Anteroom shows whether that Chrome sign-in is there. The cookies stay in Chrome, and listing still waits until you confirm List on Vinted.
- Delist on Vinted deletes the listing through that Chrome sign-in, the same way as Depop, Poshmark, and Mercari. A listing that is already gone counts as deleted, and doing it again is safe. When something sells and Delist the other marketplaces is on, Vinted comes down with the others. The place it sold stays up.
- A Vinted listing uses Vinted's own category. The category Vendoo would fill is not typed into Vinted's form.

## 0.1.393 — 2026-10-26

- Direct listing forms now use the catalogs the marketplaces actually list with. Size groups update their size choices, Depop shows each category’s attributes, and Smart Pricing keeps your choice. Fields controlled by Item Details or Settings explain where to change them.

## 0.1.392 — 2026-10-26

- Connecting eBay from Settings now grants access to your shipping, payment, and return policies, so the eBay card no longer shows "eBay denied access" right after you sign in. If eBay still refuses, the card says why and offers a Reconnect eBay button.

## 0.1.391 — 2026-10-26

- Recover missing eBay and Etsy sales from Orders, including cancellations and refunds on older orders changed during your selected dates. Check pages sequentially, stop and resume, and keep existing links, dismissed alerts and local quantities intact.

## 0.1.390 — 2026-10-26

- Multi-unit sales no longer assume the whole item sold out. Sync verifies remaining stock, sale alerts show what remains or ask you to check, and partial or unverified multi-unit sales keep other listings intact.

## 0.1.389 — 2026-10-26

- Sync now checks linked eBay and Etsy listings directly. Open Marketplace details to see their status, price, available quantity and differences from Anteroom. Your local edits and live listings stay unchanged.

## 0.1.388 — 2026-10-26

- Import your active Etsy listings and photos directly into Anteroom from Etsy → Listings → Import from Etsy. Select a page or enter a listing ID; existing edits and photos stay intact, and live Etsy listings are left unchanged.

## 0.1.387 — 2026-10-26

- Import existing eBay listings and photos straight into Anteroom from eBay → Listings → Import from eBay. Select items from your active listings or enter a listing ID; existing items keep their edits and photos, and partial photo failures are shown. The import leaves live eBay listings unchanged.

## 0.1.386 — 2026-10-26

- Marketplace forms keep multiple selections, flag unavailable saved choices, show where dropdown choices came from, and let you refresh them. Clearing Material stays cleared after saving.
- Mercari draft edits keep their photos and use the current size and shipping location. Poshmark no longer reports a failed update when the price is unchanged, and older eBay descriptions can be revised without losing their text.
- Direct listings show Active even after an older Vendoo send failed. Listing checks catch duplicate or sold items, missing sizes, and Etsy eligibility before starting a send.

## 0.1.385 — 2026-10-26

- Listings can now be written by OpenAI, Anthropic, Google Gemini, xAI Grok, Mistral or OpenRouter using your own API key, added in Settings → Providers or the setup guide. OpenRouter can also connect by signing in. Each provider bills you per use, separately from a ChatGPT or Claude subscription, and your ChatGPT and Claude sign-ins keep working as before.

## 0.1.384 — 2026-10-26

- Match previously received sale alerts when you link an item, sync its marketplaces, or refresh Etsy alerts. Other-marketplace warnings now include Anteroom's direct listings and exclude listings already sold or removed, without relying on Vendoo.

## 0.1.383 — 2026-10-26

- Settings → Agents shows whether the anteroom command is installed, the address an agent should use, and copy-ready setup for Cursor, Claude Desktop, and Claude Code. Test connection checks that the command can reach this app.

## 0.1.382 — 2026-10-26

- `anteroom api request` can read the changelog and other ordinary pages again, and a failed command still prints `--json` when you asked for it.

## 0.1.381 — 2026-10-26

- Link existing marketplace listings with consistent URL checks and without tracking parameters. Anteroom catches links already attached to another item and leaves sales unmatched when duplicate inventory makes their owner unclear.

## 0.1.380 — 2026-10-26

- You can drive Anteroom from the terminal with the `anteroom` command. It can do what the app's API already allows, prints `--json` for an assistant, and will not delete, publish, or delist unless you pass `--confirm`.

## 0.1.379 — 2026-10-25

- Mercari listings now carry the brand, size and prepaid shipping label (buyer pays), and Anteroom checks Mercari's draft before posting. A category with sub-categories, like Boys coats & jackets, has to be narrowed down first.
- Depop kids' sizes use Depop's ages (XL 18/20 lists as 16 years, not Other). The jacket or dress type is filled in, the listing shows your city, and material is left blank unless the tag shows it.
- eBay descriptions keep their paragraphs, season keeps every season you chose, and Anteroom no longer guesses care instructions, neckline or other details it can't see. Your Best Offer amounts and store categories are used.
- Poshmark: Smart Pricing stays off when you turn it off, your cost is saved with the cents, and the Poshmark tab offers Poshmark's own conditions, colors and sub-categories.
- Sellwild picks a kids category for kids' items and recalculates its suggestion each time you list.
- Discard next to Unsent edits keeps everything Vendoo doesn't hold, warns when the listing is already live from Anteroom, and a sync that finds changes on both sides now asks instead of overwriting your edits.

## 0.1.378 — 2026-10-25

- eBay's Size is now always one of the eBay category's own choices, so a listing sized XXL goes to eBay as 2XL and OS as One Size instead of being left empty, and setting eBay's Size to 2XL no longer snaps back to XXL. The same size written another way (XXL, 2XL, 2X) is matched on every marketplace.
- Notes about a marketplace leaving a field empty now have Edit and Ask chat buttons. A required field that is simply empty now says so.

## 0.1.377 — 2026-10-25

- A listing you delisted everywhere from Anteroom now reads Draft in the sidebar, and its marketplace logos go away, even though Vendoo still calls it Active.

## 0.1.376 — 2026-10-25

- List on Vinted uploads the item on Vinted when you confirm it. Send does not list it, and it does not save a Vinted draft.

## 0.1.375 — 2026-10-25

- Depop listings use the description only. The title is no longer repeated at the top.

## 0.1.374 — 2026-10-25

- The Sync button on a listing now syncs your direct listings too: it settles unconfirmed results and checks Poshmark, Mercari, Depop and Sellwild for sales right away. Sales of items you listed directly are now noticed on every marketplace.

## 0.1.373 — 2026-10-25

- Turn off Send to Vendoo in Settings → Listings → Vendoo to hide the button under every listing when you list without Vendoo.

## 0.1.372 — 2026-10-25

- Inventory shows a listing as Active, with its marketplace icons, after Anteroom publishes it. Vendoo can still call that item a draft.

## 0.1.371 — 2026-10-25

- After Depop posts, View opens the public Depop page.

## 0.1.370 — 2026-10-25

- Listing on Depop no longer asks you to check Depop yourself when Depop has already answered. If the save is refused, press List again.

## 0.1.369 — 2026-10-25

- After the photos upload, eBay no longer answers with an inventory error. The extra bit on the photo address is left off, and the packed weight is sent as a number.

## 0.1.368 — 2026-10-25

- eBay photos are sent to eBay's photo address, so List no longer stops with "not found" before the listing exists.

## 0.1.367 — 2026-10-25

- If eBay saves the ship-from ZIP and then says it is unavailable, listing continues. If that location never lands, Anteroom says eBay is temporarily unavailable so you can press List again.

## 0.1.366 — 2026-10-25

- Before you press List, Anteroom holds it off when Poshmark does not offer that size, or when the Depop parcel is not one Depop ships.
- Regenerating a listing saves Poshmark's and Depop's own category on it. Send to Vendoo still uses Vendoo's categories.

## 0.1.365 — 2026-10-25

- Listing on eBay uses the ZIP saved under Settings → Connections → eBay as the inventory location when eBay does not have one yet.

## 0.1.364 — 2026-10-25

- Sellwild lists Pre-Owned Excellent as Like New and Pre-Owned Good as Good.
- A direct list uses Poshmark's or Depop's own category when Vendoo's id is out of date. Send to Vendoo still uses Vendoo's categories.
- Before you press List, Anteroom says when Poshmark will round the price, list one item, or leave a color off. It holds List off for a missing Depop parcel, a Mercari category that still has subcategories, and a required eBay or Etsy field it already knows.

## 0.1.363 — 2026-10-25

- Set eBay's inventory location under Settings → Connections → eBay. Edit inventory location opens that setting, and Anteroom writes the ZIP or place on the general form and on eBay.

## 0.1.362 — 2026-10-25

- Changing the tag size still updates Depop when Depop was using that same size.

## 0.1.361 — 2026-10-25

- Depop size stays on Other when you set it there, instead of snapping back to the tag size.

## 0.1.360 — 2026-10-25

- When Mercari, Depop, Poshmark, or Sellwild signs you out, Anteroom asks you to sign in. Sign in opens that shop in Chrome.

## 0.1.359 — 2026-10-25

- Etsy's when-made year ranges keep moving so vintage stays 20 years old, including after 2029.

## 0.1.358 — 2026-10-25

- Depop uses Other when a brand is missing or not on Depop's list.
- Generated descriptions stay within the shortest marketplace limit, so Mercari, Poshmark, and Depop can take the same description.

## 0.1.357 — 2026-10-25

- A boys size such as XL (18/20) stays on Poshmark's boys scale.
- If you delete a Depop draft, List creates a new one instead of looking for the missing draft.
- Grouped values such as Best Offer and Depop shipping are their own fields. A form no longer shows [object Object].
- Menus with a fixed list of choices can be searched, including Depop's product type.

## 0.1.356 — 2026-10-25

- eBay and Etsy categories for a direct listing come from each site's own category list. The eBay and Etsy sections of the editor show that category and its fields. Send to Vendoo still uses Vendoo's categories and field names.

## 0.1.355 — 2026-10-25

- You can turn on Delist the other marketplaces in Settings → Connections. When something sells, Anteroom takes it off the other places it is still listed. The marketplace it sold on is left alone. This stays off until you turn it on.

## 0.1.354 — 2026-10-25

- The listing status on a thread shows where the item is actually live, including listings you already had on a marketplace, instead of saying not listed for all of them.

## 0.1.353 — 2026-10-25

- Choosing an eBay shipping policy in Settings → Connections saves that choice. Payment, returns, and the ships-from location stay automatic when the account has only one of each.

## 0.1.352 — 2026-10-25

- Detect sales checks your whole shop, including closets with hundreds of listings. Depop and Mercari are read from your sales. Poshmark and Sellwild compare the live closet with what Anteroom still has listed. The shops take turns a few times an hour, with an uneven gap between checks. You hear once when something sells, and only for items Anteroom still shows as listed there.

## 0.1.351 — 2026-10-25

- Before List, the Marketplaces section shows what eBay, Etsy, and Sellwild still need, with Edit and Ask chat, and List stays off until those are filled.
- Etsy listings include tags, materials, the category's own properties, and the return policy you choose in Settings → Connections.
- eBay item specifics use eBay's exact field names for that category. When the account has more than one shipping, payment, or return policy, or more than one location, you choose which one new listings use in Settings → Connections.

## 0.1.350 — 2026-10-25

- Poshmark, Mercari, and Depop sizes, brands, and shipping now come from the options on your signed-in account. A size that does not belong in that category, such as an adult size on a kids' listing, stops the listing before anything is created.
- Mercari and Depop use the ZIP you set in Settings → Listings as the ships-from address.

## 0.1.349 — 2026-10-25

- Each marketplace form shows only its own fields, once each, under the names the marketplace uses. Fields from another marketplace no longer linger after switching tabs, and a marketplace's own category shows as its Category.

## 0.1.348 — 2026-10-25

- eBay now gets the condition you picked: New with imperfections, Pre-owned Excellent, Good and Fair each list as eBay's own clothing grade instead of all becoming "Good". If a category doesn't take that condition, Anteroom says so and lists nothing.
- Depop keeps the condition you picked, so Brand new and Like new no longer go missing or drop to Used - Good.
- Poshmark gets a whole-dollar price, rounded like Vendoo does, and a plain "New" is no longer dropped. An item with no condition stops before anything is listed.
- Etsy's "when made" ranges follow the year, so listings keep working after January 1.

## 0.1.347 — 2026-10-25

- List on a marketplace now runs in the background with its progress shown in the Marketplaces section, and Cancel stops it before it publishes. A queued Send to Vendoo waits until Chrome has finished, instead of failing because Chrome was still busy.
- What Anteroom knows about each marketplace listing is kept on its own, so Clear, Regenerate or an older open window can no longer erase it.
- When a result is unconfirmed, Anteroom checks it by itself after a lost reply, on startup and when Chrome reconnects. Nothing is ever listed by that check. If it still can't tell, look on the marketplace and choose “I checked it myself” or a Mark option.
- A refused eBay listing can be listed again without making a second one: the same item and offer are reused, eBay's own message is shown, and its general color, size and department now fill eBay's item specifics. Missing fields get Edit links and an Ask chat button.
- Etsy explains up front when an item isn't vintage, handmade or a craft supply, finds a draft whose reply was lost, retries an activation that didn't happen, and keeps its photos in step when you change them.

## 0.1.346 — 2026-10-25

- Listing directly on Poshmark, Mercari, Depop and Sellwild is sturdier: a slow or busy marketplace is asked again only when nothing could be listed twice, a stopped Poshmark listing cleans up its unlisted post, and Mercari no longer needs a reconnect when its sign-in refreshes.
- When a marketplace refuses, Anteroom says why in plain words and shows the marketplace's own message: signed out, a bot check, too many requests, or the exact fields it still needs (such as Depop's brand or parcel size).
- Depop descriptions are kept within Depop's 1,000-character limit.

## 0.1.345 — 2026-10-24

- Listing fields are grouped into sections — Pricing, Condition, Item, Size & fit, Color & material, Shipping, Inventory and More details — each showing how many are filled. Required fields come first.

## 0.1.344 — 2026-10-24

- Settings → Connections opens on Marketplaces. Each marketplace has Detect sales. Turn it off to stop new sale notices there. Nothing is taken down until you choose.

## 0.1.343 — 2026-10-24

- Delist everywhere ends the eBay listing. Mercari and Depop stay marked delisted when those sites have already taken the item down.

## 0.1.342 — 2026-10-24

- Poshmark original price is always 0.

## 0.1.341 — 2026-10-24

- On a live eBay, Etsy, or Poshmark listing, **Update…** writes the listing saved in Anteroom onto that listing, after you confirm. It changes the one that is already up.

## 0.1.340 — 2026-10-24

- Non-vintage Etsy items use a year range for when they were made. Made To Order is no longer selected for an item that already exists.

## 0.1.339 — 2026-10-24

- Send eBay offers from Marketplaces → eBay → Offers. Settings → Connections keeps the eBay sign-in for sale alerts.

## 0.1.338 — 2026-10-24

- Settings → Connections has a **Chrome sign-in** for Depop, Poshmark, Mercari, and Sellwild. Anteroom shows who is signed in and when that sign-in expires, and asks you to sign in again when it expires or is about to. The cookies and tokens stay in Chrome.

## 0.1.337 — 2026-10-24

- The marketplace list no longer includes JSON, and it no longer says "Not listed" on every row. A status only appears when a marketplace needs you, such as Unconfirmed or Not eligible.
- Send to Vendoo stays quiet until the listing can actually be sent, and says how many issues are in the way. Fix in chat handles those. Filling empty fields is a separate button.
- List… is the only step onto a marketplace, including eBay. One confirmation creates the live listing. There is no save-draft or publish step.

## 0.1.336 — 2026-10-24

- A listing now opens like Vendoo: the marketplaces run down the left, and the form for the one you select is on the right. **General** is the photos and the shared fields. Each marketplace form shows every field that listing needs — title, description, price, brand, condition, size, category, and that marketplace's own fields — with what's already filled in, so you can check it before listing. List, Publish, Delist and Mark as listed sit with that form. The Input and Forms tabs are gone. The listing panel starts wider so the form has room beside the list, and you can drag it wider.

## 0.1.335 — 2026-10-24

- Each marketplace in the **Marketplaces** section now has its own **⋯** menu: List or Publish, Delist, and Mark as listed, sold or not listed. Marking changes only what Anteroom records, never the marketplace, so you can fix a listing Anteroom got wrong. Mark as listed asks for the listing link; Anteroom then treats that listing as live there, can delist it, and matches eBay and Etsy sales to it. The delist checkboxes are gone; Delist everywhere stays when more than one listing is live.

## 0.1.334 — 2026-10-24

- Listing and delisting now live in one **Marketplaces** section at the top of a listing's Input tab. Each marketplace has one row with a clear status (Not listed, Draft saved, Live, Sold here, Deleted) and only the actions that apply, with delist checkboxes on live listings. Etsy and Sellwild settings, errors and the Etsy eligibility note appear in their own row instead of long explanations and banners. Sellwild's categories are searchable, and the Forms tab starts straight at the fields.
- Nothing to fill in to list: Sellwild's category and condition come from the listing itself (its Poshmark, Depop and general categories, title and condition), shown in the row with **Change** if you want another. Etsy uses default shipping and processing profiles you choose once in Settings → Connections, with each listing's own package weight and size. A sold item is no longer offered for listing elsewhere.

## 0.1.333 — 2026-10-25

- Etsy, Poshmark, Depop, and Sellwild no longer have a Marketing tab. Only eBay keeps one, since its marketing tools connect to eBay directly. Ad spend you already recorded still counts in Analytics.
- List on Poshmark in one step. On the listing, choose **List…** on Poshmark and confirm: Anteroom creates the live listing with its category, size, condition, brand, colors, style tags, original price and Smart Sell minimum, without a Poshmark draft and without opening a tab. A listing Poshmark refuses is removed so you can fix it and try again.

## 0.1.332 — 2026-10-24

- Delist an item from its marketplaces in **Live listings** on the listing. Pick marketplaces, or choose **Delist everywhere**, and confirm. Anteroom deletes the listing on Etsy, Poshmark, Mercari and Depop, ends it on eBay (eBay has no delete), and delists it on Sellwild. It works for items listed through Vendoo too, and never touches the marketplace where the item sold. No marketplace tab opens.
## 0.1.331 — 2026-10-25

- Poshmark, Depop, Sellwild and Etsy now look like the eBay tab: the same heading, tab bar, and cards, each in its own marketplace color. Poshmark, Depop and Sellwild get a Dashboard with your sales, revenue and profit for any dates, and a Marketing tab.

## 0.1.330 — 2026-10-24

- Publish to Sellwild without opening a tab. Pick a Sellwild category and condition in **Marketplace drafts** (Anteroom suggests both), save in Anteroom, then confirm **Publish…**. Anteroom creates the listing with your signed-in Sellwild account, uploads the photos and activates it, once. It needs a package weight and size, and a ship-from address saved on Sellwild.

## 0.1.329 — 2026-10-24

- Save drafts straight to Poshmark, Mercari and Depop from **Marketplace drafts** in a listing, without opening any marketplace tab. Anteroom uses your signed-in Chrome in the background, reads each saved draft back to check it, and only opens a tab when you connect or reconnect a marketplace. Publish to one marketplace with a separate confirmation; it is never queued or retried.
- Mercari drafts include the listing's Mercari category, condition, zip code and package weight, with buyer-paid shipping. Add a package weight before saving to Mercari; pick brand, size and shipping option on Mercari.
- Save Etsy drafts and photos through the official Etsy API, choosing your shipping and processing profiles, and review the saved draft before confirming publication.
- Keep Sellwild drafts in Anteroom, review the prepared form in Chrome, and publish only after a separate confirmation. Listings held by Sellwild show as in review.

## 0.1.328 — 2026-10-25

- Removed the Queue page from navigation. Approved Sends still wait their turn and save drafts in the background; progress stays visible on each listing.
- Replaced the separate Marketing tab with marketplace-specific tools, sale calendars, and ad history. Inventory discount suggestions are in Analytics.
- Added an Etsy dashboard under Marketplaces with live shop metrics, orders, shipping status, and listings. Etsy sales planning and ad imports are in its Marketing tab.

## 0.1.327 — 2026-10-24

- Choose eBay or Etsy from the Marketplaces hub. Keep eBay draft details when switching channels, and open Etsy sale alerts and Shop Manager from one place.

## 0.1.326 — 2026-10-24

- See eBay order proceeds and matched item costs using the permissions already available to Anteroom. Grant all workspace permissions together, and load payment disputes correctly.

## 0.1.325 — 2026-10-24

- Preview eBay offers in Settings → Connections, set a minimum price for each item, and choose to send now or enable automatic offers while Anteroom is running. Offers use live eBay prices, and uncertain sends pause for a Seller Hub check.
- Open the eBay workspace for earnings and item costs, traffic, buyer messages, orders, refunds, discounts, ads, listing drafts, and active comps. Review and confirm each account change; publishing remains a separate choice.
- Find eBay tasks more easily with a clearer dashboard, readable forms, named email audiences, and a separate review screen. Entered details stay in place when you change a listing selection or item specifics.

## 0.1.324 — 2026-10-24

- T3 Code is now credited in the README, and its copyright and license notice is included with the app.

## 0.1.323 — 2026-10-24

- Keep your ChatGPT sign-in across app updates and restarts, and stay signed in when a temporary connection or service error interrupts session renewal.

## 0.1.322 — 2026-10-24

- New: sale alerts. In Settings → Connections → Sale alerts, connect your eBay account (Etsy once Etsy approves Anteroom's app) and Anteroom hears about a sale the moment it happens, even before Vendoo does. Your Mac shows a notification, and the listing shows which other marketplaces it's still on, with a button to open it in Vendoo and delist it there. Vendoo still does all the listing and delisting.

## 0.1.321 — 2026-10-24

- The Chrome extension no longer runs on etsy.com. It never filled Etsy's own site, and Etsy listings still go through Vendoo's Etsy section exactly as before.

## 0.1.320 — 2026-10-24

- The Usage button at the bottom of the sidebar now opens its own Usage page, like Analytics and Marketing, instead of jumping into Settings. Click it again to go back. Usage is no longer a section in Settings.

## 0.1.319 — 2026-10-24

- Reading measurements from photos with Cursor no longer fails with "database is locked" when several listings are read at once.

## 0.1.318 — 2026-10-24

- The Inventory and Vendoo sync buttons are gone from the bottom of the sidebar. Sync from Vendoo now lives in Settings → Data (and still on Analytics).

## 0.1.317 — 2026-10-24

- Grailed categories like Menswear › Outerwear › Light Jackets are saved and reused again instead of being refused as "incompatible" in the logs.

## 0.1.316 — 2026-10-24

- A Usage button now sits along the bottom of the sidebar with the other buttons. It opens Settings → Usage, so you can check how much of your plan is left without digging through Settings.

## 0.1.315 — 2026-10-24

- Etsy only allows vintage (20+ years), handmade, craft supplies, and digital items, and it removes modern resale. Send to Vendoo now leaves the Etsy form empty for modern resale items, so Etsy never shows as ready for them in Vendoo, and the listing says "Not sent to Etsy: modern resale items aren't allowed there." Vintage, handmade, supply, and digital items go to Etsy as before.
- Relist reminders no longer ask you to relist a modern resale item on Etsy.
- Analytics has a new "Not allowed on Etsy" list: modern resale items still live on Etsy, each with a link to open it there, so you can delist them yourself before Etsy does. Anteroom never delists anything for you.
- Vintage items now reach Etsy with their real decade. Before, Anteroom sent every item to Vendoo's Etsy form as made in 2020–2026, so a 1990s piece looked brand new to Etsy.

## 0.1.314 — 2026-10-24

- Running several listings at once is much lighter on your Mac. Anteroom no longer re-reads its whole category catalog after every send or sync, opens faster after a restart, and stops re-shrinking the same photos when you regenerate.
- With Claude or Cursor, Anteroom keeps their helper programs running between steps instead of starting a fresh one for every step, so many listings can generate together without bogging down your Mac. With ChatGPT, Anteroom keeps its connection open, so each listing finishes a little sooner.

## 0.1.313 — 2026-10-24

- The app is now called Anteroom, with a new doorway icon. It updates itself as usual and moves to Anteroom.app in Applications. Your listings, photos and settings come along to the new Anteroom data folder, and the Chrome extension keeps working without being loaded again. If you pinned the app to the Dock, pin Anteroom again after the update.

## 0.1.312 — 2026-10-24

- In Inventory, your open listings now show as tabs in the top bar, so they no longer overlap the title and the listing starts right under the bar.

## 0.1.311 — 2026-10-24

- The top bar now blends into the window like T3 Code's: the listings sidebar, the main pane and the right panel each run to the top edge in their own colour, and the page title sits in the main pane.

## 0.1.310 — 2026-10-23

- Sizing checks no longer flag a listing just because its tag writes the size another way. A tag reading Large, LARGE (12/14), 2X, XXL or X-Large now matches L, 2XL or XL, and photos where no size could be read are no longer counted as a different size. The business assistant's sizing counts shrink to the listings that really disagree.

## 0.1.309 — 2026-10-22

- Studio stops asking for your Keychain password every time it opens. Updates used to leave files from older versions inside the app, so macOS no longer recognised it as the app you had allowed. Updates now replace the app whole. The update that brings this fix is still installed the old way, so you may be asked once more after it.

## 0.1.308 — 2026-10-22

- The business assistant now uses far less of your Claude plan on each question. It used to read every listing and every sourcing box each time. Now it reads a short summary of your shop: your totals, your best brands and categories, the listings that have sat longest, your latest sales and the 15 best boxes. When a question needs more, such as ranking every box or the details of one listing, it looks those up first. Its answers are as complete as before and usually start sooner.

## 0.1.307 — 2026-10-21

- On your phone, every page has one header with a menu button at the top left that opens all of Studio's pages. A listing now shows Chat and Listing as two tabs under its title, so the chat gets most of the screen.
- Inventory on your phone scrolls as one list. Select sits at the top, and in Select mode tapping a listing ticks it. Each listing's Rename and Delete are behind its ••• button.
- Typing on your iPhone no longer pushes the page away: the header stays put and the message box sits just above the keyboard. Return adds a new line; the send button sends.
- To reorder or delete a photo on your phone, tap it and use Earlier, Later or Delete in the photo viewer.
- Buttons, menus and rows on your phone are big enough to tap, text boxes no longer zoom the page, and the Queue, ad spend, Logs, Usage and setup guide fit the screen.

## 0.1.306 — 2026-10-21

- Ask the assistant whether a Sourcing box is worth buying and it now looks at the box's own photos, and frames from its video, on the store's page right then, before it answers. You get Buy, Maybe or Skip for each box, with the reasons: brands it could see on tags, condition, sizes, season and weight, how much of the box the photos actually show, and any red flags such as stock photos or a single photo for a big lot. It says which boxes it really saw photos for. A box whose photos would not load counts as not viewed, never as "looks fine". Nothing is downloaded to your Mac.
- Box links from the assistant are the real ones from the Sourcing tab. It no longer makes a link up from a box's title, and any link Studio did not give it is removed from the answer.
- When the assistant looks something up and nothing matches, or the lookup fails, it is told so and says so, instead of quietly guessing.

## 0.1.305 — 2026-10-21

- A question you send while the assistant is still answering is no longer lost: it waits under the answer marked Queued and sends as soon as the answer finishes. You can remove it before then.
- The assistant no longer gets stuck looking busy after a reply when Studio is busy saving something else in the background.
- The chat stays on the newest line while the assistant thinks and writes, on the phone too, and stays exactly where you left it when you scroll up to read. Listing chats get the same fix.
- Answers come back faster: the assistant reuses what it already read about your shop for a couple of minutes (refreshed the moment a listing, sale, box or sourcing check changes), and Claude reuses the shop details it already read for follow-up questions instead of reading them all again.
- "About your business" and the facts the assistant remembers moved to Settings → Assistant, where you can edit the note and remove any fact.
- The "Clear conversation" button is gone. Start a new chat for a fresh start, or delete a chat from the sidebar.

## 0.1.304 — 2026-10-21

- A listing no longer fails with "ebay_specifics.unitQuantity: Input should be a valid string" when the AI writes a number like Unit Quantity 1 without quotes. Numbers in eBay, Depop and Etsy specifics are now read as text.

## 0.1.303 — 2026-10-21

- The model picker in the chat box now works like T3 Code's: providers down the left with a Favorites star at the top, a "Search models..." box, each model with its provider underneath, and ⌘1–⌘9 to pick one. Star a model to keep it under Favorites on every Studio you use. Effort moved behind the "…" button and only lists what the chosen model supports.
- ChatGPT, Claude and Cursor now show T3 Code's logos everywhere, and Xiaomi MiMo's M is drawn to match.
- New Settings → Usage shows how much of each subscription is left and when it resets: ChatGPT's session and weekly limits, Claude's session, weekly and per-model limits, and Cursor's monthly pools. Xiaomi MiMo doesn't report usage, so it says so. Type /usage-limits in the chat box to see the current provider's.

## 0.1.302 — 2026-10-21

- The assistant now sees every box on the Sourcing tab, not only the buy list: each box's store, title, link, price, shipping, piece count, what's in it, resale estimate, projected profit and return, and how far it misses your minimum return when it does.
- When the buy list is empty, the assistant says why, for example how many boxes reach your minimum return and which check stopped the rest, and warns you when the box data is old or your settings changed since the last check.
- Ask the assistant to rank the boxes against what you sell: it sets each box beside your own sales of that kind of piece over the last year (how many, average price, margin, days to sell) and your sales by category.

## 0.1.301 — 2026-10-21

- Your listings stay on the left while you talk to the assistant. Its chats moved to a panel on the right, which you can hide from the top bar or resize. On a phone, the chats button at the top opens them.
- The left sidebar opens wide enough to show every button along the bottom. If you dragged it wider, it keeps your width.
- The buttons along the bottom follow your day: Assistant and Inventory first, then Vendoo sync, Sourcing and the Queue, then Analytics and Marketing, with Settings and updates last. Each one shows its name when you point at it.

## 0.1.300 — 2026-10-20

- MiMo’s icon is the M from Xiaomi’s logo, so you can tell it apart next to ChatGPT, Claude, and Cursor.

## 0.1.299 — 2026-10-20

- The business chat remembers facts about how you run the shop. They stay when you start a new chat, and it updates one when you correct it. About your business shows them, and you can remove one that is wrong.

## 0.1.298 — 2026-10-20

- The sync time on a listing stays on screen. When the header is full, it wraps onto the next line instead of being cut off.

## 0.1.297 — 2026-10-20

- The bottom status bar is gone. The version is in Settings → General → About, and whether the extension is connected is in Settings → Connections.

## 0.1.296 — 2026-10-20

- The thread list on the left is black, the same surface T3 Code uses.

## 0.1.295 — 2026-10-20

- The listing list no longer has a Settled section or a settle button. Sold listings stay under the Sold filter.
- The status bar no longer repeats the model. The model is chosen in the chat.

## 0.1.294 — 2026-10-20

- The listing panel no longer has a Fields tab. Input and Forms sit next to Open listing and Regenerate, and marketplace fields are edited on Forms. Hidden fields are still restored in Settings.
- Studio opens on the business assistant. Each of its conversations is a thread in the sidebar, separate from inventory.
- The model menu shows one current model from each family instead of every model the provider offers. The full list is still in Settings → Providers.
- The business assistant opens like its own chat: a new conversation in the middle, past chats in the sidebar, and Inventory is how you get back to listings.

## 0.1.293 — 2026-10-20

- Cursor generates listings faster. It keeps one connection open instead of starting a new one for every step, category picks and JSON fixes use the lightest reasoning, and sold-comps search stops after eight lookups.

## 0.1.292 — 2026-10-21

- Chat follows a reply while it is being written, then folds the work into a "Worked for…" line you can open. A button brings you back to the latest message.
- You can attach photos in chat, pick the model and effort from the message box, and the business assistant uses this same chat.

## 0.1.291 — 2026-10-21

- The rest of Studio matches the new look: sidebar, settings, providers, queue, analytics, marketing, sourcing, and the listing editor.
- Toasts, confirmations, empty screens, and loading placeholders use that same look.

## 0.1.290 — 2026-10-21

- Listings generate faster: sold comps, active listings, categories and each marketplace's fields now run side by side, and comp research starts from a quick first look at the photos instead of waiting for the full read.
- Studio keeps how long each step of a listing took, so slow steps are easy to spot.
- Brave search stops trying for the rest of the month once its quota runs out, runs alongside the other comp searches, and uses at most 4 searches per listing.

## 0.1.289 — 2026-10-21

- Fields for marketplaces you turned off in Settings, like Grailed and Shopify, no longer show up after you send to Vendoo.
- "Ask chat for fields" no longer counts package weight when the listing already has one, and no longer asks for a SKU or second color you left blank on purpose.

## 0.1.288 — 2026-10-21

- Fixing a listing's category from chat now sticks. Before, the "Category must be a terminal Vendoo path" error came back no matter how many times you asked.
- Categories read from a Vendoo draft keep their " > " steps instead of running the words together.

## 0.1.287 — 2026-10-20

- Boxes you bought now grade each box and store like a supplier: average sale, how many sold for $35 or more, how much sold within 30, 60 and 90 days of buying, and profit per $100 spent.
- Record how many pieces in a box weren't worth listing. Their cost is spread over the pieces that sell, so cost per piece and profit reflect what the sellable pieces really cost.
- Analytics shows a new Sales by price section: how your sales split across under $20, $20–$34, $35–$59 and $60 and up.

## 0.1.286 — 2026-10-20

- eBay and Poshmark no longer take lowball offers on their own. eBay accepts offers at $2 under your price, turns down anything more than $4 under, and sends the rest to you; Poshmark Smart Sell uses the same $4-under floor. Before, eBay auto-accepted 40% of the price and Poshmark went as low as $5.

## 0.1.285 — 2026-10-20

- Fixing a listing's category from chat now sticks. Studio was saving the Vendoo category with the arrows between levels missing, so "Category must be a terminal Vendoo path" kept coming back.

## 0.1.284 — 2026-10-20

- A mixed box (sold by the pound) now explains its sales list correctly: it is priced from the median of everything you sold in the last 90 days, and the list shows your most recent sales of any kind. Before, it said those sales came from a marketplace search for that kind of piece.

## 0.1.283 — 2026-10-19

- Suggestions now put the 60+ day listings worth relisting first: ones like what sold in your shop in the last 60 days (same brand or category), then ones in the season buyers are shopping for now, then the oldest. Out-of-season items sink to the bottom. Each card says why, for example "8 like it sold · In season".

## 0.1.282 — 2026-10-19

- Measurements read from photos now round to the nearest half inch, so you get whole numbers or .5 instead of .25 or .75.

## 0.1.281 — 2026-10-19

- Fewer "Python wants to use your confidential information" Keychain password prompts. Studio's own checks were reading your Keychain every time they ran; they now use a throwaway one and leave yours alone.

## 0.1.280 — 2026-10-18

- Opening, refreshing or updating a listing you already sent no longer hangs for 45 seconds before showing Vendoo's copy. Studio was throwing away Vendoo's answer for listings whose send had finished.
- If a Send to Vendoo is cut off partway (Chrome reconnects, or Studio restarts or closes the window), Studio now starts it again once by itself and picks up the same draft. You only need to click Send again if it is cut off a second time.

## 0.1.279 — 2026-10-16

- Fixed a test that sometimes failed at random because Sourcing kept checking suppliers in the background while the tests ran. Nothing changes in the app itself.

## 0.1.278 — 2026-10-16

- Behind the scenes, the chat panel is split into smaller parts so it is easier to fix and extend. Chat works exactly as before.

## 0.1.277 — 2026-10-16

- Behind the scenes, the listings sidebar is split into smaller parts so it is easier to fix and extend. It works exactly as before.

## 0.1.276 — 2026-10-16

- Sourcing now shows each supplier's five best boxes on every check, even when few pass. Boxes that pass every check come first, then the closest misses, and each one says what it falls short on.
- Thrift Vintage Fashion boxes that earn free shipping keep the sell-through they were picked with. Before, the buy list could show them below your return target.
- Your measured cost per piece no longer counts shipping your buyers paid for, and more than one box of a kind is allowed when your selling window is long enough to sell them.

## 0.1.275 — 2026-10-16

- Behind the scenes, the code behind the Fields panel is reorganized so it is easier to fix and extend. Fields work exactly as before.

## 0.1.274 — 2026-10-16

- Behind the scenes, the listings sidebar's code is reorganized so it is easier to fix and extend. The sidebar works exactly as before.

## 0.1.273 — 2026-10-16

- Behind the scenes, the chat panel's code is reorganized so it is easier to fix and extend. Chat works exactly as before.

## 0.1.272 — 2026-10-16

- Behind the scenes, the part of Studio that builds your Vendoo drafts is reorganized so it is easier to fix and extend. Drafts are saved exactly as before.

## 0.1.271 — 2026-10-16

- Analytics no longer says sales are missing details when Vendoo's Missing Sale Details filter is empty. Studio now flags the same sales Vendoo does, so every sale it lists has something you can fill in on Vendoo.

## 0.1.270 — 2026-10-16

- Open listing no longer sits on "Opening…". It was holding one of Studio's database connections while it waited for Chrome, so it stalled whenever Studio was already busy; it now lets go first.

## 0.1.269 — 2026-10-15

- iPhone HEIC photos dragged in from Finder or the Files app are now saved as JPEGs, so the AI can read them and their thumbnails show. Before, the AI received a file it couldn't open and found no details.

## 0.1.268 — 2026-10-15

- When the AI answers without describing your photos — for example because its model can't see images — the error now quotes what it said, so you know to pick a different photo model.

## 0.1.267 — 2026-10-15

- Settings → Logs has a new Errors list showing the warnings and errors Studio hit while open, with details you can expand. The log file now stamps each one with the time.
- When Cursor fails to read photos, the error now gives Cursor's reason instead of just a run ID.

## 0.1.266 — 2026-10-15

- When photos can't be read, the error now says why — for example an invalid API key or a plan out of usage — instead of only "Photo analysis failed."
- Adding just a Cursor (or any one) AI key is enough: Studio uses it for photos and listings even if ChatGPT is still set as Primary and isn't signed in.

## 0.1.265 — 2026-10-15

- Studio no longer freezes for several seconds when the next send in line starts while it is busy saving, and a send can no longer be started twice at once.

## 0.1.264 — 2026-10-15

- Settings has a new Help section with short step-by-step guides for creating listings, uploading a box, sending to Vendoo, regenerating, marking down stale listings, sourcing boxes, Analytics, connecting Chrome and backups.

## 0.1.263 — 2026-10-15

- A send or fill that stops responding no longer holds up your other listings. After 10 minutes of silence, or right away if Studio was closed mid-send, Studio stops it, marks it failed with a note, and starts the next send in line.

## 0.1.262 — 2026-10-15

- **Settings → Logs → Live requests** now shows everything about each Vendoo call. Click a request to see its full URL with the query string, the request and response headers, and both bodies, pretty-printed. Tokens, API keys, cookies, and upload signatures are still masked.

## 0.1.261 — 2026-10-15

- Mark down several stale listings at once: pick them in Suggestions or the sidebar, review a suggested lower price for each, change or skip any, and apply them together. The new prices stay in Studio until you press Update Vendoo on each listing.

## 0.1.260 — 2026-10-15

- **Read from photos** works in the installed app. It showed "Internal Server Error" for every listing because the app was missing part of the image library the yardstick reader needs. If it can't load, it now says so in plain words.

## 0.1.259 — 2026-10-15

- **Read from photos** is now in the Regenerate review window too, so listings you already saved can have their blank measurements filled from their yardstick photos before they're rewritten. Filled fields are outlined until you change them, and anything you typed stays.

## 0.1.258 — 2026-10-15

- Bulk upload has a **Read from photos** button. It reads the yardstick in each item's photos and fills the blank measurement fields, outlined so you can check them before creating the drafts. Measurements the photos can't settle (usually rise and sleeve) stay blank and are named under the item. Anything you typed stays as you typed it.

## 0.1.257 — 2026-10-15

- The browser responds faster to taps, typing and swipes on your phone, and Back and Forward buttons let you retrace your browsing.

## 0.1.256 — 2026-10-15

- On phones, the listing title and navigation now have room to fit, listing tabs keep their close buttons visible, and chat, settings and dialogs stay within the screen.

## 0.1.255 — 2026-10-14

- Studio stays quick with a large inventory. Refreshing the listing sidebar used to tie Studio up for over a second each time, so with a few listings open, Send to Vendoo could sit on "Updating…" and listings could hang on "Loading..." while everything waited its turn. The sidebar now refreshes about ten times faster.

## 0.1.254 — 2026-10-14

- Pressing Cancel on a send that had just finished no longer shows "Job is already completed" as an error on the listing, and no longer offers to send that message to chat as something to fix. The listing simply shows the finished send.

## 0.1.253 — 2026-10-14

- The sidebar's Not listed filter can now be pointed at a marketplace: turn it on, tick eBay, and you see everything that is not on eBay yet. Tick more than one to see what is missing from any of them, and combine it with labels, status and the other filters.

## 0.1.252 — 2026-10-13

- Studio no longer freezes on "Loading..." while it checks your Vendoo inventory in the background. Opening a listing during a sync could leave the chat, photos and every other panel waiting for minutes; they now load straight away.

## 0.1.251 — 2026-10-13

- The Assistant can now change listings for you. Ask it to mark down stale stock, fix costs, relabel a batch, move listings to a box, or reword a title, and it shows every change as before and after under its answer. Nothing is saved until you press Apply, and Dismiss throws the proposal away.
- Ask it to fix sizing. It now sees which listings have a different size on one marketplace form than another, a title without the size, or a size that disagrees with the tag in your photos. Setting the right size updates every form and the title together, and the proposal shows each form's old and new size.
- Applied changes are saved in Studio as a new revision of each listing, so you can restore the old one from the listing's history. A listing already on Vendoo keeps its old values there until you send it again; the Assistant still never sends or publishes anything.

## 0.1.250 — 2026-10-13

- The bulk upload window and the review window before a rewrite no longer close when you click outside them or press Escape. They close from the new x in the corner, or Cancel, so a stray click cannot throw away the measurements you typed.
- You can rotate photos in both windows: hover a photo and use the arrow in its corner, or click it to enlarge and rotate left or right there.
- You can remove a photo in both windows from the x in its corner. A listing always keeps its last photo.

## 0.1.249 — 2026-10-13

- A plain size like 28 now goes to Depop as 28, not 28". The inches option is only picked when the listing's size says inches (28", 28 in.), or when the marketplace has no plain 28 to pick.

## 0.1.248 — 2026-10-13

- Mercari gets the right waist size on jeans. A size 26 was landing on Mercari as 36 in.; it now lands on 26 in.

## 0.1.247 — 2026-10-13

- Depop no longer gets a made-up size when it does not offer the listing's size. A juniors 15 was landing on Depop as a 24" waist. Studio now leaves Depop's size for you to pick and tells you it could not match it.

## 0.1.246 — 2026-10-13

- Depop gets the size the listing says. A size 14 was landing on Depop as a 12 (and a 12 as a 10, an 8 as a 6, and so on) because Depop numbers its sizes behind the scenes and Studio was reading the listing's size as that number instead of as the size shown in the dropdown.

## 0.1.245 — 2026-10-13

- Send to Vendoo no longer fails with "Read draft version returned 404" when Vendoo takes a moment to save a new draft. Studio now waits for the draft to appear, and if it still has not, says so and picks up the same draft on the next Send instead of making a second one.
- When a linked Vendoo draft is gone, the error now says that in plain words instead of showing a database path.

## 0.1.244 — 2026-10-13

- A regenerated listing is no longer replaced by the old Vendoo copy the next time Studio checks Vendoo. This was putting back the old condition (Poshmark showed Like New, Depop Used - Excellent), the old brand and description, and dropping fields the regenerate had filled, like Facebook's Shorts Length.
- Facebook now has Allow Offers turned on, with the Minimum price set to half the price.

## 0.1.243 — 2026-10-13

- Photos can be rotated. Hover a photo and click ↻ to turn it right, or open it and use ↺ / ↻. The saved photo itself turns, so Vendoo, the marketplaces and listing generation all get it the right way up.

## 0.1.242 — 2026-10-12

- Analytics ranges now read as This week, This month, This year, Last 7, 30 and 90 days, Last 12 months and All time, and a new Custom range lets you pick any From and To dates. Ad spend follows the custom dates too.

## 0.1.241 — 2026-10-12

- Marketing's profit-after-ads card now says what it is: your profit across every marketplace, less your ad spend, with both figures shown. Each marketplace's ad card also shows that marketplace's own profit after its ads.

## 0.1.240 — 2026-10-12

- Analytics can now show sales for the week to date (from Monday), month to date and year to date, alongside the rolling 7, 30 and 90 day views.

## 0.1.239 — 2026-10-12

- Marketing → Ads can take Etsy's stats CSV: download it from Etsy Ads and press Upload Etsy Ads CSV instead of typing the figures. Each day with activity becomes an entry, and uploading a newer export replaces those days.

## 0.1.238 — 2026-10-11

- Sourcing now sets itself up from your sales. Your cost per sold piece (what shipping out your pieces really costs you) and how long you sell for (how long your pieces take to sell) follow your own history, next to your sell-through and fees, so you can open Sourcing and see recommended boxes without touching a setting. Type your own number in More options to take one over.
- The "Most to pay per piece" limit is gone. Sourcing no longer leaves boxes out for costing more per piece than a number you set; the return target and the lower-sales test still decide.

## 0.1.237 — 2026-10-11

- Update Vendoo no longer hangs on "Reading the Vendoo draft…". Checking Vendoo, pulling a draft and opening a listing's fields were holding on to Studio's database connections while they waited for Chrome, so a few slow checks left everything else waiting; they now let go first.

## 0.1.236 — 2026-10-11

- Listings no longer sit on "Loading..." for half a minute. Open live previews and price-drop searches were holding on to all of Studio's database connections, so everything else had to wait; they now let go straight away.

## 0.1.235 — 2026-10-12

- Sourcing's selling fees now follow your own sales. Once you have 30 recorded sales in the past year, the fee rate is what those sales actually paid, and it updates itself on every check. Typing a rate yourself switches this off; tick "From your recent sales" to turn it back on.
- The share of pieces you plan to sell now follows the sell-through rate Analytics shows for your last 12 months, once you have 30 sales. Typing a percentage yourself switches this off.
- Sourcing has a new "Most to pay per piece" limit under More options. A box is left out when its price plus shipping, divided by the pieces you can sell, is above it. Leave it empty for no limit.
- Sourcing's estimates are now checked against what you actually sell for. When your own sales of a kind of piece ran lower than the marketplace listings (yours: about half), marketplace prices are scaled down to match, and the page says so. Prices taken from your own sales are never scaled.
- Cost per piece is now charged on the pieces you plan to sell, in the plan and in the lower-sales test alike. Before, the plan charged it on every usable piece and the test only on sold ones, so the two disagreed. Break-even sales follow the same rule.
- Mixed-clothing and accessories boxes, which can't be searched piece by piece, are now priced from what your own sales of any kind sold for in the last 90 days.
- Each kind of piece uses its own sell-through from your sales and listings (blended toward your overall rate until there are 10 pieces), and Studio can recommend more than one box of a kind while the planned sales fit your monthly pace less the pieces you already have listed. Boxes of a kind you already hold plenty of are labelled as such.
- Sourcing researches more kinds of box per check (60) and starts with the kinds that unlock the most boxes.

## 0.1.234 — 2026-10-12

- Regenerating from the sidebar now opens a review first: each listing's photos (drag to reorder), SKU, COG, labels and measurements, filled in from what is saved, so you can check and fix them before anything is rewritten.

## 0.1.233 — 2026-10-12

- A listing's age now counts from its oldest live marketplace, so bulk-listing to one marketplace no longer makes items that are 60+ days old on the others look new in the stale filters, sorting and suggestions.

## 0.1.232 — 2026-10-12

- Skirts now have their own measurements (waist, hip, length) in Item Details and in the bulk upload measurement grid, and a folder with "skirt" in its name starts on Skirt.

## 0.1.231 — 2026-10-12

- Discard unsent edits from the editor header to put a listing back to exactly what Vendoo has, for example after regenerating by mistake.

## 0.1.230 — 2026-10-12

- Suggestions now flag an active listing as stale only once it has been up for 60 days or more. Listings between 30 and 59 days old no longer show up in the Suggestions list.

## 0.1.229 — 2026-10-11

- The browser now works from your phone. The Vendoo draft shows in a phone-sized layout that fills the screen instead of a shrunken desktop page, and you drive it with your finger: tap to press, drag to scroll.
- A new **Keyboard** button in the browser opens your phone's keyboard so you can type into the field you tapped.

## 0.1.228 — 2026-10-11

- Studio opens much faster on a phone or a slow connection. Everything it sends is now compressed, which cuts the first load and pages like Sourcing to roughly a quarter of the size.
- Opening Sourcing, Analytics, Marketing, the Assistant or Settings no longer shows an empty screen while the page arrives: it says "Loading…", and the pages are fetched ahead of time so a tap usually opens them straight away.
- Fixed Studio on a Mac re-checking every piece of the interface with the server each time it opened, instead of keeping what it already had.
- Sourcing finds sold prices again. It was getting none, because the AI search it relied on is blocked by eBay and Mercari. Prices now come from your own sales first, then eBay sold listings read through your connected Chrome, then Poshmark sold listings. Each box shows which of those its price came from.
- Sourcing asks for three things up front: budget, ZIP and minimum return. The selling window, your selling assumptions and Raghouse VIP moved under "More options", with shorter labels.

## 0.1.227 — 2026-10-10

- Sourcing leaves out reported sales that don't match the box: a different garment, a bundle or lot, or new with tags no longer count toward a box's resale estimate. Saved research is rechecked the same way.

## 0.1.226 — 2026-10-10

- The Assistant no longer fails with "Load failed" when your phone locks, you switch apps, or the connection drops while it is answering. Studio keeps writing the answer on its own, and the page reconnects and picks it up, including after you leave the Assistant and come back.
- Your question no longer shows twice while the Assistant is answering.
- Stop now stops the answer in Studio and keeps what was written so far.

## 0.1.225 — 2026-10-10

- The Assistant now knows more about each listing: its size, condition, colour, labels, SKU and which marketplaces it is listed on, so you can ask things like "which sizes sell fastest?" or "what is only on eBay?".
- It sees every time you changed an asking price in Studio, so it can tell you whether your price cuts are moving stock.
- New "About your business" note under the Assistant's message box. Write your goals, the profit you want per item, what you will not source, and it is kept in mind on every question.
- Listings the Assistant names are now links: click one to open it.
- The Assistant can look things up before it answers, including listing descriptions, each marketplace's fields, and listings that did not fit in a very large shop. You see "Looking up…" while it does. It still only reads.

## 0.1.224 — 2026-10-10

- After an update, a browser that had Studio open (your phone over Tailscale, for example) could keep showing the old interface against the new version, which is why PaperCrane was missing from the supplier cards. The page shell is now re-checked on every load, and an interface that is behind the backend reloads itself once.

## 0.1.223 — 2026-10-10

- New Assistant page: a chat about your business as a whole, separate from any listing's chat. Ask things like "which brands make me the most profit?", "what has sat longest and what should I do with it?" or "which boxes paid off?". Each question is answered from everything Studio holds right now: every listing, your sales and profit, the boxes you bought, the buy list, ad spend, sale events and sourcing checks.
- The Assistant only reads. It cannot change a listing or a price, and it never lists, delists or sends anything.

## 0.1.222 — 2026-10-10

- Sourcing now scouts PaperCrane (papercranewholesale.com), a marketplace of vetted US vintage sellers, alongside Raghouse and Thrift Vintage Fashion: every active Cream (A) and Standard (B) lot, with shipping estimated from the seller's state and card processing included, bought from the lot's own page.

## 0.1.221 — 2026-10-09

- Sourcing recommendations were impossible to get: the lower-sales test charged your per-piece operating costs on every piece in a box even in a scenario where half of them never sell, which ruled out every box in both stores, including ones with a 500% expected return. The test still assumes only half your planned sales at the lowest price seen, but now charges operating costs on those pieces only.
- When nothing qualifies, Sourcing now says how many boxes each check ruled out, so you can see what to change.

## 0.1.220 — 2026-10-09

- Fixes the Sourcing page failing with “Request failed: 500” after updating to 0.1.219: the buy list saved by the previous version is now discarded and rebuilt instead of being served to a page that cannot read it.
- Shipping estimates learn from your orders: record a box from the buy list, correct its shipping once the store charges it, and after two orders that store's estimates follow what it really charges. Thrift Vintage Fashion was still at the UPS list price.
- Sourcing tells you what Raghouse VIP would add to your buy list, so you can see whether the $64 a month pays for itself before joining.
- Boxes on sale show their discount next to the piece count.

## 0.1.219 — 2026-10-09

- Sourcing now prices boxes by the kind of piece inside them (“vintage graphic t-shirts”, “hawaiian shirts”) instead of by each box’s exact title, so research covers the whole catalog and far more boxes get a resale estimate. Your own recorded sales count as evidence for a kind of box, alongside what the AI finds sold on the web.
- The Sourcing page lists every box both stores have in stock, not just the top 80, and loads a box’s sales evidence when you open it. Your own sales open the listing in Studio.
- Studio posts a Mac notification when a box joins your buy list between checks.

## 0.1.218 — 2026-10-09

- Sourcing skips every Raghouse Recycle box and every Thrift Vintage Fashion A/B, B, B/C and C grade lot, so the "Include damaged and rework grades" setting is gone. Thrift Vintage Fashion brand mixes sold by weight, such as the J. Crew and American Eagle boxes, now show up with a piece count estimated from their shipping weight.

## 0.1.217 — 2026-10-09

- The sale calendar in Marketing now covers Sellwild. Plan a Sellwild sale or record one you ran, and its Sellwild sales, results, and best-days pattern show up next to eBay, Depop, and Etsy.

## 0.1.216 — 2026-10-09

- Facebook drafts now get their Package weight from the item's weight, and the Shipping carrier you picked on an earlier Facebook form. Color and size fields Facebook shows as optional are filled from the listing too.
- Vinted drafts now get Shoulder Width and Length from the measurements you type (pit to pit and length), and the Package Size you picked for a similar-weight item before. Until you've picked a carrier or package size once by hand in Vendoo, Studio leaves it for you and lists it as unfilled.
- Sellwild can now be filled from Studio, not just crosslisted from Vendoo. Turn it on in Settings → Listings, and Send fills its category, condition, package weight and size, and any category fields like the other marketplaces.

## 0.1.215 — 2026-10-09

- The bar at the top of the window is slimmer, so listings get more room.

## 0.1.214 — 2026-10-09

- Short-sleeve and unisex t-shirts no longer land in Casual Button-Down Shirts (or Pants & Shorts). Category picking now double-checks each marketplace's choice is the same kind of item, and searches again when none of the options fit.

## 0.1.213 — 2026-10-09

- Input, Forms and Fields and the browser button now sit in each listing's header beside Open listing and Regenerate, instead of up in the window's title bar.

## 0.1.212 — 2026-10-09

- Settings → Providers now opens with which AI is in use, above the Primary, Fallback and Photo analysis choices, so you can see what's running before you change it.

## 0.1.211 — 2026-10-09

- New Marketing section in the sidebar. The sale calendar, Discount deeper and the Ads tracker moved there from Analytics, so Analytics is just your sales and inventory. Pick the period for your ad totals right in the Ads section.

## 0.1.210 — 2026-10-09

- Open listing and Regenerate now sit at the top of each listing instead of above the tabs, so it's clear which listing they act on.

## 0.1.209 — 2026-10-09

- Choose Claude's photo model, listing model and reasoning in Settings → Providers. Each provider now keeps its own model choices in its own section, so you can pick the photo model for whichever AI reads your photos.
- Sign in with Claude now opens a small terminal right in Studio running Claude Code's sign-in, so you can see what it's asking and paste the code without leaving the app.

## 0.1.208 — 2026-10-09

- Analytics has a new Ads section for Poshmark Promoted Closet and Etsy Ads. Copy the spend from each dashboard for a week or a month, plus the clicks, orders, and sales it credits to the ads if you want them. Analytics then shows what you spent in the period, your profit after ads, return on ad spend, cost per click, and how much of each marketplace's sales went to ads.

## 0.1.207 — 2026-10-09

- You can now pick a separate AI for reading photos. Settings → Listing AI → Photo analysis chooses who reads your product photos (for example ChatGPT), while the Primary provider still writes the listing and answers chat. If the photo provider isn't set up, the listing AI reads the photos instead.

## 0.1.206 — 2026-10-09

- Sign in with your Claude account. Settings → Providers → Claude signs in through Claude Code with your Pro or Max plan, the way T3 Code does, and Claude can then write listings, read photos and look up sold comps. Choose it as Primary or Fallback under Listing AI. Needs Claude Code installed on this Mac.

## 0.1.205 — 2026-10-08

- Chat no longer hangs when several listings are busy at once. A message now shows its progress right away, even while Studio is still reading photos and researching prices, and a failed photo read ends the reply with an error you can retry instead of leaving it stuck. When Brave Search runs out of quota, price research stops retrying it for an hour, or until you save or test the key again.

## 0.1.204 — 2026-10-09

- When Cursor writes your listings, Settings → Models → Reasoning now lets you choose how hard the listing model thinks. The levels come from the model itself; higher takes longer and uses more Cursor usage.

## 0.1.203 — 2026-10-09

- Bulk uploads now happen in one window: put the photos in order, set the box, COG and labels, and type each item's SKU and measurements together before anything is created. Click a photo to enlarge it and read the tape, then choose Create and generate or Create drafts only.

## 0.1.202 — 2026-10-09

- Studio now fills in Grailed, Vinted and Facebook Marketplace, not just eBay, Etsy, Poshmark, Mercari and Depop. Turn them on in Settings → Marketplaces and each draft gets its category, condition and fields for them, with your brand as the Grailed designer.

## 0.1.201 — 2026-10-08

- Listings you imported from Vendoo before the unsent chip covered imports now get it too. Regenerating or editing one marks it unsent until you press Update Vendoo, and opening it no longer pulls Vendoo's older copy over your changes.

## 0.1.200 — 2026-10-08

- Sale suggestions now include a percentage off: the deepest discount, up to 30%, where every listing with a cost still makes your minimum profit. Plans cover all your listings on the marketplace, so there's nothing to pick, and fees and shipping fill in from your past year of sales. The plan lists any listings that would fall below your minimum or have no cost.

## 0.1.199 — 2026-10-08

- Sale suggestions now look back over the last year of sales instead of six months, so every season counts once and a real best day shows up sooner.

## 0.1.198 — 2026-10-08

- Until your sales show a clear best day, sale suggestions recommend a 7-day sale starting today. It covers every day and keeps your weekday pattern accurate while sales build, and the card switches to specific days once a real pattern shows up.

## 0.1.197 — 2026-10-08

- The "Shipping and buyer response" box is gone from the Input tab. You no longer see forms for packed weight or marketplace view counts, and listings generate the same as before.

## 0.1.196 — 2026-10-08

- Sale suggestions now pick however many days your sales history supports — one day, a weekend, or longer — instead of always two, and say whether the pattern is strong or may be chance. The Try button shows the full date range.

## 0.1.195 — 2026-10-08

- A listing with unsent edits now also shows under the Draft tab, so everything waiting on Update Vendoo is in one place. It still shows under Active while it is live.

## 0.1.194 — 2026-10-08

- A draft imported from Vendoo now shows the blue unsent chip as soon as you edit it, even before Studio has checked Vendoo, and that first check no longer overwrites your edit.

## 0.1.193 — 2026-10-07

- On a phone, the top bar no longer crams its buttons together: Queue is an icon like the others, and Workspace, Listing and Browser sit on their own row with full labels.

## 0.1.192 — 2026-10-07

- A listing you rename in the sidebar keeps that name when it saves, updates or regenerates.
- Settings → General → Listing names can show each listing by its SKU instead of its title.
- Sidebar search now finds listings by their labels too, alongside title and SKU.

## 0.1.191 — 2026-10-07

- Save Fabric Type as a supported Vendoo dropdown choice and keep petite eBay sizes paired correctly, including PL for petite large.

## 0.1.190 — 2026-10-07

- Follow clearer, numbered instructions for relisting after regenerating, with easier-to-read text and an “I've relisted” button to clear the reminder.

## 0.1.189 — 2026-10-07

- See all boxes Studio checked immediately, including when none are recommended. Supplier choices show how many boxes were found, and an empty recommendation explains when recent sold evidence is missing.

## 0.1.188 — 2026-10-07

- Plan wholesale purchases for when you expect to sell: adjust shipping and prep time, research upcoming seasonal themes, and use your recorded sales from the same calendar windows as context. Qualifying boxes that match the selling window get priority, with the same budget, recent-sales and return checks.

## 0.1.187 — 2026-10-07

- Send to Vendoo and Update Vendoo start from one click, without a preview dialog or automatically opening the browser pane. Follow progress in the editor and open Browse draft whenever you want to view it.

## 0.1.186 — 2026-10-07

- Let generation learn from your deliberate listing edits and preserve the Vendoo listing when a sale is first observed.
- Record measured packed shipping and dated marketplace views, impressions, offers and returns under Input → Shipping and buyer response, so future listings can use reliable examples.

## 0.1.185 — 2026-10-05

- Plan eBay, Depop, and Etsy sales on a calendar, try windows suggested by your sales history, check estimated item profits, and compare recorded event results with the same weekdays before the sale.

## 0.1.184 — 2026-10-05

- Generate listings with relevant recorded sales and similar unsold inventory in mind, while keeping your chosen price and current marketplace comps in view.
- Preserve photo evidence and uncertainty, and supply required fields and allowed choices earlier so generated listings need fewer corrections.

## 0.1.183 — 2026-10-05

- Source clothing with recent sold examples, current competition, adjustable selling costs, break-even sales, and a lower-sales profit check. Boxes with weak evidence or repair-heavy grades stay out of recommendations by default.

## 0.1.182 — 2026-10-05

- See when Analytics last synced with Vendoo, resync your data from the Analytics tab, and review reminders for sold items with missing sales details.

## 0.1.181 — 2026-10-04

- Stop repeated Ask chat repairs from clearing required listing values, keep unknown original prices blank without validation errors, and use the saved brand and department when repairing titles and eBay fields.

## 0.1.180 — 2026-10-05

- See your sell-through rate in Analytics and switch to a 7-day view with daily sales and a comparison to the previous week.

## 0.1.179 — 2026-10-04

- Keep jacket Outer Shell Material, Style, and other category details when saving Vendoo drafts. Fill applicable eBay optional fields, repair unsupported dropdown answers, and continue to later fields when earlier ones cannot be answered.

## 0.1.178 — 2026-10-04

- Bulk uploads now generate up to three listings at once. The queue shows progress for each listing, and stopping a batch lets active listings finish while the remaining drafts stay ungenerated.

## 0.1.177 — 2026-10-04

- Confirming Regenerate no longer stays on Saving when Studio reports being offline. A stalled price save, reset, or Open listing request shows an error so you can recover without restarting Studio.

## 0.1.176 — 2026-10-04

- Read Analytics more comfortably with wider sections, roomier totals, and a taller chart that keeps month labels visible instead of squeezing them together.

## 0.1.175 — 2026-10-04

- Switch freely between Input, Forms, and Fields after opening an imported Vendoo listing.

## 0.1.174 — 2026-10-04

- Switch sales charts between revenue, sales, and profit; see profit margins; rank marketplaces, categories, and brands by what matters to you; and review inventory cost and your oldest active listings in a clearer dashboard.

## 0.1.173 — 2026-10-04

- Analytics has a Discount deeper list: listings up 60 days or more, with how far to mark each one down in the next sale (35–40%) without dropping below what it cost you after fees.
- Add the Depop, eBay and Etsy sale events you join under Analytics → Sale events. Studio counts the sales that came in during each one, compares them with the weeks before and after, and labels those sales in Recent sales.

## 0.1.172 — 2026-10-04

- Ask chat remembers optional fields it deliberately leaves blank, including answers already saved in chat, so they stop coming back as missing.

## 0.1.171 — 2026-10-04

- Fields marked as not applicable stay cleared and no longer count toward Ask chat.

## 0.1.170 — 2026-10-04

- Ask chat now considers required fields, gaps reported when your Vendoo draft was created, and the latest saved-draft field checks to help finish missing values.

## 0.1.169 — 2026-10-04

- Etsy's When Made field now uses an educated date-range estimate when the exact production date is unknown, so missing dates no longer block a draft.

## 0.1.168 — 2026-10-04

- Backups take about a sixth of the disk space: each database snapshot is now compressed, and older uncompressed snapshots still restore.

## 0.1.167 — 2026-10-04

- The Fix errors and Ask chat buttons stay in view: the per-field fix list now sits below them and starts collapsed.

## 0.1.166 — 2026-10-04

- Generate and repair listings with GPT-6.1 Sol without the unsupported reasoning effort error.

## 0.1.165 — 2026-10-04

- Reach Fix errors and Ask chat for fields without scrolling through individual fields; expand error and marketplace field details only when you need them.

## 0.1.164 — 2026-10-04

- Rearrange each listing's photos in the bulk upload dialog before the drafts are created. Drag a photo to move it; the first one becomes the cover.

## 0.1.163 — 2026-10-04

- Studio uses much less CPU while it sits open. It only checks for updates every second or two while something is running (a send, a generation, a ChatGPT sign-in), slows down while it's behind another window, and catches up the moment you switch back.

## 0.1.162 — 2026-10-04

- Studio no longer makes up a SKU. A listing only gets a SKU when you type one in Item Details or the measurements popup; otherwise the SKU stays blank.

## 0.1.161 — 2026-10-04

- Check whether something is worth buying while you're in the store. Under Sourcing → Scout an item, take a photo of the item and its tag and type the asking price if there is one. Studio identifies it, looks up what it has sold for, and tells you Buy it, Maybe or Pass, or the most worth paying. It also works on your phone over Tailscale.
- Press **I bought it** to start a draft from the same photos, with the price you paid as its cost of goods. Every check is kept, and once a bought item sells you can see how close Studio's estimate was.

## 0.1.160 — 2026-10-04

- Keep track of the boxes you buy. Press **I bought this** on a buy-list box, or add one under Sourcing → Boxes you bought, and correct the price, shipping and piece count once you've paid. Choose the box when you bulk upload its photos, or later in Item Details.
- Each box shows what it cost with shipping, what its sales brought back after fees, how much of it has sold and how long pieces take to sell, with Raghouse and Thrift Vintage Fashion compared side by side.
- A listing from a box with no cost of goods typed uses the box's cost per piece, in Analytics and as Vendoo's Cost of Goods when you send.
- Once five pieces from a store's bought boxes have sold, the buy list compares what they sold for with what Studio estimated, and scales that store's resale estimates to match. The Sourcing page tells you how far off the estimates were.

## 0.1.159 — 2026-10-04

- Descriptions only mention flaws when an item has them. A flawless item no longer gets a "Flaws: none noted" line.

## 0.1.158 — 2026-10-04

- Update Vendoo now says "Reading the Vendoo draft…" while it reads the draft, instead of "Resolving marketplace categories…" for the whole wait.
- A Vendoo sync and an Update Vendoo on the same listing no longer run at the same time. The update waits for a sync that's already reading the draft, and no new sync starts until the update finishes.

## 0.1.157 — 2026-10-04

- Regenerate now keeps your measurements and flaws in the new description. Measurements written one per line all come over, not just the first, and the new description always shows your flaws and exact measurements instead of "See photos" or "none noted".

## 0.1.156 — 2026-10-04

- Descriptions no longer include doubts like "photo estimates" or "color is uncertain". Anything Studio couldn't confirm stays in its chat reply to you, and buyers never see it.

## 0.1.155 — 2026-10-04

- Update Vendoo no longer tells you to wait for generation when nothing is running, and a listing stuck on In Progress clears itself.

## 0.1.154 — 2026-10-04

- The Review Vendoo changes preview opens faster: Studio reads the current draft, the category fields and your labels at the same time instead of one after another.

## 0.1.153 — 2026-10-04

- The scrollbar under the open listing tabs is now a thin line that only shows when you hover over the tabs.

## 0.1.152 — 2026-10-03

- Jump straight to fields that need fixing, grouped by marketplace. Send progress shows completed photo uploads and elapsed time.
- Review the exact draft changes before approving Send or Update. Approval keeps the reviewed version, and a changed Vendoo draft requires another review.
- Compare earlier listing versions and restore one from History without changing anything in Vendoo.

## 0.1.151 — 2026-10-04

- You can type a SKU before a listing generates: there's a SKU box beside each item in the measurements popup after a bulk upload, and one in Item Details. Studio keeps the SKU you typed instead of making up its own, and if you change the SKU on a listing, Regenerate keeps your new one.

## 0.1.150 — 2026-10-04

- A listing no longer stays stuck generating forever when Cursor goes quiet after writing it. After five minutes of silence you now see a Retry message instead of an endless "thinking".

## 0.1.149 — 2026-10-04

- Start a new listing with the + at the end of your open listing tabs. The extra New listing button in the sidebar is gone.

## 0.1.148 — 2026-10-04

- After you start Regenerate on selected listings, the checkboxes go away right away instead of staying stuck until the run ends. Any listings that fail come back selected so you can retry them.

## 0.1.147 — 2026-10-04

- Keep multiple listings open in tabs, switch between them without losing your place, and close tabs without deleting listings.

## 0.1.146 — 2026-10-04

- Boys' and girls' pants no longer stop generation with "Could not find verified poshmark category candidates". Poshmark files kids' pants under Kids → Bottoms, and Studio now looks there.

## 0.1.145 — 2026-10-01

- Sending or updating a Vendoo draft verifies its saved fields directly, avoiding false Depop quantity and location errors.

## 0.1.144 — 2026-09-30

- Keep sizes such as IT 42 and One Size from repeating in listing titles. Reopening a listing removes repeated sizes, and correctly formatted titles pass validation.

## 0.1.143 — 2026-09-30

- Retry interrupted Vendoo sends without creating duplicate drafts or uploading the same photos again. Updates verify the saved fields before showing as synced and detect edits made in Vendoo during a save.
- Send drafts faster with concurrent category lookups, refreshed category options, and automatic retries for temporary read failures. Send timings are recorded in job events.

## 0.1.142 — 2026-09-30

- Compare sales with the previous period and open inventory age groups to review their listings. Analytics now shows missing sale prices and costs clearly, includes recorded $0 costs in profit, and excludes future-dated sales.

## 0.1.141 — 2026-09-30

- Compare combined, Raghouse-only, and Thrift Vintage Fashion buy lists for your sourcing budget, with shipping, budget remaining, and resale research links.

## 0.1.140 — 2026-09-30

- Find Duplicate Check in Settings → Listings. Queue is now the leftmost sidebar icon, and the Update button stays fully visible in a narrow sidebar.

## 0.1.139 — 2026-09-30

- Studio retries update downloads while a new Mac release is being uploaded. If the download remains unavailable, it tells you when to try again.

## 0.1.138 — 2026-09-29

- Send and Update reuse marketplace fields prepared during generation, and new sends upload three photos at a time so you spend less time waiting.
- See drafts being generated, batch rewrites, and Vendoo sends in Queue. Send to Vendoo adds your approved draft to the queue so you can keep working.

## 0.1.137 — 2026-09-30

- Check for Studio listings that share a Vendoo link from the listings sidebar, open each one to review it, and prevent linking a Vendoo item already used by another listing.

## 0.1.136 — 2026-09-30

- Listing generation searches sold items and active competition separately, looks for more evidence when results are thin, and avoids counting the same item twice or pricing from ended listings and unclear accepted offers.

## 0.1.135 — 2026-09-29

- When you regenerate several listings, you can drop the price first. Keep the current prices, take 10%, 15%, or 20% off each, or use each listing's own suggestion. The rewrite uses the new price. Nothing changes on Vendoo until you send.

## 0.1.134 — 2026-09-29

- A men's T-shirt category that came back stuck together, without the > between each level, is saved as the real men's T-shirts path.

## 0.1.133 — 2026-09-29

- Size 0 stays 0 on the marketplace forms. It no longer gets filled as 00.

## 0.1.132 — 2026-09-28

- Raghouse shipping on the buy list is FedEx, scaled to a checkout you paid. A 29 lb box to 70115 was estimated at $64 and FedEx charged $33.95.

## 0.1.131 — 2026-09-28

- After a bulk upload, Studio asks for measurements for the whole box on one screen. Each row shows that item's photos (use the arrows, or click to enlarge, to find the one with the tape). Type pit-to-pit, length and sleeve, or waist, rise, inseam and leg opening for pants, and press Tab or Enter to move to the next box. Leave a row blank, or choose **Continue without measurements**. Studio then generates every draft one by one and stops at a draft. Nothing is sent to Vendoo.
- Folders named jeans, pants or shorts start as Pants on the measurements screen.
- A bulk Regenerate keeps going when you collapse the sidebar.

## 0.1.130 — 2026-09-27

- The sidebar control for rewriting several listings is now **Select**. Check the ones you want in Suggestions or in the list, and Studio rewrites them one by one. Measurements, flaws, cost, labels, notes, and the price stay. Nothing changes on Vendoo until you send.

## 0.1.129 — 2026-09-27

- You can rewrite several listings at once. In the sidebar, choose **Regenerate**, check the listings, and Studio rewrites them one by one from their photos and item details. Measurements, flaws, cost, labels, notes, and the price stay. Nothing changes on Vendoo until you send.

## 0.1.128 — 2026-09-27

- Sold comps no longer include listings that are still for sale. A "1 sold" count on a multi-quantity listing, an installment amount ("4 payments of $11.17") or a shipping charge ("$5.50 Standard Shipping") is no longer read as a sale, and a brand only matches when its words are in the listing's own title.

## 0.1.127 — 2026-09-27

- **Regenerate** no longer starts a sold comps search on its own. Click **Search sold comps** in the price dialog when you want one.

## 0.1.126 — 2026-09-27

- **Regenerate** no longer gets stuck on "Clearing chat and generated fields…". Clearing no longer waits on Chrome for your label names, and the rewrite starts as soon as the listing is cleared.

## 0.1.125 — 2026-09-27

- **Open listing** no longer hangs on "Opening…" until you quit Studio. When Chrome is slow, Studio stops waiting on it sooner, and if the Chrome extension doesn't open the listing within a few seconds, Studio opens it in Chrome itself.

## 0.1.124 — 2026-09-27

- **Unsent edits** now clears on listings that got stuck with it even though nothing was changed. Studio compares what the listing says with what Vendoo last had, so tidying sizes and dropdowns no longer counts as an edit.

## 0.1.123 — 2026-09-27

- The Sourcing page really does reach Raghouse and Thrift Vintage Fashion now. The last fix only covered part of the app, so the stores' certificates were still being rejected.

## 0.1.122 — 2026-09-27

- A listing no longer shows **Unsent edits** just because Studio pulled Vendoo's copy and you opened it. The chip now means you changed something that Vendoo doesn't have yet.

## 0.1.121 — 2026-09-27

- Sold comps no longer take a price from a listing's title. A seller who writes "$58" in the title of a top now selling for $23.20 used to show up as a $58 sale; a price written in the title is now ignored.

## 0.1.120 — 2026-09-27

- The Sourcing page can reach Raghouse and Thrift Vintage Fashion again. The Mac app was rejecting their security certificates, so every update came back with no boxes.

## 0.1.119 — 2026-09-27

- Similar listings still for sale now cap your price. When three or more are live, the new listing is priced at or below their median asking price unless yours is clearly better, and price-drop suggestions follow the same cap. That still works when only one or two sold listings turned up.

## 0.1.118 — 2026-09-27

- New Sourcing page (the box icon beside Analytics) keeps a buy list of wholesale clothing boxes ready. Every 6 hours Studio checks Raghouse and Thrift Vintage Fashion, looks up what the pieces resell for with your listing AI's web search, and picks the boxes expected to at least double your money within your budget. Each store gets an Open cart button with the boxes already in it; you check the cart and pay. Studio never buys anything.
- Set the ZIP the boxes ship to, and switch back to a recent ZIP in one tap. Shipping is estimated from each store's warehouse to that ZIP.

## 0.1.117 — 2026-09-27

- The **Unsent edits** chip stays until you press Update Vendoo. Opening a listing no longer clears it when the edits never reached Vendoo.

## 0.1.116 — 2026-09-27

- Sold comps now come only from the model you use for listings (Settings → Listing AI). If its web search fails, times out or finds no sales, Brave Search takes over.
- Cursor's sold comps search no longer times out empty. After about a minute Studio stops its searching and asks it for what it has already found, so its listings show up instead of "timed out".

## 0.1.115 — 2026-09-27

- Suggestions stop showing "Fix listing fields" for a listing once it's been fixed through chat, repair, regenerate or a Vendoo sync, not only through the editor.

## 0.1.114 — 2026-09-27

- Settings has a Logs page that shows live API calls between Studio and Vendoo. Tokens and request bodies stay off the page.

## 0.1.113 — 2026-09-27

- Sold comps now come from every model you have connected — ChatGPT, Cursor and MiMo each search the web with their own search, and their results are combined. Brave only runs when they find fewer than three sales or can't search.
- The Regenerate dialog shows comps as they arrive: each source says whether it is still searching, how many sold and live listings it found, or why it failed.
- Sold comps now include a Live listings section — similar items still for sale, with their asking prices. They are there to show what you're competing with and never change the suggested price.

## 0.1.112 — 2026-09-27

- Sold comps no longer count a seller's live listings as sales. A shop's shipping price ("$15 shipping at checkout") and its "items sold" count were being read as a sold price, so items still for sale at $3.99 showed as $15 comps.

## 0.1.111 — 2026-09-27

- Send to Vendoo and Update Vendoo no longer get stuck when the model stops answering while it fills category fields. After two minutes the listing goes to Vendoo with the fields that were filled, and the ones still empty are listed so you can fill them.

## 0.1.110 — 2026-09-27

- Regenerate no longer sits on "Researching sold comps…" before you can pick a price. The suggestion from your price history and past sales shows right away and Confirm works immediately; live sold comps load underneath and update the suggestion when they arrive, unless you've already chosen a price.

## 0.1.109 — 2026-09-27

- Open listing no longer sticks on "Opening…". Studio stopped stacking up Vendoo checks every time you opened a listing or came back to the window, which could leave Open listing and other actions waiting behind them while Chrome was slow.

## 0.1.108 — 2026-09-27

- Sold comps no longer treat a retail price in the title as the sale price. A listing titled "$44" that is actually $18 is not shown as a $44 sale, and a seller's "items sold" count is not treated as that listing having sold.

## 0.1.107 — 2026-09-27

- A listing no longer stays busy after "Listing generated." when Cursor stops answering. Studio gives up after 5 minutes of silence and frees the listing, and Stop now ends a stalled Cursor request right away.

## 0.1.106 — 2026-09-27

- Send no longer says Chrome is busy when nothing else is running. A send that already stopped, or this listing's own send, no longer blocks the next one.

## 0.1.105 — 2026-09-27

- Opening a listing no longer sits on "Loading..." while Studio is busy. The inventory list is about half the size it was and refreshes every 10 seconds instead of every 2 when no Vendoo send is running.

## 0.1.104 — 2026-09-27

- Regenerate finishes instead of sitting on "Clearing chat and generated fields…". A category-index rebuild no longer freezes Studio, and listings already sent to Vendoo clear.

## 0.1.103 — 2026-09-27

- Settings is split into General, Listings, Providers, Connections and Data. Marketplaces, shipping, hidden fields and formulas are under Listings; backups, the data folder and the database are under Data; Brave Search is with the other providers.

## 0.1.102 — 2026-09-27

- Listings open faster. Studio now asks Vendoo about every marketplace's fields at once and stops waiting after 10 seconds, instead of checking one marketplace at a time for up to four minutes each.

## 0.1.101 — 2026-09-27

- Update Vendoo and Relist now move the Vendoo form's "Last Saved" date, the way saving in Vendoo does, so you can see the update landed instead of the form still reading the last save made in Vendoo

## 0.1.100 — 2026-09-27

- Sold comps search the way a buyer would, with brand, printed character, item type, department and size (e.g. "Peanuts Snoopy and Woodstock T-shirt women's XS") instead of the whole photo description, so graphic tees and other detailed items find comps again
- Photo analysis now notes the character, band, team or logo printed on an item, and a comp titled only by that character ("Snoopy Woodstock tee") still counts

## 0.1.99 — 2026-09-27

- Sold comps no longer read foreign prices like HK$1990 or AU $19.90 as US dollars, and $1,250 reads as $1,250 instead of $1

## 0.1.98 — 2026-09-27

- The marketplace links on a listing are now logos, so the line under the title no longer wraps

## 0.1.97 — 2026-09-27

- Each listing now links straight to its live eBay, Poshmark, Mercari and other marketplace pages, next to the Vendoo link. Links show up after the next Vendoo sync.

## 0.1.96 — 2026-09-27

- Analytics profit now takes off marketplace fees and the shipping labels you paid, the same way Vendoo works it out. Re-import from Vendoo to pull in the fees for sales you already have

## 0.1.95 — 2026-09-27

- Generating a listing shows its work in the chat as it happens: each step, the photo analysis thinking, every web search, and the evidence and sold comps cards as they land
- The "Working for" timer moved from above the message box into the chat

## 0.1.94 — 2026-09-27

- Analytics shows what sold, what's still listed, and how long it took

## 0.1.93 — 2026-09-26

- Men's pants and jeans size as the waist (34) instead of 34x34, so the size dropdown fills
- Condition is set to a real Vendoo value, and defaults to Pre-Owned - Good when it was left blank

## 0.1.92 — 2026-09-26

- A jersey-knit women's t-shirt stays under T-shirts on Depop. Sports jerseys still use the Jerseys category.

## 0.1.91 — 2026-09-26

- Mercari Smart Pricing stays off, so a draft no longer asks for a floor price

## 0.1.90 — 2026-09-25

- Cropped jackets map to jackets on Poshmark, Mercari, Depop, and Etsy instead of crop tops

## 0.1.89 — 2026-09-23

- Sending a chat prompt no longer turns the Studio window black

## 0.1.88 — 2026-09-23

- Chat prompts no longer stall while Studio builds the full category index; listing rules load right away

## 0.1.87 — 2026-09-23

- Keep Vendoo marketplace status in a small per-listing cache instead of storing whole draft copies in job history, so sync cannot refill the disk
- Cap how many backup snapshots Studio keeps by size and count, refuse to back up when free disk is less than twice the database, and show a clear warning in Settings
- Settings → About now reports the largest database tables and can prune leftover job events; Studio vacuums on quit so freed space returns to the disk

## 0.1.85 — 2026-09-23

- Sending a prompt on a listing no longer fails with "database is locked" while a Vendoo label sync is running
- A sent prompt now stamps the listing's activity time correctly, so it keeps its place in the sidebar's recent order

## 0.1.84 — 2026-09-23

- Stop caching every Vendoo sync as a new job event (that ballooned the database and crashed Studio); keep one draft per job and prune leftover backup clones more aggressively

## 0.1.83 — 2026-09-23

- Strip special characters from Etsy tags before Send so Etsy no longer rejects them

## 0.1.82 — 2026-09-23

- Hide the green status-bar dot next to the model logo when everything is fine; show red only when the listing model is not configured

## 0.1.81 — 2026-09-23

- Replies now fade in paragraph by paragraph as they arrive, instead of popping
- Quote the Evidence and Sold comps cards, not just the assistant's reply
- Quotes now sit inline in the message box, right where you drop them, and keep their place in the message you send
- A quote you cite becomes a chip in your sent message: click it to jump back to the source, which pulses so you can find it
- Add a comment to a quote from its chip and send it along with the quote

## 0.1.80 — 2026-09-23

- After Send, Ask chat targets fields that are empty on the Vendoo draft and missing from listing JSON

## 0.1.78 — 2026-09-23

- Quote assistant text in the chat composer with the new Cite button

## 0.1.77 — 2026-09-22

- Fail CI when a version bump ships without a changelog entry

## 0.1.76 — 2026-09-22

- Add this changelog, and read it in the app under Settings → General → About → What's new

## 0.1.75 — 2026-09-22

- Fix missing fields and shipping defaults

## 0.1.74 — 2026-09-21

- Fix Studio 0.1.74 release version

## 0.1.73 — 2026-09-21

- Improve sold comps web research accuracy

## 0.1.72 — 2026-09-21

- Normalize listing colors to Vendoo dropdowns

## 0.1.71 — 2026-09-21

- Fix Mac release publishing and check portable module names

## 0.1.70 — 2026-09-21

- Reject wrong-department category candidates

## 0.1.69 — 2026-09-21

- Keep account policy fields out of Ask chat

## 0.1.68 — 2026-09-21

- Fix stuck-at-0% app update download progress

## 0.1.67 — 2026-09-21

- Infer marketplace chip fields from known dropdown options

## 0.1.66 — 2026-09-21

- Smooth app-update download spinner

## 0.1.65 — 2026-09-21

- Consolidate chat Working for duration status

## 0.1.64 — 2026-09-21

- Show listing AI provider logos in Settings and status bar

## 0.1.63 — 2026-09-21

- Show app update progress; distinguish Vendoo sync

## 0.1.62 — 2026-09-21

- Merge duplicate Ask chat buttons into one

## 0.1.61 — 2026-09-21

- Show Update Vendoo loading progress like first Send

## 0.1.60 — 2026-09-21

- Prefer Vendoo content on sync; keep Studio on status-only

## 0.1.59 — 2026-09-21

- Learn category schemas from synced Vendoo drafts

## 0.1.58 — 2026-09-21

- Fix Mercari No Brand fallback and blank Shipping Label

## 0.1.57 — 2026-09-21

- Reorder sidebar footer controls

## 0.1.56 — 2026-09-21

- Match update download flow to T3 Code

## 0.1.55 — 2026-09-21

- Capture every folder in a multi-folder drop

## 0.1.54 — 2026-09-21

- Add shared details to bulk photo uploads

## 0.1.53 — 2026-09-21

- Show every merged PR in Studio updates

## 0.1.52 — 2026-09-21

- Read photos out of dropped folders via the file-entry API

## 0.1.51 — 2026-09-21

- Create a separate draft for each dropped photo folder

## 0.1.50 — 2026-09-21

- File unisex listings under men

## 0.1.49 — 2026-09-20

- Map every garment family, and men's, onto real marketplace leaves

## 0.1.48 — 2026-09-20

- Bump Studio to 0.1.48

## 0.1.47 — 2026-09-20

- Keep the tops mappers off dresses and other garments

## 0.1.46 — 2026-09-20

- Pick the T-shirts leaf on Etsy, Mercari and Depop

## 0.1.45 — 2026-09-20

- Stop aborting when the window leaves a fullscreen Space

## 0.1.44 — 2026-09-20

- Stop mapping button-up blouses to Etsy Tunics

## 0.1.43 — 2026-09-20

- Infer Depop style tags from listing cues

## 0.1.42 — 2026-09-20

- Fill Etsy primary color when Multicolor is unavailable

## 0.1.41 — 2026-09-20

- Queue chat follow-ups and disable Send while generating

## 0.1.40 — 2026-09-20

- Clear stuck Listing badges after send finishes

## 0.1.39 — 2026-09-20

- Rewrite invalid Poshmark condition code good to ug

## 0.1.38 — 2026-09-20

- Send Poshmark and Mercari the condition codes Vendoo owns

## 0.1.37 — 2026-09-20

- Push the regenerated package onto every marketplace form

## 0.1.36 — 2026-09-20

- Make the Suggestions shelf scrollable

## 0.1.35 — 2026-09-20

- Reset marketplace forms on Update Vendoo after Regenerate

## 0.1.34 — 2026-09-20

- Keep Vendoo label names when Chrome misses list_labels

## 0.1.33 — 2026-09-20

- Clean up the listing inspector panel

## 0.1.31 — 2026-09-20

- Align titlebar listing chrome with the inspector

## 0.1.30 — 2026-09-20

- Widen listing inspector to fit titlebar chrome

## 0.1.29 — 2026-09-20

- Say expanded, not pressed, on the listing actions menu

## 0.1.28 — 2026-09-20

- Move the listing chrome into the window titlebar

## 0.1.27 — 2026-09-20

- Show the Regenerate chooser above the listing inspector

## 0.1.26 — 2026-09-20

- Keep Vendoo inventory labels in sync automatically

## 0.1.25 — 2026-09-20

- Push regenerated listing fields onto each marketplace on Vendoo save

## 0.1.24 — 2026-09-20

- Show stale listing age in days

## 0.1.23 — 2026-09-20

- Suggest listings to generate, fix, or refresh

## 0.1.22 — 2026-09-20

- Add price-drop chooser to Regenerate

## 0.1.21 — 2026-09-20

- Flush Studio chrome like T3 Code and drop duplicate Settings

## 0.1.20 — 2026-09-20

- Keep Studio titlebar clear in macOS Full Screen

## 0.1.19 — 2026-09-20

- One aligned window titlebar like T3 Code

## 0.1.18 — 2026-09-20

- Match T3 Code traffic lights and enable native Full Screen

## 0.1.17 — 2026-09-20

- Avoid GitHub API rate limits on Studio update checks

## 0.1.16 — 2026-09-20

- Keep the seller's own facts through a Regenerate

## 0.1.15 — 2026-09-20

- Badge imported listings without waiting for a cached draft

## 0.1.14 — 2026-09-19

- Report a listing's status instead of letting it be set

## 0.1.13 — 2026-09-19

- Build Vendoo's photo URLs from the image records it stores

## 0.1.12 — 2026-09-19

- Import the whole Vendoo inventory in one run

## 0.1.11 — 2026-09-19

- Send Vendoo label ids, not names, so Item Details labels show on the form

## 0.1.10 — 2026-09-19

- Fold shorts into pants measurements

## 0.1.9 — 2026-09-19

- Send Item Details COG and Notes to Vendoo

## 0.1.8 — 2026-09-19

- Refresh sidebar Vendoo status after a pull, and drop Read draft

## 0.1.7 — 2026-09-19

- Send Depop style tags to Vendoo as option codes

## 0.1.6 — 2026-09-19

- Show official marketplace logos on thread Vendoo status

## 0.1.5 — 2026-09-19

- Prompt to pull when Vendoo is saved

## 0.1.4 — 2026-09-19

- Align error-card fill with Ask chat for N fields

## 0.1.3 — 2026-09-19

- Fix sold comps vanishing when Brave finishes before ChatGPT

## 0.1.2 — 2026-09-19

- Send to Vendoo through the API only, and stop generation form-filling

## 0.1.1 — 2026-09-18

- Bump Studio version on every PR
