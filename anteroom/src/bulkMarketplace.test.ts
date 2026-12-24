import { describe, expect, it, vi } from "vitest";
import type { BulkMarketplaceResult, BulkMarketplaceRow } from "./api/bulkMarketplace";
import { BULK_MARKETPLACE_LIMIT, ITEMS_AT_ONCE, liveUpdateHandoff, marketplaceOutcomes, prepareMarketplaceText, reviewedTasks, runMarketplaceTasks } from "./bulkMarketplace";

const row = (id: string, patch: Partial<BulkMarketplaceRow> = {}): BulkMarketplaceRow => ({
  conversation_id: id, title: `Item ${id}`, action: "relist", revision_id: `rev-${id}`, marketplaces: ["ebay"],
  skipped: [], skip_reason: null, review_token: "a".repeat(64), ...patch,
});
const reply = (id: string, ok: boolean, errors = {}): BulkMarketplaceResult => ({
  conversation_id: id, action: "relist", marketplaces: ["ebay"], ok, state: null, error: ok ? null : "failed", errors, down: [],
});

describe("bulk marketplace review", () => {
  it("sends only checked, actionable rows with the exact reviewed request", () => {
    const tasks = reviewedTasks([row("a"), row("b", { skip_reason: "Sold" }), row("c", { review_token: null }), row("d")], new Set(["d"]));
    expect(tasks).toEqual([{ id: "a", title: "Item a", state: "pending", request: {
      conversation_id: "a", action: "relist", marketplaces: ["ebay"], revision_id: "rev-a", review_token: "a".repeat(64), confirm: true,
    } }]);
  });

  it("runs delists one item at a time, never retries, and stops when asked", async () => {
    const order: string[] = [];
    const perform = vi.fn(async (body: { conversation_id: string }) => {
      order.push(body.conversation_id);
      return reply(body.conversation_id, body.conversation_id !== "a", { ebay: "eBay refused" });
    });
    let stop = false;
    const rows = [row("a", { action: "delist" }), row("b", { action: "delist" }), row("c", { action: "delist" })];
    const result = await runMarketplaceTasks(reviewedTasks(rows, new Set()), perform, () => stop,
      (_tasks, active) => { if (active.has("b")) stop = true; });
    expect(order).toEqual(["a", "b"]);
    expect(result.map((task) => task.state)).toEqual(["failed", "done", "pending"]);
    expect(result[0].error).toBe("eBay: eBay refused");
  });

  it("lists a few items at once", async () => {
    let running = 0;
    let most = 0;
    const perform = vi.fn(async (body: { conversation_id: string }) => {
      most = Math.max(most, ++running);
      await new Promise((resolve) => setTimeout(resolve, 1));
      running -= 1;
      return reply(body.conversation_id, true);
    });
    const rows = ["a", "b", "c", "d", "e"].map((id) => row(id, { action: "list" }));
    const result = await runMarketplaceTasks(reviewedTasks(rows, new Set()), perform, () => false, () => {});
    expect(most).toBe(ITEMS_AT_ONCE);
    expect(perform).toHaveBeenCalledTimes(5);
    expect(result.every((task) => task.state === "done")).toBe(true);
  });

  it("reports a lost reply as unconfirmed and an Anteroom refusal as failed", async () => {
    const perform = vi.fn()
      .mockRejectedValueOnce(new TypeError("Failed to fetch"))
      .mockRejectedValueOnce(new Error("The item changed since the review. Review again."));
    const result = await runMarketplaceTasks(reviewedTasks([row("a"), row("b")], new Set()), perform, () => false, () => {});
    expect(result.map((task) => task.state)).toEqual(["unconfirmed", "failed"]);
    expect(perform).toHaveBeenCalledTimes(2);
  });
});

describe("bulk crosslist text modes", () => {
  it("keeps text without calling the AI", async () => {
    const prepare = vi.fn();
    const results = await prepareMarketplaceText(["a", "b"], ["ebay"], "keep", prepare);
    expect(prepare).not.toHaveBeenCalled();
    expect(results.every((result) => result.ok && result.changed === 0)).toBe(true);
  });

  it("prepares every item, a few at a time, and reports failures without stopping", async () => {
    let running = 0;
    let most = 0;
    const prepare = vi.fn(async (id: string, body: { mode: string }) => {
      running += 1;
      most = Math.max(most, running);
      await new Promise((resolve) => setTimeout(resolve, 5));
      running -= 1;
      if (id === "c") throw new Error("MiMo stopped responding");
      expect(body.mode).toBe("shorten");
      return { conversation_id: id, revision_id: `r-${id}`, changes: [{ marketplace: "ebay", field: "title", old: "x", new: "y" }], skipped: [] };
    });
    const seen: number[] = [];
    const results = await prepareMarketplaceText(["a", "b", "c", "d", "e"], ["ebay"], "shorten", prepare, (done) => seen.push(done));
    expect(most).toBeLessThanOrEqual(ITEMS_AT_ONCE);
    expect(results.map((result) => result.id)).toEqual(["a", "b", "c", "d", "e"]);
    expect(results.find((result) => result.id === "c")).toMatchObject({ ok: false, error: "MiMo stopped responding" });
    expect(results.filter((result) => result.ok && result.changed === 1)).toHaveLength(4);
    expect(seen[seen.length - 1]).toBe(5);
  });
});

