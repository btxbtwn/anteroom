/**
 * Above the listing form: the warnings the seller asked for and the one-click
 * fixes for them. Apply pricing rules and Apply shipping preset change the
 * local listing through the editor's own save; nothing is sent to a
 * marketplace, and a live listing shows unsent edits until the seller updates it.
 */
import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { PackageIcon, RefreshCwIcon, ScaleIcon, TriangleAlertIcon } from "lucide-react";
import { api } from "../api/client";
import { presetSummary } from "../api/listingRules";
import type { DelistMarketplace } from "../api/marketplaceListings";
import type { ListingData } from "../api/types";
import type { PriceDrift, PriceFloorHit } from "../api/contract.gen";
import { useWorkspaceRuntime } from "../app/runtime";
import { formatMoney } from "./analyticsFormat";
import { BULK_MARKETPLACES, BulkMarketplaceDialog } from "./BulkMarketplaceDialog";
import { marketplaceName } from "./marketplaceNames";
import { Button } from "./ui/button";
import { Menu, MenuItem, MenuPopup, MenuTrigger } from "./ui/menu";
import { useListingSessionActive } from "./listingSession";

/** The warning lines this listing shows, in the order the seller reads them. */
export function guardrailWarnings({ listing, drift, warnMissingSku, inactive, floorHits = [], validationWarnings = [] }: {
  listing: ListingData;
  drift: readonly PriceDrift[];
  warnMissingSku: boolean;
  inactive: readonly string[];
  floorHits?: readonly PriceFloorHit[];
  /** Validation's non-blocking warnings, such as a cover that is a measurement photo. */
  validationWarnings?: readonly Record<string, string>[];
}): { id: string; text: string }[] {
  const warnings: { id: string; text: string }[] = [];
  if (drift.length) {
    warnings.push({
      id: "price",
      text: `Price inconsistency: ${drift.map((row) => `${marketplaceName(row.marketplace)} ${formatMoney(row.price)} (rules say ${formatMoney(row.expected)})`).join(", ")}`,
    });
  }
  if (floorHits.length) {
    const details = floorHits
      .map((hit) => `${marketplaceName(hit.marketplace)} (${formatMoney(hit.floor)} floor)`)
      .join(", ");
    warnings.push({
      id: "price-floor",
      text: `At price floor: ${details}. Regenerate to refresh it, then relist to restart Auto-Relist.`,
    });
  }
  if (warnMissingSku && !String(listing.sku ?? "").trim()) warnings.push({ id: "sku", text: "This item has no SKU." });
  if (inactive.length) {
    warnings.push({ id: "inactive", text: `Inactive on ${inactive.map(marketplaceName).join(", ")}: still up there, but not for sale.` });
  }
  validationWarnings.forEach((issue, index) => {
    const text = String(issue?.message || "").trim();
    if (issue?.field !== "photos" || !text || warnings.some((warning) => warning.text === text)) return;
    warnings.push({ id: `photos-${index}`, text });
  });
  return warnings;
}

