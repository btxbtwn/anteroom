import { filterListings, listingTab, sortListings, visibleInInventory, type ListingFilters } from "../inventoryFilters";
import { sortedByActiveAnchor, sortedBySettledAnchor, type Listing } from "./listingShelves";

/**
 * The sidebar's rows for a search and filter set: open listings above
 * finished ones (unless another sort orders the whole list), finished ones
 * only while searching or on their own tab, and the listing that is open in
 * the editor kept on screen even after it moves to another tab.
 */
export function shelveListings(
  listings: Listing[],
  needle: string,
  filters: ListingFilters,
  openListingId: string | null,
): { shown: Listing[]; matched: number } {
  const visible = filterListings(listings, needle, filters);
  const active = sortedByActiveAnchor(visible.filter((listing) => !listing.settled_at));
  const settled = sortedBySettledAnchor(visible.filter((listing) => listing.settled_at));
  const ordered = sortListings([...active, ...settled], filters.sort);
  const shown = ordered.filter((listing) => visibleInInventory(listing, filters.status, Boolean(needle)));
  if (openListingId && !shown.some((listing) => listing.id === openListingId)) {
    // A sale or a send while the editor is open moves the item to another tab;
    // its row stays here until the seller opens something else.
    const own = listings.find((listing) => listing.id === openListingId);
    const open = own
      && filterListings([own], needle, { ...filters, status: listingTab(own) })[0];
    if (open) shown.unshift(open);
  }
  return { shown, matched: ordered.length };
}
