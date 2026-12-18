// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { HomeSummaryResponse } from "../api/home";

const { api } = vi.hoisted(() => ({
  api: {
    home: {
      summary: vi.fn(),
      upsertGoal: vi.fn(),
      updateGoal: vi.fn(),
      deleteGoal: vi.fn(),
      dismissAttention: vi.fn(),
      resolveAttention: vi.fn(),
      restoreAttention: vi.fn(),
      setAttentionPreferences: vi.fn(),
    },
    conversations: {
      get: vi.fn(),
      photos: vi.fn(),
    },
    listings: {
      get: vi.fn(),
    },
    similarItems: {
      merge: vi.fn(),
    },
  },
}));
vi.mock("../api/client", async () => {
  const actual = await vi.importActual<typeof import("../api/client")>("../api/client");
  return {
    ...actual,
    api: {
      ...actual.api,
      home: api.home,
      conversations: { ...actual.api.conversations, ...api.conversations },
      listings: { ...actual.api.listings, ...api.listings },
      similarItems: { ...actual.api.similarItems, ...api.similarItems },
    },
  };
});

import { HomePage } from "./HomePage";

const sampleHome: HomeSummaryResponse = {
  today: {
    date: "2026-11-22",
    timezone: "UTC",
    units_listed: 4,
    drafts_created: 2,
    units_sold: 3,
    revenue: 245.5,
    profit: 142.25,
    profit_known: 3,
    shares_sent: 18,
    offers_sent: 5,
    automation_actions: 23,
  },
  goals: [
    {
      id: "goal_1",
      period: "monthly",
      metric: "profit",
      label: "Monthly Profit",
      custom_label: null,
      target: 2000,
      current: 1500,
      remaining: 500,
      progress_percent: 75,
      expected_percent: 70,
      pace: "ahead",
      window_start: "2026-11-01",
      window_end: "2026-11-30",
      days_elapsed: 22,
      days_total: 30,
      days_remaining: 8,
      unit: "currency",
      note: null,
    },
    {
      id: "goal_2",
      period: "weekly",
      metric: "listings",
      label: "Weekly Listings",
      custom_label: null,
      target: 20,
      current: 6,
      remaining: 14,
      progress_percent: 30,
      expected_percent: 60,
      pace: "under",
      window_start: "2026-11-16",
      window_end: "2026-11-22",
      days_elapsed: 5,
      days_total: 7,
      days_remaining: 2,
      unit: "count",
      note: null,
    },
  ],
  needs_attention: [
    {
      key: "still_listed:conv_1",
      kind: "still_listed",
      priority: "high",
      title: "Vintage Wool Coat sold on eBay — still live on Poshmark",
      detail: "Delist it on Poshmark to prevent a double sale.",
      action_label: "Open listing",
      target: { view: "listings", conversation_id: "conv_1" },
      occurred_at: "2026-11-22T09:00:00Z",
    },
    {
      key: "expired_session:poshmark",
      kind: "expired_session",
      priority: "high",
      title: "Poshmark session expired",
      detail: "Reconnect your Poshmark session to resume sharing.",
      action_label: "Reconnect",
      target: { view: "settings", settings_section: "connections", target_id: "accounts" },
      occurred_at: "2026-11-22T08:00:00Z",
    },
  ],
  dismissed: [
    {
      key: "unsent_edits:conv_2",
      kind: "unsent_edits",
      priority: "medium",
      title: "Ceramic Pitcher has unsent edits",
      detail: "Review and send local edits to live marketplaces.",
      action_label: "Review edits",
      target: { view: "listings", conversation_id: "conv_2" },
      occurred_at: "2026-11-21T15:00:00Z",
      dismissed_at: "2026-11-22T07:00:00Z",
      expires_at: "2026-11-29T07:00:00Z",
      reappears_in_days: 7,
    },
  ],
  resolved: [
    {
      key: "duplicate:conv_7:conv_8",
      kind: "duplicate_listing",
      priority: "low",
      title: "Possible duplicate: Band Tee",
      detail: "Marked not a duplicate of “Band Tee”.",
      action_label: "Review duplicates",
      target: { view: "settings", settings_section: "listings", target_id: "similar-items" },
      occurred_at: null,
      fingerprint: "fp-dup",
      resolved_at: "2026-11-20T07:00:00Z",
    },
  ],
  counts: {
    active: 2,
    dismissed: 1,
    resolved: 1,
    by_kind: { still_listed: 1, expired_session: 1 },
  },
};

const container = document.createElement("div");
document.body.append(container);
let root = createRoot(container);

beforeEach(() => {
  vi.clearAllMocks();
  api.home.summary.mockResolvedValue(sampleHome);
  api.home.dismissAttention.mockResolvedValue({
    ok: true,
    dismissal: {
      item_key: "still_listed:conv_1",
      dismissed_at: "2026-11-22T12:00:00Z",
      expires_at: "2026-11-29T12:00:00Z",
      reappears_in_days: 7,
    },
  });
  api.home.resolveAttention.mockResolvedValue({
    ok: true,
    resolution: { item_key: "still_listed:conv_1", kind: "still_listed", resolved_at: "2026-11-22T12:00:00Z" },
  });
  api.home.restoreAttention.mockResolvedValue({
    ok: true,
    restored: true,
    item_key: "unsent_edits:conv_2",
  });
});

