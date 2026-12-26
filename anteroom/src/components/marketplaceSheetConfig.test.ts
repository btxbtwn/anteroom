import { describe, expect, it } from "vitest";
import type { ListingSheetRow } from "../api/types";
import type { Listing } from "./sidebar/listingShelves";
import {
  canListFromSheet,
  sheetPriceLabel,
} from "./marketplaceSheetConfig";

describe("marketplaceSheetConfig", () => {
  it("resolves per-marketplace price labels and preserves eBay variation/auction labels", () => {
    const depopRow: ListingSheetRow = {
      revision_id: "rev-1",
      ready: true,
      needs_load: false,
      cells: {
        price: { value: "27", raw: "27", required: true, missing: false, rejected: false, error: "", editable: true },
      },
      missing: [],
    };
    expect(sheetPriceLabel("depop", depopRow, null, 32)).toBe("$27");
    expect(sheetPriceLabel("depop", depopRow, { price: 32, depop_specifics: { price: 24 } }, 32)).toBe("$24");

    const variationRow: ListingSheetRow = {
      revision_id: "rev-2",
      ready: true,
      needs_load: false,
      cells: {
        price: { value: "3 variations", raw: "3 variations", required: true, missing: false, rejected: false, error: "", editable: false },
      },
      missing: [],
    };
    expect(sheetPriceLabel("ebay", variationRow, { price: 32 }, 32, "rev-2")).toBe("3 variations");
    // Stale sheetRow (rev-2) must not override a newer document's price (rev-3).
    expect(sheetPriceLabel("ebay", variationRow, { price: 32, ebay_specifics: { price: 45 } }, 32, "rev-3")).toBe("$45");
  });

  it("applies one consistent canListFromSheet rule across desktop and phone", () => {
    const listing = { id: "a", title: "Jacket", status: "draft", created_at: "", updated_at: "" } as Listing;
    const readyRow: ListingSheetRow = { revision_id: "rev-1", ready: true, needs_load: false, cells: {}, missing: [] };
    const unreadyRow: ListingSheetRow = { revision_id: "rev-1", ready: false, needs_load: false, cells: {}, missing: [] };

    expect(canListFromSheet(listing, { kind: "not_listed", label: "Not listed", url: null }, readyRow, true)).toBe(true);
    expect(canListFromSheet(listing, { kind: "draft", label: "Draft", url: null }, readyRow, true)).toBe(true);
    expect(canListFromSheet(listing, { kind: "delisted", label: "Delisted", url: null }, readyRow, true)).toBe(true);
    expect(canListFromSheet(listing, { kind: "not_listed", label: "Not listed", url: null }, readyRow, true, "rev-1")).toBe(true);

    expect(canListFromSheet(listing, { kind: "needs", label: "Needs 1", url: null }, readyRow, true)).toBe(false);
    expect(canListFromSheet(listing, { kind: "failed", label: "Failed", url: null }, readyRow, true)).toBe(false);
    expect(canListFromSheet(listing, { kind: "listed", label: "Listed", url: null }, readyRow, true)).toBe(false);
    expect(canListFromSheet(listing, { kind: "not_listed", label: "Not listed", url: null }, unreadyRow, true)).toBe(false);
    expect(canListFromSheet(listing, { kind: "not_listed", label: "Not listed", url: null }, undefined, true, "rev-1")).toBe(false);
    expect(canListFromSheet(listing, { kind: "not_listed", label: "Not listed", url: null }, readyRow, true, "rev-2")).toBe(false);
    expect(canListFromSheet(listing, { kind: "not_listed", label: "Not listed", url: null }, readyRow, false)).toBe(false);
    expect(canListFromSheet({ ...listing, settled_at: "2026-01-01" }, { kind: "not_listed", label: "Not listed", url: null }, readyRow, true)).toBe(false);
  });
});
