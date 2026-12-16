import { useWorkspaceRuntime } from "../app/runtime";
/**
 * The photos and video at the top of one marketplace's form, laid out like
 * Vendoo's Photo Manager and the marketplaces' own forms: the tiles it sends
 * in order, then the item photos it leaves off. Photos and a video are added
 * the same way, by dropping or choosing files, and a video only where the
 * marketplace takes one.
 */
import * as React from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ImagePlusIcon, PlayIcon, PlusIcon, RotateCcwIcon, XIcon } from "lucide-react";
import { api } from "../api/client";
import { videoProblem, type ListingVideo } from "../api/listingVideos";
import type { ListingData, ListingPhoto } from "../api/types";
import { cn } from "../lib/utils";
import { cloneListing, formFieldText, getListingEditorValue, setListingEditorValue } from "../listingPaths";
import { COVER_LIMIT, formPhotos, isVideoFile, pastSlots, pickedIds, videoRuleText, withPick, withoutPick } from "../marketplaceMedia";
import { dragHasFiles, isImageFile, moveItem } from "../photoDrop";
import { InspectorSection } from "./ListingFormControls";
import { marketplaceName } from "./marketplaceNames";
import { PhotoEditorDialog, usePhotoStudioPending } from "./PhotoEditorDialog";
import { PhotoLightbox, PhotoStrip, PhotoThumb } from "./PhotoThumbs";
import { useOptimisticPhotoRotate } from "./useOptimisticPhotoRotate";
import { SortablePhoto, SortablePhotos } from "./SortablePhotos";
import { useListingSessionActive } from "./listingSession";
import { DRAFT_ONLY_PHOTOS, useCanAddPhotos } from "./photoAdding";
import { photoThumbUrl } from "../photoThumb";
import { Button } from "./ui/button";

