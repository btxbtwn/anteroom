import { useRef, useState } from "react";
import type { ChromeBridge } from "../app/chromeBridge";
import { Popover, PopoverPopup } from "../components/ui/popover";

/** The account menu's Connect Anteroom Bridge button and its panel, on the workspace's one Bridge connection. */
export function ChromeConnection({ bridge }: { bridge: ChromeBridge }) {
  const { notice, connected, pending, busy, outdated } = bridge;
  const [expanded, setExpanded] = useState(outdated);
  const [prevOutdated, setPrevOutdated] = useState(outdated);
  const anchor = useRef<HTMLDivElement>(null);
  // An outdated Bridge keeps bugs the site already fixed; say so once without waiting for a click.
  if (outdated !== prevOutdated) {
    setPrevOutdated(outdated);
    if (outdated) setExpanded(true);
  }
  async function connect() {
    setExpanded(true);
    await bridge.connect();
  }
  return <div className="chrome-connection"><div ref={anchor} className="connection-controls">
    <button type="button" disabled={busy && !pending} onClick={() => connected || pending ? setExpanded(value => !value) : void connect()}>
      {busy && !pending ? "Connecting…" : notice.button}
    </button>
    {connected && <button type="button" className="subtle" disabled={busy} onClick={() => void bridge.disconnect()}>Disconnect</button>}
  </div>
  <Popover open={expanded} onOpenChange={(open, details) => {
    // The buttons beside the panel open and close it themselves.
    if (!open && details.reason === "outside-press" && details.event.target instanceof Node && anchor.current?.contains(details.event.target)) return;
    setExpanded(open);
  }}>
    <PopoverPopup anchor={anchor} align="end" sideOffset={8} width="md" touchBackdrop>
      <div className="connection-help" role="status">
        {notice.message.map(line => <p key={line}>{line}</p>)}
        {pending ? (
          <button type="button" className="connection-help-link" disabled={busy} onClick={() => void connect()}>
            Reopen approval window
          </button>
        ) : null}
        {notice.action ? (
          <a className="connection-help-link" href={notice.action.href} target="_blank" rel="noopener noreferrer">
            {notice.action.label}
          </a>
        ) : null}
      </div>
    </PopoverPopup>
  </Popover></div>;
}
