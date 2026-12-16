// @vitest-environment happy-dom
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { EbayVariations, NativeInventoryRow } from "../api/types";
import { EbayVariationsEditor } from "./EbayVariationsEditor";
import { hasDirtyFormDrafts } from "./formDraftGuard";
import { NativeInventoryEditor } from "./NativeInventoryEditor";

vi.mock("@tanstack/react-query", () => ({ useQuery: () => ({ data: [] }) }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let container: HTMLDivElement | null = null;

afterEach(() => {
  if (root) act(() => root!.unmount());
  root = null;
  container?.remove();
  container = null;
  vi.restoreAllMocks();
});

function mount(render: () => ReactNode) {
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  act(() => root!.render(render()));
  return container;
}

function rerender(render: () => ReactNode) {
  act(() => root!.render(render()));
}

function input(scope: HTMLElement, label: string): HTMLInputElement {
  const found = scope.querySelector<HTMLInputElement>(`[aria-label="${label}"]`);
  if (!found) throw new Error(`Missing input ${label}`);
  return found;
}

function typeInput(field: HTMLInputElement, value: string) {
  act(() => {
    field.focus();
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field, value);
    field.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

function blurInput(field: HTMLInputElement) {
  act(() => { field.blur(); });
}

describe("in-progress form drafts across listing refreshes", () => {
  it("keeps an unblurred eBay variation SKU when a refresh changes other variation fields", () => {
    const aspects = [{ name: "Size", selection_only: false, options: [] }];
    const initial: EbayVariations = {
      aspects: ["Size"],
      rows: [{ values: { Size: "M" }, quantity: 2, sku: "TEE-M", price: "" }],
      photos: {},
    };
    const onChange = vi.fn();
    const scope = mount(() => <EbayVariationsEditor convId="item" listing={{}} value={initial}
      aspects={aspects} onChange={onChange} />);

    const sku = input(scope, "Variation SKU 1");
    typeInput(sku, "TYPED-SKU");
    expect(hasDirtyFormDrafts("item")).toBe(true);

    // A fresh but equal value object used to reset the whole draft on parent renders.
    rerender(() => <EbayVariationsEditor convId="item" listing={{}} value={structuredClone(initial)}
      aspects={aspects} onChange={onChange} />);
    expect(input(scope, "Variation SKU 1").value).toBe("TYPED-SKU");

    // The background save changed the row's stock; the typed SKU stays and the
    // refreshed stock is rebased under it.
    const refreshed: EbayVariations = {
      ...initial,
      rows: [{ ...initial.rows[0], quantity: 9 }],
    };
    rerender(() => <EbayVariationsEditor convId="item" listing={{}} value={refreshed}
      aspects={aspects} onChange={onChange} />);
    expect(input(scope, "Variation SKU 1").value).toBe("TYPED-SKU");
    expect(input(scope, "Variation quantity 1").value).toBe("9");
    expect(hasDirtyFormDrafts("item")).toBe(true);

    blurInput(input(scope, "Variation SKU 1"));
    expect(onChange).toHaveBeenLastCalledWith({
      aspects: ["Size"],
      rows: [{ values: { Size: "M" }, quantity: 9, sku: "TYPED-SKU", price: "" }],
      photos: {},
    });
    expect(hasDirtyFormDrafts("item")).toBe(false);
  });

  it("keeps unblurred inventory quantity, custom size and SKU across a refreshed saved inventory", () => {
    const groups = [
      { id: "standard", label: "Standard", sizes: [{ id: "M", label: "Medium" }] },
      { id: "custom", label: "Custom size", sizes: [] },
    ];
    const initial: NativeInventoryRow[] = [
      { sizeSetId: "standard", sizeId: "M", quantity: 1, sku: "OLD-SKU" },
      { sizeSetId: "custom", sizeId: "Custom XL", quantity: 1, sku: "" },
    ];
    const onChange = vi.fn();
    const scope = mount(() => <NativeInventoryEditor convId="item" value={initial} groups={groups}
      onChange={onChange} />);

    typeInput(input(scope, "Quantity 1"), "7");
    typeInput(input(scope, "Custom size 2"), "Custom 2XL");
    expect(hasDirtyFormDrafts("item")).toBe(true);

    // The background save changed the SKU and refreshed the inventory array.
    const refreshed: NativeInventoryRow[] = [
      { sizeSetId: "standard", sizeId: "M", quantity: 1, sku: "SERVER-SKU" },
      { sizeSetId: "custom", sizeId: "Custom XL", quantity: 1, sku: "" },
    ];
    rerender(() => <NativeInventoryEditor convId="item" value={refreshed} groups={groups}
      onChange={onChange} />);

    expect(input(scope, "Quantity 1").value).toBe("7");
    expect(input(scope, "Custom size 2").value).toBe("Custom 2XL");
    expect(input(scope, "SKU 1").value).toBe("SERVER-SKU");
    expect(hasDirtyFormDrafts("item")).toBe(true);

    // The custom-size box still holds focus after typing, so it commits the
    // whole rebased row set on blur.
    blurInput(input(scope, "Custom size 2"));
    expect(onChange).toHaveBeenLastCalledWith([
      { sizeSetId: "standard", sizeId: "M", quantity: "7", sku: "SERVER-SKU" },
      { sizeSetId: "custom", sizeId: "Custom 2XL", quantity: 1, sku: "" },
    ]);
    expect(hasDirtyFormDrafts("item")).toBe(false);
  });
});
