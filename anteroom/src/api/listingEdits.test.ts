import { readinessKey } from "../components/useInventoryReadiness";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "./client";
import { ApiRequestError } from "./transport";
import { createStudioQueryClient } from "./queryClient";
import { listingEditQueueCount, listingEdits } from "./listingEdits";
import { hasUnsavedWork } from "../lib/unsavedWork";
import type { ListingData, ListingDocument, ListingSaveResult } from "./types";

afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

function setup() {
  const client = createStudioQueryClient();
  client.setQueryData<ListingDocument>(["listing", "item"], {
    conversation_id: "item", current_revision_id: "r0", revision_count: 1,
    listing: { title: "Original", price: 10 }, can_send: false, errors: [], warnings: [],
  });
  return { client, edits: listingEdits(client, "item") };
}
function result(revision: string, listing: ListingData): ListingSaveResult {
  return { ok: true, revision_id: revision, listing, etsy_eligible: false,
    validation: { valid: true, can_send: true, errors: [], warnings: [], info: [] } };
}

it("waits for a draft task and saves retained edits against its latest revision", async () => {
  const { client, edits } = setup();
  const update = vi.spyOn(api.listings, "update")
    .mockRejectedValueOnce(new ApiRequestError("Draft busy", 409, false, null, "draft_busy"))
    .mockImplementationOnce(async (_id, listing) => result("r2", listing));
  vi.spyOn(api.conversations, "activity").mockResolvedValue({ busy: false, writing: false, items: [], message_count: 0, last_message_id: null });
  vi.spyOn(api.listings, "get").mockResolvedValue({
    ...client.getQueryData<ListingDocument>(["listing", "item"])!,
    current_revision_id: "r1", listing: { title: "Original", price: 25 },
  });
  try {
    edits.save({ title: "My edit", price: 10 });
    await vi.waitFor(() => expect(update).toHaveBeenCalledTimes(2));
    expect(update).toHaveBeenLastCalledWith("item", { title: "My edit", price: 25 }, "r1");
    expect(edits.getSnapshot()).toEqual({ draft: null, saving: false, error: null });
  } finally { client.clear(); }
});

it("invalidates only sheet blocks containing the saved listing after the editor detaches", async () => {
  const { client, edits } = setup();
  const key = (id: string) => readinessKey({ id, updated_at: "2026-11-20T12:00:00Z", direct_records: {} });
  const savedBlocks = [["listing-sheet", "depop", [key("another"), key("item")]], ["listing-sheet", "ebay", [key("item")]]];
  const unrelatedBlock = ["listing-sheet", "depop", [key("item-suffix")]];
  for (const key of [...savedBlocks, unrelatedBlock]) client.setQueryData(key, {});
  let finish!: (value: ListingSaveResult) => void;
  vi.spyOn(api.listings, "update").mockReturnValue(new Promise(resolve => { finish = resolve; }));
  const unsubscribe = edits.subscribe(() => {});
  try {
    edits.save({ price: 25 });
    unsubscribe();
    finish(result("r1", { price: 25 }));
    await vi.waitFor(() => {
      for (const key of savedBlocks) expect(client.getQueryState(key)?.isInvalidated).toBe(true);
    });
    expect(client.getQueryState(unrelatedBlock)?.isInvalidated).toBe(false);
  } finally { client.clear(); }
});

it("keeps newer typing while waiting and retains conflicting edits", async () => {
  const { client, edits } = setup();
  let finish!: (value: Awaited<ReturnType<typeof api.conversations.activity>>) => void;
  const activity = new Promise<Awaited<ReturnType<typeof api.conversations.activity>>>(resolve => { finish = resolve; });
  const update = vi.spyOn(api.listings, "update")
    .mockRejectedValue(new ApiRequestError("Draft busy", 409, false, null, "draft_busy"));
  const read = vi.spyOn(api.conversations, "activity").mockReturnValue(activity);
  vi.spyOn(api.listings, "get").mockResolvedValue({
    ...client.getQueryData<ListingDocument>(["listing", "item"])!,
    current_revision_id: "r1", listing: { title: "Chat title", price: 10 },
  });
  try {
    edits.save({ title: "My edit", price: 10 });
    await vi.waitFor(() => expect(read).toHaveBeenCalledOnce());
    expect(edits.getSnapshot().saving).toBe(true);
    expect(edits.getSnapshot().error).toBeNull();
    edits.save({ title: "My latest edit", price: 10 });
    finish({ busy: false, writing: false, items: [], message_count: 0, last_message_id: null });
    await vi.waitFor(() => expect(edits.getSnapshot().error).toContain("also changed"));
    expect(update).toHaveBeenCalledOnce();
    expect(edits.getSnapshot().draft?.title).toBe("My latest edit");
  } finally { edits.discard(); client.clear(); }
});

