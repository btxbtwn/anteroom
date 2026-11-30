import { useWorkspaceRuntime } from "../app/runtime";
import { useCallback, useDeferredValue, useMemo, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { IDLE_POLL_MS, pollMs } from "../api/polling";
import type { SettingsSearchItem, SettingsSectionId } from "./settingsNav";
import { ListingFilters } from "./ListingFilters";
import { StillListedAlert } from "./StillListedAlert";
import { suggestionHint } from "./SuggestionsPanel";
import type { BulkRegenerate } from "./useBulkRegenerate";
import { MobileNavButton } from "./MobileNav";
import type { WorkspaceView } from "./workspaceCrumbs";
import type { Suggestion } from "../api/types";
import {
  DEFAULT_LISTING_FILTERS,
  activeFilterCount,
  emptyTabLabel,
  labelCounts,
  labelOptions,
  inStatusTab,
  listingTab,
  matchesSearch,
  marketplaceCounts,
  marketplaceOptions,
  favoriteCount,
  needsActionCount,
  notListedCount,
  notListedOnCounts,
  unsentCount,
  missingSaleCount,
  inactiveCount,
  priceDriftCount,
  missingSkuCount,
  staleCounts,
  statusCounts,
  type ListingFilters as Filters,
  type ListingStatusFilter,
} from "./inventoryFilters";
import { ArrowLeftIcon, LightbulbIcon, PlusIcon, SearchIcon, Table2Icon, XIcon } from "lucide-react";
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

const NO_SUGGESTIONS: Suggestion[] = [];

interface Props {
  conversations: Listing[] | undefined;
  /** The inventory could not be read; until it arrives the rows show as placeholders. */
  loadFailed?: boolean;
  selectedConvId: string | null;
  activeView: WorkspaceView;
  settingsSection: SettingsSectionId;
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
  onOpenSuggestions: () => void;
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
  mobileOpen,
  emptyState,
  onSearch,
  onSelect,
  onDelete,
  onCreate,
  creating,
  onOpenSuggestions,
  onToggleInventoryTable,
  onOpenMobileNav,
  onCloseSettings,
  onSettingsSectionChange,
  onSettingsSearchResult,
  onEditPhotos,
  bulk,
}: Props) {
  const runtime = useWorkspaceRuntime();
  const [filters, setFilters] = useState<Filters>(DEFAULT_LISTING_FILTERS);
  const settingsMode = activeView === "settings";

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
  // Opening a listing shows its own tab, so a draft just started appears under
  // Draft and a listing opened from a link sits among its kind. The tab moves
  // once per listing opened; the seller can pick another tab while it is open.
  const [followed, setFollowed] = useState<{ id: string; tab: ListingStatusFilter } | null>(null);
  const openListing = openListingId ? listingsById.get(openListingId) : undefined;
  if (!openListingId && followed) setFollowed(null);
  if (openListingId && openListing && openListingId !== followed?.id) {
    const tab = listingTab(openListing);
    setFollowed({ id: openListingId, tab });
    if (tab !== filters.status) setFilters({ ...filters, status: tab });
  }
  // The open listing keeps its row on the tab it was opened from, even after
  // it sells or goes live there; another tab shows only its own listings.
  const keptOpenId = followed && followed.id === openListingId && followed.tab === filters.status ? openListingId : null;
  // Finished listings stay out of the working list. Search and the Sold tab still find them.
  const { shown: shownListings } = useMemo(
    () => shelveListings(conversations || [], needle, filters, keptOpenId),
    [conversations, needle, filters, keptOpenId],
  );


  const listingEligibleIds = useMemo(
    () => shownListings.map((listing) => listing.id),
    [shownListings],
  );
  const { data: suggestionData } = useQuery({
    queryKey: ["suggestions"],
    queryFn: api.suggestions.list,
    enabled: runtime.features.has("suggestions"),
    refetchInterval: () => pollMs(IDLE_POLL_MS),
  });
  const suggestions = suggestionData?.suggestions ?? NO_SUGGESTIONS;
  // Each listing appears once: its suggestion is a hint on its own row.
  const hints = useMemo(
    () => new Map(suggestions.map((suggestion) => [suggestion.conversation_id, suggestionHint(suggestion)])),
    [suggestions],
  );
  const eligibleIds = listingEligibleIds;
  const selection = useListingSelection({ eligibleIds, listingsById, suggestions, bulk });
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
  // Each filter row carries how many listings it would keep, counted over the
  // status tab in front of the reader rather than the whole inventory.
  const facetSource = useMemo(
    () => searched.filter((listing) => listing.id === keptOpenId || inStatusTab(listing, filters.status)),
    [searched, filters.status, keptOpenId],
  );
  const filterMarketplaces = useMemo(
    () => marketplaceOptions(conversations || [], marketplaceSettings?.selected || [], false),
    [conversations, marketplaceSettings],
  );
  const filterNotListedMarketplaces = useMemo(
    () => marketplaceOptions(conversations || [], marketplaceSettings?.selected || [], true),
    [conversations, marketplaceSettings],
  );
  const filterMarketplaceCounts = useMemo(
    () => marketplaceCounts(facetSource),
    [facetSource],
  );
  const filterNotListedMarketplaceCounts = useMemo(
    () => notListedOnCounts(facetSource, filterNotListedMarketplaces),
    [facetSource, filterNotListedMarketplaces],
  );
  const filterLabelCounts = useMemo(() => labelCounts(facetSource), [facetSource]);
  const filterNotListedCount = useMemo(() => notListedCount(facetSource), [facetSource]);
  const filterNeedsActionCount = useMemo(() => needsActionCount(facetSource), [facetSource]);
  const staleThreshold = uiPrefs?.stale_listing_days;
  const filterStaleCounts = useMemo(() => staleCounts(facetSource, undefined, staleThreshold), [facetSource, staleThreshold]);
  const filterFavoriteCount = useMemo(() => favoriteCount(facetSource), [facetSource]);
  const filterUnsentCount = useMemo(() => unsentCount(facetSource), [facetSource]);
  const filterMissingSaleCount = useMemo(() => missingSaleCount(facetSource), [facetSource]);
  const filterInactiveCount = useMemo(() => inactiveCount(facetSource), [facetSource]);
  const { data: pricingRules } = useQuery({ queryKey: ["settings-pricing-rules"], queryFn: api.settings.pricingRules });
  const { data: listingWarnings } = useQuery({ queryKey: ["settings-listing-warnings"], queryFn: api.settings.listingWarnings });
  const filterPriceDriftCount = useMemo(
    () => (pricingRules?.enabled ? priceDriftCount(facetSource) : undefined), [facetSource, pricingRules?.enabled]);
  const filterMissingSkuCount = useMemo(
    () => (listingWarnings?.missing_sku ? missingSkuCount(facetSource) : undefined), [facetSource, listingWarnings?.missing_sku]);
  const labels = useMemo(() => labelOptions(conversations || []), [conversations]);
  const settingsSearch = useSettingsSearch(settingsMode, onSettingsSearchResult);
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
    setFilters(next);
  };

  return (
    <aside
      id="listings-sidebar"
      data-app-sidebar
      className={`panel sidebar${settingsMode ? " sidebar-settings" : ""}`}
      aria-label={settingsMode ? "Settings" : "Listings"}
      aria-hidden={mobileOpen === false ? true : undefined}
    >
      {/* Phones only: the desktop sidebar has no header of its own. */}
      <div className="sidebar-header pywebview-drag-region">
        {onOpenMobileNav ? <MobileNavButton onClick={onOpenMobileNav} /> : null}
        <h1 className="sidebar-mobile-title">{settingsMode ? "Settings" : "Inventory"}</h1>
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
            aria-label={selecting ? "Stop selecting" : "Select listings"}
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
              title={selecting ? "Stop selecting" : "Select listings"}
              aria-label={selecting ? "Stop selecting" : "Select listings"}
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
          {runtime.features.has("suggestions") && (
            <div className="shrink-0 px-(--sidebar-content-inset)">
              <Button variant="ghost" size="sm" className="min-h-11 w-full justify-start sm:min-h-8"
                data-pressed={activeView === "suggestions" ? "" : undefined} aria-current={activeView === "suggestions" ? "page" : undefined} onClick={onOpenSuggestions}>
                <LightbulbIcon /> <span>Suggestions</span>
                {suggestionData && <span className="ml-auto text-xs text-muted-foreground tabular-nums">{suggestions.length}</span>}
              </Button>
            </div>
          )}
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
            unsentCount={filterUnsentCount}
            missingSaleCount={filterMissingSaleCount}
            inactiveCount={filterInactiveCount}
            priceDriftCount={filterPriceDriftCount}
            missingSkuCount={filterMissingSkuCount}
            staleCounts={filterStaleCounts}
            onChange={handleFiltersChange}
          />

          <VirtualListingList rows={shownListings} renderRow={(listing) => (
              <ListingRow
                key={listing.id}
                listing={listing}
                selected={selectedConvId === listing.id && activeView === "listings"}
                settled={false}
                visibleMarketplaces={visibleMarketplaces}
                nameBySku={nameBySku}
                hint={hints.get(listing.id)}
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
              emptyState ?? <p className="px-2.5 py-6 text-center text-xs text-sidebar-muted-foreground">No listings yet</p>
            )}
            {conversations && conversations.length > 0 && shownListings.length === 0 && (
              <p className="px-2.5 py-6 text-center text-xs text-sidebar-muted-foreground">
                {needle || activeFilterCount(filters) ? "No matching listings" : emptyTabLabel(filters.status)}
              </p>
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
