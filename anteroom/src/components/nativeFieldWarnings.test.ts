import { describe, expect, it } from "vitest";
import { gapsByField, rowForField } from "./nativeFieldWarnings";

const poshmarkRows = [
  { key: "poshmark_specifics.title" },
  { key: "poshmark_specifics.description" },
  { key: "poshmark_specifics.colors" },
  { key: "poshmark_specifics.inventoryRows" },
  { key: "poshmark_specifics.poshmarkPrice" },
  { key: "direct_category_ids.poshmark" },
];

const mercariRows = [
  { key: "mercari_specifics.title" },
  { key: "mercari_specifics.description" },
  { key: "mercari_specifics.brand" },
  { key: "mercari_specifics.condition" },
  { key: "mercari_specifics.nativeSizeId" },
  { key: "mercari_specifics.shippingClassId" },
  { key: "mercari_specifics.package.pounds" },
  { key: "price" },
  { key: "direct_category_ids.mercari" },
];

describe("direct List gaps on the form", () => {
  it("keeps an obsolete Depop field separate from its current native attribute", () => {
    const rows = [{ key: "depop_specifics.attributes.occasion" }];
    const message = "This field is not provided by the selected marketplace form.";
    expect(rowForField("depop", "depop_specifics.occasion", rows)).toBe("");
    expect([...gapsByField("depop", [{ field: "depop_specifics.occasion", message, blocking: true }], rows)]).toEqual([]);
    expect(rowForField("depop", "depop_specifics.attributes.occasion", rows)).toBe(rows[0].key);
    expect(rowForField("depop", "occasion", rows)).toBe(rows[0].key);
  });

  it("still maps eBay's encoded aspect paths onto its native aspect rows", () => {
    expect(rowForField("ebay", "ebay_specifics.category_specifics.Size", [{ key: "ebay_specifics.Size" }]))
      .toBe("ebay_specifics.Size");
  });
  it("maps Depop's variants and legacy parcel fields onto their native rows", () => {
    const rows = [{ key: "depop_specifics.size" }, { key: "depop_specifics.parcelSize" }];
    expect(rowForField("depop", "variants", rows)).toBe("depop_specifics.size");
    expect(rowForField("depop", "variant_set", rows)).toBe("depop_specifics.size");
    expect(rowForField("depop", "depop_specifics.parcel_size", rows)).toBe("depop_specifics.parcelSize");
    expect(rowForField("depop", "shipping", rows)).toBe("depop_specifics.parcelSize");
    expect(rowForField("depop", "national_shipping_cost", rows)).toBe("depop_specifics.parcelSize");
  });
  it("keeps category warnings off the marketplace photo row", () => {
    const rows = [{ key: "marketplace_photos.mercari" }, { key: "direct_category_ids.mercari" }];
    const gap = { field: "direct_category_ids.mercari", message: "Reload the form.", blocking: true };
    expect([...gapsByField("mercari", [gap], rows)]).toEqual([["direct_category_ids.mercari", [gap.message]]]);
    expect([...gapsByField("mercari", [gap], [rows[0]])]).toEqual([]);
    expect(rowForField("mercari", "photos", rows)).toBe("marketplace_photos.mercari");
  });
  it.each(["ebay", "etsy", "poshmark", "mercari", "depop"])(
    "%s displays field and photo messages without command metadata",
    (marketplace) => {
      const field = `${marketplace}_specifics.title`;
      const photos = `marketplace_photos.${marketplace}`;
      const gaps = [
        { field, message: "Enter a title.", blocking: true,
          fix: { field, command: "anteroom conversations fields --conv-id CONV --path title --value TITLE" } },
        { field: photos, message: "Choose photos.", blocking: false,
          fix: { field: photos, command: `anteroom conversations fields --conv-id CONV --path ${photos} --value []` } },
      ];
      expect([...gapsByField(marketplace, gaps, [{ key: field }, { key: photos }])]).toEqual([
        [field, ["Enter a title."]],
        [photos, ["Choose photos."]],
      ]);
    },
  );

  it("puts Poshmark's color answer under its Color row", () => {
    const found = gapsByField("poshmark", [{
      field: "primaryColor",
      message: "Poshmark does not list Navy, so that color is left off.",
      blocking: false,
    }], poshmarkRows);
    expect([...found]).toEqual([[
      "poshmark_specifics.colors",
      ["Poshmark does not list Navy, so that color is left off."],
    ]]);
  });

  it("finds the row a marketplace names its own way", () => {
    const found = gapsByField("poshmark", [
      { field: "title", message: "Poshmark titles are at most 80 characters.", blocking: true },
      { field: "price", message: "Enter a whole-dollar price for Poshmark.", blocking: true },
      { field: "direct_category_ids.poshmark", message: "Poshmark needs a category from its own list.", blocking: true },
    ], poshmarkRows);
    expect(found.get("poshmark_specifics.title")).toEqual(["Poshmark titles are at most 80 characters."]);
    expect(found.get("poshmark_specifics.poshmarkPrice")).toEqual(["Enter a whole-dollar price for Poshmark."]);
    expect(found.get("direct_category_ids.poshmark")).toEqual(["Poshmark needs a category from its own list."]);
  });

  it("finds the row behind Mercari's own field names", () => {
    expect(rowForField("mercari", "sizeId", mercariRows)).toBe("mercari_specifics.nativeSizeId");
    expect(rowForField("mercari", "name", mercariRows)).toBe("mercari_specifics.title");
    expect(rowForField("mercari", "categoryId", mercariRows)).toBe("direct_category_ids.mercari");
    expect(rowForField("mercari", "conditionId", mercariRows)).toBe("mercari_specifics.condition");
    expect(rowForField("mercari", "brandId", mercariRows)).toBe("mercari_specifics.brand");
    expect(rowForField("mercari", "weight", mercariRows)).toBe("mercari_specifics.package.pounds");
    // Mercari's photos answer is about its photo area, whether or not the form lists that row.
    expect(rowForField("mercari", "photos", mercariRows)).toBe("");
  });

  it("puts a marketplace's photos answer on its own photo area, not beside List", () => {
    const message = "You can add up to 8 photos. Depop shows the first 7, so leave one off or drag the ones you want first.";
    const rows = [{ key: "marketplace_photos.depop" }, { key: "depop_specifics.brand" }];
    const found = [...gapsByField("depop", [{ field: "photos", message, blocking: false }], rows)];
    expect(found).toEqual([["marketplace_photos.depop", [message]]]);
  });

  it("opens the row an Edit button is for, including the ones Poshmark names its own way", () => {
    expect(rowForField("poshmark", "primaryColor", poshmarkRows)).toBe("poshmark_specifics.colors");
    expect(rowForField("poshmark", "size", poshmarkRows)).toBe("poshmark_specifics.inventoryRows");
    expect(rowForField("poshmark", "price", poshmarkRows)).toBe("poshmark_specifics.poshmarkPrice");
    expect(rowForField("poshmark", "poshmark_specifics.sellerNotes", poshmarkRows)).toBe("");
  });

  it("puts eBay's condition answer on the row that offers it", () => {
    // The leaf's condition aspect is stored apart from the row; the seller reads it on "Item condition".
    const rows = [{ key: "ebay_specifics.condition" }, { key: "ebay_specifics.conditionDescription" }];
    const message = "Pre-Owned - Good could not be matched to one of eBay's conditions, so this listing would send none. Pick the condition above.";
    expect([...gapsByField("ebay", [{ field: "ebay_specifics.category_specifics.condition", message, blocking: false }], rows)])
      .toEqual([["ebay_specifics.condition", [message]]]);
  });

  it("keeps a listing-wide answer off the form, and repeats no message on one field", () => {
    const found = gapsByField("poshmark", [
      { field: "listing", message: "Something about the whole listing.", blocking: true },
      { field: "primaryColor", message: "Poshmark does not list Navy, so that color is left off.", blocking: false },
      { field: "secondaryColor", message: "Poshmark does not list Navy, so that color is left off.", blocking: false },
    ], poshmarkRows);
    expect(found.has("listing")).toBe(false);
    expect(found.get("poshmark_specifics.colors")).toHaveLength(1);
  });
});
