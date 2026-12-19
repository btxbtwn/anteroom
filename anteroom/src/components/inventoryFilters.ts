/** Inventory filters and sorts over Studio's own listing rows. */

import { marketplaceName } from "./marketplaceNames";
import { soldAtMs } from "./sidebar/listingShelves";
import { hasLiveListing, inventoryStatus, isHiddenImportedMarketplace, liveMarketplaces } from "./sidebar/listingStatus";

export type ListingSortId =
  | "recent"
  | "created_desc"
  | "created_asc"
  | "modified_desc"
  | "modified_asc"
  | "title_asc"
  | "title_desc"
  | "price_desc"
  | "price_asc"
  | "sku_asc"
  | "sku_desc"
  | "stalest"
  | "freshest"
  | "sold_desc";

export const LISTING_SORTS: { id: ListingSortId; label: string }[] = [
  { id: "recent", label: "Recent activity" },
  { id: "created_desc", label: "Date Created (Newest)" },
  { id: "created_asc", label: "Date Created (Oldest)" },
  { id: "modified_desc", label: "Date Modified (Newest)" },
  { id: "modified_asc", label: "Date Modified (Oldest)" },
  { id: "title_asc", label: "Alphabetical (A-Z)" },
  { id: "title_desc", label: "Alphabetical (Z-A)" },
  { id: "price_desc", label: "Price (Highest)" },
  { id: "price_asc", label: "Price (Lowest)" },
  { id: "sku_asc", label: "SKU (A-Z)" },
  { id: "sku_desc", label: "SKU (Z-A)" },
  { id: "stalest", label: "Stalest (Listed longest ago)" },
  { id: "freshest", label: "Freshest (Listed most recently)" },
  { id: "sold_desc", label: "Date Sold (Newest)" },
];

/** The staleness cutoffs the filter offers, in days since the listing date. */
export const STALE_DAY_OPTIONS = [30, 60, 90] as const;

const DAY_MS = 86_400_000;

/**
 * The inventory's tabs, one per lifecycle state. Every listing sits under
 * exactly one of them: Active for what is live, Sold for what sold, and Draft
 * for everything not listed (a new draft, a send in progress or one that
 * failed, a delisted item, any status this build does not know).
 */
export const LISTING_STATUS_TABS = ["draft", "active", "sold"] as const;

export type ListingStatusFilter = (typeof LISTING_STATUS_TABS)[number];

export const LISTING_STATUS_LABELS: Record<ListingStatusFilter, string> = {
  draft: "Draft",
  active: "Active",
  sold: "Sold",
};

export type FilterableListing = {
  id?: string;
  settled_at?: string | null;
  title?: string | null;
  status?: string | null;
  sku?: string | null;
  price?: number | null;
  created_at?: string;
  updated_at?: string;
  vendoo_labels?: string[];
  vendoo_marketplaces?: string[];
  direct_marketplaces?: string[];
  direct_records?: Record<string, { state?: string; failed?: boolean }>;
  sold_marketplaces?: string[];
  removed_marketplaces?: string[];
  sold_at?: string | null;
  /** When the longest-standing live listing went up. A relist starts its marketplace over. */
  oldest_listed_at?: string | null;
  unsent_edits?: boolean;
  /** Sale details the sales records still lack, such as fees or the sale date. */
  missing_sale_data?: string[];
  /** Marketplaces where the listing is still up but not for sale. */
  inactive_marketplaces?: string[];
  /** Marketplace prices that differ from the seller's pricing rules. */
  price_drift?: { marketplace: string; expected?: number; price?: number; source?: string }[];
  /** Live marketplaces where Auto-Relist reached the configured price floor. */
  price_floor_hits?: { marketplace: string; floor: number; price: number; original_price?: number | null; hit_at?: string | null }[];
  /** Starred by the seller. */
  favorite?: boolean;
  edit_flag_reason?: string | null;
};

