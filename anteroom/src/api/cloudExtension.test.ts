import { describe, expect, it } from "vitest";
import { RELAY_CAPABILITIES } from "../cloud/chromeRelay";
import { cloudExtension, markLiveBridge } from "./cloudExtension";
const ORIGIN = "https://myanteroom.com";
const ACCOUNT = { id: "11111111-1111-4111-8111-111111111111", email: "alice@example.com", access_token: "never-forward-this" };
function channel(origin = ORIGIN) {
  const listeners = new Set<(event: MessageEvent) => void>();
  const timers = new Map<number, () => void>();
  const delays: number[] = [];
  const sent: { data: Record<string, unknown>; origin: string }[] = [];
  const target = {
    location: { origin },
    addEventListener: (_name: string, callback: (event: MessageEvent) => void) => listeners.add(callback),
    removeEventListener: (_name: string, callback: (event: MessageEvent) => void) => listeners.delete(callback),
    setTimeout: (callback: () => void, ms = 0) => { const id = timers.size + 1; timers.set(id, callback); delays.push(ms); return id; },
    clearTimeout: (id: number) => timers.delete(id),
    postMessage: (data: Record<string, unknown>, origin: string) => sent.push({ data, origin }),
  } as unknown as Window;
  const reply = (overrides: Record<string, unknown> = {}) => {
    const event = { source: target, origin: ORIGIN, data: { source: "anteroom-extension", version: 1, requestId: sent[sent.length - 1]?.data.requestId,
      ok: true, state: "connected", extensionVersion: "0.2.38" }, ...overrides } as unknown as MessageEvent;
    for (const listener of listeners) listener(event);
  };
  return { target, sent, timers, delays, listeners, reply };
}

