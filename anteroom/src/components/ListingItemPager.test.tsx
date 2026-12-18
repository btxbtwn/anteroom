// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, type ComponentProps } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { registerUnsavedWork } from "../lib/unsavedWork";
import { DEFAULT_LISTING_FILTERS } from "./inventoryFilters";
import {
  adjacentListings,
  itemNavDirectionFromEvent,
  ListingItemPager,
  shouldIgnoreItemNavTarget,
} from "./ListingItemPager";
import { setListingSearch } from "./sidebar/listingSearch";
import type { Listing } from "./sidebar/listingShelves";
import { setSidebarFilters, syncFollowedListing } from "./sidebar/sidebarFilters";

const keyEvent = (
  overrides: Partial<
    Pick<KeyboardEvent, "key" | "metaKey" | "ctrlKey" | "altKey" | "shiftKey" | "defaultPrevented"> & {
      isComposing?: boolean;
    }
  >,
) => ({
  key: "j",
  metaKey: false,
  ctrlKey: false,
  altKey: false,
  shiftKey: false,
  defaultPrevented: false,
  isComposing: false,
  ...overrides,
});

describe("adjacentListings", () => {
  const rows = [{ id: "a" }, { id: "b" }, { id: "c" }];

  it("returns neighbors at the start, middle and end of the list", () => {
    expect(adjacentListings(rows, "a")).toEqual({ index: 0, total: 3, prevId: null, nextId: "b" });
    expect(adjacentListings(rows, "b")).toEqual({ index: 1, total: 3, prevId: "a", nextId: "c" });
    expect(adjacentListings(rows, "c")).toEqual({ index: 2, total: 3, prevId: "b", nextId: null });
  });

  it("handles a single item, missing item, or no selection", () => {
    expect(adjacentListings([{ id: "a" }], "a")).toEqual({ index: 0, total: 1, prevId: null, nextId: null });
    expect(adjacentListings(rows, "missing")).toEqual({ index: -1, total: 3, prevId: null, nextId: null });
    expect(adjacentListings(rows, null)).toEqual({ index: -1, total: 3, prevId: null, nextId: null });
  });
});

describe("itemNavDirectionFromEvent", () => {
  it("maps k / Alt+ArrowUp to previous and j / Alt+ArrowDown to next", () => {
    expect(itemNavDirectionFromEvent(keyEvent({ key: "k" }))).toBe("prev");
    expect(itemNavDirectionFromEvent(keyEvent({ key: "K" }))).toBe("prev");
    expect(itemNavDirectionFromEvent(keyEvent({ key: "j" }))).toBe("next");
    expect(itemNavDirectionFromEvent(keyEvent({ key: "J" }))).toBe("next");
    expect(itemNavDirectionFromEvent(keyEvent({ key: "ArrowUp", altKey: true }))).toBe("prev");
    expect(itemNavDirectionFromEvent(keyEvent({ key: "ArrowDown", altKey: true }))).toBe("next");
  });

  it("does not conflict with app shortcuts or other modifiers", () => {
    expect(itemNavDirectionFromEvent(keyEvent({ key: "j", metaKey: true }))).toBeNull();
    expect(itemNavDirectionFromEvent(keyEvent({ key: "j", ctrlKey: true }))).toBeNull();
    expect(itemNavDirectionFromEvent(keyEvent({ key: "k", metaKey: true }))).toBeNull();
    expect(itemNavDirectionFromEvent(keyEvent({ key: "k", ctrlKey: true }))).toBeNull();
    expect(itemNavDirectionFromEvent(keyEvent({ key: "j", shiftKey: true }))).toBeNull();
    expect(itemNavDirectionFromEvent(keyEvent({ key: "k", shiftKey: true }))).toBeNull();
    expect(itemNavDirectionFromEvent(keyEvent({ key: "ArrowUp" }))).toBeNull();
    expect(itemNavDirectionFromEvent(keyEvent({ key: "ArrowDown" }))).toBeNull();
    expect(itemNavDirectionFromEvent(keyEvent({ key: "ArrowLeft", altKey: true }))).toBeNull();
    expect(itemNavDirectionFromEvent(keyEvent({ key: "ArrowUp", altKey: true, shiftKey: true }))).toBeNull();
    expect(itemNavDirectionFromEvent(keyEvent({ key: "[" }))).toBeNull();
    expect(itemNavDirectionFromEvent(keyEvent({ key: "/" }))).toBeNull();
    expect(itemNavDirectionFromEvent(keyEvent({ key: "j", defaultPrevented: true }))).toBeNull();
    expect(itemNavDirectionFromEvent(keyEvent({ key: "j", isComposing: true }))).toBeNull();
    expect(itemNavDirectionFromEvent(keyEvent({ key: undefined as unknown as string }))).toBeNull();
  });
});

