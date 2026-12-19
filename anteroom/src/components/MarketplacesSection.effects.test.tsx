// @vitest-environment happy-dom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import type { NativeDrafts, PreflightGap } from "../api/nativeMarketplaces";
import { desktopRuntime, WorkspaceRuntimeProvider } from "../app/runtime";
import { MarketplacesLayout, MarketplacesSection, invalidateMarketplaceAction, useReportFixTargets } from "./MarketplacesSection";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const { useQuery, useMutation, invalidateQueries, getQueryData } = vi.hoisted(() => ({
  useQuery: vi.fn(),
  useMutation: vi.fn(),
  invalidateQueries: vi.fn(),
  getQueryData: vi.fn(),
}));

vi.mock("@tanstack/react-query", async (original) => ({
  ...(await original<typeof import("@tanstack/react-query")>()),
  useQuery,
  useMutation,
  useQueryClient: () => ({ getQueryData, invalidateQueries, setQueryData: vi.fn(), getQueryCache: () => ({ findAll: () => [] }) }),
}));

let queryUpdatedAt = 1;

function mockQueries(drafts: NativeDrafts, gaps: PreflightGap[] = [], marketplace: "depop" | "ebay" = "depop") {
  useQuery.mockImplementation(({ queryKey }: { queryKey: string[] }) => {
    const result = queryKey[0] === "native-marketplaces"
      ? { data: drafts, error: null, isError: false, isPending: false }
      : queryKey[0] === "marketplace-listings"
        ? { data: {}, error: null, isPending: false }
        : queryKey[0] === "etsy-listing-defaults"
          ? { data: {}, isSuccess: true, isPending: false }
          : queryKey[0] === "native-preflight"
            ? { data: { marketplaces: { [marketplace]: { gaps, missing: [] } } }, isPending: false, isPlaceholderData: false, isFetching: false, isError: false }
            : { data: { shipping: [], processing: [] }, isPending: false, error: null };
    return { ...result, dataUpdatedAt: queryUpdatedAt };
  });
  useMutation.mockReturnValue({ mutate: vi.fn(), isPending: false, error: null, variables: undefined });
}