it("recovers from an HTTP 409 through the listing API without overwriting a newer price", async () => {
  const { client, edits } = setup();
  const fetch = vi.fn()
    .mockResolvedValueOnce(new Response(JSON.stringify({ detail: "This listing changed. Reload it before saving your edits." }), { status: 409 }))
    .mockResolvedValueOnce(new Response(JSON.stringify({
      ...client.getQueryData<ListingDocument>(["listing", "item"])!,
      current_revision_id: "r1", listing: { title: "Original", price: 25 },
    })))
    .mockResolvedValueOnce(new Response(JSON.stringify(result("r2", { title: "Edited", price: 25 }))));
  vi.stubGlobal("fetch", fetch);
  try {
    edits.save({ title: "Edited", price: 10 });
    await vi.waitFor(() => expect(edits.getSnapshot().error).toContain("This listing changed"));
    edits.retry();
    await vi.waitFor(() => expect(edits.getSnapshot().saving).toBe(false));
    expect(fetch).toHaveBeenCalledTimes(3);
    expect(fetch.mock.calls[1][0]).toBe("/api/conversations/item/listing");
    expect(JSON.parse(fetch.mock.calls[2][1].body)).toEqual({
      listing: { title: "Edited", price: 25 }, expected_revision_id: "r1",
    });
    expect(edits.getSnapshot()).toEqual({ draft: null, saving: false, error: null });
    expect(client.getQueryData<ListingDocument>(["listing", "item"])?.listing).toEqual({ title: "Edited", price: 25 });
  } finally { client.clear(); }
});

it("keeps editing during a slow save, coalesces edits, and rebases them onto the server response", async () => {
  const { client, edits } = setup();
  let resolveFirst!: (value: ListingSaveResult) => void;
  const first = new Promise<ListingSaveResult>(resolve => { resolveFirst = resolve; });
  const save = vi.spyOn(api.listings, "update")
    .mockReturnValueOnce(first)
    .mockImplementationOnce(async (_id, listing) => result("r2", listing));
  try {
    edits.save({ title: "First", price: 10 });
    edits.save({ title: "First", price: 20 });
    edits.save({ title: "First", price: 30 });
    expect(edits.getSnapshot().draft?.price).toBe(30);
    expect(edits.getSnapshot().saving).toBe(true);
    expect(save).toHaveBeenCalledTimes(1);
    resolveFirst(result("r1", { title: "Normalized first", price: 10, brand: "Nike" }));
    await vi.waitFor(() => expect(edits.getSnapshot().saving).toBe(false));
    expect(save).toHaveBeenNthCalledWith(2, "item", { title: "Normalized first", price: 30, brand: "Nike" }, "r1");
    expect(client.getQueryData<ListingDocument>(["listing", "item"])?.listing.price).toBe(30);
    expect(edits.getSnapshot().draft).toBeNull();
  } finally { client.clear(); }
});

it("preserves failed edits across remounts and merges separate changes on retry", async () => {
  const { client, edits } = setup();
  const save = vi.spyOn(api.listings, "update").mockRejectedValueOnce(new Error("This listing changed."));
  try {
    edits.save({ title: "My edit", price: 10 });
    await vi.waitFor(() => expect(edits.getSnapshot().error).toBe("This listing changed."));
    edits.save({ title: "My newest edit", price: 20 });
    expect(save).toHaveBeenCalledTimes(1);
    expect(listingEdits(client, "item").getSnapshot().draft?.price).toBe(20);
    client.setQueryData<ListingDocument>(["listing", "item"], old => ({ ...old!, current_revision_id: "someone-else" }));
    vi.spyOn(api.listings, "get").mockResolvedValue({
      ...client.getQueryData<ListingDocument>(["listing", "item"])!,
      listing: { title: "Original", price: 10, brand: "Nike" },
    });
    save.mockImplementationOnce(async (_id, listing) => result("r2", listing));
    edits.retry();
    await vi.waitFor(() => expect(edits.getSnapshot().saving).toBe(false));
    expect(save).toHaveBeenLastCalledWith("item", { title: "My newest edit", price: 20, brand: "Nike" }, "someone-else");
    expect(edits.getSnapshot().error).toBeNull();
    expect(edits.getSnapshot().draft).toBeNull();
  } finally { client.clear(); }
});

