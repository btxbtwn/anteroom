import type { DirectRecord } from "../../api/types";
import type { PriceDrift, PriceFloorHit } from "../../api/contract.gen";

export type Listing = {
  id: string;
  title?: string | null;
  status?: string | null;
  scheduled_publish_at?: string | null;
  /** Why the seller parked this draft ("Needs model photo"); it stays out of scheduling until cleared. */
  draft_hold_reason?: string | null;
  settled_at?: string | null;
  unsettled_at?: string | null;
  created_at?: string;
  updated_at?: string;
  cover_photo_url?: string | null;
  vendoo_cover_url?: string | null;
  sku?: string | null;
  price?: number | null;
  vendoo_labels?: string[];
  vendoo_listed_at?: string | null;
  sold_at?: string | null;
  vendoo_marketplaces?: string[];
  direct_marketplaces?: string[];
  /** Marketplaces a sold item sold on; their listing records may still read live. */
  sold_marketplaces?: string[];
  direct_records?: Record<string, DirectRecord>;
  vendoo_listing_urls?: Record<string, string>;
  removed_marketplaces?: string[];
  units_sold?: number;
  missing_sale_data?: string[];
  quantity?: number | null;
  vendoo_listed_dates?: Record<string, string>;
  vendoo_sold_dates?: Record<string, string>;
  /** When the longest-standing live listing went up, counting Anteroom's own listings. */
  oldest_listed_at?: string | null;
  vendoo_form_updated_at?: string | null;
  vendoo_relist_pending?: string[];
  unsent_edits?: boolean;
  etsy_eligible?: boolean;
  /** Marketplaces where the listing is still up but not for sale. */
  inactive_marketplaces?: string[];
  /** Marketplace prices that differ from the seller's pricing rules. */
  price_drift?: PriceDrift[];
  /** Live marketplaces where Auto-Relist reached the rule's configured price floor. */
  price_floor_hits?: PriceFloorHit[];
  /** Starred by the seller. */
  favorite?: boolean;
  edit_flag_reason?: string | null;
};

function timestampMs(value?: string | null): number {
  if (!value) return 0;
  const parsed = Date.parse(value);
  return Number.isNaN(parsed) ? 0 : parsed;
}

export function activeAnchorMs(listing: Listing): number {
  return Math.max(timestampMs(listing.updated_at), timestampMs(listing.unsettled_at), timestampMs(listing.created_at));
}

/** The latest sale on the sales ledger, the date Analytics shows for it. */
export function soldAtMs(listing: { sold_at?: string | null }): number {
  return timestampMs(listing.sold_at);
}

/** A finished listing sorts by its latest sale, or by when it was finished if that came later. */
export function settledAnchorMs(listing: Listing): number {
  return Math.max(soldAtMs(listing), timestampMs(listing.settled_at)) || timestampMs(listing.updated_at);
}

/** Sort by an anchor computed once per listing, not on every comparator call. */
export function sortedByActiveAnchor<T extends Listing>(listings: T[]): T[] {
  return listings
    .map((listing) => ({ listing, anchor: activeAnchorMs(listing) }))
    .sort((left, right) => right.anchor - left.anchor)
    .map((entry) => entry.listing);
}

export function sortedBySettledAnchor<T extends Listing>(listings: T[]): T[] {
  return listings
    .map((listing) => ({ listing, anchor: settledAnchorMs(listing) }))
    .sort((left, right) => right.anchor - left.anchor || left.listing.id.localeCompare(right.listing.id))
    .map((entry) => entry.listing);
}

export function compactRelativeTime(iso?: string | null, now = Date.now()): string {
  const then = timestampMs(iso);
  if (!then) return "";
  const sec = Math.max(0, Math.round((now - then) / 1000));
  if (sec < 45) return "now";
  const min = Math.round(sec / 60);
  if (min < 60) return `${min}m`;
  const hr = Math.round(min / 60);
  if (hr < 24) return `${hr}h`;
  const day = Math.round(hr / 24);
  if (day < 7) return `${day}d`;
  const week = Math.round(day / 7);
  if (week < 5) return `${week}w`;
  const month = Math.round(day / 30);
  if (month < 12) return `${month}mo`;
  return `${Math.round(day / 365)}y`;
}
