import { DuplicateSkuWarning } from "./DuplicateSkuWarning";
import { useId, type KeyboardEvent, type ReactNode } from "react";
import { RotateCwIcon, XIcon } from "lucide-react";

import type { SizeTagReadResult } from "../api/types";
import { cn } from "../lib/utils";
import { applySizeTagReading } from "../sizeTagReading";
import { GARMENTS, garmentFields, type Garment } from "./garmentMeasurements";
import { Input } from "./ui/input";
import { toggleVariants } from "./ui/toggle";
import { FormField } from "./WorkspacePage";

export const READING_SIZE_NOTE = "Reading the size tag…";
export const READING_MEASUREMENTS_NOTE = "Reading the yardstick…";

export interface SizeTagReviewFields {
  /** Size filled from the tag and not yet touched by the seller. */
  sizeSuggested: boolean;
  /** The tag was missing, unreadable, conflicting or disagrees with the typed size. */
  sizeReview: boolean;
  /** What the last size-tag reading found, in plain words; also progress and errors. */
  sizeNote?: string;
  /**
   * The tag evidence against a typed size ("The tag reads M…"), kept apart from progress
   * and errors so a failed or empty re-read cannot replace it. Editing the size clears it.
   */
  sizeWarning?: string;
}

export function applySizeTagSuccess(
  currentSize: string,
  state: SizeTagReviewFields,
  result: SizeTagReadResult,
): SizeTagReviewFields & { size: string } {
  const outcome = applySizeTagReading(state.sizeSuggested ? "" : currentSize, result);
  if (!outcome.suggested && !outcome.needsReview && !outcome.note && state.sizeWarning) {
    return {
      size: currentSize,
      sizeSuggested: state.sizeSuggested,
      sizeReview: true,
      sizeNote: state.sizeWarning,
      sizeWarning: state.sizeWarning,
    };
  }
  const typed = !outcome.suggested && outcome.size.trim() !== "";
  return {
    size: outcome.size,
    sizeSuggested: outcome.suggested,
    sizeReview: outcome.needsReview,
    sizeNote: outcome.note || undefined,
    sizeWarning: typed && outcome.needsReview ? outcome.note : undefined,
  };
}

export function applySizeTagError(
  currentSize: string,
  state: SizeTagReviewFields,
  error: unknown,
): Partial<SizeTagReviewFields> {
  const message = error instanceof Error ? error.message : "Reading failed.";
  const blank = currentSize.trim() === "";
  if (blank || state.sizeSuggested) {
    return {
      sizeReview: true,
      sizeNote: `${message} ${blank ? "Type the size from the tag." : "Check the size against the tag."}`,
    };
  }
  return { sizeNote: state.sizeWarning ? `${message} ${state.sizeWarning}` : message };
}

export function sizeEditPatch(state: SizeTagReviewFields): Partial<SizeTagReviewFields> {
  return {
    sizeSuggested: false,
    sizeReview: false,
    sizeWarning: undefined,
    ...(state.sizeNote === READING_SIZE_NOTE ? {} : { sizeNote: undefined }),
  };
}

export function photoRemovedSizePatch(
  currentSize: string,
  state: SizeTagReviewFields,
): { clearSize?: boolean; patch: Partial<SizeTagReviewFields> } {
  if (state.sizeSuggested) {
    return {
      clearSize: true,
      patch: {
        sizeSuggested: false,
        sizeReview: true,
        sizeNote: "A photo was removed, so the size read from it was cleared. Read size tags again or type the size.",
      },
    };
  }
  if (state.sizeWarning) {
    return {
      patch: {
        sizeWarning: undefined,
        sizeReview: true,
        sizeNote: "A photo was removed, so the earlier tag check no longer applies. Read size tags again or check the tag.",
      },
    };
  }
  if (state.sizeNote === READING_SIZE_NOTE) {
    return {
      patch: {
        sizeReview: currentSize.trim() === "",
        sizeNote: "A photo was removed while reading. Read size tags again or type the size.",
      },
    };
  }
  return { patch: {} };
}

/** Enter moves on like a spreadsheet instead of submitting half a box. */
export function focusNextInputOnEnter(form: HTMLFormElement | null, event: KeyboardEvent<HTMLInputElement>): void {
  if (event.key !== "Enter") return;
  event.preventDefault();
  const inputs = Array.from(form?.querySelectorAll<HTMLInputElement>("input") || []);
  inputs[inputs.indexOf(event.currentTarget) + 1]?.focus();
}

