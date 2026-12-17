/*
 * The inventory workspace:
 * - Overview: one row per listing, one column per marketplace, status + price.
 *   Nothing on Overview lists, updates, or delists.
 * - Marketplace tabs (eBay, Poshmark, Mercari, Depop, Etsy): per-marketplace
 *   spreadsheet (desktop/iPad) and scan-first list + Quick Edit sheet (phone),
 *   editing the same saved marketplace forms with explicit 2-step List confirmation.
 */
import { memo, useDeferredValue, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type UIEvent } from "react";
import { Tabs } from "@base-ui/react/tabs";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useVirtualizer } from "@tanstack/react-virtual";
import { CircleAlertIcon, DownloadIcon, ExternalLinkIcon, PlusIcon, SearchIcon } from "lucide-react";
import { api } from "../api/client";
import type { MissingField, NativeMarketplace } from "../api/nativeMarketplaces";
import { useWorkspaceRuntime } from "../app/runtime";
import { usePhoneLayout } from "../lib/usePhoneLayout";
import { useListingIntent } from "../lib/useListingIntent";
import { cn } from "../lib/utils";
import { editorTabs } from "./editorTabs";
import { formatMoney } from "./analyticsFormat";
import {
  LISTING_SORTS,
  LISTING_STATUS_LABELS,
  LISTING_STATUS_TABS,
  activeFilterChips,
  emptyTabLabel,
  inStatusTab,
  matchesSearch,
  noMatchingListingsMessage,
  removeActiveFilter,
  statusCounts,
  statusForSort,
  type ListingSortId,
  type ListingStatusFilter,
} from "./inventoryFilters";
import { marketplacePrice, marketplacePriceDescription } from "./inventoryPrices";
import { marketplaceQuantity, marketplaceQuantityDescription } from "./inventoryQuantities";
import { inventoryRows, listedCounts, marketplaceCell, type MarketplaceCellKind } from "./inventoryTable";
import { ActiveFilterChips } from "./ListingFilters";
import { MarketplaceLogo } from "./MarketplaceLogo";
import { marketplaceName } from "./marketplaceNames";
import { InventoryLoadError, MarketplaceSheetView } from "./MarketplaceSheetView";
import { DraftHoldTag, DraftScheduleTag, ListingThumb } from "./sidebar/ListingBits";
import { displayCoverUrl } from "./sidebar/coverSrc";
import type { Listing } from "./sidebar/listingShelves";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Popover, PopoverPopup, PopoverTrigger } from "./ui/popover";
import { Skeleton } from "./ui/skeleton";
import { InputGroup, InputGroupAddon, InputGroupInput } from "./ui/input-group";
import { Select, SelectItem, SelectPopup, SelectTrigger, SelectValue } from "./ui/select";
import { Toggle, ToggleGroup } from "./ui/toggle-group";
import { useInventoryReadiness } from "./useInventoryReadiness";
import { FavoriteToggle } from "./favorites";
import { ListingEditFlag } from "./listingEditFlags";
import { InventoryTableFilters, NO_TABLE_FILTERS } from "./InventoryTableFilters";
import {
  flushInventoryTableScroll,
  getInventoryTableScrollTop,
  setInventoryTableFilters,
  setInventoryTableScrollTop,
  setInventoryTableSort,
  setInventoryTableStatus,
  setInventoryTableTab,
  useInventoryTableView,
  type InventoryTableTab,
} from "./inventoryTableState";
import { EmptyRow, Panel, WorkspacePage } from "./WorkspacePage";
import { setListingSearch, useListingSearch } from "./sidebar/listingSearch";
import "./workspaceControls.css";

const NATIVE_MARKETPLACES: ReadonlySet<string> = new Set<NativeMarketplace>(["ebay", "poshmark", "mercari", "depop", "etsy"]);

const ROW_HEIGHT = 56;
const PHONE_OVERVIEW_ROW_HEIGHT = 112;
const NARROW_BREAKPOINT_PX = 580;
const ITEM_MIN = "13rem";
// Room for a status badge, a differing quantity and the live price beside it.
// Marketplace columns stay this wide; the item column takes whatever the page has left.
const CELL_WIDTH = "11.5rem";
const BADGE_VARIANT: Record<MarketplaceCellKind, "success" | "info" | "warning" | "error" | "outline" | null> = {
  listed: "success",
  sold: "info",
  needs: "warning",
  failed: "error",
  working: "outline",
  draft: "outline",
  delisted: null,
  not_listed: null,
};