export interface ListingFilters {
  status: ListingStatusFilter;
  /** Keep only listings the seller starred. */
  favorites: boolean;
  flaggedForEdit: boolean;
  /** Marketplaces the listing must be on (any selected marketplace matches). */
  marketplaces: string[];
  /** Marketplaces the listing must be missing from (must be absent from ALL selected). */
  notListedMarketplaces: string[];
  /** Labels a listing must wear one of (✓). */
  labels: string[];
  /** Labels a listing must not wear (✗), alongside the included ones. */
  excludeLabels: string[];
  /** Keep only listings no marketplace carries. */
  notListed: boolean;
  /** Keep only listings that failed to list/update on a marketplace or need attention. */
  needsAction: boolean;
  /** Keep only listings edited here since they were last sent to a marketplace. */
  unsent: boolean;
  /** Keep only listings whose sale is missing details, such as fees or the sale date. */
  missingSale: boolean;
  /** Keep only listings still up somewhere but not for sale there. */
  inactive: boolean;
  /** Keep only listings whose marketplace prices drifted from the pricing rules. */
  priceDrift: boolean;
  /** Keep only live listings that hit an Auto-Relist price floor. */
  atPriceFloor: boolean;
  /** Keep only listings without a SKU. */
  missingSku: boolean;
  /** Keep only listings that went live at least this many days ago; 0 is off. */
  staleDays: number;
  sort: ListingSortId;
}

export const DEFAULT_LISTING_FILTERS: ListingFilters = {
  status: "active",
  favorites: false,
  flaggedForEdit: false,
  marketplaces: [],
  notListedMarketplaces: [],
  labels: [],
  excludeLabels: [],
  notListed: false,
  needsAction: false,
  unsent: false,
  missingSale: false,
  inactive: false,
  priceDrift: false,
  atPriceFloor: false,
  missingSku: false,
  staleDays: 0,
  sort: "recent",
};

/** What an empty tab says when nothing is searched or filtered: "No draft listings". */
export function emptyTabLabel(tab: ListingStatusFilter): string {
  return `No ${LISTING_STATUS_LABELS[tab].toLowerCase()} listings`;
}

/** The tab a listing belongs to. Anything not live or sold files under Draft. */
export function listingStatusTab(status?: string | null): ListingStatusFilter {
  const value = String(status || "draft");
  return value === "active" || value === "sold" ? value : "draft";
}

/**
 * The tab a listing belongs to, taking live marketplaces into account: a live
 * item stays under Active while a background job ("listing") runs on it,
 * keeping its Listing label until the job finishes.
 */
export function listingTab(listing: {
  status?: string | null;
  vendoo_marketplaces?: string[];
  direct_marketplaces?: string[];
  removed_marketplaces?: string[];
  sold_marketplaces?: string[];
}): ListingStatusFilter {
  const status = inventoryStatus(listing);
  if (status === "active" || status === "sold") return status;
  if (status === "listing" && hasLiveListing(listing)) return "active";
  return "draft";
}

/**
 * Whether a listing shows under a status tab. The tabs are lifecycle states and
 * nothing else: a live listing with unsent edits or an active send still
 * belongs to Active, where its tag and label explain what is happening. A
 * failed send keeps its Failed label on its row under Draft.
 */
export function inStatusTab(listing: FilterableListing, tab: ListingStatusFilter): boolean {
  return listingTab(listing) === tab;
}

function lower(value: string | null | undefined): string {
  return String(value || "").toLowerCase();
}

/**
 * The marketplaces an item is on for the filter: live there, or sold there.
 * A sold listing is not live, but the Sold tab is still searched by where it
 * sold, and a sold item has nothing left to list there.
 */
function listedOn(listing: FilterableListing): string[] {
  return [...new Set([...liveMarketplaces(listing), ...(listing.sold_marketplaces || [])])]
    .filter((id) => !isHiddenImportedMarketplace(id));
}

/** Search covers title, SKU and the labels a listing wears. */
export function matchesSearch(listing: FilterableListing, needle: string): boolean {
  if (!needle) return true;
  return (
    lower(listing.title || "Untitled").includes(needle)
    || lower(listing.sku).includes(needle)
    || (listing.vendoo_labels || []).some((label) => lower(label).includes(needle))
  );
}

/**
 * When the longest-standing live listing went up. An item is only as fresh as
 * its stalest live marketplace; the server works it out from imported dates
 * and Anteroom's own listings, so a relist counts.
 */
export function oldestLiveListedMs(listing: FilterableListing): number {
  return timeMs(listing.oldest_listed_at);
}