export function MarketplaceMedia({ convId, marketplace, listing, disabled, onChange, warnings = [], page }: {
  convId: string;
  marketplace: string;
  listing: ListingData;
  disabled?: boolean;
  onChange: (listing: ListingData) => void;
  /** What List would say about these photos, e.g. "You can add up to 8 photos." */
  warnings?: string[];
  /** Shown inside the marketplace's own form: its hint, slot captions, and file types. */
  page?: { hint?: string; slots?: string[]; accept?: string };
}) {
  const runtime = useWorkspaceRuntime();
  const queryClient = useQueryClient();
  const studioPending = usePhotoStudioPending(convId);
  const canEditPhotos = runtime.features.has("photo_edits") && !studioPending;
  const input = React.useRef<HTMLInputElement>(null);
  const [error, setError] = React.useState<string | null>(null);
  const [busy, setBusy] = React.useState(false);
  const [dropping, setDropping] = React.useState(false);
  const [previewId, setPreviewId] = React.useState<string | null>(null);
  const [editingId, setEditingId] = React.useState<string | null>(null);
  const [editingTab, setEditingTab] = React.useState<"crop" | "studio">("crop");
  const [adjustingPhoto, setAdjustingPhoto] = React.useState(false);
  const name = marketplaceName(marketplace);
  const ownKey = ["photos", convId, marketplace];
  const { data: item = [] } = useQuery({ queryKey: ["photos", convId], queryFn: ({ signal }) => api.conversations.photos(convId, undefined, { signal }) });
  const { data: own = [] } = useQuery({ queryKey: ownKey, queryFn: ({ signal }) => api.conversations.photos(convId, marketplace, { signal }) });
  const { data: rules } = useQuery({ queryKey: ["marketplace-media"], queryFn: api.marketplaceMedia.rules, staleTime: Infinity });
  const videoRules = runtime.features.has("listing_videos") ? rules?.video_rules?.[marketplace] : undefined;
  const { data: library } = useQuery({
    queryKey: ["listing-videos", convId], queryFn: () => api.listingVideos.list(convId), enabled: Boolean(videoRules),
  });
  const sessionActive = useListingSessionActive();
  const canAdd = useCanAddPhotos(convId);
  const { picked, unticked, custom } = formPhotos(listing, item, own, marketplace);
  const ids = picked.map((photo) => photo.id);
  const limit = rules?.photo_limits?.[marketplace];
  // The photos this form's page has no slot for, past the ones its captions draw.
  const late = pastSlots(picked.length, page?.slots, limit);
  const videoKey = `${marketplace}_specifics.videoId`;
  const videoId = videoRules ? formFieldText(getListingEditorValue(listing, videoKey)) : "";
  const video = library?.videos.find((entry) => entry.id === videoId);
  const otherVideos = videoRules ? (library?.videos || []).filter((entry) => entry.id !== videoId) : [];
  const locked = disabled || busy;
  const all = [...picked, ...unticked];
  const previewIndex = all.findIndex((photo) => photo.id === previewId);

  const editing = all.find((photo) => photo.id === editingId);

  // The pick the last change saved, so the answer about the photo this form no
  // longer sends can go away when the seller drags or adds that photo back.
  const [savedPick, setSavedPick] = React.useState<string[]>([]);
  const savePick = (next: ListingData) => {
    setSavedPick(pickedIds(next, marketplace));
    onChange(next);
  };
  const setPick = (next: string[]) => {
    if (!next.length) {
      setError(`${name} needs at least one photo.`);
      return;
    }
    setError(null);
    savePick(withPick(listing, marketplace, next, item));
  };
  const dropPick = (photoId: string) => savePick(withoutPick(listing, marketplace, photoId, item));
  // "Your cover photo is photo 9" is about a photo this form sent, so it goes
  // once the seller drags that photo back into the slots the page draws.
  const shown = warnings.filter((message) => {
    // The current photo selection owns this notice, including after local edits.
    if (message.startsWith(`${name} keeps `) && message.includes(" photos. The first ")) return false;
    const cover = COVER_LIMIT.exec(message);
    return !cover || !savedPick.length || (Number(cover[1]) <= picked.length && Number(cover[1]) >= picked.length - late.length + 1);
  });
  const withVideo = (base: ListingData, id: string) => {
    const updated = cloneListing(base);
    setListingEditorValue(updated, videoKey, id);
    return updated;
  };

  const addFiles = async (files: File[]) => {
    const images = files.filter((file) => isImageFile(file));
    const acceptedImages = page?.accept ? images.filter((file) => matchesAccept(file, page.accept!)) : images;
    const videos = videoRules ? files.filter((file) => isVideoFile(file)) : [];
    if (!acceptedImages.length && !videos.length) {
      setError(images.length && page?.accept
        ? `${name} takes JPEG or PNG photos.`
        : videoRules ? "Choose photos or a video." : `${name} takes photos only, not video.`);
      return;
    }
    setBusy(true);
    setError(null);
    const problems: string[] = [];
    try {
      let updated = listing;
      if (images.length > acceptedImages.length) problems.push(`${name} takes JPEG or PNG photos.`);
      if (acceptedImages.length) {
        try {
          const result = await api.conversations.uploadPhotos(convId, acceptedImages, marketplace);
          problems.push(...(result.errors || []));
          if (result.photos.length) {
            updated = withPick(updated, marketplace, [...ids, ...result.photos.map((photo) => photo.id)], item);
            setSavedPick(pickedIds(updated, marketplace));
          }
        } finally {
          await queryClient.invalidateQueries({ queryKey: ownKey });
          void queryClient.invalidateQueries({ queryKey: ["native-preflight", convId] });
        }
      }
      if (videos.length) {
        if (videos.length > 1) problems.push(`${name} takes one video. Only ${videos[0].name} was added.`);
        const uploaded = await api.listingVideos.upload(convId, videos[0]);
        await queryClient.invalidateQueries({ queryKey: ["listing-videos", convId] });
        const problem = videoProblem(uploaded, videoRules);
        if (problem) problems.push(problem);
        else updated = withVideo(updated, uploaded.id);
      }
      if (updated !== listing) onChange(updated);
    } catch (err) {
      problems.push(err instanceof Error ? err.message : "Upload failed");
    } finally {
      setBusy(false);
      setError(problems.length ? problems.join(" ") : null);
      if (input.current) input.current.value = "";
    }
  };

  const deleteOwn = async (photo: ListingPhoto) => {
    setBusy(true);
    try {
      await api.conversations.deletePhoto(convId, photo.id);
      if (ids.includes(photo.id)) savePick(withPick(listing, marketplace, ids.filter((id) => id !== photo.id), item));
      await queryClient.invalidateQueries({ queryKey: ownKey });
      void queryClient.invalidateQueries({ queryKey: ["native-preflight", convId] });
      void queryClient.invalidateQueries({ queryKey: ["listing", convId] });
    } catch (err) {
      setError(err instanceof Error ? err.message : "The photo could not be deleted.");
    } finally {
      setBusy(false);
    }
  };

  const deleteVideo = async (entry: ListingVideo) => {
    setBusy(true);
    try {
      await api.listingVideos.delete(convId, entry.id);
      await queryClient.invalidateQueries({ queryKey: ["listing-videos", convId] });
    } catch (err) {
      setError(err instanceof Error ? err.message : "The video could not be deleted.");
    } finally {
      setBusy(false);
    }
  };

  const replacePhoto = (changed: ListingPhoto) => {
    queryClient.setQueriesData<ListingPhoto[]>(
      { queryKey: ["photos", convId] },
      (current) => current?.map((photo) => (photo.id === changed.id ? changed : photo)),
    );
    void queryClient.invalidateQueries({ queryKey: ["conversations"] });
    void queryClient.invalidateQueries({ queryKey: ["native-preflight", convId] });
    void queryClient.invalidateQueries({ queryKey: ["listing", convId] });
  };

  const photoRotate = useOptimisticPhotoRotate({
    convId,
    preloadFullId: previewId,
    onSaved: replacePhoto,
    onError: (err) => setError(err.message || "Could not change this photo"),
  });

  const adjustPhoto = async (photoId: string, degrees: 90 | -90 | null) => {
    setError(null);
    if (degrees !== null) {
      if (adjustingPhoto) return;
      photoRotate.rotate(photoId, degrees);
      return;
    }
    if (adjustingPhoto || photoRotate.isPending(photoId)) return;
    setAdjustingPhoto(true);
    try {
      const reset = await api.conversations.resetPhoto(convId, photoId);
      replacePhoto(reset);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not change this photo");
    } finally {
      setAdjustingPhoto(false);
    }
  };

  const onStripDragOver = (event: React.DragEvent) => {
    if (!dragHasFiles(event.dataTransfer) || locked || !canAdd) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "copy";
    if (!dropping) setDropping(true);
  };
  const onStripDrop = (event: React.DragEvent) => {
    setDropping(false);
    if (!dragHasFiles(event.dataTransfer)) return;
    // Handled here, so the window's drop does not add them to the item's photos.
    event.preventDefault();
    // A hosted listing past draft says why beside its photos instead.
    if (locked || !canAdd) return;
    void addFiles(Array.from(event.dataTransfer.files || []));
  };

  const reorderable = !locked && picked.length > 1;
  // A phone cannot drop files.
  const touchScreen = typeof window !== "undefined" && Boolean(window.matchMedia?.("(hover: none)").matches);
  const leaveOff = (photo: ListingPhoto, index: number) => (custom || late.includes(index) ? dropPick(photo.id) : setPick(ids.filter((id) => id !== photo.id)));
  const movePick = (from: number, to: number) => {
    const next = moveItem(ids, from, to);
    if (next !== ids) setPick(next);
  };
  const thumbs = picked.map((photo, index) => {
    const overLimit = limit !== undefined && index >= limit;
    const slot = page?.slots?.[index];
    const thumb = <SortablePhoto key={photo.id} id={photo.id} disabled={!reorderable}>
      {(dragging) => <PhotoThumb
        url={photoThumbUrl(photo)}
        index={index}
        turns={photoRotate.turnsFor(photo.id)}
        reorderable={reorderable}
        dragging={dragging}
        className={cn(overLimit && "opacity-50")}
        badge={overLimit ? "Not sent" : photo.marketplace ? name : undefined}
        title={overLimit
          ? `${name} keeps ${limit} photos; this one is not sent.`
          : late.includes(index)
            ? `Not on ${name}'s page anywhere: drag it into one of its slots.`
            : touchScreen ? "Press and hold, then drag to set the order on this form" : "Drag to set the order on this form"}
        onOpen={() => setPreviewId(photo.id)}
        // The pick only holds the photos the seller chose, so leaving one of the
        // item's own photos off this form says so, for the photo or for the last slots.
        onRemove={locked ? undefined : () => leaveOff(photo, index)}
        removeLabel={`Leave photo ${index + 1} off ${name}`}
        controlsInViewerOnTouch
      />}
    </SortablePhoto>;
    return slot ? <SlotCaption key={photo.id} caption={slot}>{thumb}</SlotCaption> : thumb;
  });
  const sortedThumbs = <SortablePhotos ids={ids} onMove={movePick}>{thumbs}</SortablePhotos>;
  // The page's empty slots keep their captions after the photos, up to its limit.
  const emptySlots = (page?.slots ?? []).slice(picked.length);
  const notes = <>
    {limit !== undefined && picked.length > limit && <p role="status" className="text-xs text-warning-foreground">
      {name} keeps {limit} photos. The first {limit} of {picked.length} are sent. Leave some off or drag the ones you want first.
    </p>}
    {shown.map((message) => <p key={message} role="status" className="text-warning-foreground text-xs">{message}</p>)}
  </>;

  if (!sessionActive) return null;

  const addTile = canAdd && (
    <button type="button" disabled={locked} onClick={() => input.current?.click()}
      className="flex size-16 shrink-0 items-center justify-center rounded-lg border border-dashed text-muted-foreground hover:border-ring/60 disabled:opacity-50"
      aria-label={videoRules ? `Add photos or a video to ${name}` : `Add photos to ${name}`}
      title={videoRules ? "Drop or choose photos or a video" : "Drop or choose photos"}>
      <PlusIcon className="size-4" />
    </button>
  );
  const draftOnly = !canAdd && <p className="text-xs text-muted-foreground">{DRAFT_ONLY_PHOTOS}</p>;
  const fileInput = canAdd && <input ref={input} type="file" multiple hidden aria-label={`Add photos${videoRules ? " or a video" : ""} to ${name}`}
    accept={page?.accept ?? (videoRules ? "image/*,video/*" : "image/*")}
    onChange={(event) => { if (event.target.files) void addFiles(Array.from(event.target.files)); }} />;
  const reset = custom && <Button variant="ghost" size="xs" disabled={locked} title="Send the item's photos in item order"
    onClick={() => setPick(item.map((photo) => photo.id))}>
    <RotateCcwIcon />
    Reset to item photos
  </Button>;

  const untickedTiles = <>
    {otherVideos.map((entry) => {
      const problem = videoProblem(entry, videoRules);
      return <VideoTile key={entry.id} video={entry} label={entry.original_filename} problem={problem} muted
        onAdd={locked || problem ? undefined : () => onChange(withVideo(listing, entry.id))}
        onRemove={locked ? undefined : () => void deleteVideo(entry)} removeLabel={`Delete video ${entry.original_filename}`} />;
    })}
    {unticked.map((photo) => <PhotoThumb
      key={photo.id}
      url={photoThumbUrl(photo)}
      index={all.indexOf(photo)}
      numbered={false}
      className="opacity-60"
      badge={photo.marketplace ? name : undefined}
      onOpen={() => setPreviewId(photo.id)}
      onAdd={locked ? undefined : () => setPick([...ids, photo.id])}
      addLabel={`Send this photo to ${name}`}
      onRemove={locked || studioPending || !photo.marketplace ? undefined : () => void deleteOwn(photo)}
      removeLabel={`Delete this ${name} photo`}
      controlsInViewerOnTouch
    />)}
  </>;
  const viewers = <>
    {previewIndex >= 0 && <PhotoLightbox
      urls={all.map((photo) => photo.url)}
      index={previewIndex}
      turns={photoRotate.turnsFor(all[previewIndex].id)}
      onStep={(next) => setPreviewId(all[next].id)}
      error={error}
      rotating={adjustingPhoto || photoRotate.isPending(all[previewIndex].id)}
      rotateDisabled={adjustingPhoto}
      onRotate={canEditPhotos ? (degrees) => void adjustPhoto(all[previewIndex].id, degrees) : undefined}
      onEdit={canEditPhotos ? () => { setEditingTab("crop"); setEditingId(all[previewIndex].id); setPreviewId(null); } : undefined}
      onStudio={runtime.features.has("photo_studio") && !studioPending ? () => { setEditingTab("studio"); setEditingId(all[previewIndex].id); setPreviewId(null); } : undefined}
      onRevert={canEditPhotos && all[previewIndex].edits ? () => void adjustPhoto(all[previewIndex].id, null) : undefined}
      onMove={previewIndex < picked.length && !locked ? (delta) => movePick(previewIndex, previewIndex + delta) : undefined}
      // A touch screen hides the tiles' remove buttons; the viewer offers it instead.
      onRemove={previewIndex < picked.length && !locked ? () => {
        leaveOff(picked[previewIndex], previewIndex);
        setPreviewId(null);
      } : undefined}
      removeLabel={`Leave off ${name}`}
      onClose={() => setPreviewId(null)}
    />}
    {editing && <PhotoEditorDialog key={editing.id} convId={convId} photo={editing} index={all.indexOf(editing)}
      photos={all} initialTab={editingTab}
      onSaved={(changed) => queryClient.setQueriesData<ListingPhoto[]>({ queryKey: ["photos", convId] },
        (current) => current?.map((photo) => photo.id === changed.id ? changed : photo))}
      onClose={(background) => { setPreviewId(background ? null : editing.id); setEditingId(null); }} />}
  </>;

  if (page) {
    return (
      <div data-marketplace-media={marketplace} onDragOver={onStripDragOver} onDragLeave={() => setDropping(false)} onDrop={onStripDrop}
        className={cn("min-w-0 space-y-2 rounded-lg", dropping && "ring-2 ring-ring")}>
        {page.hint && <p className="text-xs whitespace-pre-line text-muted-foreground">{page.hint}</p>}
        {draftOnly}
        {notes}
        <PhotoStrip>
          {video && <VideoTile video={video} label={`${name} video`} problem={videoProblem(video, videoRules)}
            onRemove={locked ? undefined : () => onChange(withVideo(listing, ""))} />}
          {sortedThumbs}
          {emptySlots.length
            ? emptySlots.map((caption, index) => <SlotCaption key={caption} caption={caption}>{index === 0 && addTile ? addTile : <EmptySlot />}</SlotCaption>)
            : addTile}
        </PhotoStrip>
        {videoId && library && !video && <p role="alert" className="text-xs text-destructive-foreground">The selected video is missing. Add another video or remove it.</p>}
        {fileInput}
        {(unticked.length > 0 || otherVideos.length > 0) && <div className="space-y-1">
          <p className="text-xs text-muted-foreground">Not on {name}. Add one back with +.</p>
          <PhotoStrip>{untickedTiles}</PhotoStrip>
        </div>}
        {reset}
        {error && <p role="alert" className="text-xs text-destructive-foreground">{error}</p>}
        {viewers}
      </div>
    );
  }

  return (
    <InspectorSection
      data-marketplace-media={marketplace}
      title="Photos"
      meta={`${Math.min(picked.length, limit ?? picked.length)}${limit ? ` of ${limit}` : ""} sent to ${name}${custom ? " · this form's own" : " · the item's photos"}`}
      actions={<>
        {reset}
        {canAdd && <Button variant="outline" size="xs" disabled={locked} onClick={() => input.current?.click()}>
          <ImagePlusIcon />
          {busy ? "Adding…" : videoRules ? "Add photos or video" : "Add photos"}
        </Button>}
        {fileInput}
      </>}
    >
      <div
        onDragOver={onStripDragOver}
        onDragLeave={() => setDropping(false)}
        onDrop={onStripDrop}
        className={cn("min-w-0 space-y-2 rounded-lg", dropping && "ring-2 ring-ring")}
      >
        <PhotoStrip>
          {video && <VideoTile video={video} label={`${name} video`} problem={videoProblem(video, videoRules)}
            onRemove={locked ? undefined : () => onChange(withVideo(listing, ""))} />}
          {videoId && library && !video && <p role="alert" className="text-xs text-destructive-foreground">The selected video is missing. Add another video or remove it.</p>}
          {sortedThumbs}
          {addTile}
        </PhotoStrip>
        {(unticked.length > 0 || otherVideos.length > 0) && <div className="space-y-1">
          <p className="text-xs text-muted-foreground">Not on {name}. Add one back with +.</p>
          <PhotoStrip>{untickedTiles}</PhotoStrip>
        </div>}
        <p className="text-xs text-muted-foreground">
          {limit ? `${name} takes up to ${limit} photos. ` : ""}
          {videoRules ? videoRuleText(videoRules) : ""}
          {custom ? " Photos added to the item later show here, left off, until you add them." : ""}
        </p>
        {draftOnly}
        {notes}
        {error && <p role="alert" className="text-xs text-destructive-foreground">{error}</p>}
      </div>
      {viewers}
    </InspectorSection>
  );
}

