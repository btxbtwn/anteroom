import { useEffect } from "react";
import type { QueryClient } from "@tanstack/react-query";
import { refreshListingQueries } from "./chat/liveChatStore";
import { useHasDirtyFormDrafts } from "./formDraftGuard";

/**
 * Keep the open listing on the revision the server reports in its activity
 * poll. Background saves after generation's stream closes can finish between
 * two activity checks, so watching only for busy → not busy misses the newest
 * revision and the next edit is refused as stale.
 */
export function useListingRevisionSync(
  queryClient: QueryClient,
  convId: string,
  hasListing: boolean,
  listingRevisionId: string | null,
  serverRevisionId: string | null | undefined,
): void {
  const dirty = useHasDirtyFormDrafts(convId);
  useEffect(() => {
    if (!hasListing || !serverRevisionId || serverRevisionId === listingRevisionId) return;
    if (dirty) return;
    void refreshListingQueries(queryClient, convId);
  }, [queryClient, convId, hasListing, listingRevisionId, serverRevisionId, dirty]);
}
