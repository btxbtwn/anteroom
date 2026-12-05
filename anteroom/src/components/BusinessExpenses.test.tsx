// @vitest-environment happy-dom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import type { Expense } from "../api/contract.gen";
import {
  completeConfirmDialogClose,
  readConfirmDialogState,
  registerConfirmDialogHost,
  respondToConfirmDialog,
} from "../ui/confirmDialog";
import { BusinessExpenses } from "./BusinessExpenses";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

afterEach(() => {
  completeConfirmDialogClose();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const manualExpense: Expense = {
  id: "exp-1",
  incurred_date: "2026-11-20",
  category: "shipping_supplies",
  accounting_type: "operating_expense",
  amount_cents: 1234,
  currency: "USD",
  vendor: "USPS",
  description: "Poly mailers",
  notes: "",
  import_source: "manual",
  revision: 1,
};

const emptyUiPrefs: Awaited<ReturnType<typeof api.settings.ui>> = {
  ok: true,
  recent_vendoo_labels: [],
  settled_shelf_expanded: false,
  hidden_vendoo_labels: [],
  theme: "system",
  listing_mode: "direct",
  jev_field_review: false,
  listing_names: "title",
  model_favorites: [],
  stale_listing_days: 90,
  label_colors: {},
};

describe("BusinessExpenses confirmation", () => {
  it("uses confirmDialog with a 'Delete expense' label instead of window.confirm", async () => {
    const nativeConfirm = vi.fn().mockReturnValue(true);
    vi.stubGlobal("confirm", nativeConfirm);
    vi.spyOn(api.businessExpenses, "list").mockResolvedValue([manualExpense]);
    vi.spyOn(api.businessExpenses, "labelCosts").mockResolvedValue({ pools: [], available_labels: [] });
    vi.spyOn(api.settings, "ui").mockResolvedValue(emptyUiPrefs);
    vi.spyOn(api.plaid, "status").mockResolvedValue({
      configured: false,
      max_connections: 2,
      connections: [],
    });
    const removeSpy = vi.spyOn(api.businessExpenses, "remove").mockResolvedValue(undefined);
    const unregister = registerConfirmDialogHost();

    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } },
    });
    const host = document.createElement("div");
    document.body.append(host);
    const root = createRoot(host);
    try {
      await act(async () => {
        root.render(
          <QueryClientProvider client={client}>
            <BusinessExpenses report={false} mode="accrual" setMode={() => {}} />
          </QueryClientProvider>,
        );
      });

      await vi.waitFor(() => {
        expect(host.textContent).toContain("Poly mailers");
      });

      const editButton = [...host.querySelectorAll<HTMLButtonElement>("button")].find(
        (button) => button.textContent?.trim() === "Edit",
      );
      await act(async () => {
        editButton!.click();
      });

      const deleteButton = [...host.querySelectorAll<HTMLButtonElement>("button")].find(
        (button) => button.textContent?.trim() === "Delete expense",
      );

      // Cancel first: should not delete.
      await act(async () => {
        deleteButton!.click();
      });
      expect(nativeConfirm).not.toHaveBeenCalled();
      expect(removeSpy).not.toHaveBeenCalled();
      let dialog = readConfirmDialogState();
      expect(dialog.status).toBe("confirming");
      expect(dialog.status === "confirming" && dialog.confirmLabel).toBe("Delete expense");
      expect(dialog.status === "confirming" && dialog.variant).toBe("destructive");
      await act(async () => {
        respondToConfirmDialog(false);
        completeConfirmDialogClose();
      });
      expect(removeSpy).not.toHaveBeenCalled();

      // Confirm: deletes expense.
      await act(async () => {
        deleteButton!.click();
      });
      dialog = readConfirmDialogState();
      expect(dialog.status).toBe("confirming");
      await act(async () => {
        respondToConfirmDialog(true);
        completeConfirmDialogClose();
      });

      await vi.waitFor(() => {
        expect(removeSpy).toHaveBeenCalledWith(manualExpense, expect.anything());
      });
    } finally {
      unregister();
      await act(async () => root.unmount());
      client.clear();
      host.remove();
    }
  });

  it("displays linked label cost pools, live $/item, warnings, and lets sellers attach a label to inventory purchases", async () => {
    const taggedExpense: Expense = {
      ...manualExpense,
      id: "exp-2",
      category: "inventory_purchases",
      accounting_type: "inventory_purchase",
      amount_cents: 6400,
      vendor: "Goodwill",
      description: "Saturday thrift haul",
      label: "InPersonThrifting",
    };
    vi.spyOn(api.businessExpenses, "list").mockResolvedValue([taggedExpense]);
    vi.spyOn(api.businessExpenses, "labelCosts").mockResolvedValue({
      pools: [
        {
          label: "InPersonThrifting",
          key: "inpersonthrifting",
          currency: "USD",
          currencies: ["USD"],
          mixed_currencies: false,
          expense_count: 1,
          total_spent_cents: 6400,
          spent: 64,
          item_count: 10,
          total_units: 10,
          sold_units: 2,
          pooled_units: 10,
          overridden_units: 0,
          overridden_cost_cents: 0,
          remaining_pool_cents: 6400,
          cost_per_unit: 6.4,
          pool_exceeded: false,
          multi_label_item_count: 0,
          returned: 90,
          profit: 26,
          roi: 0.406,
          warnings: ["Mixed currencies (CAD, USD) on InPersonThrifting — only USD expenses are included."],
        },
      ],
      available_labels: ["InPersonThrifting", "Raghouse"],
    });
    vi.spyOn(api.plaid, "status").mockResolvedValue({ configured: false, max_connections: 2, connections: [] });
    vi.spyOn(api.settings, "ui").mockResolvedValue(emptyUiPrefs);

    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } },
    });
    const host = document.createElement("div");
    document.body.append(host);
    const root = createRoot(host);
    try {
      await act(async () => {
        root.render(
          <QueryClientProvider client={client}>
            <BusinessExpenses report={false} mode="accrual" setMode={() => {}} />
          </QueryClientProvider>,
        );
      });

      await vi.waitFor(() => {
        expect(host.textContent).toContain("Label cost pools");
        expect(host.textContent).toContain("InPersonThrifting");
        expect(host.textContent).toContain("$6.40/item");
        expect(host.textContent).toContain("10 items");
        expect(host.textContent).toContain("Mixed currencies");
      });

      // Opening edit on an inventory_purchases expense exposes the Inventory label input with the saved label.
      const editButton = [...host.querySelectorAll<HTMLButtonElement>("button")].find(
        (button) => button.textContent?.trim() === "Edit",
      );
      await act(async () => {
        editButton!.click();
      });
      const labelInput = host.querySelector<HTMLInputElement>('input[name="label"]');
      expect(labelInput).not.toBeNull();
      expect(labelInput!.value).toBe("InPersonThrifting");
      expect(host.textContent).toContain("Raghouse");
    } finally {
      await act(async () => root.unmount());
      client.clear();
      host.remove();
    }
  });
});
