import { PhotoLoadFailure, StudioImage } from "./StudioImage";
/**
 * Photo thumbnails and the enlarged photo view, shared by the photo tray and
 * the regenerate review. The lightbox follows T3 Code's ExpandedImageDialog
 * (MIT, (c) 2026 T3 Tools Inc.): a media dialog with corner close, side
 * navigation and a caption line under the image.
 */
import { ArrowLeftIcon, ArrowRightIcon, ChevronLeftIcon, ChevronRightIcon, PlusIcon, RotateCcwIcon, RotateCwIcon, SlidersHorizontalIcon, SparklesIcon, Trash2Icon, Undo2Icon, XIcon } from "lucide-react";
import { useState, type ComponentProps, type KeyboardEvent } from "react";
import { cn } from "../lib/utils";
import { Button } from "./ui/button";
import { Dialog, DialogPopup, DialogTitle } from "./ui/dialog";
import { Skeleton } from "./ui/skeleton";
import { GlassButton } from "./liquid-glass/glass-button";
import { GlassButtonGroup, GlassButtonGroupItem, GlassButtonGroupSeparator, GlassButtonGroupText } from "./liquid-glass/glass-button-group";

const QUARTER_TURN_CLASS = ["", "rotate-90", "rotate-180", "-rotate-90"] as const;

/** An image that holds its box and shows a skeleton until it has loaded. */
export function LazyImage({ src, alt = "", className, imgClassName }: {
  src: string;
  alt?: string;
  className?: string;
  imgClassName?: string;
}) {
  const [loadedSrc, setLoadedSrc] = useState<string | null>(null);
  // Once a tile has shown an image, keep it visible across URL swaps (such as
  // replacing a rotated photo with its preloaded version) so it does not flash.
  const loaded = loadedSrc !== null;
  return (
    <span className={cn("relative block overflow-hidden", className)}>
      {!loaded ? <Skeleton className="absolute inset-0 rounded-none" aria-hidden="true" /> : null}
      <StudioImage
        src={src}
        alt={alt}
        loading="lazy"
        decoding="async"
        draggable={false}
        onLoad={() => setLoadedSrc(src)}
        onError={() => setLoadedSrc(src)}
        className={cn(
          "pointer-events-none size-full select-none object-cover transition-opacity duration-200 [-webkit-user-drag:none]",
          loaded ? "opacity-100" : "opacity-0",
          imgClassName,
        )}
      />
    </span>
  );
}

/** One 64px square thumbnail with its number, rotate and remove controls. */
export function PhotoThumb({
  url,
  index,
  turns = 0,
  reorderable,
  dragging,
  dropTarget,
  onOpen,
  onRotate,
  rotating,
  onRemove,
  removeLabel,
  removing,
  onAdd,
  addLabel,
  badge,
  numbered = true,
  controlsTabbable = true,
  controlsInViewerOnTouch = false,
  className,
  ...props
}: Omit<ComponentProps<"div">, "onClick"> & {
  url: string;
  index: number;
  /** Optimistic quarter turns to display while a rotation is saving. */
  turns?: number;
  reorderable?: boolean;
  dragging?: boolean;
  dropTarget?: boolean;
  onOpen: () => void;
  onRotate?: () => void;
  rotating?: boolean;
  onRemove?: () => void;
  removeLabel?: string;
  removing?: boolean;
  /** Puts a photo left off a marketplace form back on it. */
  onAdd?: () => void;
  addLabel?: string;
  /** A short note in the corner, such as a marketplace's limit leaving the photo off. */
  badge?: string;
  /** Show the photo's place in the send order; off for photos that are not sent. */
  numbered?: boolean;
  controlsTabbable?: boolean;
  /** On a touch screen, leave rotate and delete to the viewer a tap opens, where a stray tap cannot hit them. */
  controlsInViewerOnTouch?: boolean;
}) {
  const number = index + 1;
  const quarter = ((turns % 4) + 4) % 4;
  const overlayTouch = controlsInViewerOnTouch ? "pointer-coarse:hidden" : "pointer-coarse:opacity-100";
  return (
    <div
      className={cn(
        "group/thumb relative size-16 shrink-0 select-none overflow-hidden rounded-lg border bg-muted transition-[opacity,box-shadow,border-color] hover:border-ring/60",
        reorderable && "cursor-grab",
        dragging && "cursor-grabbing opacity-40",
        dropTarget && "border-ring ring-2 ring-ring",
        className,
      )}
      {...props}
    >
      <div
        role="button"
        tabIndex={0}
        aria-label={`View photo ${number} enlarged`}
        className="size-full rounded-[inherit] outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
        onClick={onOpen}
        onKeyDown={(event) => {
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            onOpen();
          }
        }}
      >
        <LazyImage
          src={url}
          className="size-full"
          imgClassName={cn(quarter !== 0 && "transition-transform duration-150", QUARTER_TURN_CLASS[quarter])}
        />
      </div>
      {numbered ? (
        <span className="pointer-events-none absolute bottom-0.5 left-0.5 rounded-sm bg-black/60 px-1 font-mono text-[10px] text-white leading-3.5 tabular-nums">
          {String(number).padStart(2, "0")}
        </span>
      ) : null}
      {badge ? (
        <span className="pointer-events-none absolute right-0.5 bottom-0.5 rounded-sm bg-black/70 px-1 text-[9px] text-white leading-3.5">
          {badge}
        </span>
      ) : null}
      {onAdd ? (
        <Button
          variant="overlay"
          size="icon-micro"
          tabIndex={controlsTabbable ? undefined : -1}
          className="absolute right-0.5 bottom-0.5"
          aria-label={addLabel ?? `Add photo ${number}`}
          title={addLabel ?? "Add photo"}
          onClick={(event) => {
            event.stopPropagation();
            onAdd();
          }}
        >
          <PlusIcon />
        </Button>
      ) : null}
      {onRotate ? (
        <Button
          variant="overlay"
          size="icon-micro"
          tabIndex={controlsTabbable ? undefined : -1}
          className={cn("absolute top-0.5 left-0.5 opacity-0 transition-opacity focus-visible:opacity-100 group-hover/thumb:opacity-100", overlayTouch)}
          aria-label={`Rotate photo ${number} right`}
          title="Rotate right"
          disabled={rotating}
          onClick={(event) => {
            event.stopPropagation();
            onRotate();
          }}
        >
          <RotateCwIcon />
        </Button>
      ) : null}
      {onRemove ? (
        <Button
          variant="overlay"
          size="icon-micro"
          tabIndex={controlsTabbable ? undefined : -1}
          className={cn("absolute top-0.5 right-0.5 opacity-0 transition-opacity hover:text-white focus-visible:opacity-100 group-hover/thumb:opacity-100", overlayTouch)}
          aria-label={removeLabel ?? `Delete photo ${number}`}
          title={removeLabel ? "Remove photo" : "Delete photo"}
          disabled={removing}
          onClick={(event) => {
            event.stopPropagation();
            onRemove();
          }}
        >
          <XIcon />
        </Button>
      ) : null}
    </div>
  );
}

