import { ListingTemplatesSettings } from "./ListingTemplatesSettings";
import { ListingQualitySettings } from "./ListingQualitySettings";

type DescriptionBuilderProps = import("react").ComponentProps<typeof import("./DescriptionBuilder").DescriptionBuilder>;
let LoadedDescriptionBuilder: import("react").ComponentType<DescriptionBuilderProps> | undefined;
let descriptionBuilderPromise: Promise<void> | undefined;

/** Load the drag-and-drop description builder ahead of an SSR render. */
export function preloadDescriptionBuilder() {
  if (!descriptionBuilderPromise) {
    descriptionBuilderPromise = import("./DescriptionBuilder").then((module) => {
      LoadedDescriptionBuilder = module.DescriptionBuilder;
    }).catch((error) => {
      descriptionBuilderPromise = undefined;
      throw error;
    });
  }
  return descriptionBuilderPromise;
}

function createLazyDescriptionBuilder() {
  return lazy(() => preloadDescriptionBuilder().then(() => ({ default: LoadedDescriptionBuilder! })));
}

function DescriptionBuilderSlot(props: DescriptionBuilderProps) {
  // A fresh lazy instance per mount retries a failed chunk load after the
  // error boundary resets instead of freezing the rejection forever.
  const [Component] = useState(() => LoadedDescriptionBuilder ?? createLazyDescriptionBuilder());
  return <Suspense fallback={null}>{createElement(Component, props)}</Suspense>;
}
import { useWorkspaceRuntime } from "../../app/runtime";
import { InventorySettings } from "./InventorySettings";
import { GenerationCompsSection, ListingWarningsSection, PricingRulesSection, ShippingPresetsSection } from "./ListingRulesSettings";
import { StockLocationsRow } from "./StockLocationsRow";
import { createElement, lazy, Suspense, useState } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { SimilarItemsButton } from "../SimilarItemsButton";
import { marketplaceName } from "../marketplaceNames";
import { MarketplaceLogo } from "../MarketplaceLogo";
import { EyeIcon, RotateCcwIcon } from "lucide-react";
import { Badge } from "../ui/badge";
import { Button } from "../ui/button";
import { Input } from "../ui/input";
import { Label } from "../ui/label";
import { Spinner } from "../ui/spinner";
import { Switch } from "../ui/switch";
import { Textarea } from "../ui/textarea";
import { SettingsNote, SettingsRow, SettingsSection } from "./SettingsLayout";

function LoadingNote({ children }: { children: string }) {
  return (
    <SettingsNote className="flex items-center gap-1.5">
      <Spinner size="xs" tone="muted" />
      {children}
    </SettingsNote>
  );
}

function orderedSelection(
  available: { id: string }[],
  selected: Iterable<string>,
): string[] {
  const chosen = new Set(selected);
  return available.map((item) => item.id).filter((id) => chosen.has(id));
}

