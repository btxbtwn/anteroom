export const BULK_APPROVE_LIMIT = 50;
export const BULK_DISMISS_LIMIT = 100;

/** Split a large reviewed set into server-sized requests without dropping or duplicating items. */
export function chunkApprovals<T>(items: T[], size: number): T[][] {
  if (!Number.isInteger(size) || size < 1) throw new Error("Chunk size must be a positive integer.");
  const chunks: T[][] = [];
  for (let start = 0; start < items.length; start += size) {
    chunks.push(items.slice(start, start + size));
  }
  return chunks;
}
