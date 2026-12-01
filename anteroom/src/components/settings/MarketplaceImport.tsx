import { useEffect, useRef } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronLeftIcon, DownloadIcon } from "lucide-react";
import { api } from "../../api/client";
import { directAccountKey } from "../../api/directConnections";
import type { ImportMarketplace } from "../../api/inventoryImport";
import { BUSY_POLL_MS, EXTENSION_STATUS_POLL_MS, pollMs } from "../../api/polling";
import { useChromeBridge } from "../../app/chromeBridge";
import { useWorkspaceRuntime } from "../../app/runtime";
import { useRunningImportAll } from "../../importAll";
import { ConnectChromeButton } from "../ConnectChromeButton";
import { InventoryImport } from "../InventoryImport";
import { MarketplaceLogo } from "../MarketplaceLogo";
import { marketplaceName } from "../marketplaceNames";
import { PageError, PageNote, PageSection } from "../WorkspacePage";
import { Button, buttonVariants } from "../ui/button";
import { Spinner } from "../ui/spinner";
import { SettingsNote } from "./SettingsLayout";

const direct = (marketplace: ImportMarketplace): marketplace is "ebay" | "etsy" => marketplace === "ebay" || marketplace === "etsy";

/** The id of a marketplace's Import button in Connections, where focus returns from its Import screen. */
export const importButtonId = (marketplace: ImportMarketplace) => `import-${marketplace}`;

/** Opens the marketplace's Import screen. Shown whether or not it is connected; the screen says what to do first. */
export function MarketplaceImportButton({ marketplace, onOpen }: { marketplace: ImportMarketplace; onOpen: (marketplace: ImportMarketplace) => void }) {
  return (
    <Button id={importButtonId(marketplace)} size="xs" variant="outline" className="pointer-coarse:h-11"
      aria-label={`Import from ${marketplaceName(marketplace)}`} onClick={() => onOpen(marketplace)}>
      <DownloadIcon aria-hidden />
      Import
    </Button>
  );
}

/** A quiet line under the marketplace's row while Import all runs or imported listings wait for review. */
export function MarketplaceImportStatus({ marketplace }: { marketplace: ImportMarketplace }) {
  const run = useRunningImportAll(marketplace);
  const reviews = useQuery({
    queryKey: ["import-reviews", marketplace],
    queryFn: () => api.importReviews.list(marketplace),
    staleTime: 60_000,
    retry: false,
  });
  const held = reviews.data?.reviews.length ?? 0;
  const parts = [
    run ? run.status === "stopping" ? "Import stopping after this listing…" : `Importing page ${run.page}… ${run.imported} imported` : "",
    held ? `${held === 1 ? "1 imported listing looks" : `${held} imported listings look`} like items already here. Open Import to review.` : "",
  ].filter(Boolean);
  if (!parts.length) return null;
  return <SettingsNote role="status" className="tabular-nums">{parts.join(" · ")}</SettingsNote>;
}

/**
 * Settings → Connections → Import from a marketplace: a full-width screen with
 * only that marketplace's importer. Importing reads the marketplace and saves
 * local items; it never publishes or changes a live listing.
 */
export function MarketplaceImportScreen({ marketplace, onBack, onOpenListing }: {
  marketplace: ImportMarketplace;
  onBack: () => void;
  onOpenListing: (id: string) => void;
}) {
  const back = useRef<HTMLButtonElement>(null);
  // Opening the screen moves focus to its Back button, so the keyboard starts here.
  useEffect(() => back.current?.focus({ preventScroll: true }), [marketplace]);
  return (
    <div className="flex min-w-0 flex-col gap-6">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <Button ref={back} size="sm" variant="ghost" className="-ms-2 pointer-coarse:h-11" aria-label="Back to Connections" onClick={onBack}>
          <ChevronLeftIcon aria-hidden />
          Connections
        </Button>
        <span className="flex items-center gap-2 text-sm text-muted-foreground">
          <MarketplaceLogo id={marketplace} label={marketplaceName(marketplace)} size={16} />
          {marketplaceName(marketplace)}
        </span>
      </div>
      {direct(marketplace)
        ? <DirectImport marketplace={marketplace} onOpenListing={onOpenListing} />
        : <ChromeImport marketplace={marketplace} onOpenListing={onOpenListing} />}
    </div>
  );
}