function MarketplacesSection() {
  const queryClient = useQueryClient();
  const { data, isPending, isError, error } = useQuery({
    queryKey: ["settings-marketplaces"],
    queryFn: api.settings.marketplaces,
  });
  const mutation = useMutation({
    mutationFn: (selected: string[]) => api.settings.setMarketplaces(selected),
    onSuccess: (payload) => {
      queryClient.setQueryData(["settings-marketplaces"], payload);
    },
  });
  const available = data?.available || [];
  const selected = data?.selected || [];
  const selectedSet = new Set(selected);
  const save = (next: Iterable<string>) => mutation.mutate(orderedSelection(available, next));

  return (
    <SettingsSection id="where-you-list" title="Where you list">
      <SettingsRow
        title="List to"
        description="Only the marketplaces you check appear in status popups and sidebar logos."
        control={
          <>
            <Button
              size="xs"
              variant="ghost-muted"
              disabled={mutation.isPending || available.every((item) => selectedSet.has(item.id))}
              onClick={() => save(available.map((item) => item.id))}
            >
              All
            </Button>
            <Button
              size="xs"
              variant="ghost-muted"
              disabled={mutation.isPending || selected.length === 0}
              onClick={() => save([])}
            >
              None
            </Button>
          </>
        }
      >
        {isPending ? (
          <LoadingNote>Loading marketplaces</LoadingNote>
        ) : isError ? (
          <SettingsNote tone="error">{(error as Error).message || "Could not load marketplaces"}</SettingsNote>
        ) : (
          <>
            <div
              className="grid gap-px overflow-hidden rounded-lg border border-border/60 bg-border/50 sm:grid-cols-2"
              role="group"
              aria-label="Marketplaces to list to"
            >
              {available.map((item) => (
                <Label
                  key={item.id}
                  className="flex min-h-11 cursor-pointer items-center gap-2.5 bg-background px-3 py-2 font-normal transition-colors hover:bg-muted/40 dark:bg-card"
                >
                  <MarketplaceLogo id={item.id} label="" size={16} />
                  <span className="min-w-0 flex-1 truncate text-sm text-foreground">{item.label}</span>
                  {!item.fillable ? (
                    <Badge variant="outline" size="sm" className="shrink-0 text-muted-foreground">
                      {"Not listed from here"}
                    </Badge>
                  ) : null}
                  <Switch
                    checked={selectedSet.has(item.id)}
                    disabled={mutation.isPending}
                    aria-label={`List to ${item.label}`}
                    onCheckedChange={(checked) => {
                      const next = new Set(selected);
                      if (checked) next.add(item.id);
                      else next.delete(item.id);
                      save(next);
                    }}
                  />
                </Label>
              ))}
              {available.length % 2 === 1 ? <span aria-hidden className="hidden bg-background sm:block dark:bg-card" /> : null}
            </div>
            {available.some((item) => !item.fillable) ? (
              <SettingsNote>
                {"Direct means Anteroom lists there when you confirm it. The others are not sent from here. Live status still shows on the listing."}
              </SettingsNote>
            ) : null}
          </>
        )}
        {mutation.isError ? <SettingsNote tone="error">{(mutation.error as Error).message}</SettingsNote> : null}
      </SettingsRow>
    </SettingsSection>
  );
}

function PackageDimensionsSection() {
  const queryClient = useQueryClient();
  const { data, error, isPending } = useQuery({
    queryKey: ["settings-package-dimensions"],
    queryFn: api.settings.packageDimensions,
  });
  const [draft, setDraft] = useState<{ length: string; width: string; height: string } | null>(null);
  const values = draft || {
    length: String(data?.length ?? 13),
    width: String(data?.width ?? 10),
    height: String(data?.height ?? 3),
  };
  const saveMutation = useMutation({
    mutationFn: (dimensions: { length: number; width: number; height: number }) =>
      api.settings.setPackageDimensions(dimensions),
    onSuccess: (payload) => {
      queryClient.setQueryData(["settings-package-dimensions"], payload);
      setDraft(null);
    },
  });
  const parsed = {
    length: Number(values.length),
    width: Number(values.width),
    height: Number(values.height),
  };
  const valid = Object.values(parsed).every((value) => Number.isInteger(value) && value >= 1 && value <= 120);
  const dirty = Boolean(
    data && valid && (
      parsed.length !== data.length || parsed.width !== data.width || parsed.height !== data.height
    ),
  );

  return (
    <SettingsSection id="package-dimensions" title="Shipping defaults">
      <SettingsRow
        title="Package dimensions"
        description="The default L × W × H on generated listings; weight is estimated per item."
      >
        {isPending ? (
          <LoadingNote>Loading package dimensions</LoadingNote>
        ) : error ? (
          <SettingsNote tone="error">{(error as Error).message || "Could not load package dimensions"}</SettingsNote>
        ) : (
          <div className="flex flex-wrap items-end gap-2">
            {(["length", "width", "height"] as const).map((name) => (
              <Label className="grid w-24 gap-1 text-xs font-normal text-muted-foreground" key={name}>
                {name[0].toUpperCase() + name.slice(1)} (in)
                <Input
                  size="sm"
                  type="number"
                  min="1"
                  max="120"
                  step="1"
                  value={values[name]}
                  aria-invalid={draft && !valid ? true : undefined}
                  onChange={(event) => setDraft({ ...values, [name]: event.target.value })}
                />
              </Label>
            ))}
            <Button size="sm" disabled={!dirty || saveMutation.isPending} onClick={() => saveMutation.mutate(parsed)}>
              {saveMutation.isPending ? <Spinner /> : null}
              {saveMutation.isPending ? "Saving" : "Save dimensions"}
            </Button>
          </div>
        )}
        {draft && !valid ? <SettingsNote tone="error">Use whole inches from 1 to 120.</SettingsNote> : null}
        {saveMutation.isError ? <SettingsNote tone="error">{(saveMutation.error as Error).message}</SettingsNote> : null}
      </SettingsRow>
      <ShipsFromZipRow />
      <StockLocationsRow />
    </SettingsSection>
  );
}

