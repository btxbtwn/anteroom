import { useSyncExternalStore } from "react";
import {
  DEFAULT_LISTING_FILTERS,
  listingTab,
  type ListingFilters,
  type ListingStatusFilter,
} from "../inventoryFilters";
import type { Listing } from "./listingShelves";

export interface FollowedListing {
  id: string;
  tab: ListingStatusFilter;
}

export interface SidebarFilterState {
  filters: ListingFilters;
  followed: FollowedListing | null;
}

/**
 * The sidebar's active tab, sort, filters and open-item tab retention.
 * Shared between ListingSidebar and ListingItemPager through an external store
 * (just like listingSearch.ts) so changing tabs, sorts or filters never
 * re-renders App or the open listing editor, and collapsing the desktop
 * sidebar keeps the seller's active filters intact.
 */
let state: SidebarFilterState = {
  filters: DEFAULT_LISTING_FILTERS,
  followed: null,
};
const listeners = new Set<() => void>();

function emit(next: SidebarFilterState): void {
  state = next;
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
