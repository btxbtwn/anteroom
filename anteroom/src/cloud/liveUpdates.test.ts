// @vitest-environment happy-dom
import { QueryClient, QueryObserver } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { BUSY_POLL_MS, IDLE_POLL_MS, LIVE_IDLE_POLL_MS, pollMs, setLiveUpdates } from "../api/polling";
import { createStudioQueryClient, LIVE_STALE_MS, STALE_MS } from "../api/queryClient";
import { INVENTORY_REFRESH_MS } from "../api/inventoryRefresh";
import { followSellerChanges, invalidateTopics, queryKeyMatchesTopic, TOPIC_QUERY_KEYS } from "./liveUpdates";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  setLiveUpdates(null);
});

describe("queryKeyMatchesTopic", () => {
  it("maps each server topic to the screens it covers", () => {
    expect(queryKeyMatchesTopic("listings", ["conversations"])).toBe(true);
    expect(queryKeyMatchesTopic("listings", ["listing", "c1"])).toBe(true);
    expect(queryKeyMatchesTopic("listings", ["marketplace-history", "c1"])).toBe(true);
    expect(queryKeyMatchesTopic("listings", ["profit-and-loss", "accrual"])).toBe(true);
    expect(queryKeyMatchesTopic("photos", ["photos", "c1"])).toBe(true);
    expect(queryKeyMatchesTopic("jobs", ["jobs", "c1"])).toBe(true);
    expect(queryKeyMatchesTopic("jobs", ["queue"])).toBe(true);
    expect(queryKeyMatchesTopic("settings", ["settings-ui"])).toBe(true);
    expect(queryKeyMatchesTopic("settings", ["settings-provider"])).toBe(true);
    expect(queryKeyMatchesTopic("settings", ["native-editor-form", "c1", "ebay", "123", "hash"])).toBe(true);
    expect(queryKeyMatchesTopic("assistant", ["assistant", "threads"])).toBe(true);
    expect(queryKeyMatchesTopic("sales", ["marketplace-sales"])).toBe(true);
    expect(queryKeyMatchesTopic("listings", ["marketplace-sales", "still-listed"])).toBe(true);
    expect(queryKeyMatchesTopic("settings", ["marketplace-sales", "still-listed"])).toBe(true);
    expect(queryKeyMatchesTopic("sales", ["marketplace-history", "c1"])).toBe(true);
    expect(queryKeyMatchesTopic("promotions", ["promotion-automations"])).toBe(true);
    expect(queryKeyMatchesTopic("promotions", ["promotions"])).toBe(true);
    expect(queryKeyMatchesTopic("promotions", ["promotion-floors"])).toBe(true);
    expect(queryKeyMatchesTopic("promotions", ["home"])).toBe(true);
    // A send that finishes updates the offer card and an open offer log.
    expect(queryKeyMatchesTopic("promotions", ["offer-log"])).toBe(true);
    expect(queryKeyMatchesTopic("promotions", ["offer-analytics", "2026-11-16"])).toBe(true);
    expect(queryKeyMatchesTopic("automations", ["offer-log"])).toBe(true);
    expect(queryKeyMatchesTopic("automations", ["offer-analytics", "2026-11-16"])).toBe(true);
    expect(queryKeyMatchesTopic("sales", ["boxes"])).toBe(true);
    // A cadence saved, or a draft/relist scheduled, on another device moves the next open slots.
    expect(queryKeyMatchesTopic("automations", ["scheduled-draft-cadence", "America/Chicago"])).toBe(true);
    expect(queryKeyMatchesTopic("listings", ["scheduled-draft-cadence", "America/Chicago"])).toBe(true);
    expect(queryKeyMatchesTopic("automations", ["auto-relist-cadence", "America/Chicago"])).toBe(true);
    expect(queryKeyMatchesTopic("automations", ["auto-relist-scheduled"])).toBe(true);
    expect(queryKeyMatchesTopic("listings", ["auto-relist-scheduled"])).toBe(true);
    expect(queryKeyMatchesTopic("automations", ["auto-relist-refreshes"])).toBe(true);
    expect(queryKeyMatchesTopic("listings", ["auto-relist-refreshes"])).toBe(true);
  });

  it("leaves other screens and unknown topics alone", () => {
    expect(queryKeyMatchesTopic("assistant", ["conversations"])).toBe(false);
    expect(queryKeyMatchesTopic("settings", ["settings"])).toBe(false);
    expect(queryKeyMatchesTopic("listings", ["extension-status"])).toBe(false);
    // Native and legacy form schemas are keyed by category/contract; a plain
    // field edit broadcast must not force-refetch the entire form.
    expect(queryKeyMatchesTopic("listings", ["native-editor-form", "c1", "ebay", "123", "hash"])).toBe(false);
    expect(queryKeyMatchesTopic("listings", ["listing-fields", "c1"])).toBe(false);
    expect(queryKeyMatchesTopic("promotions", ["conversations"])).toBe(false);
    expect(queryKeyMatchesTopic("promotions", ["conversation", "c1"])).toBe(false);
    expect(queryKeyMatchesTopic("unknown", ["conversations"])).toBe(false);
    expect(queryKeyMatchesTopic("listings", [{ id: 1 }])).toBe(false);
  });

  it("covers every topic the server writes", () => {
    expect(Object.keys(TOPIC_QUERY_KEYS).sort()).toEqual(
      ["assistant", "automations", "inbox", "jobs", "listings", "photos", "promotions", "sales", "settings"]);
  });
});

