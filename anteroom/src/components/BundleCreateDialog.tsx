import { DuplicateSkuWarning } from "./DuplicateSkuWarning";
import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import type { BundleCreateInput } from "../api/bundles";
import { marketplaceName } from "./marketplaceNames";
import { PriceDialog } from "./PriceDropParts";
import { PageError, PageNote } from "./WorkspacePage";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Checkbox } from "./ui/checkbox";
import { Input } from "./ui/input";

function newRequestId(): string {
  const bytes = new Uint8Array(16);
  if (typeof crypto !== "undefined" && crypto.getRandomValues) {
    crypto.getRandomValues(bytes);
  } else {
    for (let i = 0; i < bytes.length; i += 1) bytes[i] = Math.floor(Math.random() * 256);
  }
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

function formatCents(cents: number | null): string {
  if (cents == null) return "—";
  return `$${(cents / 100).toFixed(2)}`;
}

export function BundleCreateDialog({
  conversationIds,
  onClose,
  onOpenListing,
}: {
  conversationIds: string[];
  onClose: () => void;
  onOpenListing: (id: string) => void;
}) {
  const client = useQueryClient();
  const [requestId] = useState(newRequestId);
  const [title, setTitle] = useState<string | null>(null);
  const [price, setPrice] = useState<string | null>(null);
  const [sku, setSku] = useState("");
  const [includePhotos, setIncludePhotos] = useState(true);

  const preview = useQuery({
    queryKey: ["bundle-preview", conversationIds],
    queryFn: () => api.bundles.preview(conversationIds),
    retry: false,
    staleTime: Infinity,
    gcTime: 0,
    refetchOnWindowFocus: false,
  });

  const data = preview.data;
  const resolvedTitle = title ?? data?.suggested_title ?? "";
  const resolvedPrice = price ?? (data?.suggested_price != null ? String(data.suggested_price) : "");
  const eligibleIds = useMemo(
    () => (data?.rows ?? []).filter((row) => !row.skip_reason).map((row) => row.conversation_id),
    [data],
  );
  const tooManyPhotos = (data?.total_photo_count ?? 0) > 20;
  const parsedPrice = Number(resolvedPrice);
  const priceValid = Number.isFinite(parsedPrice) && parsedPrice > 0 && parsedPrice <= 1_000_000;
  const canCreate = Boolean(
    data
    && eligibleIds.length >= 2
    && resolvedTitle.trim().length > 0
    && priceValid,
  );

  const create = useMutation({
    mutationFn: (body: BundleCreateInput) => api.bundles.create(body),
    onSuccess: (result) => {
      void client.invalidateQueries({ queryKey: ["conversations"] });
      void client.invalidateQueries({ queryKey: ["analytics"] });
      onOpenListing(result.conversation_id);
    },
  });

  const unsupported = useMemo(() => {
    if (!data?.marketplace_support) return [];
    return Object.entries(data.marketplace_support)
      .filter(([, info]) => !info.supported)
      .map(([market, info]) => ({ market, reason: info.reason || "Not supported for this bundle." }));
  }, [data]);

  const submit = () => {
    if (!canCreate) return;
    create.mutate({
      request_id: requestId,
      component_ids: eligibleIds,
      title: resolvedTitle.trim(),
      price: parsedPrice,
      sku: sku.trim(),
      quantity: 1,
      include_photos: includePhotos && !tooManyPhotos,
    });
  };

  return (
    <PriceDialog
      title="Create bundle draft"
      className="max-w-2xl"
      busy={create.isPending}
      onClose={onClose}
      description="Combine the selected items into one local bundle draft. Component items stay linked and protected from separate listing or sale until unbundled. Nothing is published to any marketplace."
      footer={
        <>
          <Button variant="outline" disabled={create.isPending} onClick={onClose}>
            Cancel
          </Button>
          <Button disabled={create.isPending || !canCreate} onClick={submit}>
            {create.isPending ? "Creating bundle…" : `Create bundle draft (${eligibleIds.length} items)`}
          </Button>
        </>
      }
    >
      {preview.error || create.error ? (
        <PageError message={create.error?.message || preview.error?.message || "Could not prepare bundle"} />
      ) : null}

      {data ? (
        <div className="space-y-4">
          <div className="space-y-2">
            <p className="text-xs font-medium text-muted-foreground">Selected components</p>
            <div className="space-y-1.5">
              {data.rows.map((row) => (
                <div key={row.conversation_id} className="flex items-start justify-between gap-2 rounded-lg border px-3 py-2 text-xs">
                  <div className="min-w-0">
                    <p className="truncate font-medium">{row.title}</p>
                    {row.skip_reason ? (
                      <p className="text-destructive">{row.skip_reason}</p>
                    ) : (
                      <p className="text-muted-foreground">
                        Qty {row.quantity} · Cost {formatCents(row.cost_cents)} · {row.photo_count} photos
                      </p>
                    )}
                  </div>
                  <Badge variant={row.skip_reason ? "warning" : "secondary"}>
                    {row.skip_reason ? "Skipped" : "Included"}
                  </Badge>
                </div>
              ))}
            </div>
            {eligibleIds.length < 2 ? (
              <PageError message="At least two eligible items are required to create a bundle." />
            ) : null}
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <label className="space-y-1 text-xs sm:col-span-2">
              Bundle title
              <Input
                aria-label="Bundle title"
                value={resolvedTitle}
                maxLength={200}
                onChange={(event) => setTitle(event.target.value)}
              />
            </label>
            <label className="space-y-1 text-xs">
              Bundle price ($)
              <Input
                aria-label="Bundle price"
                inputMode="decimal"
                value={resolvedPrice}
                onChange={(event) => setPrice(event.target.value)}
              />
            </label>
            <div>
              <label className="block space-y-1 text-xs">
                Bundle SKU (optional)
                <Input
                  aria-label="Bundle SKU"
                  value={sku}
                  maxLength={120}
                  onChange={(event) => setSku(event.target.value)}
                />
              </label>
              <DuplicateSkuWarning sku={sku} onClear={() => setSku("")} />
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border bg-muted/30 px-3 py-2 text-xs">
            <span>Combined component cost: <strong>{formatCents(data.total_cost_cents)}</strong></span>
            <label className="flex items-center gap-2">
              <Checkbox
                checked={includePhotos && !tooManyPhotos}
                disabled={create.isPending || data.total_photo_count === 0 || tooManyPhotos}
                onCheckedChange={(checked) => setIncludePhotos(checked === true)}
              />
              Copy {data.total_photo_count} saved photos
            </label>
          </div>
          {tooManyPhotos ? (
            <PageNote>
              Combined photos exceed the 20-photo limit ({data.total_photo_count}). The bundle will be created without photos; add up to 20 photos on the draft afterward.
            </PageNote>
          ) : null}

          {unsupported.length > 0 ? (
            <div className="space-y-1 rounded-lg border border-warning/40 bg-warning/5 p-3 text-xs">
              <p className="font-medium">Marketplace restrictions for this bundle</p>
              {unsupported.map((entry) => (
                <p key={entry.market} className="text-muted-foreground">
                  <strong>{marketplaceName(entry.market)}:</strong> {entry.reason}
                </p>
              ))}
            </div>
          ) : null}
        </div>
      ) : (
        <PageNote>Checking selected items…</PageNote>
      )}
    </PriceDialog>
  );
}
