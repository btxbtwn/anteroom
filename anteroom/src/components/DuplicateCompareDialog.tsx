import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowRightIcon,
  CheckIcon,
  ChevronLeftIcon,
  ChevronRightIcon,
  ImageIcon,
  RefreshCwIcon,
} from "lucide-react";
import { api } from "../api/client";
import { parseDuplicatePairKey, parseDuplicateReasons, type AttentionItem } from "../api/home";
import type { Conversation, ConversationSummary, ListingDocument, ListingPhoto } from "../api/types";
import { cn } from "../lib/utils";
import { photoThumbUrl } from "../photoThumb";
import { formatMoney } from "./analyticsFormat";
import { MarketplaceLogo } from "./MarketplaceLogo";
import { marketplaceName } from "./marketplaceNames";
import { displayCoverUrl } from "./sidebar/coverSrc";
import { ListingStatusLabel } from "./sidebar/ListingBits";
import { inventoryStatus, isHiddenImportedMarketplace, liveMarketplaces } from "./sidebar/listingStatus";
import { StudioImage } from "./StudioImage";
import { Alert } from "./ui/alert";
import { Badge } from "./ui/badge";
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
import { Skeleton } from "./ui/skeleton";
import { Spinner } from "./ui/spinner";

export interface DuplicateCompareDialogProps {
  item: AttentionItem | null;
  onOpenChange: (open: boolean) => void;
  onOpenListing: (conversationId: string) => void;
  onMarkNotDuplicates: (item: AttentionItem) => void;
  onMerged: (item: AttentionItem, result: { keptId: string; mergedId: string }) => void;
}

interface CompareListingData {
  id: string;
  title: string;
  status: string;
  price: number | null;
  brand: string | null;
  size: string | null;
  condition: string | null;
  color: string | null;
  sku: string | null;
  description: string | null;
  updatedAt: string | null;
  marketplaces: string[];
  photos: ListingPhoto[];
  fallbackCoverUrl: string | null;
  isLoadingDetails: boolean;
  isLoadingPhotos: boolean;
  error: Error | null;
  partialError: Error | null;
  refetch: () => void;
}

function readListingString(listing: Record<string, unknown> | undefined, key: string): string | null {
  if (!listing) return null;
  const raw = listing[key];
  if (typeof raw === "string") {
    const trimmed = raw.trim();
    return trimmed || null;
  }
  if (typeof raw === "number" && Number.isFinite(raw)) return String(raw);
  return null;
}

function readListingPrice(listing: Record<string, unknown> | undefined, fallback: number | null | undefined): number | null {
  const raw = listing?.price;
  if (typeof raw === "number" && Number.isFinite(raw)) return raw;
  if (typeof raw === "string") {
    const trimmed = raw.trim();
    if (trimmed !== "") {
      const parsed = Number(trimmed);
      if (Number.isFinite(parsed)) return parsed;
    }
  }
  if (fallback != null && Number.isFinite(fallback)) return fallback;
  return null;
}

function formatShortDate(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return null;
  return parsed.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
}

function useCompareListing(id: string | null, enabled: boolean): CompareListingData {
  const queryClient = useQueryClient();
  const cachedSummary = useMemo(() => {
    if (!id) return undefined;
    return queryClient.getQueryData<ConversationSummary[]>(["conversations"])?.find((row) => row.id === id);
  }, [id, queryClient]);

  const convQuery = useQuery<Conversation>({
    queryKey: ["conversation", id ?? ""],
    queryFn: ({ signal }) => api.conversations.get(id!, { signal }),
    enabled: enabled && Boolean(id),
    retry: false,
  });

  const listingQuery = useQuery<ListingDocument>({
    queryKey: ["listing", id ?? ""],
    queryFn: ({ signal }) => api.listings.get(id!, { signal }),
    enabled: enabled && Boolean(id),
    retry: false,
  });

  const photosQuery = useQuery<ListingPhoto[]>({
    queryKey: ["photos", id ?? ""],
    queryFn: ({ signal }) => api.conversations.photos(id!, undefined, { signal }),
    enabled: enabled && Boolean(id),
    retry: false,
  });

  // Only show the sidebar summary while the fresh conversation read is pending;
  // a failed read (e.g. 404 after deletion) must surface as an error, not stale cache.
  const conv = convQuery.error ? undefined : (convQuery.data ?? cachedSummary);
  const listing = listingQuery.data?.listing;

  const allPhotos = photosQuery.data ?? [];
  const generalPhotos = allPhotos.filter((photo) => !photo.marketplace);
  const photos = generalPhotos.length > 0 ? generalPhotos : allPhotos;

  const marketplaces = conv
    ? liveMarketplaces(conv).filter((market) => !isHiddenImportedMarketplace(market))
    : [];

  const title = (
    conv?.title?.trim()
    || readListingString(listing, "title")
    || "Untitled listing"
  );

  return {
    id: id ?? "",
    title,
    status: conv ? inventoryStatus(conv) : "draft",
    price: readListingPrice(listing, conv?.price),
    brand: readListingString(listing, "brand"),
    size: readListingString(listing, "size"),
    condition: readListingString(listing, "condition"),
    color: readListingString(listing, "primaryColor"),
    sku: conv?.sku?.trim() || readListingString(listing, "sku"),
    description: readListingString(listing, "description"),
    updatedAt: conv?.updated_at ?? conv?.created_at ?? null,
    marketplaces,
    photos,
    fallbackCoverUrl: displayCoverUrl(conv?.cover_photo_url || conv?.vendoo_cover_url),
    isLoadingDetails: Boolean(id) && ((!conv && convQuery.isPending) || listingQuery.isPending),
    isLoadingPhotos: Boolean(id) && photosQuery.isPending,
    error: convQuery.error ?? null,
    partialError: !convQuery.error ? (listingQuery.error ?? photosQuery.error ?? null) : null,
    refetch: () => {
      void convQuery.refetch();
      void listingQuery.refetch();
      void photosQuery.refetch();
    },
  };
}

