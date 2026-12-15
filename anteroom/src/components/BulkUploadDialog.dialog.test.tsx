// @vitest-environment happy-dom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { desktopRuntime, WorkspaceRuntimeProvider } from "../app/runtime";
import { api } from "../api/client";
import type { LabelPoolSummary } from "../api/contract.gen";
import type { Conversation, ListingPhoto } from "../api/types";
import { BulkUploadDialog } from "./BulkUploadDialog";
import { RegenerateReviewDialog } from "./RegenerateReviewDialog";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  document.body.innerHTML = "";
});

async function settle(check: () => void) {
  await vi.waitFor(async () => {
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    check();
  });
}

function pressEscape(target: EventTarget = document.activeElement ?? document.body) {
  target.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
}

describe("BulkUploadDialog shared dialog contract", () => {
  const groups = [{ folder: "Coat", files: [new File(["img"], "coat.jpg", { type: "image/jpeg" })] }];

  async function mountBulk({
    groups: customGroups = groups,
    onCancel = vi.fn(),
    onConfirm = vi.fn(),
    recentLabels = [],
    hiddenLabels = [],
    labelColors = {},
    itemLabels = [],
    availableLabels = [],
    pools = [],
  }: {
    groups?: typeof groups;
    onCancel?: () => void;
    onConfirm?: (...args: unknown[]) => void;
    recentLabels?: string[];
    hiddenLabels?: string[];
    labelColors?: Record<string, string>;
    itemLabels?: string[];
    availableLabels?: string[];
    pools?: LabelPoolSummary[];
  } = {}) {
    vi.spyOn(api.conversations, "list").mockResolvedValue(
      itemLabels.length ? [{ id: "c-1", title: "Item", status: "active", created_at: "", updated_at: "", vendoo_labels: itemLabels } as never] : [],
    );
    vi.spyOn(api.settings, "ui").mockResolvedValue({
      theme: "system",
      listing_names: "title",
      recent_vendoo_labels: recentLabels,
      hidden_vendoo_labels: hiddenLabels,
      label_colors: labelColors,
      stale_listing_days: 60,
      model_favorites: [],
    } as never);
    const setUi = vi.spyOn(api.settings, "setUi").mockResolvedValue({
      theme: "system",
      listing_names: "title",
      recent_vendoo_labels: recentLabels,
      hidden_vendoo_labels: hiddenLabels,
      label_colors: labelColors,
      stale_listing_days: 60,
      model_favorites: [],
    } as never);
    vi.spyOn(api.businessExpenses, "labelCosts").mockResolvedValue({ pools, available_labels: availableLabels });
    vi.stubGlobal("URL", class extends URL {
      static createObjectURL() { return "blob:coat"; }
      static revokeObjectURL() {}
    });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const host = document.createElement("div");
    const outsideButton = document.createElement("button");
    outsideButton.textContent = "Outside page control";
    document.body.append(outsideButton, host);
    const root = createRoot(host);
    await act(async () => root.render(
      <WorkspaceRuntimeProvider value={desktopRuntime}>
        <QueryClientProvider client={client}>
          <BulkUploadDialog groups={customGroups} onCancel={onCancel} onConfirm={onConfirm as never} />
        </QueryClientProvider>
      </WorkspaceRuntimeProvider>,
    ));
    return { root, client, host, outsideButton, onCancel, onConfirm, setUi };
  }

  it("uses shared ui/dialog, Button, Input, icon close button, and plain Cost of goods label without Box", async () => {
    const { root, client, host } = await mountBulk();
    try {
      const popup = document.querySelector<HTMLElement>('[data-slot="dialog-popup"]');
      expect(popup).not.toBeNull();
      expect(popup?.getAttribute("role")).toBe("dialog");
      expect(document.querySelector(".confirm-dialog")).toBeNull();
      expect(popup?.querySelector(".btn")).toBeNull();
      expect(popup?.querySelector("input.input")).toBeNull();
      expect(popup?.querySelectorAll('[data-slot="button"]').length).toBeGreaterThanOrEqual(4);
      expect(popup?.querySelectorAll('[data-slot="input"]').length).toBeGreaterThanOrEqual(4);

      const close = popup?.querySelector<HTMLButtonElement>('[aria-label="Cancel bulk upload"]');
      expect(close).not.toBeNull();
      expect(close?.textContent?.trim()).toBe("");
      expect(close?.querySelector("svg")).not.toBeNull();

      expect(popup?.textContent).toContain("Cost of goods");
      expect(popup?.textContent).not.toContain("Cost of goods (COG)");
      expect(popup?.textContent).not.toContain("Box, COG");
      expect(popup?.querySelector('[aria-label="Box"]')).toBeNull();
    } finally {
      await act(async () => root.unmount());
      client.clear();
      host.remove();
    }
  });

  it("shows full label history dropdown on click, picks labels, shows label COG note, and submits uncommitted text", async () => {
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    const { root, client, host, setUi } = await mountBulk({
      onCancel,
      onConfirm,
      recentLabels: ["Bin 4", "HiddenOne"],
      hiddenLabels: ["HiddenOne"],
      itemLabels: ["SpringDrop"],
      availableLabels: ["Raghouse Lot"],
      labelColors: { ColoredTag: "teal" },
      pools: [{
        label: "Raghouse Lot",
        key: "raghouse lot",
        currency: "USD",
        currencies: ["USD"],
        mixed_currencies: false,
        expense_count: 1,
        total_spent_cents: 10000,
        spent: 100,
        item_count: 10,
        total_units: 10,
        sold_units: 0,
        pooled_units: 10,
        overridden_units: 0,
        overridden_cost_cents: 0,
        remaining_pool_cents: 10000,
        cost_per_unit: null,
        pool_exceeded: false,
        multi_label_item_count: 0,
        returned: 0,
        profit: -100,
        roi: -1,
        warnings: [],
      }],
    });
    try {
      const labelsInput = document.querySelector<HTMLInputElement>("#bulk-upload-labels")!;
      expect(labelsInput).not.toBeNull();

      // Clicking Labels opens the history dropdown with all non-hidden labels from every source.
      await act(async () => labelsInput.click());
      await settle(() => {
        const listbox = document.querySelector('[role="listbox"]');
        expect(listbox).not.toBeNull();
        const options = Array.from(listbox!.querySelectorAll('[role="option"]')).map((el) => el.textContent?.trim());
        expect(options).toEqual(["Bin 4", "SpringDrop", "Raghouse Lot", "ColoredTag"]);
      });

      // Pressing Enter with empty draft advances focus instead of silently attaching the first history label.
      await act(async () => {
        labelsInput.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
      });
      expect(document.querySelector('[aria-label="Remove Bin 4 from this item"]')).toBeNull();

      // Re-open, type a substring ("Bin") when "Bin 4" exists: Enter commits "Bin" literally unless ArrowDown chose a suggestion.
      await act(async () => labelsInput.click());
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
      await act(async () => {
        setter.call(labelsInput, "Bin");
        labelsInput.dispatchEvent(new Event("input", { bubbles: true }));
      });
      await act(async () => {
        labelsInput.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
      });
      expect(document.querySelector('[aria-label="Remove Bin from this item"]')).not.toBeNull();
      expect(document.querySelector('[aria-label="Remove Bin 4 from this item"]')).toBeNull();

      // Clicking a suggestion adds it as a badge and shows the expense-linked COG note even when cost_per_unit is null (0 items yet).
      const raghouseOption = Array.from(document.querySelectorAll<HTMLButtonElement>('[role="option"]'))
        .find((el) => el.textContent?.trim() === "Raghouse Lot")!;
      await act(async () => raghouseOption.click());
      expect(document.querySelector('[aria-label="Remove Raghouse Lot from this item"]')).not.toBeNull();
      expect(document.querySelector('[data-slot="dialog-popup"]')?.textContent).toContain("Raghouse Lot's inventory expense pool");

      // Escape closes the label dropdown first without closing the dialog.
      await act(async () => pressEscape(labelsInput));
      expect(document.querySelector('[role="listbox"]')).toBeNull();
      expect(onCancel).not.toHaveBeenCalled();

      // Uncommitted typed label text is still included when creating drafts, and remembered in history.
      await act(async () => {
        setter.call(labelsInput, "FreshTag");
        labelsInput.dispatchEvent(new Event("input", { bubbles: true }));
      });
      const createOnly = Array.from(document.querySelectorAll<HTMLButtonElement>("button"))
        .find((b) => b.textContent?.trim() === "Create drafts only")!;
      await act(async () => createOnly.click());

      expect(onConfirm).toHaveBeenCalledTimes(1);
      expect(onConfirm.mock.calls[0][0]).toEqual({ cog: "", labels: "Bin, Raghouse Lot, FreshTag" });
      expect(setUi).toHaveBeenCalledWith({
        remember_labels: ["Bin", "Raghouse Lot", "FreshTag"],
        restore_labels: ["Bin", "Raghouse Lot", "FreshTag"],
      });
    } finally {
      await act(async () => root.unmount());
      client.clear();
      host.remove();
    }
  });

  it("inherits global labels by default and allows per-item label overrides, clearing, and resetting", async () => {
    const onConfirm = vi.fn();
    const multiGroups = [
      { folder: "Coat", files: [new File(["img"], "coat.jpg", { type: "image/jpeg" })] },
      { folder: "Jeans", files: [new File(["img"], "jeans.jpg", { type: "image/jpeg" })] },
      { folder: "Hat", files: [new File(["img"], "hat.jpg", { type: "image/jpeg" })] },
    ];
    const { root, client, host, setUi } = await mountBulk({
      groups: multiGroups,
      onConfirm,
      pools: [{
        label: "Raghouse Lot",
        key: "raghouse lot",
        currency: "USD",
        currencies: ["USD"],
        mixed_currencies: false,
        expense_count: 1,
        total_spent_cents: 10000,
        spent: 100,
        item_count: 10,
        total_units: 10,
        sold_units: 0,
        pooled_units: 10,
        overridden_units: 0,
        overridden_cost_cents: 0,
        remaining_pool_cents: 10000,
        cost_per_unit: 10,
        pool_exceeded: false,
        multi_label_item_count: 0,
        returned: 0,
        profit: -100,
        roi: -1,
        warnings: [],
      }],
    });
    try {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
      const globalLabels = document.querySelector<HTMLInputElement>("#bulk-upload-labels")!;
      const coatLabels = document.querySelector<HTMLInputElement>("#bulk-upload-item-labels-0")!;
      const jeansLabels = document.querySelector<HTMLInputElement>("#bulk-upload-item-labels-1")!;
      const hatLabels = document.querySelector<HTMLInputElement>("#bulk-upload-item-labels-2")!;

      // Set global label "Box 1" -> every inheriting row shows it.
      await act(async () => {
        setter.call(globalLabels, "Box 1,");
        globalLabels.dispatchEvent(new Event("input", { bubbles: true }));
      });
      const rows = Array.from(document.querySelectorAll<HTMLLIElement>("li.bulk-upload-group"));
      expect(rows[0]!.querySelector('[aria-label="Remove Box 1 from this item"]')).not.toBeNull();
      expect(rows[1]!.querySelector('[aria-label="Remove Box 1 from this item"]')).not.toBeNull();
      expect(rows[2]!.querySelector('[aria-label="Remove Box 1 from this item"]')).not.toBeNull();
      expect(document.querySelector('[aria-label="Use global labels for Jeans"]')).toBeNull();

      // Override Jeans: remove "Box 1" and add "Raghouse Lot" -> shows expense pool hint on Jeans only.
      await act(async () => {
        rows[1]!.querySelector<HTMLButtonElement>('[aria-label="Remove Box 1 from this item"]')!.click();
      });
      expect(jeansLabels.placeholder).toBe("No labels (overrides global)");
      expect(document.querySelector('[aria-label="Use global labels for Jeans"]')).not.toBeNull();
      await act(async () => {
        setter.call(jeansLabels, "Raghouse Lot,");
        jeansLabels.dispatchEvent(new Event("input", { bubbles: true }));
      });
      expect(rows[1]!.textContent).toContain("Raghouse Lot's inventory expense pool");

      // Override Hat: clear "Box 1" so Hat has empty override ("").
      await act(async () => {
        rows[2]!.querySelector<HTMLButtonElement>('[aria-label="Remove Box 1 from this item"]')!.click();
      });
      expect(hatLabels.placeholder).toBe("No labels (overrides global)");

      // Updating global labels updates Coat (inheriting) but leaves Jeans and Hat (overridden) untouched.
      await act(async () => {
        setter.call(globalLabels, "Spring,");
        globalLabels.dispatchEvent(new Event("input", { bubbles: true }));
      });
      expect(rows[0]!.querySelector('[aria-label="Remove Spring from this item"]')).not.toBeNull();
      expect(rows[1]!.querySelector('[aria-label="Remove Spring from this item"]')).toBeNull();
      expect(rows[2]!.querySelector('[aria-label="Remove Spring from this item"]')).toBeNull();

      // Type uncommitted text in Hat, blur (starting the 120ms blur commit timer), then click "Use global"
      // within that window -> resets Hat back to global labels cleanly without flushing "DiscardMe".
      await act(async () => {
        hatLabels.focus();
        setter.call(hatLabels, "DiscardMe");
        hatLabels.dispatchEvent(new Event("input", { bubbles: true }));
        hatLabels.blur();
      });
      await act(async () => {
        document.querySelector<HTMLButtonElement>('[aria-label="Use global labels for Hat"]')!.click();
      });
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 150));
      });
      expect(document.querySelector('[aria-label="Use global labels for Hat"]')).toBeNull();
      expect(rows[2]!.querySelector('[aria-label="Remove DiscardMe from this item"]')).toBeNull();
      expect(rows[2]!.querySelector('[aria-label="Remove Box 1 from this item"]')).not.toBeNull();
      expect(rows[2]!.querySelector('[aria-label="Remove Spring from this item"]')).not.toBeNull();

      // Clear Hat again to verify empty override submits labels: "" and type uncommitted text in Coat to verify draft merge.
      await act(async () => {
        rows[2]!.querySelector<HTMLButtonElement>('[aria-label="Remove Box 1 from this item"]')!.click();
      });
      await act(async () => {
        rows[2]!.querySelector<HTMLButtonElement>('[aria-label="Remove Spring from this item"]')!.click();
      });
      await act(async () => {
        setter.call(coatLabels, "PendingTag");
        coatLabels.dispatchEvent(new Event("input", { bubbles: true }));
      });

      const createOnly = Array.from(document.querySelectorAll<HTMLButtonElement>("button"))
        .find((b) => b.textContent?.trim() === "Create drafts only")!;
      await act(async () => createOnly.click());

      expect(onConfirm).toHaveBeenCalledTimes(1);
      expect(onConfirm.mock.calls[0][0]).toEqual({ cog: "", labels: "Box 1, Spring" });
      const items = onConfirm.mock.calls[0][1] as Array<{ folder: string; labels?: string }>;
      expect(items.map((item) => ({ folder: item.folder, labels: item.labels }))).toEqual([
        { folder: "Coat", labels: "Box 1, Spring, PendingTag" },
        { folder: "Jeans", labels: "Raghouse Lot" },
        { folder: "Hat", labels: "" },
      ]);
      expect(setUi).toHaveBeenCalledWith({
        remember_labels: ["Box 1", "Spring", "PendingTag", "Raghouse Lot"],
        restore_labels: ["Box 1", "Spring", "PendingTag", "Raghouse Lot"],
      });
    } finally {
      await act(async () => root.unmount());
      client.clear();
      host.remove();
    }
  });

  it("traps focus inside the dialog and closes on Escape (closing photo zoom first)", async () => {
    const onCancel = vi.fn();
    const { root, client, host, outsideButton } = await mountBulk({ onCancel });
    try {
      // Base UI Dialog installs focus guards and hides background content from assistive tech.
      expect(document.querySelectorAll("[data-base-ui-focus-guard]").length).toBeGreaterThan(0);
      expect(outsideButton.getAttribute("aria-hidden")).toBe("true");

      // Opening photo zoom traps Escape inside the zoom first; outer dialog stays open.
      const thumb = document.querySelector<HTMLElement>(".photo-thumb")!;
      await act(async () => thumb.click());
      expect(document.querySelector('[aria-label="Photo 1 of 1"]')).not.toBeNull();

      await act(async () => pressEscape(document.activeElement ?? document));
      expect(document.querySelector('[aria-label="Photo 1 of 1"]')).toBeNull();
      expect(onCancel).not.toHaveBeenCalled();

      // Pressing Escape again closes the bulk upload dialog.
      await act(async () => pressEscape(document.querySelector('[data-slot="dialog-popup"]')!));
      expect(onCancel).toHaveBeenCalledTimes(1);
    } finally {
      await act(async () => root.unmount());
      client.clear();
      host.remove();
    }
  });
});