/** Horizontal, scrollable row of thumbnails. */
export function PhotoStrip({ className, ...props }: ComponentProps<"div">) {
  return <div className={cn("flex gap-1.5 overflow-x-auto pb-1", className)} {...props} />;
}

/** One photo enlarged: arrows step, the corner button closes, rotate turns it. */
export function PhotoLightbox({
  urls,
  index,
  turns = 0,
  rotating = false,
  rotateDisabled = false,
  onRotate,
  onEdit,
  onStudio,
  onRevert,
  error,
  onStep,
  onMove,
  onRemove,
  removeLabel = "Delete",
  removing = false,
  onClose,
}: {
  urls: string[];
  index: number;
  /** Quarter turns to show a photo by when the turn is not in the file yet. */
  turns?: number;
  /** True while a turn or revert is saving; blocks Edit/Revert/AI Studio until settled. */
  rotating?: boolean;
  /** Disables the rotate buttons themselves (e.g. while reverting to original). */
  rotateDisabled?: boolean;
  onRotate?: (degrees: 90 | -90) => void;
  /** Opens the editor: crop, adjust, markup. */
  onEdit?: () => void;
  /** Opens the editor on AI Studio. */
  onStudio?: () => void;
  /** Restores the kept upload for a photo with saved changes. */
  onRevert?: () => void;
  /** Keep operation failures visible while the modal hides the photo tray. */
  error?: string | null;
  onStep: (index: number) => void;
  /** Moves the photo without dragging it (WCAG 2.2, 2.5.7 Dragging Movements). */
  onMove?: (delta: -1 | 1) => void;
  /** Touch screens hide the tiles' remove buttons, so the viewer offers it instead. */
  onRemove?: () => void;
  removeLabel?: string;
  removing?: boolean;
  onClose: () => void;
}) {
  const step = (delta: number) => onStep((index + delta + urls.length) % urls.length);
  const quarter = ((turns % 4) + 4) % 4;
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.defaultPrevented || urls.length < 2) return;
    if (event.key === "ArrowLeft") {
      event.preventDefault();
      step(-1);
    }
    if (event.key === "ArrowRight") {
      event.preventDefault();
      step(1);
    }
  };

  return (
    <Dialog open onOpenChange={(open) => { if (!open) onClose(); }}>
      <DialogPopup
        variant="media"
        showCloseButton={false}
        bottomStickOnMobile={false}
        className="row-start-1 h-full max-h-[92vh] w-[92vw] max-w-[92vw] items-center justify-center overflow-visible"
        aria-label={`Photo ${index + 1} of ${urls.length}`}
        onKeyDown={onKeyDown}
        onClick={(event) => {
          if (event.target === event.currentTarget) onClose();
        }}
      >
        <DialogTitle className="sr-only">Photo {index + 1} of {urls.length}</DialogTitle>
        <GlassButton
          size="md"
          material="tinted"
          className="absolute top-0 right-0 z-20 w-10 !px-0 bg-zinc-900/80 text-white"
          aria-label="Close"
          icon={<XIcon />}
          onClick={onClose}
        />
        {urls.length > 1 && (
          <GlassButton
            size="md"
            material="tinted"
            className="absolute top-1/2 left-0 z-20 w-10 -translate-y-1/2 !px-0 bg-zinc-900/80 text-white"
            aria-label="Previous photo"
            icon={<ChevronLeftIcon />}
            onClick={() => step(-1)}
          />
        )}
        <div className="relative isolate z-10 flex max-h-full max-w-[calc(92vw-96px)] flex-col items-center">
          <StudioImage
            src={urls[index]}
            alt={`Photo ${index + 1}`}
            className={cn(
              "max-h-[76vh] w-auto max-w-full rounded-xl border border-border/70 object-contain shadow-2xl",
              quarter !== 0 && "transition-transform duration-150",
              QUARTER_TURN_CLASS[quarter],
              quarter % 2 === 1 && "max-h-[calc(92vw-96px)] max-w-[76vh]",
            )}
            onClick={onClose}
            renderError={(failure) => <PhotoLoadFailure {...failure} />}
          />
          <div className="mt-3 flex flex-wrap items-center justify-center gap-2.5">
            <GlassButtonGroup material="tinted" size="md" aria-label="Photo actions" className="bg-zinc-900/80 text-white">
              {onRotate && (
                <GlassButtonGroupItem onClick={() => onRotate(-90)} disabled={rotateDisabled} aria-label="Rotate left" title="Rotate left">
                  <RotateCcwIcon />
                </GlassButtonGroupItem>
              )}
              <GlassButtonGroupText className="font-mono text-xs tabular-nums" aria-live="polite">
                {String(index + 1).padStart(2, "0")} / {String(urls.length).padStart(2, "0")}
              </GlassButtonGroupText>
              {onRotate && (
                <GlassButtonGroupItem onClick={() => onRotate(90)} disabled={rotateDisabled} aria-label="Rotate right" title="Rotate right">
                  <RotateCwIcon />
                </GlassButtonGroupItem>
              )}
              {(onEdit || onRevert) && <GlassButtonGroupSeparator />}
              {onEdit && (
                <GlassButtonGroupItem onClick={onEdit} disabled={rotating} aria-label="Edit photo" title="Edit photo">
                  <SlidersHorizontalIcon />
                </GlassButtonGroupItem>
              )}
              {onRevert && (
                <GlassButtonGroupItem onClick={onRevert} disabled={rotating} aria-label="Revert to original" title="Revert to original">
                  <Undo2Icon />
                </GlassButtonGroupItem>
              )}
            </GlassButtonGroup>
            {onStudio && (
              <GlassButton
                material="tinted"
                size="md"
                className="bg-zinc-900 text-white"
                icon={<SparklesIcon />}
                onClick={onStudio}
                disabled={rotating}
                aria-label="AI Studio"
                title="AI Studio"
              >
                AI Studio
              </GlassButton>
            )}
          </div>
          {error && <p role="alert" className="mt-2 max-w-full rounded-lg bg-background px-3 py-2 text-center text-destructive-foreground text-sm">{error}</p>}
          {onMove || onRemove ? (
            // Earlier and Later show everywhere: dragging is never the only way to reorder.
            // Remove is for touch only; the desktop uses the tiles' own buttons.
            <div className="mt-3 flex items-center gap-2">
              {onMove && urls.length > 1 ? (
                <>
                  <Button variant="outline" size="sm" disabled={index === 0} onClick={() => onMove(-1)}>
                    <ArrowLeftIcon />
                    Earlier
                  </Button>
                  <Button variant="outline" size="sm" disabled={index === urls.length - 1} onClick={() => onMove(1)}>
                    Later
                    <ArrowRightIcon />
                  </Button>
                </>
              ) : null}
              {onRemove ? (
                <Button variant="destructive-outline" size="sm" className="hidden pointer-coarse:inline-flex" disabled={removing} onClick={onRemove}>
                  <Trash2Icon />
                  {removeLabel}
                </Button>
              ) : null}
            </div>
          ) : null}
        </div>
        {urls.length > 1 && (
          <GlassButton
            size="md"
            material="tinted"
            className="absolute top-1/2 right-0 z-20 w-10 -translate-y-1/2 !px-0 bg-zinc-900/80 text-white"
            aria-label="Next photo"
            icon={<ChevronRightIcon />}
            onClick={() => step(1)}
          />
        )}
      </DialogPopup>
    </Dialog>
  );
}
