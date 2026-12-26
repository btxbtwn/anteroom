// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  parseDuplicatePairKey,
  parseDuplicateReasons,
  patchHomeAfterMerge,
  type AttentionItem,
  type HomeSummaryResponse,
} from "../api/home";

const { api } = vi.hoisted(() => ({
  api: {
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
      conversations: { ...actual.api.conversations, ...api.conversations },
      listings: { ...actual.api.listings, ...api.listings },
      similarItems: { ...actual.api.similarItems, ...api.similarItems },
    },
  };
});

import { DuplicateCompareDialog } from "./DuplicateCompareDialog";

const dupItem: AttentionItem = {
  key: "duplicate:conv_a:conv_b",
  kind: "duplicate_listing",
  priority: "low",
  title: "Possible duplicate: Levi's 501 Jeans",
  detail: "Matches “Levi's 501 Straight Jeans (Vintage)” (same photo, same sku).",
  action_label: "Review duplicates",
  target: { view: "settings", settings_section: "listings", target_id: "similar-items" },
  occurred_at: null,
  fingerprint: "fp-501",
};

const container = document.createElement("div");
document.body.append(container);
let root = createRoot(container);

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

async function settle() {
  for (let i = 0; i < 4; i++) {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }
}

beforeEach(() => {
  vi.clearAllMocks();
  api.conversations.get.mockImplementation(async (id: string) => (
    id === "conv_a"
      ? {
        id: "conv_a",
        title: "Levi's 501 Jeans",
        status: "active",
        sku: "DNM-501",
        price: 48,
        created_at: "2026-11-10T10:00:00Z",
        updated_at: "2026-11-20T10:00:00Z",
        cover_photo_url: "/api/photos/pa1/thumb?size=160",
        direct_marketplaces: ["ebay"],
        vendoo_marketplaces: [],
      }
      : {
        id: "conv_b",
        title: "Levi's 501 Straight Jeans (Vintage)",
        status: "draft",
        sku: "DNM-501",
        price: 52,
        created_at: "2026-11-18T10:00:00Z",
        updated_at: "2026-11-21T10:00:00Z",
        cover_photo_url: "/api/photos/pb1/thumb?size=160",
        direct_marketplaces: ["poshmark"],
        vendoo_marketplaces: [],
      }
  ));
  api.listings.get.mockImplementation(async (id: string) => (
    id === "conv_a"
      ? {
        conversation_id: "conv_a",
        current_revision_id: "r1",
        revision_count: 1,
        can_send: true,
        listing: {
          title: "Levi's 501 Jeans",
          brand: "Levi's",
          size: "32x30",
          condition: "Good",
          primaryColor: "Blue",
          price: 48,
          description: "Classic button-fly denim with light fading.",
        },
      }
      : {
        conversation_id: "conv_b",
        current_revision_id: "r2",
        revision_count: 1,
        can_send: true,
        listing: {
          title: "Levi's 501 Straight Jeans (Vintage)",
          brand: "Levi's",
          size: "32x32",
          condition: "Very Good",
          primaryColor: "Medium Wash",
          price: 52,
          description: "Vintage 501 straight leg jeans, clean hems.",
        },
      }
  ));
  api.conversations.photos.mockImplementation(async (id: string) => (
    id === "conv_a"
      ? [
        { id: "pa1", conversation_id: "conv_a", original_filename: "front.jpg", mime_type: "image/jpeg", size_bytes: 1000, display_order: 0, width: 800, height: 800, created_at: "2026-11-10T10:00:00Z", url: "/api/photos/pa1" },
        { id: "pa2", conversation_id: "conv_a", original_filename: "tag.jpg", mime_type: "image/jpeg", size_bytes: 1000, display_order: 1, width: 800, height: 800, created_at: "2026-11-10T10:01:00Z", url: "/api/photos/pa2" },
      ]
      : [
        { id: "pb1", conversation_id: "conv_b", original_filename: "front.jpg", mime_type: "image/jpeg", size_bytes: 1000, display_order: 0, width: 800, height: 800, created_at: "2026-11-18T10:00:00Z", url: "/api/photos/pb1" },
      ]
  ));
  api.similarItems.merge.mockResolvedValue({
    kept_id: "conv_a",
    merged_id: "conv_b",
    marketplaces: ["poshmark"],
    sales: 0,
    labels: [],
  });
});

