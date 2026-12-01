/** Renaming an item in the sidebar: updates the row immediately and rolls back on failure. */
import { useMutation, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { refreshInventory } from "../../api/inventoryRefresh";
import type { Conversation, ConversationSummary } from "../../api/types";
import { toastManager } from "../ui/toast";

type RenameChange = { id: string; title: string };

type RenameEntry = {
  tail: Promise<unknown>;
  pending: number;
  seq: number;
  hasListTitle: boolean;
  confirmedListTitle: string | null;
  hasConvTitle: boolean;
  confirmedConvTitle: string | null;
  /** A rename for this item cancelled a running inventory list read that has not been re-read yet. */
  listReadCancelled: boolean;
};

type RenameRollback = {
  hasListTitle: boolean;
  listTitle: string | null;
  hasConvTitle: boolean;
  convTitle: string | null;
};

type RenameResult =
  | { latest: false }
  | { latest: true; updated: Conversation | undefined };

class RenameRollbackError extends Error {
  readonly rollback: RenameRollback;

  constructor(causeError: unknown, rollback: RenameRollback) {
    super(causeError instanceof Error ? causeError.message : String(causeError));
    this.rollback = rollback;
  }
}

const queues = new WeakMap<QueryClient, Map<string, RenameEntry>>();
const changeSeqs = new WeakMap<RenameChange, number>();
/** Latest renames that must re-read the inventory list because a rename cancelled a list read. */
const relistAfter = new WeakSet<RenameChange>();

function clientQueues(client: QueryClient): Map<string, RenameEntry> {
  let map = queues.get(client);
  if (!map) {
    map = new Map();
    queues.set(client, map);
  }
  return map;
}

/** The row with its title changed, leaving every other row untouched. */
function withTitle<T extends { id: string; title?: string | null }>(
  rows: T[] | undefined,
  id: string,
  title: string | null,
): T[] | undefined {
  return rows?.map((row) => (row.id === id ? { ...row, title } : row));
}

function applyOptimisticTitle(client: QueryClient, id: string, title: string | null) {
  client.setQueryData<ConversationSummary[]>(["conversations"], (rows) => withTitle(rows, id, title));
  client.setQueryData<Conversation>(["conversation", id], (row) => (row ? { ...row, title } : row));
}

function applyConfirmedRename(
  client: QueryClient,
  id: string,
  fallbackTitle: string,
  updated: Conversation | undefined,
) {
  const title = updated?.title ?? fallbackTitle;
  const updatedAt = updated?.updated_at;
  // Patch only the fields renaming touches so hosted PATCH responses (which omit
  // list extras such as cover_photo_url, price, sku, and direct_marketplaces) do
  // not wipe those fields from the cached inventory row.
  client.setQueryData<ConversationSummary[]>(["conversations"], (rows) =>
    rows?.map((row) =>
      row.id === id
        ? { ...row, title, ...(updatedAt ? { updated_at: updatedAt } : {}) }
        : row,
    ),
  );
  client.setQueryData<Conversation>(["conversation", id], (row) =>
    row
      ? {
          ...row,
          title,
          ...(updatedAt ? { updated_at: updatedAt } : {}),
          ...(updated?.notes !== undefined ? { notes: updated.notes } : {}),
        }
      : row,
  );
}

function rollbackRename(client: QueryClient, id: string, rollback: RenameRollback) {
  if (rollback.hasListTitle) {
    client.setQueryData<ConversationSummary[]>(["conversations"], (rows) => withTitle(rows, id, rollback.listTitle));
  }
  if (rollback.hasConvTitle) {
    client.setQueryData<Conversation>(["conversation", id], (row) => (row ? { ...row, title: rollback.convTitle } : row));
  }
}

function isQueryActiveFetch(client: QueryClient, queryKey: readonly unknown[]): boolean {
  const status = client.getQueryState(queryKey)?.fetchStatus;
  return Boolean(status && status !== "idle");
}

/**
 * Renames one listing optimistically. The new title appears in the sidebar row
 * and cached conversation detail at once, rapid renames for the same item are
 * serialized in order, only the renamed item's detail query is refreshed, and a
 * failed latest rename rolls back to the last server-confirmed title with a toast.
 */
export function useRenameListing() {
  const client = useQueryClient();

  return useMutation<RenameResult, Error, RenameChange>({
    onMutate: async (change: RenameChange) => {
      const map = clientQueues(client);
      let entry = map.get(change.id);
      if (!entry) {
        const listRow = client.getQueryData<ConversationSummary[]>(["conversations"])?.find((row) => row.id === change.id);
        const convRow = client.getQueryData<Conversation>(["conversation", change.id]);
        entry = {
          tail: Promise.resolve(),
          pending: 0,
          seq: 0,
          hasListTitle: Boolean(listRow),
          confirmedListTitle: listRow?.title ?? null,
          hasConvTitle: Boolean(convRow),
          confirmedConvTitle: convRow?.title ?? null,
          listReadCancelled: false,
        };
        map.set(change.id, entry);
      }
      entry.pending += 1;
      const seq = ++entry.seq;
      changeSeqs.set(change, seq);

      // Cancel in-flight reads only when actually fetching so an idle rename
      // patches the cache synchronously with zero flash of the old title.
      const listFetching = isQueryActiveFetch(client, ["conversations"]);
      const convFetching = isQueryActiveFetch(client, ["conversation", change.id]);
      if (listFetching || convFetching) {
        await Promise.all([
          listFetching ? client.cancelQueries({ queryKey: ["conversations"], exact: true }) : Promise.resolve(),
          convFetching ? client.cancelQueries({ queryKey: ["conversation", change.id], exact: true }) : Promise.resolve(),
        ]);
        // The cancelled list read may have carried another change; re-read it once the latest rename settles.
        if (listFetching) entry.listReadCancelled = true;
      }

      if (entry.seq === seq) {
        applyOptimisticTitle(client, change.id, change.title);
      }
    },
    mutationFn: async (change: RenameChange): Promise<RenameResult> => {
      const map = clientQueues(client);
      const entry = map.get(change.id);
      const seq = changeSeqs.get(change);
      if (!entry || seq === undefined) {
        const updated = await api.conversations.update(change.id, { title: change.title });
        return { latest: true, updated };
      }

      type WriteOutcome = { skipped: true } | { skipped: false; updated: Conversation };
      const sent = entry.tail.catch(() => undefined).then(async (): Promise<WriteOutcome> => {
        if (seq < entry.seq) return { skipped: true };
        return {
          skipped: false,
          updated: await api.conversations.update(change.id, { title: change.title }),
        };
      });
      entry.tail = sent;

      let failure: { error: unknown } | undefined;
      let updated: Conversation | undefined;
      let skipped = false;
      try {
        const outcome = await sent;
        if (outcome.skipped) {
          skipped = true;
        } else {
          updated = outcome.updated;
          const confirmedTitle = updated?.title ?? change.title;
          entry.confirmedListTitle = confirmedTitle;
          entry.hasListTitle = true;
          entry.confirmedConvTitle = confirmedTitle;
          entry.hasConvTitle = true;
        }
      } catch (error) {
        failure = { error };
      }

      entry.pending -= 1;
      const isLatest = entry.seq === seq;
      if (isLatest && entry.listReadCancelled) {
        entry.listReadCancelled = false;
        relistAfter.add(change);
      }
      const rollback: RenameRollback = {
        hasListTitle: entry.hasListTitle,
        listTitle: entry.confirmedListTitle,
        hasConvTitle: entry.hasConvTitle,
        convTitle: entry.confirmedConvTitle,
      };
      if (entry.pending === 0 && map.get(change.id) === entry) {
        map.delete(change.id);
      }

      if (!isLatest || skipped) return { latest: false };
      if (failure) throw new RenameRollbackError(failure.error, rollback);
      return { latest: true, updated };
    },
    onSuccess: (result, change) => {
      if (!result.latest) return;
      applyConfirmedRename(client, change.id, change.title, result.updated);
    },
    onError: (error, change) => {
      if (error instanceof RenameRollbackError) {
        rollbackRename(client, change.id, error.rollback);
      }
      toastManager.add({
        type: "error",
        title: "Could not rename the listing",
        description: error.message || "Check your connection and try again.",
      });
    },
    onSettled: (result, _error, change) => {
      // A newer rename for this item is still on its way; its own refresh follows it.
      if (result?.latest === false) return;
      // Refresh only this item's detail query (and recover if cancelQueries aborted its first read).
      void client.invalidateQueries({ queryKey: ["conversation", change.id], exact: true });
      // Restart an inventory list read a rename cancelled, so the change it carried is not dropped.
      if (relistAfter.delete(change)) refreshInventory(client);
    },
  });
}
