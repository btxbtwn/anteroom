import { describe, expect, it } from "vitest";
import { marketplaceCell } from "./inventoryTable";
import { examplePrice } from "./settings/ListingRulesSettings";

describe("inactive marketplace cells", () => {
  it("stay listed for every action but read Inactive, not sold or delisted", () => {
    const listing = { direct_records: { etsy: { state: "published", inactive: true, listing_url: "https://etsy.com/listing/9" } } };
    const cell = marketplaceCell(listing as never, "etsy");
    expect(cell).toMatchObject({ kind: "listed", label: "Inactive", inactive: true, url: "https://etsy.com/listing/9" });
    expect(marketplaceCell({ direct_records: { etsy: { state: "published" } } } as never, "etsy").inactive).toBeUndefined();
  });
});

describe("pricing rule examples", () => {
  it("round up to the chosen ending, and Poshmark to whole dollars", () => {
    expect(examplePrice(25, { percent: 10, fixed: 0, rounding: "none" }, "ebay")).toBe("$27.50");
    expect(examplePrice(25, { percent: 10, fixed: 0, rounding: "99" }, "ebay")).toBe("$27.99");
    expect(examplePrice(25, { percent: 0, fixed: 0, rounding: "99" }, "ebay")).toBe("$25.99");
    expect(examplePrice(25, { percent: 10, fixed: 0, rounding: "whole" }, "mercari")).toBe("$28");
    expect(examplePrice(25, { percent: 1, fixed: 0, rounding: "none" }, "poshmark")).toBe("$26");
    expect(examplePrice(5, { percent: 0, fixed: -10, rounding: "none" }, "ebay")).toBe("—");
  });

  it("apply Poshmark's under-$15 flat fee tier and 20% from $15", () => {
    const posh = { percent: 25, fixed: 0, rounding: "whole" as const,
      under: { below: 15, percent: 0, fixed: 2.95, on: "price" as const } };
    expect(examplePrice(8, posh, "poshmark")).toBe("$11");
    expect(examplePrice(10, posh, "poshmark")).toBe("$13");
    expect(examplePrice(11.06, posh, "poshmark")).toBe("$15");
    expect(examplePrice(20, posh, "poshmark")).toBe("$25");
    const ebayFromPosh = { percent: -7.4, fixed: 0.46, rounding: "none" as const,
      under: { below: 15, percent: 15.7, fixed: -2.95, on: "anchor" as const } };
    expect(examplePrice(10, ebayFromPosh, "ebay")).toBe("$8.62");
    expect(examplePrice(20, ebayFromPosh, "ebay")).toBe("$18.98");
  });
});
