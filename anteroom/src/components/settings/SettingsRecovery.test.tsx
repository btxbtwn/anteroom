// @vitest-environment happy-dom
import { act, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "../../api/client";
import { ToastProvider, toastManager } from "../ui/toast";
import { DataSettings } from "./DataSettings";
import { ShippingPresetsSection } from "./ListingRulesSettings";
import { NotificationsSettings } from "./NotificationsSettings";
import { SaleDetectionTracker } from "./SaleDetectionTracker";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function fixture() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const mount = async (children: ReactNode) => {
    await act(async () => root.render(
      <QueryClientProvider client={client}><ToastProvider>{children}</ToastProvider></QueryClientProvider>,
    ));
  };
  return { client, host, mount, dispose: () => {
    act(() => root.unmount());
    client.clear();
    host.remove();
  } };
}

afterEach(() => vi.restoreAllMocks());

it("keeps push preferences available without email data", async () => {
  const { client, host, mount, dispose } = fixture();
  vi.spyOn(api.sellerEmail, "settings").mockRejectedValue(new Error("Email unavailable"));
  client.setQueryData(["seller-push-settings", undefined], { preferences: {}, device_count: 1 });
  try {
    await mount(<NotificationsSettings hosted />);
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
    expect(host.textContent).toContain("Email unavailable");
    expect(host.textContent).toContain("1 registered iPhone");
  } finally { dispose(); }
});

it("keeps both sale retries pending independently", async () => {
  const { client, host, mount, dispose } = fixture();
  const outcomes = ["ebay", "mercari"].map(marketplace => ({ marketplace, eventId: marketplace, retryable: true, status: "failed" }));
  client.setQueryData(["sale-detection-tracker"], { summary: {}, entries: [{ saleId: "1", soldOn: "poshmark", orderStatus: "sold", outcomes }] });
  let rejectFirst!: (error: Error) => void;
  vi.spyOn(api.marketplaceSales, "retryTrackerEvent")
    .mockImplementationOnce(() => new Promise((_, reject) => { rejectFirst = reject; }))
    .mockImplementationOnce(() => new Promise(() => {}));
  try {
    await mount(<SaleDetectionTracker />);
    const buttons = Array.from(host.querySelectorAll("li button")) as HTMLButtonElement[];
    for (const button of buttons) await act(async () => button.click());
    expect(buttons.map(button => button.disabled)).toEqual([true, true]);
    await act(async () => { rejectFirst(new Error("Unavailable")); });
    expect(buttons.map(button => button.disabled)).toEqual([false, true]);
  } finally { dispose(); }
});

it("keeps unfinished preset text and rejects invalid whole numbers", async () => {
  const { client, host, mount, dispose } = fixture();
  client.setQueryData(["settings-shipping-presets"], { presets: [{ id: "1", name: "Box", length: 12, marketplaces: {} }], fields: {} });
  try {
    await mount(<ShippingPresetsSection />);
    act(() => host.querySelector<HTMLButtonElement>('[aria-label="Edit Box"]')!.click());
    const input = host.querySelector<HTMLInputElement>('[aria-label="Length (in)"]')!;
    for (const text of ["1.", "invalid", "10"]) {
      act(() => {
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, text);
        input.dispatchEvent(new Event("input", { bubbles: true }));
      });
      expect(input.value).toBe(text);
      expect(host.querySelector<HTMLButtonElement>('button[type="submit"]')!.disabled).toBe(text !== "10");
    }
  } finally { dispose(); }
});

it("reports denied clipboard access for the folder and error text", async () => {
  const { client, host, mount, dispose } = fixture();
  client.setQueryData(["backups"], {});
  client.setQueryData(["settings-database"], { database_bytes: 0 });
  client.setQueryData(["settings-data-folder"], { path: "/sample" });
  vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new Error("Denied"));
  try {
    await mount(<DataSettings />);
    await act(async () => { toastManager.add({ type: "error", title: "Failed", description: "Sample" }); });
    await act(async () => document.querySelector<HTMLButtonElement>('[aria-label="Copy error"]')!.click());
    await act(async () => host.querySelector<HTMLButtonElement>("#data-folder button")!.click());
    expect(host.textContent).toContain("Could not copy");
    expect(document.querySelector('[aria-label="Could not copy error"]')).toBeTruthy();
  } finally { dispose(); }
});