function ShipsFromZipRow() {
  const queryClient = useQueryClient();
  const { data, error, isPending } = useQuery({
    queryKey: ["settings-ships-from-zip"],
    queryFn: api.settings.shipsFromZip,
  });
  const [draft, setDraft] = useState<string | null>(null);
  const value = draft ?? data?.zip ?? "";
  const valid = value === "" || /^\d{5}$/.test(value);
  const saveMutation = useMutation({
    mutationFn: (zip: string) => api.settings.setShipsFromZip(zip),
    onSuccess: (payload) => {
      queryClient.setQueryData(["settings-ships-from-zip"], { zip: payload.zip });
      queryClient.invalidateQueries({ queryKey: ["settings-listing-defaults"] });
      queryClient.invalidateQueries({ queryKey: ["settings-ebay-inventory-location"] });
      queryClient.invalidateQueries({ queryKey: ["native-preflight"] });
      setDraft(null);
    },
  });

  return (
    <SettingsRow
      id="ships-from-zip"
      title="Ships from ZIP"
      description="eBay, Mercari and Depop listings ship from here. Anteroom also creates your eBay inventory location from it."
    >
      {isPending ? (
        <LoadingNote>Loading ZIP</LoadingNote>
      ) : error ? (
        <SettingsNote tone="error">{(error as Error).message || "Could not load the ZIP"}</SettingsNote>
      ) : (
        <div className="flex flex-wrap items-end gap-2">
          <Input
            size="sm"
            className="w-24"
            inputMode="numeric"
            maxLength={5}
            aria-label="Ships from ZIP"
            value={value}
            aria-invalid={!valid ? true : undefined}
            onChange={(event) => setDraft(event.target.value.trim())}
          />
          <Button
            size="sm"
            disabled={!valid || value === (data?.zip ?? "") || saveMutation.isPending}
            onClick={() => saveMutation.mutate(value)}
          >
            {saveMutation.isPending ? <Spinner /> : null}
            {saveMutation.isPending ? "Saving" : "Save ZIP"}
          </Button>
        </div>
      )}
      {!valid ? <SettingsNote tone="error">A ZIP code is five digits.</SettingsNote> : null}
      {saveMutation.isError ? <SettingsNote tone="error">{(saveMutation.error as Error).message}</SettingsNote> : null}
    </SettingsRow>
  );
}

