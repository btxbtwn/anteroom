/**
 * Live updates for the hosted workspace. The API records which part of the
 * seller's data changed in `seller_changes` (topic names and times only);
 * Supabase Realtime broadcasts each change to every signed-in device, and each re-reads the
 * screens that topic covers, so reads stay fresh longer while it is subscribed.
 * Without a live channel, polling carries on.
 */
import type { SupabaseClient } from "@supabase/supabase-js";
import type { QueryClient, QueryKey } from "@tanstack/react-query";
import { INVENTORY_KEY, refreshInventory, refreshMatching } from "../api/inventoryRefresh";
import { listingPriceInputs } from "../api/listingEdits";
import type { PricingRules } from "../api/listingRules";
import { setLiveUpdates } from "../api/polling";
import { setLiveFreshness } from "../api/queryClient";
import type { ListingDocument } from "../api/types";

/**
 * The topics the server writes (`TOPIC_BY_TABLE` in
 * server/anteroom/models/seller_change.py) and the query keys each
 * refreshes. A key ending in "*" matches every key that starts with it.
 */
export const TOPIC_QUERY_KEYS: Record<string, readonly string[]> = {
  // native-editor-form is keyed by nativeFormStructureKey and _native_forms hash,
  // so refreshing "listing" already refetches it when category/contract changes
  // without re-fetching the whole form on every plain field edit.
  listings: [
    "status", "conversations", "conversation", "listing", "messages", "revisions", "revision",
    "published-versions", "marketplace-listings", "marketplace-history", "marketplace-sales", "marketplace-statuses", "native-marketplaces",
    "native-preflight", "listing-videos", "similar-items", "import-reviews", "activity", "analytics", "sales-ledger",
    "profit-and-loss", "home", "scheduled-draft-cadence", "auto-relist-scheduled", "auto-relist-refreshes", "price-drop-preview",
  ],
  photos: ["photos", "conversations", "conversation", "listing", "marketplace-media"],
  jobs: ["status", "jobs", "queue", "fill-log", "activity", "conversations", "marketplace-statuses", "home"],
  settings: [
    "settings-*", "ai-keys", "ai-key-models", "direct-connections", "marketplace-sessions", "marketplace-sales", "listing-templates",
    "ebay-listing-defaults", "ebay-listing-profiles", "etsy-listing-defaults", "etsy-listing-profiles",
    "native-editor-form", "status", "home",
  ],
  assistant: ["assistant"],
  sales: ["marketplace-sales", "marketplace-history", "sales-ledger", "sale-calendar", "sale-detection", "analytics", "conversations",
    "business-expenses", "profit-and-loss", "plaid-status", "boxes", "home"],
  automations: [
    "automations", "automation-approvals", "automation-gaps",
    "ebay-offers", "price-drop-preview", "offer-analytics", "offer-log", "home",
    "conversations", "conversation",
    "scheduled-draft-cadence", "auto-relist-rules", "auto-relist-cadence", "auto-relist-scheduled", "auto-relist-logs",
    "auto-relist-refreshes",
  ],
  promotions: [
    "promotion-automations", "promotions", "promotion-floors", "offer-analytics", "offer-log", "home",
  ],
  inbox: ["buyer-inbox"],
};

export function queryKeyMatchesTopic(topic: string, queryKey: QueryKey): boolean {
  const head = queryKey[0];
  if (typeof head !== "string") return false;
  return (TOPIC_QUERY_KEYS[topic] ?? []).some((key) =>
    key.endsWith("*") ? head.startsWith(key.slice(0, -1)) : head === key);
}

/** Whether some change on the feed re-reads this query. */
export function feedAnnounces(queryKey: QueryKey): boolean {
  return Object.keys(TOPIC_QUERY_KEYS).some((topic) => queryKeyMatchesTopic(topic, queryKey));
}

/**
 * A query keeps the timer its last read chose. When the feed comes up or
 * drops, ask every mounted query for its rate again, so a whole-shop read
 * stops polling at once, or polls again before its data goes stale.
 */
function reschedulePolling(queryClient: QueryClient): void {
  for (const query of queryClient.getQueryCache().getAll()) {
    for (const observer of query.observers) observer.setOptions(observer.options);
  }
}

