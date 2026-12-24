import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { BulkMarketplaceAction } from "../../api/bulkMarketplace";
import {
  bulkRegenerateToast,
  listingCanRegenerate,
  toggleListingSelection,
  type BulkPriceDrop,
  type BulkRegenerateListing,
} from "../../bulkRegenerate";
import { isConfirmDialogOpen } from "../../ui/confirmDialog";
import { toastManager } from "../ui/toast";
import type { BulkRegenerate } from "../useBulkRegenerate";
import type { Listing } from "./listingShelves";

export type ListingSelection = ReturnType<typeof useListingSelection>;

/**
 * Select mode in the sidebar: which listings are picked for a bulk Regenerate
 * or Mark down, and the price and review prompts that run before a rewrite.
 */
export function useListingSelection({
  eligibleIds,
  listingsById,
  bulk,
  active = true,
}: {
  eligibleIds: string[];
  listingsById: ReadonlyMap<string, Listing>;
  bulk: BulkRegenerate;
  /** False while the sidebar is hidden so Escape outside it does not clear the selection. */
  active?: boolean;
}) {
  const [selecting, setSelecting] = useState(false);
  const [pricePrompt, setPricePrompt] = useState<BulkRegenerateListing[] | null>(null);
  // Photos, labels and measurements are checked before anything is wiped.
  const [reviewPrompt, setReviewPrompt] = useState<
    { rows: BulkRegenerateListing[]; drops?: ReadonlyMap<string, BulkPriceDrop> } | null
  >(null);
  const [pickedIds, setPickedIds] = useState<Set<string>>(() => new Set());
  const [markdownIds, setMarkdownIds] = useState<string[] | null>(null);
  const [copyIds, setCopyIds] = useState<string[] | null>(null);
  const [bundleIds, setBundleIds] = useState<string[] | null>(null);
  const [editIds, setEditIds] = useState<string[] | null>(null);
  const [priceIds, setPriceIds] = useState<string[] | null>(null);
  const [shippingIds, setShippingIds] = useState<string[] | null>(null);
  const [marketIds, setMarketIds] = useState<string[] | null>(null);
  const [marketAction, setMarketAction] = useState<BulkMarketplaceAction>("list");
  const [promoteIds, setPromoteIds] = useState<string[] | null>(null);
  const [deleteIds, setDeleteIds] = useState<string[] | null>(null);
  const selectionAnchor = useRef<string | null>(null);
  const selectionVersion = useRef(0);

  const selectedIds = useMemo(() => {
    if (pickedIds.size === 0) return pickedIds;
    const eligible = new Set(eligibleIds);
    let changed = false;
    const next = new Set<string>();
    for (const id of pickedIds) {
      if (eligible.has(id)) next.add(id);
      else changed = true;
    }
    return changed ? next : pickedIds;
  }, [eligibleIds, pickedIds]);

  const exitSelecting = useCallback(() => {
    selectionVersion.current += 1;
    setSelecting(false);
    setPickedIds(new Set());
    selectionAnchor.current = null;
  }, []);

  useEffect(() => {
    if (!selecting || !active) return;
    const onKey = (event: globalThis.KeyboardEvent) => {
      if (event.key !== "Escape" || isConfirmDialogOpen() || pricePrompt || reviewPrompt || markdownIds || editIds || priceIds || shippingIds || copyIds || bundleIds || marketIds || promoteIds || deleteIds) return;
      exitSelecting();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [selecting, active, pricePrompt, reviewPrompt, markdownIds, editIds, priceIds, shippingIds, copyIds, bundleIds, marketIds, promoteIds, deleteIds, exitSelecting]);

  const toggleSelect = useCallback((id: string, shift: boolean, orderedIds: readonly string[]) => {
    selectionVersion.current += 1;
    setPickedIds((prev) => {
      const eligible = new Set(eligibleIds);
      const visible = new Set<string>();
      for (const picked of prev) {
        if (eligible.has(picked)) visible.add(picked);
      }
      const next = toggleListingSelection(visible, id, orderedIds, shift, selectionAnchor.current);
      selectionAnchor.current = next.anchorId;
      return next.selected;
    });
  }, [eligibleIds]);

  const toggleSelectAll = useCallback(() => {
    selectionVersion.current += 1;
    setPickedIds((prev) => {
      const allSelected = eligibleIds.length > 0 && eligibleIds.every((id) => prev.has(id));
      selectionAnchor.current = null;
      return allSelected ? new Set() : new Set(eligibleIds);
    });
  }, [eligibleIds]);

  const finishRegenerate = useCallback(async (
    ids: string[],
    drops?: ReadonlyMap<string, BulkPriceDrop>,
  ) => {
    const titles = new Map(ids.map((id) => {
      const listing = listingsById.get(id);
      return [id, listing?.title || "Untitled"];
    }));
    // The progress bar stays visible while the seller selects other work.
    exitSelecting();
    const version = selectionVersion.current;
    const result = await bulk.start(ids, titles, "rewrite", drops);
    if (!result) return;
    if (result.failed.length > 0 && selectionVersion.current === version) {
      setPickedIds(new Set(result.failed.map((item) => item.id)));
      setSelecting(true);
    }
    toastManager.add(bulkRegenerateToast(result));
  }, [bulk, exitSelecting, listingsById]);

  const regenerateIds = useMemo(() => eligibleIds.filter((id) => selectedIds.has(id) && (
    listingsById.has(id) && listingCanRegenerate(listingsById.get(id)!)
  )), [eligibleIds, listingsById, selectedIds]);

  const regenerateSelected = useCallback(async () => {
    const ids = regenerateIds;
    if (!ids.length) return;
    const rows: BulkRegenerateListing[] = ids.map((id) => {
      const listing = listingsById.get(id);
      const price = listing?.price;
      return {
        id,
        title: listing?.title || "Untitled",
        price: price != null && price > 0 ? price : null,
      };
    });
    if (!rows.some((row) => row.price != null)) {
      setReviewPrompt({ rows });
      return;
    }
    setPricePrompt(rows);
  }, [regenerateIds, listingsById]);

  return {
    selecting,
    setSelecting,
    selectedIds,
    exitSelecting,
    toggleSelect,
    toggleSelectAll,
    regenerateSelected,
    regenerateIds,
    finishRegenerate,
    pricePrompt,
    setPricePrompt,
    reviewPrompt,
    setReviewPrompt,
    markdownIds,
    setMarkdownIds,
    editIds,
    setEditIds,
    priceIds,
    setPriceIds,
    shippingIds,
    setShippingIds,
    copyIds,
    setCopyIds,
    bundleIds,
    setBundleIds,
    marketIds,
    setMarketIds,
    marketAction,
    setMarketAction,
    listingsById,
    promoteIds,
    setPromoteIds,
    deleteIds,
    setDeleteIds,
  };
}
