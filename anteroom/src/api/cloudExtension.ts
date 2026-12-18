/** Browser-local transport to Anteroom Bridge. Supabase sessions never cross it. */
import type { MarketplaceForm } from "./types";
import { HOSTED_ORIGIN as ORIGIN } from "../lib/macApp";
export interface CloudConnection {
  ok: boolean;
  state: "connected" | "disconnected" | "pending" | "unavailable";
  extensionVersion: string;
  supportedActions?: string[];
  /** Whether the Bridge background worker already holds a relay token for this account. */
  relay?: boolean;
}
export interface BrowserAccount { id: string; email: string }
/** A marketplace command the hosted API relays to this seller's Chrome. */
export interface RelayedCommand { type: string; job_id: string | null; message_id: string; payload: Record<string, unknown> }
export interface RelayedPhoto { id: string; mime_type: string; base64: string }
// How long each command may take in Chrome, a little past the server's own wait.
const COMMAND_TIMEOUT_MS: Record<string, number> = {
  "marketplace.promotion_check": 100_000, "marketplace.promote": 160_000, "marketplace.promotion_result": 30_000, "marketplace.like_events": 55_000,
  "marketplace.sales_history": 1_210_000,
  "marketplace.execute": 290_000, "marketplace.result": 75_000, "marketplace.delete": 100_000, "job.cancel": 10_000,
  "marketplace.sessions": 30_000, "marketplace.connect": 50_000,
  "marketplace.import.page": 130_000, "marketplace.import.listing": 130_000,
  "marketplace.buyer_inbox": 100_000, "marketplace.buyer_inbox.reply": 70_000,
  "marketplace.buyer_offer_action": 70_000,
};
const ERRORS: Record<string, string> = {
  not_connected: "Connect Chrome before loading the Poshmark form.",
  account_changed: "The browser connection changed. Connect Chrome and load the form again.",
  busy: "Chrome is busy with another listing action. Try again when it finishes.",
  signed_out: "Sign in to Poshmark in this Chrome profile, then load the form again.",
  challenge: "Open Poshmark in Chrome and finish its browser check, then try again.",
  rate_limited: "Poshmark asked you to wait. Try again later.",
  schema_drift: "Poshmark's form changed. Anteroom needs an update before showing it.",
};
/** What a Bridge may declare it runs for the hosted API: marketplace actions, each named read,
 * and checking the server's signed approval on every write. */