describe("shouldIgnoreItemNavTarget", () => {
  afterEach(() => {
    document.body.innerHTML = "";
  });

  it("ignores native form inputs and contenteditable editors", () => {
    for (const tag of ["input", "textarea", "select"] as const) {
      const el = document.createElement(tag);
      document.body.append(el);
      expect(shouldIgnoreItemNavTarget(el)).toBe(true);
    }

    const editable = document.createElement("div");
    editable.setAttribute("contenteditable", "true");
    const child = document.createElement("span");
    editable.append(child);
    document.body.append(editable);
    expect(shouldIgnoreItemNavTarget(editable)).toBe(true);
    expect(shouldIgnoreItemNavTarget(child)).toBe(true);

    const combobox = document.createElement("div");
    combobox.setAttribute("role", "combobox");
    document.body.append(combobox);
    expect(shouldIgnoreItemNavTarget(combobox)).toBe(true);
  });

  it("ignores when a visible dialog or modal is open, and allows regular targets otherwise", () => {
    const button = document.createElement("button");
    document.body.append(button);
    expect(shouldIgnoreItemNavTarget(button)).toBe(false);

    const dialog = document.createElement("div");
    dialog.setAttribute("role", "dialog");
    document.body.append(dialog);
    expect(shouldIgnoreItemNavTarget(button)).toBe(true);

    dialog.hidden = true;
    expect(shouldIgnoreItemNavTarget(button)).toBe(false);
  });
});

