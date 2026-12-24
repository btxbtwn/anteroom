import type { BulkMarketplaceOutcome, BulkMarketplacePerform, BulkMarketplaceResult, BulkMarketplaceRow } from "./api/bulkMarketplace";
import type { MarketplaceTextResult, RuleMarketplace, TextMode } from "./api/listingRules";
import type { DelistMarketplace } from "./api/marketplaceListings";
import { liveMarketplaces } from "./components/sidebar/listingStatus";

export const BULK_MARKETPLACE_LIMIT = 100;

export interface LiveUpdateHandoff {
  /** Up to 100 saved live item IDs ready for BulkMarketplaceDialog(initialAction="update"). */
  ids: string[];
  /** Total saved items that are live on at least one actionable marketplace. */
  totalLive: number;
  /** True when more than 100 live items were saved, so only the first 100 are handed off. */
  truncated: boolean;
}

/** Pick saved items that are live on at least one actionable marketplace, capped at the bulk update batch limit. */
export function liveUpdateHandoff(
  appliedIds: readonly string[],
  listingsById: ReadonlyMap<string, {
    vendoo_marketplaces?: string[];
    direct_marketplaces?: string[];
    removed_marketplaces?: string[];
    sold_marketplaces?: string[];
  }>,
  actionMarketplaces: ReadonlySet<string>,
): LiveUpdateHandoff {
  if (actionMarketplaces.size === 0 || appliedIds.length === 0) {
    return { ids: [], totalLive: 0, truncated: false };
  }
  const seen = new Set<string>();
  const live: string[] = [];
  for (const id of appliedIds) {
    if (seen.has(id)) continue;
    seen.add(id);
    const listing = listingsById.get(id);
    if (!listing) continue;
    if (liveMarketplaces(listing).some((market) => actionMarketplaces.has(market))) {
      live.push(id);
    }
  }
  return {
    ids: live.slice(0, BULK_MARKETPLACE_LIMIT),
    totalLive: live.length,
    truncated: live.length > BULK_MARKETPLACE_LIMIT,
  };
}

const MARKET_NAMES: Record<string, string> = { ebay: "eBay", etsy: "Etsy", poshmark: "Poshmark", mercari: "Mercari", depop: "Depop" };
const marketName = (name: string) => MARKET_NAMES[name] || name;

export interface MarketplaceTask {
  id: string;
  title: string;
  request: BulkMarketplacePerform;
  state: "pending" | "done" | "failed" | "unconfirmed";
  error?: string;
  /** Each named marketplace's own outcome, including one left down by a failed relist. */
  outcomes?: BulkMarketplaceOutcome[];
}

