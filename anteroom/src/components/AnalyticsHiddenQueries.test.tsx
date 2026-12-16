// @vitest-environment happy-dom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { focusManager, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import type { InventoryAnalytics } from "../api/types";
import type { SalesLedgerPage, SalesOverview } from "../api/salesLedger";
import type { TaxReport } from "../api/taxReport";
import { KeptPage } from "../app/KeptPage";
import { BusinessExpenses } from "./BusinessExpenses";
import { InventoryAnalyticsView } from "./AnalyticsPage";
import { SalesLedger } from "./SalesLedger";
import { TaxReportView } from "./TaxReportView";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const ledger: SalesLedgerPage = {
  rows: [{
    id: "sale-1", marketplace: "ebay", order_id: "order-1", line_id: "1", listing_id: "listing-1",
    quantity: 1, order_status: "delivered", source: "marketplace", alert_state: "none",
    conversation_id: "conv-1", title: "Wool coat", sold_at: "2026-11-28T12:00:00Z",
    received_at: "2026-11-28T12:00:00Z",
    financials: { currency: "USD", item_revenue: "40", shipping_credit: "0", refunds: "0", fees: "8", shipping_cost: "4", item_cost: "10" },
    financials_stale: false, financial_revision: 1, financials_updated_at: "2026-11-28T12:00:00Z",
    order_basis: "a".repeat(64), net_revenue: "28", profit: "18",
  }],
  page: 1,
  has_more: false,
  summary: { lines: 1, unmatched: 0, needs_review: 0, missing_records: 0, missing_counts: [], currencies: [] },
};

const overview: SalesOverview = {
  start: "2026-11-01",
  end: "2026-11-30",
  undated_sales: 0,
  current: { count: 1, revenue: 40, revenue_known: 1, profit: 20, profit_known: 1, fees_known: 1, median_days: 5, days_known: 1, sell_through: 50 },
  previous: null,
  weeks: [{ start: "2026-11-02", count: 1, revenue: 40, revenue_known: 1 }],
  weeks_truncated: false,
  marketplaces: [{ id: "ebay", count: 1, revenue: 40, revenue_known: 1 }],
};

const analytics: InventoryAnalytics = {
  range: "12m",
  undated_sales: 0,
  periods_truncated: false,
  incomplete_sales: [],
  missing_counts: [],
  inventory: { active: 1, draft: 0, sold: 1, failed: 0, working: 0, asking_value: 40, cost_value: 10, cost_known: 1, stale_count: 0, stale_value: 0, undated_count: 0 },
  sell_through_rate: 50,
  units_listed: 1,
  units_sold: 1,
  window_start: "2026-01-01T00:00:00Z",
  window_end: "2026-12-01T00:00:00Z",
  window_end_exclusive: "2026-12-01T00:00:00.000001Z",
  sales: { count: 1, revenue: 40, revenue_known: 1, profit: 20, profit_known: 1, fees_known: 1, average_price: 40, median_days: 5, days_known: 1, margin: 50 },
  previous: null,
  periods: [{ label: "Nov", count: 1, revenue: 40, revenue_known: 1, profit: 20, profit_known: 1, fees_known: 1, average_price: 40, median_days: 5, days_known: 1, margin: 50 }],
  marketplaces: [],
  categories: [],
  brands: [],
  labels: [],
  price_tiers: [],
  aging: [],
  stale: [],
  recent: [],
  oldest: [],
  ads: { spend: 0, profit: 20, profit_after_ads: 20, marketplaces: [] },
};

const taxReport: TaxReport = {
  start: "2026-01-01",
  end: "2026-12-31",
  mode: "accrual",
  currencies: [],
  inventory: { active_listings: 0, cost_known: 0, unsold_cost_cents: 0 },
  warnings: [],
  disclaimer: "Not tax advice.",
};

const uiPrefs = {
  ok: true,
  recent_vendoo_labels: [],
  settled_shelf_expanded: false,
  hidden_vendoo_labels: [],
  theme: "system",
  jev_field_review: false,
  listing_names: "title",
  model_favorites: [],
  stale_listing_days: 90,
  label_colors: {},
} as Awaited<ReturnType<typeof api.settings.ui>>;

let host: HTMLDivElement;
let root: Root;
let client: QueryClient;

beforeEach(() => {
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 5000, gcTime: Infinity }, mutations: { retry: false } },
  });
});
afterEach(async () => {
  await act(async () => root.unmount());
  client.clear();
  host.remove();
  focusManager.setFocused(undefined);
  vi.useRealTimers();
  vi.restoreAllMocks();
});

async function flush() {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0);
    await Promise.resolve();
  });
}

