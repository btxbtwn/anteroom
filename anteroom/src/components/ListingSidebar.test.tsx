// @vitest-environment happy-dom
import { act, type ComponentProps } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, expect, it, vi } from "vitest";
import { WorkspaceRuntimeProvider, desktopRuntime } from "../app/runtime";
import { ListingSidebar } from "./ListingSidebar";
import { DEFAULT_LISTING_FILTERS } from "./inventoryFilters";
import { setSidebarFilters, syncFollowedListing } from "./sidebar/sidebarFilters";
import type { ListingFilters } from "./ListingFilters";
import type { VirtualListingList } from "./sidebar/VirtualListingList";
import { getListingSearch, setListingSearch } from "./sidebar/listingSearch";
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
  <output>{p.filters.status} labels:{p.labelCounts?.test || 0}</output>
</div> }));
const noop = () => {};
const container = document.createElement("div");
document.body.append(container);
let root = createRoot(container);
afterEach(async () => {
  queriedKeys.length = 0;
  setListingSearch("");
  setSidebarFilters(DEFAULT_LISTING_FILTERS);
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
async function pick(status: string) {
  const button = [...container.querySelectorAll("button")].find(b => b.textContent?.startsWith(`${status}:`))!;
  await act(() => button.click());
}
const draft = { id: "one", title: "Test listing", status: "draft", vendoo_labels: ["test"] };
it("follows the same listing again after it closes", async () => {
  await render({ conversations: [draft] });
  await render({ conversations: [draft], selectedConvId: null });
  await pick("active");
  await render({ conversations: [draft] });
  expect(container.querySelector("output")?.textContent).toBe("draft labels:1");
});
it("keeps counts, facets and nonempty state with a retained row", async () => {
  await render({ conversations: [draft] });
  await render({ conversations: [{ ...draft, status: "active" }] });
  expect(container.textContent).toContain("draft:1active:0sold:0");
  expect(container.querySelector("output")?.textContent).toBe("draft labels:1");
  expect(container.textContent).toContain("one");
  expect(container.textContent).not.toContain("No draft listings");
  await pick("active");
  expect(container.textContent).toContain("draft:0active:1sold:0");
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
it("preserves select mode when hidden and reopened", async () => {
  await act(() => root.render(
    <WorkspaceRuntimeProvider value={desktopRuntime}>
      <ListingSidebar {...base} conversations={[draft]} hidden={false} />
    </WorkspaceRuntimeProvider>,
  ));
  const selectButton = () => container.querySelector('button[aria-label="Select listings"], button[aria-label="Stop selecting"]') as HTMLButtonElement;
  expect(selectButton().getAttribute("aria-pressed")).toBe("false");
  await act(() => selectButton().click());
  expect(selectButton().getAttribute("aria-pressed")).toBe("true");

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
