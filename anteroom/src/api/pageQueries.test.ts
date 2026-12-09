import { QueryClient } from "@tanstack/react-query";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { api } = vi.hoisted(() => {
  const read = (name: string) => vi.fn(async () => ({ read: name }));
  return { api: {
    home: { summary: read("home") },
    settings: { ui: read("settings-ui") },
    salesLedger: { list: read("sales-ledger") },
    analytics: { overview: read("overview"), get: read("analytics") },
    automations: {
      list: read("automations"),
      approvals: read("approvals"),
      scheduledDrafts: read("scheduled-drafts"),
      scheduledDraftCadence: read("scheduled-draft-cadence"),
      autoRelistRules: read("auto-relist-rules"),
      autoRelistCadence: read("auto-relist-cadence"),
      autoRelistScheduled: read("auto-relist-scheduled"),
    },
    errors: { list: read("gaps") },
    ebayOffers: { status: read("ebay-offers") },
    promotionAutomations: { list: read("promotions") },
    directConnections: { status: vi.fn(async () => ({ accounts: { ebay: { connected: true } } })) },
  } };
});
vi.mock("./client", () => ({ api }));

import {
  automationsQuery, autoRelistCadenceQuery, autoRelistRulesQuery, autoRelistScheduledQuery,
  directConnectionsQuery, homeQuery, inventoryAnalyticsQuery,
  localLastThirtyDays, prefetchPageReads, salesLedgerQuery, salesOverviewQuery,
  scheduledDraftCadenceQuery, scheduledDraftsQuery, settingsUiQuery, shiftIsoDay,
} from "./pageQueries";

const NOW = Date.parse("2026-11-08T14:24:00Z");
const allViews = { views: new Set(["home", "analytics", "automations", "settings"]), features: new Set(["ebay_offers", "marketplace_sessions"]) };

beforeEach(() => vi.clearAllMocks());

describe("page prefetch", () => {
  it("shifts calendar days", () => {
    expect(shiftIsoDay("2026-11-29", -29)).toBe("2026-10-31");
    expect(shiftIsoDay("2026-11-29", 0)).toBe("2026-11-29");
  });

  it("answers each page's first reads before the page opens", async () => {
    const client = new QueryClient();
    await prefetchPageReads(client, allViews, NOW);
    const localSales = localLastThirtyDays(NOW);
    for (const key of [
      settingsUiQuery.queryKey, homeQuery().queryKey, automationsQuery.queryKey,
      scheduledDraftsQuery.queryKey, scheduledDraftCadenceQuery().queryKey, autoRelistRulesQuery.queryKey,
      autoRelistCadenceQuery().queryKey, autoRelistScheduledQuery.queryKey,
      directConnectionsQuery.queryKey,
      salesLedgerQuery({ start: localSales.start, end: localSales.end, q: "", attention: "all", sort: "newest" }, 1).queryKey,
      salesOverviewQuery(localSales.start, localSales.end, "all").queryKey,
      inventoryAnalyticsQuery("12m").queryKey,
      ["ebay-offers"], ["promotion-automations"], ["automation-approvals"], ["automation-gaps"],
    ]) expect(client.getQueryData(key), JSON.stringify(key)).toBeDefined();
  });

  it("skips pages and features this app does not show", async () => {
    const client = new QueryClient();
    await prefetchPageReads(client, { views: new Set(["analytics"]), features: new Set() }, NOW);
    expect(api.salesLedger.list).toHaveBeenCalledTimes(1);
    expect(api.analytics.overview).toHaveBeenCalledTimes(1);
    expect(api.settings.ui).toHaveBeenCalledTimes(1);
    for (const read of [
      api.home.summary, api.automations.list, api.automations.scheduledDrafts, api.automations.scheduledDraftCadence,
      api.automations.autoRelistRules, api.automations.autoRelistCadence, api.automations.autoRelistScheduled,
      api.ebayOffers.status, api.promotionAutomations.list, api.directConnections.status,
    ]) {
      expect(read).not.toHaveBeenCalled();
    }
  });

  it("keeps warmed reads after the default five minutes", async () => {
    vi.useFakeTimers();
    const client = new QueryClient();
    await prefetchPageReads(client, allViews, NOW);
    vi.advanceTimersByTime(10 * 60_000);
    expect(client.getQueryData(automationsQuery.queryKey)).toBeDefined();
    vi.useRealTimers();
  });

  it("caps concurrent prefetch reads to at most two in flight and skips recently warmed queries", async () => {
    let inFlight = 0;
    let peak = 0;
    const track = <T,>(fn: ReturnType<typeof vi.fn>, value: T) => {
      fn.mockImplementation(async () => {
        inFlight += 1;
        peak = Math.max(peak, inFlight);
        await new Promise((resolve) => setTimeout(resolve, 10));
        inFlight -= 1;
        return value;
      });
    };
    track(api.home.summary, { read: "home" });
    track(api.settings.ui, { read: "settings-ui" });
    track(api.salesLedger.list, { read: "sales-ledger" });
    track(api.analytics.overview, { read: "overview" });
    track(api.analytics.get, { read: "analytics" });
    track(api.automations.list, { read: "automations" });
    track(api.automations.approvals, { read: "approvals" });
    track(api.automations.scheduledDrafts, { read: "scheduled-drafts" });
    track(api.automations.scheduledDraftCadence, { read: "scheduled-draft-cadence" });
    track(api.automations.autoRelistRules, { read: "auto-relist-rules" });
    track(api.automations.autoRelistCadence, { read: "auto-relist-cadence" });
    track(api.automations.autoRelistScheduled, { read: "auto-relist-scheduled" });
    track(api.errors.list, { read: "gaps" });
    track(api.ebayOffers.status, { read: "ebay-offers" });
    track(api.promotionAutomations.list, { read: "promotions" });
    track(api.directConnections.status, { accounts: { ebay: { connected: true } } });

    const client = new QueryClient();
    const now = Date.now();
    await prefetchPageReads(client, allViews, now);
    expect(peak).toBeLessThanOrEqual(2);
    expect(api.analytics.overview).toHaveBeenCalledTimes(1);

    // A second immediate pass skips already-warm queries.
    await prefetchPageReads(client, allViews, now + 1000);
    expect(api.analytics.overview).toHaveBeenCalledTimes(1);
  });
});
