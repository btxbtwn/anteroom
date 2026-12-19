import type { QueryKey } from "@tanstack/react-query";

/** How often queries re-read while something is running: a send, a generation, a sign-in. */
export const BUSY_POLL_MS = 2000;
/** Live progress while generation streams or a send fills fields. */
export const LIVE_POLL_MS = 1000;
/** The fallback pass when nothing is running: it only catches background changes. */
export const IDLE_POLL_MS = 10000;
/** The idle pass while live updates announce changes; it only backs them up. */
export const LIVE_IDLE_POLL_MS = 60000;
/** Chrome's pairing; Connect Chrome polls on its own while it waits. */
export const EXTENSION_STATUS_POLL_MS = 5000;

const OPEN_JOB_STATUSES = new Set(["queued", "awaiting_extension", "dispatched"]);

export function isOpenJobStatus(status: string | null | undefined): boolean {
  return OPEN_JOB_STATUSES.has(String(status || ""));
}

export function hasOpenJob(jobs: { status?: string | null }[] | undefined): boolean {
  return Boolean(jobs?.some((job) => isOpenJobStatus(job.status)));
}

/** Which queries the change feed refreshes, while it is subscribed. */
let liveUpdates: ((queryKey: QueryKey) => boolean) | null = null;

/**
 * The hosted workspace sets this while its change feed is subscribed (the
 * feed names the queries each change refreshes) and clears it whenever the
 * feed drops, so the idle pass is back to normal without it.
 */
export function setLiveUpdates(announces: ((queryKey: QueryKey) => boolean) | null): void {
  liveUpdates = announces;
}

/**
 * Polls at `ms` while Studio has focus. Behind another window the desktop
 * webview still counts as visible, so React Query would keep the fast rate;
 * cap it at the idle pass instead, and refetch when the window comes back.
 * Live updates stretch only the idle pass; anything running keeps its rate.
 * A whole-shop read passes its `query`: while the feed announces its changes,
 * it has no idle pass at all, since each change re-reads it at once.
 */
export function pollMs(ms: number): number;
export function pollMs(ms: number, query: { queryKey: QueryKey }): number | false;
export function pollMs(ms: number, query?: { queryKey: QueryKey }): number | false {
  if (liveUpdates && ms >= IDLE_POLL_MS && query && liveUpdates(query.queryKey)) return false;
  const value = liveUpdates && ms >= IDLE_POLL_MS ? Math.max(ms, LIVE_IDLE_POLL_MS) : ms;
  // Server rendering has no window to focus; the client re-evaluates on its first tick.
  const focused = typeof document === "undefined" || document.hasFocus();
  return focused ? value : Math.max(value, IDLE_POLL_MS);
}

/** Every observer of a jobs query polls by the same rule, or each runs its own timer. */
export function jobsPollMs(jobs: { status?: string | null }[] | undefined): number {
  return pollMs(hasOpenJob(jobs) ? BUSY_POLL_MS : IDLE_POLL_MS);
}

/** The open draft's jobs query also stays fast while a chat request is running. */
export function conversationJobsPollMs(
  jobs: { status?: string | null }[] | undefined,
  chatBusy: boolean,
): number {
  return chatBusy ? pollMs(BUSY_POLL_MS) : jobsPollMs(jobs);
}

/** Fill logs only change while the send writing them is open. */
export function fillLogPollMs(jobStatus: string | null | undefined): number {
  return pollMs(isOpenJobStatus(jobStatus) ? BUSY_POLL_MS : IDLE_POLL_MS);
}

/** A listing's background work: generation, field fills, a send's readback. */
export function activityPollMs(busy: boolean): number {
  return pollMs(busy ? LIVE_POLL_MS : IDLE_POLL_MS);
}

/**
 * The inventory list is the heaviest read. A finished send already refreshes
 * it (App watches the queue), and live updates announce every change, so it
 * polls a little faster only while a row shows a send in progress and nothing
 * else will say when that row changes.
 */
export const INVENTORY_BUSY_POLL_MS = 5000;

export function inventoryPollMs(rows: { status?: string | null }[] | undefined, query: { queryKey: QueryKey }): number | false {
  const sending = !liveUpdates && Boolean(rows?.some((row) => row.status === "listing"));
  return pollMs(sending ? INVENTORY_BUSY_POLL_MS : IDLE_POLL_MS, query);
}