describe("cloud extension transport", () => {
  it("keeps buyer inbox and offer action capabilities in the hosted relay", () => {
    expect(RELAY_CAPABILITIES).toContain("marketplace.buyer_inbox");
    expect(RELAY_CAPABILITIES).toContain("marketplace.buyer_offer_actions");
  });

  it("sends only connection identity fields and correlates exact-origin replies", async () => {
    const c = channel(); const pending = cloudExtension(ACCOUNT, c.target).connect();
    expect(c.sent[0].origin).toBe(ORIGIN);
    expect(c.sent[0].data).toMatchObject({ action: "connect", accountId: ACCOUNT.id, email: ACCOUNT.email });
    expect(JSON.stringify(c.sent)).not.toContain("access_token");
    c.reply({ origin: "https://evil.example" });
    c.reply({ source: {} });
    c.reply({ data: { ...c.sent[0].data, source: "anteroom-extension", requestId: "wrong" } });
    expect(c.listeners.size).toBe(1);
    c.reply();
    await expect(pending).resolves.toMatchObject({ state: "connected", ok: true });
    expect(c.listeners.size).toBe(0); expect(c.timers.size).toBe(0);
  });
  it("omits email from routine status/disconnect messages and times out a missing extension", async () => {
    const c = channel(); const bridge = cloudExtension(ACCOUNT, c.target);
    const pending = bridge.status();
    expect(c.sent[0].data).not.toHaveProperty("email");
    for (const timer of c.timers.values()) timer();
    await expect(pending).resolves.toMatchObject({ state: "unavailable", ok: false });
    const disconnected = bridge.disconnect();
    expect(c.sent[c.sent.length - 1]?.data).not.toHaveProperty("email"); c.reply(); await disconnected;
  });
  it("keeps only the states and actions this page knows from a Bridge's status", async () => {
    const c = channel(); const pending = cloudExtension(ACCOUNT, c.target).status();
    c.reply({ data: { ...c.sent[0].data, source: "anteroom-extension", version: 1, ok: true, state: "hacked",
      extensionVersion: "x".repeat(50), supportedActions: ["marketplace.actions", "unknown", 7] } });
    await expect(pending).resolves.toEqual({ ok: true, state: "unavailable", extensionVersion: "x".repeat(30), supportedActions: ["marketplace.actions"] });
  });
  it("keeps every relay capability (including marketplace.form.read) from a Bridge's status", async () => {
    const c = channel(); const pending = cloudExtension(ACCOUNT, c.target).status();
    c.reply({ data: { ...c.sent[0].data, source: "anteroom-extension", version: 1, ok: true, state: "connected",
      extensionVersion: "0.2.99", supportedActions: [...RELAY_CAPABILITIES] } });
    await expect(pending).resolves.toEqual({
      ok: true, state: "connected", extensionVersion: "0.2.99", supportedActions: [...RELAY_CAPABILITIES],
    });
  });
  it("never opens the bridge from an unapproved origin", async () => {
    const c = channel("https://evil.example");
    await expect(cloudExtension(ACCOUNT, c.target).connect()).resolves.toMatchObject({ state: "unavailable" });
    expect(c.sent).toHaveLength(0);
  });
  it("lets a live Bridge reply beat a bare unavailable reply from an invalidated pre-update script", async () => {
    const c = channel();
    markLiveBridge(c.target);
    const pending = cloudExtension(ACCOUNT, c.target).status();
    c.reply({ data: { source: "anteroom-extension", version: 1, requestId: c.sent[0].data.requestId, ok: false, state: "unavailable", extensionVersion: "", supportedActions: [] } });
    c.reply({ data: { source: "anteroom-extension", version: 1, requestId: c.sent[0].data.requestId, live: true, ok: true, state: "connected", extensionVersion: "0.2.112", supportedActions: ["marketplace.actions"] } });
    await expect(pending).resolves.toEqual({ ok: true, state: "connected", extensionVersion: "0.2.112", supportedActions: ["marketplace.actions"] });
    expect(c.listeners.size).toBe(0);
    expect(c.timers.size).toBe(0);
  });
  it("falls back to a bare unavailable reply at the request deadline and keeps ignoring stale replies after one slow status", async () => {
    const c = channel();
    markLiveBridge(c.target);
    const pending = cloudExtension(ACCOUNT, c.target).status();
    c.reply({ data: { source: "anteroom-extension", version: 1, requestId: c.sent[0].data.requestId, ok: false, state: "unavailable", extensionVersion: "", supportedActions: [] } });
    expect(c.delays).toEqual([2000]);
    for (const timer of c.timers.values()) timer();
    await expect(pending).resolves.toEqual({ ok: false, state: "unavailable", extensionVersion: "", supportedActions: [] });

    // A subsequent status check must still ignore the stale script so the waking live Bridge wins.
    const next = cloudExtension(ACCOUNT, c.target).status();
    c.reply({ data: { source: "anteroom-extension", version: 1, requestId: c.sent[1].data.requestId, ok: false, state: "unavailable", extensionVersion: "", supportedActions: [] } });
    c.reply({ data: { source: "anteroom-extension", version: 1, requestId: c.sent[1].data.requestId, live: true, ok: true, state: "connected", extensionVersion: "0.2.112", supportedActions: ["marketplace.actions"] } });
    await expect(next).resolves.toEqual({ ok: true, state: "connected", extensionVersion: "0.2.112", supportedActions: ["marketplace.actions"] });
  });
  it("resolves immediately when a live Bridge itself reports unavailable on a long marketplace command", async () => {
    const c = channel();
    markLiveBridge(c.target);
    const pending = cloudExtension(ACCOUNT, c.target).runMarketplaceCommand(
      { type: "marketplace.sales_history", job_id: null, message_id: "a".repeat(32), payload: { request_id: "a".repeat(32) } },
      [],
    );
    c.reply({ data: { source: "anteroom-extension", version: 1, requestId: c.sent[0].data.requestId, live: true, ok: false, error_code: "unavailable" } });
    await expect(pending).resolves.toEqual({ ok: false, error: "Chrome did not finish this action.", error_code: "uncertain" });
    expect(c.timers.size).toBe(0);
    expect(c.listeners.size).toBe(0);
  });
  it("resolves immediately when no live Bridge is marked on the window", async () => {
    const c = channel();
    const pending = cloudExtension(ACCOUNT, c.target).runMarketplaceCommand(
      { type: "marketplace.execute", job_id: "job-1", message_id: "a".repeat(32), payload: { request_id: "a".repeat(32) } },
      [],
    );
    c.reply({ data: { source: "anteroom-extension", version: 1, requestId: c.sent[0].data.requestId, ok: false, error_code: "unavailable" } });
    await expect(pending).resolves.toEqual({ ok: false, error: "Chrome did not finish this action.", error_code: "uncertain" });
    expect(c.timers.size).toBe(0);
  });
  it("preserves the full command deadline when a stale pre-update script replies unavailable before a slow live write finishes", async () => {
    const c = channel();
    markLiveBridge(c.target);
    const pending = cloudExtension(ACCOUNT, c.target).runMarketplaceCommand(
      { type: "marketplace.execute", job_id: "job-1", message_id: "a".repeat(32), payload: { request_id: "a".repeat(32) } },
      [],
    );
    c.reply({ data: { source: "anteroom-extension", version: 1, requestId: c.sent[0].data.requestId, ok: false, error_code: "unavailable" } });
    // Must not start a shorter grace timer that would cut off a multi-second marketplace write.
    expect(c.delays).toEqual([290_000]);
    expect(c.timers.size).toBe(1);
    c.reply({ data: { source: "anteroom-extension", version: 1, requestId: c.sent[0].data.requestId, live: true, ok: true, reply: { ok: true, listing_id: "live-1" } } });
    await expect(pending).resolves.toEqual({ ok: true, listing_id: "live-1" });
    expect(c.timers.size).toBe(0);
    expect(c.listeners.size).toBe(0);
  });
});