describe("MarketplacesSection lifecycle effects", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    queryUpdatedAt = 1;
  });

  it.each(["depop", "mercari"] as const)("reconnects %s listing actions in Chrome", async (market) => {
    const name = market === "depop" ? "Depop" : "Mercari";
    mockQueries({ [market]: { state: "not_saved", error: `${name} asked to sign in again.`, error_code: "signed_out" } });
    getQueryData.mockReturnValueOnce({
      chrome_connected: true,
      sessions: { [market]: { state: "expired" } },
    });
    const chrome = vi.spyOn(api.marketplaceSessions, "connect").mockResolvedValue({ ok: true, signed_in: true });
    const cloud = vi.spyOn(api.cloudSessions, "connectToken").mockRejectedValue(new Error("Unexpected Cloud reconnect"));
    let action: Promise<unknown> | undefined;
    useMutation.mockImplementation(({ mutationFn }: { mutationFn: (variables: unknown) => Promise<unknown> }) => ({
      mutate: (variables: unknown) => { if (variables) action = mutationFn(variables); },
    }));
    const container = document.createElement("div");
    const root = createRoot(container);
    try {
      await act(() => root.render(
        <WorkspaceRuntimeProvider value={{ ...desktopRuntime, hosted: true, account: { id: "seller", email: "seller@example.test" } }}>
          <MarketplacesSection convId="item" revisionId="rev" title="Tee" disabled={false} etsyEligible selected={market} />
        </WorkspaceRuntimeProvider>,
      ));
      const button = [...container.querySelectorAll("button")].find(node => node.textContent === `Reconnect ${name}`);
      expect(button).toBeDefined();
      await act(async () => { button!.click(); await action; });
      expect(chrome).toHaveBeenCalledWith(market);
      expect(cloud).not.toHaveBeenCalled();
    } finally {
      await act(() => root.unmount());
      chrome.mockRestore();
      cloud.mockRestore();
    }
  });

  it("groups category aliases under one reachable Fix button and removes it when the target unmounts", async () => {
    const message = "Choose a Depop category.";
    mockQueries({ depop: { state: "not_saved", error: message } }, [
      { field: "direct_category_ids.depop", message, blocking: true },
      { field: "marketplace_category_ids.depop", message, blocking: true },
      { field: "listing", message: "Review the listing.", blocking: false },
    ]);
    const fields = [{ key: "direct_category_ids.depop", label: "Category" }];
    function Form() {
      useReportFixTargets("depop", fields);
      return null;
    }
    const onEditField = vi.fn();
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    const render = (showForm: boolean) => root.render(
      <MarketplacesLayout convId="item" revisionId="rev" title="Tee" disabled={false} etsyEligible selected="depop"
        ids={["depop"]} onSelect={() => {}} onEditField={onEditField}>
        {showForm && <Form />}
      </MarketplacesLayout>,
    );
    const fixButtons = () => [...container.querySelectorAll("button")].filter((button) => button.textContent?.startsWith("Fix "));
    try {
      await act(() => render(true));
      expect(fixButtons().map((button) => button.textContent)).toEqual(["Fix Category"]);
      expect(container.textContent?.split(message)).toHaveLength(2);
      const [button] = fixButtons();
      expect(document.getElementById(button.getAttribute("aria-describedby")!)?.textContent).toBe(message);
      await act(() => button.click());
      expect(onEditField).toHaveBeenCalledWith("direct_category_ids.depop", "depop");

      await act(() => render(false));
      expect(fixButtons()).toHaveLength(0);
      expect(container.textContent).toContain(message);
      expect(container.textContent).toContain("Review the listing.");
    } finally {
      await act(() => root.unmount());
      container.remove();
    }
  });

  it("invalidates native status only when revisionId changes on the same listing, not on unrelated re-renders or item switches", async () => {
    mockQueries({});
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    try {
      await act(() => root.render(
        <MarketplacesSection convId="item-1" revisionId="rev-1" title="Tee" disabled={false} etsyEligible selected="ebay" />,
      ));
      expect(invalidateQueries).not.toHaveBeenCalled();

      // Unrelated prop change (title) should not trigger invalidation.
      await act(() => root.render(
        <MarketplacesSection convId="item-1" revisionId="rev-1" title="Tee v2" disabled={false} etsyEligible selected="ebay" />,
      ));
      expect(invalidateQueries).not.toHaveBeenCalled();

      // Switching to another listing with a different revisionId should not spuriously invalidate.
      await act(() => root.render(
        <MarketplacesSection convId="item-2" revisionId="rev-9" title="Jacket" disabled={false} etsyEligible selected="ebay" />,
      ));
      expect(invalidateQueries).not.toHaveBeenCalled();

      // Saving a new revision on the same listing invalidates its native marketplace status once.
      await act(() => root.render(
        <MarketplacesSection convId="item-2" revisionId="rev-10" title="Jacket" disabled={false} etsyEligible selected="ebay" />,
      ));
      expect(invalidateQueries).toHaveBeenCalledTimes(1);
      expect(invalidateQueries).toHaveBeenCalledWith({ queryKey: ["native-marketplaces", "item-2"] });
    } finally {
      await act(() => root.unmount());
      container.remove();
    }
  });

  it("invalidates live listings and jobs when a running action finishes on the same listing, not when switching listings", async () => {
    const runningDrafts: NativeDrafts = { ebay: { state: "saving", running: true, revision_id: "rev-1" } };
    mockQueries(runningDrafts);
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    try {
      await act(() => root.render(
        <MarketplacesSection convId="item-1" revisionId="rev-1" title="Tee" disabled={false} etsyEligible selected="ebay" />,
      ));
      expect(invalidateQueries).not.toHaveBeenCalled();

      // Switching to an idle listing while item-1 was running must not invalidate item-2.
      mockQueries({});
      await act(() => root.render(
        <MarketplacesSection convId="item-2" revisionId="rev-2" title="Hat" disabled={false} etsyEligible selected="ebay" />,
      ));
      expect(invalidateQueries).not.toHaveBeenCalled();

      // Start running on item-2, then finish on item-2 -> invalidates live listings + jobs once.
      mockQueries({ mercari: { state: "saving", running: true, revision_id: "rev-2" } });
      await act(() => root.render(
        <MarketplacesSection convId="item-2" revisionId="rev-2" title="Hat" disabled={false} etsyEligible selected="mercari" />,
      ));
      expect(invalidateQueries).not.toHaveBeenCalled();

      mockQueries({ mercari: { state: "draft", running: false, revision_id: "rev-2" } });
      await act(() => root.render(
        <MarketplacesSection convId="item-2" revisionId="rev-2" title="Hat" disabled={false} etsyEligible selected="mercari" />,
      ));
      expect(invalidateQueries).toHaveBeenCalledWith({ queryKey: ["marketplace-listings", "item-2"] });
      expect(invalidateQueries).toHaveBeenCalledWith({ queryKey: ["jobs", "item-2"] });
    } finally {
      await act(() => root.unmount());
      container.remove();
    }
  });

  it("shows a listing-field issue only in the upper review header with Fix with Ant beside Fix <field>", async () => {
    const gapMessage = "eBay needs Outer Shell Material.";
    const ebayMessage = "The item specific Outer Shell Material is missing. Add Outer Shell Material to this listing, enter a valid value, and then try again.";
    mockQueries(
      {
        ebay: {
          state: "not_saved",
          error: gapMessage,
          error_code: "missing_fields",
          error_fields: [{ field: "ebay_specifics.category_specifics.Outer Shell Material", message: gapMessage }],
          marketplace_message: ebayMessage,
        },
      },
      [{ field: "ebay_specifics.category_specifics.Outer Shell Material", message: gapMessage, blocking: true }],
      "ebay",
    );
    const fields = [{ key: "ebay_specifics.Outer Shell Material", label: "Outer Shell Material" }];
    function Form() {
      useReportFixTargets("ebay", fields);
      return null;
    }
    const onEditField = vi.fn();
    const onAskChat = vi.fn();
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    try {
      await act(() => root.render(
        <MarketplacesLayout convId="item" revisionId="rev" title="Jacket" disabled={false} etsyEligible selected="ebay"
          ids={["ebay"]} onSelect={() => {}} onEditField={onEditField} onAskChat={onAskChat}>
          <Form />
        </MarketplacesLayout>,
      ));
      const reviewHeader = container.querySelector('section[aria-label="eBay validation"]');
      const lowerCard = container.querySelector('section[data-marketplace-pane="ebay"]');
      expect(reviewHeader).not.toBeNull();
      expect(lowerCard).not.toBeNull();

      // The issue appears ONLY in the upper review header.
      expect(reviewHeader?.textContent).toContain("1 issue to review");
      expect(reviewHeader?.textContent).toContain(gapMessage);
      expect(reviewHeader?.textContent).toContain(`eBay said: ${ebayMessage}`);
      expect(lowerCard?.textContent).not.toContain("Outer Shell Material");
      expect(lowerCard?.textContent).not.toContain("eBay said:");
      expect(lowerCard?.textContent).not.toContain("Fix with Ant");

      // Fix with Ant sits right next to Fix Outer Shell Material inside the same issue row.
      const issueRow = reviewHeader?.querySelector("li");
      const rowButtons = [...(issueRow?.querySelectorAll("button") ?? [])].map((button) => button.textContent);
      expect(rowButtons).toEqual(["Fix Outer Shell Material", "Fix with Ant"]);

      // Clicking Fix with Ant sends the full refusal context to Ant.
      const fixWithAnt = [...(issueRow?.querySelectorAll("button") ?? [])].find((button) => button.textContent === "Fix with Ant");
      await act(() => fixWithAnt!.click());
      expect(onAskChat).toHaveBeenCalledTimes(1);
      expect(onAskChat.mock.calls[0]?.[0]).toContain("Outer Shell Material");
      expect(onAskChat.mock.calls[0]?.[0]).toContain(ebayMessage);
    } finally {
      await act(() => root.unmount());
      container.remove();
    }
  });

  it("places Fix with Ant next to each Fix <field> row and offers Fix all with Ant when multiple issues exist", async () => {
    mockQueries(
      {},
      [
        { field: "depop_specifics.size", message: "Choose a clothing size for this Depop category.", blocking: true },
        { field: "depop_specifics.parcelSize", message: "Depop needs a parcel size.", blocking: true },
      ],
      "depop",
    );
    const fields = [
      { key: "depop_specifics.size", label: "Size" },
      { key: "depop_specifics.parcelSize", label: "Package size" },
    ];
    function Form() {
      useReportFixTargets("depop", fields);
      return null;
    }
    const onEditField = vi.fn();
    const onAskChat = vi.fn();
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    try {
      await act(() => root.render(
        <MarketplacesLayout convId="item" revisionId="rev" title="Shirt" disabled={false} etsyEligible selected="depop"
          ids={["depop"]} onSelect={() => {}} onEditField={onEditField} onAskChat={onAskChat}>
          <Form />
        </MarketplacesLayout>,
      ));
      const reviewHeader = container.querySelector('section[aria-label="Depop validation"]');
      const rows = [...(reviewHeader?.querySelectorAll("li") ?? [])];
      expect(rows).toHaveLength(2);
      expect([...rows[0].querySelectorAll("button")].map((button) => button.textContent)).toEqual(["Fix Garment size", "Fix with Ant"]);
      expect([...rows[1].querySelectorAll("button")].map((button) => button.textContent)).toEqual(["Fix Package size", "Fix with Ant"]);

      const fixAll = [...(reviewHeader?.querySelectorAll("button") ?? [])].find((button) => button.textContent === "Fix all with Ant");
      expect(fixAll).toBeDefined();

      // Clicking row 1 Fix with Ant asks only about Size.
      const row1Ant = [...rows[0].querySelectorAll("button")].find((button) => button.textContent === "Fix with Ant")!;
      await act(() => row1Ant.click());
      expect(onAskChat).toHaveBeenLastCalledWith(expect.stringContaining("depop_specifics.size"));
      expect(onAskChat.mock.calls[onAskChat.mock.calls.length - 1]?.[0]).not.toContain("depop_specifics.parcelSize");

      // Clicking Fix all with Ant includes both fields.
      await act(() => fixAll!.click());
      const lastAllPrompt = onAskChat.mock.calls[onAskChat.mock.calls.length - 1]?.[0];
      expect(lastAllPrompt).toContain("depop_specifics.size");
      expect(lastAllPrompt).toContain("depop_specifics.parcelSize");
    } finally {
      await act(() => root.unmount());
      container.remove();
    }
  });

  it("keeps non-listing errors like signed_out in the marketplace card while offering Fix with Ant on preflight rows", async () => {
    mockQueries(
      { ebay: { state: "not_saved", error: "Reconnect eBay.", error_code: "signed_out" } },
      [{ field: "ebay_specifics.category_specifics.Color", message: "eBay needs Color.", blocking: true }],
      "ebay",
    );
    const fields = [{ key: "ebay_specifics.Color", label: "Color" }];
    function Form() {
      useReportFixTargets("ebay", fields);
      return null;
    }
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    try {
      await act(() => root.render(
        <MarketplacesLayout convId="item" revisionId="rev" title="Shirt" disabled={false} etsyEligible selected="ebay"
          ids={["ebay"]} onSelect={() => {}} onEditField={vi.fn()} onAskChat={vi.fn()}>
          <Form />
        </MarketplacesLayout>,
      ));
      const reviewHeader = container.querySelector('section[aria-label="eBay validation"]');
      const lowerCard = container.querySelector('section[data-marketplace-pane="ebay"]');
      const rowButtons = [...(reviewHeader?.querySelectorAll("li button") ?? [])].map((button) => button.textContent);
      expect(rowButtons).toEqual(["Fix Color", "Fix with Ant"]);
      expect(lowerCard?.textContent).toContain("Reconnect eBay");
      expect(lowerCard?.textContent).not.toContain("Fix with Ant");
    } finally {
      await act(() => root.unmount());
      container.remove();
    }
  });

  it("scopes per-row Fix with Ant to the selected field when a multi-field refusal is absorbed", async () => {
    mockQueries(
      {
        ebay: {
          state: "not_saved",
          error: "eBay needs Outer Shell Material and Color.",
          error_code: "missing_fields",
          error_fields: [
            { field: "ebay_specifics.category_specifics.Outer Shell Material", message: "eBay needs Outer Shell Material." },
            { field: "ebay_specifics.category_specifics.Color", message: "eBay needs Color." },
          ],
          marketplace_message: "Outer Shell Material and Color are missing.",
        },
      },
      [
        { field: "ebay_specifics.category_specifics.Outer Shell Material", message: "eBay needs Outer Shell Material.", blocking: true },
        { field: "ebay_specifics.category_specifics.Color", message: "eBay needs Color.", blocking: true },
      ],
      "ebay",
    );
    const fields = [
      { key: "ebay_specifics.Outer Shell Material", label: "Outer Shell Material" },
      { key: "ebay_specifics.Color", label: "Color" },
    ];
    function Form() {
      useReportFixTargets("ebay", fields);
      return null;
    }
    const onAskChat = vi.fn();
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    try {
      await act(() => root.render(
        <MarketplacesLayout convId="item" revisionId="rev" title="Jacket" disabled={false} etsyEligible selected="ebay"
          ids={["ebay"]} onSelect={() => {}} onEditField={vi.fn()} onAskChat={onAskChat}>
          <Form />
        </MarketplacesLayout>,
      ));
      const reviewHeader = container.querySelector('section[aria-label="eBay validation"]');
      const lowerCard = container.querySelector('section[data-marketplace-pane="ebay"]');
      expect(lowerCard?.textContent).not.toContain("Outer Shell Material");
      expect(lowerCard?.textContent).not.toContain("Color");

      const rows = [...(reviewHeader?.querySelectorAll("li") ?? [])];
      expect(rows).toHaveLength(2);
      const colorAnt = [...rows[1].querySelectorAll("button")].find((button) => button.textContent === "Fix with Ant")!;
      await act(() => colorAnt.click());
      const prompt = onAskChat.mock.calls[0]?.[0] as string;
      expect(prompt).toContain("Fix only Color");
      expect(prompt).toContain("leave other fields unchanged");
      expect(prompt).toContain("Fields: ebay_specifics.category_specifics.Color");
      expect(prompt).not.toContain("ebay_specifics.category_specifics.Outer Shell Material");
      expect(prompt).toContain("Context (eBay said): Outer Shell Material and Color are missing.");
    } finally {
      await act(() => root.unmount());
      container.remove();
    }
  });

  it("suppresses duplicate Edit <field> below on partial overlap while keeping uncovered fields editable", async () => {
    mockQueries(
      {
        ebay: {
          state: "not_saved",
          error: "eBay needs Outer Shell Material and Color.",
          error_code: "missing_fields",
          error_fields: [
            { field: "ebay_specifics.category_specifics.Outer Shell Material", message: "eBay needs Outer Shell Material." },
            { field: "ebay_specifics.category_specifics.Color", message: "eBay needs Color." },
          ],
          marketplace_message: "Outer Shell Material and Color are missing.",
        },
      },
      [{ field: "ebay_specifics.category_specifics.Outer Shell Material", message: "eBay needs Outer Shell Material.", blocking: true }],
      "ebay",
    );
    const fields = [{ key: "ebay_specifics.Outer Shell Material", label: "Outer Shell Material" }];
    function Form() {
      useReportFixTargets("ebay", fields);
      return null;
    }
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    try {
      await act(() => root.render(
        <MarketplacesLayout convId="item" revisionId="rev" title="Jacket" disabled={false} etsyEligible selected="ebay"
          ids={["ebay"]} onSelect={() => {}} onEditField={vi.fn()} onAskChat={vi.fn()}>
          <Form />
        </MarketplacesLayout>,
      ));
      const reviewHeader = container.querySelector('section[aria-label="eBay validation"]');
      const lowerCard = container.querySelector('section[data-marketplace-pane="ebay"]');
      expect(reviewHeader?.textContent).toContain("Fix Outer Shell Material");
      expect(lowerCard?.textContent).not.toContain("Edit Outer Shell Material");
      expect(lowerCard?.textContent).toContain("Edit Color");
    } finally {
      await act(() => root.unmount());
      container.remove();
    }
  });

  it.each([
    { view: "desktop", phone: false },
    { view: "narrow mobile", phone: true },
  ])("shows both Depop size blockers and clears each as it is saved and revalidated ($view)", async ({ phone }) => {
    const originalMatchMedia = window.matchMedia;
    Object.defineProperty(window, "matchMedia", {
      configurable: true,
      writable: true,
      value: (query: string) => ({
        matches: query.includes("max-width: 639.98px") ? phone : false,
        media: query,
        onchange: null,
        addEventListener: () => {},
        removeEventListener: () => {},
        addListener: () => {},
        removeListener: () => {},
        dispatchEvent: () => false,
      }),
    });
    const fields = [
      { key: "depop_specifics.parcelSize", label: "Package size" },
      { key: "depop_specifics.size", label: "Size" },
    ];
    function Form() {
      useReportFixTargets("depop", fields);
      return null;
    }
    const garmentMessage = "Depop does not offer garment size “40R” for this category. Choose a size Depop offers.";
    const parcelRefusal = "Depop needs a package size it offers for this item (it does not offer under_1lb)";
    const both = {
      drafts: { depop: {
        state: "not_saved", error: "Depop needs a package size and a garment size.", error_code: "missing_fields",
        error_fields: [
          { field: "depop_specifics.parcelSize", message: parcelRefusal },
          { field: "variants", message: garmentMessage },
        ],
        marketplace_message: "missing_fields: parcel_size, size",
      } } as NativeDrafts,
      gaps: [
        { field: "depop_specifics.parcelSize", message: 'Depop does not offer "under_1lb" as a parcel size.', blocking: true },
      ] as PreflightGap[],
    };
    const onlyGarment = {
      drafts: { depop: {
        state: "not_saved", error: garmentMessage, error_code: "missing_fields",
        error_fields: [{ field: "depop_specifics.size", message: garmentMessage }],
      } } as NativeDrafts,
      gaps: [] as PreflightGap[],
    };
    const clear = {
      drafts: { depop: { state: "not_saved" } } as NativeDrafts,
      gaps: [] as PreflightGap[],
    };
    const onEditField = vi.fn();
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    const show = async (scenario: typeof both, revisionId: string) => {
      mockQueries(scenario.drafts, scenario.gaps, "depop");
      await act(() => root.render(
        <MarketplacesLayout convId="item" revisionId={revisionId} title="Shirt" disabled={false} etsyEligible selected="depop"
          ids={["depop"]} onSelect={() => {}} onEditField={onEditField}>
          <Form />
        </MarketplacesLayout>,
      ));
    };
    const reviewHeader = () => container.querySelector('section[aria-label="Depop validation"]');
    const reviewRows = () => [...(reviewHeader()?.querySelectorAll("li") ?? [])];
    const reviewButtons = () => [...(reviewHeader()?.querySelectorAll("li button") ?? [])].map((button) => button.textContent);
    const statusTone = () => container.querySelector('section[data-marketplace-pane="depop"]')?.getAttribute("data-tone");
    try {
      await show(both, "rev-1");
      expect(reviewHeader()?.textContent).toContain("2 issues to review");
      expect(reviewRows()).toHaveLength(2);
      expect(reviewButtons()).toEqual(["Fix Package size", "Fix Garment size"]);
      expect(container.textContent).not.toContain("under_1lb");
      expect(reviewHeader()?.textContent).toContain("Medium (under 1 lb)");
      expect(reviewHeader()?.textContent).toContain("Garment size");
      const buttons = [...(reviewHeader()?.querySelectorAll<HTMLButtonElement>("li button") ?? [])];
      await act(() => buttons[0].click());
      expect(onEditField).toHaveBeenLastCalledWith("depop_specifics.parcelSize", "depop");
      await act(() => buttons[1].click());
      expect(onEditField).toHaveBeenLastCalledWith("depop_specifics.size", "depop");
      expect(statusTone()).toBe("failed");

      // A failed or invalid save keeps both warnings visible.
      await show(both, "rev-1");
      expect(reviewHeader()?.textContent).toContain("2 issues to review");
      expect(reviewButtons()).toEqual(["Fix Package size", "Fix Garment size"]);

      // Correcting Package size and revalidating leaves only Garment size.
      await show(onlyGarment, "rev-2");
      expect(reviewHeader()?.textContent).toContain("1 issue to review");
      expect(reviewRows()).toHaveLength(1);
      expect(reviewButtons()).toEqual(["Fix Garment size"]);
      expect(reviewHeader()?.textContent).not.toContain("Package size");
      expect(container.textContent).not.toContain("under_1lb");
      expect(statusTone()).toBe("failed");

      // Another failed or invalid save keeps the remaining warning.
      await show(onlyGarment, "rev-2");
      expect(reviewHeader()?.textContent).toContain("1 issue to review");
      expect(reviewButtons()).toEqual(["Fix Garment size"]);

      // Correcting Garment size clears the panel without marking the item listed.
      await show(clear, "rev-3");
      expect(reviewHeader()).toBeNull();
      expect(statusTone()).toBe("idle");
      expect(container.textContent).not.toContain(">Listed<");
      expect(container.querySelector('a[href*="depop.com/products/"]')).toBeNull();
    } finally {
      await act(() => root.unmount());
      container.remove();
      Object.defineProperty(window, "matchMedia", {
        configurable: true,
        writable: true,
        value: originalMatchMedia,
      });
    }
  });
});