/** Days since the oldest live listing went up, or null for one that never did. */
export function listedDaysAgo(listing: FilterableListing, now: number = Date.now()): number | null {
  const listed = oldestLiveListedMs(listing);
  return listed ? Math.floor((now - listed) / DAY_MS) : null;
}

/**
 * A stale listing is one still sitting unsold a long time after it went live.
 * A sold item is a finished story rather than a stale one, and an item with no
 * listing date has never gone live, so neither can be stale.
 */
export function isStale(listing: FilterableListing, days: number, now: number = Date.now()): boolean {
  if (days <= 0) return true;
  if (String(listing.status || "draft") === "sold") return false;
  const age = listedDaysAgo(listing, now);
  return age !== null && age >= days;
}

export function matchesFilters(
  listing: FilterableListing,
  filters: ListingFilters,
  now: number = Date.now(),
): boolean {
  if (!inStatusTab(listing, filters.status)) return false;
  if (filters.favorites && !listing.favorite) return false;
  if (filters.flaggedForEdit && listing.edit_flag_reason == null) return false;
  const listed = listedOn(listing);
  if (filters.notListed && listed.length) return false;
  if (filters.marketplaces.length && !filters.marketplaces.some((id) => listed.includes(id))) return false;
  if (filters.notListedMarketplaces?.length && filters.notListedMarketplaces.some((id) => listed.includes(id))) return false;
  if (filters.needsAction && !needsAction(listing)) return false;
  if (filters.labels.length || filters.excludeLabels?.length) {
    const own = new Set((listing.vendoo_labels || []).map(lower));
    if (filters.labels.length && !filters.labels.some((label) => own.has(lower(label)))) return false;
    // Include and exclude together: "Summer" but not "Consigned".
    if ((filters.excludeLabels || []).some((label) => own.has(lower(label)))) return false;
  }
  if (filters.unsent && !listing.unsent_edits) return false;
  if (filters.missingSale && !listing.missing_sale_data?.length) return false;
  if (filters.inactive && !listing.inactive_marketplaces?.length) return false;
  if (filters.priceDrift && !listing.price_drift?.length) return false;
  if (filters.atPriceFloor && !listing.price_floor_hits?.length) return false;
  if (filters.missingSku && !missingSku(listing)) return false;
  if (!isStale(listing, filters.staleDays, now)) return false;
  return true;
}

export function filterListings<T extends FilterableListing>(
  listings: T[],
  needle: string,
  filters: ListingFilters,
  now: number = Date.now(),
): T[] {
  return listings.filter(
    (listing) => matchesSearch(listing, needle) && matchesFilters(listing, filters, now),
  );
}

function timeMs(value?: string | null): number {
  if (!value) return 0;
  const parsed = Date.parse(value);
  return Number.isNaN(parsed) ? 0 : parsed;
}

function byText(left: string | null | undefined, right: string | null | undefined, direction: 1 | -1): number {
  const a = String(left || "");
  const b = String(right || "");
  // A listing without a SKU sorts last in either direction, the way Vendoo's
  // own SKU sorts leave unsku'd items at the end.
  if (!a !== !b) return a ? -1 : 1;
  return a.localeCompare(b, undefined, { sensitivity: "base", numeric: true }) * direction;
}

function byNumber(left: number | null | undefined, right: number | null | undefined, direction: 1 | -1): number {
  const a = typeof left === "number" ? left : null;
  const b = typeof right === "number" ? right : null;
  // A listing without a price sorts last in either direction, as an unpriced
  // draft is never what a price sort is looking for.
  if (a === null || b === null) return a === b ? 0 : a === null ? 1 : -1;
  return (a - b) * direction;
}

