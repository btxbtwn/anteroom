import React, { useState, useEffect, useRef, useCallback, useMemo } from "react";
import { useListingSessionActive } from "./listingSession";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { splitLabels } from "./itemLabels";
import { LabelsInput, useLabelHistory } from "./LabelsInput";
import { formatPoolAmount, resolveItemLabelCost } from "./labelCosts";
import { STOCK_LOCATIONS_QUERY_KEY } from "./settings/StockLocationsRow";
import { GARMENTS, type Garment } from "./garmentMeasurements";
import { applyReading, readingSuggestion } from "../measurementReading";
import { useWorkspaceRuntime } from "../app/runtime";
import type { MeasurementReadResult } from "../api/types";
import { DEFAULTS, applyDetailsPatch, changedDetails, parseNotes, savedGarment, type ItemDetailsData } from "./itemDetailsData";
import { itemDetailsEdits } from "../api/itemDetailsEdits";
import { cn } from "../lib/utils";
import { FieldLabel, InspectorSection, NativeSelect } from "./ListingFormControls";
import { Button } from "./ui/button";
import { Input } from "./ui/input";
import { Spinner } from "./ui/spinner";
import { Textarea } from "./ui/textarea";
import { toggleVariants } from "./ui/toggle";

interface Props {
  convId: string;
  part: "measurements" | "notes" | "labels";
  labelsInRail?: boolean;
  /** The listing's category and title, which pick the garment until the seller chooses one. */
  garmentHint?: { category?: string; title?: string };
  /** Current manual Cost of Goods from the General listing editor, if set. */
  manualCost?: unknown;
}

type TextKey = Exclude<keyof ItemDetailsData, "garment" | "measurements">;

/** One Read measurements run; its result waits for the seller to fill it in. */
interface Reading {
  convId: string;
  garment: Garment;
  result?: MeasurementReadResult;
  error?: string;
}

