/** The quantity a listing has on one marketplace, as the inventory table shows it. */
import { marketplaceCell, type TableListing } from "./inventoryTable";

export interface MarketplaceQuantity {
  /** The live listing's quantity there, or null when Anteroom does not know it. */
  amount: number | null;
  /** The quantity label, or null when Anteroom does not know it. */
  label: string | null;
  /** Known, and not the item's own quantity: the marketplace has its own stock (Poshmark Single Item, Mercari). */
  differs: boolean;
}

const LIVE = new Set(["published", "pending_review"]);

/**
 * Only a listed cell has a quantity: what the last confirmed List or Update
 * sent, or what a verified read found. A listing linked by hand or imported
 * from elsewhere has no known quantity, and the table says nothing rather than
 * guessing. The table only shows it when it differs from General.
 */
export function marketplaceQuantity(
  listing: TableListing & { quantity?: number | null },
  marketplace: string,
): MarketplaceQuantity | null {
  if (marketplaceCell(listing, marketplace).kind !== "listed") return null;
  const record = listing.direct_records?.[marketplace];
  const amount = record && LIVE.has(record.state) && typeof record.quantity === "number" ? record.quantity : null;
  if (amount == null) return { amount: null, label: null, differs: false };
  const base = listing.quantity;
  return { amount, label: `Qty ${amount}`, differs: typeof base === "number" && base !== amount };
}

/** What a screen reader and the tooltip say about a differing marketplace quantity. */
export function marketplaceQuantityDescription(
  quantity: MarketplaceQuantity,
  marketplaceName: string,
  baseQuantity: number | null | undefined,
): string | null {
  if (quantity.amount == null || !quantity.label) return null;
  if (quantity.differs && typeof baseQuantity === "number") {
    return `${quantity.label} on ${marketplaceName}, item quantity ${baseQuantity}`;
  }
  return `${quantity.label} on ${marketplaceName}`;
}
