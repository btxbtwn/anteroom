import { useQueryClient } from "@tanstack/react-query";
import { prefetchListingReads } from "../api/navigationQueries";
import { preloadListingCode } from "../app/pageLoaders";
import { useNavigationIntent } from "./useNavigationIntent";

/** Warm a listing's code and safe reads when the seller points at it. */
export function useListingIntent(id: string | null | undefined) {
  const queryClient = useQueryClient();
  return useNavigationIntent(() => {
    if (!id) return;
    preloadListingCode();
    const controller = new AbortController();
    void prefetchListingReads(queryClient, id, { signal: controller.signal, background: true });
    return () => controller.abort();
  });
}