export function ItemDetails({ convId, part, garmentHint, manualCost, labelsInRail = false }: Props) {
  const queryClient = useQueryClient();
  const runtime = useWorkspaceRuntime();
  const edits = useMemo(() => itemDetailsEdits(queryClient, convId), [queryClient, convId]);
  const editState = React.useSyncExternalStore(edits.subscribe, edits.getSnapshot, edits.getSnapshot);
  const saving = editState.saving;
  const [saveError, setSaveError] = useState<string | null>(null);
  // The tag size shows once the item has one, and stays while the seller retypes it.
  const [tagSizeShown, setTagSizeShown] = useState(false);
  const sessionActive = useListingSessionActive();
  const showsLabels = part === "labels" || (part === "notes" && !labelsInRail);
  const labelHistory = useLabelHistory(showsLabels && sessionActive);

  const { data: conv } = useQuery({
    queryKey: ["conversation", convId],
    queryFn: ({ signal }) => api.conversations.get(convId, { signal }),
    enabled: sessionActive,
  });

  const { data: packageDimensionSettings } = useQuery({
    queryKey: ["settings-package-dimensions"],
    queryFn: api.settings.packageDimensions,
    enabled: sessionActive && part !== "labels",
  });
  const defaultPackageDimensions = packageDimensionSettings
    ? `${packageDimensionSettings.length}x${packageDimensionSettings.width}x${packageDimensionSettings.height}`
    : DEFAULTS.packageDimensions;

  const category = garmentHint?.category ?? "";
  const title = garmentHint?.title ?? "";
  const details = useMemo(() => applyDetailsPatch(
    parseNotes(conv?.notes ?? null, defaultPackageDimensions, { category, title }), editState.patch),
  [conv?.notes, defaultPackageDimensions, editState.patch, category, title]);
  const storedGarment = savedGarment(conv?.notes ?? null);
  // Both parts share one save queue; each shows the saving state for its own edits.
  const [editedHere, setEditedHere] = useState(false);
  const detailsRef = useRef<ItemDetailsData>(details);
  useEffect(() => { detailsRef.current = details; }, [details]);

  const [prevConvId, setPrevConvId] = useState(convId);
  if (prevConvId !== convId) {
    setPrevConvId(convId);
    setSaveError(null);
    setTagSizeShown(false);
  }

  const save = useCallback((updated: ItemDetailsData) => {
    const patch = changedDetails(detailsRef.current, updated, storedGarment);
    detailsRef.current = updated;
    setEditedHere(true);
    edits.change(patch, true);
  }, [edits, storedGarment]);

  const scheduleSave = useCallback((updated: ItemDetailsData) => {
    const patch = changedDetails(detailsRef.current, updated, storedGarment);
    detailsRef.current = updated;
    setEditedHere(true);
    edits.change(patch);
  }, [edits, storedGarment]);

  const f = (key: TextKey, type = "text") => ({
    type,
    value: details[key],
    onChange: (e: React.ChangeEvent<HTMLInputElement>) => scheduleSave({ ...details, [key]: e.target.value }),
  });

  const garment = GARMENTS.find((g) => g.id === details.garment) || GARMENTS[0];
  const setMeasurement = (key: string, value: string) => scheduleSave({
    ...details,
    measurements: {
      ...details.measurements,
      [garment.id]: { ...details.measurements[garment.id], [key]: value },
    },
  });

  // Reads the yardstick in this listing's photos. Nothing is saved until the seller fills it in.
  const [reading, setReading] = useState<Reading | null>(null);
  const currentReading = reading?.convId === convId && reading.garment === garment.id ? reading : null;
  const readingOutcome = currentReading?.result
    ? applyReading(garment.id, details.measurements[garment.id], currentReading.result)
    : null;
  const readMeasurements = async () => {
    const target: Reading = { convId, garment: garment.id };
    setReading(target);
    const settle = (patch: Partial<Reading>) => setReading((current) => (
      current?.convId === target.convId && current.garment === target.garment ? { ...current, ...patch } : current
    ));
    try {
      settle({ result: await api.measurements.readSaved(convId, garment.id) });
    } catch (err) {
      settle({ error: err instanceof Error ? err.message : "Reading failed." });
    }
  };
  const fillReading = () => {
    if (!readingOutcome) return;
    void save({ ...details, measurements: { ...details.measurements, [garment.id]: readingOutcome.measurements } });
    setReading(null);
  };

  const { data: locationData } = useQuery({
    queryKey: STOCK_LOCATIONS_QUERY_KEY, queryFn: api.stockLocations.list, enabled: sessionActive && part === "notes",
  });
  const locations = locationData?.locations ?? [];
  const chooseLocation = async (locationId: string) => {
    try {
      const updated = await api.conversations.update(convId, { stock_location_id: locationId || null });
      setSaveError(null);
      queryClient.setQueryData(["conversation", convId], updated);
      void queryClient.invalidateQueries({ queryKey: STOCK_LOCATIONS_QUERY_KEY });
      void queryClient.invalidateQueries({ queryKey: ["native-preflight", convId] });
    } catch (err) {
      setSaveError(err instanceof Error ? err.message : "Could not save the location");
    }
  };

  const currentLabels = splitLabels(details.vendooLabels);
  const effectiveManualCost = typeof manualCost === "number" || typeof manualCost === "string" ? manualCost : details.cog;
  const resolvedCost = useMemo(
    () => resolveItemLabelCost(currentLabels, effectiveManualCost, labelHistory.labelPools),
    [currentLabels, effectiveManualCost, labelHistory.labelPools],
  );

  const commitLabels = useCallback((vendooLabels: string) => {
    void save({ ...detailsRef.current, vendooLabels });
  }, [save]);

  const status = <>
    {saving && editedHere && (
      <span className="absolute right-0 bottom-0 flex items-center gap-1 text-2xs text-muted-foreground" role="status">
        <Spinner aria-hidden="true" role={undefined} className="size-3" />
        Saving…
      </span>
    )}
    {(saveError || (editedHere && editState.error)) && (
      <span className="flex items-center gap-2 text-destructive-foreground text-xs" role="alert">
        {saveError || editState.error}
        {editedHere && editState.error && <Button variant="ghost" size="xs" onClick={edits.retry}>
          Retry
        </Button>}
      </span>
    )}
  </>;

  const labels = (
    <div>
      <FieldLabel htmlFor={`item-labels-${convId}`}>Labels</FieldLabel>
      <LabelsInput
        id={`item-labels-${convId}`}
        value={details.vendooLabels}
        onChange={commitLabels}
        resetKey={convId}
        history={labelHistory}
      />
      {resolvedCost.primaryPool && resolvedCost.source === "label" && resolvedCost.effectiveCost != null && (
        <p className="mt-1 text-xs text-muted-foreground tabular-nums">
          {formatPoolAmount(resolvedCost.effectiveCost, resolvedCost.primaryPool.currency)} · auto from {resolvedCost.primaryPool.label}
        </p>
      )}
      {resolvedCost.primaryPool && resolvedCost.source === "manual" && resolvedCost.manualCostValue != null && (
        <p className="mt-1 text-xs text-muted-foreground tabular-nums">
          Manual cost {formatPoolAmount(resolvedCost.manualCostValue, resolvedCost.primaryPool.currency)} overrides {resolvedCost.primaryPool.label}
          {resolvedCost.primaryPool.cost_per_unit != null
            ? ` (${formatPoolAmount(resolvedCost.primaryPool.cost_per_unit, resolvedCost.primaryPool.currency)}/item for other items)`
            : ""}.
        </p>
      )}
      {resolvedCost.warnings.map((warning) => (
        <p key={warning} role="status" className="mt-1 text-xs text-warning-foreground">{warning}</p>
      ))}
    </div>
  );

  if (part === "labels") return <div className="relative min-w-0">{labels}{status}</div>;

  // Each part is a section of the General form, spaced like the sections around it.
  return part === "notes" ? (
      <InspectorSection title={labelsInRail ? "Notes" : "Notes & Labels"} titleId={`item-section-listing-${convId}`} className="relative gap-3 py-4">
        <div>
          <FieldLabel htmlFor={`item-notes-${convId}`}>Notes</FieldLabel>
          <Textarea
            id={`item-notes-${convId}`}
            value={details.sellerNotes}
            placeholder="Provenance, sizing quirks, or anything the description should mention"
            rows={2}
            onChange={(e) => scheduleSave({ ...details, sellerNotes: e.target.value })}
          />
        </div>
        <div>
          <FieldLabel htmlFor={`item-flaws-${convId}`}>Flaws</FieldLabel>
          <Textarea
            id={`item-flaws-${convId}`}
            size="sm"
            value={details.knownFlaws}
            placeholder="Stains, holes, or wear to mention in the description"
            rows={2}
            onChange={(e) => scheduleSave({ ...details, knownFlaws: e.target.value })}
          />
        </div>
        {details.size !== "" || tagSizeShown ? (
          <div>
            <FieldLabel htmlFor={`item-tag-size-${convId}`}>Tag size</FieldLabel>
            <Input
              nativeInput
              id={`item-tag-size-${convId}`}
              aria-describedby={`item-tag-size-help-${convId}`}
              value={details.size}
              onChange={(e) => {
                setTagSizeShown(true);
                scheduleSave({ ...details, size: e.target.value });
              }}
            />
            <p id={`item-tag-size-help-${convId}`} className="mt-1 text-muted-foreground text-xs">
              From the size tag. Generating uses it unless you set Size yourself.
            </p>
          </div>
        ) : null}
        {showsLabels && labels}
        {locations.length ? (
          <div>
            <FieldLabel htmlFor={`item-location-${convId}`}>Stock location</FieldLabel>
            <NativeSelect
              id={`item-location-${convId}`}
              value={conv?.stock_location_id || ""}
              onChange={(event) => void chooseLocation(event.target.value)}
            >
              <option value="">Not set</option>
              {locations.map((row) => (
                <option key={row.id} value={row.id}>{row.name} · {row.postal_code}</option>
              ))}
            </NativeSelect>
            <p className="mt-1 text-xs text-muted-foreground">Where the item is. Its listings ship from this ZIP.</p>
          </div>
        ) : null}
        {status}
      </InspectorSection>
  ) : (
      <InspectorSection
        className="relative gap-3 py-4"
        title="Measurements (in)"
        titleId={`item-section-measurements-${convId}`}
        actions={
          <div className="flex w-fit gap-0.5 rounded-lg bg-input/40 p-0.5" role="radiogroup" aria-label="Garment type">
            {GARMENTS.map((g) => (
              <button
                key={g.id}
                type="button"
                role="radio"
                aria-checked={g.id === garment.id}
                data-pressed={g.id === garment.id ? "" : undefined}
                className={cn(toggleVariants({ variant: "segmented", size: "segmented" }))}
                onClick={() => {
                  if (g.id === garment.id) return;
                  void save({ ...details, garment: g.id });
                }}
              >
                {g.label}
              </button>
            ))}
          </div>
        }
      >
        <div
          className={cn(
            "grid gap-2 @max-[460px]:grid-cols-2 @max-[240px]:grid-cols-1",
            garment.fields.length >= 4 ? "grid-cols-4" : garment.fields.length === 3 ? "grid-cols-3" : "grid-cols-2",
          )}
        >
          {garment.fields.map((field) => (
            <div className="min-w-0" key={`${garment.id}-${field.key}`}>
              <FieldLabel htmlFor={`item-measure-${convId}-${field.key}`}>{field.label}</FieldLabel>
              <Input
                nativeInput
                id={`item-measure-${convId}-${field.key}`}
                type="number"
                step="0.25"
                value={details.measurements[garment.id][field.key] || ""}
                onChange={(e) => setMeasurement(field.key, e.target.value)}
              />
            </div>
          ))}
        </div>
        <div>
          <FieldLabel htmlFor={`item-other-measure-${convId}`}>Other measurements</FieldLabel>
          <Input
            nativeInput
            id={`item-other-measure-${convId}`}
            {...f("descriptionMeasurements")}
            placeholder={'Anything the fields above miss, e.g. Hem 21"'}
          />
        </div>
        {runtime.features.has("generation") && (
          <div className="flex min-w-0 flex-col gap-2">
            {currentReading && !currentReading.result && !currentReading.error ? (
              <Button variant="outline" size="sm" className="w-fit" disabled>
                <Spinner aria-hidden="true" role={undefined} className="size-3.5" />
                Reading the yardstick…
              </Button>
            ) : (
              <Button
                variant="outline"
                size="sm"
                className="w-fit"
                title="Fill blank measurements from photos with a yardstick on the item"
                onClick={() => void readMeasurements()}
              >
                Read measurements
              </Button>
            )}
            {currentReading?.error ? (
              <p className="text-destructive-foreground text-xs" role="alert">{currentReading.error}</p>
            ) : null}
            {readingOutcome ? (
              <div className="flex min-w-0 flex-col gap-2 rounded-lg border bg-muted/40 p-2.5" role="status">
                <p className="text-xs">{readingSuggestion(garment.id, readingOutcome)}</p>
                <div className="flex gap-1">
                  {readingOutcome.suggested.length ? (
                    <Button size="xs" onClick={fillReading}>Fill in</Button>
                  ) : null}
                  <Button variant="ghost" size="xs" onClick={() => setReading(null)}>Dismiss</Button>
                </div>
              </div>
            ) : null}
          </div>
        )}
        {status}
      </InspectorSection>
  );
}
