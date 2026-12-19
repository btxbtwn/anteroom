import { afterEach, describe, expect, it, vi } from "vitest";
import {
  activityPollMs,
  BUSY_POLL_MS,
  conversationJobsPollMs,
  fillLogPollMs,
  hasOpenJob,
  IDLE_POLL_MS,
  INVENTORY_BUSY_POLL_MS,
  inventoryPollMs,
  jobsPollMs,
  LIVE_IDLE_POLL_MS,
  LIVE_POLL_MS,
  pollMs,
  setLiveUpdates,
} from "./polling";

function focusWindow(focused: boolean) {
  vi.stubGlobal("document", { hasFocus: () => focused });
}

afterEach(() => {
  vi.unstubAllGlobals();
  setLiveUpdates(null);
});

const shop = { queryKey: ["conversations"] };
const announcesShop = (queryKey: readonly unknown[]) => queryKey[0] === "conversations";

describe("hasOpenJob", () => {
  it("is true only while a send is still moving", () => {
    expect(hasOpenJob(undefined)).toBe(false);
    expect(hasOpenJob([{ status: "completed" }, { status: "failed" }, { status: "cancelled" }])).toBe(false);
    expect(hasOpenJob([{ status: "completed" }, { status: "dispatched" }])).toBe(true);
    expect(hasOpenJob([{ status: "awaiting_extension" }])).toBe(true);
  });
});

describe("pollMs", () => {
  it("keeps the asked rate while Studio has focus", () => {
    focusWindow(true);
    expect(pollMs(LIVE_POLL_MS)).toBe(LIVE_POLL_MS);
  });

  it("never polls faster than the idle pass behind another window", () => {
    focusWindow(false);
    expect(pollMs(LIVE_POLL_MS)).toBe(IDLE_POLL_MS);
    expect(pollMs(15000)).toBe(15000);
  });
});

describe("live updates", () => {
  it("stretch only the idle pass while subscribed, and polling returns when they stop", () => {
    focusWindow(true);
    setLiveUpdates(announcesShop);
    expect(jobsPollMs([{ status: "completed" }])).toBe(LIVE_IDLE_POLL_MS);
    expect(jobsPollMs([{ status: "queued" }])).toBe(BUSY_POLL_MS);
    expect(activityPollMs(true)).toBe(LIVE_POLL_MS);
    focusWindow(false);
    expect(pollMs(LIVE_POLL_MS)).toBe(IDLE_POLL_MS);
    setLiveUpdates(null);
    focusWindow(true);
    expect(jobsPollMs([{ status: "completed" }])).toBe(IDLE_POLL_MS);
  });

  it("stop the idle pass of a whole-shop read the feed announces, and only while subscribed", () => {
    focusWindow(true);
    setLiveUpdates(announcesShop);
    expect(pollMs(IDLE_POLL_MS, shop)).toBe(false);
    expect(pollMs(15000, shop)).toBe(false);
    // Work in progress keeps its rate; a read the feed does not announce keeps the stretched pass.
    expect(pollMs(BUSY_POLL_MS, shop)).toBe(BUSY_POLL_MS);
    expect(pollMs(IDLE_POLL_MS, { queryKey: ["extension-status"] })).toBe(LIVE_IDLE_POLL_MS);
    setLiveUpdates(null);
    expect(pollMs(IDLE_POLL_MS, shop)).toBe(IDLE_POLL_MS);
  });
});

describe("query poll rules", () => {
  it("polls fast only while something is running", () => {
    focusWindow(true);
    expect(jobsPollMs([{ status: "completed" }])).toBe(IDLE_POLL_MS);
    expect(jobsPollMs([{ status: "queued" }])).toBe(BUSY_POLL_MS);
    expect(conversationJobsPollMs([{ status: "completed" }], true)).toBe(BUSY_POLL_MS);
    expect(conversationJobsPollMs([{ status: "completed" }], false)).toBe(IDLE_POLL_MS);
    expect(conversationJobsPollMs([{ status: "queued" }], false)).toBe(BUSY_POLL_MS);
    expect(fillLogPollMs("completed")).toBe(IDLE_POLL_MS);
    expect(fillLogPollMs("dispatched")).toBe(BUSY_POLL_MS);
    expect(activityPollMs(false)).toBe(IDLE_POLL_MS);
    expect(activityPollMs(true)).toBe(LIVE_POLL_MS);
  });
});

describe("inventoryPollMs", () => {
  it("polls a little faster only while a row is being sent and nothing live announces it", () => {
    focusWindow(true);
    expect(inventoryPollMs(undefined, shop)).toBe(IDLE_POLL_MS);
    expect(inventoryPollMs([{ status: "draft" }, { status: "active" }], shop)).toBe(IDLE_POLL_MS);
    expect(inventoryPollMs([{ status: "draft" }, { status: "listing" }], shop)).toBe(INVENTORY_BUSY_POLL_MS);
    setLiveUpdates(announcesShop);
    expect(inventoryPollMs([{ status: "listing" }], shop)).toBe(false);
    setLiveUpdates(null);
    focusWindow(false);
    expect(inventoryPollMs([{ status: "listing" }], shop)).toBe(IDLE_POLL_MS);
  });
});
