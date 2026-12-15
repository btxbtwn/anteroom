export type DelistMarketplace = "ebay" | "etsy" | "poshmark" | "mercari" | "depop";
export interface MarketplaceListing {
  url: string | null;
  listing_id: string | null;
  source: "anteroom" | "vendoo" | "seller" | null;
  sold_here: boolean;
  state: "live" | "deleting" | "deleted" | "failed";
  error?: string | null;
  error_code?: string | null;
  /** The marketplace's own words when a delist failed. */
  marketplace_message?: string | null;
  at?: string | null;
  /** The marketplace no longer had the listing when Anteroom went to delist it; who removed it isn't known. */
  already_gone?: boolean;
  /** The marketplace refused the delete because the listing had already sold there. */
  ended_by_sale?: boolean;
  verification?: "checking" | "waiting_for_chrome" | "reconnect" | "needs_review" | "still_present" | "removed";
}
/** What reading this item's live listings found just now: a sale it had not recorded yet, if any. */
export interface SalesCheck {
  ok: boolean;
  /** Marketplaces read this time; each shop is read at most once a minute. */
  checked: DelistMarketplace[];
  /** Sale IDs recorded, empty when nothing had sold. */
  recorded: string[];
  skipped: string | null;
  listings: MarketplaceListings;
}
/** The seller's correction to what Anteroom knows; it never changes the marketplace. */
export type MarketplaceMark = "listed" | "sold" | "not_listed";
export type MarketplaceListings = Partial<Record<DelistMarketplace, MarketplaceListing>>;
/** Where a sale can be recorded: a marketplace, or anywhere else (in person, Instagram). */
export type SaleMarketplace = DelistMarketplace | "other";
/** Mark as sold: the sale and its amounts, as decimal strings. Recording it never delists anything. */
export interface SellerSale {
  marketplace: SaleMarketplace;
  sold_on: string;
  quantity: number;
  currency: "USD";
  item_revenue?: string | null;
  shipping_credit?: string | null;
  fees?: string | null;
  shipping_cost?: string | null;
  request_id: string;
}
export interface SellerSaleResult {
  status: string;
  units_sold: number;
  quantity: number;
  listings: MarketplaceListings;
  /** Live listings elsewhere the seller may delist through the confirmed Delist. Never delisted here. */
  delist_offer: DelistMarketplace[];
}
export type MarketplaceHistoryEventType = "listed" | "delisted" | "relisted" | "sold" | "already_gone" | "marked_not_listed";
export interface MarketplaceHistoryEvent {
  id: string;
  marketplace: DelistMarketplace;
  type: MarketplaceHistoryEventType;
  at: string;
  listingId?: string | null;
  listingUrl?: string | null;
  price?: number | null;
  current?: boolean;
}
export interface MarketplaceHistoryResponse {
  history: {
    id: string;
    marketplace: DelistMarketplace;
    listingId: string | null;
    listingUrl: string | null;
    listedPrice: number | null;
    listedAt: string | null;
    endedAt: string;
    endReason: string;
  }[];
  events: MarketplaceHistoryEvent[];
}
