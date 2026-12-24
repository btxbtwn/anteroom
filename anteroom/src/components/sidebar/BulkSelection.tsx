import { lazy, Suspense } from "react";
import { BulkCopyDialog } from "../BulkCopyDialog";
import { BundleCreateDialog } from "../BundleCreateDialog";
import { BulkDeleteDialog } from "../BulkDeleteDialog";
import { BulkEditDialog } from "../BulkEditDialog";
import { useEditFlags } from "../listingEditFlags";
import { BulkMarketplaceDialog } from "../BulkMarketplaceDialog";
import { PromotionDialog } from "../PromotionDialog";
import { BulkRegeneratePriceDialog } from "../BulkRegeneratePriceDialog";
import { RegenerateReviewDialog } from "../RegenerateReviewDialog";
import type { BulkRegenerate, BulkRegenerateRun } from "../useBulkRegenerate";
import type { ListingSelection } from "./useListingSelection";
import { liveUpdateHandoff } from "../../bulkMarketplace";
import { useWorkspaceRuntime } from "../../app/runtime";
import { ChevronDownIcon } from "lucide-react";
import { Button } from "../ui/button";
import { Menu, MenuItem, MenuPopup, MenuSeparator, MenuTrigger } from "../ui/menu";
import { Spinner } from "../ui/spinner";

const BulkPriceDropDialog = lazy(() => import("../BulkPriceDropDialog").then((module) => ({ default: module.BulkPriceDropDialog })));

/** The bar under the list while selecting or while a bulk run is going.
 *  Like Polaris's bulk actions: the count leads, the common actions sit in
 *  the bar, the rest wait in More, and only Delete is styled destructive.
 *  Nothing acts until a listing is selected. */
export function BulkActionBar({
  bulk,
  selection,
  eligibleIds,
  editPhotos,
}: {
  bulk: BulkRegenerate;
  selection: ListingSelection;
  eligibleIds: string[];
  editPhotos?: (ids: string[]) => void;
}) {
  const { features } = useWorkspaceRuntime();
  const saveFlags = useEditFlags();
  const { selectedIds, toggleSelectAll, regenerateSelected, setMarkdownIds, setEditIds, setPriceIds, setShippingIds, setCopyIds, setBundleIds, setMarketIds, setMarketAction, setPromoteIds, setDeleteIds, exitSelecting } = selection;
  const count = selectedIds.size;
  const picked = () => eligibleIds.filter((id) => selectedIds.has(id));
  const none = count === 0;
  const allPicked = eligibleIds.length > 0 && eligibleIds.every((id) => selectedIds.has(id));
  const share = features.has("marketplace_actions");
  const edit = features.has("bulk_edit");
  const regenerate = features.has("bulk_regenerate");
  const remove = features.has("bulk_delete");
  const studio = features.has("photo_studio") && editPhotos;
  return (
    <div
      className="flex shrink-0 flex-col gap-2 border-t border-sidebar-border px-(--sidebar-content-inset) py-2 max-[900px]:sticky max-[900px]:bottom-0 max-[900px]:z-10 max-[900px]:bg-sidebar max-[900px]:pb-[max(8px,env(safe-area-inset-bottom,0px))]"
      data-bulk-bar
      role="region"
      aria-label="Bulk listing actions"
    >
      <div className="flex min-w-0 items-center gap-1.5">
        <p role="status" className="min-w-0 flex-1 px-1 text-xs font-medium leading-snug text-sidebar-foreground tabular-nums">
          {bulkStatusLabel(bulk.run, count, eligibleIds.length)}
        </p>
        <Button type="button" variant="ghost" size="xs" disabled={eligibleIds.length === 0} onClick={toggleSelectAll}>
          {allPicked ? "Select none" : "Select all"}
        </Button>
        <Button
          type="button"
          variant="ghost"
          size="xs"
          disabled={Boolean(bulk.run?.cancelRequested)}
          onClick={() => {
            if (bulk.running) bulk.cancel();
            else exitSelecting();
          }}
        >
          {bulk.running ? (bulk.run?.cancelRequested ? "Finishing…" : "Stop batch") : "Cancel"}
        </Button>
      </div>
      <div className="flex flex-wrap gap-1.5">
        {features.has("marketplace_actions") && (<Button type="button" variant="outline" size="xs" disabled={none || count > 100}
          title="Review List, Delist, Relist, Update or Mark as not listed on named marketplaces for up to 100 listings" onClick={() => { setMarketAction("list"); setMarketIds(picked()); }}>Marketplaces</Button>)}
        {edit && (<Button type="button" variant="outline" size="xs" disabled={none || count > 300}
          title="Review local field and label changes for up to 300 listings" onClick={() => setEditIds(picked())}>Edit fields</Button>)}
        {edit && (<Button type="button" variant="outline" size="xs" disabled={none || count > 300}
          title="Set a fixed price or change each selected listing’s price by a percent or dollar amount" onClick={() => setPriceIds(picked())}>Change price</Button>)}
        {features.has("bulk_markdowns") && (<Button type="button" variant="outline" size="xs" disabled={none}
          title="Review a lower price for each selected listing. Saves in Anteroom only." onClick={() => setMarkdownIds(picked())}>Mark down</Button>)}
        {features.has("bulk_copy") && (<Button type="button" variant="outline" size="xs" disabled={none || count > 300}
          title="Review separate draft copies of up to 300 selected items" onClick={() => setCopyIds(picked())}>Copy items</Button>)}
        {features.has("bulk_copy") && (<Button type="button" variant="outline" size="xs" disabled={count < 2 || count > 20}
          title="Combine 2 to 20 selected items into one local bundle draft" onClick={() => setBundleIds(picked())}>Bundle</Button>)}
        <Menu>
          <MenuTrigger disabled={none} render={<Button type="button" variant="outline" size="xs" />}>
            More<ChevronDownIcon aria-hidden />
          </MenuTrigger>
          <MenuPopup align="start" side="top" width="content">
            <MenuItem disabled={saveFlags.isPending} onClick={() => saveFlags.mutate({ ids: picked(), flagged: true })}>Flag for edit</MenuItem>
            <MenuItem disabled={saveFlags.isPending} onClick={() => saveFlags.mutate({ ids: picked(), flagged: false })}>Clear edit flags</MenuItem>
            {(share || regenerate || remove || studio || edit) && <MenuSeparator />}
            {edit && <MenuItem disabled={count > 300} onClick={() => setShippingIds(picked())}>Shipping preset…</MenuItem>}
            {studio && <MenuItem onClick={() => studio(picked())}>Edit photos…</MenuItem>}
            {share && <MenuItem disabled={count > 100} onClick={() => setPromoteIds(picked())}>Promotions &amp; offers…</MenuItem>}
            {regenerate && <MenuItem disabled={selection.regenerateIds.length === 0} onClick={() => { void regenerateSelected(); }}>Regenerate…</MenuItem>}
            {remove && (share || regenerate || studio || edit) && <MenuSeparator />}
            {remove && <MenuItem variant="destructive" disabled={count > 300} onClick={() => setDeleteIds(picked())}>Delete…</MenuItem>}
          </MenuPopup>
        </Menu>
      </div>
    </div>
  );
}

