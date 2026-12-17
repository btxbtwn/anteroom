import { marketplaceName } from "../marketplaceNames";
import { ListingTemplatesDialog } from "../ListingTemplatesDialog";
import { CopyListingDialog } from "../CopyListingDialog";
import { memo, useEffect, useMemo, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { MarketplaceLogo } from "../MarketplaceLogo";
import { LayoutTemplateIcon, CopyIcon, EllipsisIcon, FlagIcon, FlagOffIcon, PencilIcon, StarIcon, StarOffIcon, Trash2Icon, XIcon } from "lucide-react";
import { FavoriteStar, useSetFavorite } from "../favorites";
import { EditFlagReasonDialog, ListingEditFlag, useEditFlags } from "../listingEditFlags";
import { Menu, MenuItem, MenuPopup, MenuTrigger } from "../ui/menu";
import { cn } from "../../lib/utils";
import { DraftHoldTag, DraftScheduleTag, ListingStatusLabel, ListingTag, ListingThumb, SelectCheckbox } from "./ListingBits";
import { displayCoverUrl } from "./coverSrc";
import { statusIsListed } from "../fillLog/marketplaces";
import { failedMarketplaces } from "../inventoryFilters";
import { inventoryStatus, listedFromImport, listingRowPrice, marketplacesLabel, partialSale, quantityLabel, statusHint, withDirectListings } from "./listingStatus";
import { compactRelativeTime, type Listing } from "./listingShelves";
import { useRenameListing } from "./renameListing";
import { prefetchListingReads } from "../../api/navigationQueries";
import { preloadListingCode } from "../../app/pageLoaders";
import { isBrowserLinkClick, listingHref } from "../../app/openListing";
import { useNavigationIntent } from "../../lib/useNavigationIntent";

function canHover() {
  return typeof window === "undefined" || !window.matchMedia || window.matchMedia("(hover: hover)").matches;
}

export const ListingRow = memo(function ListingRow({
  listing,
  selected,
  settled,
  visibleMarketplaces,
  nameBySku = false,
  warnMissingSku = false,
  selecting = false,
  checked = false,
  canSelect = false,
  selectLocked = false,
  onToggleSelect,
  onSelect,
  onDelete,
}: {
  listing: Listing;
  selected: boolean;
  settled: boolean;
  visibleMarketplaces?: Set<string>;
  nameBySku?: boolean;
  /** The seller turned on the missing-SKU warning in Settings → Listings. */
  warnMissingSku?: boolean;
  selecting?: boolean;
  checked?: boolean;
  canSelect?: boolean;
  selectLocked?: boolean;
  onToggleSelect?: (id: string, shift: boolean) => void;
  onSelect: (id: string) => void;
  onDelete: (id: string, title: string) => void;
}) {
  const title = listing.title || "Untitled";
  // Named by SKU, a listing without one still shows its title.
  const name = (nameBySku && listing.sku?.trim()) || title;
  // A bulk-imported listing has no local photos yet; the imported image stands in.
  const coverUrl = displayCoverUrl(listing.cover_photo_url || listing.vendoo_cover_url);
  const status = inventoryStatus(listing);
  const partial = partialSale(listing, status);
  const quantity = quantityLabel(listing, status);
  const price = listingRowPrice(listing, status);
  const queryClient = useQueryClient();
  const navigationIntent = useNavigationIntent(() => {
    if (selecting) return;
    preloadListingCode();
    const controller = new AbortController();
    void prefetchListingReads(queryClient, listing.id, { signal: controller.signal, background: true });
    return () => controller.abort();
  });
  const statusTitle = partial ? `Active · ${partial}`
    : status === "active" && String(listing.status || "draft") !== "active"
      ? "Listed directly from Anteroom."
      : statusHint(status);
  const settledAt = settled ? compactRelativeTime(listing.settled_at || listing.updated_at) : "";
  const itemRef = useRef<HTMLDivElement>(null);
  const renameInputRef = useRef<HTMLInputElement>(null);
  const skipRenameBlur = useRef(false);
  const [templatesOpen, setTemplatesOpen] = useState(false);
  const [copyOpen, setCopyOpen] = useState(false);
  const [flagReasonOpen, setFlagReasonOpen] = useState(false);
  const [renaming, setRenaming] = useState(false);
  const [draftTitle, setDraftTitle] = useState(title);
  const favorite = Boolean(listing.favorite);
  const setFavorite = useSetFavorite();
  const toggleFavorite = () => setFavorite.mutate({ id: listing.id, favorite: !favorite });
  const favoriteLabel = favorite ? "Remove from favorites" : "Add to favorites";
  const flagged = listing.edit_flag_reason != null;
  const saveFlag = useEditFlags();
  const toggleFlag = () => saveFlag.mutate({ ids: [listing.id], flagged: !flagged });
  const flagAction = flagged ? "Clear edit flag" : "Flag for edit";

  const renameListing = useRenameListing();

  // What the import recorded, plus Anteroom's own listings.
  const importedRows = useMemo(
    () => listedFromImport(listing, visibleMarketplaces),
    [listing, visibleMarketplaces],
  );
  const popupStatuses = useMemo(
    () => withDirectListings(
      importedRows,
      listing.direct_marketplaces,
      visibleMarketplaces,
      listing.removed_marketplaces,
      listing.sold_marketplaces,
    ),
    [importedRows, listing.direct_marketplaces, visibleMarketplaces, listing.removed_marketplaces, listing.sold_marketplaces],
  );
  const inactive = new Set(listing.inactive_marketplaces || []);
  // An inactive observation does not supersede a recorded sale.
  const listedMarketplaces = popupStatuses.filter((row) => row.id !== "general" && statusIsListed(row.status))
    .map((row) => (inactive.has(row.id) && row.status !== "SOLD" && row.status !== "SHIPPED"
      ? { ...row, status: "INACTIVE" } : row));
  const drift = listing.price_drift || [];
  const floorHits = listing.price_floor_hits || [];
  const failedOn = failedMarketplaces(listing);
  const missingSkuWarning = warnMissingSku && status !== "sold" && !String(listing.sku || "").trim();
  // One short tag keeps the status readable in a narrow sidebar; its tooltip lists every warning.
  const rowWarnings: { label: string; detail: string; tone: "info" | "warning" | "destructive" }[] = [
    ...(failedOn.length && status !== "failed" ? [{ label: "Needs action", tone: "destructive" as const,
      detail: `Failed to list on ${failedOn.map(marketplaceName).join(", ")}` }] : []),
    ...(drift.length ? [{ label: "Price check", tone: "warning" as const,
      detail: `Price inconsistency: ${drift.map((row) => `${marketplaceName(row.marketplace)} ${row.price} (rules say ${row.expected})`).join(", ")}` }] : []),
    ...(floorHits.length && status !== "sold" ? [{ label: "At floor", tone: "warning" as const,
      detail: `At price floor: ${floorHits.map((hit) => `${marketplaceName(hit.marketplace)} ($${hit.floor} floor)`).join(", ")}` }] : []),
    ...(missingSkuWarning ? [{ label: "No SKU", tone: "warning" as const, detail: "This listing has no SKU" }] : []),
    ...(inactive.size && status !== "sold" ? [{ label: "Inactive", tone: "info" as const,
      detail: `Up but not for sale on ${[...inactive].map(marketplaceName).join(", ")}` }] : []),
  ];
  const activate = () => {
    // While selecting on a phone the whole row is the checkbox, as in Mail's edit mode.
    if (selecting && !canHover()) {
      if (canSelect && !selectLocked) onToggleSelect?.(listing.id, false);
      return;
    }
    onSelect(listing.id);
  };

  const startRename = () => {
    skipRenameBlur.current = false;
    setDraftTitle(title);
    setRenaming(true);
  };

  const cancelRename = () => {
    skipRenameBlur.current = true;
    setDraftTitle(title);
    setRenaming(false);
  };

  const commitRename = () => {
    if (skipRenameBlur.current) {
      skipRenameBlur.current = false;
      return;
    }
    const next = draftTitle.trim();
    setRenaming(false);
    if (!next || next === title) return;
    renameListing.mutate({ id: listing.id, title: next });
  };

  useEffect(() => {
    if (!renaming) return;
    const input = renameInputRef.current;
    if (!input) return;
    input.focus();
    input.select();
  }, [renaming]);

  const actionClass =
    "inline-flex size-6 cursor-pointer items-center justify-center rounded-md text-sidebar-muted-foreground outline-none hover:bg-sidebar-row-hover hover:text-sidebar-foreground focus-visible:ring-2 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-40";

  return (
    <div className="group/row relative mb-px" ref={itemRef} {...navigationIntent}>
      {/* Row look follows T3 Code's sidebar thread rows (MIT, (c) 2026 T3 Tools Inc.). */}
      <div
        data-active={selected}
        className={cn(
          "flex w-full min-w-0 cursor-pointer min-h-22 items-center gap-4 rounded-[var(--control-radius)] px-3 py-2 max-[900px]:min-h-24 max-[900px]:py-3 max-[900px]:pr-11 pointer-coarse:pr-11 text-left text-sidebar-foreground/90 transition-colors hover:bg-sidebar-row-hover has-[a:focus-visible]:bg-sidebar-row-hover",
          "data-[active=true]:bg-sidebar-row-selected data-[active=true]:text-sidebar-foreground",
          settled && "text-sidebar-muted-foreground group-hover/row:text-sidebar-foreground group-focus-within/row:text-sidebar-foreground data-[active=true]:text-sidebar-foreground",
        )}
        onClick={() => {
          if (!renaming) activate();
        }}
      >
        {selecting ? (
          <SelectCheckbox
            checked={checked}
            label={`${checked ? "Deselect" : "Select"} ${title}`}
            title={canSelect ? "Include in bulk actions" : "Unavailable for bulk actions"}
            disabled={!canSelect || selectLocked}
            onToggle={(shift) => onToggleSelect?.(listing.id, shift)}
          />
        ) : null}
        <ListingThumb
          src={coverUrl}
          dimmed={settled && !selected}
          className={cn("size-14 rounded-lg max-[900px]:size-16", settled && "group-hover/row:[&_img]:opacity-100 group-focus-within/row:[&_img]:opacity-100")}
        />
        <div className={cn(
          "min-w-0 flex-1",
          // The five hover actions (5 x 24px) sit over the row's end; pad the
          // title's container so the link ends in an ellipsis before them.
          !selecting && "min-[901px]:pointer-fine:group-hover/row:pr-30 min-[901px]:pointer-fine:group-focus-within/row:pr-30",
        )}>
          {renaming ? (
            <input
              ref={renameInputRef}
              className="w-full bg-transparent p-0 text-base font-medium leading-snug text-sidebar-foreground outline-none"
              value={draftTitle}
              aria-label={`Rename ${title}`}
              onChange={(e) => setDraftTitle(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  e.currentTarget.blur();
                } else if (e.key === "Escape") {
                  e.preventDefault();
                  cancelRename();
                }
              }}
              onBlur={commitRename}
            />
          ) : (
            <a
              href={listingHref(listing.id)}
              draggable={false}
              className={cn(
                "block w-full cursor-pointer truncate rounded-sm text-left text-base font-medium leading-snug text-inherit no-underline outline-none focus-visible:ring-2 focus-visible:ring-ring",
                // Stretch the link over the row so right-click anywhere offers "Open in new tab".
                !selecting && "after:absolute after:inset-0 after:content-['']",
              )}
              title={name === title ? title : `${name} · ${title}`}
              onClick={(e) => {
                e.stopPropagation();
                // Cmd/Ctrl-click and friends open a new tab the browser's way.
                if (isBrowserLinkClick(e)) return;
                e.preventDefault();
                activate();
              }}
              onDoubleClick={(e) => {
                e.preventDefault();
                e.stopPropagation();
                startRename();
              }}
            >
              {name}
            </a>
          )}
          <div className="mt-1 flex items-center gap-2">
            {/* With a mouse the star has its own slot, as in Gmail: filled once starred, outlined
                on hover. It sits apart from the hover actions so the title stays clickable. */}
            {!selecting ? (
              <button
                type="button"
                aria-pressed={favorite}
                aria-label={`${favoriteLabel}: ${title}`}
                title={favoriteLabel}
                className={cn(
                  "relative z-[1] -my-1 -ml-1 hidden size-6 shrink-0 cursor-pointer items-center justify-center rounded-md outline-none hover:bg-sidebar-row-hover focus-visible:opacity-100 focus-visible:ring-2 focus-visible:ring-ring min-[901px]:pointer-fine:inline-flex",
                  favorite ? "text-sidebar-foreground/80" : "text-sidebar-muted-foreground opacity-0 group-hover/row:opacity-100 group-focus-within/row:opacity-100",
                )}
                onClick={(e) => {
                  e.stopPropagation();
                  toggleFavorite();
                }}
              >
                <FavoriteStar on={favorite} className="size-3.5" />
              </button>
            ) : null}
            {/* Touch screens star from the row's menu; the row only shows the mark. */}
            {favorite ? (
              <span role="img" aria-label="Favorite" title="Favorite"
                className={cn("inline-flex shrink-0 text-sidebar-foreground/80", !selecting && "min-[901px]:pointer-fine:hidden")}>
                <FavoriteStar on className="size-3.5" />
              </span>
            ) : null}
            {flagged ? (
              <>
                {!selecting ? <button type="button" className={cn(actionClass, "relative z-[1] -my-1 hidden shrink-0 min-[901px]:pointer-fine:inline-flex")}
                  aria-label="Edit flag reason" aria-description={listing.edit_flag_reason || undefined}
                  title={listing.edit_flag_reason || "Edit flag reason"} disabled={saveFlag.isPending}
                  onClick={(event) => { event.stopPropagation(); setFlagReasonOpen(true); }}>
                  <FlagIcon aria-hidden="true" className="size-3.5 fill-current" />
                </button> : null}
                <span className={cn(!selecting && "min-[901px]:pointer-fine:hidden")}><ListingEditFlag reason={listing.edit_flag_reason ?? ""} /></span>
              </>
            ) : null}
            <ListingStatusLabel status={status} title={statusTitle} />
            {status === "sold" && listing.missing_sale_data?.length ? (
              <ListingTag tone="warning" title={`Missing: ${listing.missing_sale_data.join(", ")}`}>
                Missing sale data
              </ListingTag>
            ) : null}
            {rowWarnings.length ? (
              <ListingTag tone={rowWarnings[0].tone} title={rowWarnings.map((warning) => warning.detail).join(" · ")}>
                {rowWarnings[0].label}{rowWarnings.length > 1 ? ` +${rowWarnings.length - 1}` : ""}
              </ListingTag>
            ) : null}
            {partial ? <span className="truncate text-xs text-sidebar-muted-foreground">{partial}</span> : null}
            {quantity ? <span className="shrink-0 text-xs tabular-nums text-sidebar-muted-foreground">· {quantity}</span> : null}
            {settledAt ? <span className="text-xs font-medium text-sidebar-muted-foreground">{settledAt}</span> : null}
            {price ? <span className="ml-auto shrink-0 pl-1 text-xs font-medium tabular-nums text-sidebar-foreground/80">{price}</span> : null}
          </div>
          {listing.draft_hold_reason ? (
            <div className="mt-1">
              <DraftHoldTag reason={listing.draft_hold_reason} />
            </div>
          ) : null}
          {listing.scheduled_publish_at ? (
            <div className="mt-1">
              <DraftScheduleTag publishAt={listing.scheduled_publish_at} />
            </div>
          ) : null}
          {listedMarketplaces.length ? (
            <div
              className="mt-2 flex flex-wrap items-center gap-2.5"
              aria-label={marketplacesLabel(listedMarketplaces)}
            >
              {listedMarketplaces.map((row) => (
                <span key={row.id} className={cn("inline-flex", (row.status === "SOLD" || row.status === "INACTIVE") && "opacity-55")}>
                  <MarketplaceLogo id={row.id} label={`${row.label} · ${row.status.toLowerCase()}`} size={20} fit="wordmark" />
                </span>
              ))}
            </div>
          ) : null}
        </div>
      </div>
      {!renaming && !selecting && (
        <div className="pointer-events-none absolute top-2 right-2 flex items-center opacity-0 transition-opacity group-hover/row:pointer-events-auto group-hover/row:opacity-100 group-focus-within/row:pointer-events-auto group-focus-within/row:opacity-100 max-[900px]:hidden pointer-coarse:hidden">
          <button
            type="button"
            className={actionClass}
            title="Rename listing"
            aria-label={`Rename ${title}`}
            onClick={(e) => {
              e.stopPropagation();
              startRename();
            }}
          >
            <PencilIcon className="size-3.5" />
          </button>
          <button type="button" className={actionClass} title="Listing templates" aria-label={`Templates for ${title}`} onClick={event=>{event.stopPropagation();setTemplatesOpen(true);}}><LayoutTemplateIcon className="size-3.5"/></button>
          <button type="button" className={actionClass} title="Copy listing" aria-label={`Copy ${title}`} onClick={(event) => { event.stopPropagation(); setCopyOpen(true); }}><CopyIcon className="size-3.5" /></button>
          <button type="button" className={actionClass} title={flagAction} aria-label={`${flagAction}: ${title}`} disabled={saveFlag.isPending}
            onClick={(event) => { event.stopPropagation(); toggleFlag(); }}>
            {flagged ? <FlagOffIcon className="size-3.5" /> : <FlagIcon className="size-3.5" />}
          </button>
          <button
            type="button"
            className={actionClass}
            title="Delete"
            aria-label={`Delete ${title}`}
            onClick={(e) => {
              e.stopPropagation();
              onDelete(listing.id, title);
            }}
          >
            <XIcon className="size-3.5" />
          </button>
        </div>
      )}
      {/* Phones and tablets have no hover: the row's actions live behind one full-size button. */}
      {!renaming && !selecting && (
        <Menu>
          <MenuTrigger
            className="absolute top-1/2 right-0 hidden size-11 -translate-y-1/2 cursor-pointer items-center justify-center rounded-lg text-sidebar-muted-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring data-[popup-open]:bg-sidebar-row-hover max-[900px]:inline-flex pointer-coarse:inline-flex"
            aria-label={`Actions for ${title}`}
          >
            <EllipsisIcon className="size-4.5" />
          </MenuTrigger>
          <MenuPopup align="end" width="content">
            <MenuItem onClick={toggleFavorite}>
              {favorite ? <StarOffIcon /> : <StarIcon />}
              {favoriteLabel}
            </MenuItem>
            <MenuItem onClick={startRename}>
              <PencilIcon />
              Rename
            </MenuItem>
            <MenuItem onClick={()=>setTemplatesOpen(true)}><LayoutTemplateIcon/>Templates</MenuItem>
            <MenuItem onClick={() => setCopyOpen(true)}><CopyIcon />Copy listing</MenuItem>
            <MenuItem disabled={saveFlag.isPending} onClick={toggleFlag}>
              {flagged ? <FlagOffIcon /> : <FlagIcon />}{flagAction}
            </MenuItem>
            {flagged ? <MenuItem disabled={saveFlag.isPending} onClick={() => setFlagReasonOpen(true)}><PencilIcon />Edit flag reason</MenuItem> : null}
            <MenuItem
              variant="destructive"
              onClick={() => onDelete(listing.id, title)}
            >
              <Trash2Icon />
              Delete
            </MenuItem>
          </MenuPopup>
        </Menu>
      )}
      {templatesOpen?<ListingTemplatesDialog conversationId={listing.id} onClose={()=>setTemplatesOpen(false)}/>:null}
      {copyOpen ? <CopyListingDialog conversationId={listing.id} onClose={() => setCopyOpen(false)} onCopied={(id) => { setCopyOpen(false); onSelect(id); }} /> : null}
      {flagReasonOpen ? <EditFlagReasonDialog id={listing.id} title={title} reason={listing.edit_flag_reason ?? ""}
        onClose={() => setFlagReasonOpen(false)} /> : null}
    </div>
  );
});