describe("invalidateTopics", () => {
  it("finishes an in-flight read before refreshing changes without duplicating server work", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    client.setQueryData(["conversations"], "before");
    let complete!: (value: string) => void;
    const read = vi.fn(() => new Promise<string>(resolve => { complete = resolve; }));
    const observer = new QueryObserver(client, { queryKey: ["conversations"], queryFn: read });
    const stop = observer.subscribe(() => {});
    try {
      expect(read).toHaveBeenCalledTimes(1);
      const refreshes = [invalidateTopics(client, ["listings"]), invalidateTopics(client, ["jobs"])];
      // API reads do not consume React Query's AbortSignal. Cancelling a
      // refetch abandons its result but leaves the server using a connection.
      expect(read).toHaveBeenCalledTimes(1);
      complete("during");
      await vi.waitFor(() => expect(read).toHaveBeenCalledTimes(2));
      complete("after");
      await Promise.all(refreshes);
      expect(client.getQueryData(["conversations"])).toBe("after");
      expect(read).toHaveBeenCalledTimes(2);
    } finally { stop(); client.clear(); }
  });

  it("marks only the matching queries stale", async () => {
    const client = new QueryClient();
    for (const key of [["conversations"], ["assistant", "threads"], ["settings-ui"]]) client.setQueryData(key, 1);
    invalidateTopics(client, ["listings"]);
    expect(client.getQueryState(["conversations"])?.isInvalidated).toBe(true);
    expect(client.getQueryState(["assistant", "threads"])?.isInvalidated).toBe(false);
    expect(client.getQueryState(["settings-ui"])?.isInvalidated).toBe(false);
  });

  it("refreshes after a failed read and leaves closed screens stale", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    client.setQueryData(["conversations"], "before");
    let reject!: (error: Error) => void;
    const read = vi.fn().mockImplementationOnce(() => new Promise((_resolve, fail) => { reject = fail; }))
      .mockResolvedValue("after");
    const observer = new QueryObserver(client, { queryKey: ["conversations"], queryFn: read });
    const stop = observer.subscribe(() => {});
    const refresh = invalidateTopics(client, ["listings"]);
    reject(new Error("Temporary read failure"));
    await refresh;
    expect(client.getQueryData(["conversations"])).toBe("after");
    expect(read).toHaveBeenCalledTimes(2);
    stop();
    await invalidateTopics(client, ["listings"]);
    expect(read).toHaveBeenCalledTimes(2);
    expect(client.getQueryState(["conversations"])?.isInvalidated).toBe(true);
    client.clear();
  });

  it("fetches changes arriving during the follow-up read too", async () => {
    const client = new QueryClient();
    client.setQueryData(["conversations"], "before");
    let complete!: (value: string) => void;
    const read = vi.fn(() => new Promise<string>(resolve => { complete = resolve; }));
    const observer = new QueryObserver(client, { queryKey: ["conversations"], queryFn: read });
    const stop = observer.subscribe(() => {});
    try {
      const first = invalidateTopics(client, ["listings"]);
      complete("during");
      await vi.waitFor(() => expect(read).toHaveBeenCalledTimes(2));
      const latest = invalidateTopics(client, ["listings"]);
      expect(read).toHaveBeenCalledTimes(2);
      complete("after first change");
      await vi.waitFor(() => expect(read).toHaveBeenCalledTimes(3));
      complete("latest change");
      await Promise.all([first, latest]);
      expect(client.getQueryData(["conversations"])).toBe("latest change");
    } finally { stop(); client.clear(); }
  });

  it("refreshes native-editor-form only for listings whose pricing inputs changed remotely while pricing rules are enabled", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    client.setQueryData(["settings-pricing-rules"], { enabled: true });
    client.setQueryData(["listing", "c1"], { conversation_id: "c1", current_revision_id: "r1", listing: { title: "Coat", price: 30 } });
    client.setQueryData(["listing", "c2"], { conversation_id: "c2", current_revision_id: "r1", listing: { title: "Hat", price: 20 } });
    client.setQueryData(["native-editor-form", "c1", "ebay", "cat", "hash"], { marketplace: "ebay", fields: [] });
    client.setQueryData(["native-editor-form", "c2", "ebay", "cat", "hash"], { marketplace: "ebay", fields: [] });
    const readC1 = vi.fn(async () => ({ conversation_id: "c1", current_revision_id: "r2", listing: { title: "Coat", price: 45 } }));
    const readC2 = vi.fn(async () => ({ conversation_id: "c2", current_revision_id: "r2", listing: { title: "Hat edited", price: 20 } }));
    const stopC1 = new QueryObserver(client, { queryKey: ["listing", "c1"], queryFn: readC1, staleTime: Infinity }).subscribe(() => {});
    const stopC2 = new QueryObserver(client, { queryKey: ["listing", "c2"], queryFn: readC2, staleTime: Infinity }).subscribe(() => {});
    try {
      await invalidateTopics(client, ["listings"]);
      expect(client.getQueryState(["native-editor-form", "c1", "ebay", "cat", "hash"])?.isInvalidated).toBe(true);
      expect(client.getQueryState(["native-editor-form", "c2", "ebay", "cat", "hash"])?.isInvalidated).toBe(false);
    } finally { stopC1(); stopC2(); client.clear(); }
  });
});

