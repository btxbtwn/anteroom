import type { DelistMarketplace, MarketplaceListing } from "../api/marketplaceListings";
import type { NativeDraft, NativeErrorField } from "../api/nativeMarketplaces";
import { marketplaceName } from "./marketplaceNames";

export type ErrorMarketplace = DelistMarketplace;

export interface SettingsTarget {
  targetId: string;
  label: string;
}

const DEPOP_SHIPPING_FIELDS = new Set([
  "national_shipping",
  "national_shipping_cost",
  "shipping",
  "shipping_methods",
  "parcel_size",
  "depop_specifics.parcel_size",
]);

// Wire field names that marketplaces or older Bridge builds occasionally surface.
const WIRE_FIELD_LABELS: Record<string, string> = {
  parcel_size: "Package size",
  national_shipping: "Shipping",
  national_shipping_cost: "Shipping cost",
  shipping_methods: "Shipping",
  product_type: "Category",
  variant_set: "Size",
  variant_set_id: "Size",
  price_amount: "Price",
  picture_ids: "Photos",
  who_made: "Who made it",
  when_made: "When was it made",
  is_supply: "What is it",
  should_auto_renew: "Renewal options",
  shipping_profile_id: "Shipping profile",
  readiness_state_id: "Processing time",
  return_policy_id: "Return policy",
  taxonomy_id: "Category",
  merchant_location_key: "Inventory location",
  shippingClassIds: "Shipping label",
  shippingClassId: "Shipping label",
  categoryId: "Category",
  conditionId: "Condition",
  sizeId: "Size",
  nativeSizeId: "Size",
  brandId: "Brand",
  poshmarkPrice: "Price",
  poshmarkSku: "SKU",
  originalPrice: "Original price",
  inventoryRows: "Size",
};

const WIRE_INLINE_REPLACEMENTS: readonly [RegExp, string][] = [
  [/\bparcel_size\b/g, "package size"],
  [/\bnational_shipping_cost\b/g, "shipping cost"],
  [/\bnational_shipping\b/g, "shipping"],
  [/\bshipping_methods\b/g, "shipping"],
  [/\bproduct_type\b/g, "category"],
  [/\bvariant_set_id\b/g, "size"],
  [/\bvariant_set\b/g, "size"],
  [/\bpicture_ids\b/g, "photos"],
  [/\bphoto ids\b/gi, "photos"],
  [/\bprice_amount\b/g, "price"],
  [/\bwho_made\b/g, "Who made it"],
  [/\bwhen_made\b/g, "When was it made"],
  [/\bis_supply\b/g, "What is it"],
  [/\bshould_auto_renew\b/g, "Renewal options"],
  [/\bshipping_profile_id\b/g, "shipping profile"],
  [/\breadiness_state_id\b/g, "processing time"],
  [/\breturn_policy_id\b/g, "return policy"],
  [/\btaxonomy_id\b/g, "category"],
  [/\bmerchant_location_key\b/g, "inventory location"],
  [/\bshippingClassIds?\b/g, "shipping label"],
  [/\bcategoryId\b/g, "category"],
  [/\bconditionId\b/g, "condition"],
  [/\b(?:nativeSizeId|sizeId)\b/g, "size"],
  [/\bbrandId\b/g, "brand"],
];

export interface DepopParcelChoice {
  id: string;
  label: string;
  limit: string;
  text: string;
}

// Depop's parcel labels, native IDs and weight limits, matching
// skills/list-this/references/anteroom-dropdown-options.json. The native ID is
// not the label's slug: "medium" is Large and "under_1lb" is Medium.
const DEPOP_PARCEL_CHOICES: readonly DepopParcelChoice[] = [
  { id: "under_4oz", label: "Extra extra small", limit: "under 4 oz" },
  { id: "small", label: "Extra small", limit: "under 8 oz" },
  { id: "under_12oz", label: "Small", limit: "under 12 oz" },
  { id: "under_1lb", label: "Medium", limit: "under 1 lb" },
  { id: "medium", label: "Large", limit: "under 2 lb" },
  { id: "large", label: "Extra large", limit: "under 10 lb" },
].map((choice) => ({ ...choice, text: `${choice.label} (${choice.limit})` }));

const DEPOP_PARCEL_BY_ID = new Map(DEPOP_PARCEL_CHOICES.map((choice) => [choice.id, choice]));
const DEPOP_PARCEL_BY_LABEL = new Map(DEPOP_PARCEL_CHOICES.map((choice) => [choice.label, choice]));

