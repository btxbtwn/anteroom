import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { cloudExtension, markLiveBridge, type BrowserAccount, type CloudConnection } from "../api/cloudExtension";
import { studioFetch } from "../api/transport";
import { ChromeBridgeContextProvider, type ChromeBridge } from "../app/chromeBridge";
import { HOSTED_ORIGIN as ORIGIN } from "../lib/macApp";
import { chromeNotice } from "./chromeNotice";
import { relayAfterCheck, startChromeRelay } from "./chromeRelay";

// A status check that fails counts as Chrome not answering, like one that times out.
const UNAVAILABLE: CloudConnection = { ok: false, state: "unavailable", extensionVersion: "" };

/**
 * Checks Anteroom Bridge in this Chrome and, while it is connected, relays the
 * seller's approved marketplace commands and reads to it. Mounted once for the
 * signed-in workspace, so opening or leaving a page never starts a second relay
 * or stops the one running.
 */
export function ChromeBridgeProvider({ account, children }: { account: BrowserAccount; children: ReactNode }) {
  const [bridge] = useState(() => cloudExtension(account));
  const [connection, setConnection] = useState<CloudConnection | null>(null);
  const [busy, setBusy] = useState(false);
  const [attempted, setAttempted] = useState(false);
  // The capabilities the relay carries; empty while it is stopped.
  const [relayed, setRelayed] = useState("");
  const relay = useRef({ relayed: "", missed: 0 });
  const versionRef = useRef<string | undefined>(undefined);
  const checkRef = useRef<(() => void) | null>(null);
  const mintingToken = useRef(false);
  const apply = useCallback((status: CloudConnection) => {
    setConnection(status);
    if (status.ok && status.state === "connected" && status.extensionVersion) {
      versionRef.current = status.extensionVersion;
    } else if (!status.ok && status.state !== "unavailable") {
      versionRef.current = undefined;
    }
    relay.current = relayAfterCheck(status, relay.current.relayed, relay.current.missed);
    setRelayed(relay.current.relayed);
  }, []);
  useEffect(() => {
    let active = true;
    let timer: number | undefined;
    let misses = 0;
    let generation = 0;
    const ensureRelayToken = async () => {
      if (mintingToken.current || typeof bridge.setRelayToken !== "function") return;
      mintingToken.current = true;
      try {
        const response = await studioFetch("/api/browser-relay/token", {
          method: "POST", headers: { "Content-Type": "application/json" },
          signal: AbortSignal.timeout(15000),
          body: JSON.stringify({ account_id: account.id }),
        });
        if (!response.ok) return;
        const body = await response.json() as { token?: unknown };
        if (!active || typeof body.token !== "string") return;
        if (await bridge.setRelayToken(body.token) && active) check();
      } catch {
        // Retry on the next status check.
      } finally {
        mintingToken.current = false;
      }
    };
    const check = () => {
      window.clearTimeout(timer);
      const request = ++generation;
      void bridge.status().catch(() => UNAVAILABLE).then(status => {
        if (!active || request !== generation) return;
        apply(status);
        if (status.ok && status.state === "connected" && status.relay === false) void ensureRelayToken();
        if (status.ok && status.state === "connected") misses = 0;
        else if (status.state === "unavailable") misses = Math.min(misses + 1, 4);
        // Retry transient failures with capped backoff; recover immediately on focus/online/visibility.
        const delay = status.ok && status.state === "pending" ? 1500
          : status.state === "unavailable" ? Math.min(15000, 3000 * 2 ** Math.max(0, misses - 1))
          : 15000;
        timer = window.setTimeout(check, delay);
      });
    };
    const onMessage = (event: MessageEvent) => {
      const data = event.data as { source?: unknown; version?: unknown; event?: unknown } | null;
      if (event.source === window && event.origin === ORIGIN && data?.source === "anteroom-extension" && data.version === 1 && data.event === "ready") {
        markLiveBridge(window);
        check();
      }
    };
    const onVisible = () => { if (document.visibilityState === "visible") check(); };
    checkRef.current = check;
    check();
    window.addEventListener("focus", check);
    window.addEventListener("online", check);
    window.addEventListener("pageshow", check);
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("message", onMessage);
    return () => {
      active = false;
      if (checkRef.current === check) checkRef.current = null;
      window.clearTimeout(timer);
      window.removeEventListener("focus", check);
      window.removeEventListener("online", check);
      window.removeEventListener("pageshow", check);
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("message", onMessage);
    };
  }, [bridge, apply, account.id]);
  // While this tab is connected, it carries the seller's approved marketplace commands and reads to Chrome.
  useEffect(() => relayed ? startChromeRelay(bridge, relayed.split(","), () => versionRef.current) : undefined, [bridge, relayed]);
  const connect = useCallback(async () => {
    setBusy(true); setAttempted(true);
    try { apply(await bridge.connect()); checkRef.current?.(); } finally { setBusy(false); }
  }, [bridge, apply]);
  const disconnect = useCallback(async () => {
    setBusy(true);
    try { apply(await bridge.disconnect()); checkRef.current?.(); } finally { setBusy(false); }
  }, [bridge, apply]);
  const value = useMemo<ChromeBridge>(() => {
    const notice = chromeNotice(connection, attempted);
    const connected = connection?.ok === true && connection.state === "connected";
    return {
      connection, notice, connected, busy, connect, disconnect,
      pending: connection?.ok === true && connection.state === "pending",
      outdated: connected && notice.button === "Update Bridge",
    };
  }, [connection, attempted, busy, connect, disconnect]);
  return <ChromeBridgeContextProvider value={value}>{children}</ChromeBridgeContextProvider>;
}
