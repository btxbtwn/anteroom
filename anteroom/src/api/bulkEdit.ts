export const BULK_FIELDS = ["title", "description", "brand", "size", "sku", "price", "cost", "quantity", "condition", "primaryColor", "secondaryColor",
  "department", "weight_lb", "weight_oz", "package_dimensions_in", "zipCode"] as const;
export type BulkField = (typeof BULK_FIELDS)[number];
/** Fields chosen from a fixed list rather than typed. */
export const CHOICE_FIELDS: ReadonlySet<BulkField> = new Set(["condition", "primaryColor", "secondaryColor"]);
export type ListMode = "keep" | "add" | "remove" | "replace";
export interface BulkCategories {
  general?: string;
  depop?: string;
  poshmark?: string;
  mercari?: string;
  etsy?: string;
  ebay?: { id: string; path: string };
}
export interface BulkPriceChange { mode: "set" | "percent" | "amount"; value: number }
export type BulkPriceMode = BulkPriceChange["mode"];
export interface BulkEdits {
  values: Partial<Record<BulkField, string | number | null>>;
  labels_mode: ListMode;
  labels: string[];
  tags_mode?: ListMode;
  tags?: string[];
  category?: BulkCategories;
  /** A saved shipping preset's id: its package size, weight and marketplace shipping. */
  shipping_preset?: string;
  /** Put every marketplace price back on the seller's pricing rules. */
  pricing_rules?: boolean;
  price_change?: BulkPriceChange;
  /** Marketplace-specific fields, keyed by editor path. */
  fields?: Record<string, unknown>;
}
export interface BulkExtras {
  tagsMode?: ListMode;
  tagsText?: string;
  category?: BulkCategories;
  shippingPreset?: string;
  pricingRules?: boolean;
  priceChange?: BulkPriceChange;
  fields?: Record<string, unknown>;
}

function splitList(text: string): string[] {
  return [...new Set(text.split(",").map((value) => value.trim()).filter(Boolean))];
}
export interface BulkReviewToken { conversation_id: string; expected_revision_id: string; expected_basis: string; expected_result: string }
export interface BulkReviewRow extends BulkReviewToken {
  title: string;
  skip_reason: string | null;
  changes: { field: string; old: unknown; new: unknown }[];
  issues?: { field: string; message: string }[];
}
export interface BulkEditResult { applied: { conversation_id: string; revision_id: string; valid: boolean }[]; skipped: { conversation_id: string; reason: string }[] }

const NUMERIC_FIELDS = new Set<BulkField>(["price", "cost", "quantity", "weight_lb", "weight_oz"]);
const CLEARABLE_TEXT = new Set<BulkField>(["description", "brand", "sku", "secondaryColor", "department", "package_dimensions_in", "zipCode"]);

export function bulkEditsFromInputs(fields: Partial<Record<BulkField, string>>, labelsMode: ListMode, labelsText: string, extras?: BulkExtras): BulkEdits {
  const values: BulkEdits["values"] = {};
  for (const field of BULK_FIELDS) {
    if (fields[field] === undefined) continue;
    const text = fields[field]!.trim();
    if (NUMERIC_FIELDS.has(field)) {
      if (!text && (field === "cost" || field === "weight_lb" || field === "weight_oz")) { values[field] = null; continue; }
      if (!/^\d+(?:\.\d{1,2})?$/.test(text)) throw new Error(`Enter a valid ${labelForError(field)}.`);
      const number = Number(text);
      if (number > 1000000 || (field !== "cost" && (!Number.isInteger(number) || number < 1))) {
        throw new Error(`${labelForError(field)} must be a positive whole number up to 1000000.`);
      }
      values[field] = number;
    } else {
      if (!text && (field === "title" || field === "size")) throw new Error(`${field} cannot be empty.`);
      if (!text && (field === "condition" || field === "primaryColor")) throw new Error(`Choose a ${field === "condition" ? "condition" : "primary color"}.`);
      if (!text && !CLEARABLE_TEXT.has(field)) throw new Error(`Replacing ${labelForError(field)} cannot be blank.`);
      if (field === "package_dimensions_in" && text && !/^\d+(?:\.\d+)?\s*x\s*\d+(?:\.\d+)?\s*x\s*\d+(?:\.\d+)?$/i.test(text)) {
        throw new Error("Enter package dimensions in inches like 13x10x3.");
      }
      values[field] = text;
    }
  }
  const labels = splitList(labelsText);
  const tagsMode = extras?.tagsMode ?? "keep";
  const tags = splitList(extras?.tagsText ?? "");
  const category = Object.fromEntries(Object.entries(extras?.category ?? {}).filter(([, value]) => value)) as BulkCategories;
  const hasCategory = Object.keys(category).length > 0;
  const shippingPreset = extras?.shippingPreset || "";
  const pricingRules = Boolean(extras?.pricingRules);
  const priceChange = extras?.priceChange;
  const extraFields = extras?.fields && Object.keys(extras.fields).length ? extras.fields : undefined;
  if (!Object.keys(values).length && labelsMode === "keep" && tagsMode === "keep" && !hasCategory && !shippingPreset && !pricingRules
      && !priceChange && !extraFields) {
    throw new Error("Choose at least one field, label, tag, category, shipping or pricing action.");
  }
  if ((labelsMode === "add" || labelsMode === "remove") && !labels.length) throw new Error("Enter labels to add or remove.");
  if ((tagsMode === "add" || tagsMode === "remove") && !tags.length) throw new Error("Enter tags to add or remove.");
  return { values, labels_mode: labelsMode, labels,
    ...(tagsMode !== "keep" ? { tags_mode: tagsMode, tags } : {}), ...(hasCategory ? { category } : {}),
    ...(shippingPreset ? { shipping_preset: shippingPreset } : {}), ...(pricingRules ? { pricing_rules: true } : {}),
    ...(priceChange ? { price_change: priceChange } : {}), ...(extraFields ? { fields: extraFields } : {}) };
}