/** A stored Depop package size as its choice label and weight limit, or null. */
export function depopParcelChoice(value: string | null | undefined): DepopParcelChoice | null {
  let raw = String(value || "").trim().replace(/^["“”']+|["“”']+$/g, "").trim();
  if (!raw) return null;
  const exactLabel = DEPOP_PARCEL_BY_LABEL.get(raw);
  if (exactLabel) return exactLabel;
  if (/^[a-z0-9_]+$/.test(raw)) {
    const byId = DEPOP_PARCEL_BY_ID.get(raw);
    if (byId) return byId;
  }
  const folded = raw.toLowerCase();
  const byId = DEPOP_PARCEL_BY_ID.get(folded);
  if (byId && !/^[A-Z]/.test(raw)) return byId;
  const caseLabel = DEPOP_PARCEL_CHOICES.find((choice) => choice.label.toLowerCase() === folded);
  if (caseLabel) return caseLabel;
  const limitKey = folded.replace(/[^a-z0-9]+/g, "");
  if (limitKey) {
    const byLimit = DEPOP_PARCEL_CHOICES.find(
      (choice) => choice.limit.toLowerCase().replace(/[^a-z0-9]+/g, "") === limitKey,
    );
    if (byLimit) return byLimit;
  }
  return null;
}

/**
 * Replace raw Depop parcel codes (such as under_1lb) with human labels and
 * weight limits. A value with no matching choice asks the seller to select a
 * valid one instead of guessing a replacement.
 */
export function humanizeDepopParcelMessage(message: string): string {
  let text = String(message || "");
  if (!text) return text;
  text = text.replace(/\(it does not offer\s+([^)]+)\)/gi, (_match, raw: string) => {
    const choice = depopParcelChoice(raw);
    return choice ? `(it does not offer ${choice.text})` : "; choose a valid package size";
  });
  text = text.replace(
    /does not offer\s+["“]?([^"”.,;)]+)["”]?\s+as a (?:parcel|package) size/gi,
    (_match, raw: string) => {
      const choice = depopParcelChoice(raw);
      return choice
        ? `does not offer ${choice.text} as a package size`
        : "does not offer a valid package size; choose one Depop offers";
    },
  );
  text = text.replace(/["“](under_[a-z0-9]+|evri_[a-z0-9_]+)["”]/gi, (_match, raw: string) => {
    const choice = depopParcelChoice(raw);
    return choice ? `“${choice.text}”` : "a valid package size";
  });
  text = text.replace(/\b(under_[a-z0-9]+|evri_[a-z0-9_]+)\b/gi, (_match, raw: string) => {
    const choice = depopParcelChoice(raw);
    return choice ? choice.text : "the saved package size";
  });
  return text.replace(/\.\s*\./g, ".").replace(/\s+;/g, ";").replace(/;\s*;/g, ";").replace(/\s+/g, " ").trim();
}

/** Format one field-specific error for the seller's form label. */
export function humanizeMarketplaceFieldMessage(
  marketplace: ErrorMarketplace,
  field: string,
  message: string,
): string {
  if (marketplace !== "depop") return message;
  return normalizeErrorFieldKey(marketplace, field) === "depop_specifics.parcelSize"
    ? humanizeDepopParcelMessage(message)
    : message;
}

// Keys that only appear in full product/draft JSON payloads, never small error envelopes.
const PRODUCT_DUMP_KEYS = [
  "active_status",
  "pictures",
  "variants_all",
  "shipping_method",
  "brand_id",
  "user_id",
  "seller",
  "geo_position_lat",
];

function stripTechnicalNoise(text: string): string {
  let clean = text.trim();
  clean = clean.replace(/\s*\(HTTP\s+\d{3}[^)]*\)/gi, "");
  clean = clean.replace(/\s*Error code:\s*[0-9,\s]+(?:unknown)?\.?/gi, "");
  clean = clean.replace(/\s*Error code:\s*unknown\.?/gi, "");
  clean = clean.replace(/^\d{4,6}:\s*(?:A user error has occurred\.\s*)?/i, "");
  clean = clean.replace(/\b(?:token|session|cookie|authorization|secret|password)\s*[=:]\s*\[(?:redacted|hidden)\]/gi, "");
  for (const [pattern, replacement] of WIRE_INLINE_REPLACEMENTS) {
    clean = clean.replace(pattern, replacement);
  }
  return clean.replace(/\s+/g, " ").replace(/\s+([.,!?;:])/g, "$1").trim();
}

function ensureSentence(text: string): string {
  const trimmed = text.trim();
  if (!trimmed) return "";
  const capitalized = /^[a-z]/.test(trimmed) && !/^eBay\b/.test(trimmed)
    ? trimmed[0].toUpperCase() + trimmed.slice(1)
    : trimmed;
  return /[.!?]$/.test(capitalized) ? capitalized : `${capitalized}.`;
}

function normalizeComparison(text: string): string {
  return text
    .toLowerCase()
    .replace(/^(?:ebay|etsy|poshmark|mercari|depop)\s+said:\s*/i, "")
    .replace(/[^a-z0-9]+/g, " ")
    .trim();
}

