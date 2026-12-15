import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import type { InventoryAnalytics } from "../api/types";
import { AnalyticsPage, InventoryAnalyticsView } from "./AnalyticsPage";

const { useQuery, useMutation } = vi.hoisted(() => ({ useQuery: vi.fn(), useMutation: vi.fn() }));
vi.mock("@tanstack/react-query", () => ({
  useQuery,
  keepPreviousData: vi.fn(),
  useMutation,
  useQueryClient: () => ({ setQueryData: vi.fn(), invalidateQueries: vi.fn() }),
}));

const sales = {
  count: 2, revenue: 80, revenue_known: 2, profit: 50,
  profit_known: 2, fees_known: 2, average_price: 40, median_days: 10, days_known: 2, margin: 62.5,
};
const data: InventoryAnalytics = {
  range: "30d", undated_sales: 1, periods_truncated: false,
  incomplete_sales: [], missing_counts: [],
  inventory: { active: 1, draft: 0, sold: 2, failed: 0, working: 0, asking_value: 60, cost_value: 8, cost_known: 1, stale_count: 1, stale_value: 60, undated_count: 0 },
  sell_through_rate: 66.7,
  sales,
  previous: {
    start: "2026-08-01T00:00:00Z", end: "2026-08-31T00:00:00Z",
    sales: { ...sales, revenue: 40, profit: 25, count: 1, revenue_known: 1, profit_known: 1, fees_known: 1 },
  },
  periods: [{ ...sales, label: "Sep" }], marketplaces: [], categories: [], brands: [{ ...sales, id: "nike", label: "Nike" }],
  labels: [{ ...sales, id: "a19", label: "A19", color: "teal" }, { ...sales, id: "closet", label: "closet", count: 1, color: null }],
  price_tiers: [
    { ...sales, id: "budget", label: "Under $20", count: 0, revenue: 0, profit: null, median_days: null },
    { ...sales, id: "standard", label: "$20–$34", count: 1, revenue: 24, profit: 12 },
    { ...sales, id: "premium", label: "$35–$59", count: 1, revenue: 56, profit: 38 },
    { ...sales, id: "high", label: "$60 and up", count: 0, revenue: 0, profit: null, median_days: null },
  ],
  oldest: [{ conversation_id: "old-stock", title: "Older jacket", price: 60, days_listed: 110 }],
  recent: [{
    conversation_id: "sold-tee", title: "Band tee", price: 24, marketplace: "depop",
    sold_at: "2026-09-12T18:00:00Z", days_listed: 12, event: "Depop fall sale", profit: 12,
  }],
  stale: [
    {
      conversation_id: "old-stock", title: "Older jacket", days_listed: 110, price: 60,
      cost: 8, lowest_price: 10, discount_percent: 40, sale_price: 36,
    },
    {
      conversation_id: "thin-margin", title: "Pricey boots", days_listed: 75, price: 30,
      cost: 20, lowest_price: 25, discount_percent: null, sale_price: null,
    },
  ],
  aging: [{
    label: "Over 3 months", count: 1, asking_value: 60,
    listings: [{ conversation_id: "old-stock", title: "Older jacket", price: 60, days_listed: 110 }],
  }],
  ads: { spend: 0, profit: 50, profit_after_ads: 50, marketplaces: [] },
};

function render(payload: InventoryAnalytics) {
  useMutation.mockReturnValue({ mutate: vi.fn(), isPending: false });
  useQuery.mockImplementation(() => ({ data: payload, isLoading: false, isError: false, isFetching: false }));
  return renderToStaticMarkup(<InventoryAnalyticsView onOpenListing={vi.fn()} />);
}