it("retries a temporary failure with the retained draft", async () => {
  const { client, edits } = setup();
  vi.spyOn(api.listings, "get").mockResolvedValue(client.getQueryData<ListingDocument>(["listing", "item"])!);
  vi.spyOn(api.listings, "update").mockRejectedValueOnce(new Error("Offline"))
    .mockImplementationOnce(async (_id, listing) => result("r1", listing));
  try {
    edits.save({ title: "Kept edit" });
    await vi.waitFor(() => expect(edits.getSnapshot().error).toBe("Offline"));
    edits.retry();
    await vi.waitFor(() => expect(edits.getSnapshot().draft).toBeNull());
    expect(client.getQueryData<ListingDocument>(["listing", "item"])?.listing.title).toBe("Kept edit");
  } finally { client.clear(); }
});

it("keeps edits and reports the field when both copies changed it", async () => {
  const { client, edits } = setup();
  const save = vi.spyOn(api.listings, "update").mockRejectedValue(new Error("This listing changed."));
  vi.spyOn(api.listings, "get").mockResolvedValue({
    ...client.getQueryData<ListingDocument>(["listing", "item"])!,
    current_revision_id: "external", listing: { title: "Someone else's title", price: 10 },
  });
  try {
    edits.save({ title: "My title", price: 10 });
    await vi.waitFor(() => expect(edits.getSnapshot().saving).toBe(false));
    edits.retry();
    await vi.waitFor(() => expect(edits.getSnapshot().error).toContain("field title also changed"));
    expect(save).toHaveBeenCalledTimes(1);
    expect(edits.getSnapshot().draft?.title).toBe("My title");
  } finally { client.clear(); }
});

it("merges nested edits, cleared arrays and removed fields without losing external changes", async () => {
  const { client, edits } = setup();
  const original = { title: "Original", brand: "Old", depop_specifics: { style: ["Casual"], material: "Cotton" } };
  client.setQueryData<ListingDocument>(["listing", "item"], old => ({ ...old!, listing: original }));
  const save = vi.spyOn(api.listings, "update").mockRejectedValueOnce(new Error("Conflict"))
    .mockImplementationOnce(async (_id, listing) => result("r2", listing));
  vi.spyOn(api.listings, "get").mockResolvedValue({
    ...client.getQueryData<ListingDocument>(["listing", "item"])!, current_revision_id: "r1",
    listing: { ...original, depop_specifics: { style: ["Casual"], material: "Linen" } },
  });
  try {
    edits.save({ title: "Original", depop_specifics: { style: [], material: "Cotton" } });
    await vi.waitFor(() => expect(edits.getSnapshot().saving).toBe(false));
    edits.retry();
    await vi.waitFor(() => expect(edits.getSnapshot().saving).toBe(false));
    expect(save).toHaveBeenLastCalledWith("item", { title: "Original", depop_specifics: { style: [], material: "Linen" } }, "r1");
    expect(edits.getSnapshot().error).toBeNull();
  } finally { client.clear(); }
});

it("includes edits made while retry fetches the latest listing and prevents duplicate retries", async () => {
  const { client, edits } = setup();
  let resolve!: (value: ListingDocument) => void;
  const get = vi.spyOn(api.listings, "get").mockReturnValue(new Promise(done => { resolve = done; }));
  const save = vi.spyOn(api.listings, "update").mockRejectedValueOnce(new Error("Conflict"))
    .mockImplementationOnce(async (_id, listing) => result("r2", listing));
  try {
    edits.save({ title: "First", price: 10 });
    await vi.waitFor(() => expect(edits.getSnapshot().saving).toBe(false));
    edits.retry();
    edits.retry();
    edits.save({ title: "Newest", price: 10 });
    resolve({ ...client.getQueryData<ListingDocument>(["listing", "item"])!, current_revision_id: "r1", listing: { title: "Original", price: 20 } });
    await vi.waitFor(() => expect(edits.getSnapshot().saving).toBe(false));
    expect(get).toHaveBeenCalledTimes(1);
    expect(save).toHaveBeenLastCalledWith("item", { title: "Newest", price: 20 }, "r1");
  } finally { client.clear(); }
});