function containsNormalized(haystackNorm: string, needleNorm: string): boolean {
  if (!haystackNorm || !needleNorm) return false;
  return ` ${haystackNorm} `.includes(` ${needleNorm} `);
}

function isBareEcho(value: string, valueNorm: string): boolean {
  return Boolean(valueNorm) && valueNorm.split(" ").length <= 3 && !/[.!?]$/.test(value.trim());
}

function cleanErrorClause(clause: string): string {
  let clean = clause.trim();
  clean = clean.replace(/^\d{4,6}:\s*/g, "");
  clean = clean.replace(/^A user error has occurred\.\s*/i, "");
  clean = clean.replace(/^Item specific\s+/i, "");
  return stripTechnicalNoise(clean);
}

function deduplicateSentences(text: string): string {
  const sentences = text.split(/(?<=[.!?])\s+/).map((sentence) => sentence.trim()).filter(Boolean);
  if (sentences.length <= 1) return text;
  const kept: string[] = [];
  const seen = new Set<string>();
  for (const sentence of sentences) {
    const norm = normalizeComparison(sentence);
    if (!norm || seen.has(norm)) continue;
    seen.add(norm);
    kept.push(sentence);
  }
  return kept.join(" ");
}

function unwrapMarketplaceSegment(segment: string): string[] {
  let body = segment.trim();
  body = body.replace(/\s*\(HTTP\s+\d{3}[^)]*\)/gi, "").trim();
  body = body.replace(/^\d{4,6}:\s*/g, "");
  body = body.replace(/^A user error has occurred\.\s*/i, "");
  const paramMatch = body.match(/^(.*?)\s*\((\d+=.+)\)\s*$/);
  if (!paramMatch) {
    const cleaned = cleanErrorClause(body);
    return cleaned ? [cleaned] : [];
  }
  const parts: string[] = [];
  const rawBase = paramMatch[1].trim();
  const baseNorm = normalizeComparison(rawBase);
  const cleanedBase = cleanErrorClause(rawBase);
  if (cleanedBase) parts.push(cleanedBase);

  const keptParamNorms: string[] = [];
  for (const entry of paramMatch[2].split(/;\s*(?=(?:\d+|[A-Za-z_][A-Za-z0-9_]*)=)/)) {
    const trimmed = entry.trim();
    const isPositional = /^\d+=/.test(trimmed);
    const rawValue = isPositional ? trimmed.replace(/^\d+=/, "").trim() : trimmed;
    const rawNorm = normalizeComparison(rawValue);
    if (!rawNorm) continue;
    if (isPositional) {
      if (baseNorm && containsNormalized(baseNorm, rawNorm)) continue;
      if (keptParamNorms.some((prev) => prev === rawNorm)) continue;
      if (isBareEcho(rawValue, rawNorm) && keptParamNorms.some((prev) => containsNormalized(prev, rawNorm))) continue;
      keptParamNorms.push(rawNorm);
    }
    const cleaned = cleanErrorClause(rawValue);
    if (cleaned) parts.push(cleaned);
  }
  return parts;
}

function deduplicateClauses(clauses: readonly string[]): string {
  const kept: { text: string; norm: string }[] = [];
  for (const raw of clauses) {
    const cleaned = deduplicateSentences(raw).trim();
    if (!cleaned) continue;
    const norm = normalizeComparison(cleaned);
    if (!norm) continue;
    if (kept.some((entry) => entry.norm === norm || entry.norm.startsWith(`${norm} `))) continue;
    const next = { text: ensureSentence(cleaned), norm };
    const supersededIndex = kept.findIndex((entry) => norm.startsWith(`${entry.norm} `));
    if (supersededIndex >= 0) {
      const remaining = kept.filter((entry) => !norm.startsWith(`${entry.norm} `));
      remaining.splice(Math.min(supersededIndex, remaining.length), 0, next);
      kept.length = 0;
      kept.push(...remaining);
      continue;
    }
    kept.push(next);
  }
  return kept.map((entry) => entry.text).join(" ");
}

function looksLikeJsonPayload(text: string): boolean {
  const trimmed = text.trim();
  return (trimmed.startsWith("{") && trimmed.endsWith("}"))
    || (trimmed.startsWith("[") && trimmed.endsWith("]"))
    || /"active_status"\s*:|"variants_all"\s*:|"pictures"\s*:\s*\[/.test(trimmed);
}

function extractMessageFromJson(raw: string): string | null {
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return null;
    const obj = parsed as Record<string, unknown>;
    // Never extract description/fields from a full product or draft object dump.
    if (PRODUCT_DUMP_KEYS.some((key) => key in obj)) return null;
    for (const key of ["userMessage", "longMessage", "message", "detail", "error_description", "error"]) {
      const val = obj[key];
      if (typeof val === "string" && val.trim()) return val.trim();
    }
    if (Array.isArray(obj.errors)) {
      const first = obj.errors[0];
      if (typeof first === "string" && first.trim()) return first.trim();
      if (first && typeof first === "object") {
        const entry = first as Record<string, unknown>;
        const msg = entry.longMessage ?? entry.message ?? entry.detail;
        if (typeof msg === "string" && msg.trim()) return msg.trim();
      }
    }
  } catch {
    return null;
  }
  return null;
}

