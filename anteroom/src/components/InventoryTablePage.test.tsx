// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, type ComponentProps } from "react";
import { createRoot } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { WorkspaceRuntimeProvider, type WorkspaceRuntime } from "../app/runtime";
import { InventoryTablePage } from "./InventoryTablePage";
import { getListingSearch, setListingSearch } from "./sidebar/listingSearch";
import {
  flushInventoryTableScroll,
  getInventoryTableScrollTop,
  resetInventoryTableForTest,
  setInventoryTableScrollTop,
} from "./inventoryTableState";
import type { Listing } from "./sidebar/listingShelves";

vi.mock("@tanstack/react-virtual", () => ({
  useVirtualizer: (options: { count: number; getItemKey?: (index: number) => string | number; estimateSize: () => number }) => {
    const size = options.estimateSize();
    return {
      getVirtualItems: () =>
        Array.from({ length: options.count }, (_, index) => ({
          key: options.getItemKey ? options.getItemKey(index) : index,
          index,
          start: index * size,
          size,
        })),
      getTotalSize: () => options.count * size,
      measure: () => {},
      measureElement: () => {},
    };
  },
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const RUNTIME: WorkspaceRuntime = {
  hosted: false,
  features: new Set(),
  views: new Set(["listings"]),
  marketplaceForms: new Set(),
  actionMarketplaces: new Set(),
};

function table(
  conversations: Listing[] | undefined,
  loadFailed = false,
  initialTab?: "overview" | "ebay" | "poshmark" | "mercari" | "depop" | "etsy",
) {
  return renderToStaticMarkup(
    <QueryClientProvider client={new QueryClient()}>
      <WorkspaceRuntimeProvider value={RUNTIME}>
        <InventoryTablePage conversations={conversations} loadFailed={loadFailed} initialTab={initialTab} onOpenListing={() => {}} />
      </WorkspaceRuntimeProvider>
    </QueryClientProvider>,
  );
}

const sampleListing: Listing = {
  id: "conv-1",
  title: "Vintage Denim Jacket",
  price: 42,
  status: "active",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-02T00:00:00Z",
};

const driftedListing: Listing = {
  ...sampleListing,
  id: "conv-drift",
  title: "Patagonia Fleece Pullover",
  price: 60,
  price_drift: [
    { marketplace: "poshmark", price: 60, expected: 68, source: "live" },
    { marketplace: "depop", price: 55, expected: 62, source: "live" },
  ],
};

function mockPhoneMedia(matches: boolean) {
  const original = window.matchMedia;
  Object.defineProperty(window, "matchMedia", {
    configurable: true,
    writable: true,
    value: (query: string) => ({
      matches: query.includes("max-width: 639.98px") ? matches : false,
      media: query,
      onchange: null,
      addEventListener: () => {},
      removeEventListener: () => {},
      addListener: () => {},
      removeListener: () => {},
      dispatchEvent: () => false,
    }),
  });
  return () => {
    Object.defineProperty(window, "matchMedia", {
      configurable: true,
      writable: true,
      value: original,
    });
  };
}

async function mountPage(props: ComponentProps<typeof InventoryTablePage>) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  client.setQueryData(["settings-pricing-rules"], { enabled: false });
  client.setQueryData(["settings-listing-warnings"], { missing_sku: false });
  client.setQueryData(["settings-marketplaces"], { selected: ["ebay", "poshmark", "mercari", "depop", "etsy"] });
  client.setQueryData(["settings-ui"], { listing_names: "title", label_colors: {} });
  client.setQueryData(["listing-readiness", ""], { listings: {} });
  if (props.conversations?.length) {
    client.setQueryData(
      ["listing-readiness", props.conversations.map((item) => item.id).join(",")],
      { listings: {} },
    );
  }
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await act(async () => {
    root.render(
      <QueryClientProvider client={client}>
        <WorkspaceRuntimeProvider value={RUNTIME}>
          <InventoryTablePage {...props} />
        </WorkspaceRuntimeProvider>
      </QueryClientProvider>,
    );
  });
  return {
    container,
    unmount: async () => {
      await act(async () => {
        root.unmount();
      });
      container.remove();
      client.clear();
    },
  };
}

afterEach(() => {
  setListingSearch("");
  resetInventoryTableForTest();
  document.body.innerHTML = "";
});

describe("InventoryTablePage", () => {
  it("shows placeholder rows, not an empty inventory, while loading", () => {
    const html = table(undefined);
    expect(html).toContain('aria-label="Loading listings"');
    expect(html).not.toContain("No listings yet");
    expect(html).toContain(">Active<");
    expect(html).not.toContain(">Open<");
    expect(html).not.toMatch(/tabular-nums">0</);
  });

  it("says the inventory could not load instead of loading forever", () => {
    const html = table(undefined, true);
    expect(html).toContain("Could not load listings");
    expect(html).not.toContain('aria-label="Loading listings"');
  });

  it("says the inventory is empty once it has loaded empty", () => {
    const html = table([]);
    expect(html).toContain("No listings yet");
    expect(html).not.toContain('aria-label="Loading listings"');
  });

  it.each([false, true])("marks a draft the seller put on hold, with its reason (phone=%s)", async (phone) => {
    const restoreMedia = mockPhoneMedia(phone);
    const held = { ...sampleListing, id: "conv-held", status: "draft", draft_hold_reason: "Needs model photo" };
    const view = await mountPage({ conversations: [held, { ...sampleListing, status: "draft" }], onOpenListing: () => {} });
    try {
      const drafts = [...view.container.querySelectorAll("button")].find((button) => button.textContent?.startsWith("Draft"));
      await act(async () => {
        drafts?.click();
      });
      const rows = [...view.container.querySelectorAll('[role="listitem"], [role="row"]')];
      const heldRow = rows.find((row) => row.textContent?.includes("Needs model photo"));
      expect(heldRow?.textContent).toContain("On hold");
      expect(rows.filter((row) => row.textContent?.includes("On hold"))).toHaveLength(1);
    } finally {
      await view.unmount();
      restoreMedia();
    }
  });

  it("renders Overview and marketplace sheet tabs", () => {
    const html = table([sampleListing]);
    expect(html).toContain('aria-label="Inventory views"');
    expect(html).toContain(">Overview<");
    expect(html).toContain(">eBay<");
    expect(html).toContain(">Poshmark<");
    expect(html).toContain(">Mercari<");
    expect(html).toContain(">Depop<");
    expect(html).toContain(">Etsy<");
  });

  it("renders the marketplace spreadsheet view when a marketplace tab is active", () => {
    const html = table([sampleListing], false, "depop");
    expect(html).toContain('aria-label="Depop inventory spreadsheet"');
    expect(html).toContain(">Category<");
    expect(html).toContain(">Package size<");
    expect(html).toContain("Vintage Denim Jacket");
  });

  it.each([
    { tab: "overview" as const, phone: false },
    { tab: "depop" as const, phone: false },
    { tab: "depop" as const, phone: true },
  ])(
    "renders the shared error alert with failure reason and Retry button on $tab (phone=$phone)",
    async ({ tab, phone }) => {
      const restoreMedia = mockPhoneMedia(phone);
      const onRetry = vi.fn();
      const view = await mountPage({
        conversations: undefined,
        loadFailed: true,
        loadError: "Database is temporarily unavailable",
        onRetry,
        initialTab: tab,
        onOpenListing: () => {},
      });
      try {
        const alert = view.container.querySelector('[role="alert"]');
        expect(alert).not.toBeNull();
        expect(alert?.textContent).toContain("Could not load listings: Database is temporarily unavailable");
        expect(view.container.textContent).not.toContain("Loading…");
        const retryButton = [...view.container.querySelectorAll("button")].find(
          (button) => button.textContent?.trim() === "Retry",
        );
        expect(retryButton).toBeDefined();
        expect(retryButton?.disabled).toBe(false);
        await act(async () => {
          retryButton?.click();
        });
        expect(onRetry).toHaveBeenCalledTimes(1);
      } finally {
        await view.unmount();
        restoreMedia();
      }
    },
  );

  it("disables Retry and shows Retrying… while a manual retry is in flight", async () => {
    const view = await mountPage({
      conversations: undefined,
      loadFailed: true,
      loadError: "Connection reset",
      retrying: true,
      onRetry: () => {},
      onOpenListing: () => {},
    });
    try {
      const retryButton = [...view.container.querySelectorAll("button")].find(
        (button) => button.textContent?.trim() === "Retrying…",
      );
      expect(retryButton).toBeDefined();
      expect(retryButton?.disabled).toBe(true);
    } finally {
      await view.unmount();
    }
  });

  it("renders a stacked list instead of a fixed-width table on phones", async () => {
    const restoreMedia = mockPhoneMedia(true);
    const view = await mountPage({
      conversations: [sampleListing],
      onOpenListing: () => {},
    });
    try {
      expect(view.container.querySelector('[role="table"][aria-label="Inventory"]')).toBeNull();
      const list = view.container.querySelector('[role="list"][aria-label="Inventory"]');
      expect(list).not.toBeNull();
      expect(list?.querySelectorAll('[role="listitem"]').length).toBe(1);
      expect(list?.textContent).toContain("Vintage Denim Jacket");
      expect(list?.textContent).toContain("$42");
      expect(list?.querySelector('button[aria-label*="on eBay:"]')).not.toBeNull();
    } finally {
      await view.unmount();
      restoreMedia();
    }
  });

  it.each([false, true])(
    "shows a marketplace's quantity beside its status when it differs from General (phone=%s)",
    async (phone) => {
      const restoreMedia = mockPhoneMedia(phone);
      const quantityListing: Listing = {
        ...sampleListing,
        id: "conv-quantity",
        title: "Three Tees",
        quantity: 3,
        direct_marketplaces: ["ebay", "poshmark"],
        direct_records: {
          ebay: { state: "published", listing_url: null, failed: false, fields: 0, quantity: 3 },
          poshmark: { state: "published", listing_url: null, failed: false, fields: 0, quantity: 1 },
        },
      };
      const view = await mountPage({
        conversations: [quantityListing],
        onOpenListing: () => {},
      });
      try {
        expect(view.container.textContent).toContain("Qty 1");
        expect(view.container.textContent).not.toContain("Qty 3");
        expect(view.container.querySelector('[data-quantity-differs="true"]')?.textContent).toBe("Qty 1");
        const poshCell = view.container.querySelector('button[aria-label*="Three Tees on Poshmark"]');
        expect(poshCell?.getAttribute("aria-label")).toContain("Qty 1 on Poshmark, item quantity 3");
        if (!phone) expect(poshCell?.getAttribute("title")).toContain("Qty 1 on Poshmark, item quantity 3");
      } finally {
        await view.unmount();
        restoreMedia();
      }
    },
  );

  it.each([false, true])(
    "opens a tap-accessible popover with price drift details without opening the listing (phone=%s)",
    async (phone) => {
      const restoreMedia = mockPhoneMedia(phone);
      const onOpenListing = vi.fn();
      const view = await mountPage({
        conversations: [driftedListing],
        onOpenListing,
      });
      try {
        const trigger = [...view.container.querySelectorAll("button")].find(
          (button) => button.textContent?.includes("Price inconsistency"),
        );
        expect(trigger).toBeDefined();
        expect(trigger?.closest("button")).toBe(trigger);
        expect(trigger?.getAttribute("title")).toBeNull();

        await act(async () => {
          trigger?.click();
        });
        expect(onOpenListing).not.toHaveBeenCalled();
        const popup = document.querySelector('[data-slot="popover-popup"]');
        expect(popup).not.toBeNull();
        expect(popup?.textContent).toContain("Poshmark");
        expect(popup?.textContent).toContain("$60");
        expect(popup?.textContent).toContain("$68");
        expect(popup?.textContent).toContain("Depop");
        expect(popup?.textContent).toContain("$62");
      } finally {
        await view.unmount();
        restoreMedia();
      }
    },
  );

  it("filters the inventory table by multiple Not listed on marketplaces and Needs action", async () => {
    const ebayPoshOnly: Listing = {
      ...sampleListing,
      id: "conv-ep",
      title: "eBay Poshmark Jacket",
      direct_marketplaces: ["ebay", "poshmark"],
      direct_records: {
        ebay: { state: "published", listing_url: null, failed: false, fields: 0 },
        poshmark: { state: "published", listing_url: null, failed: false, fields: 0 },
      },
    };
    const plusMercari: Listing = {
      ...sampleListing,
      id: "conv-epm",
      title: "Already On Mercari Coat",
      direct_marketplaces: ["ebay", "poshmark", "mercari"],
      direct_records: {
        ebay: { state: "published", listing_url: null, failed: false, fields: 0 },
        poshmark: { state: "published", listing_url: null, failed: false, fields: 0 },
        mercari: { state: "published", listing_url: null, failed: false, fields: 0 },
      },
    };
    const failedDepop: Listing = {
      ...sampleListing,
      id: "conv-failed",
      title: "Failed Depop Boots",
      direct_marketplaces: ["ebay"],
      direct_records: {
        ebay: { state: "published", listing_url: null, failed: false, fields: 0 },
        depop: { state: "not_saved", listing_url: null, failed: true, fields: 0 },
      },
    };
    const view = await mountPage({
      conversations: [ebayPoshOnly, plusMercari, failedDepop],
      onOpenListing: () => {},
    });
    try {
      const filtersButton = [...view.container.querySelectorAll("button")].find(
        (button) => button.getAttribute("aria-label") === "Filters",
      );
      expect(filtersButton).toBeDefined();
      await act(async () => {
        filtersButton?.click();
      });

      const notListedMercari = document.querySelector('[role="menuitemcheckbox"][aria-label^="Not listed on Mercari"]');
      const notListedDepop = document.querySelector('[role="menuitemcheckbox"][aria-label^="Not listed on Depop"]');
      expect(notListedMercari).not.toBeNull();
      expect(notListedDepop).not.toBeNull();

      await act(async () => {
        (notListedMercari as HTMLElement).click();
      });
      await act(async () => {
        (notListedDepop as HTMLElement).click();
      });
      // Both ebayPoshOnly and failedDepop are missing from Mercari AND Depop; plusMercari is hidden.
      expect(view.container.textContent).toContain("eBay Poshmark Jacket");
      expect(view.container.textContent).toContain("Failed Depop Boots");
      expect(view.container.textContent).not.toContain("Already On Mercari Coat");

      // Turn on Needs action to isolate only the item that failed to list on Depop.
      const needsActionItem = [...document.querySelectorAll('[role="menuitemcheckbox"]')].find(
        (item) => item.textContent?.includes("Needs action"),
      );
      expect(needsActionItem).not.toBeNull();
      await act(async () => {
        (needsActionItem as HTMLElement).click();
      });
      expect(view.container.textContent).toContain("Failed Depop Boots");
      expect(view.container.textContent).not.toContain("eBay Poshmark Jacket");

      // Active filters show as removable chips under the status tabs; removing Needs action brings back the first item.
      const chipGroup = view.container.querySelector('[role="group"][aria-label="Active filters"]');
      expect(chipGroup).not.toBeNull();
      expect(chipGroup?.textContent).toContain("Not listed on Mercari");
      expect(chipGroup?.textContent).toContain("Not listed on Depop");
      expect(chipGroup?.textContent).toContain("Needs action");
      const removeNeedsAction = chipGroup?.querySelector<HTMLButtonElement>(
        'button[aria-label="Remove Needs action filter"]',
      );
      expect(removeNeedsAction).not.toBeNull();
      await act(async () => {
        removeNeedsAction?.click();
      });
      expect(view.container.textContent).toContain("eBay Poshmark Jacket");
      expect(view.container.textContent).not.toContain("Already On Mercari Coat");

      // Clear all restores every listing and removes the chip bar.
      const clearAll = [...(chipGroup?.querySelectorAll("button") ?? [])].find(
        (button) => button.textContent?.trim() === "Clear all",
      );
      expect(clearAll).toBeDefined();
      await act(async () => {
        clearAll?.click();
      });
      expect(view.container.querySelector('[role="group"][aria-label="Active filters"]')).toBeNull();
      expect(view.container.textContent).toContain("Already On Mercari Coat");
    } finally {
      await view.unmount();
    }
  });

  it.each([
    { tab: "overview" as const, phone: false },
    { tab: "overview" as const, phone: true },
    { tab: "depop" as const, phone: false },
  ])(
    "names active filters and search in the empty state with a Clear filters button on $tab (phone=$phone)",
    async ({ tab, phone }) => {
      const restoreMedia = mockPhoneMedia(phone);
      const view = await mountPage({
        conversations: [sampleListing],
        initialTab: tab,
        onOpenListing: () => {},
      });
      try {
        const filtersButton = [...view.container.querySelectorAll("button")].find(
          (button) => button.getAttribute("aria-label") === "Filters",
        );
        await act(async () => {
          filtersButton?.click();
        });
        const favoritesItem = [...document.querySelectorAll('[role="menuitemcheckbox"]')].find(
          (item) => item.textContent?.includes("Favorites"),
        );
        expect(favoritesItem).toBeDefined();
        await act(async () => {
          (favoritesItem as HTMLElement).click();
        });
        await act(async () => {
          setListingSearch("Cashmere");
        });

        expect(view.container.textContent).toContain('No matching listings for "Cashmere" with Favorites.');
        const clearFilters = [...view.container.querySelectorAll("button")].find(
          (button) => button.textContent?.trim() === "Clear filters",
        );
        expect(clearFilters).toBeDefined();
        await act(async () => {
          clearFilters?.click();
        });

        expect(getListingSearch()).toBe("");
        expect(view.container.querySelector('[role="group"][aria-label="Active filters"]')).toBeNull();
        expect(view.container.textContent).toContain("Vintage Denim Jacket");
      } finally {
        await view.unmount();
        restoreMedia();
      }
    },
  );

  it("remembers status, filters, sort, search and scroll after unmounting", async () => {
    const soldFavorite: Listing = {
      ...sampleListing,
      id: "sold-favorite",
      title: "Alpha Rain Jacket",
      status: "sold",
      favorite: true,
    };
    const soldPlain: Listing = {
      ...sampleListing,
      id: "sold-plain",
      title: "Beta Rain Jacket",
      status: "sold",
      favorite: false,
    };
    const activeFavorite: Listing = {
      ...sampleListing,
      id: "active-favorite",
      title: "Gamma Rain Jacket",
      status: "active",
      favorite: true,
    };
    const conversations = [soldFavorite, soldPlain, activeFavorite];
    const first = await mountPage({ conversations, onOpenListing: () => {} });
    const statusButton = () =>
      [...first.container.querySelectorAll("button")].find((button) => button.textContent?.trim().startsWith("Sold")) as HTMLButtonElement;
    try {
      await act(async () => {
        statusButton().click();
      });

      const filtersButton = [...first.container.querySelectorAll("button")].find(
        (button) => button.getAttribute("aria-label") === "Filters",
      );
      await act(async () => {
        filtersButton?.click();
      });
      const favoritesItem = [...document.querySelectorAll('[role="menuitemcheckbox"]')].find(
        (item) => item.textContent?.includes("Favorites"),
      );
      await act(async () => {
        (favoritesItem as HTMLElement).click();
      });
      expect(first.container.textContent).toContain("Alpha Rain Jacket");
      expect(first.container.textContent).not.toContain("Beta Rain Jacket");
      expect(first.container.textContent).not.toContain("Gamma Rain Jacket");

      const sortTrigger = first.container.querySelector('button[aria-label="Sort listings"]') as HTMLButtonElement;
      await act(async () => {
        sortTrigger.click();
      });
      const sortOption = [...document.querySelectorAll('[role="option"]')].find(
        (item) => item.textContent?.trim() === "Alphabetical (A-Z)",
      );
      expect(sortOption).toBeDefined();
      await act(async () => {
        (sortOption as HTMLElement).click();
      });

      await act(async () => {
        setListingSearch("Rain Jacket");
      });

      await act(async () => {
        setInventoryTableScrollTop(240);
      });
      expect(getInventoryTableScrollTop()).toBe(240);
    } finally {
      await first.unmount();
    }

    const second = await mountPage({ conversations, onOpenListing: () => {} });
    try {
      const restoredStatus = [...second.container.querySelectorAll("button")].find(
        (button) => button.textContent?.trim().startsWith("Sold"),
      );
      expect(restoredStatus?.getAttribute("aria-pressed")).toBe("true");
      const filters = [...second.container.querySelectorAll("button")].find(
        (button) => button.getAttribute("aria-label")?.startsWith("Filters, 1 on"),
      );
      expect(filters).toBeDefined();
      expect(second.container.querySelector('[role="group"][aria-label="Active filters"]')?.textContent)
        .toContain("Favorites");
      expect(second.container.querySelector('button[aria-label="Sort listings"]')?.textContent)
        .toContain("Alphabetical (A-Z)");
      const search = second.container.querySelector('input[type="search"]') as HTMLInputElement;
      expect(search.value).toBe("Rain Jacket");
      expect(second.container.textContent).toContain("Alpha Rain Jacket");
      expect(second.container.textContent).not.toContain("Beta Rain Jacket");
      expect(second.container.textContent).not.toContain("Gamma Rain Jacket");
      const restoredTable = second.container.querySelector('[role="table"][aria-label="Inventory"]') as HTMLDivElement;
      expect(restoredTable.scrollTop).toBe(240);
    } finally {
      await second.unmount();
    }
  });

  it("keeps the table scroll in memory even when storage is unavailable", async () => {
    const setItem = vi.fn(() => { throw new Error("Storage blocked"); });
    vi.stubGlobal("sessionStorage", { setItem });
    try {
      setInventoryTableScrollTop(120);
      flushInventoryTableScroll();
      expect(setItem).toHaveBeenCalledWith(expect.stringContaining("inventoryTableScroll"), "120");
      expect(getInventoryTableScrollTop()).toBe(120);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("shows Create a listing and Import existing listings actions when inventory is empty", async () => {
    const onCreateListing = vi.fn();
    const onImportListings = vi.fn();
    const view = await mountPage({
      conversations: [],
      onOpenListing: () => {},
      onCreateListing,
      onImportListings,
    });
    try {
      const createBtn = [...view.container.querySelectorAll("button")].find(
        (button) => button.textContent?.includes("Create a listing"),
      );
      const importBtn = [...view.container.querySelectorAll("button")].find(
        (button) => button.textContent?.includes("Import existing listings"),
      );
      expect(createBtn).toBeDefined();
      expect(importBtn).toBeDefined();
      await act(async () => { createBtn?.click(); });
      await act(async () => { importBtn?.click(); });
      expect(onCreateListing).toHaveBeenCalledOnce();
      expect(onImportListings).toHaveBeenCalledOnce();
    } finally {
      await view.unmount();
    }
  });
});
