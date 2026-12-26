import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { XIcon } from "lucide-react";
import { api } from "../api/client";
import { BULK_READ_CONCURRENCY, mapWithConcurrency } from "../lib/concurrency";
import type { ListingPhoto } from "../api/types";
import { moveItem } from "../photoDrop";
import { applyReading, readEach } from "../measurementReading";
import { Button } from "./ui/button";
import {
  Dialog,
  DialogClose,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogPanel,
  DialogPopup,
  DialogTitle,
} from "./ui/dialog";
import { Input } from "./ui/input";
import { toastManager } from "./ui/toast";
import { PhotoZoom } from "./BulkUploadDialog";
import { useOptimisticPhotoRotate } from "./useOptimisticPhotoRotate";
import {
  applySizeTagError,
  applySizeTagSuccess,
  focusNextInputOnEnter,
  photoRemovedSizePatch,
  PhotoThumbOverlay,
  READING_MEASUREMENTS_NOTE,
  READING_SIZE_NOTE,
  ReviewMeasurementsGrid,
  ReviewRowHeader,
  ReviewRowNotes,
  sizeEditPatch,
  SizeReadAnnouncement,
  type SizeTagReviewFields,
} from "./bulkPhotoReviewShared";
import { photoThumbUrl } from "../photoThumb";
import { StudioImage } from "./StudioImage";
import { FormError, FormField } from "./WorkspacePage";
import {
  guessGarment,
  notesWithItemDetails,
  parseItemDetails,
  type ItemDetails,
} from "./garmentMeasurements";

export interface RegenerateReviewListing {
  id: string;
  title: string;
}

interface Props {
  listings: RegenerateReviewListing[];
  onClose: () => void;
  /** Called once any edits are saved; the rewrite starts from here. */
  onRewrite: () => void;
}

type GuardPhotoRemoval = (remove: () => Promise<void>) => Promise<void>;

interface RowState extends SizeTagReviewFields {
  details: ItemDetails;
  /** Measurement fields filled from the photos and not yet touched by the seller. */
  suggested: string[];
  /** What the last measurement reading found, in plain words. */
  readNote?: string;
  /** Bumped when a photo is removed, so a reading of the earlier photos is not applied. */
  photoSet: number;
}

/**
 * Regenerate's version of the bulk upload window: each listing's photos
 * (drag to reorder), size, SKU, cost of goods, labels and measurements,
 * checked before anything is wiped. Edits are written back to Item Details,
 * which the rewrite keeps and treats as fact. Outside clicks are ignored so a
 * stray click cannot discard edits; Escape, the close button and Cancel close
 * it whenever a save is not in progress.
 */