describe("Poshmark form capability", () => {
  it("requires an approved connection and a reader capability before sending listing data", async () => {
    const c = channel(); const bridge = cloudExtension(ACCOUNT, c.target);
    const pending = bridge.readPoshmarkForm({ title: "Coat" });
    c.reply();
    await expect(pending).rejects.toThrow("0.2.39");
    expect(c.sent).toHaveLength(1);
    expect(c.sent[0].data).not.toHaveProperty("listing");
  });
  it("never retries reads, excludes the email/token and keeps diagnostics out of errors", async () => {
    const c = channel(); const bridge = cloudExtension(ACCOUNT, c.target);
    const pending = bridge.readPoshmarkForm({ title: "Coat", price: 42 });
    c.reply({ data: { source: "anteroom-extension", version: 1, requestId: c.sent[0].data.requestId, ok: true, state: "connected", supportedActions: ["poshmark.form.read"] } });
    // Let status() finish and the explicit reader request be posted.
    await new Promise(resolve => setTimeout(resolve, 0));
    expect(c.sent[1].data).toMatchObject({ action: "poshmark_form", listing: { title: "Coat", price: 42 } });
    expect(c.sent[1].data).not.toHaveProperty("email");
    expect(JSON.stringify(c.sent)).not.toContain("access_token");
    c.reply({ data: { source: "anteroom-extension", version: 1, requestId: c.sent[1].data.requestId, ok: false, error_code: "busy", error: "PRIVATE diagnostic" } });
    await expect(pending).rejects.toThrow("Chrome is busy");
    expect(c.sent).toHaveLength(2);
  });
});

describe("Marketplace cloud session connect capability", () => {
  it("posts Poshmark upload tokens without access_token", async () => {
    const marketplace = "poshmark";
    const c = channel();
    const bridge = cloudExtension(ACCOUNT, c.target);
    const token = `${ACCOUNT.id}.${"b".repeat(32)}`;
    const pending = bridge.connectCloudSession(marketplace, token);
    expect(c.sent[0].origin).toBe(ORIGIN);
    expect(c.sent[0].data).toMatchObject({
      action: "cloud_session_connect",
      accountId: ACCOUNT.id,
      email: ACCOUNT.email,
      marketplace,
      uploadToken: token,
    });
    expect(JSON.stringify(c.sent)).not.toContain("access_token");
    c.reply({ data: { source: "anteroom-extension", version: 1, requestId: c.sent[0].data.requestId, ok: true, state: "pending" } });
    await expect(pending).resolves.toEqual({ ok: true, state: "pending" });
  });

  it("surfaces unavailable error when the Bridge rejects or lacks cloud connect support", async () => {
    const c = channel();
    const bridge = cloudExtension(ACCOUNT, c.target);
    const token = `${ACCOUNT.id}.${"a".repeat(32)}`;
    const pending = bridge.connectCloudSession("poshmark", token);
    c.reply({
      data: {
        source: "anteroom-extension",
        version: 1,
        requestId: c.sent[0].data.requestId,
        ok: false,
        state: "unavailable",
        error: "Update Anteroom Bridge first.",
      },
    });
    await expect(pending).resolves.toEqual({ ok: false, state: "unavailable", error: "Update Anteroom Bridge first." });
  });
});
