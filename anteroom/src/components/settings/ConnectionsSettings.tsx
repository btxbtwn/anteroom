import { useEffect, useState, type ReactNode } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { BUSY_POLL_MS, EXTENSION_STATUS_POLL_MS, IDLE_POLL_MS, pollMs } from "../../api/polling";
import { isUnsupportedBridgeBrowser } from "../../cloud/chromeNotice";
import { HOSTED_ORIGIN, useMacApp } from "../../lib/macApp";
import { extensionConnection } from "../ExtensionStatus";
import { StatusDot } from "../StatusDot";
import { CheckIcon, ChevronRightIcon, CopyIcon, ExternalLinkIcon } from "lucide-react";
import { CHROME_WEB_STORE_URL } from "../../api/chromeBridge";
import { api } from "../../api/client";
import type { MarketplaceCloudResult, MarketplaceCloudSessions, MarketplaceCloudStatus } from "../../api/contract.gen";
import { directAccountKey, type DirectAccountStatus, type DirectMarketplace } from "../../api/directConnections";
import type { ImportMarketplace } from "../../api/inventoryImport";
import {
  EXTENSION_SESSION_NAMES,
  chromeSessionPresentation,
  type ExtensionSession,
  type ExtensionSessionMarket,
} from "../../api/marketplaceSessions";
import { ConnectChromeButton } from "../ConnectChromeButton";
import { ExtensionLoadPath } from "../ExtensionLoadPath";
import { MarketplaceLogo } from "../MarketplaceLogo";
import { Button, buttonVariants } from "../ui/button";
import { Select, SelectItem, SelectPopup, SelectTrigger, SelectValue } from "../ui/select";
import { Spinner } from "../ui/spinner";
import { Switch } from "../ui/switch";
import { SettingsCode, SettingsGroup, SettingsNote, SettingsRow, SettingsSection } from "./SettingsLayout";
import { SaleDetectionTracker } from "./SaleDetectionTracker";
import { useWorkspaceRuntime } from "../../app/runtime";
import { useChromeBridge } from "../../app/chromeBridge";
import { confirmDialog } from "../../ui/confirmDialog";
import { OrderRecovery } from "../OrderRecovery";
import { MarketplaceImportButton, MarketplaceImportStatus } from "./MarketplaceImport";

/** Opens a marketplace's full-width Import screen in Settings. */
type OpenImport = (marketplace: ImportMarketplace) => void;

function ExtensionConnectionRow() {
  const { data } = useQuery({
    queryKey: ["extension-status"],
    queryFn: api.extension.status,
    refetchInterval: () => pollMs(EXTENSION_STATUS_POLL_MS),
  });
  const connection = extensionConnection(data);
  return (
    <SettingsRow
      title="Extension"
      description={connection.detail}
      control={
        <span className="flex items-center gap-1.5 text-xs text-foreground">
          <StatusDot tone={connection.tone} />
          {connection.label}
        </span>
      }
    />
  );
}

const DIRECT_MARKETPLACES: { id: DirectMarketplace; name: string; what: string }[] = [
  {
    id: "ebay",
    name: "eBay",
    what: "List directly on eBay, get sale alerts, and send offers to interested buyers from Automations → eBay offers.",
  },
  {
    id: "etsy",
    name: "Etsy",
    what: "List through Etsy’s official API, and receive sale notifications so you can delist sold items elsewhere.",
  },
];

const CHROME_MARKET_ORDER: ExtensionSessionMarket[] = ["poshmark", "mercari", "depop"];

/** Builds a row's Detect sales switch once the row knows whether its account can be checked. */
type SalesSwitch = (blockedReason: string | null) => ReactNode;

function MarketplaceSalesSwitch({
  name,
  enabled,
  pending,
  blockedReason,
  onChange,
}: {
  name: string;
  enabled: boolean;
  pending: boolean;
  /** Why sales can't be checked yet. The switch shows off until then; the saved choice is kept. */
  blockedReason: string | null;
  onChange: (enabled: boolean) => void;
}) {
  return (
    <span className="flex items-center gap-1.5 text-xs text-muted-foreground">
      {blockedReason ?? "Detect sales"}
      <Switch
        size="sm"
        checked={blockedReason ? false : enabled}
        disabled={pending || Boolean(blockedReason)}
        aria-label={`Sale detection for ${name}`}
        onCheckedChange={onChange}
      />
    </span>
  );
}

function directAccountState(account: DirectAccountStatus | undefined): {
  tone: "success" | "warning" | "error" | "muted";
  label: string;
} {
  if (account?.connected) return { tone: "success", label: account.label ? `Connected as ${account.label}` : "Connected" };
  if (account?.pending) return { tone: "warning", label: "Waiting for sign-in" };
  if (account?.error) return { tone: "error", label: "Not connected" };
  return { tone: "muted", label: "Not connected" };
}

export function DirectConnectionRow({
  marketplace,
  account,
  salesSwitch,
  checkError,
  onOpenImport,
}: {
  marketplace: (typeof DIRECT_MARKETPLACES)[number];
  account: DirectAccountStatus | undefined;
  salesSwitch?: SalesSwitch;
  checkError?: string | null;
  onOpenImport?: OpenImport;
}) {
  const queryClient = useQueryClient();
  const { hosted } = useWorkspaceRuntime();
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["direct-connections"] });
  const connect = useMutation({
    mutationFn: async (popup?: Window | null) => {
      try {
        const result = await api.directConnections.connect(marketplace.id);
        // The Mac opens the page itself. On the web, navigate the synchronously opened tab (avoids popup blockers).
        if (hosted) {
          if (popup && !popup.closed) {
            try { popup.opener = null; } catch { /* ignore cross-origin restriction */ }
            popup.location.href = result.authorizeUrl;
          } else {
            window.open(result.authorizeUrl, "_blank", "noopener,noreferrer");
          }
        }
        return result;
      } catch (err) {
        if (popup && !popup.closed) popup.close();
        throw err;
      }
    },
    onSettled: refresh,
  });
  const startConnect = () => {
    const popup = hosted && typeof window !== "undefined" ? window.open("", "_blank") : null;
    connect.mutate(popup);
  };
  const cancel = useMutation({ mutationFn: () => api.directConnections.cancel(marketplace.id), onSettled: refresh });
  const disconnect = useMutation({ mutationFn: () => api.directConnections.disconnect(marketplace.id), onSettled: refresh });
  const state = directAccountState(account);
  const busy = connect.isPending || cancel.isPending || disconnect.isPending;
  const error = (connect.error || disconnect.error)?.message || account?.error || null;

  const confirmDisconnect = async () => {
    const ok = await confirmDialog(
      `Disconnect ${marketplace.name}?\nAnteroom stops checking ${marketplace.name} for sales and can’t list, update or delist there until you connect again. Listings already live on ${marketplace.name} stay up.`,
      { variant: "destructive", confirmLabel: "Disconnect" },
    );
    if (ok) disconnect.mutate();
  };

  const control = account?.connected ? (
    <Button size="xs" variant="outline" disabled={busy} onClick={() => void confirmDisconnect()}>
      {disconnect.isPending ? <Spinner /> : null}
      Disconnect
    </Button>
  ) : account?.pending ? (
    <Button size="xs" variant="ghost" disabled={busy} onClick={() => cancel.mutate()}>
      Cancel
    </Button>
  ) : (
    <Button size="xs" variant="outline" disabled={busy} onClick={startConnect}>
      {connect.isPending ? <Spinner /> : null}
      Connect
    </Button>
  );

  return (
    <SettingsRow
      id={`direct-${marketplace.id}`}
      title={
        <span className="flex items-center gap-2">
          <MarketplaceLogo id={marketplace.id} label={marketplace.name} size={16} />
          {marketplace.name}
        </span>
      }
      description={marketplace.what}
      status={
        <span className="flex items-center gap-1.5 text-xs text-muted-foreground">
          <StatusDot tone={state.tone} />
          {state.label}
        </span>
      }
      control={
        <span className="flex flex-wrap items-center justify-end gap-2">
          {salesSwitch?.(account?.connected ? null : "Connect to detect sales")}
          {onOpenImport ? <MarketplaceImportButton marketplace={marketplace.id} onOpen={onOpenImport} /> : null}
          {control}
        </span>
      }
    >
      {onOpenImport ? <MarketplaceImportStatus marketplace={marketplace.id} /> : null}
      {checkError ? <SettingsNote tone="error">{checkError}</SettingsNote> : null}
      {account?.pending && account.authorizeUrl ? (
        <SettingsNote>
          {hosted ? `Finish signing in on the ${marketplace.name} page.` : `Finish signing in on the ${marketplace.name} page that opened in your browser.`}{" "}
          <a className="underline underline-offset-2" href={account.authorizeUrl} target="_blank" rel="noreferrer">
            Open it again
          </a>
        </SettingsNote>
      ) : null}
      {error && !account?.pending ? <SettingsNote tone="error">{error}</SettingsNote> : null}
      {marketplace.id === "etsy" && account?.connected ? <EtsyListingDefaults /> : null}
      {marketplace.id === "ebay" && account?.connected ? (
        <EbayListingDefaults reconnecting={connect.isPending} onReconnect={startConnect} />
      ) : null}
    </SettingsRow>
  );
}