function HiddenFieldsSection() {
  const queryClient = useQueryClient();
  const { data, isPending, isError, error } = useQuery({
    queryKey: ["settings-hidden-fields"],
    queryFn: () => api.settings.hiddenFields(),
  });
  const restoreMutation = useMutation({
    mutationFn: (item: { marketplace: string; field: string }) =>
      api.settings.showField({ ...item, scope: "always" }),
    onSuccess: (payload) => {
      queryClient.setQueryData(["settings-hidden-fields"], payload);
      queryClient.invalidateQueries({ queryKey: ["settings-hidden-fields"] });
    },
  });
  const always = data?.always || [];

  return (
    <SettingsSection id="hidden-fields" title="Fields">
      <SettingsRow
        title="Always hidden"
        description="These marketplace fields stay hidden on every listing. Restore any you want back."
      >
        {isPending ? (
          <LoadingNote>Loading hidden fields</LoadingNote>
        ) : isError ? (
          <SettingsNote tone="error">{(error as Error).message || "Could not load hidden fields"}</SettingsNote>
        ) : always.length === 0 ? (
          <SettingsNote>None yet.</SettingsNote>
        ) : (
          <ul className="divide-y divide-border/50 overflow-hidden rounded-lg border border-border/60">
            {always.map((item) => (
              <li key={`${item.marketplace}:${item.field}`} className="flex min-w-0 items-center gap-3 py-1.5 pr-1.5 pl-3">
                <span className="min-w-0 flex-1 truncate text-sm text-foreground">{item.label || item.field}</span>
                <span className="shrink-0 text-xs text-muted-foreground">
                  {marketplaceName(item.marketplace)}
                </span>
                <Button
                  size="xs"
                  variant="ghost-muted"
                  disabled={restoreMutation.isPending}
                  onClick={() => restoreMutation.mutate({ marketplace: item.marketplace, field: item.field })}
                >
                  <EyeIcon />
                  Show
                </Button>
              </li>
            ))}
          </ul>
        )}
        {restoreMutation.isError ? <SettingsNote tone="error">{(restoreMutation.error as Error).message}</SettingsNote> : null}
      </SettingsRow>
    </SettingsSection>
  );
}

type DescriptionDraft = { text: string; blockIds: string[] | null };

function sameIds(left: string[], right: string[]): boolean {
  return left.length === right.length && left.every((id, index) => id === right[index]);
}

