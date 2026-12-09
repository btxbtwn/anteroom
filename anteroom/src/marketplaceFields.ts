import editorFields from "../../skills/list-this/references/listing-editor-fields.json";

export const ETSY_CATEGORY_OPTIONALS: { key: string; label: string }[] = editorFields.etsy_optionals;

/** Depop's Size Grouping is for petite, plus, tall and maternity sizing only. */
export function depopSizeGroupingApplies(listing: Record<string, unknown> | undefined): boolean {
  const depop = listing?.depop_specifics;
  const grouping = depop && typeof depop === "object" ? String((depop as Record<string, unknown>).sizeGrouping || "").trim() : "";
  if (grouping && !/^(?:does not apply|n\/?a|none)$/i.test(grouping)) return true;
  return /petite|plus|tall|maternity/i.test(String(listing?.sizeType || ""));
}
