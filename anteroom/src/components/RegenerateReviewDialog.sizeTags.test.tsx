// @vitest-environment happy-dom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";
import { desktopRuntime, WorkspaceRuntimeProvider } from "../app/runtime";
import { api } from "../api/client";
import type { Conversation, ListingPhoto, SizeTagReadResult } from "../api/types";
import { RegenerateReviewDialog, type RegenerateReviewListing } from "./RegenerateReviewDialog";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const listings: RegenerateReviewListing[] = [
  { id: "c-shorts", title: "Shorts" },
  { id: "c-jeans", title: "Jeans" },
  { id: "c-tee", title: "Tee" },
];

const tagReads: Record<string, SizeTagReadResult> = {
  "c-shorts": { photos_read: 2, status: "accepted", size: "0", sizes: ["0"] },
  "c-jeans": { photos_read: 2, status: "accepted", size: "32 x 30", sizes: ["32 x 30"] },
  "c-tee": { photos_read: 2, status: "not_found", size: null, sizes: [] },
};

function makePhotos(convId: string, count = 1): ListingPhoto[] {
  return Array.from({ length: count }, (_, i) => ({
    id: `${convId}-p${i + 1}`,
    conversation_id: convId,
    original_filename: `${i + 1}.jpg`,
    mime_type: "image/jpeg",
    size_bytes: 100,
    display_order: i,
    width: 100,
    height: 100,
    created_at: "2026-11-20T00:00:00Z",
    url: `/api/conversations/${convId}/photos/${convId}-p${i + 1}/bytes?v=abc`,
  }));
}

afterEach(() => {
  vi.restoreAllMocks();
  document.body.innerHTML = "";
});

function setInput(input: HTMLInputElement, value: string) {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
}

