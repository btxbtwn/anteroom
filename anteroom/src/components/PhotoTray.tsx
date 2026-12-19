import { useWorkspaceRuntime } from "../app/runtime";
import React, { useRef, useState } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { refreshInventory } from "../api/inventoryRefresh";
import { groupImageFilesByFolder, imageFilesFromTransfer, moveItem, type PhotoFolderGroup } from "../photoDrop";
import type { ListingPhoto } from "../api/types";
import { toastManager } from "./ui/toast";
import { BulkUploadDialog } from "./BulkUploadDialog";
import { InspectorSection } from "./ListingFormControls";
import { PhotoEditorDialog, usePhotoStudioPending } from "./PhotoEditorDialog";
import { PhotoLightbox, PhotoStrip, PhotoThumb } from "./PhotoThumbs";
import { useOptimisticPhotoRotate } from "./useOptimisticPhotoRotate";
import { SortablePhoto, SortablePhotos } from "./SortablePhotos";
import { useListingSessionActive } from "./listingSession";
import { DRAFT_ONLY_PHOTOS, useCanAddPhotos } from "./photoAdding";
import { photoThumbUrl } from "../photoThumb";
import { Button } from "./ui/button";
import { FolderPlusIcon, ImagePlusIcon } from "lucide-react";
import {
  createBulkPhotoListings,
  type BulkListingUploadResult,
  type BulkUploadDefaults,
  type BulkUploadItem,
} from "../bulkPhotoUpload";

interface Props {
  convId: string;
  /** When a folder pick expands into several item folders, App can focus the first draft and discard a blank origin draft. */
  onBulkListingsCreated?: (listings: BulkListingUploadResult[], generate: boolean, originConvId?: string) => void;
  onBulkListingCreated?: (listing: BulkListingUploadResult, generate: boolean, originConvId?: string) => void;
}

