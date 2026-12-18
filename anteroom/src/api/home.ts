import type {
  AttentionInbox,
  AttentionItem,
  AttentionResolution,
  AttentionSnooze,
  GoalChangeResult,
  GoalProgress,
  HomeSummary,
} from "./contract.gen";

export type GoalPeriod = GoalProgress["period"];
export type GoalMetric = GoalProgress["metric"];
export type GoalPace = GoalProgress["pace"];
export type SellerGoalProgress = GoalProgress;

export type { AttentionInbox, AttentionItem, AttentionTarget } from "./contract.gen";
export type AttentionKind = AttentionItem["kind"];

export const ATTENTION_KINDS: readonly AttentionKind[] = [
  "still_listed",
  "expired_session",
  "sale_check_stale",
  "failed_job",
  "unsent_edits",
  "pending_approval",
  "relist_gap",
  "duplicate_listing",
  "return_review",
  "scheduled_waiting",
  "poshmark_listing_inactive",
  "poshmark_sharing_paused",
];

export type HomeSummaryResponse = HomeSummary;
export type HomeMutationResponse = GoalChangeResult;

const ATTENTION_DISMISS_DAYS = 7;

type AttentionLists = Pick<AttentionInbox, "needs_attention" | "dismissed" | "resolved">;

function withLists(home: HomeSummaryResponse, lists: AttentionLists): HomeSummaryResponse {
  const by_kind: Record<string, number> = {};
  for (const item of lists.needs_attention) {
    by_kind[item.kind] = (by_kind[item.kind] ?? 0) + 1;
  }
  return {
    ...home,
    ...lists,
    counts: {
      active: lists.needs_attention.length,
      dismissed: lists.dismissed.length,
      resolved: lists.resolved.length,
      by_kind,
    },
  };
}

function withoutKey(items: AttentionItem[] | undefined, key: string): AttentionItem[] {
  return (items ?? []).filter((entry) => entry.key !== key);
}

/** Move one alert into Snoozed without waiting for a full Today rebuild. */
export function patchHomeAfterDismiss(
  home: HomeSummaryResponse,
  item: AttentionItem,
  dismissal?: Partial<AttentionSnooze> | null,
): HomeSummaryResponse {
  const dismissed_at = dismissal?.dismissed_at ?? new Date().toISOString();
  const expires_at =
    dismissal?.expires_at
    ?? new Date(Date.now() + ATTENTION_DISMISS_DAYS * 86_400_000).toISOString();
  const reappears_in_days = dismissal?.reappears_in_days ?? ATTENTION_DISMISS_DAYS;
  const { resolved_at: _resolvedAt, ...shown } = item;
  return withLists(home, {
    needs_attention: withoutKey(home.needs_attention, item.key),
    dismissed: [{ ...shown, dismissed_at, expires_at, reappears_in_days }, ...withoutKey(home.dismissed, item.key)],
    resolved: withoutKey(home.resolved, item.key),
  });
}

/** Move one alert into Resolved without waiting for a full Today rebuild. */
export function patchHomeAfterResolve(
  home: HomeSummaryResponse,
  item: AttentionItem,
  resolution?: Partial<AttentionResolution> | null,
): HomeSummaryResponse {
  const resolved_at = resolution?.resolved_at ?? new Date().toISOString();
  const { dismissed_at: _dismissedAt, expires_at: _expiresAt, reappears_in_days: _reappears, ...shown } = item;
  return withLists(home, {
    needs_attention: withoutKey(home.needs_attention, item.key),
    dismissed: withoutKey(home.dismissed, item.key),
    resolved: [{ ...shown, resolved_at }, ...withoutKey(home.resolved, item.key)],
  });
}

/** Move one snoozed or resolved alert back to Active after Restore. */
export function patchHomeAfterRestore(
  home: HomeSummaryResponse,
  itemKey: string,
): HomeSummaryResponse {
  const item = [...(home.dismissed ?? []), ...(home.resolved ?? [])].find((entry) => entry.key === itemKey);
  if (!item) return home;
  const {
    dismissed_at: _dismissedAt,
    expires_at: _expiresAt,
    reappears_in_days: _reappears,
    resolved_at: _resolvedAt,
    ...activeItem
  } = item;
  return withLists(home, {
    needs_attention: [activeItem, ...withoutKey(home.needs_attention, itemKey)],
    dismissed: withoutKey(home.dismissed, itemKey),
    resolved: withoutKey(home.resolved, itemKey),
  });
}

