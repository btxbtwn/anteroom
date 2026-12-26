// @vitest-environment happy-dom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { PersistedClient } from "@tanstack/react-query-persist-client";

const saved = vi.hoisted(() => ({ writes: [] as unknown[], values: new Map<string, unknown>() }));
vi.mock("idb-keyval", () => ({
  createStore: () => ({}),
  get: async (key: string) => saved.values.get(key),
  set: async (key: string, value: unknown) => {
    if (key === "queries") saved.writes.push(value);
    saved.values.set(key, value);
  },
  del: async (key: string) => { saved.values.delete(key); },
  clear: async () => { saved.values.clear(); },
}));

const { DEVICE_SAVE_EVERY_MS, clearDeviceWorkspace, devicePersister, saveRuntime } = await import("./deviceCache");

function snapshot(n: number): PersistedClient {
  return { timestamp: n, buster: "test", clientState: { queries: [], mutations: [] } };
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("indexedDB", {});
  saved.writes.length = 0;
  saved.values.clear();
});
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

it("writes a burst of cache changes to the device once, with the latest state", async () => {
  const persister = devicePersister("seller-a");
  for (let n = 1; n <= 20; n += 1) await persister.persistClient(snapshot(n));
  await vi.advanceTimersByTimeAsync(0);
  expect(saved.writes).toEqual([]);
  await vi.advanceTimersByTimeAsync(DEVICE_SAVE_EVERY_MS);
  expect(saved.writes).toEqual([snapshot(20)]);
});

it("saves at once when the page is hidden or closed", async () => {
  const persister = devicePersister("seller-a");
  await persister.persistClient(snapshot(1));
  window.dispatchEvent(new Event("pagehide"));
  await vi.advanceTimersByTimeAsync(0);
  expect(saved.writes).toEqual([snapshot(1)]);
  await vi.advanceTimersByTimeAsync(DEVICE_SAVE_EVERY_MS);
  expect(saved.writes).toHaveLength(1);
});

it("erases a previous owner's workspace on a signed-out load without blocking a later sign-in", async () => {
  saved.values.set("owner", "seller-a");
  saved.values.set("queries", snapshot(1));
  saved.values.set("runtime", { value: { hosted: true }, savedAt: 1, buster: "test" });

  await clearDeviceWorkspace();
  expect([...saved.values.keys()]).toEqual([]);

  await saveRuntime("seller-b", { hosted: true });
  expect(saved.values.get("owner")).toBe("seller-b");
  expect(saved.values.has("runtime")).toBe(true);
});

it("keeps the signed-in seller's workspace and erases another seller's", async () => {
  saved.values.set("owner", "seller-a");
  saved.values.set("queries", snapshot(2));

  await clearDeviceWorkspace("seller-a");
  expect(saved.values.get("owner")).toBe("seller-a");
  expect(saved.values.get("queries")).toEqual(snapshot(2));

  await clearDeviceWorkspace("seller-b");
  expect([...saved.values.keys()]).toEqual([]);
});

it("only listens for page exits while a save is pending", async () => {
  const add = vi.spyOn(window, "addEventListener");
  const remove = vi.spyOn(window, "removeEventListener");
  try {
    const persister = devicePersister("seller-c");
    expect(add).not.toHaveBeenCalledWith("pagehide", expect.any(Function));
    await persister.persistClient(snapshot(1));
    await vi.advanceTimersByTimeAsync(DEVICE_SAVE_EVERY_MS);
    expect(remove).toHaveBeenCalledWith("pagehide", expect.any(Function));
  } finally {
    add.mockRestore();
    remove.mockRestore();
  }
});

it("does not recreate an owner when the device is forgotten during a claim", async () => {
  vi.resetModules();
  const cache = await import("./deviceCache");
  const write = cache.saveRuntime("seller-d", {});
  await Promise.resolve();
  await cache.forgetDeviceWorkspace();
  await write;
  expect(saved.values.size).toBe(0);
});