describe("InventoryAnalyticsView", () => {
  it.each(["current", "previous"])("hides cached %s profit figures after a refresh error", (failed) => {
    const reports = [{ currency: "USD", incomplete_sales: 0, lines: [{ label: "Net Profit", amount_cents: 12345 }] }];
    const previousReports = [{ ...reports[0], lines: [{ label: "Net Profit", amount_cents: 10000 }] }];
    useMutation.mockReturnValue({ mutate: vi.fn(), isPending: false });
    useQuery.mockImplementation(({ queryKey }) => {
      if (queryKey[0] !== "profit-and-loss") return {
        data: { ...data, window_start: "2026-09-01T00:00:00Z", window_end: "2026-09-30T00:00:00Z" },
      };
      const previous = queryKey[1].includes("start=2026-08-01");
      return { data: previous ? previousReports : reports, isError: failed === (previous ? "previous" : "current") };
    });
    const html = renderToStaticMarkup(<InventoryAnalyticsView onOpenListing={vi.fn()} mode="accrual" setMode={vi.fn()} />);
    expect(html).not.toContain("Up USD 23.45");
    if (failed === "current") {
      expect(html).toContain("Could not load profit and loss.");
      expect(html).not.toContain("USD 123.45");
    } else {
      expect(html).toContain("USD 123.45");
    }
  });

  it("includes the last date of a previous window ending just after midnight", () => {
    const html = render({ ...data, previous: data.previous && {
      ...data.previous, end: "2026-08-31T00:00:00.000001+00:00",
    } });
    expect(html).toContain("Compared with Aug 1 – Aug 31, 2026.");
  });

  it("compares units listed and sell-through with the preceding period", () => {
    const html = render({
      ...data, units_listed: 4,
      previous: data.previous && { ...data.previous, units_listed: 2, sell_through_rate: 50 },
    });
    expect(html).toContain("Units listed");
    expect(html).toContain("Up 2 (100%)");
    expect(html).toContain("Up 16.7 pp");
  });

  it("shows current inventory without an obsolete sync timestamp", () => {
    const html = render(data);
    expect(html).toContain("Current inventory:");
    expect(html).not.toContain("Vendoo");
    expect(html).not.toContain("Last updated on");
  });

  it("leaves missing sales details to Sales records", () => {
    const html = render({ ...data, incomplete_sales: [
      { id: "s1", conversation_id: "undated", title: "Undated jacket", missing: ["sale date", "sale price", "fees"] },
    ] });
    expect(html).not.toContain("need sales data");
    expect(html).not.toContain('aria-label="Missing sales data"');
    expect(html).not.toContain("Undated jacket");
  });

  it("shows the weekly view and explains the sell-through percentage", () => {
    const html = render({ ...data, range: "7d" });
    expect(html).toContain("Last 7 days");
    expect(html).toContain('aria-label="Sales period"');
    expect(html).toContain(">Sell-through<");
    expect(html).toContain("66.7%");
    expect(html).toContain("Sold ÷ (sold + still listed)");
    for (const label of ["Revenue", "Profit", "Items sold", "Median days to sell"]) expect(html).toContain(`>${label}<`);
    expect(html).not.toContain("Sell-through rate");
    expect(html).not.toContain("Median time to sell");
    expect(render({ ...data, sell_through_rate: null })).not.toContain("null%");
  });
  it("renders period comparisons, coverage, and expandable active listings", () => {
    const html = render(data);
    expect(html).toContain("Last 30 days");
    expect(html).toContain("Up $40.00 (100%)");
    expect(html).toContain("Compared with Aug 1 – Aug 30, 2026.");
    expect(html).toContain("$80.00");
    expect(html).not.toContain("sales with recorded prices");
    expect(html).toContain("1 sale has no date and only counts in All time.");
    expect(html).toContain("<details");
    expect(html).toContain("<summary");
    expect(html).toContain("Older jacket");
    expect(html).toContain("110 days");
  });

  it("withholds comparisons when prices or costs are missing", () => {
    const html = render({ ...data, sales: { ...sales, revenue_known: 1, profit_known: 1, fees_known: 0 } });
    expect(html.match(/>No comparison</g)).toHaveLength(2);
    expect(html).toContain("Partial: cost missing on 1 sale, fees missing on 1 sale");
    expect(html).toContain("Partial: price missing on 1 sale");
    expect(html).not.toContain("Up $40");
    expect(html).not.toContain("undefined");
  });

  it("shows margins, chart choices, ranking controls, inventory cost, and oldest listings", () => {
    const html = render(data);
    expect(html).toContain("Profit margin");
    expect(html).toContain("62.5%");
    expect(html).toContain('aria-label="Chart metric"');
    expect(html).toContain('aria-label="Rank breakdowns by"');
    expect(html).toContain("Recorded inventory cost");
    expect(html).toContain("Listed 90+ days");
    expect(html).toContain("Review your oldest listings");
    expect(html).toContain("110 days listed");
    expect(html).toContain("$12.00 profit");
    expect(html).toContain("Depop fall sale");
    expect(html).not.toContain("Sale calendar");
    expect(html).not.toContain("Add ad spend");
  });

  it("ranks sales by label with the seller's label colors", () => {
    const html = render(data);
    expect(html).toContain('aria-label="Rank breakdowns by"');
    expect(html).toContain("A19");
    expect(html).toContain("bg-teal-500");
    expect(html).toContain("closet");
    expect(render({ ...data, labels: [] })).toContain("No labels recorded on sales in this period.");
  });

  it("splits the period's sales into price bands", () => {
    const html = render(data);
    expect(html).toContain("Sales by price");
    expect(html).toContain("$35–$59");
    expect(html).toContain("1 sold · 50%");
    expect(html).toContain("$38.00 profit");
    expect(html).toContain("0 sold · 0%");
  });

  it("keeps unknown prices and profits distinct from recorded zero amounts", () => {
    const html = render({ ...data, recent: [
      { ...data.recent[0], price: null, profit: null },
      { ...data.recent[0], conversation_id: "free", price: 0, profit: 0 },
    ] });
    expect(html).toContain("Price unknown");
    expect(html).toContain("Profit unavailable");
    expect(html).toContain("$0.00 profit");
    expect(html).not.toContain("undefined");
  });

  it("does not show previous-period comparisons for all time", () => {
    const html = render({ ...data, range: "all", previous: null });
    expect(html).not.toContain("Compared with");
    expect(html).not.toContain("Up $40");
    expect(html).toContain("no date and isn&#x27;t charted");
  });

  it("shows expense-linked label pools with spent, returned, profit, ROI, live $/item, and warnings", () => {
    const html = render({
      ...data,
      label_pools: [
        {
          id: "inpersonthrifting",
          label: "InPersonThrifting",
          color: "teal",
          currency: "USD",
          currencies: ["USD"],
          mixed_currencies: false,
          expense_count: 2,
          total_spent_cents: 10000,
          spent: 100,
          item_count: 10,
          total_units: 10,
          sold_units: 4,
          pooled_units: 10,
          overridden_units: 0,
          cost_per_item: 10,
          pool_exceeded: false,
          multi_label_item_count: 0,
          returned: 145,
          profit: 45,
          roi: 0.45,
          warnings: ["1 item wears multiple expense-linked labels; each item uses one label deterministically."],
        },
      ],
    });
    expect(html).toContain("Expense-linked labels");
    expect(html).toContain("InPersonThrifting");
    expect(html).toContain("$10.00/item");
    expect(html).toContain("$100.00 spent");
    expect(html).toContain("$145.00 returned");
    expect(html).toContain("$45.00");
    expect(html).toContain("+45% ROI");
    expect(html).toContain("multiple expense-linked labels");
  });

});

describe("AnalyticsPage", () => {
  it("renders the five analytics views without the retired Boxes tab", () => {
    useMutation.mockReturnValue({ mutate: vi.fn(), isPending: false });
    useQuery.mockImplementation(() => ({ data: undefined, isLoading: false, isError: false, isFetching: false }));
    const html = renderToStaticMarkup(<AnalyticsPage onOpenListing={vi.fn()} />);
    expect(html).toContain("Sales records");
    expect(html).toContain("Inventory analytics");
    expect(html).toContain("Expenses");
    expect(html).toContain("Profit &amp; loss");
    expect(html).toContain("Tax");
    expect(html).not.toContain("Boxes");
  });
});