/** Order for every sort but `recent`, which keeps each shelf's own anchor. */
export function compareListings(sort: ListingSortId): ((left: FilterableListing, right: FilterableListing) => number) | null {
  switch (sort) {
    case "created_desc":
      return (l, r) => timeMs(r.created_at) - timeMs(l.created_at);
    case "created_asc":
      return (l, r) => timeMs(l.created_at) - timeMs(r.created_at);
    case "modified_desc":
      return (l, r) => timeMs(r.updated_at) - timeMs(l.updated_at);
    case "modified_asc":
      return (l, r) => timeMs(l.updated_at) - timeMs(r.updated_at);
    case "title_asc":
      return (l, r) => byText(l.title || "Untitled", r.title || "Untitled", 1);
    case "title_desc":
      return (l, r) => byText(l.title || "Untitled", r.title || "Untitled", -1);
    case "price_desc":
      return (l, r) => byNumber(l.price, r.price, -1);
    case "price_asc":
      return (l, r) => byNumber(l.price, r.price, 1);
    case "sku_asc":
      return (l, r) => byText(l.sku, r.sku, 1);
    case "sku_desc":
      return (l, r) => byText(l.sku, r.sku, -1);
    // A listing that never went live has no staleness to compare, so it sorts
    // last either way rather than pretending to be the oldest.
    case "stalest":
      return (l, r) => byNumber(oldestLiveListedMs(l) || null, oldestLiveListedMs(r) || null, 1);
    case "freshest":
      return (l, r) => byNumber(oldestLiveListedMs(l) || null, oldestLiveListedMs(r) || null, -1);
    case "sold_desc":
      return (l, r) => byNumber(soldAtMs(l) || null, soldAtMs(r) || null, -1);
    default:
      return null;
  }
}

/**
 * The status tab a sort belongs on. Only sold listings have a sale date, so
 * sorting by it opens the Sold tab; every other sort keeps the current tab.
 */
export function statusForSort(sort: ListingSortId, status: ListingStatusFilter): ListingStatusFilter {
  return sort === "sold_desc" ? "sold" : status;
}

function numericSortKey(sort: ListingSortId): { key: (listing: FilterableListing) => number | null; direction: 1 | -1 } | null {
  switch (sort) {
    case "created_desc":
      return { key: (listing) => timeMs(listing.created_at), direction: -1 };
    case "created_asc":
      return { key: (listing) => timeMs(listing.created_at), direction: 1 };
    case "modified_desc":
      return { key: (listing) => timeMs(listing.updated_at), direction: -1 };
    case "modified_asc":
      return { key: (listing) => timeMs(listing.updated_at), direction: 1 };
    case "stalest":
      return { key: (listing) => oldestLiveListedMs(listing) || null, direction: 1 };
    case "freshest":
      return { key: (listing) => oldestLiveListedMs(listing) || null, direction: -1 };
    case "sold_desc":
      return { key: (listing) => soldAtMs(listing) || null, direction: -1 };
    default:
      return null;
  }
}

export function sortListings<T extends FilterableListing>(listings: T[], sort: ListingSortId): T[] {
  const compare = compareListings(sort);
  if (!compare) return listings;
  const numeric = numericSortKey(sort);
  if (!numeric) return [...listings].sort(compare);
  // Parse each timestamp once instead of inside every comparator call.
  return listings
    .map((listing) => ({ listing, key: numeric.key(listing) }))
    .sort((left, right) => byNumber(left.key, right.key, numeric.direction))
    .map((entry) => entry.listing);
}

/**
 * Finished listings (sold ones, and duplicates merged into another item) stay
 * out of the working list, but remain findable in search and Sold.
 */
export function visibleInInventory(
  listing: FilterableListing,
  tab: string,
  searching = false,
  selectedId: string | null = null,
): boolean {
  return !listing.settled_at || searching || tab === "sold" || Boolean(selectedId && listing.id === selectedId);
}

export function statusCounts(
  listings: FilterableListing[],
  searching = false,
  selectedId: string | null = null,
  retainedTab?: ListingStatusFilter,
): Record<string, number> {
  const counts: Record<string, number> = {};
  for (const listing of listings) {
    const status = retainedTab && listing.id === selectedId ? retainedTab : listingTab(listing);
    if (!visibleInInventory(listing, status, searching, selectedId)) continue;
    counts[status] = (counts[status] || 0) + 1;
  }
  return counts;
}

/** Every label in the inventory, deduped case-insensitively, with its count in one pass. */
export function labelFacets(listings: FilterableListing[]): { labels: string[]; counts: Record<string, number> } {
  const seen = new Map<string, string>();
  const counts: Record<string, number> = {};
  for (const listing of listings) {
    const own = new Set<string>();
    for (const label of listing.vendoo_labels || []) {
      const key = lower(label);
      if (!key) continue;
      own.add(key);
      if (!seen.has(key)) seen.set(key, label);
    }
    for (const key of own) counts[key] = (counts[key] || 0) + 1;
  }
  const labels = [...seen.values()].sort((left, right) => left.localeCompare(right, undefined, { sensitivity: "base" }));
  return { labels, counts };
}

