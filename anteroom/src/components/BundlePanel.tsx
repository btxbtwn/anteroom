import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import type { BundleComponentInfo, BundleView } from "../api/bundles";
import { formatCents } from "./bundleCost";
import { marketplaceName } from "./marketplaceNames";
import { Alert, AlertDescription, AlertTitle } from "./ui/alert";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Input } from "./ui/input";
import { useListingSessionActive } from "./listingSession";

export function BundlePanel({
  convId,
  bundleId,
  bundleTitle,
  isBundle,
  onOpenListing,
}: {
  convId: string;
  bundleId?: string | null;
  bundleTitle?: string | null;
  isBundle?: boolean;
  onOpenListing?: (id: string) => void;
}) {
  const client = useQueryClient();
  const sessionActive = useListingSessionActive();
  const [editing, setEditing] = useState(false);
  const [drafts, setDrafts] = useState<Array<{ conversation_id: string; title: string; quantity: string; cost: string }>>([]);
  const [confirmingUnbundle, setConfirmingUnbundle] = useState(false);

  const bundleQuery = useQuery({
    queryKey: ["bundle", convId],
    queryFn: () => api.bundles.get(convId),
    enabled: sessionActive && Boolean(isBundle),
    retry: false,
  });

  const invalidate = () => {
    void client.invalidateQueries({ queryKey: ["bundle", convId] });
    void client.invalidateQueries({ queryKey: ["conversations"] });
    void client.invalidateQueries({ queryKey: ["conversation", convId] });
    void client.invalidateQueries({ queryKey: ["listing", convId] });
  };

  const invalidCost = drafts.some(({ cost }) => {
    const amount = cost.trim();
    return amount !== "" && (!/^(?:\d+(?:\.\d{0,2})?|\.\d{1,2})$/.test(amount) || !Number.isSafeInteger(Math.round(Number(amount) * 100)));
  });

  const saveComponents = useMutation({
    mutationFn: () =>
      api.bundles.updateComponents(convId, {
        confirm: true,
        components: drafts.map((row) => ({
          conversation_id: row.conversation_id,
          quantity: Math.max(1, Number.parseInt(row.quantity, 10) || 1),
          cost_cents: row.cost.trim() === "" ? null : Math.round(Number(row.cost) * 100),
        })),
      }),
    onSuccess: () => {
      setEditing(false);
      invalidate();
    },
  });

  const unbundle = useMutation({
    mutationFn: () => api.bundles.unbundle(convId, true),
    onSuccess: () => {
      setConfirmingUnbundle(false);
      invalidate();
    },
  });

  if (bundleId) {
    return (
      <Alert variant="info" className="mx-3 mt-2">
        <AlertTitle>Part of bundle: {bundleTitle || "Untitled bundle"}</AlertTitle>
        <AlertDescription className="flex flex-wrap items-center justify-between gap-2">
          <span>This item is linked to a bundle and cannot be listed or sold separately until unbundled.</span>
          {onOpenListing ? (
            <Button type="button" size="xs" variant="outline" onClick={() => onOpenListing(bundleId)}>
              Open bundle
            </Button>
          ) : null}
        </AlertDescription>
      </Alert>
    );
  }

  if (!isBundle) return null;
  const bundle: BundleView | undefined = bundleQuery.data;
  if (!bundle) return null;

  const lockedReason = bundle.is_live
    ? "Delist this bundle on every marketplace before editing components or unbundling."
    : bundle.is_sold
      ? "This bundle has a recorded sale and cannot be edited or unbundled."
      : null;

  const unsupported = Object.entries(bundle.marketplace_support || {})
    .filter(([, info]) => !info.supported)
    .map(([market, info]) => ({ market, reason: info.reason || "Not supported." }));

  const startEdit = (components: BundleComponentInfo[]) => {
    setDrafts(
      components.map((item) => ({
        conversation_id: item.conversation_id,
        title: item.title,
        quantity: String(item.quantity),
        cost: item.cost_cents != null ? (item.cost_cents / 100).toFixed(2) : "",
      })),
    );
    setEditing(true);
  };

  return (
    <div className="mx-3 mt-2 space-y-2 rounded-lg border bg-card p-3 text-xs" data-bundle-panel>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Badge variant="secondary">Bundle · {bundle.components.length} items</Badge>
          <span className="text-muted-foreground">
            Combined cost: <strong>{formatCents(bundle.cost_cents)}</strong>
          </span>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          {!editing ? (
            <Button
              type="button"
              size="xs"
              variant="outline"
              disabled={Boolean(lockedReason)}
              title={lockedReason || "Review and edit linked components"}
              onClick={() => startEdit(bundle.components)}
            >
              Edit components
            </Button>
          ) : null}
          {!confirmingUnbundle ? (
            <Button
              type="button"
              size="xs"
              variant="outline"
              disabled={Boolean(lockedReason) || unbundle.isPending}
              title={lockedReason || "Release components back to active inventory"}
              onClick={() => setConfirmingUnbundle(true)}
            >
              Unbundle
            </Button>
          ) : (
            <div className="flex items-center gap-1.5">
              <Button
                type="button"
                size="xs"
                variant="destructive"
                disabled={unbundle.isPending}
                onClick={() => unbundle.mutate()}
              >
                {unbundle.isPending ? "Unbundling…" : "Confirm unbundle"}
              </Button>
              <Button type="button" size="xs" variant="ghost" onClick={() => setConfirmingUnbundle(false)}>
                Cancel
              </Button>
            </div>
          )}
        </div>
      </div>

      {lockedReason ? <p className="text-muted-foreground">{lockedReason}</p> : null}
      {saveComponents.error ? <p className="text-destructive">{saveComponents.error.message}</p> : null}
      {unbundle.error ? <p className="text-destructive">{unbundle.error.message}</p> : null}

      {editing ? (
        <div className="space-y-2 pt-1">
          {invalidCost && <p role="alert" className="text-destructive-foreground">Enter a valid cost share with up to two decimal places, or leave it blank.</p>}
          {drafts.map((row, index) => (
            <div key={row.conversation_id} className="grid grid-cols-[1fr_72px_92px_auto] items-center gap-2">
              <span className="truncate font-medium">{row.title}</span>
              <Input
                aria-label={`Quantity for ${row.title}`}
                inputMode="numeric"
                value={row.quantity}
                onChange={(event) => {
                  const next = [...drafts];
                  next[index] = { ...row, quantity: event.target.value };
                  setDrafts(next);
                }}
              />
              <Input
                aria-label={`Cost share for ${row.title}`}
                inputMode="decimal"
                placeholder="Cost ($)"
                value={row.cost}
                onChange={(event) => {
                  const next = [...drafts];
                  next[index] = { ...row, cost: event.target.value };
                  setDrafts(next);
                }}
              />
              <Button
                type="button"
                size="xs"
                variant="ghost"
                disabled={drafts.length <= 2}
                title={drafts.length <= 2 ? "A bundle needs at least two items. Use Unbundle to release all items." : "Remove from bundle"}
                onClick={() => setDrafts(drafts.filter((_, i) => i !== index))}
              >
                Remove
              </Button>
            </div>
          ))}
          <div className="flex items-center justify-end gap-1.5 pt-1">
            <Button type="button" size="xs" variant="ghost" onClick={() => setEditing(false)}>
              Cancel
            </Button>
            <Button
              type="button"
              size="xs"
              disabled={saveComponents.isPending || invalidCost || drafts.length < 2}
              onClick={() => saveComponents.mutate()}
            >
              {saveComponents.isPending ? "Saving…" : "Confirm component changes"}
            </Button>
          </div>
        </div>
      ) : (
        <ul className="space-y-1">
          {bundle.components.map((item) => (
            <li key={item.conversation_id} className="flex items-center justify-between gap-2 rounded border px-2.5 py-1.5">
              <div className="min-w-0">
                <span className="font-medium">{item.title}</span>
                <span className="ml-2 text-muted-foreground">
                  Qty {item.quantity} · Cost {formatCents(item.cost_cents)} · {item.status}
                </span>
              </div>
              {onOpenListing ? (
                <Button type="button" size="xs" variant="ghost" onClick={() => onOpenListing(item.conversation_id)}>
                  View
                </Button>
              ) : null}
            </li>
          ))}
        </ul>
      )}

      {unsupported.length > 0 ? (
        <div className="rounded border border-warning/40 bg-warning/5 px-2.5 py-1.5 text-muted-foreground">
          {unsupported.map((entry) => (
            <p key={entry.market}>
              <strong>{marketplaceName(entry.market)} unavailable:</strong> {entry.reason}
            </p>
          ))}
        </div>
      ) : null}
    </div>
  );
}
