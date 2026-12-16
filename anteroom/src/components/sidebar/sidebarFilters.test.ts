// @vitest-environment happy-dom
import { beforeEach, describe, expect, it } from "vitest";
import { DEFAULT_LISTING_FILTERS } from "../inventoryFilters";
import { inventoryViewStorageKey } from "../../lib/inventoryViewStorage";
import {
  getSidebarFilters,
  reloadSidebarFiltersForTest,
  resetSidebarFiltersForTest,
  setSidebarFilters,
  syncFollowedListing,
} from "./sidebarFilters";

beforeEach(() => {
  sessionStorage.clear();
  resetSidebarFiltersForTest();
});

describe("sidebar filters", () => {
  it("remembers the status tab, filters and sort across a reload", () => {
    setSidebarFilters({
      ...DEFAULT_LISTING_FILTERS,
      status: "sold",
      favorites: true,
      marketplaces: ["ebay"],
      notListedMarketplaces: ["depop"],
      labels: ["outerwear"],
      excludeLabels: ["consigned"],
      staleDays: 60,
      sort: "price_desc",
    });

    reloadSidebarFiltersForTest();

    expect(getSidebarFilters().filters).toEqual({
      ...DEFAULT_LISTING_FILTERS,
      status: "sold",
      favorites: true,
      marketplaces: ["ebay"],
      notListedMarketplaces: ["depop"],
      labels: ["outerwear"],
      excludeLabels: ["consigned"],
      staleDays: 60,
      sort: "price_desc",
    });
  });

  it("does not restore the open listing's tab retention after a reload", () => {
    syncFollowedListing("listing-1", {
      id: "listing-1",
      title: "Sold jacket",
      status: "sold",
    });
    expect(getSidebarFilters().followed).toEqual({ id: "listing-1", tab: "sold" });

    reloadSidebarFiltersForTest();

    expect(getSidebarFilters().followed).toBeNull();
    expect(getSidebarFilters().filters.status).toBe("sold");
  });

  it("falls back to defaults for corrupt or unknown saved values", () => {
    sessionStorage.setItem(inventoryViewStorageKey("anteroom.listingFilters.v1")!, JSON.stringify({
      status: "archived",
      sort: "sideways",
      favorites: "yes",
      marketplaces: ["ebay", 3],
      labels: "outerwear",
      staleDays: -4,
      needsAction: true,
    }));
    reloadSidebarFiltersForTest();

    expect(getSidebarFilters().filters).toEqual({
      ...DEFAULT_LISTING_FILTERS,
      marketplaces: ["ebay"],
      needsAction: true,
    });
  });

  it("survives unreadable JSON without losing defaults", () => {
    sessionStorage.setItem(inventoryViewStorageKey("anteroom.listingFilters.v1")!, "{");
    reloadSidebarFiltersForTest();
    expect(getSidebarFilters().filters).toEqual(DEFAULT_LISTING_FILTERS);
  });
});
