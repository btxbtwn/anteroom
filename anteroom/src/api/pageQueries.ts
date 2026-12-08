import type { QueryClient, QueryKey } from "@tanstack/react-query";
import { api } from "./client";
import { browserTimeZone } from "./home";
import { MAX_BACKGROUND_CONCURRENT, runInBackgroundContext } from "./requestScheduler";
import type { AnalyticsRange } from "./types";

/**
 * The first reads of each sidebar page. Pages read through these definitions
 * and `prefetchPageReads` warms them after the app opens, so opening a page
 * shows its data at once and refreshes it in the background.
 *
 * Warmed reads are kept for half an hour without a screen watching them;
 * the default five minutes would drop them before the seller gets there.
 *
 * These are plain objects rather than `queryOptions(...)`, so component tests
 * that replace React Query with a mock can still import them.
 */
const KEEP_MS = 30 * 60_000;
const FRESH_PREFETCH_MS = 30_000;

/** Local calendar date YYYY-MM-DD for ``now``. */
export function localDay(now: number | Date = Date.now()): string {
  const date = now instanceof Date ? now : new Date(now);
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

/** Shift a YYYY-MM-DD calendar date by ``deltaDays`` without DST drift. */
export function shiftIsoDay(isoDay: string, deltaDays: number): string {
  const [year, month, day] = isoDay.split("-").map(Number);
  return new Date(Date.UTC(year!, month! - 1, day! + deltaDays)).toISOString().slice(0, 10);
}

/** The last 30 local calendar days, as Sales records and Analytics open on. */
export function localLastThirtyDays(now = Date.now()) {
  const end = localDay(now);
  return { start: shiftIsoDay(end, -29), end };
}

export function homeQuery(timezone = browserTimeZone()) {
  return {
    queryKey: ["home", timezone] as const,
    queryFn: () => api.home.summary(timezone),
    gcTime: KEEP_MS,
  };
}

export const automationsQuery = { queryKey: ["automations"] as const, queryFn: () => api.automations.list(), gcTime: KEEP_MS };
export const automationApprovalsQuery = { queryKey: ["automation-approvals"] as const, queryFn: () => api.automations.approvals(), gcTime: KEEP_MS };
export const automationGapsQuery = { queryKey: ["automation-gaps"] as const, queryFn: () => api.errors.list(), gcTime: KEEP_MS };
export const scheduledDraftsQuery = { queryKey: ["scheduled-drafts"] as const, queryFn: () => api.automations.scheduledDrafts(), gcTime: KEEP_MS };
export function scheduledDraftCadenceQuery(timezone = browserTimeZone()) {
  return {
    queryKey: ["scheduled-draft-cadence", timezone] as const,
    queryFn: () => api.automations.scheduledDraftCadence(timezone),
    gcTime: KEEP_MS,
  };
}
export const autoRelistRulesQuery = { queryKey: ["auto-relist-rules"] as const, queryFn: () => api.automations.autoRelistRules(), gcTime: KEEP_MS };
export function autoRelistCadenceQuery(timezone = browserTimeZone()) {
  return {
    queryKey: ["auto-relist-cadence", timezone] as const,
    queryFn: () => api.automations.autoRelistCadence(timezone),
    gcTime: KEEP_MS,
  };
}
export const autoRelistScheduledQuery = {
  queryKey: ["auto-relist-scheduled"] as const,
  queryFn: () => api.automations.autoRelistScheduled(),
  gcTime: KEEP_MS,
};
export const ebayOffersQuery = { queryKey: ["ebay-offers"] as const, queryFn: api.ebayOffers.status, gcTime: KEEP_MS };
export const promotionAutomationsQuery = { queryKey: ["promotion-automations"] as const, queryFn: api.promotionAutomations.list, gcTime: KEEP_MS };

export const directConnectionsQuery = { queryKey: ["direct-connections"] as const, queryFn: api.directConnections.status, gcTime: KEEP_MS };


export type SalesLedgerFilters = { start: string; end: string; q: string; attention: string; sort: string; marketplace?: string; timezone?: string };

export function salesLedgerQuery(filters: SalesLedgerFilters, page: number) {
  const scoped = { ...filters, timezone: filters.timezone ?? browserTimeZone() };
  return {
    queryKey: ["sales-ledger", scoped, page] as const,
    queryFn: () => api.salesLedger.list(scoped, page),
    retry: false, gcTime: KEEP_MS,
  };
}

export function salesOverviewQuery(start: string | null, end: string, marketplace: string, timezone = browserTimeZone()) {
  return {
    queryKey: ["analytics", "overview", start, end, marketplace, timezone] as const,
    queryFn: () => api.analytics.overview({ start, end, ...(marketplace !== "all" ? { marketplace } : {}), timezone }),
    gcTime: KEEP_MS,
  };
}

export function inventoryAnalyticsQuery(
  range: AnalyticsRange = "12m",
  custom?: { start: string; end: string },
  timezone = browserTimeZone(),
) {
  const isCustom = range === "custom";
  return {
    queryKey: ["analytics", range, isCustom ? (custom?.start ?? null) : null, isCustom ? (custom?.end ?? null) : null, timezone] as const,
    queryFn: () => api.analytics.get(range, isCustom && custom ? custom : undefined, timezone),
    gcTime: KEEP_MS,
  };
}

export const settingsUiQuery = { queryKey: ["settings-ui"] as const, queryFn: api.settings.ui, gcTime: KEEP_MS };

type Runtime = { views: ReadonlySet<string>; features: ReadonlySet<string> };

function isRecentlyWarm(client: QueryClient, queryKey: QueryKey, now: number): boolean {
  const state = client.getQueryState(queryKey);
  return Boolean(state && state.status === "success" && !state.isInvalidated && now - state.dataUpdatedAt < FRESH_PREFETCH_MS);
}

/**
 * Reads, never writes, for the pages this app shows. Runs on the background
 * lane with bounded concurrency so startup warm-ups never crowd out clicks or
 * exhaust the hosted DB pool.
 */
export async function prefetchPageReads(client: QueryClient, runtime: Runtime, now = Date.now()) {
  const localSales = localLastThirtyDays(now);
  const timezone = browserTimeZone();
  const prefetch = <T,>(query: { queryKey: QueryKey; queryFn: () => Promise<T>; gcTime?: number; retry?: boolean; staleTime?: number }) => {
    if (isRecentlyWarm(client, query.queryKey, now)) return Promise.resolve();
    return runInBackgroundContext(() => client.prefetchQuery(query));
  };
  const tasks: (() => Promise<unknown>)[] = [() => prefetch(settingsUiQuery)];
  if (runtime.views.has("home")) {
    tasks.push(() => prefetch(homeQuery(timezone)));
  }
  if (runtime.views.has("analytics")) {
    tasks.push(() => prefetch(salesLedgerQuery({ start: localSales.start, end: localSales.end, q: "", attention: "all", sort: "newest", timezone }, 1)));
    tasks.push(() => prefetch(salesOverviewQuery(localSales.start, localSales.end, "all", timezone)));
    tasks.push(() => prefetch(inventoryAnalyticsQuery("12m", undefined, timezone)));
  }
  if (runtime.views.has("automations")) {
    tasks.push(
      () => prefetch(automationsQuery),
      () => prefetch(automationApprovalsQuery),
      () => prefetch(automationGapsQuery),
      () => prefetch(scheduledDraftsQuery),
      () => prefetch(scheduledDraftCadenceQuery()),
      () => prefetch(autoRelistRulesQuery),
      () => prefetch(autoRelistCadenceQuery()),
      () => prefetch(autoRelistScheduledQuery),
    );
    if (runtime.features.has("ebay_offers")) tasks.push(() => prefetch(ebayOffersQuery));
    if (runtime.features.has("marketplace_sessions")) tasks.push(() => prefetch(promotionAutomationsQuery));
  }
  // Settings → Connections opens on the marketplace accounts and their Import buttons.
  if (runtime.views.has("settings")) tasks.push(() => prefetch(directConnectionsQuery));
  let cursor = 0;
  const worker = async () => {
    while (cursor < tasks.length) {
      const task = tasks[cursor++]!;
      await task().catch(() => {});
    }
  };
  await Promise.all(Array.from({ length: Math.min(MAX_BACKGROUND_CONCURRENT, tasks.length) }, worker));
}