it("retains the draft if refreshing for retry fails", async () => {
  const { client, edits } = setup();
  const save = vi.spyOn(api.listings, "update").mockRejectedValue(new Error("Conflict"));
  vi.spyOn(api.listings, "get").mockRejectedValue(new Error("Offline"));
  try {
    edits.save({ title: "Kept" });
    await vi.waitFor(() => expect(edits.getSnapshot().saving).toBe(false));
    edits.retry();
    await vi.waitFor(() => expect(edits.getSnapshot().error).toBe("Offline"));
    expect(edits.getSnapshot().draft?.title).toBe("Kept");
    expect(save).toHaveBeenCalledTimes(1);
  } finally { client.clear(); }
});

it("keeps explicitly cleared choices when a refresh returns older saved values", async () => {
  const { client, edits } = setup();
  vi.spyOn(api.listings, "update").mockRejectedValue(new Error("Offline"));
  try {
    edits.save({ title: "Original", depop_specifics: { style: [] } });
    await vi.waitFor(() => expect(edits.getSnapshot().saving).toBe(false));
    client.setQueryData<ListingDocument>(["listing", "item"], old => ({ ...old!,
      listing: { title: "Original", depop_specifics: { style: ["Casual"] } },
    }));
    expect(edits.getSnapshot().draft?.depop_specifics).toEqual({ style: [] });
  } finally { client.clear(); }
});

it("counts a queued or in-flight save as unsaved work and drops the queue once idle", async () => {
  const { client, edits } = setup();
  let finish: (response: Response) => void = () => {};
  vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>((resolve) => { finish = resolve; })));
  const unsubscribe = edits.subscribe(() => {});
  edits.save({ title: "Edited", price: 10 });
  expect(hasUnsavedWork()).toBe(true);
  unsubscribe();
  await new Promise((resolve) => setTimeout(resolve, 0));
  // Closing the editor mid-save keeps the queue until the save lands.
  expect(listingEditQueueCount(client)).toBe(1);
  finish(new Response(JSON.stringify(result("r1", { title: "Edited", price: 10 }))));
  await vi.waitFor(() => expect(edits.getSnapshot().saving).toBe(false));
  expect(edits.pending).toBe(false);
  await vi.waitFor(() => expect(listingEditQueueCount(client)).toBe(0));
});

it("shows a saved price in the inventory row without reading the whole inventory again", async () => {
  const { client, edits } = setup();
  client.setQueryData(["conversations"], [{ id: "item", title: "Original", price: 10 }, { id: "other", title: "Other", price: 5 }]);
  const list = vi.spyOn(api.conversations, "list");
  vi.spyOn(api.listings, "update").mockImplementation(async (_id, listing) => result("r1", listing));
  try {
    edits.save({ title: "Original", price: 32 });
    await vi.waitFor(() => expect(edits.getSnapshot().saving).toBe(false));
    expect(client.getQueryData(["conversations"])).toEqual([{ id: "item", title: "Original", price: 32 }, { id: "other", title: "Other", price: 5 }]);
    expect(list).not.toHaveBeenCalled();
  } finally { client.clear(); }
});

it("keeps a queue that is re-subscribed in the same task, as a remount does", async () => {
  const { client, edits } = setup();
  edits.subscribe(() => {})();
  const unsubscribe = edits.subscribe(() => {});
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(listingEdits(client, "item")).toBe(edits);
  unsubscribe();
  await vi.waitFor(() => expect(listingEditQueueCount(client)).toBe(0));
});


it("merges a delayed preset into the current draft and retains locks added during save", async () => {
  const { client, edits } = setup();
  const original = { title: "Original", price: 10, weight_lb: 1 };
  let finish!: (value: ListingSaveResult) => void;
  const update = vi.spyOn(api.listings, "update")
    .mockReturnValueOnce(new Promise(resolve => { finish = resolve; }))
    .mockImplementationOnce(async (_id, listing) => result("r2", listing));
  try {
    edits.save({ ...original, title: "My newer title" });
    edits.applyTransform(original, { ...original, weight_lb: 3, seller_fields: ["weight_lb"] }, "shipping");
    finish(result("r1", { ...original, title: "My newer title", seller_fields: ["title"] }));
    await vi.waitFor(() => expect(edits.pending).toBe(false));
    expect(update).toHaveBeenLastCalledWith("item", {
      ...original, title: "My newer title", weight_lb: 3, seller_fields: ["title", "weight_lb"],
    }, "r1");
  } finally { client.clear(); }
});

