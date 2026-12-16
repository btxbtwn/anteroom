import { describe, expect, it } from "vitest";
import {
  depopParcelChoice,
  delistErrorKind,
  humanizeDepopParcelMessage,
  humanizeMarketplaceDetail,
  humanizeMarketplaceError,
  humanizeMarketplaceFieldMessage,
  inferSettingsTarget,
  isDeletedDraftError,
  marketplaceFieldLabel,
  recoveryFields,
} from "./marketplaceErrors";

describe("marketplaceErrors", () => {
  it("hides raw Depop product JSON dumps like listing 9d769297dc01 and infers Edit Price", () => {
    const rawProductJson = JSON.stringify({
      active_status: "active",
      attributes: { condition: "used_good", colour: ["grey"], product_type: "jumpers" },
      brand_id: 655,
      id: 971837666,
      pictures: [{ id: 5049885141 }],
      seller: { id: 439456208, username: "betwixtandbetweenco" },
      shipping_method: { shipping_id: "USPS", parcel_size: "medium" },
      variants_all: [{ id: 19, quantity: 1, variant: "XL" }],
    });
    const primary = "Depop did not keep the updated price. Check the live listing.";
    expect(humanizeMarketplaceError(primary, "depop")).toBe(primary);
    expect(humanizeMarketplaceDetail(rawProductJson, "depop", primary)).toBeNull();
    expect(recoveryFields("depop", { state: "published", error: primary, error_code: "schema_drift", marketplace_message: rawProductJson }))
      .toEqual([{ field: "price", message: "Review the price." }]);
  });

  it("turns Depop read-back price mismatches into a plain-English comparison without raw JSON", () => {
    const raw = 'read back: price=12 product_type=jumpers variant_set=4 sizes=19 | wanted: price=10 product_type=jumpers variant_set=4 sizes=19 | {"active_status":"active"}';
    expect(humanizeMarketplaceDetail(raw, "depop", "Depop did not keep this listing's price. Check the live listing."))
      .toBe("Depop still shows $12 instead of $10.");
  });

  it("strips HTTP status codes, eBay numeric error codes, and raw wire enums into regular English", () => {
    expect(humanizeMarketplaceError("Depop refused the request (HTTP 400).", "depop"))
      .toBe("Depop didn't accept this listing.");
    expect(humanizeMarketplaceError("Mercari had a problem answering (HTTP 502).", "mercari"))
      .toBe("Mercari is having trouble right now. Try again in a moment.");
    expect(humanizeMarketplaceError("eBay rejected the listing request. Invalid category. Error code: 25002.", "ebay"))
      .toBe("eBay rejected the listing request. Invalid category.");
    expect(humanizeMarketplaceError("This Mercari listing is not on sale (ITEM_STATUS_TRADING). It was not deleted.", "mercari"))
      .toBe("This Mercari listing has a pending order, so it wasn't deleted.");

    expect(humanizeMarketplaceDetail("25002: A user error has occurred. (0=Item specific Color is missing.)", "ebay",
      "eBay didn't accept some of this listing's details.")).toBe("Color is missing.");
    expect(humanizeMarketplaceDetail("HTTP 503 Service Unavailable", "ebay", "eBay is having trouble right now.")).toBeNull();
    expect(humanizeMarketplaceDetail('Field "x" is not defined by type "Y"', "mercari",
      "Mercari changed its listing form.")).toBeNull();
    expect(humanizeMarketplaceDetail("Invalid value () for enum(i_did, someone_else, collective)", "etsy",
      "Etsy needs to know who made this item. Choose it under Who made it?")).toBeNull();
    expect(humanizeMarketplaceDetail("Invalid value () for enum(i_did, someone_else, collective)", "etsy",
      "Etsy didn't accept some of this listing's details.")).toBe("Choose who made this item under Who made it.");
    expect(humanizeMarketplaceDetail("missing_fields: national_shipping", "depop", "Depop needs shipping.")).toBeNull();
    expect(humanizeMarketplaceDetail("missing_fields: brand, parcel_size", "depop", "Depop didn't accept this listing."))
      .toBe("Depop needs Brand, Package size.");
    expect(humanizeMarketplaceDetail("Item is in a transaction. token=[redacted]", "mercari", "Mercari didn't delete it."))
      .toBe("Item is in a transaction.");
    expect(humanizeMarketplaceDetail("Your minimum price is too low", "poshmark", "Poshmark won't turn on Smart Sell at this Lowest Price."))
      .toBe("Your minimum price is too low.");
  });

  it("deduplicates repeated eBay messages and strips redundant parameter indices", () => {
    const storedUpc = '25002: A user error has occurred. UPC has an invalid value of "76705295115". Enter a valid value and try again, or you can leave the UPC field blank. (0=UPC has an invalid value of 76705295115. Enter a valid value and try again, or you can leave the UPC field blank.; 1=UPC has an invalid value of 76705295115. Enter a valid value and try again, or you can leave the UPC field blank.; 2=UPC)';
    expect(humanizeMarketplaceDetail(storedUpc, "ebay", "eBay did not accept some of this listing's details."))
      .toBe('UPC has an invalid value of "76705295115". Enter a valid value and try again, or you can leave the UPC field blank.');

    // Repeated sentences even without a parameter block (e.g. message + longMessage differing by quotes).
    const repeatedSentences = '25002: A user error has occurred. UPC has an invalid value of "76705295115". Enter a valid value and try again, or you can leave the UPC field blank. UPC has an invalid value of 76705295115. Enter a valid value and try again, or you can leave the UPC field blank.';
    expect(humanizeMarketplaceDetail(repeatedSentences, "ebay", "eBay did not accept some of this listing's details."))
      .toBe('UPC has an invalid value of "76705295115". Enter a valid value and try again, or you can leave the UPC field blank.');

    // Multiple distinct positional parameters drop indices without dropping distinct reasons.
    expect(humanizeMarketplaceDetail(
      "25002: A user error has occurred. (0=Item specific Color is missing.; 1=Item specific Color is missing.; 2=Color; 3=Item specific Size is missing.)",
      "ebay",
      "eBay did not accept some of this listing's details.",
    )).toBe("Color is missing. Size is missing.");

    // Pipe-separated duplicate eBay errors appear once, and distinct ones strip every leading error code.
    expect(humanizeMarketplaceDetail(
      "25002: A user error has occurred. Color is missing. | 25002: A user error has occurred. Color is missing.",
      "ebay",
      "eBay did not accept some of this listing's details.",
    )).toBe("Color is missing.");
    expect(humanizeMarketplaceDetail(
      "25002: A user error has occurred. Color is missing. | 25002: A user error has occurred. Size is missing.",
      "ebay",
      "eBay did not accept some of this listing's details.",
    )).toBe("Color is missing. Size is missing.");

    // A richer follow-up clause replaces a shorter duplicate instead of showing both.
    expect(humanizeMarketplaceDetail(
      "25002: A user error has occurred. Invalid UPC. (0=Invalid UPC: 76705295115.)",
      "ebay",
      "eBay did not accept some of this listing's details.",
    )).toBe("Invalid UPC: 76705295115.");

    // Suffix-overlapping distinct errors are never collapsed into one in either order.
    expect(humanizeMarketplaceDetail(
      "25002: A user error has occurred. (0=Item specific Color is missing.; 1=Item specific Exterior Color is missing.)",
      "ebay",
      "eBay did not accept some of this listing's details.",
    )).toBe("Color is missing. Exterior Color is missing.");
    expect(humanizeMarketplaceDetail(
      "25002: A user error has occurred. (0=Item specific Exterior Color is missing.; 1=Item specific Color is missing.)",
      "ebay",
      "eBay did not accept some of this listing's details.",
    )).toBe("Exterior Color is missing. Color is missing.");
    expect(humanizeMarketplaceDetail(
      "Price is invalid. | Shipping price is invalid.",
      "ebay",
      "eBay did not accept some of this listing's details.",
    )).toBe("Price is invalid. Shipping price is invalid.");
    expect(humanizeMarketplaceDetail(
      "The SKU is invalid. | Price must be positive. | Invalid price.",
      "ebay",
      "eBay did not accept some of this listing's details.",
    )).toBe("The SKU is invalid. Price must be positive. Invalid price.");

    // Trailing HTTP status noise is stripped before unwrapping positional parameters.
    expect(humanizeMarketplaceDetail(
      "25002: A user error has occurred. (0=Item specific Color is missing.) (HTTP 400)",
      "ebay",
      "eBay did not accept some of this listing's details.",
    )).toBe("Color is missing.");

    // Non-parameter parentheticals are preserved.
    expect(humanizeMarketplaceDetail(
      "You can make an offer again in 47 hours. (once every 3 days)",
      "mercari",
      "Mercari did not send the offer.",
    )).toBe("You can make an offer again in 47 hours. (once every 3 days).");
  });

  it("identifies deleted drafts, settings targets, field labels, and delist error kinds", () => {
    expect(isDeletedDraftError({ state: "draft", error: "Depop refused the request (HTTP 404).", marketplace_message: "Could not find draft with id: [hidden]" })).toBe(true);
    expect(inferSettingsTarget("etsy", "Etsy needs a shipping profile. Choose one in Settings → Connections.", "missing_fields", []))
      .toEqual({ targetId: "direct-etsy", label: "Open Etsy settings" });
    expect(inferSettingsTarget("ebay", "eBay has not given Anteroom access to your shipping, payment, and return policies.", "rejected", []))
      .toEqual({ targetId: "direct-ebay", label: "Open eBay settings" });
    expect(inferSettingsTarget("depop", "Open Chrome and connect Anteroom Bridge first.", "chrome_unavailable", []))
      .toEqual({ targetId: "connections", label: "Open Connections" });
    expect(marketplaceFieldLabel("depop_specifics.parcelSize")).toBe("Package size");
    expect(marketplaceFieldLabel("depop_specifics.size")).toBe("Garment size");
    expect(marketplaceFieldLabel("poshmark_specifics.smartSell.minimumPrice")).toBe("Lowest Price");
    expect(delistErrorKind({ state: "failed", error_code: "signed_out", url: null, listing_id: "1", source: "anteroom", sold_here: false })).toBe("reconnect");
    expect(delistErrorKind({ state: "failed", error_code: "chrome_unavailable", url: null, listing_id: "1", source: "anteroom", sold_here: false })).toBe("connections");
    expect(delistErrorKind({ state: "failed", error_code: "rejected", url: null, listing_id: "1", source: "anteroom", sold_here: false })).toBe("retry");
  });

  it("renders web-owned error copy from structured error_code and error_fields without Bridge prose", () => {
    expect(humanizeMarketplaceError("", "depop", {
      error_code: "missing_fields",
      error_fields: [
        { field: "depop_specifics.parcelSize", message: "" },
        { field: "depop_specifics.size", message: "" },
      ],
    })).toBe("Depop needs Package size, Garment size.");

    expect(humanizeMarketplaceError("missing_fields", "poshmark", {
      error_code: "missing_fields",
      error_fields: [{ field: "direct_category_ids.poshmark", message: "" }],
    })).toBe("Poshmark needs Category.");

    expect(humanizeMarketplaceError("", "mercari", { error_code: "signed_out" }))
      .toBe("Sign in to Mercari in Chrome, then try again.");
    expect(humanizeMarketplaceError("", "depop", { error_code: "challenge" }))
      .toBe("Depop asked for a quick browser check. Open Depop in Chrome, complete it, then try again.");
    expect(humanizeMarketplaceError("", "poshmark", { error_code: "rate_limited" }))
      .toBe("Poshmark is busy right now. Wait a moment, then try again.");
    expect(humanizeMarketplaceError("", "depop", { error_code: "chrome_unavailable" }))
      .toBe("Chrome is disconnected. Open Chrome with Anteroom Bridge connected, then try again.");

    // Specific server/Bridge prose still wins when present.
    expect(humanizeMarketplaceError("Reconnect Etsy.", "etsy", { error_code: "signed_out" }))
      .toBe("Reconnect Etsy.");

    // recoveryFields supplies web-owned field hints when the Bridge omits prose.
    expect(recoveryFields("depop", {
      state: "published",
      error: "Depop did not keep this listing's category, price. Check the live listing.",
      error_code: "schema_drift",
      error_fields: [
        { field: "direct_category_ids.depop", message: "" },
        { field: "price", message: "" },
      ],
    })).toEqual([
      { field: "direct_category_ids.depop", message: "Check the Depop category." },
      { field: "price", message: "Check or adjust the Depop price." },
    ]);
  });

  it("formats Depop package size errors with choice labels and weight limits instead of raw codes", () => {
    expect(depopParcelChoice("under_1lb")).toMatchObject({ label: "Medium", limit: "under 1 lb" });
    expect(depopParcelChoice("medium")).toMatchObject({ label: "Large", limit: "under 2 lb" });
    expect(depopParcelChoice("Spaceship")).toBeNull();
    const refusal = humanizeDepopParcelMessage("Depop needs a package size it offers for this item (it does not offer under_1lb).");
    expect(refusal).not.toContain("under_1lb");
    expect(refusal).toContain("Medium (under 1 lb)");
    expect(humanizeDepopParcelMessage('Depop does not offer "under_1lb" as a parcel size.'))
      .toBe("Depop does not offer Medium (under 1 lb) as a package size.");
    const unmatched = humanizeDepopParcelMessage("Depop needs a package size it offers for this item (it does not offer spaceship).");
    expect(unmatched).not.toContain("spaceship");
    expect(unmatched).toContain("choose a valid package size");
    expect(humanizeMarketplaceFieldMessage("depop", "depop_specifics.parcelSize", "Depop needs shipping (it does not offer under_1lb)."))
      .toContain("Medium (under 1 lb)");
    expect(humanizeMarketplaceFieldMessage("depop", "depop_specifics.size", "Choose a size."))
      .toBe("Choose a size.");
    const fields = recoveryFields("depop", {
      state: "not_saved", error: "Depop needs a package size.", error_code: "missing_fields",
      error_fields: [{ field: "depop_specifics.parcelSize", message: "Depop needs a package size it offers for this item (it does not offer under_1lb)" }],
    });
    expect(fields[0]?.message).toContain("Medium (under 1 lb)");
    expect(fields[0]?.message).not.toContain("under_1lb");
  });
});