export function InventoryTablePage({
  conversations,
  loadFailed = false,
  loadError,
  retrying = false,
  onRetry,
  onOpenListing,
  onCreateListing,
  creating = false,
  onImportListings,
  sidebarSearch = false,
  initialTab = "overview",
}: {
  conversations: Listing[] | undefined;
  /** The listings sidebar is open beside the table; its search box already filters the table. */
  sidebarSearch?: boolean;
  /** The inventory could not be read yet. */
  loadFailed?: boolean;
  /** Why the inventory load failed, shown in the error banner when available. */
  loadError?: string | null;
  /** A manual or automatic retry is currently in flight. */
  retrying?: boolean;
  /** Re-requests the inventory list after a load failure. */
  onRetry?: () => void;
  /** Opens the listing's editor, on a marketplace's tab when one is named. */
  onOpenListing: (id: string, tab?: string) => void;
  /** Starts a new blank draft when inventory is empty. */
  onCreateListing?: () => void;
  /** True while creating a new listing. */
  creating?: boolean;
  /** Opens Settings → Connections to import existing listings. */
  onImportListings?: () => void;
  /** Optional initial tab (defaults to Overview). */
  initialTab?: InventoryTableTab;
}) {
  const queryClient = useQueryClient();
  const handleRetry = onRetry ?? (() => { void queryClient.refetchQueries({ queryKey: ["conversations"] }); });
  const query = useListingSearch();
  const runtime = useWorkspaceRuntime();
  const isPhone = usePhoneLayout();
  const overviewContainerRef = useRef<HTMLDivElement>(null);
  const [overviewWidth, setOverviewWidth] = useState(0);

  useEffect(() => {
    const el = overviewContainerRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const update = () => setOverviewWidth(el.clientWidth);
    update();
    const observer = new ResizeObserver(update);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const narrow = isPhone || (overviewWidth > 0 && overviewWidth < NARROW_BREAKPOINT_PX);
  const table = useInventoryTableView(initialTab);
  const { tab: activeTab, status, sort, filters: tableFilters } = table;
  const { data: pricingRules } = useQuery({ queryKey: ["settings-pricing-rules"], queryFn: api.settings.pricingRules });
  const { data: listingWarnings } = useQuery({ queryKey: ["settings-listing-warnings"], queryFn: api.settings.listingWarnings });
  const warnMissingSku = Boolean(listingWarnings?.missing_sku);
  const deferredQuery = useDeferredValue(query);
  const needle = deferredQuery.trim().toLowerCase();
  const { data: marketplaceSettings } = useQuery({ queryKey: ["settings-marketplaces"], queryFn: api.settings.marketplaces });
  const { data: uiPrefs } = useQuery({ queryKey: ["settings-ui"], queryFn: api.settings.ui });
  const nameBySku = uiPrefs?.listing_names === "sku";
  const marketplaces = useMemo(
    () => editorTabs(marketplaceSettings?.selected, runtime).filter((id) => id !== "general"),
    [marketplaceSettings?.selected, runtime],
  );
  const preferredMarketplaces = useMemo(
    () => marketplaceSettings?.selected ?? marketplaces,
    [marketplaceSettings?.selected, marketplaces],
  );
  const sheetMarketplaces = useMemo(
    () => marketplaces.filter((id): id is NativeMarketplace => NATIVE_MARKETPLACES.has(id)),
    [marketplaces],
  );
  const currentTab: InventoryTableTab = activeTab === "overview" || sheetMarketplaces.includes(activeTab) ? activeTab : "overview";
  const isOverview = currentTab === "overview";

  // Until the inventory arrives nothing is known: no counts and no "No listings yet".
  const loading = conversations === undefined;
  const all = useMemo(() => conversations ?? [], [conversations]);
  const searched = useMemo(() => all.filter((listing) => matchesSearch(listing, needle)), [all, needle]);
  const counts = useMemo(() => statusCounts(searched, Boolean(needle)), [searched, needle]);
  const rows = useMemo(() => inventoryRows(all, needle, status, sort, tableFilters), [all, needle, status, sort, tableFilters]);
  const tabListings = useMemo(() => searched.filter((listing) => inStatusTab(listing, status)), [searched, status]);
  const listed = useMemo(() => listedCounts(rows, marketplaces), [rows, marketplaces]);
  const tableChips = useMemo(() => activeFilterChips(tableFilters), [tableFilters]);
  const isFiltered = Boolean(needle) || tableChips.length > 0;
  const clearFiltersAndSearch = () => {
    setInventoryTableFilters(NO_TABLE_FILTERS);
    if (query) setListingSearch("");
  };
  const emptyListMessage = !all.length
    ? "No listings yet. Create a listing from photos or import your existing listings."
    : isFiltered
      ? noMatchingListingsMessage(tableChips, deferredQuery)
      : emptyTabLabel(status);
  const emptyAction = !all.length && (onCreateListing || onImportListings) ? (
    <div className="flex flex-wrap items-center justify-center gap-2">
      {onCreateListing ? (
        <Button size="sm" disabled={creating} onClick={onCreateListing}>
          <PlusIcon />
          Create a listing
        </Button>
      ) : null}
      {onImportListings ? (
        <Button variant="outline" size="sm" onClick={onImportListings}>
          <DownloadIcon />
          Import existing listings
        </Button>
      ) : null}
    </div>
  ) : all.length > 0 && isFiltered ? (
    <Button variant="outline" size="sm" onClick={clearFiltersAndSearch}>
      Clear filters
    </Button>
  ) : undefined;

  const scrollRef = useRef<HTMLDivElement>(null);
  const restoredTableScroll = useRef(false);
  const lastNarrow = useRef(narrow);
  // oxlint-disable-next-line react/incompatible-library -- The app does not use the React Compiler; nothing memoizes this component.
  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scrollRef.current,
    getItemKey: (index) => rows[index].id,
    estimateSize: () => (narrow ? PHONE_OVERVIEW_ROW_HEIGHT : ROW_HEIGHT),
    overscan: 8,
    initialRect: { width: 1000, height: 800 },
  });
  useEffect(() => {
    virtualizer.measure();
  }, [narrow, virtualizer]);
  const visible = virtualizer.getVirtualItems();
  const tableTotalSize = virtualizer.getTotalSize();
  useLayoutEffect(() => {
    if (lastNarrow.current !== narrow) {
      lastNarrow.current = narrow;
      restoredTableScroll.current = false;
    }
    if (currentTab !== "overview") {
      restoredTableScroll.current = false;
      return;
    }
    if (loading || !scrollRef.current || restoredTableScroll.current) return;
    restoredTableScroll.current = true;
    const saved = getInventoryTableScrollTop();
    if (saved > 0) scrollRef.current.scrollTop = saved;
    // StrictMode replays effects and row measurements adjust a virtualizer's
    // offset, so let this effect run again and set the remembered scroll last.
    return () => {
      restoredTableScroll.current = false;
    };
  }, [currentTab, loading, narrow, rows.length, tableTotalSize]);
  useEffect(() => {
    const flush = () => flushInventoryTableScroll();
    window.addEventListener("pagehide", flush);
    return () => {
      window.removeEventListener("pagehide", flush);
      flushInventoryTableScroll();
    };
  }, []);
  const rememberScroll = (event: UIEvent<HTMLDivElement>) => {
    const element = event.currentTarget;
    if (element.clientHeight === 0) return;
    setInventoryTableScrollTop(element.scrollTop);
  };
  const readiness = useInventoryReadiness(rows, visible[0]?.index ?? 0, visible[visible.length - 1]?.index ?? -1, isOverview);
  const columns = useMemo(
    () => ({ gridTemplateColumns: `minmax(${ITEM_MIN}, 1fr) 5.5rem repeat(${marketplaces.length}, ${CELL_WIDTH})` }) as CSSProperties,
    [marketplaces.length],
  );
  // The table's own minimum, so a long title cannot widen the item column past it.
  const tableWidth = useMemo(
    () => ({ minWidth: `calc(${ITEM_MIN} + 5.5rem + ${marketplaces.length} * ${CELL_WIDTH})` }) as CSSProperties,
    [marketplaces.length],
  );

  return (
    <WorkspacePage width="expanded" className="h-full min-h-0 gap-4 pb-6">
      {/* The breadcrumb and the phone title bar already name the page. */}
      <h1 className="sr-only">Inventory</h1>
      {/* Uses the page-tab style; WorkspaceTabs accepts string-only labels and lacks flex-1 min-h-0 scroll containment. */}
      <Tabs.Root
        value={currentTab}
        onValueChange={(value) => setInventoryTableTab(value as InventoryTableTab)}
        className="flex min-h-0 flex-1 flex-col gap-4"
      >
        <Tabs.List aria-label="Inventory views" className="page-tabs shrink-0" style={{ marginBottom: 0 }}>
          <Tabs.Tab value="overview">Overview</Tabs.Tab>
          {sheetMarketplaces.map((id) => (
            <Tabs.Tab key={id} value={id}>
              <MarketplaceLogo id={id} label="" size={14} />
              {marketplaceName(id)}
            </Tabs.Tab>
          ))}
        </Tabs.List>

        <div className="flex flex-col gap-2">
          <div className="flex flex-wrap items-center gap-2">
            {/* One search box on screen: the sidebar's shares this text. */}
            {sidebarSearch ? null : (
              <InputGroup className="w-full sm:w-64">
                <InputGroupAddon><SearchIcon /></InputGroupAddon>
                <InputGroupInput
                  type="search"
                  value={query}
                  onChange={(event) => setListingSearch(event.target.value)}
                  placeholder="Search title, SKU or label"
                  aria-label="Search listings by title, SKU or label"
                />
              </InputGroup>
            )}
            <ToggleGroup
              aria-label="Listing status"
              value={[status]}
              onValueChange={(next) => {
                const value = next[0] as ListingStatusFilter | undefined;
                if (value) setInventoryTableStatus(value);
              }}
            >
              {LISTING_STATUS_TABS.map((tab) => (
                <Toggle key={tab} value={tab}>
                  {LISTING_STATUS_LABELS[tab]}
                  {loading ? null : " "}
                  {loading ? null : <span className="text-2xs text-muted-foreground tabular-nums">{counts[tab] ?? 0}</span>}
                </Toggle>
              ))}
            </ToggleGroup>
            <InventoryTableFilters
              listings={tabListings}
              allListings={all}
              preferredMarketplaces={preferredMarketplaces}
              filters={tableFilters}
              labelColors={uiPrefs?.label_colors}
              pricingRulesOn={Boolean(pricingRules?.enabled)}
              warnMissingSku={warnMissingSku}
              onChange={setInventoryTableFilters}
            />
            <Select value={sort} onValueChange={(value) => {
              if (!value) return;
              const next = value as ListingSortId;
              setInventoryTableSort(next);
              setInventoryTableStatus(statusForSort(next, status));
            }}>
              <SelectTrigger aria-label="Sort listings" className="ms-auto w-56 max-sm:ms-0 max-sm:w-full">
                <SelectValue>{LISTING_SORTS.find((item) => item.id === sort)?.label}</SelectValue>
              </SelectTrigger>
              <SelectPopup>{LISTING_SORTS.map((item) => <SelectItem key={item.id} value={item.id}>{item.label}</SelectItem>)}</SelectPopup>
            </Select>
          </div>
          <ActiveFilterChips
            chips={tableChips}
            labelColors={uiPrefs?.label_colors}
            onRemove={(chip) => setInventoryTableFilters(removeActiveFilter(tableFilters, chip))}
            onClearAll={() => setInventoryTableFilters(NO_TABLE_FILTERS)}
          />
        </div>

        <Tabs.Panel ref={overviewContainerRef} value={currentTab} className="flex min-h-0 flex-1 flex-col">
          {isOverview ? (
            <Panel divided={false} className="flex min-h-0 flex-1 flex-col bg-background">
              {loading && loadFailed ? (
                <InventoryLoadError error={loadError} retrying={retrying} onRetry={handleRetry} />
              ) : narrow ? (
                <div ref={scrollRef} onScroll={rememberScroll} className="min-h-0 flex-1 overflow-x-hidden overflow-y-auto overscroll-contain" role="list" aria-label="Inventory">
                  {loading ? (
                    <PhoneOverviewSkeleton />
                  ) : rows.length === 0 ? (
                    <div className="p-4">
                      <EmptyRow action={emptyAction}>{emptyListMessage}</EmptyRow>
                    </div>
                  ) : (
                    <div className="relative" style={{ height: tableTotalSize }}>
                      {visible.map((item) => {
                        const listing = rows[item.index];
                        return (
                          <OverviewPhoneRow
                            key={item.key}
                            listing={listing}
                            index={item.index}
                            start={item.start}
                            marketplaces={marketplaces}
                            nameBySku={nameBySku}
                            warnMissingSku={warnMissingSku}
                            rowReadiness={readiness[listing.id]?.marketplaces}
                            measureElement={virtualizer.measureElement}
                            onOpenListing={onOpenListing}
                          />
                        );
                      })}
                    </div>
                  )}
                </div>
              ) : (
                <div ref={scrollRef} onScroll={rememberScroll} className="min-h-0 flex-1 overflow-auto overscroll-contain" role="table" aria-label="Inventory" aria-rowcount={rows.length + 1}>
                  <div style={tableWidth}>
                    <div role="row" className="sticky top-0 z-20 grid border-b border-border/60 bg-background text-xs font-medium text-muted-foreground" style={columns}>
                      <div role="columnheader" className="sticky left-0 z-10 bg-background px-4 py-2.5">Item</div>
                      <div role="columnheader" className="px-3 py-2.5 text-right">Price</div>
                      {marketplaces.map((id) => (
                        <div key={id} role="columnheader" className="flex items-center gap-1.5 px-3 py-2.5">
                          <MarketplaceLogo id={id} label="" size={16} />
                          <span className="truncate text-foreground">{marketplaceName(id)}</span>
                          {loading ? null : <span className="tabular-nums" aria-label={`${listed[id]} listed`}>{listed[id]}</span>}
                        </div>
                      ))}
                    </div>
                    {loading ? (
                      <InventoryRowsSkeleton columns={columns} marketplaces={marketplaces.length} />
                    ) : rows.length === 0 ? (
                      <div className="p-4">
                        <EmptyRow action={emptyAction}>{emptyListMessage}</EmptyRow>
                      </div>
                    ) : (
                      <div className="relative" style={{ height: tableTotalSize }}>
                        {visible.map((item) => {
                          const listing = rows[item.index];
                          return (
                            <OverviewDesktopRow
                              key={item.key}
                              listing={listing}
                              index={item.index}
                              start={item.start}
                              columns={columns}
                              marketplaces={marketplaces}
                              nameBySku={nameBySku}
                              warnMissingSku={warnMissingSku}
                              rowReadiness={readiness[listing.id]?.marketplaces}
                              measureElement={virtualizer.measureElement}
                              onOpenListing={onOpenListing}
                            />
                          );
                        })}
                      </div>
                    )}
                  </div>
                </div>
              )}
            </Panel>
          ) : (
            <MarketplaceSheetView
              key={currentTab}
              marketplace={currentTab}
              rows={rows}
              allCount={all.length}
              needle={needle}
              emptyLabel={emptyListMessage}
              emptyAction={emptyAction}
              loading={loading}
              loadFailed={loadFailed}
              loadError={loadError}
              retrying={retrying}
              onRetry={handleRetry}
              nameBySku={nameBySku}
              onOpenListing={onOpenListing}
            />
          )}
        </Tabs.Panel>
      </Tabs.Root>
    </WorkspacePage>
  );
}