/** The shop profiles every new Etsy listing uses, chosen once instead of per listing. */
function EtsyListingDefaults() {
  const queryClient = useQueryClient();
  const profiles = useQuery({ queryKey: ["etsy-listing-profiles"], queryFn: () => api.etsy.listingProfiles(), staleTime: 60_000, retry: false });
  const defaults = useQuery({ queryKey: ["etsy-listing-defaults"], queryFn: () => api.etsy.listingDefaults(), retry: false });
  const save = useMutation({
    mutationFn: (next: { shipping: string; processing: string; returns: string }) =>
      api.etsy.setListingDefaults(next.shipping, next.processing, next.returns),
    onSuccess: (data) => queryClient.setQueryData(["etsy-listing-defaults"], data),
  });
  const shipping = defaults.data?.shipping_profile_id ?? "";
  const processing = defaults.data?.readiness_state_id ?? "";
  const returns = defaults.data?.return_policy_id ?? "";
  const choose = (next: { shipping?: string; processing?: string; returns?: string }) => {
    const value = {
      shipping: next.shipping ?? shipping, processing: next.processing ?? processing, returns: next.returns ?? returns,
    };
    if (value.shipping && value.processing && value.returns) save.mutate(value);
    else queryClient.setQueryData(["etsy-listing-defaults"], {
      shipping_profile_id: value.shipping || undefined,
      readiness_state_id: value.processing || undefined,
      return_policy_id: value.returns || undefined,
    });
  };
  const disabled = !profiles.data || save.isPending;
  const chosenCount = Number(Boolean(shipping)) + Number(Boolean(processing)) + Number(Boolean(returns));
  const incompleteChoice = chosenCount > 0 && chosenCount < 3;
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <Select value={shipping || null} onValueChange={(value) => choose({ shipping: value || "" })} disabled={disabled}
          items={profiles.data?.shipping.map((profile) => ({ value: profile.id, label: profile.title }))}>
          <SelectTrigger size="compact" className="w-52" aria-label="Default Etsy shipping profile"><SelectValue placeholder="Shipping profile" /></SelectTrigger>
          <SelectPopup>{profiles.data?.shipping.map((profile) => <SelectItem key={profile.id} value={profile.id}>{profile.title}</SelectItem>)}</SelectPopup>
        </Select>
        <Select value={processing || null} onValueChange={(value) => choose({ processing: value || "" })} disabled={disabled}
          items={profiles.data?.processing.map((profile) => ({ value: profile.id, label: profile.title }))}>
          <SelectTrigger size="compact" className="w-52" aria-label="Default Etsy processing profile"><SelectValue placeholder="Processing profile" /></SelectTrigger>
          <SelectPopup>{profiles.data?.processing.map((profile) => <SelectItem key={profile.id} value={profile.id}>{profile.title}</SelectItem>)}</SelectPopup>
        </Select>
        <Select value={returns || null} onValueChange={(value) => choose({ returns: value || "" })} disabled={disabled}
          items={profiles.data?.returns.map((profile) => ({ value: profile.id, label: profile.title }))}>
          <SelectTrigger size="compact" className="w-52" aria-label="Default Etsy return policy"><SelectValue placeholder="Return policy" /></SelectTrigger>
          <SelectPopup>{profiles.data?.returns.map((profile) => <SelectItem key={profile.id} value={profile.id}>{profile.title}</SelectItem>)}</SelectPopup>
        </Select>
        {save.isPending ? <Spinner /> : null}
      </div>
      {profiles.error || save.error ? <SettingsNote tone="error">{(save.error || profiles.error)?.message}</SettingsNote>
        : incompleteChoice ? <SettingsNote role="status">Choose all 3 defaults to save.</SettingsNote>
        : <SettingsNote>New Etsy listings use these profiles, with the package weight and size from each listing.</SettingsNote>}
    </div>
  );
}

const EBAY_DEFAULTS = [
  ["fulfillment", "fulfillment_policy_id", "eBay shipping policy"],
  ["payment", "payment_policy_id", "eBay payment policy"],
  ["return", "return_policy_id", "eBay return policy"],
  ["locations", "merchant_location_key", "eBay ships-from location"],
] as const;