afterEach(async () => {
  await act(() => root.unmount());
  root = createRoot(container);
});

async function renderDialog(overrides: Partial<{
  item: AttentionItem | null;
  onOpenChange: (open: boolean) => void;
  onOpenListing: (id: string) => void;
  onMarkNotDuplicates: (item: AttentionItem) => void;
  onMerged: (item: AttentionItem, result: { keptId: string; mergedId: string }) => void;
}> = {}) {
  const props = {
    item: dupItem,
    onOpenChange: vi.fn(),
    onOpenListing: vi.fn(),
    onMarkNotDuplicates: vi.fn(),
    onMerged: vi.fn(),
    ...overrides,
  };
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  await act(async () => {
    root.render(
      <QueryClientProvider client={client}>
        <DuplicateCompareDialog {...props} />
      </QueryClientProvider>,
    );
  });
  await settle();
  return props;
}

describe("duplicate key and reason helpers", () => {
  it("parses valid duplicate keys and rejects malformed or identical ones", () => {
    expect(parseDuplicatePairKey("duplicate:conv_1:conv_2")).toEqual(["conv_1", "conv_2"]);
    expect(parseDuplicatePairKey("still_listed:conv_1")).toBeNull();
    expect(parseDuplicatePairKey("duplicate:same:same")).toBeNull();
    expect(parseDuplicatePairKey("duplicate:onlyone")).toBeNull();
    expect(parseDuplicatePairKey("duplicate::conv_2")).toBeNull();
  });

  it("extracts match reasons even when the matched title contains parentheses", () => {
    expect(parseDuplicateReasons("Matches “Levi's 501 (Vintage)” (same photo, same sku)."))
      .toEqual(["Same photo", "Same SKU"]);
    expect(parseDuplicateReasons("Matches “Band Tee” (similar title, similar photo)."))
      .toEqual(["Similar title", "Cover photos look alike"]);
    expect(parseDuplicateReasons("Matches “Band Tee” (similar item).")).toEqual([]);
  });

  it("removes the merged pair and any other alert referencing the merged listing", () => {
    const home = {
      today: {
        date: "2026-11-22", timezone: "UTC", units_listed: 0, drafts_created: 0,
        units_sold: 0, revenue: 0, profit: null, profit_known: 0,
        shares_sent: 0, offers_sent: 0, automation_actions: 0,
      },
      goals: [],
      needs_attention: [
        dupItem,
        { ...dupItem, key: "duplicate:conv_b:conv_c" },
        { ...dupItem, key: "duplicate:conv_a:conv_c" },
      ],
      dismissed: [],
      resolved: [],
      counts: { active: 3, dismissed: 0, resolved: 0, by_kind: { duplicate_listing: 3 } },
    } satisfies HomeSummaryResponse;

    const patched = patchHomeAfterMerge(home, dupItem.key, "conv_b");
    expect(patched.needs_attention.map((entry) => entry.key)).toEqual(["duplicate:conv_a:conv_c"]);
    expect(patched.counts.active).toBe(1);
  });
});

