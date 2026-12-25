// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api } from "../api/client";
import { BundlePanel } from "./BundlePanel";
import { ItemDetails } from "./ItemDetails";
import { ListingTemplatesDialog } from "./ListingTemplatesDialog";
import { EbayCategorySelect } from "./ListingFormControls";

let root: Root;
let client: QueryClient;
let host: HTMLDivElement;

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  client.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

async function render(node: ReactNode) {
  await act(async () => root.render(<QueryClientProvider client={client}>{node}</QueryClientProvider>));
}

async function click(label: string) {
  await act(async () => [...document.querySelectorAll("button")].find(button => button.textContent === label)!.click());
}

it("rejects invalid cost shares before sending a bundle change", async () => {
  const save = vi.spyOn(api.bundles, "updateComponents").mockResolvedValue({} as never);
  client.setQueryData(["bundle", "pair"], { components: ["Coat", "Hat"].map(title => ({
    title, conversation_id: title, quantity: 1, cost_cents: 100,
  })) });
  await render(<BundlePanel convId="pair" isBundle />);
  await click("Edit components");
  const input = host.querySelector<HTMLInputElement>('[aria-label="Cost share for Coat"]')!;
  act(() => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, "bad");
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
  await click("Confirm component changes");
  expect(save).not.toHaveBeenCalled();
  expect(host.textContent).toContain("Enter a valid cost share");
});

it("clears a stock location error on the next successful change", async () => {
  const location = { id: "rack", name: "Rack", postal_code: "10001" };
  client.setQueryData(["conversation", "item"], { id: "item" });
  client.setQueryData(["settings-package-dimensions"], { length: 1, width: 2, height: 3 });
  client.setQueryData(["stock-locations"], { locations: [location] });
  vi.spyOn(api.stockLocations, "list").mockResolvedValue({ locations: [location] } as never);
  vi.spyOn(api.conversations, "update").mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ id: "item", stock_location_id: "rack" } as never);
  await render(<ItemDetails convId="item" part="notes" labelsInRail />);
  const select = host.querySelector<HTMLSelectElement>("#item-location-item")!;
  const choose = () => act(async () => {
    select.value = "rack";
    select.dispatchEvent(new Event("change", { bubbles: true }));
  });
  await choose();
  expect(host.textContent).toContain("offline");
  await choose();
  expect(host.textContent).not.toContain("offline");
});

it("reports a failed templates list when the source item loaded", async () => {
  client.setQueryData(["template-source", "item"], { fields: { title: "Coat" } });
  vi.spyOn(api.templates, "list").mockRejectedValue(new Error("Templates unavailable"));
  await render(<ListingTemplatesDialog conversationId="item" onClose={vi.fn()} />);
  await click("Save as template");
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
  expect(document.body.textContent).toContain("Templates unavailable");
});

it("clears both the eBay category id and path", async () => {
  client.setQueryData(["seller-region"], { country: "CA" });
  const change = vi.fn();
  await render(<EbayCategorySelect id="category" value="Coats" onChange={change} />);
  await act(async () => host.querySelector<HTMLButtonElement>('[data-slot="combobox-clear"]')!.click());
  expect(change).toHaveBeenCalledWith("", "");
});