/** Shown when the account has more than one policy/location to choose from, or is missing required eBay policies. */
function EbayListingDefaults({ reconnecting, onReconnect }: { reconnecting: boolean; onReconnect: () => void }) {
  const queryClient = useQueryClient();
  const profiles = useQuery({ queryKey: ["ebay-listing-profiles"], queryFn: () => api.ebay.listingProfiles(), staleTime: 60_000, retry: false });
  const defaults = useQuery({ queryKey: ["ebay-listing-defaults"], queryFn: () => api.ebay.listingDefaults(), retry: false });
  const save = useMutation({
    mutationFn: (next: Partial<Record<(typeof EBAY_DEFAULTS)[number][1], string>>) => api.ebay.setListingDefaults(next),
    onSuccess: (data) => queryClient.setQueryData(["ebay-listing-defaults"], data),
  });
  const several = EBAY_DEFAULTS.filter(([kind]) => (profiles.data?.[kind].length ?? 0) > 1);
  const missingPolicies = Boolean(
    profiles.data && (
      (profiles.data.fulfillment?.length ?? 0) === 0
      || (profiles.data.payment?.length ?? 0) === 0
      || (profiles.data.return?.length ?? 0) === 0
    ),
  );
  const missingLocations = Boolean(profiles.data && (profiles.data.locations?.length ?? 0) === 0);
  if (!profiles.error && several.length === 0 && !missingPolicies && !missingLocations) return null;
  const current = (key: (typeof EBAY_DEFAULTS)[number][1]) => defaults.data?.[key] ?? "";
  const choose = (key: (typeof EBAY_DEFAULTS)[number][1], value: string) => {
    if (!value) return;
    const next: Partial<Record<(typeof EBAY_DEFAULTS)[number][1], string>> = {};
    for (const [, name] of EBAY_DEFAULTS) {
      const chosen = name === key ? value : current(name);
      if (chosen) next[name] = chosen;
    }
    save.mutate(next);
  };
  return (
    <div className="flex flex-col gap-2">
      {several.length > 0 ? (
        <div className="flex flex-wrap items-center gap-2">
          {several.map(([kind, key, label]) => (
            <Select key={key} value={current(key) || null} onValueChange={(value) => choose(key, value || "")} disabled={save.isPending}
              items={profiles.data?.[kind].map((option) => ({ value: option.id, label: option.title }))}>
              <SelectTrigger size="compact" className="w-52" aria-label={label}><SelectValue placeholder={label} /></SelectTrigger>
              <SelectPopup>{profiles.data?.[kind].map((option) => <SelectItem key={option.id} value={option.id}>{option.title}</SelectItem>)}</SelectPopup>
            </Select>
          ))}
          {save.isPending ? <Spinner /> : null}
        </div>
      ) : null}
      {profiles.error && !save.error ? (
        <div className="flex flex-wrap items-center gap-2">
          <SettingsNote tone="error">{profiles.error.message}</SettingsNote>
          <Button size="xs" variant="outline" disabled={reconnecting} onClick={onReconnect}>
            {reconnecting ? <Spinner /> : null}
            Reconnect eBay
          </Button>
        </div>
      ) : save.error ? <SettingsNote tone="error">{save.error.message}</SettingsNote>
        : missingPolicies ? (
          <SettingsNote>
            Set up eBay Business Policies (shipping, payment, and returns) in eBay Seller Hub before listing on eBay.
          </SettingsNote>
        ) : missingLocations ? (
          <SettingsNote>
            Add your Ships from ZIP in Settings → Listings so eBay knows where items ship from.
          </SettingsNote>
        ) : several.length > 0 ? <SettingsNote>New eBay listings use the policy and location you choose here.</SettingsNote> : null}
    </div>
  );
}

const CHROME_SESSION_DETAILS: Record<ExtensionSessionMarket, string> = {
  depop: "Lists on Depop with the account signed in to Chrome.",
  poshmark: "Lists on Poshmark with the account signed in to Chrome.",
  mercari: "Keep desktop Chrome open for Mercari listing actions and sales checks. Anteroom Bridge remembers your sign-in after Chrome restarts.",
};

function SignInStatus({ state }: { state: ReturnType<typeof chromeSessionPresentation> }) {
  return (
    <span role="status" className="flex items-center gap-1.5 text-xs text-muted-foreground">
      <StatusDot tone={state.tone} />
      {state.label}
    </span>
  );
}

function ChromeSessionRow({
  marketplace,
  chromeReady,
  session,
  sessionUpdatedAt,
  checking,
  unavailable,
  salesSwitch,
  checkError,
  cloud,
  cloudConnected = false,
  hosted = false,
  onOpenImport,
}: {
  marketplace: ExtensionSessionMarket;
  chromeReady: boolean;
  session?: ExtensionSession;
  sessionUpdatedAt?: number;
  checking?: boolean;
  unavailable?: string | null;
  salesSwitch?: SalesSwitch;
  checkError?: string | null;
  cloud?: ReactNode;
  cloudConnected?: boolean;
  hosted?: boolean;
  onOpenImport?: OpenImport;
}) {
  const queryClient = useQueryClient();
  const name = EXTENSION_SESSION_NAMES[marketplace];
  const helpId = `${marketplace}-chrome-sign-in-help`;
  const help = cloud
    ? "Keep your sign-in in your browser. Leave Chrome open for listing actions and sales checks."
    : CHROME_SESSION_DETAILS[marketplace];
  const label = hosted || (session?.state !== "signed_in" && session?.state !== "expired") ? "Sign in" : "Sign in again";
  const [failedAttempt, setFailedAttempt] = useState<{
    session: ExtensionSession | undefined;
    updatedAt: number | undefined;
  } | null>(null);
  const connect = useMutation({
    mutationFn: async () => {
      const result = await api.marketplaceSessions.connect(marketplace);
      if (!result.ok) throw new Error(result.error || "Chrome could not confirm the sign-in. Try again.");
      return result;
    },
    onSuccess: (result) => {
      if (result.signed_in) setFailedAttempt(null);
      void queryClient.invalidateQueries({ queryKey: ["marketplace-sessions"] });
    },
    onError: () => {
      setFailedAttempt({ session, updatedAt: sessionUpdatedAt });
    },
  });
  const waiting = Boolean(connect.data && !connect.data.signed_in);
  const confirmedSinceFailure = Boolean(failedAttempt) && session?.state === "signed_in" && (
    failedAttempt!.session?.state !== "signed_in"
    || (sessionUpdatedAt !== undefined && failedAttempt!.updatedAt !== undefined && sessionUpdatedAt > failedAttempt!.updatedAt)
    || session !== failedAttempt!.session
  );
  const activeConnectError = connect.error && !confirmedSinceFailure ? connect.error : null;
  const activeFailedAttempt = Boolean(failedAttempt) && !confirmedSinceFailure;
  useEffect(() => {
    if (!waiting && !connect.error && !activeFailedAttempt) return;
    if (session?.state === "signed_in" && (waiting || confirmedSinceFailure)) {
      if (connect.data || connect.error) connect.reset();
      return;
    }
    const recheck = () => {
      void queryClient.invalidateQueries({ queryKey: ["marketplace-sessions"] });
    };
    window.addEventListener("focus", recheck);
    return () => window.removeEventListener("focus", recheck);
  }, [waiting, connect.error, connect.data, activeFailedAttempt, confirmedSinceFailure, session?.state, connect, queryClient]);
  const state = activeConnectError || (activeFailedAttempt && connect.isPending)
    ? { tone: "warning" as const, label: "Sign-in not confirmed" }
    : connect.isPending || waiting
      ? { tone: "muted" as const, label: "Waiting for sign-in in Chrome" }
      : checking
        ? { tone: "muted" as const, label: "Checking Chrome…" }
        : chromeSessionPresentation(session, chromeReady, undefined, unavailable);
  const effectiveSignedIn = cloudConnected || (chromeReady && session?.state === "signed_in");
  const salesBlocked = effectiveSignedIn ? null : !chromeReady && !cloud ? "Connect Chrome to detect sales" : "Sign in to detect sales";
  const signIn = (
    <span className="inline-flex flex-wrap items-center gap-1.5">
      <Button size="xs" variant="outline" className={hosted ? "pointer-coarse:h-11" : undefined}
        disabled={!chromeReady || connect.isPending}
        aria-label={hosted ? `Sign in to ${name} in Chrome` : undefined}
        aria-describedby={hosted ? helpId : undefined} onClick={() => connect.mutate()}>
        {connect.isPending ? <Spinner /> : null}
        {label}
      </Button>
      {waiting ? (
        <Button
          size="xs"
          variant="ghost"
          className={hosted ? "pointer-coarse:h-11" : undefined}
          onClick={() => void queryClient.refetchQueries({ queryKey: ["marketplace-sessions"] })}
        >
          Check sign-in
        </Button>
      ) : null}
    </span>
  );
  const chromeFeedback = activeConnectError
    ? <SettingsNote tone="error">{activeConnectError.message}</SettingsNote>
    : waiting
      ? <SettingsNote role="status">Finish signing in in Chrome, then return here or choose Check sign-in.</SettingsNote>
      : null;

  return (
    <SettingsRow
      id={`chrome-${marketplace}`}
      title={<span className="flex items-center gap-2"><MarketplaceLogo id={marketplace} label={name} size={16} />{name}</span>}
      description={cloud ? undefined : hosted ? <span id={helpId}>{help}</span> : help}
      status={cloud ? undefined : <SignInStatus state={state} />}
      control={
        <span className="flex flex-wrap items-center gap-2">
          {salesSwitch?.(salesBlocked)}
          {onOpenImport ? <MarketplaceImportButton marketplace={marketplace} onOpen={onOpenImport} /> : null}
          {cloud ? null : signIn}
        </span>
      }
    >
      {onOpenImport ? <MarketplaceImportStatus marketplace={marketplace} /> : null}
      {cloud ? (
        <div className="grid gap-3 border-t border-border/50 pt-3 sm:grid-flow-col sm:auto-cols-fr">
          <div role="group" aria-label="Chrome" className="min-w-0 space-y-2">
            <p className="text-xs font-medium text-foreground">Chrome</p>
            <SettingsNote id={helpId}>{help}</SettingsNote>
            <SignInStatus state={state} />
            {signIn}
            {chromeFeedback}
          </div>
          {cloud}
        </div>
      ) : chromeFeedback}
      {effectiveSignedIn && checkError ? <SettingsNote tone="error">Sale check failed: {checkError}</SettingsNote> : null}
    </SettingsRow>
  );
}

