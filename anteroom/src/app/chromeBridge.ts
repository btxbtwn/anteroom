import { createContext, useContext } from "react";
import type { CloudConnection } from "../api/cloudExtension";

/** What the Connect Anteroom Extension button and its panel say for the Bridge's state. */
export interface ChromeBridgeNotice {
  button: string;
  message: string[];
  action?: { label: string; href: string };
}

/**
 * The web app's one connection to Anteroom Bridge in this Chrome. The signed-in
 * workspace owns it, so its status check and the relay that carries the seller's
 * marketplace commands keep running whichever page is open; the account menu and
 * Settings → Connections only read it and press its buttons.
 */
export interface ChromeBridge {
  /** The last status Chrome answered with; null until the first check returns. */
  connection: CloudConnection | null;
  notice: ChromeBridgeNotice;
  connected: boolean;
  pending: boolean;
  /** The installed Bridge lacks required capabilities and should be updated. */
  outdated: boolean;
  /** A Connect or Disconnect is waiting for Chrome. */
  busy: boolean;
  connect: () => Promise<void>;
  disconnect: () => Promise<void>;
}

const ChromeBridgeContext = createContext<ChromeBridge | null>(null);
export const ChromeBridgeContextProvider = ChromeBridgeContext.Provider;

/** The Bridge connection, or null where this app has none (the Mac app, the desktop workspace). */
export function useChromeBridge(): ChromeBridge | null {
  return useContext(ChromeBridgeContext);
}