function setLive(queryClient: QueryClient, live: boolean): void {
  setLiveUpdates(live ? feedAnnounces : null);
  setLiveFreshness(queryClient, live);
  reschedulePolling(queryClient);
}

/**
 * Re-reads every query a set of topics covers; screens not on display only go
 * stale. `except` leaves one query key out, for a caller that refreshes it on
 * its own schedule.
 */
export async function invalidateTopics(queryClient: QueryClient, topics: Iterable<string>, except?: string): Promise<void> {
  const wanted = [...topics];
  if (!wanted.length) return;
  const trackRulePrices = wanted.includes("listings")
    && queryClient.getQueryData<PricingRules>(["settings-pricing-rules"])?.enabled === true;
  const priorPrices = trackRulePrices
    ? new Map(
      queryClient.getQueriesData<ListingDocument>({ queryKey: ["listing"] })
        .filter((entry): entry is [[string, string], ListingDocument] =>
          typeof entry[0][1] === "string" && entry[1] !== undefined)
        .map(([key, doc]) => [key[1], listingPriceInputs(doc.listing)]),
    )
    : null;
  await refreshMatching(queryClient, (queryKey) => queryKey[0] !== except
    && wanted.some((topic) => queryKeyMatchesTopic(topic, queryKey)));
  if (priorPrices?.size) {
    const priceChanged = new Set<string>();
    for (const [id, before] of priorPrices) {
      const after = queryClient.getQueryData<ListingDocument>(["listing", id]);
      if (after && listingPriceInputs(after.listing) !== before) priceChanged.add(id);
    }
    if (priceChanged.size) {
      await refreshMatching(queryClient, (queryKey) =>
        queryKey[0] === "native-editor-form"
        && typeof queryKey[1] === "string"
        && priceChanged.has(queryKey[1]));
    }
  }
}

/** Bursts (a send writes many rows) arrive as one refresh. */
const COALESCE_MS = 300;
const coversInventory = (topic: string) => (TOPIC_QUERY_KEYS[topic] ?? []).includes(INVENTORY_KEY);

type ChannelStatus = "SUBSCRIBED" | "TIMED_OUT" | "CLOSED" | "CHANNEL_ERROR";

/**
 * Follows the signed-in seller's change feed. Returns the cleanup that
 * unsubscribes. Polling relaxes only while the channel is subscribed, and
 * whole-shop reads the feed announces stop polling until it drops.
 */
export function followSellerChanges(
  supabase: Pick<SupabaseClient, "channel" | "removeChannel" | "realtime">,
  userId: string,
  accessToken: string,
  queryClient: QueryClient,
): () => void {
  let stopped = false;
  let pending = new Set<string>();
  let timer: ReturnType<typeof setTimeout> | undefined;
  const flush = () => {
    timer = undefined;
    const topics = pending;
    pending = new Set();
    // The inventory list keeps the schedule it shares with the app's own saves.
    void invalidateTopics(queryClient, topics, INVENTORY_KEY).catch(() => {});
    if ([...topics].some(coversInventory)) refreshInventory(queryClient);
  };
  // A private Broadcast channel: the database sends each topic once its save
  // commits, and only this seller's devices may join (revision 26c67b32452c).
  const channel = supabase.channel(`seller-changes:${userId}`, { config: { private: true } }).on(
    "broadcast",
    { event: "change" },
    (message: { payload?: { topic?: unknown } }) => {
      const topic = message.payload?.topic;
      if (stopped || typeof topic !== "string") return;
      pending.add(topic);
      timer ??= setTimeout(flush, COALESCE_MS);
    },
  );
  // supabase-js keeps the Realtime token current on refresh after this.
  void supabase.realtime.setAuth(accessToken).then(() => {
    if (stopped) return;
    channel.subscribe((status: ChannelStatus) => {
      if (stopped) return;
      const live = status === "SUBSCRIBED";
      setLive(queryClient, live);
      // Changes made before the channel came up, or while it was down, were
      // never announced, and the reads it covers no longer poll for them.
      if (live) void invalidateTopics(queryClient, Object.keys(TOPIC_QUERY_KEYS)).catch(() => {});
    });
  }).catch(() => setLive(queryClient, false));
  return () => {
    stopped = true;
    if (timer) clearTimeout(timer);
    setLive(queryClient, false);
    void supabase.removeChannel(channel);
  };
}
