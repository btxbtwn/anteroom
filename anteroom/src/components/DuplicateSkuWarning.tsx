import { createContext, useContext, useMemo, type ReactNode } from "react";
import { listingHref } from "../app/openListing";
import type { Listing } from "./sidebar/listingShelves";
import { InlineButton } from "./ui/button";

const BySku = createContext(new Map<string, Listing[]>());

function skuKey(value?: string | null) {
  return value?.replace(/\s+/g, "").toLowerCase();
}

/** Index the full inventory once, independent of the sidebar's filters. */
export function SkuInventory({ listings, children }: { listings?: readonly Listing[]; children: ReactNode }) {
  const index = useMemo(() => {
    const groups = new Map<string, Listing[]>();
    for (const listing of listings ?? []) {
      const key = skuKey(listing.sku);
      if (!key) continue;
      const group = groups.get(key);
      if (group) group.push(listing);
      else groups.set(key, [listing]);
    }
    return groups;
  }, [listings]);
  return <BySku.Provider value={index}>{children}</BySku.Provider>;
}

export function DuplicateSkuWarning({ sku, currentId, onClear }: {
  sku?: string | null;
  currentId?: string;
  onClear: () => void;
}) {
  const index = useContext(BySku);
  const key = skuKey(sku);
  const match = key && index.get(key)?.find(item => item.id !== currentId);
  if (!match) return null;
  return (
    <div role="status" className="mt-1 space-y-1 text-xs">
      <p className="font-medium text-warning-foreground">SKU already in use</p>
      <p className="break-words text-muted-foreground">{match.title || "Untitled listing"}</p>
      <div className="flex flex-wrap gap-x-3 gap-y-1">
        <InlineButton render={<a href={listingHref(match.id)} target="_blank" rel="noopener" />}>View listing</InlineButton>
        <InlineButton type="button" onClick={onClear}>Clear SKU</InlineButton>
      </div>
    </div>
  );
}