export function PhotoTray({ convId, onBulkListingsCreated, onBulkListingCreated }: Props) {
  const runtime = useWorkspaceRuntime();
  const queryClient = useQueryClient();
  const studioPending = usePhotoStudioPending(convId);
  const canEditPhotos = runtime.features.has("photo_edits") && !studioPending;
  const fileInputRef = useRef<HTMLInputElement>(null);
  const folderInputRef = useRef<HTMLInputElement>(null);
  const [uploading, setUploading] = useState(false);
  const [dragActive, setDragActive] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [previewState, setPreviewState] = useState<{ convId: string; id: string | null }>({ convId, id: null });
  const previewId = previewState.convId === convId ? previewState.id : null;
  const setPreviewId = (id: string | null) => setPreviewState({ convId, id });
  const [editingState, setEditingState] = useState<{ convId: string; value: { id: string; tab: "crop" | "studio" } | null }>({ convId, value: null });
  const editing = editingState.convId === convId ? editingState.value : null;
  const setEditing = (value: { id: string; tab: "crop" | "studio" } | null) => setEditingState({ convId, value });
  const editingId = editing?.id ?? null;
  const [pendingBulkGroups, setPendingBulkGroups] = useState<PhotoFolderGroup[] | null>(null);

  const { data: photos } = useQuery({
    queryKey: ["photos", convId],
    queryFn: ({ signal }) => api.conversations.photos(convId, undefined, { signal }),
  });

  const [deletingId, setDeletingId] = useState<string | null>(null);
  const deleteMutation = useMutation({
    mutationFn: (photoId: string) => api.conversations.deletePhoto(convId, photoId),
    onMutate: (photoId) => {
      setDeletingId(photoId);
      setUploadError(null);
    },
    onError: (err: Error) => setUploadError(err.message || "Could not remove the photo. Try again."),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["photos", convId] });
      queryClient.invalidateQueries({ queryKey: ["native-preflight", convId] });
      queryClient.invalidateQueries({ queryKey: ["listing", convId] });
      // The sidebar thumbnail comes from the conversation list's cover photo.
      queryClient.invalidateQueries({ queryKey: ["conversations"] });
    },
    onSettled: () => setDeletingId(null),
  });
  const requestDelete = (photoId: string, options?: Parameters<typeof deleteMutation.mutate>[1]) => {
    if (deletingId === photoId || (deleteMutation.isPending && deleteMutation.variables === photoId)) return;
    setDeletingId(photoId);
    deleteMutation.mutate(photoId, options);
  };

  // A rotation or edit keeps the photo's ID and serves a new file under a new URL.
  const replacePhoto = (changed: ListingPhoto) => {
    queryClient.setQueryData<ListingPhoto[]>(["photos", convId], (current) =>
      current?.map((photo) => (photo.id === changed.id ? changed : photo)),
    );
    void queryClient.invalidateQueries({ queryKey: ["listing", convId] });
    refreshInventory(queryClient);
  };

  const photoRotate = useOptimisticPhotoRotate({
    convId,
    preloadFullId: previewId,
    onSaved: replacePhoto,
    onError: (err) => setUploadError(err.message || "Could not change this photo"),
  });

  const resetPhotoMutation = useMutation({
    mutationFn: (photoId: string) => api.conversations.resetPhoto(convId, photoId),
    onSuccess: replacePhoto,
    onError: (err: Error) => setUploadError(err.message || "Could not change this photo"),
  });
  const adjustPhoto = (photoId: string, degrees: 90 | -90 | null) => {
    if (resetPhotoMutation.isPending) return;
    setUploadError(null);
    if (degrees === null) {
      if (photoRotate.isPending(photoId)) return;
      resetPhotoMutation.mutate(photoId);
    } else {
      photoRotate.rotate(photoId, degrees);
    }
  };

  const reorderMutation = useMutation({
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
    onError: (err: Error, _orderedIds, context) => {
      if (context?.previous) {
        queryClient.setQueryData(["photos", convId], context.previous);
      }
      setUploadError(err.message || "Reorder failed");
    },
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: ["photos", convId] });
      queryClient.invalidateQueries({ queryKey: ["native-preflight", convId] });
      queryClient.invalidateQueries({ queryKey: ["listing", convId] });
      queryClient.invalidateQueries({ queryKey: ["conversations"] });
    },
  });

  const previewIndex = photos?.findIndex((p) => p.id === previewId) ?? -1;
  const editingIndex = photos?.findIndex((p) => p.id === editingId) ?? -1;
  const editingPhoto = photos && editingIndex >= 0 ? photos[editingIndex] : null;
  const previewPhoto = photos && previewIndex >= 0 ? photos[previewIndex] : null;

  // A hidden listing tab stays mounted. Its photo tiles must not: each one
  // would keep a full-size decoded bitmap.
  const sessionActive = useListingSessionActive();
  const canAdd = useCanAddPhotos(convId);

  const canReorder = (photos?.length || 0) > 1;
  // A phone cannot drop files.
  const touchScreen = typeof window !== "undefined" && Boolean(window.matchMedia?.("(hover: none)").matches);

  const movePhoto = (from: number, to: number) => {
    if (!photos) return;
    const next = moveItem(photos, from, to);
    if (next === photos) return;
    setUploadError(null);
    reorderMutation.mutate(next.map((photo) => photo.id));
  };

  const resetInputs = () => {
    if (fileInputRef.current) fileInputRef.current.value = "";
    if (folderInputRef.current) folderInputRef.current.value = "";
  };

  const doBulkUpload = async (items: BulkUploadItem[], bulkDefaults: BulkUploadDefaults, generate: boolean) => {
    setUploading(true);
    setUploadError(null);
    try {
      const listings = await createBulkPhotoListings(items, bulkDefaults, api.conversations, {
        onListing: onBulkListingCreated
          ? (listing) => { onBulkListingCreated(listing, generate, convId); }
          : undefined,
      });
      const createdIds = listings.flatMap((listing) => (listing.convId ? [listing.convId] : []));
      const errors = listings.flatMap((listing) => listing.errors);
      const totalPhotos = listings.reduce((sum, listing) => sum + listing.count, 0);
      await Promise.all(createdIds.map((id) => (
        queryClient.invalidateQueries({ queryKey: ["photos", id] })
      )));
      onBulkListingsCreated?.(listings, onBulkListingCreated ? false : generate, convId);
      queryClient.invalidateQueries({ queryKey: ["conversations"] });
      const title = `Started ${createdIds.length} listings`;
      const description = `Added ${totalPhotos} photo${totalPhotos === 1 ? "" : "s"} from separate folders.`;
      if (errors.length) {
        setUploadError(errors.join("; "));
        toastManager.add({ type: "error", title, description: errors.join("; ") });
      } else {
        toastManager.add({ type: "success", title, description });
      }
    } catch (err) {
      setUploadError(err instanceof Error ? err.message : "Upload failed");
    } finally {
      setUploading(false);
    }
  };

  const doUpload = async (fileList: FileList | File[]) => {
    const files = Array.from(fileList);
    if (!files.length) return;
    const groups = groupImageFilesByFolder(files);
    if (groups.length > 1) {
      // The dialog decides; the inputs reset now so picking the same folder again still fires.
      setPendingBulkGroups(groups);
      resetInputs();
      return;
    }
    setUploading(true);
    setUploadError(null);
    try {
      const only = groups[0]?.files || files;
      const result = await api.conversations.uploadPhotos(convId, only);
      const errors = result.errors || [];
      if (errors.length) {
        setUploadError(errors.join("; "));
      }
    } catch (err) {
      setUploadError(err instanceof Error ? err.message : "Upload failed");
    } finally {
      await queryClient.invalidateQueries({ queryKey: ["photos", convId] });
      queryClient.invalidateQueries({ queryKey: ["native-preflight", convId] });
      queryClient.invalidateQueries({ queryKey: ["listing", convId] });
      queryClient.invalidateQueries({ queryKey: ["conversations"] });
      setUploading(false);
      resetInputs();
    }
  };

  if (!sessionActive) return null;

  return (
    <InspectorSection
      data-photo-tray=""
      title="Photos"
      meta={(() => {
        const count = photos?.length || 0;
        if (count === 0) return touchScreen || !canAdd ? undefined : "Drop photos anywhere";
        return `${count} ${count === 1 ? "photo" : "photos"}`;
      })()}
      actions={canAdd ? (
        <>
          <Button variant="outline" size="xs" onClick={() => fileInputRef.current?.click()} disabled={uploading}>
            <ImagePlusIcon />
            {uploading ? "Uploading…" : "Add Photos"}
          </Button>
          <Button
            variant="outline"
            size="xs"
            onClick={() => folderInputRef.current?.click()}
            disabled={uploading}
            title="Choose a folder of photos, or a parent folder of item folders for bulk drafts"
          >
            <FolderPlusIcon />
            Add Folder
          </Button>
          <input ref={fileInputRef} type="file" multiple accept="image/*" hidden onChange={(e) => { if (e.target.files) void doUpload(e.target.files); }} />
          <input
            ref={folderInputRef}
            type="file"
            multiple
            accept="image/*"
            hidden
            // Chromium/WebKit folder pick; React has no typed prop for these.
            {...({ webkitdirectory: "", directory: "" } as React.InputHTMLAttributes<HTMLInputElement>)}
            onChange={(e) => { if (e.target.files) void doUpload(e.target.files); }}
          />
        </>
      ) : undefined}
    >
      {!canAdd && <p className="text-xs text-muted-foreground">{DRAFT_ONLY_PHOTOS}</p>}
      {uploadError && <div role="alert" className="text-destructive-foreground text-xs">{uploadError}</div>}
      {photos && photos.length === 0 && canAdd && (
        <div
          data-photo-dropzone=""
          onDragOver={(event) => {
            if (!event.dataTransfer?.types?.includes("Files")) return;
            event.preventDefault();
            setDragActive(true);
          }}
          onDragLeave={() => setDragActive(false)}
          onDrop={(event) => {
            event.preventDefault();
            setDragActive(false);
            const transfer = event.dataTransfer;
            void imageFilesFromTransfer(transfer).then((files) => {
              if (files.length) void doUpload(files);
            });
          }}
          className={`flex flex-col items-center justify-center gap-3 rounded-xl border border-dashed px-4 py-6 text-center transition-colors ${
            dragActive ? "border-foreground/50 bg-accent/60" : "border-border bg-card/40 hover:bg-accent/30"
          }`}
        >
          <ImagePlusIcon aria-hidden="true" className="size-5 text-muted-foreground" />
          <p className="text-sm text-foreground">
            {touchScreen
              ? "Add product photos — Ant will draft your listing"
              : "Drop product photos here, or choose files — Ant will draft your listing"}
          </p>
          <div className="flex flex-wrap items-center justify-center gap-2">
            <Button type="button" size="xs" variant="default" disabled={uploading} onClick={() => fileInputRef.current?.click()}>
              <ImagePlusIcon />
              {uploading ? "Uploading…" : "Choose photos"}
            </Button>
            {!touchScreen ? (
              <Button type="button" size="xs" variant="outline" disabled={uploading} onClick={() => folderInputRef.current?.click()}>
                <FolderPlusIcon />
                Choose folder
              </Button>
            ) : null}
          </div>
        </div>
      )}
      {photos && photos.length > 0 && (
        <PhotoStrip className="gap-2">
          <SortablePhotos ids={photos.map((p) => p.id)} onMove={movePhoto}>
            {photos.map((p, i) => (
              <SortablePhoto key={p.id} id={p.id} disabled={!canReorder}>
                {(dragging) => (
                  <PhotoThumb
                    className="size-30 sm:size-34"
                    url={photoThumbUrl(p)}
                    index={i}
                    turns={photoRotate.turnsFor(p.id)}
                    reorderable={canReorder}
                    dragging={dragging}
                    title={canReorder ? (touchScreen ? "Press and hold, then drag to set upload order" : "Drag to set upload order") : undefined}
                    onOpen={() => setPreviewId(p.id)}
                    onRotate={canEditPhotos ? () => adjustPhoto(p.id, 90) : undefined}
                    rotating={resetPhotoMutation.isPending && resetPhotoMutation.variables === p.id}
                    onRemove={studioPending ? undefined : () => requestDelete(p.id)}
                    removing={deletingId === p.id || (deleteMutation.isPending && deleteMutation.variables === p.id)}
                    controlsInViewerOnTouch
                  />
                )}
              </SortablePhoto>
            ))}
          </SortablePhotos>
        </PhotoStrip>
      )}
      {previewPhoto && photos ? (
        <PhotoLightbox
          urls={photos.map((photo) => photo.url)}
          index={previewIndex}
          turns={photoRotate.turnsFor(previewPhoto.id)}
          error={uploadError}
          rotating={resetPhotoMutation.isPending || photoRotate.isPending(previewPhoto.id)}
          rotateDisabled={resetPhotoMutation.isPending}
          onRotate={canEditPhotos ? (degrees) => adjustPhoto(previewPhoto.id, degrees) : undefined}
          onEdit={canEditPhotos ? () => {
            setEditing({ id: previewPhoto.id, tab: "crop" });
            setPreviewId(null);
          } : undefined}
          onStudio={runtime.features.has("photo_studio") && !studioPending ? () => {
            setEditing({ id: previewPhoto.id, tab: "studio" });
            setPreviewId(null);
          } : undefined}
          onRevert={canEditPhotos && previewPhoto.edits ? () => adjustPhoto(previewPhoto.id, null) : undefined}
          onStep={(next) => setPreviewId(photos[next].id)}
          onMove={(delta) => movePhoto(previewIndex, previewIndex + delta)}
          removing={deleteMutation.isPending && deleteMutation.variables === previewPhoto.id}
          onRemove={studioPending ? undefined : () => {
            const removedId = previewPhoto.id;
            const removedIndex = previewIndex;
            deleteMutation.mutate(removedId, {
              onSuccess: () => {
                setPreviewState((current) => {
                  if (current.convId !== convId || current.id !== removedId) return current;
                  const latest = queryClient.getQueryData<ListingPhoto[]>(["photos", convId]) ?? photos;
                  const rest = latest.filter((photo) => photo.id !== removedId);
                  return {
                    convId,
                    id: rest.length ? rest[Math.min(removedIndex, rest.length - 1)].id : null,
                  };
                });
              },
            });
          }}
          onClose={() => setPreviewId(null)}
        />
      ) : null}
      {editingPhoto ? (
        <PhotoEditorDialog
          key={editingPhoto.id}
          convId={convId}
          photo={editingPhoto}
          index={editingIndex}
          photos={photos ?? undefined}
          initialTab={editing?.tab}
          onSaved={replacePhoto}
          onClose={(background) => {
            setPreviewId(background ? null : editingPhoto.id);
            setEditing(null);
          }}
        />
      ) : null}
      {pendingBulkGroups ? (
        <BulkUploadDialog
          groups={pendingBulkGroups}
          onCancel={() => setPendingBulkGroups(null)}
          onConfirm={(bulkDefaults, items, generate) => {
            setPendingBulkGroups(null);
            void doBulkUpload(items, bulkDefaults, generate);
          }}
        />
      ) : null}
    </InspectorSection>
  );
}