/** Every label in the inventory, deduped case-insensitively. */
export function labelOptions(listings: FilterableListing[]): string[] {
  return labelFacets(listings).labels;
}

/**
 * Marketplace rows: the ones Settings shows, kept in that order, plus any other
 * the inventory uses. A marketplace nothing sits on yet is only worth a row when
 * the question is what is missing from it, which is what `includeUnused` asks.
 */
export function marketplaceOptionSets(
  listings: FilterableListing[],
  preferred: string[],
): { listed: string[]; missing: string[] } {
  const used = new Set<string>();
  for (const listing of listings) {
    for (const id of listedOn(listing)) used.add(id);
  }
  const extra = [...used].filter((id) => !preferred.includes(id)).sort();
  return {
    listed: [...preferred.filter((id) => used.has(id)), ...extra],
    missing: [...preferred, ...extra],
  };
}

export function marketplaceOptions(
  listings: FilterableListing[],
  preferred: string[],
  includeUnused = false,
): string[] {
  const sets = marketplaceOptionSets(listings, preferred);
  return includeUnused ? sets.missing : sets.listed;
}

export function activeFilterCount(filters: ListingFilters): number {
  // The selected status tab already shows itself, so the Filters badge counts
  // only the menu filters underneath it.
  return (
    filters.marketplaces.length +
    (filters.notListedMarketplaces?.length || 0) +
    (filters.notListed ? 1 : 0) +
    (filters.needsAction ? 1 : 0) +
    (filters.favorites ? 1 : 0) +
    (filters.flaggedForEdit ? 1 : 0) +
    filters.labels.length +
    (filters.excludeLabels?.length || 0) +
    (filters.unsent ? 1 : 0) +
    (filters.missingSale ? 1 : 0) +
    (filters.inactive ? 1 : 0) +
    (filters.priceDrift ? 1 : 0) +
    (filters.atPriceFloor ? 1 : 0) +
    (filters.missingSku ? 1 : 0) +
    (filters.staleDays ? 1 : 0)
  );
}

/**
 * A count short enough to sit in a status tab. Three tabs and their counts share
 * a sidebar that narrows to 200px, where "1121" is what pushes the labels into
 * each other.
 */
export function compactCount(value: number): string {
  if (!Number.isFinite(value) || value < 1000) return String(Math.max(0, Math.trunc(value || 0)));
  const thousands = value / 1000;
  if (thousands >= 100) return `${Math.round(thousands)}k`;
  return `${thousands.toFixed(1).replace(/\.0$/, "")}k`;
}

export function toggleValue(values: string[], value: string): string[] {
  return values.includes(value) ? values.filter((entry) => entry !== value) : [...values, value];
}

type MarketplaceFilterSlice = Pick<ListingFilters, "marketplaces" | "notListedMarketplaces" | "notListed">;

/** Toggle a "Listed on" marketplace, clearing contradictions in Not listed on / Anywhere. */
export function toggleMarketplaceFilter<T extends MarketplaceFilterSlice>(filters: T, id: string): T {
  const adding = !filters.marketplaces.includes(id);
  const marketplaces = toggleValue(filters.marketplaces, id);
  if (!adding) return { ...filters, marketplaces };
  return {
    ...filters,
    marketplaces,
    notListedMarketplaces: filters.notListedMarketplaces.filter((entry) => entry !== id),
    notListed: false,
  };
}

/** Toggle a "Not listed on" marketplace, clearing contradictions in Listed on / Anywhere. */
export function toggleNotListedMarketplaceFilter<T extends MarketplaceFilterSlice>(filters: T, id: string): T {
  const adding = !filters.notListedMarketplaces.includes(id);
  const notListedMarketplaces = toggleValue(filters.notListedMarketplaces, id);
  if (!adding) return { ...filters, notListedMarketplaces };
  return {
    ...filters,
    notListedMarketplaces,
    marketplaces: filters.marketplaces.filter((entry) => entry !== id),
    notListed: false,
  };
}

