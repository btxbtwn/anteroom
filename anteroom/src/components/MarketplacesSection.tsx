import { useChromeBridge } from "../app/chromeBridge";
import { useWorkspaceRuntime } from "../app/runtime";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangleIcon, BadgeDollarSignIcon, CalendarClockIcon, CheckCircle2Icon, CheckIcon, ChevronDownIcon, ChevronRightIcon, CircleIcon, ClockIcon, EllipsisIcon, ExternalLinkIcon, MinusCircleIcon, ReceiptIcon, SendIcon, SparklesIcon, SquarePenIcon, Trash2Icon, XCircleIcon } from "lucide-react";
import { createContext, type ReactNode, useCallback, useContext, useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { api } from "../api/client";
import { ApiRequestError } from "../api/transport";
import { pollMs } from "../api/polling";
import type { DelistMarketplace, MarketplaceListing, MarketplaceListings, MarketplaceMark, SaleMarketplace, SellerSale } from "../api/marketplaceListings";
import type { NativeDraft, NativeDrafts, NativeErrorField, NativeMarketplace, PreflightCheck, PreflightGap } from "../api/nativeMarketplaces";
import { EXTENSION_SESSION_MARKETS, type ExtensionSessionConnect, type ExtensionSessionMarket, type ExtensionSessions } from "../api/marketplaceSessions";
import { fromAgent } from "../lib/agentAttribution";
import { isBusyRefusal, useWaitlist, type WaitingAction } from "../lib/marketplaceWaitlist";
import { cn } from "../lib/utils";
import { usePhoneLayout } from "../lib/usePhoneLayout";
import { confirmDialog } from "../ui/confirmDialog";
import { AnteroomLogo } from "./AnteroomLogo";
import { ListEverywhereDialog, type ListChoice } from "./ListEverywhereDialog";
import { waitlist } from "./MarketplaceActivity";
import { MarketplaceHistory } from "./MarketplaceHistory";
import { MarketplaceLogo } from "./MarketplaceLogo";
import { MarkSoldForm } from "./MarkSoldForm";
import { deletable, delistPrompt, delistTargets } from "./marketplaceDelist";
import { marketplaceName } from "./marketplaceNames";
import { missingDetail, needsText } from "./readiness";
import { Button } from "./ui/button";
import { GlassButton } from "./liquid-glass/glass-button";
import { Collapsible, CollapsiblePanel, CollapsibleTrigger } from "./ui/collapsible";
import { Input } from "./ui/input";
import { Menu, MenuGroup, MenuGroupLabel, MenuItem, MenuPopup, MenuSeparator, MenuTrigger } from "./ui/menu";
import { Spinner } from "./ui/spinner";
import { useDraftScheduleEntry } from "./DraftScheduleControl";
import { isEbayInventoryLocationEdit } from "./listingChanges";
import {
  delistErrorKind,
  humanizeMarketplaceDetail,
  humanizeMarketplaceError,
  humanizeMarketplaceFieldMessage,
  inferSettingsTarget,
  isDeletedDraftError,
  isDepopAccountAddressError,
  marketplaceFieldLabel,
  recoveryFields,
  settingsTargetForField,
} from "./marketplaceErrors";
import { MarketplaceMessagesContext, uniqueMarketplaceMessages } from "./marketplaceMessages";
import { canonicalFieldKey, rowForField } from "./nativeFieldWarnings";
import { ebayPromotionMessage, ebayPromotionRate } from "../listingPaths";
import { useListingSessionActive } from "./listingSession";
import { refreshInventory } from "../api/inventoryRefresh";

type Marketplace = DelistMarketplace;
const ORDER: Marketplace[] = ["ebay", "etsy", "poshmark", "mercari", "depop"];

type Tone = "live" | "sold" | "neutral" | "busy" | "waiting" | "attention" | "failed" | "idle";
type Status = { tone: Tone; label: string; href?: string; hrefLabel?: string; detail?: string | null; said?: string | null; hasError?: boolean };

const BUSY = new Set(["saving", "publishing", "updating"]);
type ActionKind = "check" | "list" | "update" | "cancel" | "reset" | "reconnect";

/** A record whose job is running now. A busy state with no job running is unconfirmed until checked. */
export function isRunning(draft: NativeDraft | undefined): boolean {
  return Boolean(draft?.running) || (BUSY.has(draft?.state ?? "") && draft?.running === undefined);
}

/** What a reconnect found, so a success is not hidden behind the last refusal. */
export function reconnectText(name: string, session: ExtensionSessionConnect | undefined): string | null {
  if (!session) return null;
  if (session.signed_in) return `${name} is connected${session.label ? ` as ${session.label}` : ""}. Press List… again to list this item.`;
  return `${name} still needs a sign-in. Finish signing in in the Chrome tab, then choose Reconnect ${name} again.`;
}

function shippingRecovery(marketplace: Marketplace, draft: NativeDraft): string | null {
  return marketplace === "depop" && draft.error_code === "missing_fields"
    && recoveryFields(marketplace, draft).some((item) => item.field === "depop_specifics.parcelSize")
    ? "Check Package size here. Manage your default shipping address in Depop."
    : null;
}

/** The words chat gets for a refused List: which marketplace, plain-English explanations, and the fields to fix. */
export function askChatPrompt(marketplace: Marketplace, draft: NativeDraft): string {
  const name = marketplaceName(marketplace);
  const primary = humanizeMarketplaceError(draft.error, marketplace, {
    error_code: draft.error_code,
    error_fields: draft.error_fields,
  }) || "the listing was refused.";
  const lines = [`Listing this item on ${name} failed. Anteroom said: ${primary}`];
  const detail = humanizeMarketplaceDetail(draft.marketplace_message, marketplace, primary);
  if (detail) lines.push(`${name} said: ${detail}`);
  if (isDeletedDraftError(draft)) {
    lines.push(`The saved ${name} draft was deleted. Leave the listing fields as they are. I will press List again so Anteroom starts a new draft.`);
    return lines.join("\n");
  }
  const fields = recoveryFields(marketplace, draft);
  if (fields.length) lines.push(`Fields: ${fields.map((item) => `${item.field} (${item.message})`).join("; ")}`);
  const shipping = shippingRecovery(marketplace, draft);
  if (shipping) lines.push(`${shipping} Anteroom cannot edit that account address.`);
  lines.push(`Fill or fix those fields in this listing so ${name} accepts it. Do not list it; I will press List again.`);
  lines.push("Then tell me in plain words what you changed, naming fields as the form labels them. No codes or field keys.");
  return lines.join("\n");
}

function preflightChatPrompt(name: string, gaps: readonly PreflightGap[]): string {
  const blocking = gaps.some((gap) => gap.blocking);
  const single = gaps.length === 1;
  return [
    blocking
      ? `Anteroom suggests reviewing ${single ? "this field" : "these fields"}. You can still try listing on ${name}.`
      : `Anteroom may leave ${single ? "this field" : "these fields"} empty. You can still try listing on ${name}.`,
    ...gaps.map((gap) => `${gap.field}: ${gap.message}`),
    blocking
      ? `Fill ${single ? "that field" : "those fields"} in this listing. Do not list it; I will press List again.`
      : `Set ${single ? "it" : "each one"} to the closest of ${name}'s choices in this listing. Do not list it; I will press List again.`,
  ].join("\n");
}

// Problems outside the listing: chat cannot sign in, wait out a limit, fix an outage or check a result.
const NOT_FOR_CHAT = new Set(["signed_out", "challenge", "rate_limited", "network", "uncertain"]);

/** Whether chat can fix this refusal by changing the listing. */
export function chatCanFix(draft: NativeDraft, marketplace: Marketplace): boolean {
  if (NOT_FOR_CHAT.has(draft.error_code ?? "")) return false;
  if (isDepopAccountAddressError(marketplace, draft) || isDeletedDraftError(draft)) return false;
  const fields = recoveryFields(marketplace, draft);
  const editableFields = fields.filter((item) => !settingsTargetForField(item.field, marketplace));
  const settingsOnly = Boolean(inferSettingsTarget(marketplace, draft.error, draft.error_code, fields)) && editableFields.length === 0;
  return !settingsOnly;
}

function secondsUntil(iso: string | null | undefined, now: number): number {
  const at = iso ? Date.parse(iso) : NaN;
  return Number.isFinite(at) ? Math.max(0, Math.ceil((at - now) / 1000)) : 0;
}

const TONE_ICON: Record<Tone, ReactNode> = {
  live: <CheckCircle2Icon aria-hidden className="size-3.5 text-success" />,
  sold: <BadgeDollarSignIcon aria-hidden className="size-3.5 text-info" />,
  neutral: <MinusCircleIcon aria-hidden className="size-3.5 text-muted-foreground" />,
  busy: <Spinner size="sm" tone="muted" />,
  waiting: <ClockIcon aria-hidden className="size-3.5 text-muted-foreground" />,
  attention: <AlertTriangleIcon aria-hidden className="size-3.5 text-warning" />,
  failed: <XCircleIcon aria-hidden className="size-3.5 text-destructive" />,
  idle: <CircleIcon aria-hidden className="size-3.5 text-muted-foreground/60" />,
};

/**
 * What Mark as listed offers to correct: the seller's own link, while it still
 * names a listing. Never a link Anteroom deleted, and nothing while the last
 * action is unconfirmed: the seller is about to paste the listing that is
 * really there, and an old link would be one click from replacing it.
 */
export function markListedPrefill(entry: MarketplaceListing | undefined, unconfirmed: boolean): string {
  if (unconfirmed || entry?.source !== "seller" || entry.state === "deleted") return "";
  return entry.url ?? "";
}

interface MarkRequest { marketplace: Marketplace; state: MarketplaceMark; url?: string; relinkDeleted?: boolean; expectedJobId?: string }

/**
 * After the server refuses a link because Anteroom delisted that listing, the
 * one way to link it anyway: the seller says they just saw it live. Returns the
 * request to resend, or null. A request that already carried that answer, or
 * any other refusal, is never asked about again.
 */
export async function relinkAfterDeletedRefusal(error: unknown, request: MarkRequest,
  confirm: (message: string, options: { confirmLabel: string }) => Promise<boolean>): Promise<MarkRequest | null> {
  if (!(error instanceof ApiRequestError) || error.reason !== "deleted_listing" || request.relinkDeleted) return null;
  const name = marketplaceName(request.marketplace);
  const approved = await confirm(`${error.message}\nLink it anyway only if you just saw it live on ${name}.`, { confirmLabel: "It's still live" });
  return approved ? { ...request, relinkDeleted: true } : null;
}

/**
 * Keeps a slot's last height while its content is re-checked for a new
 * revision. The old answer is hidden (it may be stale), but the space stays,
 * so the form below does not jump up and back while a tap is on its way.
 */
function HeldWhileChecking({ checking, holdKey, children }: { checking: boolean; holdKey: string; children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  const [last, setLast] = useState<{ key: string; height: number } | null>(null);
  useLayoutEffect(() => {
    if (checking) return;
    // Measured after each settled answer; an equal value leaves state as it is.
    const height = ref.current?.offsetHeight ?? 0;
    setLast((previous) => previous?.key === holdKey && previous.height === height ? previous
      : height ? { key: holdKey, height } : null);
  }, [checking, holdKey, children]);
  const held = checking && last?.key === holdKey ? last.height : 0;
  if (!children && !held) return null;
  return (
    <div ref={ref} aria-busy={checking || undefined} style={held ? { minHeight: held } : undefined}>
      {children}
    </div>
  );
}

/** One status per marketplace. A live listing wins. Anything else is not listed; Anteroom holds the listing. */
export function rowStatus(marketplace: Marketplace, live: MarketplaceListing | undefined, draft: NativeDraft | undefined,
  _revisionId: string | null, etsyEligible: boolean): Status {
  if (live?.sold_here) return { tone: "sold", label: "Sold here", href: live.url ?? undefined, hrefLabel: "View" };
  const name = marketplaceName(marketplace);
  const draftError = humanizeMarketplaceError(draft?.error, marketplace, {
    error_code: draft?.error_code,
    error_fields: draft?.error_fields,
  });
  const formatSaid = (raw: string | null | undefined, primary: string | null | undefined) => {
    const clean = humanizeMarketplaceDetail(raw, marketplace, primary);
    if (!clean) return null;
    return clean.startsWith(`${name} `) ? clean : `${name} said: ${clean}`;
  };
  const saidFor = (primary: string | null | undefined) => formatSaid(draft?.marketplace_message, primary);
  if (draft && isRunning(draft)) {
    const detail = [draft.progress ? `${draft.progress.label}…` : null, fromAgent(draft.requested_by)].filter(Boolean).join(" · ");
    return { tone: "busy", label: draft.state === "updating" ? "Updating…" : draft.action === "save_draft" ? "Saving draft…" : "Listing…", detail: detail || null };
  }
  if (draft && (draft.state === "unknown" || BUSY.has(draft.state))) {
    const href = live?.state === "deleted" ? undefined : live?.url ?? undefined;
    if (draft.verification === "reconnect") return { tone: "attention", label: `Reconnect ${name}`,
      detail: "Reconnect this marketplace in Settings → Connections. Anteroom will check the result." };
    if (draft.verification === "waiting_for_chrome") return { tone: "waiting", label: "Waiting for Chrome", href,
      hrefLabel: "View", detail: "Anteroom will check when Chrome reconnects." };
    if (draft.verification === "checking") return { tone: "waiting", label: `Checking ${name}…`, href,
      hrefLabel: "View", detail: "You can leave this listing. Its status will update here." };
    if (draft.candidates?.length) return { tone: "attention", label: "Which listing is yours?", href, hrefLabel: "View",
      detail: "Several new Depop listings match this item. Choose the one you listed." };
    if (draft.verification === "needs_review") {
      const detail = `Anteroom couldn’t confirm the result. Check your ${name} shop before trying again.`;
      return { tone: "attention", label: "Needs review", href, hrefLabel: "View", detail, said: saidFor(detail) };
    }
    const detail = draftError || "Check the result before trying again.";
    return { tone: "attention", label: "Unconfirmed", href, hrefLabel: "View", detail, said: saidFor(detail) };
  }
  if (live?.state === "deleting") return { tone: "busy", label: "Delisting…" };
  if (live?.state === "deleted") {
    if (live.verification === "removed") return { tone: "neutral", label: "No longer listed",
      detail: `${name} confirmed the original listing is gone.` };
    if (draftError) return { tone: "failed", label: "Not listed", detail: draftError, said: saidFor(draftError), hasError: true };
    // The marketplace no longer had it: something else removed it, such as Vendoo or the seller.
    if (live.already_gone) {
      const detail = `${name} no longer had this listing when Anteroom went to delist it.`;
      return { tone: "neutral", label: "Already gone", detail,
        said: formatSaid(live.marketplace_message, detail) };
    }
    return { tone: "neutral", label: "Delisted" };
  }
  if (live?.state === "failed") {
    if (live.verification === "still_present") return { tone: "attention", label: `Still on ${name}`,
      href: live.url ?? undefined, hrefLabel: "View", detail: "The marketplace still has the original listing." };
    if (live.verification === "checking") return { tone: "waiting", label: "Checking removal…", href: live.url ?? undefined,
      hrefLabel: "View", detail: `Anteroom is checking the original listing on ${name}.` };
    if (live.verification === "waiting_for_chrome") return { tone: "waiting", label: "Waiting for Chrome",
      detail: "Anteroom will check the removal when Chrome reconnects." };
    if (live.verification === "reconnect") return { tone: "attention", label: "Reconnect marketplace",
      detail: `Reconnect ${name} in Settings → Connections to check this removal.` };
    if (live.verification === "needs_review") return { tone: "attention", label: "Removal unconfirmed",
      href: live.url ?? undefined, hrefLabel: "View", detail: "Check whether the original listing is still live." };
    const detail = humanizeMarketplaceError(live.error, marketplace, { error_code: live.error_code });
    return { tone: "failed", label: "Not delisted", href: live.url ?? undefined, hrefLabel: "View", detail,
      said: formatSaid(live.marketplace_message, detail), hasError: true };
  }
  // Anteroom records the revision it last sent, so it knows when the listing has
  // moved on. Without that record (listed elsewhere, or marked by hand) it can't tell.
  const behind = draft?.state === "published" && Boolean(draft.revision_id) && draft.revision_id !== _revisionId
    ? `Your latest edits aren't on ${name} yet.` : null;
  if (live?.listing_id) {
    const detail = draft?.state === "published" ? draftError || behind : null;
    return { tone: "live", label: "Listed", href: live.url ?? undefined, hrefLabel: "View listing", detail,
      said: draft?.state === "published" && draftError ? saidFor(detail) : null,
      hasError: Boolean(draft?.state === "published" && draftError) };
  }
  if (draft && draft.state !== "draft") {
    if (draft.state === "published") {
      const detail = draftError || behind;
      return { tone: "live", label: "Listed", href: draft.listing_url, hrefLabel: "View listing", detail,
        said: draftError ? saidFor(detail) : null, hasError: Boolean(draftError) };
    }
    if (draft.state === "pending_review") return { tone: "attention", label: "In review", href: draft.listing_url, hrefLabel: "View" };
    if (draftError) return { tone: "failed", label: "Not listed", detail: draftError, said: saidFor(draftError), hasError: true };
  }
  if (draft?.state === "draft" && draftError) return { tone: "failed", label: "Not listed", detail: draftError, said: saidFor(draftError), hasError: true };
  if (draft?.state === "draft" && draft.draft_url) return { tone: "neutral", label: "Draft", href: draft.draft_url, hrefLabel: "View draft",
    detail: draft.revision_id !== _revisionId ? "Changes in Anteroom have not been saved to this draft." : null };
  // eBay keeps a saved draft as an unpublished offer, which has no page to open.
  if (draft?.state === "draft" && marketplace === "ebay") return { tone: "neutral", label: "Saved on eBay",
    detail: draft.revision_id !== _revisionId ? "Changes in Anteroom have not been saved to eBay." : "Not listed. Buyers cannot see it until you List." };
  // The listing check says why and how to fix it, under the header.
  if (marketplace === "etsy" && !etsyEligible) return { tone: "attention", label: "May not qualify" };
  return { tone: "idle", label: "Not listed" };
}


export type MarketplaceConnectionState =
  | { connected: true }
  | { connected: false; actionLabel: string; targetId: string };

/** A marketplace's card in List everywhere's picker. */
export function listChoice(marketplace: NativeMarketplace, { status, canAct, listable, retryIn, soldSomewhere, check, connection, bundleReason }: {
  status: Status; canAct: boolean; listable: boolean; retryIn: number; soldSomewhere: boolean;
  /** The saved listing's field check, or null while it is unknown. */
  check: PreflightCheck | null;
  /** Live connection status for this marketplace, when known. */
  connection?: MarketplaceConnectionState;
  /** Reason this item or bundle cannot be listed on this marketplace. */
  bundleReason?: string | null;
}): ListChoice {
  const choice = (label: string, tone: ListChoice["tone"], selectable = false, missing?: ListChoice["missing"]): ListChoice =>
    ({ marketplace, label, tone, selectable, ...(missing?.length ? { missing } : {}) });
  if (status.tone === "sold") return choice("Sold", "sold");
  if (status.tone === "live" && status.label === "Listed") return choice("Listed", "listed");
  if (bundleReason) return choice(bundleReason, "muted");
  if (!canAct) return choice("Not available here", "muted");
  if (soldSomewhere) return choice("Not listed", "muted");
  if (connection && !connection.connected) {
    return {
      marketplace,
      label: "Not connected",
      tone: "muted",
      selectable: false,
      connectAction: { label: connection.actionLabel, targetId: connection.targetId },
    };
  }
  if (!listable || status.tone === "busy" || status.tone === "waiting") return choice(status.label, "muted");
  if (retryIn > 0) return choice(`Retry in ${retryIn}s`, "muted");
  // Missing fields are advice, as on List…: the seller may still try.
  const missing = check?.missing ?? [];
  if (missing.length) return choice(needsText(missing.length), "needs", true, missing);
  if (marketplace === "etsy" && status.tone === "attention") return choice(status.label, "needs", true);
  return check?.ready ? choice("Ready", "ready", true) : choice("Not checked", "muted", true);
}

/** A confirmed action that waits for its marketplace, or one that stopped when its turn came. */
function waitingStatus(action: WaitingAction, ahead: number): Status {
  const name = marketplaceName(action.marketplace);
  if (action.error) return { tone: "failed", label: "Didn't start", detail: action.error };
  if (action.starting) return { tone: "busy", label: "Starting…" };
  const verb = action.kind === "delist" ? "Delist" : action.kind === "update" ? "Update" : "List";
  return { tone: "waiting", label: `Waiting for ${name}`,
    detail: `${verb} starts when ${name} finishes its current action${ahead > 1 ? ` (${ahead} ahead)` : ""}. Keep Anteroom open.` };
}

function railLabel(id: string): string {
  if (id === "general") return "General";
  return marketplaceName(id);
}

const MANAGED = new Set<string>(ORDER);

type MarketplaceProps = {
  convId: string; revisionId: string | null; title: string; disabled: boolean; etsyEligible: boolean;
  savedListing?: Record<string, unknown>;
  bundleBlock?: string | null;
  bundleSupport?: Record<string, { supported: boolean; reason: string | null }> | null;
  /** Send a prompt to the listing's chat; absent while chat is busy. */
  onAskChat?: (text: string) => void;
  /**
   * Open the editor at a listing field, e.g. "price" or "ebay_specifics.category_specifics.Color".
   * A marketplace's own answer names the field its way, so the marketplace
   * comes along: that form holds the field the answer is about.
   */
  onEditField?: (field: string, marketplace?: string) => void;
  /** Open Settings → Connections (optionally scrolled to a marketplace or Chrome section). */
  onOpenConnections?: (targetId?: string) => void;
};

type FixTarget = { key: string; label: string };
const FixTargetsContext = createContext<((marketplace: string, fields: readonly FixTarget[]) => void) | undefined>(undefined);

/** The open form supplies the editable rows and their visible labels. */
export function useReportFixTargets(marketplace: string, fields: readonly FixTarget[]): void {
  const report = useContext(FixTargetsContext);
  useLayoutEffect(() => () => { report?.(marketplace, []); }, [report, marketplace]);
  useLayoutEffect(() => { report?.(marketplace, fields); }, [report, marketplace, fields]);
}

export function MarketplacesLayout({
  convId, revisionId, title, disabled, etsyEligible, onAskChat, onEditField, onOpenConnections, savedListing,
  bundleBlock, bundleSupport,
  ids, selected, onSelect, onPrepare, railActions, railFavorite, railMenuItems, railStatus, railInventory, children,
}: MarketplaceProps & {
  ids: readonly string[];
  /** Listing-wide actions in the listing toolbar, before List everywhere, e.g. Regenerate. */
  railActions?: ReactNode;
  /** The listing's favorite toggle, after the toolbar's buttons. */
  railFavorite?: ReactNode;
  /** Editor-owned items for the listing's "…" menu, e.g. Clear listing. */
  railMenuItems?: ReactNode;
  /** The listing's sync state, at the start of the toolbar. */
  railStatus?: ReactNode;
  railInventory?: ReactNode;
  selected: string;
  onSelect: (id: string) => void;
  onPrepare?: (id: string) => void;
  children?: ReactNode;
}) {
  const runtime = useWorkspaceRuntime();
  const bridge = useChromeBridge();
  const phone = usePhoneLayout();
  const sessionActive = useListingSessionActive();
  // Which marketplaces this app can act on: all of them on the Mac, eBay on the web.
  const canAct = (marketplace: string) => runtime.actionMarketplaces.has(marketplace);
  disabled = disabled || runtime.actionMarketplaces.size === 0;
  const queryClient = useQueryClient();
  const hasDirectActions = canAct("ebay") || canAct("etsy");
  const hasChromeActions = canAct("poshmark") || canAct("mercari") || canAct("depop");
  const appStatus = useQuery({
    queryKey: ["status"],
    queryFn: ({ signal }) => api.status({ signal }),
    enabled: sessionActive,
    staleTime: 60_000,
    retry: false,
  });
  const directConnections = useQuery({
    queryKey: ["direct-connections"],
    queryFn: api.directConnections.status,
    enabled: sessionActive && hasDirectActions,
    staleTime: 30_000,
    retry: false,
  });
  const extensionStatus = useQuery({
    queryKey: ["extension-status"],
    queryFn: api.extension.status,
    enabled: sessionActive && !runtime.hosted && hasChromeActions,
    staleTime: 15_000,
    retry: false,
  });
  const marketplaceSessions = useQuery({
    queryKey: ["marketplace-sessions"],
    queryFn: api.marketplaceSessions.status,
    enabled: sessionActive && hasChromeActions && (runtime.hosted ? runtime.features.has("marketplace_sessions") : Boolean(extensionStatus.data?.connected)),
    staleTime: 60_000,
    retry: false,
  });
  const paneRef = useRef<HTMLDivElement>(null);
  const scrollPositions = useRef(new Map<string, number>());
  useLayoutEffect(() => {
    if (paneRef.current) paneRef.current.scrollTop = scrollPositions.current.get(selected) ?? 0;
  }, [selected]);
  const [fixTargets, setFixTargets] = useState<Partial<Record<string, readonly FixTarget[]>>>({});
  const [collapsedSummaries, setCollapsedSummaries] = useState<Partial<Record<Marketplace, boolean>>>({});
  const summaryId = useId();
  const reportFields = useCallback((marketplace: string, fields: readonly FixTarget[]) => {
    setFixTargets((current) => {
      const before = current[marketplace];
      if (before?.length === fields.length && fields.every((field, index) =>
        before[index].key === field.key && before[index].label === field.label)) return current;
      return { ...current, [marketplace]: fields };
    });
  }, []);
  const nativeKey = ["native-marketplaces", convId];
  const liveKey = ["marketplace-listings", convId];
  // List runs in the background: poll while any marketplace action is running.
  const native = useQuery({ queryKey: nativeKey, queryFn: ({ signal }) => api.nativeMarketplaces.status(convId, { signal }),
    enabled: sessionActive,
    refetchInterval: (query) => {
      const rows = Object.values(query.state.data ?? {});
      if (rows.some(isRunning)) return pollMs(1500);
      return rows.some((draft) => draft.verification && draft.verification !== "needs_review") ? pollMs(5000) : false;
    } });
  const live = useQuery({ queryKey: liveKey, queryFn: ({ signal }) => api.marketplaceListings.get(convId, { signal }),
    enabled: sessionActive,
    refetchInterval: (query) => Object.values(query.state.data ?? {}).some((entry) =>
      entry.state === "deleting" || ["checking", "waiting_for_chrome", "reconnect"].includes(entry.verification ?? "")) ? pollMs(5000) : false });
  const historyKey = ["marketplace-history", convId] as const;
  const marketplaceHistory = useQuery({
    queryKey: historyKey,
    queryFn: ({ signal }) => api.marketplaceListings.history(convId, undefined, { signal }),
    enabled: sessionActive,
    staleTime: 30_000,
  });
  // A save can fix the fields a failed List asked for, which clears that error on the server.
  const seenRevision = useRef({ convId, revisionId });
  useEffect(() => {
    if (seenRevision.current.convId !== convId) {
      seenRevision.current = { convId, revisionId };
      return;
    }
    if (seenRevision.current.revisionId === revisionId) return;
    seenRevision.current = { convId, revisionId };
    void queryClient.invalidateQueries({ queryKey: ["native-marketplaces", convId] });
  }, [convId, revisionId, queryClient]);
  // Opening an item reads its own live listings once, so a sale shows while the
  // seller looks at it instead of waiting for that shop's next turn. Each shop
  // keeps its own gap between reads, so browsing items stays light.
  const salesCheck = useMutation({
    mutationFn: () => api.marketplaceListings.checkSales(convId),
    onSuccess: (result) => {
      if (!result.recorded.length) return;
      queryClient.setQueryData(liveKey, result.listings);
      void queryClient.invalidateQueries({ queryKey: historyKey });
      refreshInventory(queryClient);
      void queryClient.invalidateQueries({ queryKey: ["sales-ledger"] });
      void queryClient.invalidateQueries({ queryKey: ["analytics"] });
    },
    retry: false,
  });
  const checkedSalesFor = useRef<string | null>(null);
  useEffect(() => {
    if (!runtime.features.has("marketplace_actions") || checkedSalesFor.current === convId) return;
    checkedSalesFor.current = convId;
    salesCheck.mutate();
    // Only the item decides when this runs; the check itself is a read.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [convId]);
  const drafts: NativeDrafts = native.data ?? {};
  const runningKey = Object.entries(drafts).filter(([, draft]) => isRunning(draft) || draft.verification).map(([name]) => name).join(",");
  const wasRunning = useRef({ convId, runningKey });
  const pendingCompletions = useRef(new Map<string, number>());
  useEffect(() => {
    if (wasRunning.current.convId !== convId) {
      pendingCompletions.current.clear();
      wasRunning.current = { convId, runningKey };
      return;
    }
    // If the poll skipped the running state, the action start timestamp still
    // tells us when a List/Update we launched has settled.
    let pendingCompleted = false;
    for (const [marketplace, startedAt] of pendingCompletions.current) {
      const draft = (native.data as Record<string, NativeDraft | undefined> | undefined)?.[marketplace];
      if (native.dataUpdatedAt > startedAt && !isRunning(draft) && !draft?.verification) {
        pendingCompletions.current.delete(marketplace);
        pendingCompleted = true;
      }
    }
    // An action just ended: what is live, Needs attention, and the job list changed with it.
    if ((wasRunning.current.runningKey && wasRunning.current.runningKey !== runningKey) || pendingCompleted) {
      void queryClient.invalidateQueries({ queryKey: ["marketplace-listings", convId] });
      void queryClient.invalidateQueries({ queryKey: ["marketplace-history", convId] });
      void queryClient.invalidateQueries({ queryKey: ["jobs", convId] });
      void queryClient.invalidateQueries({ queryKey: ["conversation", convId] });
      void queryClient.invalidateQueries({ queryKey: ["price-drop-preview", convId] });
      void queryClient.invalidateQueries({ queryKey: ["draft-schedule", convId] });
      refreshInventory(queryClient);
      void queryClient.invalidateQueries({ queryKey: ["home"] });
      void queryClient.invalidateQueries({ queryKey: ["scheduled-drafts"] });
    }
    wasRunning.current = { convId, runningKey };
  }, [convId, runningKey, native.data, native.dataUpdatedAt, queryClient]);
  const [now, setNow] = useState(() => Date.now());
  const waiting = Object.values(drafts).some((draft) => secondsUntil(draft?.retry_after, now) > 0);
  useEffect(() => {
    if (!waiting) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [waiting]);
  const listings: MarketplaceListings = live.data ?? {};
  const [draftLinks, setDraftLinks] = useState<Partial<Record<NativeMarketplace, string>>>({});
  // What the last reconnect found, so the stale refusal does not read as the answer.
  const [reconnected, setReconnected] = useState<Partial<Record<Marketplace, ExtensionSessionConnect>>>({});
  const [linking, setLinking] = useState<{ marketplace: Marketplace; url: string } | null>(null);
  // Mark as sold opens a sale form; the number remounts it with a fresh request id.
  const [selling, setSelling] = useState<{ marketplace: SaleMarketplace | null; key: number } | null>(null);

  const etsyCreating = !listings.etsy?.listing_id && !drafts.etsy?.draft_url;
  const etsyDefaults = useQuery({ queryKey: ["etsy-listing-defaults"], queryFn: () => api.etsy.listingDefaults(),
    enabled: sessionActive && canAct("etsy") && etsyCreating, staleTime: 60_000, retry: false });
  const etsyReady = Boolean(etsyDefaults.data?.shipping_profile_id && etsyDefaults.data?.readiness_state_id && etsyDefaults.data?.return_policy_id);
  const preflight = useQuery({
    queryKey: ["native-preflight", convId, revisionId],
    queryFn: () => api.nativeMarketplaces.preflight(convId, revisionId),
    enabled: sessionActive && runtime.actionMarketplaces.size > 0 && Boolean(revisionId),
    staleTime: 15_000,
    // Every save is a new revision. Keep the last answer on screen until the new one
    // arrives, so the pane above the form does not collapse and shift the form.
    placeholderData: (previous) => previous,
  });
  // A re-check is running. The previous answer also stays as a placeholder while
  // the query is off (no revision, no marketplace can act): nothing is checked then.
  const rechecking = preflight.isPlaceholderData && preflight.isFetching;

  // Each marketplace tracks its own request, so starting one never locks the others.
  const [starting, setStarting] = useState<Partial<Record<NativeMarketplace, ActionKind>>>({});
  const [actionErrors, setActionErrors] = useState<Partial<Record<NativeMarketplace, string>>>({});
  // Confirmed actions on this item that wait for a busy marketplace (see MarketplaceActivity).
  const waitingHere = useWaitlist(waitlist).filter((item) => item.convId === convId);
  const waitingOn = (marketplace: Marketplace) => waitingHere.find((item) => item.marketplace === marketplace);
  const queuedOn = (marketplace: Marketplace) => { const item = waitingOn(marketplace); return item && !item.error ? item : undefined; };
  const action = useMutation({
    mutationFn: async ({ marketplace, kind, draftUrl, confirmedEbayAdRate }: {
      marketplace: NativeMarketplace; kind: ActionKind; draftUrl?: string; confirmedEbayAdRate?: string;
    }) => {
      if (kind === "check") return api.nativeMarketplaces.check(convId, marketplace, draftUrl);
      if (kind === "cancel") return api.nativeMarketplaces.cancel(convId, marketplace);
      if (kind === "reset") return api.nativeMarketplaces.reset(convId, marketplace);
      if (kind === "reconnect") {
        if (marketplace === "ebay" || marketplace === "etsy") return await api.directConnections.connect(marketplace);
        if ((EXTENSION_SESSION_MARKETS as readonly string[]).includes(marketplace)) {
          const market = marketplace as ExtensionSessionMarket;
          const cached = queryClient.getQueryData<ExtensionSessions>(["marketplace-sessions"]);
          const session = cached?.sessions[market];
          if (market === "poshmark" && runtime.hosted && runtime.account && session?.cloud_available
              && (session.mode === "cloud" || cached?.chrome_connected === false)) {
            const { token, seller_region } = await api.cloudSessions.connectToken(market);
            const { cloudExtension } = await import("../api/cloudExtension");
            const res = await cloudExtension(runtime.account).connectCloudSession(market, token, seller_region);
            if (!res.ok) throw new Error(res.error || "Open Settings → Connections in desktop Chrome to reconnect in Cloud.");
            return { ok: true, signed_in: false };
          }
          return await api.marketplaceSessions.connect(market);
        }
        return undefined;
      }
      if (!revisionId) throw new Error("Fill in the listing first.");
      if (kind === "update") return api.nativeMarketplaces.update(convId, marketplace, revisionId, confirmedEbayAdRate);
      return api.nativeMarketplaces.list(convId, marketplace, revisionId, confirmedEbayAdRate);
    },
    retry: false,
    onMutate: ({ marketplace, kind }) => {
      waitlist.clearStopped(convId, marketplace);
      setStarting((current) => ({ ...current, [marketplace]: kind }));
      setActionErrors((current) => ({ ...current, [marketplace]: undefined }));
      setReconnected((current) => ({ ...current, [marketplace]: undefined }));
      // The revision the seller confirmed, so a wait never sends a later one.
      return { revision: revisionId };
    },
    onError: (error, { marketplace, kind, confirmedEbayAdRate }, context) => {
      // The marketplace is busy with another action: this one waits its turn.
      if (isBusyRefusal(error) && context?.revision && (kind === "list" || kind === "update")) {
        waitlist.add({ convId, title, marketplace, kind, revisionId: context.revision, confirmedEbayAdRate });
        return;
      }
      setActionErrors((current) => ({ ...current, [marketplace]: error.message }));
    },
    onSuccess: (data, { marketplace, kind }) => {
      if (kind === "list" || kind === "update") {
        pendingCompletions.current.set(marketplace, Date.now());
        return;
      }
      if (kind !== "reconnect") return;
      const session = data as ExtensionSessionConnect | undefined;
      if (typeof session?.signed_in !== "boolean") return;
      void queryClient.invalidateQueries({ queryKey: ["marketplace-sessions"] });
      setReconnected((current) => ({ ...current, [marketplace]: session }));
    },
    onSettled: (_data, error, { marketplace, kind }) => {
      setStarting((current) => ({ ...current, [marketplace]: undefined }));
      invalidateMarketplaceAction(queryClient, { nativeKey, liveKey, historyKey, convId }, kind, Boolean(error));
    },
  });
  const delist = useMutation({
    mutationFn: async (marketplaces: Marketplace[]) => {
      for (const marketplace of marketplaces) {
        waitlist.add({ convId, title, marketplace, kind: "delist", revisionId: "" });
      }
      void queryClient.invalidateQueries({ queryKey: ["queue"] });
    },
    retry: false,
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: liveKey });
      void queryClient.invalidateQueries({ queryKey: historyKey });
      // The sidebar row drops the delisted marketplaces and may read Draft.
      refreshInventory(queryClient);
    },
  });
  const mark = useMutation({
    mutationFn: ({ marketplace, state, url, relinkDeleted, expectedJobId }: MarkRequest) =>
      api.marketplaceListings.mark(convId, marketplace, state, url, relinkDeleted, expectedJobId),
    retry: false,
    onSuccess: (data) => {
      queryClient.setQueryData(liveKey, data);
      void queryClient.invalidateQueries({ queryKey: nativeKey });
      setLinking(null);
    },
    onError: async (error, request) => {
      // The pasted link is the listing Anteroom deleted. Link it only if the seller just saw it live.
      const resend = await relinkAfterDeletedRefusal(error, request, confirmDialog);
      if (resend) mark.mutate(resend);
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: liveKey });
      void queryClient.invalidateQueries({ queryKey: historyKey });
      void queryClient.invalidateQueries({ queryKey: nativeKey });
      refreshInventory(queryClient);
      void queryClient.invalidateQueries({ queryKey: ["draft-schedule", convId] });
      void queryClient.invalidateQueries({ queryKey: ["scheduled-drafts"] });
    },
  });
  const checkRemoval = useMutation({
    mutationFn: (marketplace: Marketplace) => api.marketplaceListings.checkRemoval(convId, marketplace),
    onSuccess: data => {
      queryClient.setQueryData(liveKey, data);
      void queryClient.invalidateQueries({ queryKey: historyKey });
    },
    onError: (error, marketplace) => setActionErrors(current => ({ ...current, [marketplace]: error.message })),
    retry: false,
  });

  const recordSale = useMutation({
    mutationFn: (sale: SellerSale) => api.marketplaceListings.recordSale(convId, sale),
    retry: false,
    onSuccess: (data) => {
      queryClient.setQueryData(liveKey, data.listings);
      setSelling(null);
      // Offered, never done here: the seller confirms the delist in its own dialog.
      if (data.delist_offer.length) void runDelist(data.delist_offer, "Sale recorded. Delist it from the other marketplaces too?");
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: liveKey });
      void queryClient.invalidateQueries({ queryKey: historyKey });
      void queryClient.invalidateQueries({ queryKey: nativeKey });
      refreshInventory(queryClient);
      void queryClient.invalidateQueries({ queryKey: ["sales-ledger"] });
      void queryClient.invalidateQueries({ queryKey: ["analytics"] });
    },
  });
  /** A marketplace's own Mark as sold picks it; the listing's leaves Where it sold for the seller. */
  function startSale(marketplace: SaleMarketplace | null) {
    recordSale.reset();
    setSelling((current) => ({ marketplace, key: (current?.key ?? 0) + 1 }));
  }

  async function updateNow(marketplace: NativeMarketplace) {
    const name = marketplaceName(marketplace);
    const promotion = marketplace === "ebay" ? ebayPromotionMessage(savedListing) : "";
    const confirmedEbayAdRate = marketplace === "ebay" ? ebayPromotionRate(savedListing) : undefined;
    if (await confirmDialog(`${promotion ? `${promotion}\n\n` : ""}Update the live ${name} listing for “${title}” with what's saved in Anteroom?\nThis changes the listing that is already up.`,
      { confirmLabel: `Update on ${name}` })) action.mutate({ marketplace, kind: "update", confirmedEbayAdRate });
  }
  async function listNow(marketplace: NativeMarketplace) {
    const name = marketplaceName(marketplace);
    const promotion = marketplace === "ebay" ? ebayPromotionMessage(savedListing) : "";
    const confirmedEbayAdRate = marketplace === "ebay" ? ebayPromotionRate(savedListing) : undefined;
    if (await confirmDialog(`${promotion ? `${promotion}\n\n` : ""}List “${title}” on ${name}?\nThis creates a live ${name} listing from the listing saved in Anteroom.`,
      { confirmLabel: `List on ${name}` })) action.mutate({ marketplace, kind: "list", confirmedEbayAdRate });
  }
  // List everywhere's picker; List starts only on the marketplaces the seller picks there.
  const [picking, setPicking] = useState(false);
  async function runDelist(marketplaces: Marketplace[], lead?: string) {
    const { message, confirmLabel } = delistPrompt(title, marketplaces, lead);
    const approved = await confirmDialog(message, { variant: "destructive", confirmLabel });
    if (approved) delist.mutate(marketplaces);
  }

  async function resetNow(marketplace: NativeMarketplace) {
    const name = marketplaceName(marketplace);
    if (await confirmDialog(`Did you check ${name} yourself?\nAnteroom will treat “${title}” as not listed on ${name}, so you can List again. Nothing on ${name} changes. If the listing is there, use Mark as listed instead.`,
      { confirmLabel: "I checked it myself" })) action.mutate({ marketplace, kind: "reset" });
  }

  const busy = disabled || delist.isPending || mark.isPending || recordSale.isPending || native.isPending || native.isError;
  const statuses = ORDER.map((marketplace) => {
    const item = waitingOn(marketplace);
    return item ? waitingStatus(item, waitlist.ahead(item))
      : rowStatus(marketplace, listings[marketplace], drafts[marketplace], revisionId, etsyEligible);
  });
  const removable = delistTargets(listings, canAct);
  const soldSomewhere = ORDER.some((marketplace) => listings[marketplace]?.sold_here);

  const running = (marketplace: Marketplace) => isRunning(drafts[marketplace as NativeMarketplace]);
  const startingOn = (marketplace: Marketplace) => Boolean(starting[marketplace as NativeMarketplace]);
  const actionError = Object.values(actionErrors).filter(Boolean).join(" ");
  const unconfirmed = (marketplace: Marketplace) =>
    ["saving", "publishing", "updating", "unknown"].includes(drafts[marketplace as NativeMarketplace]?.state ?? "");
  const retryIn = (marketplace: Marketplace) => {
    const draft = drafts[marketplace as NativeMarketplace];
    return draft?.error_code === "rate_limited" ? secondsUntil(draft.retry_after, now) : 0;
  };
  function connectionFor(marketplace: Marketplace): MarketplaceConnectionState | undefined {
    // Offline sandbox runs without real OAuth/Chrome connections so sandbox tests can exercise listing flows.
    if (appStatus.data?.sandbox || (!runtime.hosted && appStatus.isPending)) return undefined;
    if (marketplace === "ebay" || marketplace === "etsy") {
      const account = directConnections.data?.accounts?.[marketplace];
      if (!account) return undefined;
      return account.connected
        ? { connected: true }
        : { connected: false, actionLabel: `Connect ${marketplaceName(marketplace)}`, targetId: `direct-${marketplace}` };
    }
    const market = marketplace as ExtensionSessionMarket;
    const session = marketplaceSessions.data?.sessions?.[market];
    if (market === "poshmark" && (session?.cloud_connected || (session?.mode === "cloud" && session?.state === "signed_in"))) {
      return { connected: true };
    }
    if (session?.state === "signed_in") return { connected: true };
    if (!runtime.hosted && extensionStatus.data?.connected === false) {
      return { connected: false, actionLabel: "Connect Anteroom Bridge", targetId: "connections" };
    }
    if (runtime.hosted) {
      const relayConnected = marketplaceSessions.data?.chrome_connected === true;
      if (!relayConnected && !marketplaceSessions.isPending && (marketplaceSessions.data?.chrome_connected === false || (bridge !== null && bridge.connection !== null && !bridge.connected))) {
        return { connected: false, actionLabel: "Connect Anteroom Bridge", targetId: "connections" };
      }
    }
    if (session?.state === "signed_out" || session?.state === "expired") {
      return { connected: false, actionLabel: `Connect ${marketplaceName(marketplace)}`, targetId: `chrome-${marketplace}` };
    }
    return undefined;
  }

  function listable(marketplace: Marketplace, status: Status): boolean {
    if (!canAct(marketplace) || unconfirmed(marketplace) || queuedOn(marketplace)) return false;
    const conn = connectionFor(marketplace);
    if (conn && !conn.connected) return false;
    // A delisted listing keeps its ID, but nothing is live there: it can be listed again.
    const entry = listings[marketplace];
    if (status.tone === "live" || status.label === "Sold here" || status.label === "In review" || (entry?.listing_id && entry.state !== "deleted")) return false;
    // A sold item is not listed anywhere else.
    return !soldSomewhere;
  }
  /** This revision's field check for a marketplace, or null while it is unknown. */
  function preflightCheck(marketplace: Marketplace): PreflightCheck | null {
    if (preflight.isPlaceholderData || preflight.isError) return null;
    return preflight.data?.marketplaces?.[marketplace as NativeMarketplace] ?? null;
  }
  function preflightGaps(marketplace: Marketplace): PreflightGap[] {
    return preflightCheck(marketplace)?.gaps ?? [];
  }
  // List and Update send the saved revision. While the listing is
  // still loading there is none yet, so they wait for it rather than fail.
  const noRevision = !revisionId;
  function listBlocked(marketplace: Marketplace): boolean {
    return noRevision || retryIn(marketplace) > 0;
  }

  /** The marketplace holds an older revision than the one being edited. */
  function outdated(marketplace: Marketplace): boolean {
    const draft = drafts[marketplace];
    return draft?.state === "published" && Boolean(draft.revision_id) && draft.revision_id !== revisionId;
  }

  function updatable(marketplace: Marketplace, status: Status): boolean {
    return status.tone === "live" && status.label === "Listed" && !unconfirmed(marketplace);
  }

  function actions(marketplace: Marketplace, status: Status): ReactNode {
    if (!canAct(marketplace)) return <span className="text-xs text-muted-foreground">Preview</span>;
    const m = marketplace as NativeMarketplace;
    if (running(marketplace)) {
      return <Button size="xs" variant="outline" disabled={startingOn(m)} onClick={() => action.mutate({ marketplace: m, kind: "cancel" })}>Cancel</Button>;
    }
    const queued = queuedOn(marketplace);
    if (queued) return <Button size="xs" variant="outline" disabled={queued.starting} onClick={() => waitlist.remove(queued.id)}>Cancel</Button>;
    if (unconfirmed(marketplace)) return null;
    if (updatable(marketplace, status)) {
      // Nothing to send until the listing changes (or a previous update failed); Update stays in the row's menu.
      if (!outdated(marketplace) && !drafts[m]?.error) return null;
      const pending = starting[m] === "update";
      return <Button size="xs" variant="outline" disabled={busy || startingOn(m) || noRevision} onClick={() => void updateNow(m)}>{pending ? "Updating…" : "Update…"}</Button>;
    }
    const conn = connectionFor(marketplace);
    const entry = listings[marketplace];
    const notLiveOrSold = status.tone !== "live" && status.label !== "Sold here" && status.label !== "In review"
      && !(entry?.listing_id && entry.state !== "deleted") && !soldSomewhere;
    if (conn && !conn.connected && notLiveOrSold) {
      return onOpenConnections ? (
        <Button size="xs" variant="outline" onClick={() => onOpenConnections(conn.targetId)}>
          {conn.actionLabel}
        </Button>
      ) : null;
    }
    if (!listable(marketplace, status)) return null;
    const pending = startingOn(m);
    const wait = retryIn(marketplace);
    return (
      <Button
        size="xs"
        variant="outline"
        disabled={busy || pending || listBlocked(marketplace)}
        title={noRevision ? "Add a photo or title to save this draft first" : undefined}
        onClick={() => void listNow(m)}
      >
        {pending ? "Working…" : wait > 0 ? `Retry in ${wait}s` : "List…"}
      </Button>
    );
  }

  function rowMenu(marketplace: Marketplace, status: Status): ReactNode {
    if (!canAct(marketplace)) return null;
    const name = marketplaceName(marketplace);
    const m = marketplace as NativeMarketplace;
    const entry = listings[marketplace];
    const canList = listable(marketplace, status);
    const canUpdate = updatable(marketplace, status);
    const canDelist = deletable(entry);
    return (
      <Menu>
        <MenuTrigger render={<Button variant="ghost" size="icon-xs" className="shrink-0" aria-label={`${name} actions`} disabled={busy || startingOn(m)} />}>
          <EllipsisIcon />
        </MenuTrigger>
        <MenuPopup align="end" width="content">
          {entry?.state === "failed" && entry.verification && <MenuItem disabled={checkRemoval.isPending}
            onClick={() => checkRemoval.mutate(marketplace)}>Check removal now</MenuItem>}
          {unconfirmed(m) && !running(m) && <>
            <MenuItem onClick={() => action.mutate({ marketplace: m, kind: "check" })}>Check now</MenuItem>
            <MenuItem onClick={() => void resetNow(m)}>I checked it myself…</MenuItem>
            <MenuSeparator />
          </>}
          {canList && <MenuItem disabled={listBlocked(marketplace)} onClick={() => void listNow(m)}>List…</MenuItem>}
          {canUpdate && <MenuItem disabled={noRevision} onClick={() => void updateNow(m)}>Update…</MenuItem>}
          {canDelist && <MenuItem variant="destructive" onClick={() => void runDelist([marketplace])}>Delist…</MenuItem>}
          {(canList || canUpdate || canDelist) && <MenuSeparator />}
          {/* Bookkeeping: these record what happened on the marketplace and change nothing there. */}
          <MenuGroup>
            <MenuGroupLabel>Tracking</MenuGroupLabel>
            <MenuItem disabled={running(marketplace)}
              onClick={() => setLinking({ marketplace, url: markListedPrefill(entry, unconfirmed(marketplace)) })}>Mark as listed…</MenuItem>
            {!entry?.sold_here && <MenuItem disabled={running(marketplace)} onClick={() => startSale(marketplace)}>Mark as sold…</MenuItem>}
            {(entry || status.tone === "live" || unconfirmed(marketplace)) && (
              <MenuItem disabled={running(marketplace)} onClick={() => mark.mutate({ marketplace, state: "not_listed" })}>Mark as not listed</MenuItem>
            )}
          </MenuGroup>
        </MenuPopup>
      </Menu>
    );
  }

  function preflightNotice(
    marketplace: Marketplace,
    gaps: readonly PreflightGap[],
    absorbed?: { detail?: string; said?: string } | null,
  ): ReactNode {
    const draft = drafts[marketplace];
    const name = marketplaceName(marketplace);
    const targets = fixTargets[marketplace] ?? [];
    type ReviewIssue = {
      target?: FixTarget;
      messages: string[];
      details: string[];
      gaps: PreflightGap[];
      errorFields: NativeErrorField[];
      canFixWithAnt: boolean;
      fromRefusal: boolean;
    };
    const resolveTarget = (field: string): FixTarget | undefined => resolveTargetFor(marketplace, field, targets);
    const issueKeyFor = (field: string, fallbackMessage: string): string => {
      const reviewKey = reviewKeyFor(marketplace, field, targets);
      if (reviewKey) return reviewKey;
      const canonical = canonicalFieldKey(marketplace, field);
      return canonical ? `field:${canonical}` : `message:${fallbackMessage}`;
    };

    const issues = new Map<string, ReviewIssue>();
    for (const gap of gaps) {
      const message = humanizeMarketplaceFieldMessage(marketplace, gap.field, gap.message.trim());
      if (!message) continue;
      const target = resolveTarget(gap.field);
      const key = issueKeyFor(gap.field, message);
      const issue = issues.get(key) ?? {
        target,
        messages: [],
        details: [],
        gaps: [],
        errorFields: [],
        canFixWithAnt: false,
        fromRefusal: false,
      };
      if (!issue.target && target) issue.target = target;
      if (!issue.messages.includes(message)) issue.messages.push(message);
      issue.gaps.push(gap);
      if (!settingsTargetForField(gap.field, marketplace)) issue.canFixWithAnt = true;
      issues.set(key, issue);
    }

    const matchedKeys = new Set<string>();
    let extraRefusalDetails: string[] = [];
    if (absorbed && draft?.error) {
      const draftFields = recoveryFields(marketplace, draft);
      const shipping = shippingRecovery(marketplace, draft);
      const draftCanFix = chatCanFix(draft, marketplace);
      for (const item of draftFields) {
        if (settingsTargetForField(item.field, marketplace) && !isEbayInventoryLocationEdit(item.field)) continue;
        const itemMessage = humanizeMarketplaceFieldMessage(marketplace, item.field, item.message.trim());
        const key = issueKeyFor(item.field, itemMessage || absorbed.detail || marketplaceFieldLabel(item.field));
        const existing = issues.get(key);
        if (existing) {
          existing.errorFields.push(item);
          existing.fromRefusal = true;
          if (draftCanFix && !settingsTargetForField(item.field, marketplace)) existing.canFixWithAnt = true;
          if (shipping && item.field === "depop_specifics.parcelSize" && !existing.details.includes(shipping)) {
            existing.details.push(shipping);
          }
        } else {
          const target = resolveTarget(item.field);
          const issue: ReviewIssue = {
            target,
            messages: itemMessage ? [itemMessage] : [],
            details: [],
            gaps: [],
            errorFields: [item],
            canFixWithAnt: draftCanFix && !settingsTargetForField(item.field, marketplace),
            fromRefusal: true,
          };
          if (shipping && item.field === "depop_specifics.parcelSize") issue.details.push(shipping);
          issues.set(key, issue);
        }
        matchedKeys.add(key);
      }
      if (matchedKeys.size === 1) {
        const [onlyKey] = [...matchedKeys];
        const issue = issues.get(onlyKey)!;
        const [extraDetail] = uniqueMarketplaceMessages([absorbed.detail], [...issue.messages, ...issue.details]);
        if (extraDetail) issue.messages.push(extraDetail);
        const [extraSaid] = uniqueMarketplaceMessages([absorbed.said], [...issue.messages, ...issue.details]);
        if (extraSaid) issue.details.push(extraSaid);
      } else if (matchedKeys.size === 0) {
        const gapMessages = gaps.map((gap) => gap.message);
        const [extraDetail] = uniqueMarketplaceMessages([absorbed.detail], gapMessages);
        const [extraSaid] = uniqueMarketplaceMessages([absorbed.said], [...gapMessages, extraDetail ?? ""]);
        if (!extraDetail && extraSaid && issues.size === 1) {
          const [onlyIssue] = [...issues.values()];
          onlyIssue.details.push(extraSaid);
          onlyIssue.fromRefusal = true;
        } else if (extraDetail || extraSaid) {
          issues.set("refusal", {
            target: undefined,
            messages: extraDetail ? [extraDetail] : [],
            details: extraSaid ? [extraSaid] : [],
            gaps: [],
            errorFields: [],
            canFixWithAnt: draftCanFix,
            fromRefusal: true,
          });
        }
      } else {
        const allMessages = [...issues.values()].flatMap((entry) => [...entry.messages, ...entry.details]);
        extraRefusalDetails = uniqueMarketplaceMessages([absorbed.detail, absorbed.said], allMessages);
      }
    }

    if (!issues.size) return null;

    const promptForIssue = (issue: ReviewIssue): string => {
      if (issue.fromRefusal && draft?.error) {
        if (issue.errorFields.length > 0 && matchedKeys.size > 1) {
          const fieldNames = issue.target?.label
            ?? [...new Set(issue.errorFields.map((item) => marketplaceFieldLabel(item.field)))].join(", ");
          const fieldSummary = issue.errorFields.map((item) => `${item.field} (${item.message})`).join("; ");
          const primary = humanizeMarketplaceError(draft.error, marketplace, {
            error_code: draft.error_code,
            error_fields: draft.error_fields,
          });
          const detail = humanizeMarketplaceDetail(draft.marketplace_message, marketplace, primary);
          const lines = [
            `Listing this item on ${name} failed. Fix only ${fieldNames} in this listing so ${name} accepts it; leave other fields unchanged.`,
            `Fields: ${fieldSummary}`,
          ];
          if (detail) lines.push(`Context (${name} said): ${detail}`);
          const shipping = shippingRecovery(marketplace, { ...draft, error_fields: issue.errorFields });
          if (shipping) lines.push(`${shipping} Anteroom cannot edit that account address.`);
          lines.push("Do not list it; I will press List again.");
          lines.push("Then tell me in plain words what you changed, naming fields as the form labels them. No codes or field keys.");
          return lines.join("\n");
        }
        const refusalPrompt = askChatPrompt(marketplace, draft);
        const extraGaps = issue.gaps.filter((gap) => !refusalPrompt.includes(gap.message));
        return extraGaps.length
          ? `${refusalPrompt}\n${extraGaps.map((gap) => `${gap.field}: ${gap.message}`).join("\n")}`
          : refusalPrompt;
      }
      return preflightChatPrompt(name, issue.gaps);
    };
    const fixableIssues = [...issues.values()].filter((issue) => issue.canFixWithAnt);
    const allPrompt = (() => {
      if (absorbed && draft?.error && chatCanFix(draft, marketplace)) {
        const refusal = askChatPrompt(marketplace, draft);
        const extraGaps = gaps.filter((gap) => !refusal.includes(gap.message));
        return extraGaps.length
          ? `${refusal}\nAdditional fields to review:\n${extraGaps.map((gap) => `${gap.field}: ${gap.message}`).join("\n")}`
          : refusal;
      }
      return preflightChatPrompt(name, gaps);
    })();

    return (
      <section aria-label={`${name} validation`} className="mx-3 mt-3 max-w-3xl rounded-lg border border-warning/30 bg-warning/5 px-2.5 text-xs">
        <Collapsible key={marketplace} open={!collapsedSummaries[marketplace]}
          onOpenChange={(open) => setCollapsedSummaries((current) => ({ ...current, [marketplace]: !open }))}>
          <div className="flex items-center gap-2">
            <CollapsibleTrigger className="group flex min-h-8 min-w-0 flex-1 items-center gap-1.5 rounded-sm text-start font-medium text-warning-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring max-[900px]:min-h-11">
              <ChevronRightIcon aria-hidden className="size-3.5 shrink-0 transition-transform group-aria-expanded:rotate-90" />
              {issues.size} {issues.size === 1 ? "issue" : "issues"} to review
            </CollapsibleTrigger>
            {onAskChat && fixableIssues.length > 1 && !collapsedSummaries[marketplace] && (
              <Button size="xs" variant="outline" className="my-1 max-[900px]:min-h-11" title="Ant uses AI to correct all flagged fields in this draft."
                onClick={() => onAskChat(allPrompt)}><SparklesIcon aria-hidden />Fix all with Ant</Button>
            )}
          </div>
          <CollapsiblePanel animate={false} className="max-h-[min(12rem,24dvh)] overflow-y-auto px-0.5 pb-2">
            <ul className="divide-y divide-border">
              {[...issues].map(([key, issue], index) => {
                const showFixField = Boolean(issue.target && onEditField);
                const showFixWithAnt = Boolean(onAskChat && issue.canFixWithAnt);
                return (
                  <li key={key} className="flex flex-wrap items-center justify-between gap-2 py-1.5">
                    <div id={`${summaryId}-${index}`} className="min-w-[12rem] flex-1 break-words text-foreground">
                      {issue.messages.map((message) => <p key={message}>{message}</p>)}
                      {issue.details.map((note) => (
                        <p key={note} className="mt-0.5 whitespace-pre-wrap text-muted-foreground" data-marketplace-message>{note}</p>
                      ))}
                    </div>
                    {(showFixField || showFixWithAnt) && (
                      <div className="flex shrink-0 flex-wrap items-center gap-1.5">
                        {showFixField && issue.target && onEditField && (
                          <Button size="xs" variant="outline" className="h-auto max-w-full whitespace-normal max-[900px]:min-h-11"
                            aria-describedby={`${summaryId}-${index}`} onClick={() => onEditField(issue.target!.key, marketplace)}>
                            Fix {issue.target.label}
                          </Button>
                        )}
                        {showFixWithAnt && onAskChat && (
                          <Button size="xs" variant="outline" className="max-[900px]:min-h-11"
                            aria-describedby={`${summaryId}-${index}`}
                            title="Ant uses AI to correct this flagged field in this draft."
                            onClick={() => onAskChat(promptForIssue(issue))}>
                            <SparklesIcon aria-hidden />Fix with Ant
                          </Button>
                        )}
                      </div>
                    )}
                  </li>
                );
              })}
            </ul>
            {extraRefusalDetails.length > 0 && (
              <div className="border-t border-border pt-1.5 text-muted-foreground">
                {extraRefusalDetails.map((note) => (
                  <p key={note} className="whitespace-pre-wrap break-words" data-marketplace-message>{note}</p>
                ))}
              </div>
            )}
          </CollapsiblePanel>
        </Collapsible>
      </section>
    );
  }

  /** Actionable recovery buttons for every marketplace error, failed delist, and unconfirmed state. */
  function errorActions(marketplace: Marketplace, status: Status): ReactNode {
    if (!canAct(marketplace)) return null;
    const m = marketplace as NativeMarketplace;
    const draft = drafts[m];
    const entry = listings[marketplace];
    const name = marketplaceName(marketplace);
    const buttons: ReactNode[] = [];

    // 1. Unconfirmed / unknown action states: expose recovery directly without hunting the overflow menu.
    if (draft && !isRunning(draft) && (draft.state === "unknown" || BUSY.has(draft.state))) {
      if (draft.verification === "checking" || draft.candidates?.length) return null;
      if (draft.verification === "reconnect") {
        buttons.push(<Button key="reconnect" size="xs" variant="outline" className="max-[900px]:min-h-11" disabled={startingOn(m)}
          onClick={() => action.mutate({ marketplace: m, kind: "reconnect" })}>Reconnect {name}</Button>);
        if (onOpenConnections) {
          buttons.push(<Button key="connections" size="xs" variant="ghost" className="max-[900px]:min-h-11"
            onClick={() => onOpenConnections(marketplace === "ebay" ? "direct-ebay" : marketplace === "etsy" ? "direct-etsy" : "accounts")}>Open Connections</Button>);
        }
      } else if (draft.verification === "waiting_for_chrome") {
        if (onOpenConnections) {
          buttons.push(<Button key="connections" size="xs" variant="outline" className="max-[900px]:min-h-11"
            onClick={() => onOpenConnections("connections")}>Open Connections</Button>);
        }
        buttons.push(<Button key="check" size="xs" variant="ghost" className="max-[900px]:min-h-11" disabled={startingOn(m)}
          onClick={() => action.mutate({ marketplace: m, kind: "check" })}>Check now</Button>);
      } else {
        buttons.push(<Button key="check" size="xs" variant="outline" className="max-[900px]:min-h-11" disabled={startingOn(m)}
          onClick={() => action.mutate({ marketplace: m, kind: "check" })}>Check now</Button>);
        buttons.push(<Button key="reset" size="xs" variant="ghost" className="max-[900px]:min-h-11" disabled={startingOn(m)}
          onClick={() => void resetNow(m)}>I checked it myself…</Button>);
        buttons.push(<Button key="mark-listed" size="xs" variant="ghost" className="max-[900px]:min-h-11"
          onClick={() => setLinking({ marketplace, url: "" })}>Mark as listed…</Button>);
      }
      return buttons.length ? <div className="flex flex-wrap items-center gap-1.5">{buttons}</div> : null;
    }

    // 2. Failed delist states.
    if (entry?.state === "failed" && entry.verification !== "checking") {
      const kind = delistErrorKind(entry);
      if (kind === "reconnect") {
        buttons.push(<Button key="reconnect" size="xs" variant="outline" className="max-[900px]:min-h-11" disabled={startingOn(m)}
          onClick={() => action.mutate({ marketplace: m, kind: "reconnect" })}>Reconnect {name}</Button>);
      } else if (kind === "challenge") {
        buttons.push(<Button key="open" size="xs" variant="outline" className="max-[900px]:min-h-11" disabled={startingOn(m)}
          onClick={() => action.mutate({ marketplace: m, kind: "reconnect" })}>Open {name}</Button>);
      } else if (kind === "connections" && onOpenConnections) {
        buttons.push(<Button key="connections" size="xs" variant="outline" className="max-[900px]:min-h-11"
          onClick={() => onOpenConnections("connections")}>Open Connections</Button>);
      }
      if (entry.verification) {
        buttons.push(<Button key="check-removal" size="xs" variant="outline" className="max-[900px]:min-h-11" disabled={checkRemoval.isPending}
          onClick={() => checkRemoval.mutate(marketplace)}>Check removal</Button>);
      }
      if (deletable(entry)) {
        buttons.push(<Button key="retry-delist" size="xs" variant="outline" className="max-[900px]:min-h-11" disabled={busy}
          onClick={() => void runDelist([marketplace])}>Try delist again…</Button>);
      }
      buttons.push(<Button key="mark-not-listed" size="xs" variant="ghost" className="max-[900px]:min-h-11" disabled={busy}
        onClick={() => mark.mutate({ marketplace, state: "not_listed" })}>Mark as not listed</Button>);
      return buttons.length ? <div className="flex flex-wrap items-center gap-1.5">{buttons}</div> : null;
    }

    // 3. Refused List, Save draft, or live Update errors.
    if (!draft?.error || isRunning(draft)) return null;
    const code = draft.error_code;
    const fields = recoveryFields(marketplace, draft);
    const settingsTarget = inferSettingsTarget(marketplace, draft.error, code, fields);

    if (code === "signed_out") {
      buttons.push(<Button key="reconnect" size="xs" variant="outline" className="max-[900px]:min-h-11" disabled={startingOn(m)}
        onClick={() => action.mutate({ marketplace: m, kind: "reconnect" })}>Reconnect {name}</Button>);
    }
    if (code === "challenge") {
      buttons.push(<Button key="open" size="xs" variant="outline" className="max-[900px]:min-h-11" disabled={startingOn(m)}
        onClick={() => action.mutate({ marketplace: m, kind: "reconnect" })}>Open {name}</Button>);
    }
    if (isDepopAccountAddressError(marketplace, draft)) {
      buttons.push(<Button key="depop-shipping" size="xs" variant="outline" className="max-[900px]:min-h-11"
        render={<a href="https://www.depop.com/sellinghub/shipping/" target="_blank" rel="noopener noreferrer" />}>
        Open Depop shipping<ExternalLinkIcon aria-hidden />
      </Button>);
    }
    if (settingsTarget) {
      const isLocation = settingsTarget.targetId === "ebay-inventory-location";
      if (isLocation && onEditField) {
        buttons.push(<Button key="settings" size="xs" variant="outline" className="max-[900px]:min-h-11"
          onClick={() => onEditField("settings.ebay.merchant_location_key", marketplace)}>{settingsTarget.label}</Button>);
      } else if (onOpenConnections) {
        buttons.push(<Button key="settings" size="xs" variant="outline" className="max-[900px]:min-h-11"
          onClick={() => onOpenConnections(settingsTarget.targetId)}>{settingsTarget.label}</Button>);
      }
    }
    if (onEditField) {
      const coveredKeys = marketplace === selectedMarketplace ? preflightFieldKeys : new Set<string>();
      const targets = fixTargets[marketplace] ?? [];
      for (const item of fields) {
        if (settingsTargetForField(item.field, marketplace)) continue;
        const target = resolveTargetFor(marketplace, item.field, targets);
        if (target && coveredKeys.has(target.key)) continue;
        buttons.push(<Button key={`edit-${item.field}`} size="xs" variant="outline" className="max-[900px]:min-h-11" title={item.message}
          onClick={() => onEditField(item.field, marketplace)}>Edit {marketplaceFieldLabel(item.field)}</Button>);
      }
    }
    if (isDeletedDraftError(draft) && listable(marketplace, status)) {
      buttons.push(<Button key="list-again" size="xs" variant="outline" className="max-[900px]:min-h-11"
        disabled={busy || startingOn(m) || listBlocked(marketplace)} onClick={() => void listNow(m)}>List again…</Button>);
    } else if (updatable(marketplace, status)) {
      buttons.push(<Button key="retry-update" size="xs" variant="outline" className="max-[900px]:min-h-11"
        disabled={busy || startingOn(m) || noRevision} onClick={() => void updateNow(m)}>Try update again…</Button>);
    } else if (draft.action !== "save_draft" && listable(marketplace, status) && retryIn(marketplace) === 0
      && (code === "network" || code === "challenge" || code === "schema_drift" || isDepopAccountAddressError(marketplace, draft)
        || (buttons.length === 0 && (!chatCanFix(draft, marketplace) || !onAskChat)))) {
      buttons.push(<Button key="retry" size="xs" variant="outline" className="max-[900px]:min-h-11"
        disabled={busy || startingOn(m) || listBlocked(marketplace)}
        onClick={() => void listNow(m)}>
        Try again…
      </Button>);
    }
    if (chatCanFix(draft, marketplace) && onAskChat) {
      buttons.push(<Button key="ask" size="xs" variant="outline" className="max-[900px]:min-h-11"
        title="Ant uses AI to correct the flagged fields in this draft."
        onClick={() => onAskChat(askChatPrompt(marketplace, draft))}><SparklesIcon aria-hidden />Fix with Ant</Button>);
    }
    const shipping = shippingRecovery(marketplace, draft);
    return buttons.length || shipping ? <div className="space-y-2">
      {shipping && <p className="text-xs text-muted-foreground">{shipping}</p>}
      {buttons.length > 0 && <div className="flex flex-wrap items-center gap-1.5">{buttons}</div>}
    </div> : null;
  }

  function reconnectNotice(marketplace: Marketplace): ReactNode {
    const session = reconnected[marketplace];
    const text = reconnectText(marketplaceName(marketplace), session);
    if (!text) return null;
    return <p role="status" className={session?.signed_in ? "text-success-foreground" : "text-warning-foreground"}>{text}</p>;
  }

  function linkForm(marketplace: Marketplace): ReactNode {
    if (linking?.marketplace !== marketplace) return null;
    const name = marketplaceName(marketplace);
    const url = linking.url.trim();
    return (
      <form className="flex items-center gap-2" onSubmit={(event) => {
        event.preventDefault();
        if (url) mark.mutate({ marketplace, state: "listed", url });
      }}>
        <Input size="compact" autoFocus aria-label={`${name} listing link`} placeholder={`Paste the ${name} listing link`}
          value={linking.url} onChange={(event) => setLinking({ marketplace, url: event.target.value })} />
        <Button type="submit" size="xs" variant="outline" disabled={busy || !url}>{mark.isPending ? "Saving…" : "Save link"}</Button>
        <Button type="button" size="xs" variant="ghost" onClick={() => { setLinking(null); mark.reset(); }}>Cancel</Button>
      </form>
    );
  }

  function settings(marketplace: Marketplace): ReactNode {
    if (marketplace === "etsy" && etsyCreating && etsyDefaults.isSuccess && !etsyReady) {
      return (
        <div className="flex flex-wrap items-center gap-2">
          <p className="text-muted-foreground">Choose Etsy's default shipping, processing, and return profiles in Settings → Connections.</p>
          {onOpenConnections && (
            <Button size="xs" variant="outline" className="max-[900px]:min-h-11"
              onClick={() => onOpenConnections("direct-etsy")}>Open Etsy settings</Button>
          )}
        </div>
      );
    }
    return null;
  }

  const statusById = new Map(ORDER.map((marketplace, index) => [marketplace, statuses[index]]));
  // List everywhere covers the marketplaces on the rail that are ready now; the rest wait for the seller.
  const unlisted = ORDER.filter((marketplace) => ids.includes(marketplace) && !running(marketplace) && !startingOn(marketplace)
    && listable(marketplace, statusById.get(marketplace)!));
  // A listing still loading keeps List everywhere in place, disabled, so the rail does not shift.
  const readyToList = unlisted.filter((marketplace) => retryIn(marketplace) === 0) as NativeMarketplace[];
  const bundleReasonFor = (marketplace: string): string | null => {
    if (bundleBlock) return bundleBlock;
    const support = bundleSupport?.[marketplace];
    if (support && !support.supported) return support.reason || "Not supported for this bundle";
    return null;
  };
  const choices = ORDER.filter((marketplace) => ids.includes(marketplace)).map((marketplace) => listChoice(marketplace, {
    status: statusById.get(marketplace)!, canAct: canAct(marketplace), retryIn: retryIn(marketplace), soldSomewhere,
    listable: listable(marketplace, statusById.get(marketplace)!) && !running(marketplace) && !startingOn(marketplace),
    check: preflightCheck(marketplace),
    connection: connectionFor(marketplace),
    bundleReason: bundleReasonFor(marketplace),
  }));
  const resolveTargetFor = (marketplace: Marketplace, field: string, targets: readonly FixTarget[]): FixTarget | undefined => {
    const target = isEbayInventoryLocationEdit(field)
      ? { key: field, label: marketplaceFieldLabel(field) }
      : targets.find((fieldItem) => fieldItem.key === rowForField(marketplace, field, targets));
    if (!target) return undefined;
    const canonical = canonicalFieldKey(marketplace, field);
    if (marketplace === "depop"
      && (canonical === "depop_specifics.size" || target.key === "depop_specifics.size")) {
      return { ...target, label: "Garment size" };
    }
    return target;
  };
  const reviewKeyFor = (marketplace: Marketplace, field: string, targets: readonly FixTarget[]): string => {
    const target = resolveTargetFor(marketplace, field, targets);
    if (target) return target.key;
    const canonical = canonicalFieldKey(marketplace, field);
    return canonical && canonical !== "listing" ? canonical : "";
  };
  const selectedMarketplace = MANAGED.has(selected) ? selected as Marketplace : null;
  const selectedStatus = selectedMarketplace ? statusById.get(selectedMarketplace) : undefined;
  const selectedHistoryEvents = selectedMarketplace
    ? (marketplaceHistory.data?.events ?? []).filter((event) => event.marketplace === selectedMarketplace)
    : [];
  const selectedDraft = selectedMarketplace ? drafts[selectedMarketplace] : undefined;
  const selectedTargets = selectedMarketplace ? (fixTargets[selectedMarketplace] ?? []) : [];
  const selectedGaps = selectedMarketplace && !running(selectedMarketplace) && !unconfirmed(selectedMarketplace)
    ? preflightGaps(selectedMarketplace) : [];
  // Only treat a gap field as covered by the upper header when the header row
  // has a reachable Fix <field> target, so sellers never lose a direct field link.
  const preflightFieldKeys = new Set(
    selectedMarketplace
      ? selectedGaps
          .map((gap) => resolveTargetFor(selectedMarketplace, gap.field, selectedTargets)?.key ?? "")
          .filter(Boolean)
      : [],
  );
  const summaryMessages = selectedGaps.map((gap) => gap.message);
  const [paneError] = uniqueMarketplaceMessages([mark.error?.message || actionError || (delist.error || native.error || live.error)?.message], summaryMessages);
  const [rawDetail] = uniqueMarketplaceMessages([selectedStatus?.detail], [...summaryMessages, paneError ?? ""]);
  const [rawSaid] = uniqueMarketplaceMessages([selectedStatus?.said], [...summaryMessages, paneError ?? "", rawDetail ?? ""]);
  // The validation summary repeats its messages at the controls. Other status
  // messages only need to be shown above the form.
  const shownMessages = uniqueMarketplaceMessages([paneError, rawDetail, rawSaid]);
  const selectedDraftFields = selectedMarketplace && selectedDraft?.error && !isRunning(selectedDraft)
    ? recoveryFields(selectedMarketplace, selectedDraft) : [];
  const selectedSettingsTarget = selectedMarketplace && selectedDraft?.error && !isRunning(selectedDraft)
    ? inferSettingsTarget(selectedMarketplace, selectedDraft.error, selectedDraft.error_code, selectedDraftFields) : null;
  const isLocationOnlySettings = selectedSettingsTarget?.targetId === "ebay-inventory-location";
  const selectedEditableDraftFields = selectedMarketplace
    ? selectedDraftFields.filter((item) => !settingsTargetForField(item.field, selectedMarketplace) || isEbayInventoryLocationEdit(item.field))
    : [];
  const hasListingDraftFields = selectedMarketplace
    ? selectedEditableDraftFields.some((item) => !settingsTargetForField(item.field, selectedMarketplace))
    : false;
  const allDraftFieldsHaveTargets = selectedMarketplace !== null && (
    (selectedEditableDraftFields.length > 0 && selectedEditableDraftFields.every((item) => (
      Boolean(resolveTargetFor(selectedMarketplace, item.field, selectedTargets))
    )) && (selectedGaps.length > 0 || hasListingDraftFields))
    || (selectedDraftFields.length === 0 && !rawDetail && selectedGaps.length === 1)
  );
  // Absorb a listing-field refusal into the upper review header, including a
  // field preflight did not catch, so every blocker and its Fix button sits
  // together instead of leaving one warning off the count.
  const absorbDraftError = Boolean(
    selectedMarketplace
    && selectedStatus
    && allDraftFieldsHaveTargets
    && !updatable(selectedMarketplace, selectedStatus)
    && canAct(selectedMarketplace)
    && selectedDraft?.error
    && !isRunning(selectedDraft)
    && !unconfirmed(selectedMarketplace)
    && listings[selectedMarketplace]?.state !== "failed"
    && !isDeletedDraftError(selectedDraft)
    && !isDepopAccountAddressError(selectedMarketplace, selectedDraft)
    && (!selectedSettingsTarget || isLocationOnlySettings)
    && (chatCanFix(selectedDraft, selectedMarketplace) || isLocationOnlySettings),
  );
  const detail = absorbDraftError ? undefined : rawDetail;
  const said = absorbDraftError ? undefined : rawSaid;
  const absorbedRefusal = absorbDraftError ? { detail: rawDetail, said: rawSaid } : null;
  // Built before the effect below reads selectedMarketplace, so the React
  // compiler sees no value change after an effect depends on it.
  const selectedPreflightNotice = selectedMarketplace
    ? preflightNotice(selectedMarketplace, selectedGaps, absorbedRefusal) : null;
  const seenAbsorbedError = useRef<string | null>(null);
  const absorbedErrorKey = absorbDraftError && selectedMarketplace && selectedDraft?.error
    ? `${convId}|${selectedMarketplace}|${selectedDraft.error}|${selectedDraft.marketplace_message ?? ""}`
    : null;
  useEffect(() => {
    if (!absorbedErrorKey || !selectedMarketplace || seenAbsorbedError.current === absorbedErrorKey) return;
    seenAbsorbedError.current = absorbedErrorKey;
    setCollapsedSummaries((current) => current[selectedMarketplace] ? { ...current, [selectedMarketplace]: false } : current);
  }, [absorbedErrorKey, selectedMarketplace]);

  // A form's one-line state, under its name on the rail and in the phone's picker.
  function formState(id: string): { status?: Status; check: PreflightCheck | null; line: ReactNode } {
    const marketplace = MANAGED.has(id) ? id as Marketplace : null;
    const status = marketplace ? statusById.get(marketplace) : undefined;
    // "Not listed" is the ordinary state. Saying it on every row hides
    // the few that actually need a look (unconfirmed, ineligible, live);
    // a row not listed yet says whether its required fields are filled.
    const quiet = status?.tone === "idle";
    const conn = marketplace ? connectionFor(marketplace) : undefined;
    const disconnected = Boolean(conn && !conn.connected);
    const check = marketplace && quiet && !disconnected ? preflightCheck(marketplace) : null;
    const missing = check?.missing.length ?? 0;
    const line = <>
      {status && !quiet && (
        // A narrow rail wraps a status instead of cutting it off; the row's tooltip names it too.
        <span className={cn("flex items-start gap-1 text-xs text-muted-foreground",
          status.tone === "failed" && "text-destructive-foreground", status.tone === "attention" && "text-warning-foreground",
          status.tone === "sold" && "text-info-foreground")}>
          {TONE_ICON[status.tone]}
          <span className="min-w-0 text-pretty">{status.label}</span>
        </span>
      )}
      {status && quiet && disconnected && (
        <span className="flex items-center gap-1 truncate text-xs text-muted-foreground">
          <span className="truncate">Not connected</span>
        </span>
      )}
      {status && quiet && !disconnected && !check && (rechecking
        // The previous revision's answer is not this one's; keep the line, not the answer.
        ? <span className="flex items-center gap-1 truncate text-xs text-muted-foreground">
            <span className="sr-only">{status.label}. </span><span className="truncate">Checking…</span>
          </span>
        : <span className="sr-only">{status.label}</span>)}
      {check && (
        <span className={cn("flex items-center gap-1 truncate text-xs text-muted-foreground tabular-nums",
          missing > 0 && "text-warning-foreground")}>
          {missing > 0
            ? <AlertTriangleIcon aria-hidden className="size-3.5 text-warning" />
            : <CheckIcon aria-hidden className="size-3.5 text-success" />}
          <span className="truncate">{missing > 0 ? `${missing} to fill` : "Ready"}</span>
        </span>
      )}
    </>;
    return { status, check, line };
  }
  const railButtonRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const activeRailIndex = Math.max(0, ids.indexOf(selected));
  const moveRailTo = (nextIndex: number) => {
    const nextId = ids[nextIndex];
    if (!nextId) return;
    railButtonRefs.current[nextIndex]?.focus();
    if (nextId !== selected) onSelect(nextId);
  };
  const formIcon = (id: string) => {
    if (id === "general") return <AnteroomLogo className="size-4 shrink-0" />;
    if (MANAGED.has(id)) return <MarketplaceLogo id={id as Marketplace} label="" size={16} />;
    return <SquarePenIcon aria-hidden className="size-4 shrink-0 text-muted-foreground" />;
  };
  // The protected e2e fixture locates the desktop rail button by the logo's
  // accessible name followed by the visible name; keep that rail label until
  // the fixture can be updated outside the incident-pinned evidence.
  const railIcon = (id: string) => {
    if (id === "general") return <AnteroomLogo className="size-4 shrink-0" />;
    if (MANAGED.has(id)) return <MarketplaceLogo id={id as Marketplace} label={railLabel(id)} size={16} />;
    return <SquarePenIcon aria-hidden className="size-4 shrink-0 text-muted-foreground" />;
  };
  const showListEverywhere = readyToList.length > 1;
  const showDelistEverywhere = removable.length > 1;
  // Scheduling is for a draft: nothing live, in review or sold anywhere.
  const liveSomewhere = statuses.some((status) => status.tone === "live" || status.label === "In review");
  const scheduling = useDraftScheduleEntry(convId, !soldSomewhere && !liveSomewhere, ebayPromotionRate(savedListing));

  // The listing's own menu. Delist everywhere, the destructive one, stands last
  // behind its own divider, away from List. A phone has no toolbar, so List
  // everywhere and Schedule join it there.
  const listingMenu = (
    <Menu>
      <MenuTrigger render={<Button variant="ghost" size={phone ? "icon" : "icon-sm"} aria-label="More listing actions" />}>
        <EllipsisIcon />
      </MenuTrigger>
      <MenuPopup align="end" width="content">
        {phone && showListEverywhere && <MenuItem disabled={busy || noRevision} onClick={() => setPicking(true)}><SendIcon />List everywhere…</MenuItem>}
        {phone && scheduling.available && <MenuItem onClick={scheduling.open}><CalendarClockIcon />{scheduling.label}</MenuItem>}
        {phone && (showListEverywhere || scheduling.available) && <MenuSeparator />}
        {/* One way to record a sale: the same form as a marketplace's Mark as sold, with "where" left to pick. */}
        {!soldSomewhere && <MenuItem disabled={busy} onClick={() => startSale(null)}><ReceiptIcon />Mark as sold…</MenuItem>}
        {railMenuItems && !soldSomewhere && <MenuSeparator />}
        {railMenuItems}
        {showDelistEverywhere && <MenuSeparator />}
        {showDelistEverywhere && <MenuItem variant="destructive" disabled={busy} onClick={() => void runDelist(removable)}>
          <Trash2Icon />{delist.isPending ? "Delisting…" : "Delist everywhere…"}
        </MenuItem>}
      </MenuPopup>
    </Menu>
  );
  // Desktop: the listing's actions in one row above its form. List everywhere is
  // the one primary button; the rest are outline or quiet, at a readable size.
  const toolbar = !phone && (
    <div role="toolbar" aria-label="Listing actions" className="flex min-h-12 shrink-0 flex-wrap items-center justify-end gap-1.5 border-b px-3 py-2">
      {railStatus && <span className="me-auto flex min-w-0 items-center">{railStatus}</span>}
      {scheduling.available && (
        <Button size="sm" variant={scheduling.scheduled ? "outline" : "ghost"} onClick={scheduling.open}>
          <CalendarClockIcon />{scheduling.label}
        </Button>
      )}
      {railActions}
      {showListEverywhere && (
        <GlassButton
          type="button"
          material="tinted"
          size="sm"
          className="bg-primary text-primary-foreground"
          disabled={busy || noRevision}
          title={`List on ${readyToList.map(marketplaceName).join(", ")}`}
          icon={<SendIcon />}
          iconPosition="start"
          onClick={() => setPicking(true)}
        >
          List everywhere…
        </GlassButton>
      )}
      {railFavorite}
      {listingMenu}
    </div>
  );

  const pane = <div className="flex min-h-0 min-w-0 flex-1 flex-col">
    {toolbar}
    {scheduling.dialog}
    {picking && <ListEverywhereDialog title={title} choices={choices} onClose={() => setPicking(false)}
      ebayPromotion={ebayPromotionMessage(savedListing)}
      onConfirm={(marketplaces) => {
        for (const marketplace of marketplaces) action.mutate({ marketplace, kind: "list",
          confirmedEbayAdRate: marketplace === "ebay" ? ebayPromotionRate(savedListing) : undefined });
      }}
      onEditField={onEditField}
      onConnect={onOpenConnections} />}
    {selectedMarketplace && <HeldWhileChecking checking={rechecking} holdKey={selectedMarketplace}>
      {selectedPreflightNotice}
    </HeldWhileChecking>}
    {/* Content stops at a readable line length; the pane still scrolls edge to edge. */}
    <div ref={paneRef} onScroll={event => scrollPositions.current.set(selected, event.currentTarget.scrollTop)}
      className="marketplace-pane flex min-h-0 min-w-0 flex-1 flex-col gap-3 overflow-y-auto px-3 py-3 *:w-full *:max-w-3xl">
      {phone && railInventory && <div className="border-b pb-3">{railInventory}</div>}
      {paneError && (
        <p role="alert" className="text-destructive-foreground text-xs">{paneError}</p>
      )}
      {selling && <MarkSoldForm key={selling.key} initial={selling.marketplace} pending={recordSale.isPending}
        error={recordSale.error?.message} onSubmit={(sale) => recordSale.mutate(sale)} onCancel={() => setSelling(null)} />}
      {selectedMarketplace && selectedStatus && (
        <section data-marketplace-pane={selectedMarketplace} data-tone={selectedStatus.tone}
          className={cn("flex flex-col gap-2 rounded-lg bg-muted/40 px-2.5 py-2 text-xs",
            // The marketplace where the item sold stands apart from the ones still listed.
            selectedStatus.tone === "sold" && "border border-info/32 bg-info/4")}>
          {/* Name on the left, every action on the right. A listed item's state is
              already on its rail row, so the bar only spells out the others. */}
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <span className="flex min-w-0 items-center gap-1.5">
              <MarketplaceLogo id={selectedMarketplace} label="" size={16} />
              <span className="truncate font-medium text-foreground text-sm">{railLabel(selectedMarketplace)}</span>
              {selectedStatus.tone !== "live" && (
                <span className={cn("flex min-w-0 items-center gap-1 text-muted-foreground", selectedStatus.tone === "failed" && "text-destructive-foreground", selectedStatus.tone === "attention" && "text-warning-foreground", selectedStatus.tone === "sold" && "font-medium text-info-foreground")}>
                  {selectedStatus.tone !== "idle" && TONE_ICON[selectedStatus.tone]}
                  <span className="truncate">{selectedStatus.label}</span>
                </span>
              )}
            </span>
            <span className="ms-auto flex max-w-full shrink-0 flex-wrap items-center justify-end gap-1.5">
              {selectedStatus.href && (
                <Button size="xs" variant="ghost" aria-label={`${selectedStatus.hrefLabel} on ${railLabel(selectedMarketplace)}`}
                  render={<a href={selectedStatus.href} target="_blank" rel="noopener noreferrer" />}>
                  {selectedStatus.hrefLabel}<ExternalLinkIcon aria-hidden />
                </Button>
              )}
              {actions(selectedMarketplace, selectedStatus)}
              {/* The phone has no rail, so the marketplace's own menu sits here. */}
              {phone && rowMenu(selectedMarketplace, selectedStatus)}
            </span>
          </div>
          {detail && <p className={cn((selectedStatus.tone === "failed" || selectedStatus.hasError) ? "text-destructive-foreground" : "text-muted-foreground")}
            role={(selectedStatus.tone === "failed" || selectedStatus.hasError) ? "alert" : undefined}>{detail}</p>}
          {!detail && noRevision && canAct(selectedMarketplace) && listable(selectedMarketplace, selectedStatus) && (
            <p className="text-muted-foreground">Add a photo or title to save this draft first.</p>
          )}
          {said && <p className="whitespace-pre-wrap break-words text-muted-foreground" data-marketplace-message>{said}</p>}
          {reconnectNotice(selectedMarketplace)}
          {!absorbDraftError && errorActions(selectedMarketplace, selectedStatus)}
          {settings(selectedMarketplace)}
          {linkForm(selectedMarketplace)}
          {drafts[selectedMarketplace]?.candidates?.map(({ url, photo }) => (
            <div key={url} className="flex min-w-0 items-center gap-2">
              {photo && <img src={photo} alt="" className="size-12 rounded object-cover" />}
              <a href={url} target="_blank" rel="noreferrer" className="min-w-0 flex-1 break-words underline">{url.split("/")[4]}</a>
              <Button size="xs" variant="outline" disabled={mark.isPending}
                onClick={() => mark.mutate({ marketplace: selectedMarketplace, state: "listed", url,
                  expectedJobId: drafts[selectedMarketplace]?.job_id })}>Use this listing</Button>
            </div>
          ))}
          {(() => {
            const draft = drafts[selectedMarketplace];
            const name = railLabel(selectedMarketplace);
            if (draft?.state !== "unknown" || draft.draft_url || selectedMarketplace === "poshmark" || selectedMarketplace === "ebay") return null;
            return (
              <details>
                <summary className="w-fit cursor-pointer text-xs text-muted-foreground">Have a draft link?</summary>
                <div className="mt-2 flex items-center gap-2">
                  <Input size="compact" aria-label={`Saved ${name} link`} placeholder="Paste the draft link"
                    value={draftLinks[selectedMarketplace as NativeMarketplace] || ""}
                    onChange={(event) => setDraftLinks({ ...draftLinks, [selectedMarketplace]: event.target.value })} />
                  <Button size="xs" variant="outline" disabled={startingOn(selectedMarketplace) || !draftLinks[selectedMarketplace as NativeMarketplace]?.trim()}
                    onClick={() => action.mutate({ marketplace: selectedMarketplace as NativeMarketplace, kind: "check", draftUrl: draftLinks[selectedMarketplace as NativeMarketplace]?.trim() })}>Check link</Button>
                </div>
              </details>
            );
          })()}
          <MarketplaceHistory marketplace={selectedMarketplace} events={selectedHistoryEvents} />
        </section>
      )}
      <FixTargetsContext.Provider value={reportFields}>
        <MarketplaceMessagesContext value={shownMessages}>{children}</MarketplaceMessagesContext>
      </FixTargetsContext.Provider>
    </div>
  </div>;

  if (phone) {
    // Like the iPhone app: one full-width form, chosen from a picker at the top,
    // with the listing-wide actions in that picker and the overflow menu.
    const current = formState(selected);
    return (
      <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
        <nav aria-label="Marketplaces" className="flex shrink-0 items-center gap-2 border-b px-3 py-2">
          <Menu>
            <MenuTrigger render={<Button variant="outline" className="h-auto min-h-11 min-w-0 max-w-[65%] justify-start gap-2 px-3 py-1.5 text-start" aria-label={`Form, ${railLabel(selected)}`} />}>
              {formIcon(selected)}
              <span className="min-w-0">
                <span className="block truncate font-medium text-foreground text-sm">{railLabel(selected)}</span>
                {current.line}
              </span>
              <ChevronDownIcon aria-hidden className="ms-auto size-4 shrink-0 text-muted-foreground" />
            </MenuTrigger>
            <MenuPopup align="start" width="content">
              {ids.map((id) => {
                const state = formState(id);
                return (
                  <MenuItem key={id} aria-current={selected === id ? "true" : undefined} onClick={() => onSelect(id)}
                    onFocus={() => onPrepare?.(id)} onPointerEnter={() => onPrepare?.(id)} onPointerDown={() => onPrepare?.(id)}
                    className={cn("min-h-11 gap-2", selected === id && "bg-accent")}>
                    {formIcon(id)}
                    <span className="min-w-0">
                      <span className="block truncate font-medium text-foreground">{railLabel(id)}</span>
                      {state.line}
                    </span>
                    {selected === id && <CheckIcon aria-hidden className="ms-auto size-4 shrink-0" />}
                  </MenuItem>
                );
              })}
            </MenuPopup>
          </Menu>
          <span className="ms-auto flex shrink-0 items-center gap-1">
            {railStatus}
            {railActions}
            {railFavorite}
            {listingMenu}
          </span>
        </nav>
        {pane}
      </div>
    );
  }

  return (
    <div className="flex min-h-0 min-w-0 flex-1 overflow-hidden">
      <nav aria-label="Marketplaces" className="flex w-40 shrink-0 flex-col gap-0.5 overflow-y-auto overflow-x-hidden overscroll-none border-e py-1.5 ps-1.5 pe-1">
        <ul className="flex flex-col gap-0.5 text-xs">
          {ids.map((id, index) => {
            const marketplace = MANAGED.has(id) ? id as Marketplace : null;
            const name = railLabel(id);
            const current = selected === id;
            const { status, check, line } = formState(id);
            return (
              <li key={id} aria-label={name} className="group relative flex items-start">
                <button
                  ref={(el) => { railButtonRefs.current[index] = el; }}
                  type="button"
                  tabIndex={index === activeRailIndex ? 0 : -1}
                  aria-current={current ? "true" : undefined}
                  title={check ? missingDetail(check.missing) : status?.label}
                  onClick={() => onSelect(id)}
                  onKeyDown={(event) => {
                    if (!ids.length) return;
                    if (event.key === "ArrowDown" || event.key === "ArrowRight") {
                      event.preventDefault();
                      moveRailTo((index + 1) % ids.length);
                    } else if (event.key === "ArrowUp" || event.key === "ArrowLeft") {
                      event.preventDefault();
                      moveRailTo((index - 1 + ids.length) % ids.length);
                    } else if (event.key === "Home") {
                      event.preventDefault();
                      moveRailTo(0);
                    } else if (event.key === "End") {
                      event.preventDefault();
                      moveRailTo(ids.length - 1);
                    }
                  }}
                  onPointerEnter={() => onPrepare?.(id)} onFocus={() => onPrepare?.(id)} onPointerDown={() => onPrepare?.(id)}
                  className={cn("flex min-w-0 flex-1 items-center gap-1.5 rounded-md px-1.5 py-1.5 pe-6 text-left hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                    current && "bg-accent text-foreground")}>
                  {railIcon(id)}
                  <span className="min-w-0">
                    <span className="block truncate font-medium text-foreground">{name}</span>
                    {line}
                  </span>
                </button>
                {marketplace && status ? (
                  <span className={cn(
                    "absolute end-0.5 top-0.5 opacity-0 pointer-events-none group-hover:pointer-events-auto group-hover:opacity-100 group-focus-within:pointer-events-auto group-focus-within:opacity-100",
                    current && "pointer-events-auto opacity-100",
                  )}>
                    {rowMenu(marketplace, status)}
                  </span>
                ) : null}
              </li>
            );
          })}
        </ul>
        {railInventory && <div className="mt-3 border-t px-1 pt-3">{railInventory}</div>}
      </nav>
      {pane}
    </div>
  );
}

/** The marketplace rail and the selected marketplace's actions, used on its own in tests. */
/** Refresh only what a marketplace action actually changed. */
export function invalidateMarketplaceAction(
  queryClient: import("@tanstack/react-query").QueryClient,
  keys: { nativeKey: readonly unknown[]; liveKey: readonly unknown[]; historyKey: readonly unknown[]; convId: string },
  kind: ActionKind,
  failed: boolean,
): void {
  const { nativeKey, liveKey, historyKey, convId } = keys;
  void queryClient.invalidateQueries({ queryKey: ["jobs", convId] });
  if (failed) {
    void queryClient.invalidateQueries({ queryKey: nativeKey });
    return;
  }
  if (kind === "check" || kind === "cancel") {
    void queryClient.invalidateQueries({ queryKey: nativeKey });
    void queryClient.invalidateQueries({ queryKey: liveKey });
    void queryClient.invalidateQueries({ queryKey: historyKey });
    return;
  }
  if (kind === "reconnect") {
    void queryClient.invalidateQueries({ queryKey: ["marketplace-sessions"] });
    return;
  }
  void queryClient.invalidateQueries({ queryKey: nativeKey });
  void queryClient.invalidateQueries({ queryKey: ["native-editor-form", convId] });
  void queryClient.invalidateQueries({ queryKey: liveKey });
  void queryClient.invalidateQueries({ queryKey: historyKey });
  void queryClient.invalidateQueries({ queryKey: ["conversation", convId] });
  void queryClient.invalidateQueries({ queryKey: ["price-drop-preview", convId] });
  void queryClient.invalidateQueries({ queryKey: ["draft-schedule", convId] });
  void queryClient.invalidateQueries({ queryKey: ["scheduled-drafts"] });
  // list/update launch a background job; refresh inventory/home when the
  // native poll sees it finish, not at launch. Reset is synchronous.
  if (kind === "reset") {
    refreshInventory(queryClient);
    void queryClient.invalidateQueries({ queryKey: ["home"] });
  }
}

export function MarketplacesSection(props: MarketplaceProps & { selected?: string }) {
  return (
    <MarketplacesLayout {...props} ids={ORDER} selected={props.selected ?? ""} onSelect={() => {}}>
      {null}
    </MarketplacesLayout>
  );
}
