import type { PreflightGap } from "../api/nativeMarketplaces";

/**
 * A marketplace's own name for one of its rows, when it differs from the row's
 * key. Mercari answers a refusal with its form's names (``sizeId``,
 * ``categoryId``, ``name``); Poshmark checks General's colors and shows its
 * answer on its own Color row, and its Size is the inventory list. Every
 * marketplace's ``photos`` answer is about its own photo area.
 */
const ROW_ALIASES: Record<string, Record<string, string>> = Object.fromEntries(
  ["ebay", "etsy", "poshmark", "mercari", "depop"].map((marketplace) => [marketplace, {
    photos: `marketplace_photos.${marketplace}`,
    category: `direct_category_ids.${marketplace}`,
    [`marketplace_category_ids.${marketplace}`]: `direct_category_ids.${marketplace}`,
    [`${marketplace}_specifics.price`]: "price",
  }]),
) as Record<string, Record<string, string>>;

Object.assign(ROW_ALIASES.ebay, {
  "ebay_specifics.category_specifics.condition": "ebay_specifics.condition",
});
Object.assign(ROW_ALIASES.poshmark, {
  price: "poshmark_specifics.poshmarkPrice",
  "poshmark_specifics.price": "poshmark_specifics.poshmarkPrice",
  sku: "poshmark_specifics.poshmarkSku",
  primaryColor: "poshmark_specifics.colors",
  secondaryColor: "poshmark_specifics.colors",
  size: "poshmark_specifics.inventoryRows",
});
Object.assign(ROW_ALIASES.depop, {
  sku: "depop_specifics.sku",
  size: "depop_specifics.size",
  variants: "depop_specifics.size",
  variant_set: "depop_specifics.size",
  variant_set_id: "depop_specifics.size",
  parcel_size: "depop_specifics.parcelSize",
  "depop_specifics.parcel_size": "depop_specifics.parcelSize",
  national_shipping: "depop_specifics.parcelSize",
  national_shipping_cost: "depop_specifics.parcelSize",
  shipping: "depop_specifics.parcelSize",
  shipping_methods: "depop_specifics.parcelSize",
  product_type: "direct_category_ids.depop",
});
Object.assign(ROW_ALIASES.mercari, {
  name: "mercari_specifics.title",
  categoryId: "direct_category_ids.mercari",
  conditionId: "mercari_specifics.condition",
  size: "mercari_specifics.nativeSizeId",
  sizeId: "mercari_specifics.nativeSizeId",
  brandId: "mercari_specifics.brand",
  shippingClassIds: "mercari_specifics.shippingClassId",
  weight: "mercari_specifics.package.pounds",
});

/**
 * The validation messages to show under each field as well as in the summary.
 */
export function gapsByField(
  marketplace: string,
  gaps: readonly PreflightGap[],
  rows: readonly { key: string }[],
): Map<string, string[]> {
  const found = new Map<string, string[]>();
  for (const gap of gaps) {
    const message = String(gap.message || "").trim();
    if (!message) continue;
    const key = rowForField(marketplace, String(gap.field || ""), rows);
    if (!key) continue;
    const messages = found.get(key) || [];
    // A revision can repeat the same answer; the seller reads it once.
    if (!messages.includes(message)) found.set(key, [...messages, message]);
  }
  return found;
}

/**
 * Normalize marketplace field aliases (e.g. marketplace_category_ids vs direct_category_ids,
 * Depop parcel_size vs parcelSize, eBay category_specifics.* vs direct aspect key)
 * so preflight gaps and marketplace refusal fields match even before the form mounts.
 */
export function canonicalFieldKey(marketplace: string, field: string): string {
  const trimmed = field.trim();
  if (!trimmed) return "";
  const aliased = ROW_ALIASES[marketplace]?.[trimmed] ?? trimmed;
  if (marketplace === "ebay" && aliased.startsWith("ebay_specifics.category_specifics.")) {
    return `ebay_specifics.${aliased.slice("ebay_specifics.category_specifics.".length).toLowerCase()}`;
  }
  if (marketplace === "ebay" && aliased.startsWith("ebay_specifics.")) {
    return `ebay_specifics.${aliased.slice("ebay_specifics.".length).toLowerCase()}`;
  }
  return aliased;
}

/**
 * The row a marketplace's answer is about: the field's own key, the form's
 * namespaced key for it, or a row matching an unqualified marketplace name.
 * Qualified paths identify distinct fields even when their last names match.
 */
export function rowForField(marketplace: string, field: string, rows: readonly { key: string }[]): string {
  const keys = rows.map((row) => row.key);
  const named = [ROW_ALIASES[marketplace]?.[field], field, `${marketplace}_specifics.${field}`];
  const exact = named.find((key) => Boolean(key) && keys.includes(key as string));
  if (exact) return exact as string;
  // eBay's posting encoder names its aspects under category_specifics; its
  // native form names those same aspects directly. Other qualified paths
  // must not route obsolete fields onto a different current control.
  if (field.includes(".") && !(marketplace === "ebay" && field.startsWith("ebay_specifics.category_specifics."))) return "";
  const leaf = field.split(".").pop()?.toLowerCase() || "";
  if (!leaf) return "";
  return keys.find((key) => !key.startsWith("marketplace_photos.") && key.split(".").pop()?.toLowerCase() === leaf) || "";
}