describe("RegenerateReviewDialog shared dialog contract", () => {
  const listings = [{ id: "c-coat", title: "Coat" }];
  const photos: ListingPhoto[] = [{
    id: "p1",
    conversation_id: "c-coat",
    original_filename: "1.jpg",
    mime_type: "image/jpeg",
    size_bytes: 100,
    display_order: 0,
    width: 100,
    height: 100,
    created_at: "2026-11-20T00:00:00Z",
    url: "/api/conversations/c-coat/photos/p1/bytes?v=abc",
  }];

  async function mountRegen({
    onClose = vi.fn(),
    updateMock = async () => ({} as Conversation),
  }: {
    onClose?: () => void;
    updateMock?: () => Promise<Conversation>;
  } = {}) {
    vi.spyOn(api.conversations, "regenerateDetails").mockResolvedValue({ notes: JSON.stringify({ size: "M" }) });
    vi.spyOn(api.conversations, "photos").mockResolvedValue(photos);
    vi.spyOn(api.conversations, "get").mockResolvedValue({
      id: "c-coat",
      title: "Coat",
      status: "draft",
      created_at: "2026-11-20T00:00:00Z",
      updated_at: "2026-11-20T00:00:00Z",
      notes: JSON.stringify({ size: "M" }),
    } as Conversation);
    vi.spyOn(api.conversations, "update").mockImplementation(updateMock);

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const host = document.createElement("div");
    const outsideButton = document.createElement("button");
    outsideButton.textContent = "Outside page control";
    document.body.append(outsideButton, host);
    const root = createRoot(host);
    await act(async () => root.render(
      <WorkspaceRuntimeProvider value={desktopRuntime}>
        <QueryClientProvider client={client}>
          <RegenerateReviewDialog listings={listings} onClose={onClose} onRewrite={vi.fn()} />
        </QueryClientProvider>
      </WorkspaceRuntimeProvider>,
    ));
    await settle(() => expect(document.querySelector('[aria-label="Size for Coat"]')).not.toBeNull());
    return { root, client, host, outsideButton, onClose };
  }

  it("uses shared ui/dialog, Button, Input, icon close button, and plain Cost of goods label", async () => {
    const { root, client, host } = await mountRegen();
    try {
      const popup = document.querySelector<HTMLElement>('[data-slot="dialog-popup"]');
      expect(popup).not.toBeNull();
      expect(popup?.getAttribute("role")).toBe("dialog");
      expect(document.querySelector(".confirm-dialog")).toBeNull();
      expect(popup?.querySelector(".btn")).toBeNull();
      expect(popup?.querySelector("input.input")).toBeNull();
      expect(popup?.querySelectorAll('[data-slot="button"]').length).toBeGreaterThanOrEqual(4);
      expect(popup?.querySelectorAll('[data-slot="input"]').length).toBeGreaterThanOrEqual(4);

      const close = popup?.querySelector<HTMLButtonElement>('[aria-label="Close without rewriting"]');
      expect(close).not.toBeNull();
      expect(close?.textContent?.trim()).toBe("");
      expect(close?.querySelector("svg")).not.toBeNull();

      expect(popup?.textContent).toContain("Cost of goods");
      expect(popup?.textContent).not.toContain("Cost of goods (COG)");
    } finally {
      await act(async () => root.unmount());
      client.clear();
      host.remove();
    }
  });

  it("traps focus inside the dialog and closes on Escape (closing photo zoom first, blocked while saving)", async () => {
    const onClose = vi.fn();
    let resolveUpdate!: (conv: Conversation) => void;
    const updateMock = vi.fn().mockImplementation(() => new Promise<Conversation>((resolve) => { resolveUpdate = resolve; }));
    const { root, client, host, outsideButton } = await mountRegen({ onClose, updateMock });
    try {
      expect(document.querySelectorAll("[data-base-ui-focus-guard]").length).toBeGreaterThan(0);
      expect(outsideButton.getAttribute("aria-hidden")).toBe("true");

      // Open photo zoom; first Escape closes only the zoom.
      await settle(() => expect(document.querySelector(".photo-thumb")).not.toBeNull());
      await act(async () => document.querySelector<HTMLElement>(".photo-thumb")!.click());
      expect(document.querySelector('[aria-label="Photo 1 of 1"]')).not.toBeNull();

      await act(async () => pressEscape(document.activeElement ?? document));
      expect(document.querySelector('[aria-label="Photo 1 of 1"]')).toBeNull();
      expect(onClose).not.toHaveBeenCalled();

      // While saving edits, Escape does not close the dialog.
      const sizeInput = document.querySelector<HTMLInputElement>('[aria-label="Size for Coat"]')!;
      await act(async () => {
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(sizeInput, "L");
        sizeInput.dispatchEvent(new Event("input", { bubbles: true }));
      });
      await act(async () => {
        document.querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
      });
      await act(async () => pressEscape(document.querySelector('[data-slot="dialog-popup"]')!));
      expect(onClose).not.toHaveBeenCalled();

      // Finish saving and check Escape closes when idle.
      await act(async () => resolveUpdate({} as Conversation));
    } finally {
      await act(async () => root.unmount());
      client.clear();
      host.remove();
    }

    const onCloseIdle = vi.fn();
    const second = await mountRegen({ onClose: onCloseIdle });
    try {
      await act(async () => pressEscape(document.querySelector('[data-slot="dialog-popup"]')!));
      expect(onCloseIdle).toHaveBeenCalledTimes(1);
    } finally {
      await act(async () => second.root.unmount());
      second.client.clear();
      second.host.remove();
    }
  });
});