/** Toggle "Not listed anywhere", clearing specific marketplace picks when turning it on. */
export function toggleNotListedAnywhere<T extends MarketplaceFilterSlice>(filters: T): T {
  return filters.notListed
    ? { ...filters, notListed: false }
    : { ...filters, notListed: true, marketplaces: [], notListedMarketplaces: [] };
}

/** How many of these listings each marketplace carries, for the filter rows. */
export function marketplaceCounts(listings: FilterableListing[]): Record<string, number> {
  const counts: Record<string, number> = {};
  for (const listing of listings) {
    for (const id of new Set(listedOn(listing))) counts[id] = (counts[id] || 0) + 1;
  }
  return counts;
}

/** How many of these listings each of the marketplaces is missing from. */
export function notListedOnCounts(
  listings: FilterableListing[],
  marketplaces: string[],
  carried: Record<string, number> = marketplaceCounts(listings),
): Record<string, number> {
  return Object.fromEntries(marketplaces.map((id) => [id, listings.length - (carried[id] || 0)]));
}

/** The same for labels, keyed the way `labelOptions` names them. */
export function labelCounts(listings: FilterableListing[]): Record<string, number> {
  return labelFacets(listings).counts;
}

/** How many listings each staleness cutoff would keep, including the seller's own stale threshold. */
export function staleCounts(
  listings: FilterableListing[],
  now: number = Date.now(),
  thresholdDays?: number,
): Record<number, number> {
  const options = [...new Set([...STALE_DAY_OPTIONS, ...(thresholdDays ? [thresholdDays] : [])])].sort((a, b) => a - b);
  const counts: Record<number, number> = Object.fromEntries(options.map((days) => [days, 0]));
  for (const listing of listings) {
    if (String(listing.status || "draft") === "sold") continue;
    const age = listedDaysAgo(listing, now);
    for (const days of options) {
      if (days <= 0 || (age !== null && age >= days)) counts[days] += 1;
    }
  }
  return counts;
}

/** Listings edited since they were last sent to a marketplace. */
export function unsentCount(listings: FilterableListing[]): number {
  return listings.filter((listing) => Boolean(listing.unsent_edits)).length;
}

/** Listings the seller starred. */
export function favoriteCount(listings: FilterableListing[]): number {
  return listings.filter((listing) => Boolean(listing.favorite)).length;
}

export function flaggedForEditCount(listings: FilterableListing[]): number {
  return listings.filter((listing) => listing.edit_flag_reason != null).length;
}

/** Listings whose sale is missing details. */
export function missingSaleCount(listings: FilterableListing[]): number {
  return listings.filter((listing) => Boolean(listing.missing_sale_data?.length)).length;
}

/** Listings no marketplace carries. */
export function notListedCount(listings: FilterableListing[]): number {
  return listings.filter((listing) => listedOn(listing).length === 0).length;
}

/** Marketplaces where the last direct action failed or remained unconfirmed. */
export function failedMarketplaces(listing: FilterableListing): string[] {
  return Object.entries(listing.direct_records || {})
    .filter(([, record]) => Boolean(record?.failed) || record?.state === "unknown")
    .map(([id]) => id);
}

/** True when a listing failed to list/update on a marketplace or its status is failed. */
export function needsAction(listing: FilterableListing): boolean {
  return String(listing.status || "") === "failed" || failedMarketplaces(listing).length > 0;
}

/** Listings that need action after a failed or unconfirmed marketplace publish. */
export function needsActionCount(listings: FilterableListing[]): number {
  return listings.filter(needsAction).length;
}

/** A listing with no SKU to find it by on the shelf. */
export function missingSku(listing: FilterableListing): boolean {
  return !String(listing.sku || "").trim();
}

export type LabelFilterState = "include" | "exclude" | "none";

/** Whether a label is included (✓), excluded (✗) or neither. */
export function labelFilterState(filters: ListingFilters, label: string): LabelFilterState {
  const key = label.toLowerCase();
  if (filters.labels.some((value) => value.toLowerCase() === key)) return "include";
  if (filters.excludeLabels?.some((value) => value.toLowerCase() === key)) return "exclude";
  return "none";
}