describe("marketplace action invalidation", () => {
  it("skips inventory and home for reads, cancels, reconnects and failures; coalesces inventory on listings", async () => {
    const client = {
      invalidateQueries: vi.fn().mockResolvedValue(undefined),
      getQueryCache: () => ({ findAll: () => [] }),
    };
    const keys = { nativeKey: ["native-marketplaces", "item"], liveKey: ["marketplace-listings", "item"],
      historyKey: ["marketplace-history", "item"], convId: "item" };
    const calledWith = (key: string) => client.invalidateQueries.mock.calls
      .some(([options]) => JSON.stringify(options?.queryKey) === JSON.stringify([key]));

    client.invalidateQueries.mockClear();
    invalidateMarketplaceAction(client as never, keys, "check", false);
    expect(calledWith("conversations")).toBe(false);
    expect(calledWith("home")).toBe(false);

    client.invalidateQueries.mockClear();
    invalidateMarketplaceAction(client as never, keys, "cancel", false);
    expect(calledWith("conversations")).toBe(false);
    expect(calledWith("home")).toBe(false);

    client.invalidateQueries.mockClear();
    invalidateMarketplaceAction(client as never, keys, "update", true);
    expect(calledWith("conversations")).toBe(false);
    expect(calledWith("home")).toBe(false);

    client.invalidateQueries.mockClear();
    invalidateMarketplaceAction(client as never, keys, "reconnect", false);
    expect(calledWith("conversations")).toBe(false);
    expect(calledWith("home")).toBe(false);
    expect(calledWith("marketplace-sessions")).toBe(true);

    client.invalidateQueries.mockClear();
    invalidateMarketplaceAction(client as never, keys, "list", false);
    await Promise.resolve();
    expect(calledWith("conversations")).toBe(false);
    expect(calledWith("home")).toBe(false);
    expect(client.invalidateQueries.mock.calls.some(([options]) => typeof options?.predicate === "function")).toBe(false);

    client.invalidateQueries.mockClear();
    invalidateMarketplaceAction(client as never, keys, "reset", false);
    await Promise.resolve();
    await Promise.resolve();
    expect(calledWith("conversations")).toBe(false);
    expect(calledWith("home")).toBe(true);
    expect(client.invalidateQueries.mock.calls.some(([options]) => typeof options?.predicate === "function")).toBe(true);
  });
});