export function RegenerateReviewDialog({ listings, onClose, onRewrite }: Props) {
  const [rows, setRows] = useState<Record<string, RowState> | null>(null);
  const [loadAttempt, setLoadAttempt] = useState(0);
  const savedRef = useRef<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const savingRef = useRef(false);
  const [pendingRemovals, setPendingRemovals] = useState(0);
  const pendingRemovalsRef = useRef(0);
  const [error, setError] = useState<string | null>(null);
  const [zoom, setZoom] = useState<{ convId: string; index: number } | null>(null);
  const [reading, setReading] = useState<{ done: number; total: number } | null>(null);
  const [sizeReading, setSizeReading] = useState<{ done: number; total: number } | null>(null);
  // One announcement when a size-tag read finishes, not one per item; editing a size ends it.
  const [announceSizes, setAnnounceSizes] = useState(false);
  const rowsRef = useRef(rows);
  useEffect(() => {
    rowsRef.current = rows;
  }, [rows]);
  const formRef = useRef<HTMLFormElement>(null);
  const count = listings.length;

  useEffect(() => {
    let cancelled = false;
    void mapWithConcurrency(listings, BULK_READ_CONCURRENCY, async (listing) => {
      const guess = guessGarment(listing.title);
      // A failed read must never seed editable defaults over saved details.
      const { notes } = await api.conversations.regenerateDetails(listing.id);
      return [listing.id, parseItemDetails(notes, guess)] as const;
    }).then((entries) => {
      if (cancelled) return;
      savedRef.current = Object.fromEntries(entries.map(([id, details]) => [id, JSON.stringify(details)]));
      setRows(Object.fromEntries(entries.map(([id, details]) => [id, {
        details,
        suggested: [],
        sizeSuggested: false,
        sizeReview: false,
        photoSet: 0,
      }])));
      window.setTimeout(() => formRef.current?.querySelector<HTMLInputElement>("input")?.focus(), 0);
    }).catch(() => {
      if (!cancelled) setError("Could not load Item Details for every listing. Try again before rewriting.");
    });
    return () => { cancelled = true; };
    // The parent mounts this per run; the listings do not change underneath it.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loadAttempt]);

  const updateRow = (id: string, update: (row: RowState) => RowState) => setRows((current) => (
    current && current[id] ? { ...current, [id]: update(current[id]!) } : current
  ));

  const setDetails = (id: string, patch: Partial<ItemDetails>) => updateRow(id, (row) => {
    const suggested = patch.measurements
      ? row.suggested.filter((key) => patch.measurements![key] === row.details.measurements[key])
      : row.suggested;
    return { ...row, details: { ...row.details, ...patch }, suggested };
  });

  // Fills blank measurement fields from each listing's yardstick photos; typed values stay.
  const readMeasurements = async () => {
    if (!rows) return;
    setReading({ done: 0, total: listings.length });
    await readEach(listings, async (listing) => {
      const garment = rowsRef.current?.[listing.id]?.details.garment ?? rows[listing.id]!.details.garment;
      updateRow(listing.id, (row) => ({ ...row, readNote: READING_MEASUREMENTS_NOTE }));
      try {
        const result = await api.measurements.readSaved(listing.id, garment);
        // Fold into what is there now: the seller may have typed while it read.
        updateRow(listing.id, (row) => {
          if (row.details.garment !== garment) {
            // The garment changed while it read; the reading was for the old fields.
            return { ...row, readNote: "" };
          }
          const outcome = applyReading(garment, row.details.measurements, result);
          return {
            ...row,
            details: { ...row.details, measurements: outcome.measurements },
            suggested: [...new Set([...row.suggested, ...outcome.suggested])],
            readNote: outcome.note,
          };
        });
      } catch (err) {
        const message = err instanceof Error ? err.message : "Reading failed.";
        updateRow(listing.id, (row) => ({ ...row, readNote: message }));
      }
      setReading((current) => current && { ...current, done: current.done + 1 });
    });
    setReading(null);
  };

  // Fills a blank Size from each listing's size tag; a typed size stays. A missing,
  // unreadable or conflicting tag is left for the seller, never guessed.
  const readSizeTags = async () => {
    if (!rows) return;
    setSizeReading({ done: 0, total: listings.length });
    setAnnounceSizes(false);
    await readEach(listings, async (listing) => {
      const photoSet = rowsRef.current?.[listing.id]?.photoSet ?? 0;
      updateRow(listing.id, (row) => ({ ...row, sizeNote: READING_SIZE_NOTE }));
      try {
        const result = await api.sizeTags.readSaved(listing.id);
        updateRow(listing.id, (row) => {
          if (row.photoSet !== photoSet) return row;
          const { size, ...sizeFields } = applySizeTagSuccess(row.details.size, row, result);
          return { ...row, details: { ...row.details, size }, ...sizeFields };
        });
      } catch (err) {
        updateRow(listing.id, (row) => (
          row.photoSet !== photoSet ? row : { ...row, ...applySizeTagError(row.details.size, row, err) }
        ));
      }
      setSizeReading((current) => current && { ...current, done: current.done + 1 });
    });
    setSizeReading(null);
    setAnnounceSizes(true);
  };

  // A size read from the photos may have come from the one removed: clear it for the seller
  // to read again or type, and ignore any reading of the earlier photos still in flight.
  const handlePhotoRemoved = (id: string) => {
    setAnnounceSizes(false);
    updateRow(id, (row) => {
      const { clearSize, patch } = photoRemovedSizePatch(row.details.size, row);
      return {
        ...row,
        ...(clearSize ? { details: { ...row.details, size: "" } } : {}),
        ...patch,
        photoSet: row.photoSet + 1,
      };
    });
  };

  // The refs also guard actions fired before React renders the disabled buttons.
  const guardPhotoRemoval: GuardPhotoRemoval = async (remove) => {
    if (savingRef.current) return;
    setPendingRemovals(++pendingRemovalsRef.current);
    try {
      await remove();
    } finally {
      setPendingRemovals(--pendingRemovalsRef.current);
    }
  };

  const rewrite = async () => {
    if (!rows || savingRef.current || pendingRemovalsRef.current > 0 || pendingRemovals > 0
      || reading !== null || sizeReading !== null) return;
    savingRef.current = true;
    setSaving(true);
    setError(null);
    try {
      for (const listing of listings) {
        const details = rows[listing.id]?.details;
        if (!details || JSON.stringify(details) === savedRef.current[listing.id]) continue;
        const conv = await api.conversations.get(listing.id);
        await api.conversations.update(listing.id, { notes: notesWithItemDetails(conv.notes, details) });
      }
    } catch (err) {
      savingRef.current = false;
      setSaving(false);
      setError(err instanceof Error ? err.message : "Could not save details");
      return;
    }
    onRewrite();
  };

  const onInputKeyDown = (event: KeyboardEvent<HTMLInputElement>) => focusNextInputOnEnter(formRef.current, event);

  const noun = count === 1 ? "listing" : "listings";

  return (
    <Dialog
      open
      disablePointerDismissal
      onOpenChange={(open) => {
        if (!open && !zoom && !savingRef.current) onClose();
      }}
    >
      <DialogPopup showCloseButton={false} className="max-w-3xl">
        <form
          ref={formRef}
          className="flex min-h-0 flex-1 flex-col"
          onSubmit={(event) => {
            event.preventDefault();
            void rewrite();
          }}
        >
          <DialogClose
            aria-label="Close without rewriting"
            disabled={saving}
            className="absolute end-2 top-2"
            render={<Button size="icon" variant="ghost" />}
          >
            <XIcon />
          </DialogClose>
          <DialogHeader className="pe-12 max-sm:px-4 max-sm:pt-4 max-sm:pb-2">
            <DialogTitle>Review {count} {noun} before rewriting</DialogTitle>
            <DialogDescription>
              Drag photos to set their order; the first one is the cover, and a click enlarges one. Rotate or remove a photo from its corners.
              Chat and every generated field are discarded, then each listing is written again from its
              photos and these details concurrently. Flaws and notes are kept.
              {" "}Read size tags and Read measurements fill blank sizes and measurements from the photos; check them before rewriting.
            </DialogDescription>
          </DialogHeader>
          <DialogPanel className="space-y-4 max-sm:px-4">
            <ul
              className="m-0 flex list-none flex-col gap-2.5 p-0"
              aria-label="Each listing's photos and details"
            >
              {rows
                ? listings.map((listing) => (
                  <ReviewRow
                    key={listing.id}
                    listing={listing}
                    row={rows[listing.id]!}
                    onChange={(patch) => setDetails(listing.id, patch)}
                    onSizeChange={(value) => {
                      setAnnounceSizes(false);
                      updateRow(listing.id, (row) => ({
                        ...row,
                        details: { ...row.details, size: value },
                        ...sizeEditPatch(row),
                      }));
                    }}
                    onPhotoRemoved={() => handlePhotoRemoved(listing.id)}
                    removalDisabled={saving}
                    guardPhotoRemoval={guardPhotoRemoval}
                    onZoom={(index) => setZoom({ convId: listing.id, index })}
                    onInputKeyDown={onInputKeyDown}
                  />
                ))
                : (
                  <li className="bulk-upload-group flex min-w-0 flex-col gap-2.5 rounded-xl border border-border/60 bg-card/40 p-3">
                    {error ? <Button type="button" variant="outline" onClick={() => {
                      setError(null);
                      setLoadAttempt(attempt => attempt + 1);
                    }}>Retry</Button> : <span className="text-2xs text-muted-foreground">Loading…</span>}
                  </li>
                )}
            </ul>
            {error ? <FormError>{error}</FormError> : null}
          </DialogPanel>
          <SizeReadAnnouncement announce={announceSizes} items={rows ? Object.values(rows) : null} />
          <DialogFooter className="flex-col-reverse gap-2 max-sm:px-4 max-sm:py-3 sm:flex-row sm:flex-wrap sm:items-center sm:justify-end">
            <Button type="button" variant="ghost" className="sm:me-auto" disabled={saving} onClick={onClose}>
              Cancel
            </Button>
            <div className="grid grid-cols-2 gap-2 sm:contents">
              <Button
                type="button"
                variant="outline"
                disabled={saving || !rows || sizeReading !== null}
                title="Fill blank sizes from the size tag in each listing's photos"
                onClick={() => void readSizeTags()}
              >
                {sizeReading ? `Reading tags ${sizeReading.done} of ${sizeReading.total}…` : "Read size tags"}
              </Button>
              <Button
                type="button"
                variant="outline"
                disabled={saving || !rows || reading !== null}
                title="Fill blank measurements from photos with a yardstick on the item"
                onClick={() => void readMeasurements()}
              >
                {reading ? `Reading ${reading.done} of ${reading.total}…` : "Read measurements"}
              </Button>
            </div>
            <Button
              type="submit"
              disabled={saving || !rows || pendingRemovals > 0 || reading !== null || sizeReading !== null}
            >
              {saving ? "Saving…" : `Rewrite ${count}`}
            </Button>
          </DialogFooter>
        </form>
      </DialogPopup>
      {zoom ? (
        <ReviewZoom
          convId={zoom.convId}
          index={zoom.index}
          onStep={(index) => setZoom({ ...zoom, index })}
          onClose={() => setZoom(null)}
        />
      ) : null}
    </Dialog>
  );
}

function ReviewRow({
  listing,
  row,
  onChange,
  onSizeChange,
  onPhotoRemoved,
  removalDisabled,
  guardPhotoRemoval,
  onZoom,
  onInputKeyDown,
}: {
  listing: RegenerateReviewListing;
  row: RowState;
  onChange: (patch: Partial<ItemDetails>) => void;
  onSizeChange: (value: string) => void;
  onPhotoRemoved: () => void;
  removalDisabled: boolean;
  guardPhotoRemoval: GuardPhotoRemoval;
  onZoom: (index: number) => void;
  onInputKeyDown: (event: KeyboardEvent<HTMLInputElement>) => void;
}) {
  const { details, suggested, readNote, sizeSuggested, sizeReview, sizeNote } = row;
  const title = listing.title || "Untitled";
  return (
    <li className="bulk-upload-group flex min-w-0 flex-col gap-2.5 rounded-xl border border-border/60 bg-card/40 p-3">
      <ReviewRowHeader
        title={title}
        size={details.size}
        sku={details.sku}
        currentId={listing.id}
        garment={details.garment}
        sizeSuggested={sizeSuggested}
        sizeReview={sizeReview}
        sizeNoteId={sizeNote ? `regenerate-size-note-${listing.id}` : undefined}
        sizeSuggestedTitle="Read from the size tag. Check it before rewriting."
        onSizeChange={onSizeChange}
        onSkuChange={(sku) => onChange({ sku })}
        onGarmentChange={(garment) => onChange({ garment })}
        onInputKeyDown={onInputKeyDown}
      />
      <ReviewPhotos
        convId={listing.id}
        onZoom={onZoom}
        onPhotoRemoved={onPhotoRemoved}
        removalDisabled={removalDisabled}
        guardPhotoRemoval={guardPhotoRemoval}
      />
      <ReviewMeasurementsGrid
        garment={details.garment}
        measurements={details.measurements}
        suggested={suggested}
        suggestedTitle="Read from the photos. Check it before rewriting."
        onChange={(fieldKey, value) => onChange({
          measurements: { ...details.measurements, [fieldKey]: value },
        })}
        onInputKeyDown={onInputKeyDown}
      />
      <ReviewRowNotes
        sizeNoteId={`regenerate-size-note-${listing.id}`}
        sizeNote={sizeNote}
        sizeReview={sizeReview}
        readNote={readNote}
      />
      <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-4">
        <FormField label="Cost of goods">
          <Input
            size="sm"
            type="number"
            min="0"
            step="0.01"
            inputMode="decimal"
            placeholder="0.00"
            value={details.cog}
            onChange={(event) => onChange({ cog: event.target.value })}
            onKeyDown={onInputKeyDown}
          />
        </FormField>
        <FormField label="Labels" className="sm:col-span-3">
          <Input
            size="sm"
            type="text"
            placeholder="To List, Bin 4"
            value={details.labels}
            onChange={(event) => onChange({ labels: event.target.value })}
            onKeyDown={onInputKeyDown}
          />
        </FormField>
      </div>
    </li>
  );
}

/** Turning a saved photo rotates visually right away and saves in the background, like the photo tray. */
function usePhotoRotate(convId: string, preloadFullId: string | null = null) {
  const queryClient = useQueryClient();
  return useOptimisticPhotoRotate({
    convId,
    preloadFullId,
    onSaved: (rotated) => {
      queryClient.setQueryData<ListingPhoto[]>(["photos", convId], (current) =>
        current?.map((photo) => (photo.id === rotated.id ? rotated : photo)),
      );
      void queryClient.invalidateQueries({ queryKey: ["conversations"] });
    },
    onError: (err: Error) => toastManager.add({ type: "error", title: "Could not rotate photo", description: err.message }),
  });
}

/** The listing's saved photos in order; a drop, turn or removal is saved straight away, like the photo tray. */
export function ReviewPhotos({
  convId,
  onZoom,
  onPhotoRemoved,
  removalDisabled,
  guardPhotoRemoval,
}: {
  convId: string;
  onZoom: (index: number) => void;
  onPhotoRemoved?: () => void;
  removalDisabled?: boolean;
  guardPhotoRemoval?: GuardPhotoRemoval;
}) {
  const queryClient = useQueryClient();
  const { data } = useQuery({
    queryKey: ["photos", convId],
    queryFn: ({ signal }) => api.conversations.photos(convId, undefined, { signal }),
  });
  const photos = data || [];
  const [dragId, setDragId] = useState<string | null>(null);
  const [dropId, setDropId] = useState<string | null>(null);
  const canReorder = photos.length > 1;

  const reorder = useMutation({
    mutationFn: (orderedIds: string[]) => api.conversations.reorderPhotos(convId, orderedIds),
    onMutate: async (orderedIds) => {
      await queryClient.cancelQueries({ queryKey: ["photos", convId] });
      const previous = queryClient.getQueryData<ListingPhoto[]>(["photos", convId]);
      if (previous) {
        const byId = new Map(previous.map((photo) => [photo.id, photo]));
        queryClient.setQueryData(
          ["photos", convId],
          orderedIds.map((id) => byId.get(id)).filter((photo): photo is ListingPhoto => Boolean(photo)),
        );
      }
      return { previous };
    },
    onError: (_err, _ids, context) => {
      if (context?.previous) queryClient.setQueryData(["photos", convId], context.previous);
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: ["photos", convId] });
      void queryClient.invalidateQueries({ queryKey: ["conversations"] });
    },
  });

  const rotate = usePhotoRotate(convId);
  const remove = useMutation({
    mutationFn: (photoId: string) => api.conversations.deletePhoto(convId, photoId),
    onSuccess: () => {
      onPhotoRemoved?.();
      void queryClient.invalidateQueries({ queryKey: ["photos", convId] });
      void queryClient.invalidateQueries({ queryKey: ["conversations"] });
    },
    onError: (err: Error) => toastManager.add({ type: "error", title: "Could not remove photo", description: err.message }),
  });

  const deletePhoto = async (photoId: string) => {
    try {
      await remove.mutateAsync(photoId);
    } catch {
      // The mutation shows the error. Let the dialog release its pending count.
    }
  };

  const resetDrag = () => {
    setDragId(null);
    setDropId(null);
  };

  const drop = (targetId: string) => {
    const sourceId = dragId;
    resetDrag();
    if (!sourceId || sourceId === targetId) return;
    const next = moveItem(
      photos,
      photos.findIndex((photo) => photo.id === sourceId),
      photos.findIndex((photo) => photo.id === targetId),
    );
    if (next !== photos) reorder.mutate(next.map((photo) => photo.id));
  };

  return (
    <div className="photo-strip">
      {photos.map((photo, index) => (
        <div
          key={photo.id}
          className={[
            "photo-thumb",
            canReorder ? "photo-thumb-reorderable" : "",
            dragId === photo.id ? "is-dragging" : "",
            dropId === photo.id ? "is-drop-target" : "",
          ].filter(Boolean).join(" ")}
          draggable={canReorder}
          title={canReorder ? "Drag to reorder, click to enlarge" : undefined}
          onClick={() => onZoom(index)}
          onDragStart={(event) => {
            event.dataTransfer.effectAllowed = "move";
            event.dataTransfer.setData("text/plain", photo.id);
            setDragId(photo.id);
          }}
          onDragOver={(event) => {
            if (!dragId || dragId === photo.id) return;
            event.preventDefault();
            event.stopPropagation();
            event.dataTransfer.dropEffect = "move";
            if (dropId !== photo.id) setDropId(photo.id);
          }}
          onDrop={(event) => {
            event.preventDefault();
            event.stopPropagation();
            drop(photo.id);
          }}
          onDragEnd={resetDrag}
        >
          <StudioImage
            src={photoThumbUrl(photo)}
            alt=""
            draggable={false}
            loading="lazy"
            decoding="async"
            style={rotate.turnsFor(photo.id) ? { transform: `rotate(${rotate.turnsFor(photo.id) * 90}deg)` } : undefined}
          />
          <PhotoThumbOverlay
            index={index}
            canRemove={canReorder}
            rotateDisabled={false}
            removeDisabled={removalDisabled || remove.isPending}
            onRotate={() => rotate.rotate(photo.id, 90)}
            onRemove={() => {
              if (removalDisabled || remove.isPending) return;
              if (guardPhotoRemoval) void guardPhotoRemoval(() => deletePhoto(photo.id));
              else void deletePhoto(photo.id);
            }}
          />
        </div>
      ))}
    </div>
  );
}

/** One saved photo enlarged, with the same turn buttons as the photo tray's. */
function ReviewZoom({
  convId,
  index,
  onStep,
  onClose,
}: {
  convId: string;
  index: number;
  onStep: (index: number) => void;
  onClose: () => void;
}) {
  const { data } = useQuery({
    queryKey: ["photos", convId],
    queryFn: ({ signal }) => api.conversations.photos(convId, undefined, { signal }),
  });
  const photos = data || [];
  const photo = photos[index];
  const rotate = usePhotoRotate(convId, photo?.id ?? null);

  if (!photo) return null;
  return (
    <PhotoZoom
      urls={photos.map((item) => item.url)}
      index={index}
      turns={rotate.turnsFor(photo.id)}
      rotating={false}
      onRotate={(degrees) => rotate.rotate(photo.id, degrees)}
      onStep={onStep}
      onClose={onClose}
    />
  );
}
