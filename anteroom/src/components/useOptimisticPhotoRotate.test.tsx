// @vitest-environment happy-dom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ListingPhoto } from "../api/types";
import { desktopRuntime, WorkspaceRuntimeProvider } from "../app/runtime";
import { useOptimisticPhotoRotate, type UseOptimisticPhotoRotateOptions } from "./useOptimisticPhotoRotate";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function makePhoto(id: string, version: string): ListingPhoto {
  return {
    id,
    conversation_id: "conv-1",
    original_filename: `${id}.jpg`,
    url: `/api/photos/${id}?v=${version}`,
    mime_type: "image/jpeg",
    size_bytes: 1234,
    width: 800,
    height: 600,
    display_order: 0,
    created_at: "2026-01-01T00:00:00Z",
    edits: { rotate: 90 },
  };
}

describe("useOptimisticPhotoRotate", () => {
  let host: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    vi.useFakeTimers();
    host = document.createElement("div");
    document.body.appendChild(host);
    root = createRoot(host);
  });

  afterEach(() => {
    act(() => { root.unmount(); });
    host.remove();
    vi.useRealTimers();
  });

  function mountHook(options: UseOptimisticPhotoRotateOptions) {
    let latest!: ReturnType<typeof useOptimisticPhotoRotate>;
    function Harness() {
      latest = useOptimisticPhotoRotate(options);
      return null;
    }
    act(() => {
      root.render(
        <WorkspaceRuntimeProvider value={desktopRuntime}>
          <Harness />
        </WorkspaceRuntimeProvider>,
      );
    });
    return { get current() { return latest; } };
  }

  it("rotates visually right away and coalesces rapid clicks into one server request", async () => {
    const saved = makePhoto("p1", "v2");
    const rotateFn = vi.fn().mockResolvedValue(saved);
    const preloadFn = vi.fn().mockResolvedValue(undefined);
    const onSaved = vi.fn();

    const hook = mountHook({ convId: "conv-1", onSaved, rotateFn, preloadFn, coalesceMs: 140 });

    act(() => {
      hook.current.rotate("p1", 90);
    });
    expect(hook.current.turnsFor("p1")).toBe(1);
    expect(hook.current.isPending("p1")).toBe(true);
    expect(rotateFn).not.toHaveBeenCalled();

    // Second click within the coalesce window turns immediately to 180° without blocking.
    act(() => {
      vi.advanceTimersByTime(60);
      hook.current.rotate("p1", 90);
    });
    expect(hook.current.turnsFor("p1")).toBe(2);
    expect(rotateFn).not.toHaveBeenCalled();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(140);
    });

    expect(rotateFn).toHaveBeenCalledTimes(1);
    expect(rotateFn).toHaveBeenCalledWith("conv-1", "p1", 180);
    expect(preloadFn).toHaveBeenCalledWith("/api/photos/p1/thumb?size=192&v=v2", false);
    expect(onSaved).toHaveBeenCalledWith(saved);
    expect(hook.current.turnsFor("p1")).toBe(0);
    expect(hook.current.isPending("p1")).toBe(false);
  });

  it("sends no request when rapid turns cancel out (4 right turns or right then left)", async () => {
    const rotateFn = vi.fn();
    const preloadFn = vi.fn().mockResolvedValue(undefined);
    const onSaved = vi.fn();

    const hook = mountHook({ convId: "conv-1", onSaved, rotateFn, preloadFn, coalesceMs: 140 });

    act(() => {
      hook.current.rotate("p1", 90);
      hook.current.rotate("p1", -90);
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(140);
    });
    expect(rotateFn).not.toHaveBeenCalled();
    expect(hook.current.turnsFor("p1")).toBe(0);
    expect(hook.current.isPending("p1")).toBe(false);

    act(() => {
      hook.current.rotate("p1", 90);
      hook.current.rotate("p1", 90);
      hook.current.rotate("p1", 90);
      hook.current.rotate("p1", 90);
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(140);
    });
    expect(rotateFn).not.toHaveBeenCalled();
    expect(hook.current.turnsFor("p1")).toBe(0);
  });

  it("queues clicks made while a rotation is in flight and preloads the full photo when open in lightbox", async () => {
    let resolveFirst!: (photo: ListingPhoto) => void;
    const firstPromise = new Promise<ListingPhoto>((resolve) => { resolveFirst = resolve; });
    const firstSaved = makePhoto("p1", "v2");
    const secondSaved = makePhoto("p1", "v3");
    const rotateFn = vi.fn()
      .mockReturnValueOnce(firstPromise)
      .mockResolvedValueOnce(secondSaved);
    const preloadFn = vi.fn().mockResolvedValue(undefined);
    const onSaved = vi.fn();

    const hook = mountHook({
      convId: "conv-1",
      preloadFullId: "p1",
      onSaved,
      rotateFn,
      preloadFn,
      coalesceMs: 100,
    });

    act(() => {
      hook.current.rotate("p1", 90);
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(100);
    });
    expect(rotateFn).toHaveBeenCalledTimes(1);
    expect(rotateFn).toHaveBeenLastCalledWith("conv-1", "p1", 90);

    // Click again while the first request is still running.
    act(() => {
      hook.current.rotate("p1", 90);
    });
    expect(hook.current.turnsFor("p1")).toBe(2);

    await act(async () => {
      resolveFirst(firstSaved);
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(rotateFn).toHaveBeenCalledTimes(2);
    expect(rotateFn).toHaveBeenNthCalledWith(2, "conv-1", "p1", 90);
    expect(preloadFn).toHaveBeenCalledWith("/api/photos/p1?v=v2", false);
    expect(onSaved).toHaveBeenNthCalledWith(1, firstSaved);
    expect(onSaved).toHaveBeenNthCalledWith(2, secondSaved);
    expect(hook.current.turnsFor("p1")).toBe(0);
    expect(hook.current.isPending("p1")).toBe(false);
  });

  it("rolls back optimistic turns and reports the error when rotation fails", async () => {
    const rotateFn = vi.fn().mockRejectedValue(new Error("Rotate failed"));
    const preloadFn = vi.fn().mockResolvedValue(undefined);
    const onSaved = vi.fn();
    const onError = vi.fn();

    const hook = mountHook({ convId: "conv-1", onSaved, onError, rotateFn, preloadFn, coalesceMs: 50 });

    act(() => {
      hook.current.rotate("p1", 90);
    });
    expect(hook.current.turnsFor("p1")).toBe(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(50);
    });

    expect(onSaved).not.toHaveBeenCalled();
    expect(onError).toHaveBeenCalledWith(expect.objectContaining({ message: "Rotate failed" }));
    expect(hook.current.turnsFor("p1")).toBe(0);
    expect(hook.current.isPending("p1")).toBe(false);
  });
});
