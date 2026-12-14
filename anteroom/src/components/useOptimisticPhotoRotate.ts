import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api/client";
import { loadPrivateImage } from "../api/privateImages";
import type { ListingPhoto } from "../api/types";
import { useWorkspaceRuntime } from "../app/runtime";
import { photoThumbUrl } from "../photoThumb";

/** Short coalesce window so rapid clicks (e.g. 180° or 270°) become one server rotation. */
export const ROTATE_COALESCE_MS = 140;
const PRELOAD_TIMEOUT_MS = 2000;

interface RotateEntry {
  convId: string;
  photoId: string;
  visualTurns: number;
  queuedTurns: number;
  inFlight: boolean;
  timer: ReturnType<typeof setTimeout> | null;
}

export type RotatePhotoFn = (
  convId: string,
  photoId: string,
  degrees: 90 | -90 | 180,
) => Promise<ListingPhoto>;

export type PreloadImageFn = (url: string, hosted: boolean) => Promise<void>;

export function preloadPhotoImage(url: string, hosted: boolean): Promise<void> {
  if (!url) return Promise.resolve();
  const load: Promise<unknown> = hosted
    ? loadPrivateImage(url)
    : typeof Image === "undefined"
      ? Promise.resolve()
      : new Promise<void>((resolve) => {
          const img = new Image();
          img.onload = () => resolve();
          img.onerror = () => resolve();
          img.src = url;
        });
  return new Promise<void>((resolve) => {
    const timer = setTimeout(resolve, PRELOAD_TIMEOUT_MS);
    void load.then(
      () => { clearTimeout(timer); resolve(); },
      () => { clearTimeout(timer); resolve(); },
    );
  });
}

export interface UseOptimisticPhotoRotateOptions {
  convId: string;
  onSaved: (photo: ListingPhoto) => void;
  onError?: (err: Error) => void;
  /** When a lightbox is open on a photo, preload its full URL too before swapping. */
  preloadFullId?: string | null;
  rotateFn?: RotatePhotoFn;
  preloadFn?: PreloadImageFn;
  coalesceMs?: number;
}

/**
 * Rotates photos visually on click (<16ms), coalesces rapid consecutive clicks
 * into a single server request (and 4 turns / cancelling turns into none), and
 * preloads the saved image before clearing the CSS turn so there is no flash.
 */
export function useOptimisticPhotoRotate({
  convId,
  onSaved,
  onError,
  preloadFullId = null,
  rotateFn = api.conversations.rotatePhoto,
  preloadFn = preloadPhotoImage,
  coalesceMs = ROTATE_COALESCE_MS,
}: UseOptimisticPhotoRotateOptions) {
  const runtime = useWorkspaceRuntime();
  const entriesRef = useRef<Map<string, RotateEntry>>(new Map());
  const mountedRef = useRef(true);
  const latestRef = useRef({
    hosted: runtime.hosted,
    onSaved,
    onError,
    preloadFullId,
    rotateFn,
    preloadFn,
    coalesceMs,
  });

  useEffect(() => {
    latestRef.current = {
      hosted: runtime.hosted,
      onSaved,
      onError,
      preloadFullId,
      rotateFn,
      preloadFn,
      coalesceMs,
    };
  });

  const [state, setState] = useState<{
    turns: Record<string, number>;
    pending: Record<string, boolean>;
  }>({ turns: {}, pending: {} });

  const syncState = useCallback(() => {
    if (!mountedRef.current) return;
    const turns: Record<string, number> = {};
    const pending: Record<string, boolean> = {};
    for (const [key, entry] of entriesRef.current) {
      if (entry.visualTurns !== 0) turns[key] = entry.visualTurns;
      if (entry.inFlight || entry.queuedTurns !== 0 || entry.visualTurns !== 0) {
        pending[key] = true;
      }
    }
    setState({ turns, pending });
  }, []);

  const flush = useCallback(async (key: string) => {
    const entry = entriesRef.current.get(key);
    if (!entry || entry.inFlight) return;
    if (entry.timer !== null) {
      clearTimeout(entry.timer);
      entry.timer = null;
    }

    entry.inFlight = true;
    try {
      while (entry.queuedTurns !== 0) {
        const batch = entry.queuedTurns;
        entry.queuedTurns = 0;
        const net = ((batch % 4) + 4) % 4;
        if (net === 0) {
          entry.visualTurns -= batch;
          continue;
        }

        const requestDegrees: 90 | -90 | 180 = net === 1 ? 90 : net === 2 ? 180 : -90;
        syncState();

        try {
          const { rotateFn: runRotate, preloadFn: runPreload, preloadFullId: fullId, hosted, onSaved: handleSaved } = latestRef.current;
          const saved = await runRotate(entry.convId, entry.photoId, requestDegrees);
          const urlsToPreload = [photoThumbUrl(saved)];
          if (fullId === entry.photoId && saved.url) {
            urlsToPreload.push(saved.url);
          }
          await Promise.all(urlsToPreload.map((url) => runPreload(url, hosted)));
          entry.visualTurns -= batch;
          handleSaved(saved);
          syncState();
        } catch (err) {
          // Roll back the failed batch (and any queued follow-ups on this broken photo).
          const dropped = batch + entry.queuedTurns;
          entry.queuedTurns = 0;
          entry.visualTurns -= dropped;
          if (mountedRef.current) {
            latestRef.current.onError?.(err instanceof Error ? err : new Error("Could not rotate this photo"));
          }
          break;
        }
      }
    } finally {
      entry.inFlight = false;
      if (entry.visualTurns === 0 && entry.queuedTurns === 0 && entry.timer === null) {
        entriesRef.current.delete(key);
      }
      syncState();
    }
  }, [syncState]);

  useEffect(() => {
    mountedRef.current = true;
    const entries = entriesRef.current;
    return () => {
      mountedRef.current = false;
      // Flush any debounced turns on unmount so a seller who clicks rotate and
      // immediately switches listings does not lose their turn.
      for (const [key, entry] of entries) {
        if (entry.timer !== null) {
          clearTimeout(entry.timer);
          entry.timer = null;
          if (!entry.inFlight && entry.queuedTurns !== 0) {
            void flush(key);
          }
        }
      }
    };
  }, [flush]);

  const rotate = useCallback((photoId: string, degrees: 90 | -90) => {
    const key = `${convId}:${photoId}`;
    const delta = degrees === 90 ? 1 : -1;
    let entry = entriesRef.current.get(key);
    if (!entry) {
      entry = {
        convId,
        photoId,
        visualTurns: 0,
        queuedTurns: 0,
        inFlight: false,
        timer: null,
      };
      entriesRef.current.set(key, entry);
    }
    entry.visualTurns += delta;
    entry.queuedTurns += delta;
    syncState();

    if (!entry.inFlight) {
      if (entry.timer !== null) clearTimeout(entry.timer);
      const delay = latestRef.current.coalesceMs;
      if (delay <= 0) {
        entry.timer = null;
        void flush(key);
      } else {
        entry.timer = setTimeout(() => {
          const current = entriesRef.current.get(key);
          if (current) current.timer = null;
          void flush(key);
        }, delay);
      }
    }
  }, [convId, flush, syncState]);

  const turnsFor = useCallback((photoId: string) => state.turns[`${convId}:${photoId}`] ?? 0, [convId, state.turns]);
  const isPending = useCallback((photoId: string) => Boolean(state.pending[`${convId}:${photoId}`]), [convId, state.pending]);

  return { rotate, turnsFor, isPending };
}
