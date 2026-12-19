import { studioFetch } from "../../api/transport";
import { photosUploading } from "../../photoUploads";
import React, { useCallback, useEffect, useState } from "react";

import { useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { ConversationActivity, Job } from "../../api/types";
import { isStreamError } from "./assistantDisplay";
import {
  consumeResponseSse,
  detailFromResponseBody,
  formatClientStreamError,
  isAbortError,
  isNetworkFailure,
  isResumableGenerateFailure,
  sleep,
  SSE_FETCH,
  type StreamRequestError,
  TASK_HEADER,
} from "./chatStream";
import { applySseToLive, foldLiveTurn, getLive, patchLive, refreshListingQueries } from "./liveChatStore";
import type { ChatAttachmentUpload, Message } from "../../api/types";
import type { SseParts } from "../sseCoalesce";

/** How many times a dropped chat answer is followed again before the seller is asked to retry. */
const SEND_RESUME_ATTEMPTS = 10;
const RECONNECTING = /\s*·\s*reconnecting….*$/i;

interface Options {
  convId: string;
  setInput: React.Dispatch<React.SetStateAction<string>>;
  pinChatToBottom: () => void;
  activeProbe: Job | undefined;
  failedAction: "generate" | "send" | null;
  lastSendText: string;
  streamText: string;
}

/** Generate, send, stop and retry for one listing's chat, all writing to the live store. */
export function useChatStream({
  convId,
  setInput,
  pinChatToBottom,
  activeProbe,
  failedAction,
  lastSendText,
  streamText,
}: Options) {
  const [stopping, setStopping] = useState(false);
  const queryClient = useQueryClient();
  // The turn's own messages are whatever arrives after these; its fold row sits above them.
  const messageIds = useCallback(
    () => (queryClient.getQueryData<Message[]>(["messages", convId]) || []).map((m) => String(m.id)),
    [convId, queryClient],
  );

  const streamFromFetch = useCallback(async (url: string, initialStatus = "", resumeFirst = false) => {
    const liveState = getLive(convId);
    liveState.controller?.abort();
    const controller = new AbortController();
    patchLive(convId, {
      controller,
      streaming: true,
      generating: url.endsWith("/generate") ? true : liveState.generating,
      streamText: "",
      streamTrace: [],
      turnBaseIds: messageIds(),
      streamStatus: initialStatus,
      thinkingStarted: Boolean(initialStatus),
      failedAction: null,
      userCancelled: false,
    });
    const stillMine = () => getLive(convId).controller === controller;
    const errorContext = () => {
      const live = getLive(convId);
      const probe = [
        ...(queryClient.getQueryData<Job[]>(["jobs"]) || []),
        ...(queryClient.getQueryData<Job[]>(["jobs", convId]) || []),
      ].find(
        (j) =>
          j.conversation_id === convId
          && j.mode === "schema_probe"
          && ["queued", "awaiting_extension", "dispatched"].includes(String(j.status || "")),
      );
      return {
        action: "generate" as const,
        lastStatus: live.streamStatus || initialStatus,
        probeActive: Boolean(probe),
        probeStep: String(probe?.current_step || ""),
      };
    };
    // A resumed generate can encounter a transient 5xx during a deploy.
    // Reattach to the durable task within the existing retry budget.
    const isResumableServerError = (err: unknown, resumed: boolean) =>
      resumed && Number((err as StreamRequestError | null)?.httpStatus) >= 500;
    const readStream = async (resume: boolean): Promise<{ content: string; sawDone: boolean }> => {
      // A reconnect only follows the run it lost; if that run already ended,
      // the server answers [DONE] instead of starting a second generation.
      const target = resume ? `${url}${url.includes("?") ? "&" : "?"}resume=1` : url;
      const res = await studioFetch(target, { ...SSE_FETCH, signal: controller.signal });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: "Request failed" }));
        throw Object.assign(new Error(detailFromResponseBody(err) || "Request failed"), {
          httpStatus: res.status,
          body: err,
        });
      }
      const { parts, sawDone } = await consumeResponseSse(
        res,
        (event, nextParts) => applySseToLive(convId, event, nextParts),
      );
      return { content: parts.content, sawDone };
    };
    const canResumeGenerate = url.includes("/generate");
    const maxAttempts = canResumeGenerate ? 20 : 1;
    let assembled = "";
    let sawDone = false;
    let attempt = 0;
    let resumed = false;
    try {
      while (stillMine()) {
        attempt += 1;
        try {
          resumed = canResumeGenerate && (resumeFirst || attempt > 1);
          const result = await readStream(resumed);
          assembled = result.content;
          sawDone = result.sawDone;
          if (
            canResumeGenerate
            && !sawDone
            && stillMine()
            && attempt < maxAttempts
          ) {
            const priorStatus = getLive(convId).streamStatus || initialStatus;
            patchLive(convId, {
              streamStatus: priorStatus
                ? `${priorStatus.replace(/\s*·\s*reconnecting….*$/i, "")} · reconnecting…`
                : "Reconnecting to listing generation…",
              thinkingStarted: true,
              failedAction: null,
              streamText: isStreamError(assembled) ? "" : assembled,
            });
            queryClient.invalidateQueries({ queryKey: ["jobs"] });
            await sleep(Math.min(1500 * attempt, 5000));
            continue;
          }
          break;
        } catch (first) {
          // Generation continues server-side; keep reattaching through mobile drops mid-discovery.
          if (
            canResumeGenerate
            && stillMine()
            && !isAbortError(first)
            && (isNetworkFailure(first) || isResumableServerError(first, resumed))
            && attempt < maxAttempts
          ) {
            const priorStatus = getLive(convId).streamStatus || initialStatus;
            patchLive(convId, {
              streamStatus: priorStatus
                ? `${priorStatus.replace(/\s*·\s*reconnecting….*$/i, "")} · reconnecting…`
                : "Reconnecting to listing generation…",
              thinkingStarted: true,
              failedAction: null,
              streamText: "",
            });
            queryClient.invalidateQueries({ queryKey: ["jobs"] });
            await sleep(Math.min(1500 * attempt, 5000));
            continue;
          }
          throw first;
        }
      }
      if (stillMine()) {
        if (!assembled.trim() && !sawDone) {
          assembled = formatClientStreamError("Listing generation did not finish.", errorContext());
          patchLive(convId, { streamText: assembled });
        }
        if (isStreamError(assembled)) patchLive(convId, { failedAction: "generate" });
      }
    } catch (e) {
      if (isAbortError(e)) {
        if (!stillMine()) return;
        if (getLive(convId).userCancelled) {
          // A generate has no composer text to give back; the last chat message is not its own.
          foldLiveTurn(convId, { cancelled: true });
          patchLive(convId, {
            streamText: "",
            streamTrace: [],
            streamStatus: "",
            thinkingStarted: false,
            failedAction: null,
            streaming: false,
            generating: false,
            controller: null,
            userCancelled: false,
            restoreInputOnAbort: false,
          });
          return;
        }
        patchLive(convId, { controller: null });
        return;
      }
      if (stillMine()) {
        const failure = e as StreamRequestError | null;
        assembled = formatClientStreamError(failure?.body || e, {
          ...errorContext(),
          httpStatus: failure?.httpStatus,
        });
        patchLive(convId, {
          streamText: assembled,
          streamTrace: [],
          streamStatus: "",
          failedAction: "generate",
        });
      }
    }
    const failed = isStreamError(assembled);
    const finished = stillMine();
    if (finished) {
      patchLive(convId, { streaming: false, generating: false, controller: null });
      // The answer stays on screen below "Worked for"; a failure keeps its work in view.
      if (!failed) foldLiveTurn(convId);
    }
    await refreshListingQueries(queryClient, convId);
    // Clear the live reply once the saved messages hold it, unless another stream started meanwhile.
    if (finished && !failed && !getLive(convId).controller) {
      patchLive(convId, {
        streamText: "",
        streamTrace: [],
        streamStatus: "",
        thinkingStarted: false,
      });
    }
  }, [convId, queryClient, messageIds]);

  const handleGenerate = useCallback(async () => {
    if (photosUploading(convId)) return;
    pinChatToBottom();
    patchLive(convId, {
      generating: true,
      streamStatus: "Analyzing photos…",
      thinkingStarted: true,
      userCancelled: false,
    });
    await streamFromFetch(`/api/conversations/${convId}/generate`, "Analyzing photos…");
  }, [convId, streamFromFetch, pinChatToBottom]);

  const sendMessage = useCallback(async (
    text: string,
    opts?: { attachments?: ChatAttachmentUpload[]; preserveInput?: boolean },
  ) => {
    const running = getLive(convId).streaming
      || getLive(convId).generating
      || getLive(convId).resetting
      || Boolean(queryClient.getQueryData<ConversationActivity>(["activity", convId])?.busy);
    const attachments = opts?.attachments ?? [];
    if ((!text && !attachments.length) || running) return false;
    pinChatToBottom();
    const liveState = getLive(convId);
    liveState.controller?.abort();
    const controller = new AbortController();
    patchLive(convId, {
      controller,
      lastSendText: text,
      streaming: true,
      generating: false,
      streamText: "",
      streamTrace: [],
      turnBaseIds: messageIds(),
      streamStatus: "",
      thinkingStarted: true,
      failedAction: null,
      userCancelled: false,
      restoreInputOnAbort: false,
      steered: false,
    });
    if (!opts?.preserveInput) setInput("");
    const stillMine = () => getLive(convId).controller === controller;
    const errorContext = () => ({
      action: "send" as const,
      lastStatus: (getLive(convId).streamStatus || "").replace(RECONNECTING, ""),
    });
    // Hosted answers run as a durable task that outlives this request. When the
    // connection drops, follow that task again from its first event: the reply
    // it saved replaces an error for a request that actually finished.
    let taskId = "";
    const open = async (): Promise<Response> => {
      const res = taskId
        ? await studioFetch(
          `/api/conversations/${convId}/messages/resume?task_id=${encodeURIComponent(taskId)}`,
          { ...SSE_FETCH, signal: controller.signal },
        )
        : await studioFetch(`/api/conversations/${convId}/messages`, {
          method: "POST",
          headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
          body: JSON.stringify({
            text,
            ...(attachments.length ? { attachments } : {}),
          }),
          cache: "no-store",
          signal: controller.signal,
        });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: "Request failed" }));
        throw Object.assign(new Error(detailFromResponseBody(err) || "Request failed"), {
          httpStatus: res.status,
          body: err,
        });
      }
      taskId = res.headers.get(TASK_HEADER) || taskId;
      return res;
    };
    try {
      let parts: SseParts;
      for (let attempt = 1; ; attempt += 1) {
        const resuming = Boolean(taskId);
        try {
          const result = await consumeResponseSse(
            await open(),
            (event, nextParts) => applySseToLive(convId, event, nextParts),
          );
          // A task's stream always ends with [DONE]; one closed before it was cut off.
          if (taskId && !result.sawDone) throw new TypeError("network error");
          parts = result.parts;
          break;
        } catch (err) {
          const status = Number((err as StreamRequestError | null)?.httpStatus);
          if (
            taskId
            && stillMine()
            && !isAbortError(err)
            && (isNetworkFailure(err) || (resuming && status >= 500))
            && attempt < SEND_RESUME_ATTEMPTS
          ) {
            patchLive(convId, {
              streamStatus: `${(getLive(convId).streamStatus || "Answering").replace(RECONNECTING, "")} · reconnecting…`,
              thinkingStarted: true,
              streamText: "",
            });
            await sleep(Math.min(1500 * attempt, 5000));
            if (!stillMine()) return true;
            continue;
          }
          throw err;
        }
      }
      const assembled = parts.content;
      if (stillMine() && isStreamError(assembled)) patchLive(convId, { failedAction: "send" });
      const finished = stillMine();
      if (finished) {
        // A steer that landed as the reply ended finds nothing left to cut off.
        patchLive(convId, { streaming: false, controller: null, userCancelled: false, steered: false });
        if (!isStreamError(assembled)) foldLiveTurn(convId);
      }
      await refreshListingQueries(queryClient, convId);
      if (finished && !isStreamError(assembled) && !getLive(convId).controller) {
        patchLive(convId, {
          streamText: "",
          streamTrace: [],
          streamStatus: "",
          thinkingStarted: false,
        });
      }
      return true;
    } catch (e) {
      if (isAbortError(e)) {
        if (!stillMine()) return true;
        if (getLive(convId).userCancelled) {
          const { restoreInputOnAbort: restore, steered } = getLive(convId);
          foldLiveTurn(convId, { cancelled: true, steered });
          patchLive(convId, {
            streamText: "",
            streamTrace: [],
            streamStatus: "",
            thinkingStarted: false,
            failedAction: null,
            streaming: false,
            generating: false,
            controller: null,
            userCancelled: false,
            restoreInputOnAbort: false,
            steered: false,
          });
          // The steered answer's partial reply is saved server-side; show it.
          if (steered) void refreshListingQueries(queryClient, convId);
          if (restore) {
            if (opts?.preserveInput) setInput((current) => current || text);
            else setInput(text);
          }
          return true;
        }
        patchLive(convId, { controller: null, streaming: false });
        return true;
      }
      if (stillMine()) {
        const failure = e as StreamRequestError | null;
        patchLive(convId, {
          streamText: formatClientStreamError(failure?.body || e, { ...errorContext(), httpStatus: failure?.httpStatus }),
          streamTrace: [],
          streamStatus: "",
          failedAction: "send",
          streaming: false,
          controller: null,
        });
      }
      return true;
    }
  }, [convId, queryClient, pinChatToBottom, setInput, messageIds]);

  const handleCancel = useCallback(async () => {
    const liveState = getLive(convId);
    setStopping(true);
    if (liveState.controller) {
      patchLive(convId, { userCancelled: true, restoreInputOnAbort: true });
      liveState.controller.abort();
    } else {
      patchLive(convId, { generating: false, streaming: false });
    }
    // A wipe already in flight finishes server-side, but Stop still means the
    // regenerate it was clearing for does not start.
    patchLive(convId, { resetting: false });
    // One stop for everything: generation, chat saves, field fills, Chrome/Vendoo jobs.
    await api.conversations.stop(convId).catch(() => undefined);
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["activity", convId] }),
      queryClient.invalidateQueries({ queryKey: ["jobs"] }),
    ]);
    await refreshListingQueries(queryClient, convId);
    setStopping(false);
  }, [convId, queryClient]);

  /**
   * Cut off the reply being written so a steered follow-up can go next, as
   * T3 Code's steer does for a provider that cannot take input mid-turn.
   * Closing the reply's request is all it takes on the Mac: the server keeps
   * the words written so far, and a save already under way, and the fills and
   * jobs Stop would end keep going. False when nothing steerable runs.
   */
  const interruptAnswer = useCallback(async () => {
    const liveState = getLive(convId);
    if (!canSteerLive(convId)) return false;
    patchLive(convId, { userCancelled: true, restoreInputOnAbort: false, steered: true });
    liveState.controller?.abort();
    await queryClient.invalidateQueries({ queryKey: ["activity", convId] });
    return true;
  }, [convId, queryClient]);

  const handleCancelDiscovery = useCallback(async () => {
    const probeId = activeProbe?.id;
    // Take the open request before clearing it, so it can still be aborted.
    const open = getLive(convId).controller;
    patchLive(convId, {
      userCancelled: true,
      restoreInputOnAbort: false,
      streamText: "",
      streamTrace: [],
      streamStatus: "",
      thinkingStarted: false,
      failedAction: null,
      streaming: false,
      generating: false,
      controller: null,
    });
    open?.abort();
    await Promise.allSettled([
      studioFetch(`/api/conversations/${convId}/generate/cancel`, { method: "POST" }),
      probeId ? api.jobs.cancel(probeId) : Promise.resolve(),
    ]);
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["jobs"] }),
      queryClient.invalidateQueries({ queryKey: ["messages", convId] }),
      queryClient.invalidateQueries({ queryKey: ["conversations"] }),
    ]);
  }, [activeProbe?.id, convId, queryClient]);

  const handleRetry = useCallback(async () => {
    if (failedAction === "send" && lastSendText) {
      void sendMessage(lastSendText);
      return;
    }
    const liveText = getLive(convId).streamText || streamText || "";
    // Connection drops leave Chrome/Studio working — reattach instead of cancelling discovery.
    if (activeProbe?.id && !isResumableGenerateFailure(liveText)) {
      await handleCancelDiscovery();
    }
    void handleGenerate();
  }, [failedAction, lastSendText, sendMessage, handleGenerate, activeProbe?.id, handleCancelDiscovery, convId, streamText]);

  return {
    stopping,
    streamFromFetch,
    handleGenerate,
    sendMessage,
    handleCancel,
    handleCancelDiscovery,
    handleRetry,
    interruptAnswer,
  };
}

