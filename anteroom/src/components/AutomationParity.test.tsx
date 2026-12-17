import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { AutoRelistSection } from "./AutoRelistSection";
import { ScheduledDraftsSection } from "./ScheduledDraftsSection";
import { SaleDetectionTracker } from "./settings/SaleDetectionTracker";

const { useQuery, useMutation } = vi.hoisted(() => ({ useQuery: vi.fn(), useMutation: vi.fn() }));
vi.mock("@tanstack/react-query", () => ({
  useQuery,
  useMutation,
  useQueryClient: () => ({ invalidateQueries: vi.fn(), setQueryData: vi.fn() }),
}));

beforeEach(() => {
  useMutation.mockReturnValue({ mutate: vi.fn(), isPending: false, error: null });
});

describe("Wave 2 Track C automation and sale-sync UI components", () => {
  it("renders ScheduledDraftsSection with scheduled drafts, failure alerts, and audit history", () => {
    useQuery.mockImplementation(({ queryKey }: { queryKey: string[] }) => {
      if (queryKey[0] === "scheduled-drafts") {
        return {
          isLoading: false,
          data: [
            {
              conversation_id: "conv-1",
              title: "Patagonia Fleece",
              ready_to_list: true,
              scheduled_publish_at: "2026-12-01T16:00:00Z",
              scheduled_marketplaces: ["poshmark", "ebay"],
              scheduled_revision_id: "rev-1",
              scheduled_confirmed_at: "2026-11-22T15:00:00Z",
              scheduled_status: "scheduled",
              scheduled_error: null,
              scheduled_mode: "cadence",
              scheduled_queue_position: 1,
            },
            {
              conversation_id: "conv-2",
              title: "Nike Running Shoes",
              ready_to_list: true,
              scheduled_publish_at: null,
              scheduled_marketplaces: ["mercari"],
              scheduled_revision_id: "rev-2",
              scheduled_confirmed_at: null,
              scheduled_status: "failed",
              scheduled_error: "Mercari session expired.",
              scheduled_mode: null,
              scheduled_queue_position: null,
            },
          ],
        };
      }
      if (queryKey[0] === "scheduled-draft-cadence") {
        return {
          isLoading: false,
          data: {
            configured: true,
            daily_limit: 5,
            window_start: "09:00",
            window_end: "17:00",
            weekdays: [0, 1, 2, 3, 4, 5, 6],
            timezone: "America/Chicago",
            start_next_day: true,
            next_slots: ["2026-12-01T15:00:00Z"],
            cadence_count: 1,
          },
        };
      }
      if (queryKey[0] === "scheduled-draft-logs") {
        return {
          isLoading: false,
          data: [
            {
              id: "log-1",
              conversation_id: "conv-2",
              title: "Nike Running Shoes",
              revision_id: "rev-2",
              marketplaces: ["mercari"],
              scheduled_for: "2026-11-22T14:00:00Z",
              status: "failed",
              results: null,
              error: "Mercari session expired.",
              created_at: "2026-11-22T14:00:05Z",
              finished_at: "2026-11-22T14:00:05Z",
            },
          ],
        };
      }
      return { isLoading: false, data: [] };
    });

    const html = renderToStaticMarkup(<ScheduledDraftsSection onOpenListing={() => undefined} />);
    expect(html).toContain("Scheduled draft publishing");
    expect(html).toContain("Publishing cadence");
    expect(html).toContain("5/day · 9:00 AM–5:00 PM · Every day · Starts next day");
    expect(html).toContain("Cadence · Scheduled for");
    expect(html).toContain("Patagonia Fleece");
    expect(html).toContain("Nike Running Shoes");
    expect(html).toContain("Mercari session expired.");
    expect(html).toContain("1 scheduled draft failed to publish");
    expect(html).toContain("Scheduled publish history (1)");
  });

  it("shows refresh progress, review reasons and one extra action only at the cycle limit", () => {
    useQuery.mockImplementation(({ queryKey }) => ({
      data: queryKey[0] === "auto-relist-refreshes" ? [
        { id: "1", title: "Leather boots", marketplace: "ebay", status: "review_needed", reason: "cycle_cap_reached", cycles: 2 },
        { id: "2", title: "Cotton shirt", marketplace: "depop", status: "review_needed", cycles: 0, reason: "locked_copy" },
      ] : [],
    }));
    const html = renderToStaticMarkup(<AutoRelistSection />);
    expect(html).toContain("Leather boots");
    expect(html).toContain("2 cycles");
    expect(html).toContain("General text is locked");
    expect(html.match(/Run one more refresh/g)).toHaveLength(1);
    expect(html.match(/Keep relisting at floor/g)).toHaveLength(1);
    expect(html).not.toContain("cycle_cap_reached");
    expect(html).toContain('aria-label="Listing refreshes"');
  });

  it("renders AutoRelistSection with per-marketplace controls OFF by default and eBay renewal timing", () => {
    useQuery.mockImplementation(({ queryKey }: { queryKey: string[] }) => {
      if (queryKey[0] === "auto-relist-rules") {
        return {
          isLoading: false,
          data: [
            {
              marketplace: "poshmark",
              enabled: false,
              min_age_days: 30,
              ebay_recreate_before_gtc_minutes: null,
              daily_cap: 25,
              price_adjust_mode: null,
              price_adjust_value: null,
              price_floor: null,
              filters: {},
              relisted_today: 0,
              remaining_today: 25,
              last_run_at: null,
              paused_reason: null,
            },
            {
              marketplace: "ebay",
              enabled: false,
              min_age_days: 30,
              ebay_recreate_before_gtc_minutes: 30,
              daily_cap: 50,
              price_adjust_mode: "percent",
              price_adjust_value: 10,
              price_floor: 20,
              filters: {},
              relisted_today: 2,
              remaining_today: 48,
              last_run_at: null,
              paused_reason: null,
            },
          ],
        };
      }
      return { isLoading: false, data: [] };
    });

    const html = renderToStaticMarkup(<AutoRelistSection />);
    expect(html).toContain("Auto-relist and eBay auto-recreate");
    expect(html).toContain("Relist cadence");
    expect(html).toContain("Listings at least 30 days old");
    expect(html).toContain("Recreates about 30 min before eBay renews the listing");
    expect(html).toContain("Drop 10% (floor $20)");
    expect(html).toContain("2 of 50 relisted today");
  });

  it("renders AutoRelistSection relist cadence summary and scheduled relist queue", () => {
    useQuery.mockImplementation(({ queryKey }: { queryKey: string[] }) => {
      if (queryKey[0] === "auto-relist-rules") {
        return {
          isLoading: false,
          data: [
            {
              marketplace: "poshmark",
              enabled: true,
              min_age_days: 30,
              ebay_recreate_before_gtc_minutes: null,
              daily_cap: 10,
              price_adjust_mode: "amount",
              price_adjust_value: 5,
              price_floor: 20,
              filters: {},
              relisted_today: 1,
              remaining_today: 9,
              scheduled_count: 2,
              next_scheduled_at: "2026-12-08T15:00:00Z",
              last_run_at: null,
              paused_reason: null,
            },
          ],
        };
      }
      if (queryKey[0] === "auto-relist-cadence") {
        return {
          isLoading: false,
          data: {
            configured: true,
            enabled: true,
            window_start: "09:00",
            window_end: "17:00",
            weekdays: [0, 1, 2, 3, 4],
            timezone: "America/Chicago",
            start_next_day: false,
            next_slots: ["2026-12-08T15:00:00Z"],
            scheduled_count: 2,
            next_scheduled_at: "2026-12-08T15:00:00Z",
          },
        };
      }
      if (queryKey[0] === "auto-relist-scheduled") {
        return {
          isLoading: false,
          data: [
            {
              id: "sched-1",
              conversation_id: "conv-1",
              title: "Vintage Levi's Jacket",
              marketplace: "poshmark",
              listing_id: "posh-1",
              scheduled_for: "2026-12-08T15:00:00Z",
              queue_position: 1,
              price: 55,
              proposed_price: 50,
            },
          ],
        };
      }
      return { isLoading: false, data: [] };
    });

    const html = renderToStaticMarkup(<AutoRelistSection onOpenListing={() => undefined} />);
    expect(html).toContain("Relist cadence");
    expect(html).toContain("9:00 AM–5:00 PM · Mon–Fri · Includes today");
    expect(html).toContain("2 scheduled");
    expect(html).toContain("Scheduled relists (1)");
    expect(html).toContain('aria-label="Scheduled relists"');
    expect(html).toContain("Vintage Levi&#x27;s Jacket");
    expect(html).toContain("Cadence · Scheduled for");
    expect(html).toContain("$55 → $50");
    expect(html).toContain("Open listing");
    expect(html).toContain(">Skip<");
  });

  it("shows an error and disables cadence toggle when relist cadence fails to load", () => {
    useQuery.mockImplementation(({ queryKey }: { queryKey: string[] }) => {
      if (queryKey[0] === "auto-relist-cadence") {
        return { isPending: false, isError: true, isFetching: false, refetch: vi.fn(), data: undefined };
      }
      return { isPending: false, isError: false, data: [] };
    });

    const html = renderToStaticMarkup(<AutoRelistSection />);
    expect(html).toContain("Could not load Relist cadence settings.");
    expect(html).toMatch(/aria-label="Spread auto-relists across cadence"[^>]*data-disabled/);
  });

  it("labels a paused rule's saved preference separately from active relisting", () => {
    useQuery.mockImplementation(({ queryKey }: { queryKey: string[] }) => ({
      data: queryKey[0] === "auto-relist-rules" ? [{
        marketplace: "mercari", enabled: true, filters: {}, min_age_days: 30,
        daily_cap: 25, relisted_today: 0, paused_reason: "Mercari can refuse the replacement listing.",
      }] : [],
    }));

    const html = renderToStaticMarkup(<AutoRelistSection />);
    expect(html).toContain(">Paused<");
    expect(html).toContain("Mercari can refuse the replacement listing.");
    expect(html).toContain("Resume Mercari Auto-Relist when available");
    expect(html).not.toContain("Enable auto-relist for Mercari");
  });

  it("renders SaleDetectionTracker with 60-day summary, SKU, error details, and one-click Retry", () => {
    useQuery.mockImplementation(() => ({
      isLoading: false,
      isFetching: false,
      refetch: vi.fn(),
      data: {
        windowDays: 60,
        autodelist: true,
        autoAdjustQuantity: true,
        summary: { totalSales: 1, succeeded: 1, failed: 1, pending: 0, skipped: 0 },
        entries: [
          {
            saleId: "sale-1",
            conversationId: "conv-1",
            title: "3-Pack Wool Socks",
            sku: "SKU-WOOL-3",
            soldOn: "ebay",
            orderId: "ord-123",
            orderStatus: "paid",
            source: "poll",
            quantity: 1,
            stockStatus: "remaining",
            remainingQuantity: 2,
            soldAt: "2026-11-22T12:00:00Z",
            receivedAt: "2026-11-22T12:00:05Z",
            outcomes: [
              {
                eventId: "ev-1",
                marketplace: "poshmark",
                action: "adjust_quantity",
                status: "succeeded",
                attempts: 1,
                error: null,
                listingId: "posh-1",
                newListingId: null,
                previousQuantity: 3,
                newQuantity: 2,
                nextRetryAt: null,
                updatedAt: "2026-11-22T12:00:10Z",
                retryable: false,
              },
              {
                eventId: "ev-2",
                marketplace: "depop",
                action: "adjust_quantity",
                status: "failed",
                attempts: 1,
                error: "Depop extension offline",
                listingId: "depop-1",
                newListingId: null,
                previousQuantity: 3,
                newQuantity: 2,
                nextRetryAt: "2026-11-22T12:05:10Z",
                updatedAt: "2026-11-22T12:00:10Z",
                retryable: true,
              },
            ],
          },
        ],
      },
    }));

    const html = renderToStaticMarkup(<SaleDetectionTracker />);
    expect(html).toContain("60-day sale detection tracker");
    expect(html).toContain("SKU SKU-WOOL-3");
    expect(html).toContain("3-Pack Wool Socks");
    expect(html).toContain("Depop extension offline");
    expect(html).toContain(">Retry<");
    expect(html).toContain("Qty 3 → 2");
  });
});
