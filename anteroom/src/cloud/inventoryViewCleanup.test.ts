// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DEFAULT_LISTING_FILTERS } from "../components/inventoryFilters";
import { NO_TABLE_FILTERS } from "../components/InventoryTableFilters";
import {
  DEFAULT_INVENTORY_TABLE_VIEW,
  flushInventoryTableScroll,
  getInventoryTableView,
  getInventoryTableScrollTop,
  setInventoryTableFilters,
  setInventoryTableScrollTop,
  setInventoryTableSort,
  setInventoryTableStatus,
  setInventoryTableTab,
} from "../components/inventoryTableState";
import { getListingSearch, setListingSearch } from "../components/sidebar/listingSearch";
import { flushListingScroll, getListingScroll, setListingScroll } from "../components/sidebar/listingScroll";
import { getSidebarFilters, setSidebarFilters } from "../components/sidebar/sidebarFilters";
import {
  INVENTORY_VIEW_STORAGE_BASES,
  forgetInventoryViewState,
  getInventoryViewScope,
  inventoryViewStorageKey,
  setInventoryViewScope,
} from "../lib/inventoryViewStorage";
import { clearHostedInventoryView } from "./inventoryViewCleanup";

beforeEach(() => {
  sessionStorage.clear();
  forgetInventoryViewState();
  setInventoryViewScope("local");
});

afterEach(() => {
  sessionStorage.clear();
  forgetInventoryViewState();
  setInventoryViewScope("local");
});

function fillSellerView() {
  setListingSearch("private label search");
  setSidebarFilters({
    ...DEFAULT_LISTING_FILTERS,
    status: "sold",
    labels: ["private label"],
    excludeLabels: ["consigned"],
    sort: "price_desc",
  });
  setInventoryTableTab("depop");
  setInventoryTableStatus("sold");
  setInventoryTableFilters({ ...NO_TABLE_FILTERS, favorites: true, labels: ["private label"] });
  setInventoryTableSort("title_asc");
  setInventoryTableScrollTop(240);
  flushInventoryTableScroll();
  setListingScroll("desktop", 180);
  setListingScroll("mobile", 90);
  flushListingScroll();
}

describe("seller-scoped inventory view storage", () => {
  it("keeps each hosted seller's search, filters, table view and scroll apart", () => {
    setInventoryViewScope("seller-a");
    fillSellerView();
    expect(sessionStorage.getItem(inventoryViewStorageKey("anteroom.listingSearch.v1", "seller-a")!))
      .toBe("private label search");
    for (const base of INVENTORY_VIEW_STORAGE_BASES) {
      expect(sessionStorage.getItem(base), `legacy unscoped ${base}`).toBeNull();
    }

    // Seller B starts with no search, filter chips, status, sort, tab or scroll from seller A.
    setInventoryViewScope("seller-b");
    expect(getListingSearch()).toBe("");
    expect(getSidebarFilters()).toEqual({ filters: DEFAULT_LISTING_FILTERS, followed: null });
    expect(getInventoryTableView()).toEqual(DEFAULT_INVENTORY_TABLE_VIEW);
    expect(getInventoryTableScrollTop()).toBe(0);
    expect(getListingScroll("desktop")).toBe(0);
    expect(getListingScroll("mobile")).toBe(0);

    setListingSearch("seller B search");
    expect(sessionStorage.getItem(inventoryViewStorageKey("anteroom.listingSearch.v1", "seller-b")!))
      .toBe("seller B search");

    // Returning to the same seller keeps their saved view, as on a reload.
    setInventoryViewScope("seller-a");
    expect(getListingSearch()).toBe("private label search");
    expect(getSidebarFilters().filters).toMatchObject({
      status: "sold",
      labels: ["private label"],
      excludeLabels: ["consigned"],
      sort: "price_desc",
    });
    expect(getInventoryTableView()).toMatchObject({
      tab: "depop",
      status: "sold",
      sort: "title_asc",
      filters: { favorites: true, labels: ["private label"] },
    });
    expect(getInventoryTableScrollTop()).toBe(240);
    expect(getListingScroll("desktop")).toBe(180);
    expect(getListingScroll("mobile")).toBe(90);
  });

  it("clears every seller's view state and pending writes on hosted cleanup", () => {
    vi.useFakeTimers();
    try {
      setInventoryViewScope("seller-a");
      fillSellerView();
      // Leave the table's debounced scroll write pending.
      setInventoryTableScrollTop(333);
      sessionStorage.setItem("anteroom.listingFilters.v1", "legacy unscoped state");

      clearHostedInventoryView();
      vi.advanceTimersByTime(500);

      expect(getInventoryViewScope()).toBeNull();
      expect(sessionStorage.length).toBe(0);
      expect(getListingSearch()).toBe("");
      expect(getSidebarFilters().filters).toEqual(DEFAULT_LISTING_FILTERS);
      expect(getInventoryTableView()).toEqual(DEFAULT_INVENTORY_TABLE_VIEW);
      expect(getInventoryTableScrollTop()).toBe(0);
      expect(getListingScroll("desktop")).toBe(0);
      expect(getListingScroll("mobile")).toBe(0);

      // The next account starts clean even in the same document.
      setInventoryViewScope("seller-b");
      expect(getListingSearch()).toBe("");
      expect(getSidebarFilters().filters).toEqual(DEFAULT_LISTING_FILTERS);
      expect(getInventoryTableView()).toEqual(DEFAULT_INVENTORY_TABLE_VIEW);
      expect(getInventoryTableScrollTop()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

});
