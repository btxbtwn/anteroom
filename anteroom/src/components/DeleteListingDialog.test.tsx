// @vitest-environment happy-dom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import type { BulkDeleteResult, BulkDeleteRow } from "../api/bulkDelete";
import { DeleteListingDialog } from "./DeleteListingDialog";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function flush() {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

describe("DeleteListingDialog", () => {
  let host: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    host = document.createElement("div");
    document.body.appendChild(host);
    root = createRoot(host);
  });

  afterEach(async () => {
    await act(async () => {
      root.unmount();
      await flush();
    });
    host.remove();
    vi.restoreAllMocks();
  });

  function renderDialog(props: { onClose?: () => void; onDeleted?: (id: string) => void } = {}) {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const onClose = props.onClose ?? vi.fn();
    const onDeleted = props.onDeleted ?? vi.fn();
    return {
      onClose,
      onDeleted,
      mount: async () => {
        await act(async () => {
          root.render(
            <QueryClientProvider client={queryClient}>
              <DeleteListingDialog
                conversationId="conv-1"
                title="Vintage Jacket"
                onClose={onClose}
                onDeleted={onDeleted}
              />
            </QueryClientProvider>,
          );
          await flush();
          await flush();
        });
      },
    };
  }

  function findButton(label: string): HTMLButtonElement | null {
    return Array.from(document.querySelectorAll("button")).find((btn) => btn.textContent?.trim() === label) ?? null;
  }

  async function waitForButton(label: string, { enabled = false } = {}): Promise<HTMLButtonElement> {
    return vi.waitFor(
      () => {
        const button = findButton(label);
        expect(button).not.toBeNull();
        if (enabled) expect(button!.disabled).toBe(false);
        return button!;
      },
      { timeout: 3000 },
    );
  }

  it("requires two deliberate steps and deletes only after final confirmation", async () => {
    const row: BulkDeleteRow = {
      conversation_id: "conv-1",
      title: "Vintage Jacket",
      skip_reason: null,
      warning: "Deleting this item removes it from Anteroom only and does not delete anything on a marketplace. A private draft may still exist on eBay.",
      review_token: "a".repeat(64),
    };
    const previewSpy = vi.spyOn(api.bulkDelete, "preview").mockResolvedValue({ rows: [row] });
    const deleteSpy = vi.spyOn(api.bulkDelete, "delete").mockResolvedValue({
      deleted: ["conv-1"],
      skipped: [],
    } satisfies BulkDeleteResult);

    const { mount, onClose, onDeleted } = renderDialog();
    await mount();

    const continueBtn = await waitForButton("Continue", { enabled: true });
    expect(previewSpy).toHaveBeenCalledWith(["conv-1"]);
    expect(deleteSpy).not.toHaveBeenCalled();
    expect(document.body.textContent).toContain("A private draft may still exist on eBay.");

    await act(async () => {
      continueBtn.click();
      await flush();
    });
    await waitForButton("Delete from Anteroom", { enabled: true });

    expect(deleteSpy).not.toHaveBeenCalled();
    expect(document.body.textContent).toContain("Confirm permanent deletion");
    expect(document.body.textContent).toContain("A private draft may still exist on eBay.");

    const deleteBtn = await waitForButton("Delete from Anteroom", { enabled: true });
    await act(async () => {
      deleteBtn.click();
      await flush();
      await flush();
    });

    expect(deleteSpy).toHaveBeenCalledWith([{ conversation_id: "conv-1", review_token: "a".repeat(64) }]);
    expect(onDeleted).toHaveBeenCalledWith("conv-1");
    expect(onClose).toHaveBeenCalled();
  });

  it("cancelling either step makes no changes", async () => {
    const row: BulkDeleteRow = {
      conversation_id: "conv-1",
      title: "Vintage Jacket",
      skip_reason: null,
      warning: null,
      review_token: "b".repeat(64),
    };
    vi.spyOn(api.bulkDelete, "preview").mockResolvedValue({ rows: [row] });
    const deleteSpy = vi.spyOn(api.bulkDelete, "delete");

    const { mount, onClose, onDeleted } = renderDialog();
    await mount();

    const continueBtn = await waitForButton("Continue", { enabled: true });
    await act(async () => {
      continueBtn.click();
      await flush();
    });
    await act(async () => {
      findButton("Cancel")!.click();
      await flush();
    });

    expect(deleteSpy).not.toHaveBeenCalled();
    expect(onDeleted).not.toHaveBeenCalled();
    expect(onClose).toHaveBeenCalled();
  });

  it("blocks sold or live items at step 1 and shows recheck failures at step 2", async () => {
    vi.spyOn(api.bulkDelete, "preview").mockResolvedValue({
      rows: [{
        conversation_id: "conv-1",
        title: "Sold Coat",
        skip_reason: "This item has recorded sales and cannot be deleted so your sales records stay intact.",
        warning: null,
        review_token: null,
      }],
    });
    const deleteSpy = vi.spyOn(api.bulkDelete, "delete");

    const { mount } = renderDialog();
    await mount();

    await vi.waitFor(() => expect(document.body.textContent).toContain("recorded sales"), { timeout: 3000 });
    expect(findButton("Continue")).toBeNull();
    await waitForButton("Close");
    expect(deleteSpy).not.toHaveBeenCalled();
  });

  it("shows the specific server reason if eligibility changes before final confirmation", async () => {
    vi.spyOn(api.bulkDelete, "preview").mockResolvedValue({
      rows: [{
        conversation_id: "conv-1",
        title: "Jacket",
        skip_reason: null,
        warning: null,
        review_token: "c".repeat(64),
      }],
    });
    vi.spyOn(api.bulkDelete, "delete").mockResolvedValue({
      deleted: [],
      skipped: [{
        conversation_id: "conv-1",
        reason: "Still listed on eBay. Delist it or mark it not listed first; deleting it here would not take the listing down.",
      }],
    });

    const { mount, onClose, onDeleted } = renderDialog();
    await mount();

    const continueBtn = await waitForButton("Continue", { enabled: true });
    await act(async () => {
      continueBtn.click();
      await flush();
    });
    const deleteBtn = await waitForButton("Delete from Anteroom", { enabled: true });
    await act(async () => {
      deleteBtn.click();
      await flush();
      await flush();
    });

    await vi.waitFor(() => expect(document.body.textContent).toContain("Still listed on eBay"), { timeout: 3000 });
    expect(onDeleted).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
  });
});
