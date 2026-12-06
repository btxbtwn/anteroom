import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { PhotoLoadError, cachedPrivateImage, forgetDeviceImages, forgetPrivateImage, loadPrivateImage } from "./privateImages";
import { SIGNED_PHOTO_CDN_TIMEOUT_MS, installHostedApiSession } from "./transport";

let uninstall: () => void = () => {};
let created = 0;
const fetchMock = vi.fn(async () => new Response(new Blob(["jpeg"]), { status: 200 }));

function signIn(seller = "alice") {
  uninstall();
  uninstall = installHostedApiSession({
    seller, origin: "https://anteroom.test", accessToken: async () => "token", unauthorized: () => {},
  });
}

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  vi.stubGlobal("URL", Object.assign(URL, {
    createObjectURL: () => `blob:${++created}`,
    revokeObjectURL: vi.fn(),
  }));
  fetchMock.mockClear();
  signIn();
});

afterEach(() => { uninstall(); vi.unstubAllGlobals(); });

/** Cache Storage as the browser has it: named caches of request URL to response. */
function deviceCaches() {
  const stores = new Map<string, Map<string, Response>>();
  const keyOf = (request: RequestInfo | URL) => {
    if (typeof request === "string") return request;
    const parsed = request instanceof URL ? request : new URL(request.url);
    return parsed.pathname + parsed.search;
  };
  const open = async (name: string) => {
    if (!stores.has(name)) stores.set(name, new Map());
    const store = stores.get(name)!;
    return {
      match: async (url: RequestInfo | URL) => store.get(keyOf(url))?.clone(),
      put: async (url: RequestInfo | URL, response: Response) => { store.set(keyOf(url), response); },
      keys: async () => [...store.keys()].map(url => new Request(new URL(url, "https://anteroom.test"))),
      delete: async (url: RequestInfo | URL) => store.delete(keyOf(url)),
    };
  };
  return { stores, api: { open, keys: async () => [...stores.keys()], delete: async (name: string) => stores.delete(name) } };
}