/** The price, Mark down and review dialogs a bulk action opens. */
export function BulkSelectionDialogs({ selection, onOpenListing }: { selection: ListingSelection; onOpenListing: (id: string) => void }) {
  const { features, actionMarketplaces } = useWorkspaceRuntime();
  const {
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
    pricePrompt,
    setPricePrompt,
    reviewPrompt,
    setReviewPrompt,
    markdownIds,
    setMarkdownIds,
    exitSelecting,
    finishRegenerate,
  } = selection;
  const canUpdateLive = features.has("marketplace_actions");
  const resolveLiveUpdate = canUpdateLive
    ? (ids: readonly string[]) => liveUpdateHandoff(ids, listingsById, actionMarketplaces)
    : undefined;
  const openLiveUpdate = canUpdateLive
    ? (ids: string[]) => {
      setEditIds(null);
      setPriceIds(null);
      setShippingIds(null);
      setMarkdownIds(null);
      setMarketAction("update");
      setMarketIds(ids);
    }
    : undefined;
  return (
    <>
      {copyIds ? <BulkCopyDialog conversationIds={copyIds} onOpenListing={(id) => { setCopyIds(null); exitSelecting(); onOpenListing(id); }} onClose={() => { setCopyIds(null); exitSelecting(); }} /> : null}
      {bundleIds ? <BundleCreateDialog conversationIds={bundleIds} onOpenListing={(id) => { setBundleIds(null); exitSelecting(); onOpenListing(id); }} onClose={() => { setBundleIds(null); exitSelecting(); }} /> : null}
      {marketIds ? <BulkMarketplaceDialog conversationIds={marketIds} initialAction={marketAction} onClose={() => { setMarketIds(null); setMarketAction("list"); exitSelecting(); }} /> : null}
      {promoteIds ? <PromotionDialog conversationIds={promoteIds} onClose={() => { setPromoteIds(null); exitSelecting(); }} /> : null}
      {deleteIds ? <BulkDeleteDialog conversationIds={deleteIds} onClose={() => { setDeleteIds(null); exitSelecting(); }} /> : null}
      {editIds ? <BulkEditDialog conversationIds={editIds} resolveLiveUpdate={resolveLiveUpdate} onUpdateLive={openLiveUpdate} onClose={() => { setEditIds(null); exitSelecting(); }} /> : null}
      {priceIds ? <BulkEditDialog conversationIds={priceIds} initialMode="price" resolveLiveUpdate={resolveLiveUpdate} onUpdateLive={openLiveUpdate} onClose={() => { setPriceIds(null); exitSelecting(); }} /> : null}
      {shippingIds ? <BulkEditDialog conversationIds={shippingIds} initialMode="shipping" resolveLiveUpdate={resolveLiveUpdate} onUpdateLive={openLiveUpdate} onClose={() => { setShippingIds(null); exitSelecting(); }} /> : null}
      {pricePrompt ? (
        <BulkRegeneratePriceDialog
          listings={pricePrompt}
          onClose={() => setPricePrompt(null)}
          onConfirm={(drops) => {
            const rows = pricePrompt;
            setPricePrompt(null);
            setReviewPrompt({ rows, drops });
          }}
        />
      ) : null}
      {markdownIds ? (
        <Suspense fallback={null}>
          <BulkPriceDropDialog
            conversationIds={markdownIds}
            resolveLiveUpdate={resolveLiveUpdate}
            onUpdateLive={openLiveUpdate}
            onClose={() => {
              setMarkdownIds(null);
              exitSelecting();
            }}
          />
        </Suspense>
      ) : null}
      {reviewPrompt ? (
        <RegenerateReviewDialog
          listings={reviewPrompt.rows.map((row) => ({ id: row.id, title: row.title }))}
          onClose={() => setReviewPrompt(null)}
          onRewrite={() => {
            const { rows, drops } = reviewPrompt;
            setReviewPrompt(null);
            void finishRegenerate(rows.map((row) => row.id), drops);
          }}
        />
      ) : null}
    </>
  );
}