describe("ListingItemPager", () => {
  const container = document.createElement("div");
  document.body.append(container);
  let root = createRoot(container);
  let queryClient = new QueryClient();
  const cleanups: (() => void)[] = [];

  afterEach(async () => {
    while (cleanups.length) cleanups.pop()?.();
    setListingSearch("");
    setSidebarFilters(DEFAULT_LISTING_FILTERS);
    syncFollowedListing(null, undefined);
    document.querySelectorAll('[role="dialog"]').forEach((el) => el.remove());
    await act(() => root.unmount());
    root = createRoot(container);
    queryClient = new QueryClient();
  });

  const listings: Listing[] = [
    { id: "d1", title: "Alpha Jacket", status: "draft", price: 50, updated_at: "2026-11-30T12:00:00Z", vendoo_labels: ["outerwear"] },
    { id: "d2", title: "Beta Jeans", status: "draft", price: 30, updated_at: "2026-11-29T12:00:00Z", vendoo_labels: ["denim"] },
    { id: "d3", title: "Gamma Jacket", status: "draft", price: 80, updated_at: "2026-11-28T12:00:00Z", vendoo_labels: ["outerwear"] },
    { id: "a1", title: "Live Shirt", status: "active", price: 25, updated_at: "2026-11-30T13:00:00Z" },
  ];

  async function renderPager(props: ComponentProps<typeof ListingItemPager>) {
    await act(() =>
      root.render(
        <QueryClientProvider client={queryClient}>
          <ListingItemPager {...props} />
        </QueryClientProvider>,
      ),
    );
  }

  function prevButton() {
    return container.querySelector<HTMLButtonElement>('button[aria-label="Previous item"]');
  }

  function nextButton() {
    return container.querySelector<HTMLButtonElement>('button[aria-label="Next item"]');
  }

  it("steps through the current tab, disables at boundaries, and flushes unsaved work", async () => {
    setSidebarFilters({ ...DEFAULT_LISTING_FILTERS, status: "draft" });
    syncFollowedListing("d1", listings[0]);
    const calls: string[] = [];
    cleanups.push(
      registerUnsavedWork({
        pending: () => true,
        commit: () => calls.push("commit"),
      }),
    );

    await renderPager({
      conversations: listings,
      selectedConvId: "d1",
      active: true,
      variant: "desktop",
      onSelect: (id) => calls.push(`select:${id}`),
    });

    expect(container.textContent).toContain("1 / 3");
    expect(prevButton()?.disabled).toBe(true);
    expect(nextButton()?.disabled).toBe(false);

    await act(() => { nextButton()?.click(); });
    expect(calls).toEqual(["commit", "select:d2"]);

    // End of list disables Next and enables Previous
    syncFollowedListing("d3", listings[2]);
    await renderPager({
      conversations: listings,
      selectedConvId: "d3",
      active: true,
      variant: "desktop",
      onSelect: (id) => calls.push(`select:${id}`),
    });
    expect(container.textContent).toContain("3 / 3");
    expect(prevButton()?.disabled).toBe(false);
    expect(nextButton()?.disabled).toBe(true);
  });

  it("walks the sidebar's search, filters and sort order", async () => {
    // Search "jacket" matches only d1 and d3 in Draft tab
    setSidebarFilters({ ...DEFAULT_LISTING_FILTERS, status: "draft", sort: "price_desc" });
    setListingSearch("jacket");
    syncFollowedListing("d3", listings[2]);
    const selected: string[] = [];

    await renderPager({
      conversations: listings,
      selectedConvId: "d3",
      active: true,
      variant: "desktop",
      onSelect: (id) => selected.push(id),
    });

    // Sorted by price_desc: d3 ($80) then d1 ($50)
    expect(container.textContent).toContain("1 / 2");
    expect(prevButton()?.disabled).toBe(true);
    expect(nextButton()?.disabled).toBe(false);
    await act(() => { nextButton()?.click(); });
    expect(selected).toEqual(["d1"]);

    // Label filter also narrows the list
    setListingSearch("");
    setSidebarFilters({ ...DEFAULT_LISTING_FILTERS, status: "draft", labels: ["outerwear"], sort: "title_asc" });
    await renderPager({
      conversations: listings,
      selectedConvId: "d1",
      active: true,
      variant: "mobile",
      onSelect: (id) => selected.push(id),
    });
    expect(prevButton()?.disabled).toBe(true);
    expect(nextButton()?.disabled).toBe(false);
    await act(() => { nextButton()?.click(); });
    expect(selected).toEqual(["d1", "d3"]);
  });

  it("hides when inactive, when only one item matches, or when open item is not in the current list", async () => {
    setSidebarFilters({ ...DEFAULT_LISTING_FILTERS, status: "active" });
    syncFollowedListing("a1", listings[3]);
    await renderPager({
      conversations: listings,
      selectedConvId: "a1",
      active: true,
      variant: "desktop",
      onSelect: vi.fn(),
    });
    expect(prevButton()).toBeNull();
    expect(nextButton()).toBeNull();

    // Open draft d1, then switch sidebar to active tab -> d1 is not in active list
    setSidebarFilters({ ...DEFAULT_LISTING_FILTERS, status: "draft" });
    syncFollowedListing("d1", listings[0]);
    setSidebarFilters({ ...DEFAULT_LISTING_FILTERS, status: "active" });
    await renderPager({
      conversations: listings,
      selectedConvId: "d1",
      active: true,
      variant: "desktop",
      onSelect: vi.fn(),
    });
    expect(prevButton()).toBeNull();
  });

  it("keeps the open draft in the sequence after it goes live so Next still reaches the next draft", async () => {
    setSidebarFilters({ ...DEFAULT_LISTING_FILTERS, status: "draft" });
    syncFollowedListing("d1", listings[0]);
    const updated = [{ ...listings[0], status: "active" }, listings[1], listings[2]];
    const onSelect = vi.fn();

    await renderPager({
      conversations: updated,
      selectedConvId: "d1",
      active: true,
      variant: "desktop",
      onSelect,
    });

    expect(container.textContent).toContain("1 / 3");
    await act(() => { nextButton()?.click(); });
    expect(onSelect).toHaveBeenCalledWith("d2");
  });

  it("handles keyboard shortcuts and never hijacks inputs or open dialogs", async () => {
    setSidebarFilters({ ...DEFAULT_LISTING_FILTERS, status: "draft" });
    syncFollowedListing("d2", listings[1]);
    const selected: string[] = [];

    await renderPager({
      conversations: listings,
      selectedConvId: "d2",
      active: true,
      variant: "desktop",
      onSelect: (id) => selected.push(id),
    });

    // j / k / Alt+ArrowDown / Alt+ArrowUp work on document.body
    await act(() => {
      document.body.dispatchEvent(new KeyboardEvent("keydown", { key: "j", bubbles: true, cancelable: true }));
      document.body.dispatchEvent(new KeyboardEvent("keydown", { key: "k", bubbles: true, cancelable: true }));
      document.body.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", altKey: true, bubbles: true, cancelable: true }));
      document.body.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowUp", altKey: true, bubbles: true, cancelable: true }));
    });
    expect(selected).toEqual(["d3", "d1", "d3", "d1"]);

    // Typing inside an input or textarea is ignored
    const input = document.createElement("input");
    const textarea = document.createElement("textarea");
    document.body.append(input, textarea);
    await act(() => {
      input.dispatchEvent(new KeyboardEvent("keydown", { key: "j", bubbles: true, cancelable: true }));
      textarea.dispatchEvent(new KeyboardEvent("keydown", { key: "k", bubbles: true, cancelable: true }));
      document.body.dispatchEvent(new KeyboardEvent("keydown", { key: "j", metaKey: true, bubbles: true, cancelable: true }));
    });
    expect(selected).toEqual(["d3", "d1", "d3", "d1"]);
    input.remove();
    textarea.remove();

    // Open dialog blocks shortcuts
    const dialog = document.createElement("div");
    dialog.setAttribute("role", "dialog");
    document.body.append(dialog);
    await act(() => {
      document.body.dispatchEvent(new KeyboardEvent("keydown", { key: "j", bubbles: true, cancelable: true }));
    });
    expect(selected).toEqual(["d3", "d1", "d3", "d1"]);
    dialog.remove();

    // Inactive pager ignores shortcuts
    await renderPager({
      conversations: listings,
      selectedConvId: "d2",
      active: false,
      variant: "mobile",
      onSelect: (id) => selected.push(id),
    });
    await act(() => {
      document.body.dispatchEvent(new KeyboardEvent("keydown", { key: "j", bubbles: true, cancelable: true }));
    });
    expect(selected).toEqual(["d3", "d1", "d3", "d1"]);
  });
});