describe("hidden Analytics queries", () => {
  it("pauses Sales records polling and invalidation while hidden and refreshes on return", async () => {
    const list = vi.spyOn(api.salesLedger, "list").mockResolvedValue(ledger);
    const getOverview = vi.spyOn(api.analytics, "overview").mockResolvedValue(overview);
    vi.useFakeTimers();
    await act(async () => {
      root.render(
        <QueryClientProvider client={client}>
          <KeptPage active errorLabel="Analytics"><SalesLedger onOpenListing={() => {}} /></KeptPage>
        </QueryClientProvider>,
      );
      await vi.advanceTimersByTimeAsync(0);
    });
    await flush();
    expect(list).toHaveBeenCalledTimes(1);
    expect(getOverview).toHaveBeenCalledTimes(1);

    await act(async () => {
      root.render(
        <QueryClientProvider client={client}>
          <KeptPage active={false} errorLabel="Analytics"><SalesLedger onOpenListing={() => {}} /></KeptPage>
        </QueryClientProvider>,
      );
    });
    await act(async () => { await vi.advanceTimersByTimeAsync(120_000); });
    expect(list).toHaveBeenCalledTimes(1);
    expect(getOverview).toHaveBeenCalledTimes(1);

    // Invalidation and focus changes from other screens cannot refetch a hidden page.
    await act(async () => {
      await client.invalidateQueries({ queryKey: ["sales-ledger"] });
      await client.invalidateQueries({ queryKey: ["analytics"] });
    });
    focusManager.setFocused(false);
    focusManager.setFocused(true);
    await flush();
    expect(list).toHaveBeenCalledTimes(1);
    expect(getOverview).toHaveBeenCalledTimes(1);

    // Entering the page enables the observers again and refetches stale data.
    await act(async () => {
      root.render(
        <QueryClientProvider client={client}>
          <KeptPage active errorLabel="Analytics"><SalesLedger onOpenListing={() => {}} /></KeptPage>
        </QueryClientProvider>,
      );
      await vi.advanceTimersByTimeAsync(0);
    });
    await flush();
    expect(list).toHaveBeenCalledTimes(2);
    expect(getOverview).toHaveBeenCalledTimes(2);
    await act(async () => { await vi.advanceTimersByTimeAsync(15_000); });
    await flush();
    expect(list).toHaveBeenCalledTimes(3);
    expect(getOverview).toHaveBeenCalledTimes(3);
  });

  it("pauses every Analytics tab query while hidden and refreshes them on return", async () => {
    const listExpenses = vi.spyOn(api.businessExpenses, "list").mockResolvedValue([]);
    const labelCosts = vi.spyOn(api.businessExpenses, "labelCosts").mockResolvedValue({ pools: [], available_labels: [] });
    const ui = vi.spyOn(api.settings, "ui").mockResolvedValue(uiPrefs);
    const plaid = vi.spyOn(api.plaid, "status").mockResolvedValue({ configured: false, max_connections: 2, connections: [] });
    const tax = vi.spyOn(api.businessExpenses, "taxReport").mockResolvedValue(taxReport);
    const inventory = vi.spyOn(api.analytics, "get").mockResolvedValue(analytics);
    const pnl = vi.spyOn(api.businessExpenses, "report").mockResolvedValue([]);
    const etsy = vi.spyOn(api.etsy, "notAllowed").mockResolvedValue({ items: [] });

    function Tabs({ active }: { active: boolean }) {
      return (
        <KeptPage active={active} errorLabel="Analytics">
          <BusinessExpenses report={false} mode="accrual" setMode={() => {}} />
          <TaxReportView />
          <InventoryAnalyticsView onOpenListing={() => {}} mode="accrual" setMode={() => {}} />
        </KeptPage>
      );
    }

    vi.useFakeTimers();
    await act(async () => {
      root.render(<QueryClientProvider client={client}><Tabs active /></QueryClientProvider>);
      await vi.advanceTimersByTimeAsync(0);
    });
    await flush();
    for (const spy of [listExpenses, labelCosts, ui, plaid, tax, inventory, pnl, etsy]) {
      expect(spy).toHaveBeenCalled();
    }

    const initial = {
      listExpenses: listExpenses.mock.calls.length,
      labelCosts: labelCosts.mock.calls.length,
      ui: ui.mock.calls.length,
      plaid: plaid.mock.calls.length,
      tax: tax.mock.calls.length,
      inventory: inventory.mock.calls.length,
      pnl: pnl.mock.calls.length,
      etsy: etsy.mock.calls.length,
    };
    const counts = () => ({
      listExpenses: listExpenses.mock.calls.length,
      labelCosts: labelCosts.mock.calls.length,
      ui: ui.mock.calls.length,
      plaid: plaid.mock.calls.length,
      tax: tax.mock.calls.length,
      inventory: inventory.mock.calls.length,
      pnl: pnl.mock.calls.length,
      etsy: etsy.mock.calls.length,
    });

    await act(async () => {
      root.render(<QueryClientProvider client={client}><Tabs active={false} /></QueryClientProvider>);
    });
    await act(async () => { await vi.advanceTimersByTimeAsync(180_000); });
    expect(counts()).toEqual(initial);

    await act(async () => {
      await client.invalidateQueries();
    });
    focusManager.setFocused(false);
    focusManager.setFocused(true);
    await flush();
    expect(counts()).toEqual(initial);

    await act(async () => {
      root.render(<QueryClientProvider client={client}><Tabs active /></QueryClientProvider>);
      await vi.advanceTimersByTimeAsync(0);
    });
    await flush();
    for (const spy of [listExpenses, labelCosts, ui, plaid, tax, inventory, pnl, etsy]) {
      expect(spy.mock.calls.length).toBeGreaterThan(0);
    }
    const afterReturn = counts();
    for (const key of Object.keys(initial) as (keyof typeof initial)[]) {
      expect(afterReturn[key], key).toBeGreaterThan(initial[key]);
    }

    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
    await flush();
    expect(listExpenses.mock.calls.length).toBeGreaterThan(afterReturn.listExpenses);
    expect(tax.mock.calls.length).toBeGreaterThan(afterReturn.tax);
  });
});