export const RELAY_CAPABILITIES = [
  "marketplace.actions", "marketplace.regions", "marketplace.sessions", "marketplace.sales_history",
  "marketplace.promotions", "marketplace.import", "marketplace.form.read",
  "marketplace.signed_approvals", "marketplace.signed_commands", "marketplace.buyer_inbox",
  "marketplace.buyer_offer_actions",
] as const;
const BRIDGE_ACTIONS: readonly string[] = ["poshmark.form.read", ...RELAY_CAPABILITIES, "marketplace.cloud_connect"];
/** The connection a Bridge reported, keeping only states and actions this page knows. */
function toConnection(data: Record<string, unknown>): CloudConnection {
  const state = data.state === "connected" || data.state === "disconnected" || data.state === "pending" ? data.state : "unavailable";
  return { ok: data.ok === true, state,
    extensionVersion: typeof data.extensionVersion === "string" ? data.extensionVersion.slice(0, 30) : "",
    supportedActions: Array.isArray(data.supportedActions) ? data.supportedActions.filter((item): item is string => typeof item === "string" && BRIDGE_ACTIONS.includes(item)) : [],
    ...(typeof data.relay === "boolean" ? { relay: data.relay } : {}) };
}
// Windows where a 0.2.112+ Bridge content script is active (either via its
// `ready` announcement or a `live: true` reply). Only on those windows can a
// bare `unavailable` without `live: true` come from a stale pre-0.2.112 script.
const liveBridgeChannels = new WeakSet<Window>();
export function markLiveBridge(channel: Window = window): void {
  liveBridgeChannels.add(channel);
}
export function cloudExtension(account: BrowserAccount, channel: Window = window) {
  function send(action: "status" | "connect" | "disconnect" | "poshmark_form" | "marketplace_command" | "cloud_session_connect" | "relay_token",
    listing?: Record<string, string | number | null>, relay?: { command: RelayedCommand; photos: RelayedPhoto[] },
    cloudSession?: { marketplace: "poshmark"; uploadToken: string; sellerRegion?: "CA" }, relayToken?: string): Promise<Record<string, unknown>> {
    if (channel.location.origin !== ORIGIN) return Promise.resolve({ ok: false, state: "unavailable", extensionVersion: "" });
    const requestId = crypto.randomUUID();
    return new Promise(resolve => {
      let fallback: Record<string, unknown> | null = null;
      const finish = (response: Record<string, unknown>) => {
        channel.clearTimeout(timer);
        channel.removeEventListener("message", listener);
        resolve(response);
      };
      const listener = (event: MessageEvent) => {
        const data = event.data;
        if (event.source !== channel || event.origin !== ORIGIN || data?.source !== "anteroom-extension" || data.version !== 1 || data.requestId !== requestId) return;
        const fromLiveBridge = data.live === true;
        if (fromLiveBridge) liveBridgeChannels.add(channel);
        let payload: Record<string, unknown>;
        let bareUnavailable = false;
        if (action === "cloud_session_connect") {
          payload = { ok: data.ok === true, state: data.state === "pending" ? "pending" : "unavailable", error: typeof data.error === "string" ? data.error : undefined };
          bareUnavailable = data.ok !== true && data.state !== "pending" && typeof data.error !== "string";
        } else if (action === "relay_token") {
          payload = { ok: data.ok === true, relay: data.relay === true };
        } else if (action === "poshmark_form") {
          payload = { ok: data.ok === true, form: data.form, error_code: data.error_code };
          bareUnavailable = data.ok !== true && data.error_code === "unavailable";
        } else if (action === "marketplace_command") {
          payload = { ok: data.ok === true, reply: data.reply, error_code: data.error_code };
          bareUnavailable = data.ok !== true && data.error_code === "unavailable";
        } else {
          const connection = toConnection(data);
          payload = { ...connection };
          bareUnavailable = !connection.ok && connection.state === "unavailable" && !connection.extensionVersion;
        }
        if (bareUnavailable && !fromLiveBridge && liveBridgeChannels.has(channel)) {
          // Ignore bare unavailable replies from an invalidated pre-0.2.112 content script
          // while a live 0.2.112+ Bridge is active on this window, preserving the operation deadline.
          fallback = payload;
          return;
        }
        finish(payload);
      };
      const timeout = relay ? COMMAND_TIMEOUT_MS[relay.command.type] ?? 10_000
        : action === "poshmark_form" ? 35000 : action === "relay_token" ? 5000 : 2000;
      const timer = channel.setTimeout(() => {
        finish(fallback ?? { ok: false, state: "unavailable", extensionVersion: "" });
      }, timeout);
      channel.addEventListener("message", listener);
      channel.postMessage({ source: "anteroom-cloud", version: 1, requestId, action, accountId: account.id,
        ...(action === "connect" || action === "cloud_session_connect" ? { email: account.email } : {}),
        ...(listing ? { listing } : {}), ...relay, ...cloudSession, ...(relayToken ? { token: relayToken } : {}) }, ORIGIN);
    });
  }
  const status = async () => toConnection(await send("status"));
  return {
    status, connect: async () => toConnection(await send("connect")),
    disconnect: async () => toConnection(await send("disconnect")),
    connectCloudSession: async (marketplace: "poshmark", uploadToken: string, sellerRegion?: "US" | "CA" | "GB" | "AU"): Promise<{ ok: boolean; state: "pending" | "unavailable"; error?: string }> => {
      const result = await send("cloud_session_connect", undefined, undefined, { marketplace, uploadToken, ...(sellerRegion === "CA" ? { sellerRegion } : {}) });
      return {
        ok: result.ok === true,
        state: result.state === "pending" ? "pending" : "unavailable",
        ...(typeof result.error === "string" ? { error: result.error } : {}),
      };
    },
    /** Hand the extension's background worker the scoped token that lets it relay without this tab. */
    setRelayToken: async (token: string): Promise<boolean> => {
      const result = await send("relay_token", undefined, undefined, undefined, token);
      return result.ok === true && result.relay === true;
    },
    /** Run one relayed command in Chrome. Returns the Bridge's reply, or a failure the server records as unconfirmed. */
    runMarketplaceCommand: async (command: RelayedCommand, photos: RelayedPhoto[]): Promise<Record<string, unknown>> => {
      const result = await send("marketplace_command", undefined, { command, photos });
      const reply = result.reply;
      if (result.ok && reply && typeof reply === "object" && !Array.isArray(reply)) return reply as Record<string, unknown>;
      // The Bridge refused the command before running it: nothing reached the marketplace.
      if (["invalid_input", "not_connected", "account_changed"].includes(String(result.error_code))) {
        return { ok: false, safe_to_retry: true, error: "Chrome refused this action before starting it. Reload Anteroom and try again.", error_code: "rejected" };
      }
      return { ok: false, error: "Chrome did not finish this action.", error_code: "uncertain" };
    },
    readPoshmarkForm: async (listing: Record<string, string | number | null>): Promise<MarketplaceForm> => {
      const connection = await status();
      if (!connection.ok || connection.state !== "connected") throw new Error(ERRORS.not_connected);
      if (!connection.supportedActions?.includes("poshmark.form.read")) throw new Error("Use Anteroom Bridge 0.2.39 or later. If you also use the local app, update Anteroom and use its Connect Chrome, then reload this page.");
      const result = await send("poshmark_form", listing);
      const form = result.form as MarketplaceForm | undefined;
      if (!result.ok || form?.marketplace !== "poshmark" || form.native !== true || !Array.isArray(form.fields)) {
        throw new Error(ERRORS[String(result.error_code)] || "Could not load the Poshmark form. Please try again.");
      }
      return form;
    },
  };
}