function CompareValue({ value, mono = false, loading = false }: {
  value: string | null;
  mono?: boolean;
  loading?: boolean;
}) {
  if (loading && !value) {
    return <Skeleton className="h-3.5 w-16" />;
  }
  if (!value) {
    return <span className="text-xs text-muted-foreground">—</span>;
  }
  return (
    <span className={cn("truncate", mono ? "font-mono text-2xs text-muted-foreground" : "text-xs text-foreground")}>
      {value}
    </span>
  );
}

function ListingCompareColumn({
  data,
  otherTitle,
  showDescription,
  selectedToKeep,
  busy,
  canMerge,
  onSelectKeep,
  onOpenListing,
}: {
  data: CompareListingData;
  otherTitle: string;
  showDescription: boolean;
  selectedToKeep: boolean;
  busy: boolean;
  canMerge: boolean;
  onSelectKeep: () => void;
  onOpenListing: () => void;
}) {
  const [photoState, setPhotoState] = useState<{ id: string; index: number }>({ id: data.id, index: 0 });

  const photoIndex = photoState.id === data.id ? photoState.index : 0;
  const setPhotoIndex = (updater: number | ((current: number) => number)) => {
    setPhotoState((prev) => {
      const current = prev.id === data.id ? prev.index : 0;
      const next = typeof updater === "function" ? updater(current) : updater;
      return { id: data.id, index: next };
    });
  };

  const safeIndex = data.photos.length > 0 ? Math.min(photoIndex, data.photos.length - 1) : 0;
  const activePhoto = data.photos[safeIndex] ?? null;
  const mainSrc = activePhoto?.url ?? data.fallbackCoverUrl;
  const photoCount = data.photos.length;
  const updatedLabel = formatShortDate(data.updatedAt);

  if (data.error) {
    return (
      <section
        aria-label={data.title}
        className="flex min-w-0 flex-col justify-between gap-3 rounded-xl border border-border/60 bg-card/40 p-2.5 sm:p-4"
      >
        <div className="space-y-2">
          <p className="text-sm font-medium text-foreground">Couldn't load this listing</p>
          <p className="text-xs text-muted-foreground">{data.error.message}</p>
        </div>
        <div>
          <Button type="button" size="xs" variant="outline" onClick={data.refetch}>
            <RefreshCwIcon />
            Retry
          </Button>
        </div>
      </section>
    );
  }

  return (
    <section
      aria-label={data.title}
      className={cn(
        "flex min-w-0 flex-col gap-3 rounded-xl border bg-card/40 p-2.5 transition-colors sm:p-4",
        selectedToKeep ? "border-foreground/40 bg-accent/40" : "border-border/60",
      )}
    >
      {/* Visual photo stage */}
      <div className="space-y-2">
        <div className="relative aspect-square w-full overflow-hidden rounded-lg border border-border/60 bg-muted">
          {mainSrc ? (
            <StudioImage
              src={mainSrc}
              alt={`${data.title} photo ${safeIndex + 1}`}
              className="block size-full object-cover"
              decoding="async"
              draggable={false}
              renderError={({ status, retry }) => (
                <div
                  role="alert"
                  data-photo-load-status={status ?? "none"}
                  className="flex size-full flex-col items-center justify-center gap-2 p-3 text-center text-xs text-muted-foreground"
                >
                  <p>
                    {status === 401 || status === 403
                      ? "Sign in again to load this photo."
                      : "Couldn't load this photo."}
                  </p>
                  <Button type="button" size="xs" variant="outline" onClick={retry}>
                    Retry
                  </Button>
                </div>
              )}
            />
          ) : data.isLoadingPhotos ? (
            <Skeleton className="size-full rounded-none" aria-hidden="true" />
          ) : (
            <div className="flex size-full flex-col items-center justify-center gap-1 text-muted-foreground">
              <ImageIcon className="size-6 opacity-60" aria-hidden="true" />
              <span className="text-xs">No photos</span>
            </div>
          )}

          {photoCount > 1 ? (
            <>
              <span className="pointer-events-none absolute bottom-1.5 left-1.5 rounded-md border border-border/60 bg-background/85 px-1.5 py-0.5 text-2xs font-medium text-foreground tabular-nums backdrop-blur-xs">
                {safeIndex + 1} / {photoCount}
              </span>
              <Button
                type="button"
                size="icon-xs"
                variant="outline"
                className="absolute left-1.5 top-1/2 -translate-y-1/2 bg-background/85 backdrop-blur-xs"
                aria-label={`Previous photo for ${data.title}`}
                onClick={() => setPhotoIndex((idx) => (idx - 1 + photoCount) % photoCount)}
              >
                <ChevronLeftIcon />
              </Button>
              <Button
                type="button"
                size="icon-xs"
                variant="outline"
                className="absolute right-1.5 top-1/2 -translate-y-1/2 bg-background/85 backdrop-blur-xs"
                aria-label={`Next photo for ${data.title}`}
                onClick={() => setPhotoIndex((idx) => (idx + 1) % photoCount)}
              >
                <ChevronRightIcon />
              </Button>
            </>
          ) : null}
        </div>

        {photoCount > 1 ? (
          <ul className="flex gap-1.5 overflow-x-auto pb-0.5" aria-label={`Photos for ${data.title}`}>
            {data.photos.map((photo, index) => {
              const active = index === safeIndex;
              return (
                <li key={photo.id} className="shrink-0">
                  <button
                    type="button"
                    aria-label={`Show photo ${index + 1} of ${data.title}`}
                    aria-pressed={active}
                    onClick={() => setPhotoIndex(index)}
                    className={cn(
                      "relative block size-11 cursor-pointer overflow-hidden rounded-md border bg-muted outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ring sm:size-10",
                      active ? "border-foreground ring-1 ring-foreground" : "border-border/60 opacity-75 hover:opacity-100",
                    )}
                  >
                    <StudioImage
                      src={photoThumbUrl(photo)}
                      alt=""
                      className="block size-full object-cover"
                      loading="lazy"
                      decoding="async"
                      draggable={false}
                    />
                  </button>
                </li>
              );
            })}
          </ul>
        ) : null}
      </div>

      {data.partialError ? (
        <div role="alert" className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-error/32 bg-error-surface px-2.5 py-1.5 text-xs text-error-foreground">
          <span>Some details couldn't load.</span>
          <Button type="button" size="xs" variant="outline" onClick={data.refetch}>
            <RefreshCwIcon />
            Retry
          </Button>
        </div>
      ) : null}

      {/* Title, status, and price */}
      <div className="space-y-1.5">
        <button
          type="button"
          disabled={busy}
          className="line-clamp-2 w-full cursor-pointer text-start text-sm font-medium leading-snug text-foreground hover:underline focus-visible:rounded-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-60"
          title={data.title}
          onClick={onOpenListing}
        >
          {data.title}
        </button>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <ListingStatusLabel status={data.status} />
          {data.price != null ? (
            <span className="text-sm font-semibold text-foreground tabular-nums">
              {formatMoney(data.price)}
            </span>
          ) : (
            <span className="text-xs text-muted-foreground">—</span>
          )}
        </div>
      </div>

      {/* Aligned details */}
      <dl className="divide-y divide-border/50 border-t border-border/50 text-xs">
        <div className="flex items-center justify-between gap-2 py-1.5">
          <dt className="shrink-0 font-medium text-muted-foreground">Brand</dt>
          <dd className="min-w-0 truncate text-end">
            <CompareValue value={data.brand} loading={data.isLoadingDetails} />
          </dd>
        </div>
        <div className="flex items-center justify-between gap-2 py-1.5">
          <dt className="shrink-0 font-medium text-muted-foreground">Size</dt>
          <dd className="min-w-0 truncate text-end">
            <CompareValue value={data.size} loading={data.isLoadingDetails} />
          </dd>
        </div>
        <div className="flex items-center justify-between gap-2 py-1.5">
          <dt className="shrink-0 font-medium text-muted-foreground">Condition</dt>
          <dd className="min-w-0 truncate text-end">
            <CompareValue value={data.condition} loading={data.isLoadingDetails} />
          </dd>
        </div>
        <div className="flex items-center justify-between gap-2 py-1.5">
          <dt className="shrink-0 font-medium text-muted-foreground">Color</dt>
          <dd className="min-w-0 truncate text-end">
            <CompareValue value={data.color} loading={data.isLoadingDetails} />
          </dd>
        </div>
        <div className="flex items-center justify-between gap-2 py-1.5">
          <dt className="shrink-0 font-medium text-muted-foreground">SKU</dt>
          <dd className="min-w-0 truncate text-end">
            <CompareValue value={data.sku} mono loading={data.isLoadingDetails} />
          </dd>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-1.5 py-1.5">
          <dt className="shrink-0 font-medium text-muted-foreground">Live on</dt>
          <dd className="flex min-w-0 flex-wrap items-center justify-end gap-1.5">
            {data.marketplaces.length > 0 ? (
              data.marketplaces.map((market) => {
                const label = marketplaceName(market);
                return (
                  <span
                    key={market}
                    className="inline-flex items-center gap-1 text-xs text-foreground"
                    title={label}
                  >
                    <MarketplaceLogo id={market} label="" size={14} />
                    <span className="max-sm:sr-only">{label}</span>
                  </span>
                );
              })
            ) : (
              <span className="text-xs text-muted-foreground">Not listed</span>
            )}
          </dd>
        </div>
        <div className="flex items-center justify-between gap-2 py-1.5">
          <dt className="shrink-0 font-medium text-muted-foreground">Updated</dt>
          <dd className="min-w-0 truncate text-end text-xs text-muted-foreground tabular-nums">
            {updatedLabel ?? "—"}
          </dd>
        </div>
      </dl>

      {showDescription ? (
        <div className="space-y-1 border-t border-border/50 pt-2">
          <p className="text-xs font-medium text-muted-foreground">Description</p>
          <p className="line-clamp-3 text-xs leading-relaxed text-muted-foreground">
            {data.description ?? "—"}
          </p>
        </div>
      ) : null}

      {/* Column actions */}
      <div className="mt-auto flex flex-wrap items-center gap-1.5 border-t border-border/50 pt-3">
        <Button
          type="button"
          size="xs"
          variant={selectedToKeep ? "default" : "outline"}
          disabled={busy || !canMerge}
          aria-label={`Keep ${data.title} and merge ${otherTitle} into it`}
          onClick={onSelectKeep}
        >
          Keep this one
        </Button>
        <Button
          type="button"
          size="xs"
          variant="ghost"
          disabled={busy}
          aria-label={`Open ${data.title}`}
          onClick={onOpenListing}
        >
          Open listing
          <ArrowRightIcon />
        </Button>
      </div>
    </section>
  );
}

