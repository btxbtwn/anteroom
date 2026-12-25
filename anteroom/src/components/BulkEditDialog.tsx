import { DuplicateSkuWarning } from "./DuplicateSkuWarning";
import { useRef, useState } from "react";
import { bulkEditChanges } from "./bulkEditReview";
import { changeValue, fieldLabel } from "./listingChanges";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { BULK_MARKETPLACE_LIMIT, type LiveUpdateHandoff } from "../bulkMarketplace";
import {
  BULK_FIELDS,
  CHOICE_FIELDS,
  bulkEditsFromInputs,
  bulkPriceChangeFromInputs,
  bulkReviewTokens,
  isMultiValueField,
  marketplaceFieldValue,
  type BulkCategories,
  type BulkEdits,
  type BulkField,
  type BulkPriceMode,
  type BulkReviewRow,
  type ListMode,
} from "../api/bulkEdit";
import { EbayCategorySelect, TreeCategorySelect } from "./ListingFormControls";
import { PriceDialog } from "./PriceDropParts";
import { PageError, PageNote } from "./WorkspacePage";
import { Button } from "./ui/button";
import { Checkbox } from "./ui/checkbox";
import { Input } from "./ui/input";
import { Textarea } from "./ui/textarea";
import { Select, SelectItem, SelectPopup, SelectTrigger, SelectValue } from "./ui/select";
import { Radio, RadioGroup } from "./ui/radio-group";
import { useWorkspaceRuntime } from "../app/runtime";
import { marketplaceName } from "./marketplaceNames";

const LABELS: Record<BulkField, string> = {
  title: "Title", description: "Description", brand: "Brand", size: "Size", sku: "SKU", price: "Price",
  cost: "Cost", quantity: "Quantity", condition: "Condition", primaryColor: "Primary color",
  secondaryColor: "Secondary color", department: "Department", weight_lb: "Package weight (lb)",
  weight_oz: "Package weight (oz)", package_dimensions_in: "Package dimensions", zipCode: "Inventory location",
};
const NO_COLOR = "__none__";
const NO_VALUE = "__clear__";
const OTHER_FIELD = "__other__";
type CategoryScope = "general" | "ebay" | "etsy" | "poshmark" | "mercari" | "depop";
const CATEGORY_SCOPES: { scope: CategoryScope; label: string; note: string }[] = [
  { scope: "general", label: "Shared category", note: "The category every marketplace starts from." },
  { scope: "ebay", label: "eBay category", note: "eBay’s own category, from eBay’s category search. Its item specifics reload when you open each item." },
  { scope: "etsy", label: "Etsy category", note: "Etsy’s own category. Its category properties reload when you open each item." },
  { scope: "poshmark", label: "Poshmark category", note: "Poshmark’s own category. A Poshmark size picked for the old category is cleared." },
  { scope: "mercari", label: "Mercari category", note: "Mercari’s own category. A Mercari size picked for the old category is cleared." },
  { scope: "depop", label: "Depop category", note: "Depop’s own category. A Depop size picked for the old category is cleared." },
];

const MARKETPLACES = ["ebay", "etsy", "poshmark", "mercari", "depop"] as const;
type MarketplaceFieldMarket = (typeof MARKETPLACES)[number];
const MARKET_SUGGESTIONS: Record<MarketplaceFieldMarket, string[]> = {
  ebay: ["color", "department", "size", "sizeType", "material", "brand", "condition", "features", "accents", "style", "type", "pattern"],
  etsy: ["whoMade", "whatIsIt", "whenMade", "materials", "tags", "clothingStyle", "sleeveLength", "neckline", "occasion", "holiday"],
  poshmark: ["brand", "condition", "primaryColor", "secondaryColor", "size", "categoryPath", "originalPrice"],
  mercari: ["brand", "condition", "size", "shippingLabel", "deliveryMethod", "payer"],
  depop: ["brand", "condition", "size", "source", "age", "style", "material", "occasion", "color", "parcelSize", "shippingMethod"],
};

function fieldKey(field: string): string {
  return field.toLowerCase().replace(/[^a-z0-9]/g, "");
}

export type BulkEditMode = "fields" | "price" | "shipping";

