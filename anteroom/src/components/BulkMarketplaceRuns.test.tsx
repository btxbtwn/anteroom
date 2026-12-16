import { renderToStaticMarkup } from "react-dom/server";
import { expect, it, vi } from "vitest";
import { QueryClient } from "@tanstack/react-query";
import { BulkMarketplaceRuns } from "./BulkMarketplaceRuns";
import { bulkMarketplaceRunsSnapshot, resetBulkMarketplaceRuns, startBulkMarketplaceRun } from "../bulkMarketplaceRuns";
import { reviewedTasks } from "../bulkMarketplace";

it("shows per-marketplace results and says when a relist left a listing down", async () => {
  resetBulkMarketplaceRuns();
  const row = {
    conversation_id: "a", title: "Wool coat", action: "relist" as const, revision_id: "rev-a", marketplaces: ["ebay" as const],
    skipped: [], skip_reason: null, review_token: "a".repeat(64),
  };
  startBulkMarketplaceRun(reviewedTasks([row], new Set()), vi.fn(async () => ({
    conversation_id: "a", action: "relist" as const, marketplaces: ["ebay" as const], ok: false, state: "down",
    error: "Taken down and not relisted on eBay: eBay refused to relist.", errors: { ebay: "eBay refused to relist." }, down: ["ebay" as const],
    results: [{ marketplace: "ebay" as const, ok: false, state: "down",
      error: "Taken down and not relisted on eBay: eBay refused to relist." }],
  })), new QueryClient());
  await vi.waitFor(() => expect(bulkMarketplaceRunsSnapshot()[0]?.running).toBe(false));
  const html = renderToStaticMarkup(<BulkMarketplaceRuns />);
  expect(html).toContain("Relist results");
  expect(html).toContain("0 done · 1 need attention · 0 not started");
  expect(html).toContain("Wool coat");
  expect(html).toContain("Taken down and not relisted on eBay: eBay refused to relist.");
  resetBulkMarketplaceRuns();
});
