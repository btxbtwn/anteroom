import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { cloudExtension, markLiveBridge, type BrowserAccount, type CloudConnection } from "../api/cloudExtension";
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
    const check = () => { void bridge.status().catch(() => UNAVAILABLE).then(status => { if (active) apply(status); }); };
    const onMessage = (event: MessageEvent) => {
      const data = event.data as { source?: unknown; version?: unknown; event?: unknown } | null;
      if (event.source === window && event.origin === ORIGIN && data?.source === "anteroom-extension" && data.version === 1 && data.event === "ready") {
        markLiveBridge(window);
        check();
      }
    };
    check();
    window.addEventListener("focus", check);
    window.addEventListener("message", onMessage);
    return () => { active = false; window.removeEventListener("focus", check); window.removeEventListener("message", onMessage); };
  }, [bridge, apply]);
  useEffect(() => {
    let active = true;
    const interval = window.setInterval(() => {
      void bridge.status().catch(() => UNAVAILABLE).then(status => { if (active) apply(status); });
    }, connection?.state === "pending" ? 1500 : 15000);
    return () => { active = false; window.clearInterval(interval); };
  }, [bridge, apply, connection?.state]);
  // While this tab is connected, it carries the seller's approved marketplace commands and reads to Chrome.
  useEffect(() => relayed ? startChromeRelay(bridge, relayed.split(","), () => versionRef.current) : undefined, [bridge, relayed]);
  const connect = useCallback(async () => {
    setBusy(true); setAttempted(true);
    try { apply(await bridge.connect()); } finally { setBusy(false); }
  }, [bridge, apply]);
  const disconnect = useCallback(async () => {
    setBusy(true);
    try { apply(await bridge.disconnect()); } finally { setBusy(false); }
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