describe("bulk marketplace per-marketplace outcomes", () => {
  it("says when a relist took a listing down and could not put it back up", async () => {
    const result: BulkMarketplaceResult = {
      conversation_id: "a", action: "relist", marketplaces: ["ebay", "poshmark"], ok: false, state: "down",
      error: "down", errors: { ebay: "eBay refused to relist." }, down: ["ebay"],
    };
    const outcomes = marketplaceOutcomes(result, ["ebay", "poshmark"]);
    expect(outcomes).toEqual([
      { marketplace: "ebay", ok: false, state: "down", error: "Taken down and not relisted on eBay: eBay refused to relist." },
      { marketplace: "poshmark", ok: true, state: "done", error: null },
    ]);
    const perform = vi.fn(async () => result);
    const tasks = await runMarketplaceTasks(reviewedTasks([row("a", { action: "relist", marketplaces: ["ebay", "poshmark"] })], new Set()),
      perform, () => false, () => {});
    expect(tasks[0].state).toBe("failed");
    expect(tasks[0].error).toContain("Taken down and not relisted on eBay");
    expect(tasks[0].outcomes?.[0]).toMatchObject({ marketplace: "ebay", state: "down" });
  });
  it("uses explicit per-marketplace results from the server", () => {
    const outcomes = marketplaceOutcomes({
      conversation_id: "a", action: "update", marketplaces: ["ebay", "poshmark"], ok: false, state: null,
      error: "failed", errors: {}, down: [],
      results: [
        { marketplace: "ebay", ok: true, state: "published", error: null },
        { marketplace: "poshmark", ok: false, state: "failed", error: "Poshmark refused" },
      ],
    }, ["ebay", "poshmark"]);
    expect(outcomes.map((outcome) => [outcome.marketplace, outcome.ok, outcome.error])).toEqual([
      ["ebay", true, null], ["poshmark", false, "Poshmark refused"],
    ]);
  });
  it("keeps the successful marketplace ok when fallback inference sees a partial list failure", () => {
    const outcomes = marketplaceOutcomes({
      conversation_id: "a", action: "list", marketplaces: ["ebay", "poshmark"], ok: false, state: null,
      error: "poshmark: Poshmark refused", errors: { poshmark: "Poshmark refused" }, down: [],
      detail: [{ marketplace: "ebay", ok: true, detail: { state: "published" } }],
    }, ["ebay", "poshmark"]);
    expect(outcomes).toEqual([
      { marketplace: "ebay", ok: true, state: "done", error: null },
      { marketplace: "poshmark", ok: false, state: "failed", error: "Poshmark refused" },
    ]);
  });
  it("reads delist detail states and fails only the unconfirmed marketplace", () => {
    const outcomes = marketplaceOutcomes({
      conversation_id: "a", action: "delist", marketplaces: ["ebay", "poshmark"], ok: false, state: null,
      error: "poshmark: refused", errors: { poshmark: "refused" }, down: [],
      detail: { ebay: { state: "deleted" }, poshmark: { state: "failed", error: "refused" } },
    }, ["ebay", "poshmark"]);
    expect(outcomes.map((outcome) => [outcome.marketplace, outcome.ok])).toEqual([["ebay", true], ["poshmark", false]]);
  });
  it("marks every marketplace failed when a generic error confirms none", () => {
    const outcomes = marketplaceOutcomes({
      conversation_id: "a", action: "list", marketplaces: ["ebay", "poshmark"], ok: false, state: null,
      error: "This item is already sold and cannot be published.", errors: {}, down: [], detail: [],
    }, ["ebay", "poshmark"]);
    expect(outcomes.every((outcome) => !outcome.ok && outcome.error === "This item is already sold and cannot be published.")).toBe(true);
  });
});

describe("liveUpdateHandoff", () => {
  it("keeps only deduplicated items live on an actionable marketplace and excludes drafts, delisted, and sold items", () => {
    const byId = new Map([
      ["live-ebay", { direct_marketplaces: ["ebay"] }],
      ["draft", { direct_marketplaces: [] }],
      ["delisted", { vendoo_marketplaces: ["ebay"], removed_marketplaces: ["ebay"] }],
      ["sold", { direct_marketplaces: ["poshmark"], sold_marketplaces: ["poshmark"] }],
      ["disconnected", { direct_marketplaces: ["depop"] }],
      ["live-posh", { vendoo_marketplaces: ["poshmark"] }],
    ]);
    const handoff = liveUpdateHandoff(
      ["live-ebay", "draft", "delisted", "sold", "disconnected", "live-posh", "live-ebay", "missing"],
      byId,
      new Set(["ebay", "poshmark"]),
    );
    expect(handoff).toEqual({ ids: ["live-ebay", "live-posh"], totalLive: 2, truncated: false });
  });

  it("caps handed-off live items at BULK_MARKETPLACE_LIMIT and flags truncation", () => {
    const count = BULK_MARKETPLACE_LIMIT + 15;
    const ids = Array.from({ length: count }, (_, idx) => `item-${idx}`);
    const byId = new Map(ids.map((id) => [id, { direct_marketplaces: ["ebay"] }]));
    const handoff = liveUpdateHandoff(ids, byId, new Set(["ebay"]));
    expect(handoff.ids).toHaveLength(BULK_MARKETPLACE_LIMIT);
    expect(handoff.totalLive).toBe(count);
    expect(handoff.truncated).toBe(true);
  });

  it("returns empty when no actionable marketplaces exist", () => {
    const byId = new Map([["a", { direct_marketplaces: ["ebay"] }]]);
    expect(liveUpdateHandoff(["a"], byId, new Set())).toEqual({ ids: [], totalLive: 0, truncated: false });
  });
});