export function ReviewRowHeader({
  title,
  titleSuffix,
  size,
  sku,
  currentId,
  garment,
  sizeSuggested,
  sizeReview,
  sizeNoteId,
  sizeSuggestedTitle,
  onSizeChange,
  onSkuChange,
  onGarmentChange,
  onInputKeyDown,
}: {
  title: string;
  titleSuffix?: ReactNode;
  size: string;
  sku: string;
  currentId?: string;
  garment: Garment;
  sizeSuggested: boolean;
  sizeReview: boolean;
  sizeNoteId?: string;
  sizeSuggestedTitle: string;
  onSizeChange: (value: string) => void;
  onSkuChange: (value: string) => void;
  onGarmentChange: (garment: Garment) => void;
  onInputKeyDown: (event: KeyboardEvent<HTMLInputElement>) => void;
}) {
  const skuId = useId();
  return (
    <div className="flex flex-wrap items-end justify-between gap-2.5 sm:flex-nowrap">
      <span
        className="min-w-0 flex-1 basis-full truncate font-medium text-foreground text-sm sm:basis-0"
        title={title}
      >
        {title}
        {titleSuffix}
      </span>
      <FormField label="Size" className="min-w-[7.5rem] flex-1 sm:w-32 sm:min-w-0 sm:flex-none">
        <Input
          size="sm"
          className={cn(
            sizeSuggested && "border-dashed border-info",
            sizeReview && "border-warning",
          )}
          inputClassName={cn(
            sizeSuggested && "is-suggested",
            sizeReview && "needs-review",
          )}
          type="text"
          autoComplete="off"
          placeholder="From the tag"
          aria-label={`Size for ${title}`}
          aria-describedby={sizeNoteId}
          title={sizeSuggested ? sizeSuggestedTitle : undefined}
          value={size}
          onChange={(event) => onSizeChange(event.target.value)}
          onKeyDown={onInputKeyDown}
        />
      </FormField>
      <FormField htmlFor={skuId} label="SKU" className="min-w-[7.5rem] flex-1 sm:w-32 sm:min-w-0 sm:flex-none">
        <Input
          size="sm"
          font="mono"
          type="text"
          autoComplete="off"
          spellCheck={false}
          id={skuId}
          aria-label={`SKU for ${title}`}
          value={sku}
          onChange={(event) => onSkuChange(event.target.value)}
          onKeyDown={onInputKeyDown}
        />
        <DuplicateSkuWarning sku={sku} currentId={currentId} onClear={() => onSkuChange("")} />
      </FormField>
      <div
        className="flex w-fit shrink-0 gap-0.5 rounded-lg bg-input/40 p-0.5"
        role="radiogroup"
        aria-label={`Garment type for ${title}`}
      >
        {GARMENTS.map((g) => (
          <button
            key={g.id}
            type="button"
            role="radio"
            tabIndex={-1}
            aria-checked={g.id === garment}
            data-pressed={g.id === garment ? "" : undefined}
            className={cn(toggleVariants({ variant: "segmented", size: "segmented" }))}
            onClick={() => onGarmentChange(g.id)}
          >
            {g.label}
          </button>
        ))}
      </div>
    </div>
  );
}

export function ReviewMeasurementsGrid({
  garment,
  measurements,
  suggested,
  suggestedTitle,
  onChange,
  onInputKeyDown,
}: {
  garment: Garment;
  measurements: Record<string, string>;
  suggested: string[];
  suggestedTitle: string;
  onChange: (fieldKey: string, value: string) => void;
  onInputKeyDown: (event: KeyboardEvent<HTMLInputElement>) => void;
}) {
  return (
    <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
      {garmentFields(garment).map((field) => {
        const isSuggested = suggested.includes(field.key);
        return (
          <FormField label={field.label} key={`${garment}-${field.key}`}>
            <Input
              size="sm"
              className={cn(isSuggested && "border-dashed border-info")}
              inputClassName={isSuggested ? "is-suggested" : undefined}
              type="number"
              step="0.25"
              min="0"
              inputMode="decimal"
              title={isSuggested ? suggestedTitle : undefined}
              value={measurements[field.key] || ""}
              onChange={(event) => onChange(field.key, event.target.value)}
              onKeyDown={onInputKeyDown}
            />
          </FormField>
        );
      })}
    </div>
  );
}

export function ReviewRowNotes({
  sizeNoteId,
  sizeNote,
  sizeReview,
  readNote,
}: {
  sizeNoteId: string;
  sizeNote?: string;
  sizeReview: boolean;
  readNote?: string;
}) {
  return (
    <>
      {sizeNote ? (
        <p
          id={sizeNoteId}
          className={cn(
            "m-0 text-2xs leading-snug",
            sizeReview ? "text-warning-foreground" : "text-muted-foreground",
          )}
        >
          {sizeNote}
        </p>
      ) : null}
      {readNote ? (
        <p className="m-0 text-2xs leading-snug text-muted-foreground">{readNote}</p>
      ) : null}
    </>
  );
}

export function PhotoThumbOverlay({
  index,
  canRemove,
  rotateDisabled,
  removeDisabled,
  onRotate,
  onRemove,
}: {
  index: number;
  canRemove: boolean;
  rotateDisabled?: boolean;
  removeDisabled?: boolean;
  onRotate: () => void;
  onRemove: () => void;
}) {
  return (
    <>
      <div className="photo-thumb-num">{String(index + 1).padStart(2, "0")}</div>
      <button
        type="button"
        tabIndex={-1}
        className="photo-thumb-rotate"
        aria-label={`Rotate photo ${index + 1} right`}
        title="Rotate right"
        disabled={rotateDisabled}
        onClick={(event) => {
          event.stopPropagation();
          onRotate();
        }}
      >
        <RotateCwIcon className="size-2.5" aria-hidden="true" />
      </button>
      {canRemove ? (
        <button
          type="button"
          tabIndex={-1}
          className="photo-thumb-delete"
          aria-label={`Remove photo ${index + 1}`}
          title="Remove photo"
          disabled={removeDisabled}
          onClick={(event) => {
            event.stopPropagation();
            onRemove();
          }}
        >
          <XIcon className="size-2.5" aria-hidden="true" />
        </button>
      ) : null}
    </>
  );
}

export function SizeReadAnnouncement({
  announce,
  items,
}: {
  announce: boolean;
  items: readonly SizeTagReviewFields[] | null;
}) {
  return (
    <p className="sr-only" role="status">
      {announce && items
        ? `Size tags read. ${items.filter((row) => row.sizeSuggested).length} filled, ${items.filter((row) => row.sizeReview).length} to check.`
        : ""}
    </p>
  );
}
