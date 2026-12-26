// @vitest-environment happy-dom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { useChromeBridge } from "../app/chromeBridge";

const { status, connect, setRelayToken, markLiveBridge, startChromeRelay, stopRelay, studioFetch } = vi.hoisted(() => ({
  status: vi.fn(),
  connect: vi.fn(),
  setRelayToken: vi.fn(),
  markLiveBridge: vi.fn(),
  startChromeRelay: vi.fn(),
  stopRelay: vi.fn(),
  studioFetch: vi.fn(),
}));
vi.mock("../api/cloudExtension", () => ({
  cloudExtension: () => ({ status, setRelayToken, connect, disconnect: vi.fn() }),
  markLiveBridge,
}));
vi.mock("../api/transport", () => ({ studioFetch }));
vi.mock("./chromeRelay", async (original) => ({
  ...await original<typeof import("./chromeRelay")>(),
  startChromeRelay,
}));

import { ChromeBridgeProvider } from "./ChromeBridgeProvider";

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  status.mockResolvedValue({ ok: true, state: "connected", extensionVersion: "9.9.9", supportedActions: ["marketplace.actions"] });
  startChromeRelay.mockReturnValue(stopRelay);
  setRelayToken.mockResolvedValue(true);
  studioFetch.mockResolvedValue({ ok: true, json: async () => ({ token: `seller.${"s".repeat(32)}` }) });
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.clearAllMocks();
});

function Reader({ name }: { name: string }) {
  const bridge = useChromeBridge();
  return <p data-reader={name}>{bridge?.connected ? "connected" : "waiting"}</p>;
}

function Connector() {
  const bridge = useChromeBridge();
  return <button onClick={() => void bridge?.connect()}>Connect</button>;
}

async function render(pages: string[]) {
  await act(async () => {
    root.render(<ChromeBridgeProvider account={{ id: "seller", email: "" }}>
      {pages.map((page) => <Reader key={page} name={page} />)}
    </ChromeBridgeProvider>);
  });
  await act(async () => { await Promise.resolve(); });
}

it("checks Chrome and relays once for the whole workspace, whichever pages read it", async () => {
  await render(["account-menu", "settings"]);
  expect(container.querySelector('[data-reader="account-menu"]')?.textContent).toBe("connected");
  expect(container.querySelector('[data-reader="settings"]')?.textContent).toBe("connected");
  expect(status).toHaveBeenCalledTimes(1);
  expect(startChromeRelay).toHaveBeenCalledTimes(1);
  expect(startChromeRelay.mock.calls[0]![1]).toEqual(["marketplace.actions"]);

  // Leaving Settings keeps the relay running.
  await render(["account-menu"]);
  expect(stopRelay).not.toHaveBeenCalled();
  expect(startChromeRelay).toHaveBeenCalledTimes(1);
});

it("reads as no Bridge outside the signed-in web workspace", async () => {
  await act(async () => { root.render(<Reader name="mac" />); });
  expect(container.querySelector('[data-reader="mac"]')?.textContent).toBe("waiting");
});

it("rechecks Chrome immediately when a newly injected Bridge announces ready on the hosted origin", async () => {
  status
    .mockResolvedValueOnce({ ok: false, state: "unavailable", extensionVersion: "" })
    .mockResolvedValueOnce({ ok: true, state: "connected", extensionVersion: "0.2.112", supportedActions: ["marketplace.actions"] });
  await render(["account-menu"]);
  expect(container.querySelector('[data-reader="account-menu"]')?.textContent).toBe("waiting");
  expect(status).toHaveBeenCalledTimes(1);

  await act(async () => {
    window.dispatchEvent(new MessageEvent("message", {
      origin: "https://evil.example",
      source: window,
      data: { source: "anteroom-extension", version: 1, event: "ready" },
    }));
    await Promise.resolve();
  });
  expect(status).toHaveBeenCalledTimes(1);

  await act(async () => {
    window.dispatchEvent(new MessageEvent("message", {
      origin: "https://myanteroom.com",
      source: window,
      data: { source: "anteroom-extension", version: 1, event: "ready" },
    }));
    await Promise.resolve();
  });
  expect(markLiveBridge).toHaveBeenCalledTimes(1);
  expect(status).toHaveBeenCalledTimes(2);
  expect(container.querySelector('[data-reader="account-menu"]')?.textContent).toBe("connected");
});

it("recovers immediately when the tab comes back online or visible after a transient failure", async () => {
  status
    .mockResolvedValueOnce({ ok: false, state: "unavailable", extensionVersion: "" })
    .mockResolvedValueOnce({ ok: true, state: "connected", extensionVersion: "0.2.130", supportedActions: ["marketplace.actions"] });
  await render(["account-menu"]);
  expect(container.querySelector('[data-reader="account-menu"]')?.textContent).toBe("waiting");

  await act(async () => {
    window.dispatchEvent(new Event("online"));
    await Promise.resolve();
  });
  expect(status).toHaveBeenCalledTimes(2);
  expect(container.querySelector('[data-reader="account-menu"]')?.textContent).toBe("connected");
  expect(startChromeRelay).toHaveBeenCalledTimes(1);
});

it("reschedules the status check immediately when Connect returns pending", async () => {
  status.mockResolvedValue({ ok: false, state: "unavailable", extensionVersion: "" });
  connect.mockResolvedValue({ ok: true, state: "pending", extensionVersion: "0.2.130" });
  await act(async () => {
    root.render(<ChromeBridgeProvider account={{ id: "seller", email: "" }}><Connector /></ChromeBridgeProvider>);
  });
  await act(async () => { await Promise.resolve(); });
  expect(status).toHaveBeenCalledTimes(1);
  await act(async () => {
    container.querySelector("button")!.click();
    await Promise.resolve();
  });
  expect(status.mock.calls.length).toBeGreaterThanOrEqual(2);
});

it("mints and hands the Bridge a scoped relay token only when its worker has none", async () => {
  status
    .mockResolvedValueOnce({ ok: true, state: "connected", extensionVersion: "0.2.131", supportedActions: ["marketplace.actions"], relay: false })
    .mockResolvedValue({ ok: true, state: "connected", extensionVersion: "0.2.131", supportedActions: ["marketplace.actions"], relay: true });
  await render(["account-menu"]);
  expect(studioFetch).toHaveBeenCalledWith("/api/browser-relay/token", expect.objectContaining({ method: "POST" }));
  expect(JSON.parse(String(studioFetch.mock.calls[0]![1]?.body))).toEqual({ account_id: "seller" });
  expect(setRelayToken).toHaveBeenCalledWith(`seller.${"s".repeat(32)}`);
  expect(status.mock.calls.length).toBeGreaterThanOrEqual(2);
});

it("ignores an older status response after a focus check completes", async () => {
  let finish!: (value: unknown) => void;
  status.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
  await render(["account"]);
  await act(async () => { window.dispatchEvent(new Event("focus")); });
  await act(async () => { finish({ ok: false, state: "disconnected" }); });
  expect(container.textContent).toBe("connected");
});