export function ListingGuardrails({ convId, listing, drift = [], floorHits = [], inactive = [], disabled, onChange, validationWarnings = [] }: {
  convId?: string;
  listing: ListingData;
  drift?: readonly PriceDrift[];
  floorHits?: readonly PriceFloorHit[];
  inactive?: readonly string[];
  disabled: boolean;
  /** The editor's save: the same path as any field edit, with stale-edit protection. */
  onChange: (before: ListingData, after: ListingData, kind: "pricing" | "shipping") => void;
  validationWarnings?: readonly Record<string, string>[];
}) {
  const runtime = useWorkspaceRuntime();
  const sessionActive = useListingSessionActive();
  const [relistOpen, setRelistOpen] = useState(false);
  const { data: rules } = useQuery({ queryKey: ["settings-pricing-rules"], queryFn: api.settings.pricingRules, enabled: sessionActive });
  const { data: presets } = useQuery({ queryKey: ["settings-shipping-presets"], queryFn: api.settings.shippingPresets, enabled: sessionActive });
  const { data: warningSettings } = useQuery({ queryKey: ["settings-listing-warnings"], queryFn: api.settings.listingWarnings, enabled: sessionActive });
  const applyRules = useMutation({
    mutationFn: (before: ListingData) => api.settings.applyPricingRules(before),
    onSuccess: (result, before) => onChange(before, result.listing, "pricing"),
  });
  const applyPreset = useMutation({
    mutationFn: ({ id, before }: { id: string; before: ListingData }) => api.settings.applyShippingPreset(id, before),
    onSuccess: (result, { before }) => onChange(before, result.listing, "shipping"),
  });
  const warnings = guardrailWarnings({
    listing, drift, warnMissingSku: Boolean(warningSettings?.missing_sku), inactive, floorHits, validationWarnings,
  });
  const relistMarketplaces = floorHits
    .map((hit) => hit.marketplace)
    .filter((market): market is DelistMarketplace => (BULK_MARKETPLACES as readonly string[]).includes(market));
  const canRelist = Boolean(convId && relistMarketplaces.length && runtime.features.has("marketplace_actions"));
  const presetList = presets?.presets || [];
  const busy = disabled || applyRules.isPending || applyPreset.isPending;
  const failure = applyRules.error || applyPreset.error;
  if (!warnings.length && !presetList.length && !rules?.enabled) return null;
  return (
    <div className="flex flex-col gap-1.5" aria-label="Listing checks">
      {warnings.map((warning) => (
        <p key={warning.id} role="status" className="flex items-start gap-1.5 text-xs text-warning-foreground">
          <TriangleAlertIcon className="mt-px size-3.5 shrink-0" aria-hidden="true" />
          <span className="min-w-0 [overflow-wrap:anywhere]">{warning.text}</span>
        </p>
      ))}
      <div className="flex flex-wrap items-center gap-1.5">
        {canRelist ? (
          <Button
            size="xs"
            variant="outline"
            disabled={busy}
            title="Review taking down and relisting on the marketplaces that hit the price floor."
            onClick={() => setRelistOpen(true)}
          >
            <RefreshCwIcon />
            Relist…
          </Button>
        ) : null}
        {rules?.enabled ? (
          <Button size="xs" variant={drift.length ? "outline" : "ghost-muted"} disabled={busy}
            title="Put every marketplace price back on your pricing rules. Saves locally; sends nothing."
            onClick={() => applyRules.mutate(listing)}>
            <ScaleIcon />
            {applyRules.isPending ? "Applying…" : "Apply pricing rules"}
          </Button>
        ) : null}
        {presetList.length ? (
          <Menu>
            <MenuTrigger render={<Button size="xs" variant="ghost-muted" disabled={busy} />}>
              <PackageIcon />
              {applyPreset.isPending ? "Applying…" : "Apply shipping preset"}
            </MenuTrigger>
            <MenuPopup align="start" className="min-w-56">
              {presetList.map((preset) => (
                <MenuItem key={preset.id} onClick={() => applyPreset.mutate({ id: preset.id, before: listing })}>
                  <span className="flex min-w-0 flex-col">
                    <span className="truncate">{preset.name}</span>
                    <span className="truncate text-2xs text-muted-foreground">{preset.usage_condition || presetSummary(preset)}</span>
                  </span>
                </MenuItem>
              ))}
            </MenuPopup>
          </Menu>
        ) : null}
      </div>
      {failure ? <p role="alert" className="text-xs text-destructive-foreground">{failure.message}</p> : null}
      {relistOpen && convId ? (
        <BulkMarketplaceDialog
          conversationIds={[convId]}
          initialAction="relist"
          initialMarketplaces={relistMarketplaces}
          onClose={() => setRelistOpen(false)}
        />
      ) : null}
    </div>
  );
}
