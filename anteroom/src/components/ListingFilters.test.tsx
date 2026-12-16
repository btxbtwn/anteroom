// @vitest-environment happy-dom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ListingFilters } from "./ListingFilters";
import { DEFAULT_LISTING_FILTERS, type ListingFilters as Filters } from "./inventoryFilters";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function tabs(counts: Record<string, number> | null) {
  return renderToStaticMarkup(
    <ListingFilters filters={DEFAULT_LISTING_FILTERS} counts={counts} labels={[]} labelCounts={{}} marketplaces={[]}
      marketplaceCounts={{}} notListedCount={0} unsentCount={0} missingSaleCount={0} staleCounts={{}} onChange={() => {}} />,
  );
}

afterEach(() => {
  document.body.innerHTML = "";
});

describe("ListingFilters status tabs", () => {
  it("offers Draft, Active and Sold, opening on Active", () => {
    const html = tabs({ draft: 1, active: 3, sold: 12 });
    const names = [...html.matchAll(/role="tab"[^>]*aria-selected="(true|false)"[^>]*title="([^"]+)"/g)].map((match) => [match[2], match[1]]);
    expect(names).toEqual([["Draft · 1", "false"], ["Active · 3", "true"], ["Sold · 12", "false"]]);
    // A space between label and count makes the accessible name "Active 3".
    expect(html).toMatch(/>Active<\/span> <span[^>]*>3</);
    expect(html).not.toContain(">Open</span>");
    expect(html).not.toContain(">Failed</span>");
  });

  it("shows no counts until the inventory has loaded", () => {
    const html = tabs(null);
    expect(html).toContain('title="Active"');
    expect(html).not.toMatch(/tabular-nums[^>]*>0</);
    expect(html).not.toContain(" · 0");
  });

  it("moves across Draft, Active, and Sold tabs with arrow keys and roving tabIndex", async () => {
    const onChange = vi.fn();
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    try {
      await act(async () => {
        root.render(
          <ListingFilters
            filters={{ ...DEFAULT_LISTING_FILTERS, status: "active" }}
            counts={{ draft: 1, active: 3, sold: 2 }}
            labels={[]}
            labelCounts={{}}
            marketplaces={[]}
            marketplaceCounts={{}}
            notListedCount={0}
            unsentCount={0}
            missingSaleCount={0}
            staleCounts={{}}
            onChange={onChange}
          />,
        );
      });
      const tabButtons = [...container.querySelectorAll<HTMLButtonElement>('[role="tablist"] [role="tab"]')];
      expect(tabButtons.map((b) => b.tabIndex)).toEqual([-1, 0, -1]);

      await act(async () => {
        tabButtons[1]!.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true }));
      });
      expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ status: "sold" }));
      expect(document.activeElement).toBe(tabButtons[2]);

      await act(async () => {
        tabButtons[1]!.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowLeft", bubbles: true }));
      });
      expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ status: "draft" }));
      expect(document.activeElement).toBe(tabButtons[0]);

      await act(async () => {
        tabButtons[1]!.dispatchEvent(new KeyboardEvent("keydown", { key: "Home", bubbles: true }));
      });
      expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ status: "draft" }));

      await act(async () => {
        tabButtons[1]!.dispatchEvent(new KeyboardEvent("keydown", { key: "End", bubbles: true }));
      });
      expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ status: "sold" }));
    } finally {
      await act(async () => root.unmount());
      container.remove();
    }
  });
});

describe("ListingFilters active filter chips", () => {
  async function mountFilters(filters: Filters, onChange: (next: Filters) => void) {
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    await act(async () => {
      root.render(
        <ListingFilters
          filters={filters}
          counts={{ draft: 1, active: 3, sold: 2 }}
          labels={["Summer", "Consigned"]}
          labelCounts={{ summer: 2, consigned: 1 }}
          labelColors={{ Summer: "green" }}
          marketplaces={["ebay", "mercari"]}
          marketplaceCounts={{ ebay: 2, mercari: 1 }}
          notListedMarketplaces={["ebay", "mercari", "depop"]}
          notListedMarketplaceCounts={{ ebay: 1, mercari: 2, depop: 3 }}
          notListedCount={0}
          needsActionCount={1}
          favoriteCount={1}
          unsentCount={0}
          missingSaleCount={0}
          staleCounts={{ 30: 1, 60: 0, 90: 0 }}
          onChange={onChange}
        />,
      );
    });
    return {
      container,
      unmount: async () => {
        await act(async () => root.unmount());
        container.remove();
      },
    };
  }

  it("omits the chip bar when no filters are active", async () => {
    const view = await mountFilters(DEFAULT_LISTING_FILTERS, () => {});
    try {
      expect(view.container.querySelector('[role="group"][aria-label="Active filters"]')).toBeNull();
    } finally {
      await view.unmount();
    }
  });

  it("renders removable chips for active filters and removes one chip or clears all", async () => {
    const onChange = vi.fn();
    const activeFilters: Filters = {
      ...DEFAULT_LISTING_FILTERS,
      status: "draft",
      sort: "price_desc",
      favorites: true,
      notListedMarketplaces: ["mercari", "depop"],
      labels: ["Summer"],
      excludeLabels: ["Consigned"],
    };
    const view = await mountFilters(activeFilters, onChange);
    try {
      const group = view.container.querySelector('[role="group"][aria-label="Active filters"]');
      expect(group).not.toBeNull();
      expect(group?.textContent).toContain("Favorites");
      expect(group?.textContent).toContain("Not listed on Mercari");
      expect(group?.textContent).toContain("Not listed on Depop");
      expect(group?.textContent).toContain("Label: Summer");
      expect(group?.textContent).toContain("Exclude label: Consigned");

      const removeMercari = group?.querySelector<HTMLButtonElement>(
        'button[aria-label="Remove Not listed on Mercari filter"]',
      );
      expect(removeMercari).not.toBeNull();
      await act(async () => {
        removeMercari?.click();
      });
      expect(onChange).toHaveBeenLastCalledWith({
        ...activeFilters,
        notListedMarketplaces: ["depop"],
      });

      const clearAll = [...(group?.querySelectorAll("button") ?? [])].find(
        (button) => button.textContent?.trim() === "Clear all",
      );
      expect(clearAll).toBeDefined();
      await act(async () => {
        clearAll?.click();
      });
      expect(onChange).toHaveBeenLastCalledWith({
        ...DEFAULT_LISTING_FILTERS,
        status: "draft",
        sort: "price_desc",
      });
    } finally {
      await view.unmount();
    }
  });
});
