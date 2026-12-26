// @vitest-environment happy-dom
import { act, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "../api/client";
import type { PriceDropPreview } from "../api/types";
import { BulkRegeneratePriceDialog } from "./BulkRegeneratePriceDialog";
import { RegeneratePriceDialog } from "./RegeneratePriceDialog";

vi.mock("../api/client", () => ({
  api: {
    listings: {
      priceDropPreview: vi.fn(),
      applyPriceDrop: vi.fn(),
      priceDropComps: vi.fn(),
    },
  },
}));
vi.mock("./PriceDropParts", () => ({
  money: (value: number) => `$${value}`,
  PriceDialog: ({ children, footer }: { children: ReactNode; footer: ReactNode }) => <div>{children}{footer}</div>,
  PriceSection: ({ children }: { children: ReactNode }) => <div>{children}</div>,
  PriceRows: ({ children }: { children: ReactNode }) => <div>{children}</div>,
  PriceRow: ({ title, children }: { title: string; children: ReactNode }) => <div>{title}: {children}</div>,
  PriceStatus: ({ children }: { children: ReactNode }) => <div>{children}</div>,
  PriceChip: ({ children, onClick }: { children: ReactNode; onClick: () => void }) => (
    <button type="button" onClick={onClick}>{children}</button>
  ),
}));
vi.mock("./ui/button", () => ({
  Button: ({ children, disabled, onClick }: { children: ReactNode; disabled?: boolean; onClick: () => void }) => (
    <button type="button" disabled={disabled} onClick={onClick}>{children}</button>
  ),
}));
vi.mock("./ui/toast", () => ({ toastManager: { add: vi.fn() } }));

function floorPreview(revision = "rev-floor"): PriceDropPreview {
  return {
    revision_id: revision,
    current_price: 30,
    first_price: 80,
    age_days: 45,
    sell_through: null,
    suggested_price: 72,
    suggested_percent: 10,
    suggested_effective_percent: 10,
    suggested_mode: "percent",
    suggested_reason: "At $30 price floor — restarting from $80. Standard markdown.",
    percent_options: [10, 15, 20],
    prices_by_percent: { "10": 72, "15": 68, "20": 64 },
    drop_options: [
      { price: 72, percent: 10, effective_percent: 10 },
      { price: 68, percent: 15, effective_percent: 15 },
      { price: 64, percent: 20, effective_percent: 20 },
    ],
    price_floor_restart: { floor: 30, base_price: 80, marketplaces: ["poshmark"] },
    comps: { available: false, text: "", market: "", market_midpoint: null, target_price: null, source: "", query: "" },
    history: [],
  };
}

const hosts: { host: HTMLDivElement; root: ReturnType<typeof createRoot> }[] = [];
function mount(element: ReactNode) {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  hosts.push({ host, root });
  act(() => root.render(element));
  return host;
}
async function settle() {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 15));
  });
}
function click(host: HTMLDivElement, label: string) {
  const button = [...host.querySelectorAll("button")].find((node) => node.textContent === label);
  expect(button, `Expected button "${label}"`).toBeDefined();
  act(() => button!.click());
}

afterEach(() => {
  for (const { host, root } of hosts.splice(0)) {
    act(() => root.unmount());
    host.remove();
  }
  vi.resetAllMocks();
});

it("disables Cancel while the price change is saving", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } });
  client.setQueryData(["price-drop-preview", "coat"], floorPreview());
  vi.mocked(api.listings.applyPriceDrop).mockReturnValue(new Promise(() => {}));
  const host = mount(<QueryClientProvider client={client}>
    <RegeneratePriceDialog convId="coat" open onClose={vi.fn()} onRewrite={vi.fn()} />
  </QueryClientProvider>);
  await settle();
  click(host, "Confirm");
  await settle();
  expect(host.textContent).toContain("Saving…");
  expect([...host.querySelectorAll("button")].find(button => button.textContent === "Cancel")?.disabled).toBe(true);
  client.clear();
});

it("single Regenerate restarts from original price and saves with allow_increase", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.setQueryData(["price-drop-preview", "coat"], floorPreview());
  vi.mocked(api.listings.applyPriceDrop).mockResolvedValue({
    ok: true,
    revision_id: "rev-2",
    price: 72,
    previous_price: 30,
    percent: 10,
    mode: "percent",
    validation: { valid: true, can_send: true, errors: [], warnings: [], info: [] },
  });
  const rewrite = vi.fn();
  const host = mount(
    <QueryClientProvider client={client}>
      <RegeneratePriceDialog convId="coat" open onClose={() => {}} onRewrite={rewrite} />
    </QueryClientProvider>,
  );
  await settle();
  expect(host.textContent).toContain("$72 · −10% from $80");
  expect(host.textContent).toContain("Original $80");

  click(host, "Confirm");
  await settle();
  expect(api.listings.applyPriceDrop).toHaveBeenCalledWith("coat", {
    price: 72,
    percent: 10,
    mode: "percent",
    expected_revision_id: "rev-floor",
    allow_increase: true,
  });
  expect(rewrite).toHaveBeenCalledTimes(1);
  client.clear();
});

it("bulk Regenerate defaults to floor-restart suggestions and does not re-fetch on chip clicks", async () => {
  vi.mocked(api.listings.priceDropPreview).mockResolvedValue(floorPreview());
  const confirm = vi.fn();
  const host = mount(
    <BulkRegeneratePriceDialog
      listings={[{ id: "coat", title: "Wool coat", price: 30 }]}
      onClose={() => {}}
      onConfirm={confirm}
    />,
  );
  await settle();
  expect(host.textContent).toContain("$30 → $72");
  expect(api.listings.priceDropPreview).toHaveBeenCalledTimes(1);

  click(host, "Keep prices");
  await settle();
  expect(api.listings.priceDropPreview).toHaveBeenCalledTimes(1);

  click(host, "Each listing's suggestion");
  click(host, "Update prices and rewrite");
  expect(confirm.mock.calls[0][0].get("coat")).toEqual({
    expected_revision_id: "rev-floor",
    price: 72,
    percent: 10,
    mode: "percent",
    allow_increase: true,
  });
});
