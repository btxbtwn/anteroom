// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, it, vi } from "vitest";
import { WorkspaceRuntimeProvider, type WorkspaceFeature } from "../../app/runtime";
import type { BulkRegenerate, BulkRegenerateRun } from "../useBulkRegenerate";
import type { ListingSelection } from "./useListingSelection";
import { BulkActionBar, BulkRunBanner } from "./BulkSelection";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function bar(hosted: boolean, edits = false, selected: string[] = ["coat"]) {
  const client = new QueryClient();
  client.setQueryData(["settings-ui"], { vendoo_enabled: !hosted });
  const content = <BulkActionBar bulk={{ run: null, running: false } as BulkRegenerate}
    selection={{ selectedIds: new Set(selected), regenerateIds: selected } as ListingSelection} eligibleIds={["coat", "hat"]} />;
  return renderToStaticMarkup(<QueryClientProvider client={client}>{hosted
    ? <WorkspaceRuntimeProvider value={{ hosted: true, features: new Set<WorkspaceFeature>(["bulk_actions", "bulk_copy", "bulk_markdowns", ...(edits ? ["bulk_edit" as const] : [])]), views: new Set(["listings"]), marketplaceForms: new Set(), actionMarketplaces: new Set() }}>{content}</WorkspaceRuntimeProvider>
    : content}</QueryClientProvider>);
}

it("offers only the supported reviewed bulk actions on the web", () => {
  const html = bar(true);
  expect(html).toContain("Copy items");
  expect(html).toContain("Mark down");
  for (const label of ["Edit fields", "Marketplaces", "Share / offers", "Delete", "Regenerate"]) expect(html).not.toContain(label);
});

it("keeps the common desktop bulk actions in the bar and the rest under More", () => {
  const html = bar(false);
  for (const label of ["Copy items", "Mark down", "Edit fields", "Change price", "Marketplaces", ">More<"]) expect(html).toContain(label);
  // Share / offers, Regenerate and Delete open from More, so the bar fits the sidebar.
  for (const label of ["Share / offers", "Regenerate", "Delete"]) expect(html).not.toContain(label);
});

/** Each button in the bar's action row, with whether it is disabled. */
function actionButtons(html: string): { label: string; disabled: boolean }[] {
  const row = html.slice(html.lastIndexOf('<div class="flex flex-wrap'));
  return [...row.matchAll(/<button([^>]*)>(.*?)<\/button>/g)].map(([, attrs, inner]) => ({
    label: inner.replace(/<[^>]+>/g, ""),
    disabled: / disabled=""/.test(attrs) || /data-disabled/.test(attrs),
  }));
}

it("disables every bulk action until a listing is selected, and says how many are", () => {
  const empty = bar(false, false, []);
  expect(empty).toContain("0 selected");
  const buttons = actionButtons(empty);
  expect(buttons.map((button) => button.label)).toEqual(["Marketplaces", "Edit fields", "Change price", "Mark down", "Copy items", "Bundle", "More"]);
  expect(buttons.every((button) => button.disabled)).toBe(true);
  const one = bar(false, false, ["coat"]);
  expect(one).toContain("1 selected");
  expect(actionButtons(one).filter((button) => button.label !== "Bundle").every((button) => !button.disabled)).toBe(true);
  expect(actionButtons(one).find((button) => button.label === "Bundle")?.disabled).toBe(true);
  const two = bar(false, false, ["coat", "tote"]);
  expect(actionButtons(two).find((button) => button.label === "Bundle")?.disabled).toBe(false);
});

it("styles nothing in the bar as destructive", () => {
  // Delete, the one destructive action, is a destructive item inside More.
  expect(bar(false)).not.toMatch(/bg-destructive|text-destructive/);
});

it("opens the field review entry when the account runtime supports it", () => {
  const html = bar(true, true);
  expect(html).toContain("Edit fields");
  for (const label of ["Marketplaces", "Share / offers", "Delete", "Regenerate"]) expect(html).not.toContain(label);
});

function sampleRun(overrides: Partial<BulkRegenerateRun> = {}): BulkRegenerateRun {
  return {
    index: 0,
    total: 3,
    id: "coat",
    phase: "generating",
    cancelRequested: false,
    mode: "rewrite",
    title: "Wool Coat",
    active: new Map(),
    finished: 0,
    ...overrides,
  };
}

it("renders nothing from BulkRunBanner when no batch is running", () => {
  expect(renderToStaticMarkup(<BulkRunBanner bulk={{ run: null, running: false } as BulkRegenerate} />)).toBe("");
});

it.each([
  ["rewrite", sampleRun({ phase: "generating" }), "Rewriting Wool Coat (1 of 3)", "Stop batch", false],
  ["price drop", sampleRun({ phase: "dropping", index: 1 }), "Dropping the price on Wool Coat (2 of 3)", "Stop batch", false],
  ["finishing fields", sampleRun({ phase: "finishing" }), "Finishing fields on Wool Coat (1 of 3)", "Stop batch", false],
  ["generate", sampleRun({ mode: "generate", active: new Map([["a", { index: 0, total: 3, id: "a", phase: "generating" }]]), finished: 1 }), "Generating 1 listings · 1 of 3 finished", "Stop batch", false],
  ["cancel requested", sampleRun({ cancelRequested: true }), "Finishing Wool Coat…", "Finishing…", true],
] as const)("BulkRunBanner shows status and Stop control for %s", (_, run, expectedStatus, expectedButton, expectedDisabled) => {
  const cancel = vi.fn();
  const container = document.createElement("div");
  const root = createRoot(container);
  try {
    act(() => root.render(<BulkRunBanner bulk={{ run, running: true, cancel } as unknown as BulkRegenerate} />));
    const statuses = container.querySelectorAll('[role="status"]');
    expect(statuses).toHaveLength(1);
    expect(statuses[0]?.textContent).toBe(expectedStatus);
    const button = container.querySelector("button")!;
    expect(button.textContent).toBe(expectedButton);
    expect(button.disabled).toBe(expectedDisabled);
    if (!expectedDisabled) {
      act(() => button.click());
      expect(cancel).toHaveBeenCalledTimes(1);
    }
  } finally {
    act(() => root.unmount());
  }
});
