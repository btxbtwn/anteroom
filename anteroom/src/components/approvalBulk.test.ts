import { describe, expect, it } from "vitest";
import { BULK_APPROVE_LIMIT, BULK_DISMISS_LIMIT, chunkApprovals } from "./approvalBulk";

describe("chunkApprovals", () => {
  it("keeps large reviewed sets within the bulk approve and dismiss request caps", () => {
    const rows = Array.from({ length: 120 }, (_, index) => index);
    const approveChunks = chunkApprovals(rows, BULK_APPROVE_LIMIT);
    const dismissChunks = chunkApprovals(rows, BULK_DISMISS_LIMIT);
    expect(approveChunks.map((chunk) => chunk.length)).toEqual([50, 50, 20]);
    expect(dismissChunks.map((chunk) => chunk.length)).toEqual([100, 20]);
    expect(approveChunks.flat()).toEqual(rows);
    expect(dismissChunks.flat()).toEqual(rows);
    expect(chunkApprovals([], BULK_APPROVE_LIMIT)).toEqual([]);
  });
});