/**
 * A reply can take a steer while it is still being written. Generation is a
 * pipeline that cannot change course, so a follow-up queues behind it, and
 * behind a reply that is already saving its edits. The caller also rules out
 * the web app, where a reply is a durable task whose cancel ends the whole
 * listing's work and whose cut-off words are not kept, and a listing without
 * copy yet, whose chat messages go to generation.
 */
export function canSteerLive(convId: string): boolean {
  const live = getLive(convId);
  return Boolean(live.controller)
    && live.streaming
    && !live.generating
    && !live.resetting
    && !live.userCancelled
    && !/^saving/i.test(live.streamStatus.trim());
}

/** Whether this listing's chat steers at all; see canSteerLive. */
export function steerableChat(hosted: boolean, hasListingCopy: boolean): boolean {
  return !hosted && hasListingCopy;
}

/** Reattach to a generate the server is still running, and settle one that already finished. */
export function useGenerateRecovery(
  convId: string,
  generating: boolean,
  hasListingJson: boolean,
  streamFromFetch: (url: string, initialStatus?: string, resumeFirst?: boolean) => Promise<void>,
) {
  useEffect(() => {
    const reattach = () => {
      if (typeof document !== "undefined" && document.hidden) return;
      const liveState = getLive(convId);
      if (liveState.controller || liveState.userCancelled || !liveState.generating) return;
      const start = liveState.startQueued;
      liveState.startQueued = false;
      void streamFromFetch(
        `/api/conversations/${convId}/generate`,
        liveState.streamStatus || "Analyzing photos…",
        !start,
      );
    };
    document.addEventListener("visibilitychange", reattach);
    reattach();
    return () => document.removeEventListener("visibilitychange", reattach);
  }, [convId, generating, streamFromFetch]);

  useEffect(() => {
    const liveState = getLive(convId);
    if (!liveState.generating || liveState.controller) return;
    if (!hasListingJson) return;
    patchLive(convId, {
      generating: false,
      streaming: false,
      streamText: "",
      streamTrace: [],
      streamStatus: "",
      thinkingStarted: false,
    });
  }, [convId, hasListingJson]);
}