const CLOUD_SESSIONS_KEY = ["cloud-sessions"] as const;
type CloudSignInPending = { until: number; previousConnection?: string | null };

function awaitingCloudSignIn(pending: CloudSignInPending | undefined, session: MarketplaceCloudStatus | undefined) {
  return Boolean(pending && pending.until > Date.now()
    && (!session?.cloud_connected || session.connected_at === pending.previousConnection));
}

function CloudSignIn({
  session, statusError, checkedAt, pending, setPending, chromeReady, chromeSignedIn,
}: {
  session?: MarketplaceCloudStatus;
  statusError: boolean;
  checkedAt: number;
  pending?: CloudSignInPending;
  setPending: (pending?: CloudSignInPending) => void;
  chromeReady?: boolean;
  chromeSignedIn?: boolean;
}) {
  const queryClient = useQueryClient();
  const { account } = useWorkspaceRuntime();
  const marketplace = "poshmark";
  const name = EXTENSION_SESSION_NAMES[marketplace];
  const helpId = `${marketplace}-cloud-sign-in-help`;
  const [settledError, setSettledError] = useState<string | null>(null);
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: CLOUD_SESSIONS_KEY });
    void queryClient.invalidateQueries({ queryKey: ["marketplace-sessions"] });
  };
  useEffect(() => {
    if (!pending) return;
    const onMessage = (event: MessageEvent) => {
      const data = event.data as {
        source?: unknown;
        version?: unknown;
        event?: unknown;
        marketplace?: unknown;
        ok?: unknown;
        cancelled?: unknown;
        error?: unknown;
      } | null;
      if (
        event.source !== window
        || event.origin !== HOSTED_ORIGIN
        || data?.source !== "anteroom-extension"
        || data.version !== 1
        || data.event !== "cloud_session_settled"
        || data.marketplace !== marketplace
      ) return;
      setPending();
      if (data.ok !== true && !data.cancelled && typeof data.error === "string") {
        setSettledError(data.error);
      } else {
        setSettledError(null);
      }
      void queryClient.invalidateQueries({ queryKey: CLOUD_SESSIONS_KEY });
      void queryClient.invalidateQueries({ queryKey: ["marketplace-sessions"] });
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [pending, setPending, queryClient]);
  const acceptStatus = async (result: MarketplaceCloudResult) => {
    const confirmed = result.session;
    if (confirmed) {
      // A GET started before Test or Disconnect may still carry the previous status.
      await queryClient.cancelQueries({ queryKey: CLOUD_SESSIONS_KEY });
      queryClient.setQueryData<MarketplaceCloudSessions>(CLOUD_SESSIONS_KEY, (old) => old && ({
        ...old, sessions: { ...old.sessions, [marketplace]: confirmed },
      }), { updatedAt: queryClient.getQueryState(CLOUD_SESSIONS_KEY)?.dataUpdatedAt });
    }
    refresh();
  };
  const signIn = useMutation({
    mutationFn: async () => {
      setSettledError(null);
      if (!account) throw new Error("Sign in to Anteroom first.");
      const { token, seller_region } = await api.cloudSessions.connectToken(marketplace);
      const { cloudExtension } = await import("../../api/cloudExtension");
      const result = await cloudExtension(account).connectCloudSession(marketplace, token, seller_region);
      if (!result.ok) throw new Error(result.error || `Open Anteroom in desktop Chrome with Anteroom Bridge to sign in to ${name} in Cloud.`);
    },
    onSuccess: () => {
      setPending({ until: Date.now() + 180_000, previousConnection: session?.connected_at });
      refresh();
    },
    onError: () => setPending(),
  });
  const verify = useMutation({ mutationFn: () => api.cloudSessions.verify(marketplace), onSuccess: acceptStatus, onError: refresh });
  const disconnect = useMutation({
    mutationFn: () => api.cloudSessions.disconnect(marketplace),
    onSuccess: (result) => { setPending(); return acceptStatus(result); },
    onError: refresh,
  });
  const waiting = awaitingCloudSignIn(pending, session);
  const needsChromeFirst = !session?.cloud_connected && chromeSignedIn === false;
  const testUnconfirmed = Boolean(verify.error || (verify.data && !verify.data.ok));
  let state: ReturnType<typeof chromeSessionPresentation>;
  if (statusError) state = { tone: "muted", label: "Could not check Cloud" };
  else if (!session) state = { tone: "muted", label: "Checking Cloud…" };
  else if (session.cloud_connected && testUnconfirmed) state = { tone: "warning", label: "Sign-in not verified" };
  else state = chromeSessionPresentation({
    state: session.cloud_connected ? "signed_in" : session.state === "expired" ? "expired" : "signed_out",
    expires_at: session.expires_at ?? null,
    label: session.label ?? null,
    expiring: session.expiring,
  }, true);
  const busy = signIn.isPending || verify.isPending || disconnect.isPending;
  const error = settledError || signIn.error?.message || verify.error?.message || verify.data?.error
    || disconnect.error?.message || disconnect.data?.error || session?.last_error;
  const verified = verify.data?.ok && session?.cloud_connected && !statusError
    && verify.data.session?.connected_at === session.connected_at;
  return (
    <div role="group" aria-label="Cloud" className="min-w-0 space-y-2 border-t border-border/50 pt-3 sm:border-t-0 sm:border-l sm:pt-0 sm:pl-3">
      <p className="text-xs font-medium text-foreground">Cloud</p>
      <SettingsNote id={helpId}>
        Anteroom saves an encrypted sign-in so listing actions, sales checks, and enabled automations can run with Chrome closed.
      </SettingsNote>
      <SignInStatus state={state} />
      {checkedAt && !statusError ? (
        <SettingsNote>Checked {new Date(checkedAt).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" })}</SettingsNote>
      ) : null}
      <div className="flex flex-wrap gap-2">
        <Button size="xs" variant="outline" className="pointer-coarse:h-11"
          disabled={busy || needsChromeFirst} aria-label={`Sign in to ${name} in Cloud`} aria-describedby={helpId}
          onClick={() => { setSettledError(null); verify.reset(); disconnect.reset(); signIn.mutate(); }}>
          {signIn.isPending || waiting ? <Spinner /> : null}
          Sign in
        </Button>
        {waiting ? (
          <Button size="xs" variant="ghost" className="pointer-coarse:h-11" onClick={() => setPending()}>
            Cancel
          </Button>
        ) : null}
        {session?.cloud_connected ? (
          <Button size="xs" variant="ghost" className="pointer-coarse:h-11"
            disabled={busy} aria-label={`Test ${name} cloud connection`}
            onClick={() => { signIn.reset(); disconnect.reset(); verify.mutate(); }}>
            {verify.isPending ? <Spinner /> : null}
            Test connection
          </Button>
        ) : null}
        {session?.cloud_connected || session?.state === "expired" ? (
          <Button size="xs" variant="ghost" className="pointer-coarse:h-11"
            disabled={busy} aria-label={`Disconnect ${name} from Cloud`}
            onClick={() => void confirmDialog(
              `Disconnect ${name} from Cloud?\nListing actions, sales checks and automations for ${name} will need Chrome open with Anteroom Bridge again. Listings already live on ${name} stay up.`,
              { variant: "destructive", confirmLabel: "Disconnect" },
            ).then((ok) => { if (ok) { signIn.reset(); verify.reset(); disconnect.mutate(); } })}>
            {disconnect.isPending ? <Spinner /> : null}
            Disconnect
          </Button>
        ) : null}
      </div>
      {needsChromeFirst ? (
        <SettingsNote>
          {chromeReady
            ? `Sign in to ${name} in Chrome first.`
            : `Connect Anteroom Bridge and sign in to ${name} in Chrome first.`}
        </SettingsNote>
      ) : null}
      {waiting ? <SettingsNote role="status">Confirm the cloud sign-in in the Anteroom Bridge popup.</SettingsNote> : null}
      {verify.isPending ? <SettingsNote role="status">Testing connection…</SettingsNote> : null}
      {verified ? <SettingsNote role="status">Cloud sign-in verified.</SettingsNote> : null}
      {error ? <SettingsNote tone="error">{error}</SettingsNote> : null}
    </div>
  );
}

function HostedChromeSessions({ salesSwitch, checks, onOpenImport }: {
  salesSwitch?: (marketplace: string, name: string) => SalesSwitch;
  checks?: Record<string, string>;
  onOpenImport?: OpenImport;
}) {
  const [pending, setPending] = useState<CloudSignInPending>();
  const bridge = useChromeBridge();
  const chrome = useQuery({
    queryKey: ["marketplace-sessions"],
    queryFn: api.marketplaceSessions.status,
    retry: false,
    refetchInterval: (query) => pollMs(query.state.status === "error" ? 15_000 : 60_000),
  });
  const chromeReady = chrome.isSuccess && chrome.data?.chrome_connected !== false;
  const chromeSessions = chrome.data?.chrome_sessions ?? chrome.data?.sessions;
  const cloud = useQuery({
    queryKey: CLOUD_SESSIONS_KEY,
    queryFn: ({ signal }) => api.cloudSessions.status({ signal }),
    retry: false,
    refetchOnWindowFocus: "always",
    refetchInterval: (query) => pollMs(
      awaitingCloudSignIn(pending, query.state.data?.sessions.poshmark) ? BUSY_POLL_MS : IDLE_POLL_MS,
    ),
  });

  return (
    <>
      {CHROME_MARKET_ORDER.map((marketplace) => {
        const chromeSession = chromeSessions?.[marketplace];
        const cloudEnabled = marketplace === "poshmark" && cloud.data?.enabled.includes(marketplace);
        const cloudSession = cloudEnabled ? cloud.data?.sessions.poshmark : undefined;
        return (
          <ChromeSessionRow key={marketplace} marketplace={marketplace} chromeReady={chromeReady}
            session={chromeSession?.mode === "cloud" ? undefined : chromeSession}
            sessionUpdatedAt={chrome.dataUpdatedAt}
            checking={chrome.isPending} unavailable={chrome.error?.message}
            salesSwitch={salesSwitch?.(marketplace, EXTENSION_SESSION_NAMES[marketplace])} checkError={checks?.[marketplace]} hosted
            cloudConnected={cloudSession?.cloud_connected} onOpenImport={onOpenImport}
            cloud={cloudEnabled ? (
              <CloudSignIn
                session={cloudSession}
                statusError={cloud.isError}
                checkedAt={cloud.dataUpdatedAt}
                pending={pending}
                setPending={setPending}
                chromeReady={chromeReady}
                chromeSignedIn={chromeReady && chromeSession?.state === "signed_in"}
              />
            ) : null} />
        );
      })}
      {/* With a Bridge connection, Chrome below has the Web Store link; only a failed status check is left to say. */}
      {bridge && !cloud.isError && !chrome.isError ? null : (
        <SettingsRow
          title="Sign-in setup"
          description="Start marketplace sign-in in desktop Chrome with Anteroom Bridge."
          control={bridge ? undefined : (
            <Button size="xs" variant="outline" render={<a href={CHROME_WEB_STORE_URL} target="_blank" rel="noopener noreferrer" />}>
              <ExternalLinkIcon />
              Chrome Web Store
            </Button>
          )}
        >
          {cloud.isError ? <SettingsNote tone="error">Cloud status is unavailable. {cloud.error.message}</SettingsNote> : null}
          {chrome.isError ? <SettingsNote>{chrome.error.message}</SettingsNote> : null}
        </SettingsRow>
      )}
    </>
  );
}

const AUTODELIST_CONFIRM = "Delist sold items automatically?\nWhen an item sells, Anteroom takes it down from the other marketplaces it’s still live on, without asking each time — never the marketplace where it sold. You can turn this off anytime.";
const AUTO_ADJUST_CONFIRM = "Adjust quantities automatically?\nWhen you sell one of several, Anteroom lowers the quantity on the other marketplaces it’s live on, without asking each time — never the marketplace where it sold. On Mercari, which allows one per listing, it lists the next one as a new listing. You can turn this off anytime.";

/** Turning on a setting that acts without asking per sale asks first; turning it off doesn't. */
async function turnOn(checked: boolean, question: string, save: (checked: boolean) => void) {
  if (checked && !(await confirmDialog(question, { confirmLabel: "Turn on" }))) return;
  save(checked);
}

/** Manual eBay and Etsy order recovery, closed until the seller needs it. */
function RecoverOrders({ accounts }: { accounts: Partial<Record<DirectMarketplace, DirectAccountStatus>> | undefined }) {
  const connected = DIRECT_MARKETPLACES.filter((marketplace) => accounts?.[marketplace.id]?.connected);
  if (!connected.length) return null;
  return (
    <details id="recover-orders" tabIndex={-1} className="group outline-none">
      <summary className="flex min-h-11 cursor-pointer list-none items-center gap-2 px-3 text-sm text-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset sm:min-h-12 sm:px-4 [&::-webkit-details-marker]:hidden">
        <ChevronRightIcon aria-hidden className="size-3.5 shrink-0 text-muted-foreground transition-transform group-open:rotate-90 motion-reduce:transition-none" />
        <span className="min-w-0 flex-1">
          Recover older orders
          <span className="block text-xs text-muted-foreground">Find {connected.map((marketplace) => marketplace.name).join(" or ")} sales Anteroom missed, from the last 90 days.</span>
        </span>
      </summary>
      <div className="flex flex-col gap-6 px-3 pt-1 pb-4 sm:px-4">
        {connected.map((marketplace) => {
          const account = accounts![marketplace.id]!;
          return <OrderRecovery key={`${marketplace.id}:${directAccountKey(account)}`} marketplace={marketplace.id} connectedAt={account.connectedAt} />;
        })}
      </div>
    </details>
  );
}

function HostedChromeBridgeBlock() {
  const bridge = useChromeBridge();
  const mac = useMacApp();
  if (bridge) {
    return (
      <SettingsSection id="connections" title="Anteroom Bridge">
        <ChromeBridgeRow />
      </SettingsSection>
    );
  }
  if (mac) {
    return (
      <SettingsSection id="connections" title="Anteroom Bridge">
        <SettingsRow
          title="Chrome required for browser marketplaces"
          description="This Mac app window can’t run Chrome extensions. Open myanteroom.com in desktop Google Chrome (or switch to Account › This Mac’s Listings) to connect Poshmark, Mercari, and Depop."
        />
      </SettingsSection>
    );
  }
  return null;
}

function DesktopChromeBridgeBlock() {
  const [connectMessage, setConnectMessage] = useState<string | null>(null);
  return (
    <SettingsSection id="connections" title="Anteroom Bridge">
      <ExtensionConnectionRow />
      <SettingsRow
        title="Chrome"
        description="Needed only for Poshmark, Mercari and Depop: install Anteroom Bridge, then connect Chrome."
        control={
          <span className="flex flex-wrap items-center justify-end gap-2">
            <Button
              size="xs"
              variant="outline"
              render={<a href={CHROME_WEB_STORE_URL} target="_blank" rel="noopener noreferrer" />}
            >
              <ExternalLinkIcon />
              Chrome Web Store
            </Button>
            <ConnectChromeButton
              className={buttonVariants({ size: "xs", variant: "outline" })}
              onStatusMessage={setConnectMessage}
            />
          </span>
        }
      >
        {connectMessage ? <SettingsNote tone="warning">{connectMessage}</SettingsNote> : null}
      </SettingsRow>
    </SettingsSection>
  );
}

function MarketplaceSection({ onOpenImport }: { onOpenImport?: OpenImport }) {
  const queryClient = useQueryClient();
  // Chrome sign-ins and sale checks use the seller's connected browser on the web.
  const { hosted, features } = useWorkspaceRuntime();
  const bridge = useChromeBridge();
  const sessionWorkflows = !hosted || features.has("marketplace_sessions");
  const extension = useQuery({
    queryKey: ["extension-status"],
    queryFn: api.extension.status,
    refetchInterval: () => pollMs(EXTENSION_STATUS_POLL_MS),
    enabled: !hosted,
  });
  const direct = useQuery({
    queryKey: ["direct-connections"],
    queryFn: api.directConnections.status,
    refetchInterval: (query) => {
      const accounts = query.state.data?.accounts;
      return accounts && Object.values(accounts).some((account) => account.pending) ? pollMs(BUSY_POLL_MS) : pollMs(15000);
    },
  });
  const detection = useQuery({
    queryKey: ["sale-detection"],
    queryFn: () => api.settings.saleDetection(),
    refetchInterval: () => pollMs(60_000),
    enabled: sessionWorkflows,
  });
  const saveDetection = useMutation({
    mutationFn: ({ marketplace, enabled }: { marketplace: string; enabled: boolean }) =>
      api.settings.setSaleDetection(marketplace, enabled),
    onSuccess: (data) => queryClient.setQueryData(["sale-detection"], data),
  });
  const saveAutodelist = useMutation({
    mutationFn: (autodelist: boolean) => api.settings.setSaleAutodelist(autodelist),
    onSuccess: (data) => queryClient.setQueryData(["sale-detection"], data),
  });
  const saveAutoAdjust = useMutation({
    mutationFn: (autoAdjust: boolean) => api.settings.setSaleAutoAdjustQuantity(autoAdjust),
    onSuccess: (data) => queryClient.setQueryData(["sale-detection"], data),
  });
  const chromeReady = Boolean(extension.data?.connected);
  const chromeSessions = useQuery({
    queryKey: ["marketplace-sessions"],
    queryFn: api.marketplaceSessions.status,
    enabled: !hosted && chromeReady,
    retry: false,
    refetchInterval: !hosted && chromeReady ? () => pollMs(60_000) : false,
  });
  const accounts = direct.data?.accounts;
  const relay = direct.data?.relay;
  const recoverable = DIRECT_MARKETPLACES.some((marketplace) => accounts?.[marketplace.id]?.connected);
  const enabled = (marketplace: string) => detection.data?.enabled?.[marketplace] !== false;
  const salesSwitch = (marketplace: string, name: string): SalesSwitch => (blockedReason) => (
    <MarketplaceSalesSwitch
      name={name}
      enabled={enabled(marketplace)}
      pending={saveDetection.isPending}
      blockedReason={blockedReason}
      onChange={(next) => saveDetection.mutate({ marketplace, enabled: next })}
    />
  );
  const listening = DIRECT_MARKETPLACES
    .filter((marketplace) => accounts?.[marketplace.id]?.connected && enabled(marketplace.id))
    .map((marketplace) => marketplace.name);
  const autodelistRow = (
    <SettingsRow
      id="sale-autodelist"
      inlineControl
      title="Delist the other marketplaces"
      description="When an item sells, Anteroom takes it down from the other marketplaces it’s still listed on, and alerts you if one doesn’t come down."
      control={
        <span className="flex items-center gap-1.5 text-xs text-muted-foreground">
          {saveAutodelist.isPending ? (
            <span role="status" className="inline-flex items-center gap-1">
              <Spinner size="sm" tone="muted" aria-hidden role={undefined} />
              Saving…
            </span>
          ) : null}
          {detection.data === undefined ? (
            detection.error ? <span>Unavailable</span> : <span role="status">Loading…</span>
          ) : (
            <Switch
              size="sm"
              checked={detection.data.autodelist === true}
              disabled={saveAutodelist.isPending}
              aria-label="Delist the other marketplaces when something sells"
              onCheckedChange={(checked) => void turnOn(checked, AUTODELIST_CONFIRM, saveAutodelist.mutate)}
            />
          )}
        </span>
      }
    >
      {detection.error ? <SettingsNote tone="error">{detection.error.message}</SettingsNote> : null}
      {saveAutodelist.error ? <SettingsNote tone="error">{saveAutodelist.error.message}</SettingsNote> : null}
    </SettingsRow>
  );
  const autoAdjustRow = (
    <SettingsRow
      id="sale-auto-adjust-quantity"
      inlineControl
      title="Auto-adjust quantity"
      description="When you sell one of several, Anteroom lowers the quantity on the other marketplaces instead of taking the listing down."
      control={
        <span className="flex items-center gap-1.5 text-xs text-muted-foreground">
          {saveAutoAdjust.isPending ? (
            <span role="status" className="inline-flex items-center gap-1">
              <Spinner size="sm" tone="muted" aria-hidden role={undefined} />
              Saving…
            </span>
          ) : null}
          {detection.data === undefined ? (
            detection.error ? <span>Unavailable</span> : <span role="status">Loading…</span>
          ) : (
            <Switch
              size="sm"
              checked={detection.data.auto_adjust_quantity === true}
              disabled={saveAutoAdjust.isPending}
              aria-label="Auto-adjust quantity across marketplaces when stock remains"
              onCheckedChange={(checked) => void turnOn(checked, AUTO_ADJUST_CONFIRM, saveAutoAdjust.mutate)}
            />
          )}
        </span>
      }
    >
      {saveAutoAdjust.error ? <SettingsNote tone="error">{saveAutoAdjust.error.message}</SettingsNote> : null}
    </SettingsRow>
  );
  if (hosted) {
    const showBridgeAbove = bridge ? !bridge.connected : false;
    return (
      <>
        <SettingsSection id="accounts" title="Accounts">
          {DIRECT_MARKETPLACES.map((marketplace) => (
            <DirectConnectionRow key={marketplace.id} marketplace={marketplace} account={accounts?.[marketplace.id]}
              salesSwitch={sessionWorkflows ? salesSwitch(marketplace.id, marketplace.name) : undefined} checkError={detection.data?.checks?.[marketplace.id]}
              onOpenImport={onOpenImport} />
          ))}
          {!showBridgeAbove ? (
            <HostedChromeSessions salesSwitch={sessionWorkflows ? salesSwitch : undefined} checks={detection.data?.checks}
              onOpenImport={sessionWorkflows ? onOpenImport : undefined} />
          ) : null}
        </SettingsSection>
        {showBridgeAbove ? (
          <>
            <HostedChromeBridgeBlock />
            <SettingsSection title="Browser marketplaces">
              <HostedChromeSessions salesSwitch={sessionWorkflows ? salesSwitch : undefined} checks={detection.data?.checks}
                onOpenImport={sessionWorkflows ? onOpenImport : undefined} />
            </SettingsSection>
          </>
        ) : null}
        {sessionWorkflows || recoverable ? (
          <SettingsSection id="after-sale" title="After a sale">
            {sessionWorkflows ? <>
              <SettingsRow id="sale-detection" title="Sale detection"
                description="Anteroom checks each marketplace with Detect sales on and tells you when something sells; nothing comes down unless you turn that on below.">
                {saveDetection.error ? <SettingsNote tone="error">{saveDetection.error.message}</SettingsNote> : null}
              </SettingsRow>
              {autodelistRow}
              {autoAdjustRow}
            </> : null}
            <RecoverOrders accounts={accounts} />
          </SettingsSection>
        ) : null}
        {sessionWorkflows ? <SaleDetectionTracker /> : null}
        {!showBridgeAbove ? <HostedChromeBridgeBlock /> : null}
      </>
    );
  }
  const showDesktopBridgeAbove = !chromeReady;
  const chromeRows = (
    <>
      {CHROME_MARKET_ORDER.map((marketplace) => (
        <ChromeSessionRow
          key={marketplace}
          marketplace={marketplace}
          chromeReady={chromeReady}
          session={chromeSessions.data?.sessions[marketplace]}
          sessionUpdatedAt={chromeSessions.dataUpdatedAt}
          checking={chromeReady && chromeSessions.isPending}
          unavailable={chromeSessions.error?.message}
          salesSwitch={salesSwitch(marketplace, EXTENSION_SESSION_NAMES[marketplace])}
          checkError={detection.data?.checks?.[marketplace]}
          onOpenImport={onOpenImport}
        />
      ))}
      <SettingsRow
        title="Where the sign-in lives"
        description="Poshmark, Mercari and Depop sign-ins stay in Chrome, and Anteroom asks you to sign in again when one expires."
      />
    </>
  );
  return (
    <>
      <SettingsSection id="accounts" title="Accounts">
        {DIRECT_MARKETPLACES.map((marketplace) => (
          <DirectConnectionRow
            key={marketplace.id}
            marketplace={marketplace}
            account={accounts?.[marketplace.id]}
            salesSwitch={salesSwitch(marketplace.id, marketplace.name)}
            checkError={detection.data?.checks?.[marketplace.id]}
            onOpenImport={onOpenImport}
          />
        ))}
        {!showDesktopBridgeAbove ? chromeRows : null}
      </SettingsSection>
      {showDesktopBridgeAbove ? (
        <>
          <DesktopChromeBridgeBlock />
          <SettingsSection title="Browser marketplaces">
            {chromeRows}
          </SettingsSection>
        </>
      ) : null}
      <SettingsSection id="after-sale" title="After a sale">
        <SettingsRow
          id="sale-detection"
          title="Sale detection"
          description="Anteroom checks each marketplace with Detect sales on a few times an hour and tells you when something sells; nothing comes down unless you turn that on below."
          status={
            listening.length || (relay && !relay.connected && Object.values(accounts ?? {}).some((account) => account.connected)) ? (
              <span className="flex items-center gap-1.5 text-xs text-muted-foreground">
                <StatusDot tone={relay?.connected ? "success" : "warning"} />
                {relay?.connected
                  ? `Listening for ${listening.join(" and ")}`
                  : relay?.lastError || "Connecting"}
              </span>
            ) : null
          }
        >
          {saveDetection.error ? <SettingsNote tone="error">{saveDetection.error.message}</SettingsNote> : null}
          {relay?.skippedEvent ? <SettingsNote tone="error">{relay.skippedEvent}</SettingsNote> : null}
        </SettingsRow>
        {autodelistRow}
        {autoAdjustRow}
        <RecoverOrders accounts={accounts} />
      </SettingsSection>
      <SaleDetectionTracker />
      {!showDesktopBridgeAbove ? <DesktopChromeBridgeBlock /> : null}
    </>
  );
}

/** Anteroom Bridge in this Chrome, from the workspace's one connection: the account menu shows the same state. */
function ChromeBridgeRow() {
  const bridge = useChromeBridge();
  if (!bridge) return null;
  const { connection, notice, connected, pending, outdated, busy } = bridge;
  const unsupportedBrowser = !connected && isUnsupportedBridgeBrowser();
  const state = connection === null ? { tone: "muted" as const, label: "Checking Chrome…" }
    : outdated ? { tone: "warning" as const, label: "Update needed" }
    : connected ? { tone: "success" as const, label: connection.extensionVersion ? `Connected · ${connection.extensionVersion}` : "Connected" }
    : pending ? { tone: "warning" as const, label: "Waiting for approval in Chrome" }
    : unsupportedBrowser ? { tone: "muted" as const, label: "Desktop Chrome required" }
    : { tone: "muted" as const, label: "Not connected" };
  return (
    <SettingsRow
      id="chrome-bridge"
      title="Anteroom Bridge"
      description={notice?.message.join(" ") ?? (connected ? "Connected to desktop Chrome for Poshmark, Mercari, and Depop." : undefined)}
      status={
        <span role="status" className="flex items-center gap-1.5 text-xs text-muted-foreground">
          <StatusDot tone={state.tone} />
          {state.label}
        </span>
      }
      control={
        <span className="flex flex-wrap items-center justify-end gap-2">
          {outdated && notice?.action ? (
            <Button size="xs" variant="outline" className="pointer-coarse:h-11"
              render={<a href={notice.action.href} target="_blank" rel="noopener noreferrer" />}>
              <ExternalLinkIcon />
              Update Bridge
            </Button>
          ) : null}
          {connected ? (
            <Button size="xs" variant="outline" className="pointer-coarse:h-11" disabled={busy} onClick={() => void bridge.disconnect()}>
              {busy ? <Spinner /> : null}
              Disconnect
            </Button>
          ) : pending ? (
            <Button size="xs" variant="outline" className="pointer-coarse:h-11" disabled={busy} onClick={() => void bridge.connect()}>
              {busy ? <Spinner /> : null}
              Reopen approval window
            </Button>
          ) : unsupportedBrowser ? null : (
            <>
              <Button size="xs" variant="outline" className="pointer-coarse:h-11"
                render={<a href={CHROME_WEB_STORE_URL} target="_blank" rel="noopener noreferrer" />}>
                <ExternalLinkIcon />
                Chrome Web Store
              </Button>
              <Button size="xs" variant="outline" className="pointer-coarse:h-11" disabled={busy} onClick={() => void bridge.connect()}>
                {busy ? <Spinner /> : null}
                {busy ? "Connecting…" : "Connect"}
              </Button>
            </>
          )}
        </span>
      }
    />
  );
}

export function ConnectionsSettings({ onOpenImport }: { onOpenImport?: OpenImport }) {
  const { hosted } = useWorkspaceRuntime();
  if (hosted) {
    return <MarketplaceSection onOpenImport={onOpenImport} />;
  }
  return (
    <>
      <MarketplaceSection onOpenImport={onOpenImport} />
      <details id="advanced" className="group space-y-2.5">
        <summary className="flex min-h-7 pointer-coarse:min-h-11 cursor-pointer list-none items-center gap-2 rounded-md px-3 text-sm text-foreground/70 outline-none focus-visible:ring-2 focus-visible:ring-ring sm:px-4 [&::-webkit-details-marker]:hidden">
          <ChevronRightIcon aria-hidden className="size-3.5 shrink-0 text-muted-foreground transition-transform group-open:rotate-90" />
          Advanced
        </summary>
        <SettingsGroup>
          <SettingsRow
            id="extension-folder"
            title="Extension folder"
            description="Only if you load the extension yourself instead of from the Chrome Web Store: choose Load unpacked in chrome://extensions and pick this folder."
          >
            <ExtensionLoadPath compact hideHint />
          </SettingsRow>
          <TailscaleHttpsRow />
        </SettingsGroup>
      </details>
    </>
  );
}

type TailscaleStatus = Awaited<ReturnType<typeof api.settings.tailscale>>;

function TailscaleHttpsRow() {
  const queryClient = useQueryClient();
  const [copied, setCopied] = useState(false);
  const { data, isPending, isError, error } = useQuery({
    queryKey: ["settings-tailscale"],
    queryFn: api.settings.tailscale,
    refetchInterval: () => pollMs(IDLE_POLL_MS),
  });
  const enableMutation = useMutation({
    mutationFn: api.settings.enableTailscale,
    onSuccess: (payload) => {
      queryClient.setQueryData(["settings-tailscale"], payload);
    },
  });
  const disableMutation = useMutation({
    mutationFn: api.settings.disableTailscale,
    onSuccess: (payload) => {
      queryClient.setQueryData(["settings-tailscale"], payload);
    },
  });
  const busy = enableMutation.isPending || disableMutation.isPending;
  const actionError =
    (enableMutation.error as Error | null)?.message ||
    (disableMutation.error as Error | null)?.message ||
    null;

  async function copyUrl(url: string) {
    try {
      await navigator.clipboard.writeText(url);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false);
    }
  }

  const control = (() => {
    if (isPending || !data) {
      return (
        <span className="flex items-center gap-2 text-xs text-muted-foreground">
          <Spinner size="sm" tone="muted" />
          Checking
        </span>
      );
    }
    if (data.enabled) {
      return (
        <Button
          size="xs"
          variant="outline"
          disabled={busy || data.state === "conflict" || data.funnel}
          onClick={() => disableMutation.mutate()}
        >
          {disableMutation.isPending ? <Spinner /> : null}
          {disableMutation.isPending ? "Disabling" : "Disable"}
        </Button>
      );
    }
    const canEnable = data.installed && Boolean(data.dns_name) && data.state !== "conflict" && !data.funnel;
    return (
      <Button size="xs" variant="outline" disabled={busy || !canEnable} onClick={() => enableMutation.mutate()}>
        {enableMutation.isPending ? <Spinner /> : null}
        {enableMutation.isPending ? "Enabling" : "Enable"}
      </Button>
    );
  })();

  return (
    <SettingsRow
      id="tailscale-https"
      title="Tailscale HTTPS"
      description="Open this Mac’s Anteroom on your phone through Tailscale; only your own devices can reach it."
      control={control}
    >
      {isError ? (
        <SettingsNote tone="error">{(error as Error).message || "Could not read Tailscale status"}</SettingsNote>
      ) : null}
      {data ? <TailscaleStatusDetails data={data} copied={copied} onCopy={copyUrl} /> : null}
      {actionError ? <SettingsNote tone="error">{actionError}</SettingsNote> : null}
    </SettingsRow>
  );
}

function TailscaleStatusDetails({
  data,
  copied,
  onCopy,
}: {
  data: TailscaleStatus;
  copied: boolean;
  onCopy: (url: string) => void;
}) {
  if (!data.installed) {
    return (
      <SettingsNote>
        Install Tailscale on this Mac and your phone, sign in to the same account, then enable here.
      </SettingsNote>
    );
  }
  if (!data.dns_name) {
    return <SettingsNote tone="error">{data.error || "Sign in to Tailscale on this Mac first."}</SettingsNote>;
  }
  if (data.error && !data.enabled) {
    return <SettingsNote tone="error">{data.error}</SettingsNote>;
  }
  if (!data.enabled || !data.url) {
    return (
      <SettingsNote>
        After Enable, open the HTTPS link on any device on your Tailnet — same Anteroom, same listings.
      </SettingsNote>
    );
  }
  return (
    <div className="space-y-2">
      <div className="flex min-w-0 items-center gap-1 rounded-md border border-border/70 bg-muted/40 py-0.5 pr-0.5 pl-2">
        <SettingsCode className="min-w-0 flex-1 truncate bg-transparent px-0">{data.url}</SettingsCode>
        <Button size="xs" variant="ghost-muted" onClick={() => onCopy(data.url!)}>
          {copied ? <CheckIcon /> : <CopyIcon />}
          {copied ? "Copied" : "Copy link"}
        </Button>
        <Button
          size="xs"
          variant="ghost-muted"
          render={<a href={data.url} target="_blank" rel="noreferrer" />}
        >
          <ExternalLinkIcon />
          Open
        </Button>
      </div>
      <SettingsNote>
        On your phone: Tailscale app signed in → Safari/Chrome → paste this link. You are not running a second copy of Anteroom.
      </SettingsNote>
    </div>
  );
}