function formatMoneyAmount(value: string): string | null {
  const num = Number(value);
  if (!Number.isFinite(num) || num <= 0) return null;
  return Number.isInteger(num) ? `$${num}` : `$${num.toFixed(2)}`;
}

/** Human-readable label for a field path or wire name, used on Edit buttons and messages. */
export function marketplaceFieldLabel(field: string): string {
  if (field === "settings.ebay.merchant_location_key") return "Inventory location";
  if (field === "settings.ebay.policies") return "eBay policies";
  if (field === "settings.etsy.defaults") return "Etsy defaults";
  if (field === "settings.connections") return "Connections";
  if (field === "depop_specifics.parcelSize") return "Package size";
  if (field === "depop_specifics.size") return "Garment size";
  if (field === "poshmark_specifics.smartSell.minimumPrice") return "Lowest Price";
  if (field === "poshmark_specifics.inventoryRows" || field === "mercari_specifics.nativeSizeId") return "Size";
  if (field === "poshmark_specifics.poshmarkPrice" || field.endsWith(".price") || field === "price") return "Price";
  if (field === "poshmark_specifics.poshmarkSku" || field === "depop_specifics.sku" || field === "sku") return "SKU";
  if (field === "photos" || field.startsWith("marketplace_photos.")) return "Photos";
  if (field.startsWith("direct_category_ids.") || field.startsWith("marketplace_category_ids.")) return "Category";
  if (field === "weight_oz" || field === "weight_lb" || field === "mercari_specifics.package.pounds") return "Package weight";
  if (field.endsWith(".videoId")) return "Video";
  const last = field.split(".").pop() || field;
  if (WIRE_FIELD_LABELS[last]) return WIRE_FIELD_LABELS[last];
  return last.replace(/_/g, " ").replace(/([a-z])([A-Z])/g, "$1 $2").replace(/^./, (c) => c.toUpperCase());
}

interface MarketplaceErrorContext {
  error_code?: string | null;
  error_fields?: readonly NativeErrorField[] | null;
}

function normalizeErrorFieldKey(marketplace: ErrorMarketplace, field: string): string {
  return marketplace === "depop" && DEPOP_SHIPPING_FIELDS.has(field)
    ? "depop_specifics.parcelSize"
    : field;
}

function marketplaceFieldHint(field: string, marketplace: ErrorMarketplace): string {
  const name = marketplaceName(marketplace);
  if (field === "price" || field === "poshmark_specifics.poshmarkPrice" || field.endsWith(".price")) {
    return `Check or adjust the ${name} price.`;
  }
  if (field === "photos" || field.startsWith("marketplace_photos.")) {
    return "Check the listing photos.";
  }
  if (field.startsWith("direct_category_ids.") || field.startsWith("marketplace_category_ids.")) {
    return `Check the ${name} category.`;
  }
  if (field === "sku" || field === "depop_specifics.sku" || field === "poshmark_specifics.poshmarkSku") {
    return `Choose a different SKU for ${name}.`;
  }
  return `Check the ${name} ${marketplaceFieldLabel(field).toLowerCase()}.`;
}

function structuredMarketplaceError(marketplace: ErrorMarketplace, context?: MarketplaceErrorContext): string | null {
  const code = context?.error_code?.trim();
  if (!code) return null;
  const name = marketplaceName(marketplace);
  if (code === "missing_fields" && context?.error_fields?.length) {
    const labels = [...new Set(
      context.error_fields.map((item) => marketplaceFieldLabel(normalizeErrorFieldKey(marketplace, item.field))),
    )];
    if (labels.length) return `${name} needs ${labels.join(", ")}.`;
  }
  if (code === "signed_out") return `Sign in to ${name} in Chrome, then try again.`;
  if (code === "challenge") return `${name} asked for a quick browser check. Open ${name} in Chrome, complete it, then try again.`;
  if (code === "rate_limited") return `${name} is busy right now. Wait a moment, then try again.`;
  if (code === "chrome_unavailable") return "Chrome is disconnected. Open Chrome with Anteroom Bridge connected, then try again.";
  if (code === "network") return `${name} is having trouble right now. Try again in a moment.`;
  if (code === "schema_drift") return `${name} didn't keep some of this listing's details. Check the listing and try again.`;
  return null;
}