/** One click moves a label from off, to included, to excluded, and back off. */
export function cycleLabelFilter(filters: ListingFilters, label: string): ListingFilters {
  const state = labelFilterState(filters, label);
  const key = label.toLowerCase();
  const labels = filters.labels.filter((value) => value.toLowerCase() !== key);
  const excludeLabels = (filters.excludeLabels || []).filter((value) => value.toLowerCase() !== key);
  if (state === "none") return { ...filters, labels: [...labels, label], excludeLabels };
  if (state === "include") return { ...filters, labels, excludeLabels: [...excludeLabels, label] };
  return { ...filters, labels, excludeLabels };
}

/** Listings still up somewhere but not for sale there. */
export function inactiveCount(listings: FilterableListing[]): number {
  return listings.filter((listing) => Boolean(listing.inactive_marketplaces?.length)).length;
}

/** Listings whose marketplace prices drifted from the pricing rules. */
export function priceDriftCount(listings: FilterableListing[]): number {
  return listings.filter((listing) => Boolean(listing.price_drift?.length)).length;
}

/** Live listings that Auto-Relist stepped down to their configured price floor. */
export function atPriceFloorCount(listings: FilterableListing[]): number {
  return listings.filter((listing) => Boolean(listing.price_floor_hits?.length)).length;
}

/** Listings without a SKU. */
export function missingSkuCount(listings: FilterableListing[]): number {
  return listings.filter(missingSku).length;
}

export type ActiveFilterChipKind =
  | "favorites"
  | "flaggedForEdit"
  | "marketplace"
  | "notListed"
  | "notListedMarketplace"
  | "needsAction"
  | "unsent"
  | "missingSale"
  | "inactive"
  | "priceDrift"
  | "atPriceFloor"
  | "missingSku"
  | "staleDays"
  | "label"
  | "excludeLabel";

export interface ActiveFilterChip {
  key: string;
  label: string;
  removeLabel: string;
  kind: ActiveFilterChipKind;
  value?: string;
}

/**
 * Every active filter in menu order, as removable chips shared by the sidebar
 * and the inventory table.
 */
export function activeFilterChips(filters: Partial<ListingFilters>): ActiveFilterChip[] {
  const chips: ActiveFilterChip[] = [];
  if (filters.favorites) {
    chips.push({
      key: "favorites",
      label: "Favorites",
      removeLabel: "Remove Favorites filter",
      kind: "favorites",
    });
  }
  if (filters.flaggedForEdit) {
    chips.push({
      key: "flaggedForEdit",
      label: "Flagged for edit",
      removeLabel: "Remove Flagged for edit filter",
      kind: "flaggedForEdit",
    });
  }
  for (const id of filters.marketplaces || []) {
    const name = marketplaceName(id);
    const label = `Listed on ${name}`;
    chips.push({
      key: `marketplace:${id}`,
      label,
      removeLabel: `Remove ${label} filter`,
      kind: "marketplace",
      value: id,
    });
  }
  if (filters.notListed) {
    chips.push({
      key: "not-listed",
      label: "Not listed anywhere",
      removeLabel: "Remove Not listed anywhere filter",
      kind: "notListed",
    });
  }
  for (const id of filters.notListedMarketplaces || []) {
    const name = marketplaceName(id);
    const label = `Not listed on ${name}`;
    chips.push({
      key: `not-listed-marketplace:${id}`,
      label,
      removeLabel: `Remove ${label} filter`,
      kind: "notListedMarketplace",
      value: id,
    });
  }
  if (filters.needsAction) {
    chips.push({
      key: "needs-action",
      label: "Needs action",
      removeLabel: "Remove Needs action filter",
      kind: "needsAction",
    });
  }
  if (filters.unsent) {
    chips.push({
      key: "unsent",
      label: "Unsent edits",
      removeLabel: "Remove Unsent edits filter",
      kind: "unsent",
    });
  }
  if (filters.missingSale) {
    chips.push({
      key: "missing-sale",
      label: "Missing sale details",
      removeLabel: "Remove Missing sale details filter",
      kind: "missingSale",
    });
  }
  if (filters.inactive) {
    chips.push({
      key: "inactive",
      label: "Inactive",
      removeLabel: "Remove Inactive filter",
      kind: "inactive",
    });
  }
  if (filters.priceDrift) {
    chips.push({
      key: "price-drift",
      label: "Price inconsistency",
      removeLabel: "Remove Price inconsistency filter",
      kind: "priceDrift",
    });
  }
  if (filters.atPriceFloor) {
    chips.push({
      key: "at-price-floor",
      label: "At price floor",
      removeLabel: "Remove At price floor filter",
      kind: "atPriceFloor",
    });
  }
  if (filters.missingSku) {
    chips.push({
      key: "missing-sku",
      label: "Missing SKU",
      removeLabel: "Remove Missing SKU filter",
      kind: "missingSku",
    });
  }
  if (filters.staleDays && filters.staleDays > 0) {
    const label = `Stale ${filters.staleDays}+ days`;
    chips.push({
      key: `stale:${filters.staleDays}`,
      label,
      removeLabel: `Remove ${label} filter`,
      kind: "staleDays",
    });
  }
  for (const rawLabel of filters.labels || []) {
    const label = `Label: ${rawLabel}`;
    chips.push({
      key: `label:${rawLabel.toLowerCase()}`,
      label,
      removeLabel: `Remove ${label} filter`,
      kind: "label",
      value: rawLabel,
    });
  }
  for (const rawLabel of filters.excludeLabels || []) {
    const label = `Exclude label: ${rawLabel}`;
    chips.push({
      key: `exclude-label:${rawLabel.toLowerCase()}`,
      label,
      removeLabel: `Remove ${label} filter`,
      kind: "excludeLabel",
      value: rawLabel,
    });
  }
  return chips;
}