function labelForError(field: BulkField): string {
  return ({ weight_lb: "package weight in pounds", weight_oz: "package weight in ounces",
    package_dimensions_in: "package dimensions", zipCode: "inventory location" } as Partial<Record<BulkField, string>>)[field] || field;
}

/** Build a reviewed price change from the dialog's mode, direction and whole-number amount. */
export function bulkPriceChangeFromInputs(mode: BulkPriceMode, direction: "decrease" | "increase", amountText: string): BulkPriceChange {
  const text = amountText.trim();
  if (!/^\d+$/.test(text)) throw new Error("Enter a whole number.");
  const amount = Number(text);
  if (mode === "set") {
    if (amount < 1 || amount > 1000000) throw new Error("Enter a whole price from 1 to 1000000.");
    return { mode, value: amount };
  }
  if (mode === "percent") {
    if (amount < 1 || amount > (direction === "decrease" ? 99 : 1000)) {
      throw new Error(direction === "decrease" ? "Enter a percentage from 1 to 99." : "Enter a percentage from 1 to 1000.");
    }
    return { mode, value: direction === "decrease" ? -amount : amount };
  }
  if (amount < 1 || amount > 1000000) throw new Error("Enter a dollar amount from 1 to 1000000.");
  return { mode, value: direction === "decrease" ? -amount : amount };
}

/** Parse one marketplace field value into the JSON value the bulk edit sends. */
export function marketplaceFieldValue(marketplace: string, field: string, raw: string): unknown {
  if (raw === "__clear__") return null;
  const text = raw.trim();
  if (!text) return null;
  const leaf = field.split(".").pop() || field;
  const folded = leaf.replace(/[^a-z0-9]/gi, "").toLowerCase();
  if (raw === "__true__" || raw === "__false__") return raw === "__true__";
  if (["true", "false", "yes", "no"].includes(text.toLowerCase())
      && ["enabled", "privatelisting", "irregularpackage", "multitem", "nobrand"].includes(folded)) {
    return ["true", "yes"].includes(text.toLowerCase());
  }
  if (folded === "price" || (marketplace === "poshmark" && folded === "poshmarkprice")) {
    if (!/^\d+(?:\.\d{1,2})?$/.test(text) || Number(text) <= 0) throw new Error(`${field} must be a price greater than zero.`);
    return Number(text);
  }
  if (["lotsize", "quantity", "shippingprice", "minprice", "maxprice", "originalprice"].includes(folded)
      && /^\d+(?:\.\d{1,2})?$/.test(text)) return Number(text);
  const multi = (marketplace === "depop" && ["style", "occasion", "material", "type", "fit", "bodyfit", "attributebottomstyle"].includes(folded))
    || (marketplace === "ebay" && ["features", "accents"].includes(folded))
    || (marketplace === "etsy" && ["materials", "tags"].includes(folded));
  if (multi) return [...new Set(text.split(",").map((item) => item.trim()).filter(Boolean))];
  return text;
}
export function bulkReviewTokens(rows: BulkReviewRow[]): BulkReviewToken[] {
  return rows.filter((row) => !row.skip_reason && row.changes.length > 0).map(({ conversation_id, expected_revision_id, expected_basis, expected_result }) => ({ conversation_id, expected_revision_id, expected_basis, expected_result }));
}
