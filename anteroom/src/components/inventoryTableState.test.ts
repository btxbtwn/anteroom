// @vitest-environment happy-dom
import { beforeEach, describe, expect, it } from "vitest";
import { inventoryViewStorageKey } from "../lib/inventoryViewStorage";
import {
  DEFAULT_INVENTORY_TABLE_VIEW,
  getInventoryTableView,
  reloadInventoryTableForTest,
  resetInventoryTableForTest,
  setInventoryTableFilters,
  setInventoryTableSort,
  setInventoryTableStatus,
  setInventoryTableScrollTop,
  setInventoryTableTab,
  flushInventoryTableScroll,
  getInventoryTableScrollTop,
} from "./inventoryTableState";

beforeEach(() => {
  sessionStorage.clear();
  resetInventoryTableForTest();
});

describe("inventory table state", () => {
  it("remembers the tab, status, filters, sort and scroll across a reload", () => {
    setInventoryTableTab("depop");
    setInventoryTableStatus("sold");
    setInventoryTableFilters({
      favorites: true,
      flaggedForEdit: true,
      marketplaces: ["ebay"],
      notListedMarketplaces: ["mercari"],
      notListed: false,
      needsAction: true,
      labels: ["outerwear"],
      excludeLabels: ["consigned"],
      inactive: false,
      priceDrift: true,
      atPriceFloor: false,
      missingSku: true,
    });
    setInventoryTableSort("title_asc");
    setInventoryTableScrollTop(320);
    flushInventoryTableScroll();

    reloadInventoryTableForTest();

    expect(getInventoryTableView()).toEqual({
      tab: "depop",
      status: "sold",
      sort: "title_asc",
      filters: {
        favorites: true,
        flaggedForEdit: true,
        marketplaces: ["ebay"],
        notListedMarketplaces: ["mercari"],
        notListed: false,
        needsAction: true,
        labels: ["outerwear"],
        excludeLabels: ["consigned"],
        inactive: false,
        priceDrift: true,
        atPriceFloor: false,
        missingSku: true,
      },
    });
    expect(getInventoryTableScrollTop()).toBe(320);
  });

  it("falls back to defaults for corrupt or unknown saved values", () => {
    sessionStorage.setItem(inventoryViewStorageKey("anteroom.inventoryTable.v1")!, JSON.stringify({
      tab: "unknown",
      status: "archived",
      sort: "random",
      filters: { favorites: "yes", marketplaces: ["ebay", 4], labels: "outerwear", missingSku: true },
    }));
    sessionStorage.setItem(inventoryViewStorageKey("anteroom.inventoryTableScroll.v1")!, "not-a-number");
    reloadInventoryTableForTest();

    expect(getInventoryTableView()).toEqual({
      ...DEFAULT_INVENTORY_TABLE_VIEW,
      filters: {
        ...DEFAULT_INVENTORY_TABLE_VIEW.filters,
        marketplaces: ["ebay"],
        missingSku: true,
      },
    });
    expect(getInventoryTableScrollTop()).toBe(0);
  });

  it("survives unreadable JSON without losing the defaults", () => {
    sessionStorage.setItem(inventoryViewStorageKey("anteroom.inventoryTable.v1")!, "{");
    sessionStorage.setItem(inventoryViewStorageKey("anteroom.inventoryTableScroll.v1")!, "{");
    reloadInventoryTableForTest();
    expect(getInventoryTableView()).toEqual(DEFAULT_INVENTORY_TABLE_VIEW);
    expect(getInventoryTableScrollTop()).toBe(0);
  });

  it("keeps the view in memory when storage is blocked", () => {
    const original = Storage.prototype.setItem;
    Storage.prototype.setItem = () => { throw new Error("blocked"); };
    try {
      setInventoryTableStatus("draft");
      setInventoryTableTab("ebay");
      expect(getInventoryTableView()).toMatchObject({ status: "draft", tab: "ebay" });
    } finally {
      Storage.prototype.setItem = original;
    }
  });
});