type RowReadinessMap = Partial<Record<NativeMarketplace, { missing?: readonly MissingField[] }>>;

const OverviewPhoneRow = memo(function OverviewPhoneRow({
  listing,
  index,
  start,
  marketplaces,
  nameBySku,
  warnMissingSku,
  rowReadiness,
  measureElement,
  onOpenListing,
}: {
  listing: Listing;
  index: number;
  start: number;
  marketplaces: readonly string[];
  nameBySku: boolean;
  warnMissingSku: boolean;
  rowReadiness?: RowReadinessMap;
  measureElement: (node: Element | null) => void;
  onOpenListing: (id: string, tab?: string) => void;
}) {
  const title = listing.title || "Untitled";
  const name = (nameBySku && listing.sku?.trim()) || title;
  const warnings = hasRowWarnings(listing, warnMissingSku);
  const listingIntent = useListingIntent(listing.id);
  return (
    <div
      ref={measureElement}
      data-index={index}
      role="listitem"
      className="absolute inset-x-0 flex flex-col gap-2 border-b border-border/40 px-3 py-3"
      style={{ transform: `translateY(${start}px)` }}
      {...listingIntent}
    >
      <div className="flex items-start gap-2">
        <button
          type="button"
          className="flex min-h-11 min-w-0 flex-1 cursor-pointer items-center gap-3 rounded-md text-left outline-none focus-visible:ring-2 focus-visible:ring-ring"
          title={name === title ? title : `${name} · ${title}`}
          onClick={() => onOpenListing(listing.id)}
        >
          <ListingThumb src={displayCoverUrl(listing.cover_photo_url || listing.vendoo_cover_url)} className="size-10 shrink-0" />
          <span className="flex min-w-0 flex-1 flex-col gap-0.5">
            <span className="flex items-baseline justify-between gap-2">
              <span className={cn("text-sm font-medium text-foreground", listing.sku && !nameBySku ? "truncate" : "line-clamp-2 leading-tight")}>{name}</span>
              <span className="shrink-0 text-sm font-medium text-foreground tabular-nums">
                {listing.price != null ? formatMoney(listing.price) : <span className="text-muted-foreground">—</span>}
              </span>
            </span>
            {listing.sku && !nameBySku ? <span className="truncate font-mono text-2xs text-muted-foreground">{listing.sku}</span> : null}
          </span>
        </button>
        {listing.edit_flag_reason != null ? <span className="self-center"><ListingEditFlag reason={listing.edit_flag_reason} /></span> : null}
        <FavoriteToggle id={listing.id} title={title} favorite={Boolean(listing.favorite)} className="shrink-0 self-center" />
      </div>
      {warnings || listing.scheduled_publish_at || listing.draft_hold_reason ? (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 ps-[3.25rem]">
          <RowWarnings listing={listing} warnMissingSku={warnMissingSku} />
          {listing.draft_hold_reason ? <DraftHoldTag reason={listing.draft_hold_reason} /> : null}
          {listing.scheduled_publish_at ? <DraftScheduleTag publishAt={listing.scheduled_publish_at} /> : null}
        </div>
      ) : null}
      <div className="flex flex-wrap items-center gap-1.5">
        {marketplaces.map((id) => (
          <MarketplaceChipView
            key={id}
            listing={listing}
            marketplace={id}
            title={title}
            onOpen={() => onOpenListing(listing.id, id)}
            missing={rowReadiness?.[id as NativeMarketplace]?.missing}
          />
        ))}
      </div>
    </div>
  );
});

