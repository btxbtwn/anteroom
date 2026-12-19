// @vitest-environment happy-dom
import { act, type ComponentProps } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, expect, it, vi } from "vitest";
import { WorkspaceRuntimeProvider, desktopRuntime } from "../app/runtime";
import { ListingSidebar } from "./ListingSidebar";
import { getSidebarFilters, resetSidebarFiltersForTest, reloadSidebarFiltersForTest, syncFollowedListing } from "./sidebar/sidebarFilters";
import type { ListingFilters } from "./ListingFilters";
import type { VirtualListingList } from "./sidebar/VirtualListingList";
import { getListingSearch, reloadListingSearchForTest, setListingSearch } from "./sidebar/listingSearch";
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
const queriedKeys: unknown[][] = [];
vi.mock("@tanstack/react-query", () => ({
  useQuery: (options: { queryKey: unknown[] }) => {
    queriedKeys.push(options.queryKey);
    return { data: undefined };
  },
}));
vi.mock("./sidebar/BulkSelection", () => ({ BulkActionBar: () => null, BulkSelectionDialogs: () => null }));
vi.mock("./sidebar/VirtualListingList", () => ({ VirtualListingList: ({ rows, children }: ComponentProps<typeof VirtualListingList>) => <div>{rows.map(row => <span key={row.id}>{row.id}</span>)}{children}</div> }));
vi.mock("./ListingFilters", () => ({ ListingFilters: (p: ComponentProps<typeof ListingFilters>) => <div>
  {(["draft", "active", "sold"] as const).map(status => <button key={status} onClick={() => p.onChange({ ...p.filters, status })}>{status}:{p.counts?.[status] || 0}</button>)}
  <button type="button" onClick={() => p.onChange({ ...p.filters, favorites: true, notListedMarketplaces: ["mercari"] })}>apply-filters</button>
  <button type="button" onClick={() => p.onOpenChange?.(true)}>open-filters</button>
  <button type="button" onClick={() => p.onOpenChange?.(false)}>close-filters</button>
  <output data-status={p.filters.status} data-favorites={String(p.filters.favorites)} data-sort={p.filters.sort} data-labels={Object.keys(p.labelCounts || {}).length} data-label-options={(p.labels || []).join(",")}>{p.filters.status} labels:{p.labelCounts?.test || 0}</output>
</div> }));
const noop = () => {};
const container = document.createElement("div");
document.body.append(container);
let root = createRoot(container);
afterEach(async () => {
  queriedKeys.length = 0;
  setListingSearch("");
  resetSidebarFiltersForTest();
  syncFollowedListing(null, undefined);
  await act(() => root.unmount());
  root = createRoot(container);
});
const base: ComponentProps<typeof ListingSidebar> = {
  conversations: [], selectedConvId: "one", activeView: "listings", settingsSection: "general", creating: false,
  onSelect: noop, onDelete: noop, onCreate: noop,
  onToggleInventoryTable: noop, onCloseSettings: noop,
  onSettingsSectionChange: noop, onSettingsSearchResult: noop,
  bulk: { running: false } as ComponentProps<typeof ListingSidebar>["bulk"],
};
async function render(overrides: Partial<typeof base>) {
  await act(() => root.render(<WorkspaceRuntimeProvider value={{ hosted: false, features: new Set(), views: new Set(["listings"]), marketplaceForms: new Set(), actionMarketplaces: new Set() }}><ListingSidebar {...base} {...overrides} /></WorkspaceRuntimeProvider>));
}
function mockMobileMedia(matches: boolean) {
  const original = window.matchMedia;
  Object.defineProperty(window, "matchMedia", {
    configurable: true,
    writable: true,
    value: (query: string) => ({
      matches: query.includes("max-width: 900px") ? matches : false,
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
async function pick(status: string) {
  const button = [...container.querySelectorAll("button")].find(b => b.textContent?.startsWith(`${status}:`))!;
  await act(() => button.click());
}
async function openFilters() {
  const button = [...container.querySelectorAll("button")].find(b => b.textContent === "open-filters")!;
  await act(() => button.click());
}
const draft = { id: "one", title: "Test listing", status: "draft", vendoo_labels: ["test"] };
it("follows the same listing again after it closes", async () => {
  await render({ conversations: [draft] });
  await openFilters();
  await render({ conversations: [draft], selectedConvId: null });
  await pick("active");
  await render({ conversations: [draft] });
  expect(container.querySelector("output")?.textContent).toBe("draft labels:1");
});
it("keeps counts, facets and nonempty state with a retained row", async () => {
  await render({ conversations: [draft] });
  await openFilters();
  await render({ conversations: [{ ...draft, status: "active" }] });
  expect(container.textContent).toContain("draft:1active:0sold:0");
  expect(container.querySelector("output")?.textContent).toBe("draft labels:1");
  expect(container.textContent).toContain("one");
  expect(container.textContent).not.toContain("No draft listings");
  await pick("active");
  expect(container.textContent).toContain("draft:0active:1sold:0");
});
it("computes facet counts only while the filter menu is open and the sidebar is visible", async () => {
  await render({ conversations: [draft] });
  expect(container.querySelector("output")?.dataset.labels).toBe("0");
  await openFilters();
  expect(container.querySelector("output")?.textContent).toBe("draft labels:1");
  await render({ conversations: [draft], hidden: true });
  expect(container.querySelector("output")?.dataset.labels).toBe("0");
  await render({ conversations: [draft], hidden: false });
  expect(container.querySelector("output")?.textContent).toBe("draft labels:1");
  const close = [...container.querySelectorAll("button")].find(b => b.textContent === "close-filters")!;
  await act(() => close.click());
  expect(container.querySelector("output")?.dataset.labels).toBe("0");
});

it("counts labels on the current tab while keeping all label options during search", async () => {
  const activeLabeled = { id: "one", title: "Blue shirt", status: "active", vendoo_labels: ["summer"] };
  const activeUnlabeled = { id: "two", title: "Red shirt", status: "active", vendoo_labels: [] };
  const draftLabeled = { id: "three", title: "Draft shirt", status: "draft", vendoo_labels: ["summer"] };
  await render({ conversations: [activeLabeled, activeUnlabeled, draftLabeled], selectedConvId: null });
  await pick("active");
  await openFilters();
  const output = () => container.querySelector("output")!;
  expect(output().textContent).toBe("active labels:0");
  expect(output().dataset.labelOptions).toBe("summer");
  await act(async () => setListingSearch("red"));
  expect(output().dataset.labelOptions).toBe("summer");
  expect(output().textContent).toBe("active labels:0");
});

it("never renders Suggestions or queries /api/suggestions", async () => {
  await act(() => root.render(
    <WorkspaceRuntimeProvider value={desktopRuntime}>
      <ListingSidebar {...base} conversations={[draft]} />
    </WorkspaceRuntimeProvider>,
  ));
  expect(container.textContent).not.toContain("Suggestions");
  expect(queriedKeys.some((key) => key[0] === "suggestions")).toBe(false);
});
it("keeps the sidebar title out of the h1 on desktop", async () => {
  const restore = mockMobileMedia(false);
  try {
    await render({ conversations: [draft], selectedConvId: null });
    expect(container.querySelector("h1")).toBeNull();
    expect(container.querySelector(".sidebar-mobile-title")?.tagName).toBe("DIV");
  } finally {
    restore();
  }
});
it("uses the sidebar title as the one h1 on the phone inventory list", async () => {
  const restore = mockMobileMedia(true);
  try {
    await render({ conversations: [draft], selectedConvId: null, mobileOpen: true });
    expect(container.querySelector("h1.sidebar-mobile-title")?.textContent).toBe("Inventory");
    expect(container.querySelectorAll("h1")).toHaveLength(1);
  } finally {
    restore();
  }
});
it("preserves select mode when hidden and reopened", async () => {
  await act(() => root.render(
    <WorkspaceRuntimeProvider value={desktopRuntime}>
      <ListingSidebar {...base} conversations={[draft]} hidden={false} />
    </WorkspaceRuntimeProvider>,
  ));
  const selectButton = () => container.querySelector('button[aria-label="Select listings"], button[aria-label="Done selecting listings"]') as HTMLButtonElement;
  expect(selectButton().getAttribute("aria-pressed")).toBe("false");
  expect(selectButton().textContent).toBe("Select");
  await act(() => selectButton().click());
  expect(selectButton().getAttribute("aria-pressed")).toBe("true");
  expect(selectButton().textContent).toBe("Done");
  expect(selectButton().getAttribute("aria-label")).toContain("Done");

  await act(() => root.render(
    <WorkspaceRuntimeProvider value={desktopRuntime}>
      <ListingSidebar {...base} conversations={[draft]} hidden={true} />
    </WorkspaceRuntimeProvider>,
  ));
  expect(container.querySelector("aside#listings-sidebar")?.hasAttribute("hidden")).toBe(true);

  await act(() => root.render(
    <WorkspaceRuntimeProvider value={desktopRuntime}>
      <ListingSidebar {...base} conversations={[draft]} hidden={false} />
    </WorkspaceRuntimeProvider>,
  ));
  expect(container.querySelector("aside#listings-sidebar")?.hasAttribute("hidden")).toBe(false);
  expect(selectButton().getAttribute("aria-pressed")).toBe("true");
});
it("names active filters and search in the empty sidebar state and clears them from the button", async () => {
  await render({ conversations: [{ ...draft, status: "active" }], selectedConvId: null });
  const applyButton = [...container.querySelectorAll("button")].find((b) => b.textContent === "apply-filters")!;
  await act(async () => applyButton.click());
  expect(container.textContent).toContain("No matching listings for Favorites and Not listed on Mercari.");

  await act(async () => setListingSearch("Patagonia"));
  expect(container.textContent).toContain(
    'No matching listings for "Patagonia" with Favorites and Not listed on Mercari.',
  );

  const clearButton = [...container.querySelectorAll("button")].find((b) => b.textContent?.trim() === "Clear filters");
  expect(clearButton).toBeDefined();
  await act(async () => clearButton!.click());
  expect(getListingSearch()).toBe("");
  expect(container.textContent).toContain("one");
  expect(container.textContent).not.toContain("No matching listings");
});
it("shows the plain empty tab message without Clear filters when no filters or search are on", async () => {
  await render({ conversations: [draft], selectedConvId: null });
  await pick("sold");
  expect(container.textContent).toContain("No sold listings");
  expect([...container.querySelectorAll("button")].find((b) => b.textContent?.trim() === "Clear filters")).toBeUndefined();
});
it("keeps the tab, filters, sort and search when hidden, shown, and after a reload", async () => {
  await render({ conversations: [draft], selectedConvId: null });
  await pick("sold");
  const applyButton = [...container.querySelectorAll("button")].find((b) => b.textContent === "apply-filters")!;
  await act(async () => applyButton.click());
  await act(async () => setListingSearch("Patagonia"));

  const output = () => container.querySelector("output")!;
  const search = () => container.querySelector('input[type="search"]') as HTMLInputElement;
  expect(output().dataset.status).toBe("sold");
  expect(output().dataset.favorites).toBe("true");
  expect(search().value).toBe("Patagonia");

  await render({ conversations: [draft], selectedConvId: null, hidden: true });
  expect(container.querySelector("aside#listings-sidebar")?.hasAttribute("hidden")).toBe(true);
  expect(output().dataset.status).toBe("sold");
  expect(output().dataset.favorites).toBe("true");
  expect(search().value).toBe("Patagonia");

  await render({ conversations: [draft], selectedConvId: null, hidden: false });
  expect(output().dataset.status).toBe("sold");
  expect(output().dataset.favorites).toBe("true");
  expect(search().value).toBe("Patagonia");

  // A reload reloads the saved sidebar filters and search from session storage.
  await act(async () => {
    reloadSidebarFiltersForTest();
    reloadListingSearchForTest();
  });
  expect(output().dataset.status).toBe("sold");
  expect(output().dataset.favorites).toBe("true");
  expect(search().value).toBe("Patagonia");
  expect(getSidebarFilters().filters.notListedMarketplaces).toEqual(["mercari"]);
});