afterEach(async () => {
  await act(() => root.unmount());
  root = createRoot(container);
});

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

async function settle() {
  for (let i = 0; i < 4; i++) {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }
}

async function renderHome(onNavigateAttention = vi.fn()) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  await act(async () => {
    root.render(
      <QueryClientProvider client={client}>
        <HomePage onNavigateAttention={onNavigateAttention} />
      </QueryClientProvider>,
    );
  });
  await settle();
  return { onNavigateAttention };
}

describe("HomePage", () => {
  it("renders Today summary KPIs, goal progress bars, and Needs Attention items", async () => {
    const { onNavigateAttention } = await renderHome();
    const text = container.textContent ?? "";

    expect(text).toContain("Today");
    expect(text).toContain("Units listed");
    expect(text).toContain("Units sold");
    expect(text).toContain("$245.5");
    expect(text).toContain("$142.25");
    expect(text).toContain("23");

    expect(text).toContain("Monthly Profit");
    expect(text).toContain("$1,500");
    expect(text).toContain("$2,000");
    expect(text).toContain("Ahead of pace");
    expect(text).toContain("75% of target · 70% of the month gone");
    expect(text).toContain("Weekly Listings");
    expect(text).toContain("Under pace");
    expect(text).toContain("30% of target · 60% of the week gone");
    expect(container.querySelectorAll("[data-pace-line]")).toHaveLength(2);

    expect(text).toContain("Vintage Wool Coat sold on eBay — still live on Poshmark");
    expect(text).toContain("Poshmark session expired");

    const openBtn = [...container.querySelectorAll("button")].find((b) => b.textContent?.includes("Open listing"));
    expect(openBtn).toBeDefined();
    await act(() => openBtn!.click());
    expect(onNavigateAttention).toHaveBeenCalledWith({ view: "listings", conversation_id: "conv_1" });
  });

  it("explains Goals once when none are set", async () => {
    api.home.summary.mockResolvedValue({ ...sampleHome, goals: [] });
    await renderHome();
    const text = container.textContent ?? "";
    expect(text).toContain("Track weekly, monthly, quarterly, or yearly profit, sales, listing volume, or sell-through rate.");
    expect(text).toContain("No goals set yet. Use Add goal to set a target.");
    expect(text).not.toContain("Add a weekly, monthly, quarterly, or yearly target to track pacing here.");
    expect(text.match(/weekly, monthly, quarterly/g)).toHaveLength(1);
  });

  it("supports dismissing active items and restoring from the Snoozed tab", async () => {
    await renderHome();

    const dismissBtn = [...container.querySelectorAll("button")].find((b) => b.textContent?.trim() === "Snooze 7 days");
    expect(dismissBtn).toBeDefined();
    await act(async () => {
      dismissBtn!.click();
    });
    await settle();
    expect(api.home.dismissAttention).toHaveBeenCalledWith("still_listed:conv_1", "still_listed", expect.any(String));
    expect(container.textContent).not.toContain("Vintage Wool Coat sold on eBay — still live on Poshmark");

    const dismissedTab = [...container.querySelectorAll("button")].find((b) => b.textContent?.trim() === "Snoozed");
    expect(dismissedTab).toBeDefined();
    await act(async () => {
      dismissedTab!.click();
    });
    await settle();
    expect(container.textContent).toContain("Ceramic Pitcher has unsent edits");
    expect(container.textContent).toContain("Vintage Wool Coat sold on eBay — still live on Poshmark");

    const restoreBtn = [...container.querySelectorAll("button")].find(
      (b) => b.getAttribute("aria-label") === "Restore Ceramic Pitcher has unsent edits",
    );
    expect(restoreBtn).toBeDefined();
    await act(async () => {
      restoreBtn!.click();
    });
    await settle();
    expect(api.home.restoreAttention).toHaveBeenCalledWith("unsent_edits:conv_2", expect.any(String));
  });

  it("shows a stale sales check alert with the live count and reconnect guidance", async () => {
    api.home.summary.mockResolvedValueOnce({
      ...sampleHome,
      needs_attention: [{
        key: "sale-check:mercari",
        kind: "sale_check_stale",
        priority: "high",
        title: "Mercari sales not checked since 2 hours ago",
        detail: "2 live Mercari items at risk. Reconnect Mercari in Settings → Connections and keep Chrome open.",
        action_label: "Open Connections",
        target: { view: "settings", settings_section: "connections" },
        occurred_at: "2026-11-22T07:00:00Z",
      }],
      counts: { active: 1, dismissed: 0, resolved: 0, by_kind: { sale_check_stale: 1 } },
    });
    await renderHome();
    const text = container.textContent ?? "";
    expect(text).toContain("Sales check");
    expect(text).toContain("Mercari sales not checked since 2 hours ago");
    expect(text).toContain("2 live Mercari items at risk");
    expect(text).toContain("Reconnect Mercari in Settings → Connections");
  });

  it("resolves an alert into the Resolved tab and restores a pair marked not duplicates", async () => {
    await renderHome();
    const coat = "Vintage Wool Coat sold on eBay — still live on Poshmark";
    const resolveBtn = [...container.querySelectorAll("button")].find(
      (b) => b.getAttribute("aria-label") === `Resolve: ${coat}`,
    );
    expect(resolveBtn).toBeDefined();
    await act(async () => {
      resolveBtn!.click();
    });
    await settle();
    expect(api.home.resolveAttention).toHaveBeenCalledWith(expect.objectContaining({ key: "still_listed:conv_1" }));
    expect(container.textContent).not.toContain(coat);

    const resolvedTab = [...container.querySelectorAll("button")].find((b) => b.textContent?.trim() === "Resolved");
    await act(async () => {
      resolvedTab!.click();
    });
    await settle();
    expect(container.textContent).toContain(coat);
    expect(container.textContent).toContain("Possible duplicate: Band Tee");
    expect(container.textContent).toContain("Not duplicates");

    const restoreDup = [...container.querySelectorAll("button")].find(
      (b) => b.getAttribute("aria-label") === "Restore Possible duplicate: Band Tee",
    );
    await act(async () => {
      restoreDup!.click();
    });
    await settle();
    expect(api.home.restoreAttention).toHaveBeenCalledWith("duplicate:conv_7:conv_8", expect.any(String));
    expect(container.textContent).not.toContain("Possible duplicate: Band Tee");
  });

  it("moves an alert out of Active as soon as Dismiss is clicked", async () => {
    let finishDismiss!: (result: { ok: boolean; dismissal: {
      item_key: string;
      dismissed_at: string;
      expires_at: string;
      reappears_in_days: number;
    } }) => void;
    api.home.dismissAttention.mockReturnValueOnce(new Promise((resolve) => { finishDismiss = resolve; }));
    await renderHome();

    expect(container.textContent).toContain("Vintage Wool Coat sold on eBay — still live on Poshmark");
    const dismissBtn = [...container.querySelectorAll("button")].find((b) => b.textContent?.trim() === "Snooze 7 days");
    await act(() => dismissBtn!.click());
    await settle();

    expect(container.textContent).not.toContain("Vintage Wool Coat sold on eBay — still live on Poshmark");
    expect(api.home.dismissAttention).toHaveBeenCalledOnce();
    expect(api.home.summary).toHaveBeenCalledTimes(1);

    await act(() => finishDismiss({
      ok: true,
      dismissal: {
        item_key: "still_listed:conv_1",
        dismissed_at: "2026-11-22T12:00:00Z",
        expires_at: "2026-11-29T12:00:00Z",
        reappears_in_days: 7,
      },
    }));
    await settle();
    expect(container.textContent).not.toContain("Vintage Wool Coat sold on eBay — still live on Poshmark");
    expect(api.home.summary).toHaveBeenCalledTimes(1);
  });

  it("lets Restore of a different alert run while a slow Dismiss is still saving", async () => {
    let finishDismiss!: (result: { ok: boolean; dismissal: {
      item_key: string;
      dismissed_at: string;
      expires_at: string;
      reappears_in_days: number;
    } }) => void;
    api.home.dismissAttention.mockReturnValueOnce(new Promise((resolve) => { finishDismiss = resolve; }));
    await renderHome();

    const byLabel = (label: string) => [...container.querySelectorAll("button")]
      .find((node) => node.textContent?.trim() === label)!;
    await act(() => byLabel("Snooze 7 days").click());
    await settle();
    expect(api.home.dismissAttention).toHaveBeenCalledOnce();

    await act(() => byLabel("Snoozed").click());
    const restorePitcher = [...container.querySelectorAll("button")].find(
      (node) => node.getAttribute("aria-label") === "Restore Ceramic Pitcher has unsent edits",
    )!;
    await act(() => restorePitcher.click());
    await settle();
    expect(api.home.restoreAttention).toHaveBeenCalledOnce();
    expect(container.textContent).not.toContain("Ceramic Pitcher has unsent edits");

    await act(() => finishDismiss({
      ok: true,
      dismissal: {
        item_key: "still_listed:conv_1",
        dismissed_at: "2026-11-22T12:00:00Z",
        expires_at: "2026-11-29T12:00:00Z",
        reappears_in_days: 7,
      },
    }));
    await settle();
    expect(api.home.summary).toHaveBeenCalledTimes(1);
  });

  it("keeps Restore when a slower same-alert Dismiss finishes later", async () => {
    let finishDismiss!: (result: { ok: boolean; dismissal: {
      item_key: string;
      dismissed_at: string;
      expires_at: string;
      reappears_in_days: number;
    } }) => void;
    let finishRestore!: (result: { ok: boolean; restored: boolean; item_key: string }) => void;
    api.home.dismissAttention.mockReturnValueOnce(new Promise((resolve) => { finishDismiss = resolve; }));
    api.home.restoreAttention.mockReturnValueOnce(new Promise((resolve) => { finishRestore = resolve; }));
    await renderHome();

    const byLabel = (label: string) => [...container.querySelectorAll("button")]
      .find((node) => node.textContent?.trim() === label)!;
    const coat = "Vintage Wool Coat sold on eBay — still live on Poshmark";

    await act(() => byLabel("Snooze 7 days").click());
    await settle();
    expect(api.home.dismissAttention).toHaveBeenCalledOnce();
    expect(container.textContent).not.toContain(coat);

    await act(() => byLabel("Snoozed").click());
    const restoreCoat = [...container.querySelectorAll("button")].find(
      (node) => node.getAttribute("aria-label") === `Restore ${coat}`,
    )!;
    await act(() => restoreCoat.click());
    await settle();
    // Optimistic restore moves it out of Dismissed immediately; the API waits
    // for the in-flight dismiss of the same key.
    expect(container.textContent).not.toContain(coat);
    expect(api.home.restoreAttention).not.toHaveBeenCalled();

    await act(() => finishDismiss({
      ok: true,
      dismissal: {
        item_key: "still_listed:conv_1",
        dismissed_at: "2026-11-22T12:00:00Z",
        expires_at: "2026-11-29T12:00:00Z",
        reappears_in_days: 7,
      },
    }));
    await settle();
    // Stale dismiss success must not put the restored alert back under Dismissed.
    expect(container.textContent).not.toContain(coat);
    expect(api.home.restoreAttention).toHaveBeenCalledOnce();

    await act(() => byLabel("Active").click());
    await act(() => finishRestore({
      ok: true,
      restored: true,
      item_key: "still_listed:conv_1",
    }));
    await settle();
    expect(container.textContent).toContain(coat);
  });

  it("keeps a newer goal form when an earlier save completes", async () => {
    let finishSave!: (result: { ok: boolean; home: HomeSummaryResponse }) => void;
    api.home.updateGoal.mockReturnValueOnce(new Promise((resolve) => { finishSave = resolve; }));
    await renderHome();

    const button = (label: string) => [...container.querySelectorAll("button")]
      .find((node) => node.getAttribute("aria-label") === label || node.textContent?.trim() === label)!;
    const target = () => container.querySelector<HTMLInputElement>('[aria-label="Goal target"]');
    const setTarget = (value: string) => {
      const input = target()!;
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, value);
      input.dispatchEvent(new Event("input", { bubbles: true }));
    };

    await act(() => button("Edit Monthly Profit").click());
    await act(() => setTarget("2400"));
    await act(() => button("Save changes").click());
    await settle();
    expect(api.home.updateGoal).toHaveBeenCalledTimes(1);

    await act(() => button("Edit Weekly Listings").click());
    await act(() => setTarget("28"));
    expect(api.home.updateGoal).toHaveBeenNthCalledWith(
      1, "goal_1", { period: "monthly", metric: "profit", target: 2400, label: null }, expect.any(String),
    );
    await act(() => finishSave({ ok: true, home: sampleHome }));
    await settle();
    expect(target()?.value).toBe("28");

    api.home.updateGoal.mockResolvedValueOnce({ ok: true, home: sampleHome });
    await act(() => button("Save changes").click());
    await settle();
    expect(api.home.updateGoal).toHaveBeenNthCalledWith(
      2, "goal_2", { period: "weekly", metric: "listings", target: 28, label: null }, expect.any(String),
    );
    expect(target()).toBeNull();
  });

  it("keeps a Dismiss when a slower goal save returns a stale Active snapshot", async () => {
    let finishSave!: (result: { ok: boolean; home: HomeSummaryResponse }) => void;
    api.home.updateGoal.mockReturnValueOnce(new Promise((resolve) => { finishSave = resolve; }));
    await renderHome();

    const button = (label: string) => [...container.querySelectorAll("button")]
      .find((node) => node.getAttribute("aria-label") === label || node.textContent?.trim() === label)!;
    const coat = "Vintage Wool Coat sold on eBay — still live on Poshmark";

    await act(() => button("Edit Monthly Profit").click());
    await act(() => {
      const input = container.querySelector<HTMLInputElement>('[aria-label="Goal target"]')!;
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, "2400");
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await act(() => button("Save changes").click());
    await settle();

    await act(() => button("Snooze 7 days").click());
    await settle();
    expect(container.textContent).not.toContain(coat);
    expect(api.home.dismissAttention).toHaveBeenCalledOnce();

    await act(() => finishSave({ ok: true, home: sampleHome }));
    await settle();
    expect(container.textContent).not.toContain(coat);
  });

  it("lets a later goal save keep attention restored by a refetch", async () => {
    let finishSave!: (result: { ok: boolean; home: HomeSummaryResponse }) => void;
    const { homeQuery } = await import("../api/pageQueries");
    const { browserTimeZone } = await import("../api/home");
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    qc.setQueryData(homeQuery(browserTimeZone()).queryKey, sampleHome);
    api.home.summary.mockResolvedValue(sampleHome);
    api.home.updateGoal.mockReturnValueOnce(new Promise((resolve) => { finishSave = resolve; }));

    await act(async () => {
      root.render(
        <QueryClientProvider client={qc}>
          <HomePage onNavigateAttention={vi.fn()} />
        </QueryClientProvider>,
      );
    });
    await settle();

    const button = (label: string) => [...container.querySelectorAll("button")]
      .find((node) => node.getAttribute("aria-label") === label || node.textContent?.trim() === label)!;
    const coat = "Vintage Wool Coat sold on eBay — still live on Poshmark";

    await act(() => button("Snooze 7 days").click());
    await settle();
    expect(container.textContent).not.toContain(coat);

    // Refetch as if another device restored the alert.
    qc.setQueryData(homeQuery(browserTimeZone()).queryKey, sampleHome);
    await settle();
    expect(container.textContent).toContain(coat);

    await act(() => button("Edit Monthly Profit").click());
    await act(() => {
      const input = container.querySelector<HTMLInputElement>('[aria-label="Goal target"]')!;
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, "2500");
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await act(() => button("Save changes").click());
    await settle();

    const staleWithDismissedCoat: HomeSummaryResponse = {
      ...sampleHome,
      today: { ...sampleHome.today, units_listed: 99 },
      needs_attention: sampleHome.needs_attention.filter((item) => item.key !== "still_listed:conv_1"),
      dismissed: [
        ...sampleHome.dismissed,
        { ...sampleHome.needs_attention[0]!, reappears_in_days: 7 },
      ],
      counts: { active: 1, dismissed: 2, resolved: 1, by_kind: { expired_session: 1 } },
    };
    await act(() => finishSave({ ok: true, home: staleWithDismissedCoat }));
    await settle();
    expect(container.textContent).toContain(coat);
    expect(container.textContent).toContain("99");
  });

  it("shows missing fees and shipping on Today's profit card instead of claiming profit is complete", async () => {
    api.home.summary.mockResolvedValueOnce({
      ...sampleHome,
      today: {
        ...sampleHome.today,
        units_sold: 3,
        revenue: 31.5,
        profit: 16.27,
        profit_known: 3,
        fees_known: 2,
        shipping_known: 2,
      },
    });
    await renderHome();
    const text = container.textContent ?? "";
    expect(text).toContain("$16.27");
    expect(text).toContain("Partial: fees missing on 1 sale, shipping missing on 1 sale");
    expect(text).not.toContain("All today's sales have cost recorded");
  });

  it("opens a side-by-side comparison dialog when clicking Review duplicates instead of navigating to Settings", async () => {
    const dupAlert = {
      key: "duplicate:conv_left:conv_right",
      kind: "duplicate_listing" as const,
      priority: "low" as const,
      title: "Possible duplicate: Vintage Carhartt Jacket",
      detail: "Matches “Carhartt Detroit Jacket Brown” (same photo, similar title).",
      action_label: "Review duplicates",
      target: { view: "settings" as const, settings_section: "listings" as const, target_id: "similar-items" },
      occurred_at: null,
      fingerprint: "fp-carhartt",
    };
    api.home.summary.mockResolvedValueOnce({
      ...sampleHome,
      needs_attention: [dupAlert],
      counts: { active: 1, dismissed: 1, resolved: 1, by_kind: { duplicate_listing: 1 } },
    });
    api.conversations.get.mockImplementation(async (id: string) => (
      id === "conv_left"
        ? {
          id: "conv_left",
          title: "Vintage Carhartt Jacket",
          status: "active",
          sku: "JKT-01",
          price: 95,
          created_at: "2026-11-10T10:00:00Z",
          updated_at: "2026-11-20T10:00:00Z",
          cover_photo_url: "/api/photos/p_left_1/thumb?size=160",
          direct_marketplaces: ["ebay", "depop"],
          vendoo_marketplaces: [],
        }
        : {
          id: "conv_right",
          title: "Carhartt Detroit Jacket Brown",
          status: "draft",
          sku: "JKT-02",
          price: 110,
          created_at: "2026-11-18T10:00:00Z",
          updated_at: "2026-11-21T10:00:00Z",
          cover_photo_url: "/api/photos/p_right_1/thumb?size=160",
          direct_marketplaces: ["poshmark"],
          vendoo_marketplaces: [],
        }
    ));
    api.listings.get.mockImplementation(async (id: string) => (
      id === "conv_left"
        ? {
          conversation_id: "conv_left",
          current_revision_id: "rev_1",
          revision_count: 1,
          can_send: true,
          listing: {
            title: "Vintage Carhartt Jacket",
            brand: "Carhartt",
            size: "L",
            condition: "Good",
            color: "Brown",
            price: 95,
            description: "Heavyweight duck canvas jacket with blanket lining.",
          },
        }
        : {
          conversation_id: "conv_right",
          current_revision_id: "rev_2",
          revision_count: 1,
          can_send: true,
          listing: {
            title: "Carhartt Detroit Jacket Brown",
            brand: "Carhartt",
            size: "XL",
            condition: "Very Good",
            color: "Tan",
            price: 110,
            description: "Classic Detroit workwear jacket, minor fade on cuffs.",
          },
        }
    ));
    api.conversations.photos.mockImplementation(async (id: string) => (
      id === "conv_left"
        ? [
          { id: "p_left_1", conversation_id: "conv_left", original_filename: "front.jpg", mime_type: "image/jpeg", size_bytes: 1000, display_order: 0, width: 800, height: 800, created_at: "2026-11-10T10:00:00Z", url: "/api/photos/p_left_1" },
          { id: "p_left_2", conversation_id: "conv_left", original_filename: "tag.jpg", mime_type: "image/jpeg", size_bytes: 1000, display_order: 1, width: 800, height: 800, created_at: "2026-11-10T10:01:00Z", url: "/api/photos/p_left_2" },
        ]
        : [
          { id: "p_right_1", conversation_id: "conv_right", original_filename: "front.jpg", mime_type: "image/jpeg", size_bytes: 1000, display_order: 0, width: 800, height: 800, created_at: "2026-11-18T10:00:00Z", url: "/api/photos/p_right_1" },
        ]
    ));

    const { onNavigateAttention } = await renderHome();
    const reviewBtn = [...container.querySelectorAll("button")].find((b) => b.textContent?.includes("Review duplicates"));
    expect(reviewBtn).toBeDefined();

    await act(async () => {
      reviewBtn!.click();
    });
    await settle();

    expect(onNavigateAttention).not.toHaveBeenCalled();
    const dialog = document.body.querySelector('[role="dialog"]');
    expect(dialog).not.toBeNull();
    expect(dialog!.textContent).toContain("Vintage Carhartt Jacket");
    expect(dialog!.textContent).toContain("Carhartt Detroit Jacket Brown");
    expect(dialog!.textContent).toContain("$95");
    expect(dialog!.textContent).toContain("$110");
    expect(dialog!.textContent).toContain("JKT-01");
    expect(dialog!.textContent).toContain("JKT-02");
    expect(dialog!.textContent).toContain("Same photo");
    expect(dialog!.textContent).toContain("Similar title");

    // Clicking Open listing from the dialog closes it and opens that specific listing.
    const openRight = dialog!.querySelector<HTMLButtonElement>('button[aria-label="Open Carhartt Detroit Jacket Brown"]')!;
    await act(async () => {
      openRight.click();
    });
    await settle();
    expect(onNavigateAttention).toHaveBeenCalledWith({ view: "listings", conversation_id: "conv_right" });
    expect(document.body.querySelector('[role="dialog"]')).toBeNull();

    // Reopen and merge one listing into the other right from the popup.
    api.similarItems.merge.mockResolvedValueOnce({
      kept_id: "conv_left",
      merged_id: "conv_right",
      marketplaces: ["poshmark"],
      sales: 0,
      labels: [],
    });
    await act(async () => {
      reviewBtn!.click();
    });
    await settle();
    const reopened = document.body.querySelector('[role="dialog"]')!;
    const keepLeft = reopened.querySelector<HTMLButtonElement>(
      'button[aria-label="Keep Vintage Carhartt Jacket and merge Carhartt Detroit Jacket Brown into it"]',
    )!;
    await act(async () => {
      keepLeft.click();
    });
    await settle();
    const mergeBtn = [...reopened.querySelectorAll("button")].find((b) => b.textContent?.includes("Merge listings"))!;
    await act(async () => {
      mergeBtn.click();
    });
    await settle();

    expect(api.similarItems.merge).toHaveBeenCalledWith("conv_left", "conv_right");
    expect(document.body.querySelector('[role="dialog"]')).toBeNull();
    expect(container.textContent).not.toContain("Possible duplicate: Vintage Carhartt Jacket");
  });

  it("opens the side-by-side comparison popup for snoozed duplicates and supports marking Not duplicates", async () => {
    const snoozedDup = {
      key: "duplicate:conv_s1:conv_s2",
      kind: "duplicate_listing" as const,
      priority: "low" as const,
      title: "Possible duplicate: Nike Windbreaker",
      detail: "Matches “Nike Running Windbreaker” (same sku).",
      action_label: "Review duplicates",
      target: { view: "settings" as const, settings_section: "listings" as const, target_id: "similar-items" },
      occurred_at: null,
      fingerprint: "fp-nike",
      dismissed_at: "2026-11-22T07:00:00Z",
      expires_at: "2026-11-29T07:00:00Z",
      reappears_in_days: 7,
    };
    api.home.summary.mockResolvedValueOnce({
      ...sampleHome,
      needs_attention: [],
      dismissed: [snoozedDup],
      counts: { active: 0, dismissed: 1, resolved: 1, by_kind: {} },
    });
    api.conversations.get.mockImplementation(async (id: string) => ({
      id,
      title: id === "conv_s1" ? "Nike Windbreaker" : "Nike Running Windbreaker",
      status: "draft",
      sku: "NK-77",
      price: 38,
      created_at: "2026-11-10T10:00:00Z",
      updated_at: "2026-11-20T10:00:00Z",
      direct_marketplaces: [],
      vendoo_marketplaces: [],
    }));
    api.listings.get.mockImplementation(async (id: string) => ({
      conversation_id: id,
      current_revision_id: "rev",
      revision_count: 1,
      can_send: false,
      listing: { brand: "Nike", size: "M", price: 38 },
    }));
    api.conversations.photos.mockResolvedValue([]);
    api.home.resolveAttention.mockResolvedValueOnce({
      ok: true,
      resolution: { item_key: snoozedDup.key, kind: "duplicate_listing", resolved_at: "2026-11-22T12:00:00Z" },
    });

    const { onNavigateAttention } = await renderHome();
    const snoozedTab = [...container.querySelectorAll("button")].find((b) => b.textContent?.trim() === "Snoozed")!;
    await act(async () => {
      snoozedTab.click();
    });
    await settle();

    const reviewBtn = [...container.querySelectorAll("button")].find((b) => b.textContent?.includes("Review duplicates"))!;
    await act(async () => {
      reviewBtn.click();
    });
    await settle();

    expect(onNavigateAttention).not.toHaveBeenCalled();
    const dialog = document.body.querySelector('[role="dialog"]')!;
    expect(dialog).not.toBeNull();
    expect(dialog.textContent).toContain("Nike Windbreaker");
    expect(dialog.textContent).toContain("Nike Running Windbreaker");

    const notDupBtn = [...dialog.querySelectorAll("button")].find((b) => b.textContent?.includes("Not duplicates"))!;
    await act(async () => {
      notDupBtn.click();
    });
    await settle();

    expect(api.home.resolveAttention).toHaveBeenCalledWith(expect.objectContaining({ key: snoozedDup.key }));
    expect(document.body.querySelector('[role="dialog"]')).toBeNull();
  });

  it("renders the Getting started checklist on Today when onboarding is provided and dismisses cleanly", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    client.setQueryData(["direct-connections"], { accounts: {} });
    client.setQueryData(["marketplace-sessions"], { sessions: {} });
    const onCreateListing = vi.fn();
    const onImportListings = vi.fn();
    const onOpenConnections = vi.fn();
    await act(async () => {
      root.render(
        <QueryClientProvider client={client}>
          <HomePage
            onNavigateAttention={vi.fn()}
            onboarding={{
              providerConfigured: false,
              extensionConnected: false,
              inventoryCount: 0,
              onOpenProviders: vi.fn(),
              onOpenConnections,
              onCreateListing,
              onImportListings,
            }}
          />
        </QueryClientProvider>,
      );
    });
    await settle();

    expect(container.textContent).toContain("Getting started");
    expect(container.textContent).toContain("Create a listing");
    expect(container.textContent).toContain("Import existing listings");
    const dismissBtn = container.querySelector<HTMLButtonElement>('button[aria-label="Dismiss getting started checklist"]');
    expect(dismissBtn).not.toBeNull();
    await act(async () => {
      dismissBtn!.click();
    });
    await settle();
    expect(container.textContent).not.toContain("Getting started");
  });

  it("lets the seller hide and restore Needs attention categories from the Categories menu", async () => {
    const unsentItem = {
      key: "unsent:conv_2",
      kind: "unsent_edits" as const,
      priority: "low" as const,
      title: "Cashmere Sweater has unsent edits",
      detail: "Send updates to eBay.",
      action_label: "Open listing",
      target: { view: "listings" as const, conversation_id: "conv_2" },
      occurred_at: "2026-11-22T08:00:00Z",
    };
    const homeWithUnsent: HomeSummaryResponse = {
      ...sampleHome,
      needs_attention: [unsentItem],
      dismissed: [],
      resolved: [],
      hidden_kinds: [],
      counts: { active: 1, dismissed: 0, resolved: 0, by_kind: { unsent_edits: 1 } },
    };
    api.home.summary.mockResolvedValue(homeWithUnsent);
    api.home.setAttentionPreferences.mockImplementation(async (hiddenKinds: string[]) => ({
      ok: true,
      hidden_kinds: hiddenKinds,
      inbox: {
        needs_attention: hiddenKinds.includes("unsent_edits") ? [] : [unsentItem],
        dismissed: [],
        resolved: [],
        hidden_kinds: hiddenKinds,
        counts: {
          active: hiddenKinds.includes("unsent_edits") ? 0 : 1,
          dismissed: 0,
          resolved: 0,
          by_kind: hiddenKinds.includes("unsent_edits") ? {} : { unsent_edits: 1 },
        },
      },
    }));

    await renderHome();
    expect(container.textContent).toContain("Cashmere Sweater has unsent edits");

    const trigger = container.querySelector<HTMLButtonElement>('button[aria-label="Choose Needs attention categories"]');
    expect(trigger).not.toBeNull();
    await act(async () => {
      trigger!.click();
    });
    await settle();

    const unsentToggle = [...document.body.querySelectorAll('[role="menuitemcheckbox"]')].find((el) =>
      el.textContent?.includes("Unsent edits"),
    ) as HTMLElement | undefined;
    expect(unsentToggle).toBeDefined();
    await act(async () => {
      unsentToggle!.click();
    });
    await settle();

    expect(api.home.setAttentionPreferences).toHaveBeenCalledWith(["unsent_edits"]);
    expect(container.textContent).not.toContain("Cashmere Sweater has unsent edits");
    expect(container.textContent).toContain("Categories (11/12)");
    expect(container.textContent).toContain("1 category is hidden.");

    const showAllBtn = [...container.querySelectorAll("button")].find((b) => b.textContent?.trim() === "Show all");
    expect(showAllBtn).toBeDefined();
    await act(async () => {
      showAllBtn!.click();
    });
    await settle();

    expect(api.home.setAttentionPreferences).toHaveBeenLastCalledWith([]);
    expect(container.textContent).toContain("Cashmere Sweater has unsent edits");
  });

  it("does not overwrite a concurrent snooze when an older preferences response arrives", async () => {
    const stillItem = sampleHome.needs_attention[0]!;
    const unsentItem = {
      key: "unsent:conv_2",
      kind: "unsent_edits" as const,
      priority: "low" as const,
      title: "Cashmere Sweater has unsent edits",
      detail: "Send updates to eBay.",
      action_label: "Open listing",
      target: { view: "listings" as const, conversation_id: "conv_2" },
      occurred_at: "2026-11-22T08:00:00Z",
    };
    const initialHome: HomeSummaryResponse = {
      ...sampleHome,
      needs_attention: [stillItem, unsentItem],
      dismissed: [],
      resolved: [],
      hidden_kinds: [],
      counts: { active: 2, dismissed: 0, resolved: 0, by_kind: { still_listed: 1, unsent_edits: 1 } },
    };
    const refreshedHome: HomeSummaryResponse = {
      ...initialHome,
      needs_attention: [],
      dismissed: [{ ...stillItem, dismissed_at: "2026-11-22T12:00:00Z", expires_at: "2026-11-29T12:00:00Z", reappears_in_days: 7 }],
      hidden_kinds: ["unsent_edits"],
      counts: { active: 0, dismissed: 1, resolved: 0, by_kind: {} },
    };
    api.home.summary.mockResolvedValueOnce(initialHome).mockResolvedValue(refreshedHome);

    let resolvePrefs!: (value: unknown) => void;
    api.home.setAttentionPreferences.mockReturnValue(new Promise((resolve) => { resolvePrefs = resolve; }));
    api.home.dismissAttention.mockResolvedValue({
      ok: true,
      dismissal: { item_key: stillItem.key, dismissed_at: "2026-11-22T12:00:00Z", expires_at: "2026-11-29T12:00:00Z", reappears_in_days: 7 },
    });

    await renderHome();

    const trigger = container.querySelector<HTMLButtonElement>('button[aria-label="Choose Needs attention categories"]')!;
    await act(async () => { trigger.click(); });
    await settle();
    const unsentToggle = [...document.body.querySelectorAll('[role="menuitemcheckbox"]')].find((el) =>
      el.textContent?.includes("Unsent edits"),
    ) as HTMLElement;
    await act(async () => { unsentToggle.click(); });
    await settle();

    // Snooze the remaining alert while the preferences save is still in flight.
    const snoozeBtn = container.querySelector<HTMLButtonElement>(`button[aria-label="Snooze 7 days: ${stillItem.title}"]`)!;
    await act(async () => { snoozeBtn.click(); });
    await settle();
    expect(container.textContent).not.toContain(stillItem.title);

    // Now the stale preferences response arrives still containing the snoozed alert as active.
    await act(async () => {
      resolvePrefs({
        ok: true,
        hidden_kinds: ["unsent_edits"],
        inbox: {
          needs_attention: [stillItem],
          dismissed: [],
          resolved: [],
          hidden_kinds: ["unsent_edits"],
          counts: { active: 1, dismissed: 0, resolved: 0, by_kind: { still_listed: 1 } },
        },
      });
    });
    await settle();

    expect(container.textContent).not.toContain(stillItem.title);
    expect(api.home.summary).toHaveBeenCalledTimes(2);
  });

  it("includes the visible 'Snooze 7 days' label in each snooze button's accessible name", async () => {
    await renderHome();
    const snoozeButtons = [...container.querySelectorAll<HTMLButtonElement>("button")].filter(
      (btn) => btn.textContent?.trim() === "Snooze 7 days",
    );
    expect(snoozeButtons.length).toBe(sampleHome.needs_attention.length);
    for (let i = 0; i < snoozeButtons.length; i++) {
      const label = snoozeButtons[i]!.getAttribute("aria-label") ?? "";
      expect(label).toContain("Snooze 7 days");
      expect(label).toContain(sampleHome.needs_attention[i]!.title);
    }
  });

  it("validates the goal form inline without browser error bubbles and exposes aria-expanded on Add goal", async () => {
    await renderHome();
    const addGoalBtn = [...container.querySelectorAll<HTMLButtonElement>("button")].find(
      (btn) => btn.textContent?.includes("Add goal"),
    )!;
    expect(addGoalBtn.getAttribute("aria-expanded")).toBe("false");

    await act(async () => { addGoalBtn.click(); });
    expect(addGoalBtn.getAttribute("aria-expanded")).toBe("true");

    const form = container.querySelector("form")!;
    expect(form.noValidate).toBe(true);

    const saveBtn = [...form.querySelectorAll<HTMLButtonElement>("button")].find(
      (btn) => btn.textContent?.includes("Save goal"),
    )!;
    expect(saveBtn.disabled).toBe(false);

    // Submitting with empty target shows FormError linked via aria-invalid and aria-describedby.
    await act(async () => { saveBtn.click(); });
    const targetInput = form.querySelector<HTMLInputElement>('[aria-label="Goal target"]')!;
    expect(targetInput.getAttribute("aria-invalid")).toBe("true");
    const errorId = targetInput.getAttribute("aria-describedby");
    expect(errorId).toBeTruthy();
    const errorEl = form.querySelector(`#${errorId}`);
    expect(errorEl?.getAttribute("role")).toBe("alert");
    expect(errorEl?.textContent).toContain("Enter a target greater than zero.");
    expect(api.home.upsertGoal).not.toHaveBeenCalled();

    // Entering a negative target and submitting also shows inline FormError.
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
    await act(async () => {
      setter.call(targetInput, "-5");
      targetInput.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(targetInput.getAttribute("aria-invalid")).toBeNull();
    await act(async () => { saveBtn.click(); });
    expect(targetInput.getAttribute("aria-invalid")).toBe("true");
    expect(form.querySelector(`#${targetInput.getAttribute("aria-describedby")}`)?.textContent)
      .toContain("Enter a target greater than zero.");
    expect(api.home.upsertGoal).not.toHaveBeenCalled();
  });

  it("uses the readable page width, one sr-only h1, and two-column phone metric cards", async () => {
    await renderHome();
    expect(container.querySelectorAll("h1")).toHaveLength(1);
    const heading = container.querySelector("h1")!;
    expect(heading.textContent).toBe("Today");
    expect(heading.className).toContain("sr-only");
    expect(container.querySelector(".max-w-4xl")).not.toBeNull();
    expect(container.querySelector(".max-w-7xl")).toBeNull();

    const summary = [...container.querySelectorAll("h2")].find((node) => node.textContent === "Today's summary")!;
    const grid = summary.closest("section")!.querySelector(":scope > div.grid")!;
    expect(grid.className).toContain("grid-cols-2");
    expect(grid.className).toContain("@3xl/page:grid-cols-5");
  });

});