/**
 * Where the player reads a video. On the Mac that is Anteroom's own address; on
 * the web the video sits in the seller's private storage, which a <video> tag
 * cannot sign in to, so it plays from a short-lived link.
 */
function useVideoSource(video: ListingVideo): string | undefined {
  const runtime = useWorkspaceRuntime();
  const { data } = useQuery({
    queryKey: ["listing-video-link", video.id],
    queryFn: ({ signal }) => api.listingVideos.link(video.id, signal),
    enabled: runtime.hosted,
    // The link lasts 15 minutes; fetch a fresh one well before then.
    staleTime: 10 * 60_000,
    refetchInterval: 10 * 60_000,
  });
  return runtime.hosted ? data?.url : video.url;
}

function VideoTile({ video, label, problem, muted, onAdd, onRemove, removeLabel }: {
  video: ListingVideo;
  label: string;
  problem: string | null;
  muted?: boolean;
  onAdd?: () => void;
  onRemove?: () => void;
  removeLabel?: string;
}) {
  const source = useVideoSource(video);
  return (
    <div className={cn("group/thumb relative size-16 shrink-0 overflow-hidden rounded-lg border bg-muted", (muted || problem) && "opacity-60")}
      title={problem || `${video.original_filename} · ${video.duration_seconds.toFixed(1)} seconds`}>
      <video src={source} preload="metadata" muted playsInline aria-label={label} className="size-full object-cover" />
      <span className="pointer-events-none absolute bottom-0.5 left-0.5 flex items-center gap-0.5 rounded-sm bg-black/60 px-1 text-[9px] text-white/90 leading-3.5 tabular-nums">
        <PlayIcon className="size-2" />
        {video.duration_seconds.toFixed(0)}s
      </span>
      {problem && <span className="pointer-events-none absolute inset-x-0 top-0 bg-destructive/80 px-1 text-[9px] text-white leading-3.5">Not accepted</span>}
      {onAdd && <Button variant="overlay" size="icon-micro" className="absolute right-0.5 bottom-0.5" aria-label={`Use ${label}`} title="Use this video" onClick={onAdd}>
        <PlusIcon />
      </Button>}
      {onRemove && <Button variant="overlay" size="icon-micro" aria-label={removeLabel ?? `Remove ${label}`} title={removeLabel ?? "Remove video"}
        className="absolute top-0.5 right-0.5 opacity-0 transition-opacity focus-visible:opacity-100 group-hover/thumb:opacity-100 pointer-coarse:opacity-100"
        onClick={onRemove}>
        <XIcon />
      </Button>}
    </div>
  );
}

/** The page's caption under a photo slot, such as Depop's Cover photo and Front. */
function SlotCaption({ caption, children }: { caption: string; children: React.ReactNode }) {
  return (
    <div className="flex shrink-0 flex-col items-center gap-1">
      {children}
      <span className="max-w-16 truncate text-[10px] text-muted-foreground">{caption}</span>
    </div>
  );
}

function EmptySlot() {
  return <div aria-hidden className="size-16 shrink-0 rounded-lg border border-dashed opacity-60" />;
}

/** The photo area's file dialog filter. An empty browser type still matches a listed extension. */
function matchesAccept(file: File, accept: string): boolean {
  const type = (file.type || "").toLowerCase();
  const name = (file.name || "").toLowerCase();
  return accept.split(",").some((rule) => {
    const token = rule.trim().toLowerCase();
    if (!token) return false;
    if (token.endsWith("/*")) return type.startsWith(token.slice(0, -1));
    if (token.startsWith(".")) return name.endsWith(token);
    if (type === token) return true;
    if (token === "image/jpeg") return type === "image/jpg" || name.endsWith(".jpg") || name.endsWith(".jpeg");
    if (token === "image/png") return name.endsWith(".png");
    return false;
  });
}