const OverviewDesktopRow = memo(function OverviewDesktopRow({
  listing,
  index,
  start,
  columns,
  marketplaces,
  nameBySku,
  warnMissingSku,
  rowReadiness,
  measureElement,
  onOpenListing,
}: {
  listing: Listing;
  index: number;
  start: number;
  columns: CSSProperties;
  marketplaces: readonly string[];
  nameBySku: boolean;
  warnMissingSku: boolean;
  rowReadiness?: RowReadinessMap;
  measureElement: (node: Element | null) => void;
  onOpenListing: (id: string, tab?: string) => void;
}) {
  const title = listing.title || "Untitled";
  const name = (nameBySku && listing.sku?.trim()) || title;
  const warnings = hasRowWarnings(listing, warnMissingSku);
  const listingIntent = useListingIntent(listing.id);
  return (
    <div
      ref={measureElement}
      data-index={index}
      role="row"
      aria-rowindex={index + 2}
      className="group/row absolute inset-x-0 grid border-b border-border/40"
      style={{ ...columns, minHeight: ROW_HEIGHT, transform: `translateY(${start}px)` }}
      {...listingIntent}
    >
      <div role="rowheader" className="sticky left-0 z-10 grid min-w-0 grid-cols-[minmax(0,1fr)_auto] bg-background group-hover/row:bg-accent">
        <button
          type="button"
          className="flex min-h-12 min-w-0 cursor-pointer items-center gap-3 ps-4 pe-2 text-left outline-none focus-visible:bg-accent focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset"
          title={name === title ? title : `${name} · ${title}`}
          onClick={() => onOpenListing(listing.id)}
        >
          <ListingThumb src={displayCoverUrl(listing.cover_photo_url || listing.vendoo_cover_url)} className="size-9" />
          <span className="flex min-w-0 flex-col gap-0.5">
            {/* Two lines fit the row; the button's tooltip has the whole title. */}
            <span className={cn("text-sm font-medium text-foreground", listing.sku && !nameBySku ? "truncate" : "line-clamp-2 leading-tight")}>{name}</span>
            {listing.sku && !nameBySku ? <span className="truncate font-mono text-2xs text-muted-foreground">{listing.sku}</span> : null}
          </span>
        </button>
        {/* A favorite keeps its star in view; the others offer one on hover, as Gmail's rows do. */}
        <span className="flex items-center gap-1">
          {listing.edit_flag_reason != null ? <ListingEditFlag reason={listing.edit_flag_reason} /> : null}
          <FavoriteToggle id={listing.id} title={title} favorite={Boolean(listing.favorite)}
            className={cn("me-2 self-center", !listing.favorite && "opacity-0 group-hover/row:opacity-100 focus-visible:opacity-100 pointer-coarse:opacity-100")} />
        </span>
        {warnings ? (
          <div className="col-span-2 ps-16 pe-2 pb-1.5">
            <RowWarnings listing={listing} warnMissingSku={warnMissingSku} />
          </div>
        ) : null}
        {listing.draft_hold_reason ? (
          <div className="col-span-2 ps-4 pe-2 pb-2">
            <DraftHoldTag reason={listing.draft_hold_reason} />
          </div>
        ) : null}
        {listing.scheduled_publish_at ? (
          <div className="col-span-2 ps-4 pe-2 pb-2">
            <DraftScheduleTag publishAt={listing.scheduled_publish_at} />
          </div>
        ) : null}
      </div>
      <div role="cell" className="flex items-center justify-end px-3 text-sm text-foreground tabular-nums group-hover/row:bg-accent">
        {listing.price != null ? formatMoney(listing.price) : <span className="text-muted-foreground">—</span>}
      </div>
      {marketplaces.map((id) => (
        <MarketplaceCellView key={id} listing={listing} marketplace={id} title={title} onOpen={() => onOpenListing(listing.id, id)}
          missing={rowReadiness?.[id as NativeMarketplace]?.missing} />
      ))}
    </div>
  );
});