/** The button that resolves an item: a duplicate pair is "Not duplicates". */
export function resolveLabel(kind: AttentionKind): string {
  return kind === "duplicate_listing" ? "Not duplicates" : "Resolve";
}

/** Extract the two conversation IDs from a `duplicate:<first>:<second>` attention key. */
export function parseDuplicatePairKey(key: string): [string, string] | null {
  const firstSep = key.indexOf(":");
  if (firstSep === -1 || key.slice(0, firstSep) !== "duplicate") return null;
  const rest = key.slice(firstSep + 1);
  const secondSep = rest.indexOf(":");
  if (secondSep <= 0 || secondSep === rest.length - 1) return null;
  const first = rest.slice(0, secondSep);
  const second = rest.slice(secondSep + 1);
  if (!first || !second || first === second) return null;
  return [first, second];
}

const DUPLICATE_REASON_LABELS: Record<string, string> = {
  "same photo": "Same photo",
  "same sku": "Same SKU",
  "similar title": "Similar title",
  "similar photo": "Cover photos look alike",
};

/** Pull the structured match reasons from a duplicate alert's detail line, if present. */
export function parseDuplicateReasons(detail: string): string[] {
  const match = /\(([^()]+)\)\.?$/.exec(detail.trim());
  if (!match) return [];
  const seen = new Set<string>();
  const labels: string[] = [];
  for (const part of match[1]!.split(",")) {
    const label = DUPLICATE_REASON_LABELS[part.trim().toLowerCase()];
    if (label && !seen.has(label)) {
      seen.add(label);
      labels.push(label);
    }
  }
  return labels;
}

/** Remove a merged duplicate alert (and any other pair referencing the merged item) immediately. */
export function patchHomeAfterMerge(
  home: HomeSummaryResponse,
  itemKey: string,
  mergedId: string,
): HomeSummaryResponse {
  const keepItem = (entry: AttentionItem) => {
    if (entry.key === itemKey) return false;
    if (entry.kind !== "duplicate_listing") return true;
    const pair = parseDuplicatePairKey(entry.key);
    return !pair || (pair[0] !== mergedId && pair[1] !== mergedId);
  };
  return withLists(home, {
    needs_attention: (home.needs_attention ?? []).filter(keepItem),
    dismissed: (home.dismissed ?? []).filter(keepItem),
    resolved: (home.resolved ?? []).filter(keepItem),
  });
}

/** Optimistically hide disabled alert categories until the server inbox returns. */
export function patchHomeAfterHiddenKinds(
  home: HomeSummaryResponse,
  hiddenKinds: AttentionKind[],
): HomeSummaryResponse {
  const hidden = new Set(hiddenKinds);
  const keep = (entry: AttentionItem) => !hidden.has(entry.kind);
  return {
    ...withLists(home, {
      needs_attention: (home.needs_attention ?? []).filter(keep),
      dismissed: (home.dismissed ?? []).filter(keep),
      resolved: (home.resolved ?? []).filter(keep),
    }),
    hidden_kinds: ATTENTION_KINDS.filter((kind) => hidden.has(kind)),
  };
}

/** Replace Needs attention with a fresh inbox snapshot while preserving today/goals. */
export function applyAttentionInbox(
  home: HomeSummaryResponse,
  inbox: AttentionInbox,
): HomeSummaryResponse {
  return {
    ...home,
    needs_attention: inbox.needs_attention,
    dismissed: inbox.dismissed,
    resolved: inbox.resolved,
    hidden_kinds: inbox.hidden_kinds ?? [],
    counts: inbox.counts,
  };
}

/**
 * Goal mutations still rebuild home_summary for progress bars, but must not
 * replace Needs attention — that scan can lag an optimistic Dismiss/Restore.
 */
export function applyGoalHomeSnapshot(
  server: HomeSummaryResponse,
  local: HomeSummaryResponse | undefined,
): HomeSummaryResponse {
  if (!local) return server;
  return {
    ...local,
    today: server.today,
    goals: server.goals,
  };
}

export function browserTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}
