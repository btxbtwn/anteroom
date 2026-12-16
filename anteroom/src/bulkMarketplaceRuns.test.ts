import { describe, expect, it, vi } from "vitest";
import { QueryClient } from "@tanstack/react-query";
import { bulkMarketplaceRunsSnapshot, dismissBulkMarketplaceRun, resetBulkMarketplaceRuns, startBulkMarketplaceRun, stopBulkMarketplaceRun, subscribeBulkMarketplaceRuns } from "./bulkMarketplaceRuns";
import { reviewedTasks } from "./bulkMarketplace";
import type { BulkMarketplaceResult, BulkMarketplaceRow } from "./api/bulkMarketplace";

const row = (id: string, action: BulkMarketplaceRow["action"] = "list"): BulkMarketplaceRow => ({
  conversation_id: id, title: `Item ${id}`, action, revision_id: `rev-${id}`, marketplaces: ["ebay"],
  skipped: [], skip_reason: null, review_token: "a".repeat(64),
});
const reply = (id: string): BulkMarketplaceResult => ({
  conversation_id: id, action: "list", marketplaces: ["ebay"], ok: true, state: "published", error: null, errors: {}, down: [],
  results: [{ marketplace: "ebay", ok: true, state: "published", error: null }],
});

describe("background marketplace runs", () => {
  it("keeps running after the dialog closes and records per-item outcomes", async () => {
    resetBulkMarketplaceRuns();
    const client = new QueryClient();
    const seen: number[] = [];
    const unsubscribe = subscribeBulkMarketplaceRuns(() => seen.push(bulkMarketplaceRunsSnapshot().length));
    const id = startBulkMarketplaceRun(reviewedTasks([row("a")], new Set()),
      vi.fn(async () => reply("a")), client);
    await vi.waitFor(() => expect(bulkMarketplaceRunsSnapshot()[0]?.running).toBe(false));
    const run = bulkMarketplaceRunsSnapshot()[0];
    expect(run.tasks[0]).toMatchObject({ state: "done", outcomes: [{ marketplace: "ebay", ok: true }] });
    expect(seen.length).toBeGreaterThan(1);
    dismissBulkMarketplaceRun(id);
    expect(bulkMarketplaceRunsSnapshot()).toEqual([]);
    unsubscribe();
  });

  it("stops before the next item and leaves it pending", async () => {
    resetBulkMarketplaceRuns();
    const client = new QueryClient();
    let release!: () => void;
    const held = new Promise<void>((resolve) => { release = resolve; });
    const perform = vi.fn(async (body: { conversation_id: string }) => {
      if (body.conversation_id === "a") await held;
      return reply(body.conversation_id);
    });
    const id = startBulkMarketplaceRun(reviewedTasks([row("a", "delist"), row("b", "delist")], new Set()), perform, client);
    stopBulkMarketplaceRun(id);
    release();
    await vi.waitFor(() => expect(bulkMarketplaceRunsSnapshot()[0]?.running).toBe(false));
    const run = bulkMarketplaceRunsSnapshot()[0];
    expect(run.tasks.map((task) => task.state)).toEqual(["done", "pending"]);
    expect(run.stopRequested).toBe(true);
    expect(perform).toHaveBeenCalledTimes(1);
  });
});
