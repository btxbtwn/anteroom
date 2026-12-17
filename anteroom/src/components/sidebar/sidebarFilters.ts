import { useSyncExternalStore } from "react";
import {
  DEFAULT_LISTING_FILTERS,
  LISTING_SORTS,
  LISTING_STATUS_TABS,
  listingTab,
  type ListingFilters,
  type ListingSortId,
  type ListingStatusFilter,
} from "../inventoryFilters";
import type { Listing } from "./listingShelves";
import { inventoryViewStorageKey, onInventoryViewScopeChange } from "../../lib/inventoryViewStorage";

export interface FollowedListing {
  id: string;
  tab: ListingStatusFilter;
}

export interface SidebarFilterState {
  filters: ListingFilters;
  followed: FollowedListing | null;
}

const FILTERS_STORAGE_KEY = "anteroom.listingFilters.v1";

/**
 * The sidebar's active tab, sort, filters and open-item tab retention.
 * Shared between ListingSidebar and ListingItemPager through an external store
 * (just like listingSearch.ts) so changing tabs, sorts or filters never
 * re-renders App or the open listing editor. Collapsing the desktop sidebar
 * keeps the seller's active filters, and session storage keeps them across a
 * reload.
 */

function storage(): Storage | undefined {
  try {
    return globalThis.sessionStorage;
  } catch {
    return undefined;
  }
}

function stringList(value: unknown, fallback: readonly string[]): string[] {
  return Array.isArray(value)
    ? value.filter((entry): entry is string => typeof entry === "string")
    : [...fallback];
}

function bool(value: unknown, fallback: boolean): boolean {
  return typeof value === "boolean" ? value : fallback;
}

function sanitizeFilters(value: unknown): ListingFilters {
  const raw = value && typeof value === "object" ? value as Record<string, unknown> : {};
  const defaults = DEFAULT_LISTING_FILTERS;
  return {
    status: LISTING_STATUS_TABS.includes(raw.status as ListingStatusFilter)
      ? raw.status as ListingStatusFilter
      : defaults.status,
    favorites: bool(raw.favorites, defaults.favorites),
    flaggedForEdit: bool(raw.flaggedForEdit, defaults.flaggedForEdit),
    marketplaces: stringList(raw.marketplaces, defaults.marketplaces),
    notListedMarketplaces: stringList(raw.notListedMarketplaces, defaults.notListedMarketplaces),
    labels: stringList(raw.labels, defaults.labels),
    excludeLabels: stringList(raw.excludeLabels, defaults.excludeLabels),
    notListed: bool(raw.notListed, defaults.notListed),
    needsAction: bool(raw.needsAction, defaults.needsAction),
    unsent: bool(raw.unsent, defaults.unsent),
    missingSale: bool(raw.missingSale, defaults.missingSale),
    inactive: bool(raw.inactive, defaults.inactive),
    priceDrift: bool(raw.priceDrift, defaults.priceDrift),
    atPriceFloor: bool(raw.atPriceFloor, defaults.atPriceFloor),
    missingSku: bool(raw.missingSku, defaults.missingSku),
    staleDays: typeof raw.staleDays === "number" && Number.isFinite(raw.staleDays) && raw.staleDays > 0
      ? Math.trunc(raw.staleDays)
      : defaults.staleDays,
    sort: LISTING_SORTS.some((option) => option.id === raw.sort)
      ? raw.sort as ListingSortId
      : defaults.sort,
  };
}

function loadFilters(): ListingFilters | null {
  const key = inventoryViewStorageKey(FILTERS_STORAGE_KEY);
  if (!key) return null;
  try {
    const raw = storage()?.getItem(key);
    if (!raw) return null;
    return sanitizeFilters(JSON.parse(raw));
  } catch {
    return null;
  }
}

function persistFilters(filters: ListingFilters): void {
  const key = inventoryViewStorageKey(FILTERS_STORAGE_KEY);
  if (!key) return;
  try {
    storage()?.setItem(key, JSON.stringify(filters));
  } catch {
    // Storage blocked or full: the sidebar still remembers filters until reload.
  }
}

const loadedFilters = loadFilters();
let state: SidebarFilterState = {
  filters: loadedFilters ?? DEFAULT_LISTING_FILTERS,
  followed: null,
};
const listeners = new Set<() => void>();

function emit(next: SidebarFilterState): void {
  const filtersChanged = next.filters !== state.filters;
  state = next;
  if (filtersChanged) persistFilters(next.filters);
  listeners.forEach((listener) => listener());
}

export function getSidebarFilters(): SidebarFilterState {
  return state;
}

export function setSidebarFilters(filters: ListingFilters): void {
  if (filters === state.filters) return;
  emit({ ...state, filters });
}

/**
 * Opening a listing shows its own tab, so a draft just started appears under
 * Draft and a listing opened from a link sits among its kind. The tab moves
 * once per listing opened; the seller can pick another tab while it is open.
 */
export function syncFollowedListing(
  openListingId: string | null,
  openListing: Listing | undefined,
): void {
  if (!openListingId) {
    if (state.followed !== null) emit({ ...state, followed: null });
    return;
  }
  if (!openListing || openListingId === state.followed?.id) return;
  const tab = listingTab(openListing);
  const filters = tab !== state.filters.status ? { ...state.filters, status: tab } : state.filters;
  emit({ filters, followed: { id: openListingId, tab } });
}

/**
 * The open listing keeps its row on the tab it was opened from, even after
 * it sells or goes live there; another tab shows only its own listings.
 */
export function keptOpenListingId(
  openListingId: string | null,
  followed: FollowedListing | null,
  status: ListingStatusFilter,
): string | null {
  return followed && followed.id === openListingId && followed.tab === status ? openListingId : null;
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useSidebarFilters(): SidebarFilterState {
  return useSyncExternalStore(subscribe, getSidebarFilters, getSidebarFilters);
}


onInventoryViewScopeChange(() => {
  state = { filters: loadFilters() ?? DEFAULT_LISTING_FILTERS, followed: null };
  listeners.forEach((listener) => listener());
});

export function resetSidebarFiltersForTest(): void {
  const key = inventoryViewStorageKey(FILTERS_STORAGE_KEY);
  try {
    if (key) storage()?.removeItem(key);
  } catch {
    // Storage blocked or unavailable in tests.
  }
  state = { filters: DEFAULT_LISTING_FILTERS, followed: null };
  listeners.forEach((listener) => listener());
}

export function reloadSidebarFiltersForTest(): void {
  state = { filters: loadFilters() ?? DEFAULT_LISTING_FILTERS, followed: null };
  listeners.forEach((listener) => listener());
}