it.each([
  { kind: "shipping", newer: { weight_lb: 2 }, change: { weight_lb: 3 } },
  { kind: "pricing", newer: { price: 20 }, change: { ebay_specifics: { price: 12 } } },
] as const)("refuses a delayed $kind result when a newer edit conflicts", async ({ kind, newer, change }) => {
  const { client, edits } = setup();
  const original = { title: "Original", price: 10, weight_lb: 1 };
  const edited = { ...original, ...newer };
  let finish!: (value: ListingSaveResult) => void;
  const update = vi.spyOn(api.listings, "update").mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
  try {
    edits.save(edited);
    expect(() => edits.applyTransform(original, { ...original, ...change }, kind)).toThrow("The listing changed");
    expect(edits.getSnapshot().draft).toEqual(edited);
    finish(result("r1", edited));
    await vi.waitFor(() => expect(edits.pending).toBe(false));
    expect(update).toHaveBeenCalledTimes(1);
  } finally { client.clear(); }
});

it("checks a delayed preset against edits after reopening the listing", async () => {
  const { client, edits } = setup();
  const original = { title: "Original", price: 10, weight_lb: 1 };
  const edited = { ...original, weight_lb: 2 };
  client.setQueryData<ListingDocument>(["listing", "item"], document => document && { ...document, listing: original });
  const stop = edits.subscribe(() => {});
  stop();
  await vi.waitFor(() => expect(listingEditQueueCount(client)).toBe(0));
  const reopened = listingEdits(client, "item");
  let finish!: (value: ListingSaveResult) => void;
  const update = vi.spyOn(api.listings, "update").mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
  try {
    reopened.save(edited);
    expect(() => edits.applyTransform(original, { ...original, weight_lb: 3 }, "shipping")).toThrow("The listing changed");
    expect(reopened.getSnapshot().draft).toEqual(edited);
    finish(result("r1", edited));
    await vi.waitFor(() => expect(reopened.pending).toBe(false));
    expect(update).toHaveBeenCalledTimes(1);
  } finally { client.clear(); }
});

it("waits on activity.writing rather than activity.busy so a live List does not stall edits", async () => {
  const { client, edits } = setup();
  const update = vi.spyOn(api.listings, "update")
    .mockRejectedValueOnce(new ApiRequestError("Draft busy", 409, false, null, "draft_busy"))
    .mockImplementationOnce(async (_id, listing) => result("r2", listing));
  vi.spyOn(api.conversations, "activity").mockResolvedValue({
    busy: true, writing: false, items: ["Listing on eBay"], message_count: 0, last_message_id: null,
  });
  vi.spyOn(api.listings, "get").mockResolvedValue({
    ...client.getQueryData<ListingDocument>(["listing", "item"])!,
    current_revision_id: "r1", listing: { title: "Original", price: 10 },
  });
  try {
    edits.save({ title: "Updated during List", price: 10 });
    await vi.waitFor(() => expect(update).toHaveBeenCalledTimes(2));
    expect(edits.getSnapshot()).toEqual({ draft: null, saving: false, error: null });
  } finally { client.clear(); }
});

it("stops waiting after the draft_busy deadline and surfaces the retry/discard error state", async () => {
  vi.useFakeTimers();
  const { client, edits } = setup();
  vi.spyOn(api.listings, "update")
    .mockRejectedValue(new ApiRequestError("Draft busy", 409, false, null, "draft_busy"));
  vi.spyOn(api.conversations, "activity").mockResolvedValue({
    busy: true, writing: true, items: ["Generating listing"], message_count: 0, last_message_id: null,
  });
  try {
    edits.save({ title: "Stuck edit", price: 10 });
    await vi.advanceTimersByTimeAsync(65_000);
    expect(edits.getSnapshot().saving).toBe(false);
    expect(edits.getSnapshot().error).toBeTruthy();
    expect(edits.getSnapshot().draft?.title).toBe("Stuck edit");
    edits.discard();
    expect(edits.getSnapshot()).toEqual({ draft: null, saving: false, error: null });
  } finally {
    vi.useRealTimers();
    client.clear();
  }
});