/** Return a copy of `filters` with a single active filter chip removed. */
export function removeActiveFilter<T extends Partial<ListingFilters>>(
  filters: T,
  chip: ActiveFilterChip,
): T {
  switch (chip.kind) {
    case "favorites":
      return { ...filters, favorites: false };
    case "flaggedForEdit":
      return { ...filters, flaggedForEdit: false };
    case "marketplace":
      return {
        ...filters,
        marketplaces: (filters.marketplaces || []).filter((entry) => entry !== chip.value),
      };
    case "notListed":
      return { ...filters, notListed: false };
    case "notListedMarketplace":
      return {
        ...filters,
        notListedMarketplaces: (filters.notListedMarketplaces || []).filter(
          (entry) => entry !== chip.value,
        ),
      };
    case "needsAction":
      return { ...filters, needsAction: false };
    case "unsent":
      return { ...filters, unsent: false };
    case "missingSale":
      return { ...filters, missingSale: false };
    case "inactive":
      return { ...filters, inactive: false };
    case "priceDrift":
      return { ...filters, priceDrift: false };
    case "atPriceFloor":
      return { ...filters, atPriceFloor: false };
    case "missingSku":
      return { ...filters, missingSku: false };
    case "staleDays":
      return { ...filters, staleDays: 0 };
    case "label": {
      const target = (chip.value || "").toLowerCase();
      return {
        ...filters,
        labels: (filters.labels || []).filter((entry) => entry.toLowerCase() !== target),
      };
    }
    case "excludeLabel": {
      const target = (chip.value || "").toLowerCase();
      return {
        ...filters,
        excludeLabels: (filters.excludeLabels || []).filter(
          (entry) => entry.toLowerCase() !== target,
        ),
      };
    }
  }
}

function joinFilterNames(names: string[]): string {
  if (names.length === 0) return "";
  if (names.length === 1) return names[0];
  if (names.length === 2) return `${names[0]} and ${names[1]}`;
  return `${names.slice(0, -1).join(", ")}, and ${names[names.length - 1]}`;
}

/**
 * Seller-facing empty-list copy naming the active filters and/or search query,
 * paired with a Clear filters button so the seller can recover in one click.
 */
export function noMatchingListingsMessage(
  chips: readonly ActiveFilterChip[],
  searchQuery = "",
): string {
  const trimmed = searchQuery.trim();
  const filterNames = joinFilterNames(chips.map((chip) => chip.label));
  if (trimmed && filterNames) {
    return `No matching listings for "${trimmed}" with ${filterNames}.`;
  }
  if (trimmed) {
    return `No matching listings for "${trimmed}".`;
  }
  if (filterNames) {
    return `No matching listings for ${filterNames}.`;
  }
  return "No matching listings";
}
