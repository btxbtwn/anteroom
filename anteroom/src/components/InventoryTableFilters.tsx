/** The inventory table's filter menu: marketplaces, Needs action, labels and guardrail flags. */
import { memo, useMemo, useState } from "react";
import { FlagIcon, ListFilterIcon, XIcon } from "lucide-react";
import { labelColor, labelDotClass, type LabelColor } from "../labelColors";
import { cn } from "../lib/utils";
import { FavoriteStar } from "./favorites";
import { Dot, FilterRow, LabelRow, MarketplaceFilterGroups } from "./ListingFilters";
import {
  atPriceFloorCount,
  cycleLabelFilter,
  favoriteCount,
  flaggedForEditCount,
  inactiveCount,
  labelCounts,
  labelFilterState,
  labelOptions,
  marketplaceCounts,
  marketplaceOptionSets,
  missingSkuCount,
  needsActionCount,
  notListedCount,
  notListedOnCounts,
  priceDriftCount,
  type FilterableListing,
  type ListingFilters,
} from "./inventoryFilters";
import { Button } from "./ui/button";
import { Menu, MenuGroup, MenuGroupLabel, MenuItem, MenuPopup, MenuSeparator, MenuTrigger } from "./ui/menu";

export type TableFilters = Pick<
  ListingFilters,
  "favorites" | "flaggedForEdit" | "marketplaces" | "notListedMarketplaces" | "notListed" | "needsAction"
  | "labels" | "excludeLabels" | "inactive" | "priceDrift" | "atPriceFloor" | "missingSku"
>;

export const NO_TABLE_FILTERS: TableFilters = {
  favorites: false,
  flaggedForEdit: false,
  marketplaces: [],
  notListedMarketplaces: [],
  notListed: false,
  needsAction: false,
  labels: [],
  excludeLabels: [],
  inactive: false,
  priceDrift: false,
  atPriceFloor: false,
  missingSku: false,
};

export function tableFilterCount(filters: TableFilters): number {
  return Number(filters.favorites)
    + Number(filters.flaggedForEdit)
    + filters.marketplaces.length
    + filters.notListedMarketplaces.length
    + Number(filters.notListed)
    + Number(filters.needsAction)
    + filters.labels.length
    + filters.excludeLabels.length
    + Number(filters.inactive)
    + Number(filters.priceDrift)
    + Number(filters.atPriceFloor)
    + Number(filters.missingSku);
}