/** Turn any primary marketplace error string into regular, seller-facing English. */
export function humanizeMarketplaceError(
  text: string | null | undefined,
  marketplace: ErrorMarketplace,
  context?: MarketplaceErrorContext,
): string | null {
  const raw = text?.trim();
  if (!raw || (context?.error_code && raw.toLowerCase() === context.error_code.toLowerCase())) {
    return structuredMarketplaceError(marketplace, context);
  }
  const name = marketplaceName(marketplace);
  if (looksLikeJsonPayload(raw)) {
    const extracted = extractMessageFromJson(raw);
    return extracted ? humanizeMarketplaceError(extracted, marketplace) : `${name} didn't accept this listing.`;
  }
  if (/^.+? refused the request \(HTTP 404\)\.?$/i.test(raw)) {
    return `${name} couldn't find this listing or draft.`;
  }
  if (/^.+? refused the request \(HTTP \d{3}\)\.?$/i.test(raw)) {
    return `${name} didn't accept this listing.`;
  }
  if (/^.+? had a problem answering \(HTTP \d{3}\)\.?$/i.test(raw)) {
    return `${name} is having trouble right now. Try again in a moment.`;
  }
  if (/^eBay returned HTTP 400\b/i.test(raw)) {
    return "eBay didn't accept some of this listing's details.";
  }
  if (/^eBay returned HTTP 403\b/i.test(raw)) {
    return "eBay denied access. Check your eBay connection in Settings → Connections.";
  }
  if (/^eBay returned HTTP 404\b/i.test(raw)) {
    return "eBay couldn't find this listing. It may have ended or been removed on eBay.";
  }
  if (/^eBay returned HTTP 409\b/i.test(raw)) {
    return "eBay didn't confirm the request. Check eBay before trying again.";
  }
  if (/^eBay returned HTTP 5\d\d\b/i.test(raw)) {
    return "eBay is having trouble right now. Try again in a few minutes.";
  }
  const mercariStatus = raw.match(/^This Mercari listing is not on sale \(([^)]+)\)\. It was not deleted\.?$/i);
  if (mercariStatus) {
    const token = mercariStatus[1].toUpperCase();
    if (token.includes("SOLD")) return "This Mercari listing has already sold, so it wasn't deleted.";
    if (token.includes("TRADING") || token.includes("ORDER")) return "This Mercari listing has a pending order, so it wasn't deleted.";
    if (token.includes("INACTIVE") || token.includes("DEACTIVATE")) return "This Mercari listing is inactive, so it wasn't deleted.";
    return "This Mercari listing isn't active right now, so it wasn't deleted.";
  }
  const clean = stripTechnicalNoise(raw).replace(/\s*\((?:ITEM_STATUS_)?[A-Z0-9_]{3,}\)/g, "");
  const sentence = clean ? ensureSentence(clean) : `${name} didn't accept this listing.`;
  return marketplace === "depop" ? humanizeDepopParcelMessage(sentence) : sentence;
}

/**
 * Turn a marketplace's raw `marketplace_message` into a concise, plain-English
 * detail sentence, or return null when it is only JSON, diagnostic metadata,
 * bare HTTP codes, GraphQL internals, or already covered by `primaryError`.
 */