it("shows a thumbnail seen before without downloading it after a reload", async () => {
  const device = deviceCaches();
  vi.stubGlobal("caches", device.api);
  const src = "/api/photos/kept/thumb?size=96&v=abc";
  await loadPrivateImage(src);
  await vi.waitFor(() => expect(device.stores.get("anteroom-thumbnails:alice")?.has(src)).toBe(true));
  // A reload starts with an empty page cache and a new sign-in token.
  signIn("bob");
  signIn("alice");
  expect(cachedPrivateImage(src)).toBeUndefined();
  expect(await loadPrivateImage(src)).toMatch(/^blob:/);
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

it("keeps each seller's thumbnails apart and forgets them on sign-out", async () => {
  const device = deviceCaches();
  vi.stubGlobal("caches", device.api);
  const src = "/api/photos/private/thumb?size=96&v=abc";
  await loadPrivateImage(src);
  await vi.waitFor(() => expect(device.stores.get("anteroom-thumbnails:alice")?.has(src)).toBe(true));
  signIn("bob");
  await loadPrivateImage(src);
  expect(fetchMock).toHaveBeenCalledTimes(2);
  await forgetDeviceImages();
  expect([...device.stores.keys()]).toEqual([]);
});

it("prunes other sellers' thumbnail caches on sign-in while keeping the current seller's", async () => {
  const device = deviceCaches();
  vi.stubGlobal("caches", device.api);
  const src = "/api/photos/private/thumb?size=96&v=abc";
  await loadPrivateImage(src);
  await vi.waitFor(() => expect(device.stores.get("anteroom-thumbnails:alice")?.has(src)).toBe(true));
  signIn("bob");
  await loadPrivateImage(src);
  await vi.waitFor(() => expect(device.stores.get("anteroom-thumbnails:bob")?.has(src)).toBe(true));

  await forgetDeviceImages("bob");
  expect([...device.stores.keys()]).toEqual(["anteroom-thumbnails:bob"]);
});

it("lets a sign-in prune supersede an earlier signed-out clear without deleting the new seller's cache", async () => {
  const device = deviceCaches();
  let releaseFirstKeys!: (names: string[]) => void;
  let calls = 0;
  vi.stubGlobal("caches", {
    ...device.api,
    keys: () => {
      calls += 1;
      if (calls === 1) return new Promise<string[]>(resolve => { releaseFirstKeys = resolve; });
      return device.api.keys();
    },
  });
  device.stores.set("anteroom-thumbnails:alice", new Map());
  device.stores.set("anteroom-thumbnails:bob", new Map());

  const staleClear = forgetDeviceImages();
  const signInPrune = forgetDeviceImages("bob");
  await signInPrune;
  releaseFirstKeys(["anteroom-thumbnails:alice", "anteroom-thumbnails:bob"]);
  await staleClear;

  expect([...device.stores.keys()]).toEqual(["anteroom-thumbnails:bob"]);
});

it("keeps versioned full-size photos on the device and fetches a new version again", async () => {
  const device = deviceCaches();
  vi.stubGlobal("caches", device.api);
  const v1 = "/api/conversations/c1/photos/p1/bytes?v=abc123";
  const v2 = "/api/conversations/c1/photos/p1/bytes?v=def456";

  await loadPrivateImage(v1);
  await vi.waitFor(() => expect(device.stores.get("anteroom-photos:alice")?.has(v1)).toBe(true));

  // A reload starts with an empty page cache and a new sign-in token; opening again makes no network request.
  signIn("bob");
  signIn("alice");
  expect(cachedPrivateImage(v1)).toBeUndefined();
  expect(await loadPrivateImage(v1)).toMatch(/^blob:/);
  expect(fetchMock).toHaveBeenCalledTimes(1);

  // A replaced/edited photo carries a new version and is fetched again.
  expect(await loadPrivateImage(v2)).toMatch(/^blob:/);
  expect(fetchMock).toHaveBeenCalledTimes(2);
  await vi.waitFor(() => expect(device.stores.get("anteroom-photos:alice")?.has(v2)).toBe(true));
});

it("does not keep unversioned full-size photos on the device", async () => {
  const device = deviceCaches();
  vi.stubGlobal("caches", device.api);
  await loadPrivateImage("/api/conversations/c1/photos/p1/bytes");
  await loadPrivateImage("/api/conversations/c1/photos/p1/bytes?v=");
  await Promise.resolve();
  expect(device.stores.size).toBe(0);
});

it("keeps each seller's full-size photos apart and clears them on sign-out or prune", async () => {
  const device = deviceCaches();
  vi.stubGlobal("caches", device.api);
  const src = "/api/conversations/c1/photos/p1/bytes?v=abc";
  await loadPrivateImage(src);
  await vi.waitFor(() => expect(device.stores.get("anteroom-photos:alice")?.has(src)).toBe(true));

  // Another seller signing in on the same device cannot read Alice's cached photo.
  signIn("bob");
  await loadPrivateImage(src);
  expect(fetchMock).toHaveBeenCalledTimes(2);
  await vi.waitFor(() => expect(device.stores.get("anteroom-photos:bob")?.has(src)).toBe(true));

  // Sign-in prune removes Alice's full-size cache while keeping Bob's.
  await forgetDeviceImages("bob");
  expect([...device.stores.keys()]).toEqual(["anteroom-photos:bob"]);

  // Sign-out clears Bob's full-size cache too.
  await forgetDeviceImages();
  expect([...device.stores.keys()]).toEqual([]);
});

it("bounds full-size photos kept on the device by dropping the oldest entries", async () => {
  const device = deviceCaches();
  vi.stubGlobal("caches", device.api);
  for (let i = 0; i < 105; i += 1) {
    await loadPrivateImage(`/api/conversations/c1/photos/p${i}/bytes?v=v${i}`);
  }
  await vi.waitFor(() => expect(device.stores.get("anteroom-photos:alice")?.size).toBe(100));
  const kept = device.stores.get("anteroom-photos:alice")!;
  expect(kept.has("/api/conversations/c1/photos/p0/bytes?v=v0")).toBe(false);
  expect(kept.has("/api/conversations/c1/photos/p4/bytes?v=v4")).toBe(false);
  expect(kept.has("/api/conversations/c1/photos/p5/bytes?v=v5")).toBe(true);
  expect(kept.has("/api/conversations/c1/photos/p104/bytes?v=v104")).toBe(true);
});

it("drops a full-size photo from the device cache on forgetPrivateImage so Retry fetches again", async () => {
  const device = deviceCaches();
  vi.stubGlobal("caches", device.api);
  const src = "/api/conversations/c1/photos/unreadable/bytes?v=1";
  await loadPrivateImage(src);
  await vi.waitFor(() => expect(device.stores.get("anteroom-photos:alice")?.has(src)).toBe(true));

  forgetPrivateImage(src);
  await loadPrivateImage(src);
  expect(fetchMock).toHaveBeenCalledTimes(2);
});

it("loads a cover once and shows it again without downloading it", async () => {
  const src = "/api/photos/p1/thumb?size=96&v=abc";
  const first = await loadPrivateImage(src);
  expect(cachedPrivateImage(src)).toBe(first);
  expect(await loadPrivateImage(src)).toBe(first);
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

it("forgets the last account's photos when the account changes", async () => {
  const src = "/api/photos/p2/thumb?size=96&v=abc";
  await loadPrivateImage(src);
  signIn();
  expect(cachedPrivateImage(src)).toBeUndefined();
  await loadPrivateImage(src);
  expect(fetchMock).toHaveBeenCalledTimes(2);
});

it("shares one download between a warm-up and the photo that mounts while it runs", async () => {
  const src = "/api/photos/p3/thumb?size=192&v=abc";
  const viewer = new AbortController();
  const [warm, shown] = await Promise.all([loadPrivateImage(src), loadPrivateImage(src, viewer.signal)]);
  expect(shown).toBe(warm);
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

it("lets one viewer stop waiting without cancelling the shared download", async () => {
  const src = "/api/photos/p4/thumb?size=192&v=abc";
  const viewer = new AbortController();
  const warm = loadPrivateImage(src);
  const shown = loadPrivateImage(src, viewer.signal);
  viewer.abort();
  await expect(shown).rejects.toThrow();
  const url = await warm;
  expect(cachedPrivateImage(src)).toBe(url);
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

it("stops a download once its only viewer scrolls away", async () => {
  const src = "/api/photos/p5/thumb?size=96&v=abc";
  let aborted = false;
  fetchMock.mockImplementationOnce(((_input: string, init: RequestInit) => new Promise((_resolve, reject) => {
    init.signal?.addEventListener("abort", () => { aborted = true; reject(new DOMException("gone", "AbortError")); });
  })) as never);
  const viewer = new AbortController();
  const shown = loadPrivateImage(src, viewer.signal);
  await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled());
  viewer.abort();
  await expect(shown).rejects.toThrow();
  await vi.waitFor(() => expect(aborted).toBe(true));
});

it("can immediately reload a cover after its warm-up is cancelled", async () => {
  const src = "/api/photos/cancelled-warm/thumb?size=96&v=abc";
  fetchMock.mockImplementationOnce(((_input: string, init: RequestInit) => new Promise((_resolve, reject) => {
    init.signal?.addEventListener("abort", () => reject(new DOMException("gone", "AbortError")));
  })) as never);
  const warm = new AbortController();
  const first = loadPrivateImage(src, warm.signal);
  await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
  warm.abort();
  const shown = loadPrivateImage(src);
  await expect(first).rejects.toThrow();
  await expect(shown).resolves.toMatch(/^blob:/);
  expect(fetchMock).toHaveBeenCalledTimes(2);
});

it("tries a photo again when the network or server fails for a moment", async () => {
  vi.useFakeTimers();
  try {
    fetchMock
      .mockRejectedValueOnce(new TypeError("Failed to fetch"))
      .mockResolvedValueOnce(new Response("busy", { status: 503 }));
    const shown = loadPrivateImage("/api/photos/retry/thumb?size=96&v=abc");
    await vi.runAllTimersAsync();
    expect(await shown).toMatch(/^blob:/);
    expect(fetchMock).toHaveBeenCalledTimes(3);
  } finally { vi.useRealTimers(); }
});

it("does not retry a photo that is gone", async () => {
  fetchMock.mockResolvedValueOnce(new Response("", { status: 404 }));
  await expect(loadPrivateImage("/api/photos/gone/thumb?size=96&v=abc")).rejects.toThrow("Photo unavailable");
  expect(fetchMock).toHaveBeenCalledTimes(1);
});


it.each([401, 403, 404])("reports a refused %i at once, keeping the status for diagnostics", async (status) => {
  fetchMock.mockResolvedValueOnce(new Response("", { status }));
  const failure = await loadPrivateImage(`/api/conversations/c/photos/p${status}/bytes?v=abc`).catch((error: unknown) => error);
  expect(failure).toBeInstanceOf(PhotoLoadError);
  expect((failure as PhotoLoadError).status).toBe(status);
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

it("reports a server failure only after trying again, with its status", async () => {
  vi.useFakeTimers();
  try {
    fetchMock.mockResolvedValue(new Response("busy", { status: 503 }));
    const failure = loadPrivateImage("/api/conversations/c/photos/busy/bytes?v=abc").catch((error: unknown) => error);
    await vi.runAllTimersAsync();
    const error = await failure;
    expect(error).toBeInstanceOf(PhotoLoadError);
    expect((error as PhotoLoadError).status).toBe(503);
    expect(fetchMock).toHaveBeenCalledTimes(3);
  } finally {
    vi.useRealTimers();
    fetchMock.mockReset();
    fetchMock.mockImplementation(async () => new Response(new Blob(["jpeg"]), { status: 200 }));
  }
});

it("holds background slots until thumbnail bodies finish downloading", async () => {
  const { registerBackgroundSignal } = await import("./requestScheduler");
  let release!: () => void;
  const body = new Promise<void>(resolve => { release = resolve; });
  const fetch = vi.fn(async () => ({ ok: true, blob: async () => { await body; return new Blob(["jpeg"]); } }));
  vi.stubGlobal("fetch", fetch);
  const signal = registerBackgroundSignal(new AbortController().signal);
  const photos = Promise.all([1, 2, 3, 4].map(i => loadPrivateImage("/api/photos/slow-" + i, signal)));
  try {
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(2));
  } finally { release(); await photos; }
  expect(fetch).toHaveBeenCalledTimes(4);
});

it("fetches hosted photos directly from reused signed CDN URLs with cache: no-store and no Authorization", async () => {
  const device = deviceCaches();
  vi.stubGlobal("caches", device.api);
  const signedUrl = "https://project.supabase.co/storage/v1/object/sign/anteroom-photos/alice/c1/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.jpg?token=sig1";
  const calls: Array<{ url: string; init: RequestInit | undefined }> = [];
  fetchMock.mockImplementation((async (input: string, init?: RequestInit) => {
    calls.push({ url: String(input), init });
    if (String(input).startsWith("https://anteroom.test/api/")) {
      return new Response(JSON.stringify({ url: signedUrl, expires_in: 3600 }), {
        status: 200,
        headers: { "Content-Type": "application/vnd.anteroom.signed-url+json" },
      });
    }
    return new Response(new Blob(["cdn-jpeg"], { type: "image/jpeg" }), { status: 200 });
  }) as never);

  const src = "/api/conversations/c1/photos/p1/bytes?v=abc123";
  const objectUrl = await loadPrivateImage(src);
  expect(objectUrl).toMatch(/^blob:/);
  expect(calls).toHaveLength(2);
  // First call negotiates signed URL on the authenticated API route.
  const apiHeaders = new Headers(calls[0].init?.headers);
  expect(apiHeaders.get("Authorization")).toBe("Bearer token");
  expect(apiHeaders.get("Accept")).toContain("application/vnd.anteroom.signed-url+json");
  // Second call goes directly to Supabase CDN without Authorization and with cache: no-store.
  expect(calls[1].url).toBe(signedUrl);
  expect(calls[1].init?.cache).toBe("no-store");
  expect(calls[1].init?.credentials).toBe("omit");
  expect(calls[1].init?.referrerPolicy).toBe("no-referrer");
  expect(new Headers(calls[1].init?.headers).has("Authorization")).toBe(false);
  // Stored in per-seller Cache Storage under the canonical /api/... URL so reload avoids network.
  await vi.waitFor(() => expect(device.stores.get("anteroom-photos:alice")?.has(src)).toBe(true));
});

it("falls back to proxying bytes when the signed CDN download stalls past its deadline", async () => {
  vi.useFakeTimers();
  try {
    const signedUrl = "https://project.supabase.co/storage/v1/object/sign/anteroom-photos/alice/c1/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.jpg?token=slow";
    const calls: string[] = [];
    fetchMock.mockImplementation((async (input: string, init?: RequestInit) => {
      const url = String(input);
      calls.push(url);
      if (new Headers(init?.headers).get("Accept")?.includes("application/vnd.anteroom.signed-url+json")) {
        return new Response(JSON.stringify({ url: signedUrl, expires_in: 60 }), {
          status: 200,
          headers: { "Content-Type": "application/vnd.anteroom.signed-url+json" },
        });
      }
      if (url === signedUrl) {
        // Headers arrive, then the body never finishes.
        return { ok: true, status: 200, blob: () => new Promise<Blob>(() => {}) };
      }
      return new Response(new Blob(["proxy-jpeg"]), { status: 200, headers: { "Content-Type": "image/jpeg" } });
    }) as never);

    const loading = loadPrivateImage("/api/photos/stall/thumb?size=96&v=abc");
    await vi.advanceTimersByTimeAsync(SIGNED_PHOTO_CDN_TIMEOUT_MS + 1);
    expect(await loading).toMatch(/^blob:/);
    expect(calls).toEqual([
      "https://anteroom.test/api/photos/stall/thumb?size=96&v=abc",
      signedUrl,
      "https://anteroom.test/api/photos/stall/thumb?size=96&v=abc",
    ]);
  } finally {
    vi.useRealTimers();
    fetchMock.mockReset();
    fetchMock.mockImplementation(async () => new Response(new Blob(["jpeg"]), { status: 200 }));
  }
});

it("falls back to proxying bytes when the signed CDN URL fails or is untrusted", async () => {
  const signedUrl = "https://project.supabase.co/storage/v1/object/sign/anteroom-photos/alice/c1/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.jpg?token=expired";
  const calls: Array<{ url: string; accept: string | null }> = [];
  fetchMock.mockImplementation((async (input: string, init?: RequestInit) => {
    const url = String(input);
    const accept = new Headers(init?.headers).get("Accept");
    calls.push({ url, accept });
    if (url.startsWith("https://anteroom.test/api/") && accept?.includes("application/vnd.anteroom.signed-url+json")) {
      return new Response(JSON.stringify({ url: signedUrl, expires_in: 60 }), {
        status: 200,
        headers: { "Content-Type": "application/vnd.anteroom.signed-url+json" },
      });
    }
    if (url === signedUrl) {
      return new Response("Invalid signature", { status: 400 });
    }
    return new Response(new Blob(["proxy-jpeg"]), { status: 200, headers: { "Content-Type": "image/jpeg" } });
  }) as never);

  const objectUrl = await loadPrivateImage("/api/photos/p1/thumb?size=96&v=abc");
  expect(objectUrl).toMatch(/^blob:/);
  expect(calls).toHaveLength(3);
  expect(calls[1].url).toBe(signedUrl);
  expect(calls[2].url).toBe("https://anteroom.test/api/photos/p1/thumb?size=96&v=abc");
  expect(calls[2].accept).not.toContain("application/vnd.anteroom.signed-url+json");

  // Untrusted URLs (wrong host/path) are never fetched; client falls back straight to proxy.
  calls.length = 0;
  fetchMock.mockImplementation((async (input: string, init?: RequestInit) => {
    const url = String(input);
    const accept = new Headers(init?.headers).get("Accept");
    calls.push({ url, accept });
    if (accept?.includes("application/vnd.anteroom.signed-url+json")) {
      return new Response(JSON.stringify({ url: "https://evil.example/steal?token=x", expires_in: 60 }), {
        status: 200,
        headers: { "Content-Type": "application/vnd.anteroom.signed-url+json" },
      });
    }
    return new Response(new Blob(["proxy-jpeg"]), { status: 200, headers: { "Content-Type": "image/jpeg" } });
  }) as never);

  const safeUrl = await loadPrivateImage("/api/photos/p2/thumb?size=96&v=def");
  expect(safeUrl).toMatch(/^blob:/);
  expect(calls.map(c => c.url)).toEqual([
    "https://anteroom.test/api/photos/p2/thumb?size=96&v=def",
    "https://anteroom.test/api/photos/p2/thumb?size=96&v=def",
  ]);
});