export const InventoryTableFilters = memo(function InventoryTableFilters({
  listings,
  allListings = listings,
  preferredMarketplaces = [],
  filters,
  labelColors,
  pricingRulesOn,
  warnMissingSku,
  onChange,
}: {
  /** The listings on the current status tab, for the counts beside each row. */
  listings: FilterableListing[];
  /** Whole inventory, so marketplace options stay stable across tabs. */
  allListings?: FilterableListing[];
  /** Marketplaces enabled in Settings, shown under Not listed on even when unused. */
  preferredMarketplaces?: string[];
  filters: TableFilters;
  labelColors?: Record<string, LabelColor>;
  pricingRulesOn: boolean;
  warnMissingSku: boolean;
  onChange: (next: TableFilters) => void;
}) {
  const [open, setOpen] = useState(false);
  const chosen = tableFilterCount(filters);
  const menuData = useMemo(() => {
    if (!open) return null;
    const marketSets = marketplaceOptionSets(allListings, preferredMarketplaces);
    const notListedMarkets = marketSets.missing;
    const listedMarketCounts = marketplaceCounts(listings);
    return {
      labels: labelOptions(listings),
      counts: labelCounts(listings),
      listedMarkets: marketSets.listed,
      notListedMarkets,
      listedMarketCounts,
      notListedMarketCounts: notListedOnCounts(listings, notListedMarkets, listedMarketCounts),
      favorites: favoriteCount(listings),
      flaggedForEdit: flaggedForEditCount(listings),
      notListed: notListedCount(listings),
      needsAction: needsActionCount(listings),
      inactive: inactiveCount(listings),
      priceDrift: priceDriftCount(listings),
      atPriceFloor: atPriceFloorCount(listings),
      missingSku: missingSkuCount(listings),
    };
  }, [open, listings, allListings, preferredMarketplaces]);
  // The label helpers take whole sidebar filters; the table keeps only its part.
  const asFilters = { ...filters } as ListingFilters;
  return (
    <Menu open={open} onOpenChange={setOpen}>
      <MenuTrigger render={<Button variant="outline" size="sm" />} aria-label={chosen ? `Filters, ${chosen} on` : "Filters"}>
        <ListFilterIcon />
        Filters
        {chosen ? <span className="text-xs text-muted-foreground tabular-nums">{chosen}</span> : null}
      </MenuTrigger>
      <MenuPopup align="start" className="max-h-[min(70vh,32rem)] min-w-60" aria-label="Filter inventory">
        {menuData ? (
          <>
            <FilterRow checked={filters.favorites} count={menuData.favorites} label="Favorites" title="Listings you starred"
              glyph={<FavoriteStar on className="size-3.5 shrink-0 text-muted-foreground" />}
              onSelect={() => onChange({ ...filters, favorites: !filters.favorites })} />
            <FilterRow checked={filters.flaggedForEdit} count={menuData.flaggedForEdit} label="Flagged for edit"
              glyph={<FlagIcon className="size-3.5 shrink-0 text-muted-foreground" />}
              onSelect={() => onChange({ ...filters, flaggedForEdit: !filters.flaggedForEdit })} />
            <MenuSeparator />
            <MarketplaceFilterGroups
              filters={filters}
              marketplaces={menuData.listedMarkets}
              marketplaceCounts={menuData.listedMarketCounts}
              notListedMarketplaces={menuData.notListedMarkets}
              notListedMarketplaceCounts={menuData.notListedMarketCounts}
              notListedCount={menuData.notListed}
              onChange={onChange}
            />
            <MenuSeparator />
            <MenuGroup>
              <MenuGroupLabel>Warnings</MenuGroupLabel>
              <FilterRow checked={filters.needsAction} count={menuData.needsAction} glyph={<Dot tone="destructive" />} label="Needs action"
                title="Listings that failed to list or update on a marketplace"
                onSelect={() => onChange({ ...filters, needsAction: !filters.needsAction })} />
              <FilterRow checked={filters.inactive} count={menuData.inactive} glyph={<Dot />} label="Inactive"
                title="Still on a marketplace but not for sale there"
                onSelect={() => onChange({ ...filters, inactive: !filters.inactive })} />
              {pricingRulesOn || filters.priceDrift ? (
                <FilterRow checked={filters.priceDrift} count={menuData.priceDrift} glyph={<Dot tone="warning" />} label="Price inconsistency"
                  title="Marketplace prices that differ from your pricing rules"
                  onSelect={() => onChange({ ...filters, priceDrift: !filters.priceDrift })} />
              ) : null}
              {menuData.atPriceFloor || filters.atPriceFloor ? (
                <FilterRow checked={filters.atPriceFloor} count={menuData.atPriceFloor} glyph={<Dot tone="warning" />} label="At price floor"
                  title="Live listings that Auto-Relist stepped down to their configured price floor"
                  onSelect={() => onChange({ ...filters, atPriceFloor: !filters.atPriceFloor })} />
              ) : null}
              {warnMissingSku || filters.missingSku ? (
                <FilterRow checked={filters.missingSku} count={menuData.missingSku} glyph={<Dot tone="warning" />} label="Missing SKU"
                  onSelect={() => onChange({ ...filters, missingSku: !filters.missingSku })} />
              ) : null}
            </MenuGroup>
            {menuData.labels.length ? (
              <>
                <MenuSeparator />
                <MenuGroup>
                  <MenuGroupLabel>Labels · include ✓ or exclude ✗</MenuGroupLabel>
                  {menuData.labels.map((label) => {
                    const color = labelColor(labelColors, label);
                    return (
                      <LabelRow key={label} label={label} count={menuData.counts[label.toLowerCase()] || 0}
                        state={labelFilterState(asFilters, label)}
                        glyph={color ? <span aria-hidden="true" className={cn("mx-[3px] size-2 shrink-0 rounded-full", labelDotClass(color))} /> : <Dot />}
                        onSelect={() => {
                          const next = cycleLabelFilter(asFilters, label);
                          onChange({ ...filters, labels: next.labels, excludeLabels: next.excludeLabels });
                        }} />
                    );
                  })}
                </MenuGroup>
              </>
            ) : null}
            {chosen ? (
              <>
                <MenuSeparator />
                <MenuItem onClick={() => onChange(NO_TABLE_FILTERS)}><XIcon />Clear filters</MenuItem>
              </>
            ) : null}
          </>
        ) : null}
      </MenuPopup>
    </Menu>
  );
});
