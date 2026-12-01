// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "../../api/client";
import type { Conversation, ConversationSummary } from "../../api/types";
import { toastManager } from "../ui/toast";
import { ListingRow } from "./ListingRow";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

vi.mock("../ListingTemplatesDialog", () => ({ ListingTemplatesDialog: () => null }));
vi.mock("../CopyListingDialog", () => ({ CopyListingDialog: () => null }));
vi.mock("../../api/navigationQueries", () => ({ prefetchListingReads: () => Promise.resolve() }));

async function flush() {
  for (let i = 0; i < 6; i += 1) await Promise.resolve();
  await new Promise((resolve) => setTimeout(resolve, 0));
  await new Promise((resolve) => setTimeout(resolve, 0));
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function makeSummary(overrides: Partial<ConversationSummary> = {}): ConversationSummary {
  return {
    id: "item-1",
    title: "Vintage Jacket",
    status: "draft",
    created_at: "2026-11-01T00:00:00Z",
    updated_at: "2026-11-01T00:00:00Z",
    ...overrides,
  };
}

function makeConversation(overrides: Partial<Conversation> = {}): Conversation {
  return {
    ...makeSummary(),
    notes: null,
    ...overrides,
  };
}

function setInputValue(input: HTMLInputElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
  setter.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
}

function SidebarRowHarness({
  id,
  listFn,
  detailFn,
}: {
  id: string;
  listFn: (signal?: AbortSignal) => Promise<ConversationSummary[]>;
  detailFn?: (signal?: AbortSignal) => Promise<Conversation>;
}) {
  const { data: rows } = useQuery({
    queryKey: ["conversations"],
    queryFn: ({ signal }) => listFn(signal),
    staleTime: Infinity,
  });
  useQuery({
    queryKey: ["conversation", id],
    queryFn: ({ signal }) => (detailFn ? detailFn(signal) : Promise.resolve(makeConversation({ id }))),
    enabled: Boolean(detailFn),
    staleTime: Infinity,
  });
  const listing = rows?.find((row) => row.id === id);
  if (!listing) return null;
  return (
    <ListingRow
      listing={listing}
      selected
      settled={false}
      onSelect={vi.fn()}
      onDelete={vi.fn()}
    />
  );
}

async function renameRow(container: HTMLElement, currentTitle: string, nextTitle: string) {
  const renameButton = container.querySelector(`button[aria-label="Rename ${currentTitle}"]`) as HTMLButtonElement | null;
  expect(renameButton).not.toBeNull();
  await act(async () => {
    renameButton!.click();
  });
  const input = container.querySelector(`input[aria-label="Rename ${currentTitle}"]`) as HTMLInputElement | null;
  expect(input).not.toBeNull();
  await act(async () => {
    setInputValue(input!, nextTitle);
  });
  await act(async () => {
    input!.blur();
    await flush();
  });
}

describe("ListingRow", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("keeps a sold marketplace distinct from an inactive live marketplace", async () => {
    const client = new QueryClient();
    const container = document.createElement("div");
    const root = createRoot(container);
    try {
      await act(() => root.render(
        <QueryClientProvider client={client}>
          <ListingRow
            listing={{
              id: "item-1", title: "Vintage Jacket", status: "sold",
              direct_marketplaces: ["poshmark", "etsy"],
              sold_marketplaces: ["poshmark"],
              inactive_marketplaces: ["poshmark", "etsy"],
            }}
            selected={false}
            settled={false}
            onSelect={vi.fn()}
            onDelete={vi.fn()}
          />
        </QueryClientProvider>,
      ));
      expect(container.querySelector('[aria-label="Listed on Etsy; Sold on Poshmark"]')).not.toBeNull();
      expect(container.querySelector('[title="Etsy · inactive"]')).not.toBeNull();
    } finally {
      await act(() => root.unmount());
      client.clear();
    }
  });

  it("shows the new title immediately while saving and refreshes only that row", async () => {
    const firstRow = makeSummary({
      id: "item-1",
      title: "Vintage Jacket",
      price: 48,
      sku: "SKU-1",
      cover_photo_url: "/img/jacket.jpg",
      direct_marketplaces: ["ebay"],
    });
    const otherRow = makeSummary({ id: "item-2", title: "Wool Coat" });
    const listFn = vi.fn(async () => [firstRow, otherRow]);
    const detailFn = vi.fn(async () => makeConversation({
      ...firstRow,
      title: "Wool Chore Coat",
      updated_at: "2026-11-30T20:00:00Z",
      notes: '{"titlePinned":true}',
    }));
    const pendingUpdate = deferred<Conversation>();
    const updateSpy = vi.spyOn(api.conversations, "update").mockReturnValue(pendingUpdate.promise);

    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    client.setQueryData<ConversationSummary[]>(["conversations"], [firstRow, otherRow]);
    client.setQueryData<Conversation>(["conversation", "item-1"], makeConversation(firstRow));

    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    try {
      await act(async () => root.render(
        <QueryClientProvider client={client}>
          <SidebarRowHarness id="item-1" listFn={listFn} detailFn={detailFn} />
        </QueryClientProvider>,
      ));

      await renameRow(container, "Vintage Jacket", "Wool Chore Coat");

      // Immediately exits rename mode and displays the new title while the server request is still pending.
      expect(container.querySelector("input")).toBeNull();
      expect(container.querySelector("a")?.textContent).toBe("Wool Chore Coat");
      const renameButton = container.querySelector('button[aria-label="Rename Wool Chore Coat"]') as HTMLButtonElement | null;
      expect(renameButton).not.toBeNull();
      expect(renameButton?.disabled).toBe(false);

      // Optimistically patches only the renamed row and the item's cached detail.
      const optimisticRows = client.getQueryData<ConversationSummary[]>(["conversations"]);
      expect(optimisticRows?.[0].title).toBe("Wool Chore Coat");
      expect(optimisticRows?.[1]).toBe(otherRow);
      expect(client.getQueryData<Conversation>(["conversation", "item-1"])?.title).toBe("Wool Chore Coat");
      expect(updateSpy).toHaveBeenCalledWith("item-1", { title: "Wool Chore Coat" });

      // Server answers with a partial hosted-style Conversation (omitting cover_photo_url/price/sku/direct_marketplaces).
      await act(async () => {
        pendingUpdate.resolve({
          id: "item-1",
          title: "Wool Chore Coat",
          status: "draft",
          created_at: firstRow.created_at,
          updated_at: "2026-11-30T20:00:00Z",
          notes: '{"titlePinned":true}',
        });
        await flush();
      });

      // Whole inventory list was never refetched; only the single conversation detail was refreshed.
      expect(listFn).not.toHaveBeenCalled();
      expect(detailFn).toHaveBeenCalledTimes(1);

      const settledRows = client.getQueryData<ConversationSummary[]>(["conversations"]);
      expect(settledRows?.[0]).toEqual({
        ...firstRow,
        title: "Wool Chore Coat",
        updated_at: "2026-11-30T20:00:00Z",
      });
      expect(settledRows?.[1]).toBe(otherRow);
    } finally {
      await act(() => root.unmount());
      client.clear();
      container.remove();
    }
  });

  it("rolls back the title and shows an error toast when renaming fails", async () => {
    const firstRow = makeSummary({ id: "item-1", title: "Vintage Jacket" });
    const listFn = vi.fn(async () => [firstRow]);
    const pendingUpdate = deferred<Conversation>();
    vi.spyOn(api.conversations, "update").mockReturnValue(pendingUpdate.promise);
    const toastSpy = vi.spyOn(toastManager, "add").mockReturnValue("toast-1");

    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    client.setQueryData<ConversationSummary[]>(["conversations"], [firstRow]);
    client.setQueryData<Conversation>(["conversation", "item-1"], makeConversation(firstRow));

    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    try {
      await act(async () => root.render(
        <QueryClientProvider client={client}>
          <SidebarRowHarness id="item-1" listFn={listFn} />
        </QueryClientProvider>,
      ));

      await renameRow(container, "Vintage Jacket", "Wool Chore Coat");

      expect(container.querySelector("input")).toBeNull();
      expect(container.querySelector("a")?.textContent).toBe("Wool Chore Coat");

      await act(async () => {
        pendingUpdate.reject(new Error("Server unreachable"));
        await flush();
      });

      expect(toastSpy).toHaveBeenCalledWith(expect.objectContaining({
        type: "error",
        title: "Could not rename the listing",
        description: "Server unreachable",
      }));
      expect(container.querySelector("a")?.textContent).toBe("Vintage Jacket");
      expect(client.getQueryData<ConversationSummary[]>(["conversations"])?.[0].title).toBe("Vintage Jacket");
      expect(client.getQueryData<Conversation>(["conversation", "item-1"])?.title).toBe("Vintage Jacket");
      expect(listFn).not.toHaveBeenCalled();
    } finally {
      await act(() => root.unmount());
      client.clear();
      container.remove();
    }
  });

  it("serializes rapid renames and rolls back to the last server-confirmed title if the latest fails", async () => {
    const firstRow = makeSummary({ id: "item-1", title: "Vintage Jacket" });
    const listFn = vi.fn(async () => [firstRow]);
    const firstWrite = deferred<Conversation>();
    const secondWrite = deferred<Conversation>();
    const updateSpy = vi.spyOn(api.conversations, "update")
      .mockReturnValueOnce(firstWrite.promise)
      .mockReturnValueOnce(secondWrite.promise);
    const toastSpy = vi.spyOn(toastManager, "add").mockReturnValue("toast-1");

    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    client.setQueryData<ConversationSummary[]>(["conversations"], [firstRow]);
    client.setQueryData<Conversation>(["conversation", "item-1"], makeConversation(firstRow));

    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    try {
      await act(async () => root.render(
        <QueryClientProvider client={client}>
          <SidebarRowHarness id="item-1" listFn={listFn} />
        </QueryClientProvider>,
      ));

      await renameRow(container, "Vintage Jacket", "Wool Coat");
      expect(container.querySelector("a")?.textContent).toBe("Wool Coat");
      expect(updateSpy).toHaveBeenCalledTimes(1);

      // Seller immediately renames again while the first PATCH is still in flight.
      await renameRow(container, "Wool Coat", "Wool Chore Coat");
      expect(container.querySelector("a")?.textContent).toBe("Wool Chore Coat");
      // Second request waits for the first so the server receives them in order.
      expect(updateSpy).toHaveBeenCalledTimes(1);

      // First rename succeeds; it must not overwrite the newer optimistic title.
      await act(async () => {
        firstWrite.resolve(makeConversation({ id: "item-1", title: "Wool Coat", updated_at: "2026-11-30T20:00:00Z" }));
        await flush();
      });
      expect(container.querySelector("a")?.textContent).toBe("Wool Chore Coat");
      expect(updateSpy).toHaveBeenCalledTimes(2);
      expect(updateSpy).toHaveBeenLastCalledWith("item-1", { title: "Wool Chore Coat" });

      // Second rename fails; rolls back to "Wool Coat" (last confirmed on server), not "Vintage Jacket".
      await act(async () => {
        secondWrite.reject(new Error("Request timed out"));
        await flush();
      });
      expect(container.querySelector("a")?.textContent).toBe("Wool Coat");
      expect(client.getQueryData<ConversationSummary[]>(["conversations"])?.[0].title).toBe("Wool Coat");
      expect(client.getQueryData<Conversation>(["conversation", "item-1"])?.title).toBe("Wool Coat");
      expect(toastSpy).toHaveBeenCalledTimes(1);
      expect(listFn).not.toHaveBeenCalled();
    } finally {
      await act(() => root.unmount());
      client.clear();
      container.remove();
    }
  });

  it("ignores a superseded rename error when a newer rename succeeds", async () => {
    const firstRow = makeSummary({ id: "item-1", title: "Vintage Jacket" });
    const listFn = vi.fn(async () => [firstRow]);
    const firstWrite = deferred<Conversation>();
    const secondWrite = deferred<Conversation>();
    vi.spyOn(api.conversations, "update")
      .mockReturnValueOnce(firstWrite.promise)
      .mockReturnValueOnce(secondWrite.promise);
    const toastSpy = vi.spyOn(toastManager, "add").mockReturnValue("toast-1");

    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    client.setQueryData<ConversationSummary[]>(["conversations"], [firstRow]);

    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    try {
      await act(async () => root.render(
        <QueryClientProvider client={client}>
          <SidebarRowHarness id="item-1" listFn={listFn} />
        </QueryClientProvider>,
      ));

      await renameRow(container, "Vintage Jacket", "Wool Coat");
      await renameRow(container, "Wool Coat", "Wool Chore Coat");

      await act(async () => {
        firstWrite.reject(new Error("Temporary blip"));
        await flush();
      });
      expect(toastSpy).not.toHaveBeenCalled();
      expect(container.querySelector("a")?.textContent).toBe("Wool Chore Coat");

      await act(async () => {
        secondWrite.resolve(makeConversation({ id: "item-1", title: "Wool Chore Coat" }));
        await flush();
      });
      expect(toastSpy).not.toHaveBeenCalled();
      expect(container.querySelector("a")?.textContent).toBe("Wool Chore Coat");
      expect(listFn).not.toHaveBeenCalled();
    } finally {
      await act(() => root.unmount());
      client.clear();
      container.remove();
    }
  });

  it("cancels an in-flight conversations read so stale data does not overwrite the rename, then re-reads the list", async () => {
    const firstRow = makeSummary({ id: "item-1", title: "Vintage Jacket" });
    const staleListRead = deferred<ConversationSummary[]>();
    let aborted = false;
    const otherRow = makeSummary({ id: "item-2", title: "Wool Coat" });
    const listFn = vi.fn((signal?: AbortSignal) => {
      if (listFn.mock.calls.length > 1) {
        // The re-read after the rename settles carries the change the cancelled read was fetching.
        return Promise.resolve([{ ...firstRow, title: "Wool Chore Coat" }, otherRow]);
      }
      signal?.addEventListener("abort", () => {
        aborted = true;
        staleListRead.reject(new DOMException("Aborted", "AbortError"));
      });
      return staleListRead.promise;
    });
    const pendingUpdate = deferred<Conversation>();
    vi.spyOn(api.conversations, "update").mockReturnValue(pendingUpdate.promise);

    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    client.setQueryData<ConversationSummary[]>(["conversations"], [firstRow]);

    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    try {
      await act(async () => root.render(
        <QueryClientProvider client={client}>
          <SidebarRowHarness id="item-1" listFn={listFn} />
        </QueryClientProvider>,
      ));

      // Kick off an in-flight background refetch of ["conversations"].
      const refetchPromise = client.refetchQueries({ queryKey: ["conversations"], exact: true });
      expect(listFn).toHaveBeenCalledTimes(1);

      await renameRow(container, "Vintage Jacket", "Wool Chore Coat");
      await act(async () => {
        await refetchPromise;
        await flush();
      });

      expect(aborted).toBe(true);
      expect(container.querySelector("a")?.textContent).toBe("Wool Chore Coat");
      expect(client.getQueryData<ConversationSummary[]>(["conversations"])?.[0].title).toBe("Wool Chore Coat");

      await act(async () => {
        pendingUpdate.resolve(makeConversation({ id: "item-1", title: "Wool Chore Coat" }));
        await flush();
      });
      // The cancelled list read is fetched again once the rename settles, so the change it carried is not dropped.
      expect(listFn).toHaveBeenCalledTimes(2);
      const rows = client.getQueryData<ConversationSummary[]>(["conversations"]);
      expect(rows?.map((row) => row.id)).toEqual(["item-1", "item-2"]);
      expect(rows?.[0].title).toBe("Wool Chore Coat");
    } finally {
      await act(() => root.unmount());
      client.clear();
      container.remove();
    }
  });
});