function hasRowWarnings(listing: Listing, warnMissingSku: boolean): boolean {
  const hasDrift = Boolean(listing.price_drift?.length);
  const hasFloor = listing.status !== "sold" && Boolean(listing.price_floor_hits?.length);
  const noSku = warnMissingSku && listing.status !== "sold" && !listing.sku?.trim();
  return hasDrift || hasFloor || noSku;
}

/** Guardrail warnings under the item's name: no SKU, prices off the pricing rules, or Auto-Relist price floor hits. */
function RowWarnings({ listing, warnMissingSku }: { listing: Listing; warnMissingSku: boolean }) {
  const drift = listing.price_drift || [];
  const floorHits = listing.status !== "sold" ? (listing.price_floor_hits || []) : [];
  const noSku = warnMissingSku && listing.status !== "sold" && !listing.sku?.trim();
  if (!drift.length && !floorHits.length && !noSku) return null;
  return (
    <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1 text-2xs font-medium text-warning-foreground">
      {noSku ? <span>No SKU</span> : null}
      {drift.length ? (
        <Popover>
          <PopoverTrigger
            type="button"
            className="inline-flex cursor-pointer items-center gap-1 rounded-sm underline decoration-dotted underline-offset-2 outline-none hover:opacity-80 focus-visible:ring-2 focus-visible:ring-ring pointer-coarse:min-h-8 pointer-coarse:px-1 pointer-coarse:-mx-1"
          >
            <CircleAlertIcon className="size-3 shrink-0" aria-hidden="true" />
            Price inconsistency
          </PopoverTrigger>
          <PopoverPopup side="bottom" align="start" touchBackdrop padding="compact" className="max-w-72">
            <div className="flex flex-col gap-1.5 text-xs">
              <p className="font-medium text-foreground">Price inconsistency</p>
              <ul className="flex flex-col gap-1 text-muted-foreground">
                {drift.map((row) => (
                  <li key={row.marketplace} className="flex items-baseline justify-between gap-3 tabular-nums">
                    <span className="font-medium text-foreground">{marketplaceName(row.marketplace)}</span>
                    <span>
                      {formatMoney(row.price)} (rules say {formatMoney(row.expected)})
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          </PopoverPopup>
        </Popover>
      ) : null}
      {floorHits.length ? (
        <Popover>
          <PopoverTrigger
            type="button"
            className="inline-flex cursor-pointer items-center gap-1 rounded-sm underline decoration-dotted underline-offset-2 outline-none hover:opacity-80 focus-visible:ring-2 focus-visible:ring-ring pointer-coarse:min-h-8 pointer-coarse:px-1 pointer-coarse:-mx-1"
          >
            <CircleAlertIcon className="size-3 shrink-0" aria-hidden="true" />
            At price floor
          </PopoverTrigger>
          <PopoverPopup side="bottom" align="start" touchBackdrop padding="compact" className="max-w-72">
            <div className="flex flex-col gap-1.5 text-xs">
              <p className="font-medium text-foreground">At price floor</p>
              <ul className="flex flex-col gap-1 text-muted-foreground">
                {floorHits.map((hit) => (
                  <li key={hit.marketplace} className="flex items-baseline justify-between gap-3 tabular-nums">
                    <span className="font-medium text-foreground">{marketplaceName(hit.marketplace)}</span>
                    <span>
                      {formatMoney(hit.price)} (floor {formatMoney(hit.floor)}
                      {hit.original_price && hit.original_price > hit.price ? ` · was ${formatMoney(hit.original_price)}` : ""})
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          </PopoverPopup>
        </Popover>
      ) : null}
    </div>
  );
}

function MarketplaceChipView({ listing, marketplace, title, onOpen, missing }: {
  listing: Listing;
  marketplace: string;
  title: string;
  onOpen: () => void;
  missing?: readonly MissingField[];
}) {
  const cell = marketplaceCell(listing, marketplace, missing);
  const variant = cell.inactive ? "outline" : BADGE_VARIANT[cell.kind];
  const name = marketplaceName(marketplace);
  const price = marketplacePrice(listing, marketplace);
  const priceText = price ? marketplacePriceDescription(price, name, listing.price) : null;
  const quantity = marketplaceQuantity(listing, marketplace);
  const quantityText = quantity?.differs ? marketplaceQuantityDescription(quantity, name, listing.quantity) : null;
  return (
    <span className="inline-flex max-w-full items-center gap-0.5">
      <button
        type="button"
        className="inline-flex min-h-8 max-w-full cursor-pointer items-center gap-1.5 rounded-lg border border-border/60 bg-card/60 px-2 py-1 text-left text-xs outline-none transition-colors hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring"
        aria-label={`${title} on ${name}: ${cell.detail ?? cell.label}${quantityText ? `, ${quantityText}` : ""}${priceText ? `, ${priceText}` : ""}. Open the ${name} form`}
        onClick={onOpen}
      >
        <MarketplaceLogo id={marketplace} label="" size={14} />
        {variant ? (
          <Badge variant={variant} size="sm" className="truncate">{cell.label}</Badge>
        ) : (
          <span className={cn("truncate text-xs text-muted-foreground", cell.kind === "not_listed" && "text-muted-foreground/70")}>{cell.label}</span>
        )}
        {quantity?.differs || price ? (
          <span className="ms-auto flex shrink-0 items-center gap-1.5">
            {quantity?.differs && quantity.label ? (
              <span className="shrink-0 text-xs font-medium tabular-nums text-foreground" data-quantity-differs="true">
                {quantity.label}
              </span>
            ) : null}
            {price ? (
              <span
                className={cn(
                  "shrink-0 text-xs tabular-nums",
                  price.differs ? "font-medium text-foreground" : "text-muted-foreground",
                  price.amount == null && "text-muted-foreground/70",
                )}
                data-differs={price.differs || undefined}
              >
                {price.label}
              </span>
            ) : null}
          </span>
        ) : null}
      </button>
      {cell.url ? (
        <a
          href={cell.url}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex size-8 shrink-0 items-center justify-center rounded-md text-muted-foreground outline-none hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
          aria-label={`View ${title} on ${name}`}
          title={`View on ${name}`}
        >
          <ExternalLinkIcon className="size-3.5" />
        </a>
      ) : null}
    </span>
  );
}

function MarketplaceCellView({ listing, marketplace, title, onOpen, missing }: {
  listing: Listing;
  marketplace: string;
  title: string;
  onOpen: () => void;
  /** The fields this marketplace still needs, once read. */
  missing?: readonly MissingField[];
}) {
  const cell = marketplaceCell(listing, marketplace, missing);
  const variant = cell.inactive ? "outline" : BADGE_VARIANT[cell.kind];
  const name = marketplaceName(marketplace);
  const price = marketplacePrice(listing, marketplace);
  const priceText = price ? marketplacePriceDescription(price, name, listing.price) : null;
  const quantity = marketplaceQuantity(listing, marketplace);
  const quantityText = quantity?.differs ? marketplaceQuantityDescription(quantity, name, listing.quantity) : null;
  return (
    <div role="cell" className="flex min-w-0 items-center gap-1 px-1.5 group-hover/row:bg-accent">
      <button
        type="button"
        className="flex h-9 min-w-0 flex-1 cursor-pointer items-center rounded-md px-1.5 text-left outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring"
        aria-label={`${title} on ${name}: ${cell.detail ?? cell.label}${quantityText ? `, ${quantityText}` : ""}${priceText ? `, ${priceText}` : ""}. Open the ${name} form`}
        title={[cell.detail, quantityText, priceText, `Open the ${name} form`].filter(Boolean).join(". ")}
        onClick={onOpen}
      >
        {variant ? (
          <Badge variant={variant} className="truncate">{cell.label}</Badge>
        ) : (
          <span className={cn("truncate text-xs text-muted-foreground", cell.kind === "not_listed" && "text-muted-foreground/70")}>{cell.label}</span>
        )}
        {quantity?.differs || price ? (
          <span className="ms-auto flex shrink-0 items-center gap-1.5">
            {quantity?.differs && quantity.label ? (
              <span className="shrink-0 text-xs font-medium tabular-nums text-foreground" data-quantity-differs="true">
                {quantity.label}
              </span>
            ) : null}
            {price ? (
              <span
                className={cn(
                  "shrink-0 text-xs tabular-nums",
                  price.differs ? "font-medium text-foreground" : "text-muted-foreground",
                  price.amount == null && "text-muted-foreground/70",
                )}
                data-differs={price.differs || undefined}
              >
                {price.label}
              </span>
            ) : null}
          </span>
        ) : null}
      </button>
      {cell.url ? (
        <a
          href={cell.url}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex size-7 shrink-0 items-center justify-center rounded-md text-muted-foreground outline-none hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
          aria-label={`View ${title} on ${name}`}
          title={`View on ${name}`}
        >
          <ExternalLinkIcon className="size-3.5" />
        </a>
      ) : null}
    </div>
  );
}

/** Stacked rows while the inventory loads on phones. */
function PhoneOverviewSkeleton() {
  return (
    <div role="status" aria-label="Loading listings" aria-busy="true">
      {Array.from({ length: 5 }, (_, index) => (
        <div key={index} aria-hidden="true" className="flex flex-col gap-2.5 border-b border-border/40 px-3 py-3">
          <div className="flex items-center gap-3">
            <Skeleton className="size-10 flex-none rounded-md" />
            <div className="flex min-w-0 flex-1 flex-col gap-1.5">
              <Skeleton className={cn("h-4", index % 2 ? "w-3/5" : "w-3/4")} />
              <Skeleton className="h-3 w-16" />
            </div>
            <Skeleton className="h-4 w-10" />
          </div>
          <div className="flex flex-wrap gap-1.5">
            <Skeleton shape="pill" className="h-7 w-20" />
            <Skeleton shape="pill" className="h-7 w-24" />
            <Skeleton shape="pill" className="h-7 w-20" />
          </div>
        </div>
      ))}
    </div>
  );
}

/** Table rows while the inventory loads, in the same grid and height as the real ones. */
function InventoryRowsSkeleton({ columns, marketplaces }: { columns: CSSProperties; marketplaces: number }) {
  return (
    <div role="status" aria-label="Loading listings" aria-busy="true">
      {Array.from({ length: 6 }, (_, index) => (
        <div key={index} aria-hidden="true" className="grid border-b border-border/40" style={{ ...columns, height: ROW_HEIGHT }}>
          <div className="flex min-w-0 items-center gap-3 px-4">
            <Skeleton className="size-9 flex-none rounded-md" />
            <Skeleton className={cn("h-4", index % 2 ? "w-1/2" : "w-2/3")} />
          </div>
          <div className="flex items-center justify-end px-3"><Skeleton className="h-4 w-10" /></div>
          {Array.from({ length: marketplaces }, (_, cell) => (
            <div key={cell} className="flex items-center px-3"><Skeleton shape="pill" className="h-5 w-16" /></div>
          ))}
        </div>
      ))}
    </div>
  );
}
