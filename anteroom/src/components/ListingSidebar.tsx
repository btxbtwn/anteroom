import { useWorkspaceRuntime } from "../app/runtime";
import { useCallback, useDeferredValue, useLayoutEffect, useMemo, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { useMobileLayout } from "../lib/useMobileLayout";
import type { SettingsSearchItem, SettingsSectionId } from "./settingsNav";
import { ListingFilters } from "./ListingFilters";
import { StillListedAlert } from "./StillListedAlert";
import type { BulkRegenerate } from "./useBulkRegenerate";
import { MobileNavButton } from "./MobileNav";
import type { WorkspaceView } from "./workspaceCrumbs";
import {
  DEFAULT_LISTING_FILTERS,
  activeFilterChips,
  emptyTabLabel,
  labelCounts,
  labelOptions,
  inStatusTab,
  matchesSearch,
  marketplaceCounts,
  marketplaceOptionSets,
  favoriteCount,
  flaggedForEditCount,
  needsActionCount,
  noMatchingListingsMessage,
  notListedCount,
  notListedOnCounts,
  unsentCount,
  missingSaleCount,
  inactiveCount,
  priceDriftCount,
  atPriceFloorCount,
  missingSkuCount,
  staleCounts,
  statusCounts,
  type ListingFilters as Filters,
} from "./inventoryFilters";
import { ArrowLeftIcon, PlusIcon, SearchIcon, Table2Icon, XIcon } from "lucide-react";
import { cn } from "../lib/utils";
import { Button } from "./ui/button";
import { Kbd } from "./ui/kbd";
import { SIDEBAR_ICON_BUTTON, SIDEBAR_ROW } from "./sidebar/sidebarStyles";
import { ListingRow } from "./sidebar/ListingRow";
import { ListingRowsSkeleton } from "./sidebar/ListingRowsSkeleton";
import { VirtualListingList } from "./sidebar/VirtualListingList";
import type { Listing } from "./sidebar/listingShelves";
import { shelveListings } from "./sidebar/shelveListings";
import { setListingSearch, useListingSearch } from "./sidebar/listingSearch";
import { keptOpenListingId, setSidebarFilters, syncFollowedListing, useSidebarFilters } from "./sidebar/sidebarFilters";
import { BulkActionBar, BulkSelectionDialogs } from "./sidebar/BulkSelection";
import { SettingsSidebarNav } from "./sidebar/SettingsSidebarNav";
import { useListingSelection } from "./sidebar/useListingSelection";
import { useSettingsSearch } from "./sidebar/useSettingsSearch";

/* T3 Code's sidebar search row (MIT, (c) 2026 T3 Tools Inc.): a flush row that
   lights up on hover and focus, with an unstyled input inside. */
const SEARCH_CLASS =
  "flex h-8 min-w-0 flex-1 cursor-text items-center gap-2 rounded-[var(--control-radius)] px-2 text-sidebar-muted-foreground transition-colors hover:bg-sidebar-row-hover focus-within:bg-sidebar-row-hover";
const SEARCH_INPUT_CLASS =
  "min-w-0 flex-1 bg-transparent text-sm font-medium text-sidebar-foreground outline-none placeholder:text-sidebar-muted-foreground max-[900px]:text-base";

interface Props {
  conversations: Listing[] | undefined;
  /** The inventory could not be read; until it arrives the rows show as placeholders. */
  loadFailed?: boolean;
  selectedConvId: string | null;
  activeView: WorkspaceView;
  settingsSection: SettingsSectionId;
  /** Desktop: collapsed while staying mounted so selection and filters survive hiding. */
  hidden?: boolean;
  mobileOpen?: boolean;
  /** Optional custom empty state shown when the seller has zero listings (e.g. hosted phone onboarding). */
  emptyState?: ReactNode;
  /** Phones: typing a search opens the listings drawer. */
  onSearch?: () => void;
  onSelect: (id: string) => void;
  onDelete: (id: string, title: string) => void;
  onCreate: () => void;
  creating: boolean;
  /** Opens or closes the inventory table, the full-width view of these listings. */
  onToggleInventoryTable: () => void;
  /** Phones: opens the page drawer from the sidebar header. */
  onOpenMobileNav?: () => void;
  onCloseSettings: () => void;
  onSettingsSectionChange: (section: SettingsSectionId) => void;
  onSettingsSearchResult: (item: SettingsSearchItem) => void;
  onEditPhotos?: (listings: Listing[]) => void;
  /** The bulk Regenerate / Generate run, owned by App so it outlives the sidebar. */
  bulk: BulkRegenerate;
}

export function ListingSidebar({
  conversations,
  loadFailed = false,
  selectedConvId,
  activeView,
  settingsSection,
  hidden = false,
  mobileOpen,
  emptyState,
  onSearch,
  onSelect,
  onDelete,
  onCreate,
  creating,
  onToggleInventoryTable,
  onOpenMobileNav,
  onCloseSettings,
  onSettingsSectionChange,
  onSettingsSearchResult,
  onEditPhotos,
  bulk,
}: Props) {
  const runtime = useWorkspaceRuntime();
  const { filters, followed } = useSidebarFilters();
  const settingsMode = activeView === "settings";
  const phone = useMobileLayout();
  const [filtersOpen, setFiltersOpen] = useState(false);

  const { data: uiPrefs } = useQuery({
    queryKey: ["settings-ui"],
    queryFn: api.settings.ui,
  });
  const nameBySku = uiPrefs?.listing_names === "sku";


  // Keep the controlled search input responsive while filtering large inventories.
  const listingQuery = useListingSearch();
  const deferredQuery = useDeferredValue(listingQuery);
  const needle = deferredQuery.trim().toLowerCase();
  const openListingId = activeView === "listings" ? selectedConvId : null;
  const listingsById = useMemo(
    () => new Map((conversations || []).map((listing) => [listing.id, listing])),
    [conversations],
  );
  const openListing = openListingId ? listingsById.get(openListingId) : undefined;
  useLayoutEffect(() => {
    syncFollowedListing(openListingId, openListing);
  }, [openListingId, openListing]);
  // The open listing keeps its row on the tab it was opened from, even after
  // it sells or goes live there; another tab shows only its own listings.
  const keptOpenId = keptOpenListingId(openListingId, followed, filters.status);
  // Finished listings stay out of the working list. Search and the Sold tab still find them.
  const { shown: shownListings } = useMemo(
    () => shelveListings(conversations || [], needle, filters, keptOpenId),
    [conversations, needle, filters, keptOpenId],
  );


  const listingEligibleIds = useMemo(
    () => shownListings.map((listing) => listing.id),
    [shownListings],
  );
  const eligibleIds = listingEligibleIds;
  const sidebarVisible = !hidden && mobileOpen !== false;
  const facetsActive = filtersOpen && sidebarVisible && !settingsMode;
  const selection = useListingSelection({
    eligibleIds,
    listingsById,
    bulk,
    active: sidebarVisible && !settingsMode,
  });
  const { selecting, setSelecting, selectedIds, exitSelecting, toggleSelect } = selection;
  const toggleListingSelect = useCallback(
    (id: string, shift: boolean) => toggleSelect(id, shift, listingEligibleIds),
    [toggleSelect, listingEligibleIds],
  );


  const { data: marketplaceSettings } = useQuery({
    queryKey: ["settings-marketplaces"],
    queryFn: api.settings.marketplaces,
  });
  const visibleMarketplaces = useMemo(
    () => (marketplaceSettings ? new Set(marketplaceSettings.selected) : undefined),
    [marketplaceSettings],
  );
  // The filter bar offers what the inventory actually holds: the statuses it
  // wears, the marketplaces it sits on, and the labels it carries.
  const searched = useMemo(
    () => (conversations || []).filter((listing) => matchesSearch(listing, needle)),
    [conversations, needle],
  );
  const counts = useMemo(() => statusCounts(searched, Boolean(needle), openListingId, keptOpenId ? filters.status : undefined),
    [searched, needle, openListingId, keptOpenId, filters.status]);
  // The filter menu's option lists and counts are only needed while it is
  // open and visible; a closed or hidden sidebar pays none of these passes.
  const facetSource = useMemo(
    () => (facetsActive ? searched.filter((listing) => listing.id === keptOpenId || inStatusTab(listing, filters.status)) : []),
    [facetsActive, searched, filters.status, keptOpenId],
  );
  const marketplaceSets = useMemo(
    () => (facetsActive
      ? marketplaceOptionSets(conversations || [], marketplaceSettings?.selected || [])
      : { listed: [], missing: [] }),
    [facetsActive, conversations, marketplaceSettings],
  );
  const filterMarketplaces = marketplaceSets.listed;
  const filterNotListedMarketplaces = marketplaceSets.missing;
  const filterMarketplaceCounts = useMemo(
    () => (facetsActive ? marketplaceCounts(facetSource) : {}),
    [facetsActive, facetSource],
  );
  const filterNotListedMarketplaceCounts = useMemo(
    () => (facetsActive ? notListedOnCounts(facetSource, filterNotListedMarketplaces, filterMarketplaceCounts) : {}),
    [facetsActive, facetSource, filterNotListedMarketplaces, filterMarketplaceCounts],
  );
  // Label options still cover the whole inventory (so a search does not hide
  // labels), while each option's count follows the current tab/search source.
  const labels = useMemo(
    () => (facetsActive ? labelOptions(conversations || []) : []),
    [facetsActive, conversations],
  );
  const filterLabelCounts = useMemo(
    () => (facetsActive ? labelCounts(facetSource) : {}),
    [facetsActive, facetSource],
  );
  const filterNotListedCount = useMemo(() => (facetsActive ? notListedCount(facetSource) : 0), [facetsActive, facetSource]);
  const filterNeedsActionCount = useMemo(() => (facetsActive ? needsActionCount(facetSource) : 0), [facetsActive, facetSource]);
  const staleThreshold = uiPrefs?.stale_listing_days;
  const filterStaleCounts = useMemo(
    () => (facetsActive ? staleCounts(facetSource, undefined, staleThreshold) : {}),
    [facetsActive, facetSource, staleThreshold],
  );
  const filterFavoriteCount = useMemo(() => (facetsActive ? favoriteCount(facetSource) : 0), [facetsActive, facetSource]);
  const filterFlaggedCount = useMemo(() => (facetsActive ? flaggedForEditCount(facetSource) : 0), [facetsActive, facetSource]);
  const filterUnsentCount = useMemo(() => (facetsActive ? unsentCount(facetSource) : 0), [facetsActive, facetSource]);
  const filterMissingSaleCount = useMemo(() => (facetsActive ? missingSaleCount(facetSource) : 0), [facetsActive, facetSource]);
  const filterInactiveCount = useMemo(() => (facetsActive ? inactiveCount(facetSource) : 0), [facetsActive, facetSource]);
  const { data: pricingRules } = useQuery({ queryKey: ["settings-pricing-rules"], queryFn: api.settings.pricingRules });
  const { data: listingWarnings } = useQuery({ queryKey: ["settings-listing-warnings"], queryFn: api.settings.listingWarnings });
  const filterPriceDriftCount = useMemo(
    () => (facetsActive && pricingRules?.enabled ? priceDriftCount(facetSource) : undefined), [facetsActive, facetSource, pricingRules?.enabled]);
  const filterAtPriceFloorCount = useMemo(
    () => (facetsActive ? atPriceFloorCount(facetSource) : 0), [facetsActive, facetSource]);
  const filterMissingSkuCount = useMemo(
    () => (facetsActive && listingWarnings?.missing_sku ? missingSkuCount(facetSource) : undefined),
    [facetsActive, facetSource, listingWarnings?.missing_sku],
  );
  const settingsSearch = useSettingsSearch(settingsMode, onSettingsSearchResult, sidebarVisible);
  const {
    settingsSearchRef,
    settingsQuery,
    setSettingsQuery,
    activeResultIndex,
    setActiveResultIndex,
    settingsResults,
    isSettingsSearching,
    clearSettingsSearch,
    handleSettingsSearchKeyDown,
  } = settingsSearch;

  const handleSearchChange = (value: string) => {
    setListingSearch(value);
    onSearch?.();
  };

  const handleFiltersChange = (next: Filters) => {
    setSidebarFilters(next);
  };

  const activeChips = useMemo(() => activeFilterChips(filters), [filters]);
  const isFiltered = Boolean(needle) || activeChips.length > 0;
  const clearFiltersAndSearch = () => {
    setSidebarFilters({ ...DEFAULT_LISTING_FILTERS, status: filters.status, sort: filters.sort });
    if (listingQuery) setListingSearch("");
  };

  return (
    <aside
      id="listings-sidebar"
      data-app-sidebar
      className={`panel sidebar${settingsMode ? " sidebar-settings" : ""}`}
      aria-label={settingsMode ? "Settings" : "Listings"}
      hidden={hidden}
      aria-hidden={mobileOpen === false ? true : undefined}
    >
      {/* Phones only: the desktop sidebar has no header of its own. */}
      <div className="sidebar-header pywebview-drag-region">
        {onOpenMobileNav ? <MobileNavButton onClick={onOpenMobileNav} /> : null}
        {phone && !settingsMode && mobileOpen !== false ? (
          <h1 className="sidebar-mobile-title">Inventory</h1>
        ) : (
          <div className="sidebar-mobile-title">{settingsMode ? "Settings" : "Inventory"}</div>
        )}
        {!settingsMode ? (
          <button
            type="button"
            className="sidebar-icon-btn"
            aria-label="Inventory table"
            title="Inventory table"
            onClick={onToggleInventoryTable}
          >
            <Table2Icon className="size-4.5" />
          </button>
        ) : null}
        {!settingsMode ? (
          <button
            type="button"
            className="sidebar-select-btn"
            data-active={selecting}
            aria-pressed={selecting}
            aria-label={selecting ? "Done selecting listings" : "Select listings"}
            disabled={!runtime.features.has("bulk_actions")}
            onClick={() => {
              if (selecting) exitSelecting();
              else setSelecting(true);
            }}
          >
            {selecting ? "Done" : "Select"}
          </button>
        ) : null}
      </div>

      {settingsMode ? (
        <>
        <div className="flex shrink-0 items-center gap-1 px-(--sidebar-content-inset) py-2">
          <label className={SEARCH_CLASS}>
            <SearchIcon className="size-4 shrink-0 text-(--sidebar-icon-color)" />
            <input
              ref={settingsSearchRef}
              type="search"
              value={settingsQuery}
              onChange={(e) => {
                setSettingsQuery(e.target.value);
                setActiveResultIndex(0);
              }}
              onKeyDown={handleSettingsSearchKeyDown}
              placeholder="Search"
              className={SEARCH_INPUT_CLASS}
              aria-label="Search settings"
              role="combobox"
              aria-autocomplete="list"
              aria-expanded={isSettingsSearching && settingsResults.length > 0}
              aria-controls={isSettingsSearching && settingsResults.length > 0 ? "settings-search-results" : undefined}
              aria-activedescendant={
                isSettingsSearching && settingsResults[activeResultIndex]
                  ? `settings-search-result-${settingsResults[activeResultIndex].id}`
                  : undefined
              }
            />
            {isSettingsSearching ? (
              <button
                type="button"
                className="inline-flex size-5 shrink-0 cursor-pointer items-center justify-center rounded-sm text-sidebar-muted-foreground hover:text-sidebar-foreground"
                aria-label="Clear search"
                onClick={() => {
                  clearSettingsSearch();
                  settingsSearchRef.current?.focus();
                }}
              >
                <XIcon className="size-3.5" />
              </button>
            ) : (
              <Kbd>/</Kbd>
            )}
          </label>
        </div>

          <SettingsSidebarNav
            search={settingsSearch}
            settingsSection={settingsSection}
            onSettingsSectionChange={onSettingsSectionChange}
          />
        </>
      ) : (
        <>
          <div className="flex shrink-0 items-center gap-1 px-(--sidebar-content-inset) py-2 max-[900px]:hidden">
            <label className={SEARCH_CLASS}>
              <SearchIcon className="size-4 shrink-0 text-(--sidebar-icon-color)" />
              <input
                type="search"
                value={listingQuery}
                onChange={(e) => handleSearchChange(e.target.value)}
                className={SEARCH_INPUT_CLASS}
                placeholder="Search listings"
                title="Search by title, SKU or label"
                aria-label="Search listings by title, SKU or label"
              />
            </label>
            <button
              type="button"
              data-active={selecting}
              className={cn(SIDEBAR_ROW, "w-auto shrink-0 px-2 text-xs font-semibold")}
              title={selecting ? "Done selecting listings" : "Select listings"}
              aria-label={selecting ? "Done selecting listings" : "Select listings"}
              aria-pressed={selecting}
              disabled={!runtime.features.has("bulk_actions")}
              onClick={() => {
                if (selecting) exitSelecting();
                else setSelecting(true);
              }}
            >
              Select
            </button>
            <button
              type="button"
              className={SIDEBAR_ICON_BUTTON}
              title="Inventory table"
              aria-label="Inventory table"
              aria-pressed={activeView === "inventory"}
              data-active={activeView === "inventory"}
              onClick={onToggleInventoryTable}
            >
              <Table2Icon />
            </button>
            <button
              type="button"
              className={SIDEBAR_ICON_BUTTON}
              title="New listing"
              aria-label="New listing"
              disabled={creating}
              onClick={onCreate}
            >
              <PlusIcon />
            </button>
          </div>

          <StillListedAlert onOpen={onSelect} />
          <ListingFilters
            filters={filters}
            counts={conversations ? counts : null}
            labels={labels}
            labelCounts={filterLabelCounts}
            labelColors={uiPrefs?.label_colors}
            marketplaces={filterMarketplaces}
            marketplaceCounts={filterMarketplaceCounts}
            notListedMarketplaces={filterNotListedMarketplaces}
            notListedMarketplaceCounts={filterNotListedMarketplaceCounts}
            notListedCount={filterNotListedCount}
            needsActionCount={filterNeedsActionCount}
            favoriteCount={filterFavoriteCount}
            flaggedForEditCount={filterFlaggedCount}
            unsentCount={filterUnsentCount}
            missingSaleCount={filterMissingSaleCount}
            inactiveCount={filterInactiveCount}
            priceDriftCount={filterPriceDriftCount}
            atPriceFloorCount={filterAtPriceFloorCount}
            missingSkuCount={filterMissingSkuCount}
            staleCounts={filterStaleCounts}
            onChange={handleFiltersChange}
            onOpenChange={setFiltersOpen}
          />

          <VirtualListingList rows={shownListings} selectedId={openListingId}
            active={sidebarVisible && !settingsMode}
            ready={conversations !== undefined}
            renderRow={(listing) => (
              <ListingRow
                key={listing.id}
                listing={listing}
                selected={selectedConvId === listing.id && activeView === "listings"}
                settled={false}
                visibleMarketplaces={visibleMarketplaces}
                nameBySku={nameBySku}
                warnMissingSku={Boolean(listingWarnings?.missing_sku)}
                selecting={selecting}
                checked={selectedIds.has(listing.id)}
                canSelect={true}
                selectLocked={false}
                onToggleSelect={selecting ? toggleListingSelect : undefined}
                onSelect={onSelect}
                onDelete={onDelete}
              />
            )}>

            {/* Until the list arrives, show its shape; never claim it is empty. */}
            {!conversations && (loadFailed ? (
              <p role="alert" className="px-2.5 py-6 text-center text-xs text-sidebar-muted-foreground">Could not load listings. Retrying…</p>
            ) : <ListingRowsSkeleton />)}
            {conversations?.length === 0 && (
              emptyState ?? (
                <div className="flex flex-col items-center gap-2.5 px-2.5 py-6 text-center">
                  <p className="text-xs text-sidebar-muted-foreground">No listings yet</p>
                  <Button type="button" size="xs" disabled={creating} onClick={onCreate}>
                    <PlusIcon />
                    Create a listing
                  </Button>
                </div>
              )
            )}
            {conversations && conversations.length > 0 && shownListings.length === 0 && (
              isFiltered ? (
                <div className="flex flex-col items-center gap-2.5 px-2.5 py-6 text-center">
                  <p className="text-xs text-sidebar-muted-foreground">
                    {noMatchingListingsMessage(activeChips, deferredQuery)}
                  </p>
                  <Button variant="outline" size="xs" onClick={clearFiltersAndSearch}>
                    Clear filters
                  </Button>
                </div>
              ) : (
                <p className="px-2.5 py-6 text-center text-xs text-sidebar-muted-foreground">
                  {emptyTabLabel(filters.status)}
                </p>
              )
            )}
          </VirtualListingList>
        </>
      )}

      {!settingsMode && (selecting || bulk.running) && (
        <BulkActionBar bulk={bulk} selection={selection} eligibleIds={eligibleIds} editPhotos={onEditPhotos && ((ids) => {
          onEditPhotos(ids.flatMap((id) => listingsById.get(id) ?? []));
          exitSelecting();
        })} />
      )}

      {settingsMode && (
        <div className="flex shrink-0 items-center p-(--sidebar-content-inset) max-[900px]:hidden">
          <button type="button" className={cn(SIDEBAR_ROW, "w-auto text-xs")} aria-label="Back" onClick={onCloseSettings}>
            <ArrowLeftIcon />
            <span>Back</span>
          </button>
        </div>
      )}
      <BulkSelectionDialogs selection={selection} onOpenListing={onSelect} />
    </aside>
  );
}