function ListingFormulasSection() {
  const queryClient = useQueryClient();
  const { data, isPending, isError, error } = useQuery({
    queryKey: ["settings-formulas"],
    queryFn: () => api.settings.formulas(),
  });
  const [titleDraft, setTitleDraft] = useState<string | null>(null);
  const [descriptionDraft, setDescriptionDraft] = useState<DescriptionDraft | null>(null);

  const defaultTitle = data?.default_title || "";
  const defaultDescription = data?.default_description || "";
  const blocks = data?.blocks;
  const titleEnabled = data ? (data.title_enabled ?? Boolean(data.title)) : false;
  const descriptionEnabled = data ? (data.description_enabled ?? Boolean(data.description)) : false;
  const serverTitle = data ? data.title || defaultTitle : "";
  const serverDescription = data ? data.description || defaultDescription : "";
  const serverBlockIds = (blocks ?? []).filter((block) => block.enabled).map((block) => block.id);
  const defaultBlockIds =
    data?.default_blocks ?? (blocks ?? []).filter((block) => block.default).map((block) => block.id);
  const title = titleDraft ?? serverTitle;
  const description = descriptionDraft?.text ?? serverDescription;
  const blockIds =
    descriptionDraft !== null
      ? descriptionDraft.blockIds
      : data?.custom_description
        ? null
        : blocks
          ? serverBlockIds
          : null;
  const usingBlocks = Boolean(blocks) && blockIds !== null;

  const saveMutation = useMutation({
    mutationFn: (body: {
      title?: string;
      description?: string;
      blocks?: string[];
      title_enabled?: boolean;
      description_enabled?: boolean;
    }) => api.settings.setFormulas(body),
    onSuccess: (payload, variables) => {
      queryClient.setQueryData(["settings-formulas"], payload);
      if ("title" in variables || "title_enabled" in variables) {
        setTitleDraft(null);
      }
      if ("description" in variables || "blocks" in variables || "description_enabled" in variables) {
        setDescriptionDraft(null);
      }
    },
  });

  const titleDirty = titleDraft !== null && titleDraft.trim() !== serverTitle.trim();
  const textDirty =
    descriptionDraft !== null &&
    descriptionDraft.blockIds === null &&
    descriptionDraft.text.trim() !== serverDescription.trim();
  const blocksDirty =
    descriptionDraft?.blockIds != null &&
    (Boolean(data?.custom_description) || !sameIds(descriptionDraft.blockIds, serverBlockIds));
  const descriptionDirty = textDirty || blocksDirty;
  const titleCustomized = Boolean(data?.title);
  const descriptionCustomized = Boolean(
    data?.description || (blockIds && !sameIds(blockIds, defaultBlockIds)),
  );
  const savingTitle =
    saveMutation.isPending &&
    Boolean(saveMutation.variables && ("title" in saveMutation.variables || "title_enabled" in saveMutation.variables));
  const savingDescription =
    saveMutation.isPending &&
    Boolean(
      saveMutation.variables &&
        ("description" in saveMutation.variables ||
          "blocks" in saveMutation.variables ||
          "description_enabled" in saveMutation.variables),
    );

  const persistTitle = (nextTitle: string) => {
    const titleToSave = nextTitle.trim() === defaultTitle.trim() ? "" : nextTitle;
    saveMutation.mutate({ title: titleToSave, title_enabled: true });
  };

  const persistDescription = (nextDescription: string, nextBlocks: string[] | null) => {
    if (nextBlocks !== null) {
      saveMutation.mutate({ blocks: nextBlocks, description_enabled: true });
      return;
    }
    const descriptionToSave =
      nextDescription.trim() === defaultDescription.trim() ? "" : nextDescription;
    saveMutation.mutate({ description: descriptionToSave, description_enabled: true });
  };

  return (
    <SettingsSection id="listing-formulas" title="Listing formulas">
      <SettingsRow
        id="title-formula"
        title="Custom title formula"
        description="Guides AI title generation only; your edits never block listing. When off, Anteroom uses the general title formula."
        inlineControl
        control={
          <Switch
            aria-label="Use custom title formula"
            checked={titleEnabled}
            disabled={isPending || isError || saveMutation.isPending || !data}
            onCheckedChange={(checked) => saveMutation.mutate({ title_enabled: checked === true })}
          />
        }
      >
        {isPending ? (
          <LoadingNote>Loading formulas</LoadingNote>
        ) : isError ? (
          <SettingsNote tone="error">{(error as Error).message || "Could not load formulas"}</SettingsNote>
        ) : titleEnabled ? (
          <div className="grid min-w-0 gap-3">
            <Label className="grid min-w-0 gap-1 text-xs font-normal text-muted-foreground">
              Title
              <Input
                size="sm"
                font="mono"
                value={title}
                onChange={(e) => setTitleDraft(e.target.value)}
                spellCheck={false}
                aria-label="Title formula"
              />
            </Label>
            <div className="flex flex-wrap items-center gap-2">
              <Button
                size="sm"
                disabled={saveMutation.isPending || !titleDirty}
                onClick={() => persistTitle(title)}
              >
                {savingTitle ? <Spinner /> : null}
                {savingTitle ? "Saving" : "Save title formula"}
              </Button>
              <Button
                size="sm"
                variant="outline"
                disabled={saveMutation.isPending || (!titleCustomized && !titleDirty)}
                onClick={() => {
                  setTitleDraft(defaultTitle);
                  persistTitle(defaultTitle);
                }}
              >
                <RotateCcwIcon />
                Reset to default
              </Button>
            </div>
          </div>
        ) : null}
      </SettingsRow>
      <SettingsRow
        id="description-formula"
        title="Custom description formula"
        description="Guides AI description generation only; your edits never block listing. When off, Anteroom uses the general description formula."
        inlineControl
        control={
          <Switch
            aria-label="Use custom description formula"
            checked={descriptionEnabled}
            disabled={isPending || isError || saveMutation.isPending || !data}
            onCheckedChange={(checked) => saveMutation.mutate({ description_enabled: checked === true })}
          />
        }
      >
        {!isPending && !isError && descriptionEnabled ? (
          <div className="grid min-w-0 gap-3">
            {blocks ? (
              <div className="grid min-w-0 gap-2">
                {!usingBlocks ? (
                  <Label className="grid gap-1 text-xs font-normal text-muted-foreground">
                    Description
                    <Textarea
                      size="sm"
                      className="font-mono text-xs"
                      value={description}
                      onChange={(e) => setDescriptionDraft({ text: e.target.value, blockIds: null })}
                      spellCheck={false}
                      rows={6}
                      aria-label="Description formula"
                    />
                  </Label>
                ) : (
                  <div className="grid gap-0.5">
                    <span className="text-xs font-medium text-muted-foreground">Description</span>
                    <p className="text-xs text-muted-foreground">
                      Drag attributes into the order you want, or drag them out to remove. Sections with no facts are left out.
                    </p>
                  </div>
                )}
                {data?.custom_description && descriptionDraft?.blockIds == null ? (
                  <SettingsNote>This description was typed in. Drag or add an attribute below to switch to the builder.</SettingsNote>
                ) : null}
                <DescriptionBuilderSlot
                  blocks={blocks}
                  blockIds={blockIds ?? []}
                  emptyDescription={data?.empty_description || ""}
                  showPreview={usingBlocks}
                  disabled={saveMutation.isPending}
                  onChange={(nextBlocks) => setDescriptionDraft({ text: description, blockIds: nextBlocks })}
                />
              </div>
            ) : (
              <Label className="grid gap-1 text-xs font-normal text-muted-foreground">
                Description
                <Textarea
                  size="sm"
                  className="font-mono text-xs"
                  value={description}
                  onChange={(e) => setDescriptionDraft({ text: e.target.value, blockIds: null })}
                  spellCheck={false}
                  rows={6}
                  aria-label="Description formula"
                />
              </Label>
            )}
            <div className="flex flex-wrap items-center gap-2">
              <Button
                size="sm"
                disabled={saveMutation.isPending || !descriptionDirty}
                onClick={() => persistDescription(description, blockIds)}
              >
                {savingDescription ? <Spinner /> : null}
                {savingDescription ? "Saving" : "Save description formula"}
              </Button>
              <Button
                size="sm"
                variant="outline"
                disabled={saveMutation.isPending || (!descriptionCustomized && !descriptionDirty)}
                onClick={() => {
                  if (blocks) {
                    setDescriptionDraft({ text: defaultDescription, blockIds: defaultBlockIds });
                    persistDescription(defaultDescription, defaultBlockIds);
                    return;
                  }
                  setDescriptionDraft({ text: defaultDescription, blockIds: null });
                  persistDescription(defaultDescription, null);
                }}
              >
                <RotateCcwIcon />
                Reset to default
              </Button>
            </div>
          </div>
        ) : null}
        {saveMutation.isError ? <SettingsNote tone="error">{(saveMutation.error as Error).message}</SettingsNote> : null}
      </SettingsRow>
    </SettingsSection>
  );
}

export function ListingsSettings({ onOpenListing }: { onOpenListing: (id: string) => void }) {
  const { hosted } = useWorkspaceRuntime();
  return (
    <>
      <ListingTemplatesSettings onOpenListing={onOpenListing} />
      <MarketplacesSection />
      <InventorySettings />
      <PackageDimensionsSection />
      <PricingRulesSection />
      <GenerationCompsSection />
      <ShippingPresetsSection />
      <ListingWarningsSection />
      <HiddenFieldsSection />
      <ListingFormulasSection />
      <SettingsSection id="duplicate-check" title="Duplicate check">
        <SettingsRow
          id="similar-items"
          title="Similar items"
          description="Merge items listed twice or mark them as different; nothing is deleted or delisted."
          control={<SimilarItemsButton onSelect={onOpenListing} />}
        />
      </SettingsSection>
      {hosted ? <ListingQualitySettings /> : null}
    </>
  );
}
