import { describe, expect, it } from "vitest";
import { bulkEditsFromInputs, bulkPriceChangeFromInputs, bulkReviewTokens, marketplaceFieldValue, type BulkReviewRow } from "./bulkEdit";

describe("bulk edit review", () => {
  it("distinguishes unchecked fields, explicit clears and confirmed zero costs", () => {
    expect(bulkEditsFromInputs({ description: "", cost: "0", price: "45" }, "add", " Winter, Fall, Winter ")).toEqual({
      values: { description: "", cost: 0, price: 45 }, labels_mode: "add", labels: ["Winter", "Fall"],
    });
    expect(bulkEditsFromInputs({ cost: "" }, "keep", "").values.cost).toBeNull();
    expect(bulkEditsFromInputs({}, "replace", "")).toEqual({ values: {}, labels_mode: "replace", labels: [] });
  });
  it("rejects invalid prices, quantities, missing required text and empty requests", () => {
    for (const fields of [{price:"0"}, {price:"1.5"}, {quantity:"0"}, {quantity:"NaN"}, {size:" "}, {title:""}, {}]) {
      expect(() => bulkEditsFromInputs(fields, "keep", "")).toThrow();
    }
    expect(() => bulkEditsFromInputs({}, "add", "")).toThrow();
  });
  it("adds condition, colors, tags and categories only when chosen", () => {
    expect(bulkEditsFromInputs({ condition: "Pre-Owned - Good", primaryColor: "Blue", secondaryColor: "" }, "keep", "",
      { tagsMode: "add", tagsText: "wool, wool, winter", category: { depop: "womenswear_coats", general: "" } })).toEqual({
      values: { condition: "Pre-Owned - Good", primaryColor: "Blue", secondaryColor: "" }, labels_mode: "keep", labels: [],
      tags_mode: "add", tags: ["wool", "winter"], category: { depop: "womenswear_coats" },
    });
    expect(bulkEditsFromInputs({}, "keep", "", { tagsMode: "keep", tagsText: "", category: { ebay: { id: "1", path: "Coats" } } }).category)
      .toEqual({ ebay: { id: "1", path: "Coats" } });
    expect(() => bulkEditsFromInputs({ condition: "" }, "keep", "")).toThrow();
    expect(() => bulkEditsFromInputs({}, "keep", "", { tagsMode: "remove", tagsText: " ", category: {} })).toThrow();
    expect(() => bulkEditsFromInputs({}, "keep", "", { tagsMode: "keep", tagsText: "", category: {} })).toThrow();
  });
  it("submits only reviewed actionable rows with their concurrency tokens", () => {
    const row: BulkReviewRow = { conversation_id: "coat", expected_revision_id: "rev", expected_basis: "a".repeat(64), expected_result: "b".repeat(64), title: "Coat", skip_reason: null, changes: [{field:"sku",old:"old",new:"new"}] };
    expect(bulkReviewTokens([row, {...row,conversation_id:"busy",skip_reason:"Busy"}, {...row,conversation_id:"same",changes:[]}])).toEqual([
      {conversation_id:"coat",expected_revision_id:"rev",expected_basis:row.expected_basis,expected_result:row.expected_result},
    ]);
  });
});

describe("bulk shipping presets and pricing rules", () => {
  it("sends a preset or the pricing rules on their own", () => {
    expect(bulkEditsFromInputs({}, "keep", "", { tagsMode: "keep", tagsText: "", category: {}, shippingPreset: "p1" }))
      .toEqual({ values: {}, labels_mode: "keep", labels: [], shipping_preset: "p1" });
    expect(bulkEditsFromInputs({}, "keep", "", { tagsMode: "keep", tagsText: "", category: {}, pricingRules: true }).pricing_rules).toBe(true);
    expect(() => bulkEditsFromInputs({}, "keep", "", { tagsMode: "keep", tagsText: "", category: {} })).toThrow(/shipping or pricing/);
  });
});

describe("bulk price changes and remaining fields", () => {
  it("builds fixed, percentage and dollar price changes with a direction", () => {
    expect(bulkPriceChangeFromInputs("set", "decrease", "60")).toEqual({ mode: "set", value: 60 });
    expect(bulkPriceChangeFromInputs("percent", "decrease", "15")).toEqual({ mode: "percent", value: -15 });
    expect(bulkPriceChangeFromInputs("percent", "increase", "5")).toEqual({ mode: "percent", value: 5 });
    expect(bulkPriceChangeFromInputs("amount", "decrease", "5")).toEqual({ mode: "amount", value: -5 });
    const invalid: [Parameters<typeof bulkPriceChangeFromInputs>[0], "decrease" | "increase", string][] = [
      ["set", "decrease", "0"], ["percent", "decrease", "100"], ["amount", "decrease", "1.5"], ["percent", "increase", "0"],
    ];
    for (const args of invalid) expect(() => bulkPriceChangeFromInputs(...args)).toThrow();
  });
  it("sends the remaining general fields and marketplace-specific fields", () => {
    const edits = bulkEditsFromInputs({ department: "Women", weight_lb: "2", weight_oz: "", package_dimensions_in: "13x10x3", zipCode: "94107" },
      "keep", "", { tagsMode: "keep", tagsText: "", category: {}, fields: { "ebay_specifics.color": "Blue", "depop_specifics.style": ["Streetwear"] } });
    expect(edits.values).toEqual({ department: "Women", weight_lb: 2, weight_oz: null, package_dimensions_in: "13x10x3", zipCode: "94107" });
    expect(edits.fields).toEqual({ "ebay_specifics.color": "Blue", "depop_specifics.style": ["Streetwear"] });
    expect(bulkEditsFromInputs({}, "keep", "", { tagsMode: "keep", tagsText: "", category: {}, priceChange: { mode: "percent", value: -10 } }).price_change)
      .toEqual({ mode: "percent", value: -10 });
    expect(() => bulkEditsFromInputs({ package_dimensions_in: "13 by 10" }, "keep", "")).toThrow(/Package dimensions|package dimensions/);
  });
  it("parses marketplace field values for the editor paths", () => {
    expect(marketplaceFieldValue("ebay", "color", "Blue")).toBe("Blue");
    expect(marketplaceFieldValue("ebay", "color", "__clear__")).toBeNull();
    expect(marketplaceFieldValue("depop", "style", "Streetwear, Y2K")).toEqual(["Streetwear", "Y2K"]);
    expect(marketplaceFieldValue("ebay", "price", "45")).toBe(45);
    expect(marketplaceFieldValue("ebay", "bestOffer.enabled", "true")).toBe(true);
    expect(() => marketplaceFieldValue("ebay", "price", "0")).toThrow();
  });
});

it("allows zero pounds or ounces without clearing the field", () => {
  expect(bulkEditsFromInputs({ weight_lb: "0", weight_oz: "0" }, "keep", "").values).toEqual({ weight_lb: 0, weight_oz: 0 });
});