/** eBay and Etsy import from the connected account; until one is, the screen offers Connect. */
function DirectImport({ marketplace, onOpenListing }: { marketplace: "ebay" | "etsy"; onOpenListing: (id: string) => void }) {
  const queryClient = useQueryClient();
  const { hosted } = useWorkspaceRuntime();
  const name = marketplaceName(marketplace);
  const connections = useQuery({
    queryKey: ["direct-connections"],
    queryFn: api.directConnections.status,
    // While a sign-in tab is open, notice the moment it finishes.
    refetchInterval: (query) => pollMs(query.state.data?.accounts[marketplace]?.pending ? BUSY_POLL_MS : 15_000),
  });
  const account = connections.data?.accounts[marketplace];
  const connect = useMutation({
    mutationFn: () => api.directConnections.connect(marketplace),
    // The Mac opens the page itself. On the web, this browser does.
    onSuccess: (result) => { if (hosted) window.open(result.authorizeUrl, "_blank", "noopener,noreferrer"); },
    onSettled: () => queryClient.invalidateQueries({ queryKey: ["direct-connections"] }),
  });
  if (account?.connected) {
    const key = directAccountKey(account);
    return <InventoryImport key={key} marketplace={marketplace} accountKey={key} onOpenListing={onOpenListing} />;
  }
  return (
    <PageSection title={`Import from ${name}`}
      description={`Connect ${name} to bring your active ${name} listings and photos into Anteroom. Importing never publishes or changes a listing.`}>
      {connections.isPending ? <p role="status" className="flex items-center gap-2 text-xs text-muted-foreground"><Spinner size="sm" tone="muted" />Checking {name}…</p> : null}
      {connections.error ? <PageError message={connections.error.message} /> : null}
      {account?.pending ? (
        <PageNote role="status">
          Finish signing in on the {name} page, then come back here.{" "}
          {account.authorizeUrl ? <a className="underline underline-offset-2" href={account.authorizeUrl} target="_blank" rel="noreferrer">Open it again</a> : null}
        </PageNote>
      ) : connections.data ? (
        <div>
          <Button size="sm" className="pointer-coarse:h-11" disabled={connect.isPending} onClick={() => connect.mutate()}>
            {connect.isPending ? <Spinner /> : null}
            Connect {name}
          </Button>
        </div>
      ) : null}
      {connect.error ? <PageError message={connect.error.message} /> : null}
    </PageSection>
  );
}

/** Poshmark, Mercari and Depop import through the seller's signed-in Chrome; the screen says when Chrome is not connected. */
function ChromeImport({ marketplace, onOpenListing }: { marketplace: "poshmark" | "mercari" | "depop"; onOpenListing: (id: string) => void }) {
  const { hosted, features } = useWorkspaceRuntime();
  const bridge = useChromeBridge();
  const name = marketplaceName(marketplace);
  const extension = useQuery({
    queryKey: ["extension-status"],
    queryFn: api.extension.status,
    refetchInterval: () => pollMs(EXTENSION_STATUS_POLL_MS),
    enabled: !hosted,
  });
  if (hosted && !features.has("marketplace_sessions")) {
    return <PageSection title={`Import from ${name}`}><PageNote>Importing from {name} is not available on the web right now.</PageNote></PageSection>;
  }
  const chromeMissing = hosted ? bridge !== null && bridge.connection !== null && !bridge.connected : extension.data?.connected === false;
  return (
    <div className="flex min-w-0 flex-col gap-4">
      {chromeMissing ? (
        <div role="status" className="flex flex-wrap items-center gap-3 rounded-lg border border-border px-3 py-2.5 text-xs text-muted-foreground">
          <span className="min-w-0 flex-1">
            {hosted ? `Connect Anteroom Bridge in desktop Chrome, signed in to ${name}, to read your ${name} listings.`
              : `Connect Chrome, signed in to ${name}, to read your ${name} listings.`}
          </span>
          {hosted ? null : <ConnectChromeButton className={buttonVariants({ size: "xs", variant: "outline", className: "pointer-coarse:h-11" })} />}
          {hosted && bridge ? (
            <Button size="xs" variant="outline" className="pointer-coarse:h-11" disabled={bridge.busy || bridge.pending} onClick={() => void bridge.connect()}>
              {bridge.busy ? <Spinner /> : null}
              {bridge.pending ? "Approve in Chrome…" : "Connect Chrome"}
            </Button>
          ) : null}
        </div>
      ) : null}
      <InventoryImport key={marketplace} marketplace={marketplace} accountKey={marketplace} onOpenListing={onOpenListing} />
    </div>
  );
}