/** Compact workspace strip that keeps a running bulk batch and its Stop button
 *  visible whenever the sidebar's BulkActionBar is hidden or off-screen. */
export function BulkRunBanner({ bulk }: { bulk: BulkRegenerate }) {
  const { run } = bulk;
  if (!bulk.running || !run) return null;
  const label = bulkRunStatusLabel(run);
  return (
    <div
      className="flex shrink-0 items-center gap-2 border-b border-border bg-card/40 px-3 py-2"
      data-bulk-run-banner
      role="region"
      aria-label="Bulk action progress"
    >
      <Spinner size="xs" tone="muted" aria-hidden="true" role="presentation" aria-label={undefined} className="shrink-0" />
      <p role="status" title={label} className="min-w-0 flex-1 truncate text-xs font-medium leading-snug text-foreground tabular-nums">
        {label}
      </p>
      <Button
        type="button"
        variant="outline"
        size="xs"
        disabled={run.cancelRequested}
        onClick={() => bulk.cancel()}
      >
        {run.cancelRequested ? "Finishing…" : "Stop batch"}
      </Button>
    </div>
  );
}

function bulkRunStatusLabel(run: BulkRegenerateRun): string {
  if (run.mode === "generate") {
    const activeLabel = `${run.active.size} ${run.active.size === 1 ? "listing" : "listings"}`;
    if (run.cancelRequested) return `Finishing ${run.active.size} active ${run.active.size === 1 ? "listing" : "listings"}…`;
    return `Generating ${activeLabel} · ${run.finished} of ${run.total} finished`;
  }
  const { title } = run;
  const place = `${run.index + 1} of ${run.total}`;
  if (run.cancelRequested) return `Finishing ${title}…`;
  if (run.phase === "dropping") return `Dropping the price on ${title} (${place})`;
  if (run.phase === "finishing") return `Finishing fields on ${title} (${place})`;
  return `Rewriting ${title} (${place})`;
}

function bulkStatusLabel(
  run: BulkRegenerateRun | null,
  selectedCount: number,
  eligibleCount: number,
): string {
  if (run) return bulkRunStatusLabel(run);
  if (eligibleCount === 0) return "No listings to select";
  return `${selectedCount} selected`;
}