function fakeSupabase() {
  let onChange: (message: { payload?: { topic?: unknown } }) => void = () => {};
  let onStatus: (status: string) => void = () => {};
  const channel = {
    on: vi.fn((_type: string, _filter: unknown, callback: typeof onChange) => { onChange = callback; return channel; }),
    subscribe: vi.fn((callback: typeof onStatus) => { onStatus = callback; return channel; }),
  };
  const client = {
    channel: vi.fn(() => channel),
    removeChannel: vi.fn(async () => "ok"),
    realtime: { setAuth: vi.fn(async () => {}) },
  };
  return { client, channel, change: (topic: unknown) => onChange({ payload: { topic } }), status: (value: string) => onStatus(value) };
}

describe("followSellerChanges", () => {
  it("subscribes to the seller's own feed and relaxes polling only while subscribed", async () => {
    vi.stubGlobal("document", { hasFocus: () => true });
    const fake = fakeSupabase();
    const stop = followSellerChanges(fake.client as never, "seller-1", "token", new QueryClient());
    await Promise.resolve();
    expect(fake.client.realtime.setAuth).toHaveBeenCalledWith("token");
    expect(fake.client.channel).toHaveBeenCalledWith("seller-changes:seller-1", { config: { private: true } });
    expect(fake.channel.on).toHaveBeenCalledWith("broadcast", { event: "change" }, expect.any(Function));
    expect(pollMs(IDLE_POLL_MS)).toBe(IDLE_POLL_MS);
    fake.status("SUBSCRIBED");
    expect(pollMs(IDLE_POLL_MS)).toBe(LIVE_IDLE_POLL_MS);
    fake.status("CHANNEL_ERROR");
    expect(pollMs(IDLE_POLL_MS)).toBe(IDLE_POLL_MS);
    fake.status("SUBSCRIBED");
    stop();
    expect(pollMs(IDLE_POLL_MS)).toBe(IDLE_POLL_MS);
    expect(fake.client.removeChannel).toHaveBeenCalledWith(fake.channel);
  });

  it("keeps read data for a minute only while the feed is subscribed", async () => {
    const fake = fakeSupabase();
    const client = createStudioQueryClient();
    const stale = () => client.getDefaultOptions().queries?.staleTime;
    const stop = followSellerChanges(fake.client as never, "seller-1", "token", client);
    await Promise.resolve();
    expect(stale()).toBe(STALE_MS);
    fake.status("SUBSCRIBED");
    expect(stale()).toBe(LIVE_STALE_MS);
    expect(client.getDefaultOptions().queries?.networkMode).toBe("always");
    fake.status("CHANNEL_ERROR");
    expect(stale()).toBe(STALE_MS);
    fake.status("SUBSCRIBED");
    stop();
    expect(stale()).toBe(STALE_MS);
  });

  it("refreshes the topic's screens once per burst", async () => {
    vi.useFakeTimers();
    const fake = fakeSupabase();
    const client = new QueryClient();
    const invalidate = vi.spyOn(client, "invalidateQueries");
    const stop = followSellerChanges(fake.client as never, "seller-1", "token", client);
    await Promise.resolve();
    fake.status("SUBSCRIBED");
    await vi.advanceTimersByTimeAsync(0);
    invalidate.mockClear();
    fake.change("jobs");
    fake.change("jobs");
    fake.change(42);
    expect(invalidate).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(300);
    // The topic's screens, then the inventory list on the schedule it shares with the app's own saves.
    expect(invalidate).toHaveBeenCalledTimes(2);
    stop();
    fake.change("jobs");
    await vi.advanceTimersByTimeAsync(300);
    expect(invalidate).toHaveBeenCalledTimes(2);
  });

  it("re-reads the inventory list at most once per window while a job streams changes", async () => {
    vi.useFakeTimers();
    const fake = fakeSupabase();
    const client = new QueryClient();
    const inventory = vi.fn(async () => []);
    const jobs = vi.fn(async () => []);
    const observers = [
      new QueryObserver(client, { queryKey: ["conversations"], queryFn: inventory, staleTime: Infinity }),
      new QueryObserver(client, { queryKey: ["jobs"], queryFn: jobs, staleTime: Infinity }),
    ];
    const unsubscribe = observers.map((observer) => observer.subscribe(() => {}));
    await vi.advanceTimersByTimeAsync(0);
    expect(inventory).toHaveBeenCalledTimes(1);
    const stop = followSellerChanges(fake.client as never, "seller-1", "token", client);
    await Promise.resolve();
    fake.status("SUBSCRIBED");
    // The subscription's own catch-up read, then only what the bursts ask for.
    await vi.advanceTimersByTimeAsync(0);
    expect(inventory).toHaveBeenCalledTimes(2);
    inventory.mockClear();
    jobs.mockClear();
    // Ten bursts, one every 400 ms: jobs follow each one, the list at most every five seconds.
    for (let burst = 0; burst < 10; burst += 1) {
      fake.change("jobs");
      await vi.advanceTimersByTimeAsync(400);
    }
    expect(jobs).toHaveBeenCalledTimes(10);
    // The first burst's.
    expect(inventory).toHaveBeenCalledTimes(1);
    // The last change is still fetched once the window passes, and nothing after it.
    await vi.advanceTimersByTimeAsync(INVENTORY_REFRESH_MS);
    expect(inventory).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(INVENTORY_REFRESH_MS * 2);
    expect(inventory).toHaveBeenCalledTimes(2);
    stop();
    unsubscribe.forEach((off) => off());
  });

  it("sends no timed whole-shop read while subscribed, and polls again once the feed drops", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("document", { hasFocus: () => true });
    const fake = fakeSupabase();
    const client = new QueryClient();
    const reads = { conversations: 0, queue: 0, ledger: 0, sessions: 0 };
    const observe = (queryKey: string[], ms: () => number, key: keyof typeof reads) =>
      new QueryObserver(client, {
        queryKey, staleTime: Infinity, refetchInterval: (query) => pollMs(ms(), query),
        queryFn: async () => { reads[key] += 1; return []; },
      });
    let sending = false;
    const observers = [
      observe(["conversations"], () => IDLE_POLL_MS, "conversations"),
      observe(["sales-ledger", "page-1"], () => 15000, "ledger"),
      // A send in progress keeps its fast rate.
      observe(["queue"], () => (sending ? BUSY_POLL_MS : IDLE_POLL_MS), "queue"),
      // The extension's status is not on the feed: it keeps a (stretched) idle pass.
      observe(["extension-status"], () => IDLE_POLL_MS, "sessions"),
    ];
    const unsubscribe = observers.map((observer) => observer.subscribe(() => {}));
    await vi.advanceTimersByTimeAsync(0);
    const stop = followSellerChanges(fake.client as never, "seller-1", "token", client);
    await Promise.resolve();
    fake.status("SUBSCRIBED");
    await vi.advanceTimersByTimeAsync(0);
    const before = { ...reads };
    await vi.advanceTimersByTimeAsync(5 * 60_000);
    expect(reads.conversations).toBe(before.conversations);
    expect(reads.ledger).toBe(before.ledger);
    expect(reads.queue).toBe(before.queue);
    expect(reads.sessions - before.sessions).toBe(5);
    // A change on the feed still re-reads the screen at once.
    fake.change("sales");
    await vi.advanceTimersByTimeAsync(300);
    expect(reads.ledger).toBe(before.ledger + 1);
    // Work in progress polls at its own rate.
    sending = true;
    await observers[2].refetch();
    const queued = reads.queue;
    await vi.advanceTimersByTimeAsync(BUSY_POLL_MS * 3);
    expect(reads.queue).toBe(queued + 3);
    sending = false;
    await vi.advanceTimersByTimeAsync(BUSY_POLL_MS);
    // A dropped feed brings the idle pass back.
    fake.status("CHANNEL_ERROR");
    const dropped = { ...reads };
    await vi.advanceTimersByTimeAsync(IDLE_POLL_MS);
    expect(reads.conversations).toBe(dropped.conversations + 1);
    expect(reads.queue).toBe(dropped.queue + 1);
    await vi.advanceTimersByTimeAsync(15000);
    expect(reads.ledger).toBe(dropped.ledger + 1);
    stop();
    unsubscribe.forEach((off) => off());
  });

  it("catches up on everything when the channel comes up and after it reconnects", async () => {
    const fake = fakeSupabase();
    const client = new QueryClient();
    const invalidate = vi.spyOn(client, "invalidateQueries");
    const stop = followSellerChanges(fake.client as never, "seller-1", "token", client);
    await Promise.resolve();
    fake.status("SUBSCRIBED");
    // A change between the first reads and the subscription was never announced.
    expect(invalidate).toHaveBeenCalledTimes(1);
    fake.status("TIMED_OUT");
    fake.status("SUBSCRIBED");
    expect(invalidate).toHaveBeenCalledTimes(2);
    stop();
  });
});