async function settle(check: () => void) {
  await vi.waitFor(async () => {
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    check();
  });
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<T>((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
}

async function openDialog({
  failDetails = false,
  notesById = {},
  photoCount = 1,
  onRewrite = vi.fn(),
}: {
  failDetails?: boolean;
  notesById?: Record<string, string | null>;
  photoCount?: number;
  onRewrite?: () => void;
} = {}) {
  vi.spyOn(api.conversations, "regenerateDetails").mockImplementation(async (id) => ({
    notes: notesById[id] ?? null,
  }));
  if (failDetails) vi.mocked(api.conversations.regenerateDetails).mockRejectedValueOnce(new Error("offline"));
  vi.spyOn(api.conversations, "photos").mockImplementation(async (id) => makePhotos(id, photoCount));
  vi.spyOn(api.conversations, "get").mockImplementation(async (id) => ({
    id,
    title: listings.find((item) => item.id === id)?.title ?? "Listing",
    status: "draft",
    created_at: "2026-11-20T00:00:00Z",
    updated_at: "2026-11-20T00:00:00Z",
    notes: notesById[id] ?? null,
  } as Conversation));
  const update = vi.spyOn(api.conversations, "update").mockResolvedValue({} as Conversation);

  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  await act(async () => root.render(
    <WorkspaceRuntimeProvider value={desktopRuntime}>
      <QueryClientProvider client={client}>
        <RegenerateReviewDialog listings={listings} onClose={vi.fn()} onRewrite={onRewrite} />
      </QueryClientProvider>
    </WorkspaceRuntimeProvider>,
  ));
  const size = (title: string) => document.querySelector<HTMLInputElement>(`[aria-label="Size for ${title}"]`)!;
  const button = (name: string) => [...document.querySelectorAll<HTMLButtonElement>("button")].find((b) => b.textContent === name)!;
  if (!failDetails) await settle(() => expect(size("Shorts")).toBeTruthy());
  return { root, size, button, update, onRewrite };
}

it("blocks rewriting when one listing's saved details could not be read", async () => {
  const { root, button, size } = await openDialog({ failDetails: true });
  try {
    expect(document.body.textContent).toContain("Could not load Item Details");
    expect(size("Shorts")).toBeNull();
    expect(button("Rewrite 3").disabled).toBe(true);
    await act(async () => button("Retry").click());
    await settle(() => expect(size("Shorts")).toBeTruthy());
  } finally {
    await act(async () => root.unmount());
  }
});

it("loads saved tag sizes, reads blank tags from saved photos and saves edits before rewriting", async () => {
  const read = vi.spyOn(api.sizeTags, "readSaved").mockImplementation(async (id) => tagReads[id]!);
  const onRewrite = vi.fn();
  const { root, size, button, update } = await openDialog({
    notesById: {
      "c-shorts": JSON.stringify({ cog: "2.50" }),
      "c-jeans": JSON.stringify({ size: "34 x 30", sku: "J-1" }),
      "c-tee": JSON.stringify({ flaws: "pinhole" }),
    },
    onRewrite,
  });
  try {
    expect(size("Shorts").value).toBe("");
    expect(size("Jeans").value).toBe("34 x 30");
    expect(size("Tee").value).toBe("");

    await act(async () => button("Read size tags").click());
    await settle(() => expect(size("Shorts").value).toBe("0"));
    expect(read).toHaveBeenCalledTimes(3);
    expect(size("Shorts").className).toContain("is-suggested");
    expect(size("Jeans").value).toBe("34 x 30");
    expect(size("Jeans").className).toContain("needs-review");
    expect(document.body.textContent).toContain("The tag reads 32 x 30. Check the size you typed.");
    expect(size("Tee").value).toBe("");
    expect(size("Tee").className).toContain("needs-review");
    expect(document.getElementById(size("Tee").getAttribute("aria-describedby")!)!.textContent)
      .toBe("No size tag found in the photos. Type the size from the tag.");
    expect(document.querySelector('[role="status"]')!.textContent).toBe("Size tags read. 1 filled, 2 to check.");

    await act(async () => setInput(size("Tee"), "M"));
    expect(size("Tee").className).not.toContain("needs-review");

    expect(button("Rewrite 3").disabled).toBe(false);
    await act(async () => {
      document.querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    });
    await settle(() => expect(onRewrite).toHaveBeenCalledTimes(1));

    // Only Shorts (filled 0) and Tee (typed M) changed; Jeans kept its saved 34 x 30.
    expect(update).toHaveBeenCalledTimes(2);
    const savedById = Object.fromEntries(
      update.mock.calls.map(([id, body]) => [id, JSON.parse((body as { notes: string }).notes)]),
    );
    expect(savedById["c-shorts"].size).toBe("0");
    expect(savedById["c-shorts"].cog).toBe("2.50");
    expect(savedById["c-tee"].size).toBe("M");
    expect(savedById["c-tee"].flaws).toBe("pinhole");
  } finally {
    await act(async () => root.unmount());
  }
});

it("clears a read size, voids a tag warning and drops an in-flight read when a saved photo is removed", async () => {
  const read = vi.spyOn(api.sizeTags, "readSaved").mockImplementation(async (id) => tagReads[id]!);
  vi.spyOn(api.conversations, "deletePhoto").mockResolvedValue({ ok: true });
  const { root, size, button } = await openDialog({
    notesById: { "c-jeans": JSON.stringify({ size: "34 x 30" }) },
    photoCount: 2,
  });
  try {
    await act(async () => button("Read size tags").click());
    await settle(() => expect(size("Shorts").value).toBe("0"));
    expect(size("Jeans").className).toContain("needs-review");

    // Remove photo 2 from Shorts (suggested) and Jeans (typed with warning).
    const removeButtons = document.querySelectorAll<HTMLButtonElement>('[aria-label="Remove photo 2"]');
    await act(async () => removeButtons[0]!.click());
    await settle(() => expect(size("Shorts").value).toBe(""));
    expect(size("Shorts").className).toContain("needs-review");
    expect(document.body.textContent).toContain("A photo was removed, so the size read from it was cleared.");

    await act(async () => removeButtons[1]!.click());
    await settle(() => expect(document.getElementById(size("Jeans").getAttribute("aria-describedby")!)!.textContent)
      .toBe("A photo was removed, so the earlier tag check no longer applies. Read size tags again or check the tag."));

    // In-flight read on Tee is dropped if a photo is removed while reading.
    const pending: Array<(result: SizeTagReadResult) => void> = [];
    read.mockImplementation(() => new Promise((resolve) => { pending.push(resolve); }));
    await act(async () => button("Read size tags").click());
    await settle(() => expect(pending).toHaveLength(3));
    await act(async () => document.querySelectorAll<HTMLButtonElement>('[aria-label="Remove photo 2"]')[2]!.click());
    await settle(() => expect(document.getElementById(size("Tee").getAttribute("aria-describedby")!)!.textContent)
      .toBe("A photo was removed while reading. Read size tags again or type the size."));

    const xl: SizeTagReadResult = { photos_read: 2, status: "accepted", size: "XL", sizes: ["XL"] };
    await act(async () => { for (const resolve of pending) resolve(xl); });
    await settle(() => expect(size("Shorts").value).toBe("XL"));
    expect(size("Tee").value).toBe("");
    expect(size("Tee").className).toContain("needs-review");
  } finally {
    await act(async () => root.unmount());
  }
});

it("waits for every photo removal before rewriting and blocks removal while saving", async () => {
  vi.spyOn(api.sizeTags, "readSaved").mockImplementation(async (id) => tagReads[id]!);
  const first = deferred<{ ok: boolean }>();
  const second = deferred<{ ok: boolean }>();
  const remove = vi.spyOn(api.conversations, "deletePhoto")
    .mockReturnValueOnce(first.promise)
    .mockReturnValueOnce(second.promise);
  const { root, size, button, update, onRewrite } = await openDialog({ photoCount: 2 });
  const save = deferred<Conversation>();
  update.mockReturnValueOnce(save.promise);
  const submit = () => document.querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
  try {
    await act(async () => button("Read size tags").click());
    await settle(() => expect(size("Shorts").value).toBe("0"));

    const removeButtons = document.querySelectorAll<HTMLButtonElement>('[aria-label="Remove photo 2"]');
    await act(async () => {
      removeButtons[0]!.click();
      removeButtons[1]!.click();
      submit();
    });
    expect(remove).toHaveBeenCalledTimes(2);
    expect(update).not.toHaveBeenCalled();
    expect(onRewrite).not.toHaveBeenCalled();
    expect(button("Rewrite 3").disabled).toBe(true);

    await act(async () => first.resolve({ ok: true }));
    await settle(() => expect(size("Shorts").value).toBe(""));
    expect(button("Rewrite 3").disabled).toBe(true);

    await act(async () => second.reject(new Error("Delete failed")));
    await settle(() => expect(button("Rewrite 3").disabled).toBe(false));
    expect(size("Jeans").value).toBe("32 x 30");

    await act(async () => {
      submit();
      removeButtons[2]!.click();
    });
    expect(button("Saving…").disabled).toBe(true);
    expect(removeButtons[2]!.disabled).toBe(true);
    expect(remove).toHaveBeenCalledTimes(2);
    expect(onRewrite).not.toHaveBeenCalled();

    await act(async () => save.resolve({} as Conversation));
    await settle(() => expect(onRewrite).toHaveBeenCalledTimes(1));
    expect(update).toHaveBeenCalledTimes(1);
    expect(update).toHaveBeenCalledWith("c-jeans", { notes: expect.stringContaining('"32 x 30"') });
  } finally {
    await act(async () => root.unmount());
  }
});

it("keeps a size mismatch warning when a re-read fails or finds no tag", async () => {
  const read = vi.spyOn(api.sizeTags, "readSaved").mockImplementation(async (id) => tagReads[id]!);
  const { root, size, button } = await openDialog({
    notesById: { "c-jeans": JSON.stringify({ size: "34 x 30" }) },
  });
  const note = () => document.getElementById(size("Jeans").getAttribute("aria-describedby")!)!.textContent;
  try {
    await act(async () => button("Read size tags").click());
    await settle(() => expect(note()).toBe("The tag reads 32 x 30. Check the size you typed."));

    read.mockRejectedValue(new Error("OpenRouter stopped answering while looking at the photos."));
    await act(async () => button("Read size tags").click());
    await settle(() => expect(document.querySelector('[role="status"]')!.textContent).toContain("Size tags read."));
    expect(size("Jeans").className).toContain("needs-review");
    expect(note()).toBe("OpenRouter stopped answering while looking at the photos. The tag reads 32 x 30. Check the size you typed.");

    read.mockResolvedValue({ photos_read: 1, status: "not_found", size: null, sizes: [] });
    await act(async () => button("Read size tags").click());
    await settle(() => expect(document.querySelector('[role="status"]')!.textContent).toContain("Size tags read."));
    expect(size("Jeans").className).toContain("needs-review");
    expect(note()).toBe("The tag reads 32 x 30. Check the size you typed.");
  } finally {
    await act(async () => root.unmount());
  }
});

it("clears a previously saved tag size when emptied before rewriting", async () => {
  const saved: Record<string, string> = {};
  const { root, size, update, onRewrite } = await openDialog({
    notesById: { "c-jeans": JSON.stringify({ size: "34 x 30", sku: "JEANS-1" }) },
  });
  update.mockImplementation(async (id, data) => {
    saved[id] = data.notes || "";
    return {} as Conversation;
  });
  try {
    expect(size("Jeans").value).toBe("34 x 30");
    await act(async () => setInput(size("Jeans"), ""));
    await act(async () => {
      document.querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    });
    await settle(() => expect(onRewrite).toHaveBeenCalledTimes(1));

    expect(JSON.parse(saved["c-jeans"]!)).toMatchObject({ size: "", sku: "JEANS-1" });
    expect(saved["c-shorts"]).toBeUndefined();
  } finally {
    await act(async () => root.unmount());
  }
});

it("keeps a size typed while reading and flags it when the tag disagrees", async () => {
  const pending = deferred<SizeTagReadResult>();
  vi.spyOn(api.sizeTags, "readSaved").mockImplementation(async (id) => (
    id === "c-shorts" ? pending.promise : tagReads[id]!
  ));
  const { root, size, button } = await openDialog();
  try {
    await act(async () => button("Read size tags").click());
    await act(async () => setInput(size("Shorts"), "2"));

    await act(async () => pending.resolve({ photos_read: 1, status: "accepted", size: "0", sizes: ["0"] }));
    await settle(() => expect(document.querySelector('[role="status"]')!.textContent).toContain("Size tags read."));

    expect(size("Shorts").value).toBe("2");
    expect(size("Shorts").className).not.toContain("is-suggested");
    expect(size("Shorts").className).toContain("needs-review");
    expect(document.getElementById(size("Shorts").getAttribute("aria-describedby")!)!.textContent)
      .toBe("The tag reads 0. Check the size you typed.");
  } finally {
    await act(async () => root.unmount());
  }
});