/** Side-by-side visual comparison for a flagged duplicate pair from Needs attention. */
export function DuplicateCompareDialog({
  item,
  onOpenChange,
  onOpenListing,
  onMarkNotDuplicates,
  onMerged,
}: DuplicateCompareDialogProps) {
  const open = item !== null;
  const pair = item ? parseDuplicatePairKey(item.key) : null;
  const firstId = pair?.[0] ?? null;
  const secondId = pair?.[1] ?? null;
  const reasons = useMemo(() => (item ? parseDuplicateReasons(item.detail) : []), [item]);

  const left = useCompareListing(firstId, open);
  const right = useCompareListing(secondId, open);

  const [pendingMergeState, setPendingMergeState] = useState<{
    itemKey: string;
    keepId: string;
    mergeId: string;
  } | null>(null);
  const pendingMerge = item && pendingMergeState?.itemKey === item.key ? pendingMergeState : null;

  const mergeMutation = useMutation({
    mutationFn: ({ keepId, mergeId }: { item: AttentionItem; keepId: string; mergeId: string }) =>
      api.similarItems.merge(keepId, mergeId),
    onSuccess: (_result, variables) => {
      setPendingMergeState(null);
      onMerged(variables.item, { keptId: variables.keepId, mergedId: variables.mergeId });
    },
  });

  const resetMergeState = () => {
    setPendingMergeState(null);
    mergeMutation.reset();
  };

  const busy = mergeMutation.isPending;
  const mergeError = item && mergeMutation.variables?.item.key === item.key
    ? mergeMutation.error
    : null;
  const canMerge = Boolean(firstId && secondId) && !left.error && !right.error;
  const showDescription = Boolean(left.description || right.description);

  const pendingKept = pendingMerge
    ? (pendingMerge.keepId === left.id ? left : right)
    : null;
  const pendingOther = pendingMerge
    ? (pendingMerge.mergeId === left.id ? left : right)
    : null;

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (busy) return;
        if (!next) resetMergeState();
        onOpenChange(next);
      }}
    >
      <DialogPopup className="sm:max-w-3xl">
        <DialogHeader className="pe-12 max-sm:ps-4">
          <DialogTitle>Compare possible duplicates</DialogTitle>
          <DialogDescription>
            Compare photos and details side by side. Keep one to merge the other into it, or mark them as not duplicates.
          </DialogDescription>
          {reasons.length > 0 ? (
            <div className="flex flex-wrap items-center gap-1.5 pt-1">
              {reasons.map((reason) => (
                <Badge key={reason} variant="secondary" size="sm">
                  {reason}
                </Badge>
              ))}
            </div>
          ) : null}
        </DialogHeader>

        <DialogPanel aria-live="polite" className="space-y-3 max-sm:px-3">
          <div className="grid grid-cols-2 gap-2.5 sm:gap-4">
            <ListingCompareColumn
              data={left}
              otherTitle={right.title}
              showDescription={showDescription}
              selectedToKeep={pendingMerge?.keepId === left.id}
              busy={busy}
              canMerge={canMerge}
              onSelectKeep={() => {
                if (!item) return;
                mergeMutation.reset();
                setPendingMergeState({ itemKey: item.key, keepId: left.id, mergeId: right.id });
              }}
              onOpenListing={() => {
                if (!firstId) return;
                resetMergeState();
                onOpenListing(firstId);
              }}
            />
            <ListingCompareColumn
              data={right}
              otherTitle={left.title}
              showDescription={showDescription}
              selectedToKeep={pendingMerge?.keepId === right.id}
              busy={busy}
              canMerge={canMerge}
              onSelectKeep={() => {
                if (!item) return;
                mergeMutation.reset();
                setPendingMergeState({ itemKey: item.key, keepId: right.id, mergeId: left.id });
              }}
              onOpenListing={() => {
                if (!secondId) return;
                resetMergeState();
                onOpenListing(secondId);
              }}
            />
          </div>
        </DialogPanel>

        {mergeError || (pendingKept && pendingOther) ? (
          <div className="space-y-2 border-t border-border/60 bg-muted/40 px-4 py-3 sm:px-6">
            {mergeError ? (
              <Alert variant="error" className="text-xs">
                {mergeError.message}
              </Alert>
            ) : null}

            {pendingKept && pendingOther && item ? (
              <div
                role="region"
                aria-label="Confirm merge"
                className="flex flex-wrap items-center justify-between gap-3 text-xs"
              >
                <div className="min-w-0 flex-1 space-y-0.5">
                  <p className="font-medium text-foreground">
                    Keep “{pendingKept.title}” and merge “{pendingOther.title}” into it?
                  </p>
                  <p className="text-muted-foreground">
                    Its marketplace links, sales, and labels move to the item you keep, and it moves to Finished. Nothing is deleted or delisted.
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <Button
                    type="button"
                    size="xs"
                    variant="ghost"
                    autoFocus
                    disabled={busy}
                    onClick={() => setPendingMergeState(null)}
                  >
                    Cancel
                  </Button>
                  <Button
                    type="button"
                    size="xs"
                    disabled={busy}
                    onClick={() => mergeMutation.mutate({ item, keepId: pendingKept.id, mergeId: pendingOther.id })}
                  >
                    {busy ? <Spinner size="sm" /> : null}
                    {busy ? "Merging…" : "Merge listings"}
                  </Button>
                </div>
              </div>
            ) : null}
          </div>
        ) : null}

        <DialogFooter className="flex-col-reverse gap-2 max-sm:px-4 sm:flex-row sm:items-center sm:justify-end">
          {item ? (
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="sm:me-auto"
              disabled={busy}
              onClick={() => {
                resetMergeState();
                onMarkNotDuplicates(item);
              }}
            >
              <CheckIcon />
              Not duplicates
            </Button>
          ) : null}
          <DialogClose render={<Button type="button" variant="secondary" size="sm" disabled={busy} />}>
            Close
          </DialogClose>
        </DialogFooter>
      </DialogPopup>
    </Dialog>
  );
}
