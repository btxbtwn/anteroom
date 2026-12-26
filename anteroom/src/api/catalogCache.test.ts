import { afterEach, expect, it, vi } from "vitest";
import { api } from "./client";
import { resetCatalogCacheForTests } from "./catalogCache";
import { ApiRequestError } from "./transport";

afterEach(() => {
  resetCatalogCacheForTests();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function fakeCacheStorage() {
  const entries = new Map<string, { body: string; headers: Record<string, string> }>();
  const pending = new Set<Promise<unknown>>();
  const track = <T>(promise: Promise<T>): Promise<T> => {
    pending.add(promise);
    void promise.finally(() => { pending.delete(promise); });
    return promise;
  };
  const cache = {
    match: vi.fn((key: string) => track((async () => {
      const entry = entries.get(key);
      return entry === undefined ? undefined : new Response(entry.body, { headers: entry.headers });
    })())),
    put: vi.fn((key: string, response: Response) => track((async () => {
      const headers: Record<string, string> = {};
      response.headers.forEach((value, name) => { headers[name] = value; });
      entries.set(key, { body: await response.text(), headers });
    })())),
    delete: vi.fn((key: string) => track((async () => entries.delete(key))())),
    keys: vi.fn(() => track((async () => Array.from(entries.keys(), (url) => ({ url })))())),
  };
  const flush = async () => {
    for (let i = 0; i < 6; i += 1) {
      await Promise.resolve();
      if (pending.size > 0) await Promise.allSettled(Array.from(pending));
    }
  };
  return {
    entries,
    cache,
    flush,
    storage: { open: vi.fn(() => track(Promise.resolve(cache))) },
  };
}

function requestHeader(init: RequestInit | undefined, name: string): string | null {
  return new Headers(init?.headers).get(name);
}

it("persists complete category trees in Cache Storage and reuses cached JSON on 304 across reloads", async () => {
  const { entries, flush, storage } = fakeCacheStorage();
  vi.stubGlobal("caches", storage);
  const tree = {
    coverage: "tree",
    complete: true,
    nodes: [{ id: "57988", parent_id: "ebay-root", path: "Clothing > Coats", label: "Coats", is_leaf: true, has_children: false }],
  };
  const etag = '"abc123def4567890"';
  const fetchMock = vi.fn()
    .mockResolvedValueOnce(
      new Response(JSON.stringify(tree), {
        status: 200,
        headers: { "Content-Type": "application/json", ETag: etag, "Cache-Control": "private, no-cache" },
      }),
    )
    .mockResolvedValueOnce(
      new Response(null, {
        status: 304,
        headers: { ETag: etag, "Cache-Control": "private, no-cache" },
      }),
    );
  vi.stubGlobal("fetch", fetchMock);

  const first = await api.catalog.categories("ebay");
  expect(first).toEqual(tree);
  expect(requestHeader(fetchMock.mock.calls[0]?.[1], "If-None-Match")).toBeNull();
  await flush();
  expect(entries.get("/api/catalog/categories?marketplace=ebay")?.headers.etag).toBe(etag);

  // Simulate a full page reload: clear in-memory map while keeping Cache Storage.
  resetCatalogCacheForTests();
  const second = await api.catalog.categories("ebay");
  expect(second).toEqual(tree);
  expect(fetchMock).toHaveBeenCalledTimes(2);
  expect(requestHeader(fetchMock.mock.calls[1]?.[1], "If-None-Match")).toBe(etag);
});

it("never caches incomplete non-US eBay responses and evicts a prior US tree on region switch", async () => {
  const { entries, cache, flush, storage } = fakeCacheStorage();
  vi.stubGlobal("caches", storage);
  const usTree = {
    coverage: "tree",
    complete: true,
    nodes: [{ id: "57988", path: "Clothing > Coats", label: "Coats", is_leaf: true, has_children: false }],
  };
  const gbEmpty = { coverage: "observed", complete: false, nodes: [] };
  const fetchMock = vi.fn()
    .mockResolvedValueOnce(
      new Response(JSON.stringify(gbEmpty), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    )
    .mockResolvedValueOnce(
      new Response(JSON.stringify(usTree), {
        status: 200,
        headers: { "Content-Type": "application/json", ETag: '"us-tree-v1"' },
      }),
    )
    .mockResolvedValueOnce(
      new Response(JSON.stringify(gbEmpty), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
  vi.stubGlobal("fetch", fetchMock);

  // Non-US seller gets complete: false and nothing is persisted.
  const initialGb = await api.catalog.categories("ebay");
  expect(initialGb).toEqual(gbEmpty);
  await flush();
  expect(cache.put).not.toHaveBeenCalled();
  expect(entries.size).toBe(0);

  // US seller caches complete tree.
  const us = await api.catalog.categories("ebay");
  expect(us).toEqual(usTree);
  await flush();
  expect(entries.has("/api/catalog/categories?marketplace=ebay")).toBe(true);

  // Switching to GB revalidates with If-None-Match; server answers 200 {complete: false, nodes: []}.
  resetCatalogCacheForTests();
  const switchedGb = await api.catalog.categories("ebay");
  expect(switchedGb).toEqual(gbEmpty);
  expect(requestHeader(fetchMock.mock.calls[2]?.[1], "If-None-Match")).toBe('"us-tree-v1"');
  await flush();
  expect(entries.has("/api/catalog/categories?marketplace=ebay")).toBe(false);
});

it("caches dropdown-options with ETag and revalidates with 304, refreshing on 200", async () => {
  const { entries, flush, storage } = fakeCacheStorage();
  vi.stubGlobal("caches", storage);
  const v1 = { forms: { depop: { productType: ["coats"] } } };
  const v2 = { forms: { depop: { productType: ["cardigans", "coats"] } } };
  const fetchMock = vi.fn()
    .mockResolvedValueOnce(
      new Response(JSON.stringify(v1), {
        status: 200,
        headers: { "Content-Type": "application/json", ETag: '"drop-v1"' },
      }),
    )
    .mockResolvedValueOnce(
      new Response(null, {
        status: 304,
        headers: { ETag: '"drop-v1"' },
      }),
    )
    .mockResolvedValueOnce(
      new Response(JSON.stringify(v2), {
        status: 200,
        headers: { "Content-Type": "application/json", ETag: '"drop-v2"' },
      }),
    );
  vi.stubGlobal("fetch", fetchMock);

  expect(await api.catalog.dropdownOptions()).toEqual(v1);
  await flush();
  expect(entries.get("/api/catalog/dropdown-options")?.headers.etag).toBe('"drop-v1"');

  resetCatalogCacheForTests();
  expect(await api.catalog.dropdownOptions()).toEqual(v1);
  expect(requestHeader(fetchMock.mock.calls[1]?.[1], "If-None-Match")).toBe('"drop-v1"');

  resetCatalogCacheForTests();
  expect(await api.catalog.dropdownOptions()).toEqual(v2);
  expect(requestHeader(fetchMock.mock.calls[2]?.[1], "If-None-Match")).toBe('"drop-v1"');
  await flush();
  expect(entries.get("/api/catalog/dropdown-options")?.headers.etag).toBe('"drop-v2"');
});

it("falls back gracefully when Cache Storage is unavailable and wraps network failures", async () => {
  vi.stubGlobal("caches", undefined);
  const dropdowns = { forms: { depop: { productType: ["coats"] } } };
  const fetchMock = vi.fn()
    .mockResolvedValueOnce(
      new Response(JSON.stringify(dropdowns), {
        status: 200,
        headers: { "Content-Type": "application/json", ETag: '"drop-v1"' },
      }),
    )
    .mockResolvedValueOnce(
      new Response(null, {
        status: 304,
        headers: { ETag: '"drop-v1"' },
      }),
    )
    .mockRejectedValueOnce(new TypeError("Failed to fetch"));
  vi.stubGlobal("fetch", fetchMock);

  expect(await api.catalog.dropdownOptions()).toEqual(dropdowns);
  // In-memory cache still supports 304 revalidation during the same session.
  expect(await api.catalog.dropdownOptions()).toEqual(dropdowns);
  expect(requestHeader(fetchMock.mock.calls[1]?.[1], "If-None-Match")).toBe('"drop-v1"');

  resetCatalogCacheForTests();
  await expect(api.catalog.dropdownOptions()).rejects.toBeInstanceOf(ApiRequestError);
});