export function humanizeMarketplaceDetail(
  raw: string | null | undefined,
  marketplace: ErrorMarketplace,
  primaryError?: string | null,
): string | null {
  const text = raw?.trim();
  if (!text) return null;
  const name = marketplaceName(marketplace);

  // 1. Depop read-back digest (often followed by raw JSON product dump).
  if (/^read back:/i.test(text)) {
    const readMatch = text.match(/read back:\s*([^|]+)/i);
    const wantedMatch = text.match(/wanted:\s*([^|]+)/i);
    if (readMatch && wantedMatch) {
      const readPrice = readMatch[1].match(/\bprice=([0-9.]+)/)?.[1];
      const wantedPrice = wantedMatch[1].match(/\bprice=([0-9.]+)/)?.[1];
      if (readPrice && wantedPrice && readPrice !== wantedPrice) {
        const shown = formatMoneyAmount(readPrice);
        const expected = formatMoneyAmount(wantedPrice);
        if (shown && expected) return `${name} still shows ${shown} instead of ${expected}.`;
      }
    }
    return null;
  }

  // 2. Pure raw JSON payload (such as Depop's full product JSON stored on live updates).
  if (looksLikeJsonPayload(text)) {
    const extracted = extractMessageFromJson(text);
    return extracted ? humanizeMarketplaceDetail(extracted, marketplace, primaryError) : null;
  }

  // 3. Depop publish-status & read-back diagnostics.
  if (/^publish status:\s*HTTP \d+/i.test(text)) {
    if (/draft:\s*still in drafts/i.test(text) && !/still has this draft/i.test(primaryError || "")) {
      return `The draft is still saved on ${name}.`;
    }
    return null;
  }
  if (/^(?:read-back keys:|write reply:|sent:|counts:|valid picture ids:|fields:)/i.test(text)) {
    return null;
  }

  // 4. Strip trailing diagnostic pipe segments ("| sent: ..." or "| { ... }").
  const segments = text
    .split(/\s*\|\s*/)
    .map((part) => part.trim())
    .filter((part) => (
      part
      && !/^(?:sent:|write reply:|read-back keys:|counts:|valid picture ids:)/i.test(part)
      && !looksLikeJsonPayload(part)
      && !/^HTTP \d{3}\b/i.test(part)
      && !/^Request failed with status code \d+/i.test(part)
    ));
  if (!segments.length) return null;

  let candidate = segments.join(" ");

  // 5. Drop pure technical / GraphQL / status-only / auth noise.
  if (/^(?:HTTP \d{3}\b|Request failed with status code \d+|Unable to contact API\.?$|Too many requests\.?$|Unauthorized\.?$|Unauthenticated\.?$|Invalid access token\.?$|Mercari returned no data\.?$)/i.test(candidate)) {
    return null;
  }
  if (/Field "[^"]+" is not defined by type "[^"]+"|PersistedQueryNotFound|GRAPHQL_VALIDATION_FAILED|Unknown field/i.test(candidate)) {
    return null;
  }

  // 6. Translate known structured wire messages into plain English.
  if (/could not find draft/i.test(candidate)) {
    candidate = `The saved draft on ${name} was deleted. Press List again to start a fresh draft.`;
  } else if (/^missing_fields:\s*(.+)$/i.test(candidate)) {
    const listed = candidate.replace(/^missing_fields:\s*/i, "").split(/\s*,\s*/).filter(Boolean);
    const labels = [...new Set(listed.map((key) => marketplaceFieldLabel(key)))];
    candidate = labels.length ? `${name} needs ${labels.join(", ")}.` : "";
  } else if (/Invalid value \([^)]*\) for enum\(([^)]+)\)/i.test(candidate)) {
    const enumText = candidate.match(/enum\(([^)]+)\)/i)?.[1] || "";
    if (/i_did|someone_else|collective/.test(enumText)) {
      candidate = "Choose who made this item under Who made it.";
    } else if (/made_to_order|\d{4}_\d{4}/.test(enumText)) {
      candidate = "Choose when this item was made under When was it made.";
    } else {
      candidate = "";
    }
  } else if (/variant_set:\s*does not match product_type/i.test(candidate)) {
    candidate = "The selected size doesn't match this category.";
  } else if (/SKU is invalid:\s*SKU must be unique/i.test(candidate)) {
    candidate = `Another ${name} listing already uses this SKU.`;
  } else if (/^status\s+trading$/i.test(candidate)) {
    candidate = "This listing has a pending order.";
  } else if (/^status\s+(?:sold_out|sold)$/i.test(candidate)) {
    candidate = "This listing has already sold.";
  } else if (/^status\s+\S+$/i.test(candidate)) {
    return null;
  } else {
    // Unwrap eBay parameter formatting (e.g. "25002: A user error has occurred. (0=...; 1=...; 2=...)")
    // and collapse repeated clauses or sentences across segments.
    candidate = deduplicateClauses(segments.flatMap(unwrapMarketplaceSegment));
  }

  candidate = candidate.replace(/\s+/g, " ").trim();
  if (!candidate) return null;

  // Never repeat what the primary error already says.
  const primaryNorm = normalizeComparison(primaryError || "");
  const candidateNorm = normalizeComparison(candidate);
  if (!candidateNorm) return null;
  if (primaryNorm && (primaryNorm === candidateNorm || primaryNorm.includes(candidateNorm) || candidateNorm.includes(primaryNorm))) {
    return null;
  }
  // Avoid redundant missing-field restatements like "Depop needs shipping." + "Depop needs Shipping."
  if (primaryNorm.includes("needs shipping") && candidateNorm.includes("shipping")) return null;
  if (primaryNorm.includes("who made") && candidateNorm.includes("who made")) return null;
  if (primaryNorm.includes("when this item was made") && candidateNorm.includes("when this item was made")) return null;
  if (primaryNorm.includes("package size") && candidateNorm.includes("package size") && candidateNorm.length < 40) return null;
  if (primaryNorm.includes("same sku") || (primaryNorm.includes("already has") && primaryNorm.includes("sku") && candidateNorm.includes("sku"))) {
    return null;
  }

  const sentence = ensureSentence(candidate);
  return marketplace === "depop" ? humanizeDepopParcelMessage(sentence) : sentence;
}

