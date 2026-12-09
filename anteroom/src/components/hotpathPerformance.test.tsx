import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import type { AnalyticsStaleListing, InventoryAnalytics } from "../api/types";
import { DiscountSuggestions } from "./DiscountSuggestions";
import { InventoryTableFilters, NO_TABLE_FILTERS } from "./InventoryTableFilters";
import { SearchableSelect } from "./ListingFormControls";
import { InventoryAnalyticsView } from "./AnalyticsPage";

const { useQuery, useMutation } = vi.hoisted(() => ({ useQuery: vi.fn(), useMutation: vi.fn() }));
vi.mock("@tanstack/react-query", () => ({
  useQuery,
  keepPreviousData: vi.fn(),
  useMutation,
  useQueryClient: () => ({ setQueryData: vi.fn(), invalidateQueries: vi.fn() }),
}));

describe("hotpath UI performance guards (#2798)", () => {
  it("caps DiscountSuggestions initial DOM rows to 25 while offering Show more / Show all", () => {
    const stale: AnalyticsStaleListing[] = Array.from({ length: 60 }, (_, i) => ({
      conversation_id: `stale-${i}`,
      title: `Stale Item #${i + 1}`,
      days_listed: 120 - i,
      price: 50,
      cost: 10,
      lowest_price: 15,
      discount_percent: 35,
      sale_price: 32.5,
    }));
    const html = renderToStaticMarkup(
      <DiscountSuggestions listings={stale} staleDays={60} onOpenListing={vi.fn()} />,
    );
    expect(html).toContain("Stale Item #1");
    expect(html).toContain("Stale Item #25");
    expect(html).not.toContain("Stale Item #26");
    expect(html).toContain("Showing 25 of 60");
    expect(html).toContain("Show 35 more");
  });

  it("renders all DiscountSuggestions rows with no pagination footer when 25 or fewer", () => {
    const stale: AnalyticsStaleListing[] = Array.from({ length: 5 }, (_, i) => ({
      conversation_id: `small-${i}`,
      title: `Small Stale #${i + 1}`,
      days_listed: 80,
      price: 40,
      cost: 8,
      lowest_price: 12,
      discount_percent: 35,
      sale_price: 26,
    }));
    const html = renderToStaticMarkup(
      <DiscountSuggestions listings={stale} staleDays={60} onOpenListing={vi.fn()} />,
    );
    expect(html).toContain("Small Stale #5");
    expect(html).not.toContain("Showing ");
  });

  it("defers AgeBucketDetails listing DOM rows until a details bucket is opened", () => {
    const sales = {
      count: 1, revenue: 50, revenue_known: 1, profit: 30,
      profit_known: 1, fees_known: 1, average_price: 50, median_days: 10, days_known: 1, margin: 60,
    };
    const payload: InventoryAnalytics = {
      range: "12m", undated_sales: 0, periods_truncated: false,
      incomplete_sales: [], missing_counts: [],
      inventory: { active: 2, draft: 0, sold: 1, failed: 0, working: 0, asking_value: 100, cost_value: 20, cost_known: 2, stale_count: 0, stale_value: 0, undated_count: 0 },
      sell_through_rate: 33.3,
      sales,
      previous: null,
      periods: [{ ...sales, label: "Nov" }],
      marketplaces: [], categories: [], brands: [], labels: [], price_tiers: [],
      oldest: [], recent: [], stale: [],
      aging: [{
        label: "Under 2 weeks",
        count: 2,
        asking_value: 100,
        listings: [
          { conversation_id: "age-1", title: "Lazy Bucket Unique Item Alpha", price: 50, days_listed: 3 },
          { conversation_id: "age-2", title: "Lazy Bucket Unique Item Beta", price: 50, days_listed: 5 },
        ],
      }],
      ads: { spend: 0, profit: 30, profit_after_ads: 30, marketplaces: [] },
    };
    useMutation.mockReturnValue({ mutate: vi.fn(), isPending: false });
    useQuery.mockImplementation(() => ({ data: payload, isLoading: false, isError: false, isFetching: false }));
    const html = renderToStaticMarkup(<InventoryAnalyticsView onOpenListing={vi.fn()} />);
    expect(html).toContain("Under 2 weeks");
    expect(html).toContain("2 listings");
    // Closed <details> should not mount the inner <ul> rows on initial paint.
    expect(html).not.toContain("Lazy Bucket Unique Item Alpha");
  });

  it("handles 28,853 SearchableSelect options without errors and validates membership via Set", () => {
    const bigOptions = Array.from({ length: 28853 }, (_, i) => `Brand Option ${i}`);
    const validHtml = renderToStaticMarkup(
      <SearchableSelect
        id="brand"
        fieldKey="mercari_specifics.brand"
        value="Brand Option 28852"
        options={bigOptions}
        onChange={vi.fn()}
      />,
    );
    expect(validHtml).not.toContain('aria-invalid="true"');
    const invalidHtml = renderToStaticMarkup(
      <SearchableSelect
        id="brand"
        fieldKey="mercari_specifics.brand"
        value="Removed Brand"
        options={bigOptions}
        onChange={vi.fn()}
      />,
    );
    expect(invalidHtml).toContain('aria-invalid="true"');
    expect(invalidHtml).toContain("Removed Brand");
  });

  it("renders InventoryTableFilters trigger without mounting menu body while closed", () => {
    const html = renderToStaticMarkup(
      <InventoryTableFilters
        listings={[]}
        allListings={[]}
        preferredMarketplaces={["ebay", "poshmark"]}
        filters={{ ...NO_TABLE_FILTERS, favorites: true }}
        pricingRulesOn={true}
        warnMissingSku={true}
        onChange={vi.fn()}
      />,
    );
    expect(html).toContain('aria-label="Filters, 1 on"');
    expect(html).not.toContain("Price inconsistency");
  });
});