describe("marketplace action completion refresh", () => {
  it("refreshes inventory and home when the native poll sees a running action finish", async () => {
    mockQueries({ depop: { state: "publishing", running: true } });
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    try {
      await act(() => root.render(
        <MarketplacesSection convId="item" revisionId="rev" title="Tee" disabled={false} etsyEligible selected="depop" />,
      ));
      invalidateQueries.mockClear();
      mockQueries({ depop: { state: "published", running: false } });
      await act(() => root.render(
        <MarketplacesSection convId="item" revisionId="rev" title="Tee" disabled={false} etsyEligible selected="depop" />,
      ));
      await Promise.resolve();
      const calledWith = (key: string) => invalidateQueries.mock.calls
        .some(([options]) => JSON.stringify(options?.queryKey) === JSON.stringify([key]));
      expect(calledWith("home")).toBe(true);
      expect(calledWith("conversations")).toBe(false);
      expect(invalidateQueries.mock.calls.some(([options]) => typeof options?.predicate === "function")).toBe(true);
    } finally {
      await act(() => root.unmount());
      container.remove();
    }
  });
});


describe("marketplace action completion fallback", () => {
  it("refreshes inventory and home when the poll transitions settled-to-settled after a List", async () => {
    queryUpdatedAt = 1;
    mockQueries({ depop: { state: "published", job_id: "old-job" } });
    const mutations: Array<{ onMutate?: unknown; onSuccess?: (data: unknown, vars: unknown) => void; onSettled?: unknown }> = [];
    useMutation.mockImplementation((options) => {
      mutations.push(options);
      return { mutate: vi.fn(), isPending: false, error: null, variables: undefined };
    });
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    try {
      await act(() => root.render(
        <MarketplacesSection convId="item" revisionId="rev" title="Tee" disabled={false} etsyEligible selected="depop" />,
      ));
      const action = mutations.find((options) => options.onMutate && options.onSuccess && options.onSettled);
      expect(action).toBeDefined();
      await act(() => action!.onSuccess!({}, { marketplace: "depop", kind: "list" }));
      invalidateQueries.mockClear();
      queryUpdatedAt = Date.now() + 1000;
      mockQueries({ depop: { state: "published", job_id: "new-job" } });
      await act(() => root.render(
        <MarketplacesSection convId="item" revisionId="rev" title="Tee" disabled={false} etsyEligible selected="depop" />,
      ));
      await Promise.resolve();
      const calledWith = (key: string) => invalidateQueries.mock.calls
        .some(([options]) => JSON.stringify(options?.queryKey) === JSON.stringify([key]));
      expect(calledWith("home")).toBe(true);
      expect(calledWith("conversations")).toBe(false);
      expect(invalidateQueries.mock.calls.some(([options]) => typeof options?.predicate === "function")).toBe(true);
    } finally {
      await act(() => root.unmount());
      container.remove();
    }
  });
});