/** True when the error means the marketplace deleted the saved draft so a fresh List will replace it. */
export function isDeletedDraftError(draft: NativeDraft | undefined): boolean {
  if (!draft) return false;
  return /could not find draft/i.test(`${draft.error || ""} ${draft.marketplace_message || ""}`);
}

/** True when Depop rejected because the seller has no ship-from address in their Depop account. */
export function isDepopAccountAddressError(marketplace: ErrorMarketplace, draft: NativeDraft | undefined): boolean {
  if (marketplace !== "depop" || !draft?.error) return false;
  return /ship-from address|shipping address in Depop/i.test(draft.error);
}

/** Settings destination for a settings field key, or null for an editable listing field. */
export function settingsTargetForField(field: string, marketplace: ErrorMarketplace): SettingsTarget | null {
  if (field === "settings.ebay.merchant_location_key") {
    return { targetId: "ebay-inventory-location", label: "Edit Inventory location" };
  }
  if (field === "settings.ebay.policies") {
    return { targetId: "direct-ebay", label: "Open eBay settings" };
  }
  if (
    field === "settings.etsy.defaults"
    || field === "etsy_specifics.shipping_profile_id"
    || field === "etsy_specifics.readiness_state_id"
    || field === "etsy_specifics.return_policy_id"
  ) {
    return { targetId: "direct-etsy", label: "Open Etsy settings" };
  }
  if (field === "settings.connections") {
    return { targetId: marketplace === "ebay" ? "direct-ebay" : marketplace === "etsy" ? "direct-etsy" : "connections", label: "Open Connections" };
  }
  return null;
}

/** Infer Settings → Connections target when an error mentions settings, policies, profiles, or Chrome. */
export function inferSettingsTarget(
  marketplace: ErrorMarketplace,
  error: string | null | undefined,
  code: string | null | undefined,
  fields: readonly NativeErrorField[],
): SettingsTarget | null {
  for (const item of fields) {
    const target = settingsTargetForField(item.field, marketplace);
    if (target) return target;
  }
  const text = (error || "").trim();
  if (code === "chrome_unavailable" || /connect Chrome|Update Anteroom Bridge|Chrome is disconnected/i.test(text)) {
    return { targetId: "connections", label: "Open Connections" };
  }
  if (marketplace === "ebay" && /inventory location/i.test(text)) {
    return { targetId: "ebay-inventory-location", label: "Edit Inventory location" };
  }
  if (marketplace === "ebay" && /shipping,\s*payment,\s*and\s*return\s*policies|business polic/i.test(text)) {
    return { targetId: "direct-ebay", label: "Open eBay settings" };
  }
  if (marketplace === "etsy" && /shipping profile|processing time|return policy/i.test(text)) {
    return { targetId: "direct-etsy", label: "Open Etsy settings" };
  }
  if (/Settings\s*→\s*Connections/i.test(text) && code !== "signed_out") {
    const targetId = marketplace === "ebay" ? "direct-ebay" : marketplace === "etsy" ? "direct-etsy" : "connections";
    return { targetId, label: "Open Connections" };
  }
  return null;
}

function skuFieldFor(marketplace: ErrorMarketplace): string {
  if (marketplace === "depop") return "depop_specifics.sku";
  if (marketplace === "poshmark") return "poshmark_specifics.poshmarkSku";
  return "sku";
}

function sizeFieldFor(marketplace: ErrorMarketplace): string {
  if (marketplace === "depop") return "depop_specifics.size";
  if (marketplace === "mercari") return "mercari_specifics.nativeSizeId";
  if (marketplace === "poshmark") return "poshmark_specifics.inventoryRows";
  return "size";
}

function priceFieldFor(marketplace: ErrorMarketplace): string {
  if (marketplace === "poshmark") return "poshmark_specifics.poshmarkPrice";
  return "price";
}

function titleFieldFor(marketplace: ErrorMarketplace): string {
  return `${marketplace}_specifics.title`;
}

function descriptionFieldFor(marketplace: ErrorMarketplace): string {
  return `${marketplace}_specifics.description`;
}

/**
 * Editable listing fields for a refusal or failed update: uses `draft.error_fields`
 * first (normalizing legacy Depop shipping aliases), and infers unambiguous fields
 * from persisted error messages that predate structured `error_fields`.
 */
