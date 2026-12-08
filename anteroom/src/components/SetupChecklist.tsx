import type { ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { CheckIcon, DownloadIcon, PlusIcon, XIcon } from "lucide-react";
import { api } from "../api/client";
import { useChromeBridge } from "../app/chromeBridge";
import { cn } from "../lib/utils";
import { ConnectChromeButton } from "./ConnectChromeButton";
import { ExtensionLoadPath } from "./ExtensionLoadPath";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "./ui/empty";
import { Panel, RowList } from "./WorkspacePage";

type SetupChecklistProps = {
  providerConfigured: boolean;
  chromeAvailable: boolean;
  extensionConnected: boolean;
  creating?: boolean;
  onOpenSettings: () => void;
  onOpenConnections?: () => void;
  onStartGuide?: () => void;
  onCreate: () => void;
};

type HostedSetupChecklistViewProps = {
  managedAI: boolean;
  providerConfigured: boolean;
  connectionsStatus?: "loading" | "error" | "ready";
  ebayConnected: boolean;
  etsyConnected: boolean;
  bridgeConnected?: boolean;
  creating?: boolean;
  onOpenProviders: () => void;
  onOpenConnections: () => void;
  onRetryConnections?: () => void;
  onCreate: () => void;
};

type HostedSetupChecklistProps = Omit<
  HostedSetupChecklistViewProps,
  "connectionsStatus" | "ebayConnected" | "etsyConnected" | "bridgeConnected" | "onRetryConnections"
>;

export type GettingStartedCardViewProps = {
  hosted: boolean;
  managedAI: boolean;
  providerConfigured: boolean;
  ebayConnected: boolean;
  etsyConnected: boolean;
  bridgeConnected: boolean;
  chromeMarketplaceConnected: boolean;
  inventoryCount: number;
  creating?: boolean;
  onOpenProviders: () => void;
  onOpenConnections: (targetId?: string) => void;
  onCreateListing: () => void;
  onImportListings: () => void;
  onStartGuide?: () => void;
  onDismiss: () => void;
};

/** Compact, live onboarding card shown at the top of Today for new or incomplete setups. */
export function GettingStartedCardView({
  hosted,
  managedAI,
  providerConfigured,
  ebayConnected,
  etsyConnected,
  bridgeConnected,
  chromeMarketplaceConnected,
  inventoryCount,
  creating,
  onOpenProviders,
  onOpenConnections,
  onCreateListing,
  onImportListings,
  onStartGuide,
  onDismiss,
}: GettingStartedCardViewProps) {
  const aiReady = managedAI || providerConfigured;
  const marketplaceConnected = ebayConnected || etsyConnected || chromeMarketplaceConnected;
  const hasInventory = inventoryCount > 0;
  const completedCount = Number(aiReady) + Number(marketplaceConnected) + Number(hasInventory);

  const connectedNames = [
    ebayConnected ? "eBay" : null,
    etsyConnected ? "Etsy" : null,
    chromeMarketplaceConnected ? "Chrome marketplaces" : null,
  ].filter(Boolean);

  const marketplaceNote = marketplaceConnected
    ? `${connectedNames.join(" and ")} connected.${!bridgeConnected ? " Connect Anteroom Bridge in Connections for Poshmark, Mercari, and Depop." : ""}`
    : bridgeConnected
      ? "Anteroom Bridge is connected. Sign in to Poshmark, Mercari, or Depop — or connect eBay or Etsy directly."
      : "Connect eBay or Etsy directly in one click, or set up Anteroom Bridge for Poshmark, Mercari, and Depop.";

  const aiNote = managedAI
    ? "Included with your plan (uses Smart Credits)."
    : providerConfigured
      ? "Your listing AI is ready to draft listings from photos."
      : hosted
        ? "Add an AI provider key so Ant can draft listings from your photos."
        : "Sign in with ChatGPT or Claude, or add an API key so Ant can draft listings.";

  const inventoryNote = hasInventory
    ? `${inventoryCount.toLocaleString()} ${inventoryCount === 1 ? "listing" : "listings"} in your inventory.`
    : "Start a new draft from product photos, or bring in listings you already have live.";

  return (
    <section aria-label="Getting started">
      <Panel divided={false} className="overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border/60 px-4 py-3">
          <div className="flex items-center gap-2">
            <h2 className="text-sm font-medium text-foreground">Getting started</h2>
            <Badge variant={completedCount === 3 ? "success" : "secondary"} size="sm" className="tabular-nums">
              {completedCount} of 3
            </Badge>
          </div>
          <div className="flex items-center gap-1.5">
            {!hosted && onStartGuide ? (
              <Button type="button" variant="ghost" size="xs" onClick={onStartGuide}>
                Setup guide
              </Button>
            ) : null}
            <Button type="button" variant="ghost" size="xs" onClick={onDismiss} aria-label="Dismiss getting started checklist">
              <XIcon />
              Dismiss
            </Button>
          </div>
        </div>
        <RowList className="rounded-none border-0 bg-transparent">
          <li className="flex flex-col gap-2.5 px-4 py-3 text-sm sm:flex-row sm:items-center sm:justify-between sm:gap-3">
            <div className="flex min-w-0 flex-1 items-start gap-3">
              <StepBadge index={1} done={aiReady} />
              <div className="min-w-0 flex-1">
                <p className={cn("text-sm leading-5", aiReady ? "text-muted-foreground" : "font-medium text-foreground")}>
                  {aiReady ? <span className="sr-only">Done: </span> : null}
                  AI ready
                </p>
                <p className="mt-0.5 text-xs text-muted-foreground">{aiNote}</p>
              </div>
            </div>
            {!aiReady ? (
              <div className="flex shrink-0 flex-wrap items-center gap-2 pl-8 sm:pl-0">
                <Button type="button" variant="default" size="xs" onClick={onOpenProviders}>
                  Set up AI
                </Button>
              </div>
            ) : null}
          </li>

          <li className="flex flex-col gap-2.5 px-4 py-3 text-sm sm:flex-row sm:items-center sm:justify-between sm:gap-3">
            <div className="flex min-w-0 flex-1 items-start gap-3">
              <StepBadge index={2} done={marketplaceConnected} />
              <div className="min-w-0 flex-1">
                <p className={cn("text-sm leading-5", marketplaceConnected ? "text-muted-foreground" : "font-medium text-foreground")}>
                  {marketplaceConnected ? <span className="sr-only">Done: </span> : null}
                  Connect a marketplace
                </p>
                <p className="mt-0.5 text-xs text-muted-foreground">{marketplaceNote}</p>
              </div>
            </div>
            {!marketplaceConnected ? (
              <div className="flex shrink-0 flex-wrap items-center gap-2 pl-8 sm:pl-0">
                <Button
                  type="button"
                  variant={aiReady ? "default" : "outline"}
                  size="xs"
                  onClick={() => onOpenConnections("accounts")}
                >
                  Connect eBay or Etsy
                </Button>
              </div>
            ) : !bridgeConnected ? (
              <div className="flex shrink-0 flex-wrap items-center gap-2 pl-8 sm:pl-0">
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  onClick={() => onOpenConnections("connections")}
                >
                  Connect marketplaces
                </Button>
              </div>
            ) : null}
          </li>

          <li className="flex flex-col gap-2.5 px-4 py-3 text-sm sm:flex-row sm:items-center sm:justify-between sm:gap-3">
            <div className="flex min-w-0 flex-1 items-start gap-3">
              <StepBadge index={3} done={hasInventory} />
              <div className="min-w-0 flex-1">
                <p className={cn("text-sm leading-5", hasInventory ? "text-muted-foreground" : "font-medium text-foreground")}>
                  {hasInventory ? <span className="sr-only">Done: </span> : null}
                  Add your first inventory
                </p>
                <p className="mt-0.5 text-xs text-muted-foreground">{inventoryNote}</p>
              </div>
            </div>
            <div className="flex shrink-0 flex-wrap items-center gap-2 pl-8 sm:pl-0">
              <Button
                type="button"
                variant={aiReady && marketplaceConnected && !hasInventory ? "default" : "outline"}
                size="xs"
                disabled={creating}
                onClick={onCreateListing}
              >
                <PlusIcon />
                Create a listing
              </Button>
              <Button type="button" variant="outline" size="xs" onClick={onImportListings}>
                <DownloadIcon />
                Import existing listings
              </Button>
            </div>
          </li>
        </RowList>
      </Panel>
    </section>
  );
}

function StepBadge({ index, done }: { index: number; done: boolean }) {
  return (
    <span
      aria-hidden="true"
      className={cn(
        "mt-px inline-flex size-5 shrink-0 items-center justify-center rounded-full text-2xs font-semibold tabular-nums",
        done ? "bg-success/16 text-success-foreground" : "bg-muted text-muted-foreground ring-1 ring-border ring-inset",
      )}
    >
      {done ? <CheckIcon className="size-3" strokeWidth={3} /> : index}
    </span>
  );
}

function Step({
  index,
  done,
  label,
  children,
}: {
  index: number;
  done: boolean;
  label: string;
  children?: ReactNode;
}) {
  return (
    <li className="flex gap-3 px-4 py-3.5">
      <StepBadge index={index} done={done} />
      <div className="min-w-0 flex-1">
        <p className={cn("text-sm leading-5", done ? "text-muted-foreground" : "font-medium text-foreground")}>
          {done ? <span className="sr-only">Done: </span> : null}
          {label}
        </p>
        {children}
      </div>
    </li>
  );
}

function Note({ children }: { children: ReactNode }) {
  return <p className="mt-1 text-xs text-muted-foreground">{children}</p>;
}

/** Hosted web first-run checklist shown to new sellers before their first listing. */
export function HostedSetupChecklistView({
  managedAI,
  providerConfigured,
  connectionsStatus = "ready",
  ebayConnected,
  etsyConnected,
  bridgeConnected = false,
  creating,
  onOpenProviders,
  onOpenConnections,
  onRetryConnections,
  onCreate,
}: HostedSetupChecklistViewProps) {
  let stepNumber = 1;
  const aiStep = !managedAI ? stepNumber++ : null;
  const directStep = stepNumber++;
  const chromeStep = stepNumber++;
  const createStep = stepNumber++;
  const directDone = connectionsStatus === "ready" && (ebayConnected || etsyConnected);
  const directNote = connectionsStatus === "loading"
    ? "Checking eBay and Etsy connections…"
    : connectionsStatus === "error"
      ? "Could not check eBay and Etsy connections."
      : ebayConnected && etsyConnected
        ? "eBay and Etsy connected."
        : ebayConnected
          ? "eBay connected. You can also connect Etsy anytime in Settings."
          : etsyConnected
            ? "Etsy connected. You can also connect eBay anytime in Settings."
            : "Sign in directly from your browser — no extension needed for eBay or Etsy.";
  const showOpenConnections = connectionsStatus === "ready" && !(ebayConnected && etsyConnected);
  const retryConnections = connectionsStatus === "error" ? onRetryConnections : undefined;

  return (
    <Empty className="flex-1 overflow-y-auto">
      <div className="flex w-full max-w-md flex-col gap-6">
        <EmptyHeader className="max-w-none">
          <EmptyTitle>Turn product photos into marketplace-ready drafts</EmptyTitle>
          <EmptyDescription>
            Create your first listing now, or connect marketplaces first so you’re ready to cross-list.
          </EmptyDescription>
        </EmptyHeader>
        <ol className="divide-y divide-border overflow-hidden rounded-xl border border-border bg-card text-left shadow-xs/5">
          {aiStep !== null ? (
            <Step index={aiStep} done={providerConfigured} label="Add an AI provider key to generate listings.">
              {providerConfigured ? (
                <Note>AI provider ready.</Note>
              ) : (
                <div className="mt-2.5 flex flex-wrap gap-2">
                  <Button type="button" variant="outline" size="sm" onClick={onOpenProviders}>
                    Open AI settings
                  </Button>
                </div>
              )}
            </Step>
          ) : null}
          <Step index={directStep} done={directDone}
            label={showOpenConnections ? "Connect eBay or Etsy in Settings." : "eBay and Etsy connections"}>
            <Note>{directNote}</Note>
            {retryConnections || showOpenConnections ? (
              <div className="mt-2.5 flex flex-wrap gap-2">
                {retryConnections ? (
                  <Button type="button" variant="outline" size="sm" onClick={retryConnections}>
                    Retry
                  </Button>
                ) : null}
                {showOpenConnections ? (
                  <Button type="button" variant="outline" size="sm" onClick={onOpenConnections}>
                    Open Connections
                  </Button>
                ) : null}
              </div>
            ) : null}
          </Step>
          <Step
            index={chromeStep}
            done={bridgeConnected}
            label="Optional: connect Chrome with Anteroom Bridge for Poshmark, Mercari, and Depop."
          >
            {bridgeConnected ? (
              <Note>Anteroom Bridge connected in Chrome.</Note>
            ) : (
              <>
                <Note>
                  Install Anteroom Bridge in desktop Google Chrome when you want to list on those marketplaces, then connect it in Settings → Connections.
                </Note>
                <div className="mt-2.5 flex flex-wrap gap-2">
                  <Button type="button" variant="outline" size="sm" onClick={onOpenConnections}>
                    Connect Anteroom Bridge
                  </Button>
                </div>
              </>
            )}
          </Step>
          <Step index={createStep} done={false} label="Create a listing or import existing listings.">
            <div className="mt-2.5 flex flex-wrap gap-2">
              <Button
                type="button"
                size="sm"
                disabled={creating}
                onClick={onCreate}
              >
                Create a listing
              </Button>
              <Button type="button" variant="outline" size="sm" onClick={onOpenConnections}>
                Import existing listings
              </Button>
            </div>
            {!providerConfigured ? (
              <Note>You can add photos now and configure an AI provider key before generating.</Note>
            ) : null}
          </Step>
        </ol>
      </div>
    </Empty>
  );
}

/** Queries the seller's direct marketplace and Chrome Bridge connections for the hosted onboarding checklist. */
export function HostedSetupChecklist(props: HostedSetupChecklistProps) {
  const bridge = useChromeBridge();
  const { data, isFetching, isError, refetch } = useQuery({
    queryKey: ["direct-connections"],
    queryFn: api.directConnections.status,
    staleTime: 30_000,
    retry: false,
  });
  // Preserve cached results during background refreshes; only report loading or error when no data exists yet.
  const connectionsStatus = data !== undefined ? "ready" : isError && !isFetching ? "error" : "loading";
  return (
    <HostedSetupChecklistView
      {...props}
      connectionsStatus={connectionsStatus}
      ebayConnected={Boolean(data?.accounts?.ebay?.connected)}
      etsyConnected={Boolean(data?.accounts?.etsy?.connected)}
      bridgeConnected={Boolean(bridge?.connected)}
      onRetryConnections={() => { void refetch(); }}
    />
  );
}

/** First-run steps on the empty listings view, laid out as T3 Code's Empty card. */
export function SetupChecklist({
  providerConfigured,
  chromeAvailable,
  extensionConnected,
  creating,
  onOpenSettings,
  onOpenConnections,
  onStartGuide,
  onCreate,
}: SetupChecklistProps) {
  return (
    <Empty className="flex-1 overflow-y-auto">
      <div className="flex w-full max-w-md flex-col gap-6">
        <EmptyHeader className="max-w-none">
          <EmptyTitle>Turn product photos into marketplace-ready drafts</EmptyTitle>
          <EmptyDescription>Create and generate listings without Chrome. Connect marketplaces when you’re ready to list.</EmptyDescription>
        </EmptyHeader>
        <ol className="divide-y divide-border overflow-hidden rounded-xl border border-border bg-card text-left shadow-xs/5">
          <Step index={1} done={providerConfigured} label="Sign in with ChatGPT or Claude, or add an API key.">
            {providerConfigured ? (
              <Note>Ready to generate listings.</Note>
            ) : (
              <div className="mt-2.5 flex flex-wrap gap-2">
                {onStartGuide ? (
                  <Button type="button" size="sm" onClick={onStartGuide}>
                    Start setup guide
                  </Button>
                ) : null}
                <Button type="button" variant="outline" size="sm" onClick={onOpenSettings}>
                  Open Settings
                </Button>
              </div>
            )}
          </Step>
          <Step
            index={2}
            done={extensionConnected}
            label="Optional: connect desktop Chrome with Anteroom Bridge for Poshmark, Mercari and Depop."
          >
            <Note>eBay and Etsy use connected accounts and do not need Anteroom Bridge.</Note>
            {!chromeAvailable ? (
              <Note>
                Install{" "}
                <a className="underline underline-offset-2" href="https://www.google.com/chrome" target="_blank" rel="noreferrer">
                  Google Chrome
                </a>
                {" "}on a computer when you want to list on those marketplaces. You can create drafts now.
              </Note>
            ) : extensionConnected ? (
              <Note>Anteroom Bridge connected.</Note>
            ) : (
              <>
                <ConnectChromeButton className="mt-2.5" />
                <ExtensionLoadPath compact />
              </>
            )}
          </Step>
          <Step index={3} done={false} label="Create a listing or import existing listings.">
            <div className="mt-2.5 flex flex-wrap gap-2">
              <Button
                type="button"
                size="sm"
                disabled={creating || !providerConfigured}
                onClick={onCreate}
              >
                Create a listing
              </Button>
              {onOpenConnections ? (
                <Button type="button" variant="outline" size="sm" onClick={onOpenConnections}>
                  Import existing listings
                </Button>
              ) : null}
            </div>
            {!providerConfigured ? <Note>Set up listing AI first so Ant can draft the listing.</Note> : null}
          </Step>
        </ol>
      </div>
    </Empty>
  );
}
