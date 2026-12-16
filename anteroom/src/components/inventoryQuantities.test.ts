import { describe, expect, it } from "vitest";
import { marketplaceQuantity, marketplaceQuantityDescription } from "./inventoryQuantities";

describe("marketplaceQuantity", () => {
  it("shows the live listing's quantity only when it differs from General", () => {
    const listing = { quantity: 3, direct_records: {
      poshmark: { state: "published", quantity: 1 },
      ebay: { state: "pending_review", quantity: 3 },
    } };
    expect(marketplaceQuantity(listing, "poshmark")).toEqual({ amount: 1, label: "Qty 1", differs: true });
    expect(marketplaceQuantity(listing, "ebay")).toEqual({ amount: 3, label: "Qty 3", differs: false });
  });

  it("shows a differing multi-variation total", () => {
    const listing = { quantity: 2, direct_records: { ebay: { state: "published", quantity: 5 } } };
    expect(marketplaceQuantity(listing, "ebay")).toEqual({ amount: 5, label: "Qty 5", differs: true });
  });

  it("says nothing when a listed quantity is not known", () => {
    expect(marketplaceQuantity({ quantity: 3, vendoo_marketplaces: ["mercari"] }, "mercari"))
      .toEqual({ amount: null, label: null, differs: false });
    expect(marketplaceQuantity({ quantity: 3, direct_records: { mercari: { state: "published", quantity: null } } }, "mercari"))
      .toEqual({ amount: null, label: null, differs: false });
  });

  it("has no quantity where the item is not listed", () => {
    expect(marketplaceQuantity({ quantity: 3 }, "ebay")).toBeNull();
    expect(marketplaceQuantity({ quantity: 3, direct_records: { ebay: { state: "draft", quantity: 1 } } }, "ebay")).toBeNull();
    expect(marketplaceQuantity({ quantity: 3, vendoo_marketplaces: ["ebay"], vendoo_sold_dates: { ebay: "2026-10-01" } }, "ebay")).toBeNull();
  });

  it("an imported listing keeps no stale direct quantity", () => {
    expect(marketplaceQuantity({ quantity: 3, vendoo_marketplaces: ["depop"], direct_records: { depop: { state: "draft", quantity: 1 } } }, "depop"))
      .toEqual({ amount: null, label: null, differs: false });
  });
});

describe("marketplaceQuantityDescription", () => {
  it("names the item quantity beside a differing one", () => {
    expect(marketplaceQuantityDescription({ amount: 1, label: "Qty 1", differs: true }, "Poshmark", 3))
      .toBe("Qty 1 on Poshmark, item quantity 3");
    expect(marketplaceQuantityDescription({ amount: 3, label: "Qty 3", differs: false }, "eBay", 3))
      .toBe("Qty 3 on eBay");
    expect(marketplaceQuantityDescription({ amount: null, label: null, differs: false }, "Mercari", 3)).toBeNull();
  });
});