export function recoveryFields(marketplace: ErrorMarketplace, draft: NativeDraft): NativeErrorField[] {
  const rawFields = (draft.error_fields ?? []).map((item) => {
    const field = normalizeErrorFieldKey(marketplace, item.field);
    const message = humanizeMarketplaceFieldMessage(
      marketplace,
      field,
      item.message?.trim() || marketplaceFieldHint(field, marketplace),
    );
    return { ...item, field, message };
  });
  const explicit = rawFields.filter((item, index) => (
    marketplace !== "depop"
    || item.field !== "depop_specifics.parcelSize"
    || rawFields.findIndex((other) => other.field === item.field) === index
  ));
  if (explicit.length) return explicit;
  if (isDepopAccountAddressError(marketplace, draft) || isDeletedDraftError(draft)) return [];
  if (draft.error_code && ["signed_out", "challenge", "rate_limited", "network", "uncertain"].includes(draft.error_code)) {
    return [];
  }

  const combined = `${draft.error || ""} ${draft.marketplace_message || ""}`;
  const inferred: NativeErrorField[] = [];
  const add = (field: string, message: string) => {
    if (!inferred.some((item) => item.field === field)) inferred.push({ field, message });
  };

  // eBay item specific named in error text, e.g. "Item specific Color is missing."
  if (marketplace === "ebay") {
    const aspect = combined.match(/Item specific ([A-Za-z0-9 /&-]{2,40}) is missing/i)?.[1]?.trim();
    if (aspect) add(`ebay_specifics.category_specifics.${aspect}`, `eBay needs ${aspect}.`);
  }

  // Depop / marketplace read-back mismatches: "Depop did not keep the updated price" or "... listing's price, category"
  const keptParts = (draft.error || "").match(/did not keep (?:the updated |this listing's )([^.]+)/i)?.[1];
  if (keptParts) {
    if (/\bprice\b/i.test(keptParts)) add(priceFieldFor(marketplace), "Review the price.");
    if (/\bcategory\b/i.test(keptParts)) add(`direct_category_ids.${marketplace}`, "Review the category.");
    if (/\bsize\b/i.test(keptParts)) add(sizeFieldFor(marketplace), "Review the size.");
    if (/\bdescription\b/i.test(keptParts)) add(descriptionFieldFor(marketplace), "Review the description.");
    if (/\bphotos?\b/i.test(keptParts)) add("photos", "Review the photos.");
    if (/\btitle\b/i.test(keptParts)) add(titleFieldFor(marketplace), "Review the title.");
    if (/\bpackage size\b|\bshipping\b/i.test(keptParts) && marketplace === "depop") {
      add("depop_specifics.parcelSize", "Review the package size.");
    }
  }

  if (inferred.length) return inferred;

  // Common single-field refusals without structured error_fields (older DB rows / Bridge versions).
  if (/\bSKU\b/.test(draft.error || "") || /SKU must be unique/i.test(combined)) {
    add(skuFieldFor(marketplace), "Change the SKU for this listing.");
  }
  if (/lowest price|minimum price|smart sell/i.test(combined) && marketplace === "poshmark") {
    add("poshmark_specifics.smartSell.minimumPrice", "Adjust Lowest Price.");
  } else if (/\bprice\b/i.test(draft.error || "") || /\bprice is too (?:low|high)\b/i.test(combined)) {
    add(priceFieldFor(marketplace), "Adjust the price.");
  }
  if (marketplace === "depop" && /\b(?:parcel_size|package size|national_shipping)\b/i.test(combined)) {
    add("depop_specifics.parcelSize", "Choose a package size.");
  }
  if (/\bcategory\b|\btaxonomy_id\b/i.test(draft.error || "")) {
    add(`direct_category_ids.${marketplace}`, "Choose a category.");
  }
  if (/\bsize\b/i.test(draft.error || "") && !/package size/i.test(draft.error || "")) {
    add(sizeFieldFor(marketplace), "Choose a size.");
  }
  if (/\bphotos?\b|\bimages?\b/i.test(draft.error || "")) {
    add("photos", "Check the listing photos.");
  }
  if (/\bvideo\b/i.test(draft.error || "")) {
    add(`${marketplace}_specifics.videoId`, "Check the listing video.");
  }
  if (/\btitle\b/i.test(draft.error || "") && !/drafts titled/i.test(draft.error || "")) {
    add(titleFieldFor(marketplace), "Edit the title.");
  }
  if (/\bdescription\b/i.test(draft.error || "")) {
    add(descriptionFieldFor(marketplace), "Edit the description.");
  }
  if (/\bbrand\b/i.test(draft.error || "")) {
    add(`${marketplace}_specifics.brand`, "Choose a brand.");
  }
  return inferred;
}

/** Whether a failed delist has a direct fix action beyond retrying or marking not listed. */
export function delistErrorKind(live: MarketplaceListing | undefined): "reconnect" | "challenge" | "connections" | "retry" | null {
  if (!live || live.state !== "failed") return null;
  if (live.verification === "reconnect" || live.error_code === "signed_out") return "reconnect";
  if (live.error_code === "challenge") return "challenge";
  if (live.verification === "waiting_for_chrome" || live.error_code === "chrome_unavailable") return "connections";
  return "retry";
}