describe("DuplicateCompareDialog", () => {
  it("renders both listings side by side with photos, details, and independent photo switching", async () => {
    await renderDialog();
    const dialog = document.body.querySelector('[role="dialog"]')!;
    expect(dialog).not.toBeNull();
    expect(dialog.textContent).toContain("Same photo");
    expect(dialog.textContent).toContain("Same SKU");
    expect(dialog.textContent).toContain("Levi's 501 Jeans");
    expect(dialog.textContent).toContain("Levi's 501 Straight Jeans (Vintage)");
    expect(dialog.textContent).toContain("Medium Wash");
    expect(dialog.textContent).toContain("32x30");
    expect(dialog.textContent).toContain("32x32");
    expect(dialog.textContent).toContain("eBay");
    expect(dialog.textContent).toContain("Poshmark");
    expect(dialog.textContent).toContain("1 / 2");

    const leftMainImg = dialog.querySelector<HTMLImageElement>('img[alt="Levi\'s 501 Jeans photo 1"]');
    expect(leftMainImg?.getAttribute("src")).toBe("/api/photos/pa1");

    const nextPhotoBtn = dialog.querySelector<HTMLButtonElement>('button[aria-label="Next photo for Levi\'s 501 Jeans"]');
    expect(nextPhotoBtn).not.toBeNull();
    await act(async () => {
      nextPhotoBtn!.click();
    });
    await settle();

    expect(dialog.textContent).toContain("2 / 2");
    const updatedImg = dialog.querySelector<HTMLImageElement>('img[alt="Levi\'s 501 Jeans photo 2"]');
    expect(updatedImg?.getAttribute("src")).toBe("/api/photos/pa2");
  });

  it("confirms merge inline without stacking a second modal, and surfaces merge conflicts", async () => {
    api.similarItems.merge.mockRejectedValueOnce(new Error("Both items have an eBay listing. Clear one of them, then merge."));
    const props = await renderDialog();
    const dialog = document.body.querySelector('[role="dialog"]')!;

    const keepLeft = dialog.querySelector<HTMLButtonElement>(
      'button[aria-label="Keep Levi\'s 501 Jeans and merge Levi\'s 501 Straight Jeans (Vintage) into it"]',
    )!;
    await act(async () => {
      keepLeft.click();
    });
    await settle();

    expect(dialog.textContent).toContain("Nothing is deleted or delisted.");
    const confirmBtn = [...dialog.querySelectorAll("button")].find((b) => b.textContent?.includes("Merge listings"))!;
    await act(async () => {
      confirmBtn.click();
    });
    await settle();

    expect(api.similarItems.merge).toHaveBeenCalledWith("conv_a", "conv_b");
    expect(props.onMerged).not.toHaveBeenCalled();
    expect(dialog.querySelector('[role="alert"]')?.textContent).toContain("Both items have an eBay listing");

    api.similarItems.merge.mockResolvedValueOnce({
      kept_id: "conv_a",
      merged_id: "conv_b",
      marketplaces: ["poshmark"],
      sales: 0,
      labels: [],
    });
    await act(async () => {
      confirmBtn.click();
    });
    await settle();

    expect(props.onMerged).toHaveBeenCalledWith(dupItem, { keptId: "conv_a", mergedId: "conv_b" });
  });

  it("supports opening either listing and marking the pair as not duplicates", async () => {
    const props = await renderDialog();
    const dialog = document.body.querySelector('[role="dialog"]')!;

    const openRight = dialog.querySelector<HTMLButtonElement>('button[aria-label="Open Levi\'s 501 Straight Jeans (Vintage)"]')!;
    await act(async () => {
      openRight.click();
    });
    expect(props.onOpenListing).toHaveBeenCalledWith("conv_b");

    const notDupBtn = [...dialog.querySelectorAll("button")].find((b) => b.textContent?.includes("Not duplicates"))!;
    await act(async () => {
      notDupBtn.click();
    });
    expect(props.onMarkNotDuplicates).toHaveBeenCalledWith(dupItem);
  });

  it("shows a retry state and disables merge when one listing fails to load", async () => {
    api.conversations.get.mockImplementation(async (id: string) => {
      if (id === "conv_b") throw new Error("Conversation not found");
      return {
        id: "conv_a",
        title: "Levi's 501 Jeans",
        status: "active",
        sku: "DNM-501",
        price: 48,
        created_at: "2026-11-10T10:00:00Z",
        updated_at: "2026-11-20T10:00:00Z",
        direct_marketplaces: [],
        vendoo_marketplaces: [],
      };
    });
    await renderDialog();
    const dialog = document.body.querySelector('[role="dialog"]')!;
    expect(dialog.textContent).toContain("Couldn't load this listing");
    expect(dialog.textContent).toContain("Conversation not found");
    const keepLeft = [...dialog.querySelectorAll("button")].find((b) => b.textContent?.includes("Keep this one"))!;
    expect(keepLeft.disabled).toBe(true);
  });

  it("surfaces 404 even when the sidebar conversations cache still has a stale entry", async () => {
    api.conversations.get.mockImplementation(async (id: string) => {
      if (id === "conv_b") throw new Error("Conversation not found");
      return {
        id: "conv_a",
        title: "Levi's 501 Jeans",
        status: "active",
        sku: "DNM-501",
        price: 48,
        created_at: "2026-11-10T10:00:00Z",
        updated_at: "2026-11-20T10:00:00Z",
        direct_marketplaces: [],
        vendoo_marketplaces: [],
      };
    });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    client.setQueryData(["conversations"], [
      { id: "conv_a", title: "Levi's 501 Jeans", status: "active", created_at: "2026-11-10T10:00:00Z", updated_at: "2026-11-20T10:00:00Z" },
      { id: "conv_b", title: "Deleted copy", status: "draft", created_at: "2026-11-18T10:00:00Z", updated_at: "2026-11-21T10:00:00Z" },
    ]);
    await act(async () => {
      root.render(
        <QueryClientProvider client={client}>
          <DuplicateCompareDialog
            item={dupItem}
            onOpenChange={vi.fn()}
            onOpenListing={vi.fn()}
            onMarkNotDuplicates={vi.fn()}
            onMerged={vi.fn()}
          />
        </QueryClientProvider>,
      );
    });
    await settle();

    const dialog = document.body.querySelector('[role="dialog"]')!;
    expect(dialog.textContent).toContain("Couldn't load this listing");
    const keepLeft = [...dialog.querySelectorAll("button")].find((b) => b.textContent?.includes("Keep this one"))!;
    expect(keepLeft.disabled).toBe(true);
  });

  it("does not display $0 for whitespace-only listing price and clears stale merge errors across pairs", async () => {
    api.conversations.get.mockImplementation(async (id: string) => ({
      id,
      title: id === "conv_a" ? "Item A" : id === "conv_b" ? "Item B" : "Item C",
      status: "draft",
      sku: null,
      price: null,
      created_at: "2026-11-10T10:00:00Z",
      updated_at: "2026-11-20T10:00:00Z",
      direct_marketplaces: [],
      vendoo_marketplaces: [],
    }));
    api.listings.get.mockImplementation(async (id: string) => ({
      conversation_id: id,
      current_revision_id: "r1",
      revision_count: 1,
      can_send: false,
      listing: { price: "   " },
    }));
    api.conversations.photos.mockResolvedValue([]);
    api.similarItems.merge.mockRejectedValueOnce(new Error("Both items have an eBay listing."));

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const renderWithItem = async (item: AttentionItem | null) => {
      await act(async () => {
        root.render(
          <QueryClientProvider client={client}>
            <DuplicateCompareDialog
              item={item}
              onOpenChange={vi.fn()}
              onOpenListing={vi.fn()}
              onMarkNotDuplicates={vi.fn()}
              onMerged={vi.fn()}
            />
          </QueryClientProvider>,
        );
      });
      await settle();
    };

    await renderWithItem(dupItem);
    const dialog = document.body.querySelector('[role="dialog"]')!;
    expect(dialog.textContent).not.toContain("$0");

    // Trigger merge failure on (conv_a, conv_b).
    const keepA = dialog.querySelector<HTMLButtonElement>('button[aria-label="Keep Item A and merge Item B into it"]')!;
    await act(async () => { keepA.click(); });
    await settle();
    const mergeBtn = [...dialog.querySelectorAll("button")].find((b) => b.textContent?.includes("Merge listings"))!;
    await act(async () => { mergeBtn.click(); });
    await settle();
    expect(dialog.querySelector('[role="alert"]')?.textContent).toContain("Both items have an eBay listing.");

    // Close via Not duplicates, then open a different pair sharing conv_a.
    const notDupBtn = [...dialog.querySelectorAll("button")].find((b) => b.textContent?.includes("Not duplicates"))!;
    await act(async () => { notDupBtn.click(); });
    await renderWithItem(null);
    await renderWithItem({ ...dupItem, key: "duplicate:conv_a:conv_c" });

    const nextDialog = document.body.querySelector('[role="dialog"]')!;
    expect(nextDialog.querySelector('[role="alert"]')).toBeNull();
    expect(nextDialog.textContent).not.toContain("Both items have an eBay listing.");
  });
});
