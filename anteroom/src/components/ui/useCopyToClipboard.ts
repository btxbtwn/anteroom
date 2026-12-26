import { useEffect, useState } from "react";

export function useCopyToClipboard(resetMs = 1600) {
  const [status, setStatus] = useState<"idle" | "copied" | "failed">("idle");
  useEffect(() => {
    if (status === "idle") return;
    const timer = window.setTimeout(() => setStatus("idle"), resetMs);
    return () => window.clearTimeout(timer);
  }, [status, resetMs]);
  const copyToClipboard = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setStatus("copied");
    } catch {
      setStatus("failed");
    }
  };
  return { copyToClipboard, isCopied: status === "copied", failed: status === "failed" };
}
