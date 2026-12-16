// @vitest-environment happy-dom
import { act, useState } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ListingData, MarketplaceFormField } from "../api/types";
import { StructuredEditor } from "./ListingEditor";
import { fieldValueError } from "./fieldValidation";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const { state } = vi.hoisted(() => ({
  state: { fields: [] as MarketplaceFormField[], rulesEnabled: false, formRefetchError: false },
}));
vi.mock("@tanstack/react-query", async original => ({
  ...await original<typeof import("@tanstack/react-query")>(),
  useQuery: ({ queryKey }: { queryKey: string[] }) => ({
    isError: queryKey[0] === "native-editor-form" && state.formRefetchError,
    data: queryKey[0] === "native-editor-form"
      ? { marketplace: queryKey[2] ?? "mercari", native: true, fields: state.fields }
      : queryKey[0] === "settings-pricing-rules" ? { enabled: state.rulesEnabled } : undefined,
  }),
  useMutation: () => ({ mutate: vi.fn(), isPending: false }),
  useQueryClient: () => ({ setQueryData: vi.fn() }),
}));

function field(path: string, extra: Partial<MarketplaceFormField> = {}): MarketplaceFormField {
  return { key: path, path, label: path, value: "", options: [], required: false, multi: false,
    selection_only: false, section: "Details", ...extra };
}

function Harness({ initial, tab, onSave }: {
  initial: ListingData;
  tab: string;
  onSave?: (listing: ListingData) => void;
}) {
  const [listing, setListing] = useState(initial);
  return <StructuredEditor convId="item" listing={listing} tab={tab} target={null}
    onChange={(next) => { setListing(next); onSave?.(next); }} />;
}

function setInputValue(input: HTMLInputElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
  setter?.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
}

const roots: Array<{ root: ReturnType<typeof createRoot>; host: HTMLElement }> = [];

function mount() {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  roots.push({ root, host });
  return { root, host };
}

async function render(element: React.ReactNode) {
  const { root, host } = mount();
  await act(async () => { root.render(element); });
  return { root, host };
}

beforeEach(() => {
  state.fields = [];
  state.rulesEnabled = false;
  state.formRefetchError = false;
});

afterEach(async () => {
  for (const { root, host } of roots.splice(0)) {
    await act(async () => { root.unmount(); });
    host.remove();
  }
  document.body.innerHTML = "";
});

describe("field validation when leaving a field", () => {
  it("shows the message under General's Price, keeps -5, and marks it invalid", async () => {
    const saved: ListingData[] = [];
    const { host } = await render(<Harness initial={{ title: "Tee", price: 20 }} tab="general"
      onSave={(listing) => saved.push(listing)} />);
    const input = host.querySelector<HTMLInputElement>('input[data-listing-field="price"]')!;
    expect(input).not.toBeNull();
    await act(async () => {
      input.focus();
      setInputValue(input, "-5");
      input.blur();
    });
    expect(input.value).toBe("-5");
    expect(input.getAttribute("aria-invalid")).toBe("true");
    const errorId = input.getAttribute("aria-describedby");
    expect(errorId).toBeTruthy();
    const error = document.getElementById(errorId!)!;
    expect(error.getAttribute("role")).toBe("alert");
    expect(error.textContent).toBe("Enter a price greater than zero.");
    expect(saved[saved.length - 1]?.price).toBe(-5);
    // Editing the field clears the old message until the seller leaves it again.
    await act(async () => { setInputValue(input, "12"); });
    expect(input.getAttribute("aria-invalid")).toBeNull();
    expect(document.getElementById(errorId!)).toBeNull();
  });

  it("checks the marketplace's own price limits, such as Poshmark's $3 minimum", async () => {
    state.fields = [field("price", { label: "Listing Price", value: 20, input_type: "number", min_value: 3, step: 1 })];
    const { host } = await render(<Harness initial={{ title: "Tee", price: 20,
      seller_fields: ["poshmark_specifics.poshmarkPrice"] }} tab="poshmark" />);
    const input = host.querySelector<HTMLInputElement>('input[data-listing-field="poshmark_specifics.poshmarkPrice"]')!;
    expect(input).not.toBeNull();
    await act(async () => {
      input.focus();
      setInputValue(input, "-5");
      input.blur();
    });
    expect(input.value).toBe("-5");
    expect(input.getAttribute("aria-invalid")).toBe("true");
    const errorId = input.getAttribute("aria-describedby");
    expect(errorId).toBeTruthy();
    expect(document.getElementById(errorId!)?.textContent).toBe("Use at least 3.");
  });

  it("uses the form's min, max and step rules without inventing other limits", () => {
    expect(fieldValueError({ key: "price", type: "number" }, "-5")).toBe("Enter a price greater than zero.");
    expect(fieldValueError({ key: "price", type: "number" }, "0")).toBe("Enter a price greater than zero.");
    expect(fieldValueError({ key: "price", type: "number", minValue: 1, maxValue: 2000, step: 1 }, "2500"))
      .toBe("Use at most 2000.");
    expect(fieldValueError({ key: "price", type: "number", minValue: 1, maxValue: 2000, step: 1 }, "1.5"))
      .toBe("Use increments of 1.");
    expect(fieldValueError({ key: "price", type: "number", minValue: 1, maxValue: 2000, step: 1 }, "25")).toBeUndefined();
    expect(fieldValueError({ key: "cost", type: "number", minValue: 0, step: 0.01 }, "19.99")).toBeUndefined();
    expect(fieldValueError({ key: "title", type: "text" }, "-5")).toBeUndefined();
    expect(fieldValueError({ key: "price", type: "number", minValue: 1 }, "")).toBeUndefined();
  });
});

describe("marketplace description follows General", () => {
  it("flags a different marketplace description and copies General in one click", async () => {
    state.fields = [field("mercari_specifics.description", {
      label: "Description", input_type: "textarea", value: "Mercari only copy",
    })];
    const saved: ListingData[] = [];
    const { host } = await render(<Harness
      initial={{ description: "General copy", mercari_specifics: { description: "Mercari only copy" } }}
      tab="mercari"
      onSave={(listing) => saved.push(listing)}
    />);

    expect(host.textContent).toContain("Differs from General description.");
    const copy = host.querySelector<HTMLButtonElement>('button[aria-label="Copy General description into Description"]');
    expect(copy).not.toBeNull();
    await act(async () => { copy!.click(); });

    expect((saved[saved.length - 1]?.mercari_specifics as Record<string, unknown>)?.description).toBe("General copy");
    expect(host.textContent).not.toContain("Differs from General description.");
  });

  it("shows no difference when the marketplace description matches General", async () => {
    state.fields = [field("poshmark_specifics.description", {
      label: "Description", input_type: "textarea", value: "Same copy",
    })];
    const { host } = await render(<Harness
      initial={{ description: "Same copy", poshmark_specifics: { description: "Same copy" } }}
      tab="poshmark"
    />);
    expect(host.textContent).not.toContain("Differs from General description.");
    expect(host.querySelector('[data-description-diff]')).toBeNull();
  });
});