/** The reviewed items the seller left checked, each with the exact reviewed request. */
export function reviewedTasks(rows: readonly BulkMarketplaceRow[], unchecked: ReadonlySet<string>): MarketplaceTask[] {
  return rows.flatMap((row) => {
    if (row.skip_reason || !row.review_token || !row.marketplaces.length || unchecked.has(row.conversation_id)) return [];
    return [{
      id: row.conversation_id,
      title: row.title || "Untitled item",
      state: "pending" as const,
      request: { conversation_id: row.conversation_id, action: row.action, marketplaces: row.marketplaces,
        revision_id: row.revision_id, review_token: row.review_token, confirm: true,
        ...(row.ebay_ad_rate ? { confirmed_ebay_ad_rate: row.ebay_ad_rate } : {}) },
    }];
  });
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

/** The marketplaces a per-marketplace detail confirms succeeded, matching the server's result shapes. */
export function detailMarketplaces(detail: unknown, action: BulkMarketplacePerform["action"]): Set<string> {
  const names = new Set<string>();
  if (Array.isArray(detail)) {
    for (const item of detail) {
      if (!isRecord(item)) continue;
      const name = String(item.marketplace ?? item.name ?? "").trim();
      if (name && item.ok !== false) names.add(name);
    }
    return names;
  }
  if (!isRecord(detail)) return names;
  for (const [name, item] of Object.entries(detail)) {
    if (!isRecord(item) || item.ok === false || !name.trim()) continue;
    if (action === "delist" || action === "relist") {
      if (item.ok === true || item.state === "deleted" || item.state === "not_listed") names.add(name);
    } else if (action === "not_listed") {
      if (item.ok === true || item.state === "not_listed") names.add(name);
    } else {
      names.add(name);
    }
  }
  return names;
}

export function marketplaceOutcomes(result: BulkMarketplaceResult, applied: readonly string[]): BulkMarketplaceOutcome[] {
  if (result.results?.length) return result.results;
  const down = new Set<string>(result.down || []);
  const errors = result.errors || {};
  const confirmed = detailMarketplaces(result.detail, result.action);
  const hasDetail = Array.isArray(result.detail) || isRecord(result.detail);
  const hasPartial = down.size > 0 || Object.keys(errors).length > 0;
  const successState = result.state && !result.state.startsWith("down") ? result.state : "done";
  return applied.map((raw) => {
    const name = raw as DelistMarketplace;
    if (down.has(raw)) {
      return { marketplace: name, ok: false, state: "down",
        error: `Taken down and not relisted on ${marketName(raw)}${errors[name] ? `: ${errors[name]}` : "."}` };
    }
    if (errors[name]) {
      return { marketplace: name, ok: false, state: "failed", error: String(errors[name]) };
    }
    if (confirmed.has(raw) || result.ok || (hasPartial && !hasDetail)) {
      return { marketplace: name, ok: true, state: successState, error: null };
    }
    return { marketplace: name, ok: false, state: "failed",
      error: result.error || "The marketplace did not confirm this action." };
  });
}

export function outcomeText(outcome: BulkMarketplaceOutcome, action: BulkMarketplacePerform["action"]): string {
  const name = marketName(outcome.marketplace);
  if (outcome.ok) {
    const done = action === "list" ? "Listed" : action === "delist" ? "Delisted" : action === "relist" ? "Relisted"
      : action === "update" ? "Updated" : "Marked not listed";
    return `${name}: ${done}`;
  }
  if (outcome.state === "down") return outcome.error || `${name}: Taken down and not relisted.`;
  return `${name}: ${outcome.error || "Failed"}`;
}

function failureText(result: BulkMarketplaceResult, outcomes: readonly BulkMarketplaceOutcome[]): string {
  const failed = outcomes.filter((outcome) => !outcome.ok);
  const messages = failed.map((outcome) => outcomeText(outcome, result.action));
  return messages.length ? messages.join("; ") : result.error || "The marketplace did not confirm this action.";
}

/** List and Update run this many items at once; the server takes turns on each marketplace. */
export const ITEMS_AT_ONCE = 3;
const SIDE_BY_SIDE = new Set<BulkMarketplacePerform["action"]>(["list", "update"]);

/**
 * Each item once, a few at a time for List and Update, otherwise one at a
 * time. A failed item is never retried here, and a lost reply is reported as
 * unconfirmed so the seller checks before acting again.
 */
export async function runMarketplaceTasks(
  tasks: readonly MarketplaceTask[],
  perform: (body: BulkMarketplacePerform) => Promise<BulkMarketplaceResult>,
  stopped: () => boolean,
  progress: (tasks: MarketplaceTask[], activeIds: ReadonlySet<string>) => void,
): Promise<MarketplaceTask[]> {
  let result = tasks.map((task) => ({ ...task }));
  const queue = tasks.filter((task) => task.state === "pending");
  const active = new Set<string>();
  const slots = queue.every((task) => SIDE_BY_SIDE.has(task.request.action)) ? ITEMS_AT_ONCE : 1;

  async function worker() {
    for (let task = queue.shift(); task && !stopped(); task = queue.shift()) {
      active.add(task.id);
      progress(result, new Set(active));
      let state: MarketplaceTask["state"];
      let error: string | undefined;
      try {
        const reply = await perform(task.request);
        state = reply.ok ? "done" : "failed";
        const outcomes = marketplaceOutcomes(reply, task.request.marketplaces);
        error = reply.ok ? undefined : failureText(reply, outcomes);
        result = result.map((current) => (current.id === task.id ? { ...current, outcomes } : current));
      } catch (failure) {
        const message = failure instanceof Error ? failure.message : "";
        // A refusal from Anteroom (changed item, busy slot) means nothing was sent.
        state = message && !/fetch|network|load failed/i.test(message) ? "failed" : "unconfirmed";
        error = state === "failed" ? message : "Anteroom did not answer. Review again to see what each marketplace has now.";
      }
      const id = task.id;
      active.delete(id);
      result = result.map((current) => (current.id === id ? { ...current, state, error } : current));
      progress(result, new Set(active));
    }
  }

  await Promise.all(Array.from({ length: Math.min(slots, queue.length) }, worker));
  return result;
}

export interface TextPrepResult {
  id: string;
  ok: boolean;
  /** Fields saved with new text on this item. */
  changed: number;
  /** Fields the AI left out, which keep their text. */
  skipped: number;
  error?: string;
}

/**
 * Prepare each item's marketplace text before review, a few items at a time.
 * Each item's text is saved as a local edit; nothing is sent. A failed item
 * keeps its text as it was and is reported, and the others go on.
 */
export async function prepareMarketplaceText(
  ids: readonly string[],
  marketplaces: RuleMarketplace[],
  mode: TextMode,
  prepare: (id: string, body: { marketplaces: RuleMarketplace[]; mode: TextMode }) => Promise<MarketplaceTextResult>,
  progress: (done: number) => void = () => {},
): Promise<TextPrepResult[]> {
  if (mode === "keep" || !ids.length) return ids.map((id) => ({ id, ok: true, changed: 0, skipped: 0 }));
  const queue = [...ids];
  const results = new Map<string, TextPrepResult>();
  async function worker() {
    for (let id = queue.shift(); id; id = queue.shift()) {
      try {
        const reply = await prepare(id, { marketplaces, mode });
        results.set(id, { id, ok: true, changed: reply.changes.length, skipped: reply.skipped.length });
      } catch (failure) {
        results.set(id, { id, ok: false, changed: 0, skipped: 0, error: failure instanceof Error ? failure.message : "Could not prepare the text." });
      }
      progress(results.size);
    }
  }
  await Promise.all(Array.from({ length: Math.min(ITEMS_AT_ONCE, queue.length) }, worker));
  return ids.map((id) => results.get(id)!);
}
