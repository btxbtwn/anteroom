import { useEffect, useRef } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { activityPollMs, BUSY_POLL_MS, LIVE_POLL_MS, pollMs } from "../../api/polling";
import { useListingSessionActive } from "../listingSession";
import { useListingRevisionSync } from "../listingRevisionSync";
import { getLive, refreshListingQueries } from "./liveChatStore";

/** The server's view of the listing, polled faster while anything is running. */
export function useChatServerState(convId: string, localBusy: boolean) {
  const queryClient = useQueryClient();
  const sessionActive = useListingSessionActive();

  // The server's view of the listing: background field fills, saves, syncs and
  // Vendoo jobs keep running after a chat stream ends and can still post here.
  // A listing that is not on screen keeps its cache and stops asking.
  const { data: activity } = useQuery({
    queryKey: ["activity", convId],
    queryFn: ({ signal }) => api.conversations.activity(convId, { signal }),
    refetchInterval: (query) =>
      sessionActive
        ? activityPollMs(getLive(convId).streaming || getLive(convId).generating || Boolean(query.state.data?.busy))
        : false,
  });
  const serverBusy = Boolean(activity?.busy);
  // Listing jobs still drive refreshes, but only a chat request drives its spinner.
  const busy = localBusy;

  const { data: messages, isLoading } = useQuery({
    queryKey: ["messages", convId],
    queryFn: ({ signal }) => api.conversations.messages(convId, { signal }),
    refetchInterval: busy && sessionActive ? () => pollMs(LIVE_POLL_MS) : false,
  });

  const { data: photos } = useQuery({
    queryKey: ["photos", convId],
    queryFn: ({ signal }) => api.conversations.photos(convId, undefined, { signal }),
  });

  const { data: listing } = useQuery({
    queryKey: ["listing", convId],
    queryFn: ({ signal }) => api.listings.get(convId, { signal }),
    refetchInterval: busy && sessionActive ? () => pollMs(BUSY_POLL_MS) : false,
  });

  const { data: jobs } = useQuery({
    queryKey: ["jobs"],
    queryFn: ({ signal }) => api.jobs.list(undefined, { signal }),
    refetchInterval: busy && sessionActive ? () => pollMs(BUSY_POLL_MS) : false,
  });

  // Anything posted in the background shows up as soon as activity notices it.
  const lastMessageId = messages?.length ? messages[messages.length - 1].id : null;
  useEffect(() => {
    if (!activity || !messages) return;
    if (activity.message_count === messages.length && activity.last_message_id === lastMessageId) return;
    void queryClient.invalidateQueries({ queryKey: ["messages", convId] });
  }, [activity, messages, lastMessageId, convId, queryClient]);

  // Background work that finishes on its own may have changed the listing too.
  const wasServerBusyRef = useRef(serverBusy);
  useEffect(() => {
    if (wasServerBusyRef.current && !serverBusy) void refreshListingQueries(queryClient, convId);
    wasServerBusyRef.current = serverBusy;
  }, [serverBusy, convId, queryClient]);
  // A background save can finish before the next activity check ever sees busy.
  useListingRevisionSync(
    queryClient,
    convId,
    listing !== undefined,
    listing?.current_revision_id ?? null,
    activity?.listing_revision_id,
  );

  const activeProbe = (jobs || []).find(
    (j) =>
      j.conversation_id === convId
      && j.mode === "schema_probe"
      && ["queued", "awaiting_extension", "dispatched"].includes(String(j.status || "")),
  );

  return { activity, messages, isLoading, photos, listing, activeProbe, busy };
}
