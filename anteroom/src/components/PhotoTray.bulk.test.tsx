// @vitest-environment happy-dom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { desktopRuntime, WorkspaceRuntimeProvider } from "../app/runtime";
import { api } from "../api/client";
import type { Conversation, PhotoUploadResult } from "../api/types";
import { PhotoTray } from "./PhotoTray";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

afterEach(() => {
  vi.restoreAllMocks();
  document.body.innerHTML = "";
});

function folderFile(relativePath: string): File {
  const name = relativePath.split("/").pop() || "photo.jpg";
  const file = new File(["img"], name, { type: "image/jpeg" });
  Object.defineProperty(file, "webkitRelativePath", { value: relativePath });
  return file;
}

describe("PhotoTray bulk upload origin draft", () => {
  it("reports the origin draft id when bulk upload creates new drafts", async () => {
    let created = 0;
    vi.spyOn(api.conversations, "photos").mockResolvedValue([]);
    vi.spyOn(api.conversations, "create").mockImplementation(async (body) => ({
      id: `bulk-${++created}`,
      title: body?.title ?? "New Listing",
      status: "draft",
      created_at: "2026-12-14T00:00:00Z",
      updated_at: "2026-12-14T00:00:00Z",
    }) as Conversation);
    vi.spyOn(api.conversations, "uploadPhotos").mockImplementation(async (_id, files) => ({
      ok: true,
      photos: files.map((file, index) => ({
        id: `p-${index}`,
        filename: file.name,
        original_filename: file.name,
        url: `/photos/${file.name}`,
        order: index,
      })),
      count: files.length,
      errors: [],
    }) as unknown as PhotoUploadResult);
    vi.spyOn(api.conversations, "list").mockResolvedValue([]);
    vi.spyOn(api.settings, "ui").mockResolvedValue({
      theme: "system",
      listing_names: "title",
      recent_vendoo_labels: [],
      hidden_vendoo_labels: [],
      label_colors: {},
      stale_listing_days: 60,
      model_favorites: [],
    } as never);
    vi.spyOn(api.businessExpenses, "labelCosts").mockResolvedValue({ pools: [], available_labels: [] });
    vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:preview");
    vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});

    const onBulkListingsCreated = vi.fn();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    client.setQueryData(["photos", "blank-origin"], []);
    client.setQueryData(["conversation", "blank-origin"], { id: "blank-origin", status: "draft" });

    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    await act(async () => {
      root.render(
        <WorkspaceRuntimeProvider value={desktopRuntime}>
          <QueryClientProvider client={client}>
            <PhotoTray convId="blank-origin" onBulkListingsCreated={onBulkListingsCreated} />
          </QueryClientProvider>
        </WorkspaceRuntimeProvider>,
      );
    });

    const folderInput = container.querySelector("input[webkitdirectory]") as HTMLInputElement;
    expect(folderInput).toBeTruthy();

    const files = [folderFile("Batch/Coat/front.jpg"), folderFile("Batch/Jeans/front.jpg")];
    Object.defineProperty(folderInput, "files", { value: files, configurable: true });
    await act(async () => {
      folderInput.dispatchEvent(new Event("change", { bubbles: true }));
    });

    const createButton = await vi.waitFor(() => {
      const btn = Array.from(document.querySelectorAll("button")).find(
        (el) => el.textContent?.includes("Create drafts only"),
      );
      expect(btn).toBeTruthy();
      return btn!;
    });

    await act(async () => {
      createButton.click();
    });

    await vi.waitFor(() => {
      expect(onBulkListingsCreated).toHaveBeenCalledOnce();
    });

    expect(onBulkListingsCreated).toHaveBeenCalledWith(
      [
        { convId: "bulk-1", folder: "Batch/Coat", count: 1, errors: [] },
        { convId: "bulk-2", folder: "Batch/Jeans", count: 1, errors: [] },
      ],
      false,
      "blank-origin",
    );

    await act(async () => { root.unmount(); });
  });
});
