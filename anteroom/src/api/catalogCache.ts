import { ApiRequestError, retryAfterMs, studioFetch } from "./transport";

export interface CatalogCategoryNode {
  id?: string;
  parent_id?: string;
  path: string;
  label: string;
  is_leaf?: boolean;
  has_children?: boolean;
}

export interface CatalogCategoriesResponse {
  coverage: string;
  complete: boolean;
  nodes: CatalogCategoryNode[];
}

export interface CatalogDropdownOptionsResponse {
  forms: Record<string, Record<string, string[]>>;
}

interface CachedCatalogEntry<T> {
  etag: string;
  data: T;
}

const CATALOG_CACHE = "anteroom-catalog-v1";
const CACHE_READ_TIMEOUT_MS = 500;
const UNAVAILABLE_STATUSES = new Set([502, 503, 504]);

const memoryEntries = new Map<string, CachedCatalogEntry<unknown>>();

function extractErrorMessage(body: unknown, fallback: string): string {
  if (!body || typeof body !== "object") return fallback;
  const record = body as { detail?: unknown; message?: unknown };
  if (typeof record.detail === "string" && record.detail.trim()) return record.detail;
  if (typeof record.message === "string" && record.message.trim()) return record.message;
  return fallback;
}

async function openCatalogCache(): Promise<Cache | null> {
  if (typeof caches === "undefined") return null;
  try {
    return await caches.open(CATALOG_CACHE);
  } catch {
    return null;
  }
}

async function readCatalogFromDevice<T>(
  cacheKey: string,
  isCacheable: (data: T) => boolean,
): Promise<CachedCatalogEntry<T> | null> {
  if (typeof caches === "undefined") return null;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const read = (async (): Promise<CachedCatalogEntry<T> | null> => {
    const cache = await openCatalogCache();
    if (!cache) return null;
    const response = await cache.match(cacheKey);
    if (!response) return null;
    const etag = response.headers.get("ETag")?.trim() ?? "";
    if (!etag) return null;
    const data = (await response.json()) as T;
    if (!data || typeof data !== "object" || !isCacheable(data)) return null;
    return { etag, data };
  })();
  try {
    return await Promise.race([
      read,
      new Promise<null>((resolve) => {
        timer = setTimeout(() => resolve(null), CACHE_READ_TIMEOUT_MS);
      }),
    ]);
  } catch {
    return null;
  } finally {
    if (timer !== undefined) clearTimeout(timer);
    void read.catch(() => null);
  }
}

async function writeCatalogToDevice<T>(cacheKey: string, etag: string, data: T): Promise<void> {
  const cache = await openCatalogCache();
  if (!cache) return;
  try {
    await cache.put(
      cacheKey,
      new Response(JSON.stringify(data), {
        headers: {
          "Content-Type": "application/json",
          ETag: etag,
        },
      }),
    );
  } catch {
    // Quota or private-browsing refusal: in-memory map still keeps it for this page.
  }
}

async function deleteCatalogFromDevice(cacheKey: string): Promise<void> {
  const cache = await openCatalogCache();
  if (!cache) return;
  try {
    await cache.delete(cacheKey);
  } catch {
    // Ignore Cache Storage deletion failures.
  }
}

/**
 * Perform a conditional GET against an ETag-versioned catalog endpoint.
 * Always revalidates with `If-None-Match` when a cached entry exists so region
 * or seed changes immediately supersede cached bytes on a 200, while unchanged
 * payloads return the cached JSON body on 304 without re-downloading megabytes.
 */
async function fetchConditionalCatalog<T>(
  path: string,
  isCacheable: (data: T) => boolean,
  signal?: AbortSignal,
): Promise<T> {
  const url = `/api${path}`;
  let cached = memoryEntries.get(url) as CachedCatalogEntry<T> | undefined;
  if (!cached) {
    const fromDevice = await readCatalogFromDevice<T>(url, isCacheable);
    if (fromDevice) {
      cached = fromDevice;
      memoryEntries.set(url, fromDevice);
    }
  }

  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (cached?.etag) {
    headers["If-None-Match"] = cached.etag;
  }

  let res: Response;
  try {
    res = await studioFetch(url, { headers, cache: "no-store", signal });
  } catch (error) {
    if (error instanceof TypeError) {
      throw new ApiRequestError(
        "Could not reach the server. Check your connection and try again.",
        0,
        true,
      );
    }
    throw error;
  }

  if (res.status === 304 && cached) {
    const refreshedEtag = res.headers.get("ETag")?.trim();
    if (refreshedEtag && refreshedEtag !== cached.etag) {
      const updated = { etag: refreshedEtag, data: cached.data };
      memoryEntries.set(url, updated);
      void writeCatalogToDevice(url, refreshedEtag, cached.data);
    }
    return cached.data;
  }

  if (!res.ok) {
    const parsed = await res.json().catch(() => null);
    const explained = extractErrorMessage(parsed, "").trim().length > 0;
    const body = parsed ?? { detail: res.statusText };
    const retryable = UNAVAILABLE_STATUSES.has(res.status) && !(res.status === 502 && explained);
    throw new ApiRequestError(
      extractErrorMessage(body, `Request failed: ${res.status}`),
      res.status,
      retryable,
      retryAfterMs(res.headers.get("Retry-After")),
      res.headers.get("X-Anteroom-Reason"),
    );
  }

  const data = (await res.json()) as T;
  const etag = res.headers.get("ETag")?.trim() ?? "";
  if (etag && isCacheable(data)) {
    memoryEntries.set(url, { etag, data });
    void writeCatalogToDevice(url, etag, data);
  } else {
    memoryEntries.delete(url);
    void deleteCatalogFromDevice(url);
  }
  return data;
}

function isCacheableCategoryTree(data: CatalogCategoriesResponse): boolean {
  return data.complete === true && data.coverage === "tree";
}

function isCacheableDropdownOptions(data: CatalogDropdownOptionsResponse): boolean {
  return Boolean(data && typeof data === "object" && data.forms && typeof data.forms === "object");
}

export function fetchCatalogCategories(
  marketplace: string,
  options?: { signal?: AbortSignal },
): Promise<CatalogCategoriesResponse> {
  return fetchConditionalCatalog<CatalogCategoriesResponse>(
    `/catalog/categories?marketplace=${encodeURIComponent(marketplace)}`,
    isCacheableCategoryTree,
    options?.signal,
  );
}

export function fetchCatalogDropdownOptions(
  options?: { signal?: AbortSignal },
): Promise<CatalogDropdownOptionsResponse> {
  return fetchConditionalCatalog<CatalogDropdownOptionsResponse>(
    "/catalog/dropdown-options",
    isCacheableDropdownOptions,
    options?.signal,
  );
}

/** Reset in-memory catalog cache between unit tests. */
export function resetCatalogCacheForTests(): void {
  memoryEntries.clear();
}
