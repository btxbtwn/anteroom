import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api/client";
import { Button } from "./ui/button";
import { Spinner } from "./ui/spinner";
import { toastManager } from "./ui/toast";

const WAIT_FOR_EXTENSION_MS = 25_000;
const WAIT_POLL_MS = 500;
export const CHROME_CONNECT_TIMEOUT_MESSAGE =
  "Anteroom Bridge didn't connect. Install it in this Chrome profile or switch to the Chrome profile where it's installed.";

async function waitForExtensionConnected(
  queryClient: ReturnType<typeof useQueryClient>,
  timeoutMs = WAIT_FOR_EXTENSION_MS,
): Promise<boolean> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const status = await queryClient.fetchQuery({
      queryKey: ["extension-status"],
      queryFn: api.extension.status,
      staleTime: 0,
    });
    if (status?.connected) return true;
    await new Promise((resolve) => setTimeout(resolve, WAIT_POLL_MS));
  }
  const finalStatus = await queryClient.fetchQuery({
    queryKey: ["extension-status"],
    queryFn: api.extension.status,
    staleTime: 0,
  });
  return Boolean(finalStatus?.connected);
}

export function ConnectChromeButton({
  compact = false,
  variant = "outline",
  className,
  onStatusMessage,
}: {
  compact?: boolean;
  variant?: "default" | "outline";
  className?: string;
  /** Optional handler to display timeout/error feedback outside a tight toolbar/row control slot. */
  onStatusMessage?: (message: string | null) => void;
}) {
  const queryClient = useQueryClient();
  const [waiting, setWaiting] = useState(false);
  const [timeoutMessage, setTimeoutMessage] = useState<string | null>(null);
  const reportMessage = (message: string | null) => {
    setTimeoutMessage(message);
    onStatusMessage?.(message);
  };
  const connect = useMutation({
    mutationFn: api.desktop.connectChrome,
    onMutate: () => {
      reportMessage(null);
    },
    onSuccess: async (result) => {
      queryClient.invalidateQueries({ queryKey: ["extension-status"] });
      queryClient.invalidateQueries({ queryKey: ["status"] });
      if (result?.connected) {
        reportMessage(null);
        return;
      }
      setWaiting(true);
      try {
        const connected = await waitForExtensionConnected(queryClient);
        if (!connected) {
          reportMessage(CHROME_CONNECT_TIMEOUT_MESSAGE);
          toastManager.add({
            type: "warning",
            title: "Anteroom Bridge didn't connect",
            description: "Install it in this Chrome profile or switch to the Chrome profile where it's installed.",
          });
        }
      } finally {
        setWaiting(false);
        queryClient.invalidateQueries({ queryKey: ["extension-status"] });
        queryClient.invalidateQueries({ queryKey: ["status"] });
      }
    },
    onError: (err: Error) => {
      setWaiting(false);
      reportMessage(err.message);
      toastManager.add({ type: "error", title: "Could not open Chrome", description: err.message });
    },
  });

  const busy = connect.isPending || waiting;
  let label = "Connect Chrome";
  if (connect.isPending) label = "Opening Chrome…";
  else if (waiting) label = "Waiting for Anteroom Bridge…";

  const button = (
    <Button
      type="button"
      variant={variant}
      size={compact ? "micro" : "sm"}
      className={className}
      disabled={busy}
      onClick={() => connect.mutate()}
    >
      {busy ? <Spinner /> : null}
      {label}
    </Button>
  );

  if (onStatusMessage || !timeoutMessage) return button;
  return (
    <div className="flex flex-col items-start gap-1.5">
      {button}
      <p role="alert" className="text-xs text-warning-foreground">
        {timeoutMessage}
      </p>
    </div>
  );
}