function ListModeSelect({ label, value, onChange, disabled }: { label: string; value: ListMode; onChange: (value: ListMode) => void; disabled: boolean }) {
  const noun = label.toLowerCase();
  return <Select value={value} onValueChange={(next) => { if (next) onChange(next as ListMode); }} disabled={disabled}>
    <SelectTrigger aria-label={`${label} action`}><SelectValue /></SelectTrigger>
    <SelectPopup><SelectItem value="keep">Keep {noun}</SelectItem><SelectItem value="add">Add {noun}</SelectItem><SelectItem value="remove">Remove {noun}</SelectItem><SelectItem value="replace">Replace all {noun}</SelectItem></SelectPopup>
  </Select>;
}

interface FieldRow {
  id: number;
  marketplace: MarketplaceFieldMarket;
  field: string;
  value: string;
}

export function BulkEditDialog({ conversationIds, onClose, initialMode = "fields", resolveLiveUpdate, onUpdateLive }: {
  conversationIds: string[];
  onClose: () => void;
  initialMode?: BulkEditMode;
  resolveLiveUpdate?: (appliedIds: readonly string[]) => LiveUpdateHandoff;
  onUpdateLive?: (ids: string[]) => void;
}) {
  const { features } = useWorkspaceRuntime();
  const client = useQueryClient();
  const mode = initialMode;
  const [fields, setFields] = useState<Partial<Record<BulkField, string>>>({});
  const [labelsMode, setLabelsMode] = useState<ListMode>("keep");
  const [labels, setLabels] = useState("");
  const [tagsMode, setTagsMode] = useState<ListMode>("keep");
  const [tags, setTags] = useState("");
  const { data: presetData } = useQuery({ queryKey: ["settings-shipping-presets"], queryFn: api.settings.shippingPresets });
  const { data: rulesData } = useQuery({ queryKey: ["settings-pricing-rules"], queryFn: api.settings.pricingRules });
  const presets = presetData?.presets || [];
  const [categories, setCategories] = useState<Partial<Record<CategoryScope, { id: string; path: string } | null>>>({});
  const { data: dropdowns } = useQuery({ queryKey: ["catalog-dropdown-options"], queryFn: api.catalog.dropdownOptions, staleTime: Infinity });
  const [priceMode, setPriceMode] = useState<BulkPriceMode>("set");
  const [priceDirection, setPriceDirection] = useState<"decrease" | "increase">("decrease");
  const [priceAmount, setPriceAmount] = useState("");
  const [extraFields, setExtraFields] = useState<FieldRow[]>([]);
  const nextRow = useRef(1);
  const choices = (field: BulkField): string[] => {
    const vendoo = dropdowns?.forms?.vendoo || {};
    return field === "condition" ? vendoo.condition || [] : vendoo.primaryColor || [];
  };
  const [error, setError] = useState<string | null>(null);
  const [review, setReview] = useState<{ edits: BulkEdits; rows: BulkReviewRow[] } | null>(null);
  const [skips, setSkips] = useState<Set<string>>(new Set());
  const [shippingPreset, setShippingPreset] = useState("");
  const [pricingRules, setPricingRules] = useState(false);
  const preview = useMutation({ mutationFn: (edits: BulkEdits) => api.bulkEdit.preview(conversationIds, edits), retry: false,
    onSuccess: (result, edits) => { setReview({ edits, rows: result.rows }); setSkips(new Set()); } });
  const apply = useMutation({ mutationFn: () => api.bulkEdit.apply(review!.edits, bulkReviewTokens(review!.rows.filter((row) => !skips.has(row.conversation_id)))), retry: false,
    onSuccess: (result) => {
      for (const key of ["conversations", "analytics", "sales-ledger", "size-audit"]) void client.invalidateQueries({ queryKey: [key] });
      for (const row of result.applied) {
        for (const key of ["listing", "revisions", "price-drop-preview", "marketplace-listings"]) void client.invalidateQueries({ queryKey: [key, row.conversation_id] });
      }
    } });
  const busy = preview.isPending || apply.isPending;
  const tokens = review ? bulkReviewTokens(review.rows.filter((row) => !skips.has(row.conversation_id))) : [];
  const marketFieldNames = (marketplace: MarketplaceFieldMarket): string[] => {
    const known = Object.keys(dropdowns?.forms?.[marketplace] || {});
    const names = [...new Set([...known, ...(MARKET_SUGGESTIONS[marketplace] || [])])];
    return names.sort((left, right) => left.localeCompare(right));
  };
  const fieldOptions = (row: FieldRow): string[] | undefined => {
    const bucket = dropdowns?.forms?.[row.marketplace] || {};
    const key = Object.keys(bucket).find((name) => fieldKey(name) === fieldKey(row.field));
    return key ? bucket[key] : undefined;
  };
  const addFieldRow = () => setExtraFields((previous) => [...previous, { id: nextRow.current++, marketplace: "ebay", field: "color", value: "" }]);
  const removeFieldRow = (id: number) => setExtraFields((previous) => previous.filter((row) => row.id !== id));
  const editFieldRow = (id: number, patch: Partial<FieldRow>) =>
    setExtraFields((previous) => previous.map((row) => row.id === id ? { ...row, ...patch } : row));
  const collectFields = (): Record<string, unknown> => {
    const out: Record<string, unknown> = {};
    for (const row of extraFields) {
      const name = row.field.trim();
      if (!name) {
        if (row.value.trim()) throw new Error(`Choose a field for the ${marketplaceName(row.marketplace)} value.`);
        continue;
      }
      out[`${row.marketplace}_specifics.${name}`] = marketplaceFieldValue(row.marketplace, name, row.value);
    }
    return out;
  };
  const submitReview = () => {
    setError(null);
    try {
      if (mode === "price") {
        const priceChange = bulkPriceChangeFromInputs(priceMode, priceDirection, priceAmount);
        preview.mutate(bulkEditsFromInputs({}, "keep", "", { priceChange }));
        return;
      }
      if (mode === "shipping") {
        if (!shippingPreset) throw new Error("Choose a shipping preset.");
        preview.mutate(bulkEditsFromInputs({}, "keep", "", { shippingPreset }));
        return;
      }
      const unpicked = Object.entries(categories).find(([, value]) => value === null);
      if (unpicked) throw new Error(`Pick the ${CATEGORY_SCOPES.find((entry) => entry.scope === unpicked[0])!.label.toLowerCase()} from the search, or uncheck it.`);
      const category: BulkCategories = {};
      for (const scope of ["general", "poshmark", "mercari", "etsy", "depop"] as const) {
        const picked = categories[scope];
        if (picked) category[scope] = picked.id;
      }
      if (categories.ebay) category.ebay = categories.ebay;
      preview.mutate(bulkEditsFromInputs(fields, labelsMode, labels, {
        tagsMode, tagsText: tags, category, shippingPreset, pricingRules,
        ...(extraFields.length ? { fields: collectFields() } : {}),
      }));
    } catch (error) { setError((error as Error).message); }
  };
  const fieldControl = (field: BulkField) => {
    const value = fields[field] ?? "";
    const set = (next: string) => setFields({ ...fields, [field]: next });
    if (CHOICE_FIELDS.has(field)) {
      const blank = field === "secondaryColor";
      return <Select value={value || (blank ? NO_COLOR : "")} onValueChange={(next) => { if (next) set(next === NO_COLOR ? "" : next as string); }} disabled={busy}>
        <SelectTrigger aria-label={LABELS[field]}><SelectValue placeholder={`Choose ${LABELS[field].toLowerCase()}`} /></SelectTrigger>
        <SelectPopup>{blank ? <SelectItem value={NO_COLOR}>No secondary color</SelectItem> : null}{choices(field).map((option) => <SelectItem key={option} value={option}>{option}</SelectItem>)}</SelectPopup>
      </Select>;
    }
    if (field === "description") return <Textarea aria-label={LABELS[field]} value={value} disabled={busy} onChange={(event) => set(event.target.value)} />;
    const numeric = ["price", "cost", "quantity", "weight_lb", "weight_oz"].includes(field);
    return <Input aria-label={LABELS[field]} inputMode={numeric ? "decimal" : "text"} value={value} disabled={busy}
      placeholder={field === "package_dimensions_in" ? "13x10x3" : field === "zipCode" ? "94107" : undefined}
      onChange={(event) => set(event.target.value)} />;
  };
  const countLabel = `${conversationIds.length} ${conversationIds.length === 1 ? "listing" : "listings"}`;
  const title = apply.data ? "Bulk edit results" : review ? "Review bulk edits"
    : mode === "price" ? `Change price for ${countLabel}`
    : mode === "shipping" ? `Apply a shipping preset to ${countLabel}`
    : `Edit ${countLabel}`;
  const description = mode === "price"
    ? "Change each selected item’s own price, or set them all to the same price. Review each new price before saving. Saving changes Anteroom only."
    : mode === "shipping"
      ? "Set each selected item’s package size, weight and the preset’s marketplace shipping choices. Review before saving. Saving changes Anteroom only."
      : "Save changes in Anteroom. Publishing, updating live listings and delisting require separate marketplace actions. Each saved edit has a revision you can restore.";
  const reviewList = (
    <ul className="space-y-4">{review?.rows.map((row) => <li key={row.conversation_id} className="min-w-0 space-y-2 rounded-lg border p-3">
      <label className="flex items-center gap-2 font-medium"><Checkbox disabled={Boolean(row.skip_reason) || busy} checked={!row.skip_reason && !skips.has(row.conversation_id)} onCheckedChange={(checked) => setSkips((previous) => { const next = new Set(previous); if (checked) next.delete(row.conversation_id); else next.add(row.conversation_id); return next; })} />{row.title}</label>
      {row.skip_reason ? <p className="text-muted-foreground">{row.skip_reason}</p> : bulkEditChanges(row).map((change) => <div key={change.field} className="break-words text-xs"><p className="font-medium">{fieldLabel(change.field)}</p><pre className="whitespace-pre-wrap break-words font-sans">{changeValue(change.before, change.field)} → {changeValue(change.after, change.field)}</pre></div>)}
      {(row.issues || []).filter((issue) => issue.message !== row.skip_reason).map((issue) => <p key={`${issue.field}-${issue.message}`} className="break-words text-destructive-foreground text-xs">{issue.message}</p>)}
    </li>)}</ul>
  );
  const fieldForm = (
    <>
      <PageNote>Check only the fields to replace on every selected item. Unchecked fields stay as they are. Blank description, brand, SKU, department, package dimensions or inventory location clears that field; blank cost or weight means unknown. {features.has("catalog_categories") ? "Categories must be picked from the search. " : null}Size and price changes include the editor’s dependent fields in the review.</PageNote>
      {BULK_FIELDS.map((field) => <div key={field} className="space-y-1"><label className="flex items-center gap-2"><Checkbox checked={fields[field] !== undefined} disabled={busy} onCheckedChange={(checked) => setFields((previous) => { const next = { ...previous }; if (checked) next[field] = ""; else delete next[field]; return next; })} />Replace {LABELS[field]}</label>
        {fields[field] !== undefined ? fieldControl(field) : null}
        {field === "sku" && !busy && <DuplicateSkuWarning sku={fields.sku} currentId={conversationIds.length === 1 ? conversationIds[0] : undefined}
          onClear={() => setFields({ ...fields, sku: "" })} />}
      </div>)}
      {(features.has("catalog_categories") ? CATEGORY_SCOPES : []).map(({ scope, label, note }) => <div key={scope} className="space-y-1">
        <label className="flex items-center gap-2"><Checkbox checked={scope in categories} disabled={busy} onCheckedChange={(checked) => setCategories((previous) => { const next = { ...previous }; if (checked) next[scope] = null; else delete next[scope]; return next; })} />Replace {label}</label>
        {scope in categories ? <>
          {scope === "ebay"
            ? <EbayCategorySelect id="bulk-category-ebay" value={categories.ebay?.path || ""} onChange={(id, path) => setCategories((previous) => ({ ...previous, ebay: id ? { id, path } : null }))} />
            : <TreeCategorySelect id={`bulk-category-${scope}`} marketplace={scope} name={scope === "general" ? "shared" : marketplaceName(scope)} disabled={busy}
              value={categories[scope]?.path || ""} onChange={(id, path) => setCategories((previous) => ({ ...previous, [scope]: { id, path } }))} />}
          <PageNote>{note}</PageNote>
        </> : null}
      </div>)}
      <div className="space-y-2">
        <p className="font-medium">Marketplace fields</p>
        <PageNote>Set or clear an item specific or a marketplace-only field on each selected listing. Choose a field the listing editor offers for that marketplace, or enter any other field name it uses.</PageNote>
        {extraFields.map((row) => {
          const expected = `Field ${row.id}`;
          const choicesForField = marketFieldNames(row.marketplace);
          const selected = choicesForField.includes(row.field) ? row.field : OTHER_FIELD;
          const options = fieldOptions(row);
          const multi = isMultiValueField(row.marketplace, fieldKey(row.field));
          return <div key={row.id} className="space-y-2 rounded-lg border p-3">
            <div className="grid gap-2 sm:grid-cols-2">
              <Select value={row.marketplace} onValueChange={(next) => { if (next) editFieldRow(row.id, { marketplace: next as MarketplaceFieldMarket, field: marketFieldNames(next as MarketplaceFieldMarket)[0] || "", value: "" }); }} disabled={busy}>
                <SelectTrigger aria-label={`${expected} marketplace`}><SelectValue /></SelectTrigger>
                <SelectPopup>{MARKETPLACES.map((market) => <SelectItem key={market} value={market}>{marketplaceName(market)}</SelectItem>)}</SelectPopup>
              </Select>
              <Select value={selected} onValueChange={(next) => { if (next) editFieldRow(row.id, { field: next === OTHER_FIELD ? "" : next, value: "" }); }} disabled={busy}>
                <SelectTrigger aria-label={`${expected} name`}><SelectValue /></SelectTrigger>
                <SelectPopup>{choicesForField.map((name) => <SelectItem key={name} value={name}>{name}</SelectItem>)}<SelectItem value={OTHER_FIELD}>Other field…</SelectItem></SelectPopup>
              </Select>
            </div>
            {selected === OTHER_FIELD ? <Input aria-label={`${expected} custom name`} placeholder="Field name, such as Material" value={row.field} disabled={busy}
              onChange={(event) => editFieldRow(row.id, { field: event.target.value })} /> : null}
            {options?.length && !multi ? <Select value={row.value} onValueChange={(next) => { if (next) editFieldRow(row.id, { value: next }); }} disabled={busy}>
              <SelectTrigger aria-label={`${expected} value`}><SelectValue placeholder="Choose a value" /></SelectTrigger>
              <SelectPopup><SelectItem value={NO_VALUE}>Clear this field</SelectItem>{options.map((option) => <SelectItem key={option} value={option}>{option}</SelectItem>)}</SelectPopup>
            </Select> : <Input aria-label={`${expected} value`} value={row.value} disabled={busy}
              placeholder={options?.length || multi ? "Choose one or more, comma separated, or leave blank to clear" : "Value, or leave blank to clear"}
              onChange={(event) => editFieldRow(row.id, { value: event.target.value })} />}
            <Button type="button" variant="ghost" size="xs" disabled={busy} onClick={() => removeFieldRow(row.id)}>Remove field</Button>
          </div>;
        })}
        <Button type="button" variant="outline" size="xs" disabled={busy} onClick={addFieldRow}>Add marketplace field</Button>
      </div>
      {presets.length ? <div className="space-y-1">
        <label className="flex items-center gap-2"><Checkbox checked={Boolean(shippingPreset)} disabled={busy} onCheckedChange={(checked) => setShippingPreset(checked ? presets[0].id : "")} />Apply a shipping preset</label>
        {shippingPreset ? <Select value={shippingPreset} onValueChange={(next) => { if (next) setShippingPreset(next as string); }} disabled={busy}>
          <SelectTrigger aria-label="Shipping preset"><SelectValue>{presets.find((preset) => preset.id === shippingPreset)?.name}</SelectValue></SelectTrigger>
          <SelectPopup>{presets.map((preset) => <SelectItem key={preset.id} value={preset.id}>{preset.name}</SelectItem>)}</SelectPopup>
        </Select> : null}
        {shippingPreset ? <PageNote>Sets each item's package size, weight and the preset's marketplace shipping choices.</PageNote> : null}
      </div> : null}
      {rulesData?.enabled ? <div className="space-y-1">
        <label className="flex items-center gap-2"><Checkbox checked={pricingRules} disabled={busy} onCheckedChange={(checked) => setPricingRules(checked === true)} />Apply pricing rules</label>
        {pricingRules ? <PageNote>Every marketplace price goes back on your pricing rules, replacing prices typed on a marketplace. Live listings show unsent edits until you update them.</PageNote> : null}
      </div> : null}
      <div className="space-y-2"><p>Tags</p><ListModeSelect label="Tags" value={tagsMode} onChange={setTagsMode} disabled={busy} />
        {tagsMode !== "keep" ? <><Input aria-label="Tags, comma separated" value={tags} disabled={busy} onChange={(event) => setTags(event.target.value)} /><PageNote>Comma-separated search tags. Etsy keeps the first 13 it accepts.</PageNote></> : null}
      </div>
      <div className="space-y-2"><p>Labels</p><ListModeSelect label="Labels" value={labelsMode} onChange={setLabelsMode} disabled={busy} />
        {labelsMode !== "keep" ? <><Input aria-label="Labels, comma separated" value={labels} disabled={busy} onChange={(event) => setLabels(event.target.value)} /><PageNote>Comma-separated labels. Replacing with an empty list clears all labels.</PageNote></> : null}
      </div>
    </>
  );
  const priceForm = (
    <div className="space-y-4">
      <PageNote>Change each selected item’s own price, or set them all to the same price. Prices stay whole dollars; cuts round down and raises round up. Saving changes Anteroom only; use Update live marketplaces afterward to send changes to live listings.</PageNote>
      <fieldset><legend className="mb-3 font-medium">Price change</legend>
        <RadioGroup name="bulk-price-mode" className="gap-2" value={priceMode} disabled={busy} onValueChange={(value) => setPriceMode(value as BulkPriceMode)}>
          <label className="flex items-start gap-2"><Radio value="set" className="mt-0.5" /><span><span className="font-medium">Set a fixed price</span><span className="block text-muted-foreground text-xs">Every selected listing gets the same price.</span></span></label>
          <label className="flex items-start gap-2"><Radio value="percent" className="mt-0.5" /><span><span className="font-medium">Change by percentage</span><span className="block text-muted-foreground text-xs">Lower or raise each item’s own price by a percent.</span></span></label>
          <label className="flex items-start gap-2"><Radio value="amount" className="mt-0.5" /><span><span className="font-medium">Change by a dollar amount</span><span className="block text-muted-foreground text-xs">Lower or raise each item’s own price by the same amount.</span></span></label>
        </RadioGroup>
      </fieldset>
      {priceMode !== "set" ? <label className="block space-y-1 text-xs">Direction
        <Select value={priceDirection} onValueChange={(next) => { if (next) setPriceDirection(next as "decrease" | "increase"); }} disabled={busy}>
          <SelectTrigger aria-label="Price direction"><SelectValue /></SelectTrigger>
          <SelectPopup><SelectItem value="decrease">Lower each price</SelectItem><SelectItem value="increase">Raise each price</SelectItem></SelectPopup>
        </Select>
      </label> : null}
      <label className="block space-y-1 text-xs">{priceMode === "set" ? "New price" : priceMode === "percent" ? "Percent" : "Dollar amount"}
        <Input aria-label={priceMode === "set" ? "New price" : priceMode === "percent" ? "Percent" : "Dollar amount"}
          inputMode="numeric" value={priceAmount} disabled={busy}
          placeholder={priceMode === "set" ? "45" : priceMode === "percent" ? "10" : "5"}
          onChange={(event) => setPriceAmount(event.target.value.replace(/[^0-9]/g, ""))} />
      </label>
    </div>
  );
  const shippingForm = presets.length ? (
    <div className="space-y-4">
      <PageNote>Sets each selected item’s package size, weight and the preset’s marketplace shipping choices. Saving changes Anteroom only; use Update live marketplaces afterward to send changes to live listings.</PageNote>
      <div className="space-y-1">
        <p className="font-medium">Shipping preset</p>
        <Select value={shippingPreset} onValueChange={(next) => { if (next) setShippingPreset(next as string); }} disabled={busy}>
          <SelectTrigger aria-label="Shipping preset"><SelectValue placeholder="Choose a preset" /></SelectTrigger>
          <SelectPopup>{presets.map((preset) => <SelectItem key={preset.id} value={preset.id}>{preset.name}</SelectItem>)}</SelectPopup>
        </Select>
        {shippingPreset ? <PageNote>{presets.find((preset) => preset.id === shippingPreset)?.usage_condition || "Sets package size, weight and the preset’s marketplace shipping choices."}</PageNote> : null}
      </div>
    </div>
  ) : <PageNote>Add a shipping preset in Settings → Shipping first.</PageNote>;
  const liveHandoff = apply.data && resolveLiveUpdate && onUpdateLive
    ? (() => {
      const handoff = resolveLiveUpdate(apply.data.applied.map((row) => row.conversation_id));
      return handoff.ids.length > 0 ? handoff : null;
    })()
    : null;
  return <PriceDialog title={title} className="max-w-3xl" busy={busy} onClose={onClose}
    description={description}
    footer={apply.data ? (
      <LiveUpdateActions liveHandoff={liveHandoff} onClose={onClose} onUpdateLive={onUpdateLive} />
    ) : <>
      {review ? <Button variant="ghost" disabled={busy} onClick={() => { setReview(null); apply.reset(); }}>Back</Button> : null}
      <Button variant="outline" disabled={busy} onClick={onClose}>Cancel</Button>
      <Button disabled={busy || Boolean(review && !tokens.length)} onClick={review ? () => apply.mutate() : submitReview}>{busy ? "Working…" : review ? `Save ${tokens.length} ${tokens.length === 1 ? "listing" : "listings"}` : "Review changes"}</Button>
    </>}>
    {error || preview.error || apply.error ? <PageError message={error || preview.error?.message || apply.error?.message || "Could not save changes"} /> : null}
    {apply.data ? <div className="space-y-3"><PageNote>{apply.data.applied.length} saved · {apply.data.skipped.length} not changed</PageNote>
      <LiveUpdateLimit liveHandoff={liveHandoff} />
      {review?.rows.filter((row) => apply.data.applied.some((saved) => saved.conversation_id === row.conversation_id)).map((row) => <p key={row.conversation_id}>{row.title}: saved in Anteroom{apply.data.applied.find((saved) => saved.conversation_id === row.conversation_id)?.valid ? "" : " · listing needs review"}</p>)}
      {apply.data.skipped.map((row) => <p key={row.conversation_id}>{review?.rows.find((item) => item.conversation_id === row.conversation_id)?.title || row.conversation_id}: {row.reason}</p>)}
    </div> : review ? reviewList : mode === "price" ? priceForm : mode === "shipping" ? shippingForm : fieldForm}
  </PriceDialog>;
}

export function LiveUpdateActions({ liveHandoff, onClose, onUpdateLive }: {
  liveHandoff: LiveUpdateHandoff | null;
  onClose: () => void;
  onUpdateLive?: (ids: string[]) => void;
}) {
  return liveHandoff && onUpdateLive ? <>
    <Button variant="outline" onClick={onClose}>Done</Button>
    <Button onClick={() => onUpdateLive(liveHandoff.ids)}>
      {liveHandoff.truncated ? `Update first ${liveHandoff.ids.length} live listings…` : "Update live marketplaces…"}
    </Button>
  </> : <Button onClick={onClose}>Done</Button>;
}

export function LiveUpdateLimit({ liveHandoff }: { liveHandoff: LiveUpdateHandoff | null }) {
  return liveHandoff?.truncated ? <PageNote>Bulk update handles {BULK_MARKETPLACE_LIMIT} listings at a time. The remaining {liveHandoff.totalLive - liveHandoff.ids.length} live listings stay under the Unsent edits filter.</PageNote> : null;
}
