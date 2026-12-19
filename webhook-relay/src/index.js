import { Directory } from "./directory.js";
import { resolveCorrelationId, withCorrelationHeader } from "./correlation.js";
import { CALL_TIMEOUT_MS } from "./deadline.js";
import {
  ebayAuthorizeUrl,
  ebayResearch,
  EBAY_FEATURE_SCOPES,
  ebayConfigured,
  ebayExchangeCode,
  isEbayKeyId,
  ebayPublicKey,
  ebayRefresh,
  ebayUser,
  ensureEbayDestination,
  ensureEbaySubscriptions,
  resolveEbayEnv,
} from "./ebay.js";
import {
  ETSY_THROTTLE_SOURCE,
  etsyAuthorizeUrl,
  etsyCallbackUrl,
  etsyConfigured,
  etsyExchangeCode,
  etsyForward,
  etsyRefresh,
  etsyShop,
  etsyUserIdFromToken,
  logEtsyQuota,
} from "./etsy.js";
import { extractEbayEvent, extractEtsyEvent } from "./extract.js";
import { parseResearchBody } from "./research_body.js";
import { Inbox } from "./inbox.js";
import { callbackPage, privacyPage } from "./pages.js";
import {
  ebayChallengeResponse,
  parseEbaySignatureHeader,
  pkceChallenge,
  randomToken,
  sha256Hex,
  timingSafeEqual,
  verifyEbaySignature,
  verifyEtsySignature,
} from "./verify.js";

export { Directory, Inbox };

const MAX_BODY_BYTES = 64 * 1024;
// eBay image search: an ~11 MB base64 image plus its JSON wrapper.
const MAX_RESEARCH_BODY_BYTES = 11_100_000;

function json(body, status = 200, extraHeaders = undefined) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json", "cache-control": "no-store", ...extraHeaders },
  });
}

function directory(env) {
  return env.DIRECTORY.get(env.DIRECTORY.idFromName("directory"));
}

function inbox(env, deviceId) {
  return env.INBOX.get(env.INBOX.idFromName(`device:${deviceId}`));
}

function ebayEndpoint(env, url) {
  return env.EBAY_ENDPOINT_URL || `${url.origin}/ebay`;
}

// Reads at most `limit` bytes, counting as it goes, so a chunked body with no
// Content-Length is cut off at the limit instead of buffered whole.
async function readBody(request, limit = MAX_BODY_BYTES) {
  const declared = Number(request.headers.get("content-length") ?? 0);
  if (declared > limit) return null;
  if (!request.body) return "";
  const reader = request.body.getReader();
  const chunks = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > limit) {
      await reader.cancel().catch(() => {});
      return null;
    }
    chunks.push(value);
  }
  const bytes = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return new TextDecoder().decode(bytes);
}

// Read a body into one bounded buffer without copying it through a string.
// Stops and cancels as soon as the limit is crossed, even on a chunked body.
async function readBytes(request, limit) {
  const declared = Number(request.headers.get("content-length") ?? 0);
  if (declared > limit) return null;
  if (!request.body) return new Uint8Array(0);
  const reader = request.body.getReader();
  let buffer = new Uint8Array(declared > 0 ? declared : Math.min(limit, 64 * 1024));
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    if (size + value.byteLength > limit) {
      await reader.cancel().catch(() => {});
      return null;
    }
    if (size + value.byteLength > buffer.length) {
      let capacity = buffer.length || 64 * 1024;
      while (capacity < size + value.byteLength) capacity = Math.min(limit, capacity * 2);
      const grown = new Uint8Array(capacity);
      grown.set(buffer.subarray(0, size));
      buffer = grown;
    }
    buffer.set(value, size);
    size += value.byteLength;
  }
  return buffer.subarray(0, size);
}

async function readJson(request, limit = MAX_BODY_BYTES) {
  const raw = await readBody(request, limit);
  if (raw === null) return { tooLarge: true, body: null };
  try {
    return { tooLarge: false, body: JSON.parse(raw) };
  } catch {
    return { tooLarge: false, body: null };
  }
}

// eBay stamps each delivery attempt with publishDate. A signed notification
// older than this is a replay, not a retry; one far in the future is bogus.
const EBAY_MAX_AGE_MS = 24 * 60 * 60 * 1000;
const EBAY_MAX_FUTURE_SKEW_MS = 5 * 60 * 1000;

function ebayNotificationAge(payload) {
  const stamp = payload?.notification?.publishDate ?? payload?.notification?.eventDate;
  const time = typeof stamp === "string" ? Date.parse(stamp) : Number.NaN;
  return Number.isFinite(time) ? Date.now() - time : null;
}

function bearer(request) {
  const header = request.headers.get("authorization") ?? "";
  return header.startsWith("Bearer ") ? header.slice(7).trim() : "";
}

async function ipRateLimited(request, limiter) {
  if (!limiter) return false;
  const { success } = await limiter.limit({ key: request.headers.get("cf-connecting-ip") ?? "unknown" });
  return !success;
}

function rateLimitResponse() {
  return json({ error: "too many requests" }, 429, { "retry-after": "60" });
}

// --- Marketplace webhooks -------------------------------------------------

async function handleEbayChallenge(env, url) {
  const challengeCode = url.searchParams.get("challenge_code");
  if (!challengeCode) return json({ error: "missing challenge_code" }, 400);
  if (!env.EBAY_VERIFICATION_TOKEN) return json({ error: "eBay is not configured" }, 503);
  const challengeResponse = await ebayChallengeResponse(
    challengeCode,
    env.EBAY_VERIFICATION_TOKEN,
    ebayEndpoint(env, url),
  );
  return json({ challengeResponse });
}

async function handleEbayNotification(request, env) {
  if (!ebayConfigured(env)) return json({ error: "eBay is not configured" }, 503);
  const header = parseEbaySignatureHeader(request.headers.get("x-ebay-signature"));
  if (!header || !isEbayKeyId(header.kid)) return json({ error: "bad signature header" }, 412);
  const rawBody = await readBody(request);
  if (rawBody === null) return json({ error: "body too large" }, 413);
  let publicKeyPem;
  try {
    publicKeyPem = await ebayPublicKey(env, header.kid, request.headers.get("cf-connecting-ip") ?? "unknown");
  } catch (error) {
    console.error("[EBAY]", error.message);
    if (error.rateLimited) return json({ error: "too many requests" }, 429);
    return json({ error: "could not fetch eBay public key" }, 500);
  }
  if (!(await verifyEbaySignature({ rawBody, signature: header.signature, publicKeyPem }))) {
    return json({ error: "signature mismatch" }, 412);
  }
  const payload = JSON.parse(rawBody);
  const event = extractEbayEvent(payload);
  if (!event) return json({ error: "unrecognised notification" }, 400);
  const age = ebayNotificationAge(payload);
  if (age === null) return json({ error: "notification has no date" }, 400);
  if (age > EBAY_MAX_AGE_MS) return json({ error: "notification is too old" }, 412);
  if (age < -EBAY_MAX_FUTURE_SKEW_MS) return json({ error: "notification date is in the future" }, 412);
  const userId = event.ids.userId?.[0];
  const dir = directory(env);
  const deviceId = userId ? await dir.deviceForAccount("ebay", userId) : null;
  if (!deviceId) {
    // Not one of our sellers (or eBay's portal test). Acknowledge so eBay stops retrying.
    console.log("[EBAY]", event.eventType, "for an unlinked account");
    return new Response(null, { status: 204 });
  }
  const box = inbox(env, deviceId);
  const { duplicate } = await box.add({ ...event, accountId: userId });
  // Keep the link until the event is durable so eBay can retry a failed write.
  if (event.eventType === "MARKETPLACE_ACCOUNT_DELETION") {
    if (!duplicate) await dir.unlink("ebay", userId, deviceId);
    else {
      // A retry can finish an interrupted unlink. Leave later sign-ins intact.
      const receivedAt = await box.firstReceivedAt(event.dedupeKey);
      if (receivedAt !== null) await dir.unlink("ebay", userId, deviceId, receivedAt);
    }
  }
  return new Response(null, { status: 204 });
}

async function handleEtsyWebhook(request, env) {
  if (!env.ETSY_WEBHOOK_SECRET) return json({ error: "Etsy webhooks are not configured" }, 503);
  const rawBody = await readBody(request);
  if (rawBody === null) return json({ error: "body too large" }, 413);
  const id = request.headers.get("webhook-id");
  const ok = await verifyEtsySignature({
    id,
    timestamp: request.headers.get("webhook-timestamp"),
    signatureHeader: request.headers.get("webhook-signature"),
    rawBody,
    secret: env.ETSY_WEBHOOK_SECRET,
    now: Date.now(),
  });
  if (!ok) return json({ error: "signature mismatch" }, 401);
  let payload;
  try {
    payload = JSON.parse(rawBody);
  } catch {
    return json({ error: "bad json" }, 400);
  }
  const event = extractEtsyEvent(payload, id);
  if (!event) return json({ error: "unrecognised event" }, 400);
  const shopId = event.ids.shop_id?.[0];
  const deviceId = shopId ? await directory(env).deviceForAccount("etsy", shopId) : null;
  if (!deviceId) {
    console.log("[ETSY]", event.eventType, "for an unlinked shop");
    return json({ ok: true });
  }
  await inbox(env, deviceId).add({ ...event, accountId: shopId });
  return json({ ok: true });
}

// --- Devices ----------------------------------------------------------------

function isHostedRegister(request, env) {
  const expected = env.HOSTED_REGISTER_SECRET;
  const presented = request.headers.get("x-anteroom-register-secret");
  return Boolean(expected && presented && timingSafeEqual(presented, expected));
}

async function handleRegister(request, env) {
  if (env.REGISTRATION_LIMITER && !isHostedRegister(request, env)) {
    const ip = request.headers.get("cf-connecting-ip") ?? "unknown";
    const { success } = await env.REGISTRATION_LIMITER.limit({ key: ip });
    if (!success) return json({ error: "too many registrations, try again in a minute" }, 429);
  }
  const deviceId = crypto.randomUUID();
  const token = randomToken();
  await directory(env).createDevice(deviceId, await sha256Hex(token));
  return json({ deviceId, token }, 201);
}

// --- Sign-in ------------------------------------------------------------------

// Where the approving browser goes back to: the Anteroom that started the
// sign-in on this computer, Anteroom on the web, or the iPhone app. The claim
// travels in that redirect, so it must never go anywhere else.
function allowedReturn(env, marketplace, value) {
  let target;
  try {
    target = new URL(value ?? "");
  } catch {
    return null;
  }
  if (target.username || target.password || target.search || target.hash) return null;
  if (target.href === "anteroom://marketplace-signin") return target.href;
  if (target.protocol === "http:" && ["127.0.0.1", "localhost"].includes(target.hostname)) {
    return target.pathname === `/api/marketplace-accounts/${marketplace}/finish` ? target.href : null;
  }
  const webOrigins = (env.ANTEROOM_WEB_ORIGINS ?? "").split(",").map((origin) => origin.trim()).filter(Boolean);
  return target.protocol === "https:" && target.pathname === "/" && webOrigins.includes(target.origin) ? target.href : null;
}

async function handleOAuthStart(env, deviceId, marketplace, url) {
  if (marketplace !== "ebay" && marketplace !== "etsy") return json({ error: "unknown marketplace" }, 404);
  const returnTo = allowedReturn(env, marketplace, url.searchParams.get("returnTo"));
  if (!returnTo) return json({ error: "Update Anteroom to connect this marketplace." }, 400);
  const expectedAccountId = url.searchParams.get("expectedAccountId")?.trim() || null;
  if (expectedAccountId && !/^[A-Za-z0-9._:-]{1,128}$/.test(expectedAccountId)) {
    return json({ error: "invalid expectedAccountId" }, 400);
  }
  const state = randomToken(24);
  if (marketplace === "ebay") {
    if (!ebayConfigured(env) || !env.EBAY_RUNAME) return json({ error: "eBay sign-in is not configured" }, 503);
    const features = (url.searchParams.get("features") || "").split(",").filter(Boolean);
    if (features.some((name) => !Object.hasOwn(EBAY_FEATURE_SCOPES, name))) return json({ error: "unknown eBay permission group" }, 400);
    await directory(env).startSession(state, deviceId, "ebay", returnTo, null, expectedAccountId);
    return json({ state, authorizeUrl: ebayAuthorizeUrl(env, state, features) });
  }
  if (marketplace === "etsy") {
    if (!etsyConfigured(env)) return json({ error: "Etsy sign-in is not configured" }, 503);
    const verifier = randomToken(48);
    await directory(env).startSession(state, deviceId, "etsy", returnTo, verifier, expectedAccountId);
    const authorizeUrl = etsyAuthorizeUrl(env, {
      state,
      challenge: await pkceChallenge(verifier),
      redirectUri: etsyCallbackUrl(url.origin),
    });
    return json({ state, authorizeUrl });
  }
}

function tokenSet(body) {
  return {
    accessToken: body.access_token,
    refreshToken: body.refresh_token ?? null,
    expiresIn: body.expires_in ?? null,
    refreshTokenExpiresIn: body.refresh_token_expires_in ?? null,
  };
}

async function ensureEbaySaleNotifications(env, url, accessToken, signal) {
  const destinationId = await ensureEbayDestination(env, ebayEndpoint(env, url), signal);
  await ensureEbaySubscriptions(env, accessToken, destinationId, signal);
}

async function completeEbay(env, url, code) {
  const tokens = await ebayExchangeCode(env, code);
  const user = await ebayUser(env, tokens.access_token);
  const warnings = [];
  try {
    await ensureEbaySaleNotifications(env, url, tokens.access_token);
  } catch (error) {
    console.error("[EBAY] subscription", error.message);
    warnings.push("Sale notifications could not be turned on yet; Anteroom will retry.");
  }
  return {
    accountId: user.userId,
    label: user.username,
    result: { marketplace: "ebay", accountId: user.userId, username: user.username, tokens: tokenSet(tokens), warnings },
  };
}

async function completeEtsy(env, url, code, verifier) {
  const tokens = await etsyExchangeCode(env, { code, verifier, redirectUri: etsyCallbackUrl(url.origin) });
  const shop = await etsyShop(env, tokens.access_token);
  return {
    accountId: shop.shopId,
    label: shop.shopName,
    userId: shop.userId,
    result: {
      marketplace: "etsy",
      accountId: shop.shopId,
      shopName: shop.shopName,
      userId: shop.userId,
      tokens: tokenSet(tokens),
      warnings: [],
    },
  };
}

async function handleOAuthCallback(env, marketplace, url) {
  const state = url.searchParams.get("state") ?? "";
  const dir = directory(env);
  const session = state ? await dir.session(state) : null;
  const name = marketplace === "ebay" ? "eBay" : "Etsy";
  if (!session || session.marketplace !== marketplace || session.done) {
    return callbackPage({ ok: false, title: "This sign-in link has expired", detail: `Start again from Anteroom's Connections settings.` }, 400);
  }
  const code = url.searchParams.get("code");
  if (!code) {
    const reason = url.searchParams.get("error_description") || url.searchParams.get("error") || "The sign-in was cancelled.";
    await dir.finishSession(state, { marketplace, error: reason });
    return callbackPage({ ok: false, title: `${name} was not connected`, detail: reason }, 400);
  }
  try {
    const done =
      marketplace === "ebay"
        ? await completeEbay(env, url, code)
        : await completeEtsy(env, url, code, session.verifier);
    if (session.expectedAccountId && String(done.accountId) !== String(session.expectedAccountId)) {
      const reason = `Signed in to a different ${name} account. Sign in with the connected ${name} account, or disconnect it first.`;
      await dir.finishSession(state, { marketplace, error: reason, errorCode: "account_mismatch" });
      return callbackPage({ ok: false, title: `${name} was not connected`, detail: reason }, 409);
    }
    const link = [{ marketplace, accountId: done.accountId, label: done.label, ...(done.userId ? { etsyUserId: done.userId } : {}) }];
    if (done.userId) link.push({ marketplace: "etsy-user", accountId: done.userId, label: done.label });
    const claim = randomToken(24);
    await dir.finishSession(state, { link, result: done.result }, await sha256Hex(claim));
    const back = new URL(session.returnTo);
    back.search = new URLSearchParams({ marketplace, state, claim }).toString();
    return new Response(null, {
      status: 303,
      headers: { location: back.href, "cache-control": "no-store", "referrer-policy": "no-referrer" },
    });
  } catch (error) {
    console.error(`[${name.toUpperCase()}] sign-in`, error.message);
    await dir.finishSession(state, { marketplace, error: `${name} sign-in failed. Try again.` });
    return callbackPage({ ok: false, title: `${name} was not connected`, detail: "Something went wrong finishing the sign-in. Try again from Anteroom." }, 502);
  }
}

// The app's secret refreshes only accounts that signed in through this device,
// so a refresh token on its own is not enough to mint access tokens. Anteroom
// answers 401 by asking the seller to sign in again, which relinks the account.
async function handleOAuthRefresh(request, env, url, deviceId, marketplace, ctx) {
  const { tooLarge, body } = await readJson(request);
  if (tooLarge) return json({ error: "body too large" }, 413);
  const refreshToken = typeof body?.refreshToken === "string" ? body.refreshToken : "";
  if (!refreshToken) return json({ error: "refreshToken is required" }, 400);
  const notLinked = () => json({ error: "sign in again" }, 401);
  const linked = async (kind, accountId) =>
    Boolean(accountId) && (await directory(env).deviceForAccount(kind, accountId)) === deviceId;
  try {
    if (marketplace === "ebay") {
      if (!ebayConfigured(env)) return json({ error: "eBay is not configured" }, 503);
      const accounts = await directory(env).accountsForDevice(deviceId);
      if (!accounts.some((account) => account.marketplace === "ebay")) return notLinked();
      // eBay refresh tokens are opaque and are not rotated: refresh, then check whose they are.
      const tokens = await ebayRefresh(env, refreshToken);
      const user = await ebayUser(env, tokens.access_token);
      if (!(await linked("ebay", user.userId))) return notLinked();
      const signal = AbortSignal.timeout(CALL_TIMEOUT_MS);
      ctx.waitUntil(ensureEbaySaleNotifications(env, url, tokens.access_token, signal).catch(() => {
        console.error("[EBAY] sale notification setup failed after refresh");
      }));
      return json({ tokens: tokenSet(tokens) });
    }
    if (marketplace === "etsy") {
      if (!etsyConfigured(env)) return json({ error: "Etsy is not configured" }, 503);
      // Etsy tokens start with the user ID, and Etsy rotates refresh tokens:
      // check before spending one, and again on what comes back.
      const user = etsyUserIdFromToken(refreshToken);
      if (!(await linked("etsy-user", user))) return notLinked();
      const tokens = await etsyRefresh(env, refreshToken);
      if (etsyUserIdFromToken(tokens.access_token) !== user) return notLinked();
      return json({ tokens: tokenSet(tokens) });
    }
  } catch (error) {
    // 400/401 from the marketplace means the seller has to sign in again.
    const status = error.status === 400 || error.status === 401 ? 401 : 502;
    return json({ error: status === 401 ? "sign in again" : "marketplace unavailable" }, status);
  }
  return json({ error: "unknown marketplace" }, 404);
}

async function handleEtsyProxy(request, env, deviceId, path) {
  if (!etsyConfigured(env)) return json({ error: "Etsy is not configured" }, 503);
  const header = request.headers.get("x-etsy-authorization") ?? "";
  const etsyToken = header.startsWith("Bearer ") ? header.slice(7).trim() : "";
  const etsyUser = etsyUserIdFromToken(etsyToken);
  if (!etsyUser) return json({ error: "X-Etsy-Authorization: Bearer <Etsy token> is required" }, 400);
  // Only accounts that signed in through this device may use the app key here.
  if ((await directory(env).deviceForAccount("etsy-user", etsyUser)) !== deviceId) {
    return json({ error: "this Etsy account is not linked to this device" }, 403);
  }
  if (!/^[A-Za-z0-9_\-/.]+$/.test(path) || path.includes("..")) return json({ error: "bad path" }, 400);
  if (env.ETSY_PROXY_LIMITER) {
    const { success } = await env.ETSY_PROXY_LIMITER.limit({ key: deviceId });
    if (!success) {
      const response = json({ error: "too many Etsy requests, try again shortly" }, 429,
        { "retry-after": "5", [ETSY_THROTTLE_SOURCE]: "relay" });
      logEtsyQuota("relay", 429, response.headers);
      return response;
    }
  }
  return etsyForward(env, request, path, etsyToken);
}

// --- Studio ---------------------------------------------------------------

function oauthResultResponse(outcome) {
  if (outcome.status === "unauthorized") return json({ error: "unauthorized" }, 401);
  if (outcome.status === "pending") return json({ status: "pending" }, 202);
  if (outcome.status === "unknown") return json({ status: "unknown" }, 404);
  if (outcome.status === "refused") return json({ error: "this sign-in was not confirmed" }, 403);
  return json({ status: "done", ...outcome.result });
}

async function handleStudio(request, env, url, deviceId, ctx) {
  const box = inbox(env, deviceId);
  const { pathname } = url;
  if (pathname === "/studio/ebay/research" && request.method === "POST") {
    if (!ebayConfigured(env)) return json({ error: "eBay is not configured" }, 503);
    const accounts = await directory(env).accountsForDevice(deviceId);
    if (!accounts.some((account) => account.marketplace === "ebay")) return json({ error: "connect eBay first" }, 403);
    if (env.EBAY_RESEARCH_LIMITER) {
      const { success } = await env.EBAY_RESEARCH_LIMITER.limit({ key: deviceId });
      if (!success) {
        return json({ error: "too many research requests, try again in a minute" }, 429, { "retry-after": "60" });
      }
    }
    const body = await readBytes(request, MAX_RESEARCH_BODY_BYTES);
    if (body === null) return json({ error: "image too large" }, 413);
    let parsed;
    try { parsed = parseResearchBody(body); } catch { return json({ error: "invalid research request" }, 400); }
    return ebayResearch(env, parsed.input, parsed.imageBytes);
  }
  if (pathname === "/studio/stream") {
    if (request.headers.get("upgrade") !== "websocket") return json({ error: "expected websocket" }, 426);
    return box.fetch(request);
  }
  if (pathname === "/studio/events" && request.method === "GET") {
    const after = Number(url.searchParams.get("after") ?? 0) || 0;
    const limit = Number(url.searchParams.get("limit") ?? 200) || 200;
    return json({ events: await box.list(after, limit) });
  }
  if (pathname === "/studio/ack" && request.method === "POST") {
    const { tooLarge, body } = await readJson(request);
    if (tooLarge) return json({ error: "body too large" }, 413);
    if (!Number.isInteger(body?.through)) return json({ error: "through must be an integer" }, 400);
    return json({ pending: await box.ack(body.through) });
  }
  if (pathname === "/studio/accounts" && request.method === "GET") {
    const accounts = (await directory(env).accountsForDevice(deviceId)).filter((a) => a.marketplace !== "etsy-user");
    return json({ accounts });
  }
  const unlink = /^\/studio\/accounts\/(ebay|etsy)\/([A-Za-z0-9._:-]{1,128})$/.exec(pathname);
  if (unlink && request.method === "DELETE") {
    await directory(env).unlink(unlink[1], unlink[2], deviceId);
    return json({ ok: true });
  }
  if (pathname === "/studio/device" && request.method === "DELETE") {
    await directory(env).deleteDevice(deviceId);
    await box.clear();
    return json({ ok: true });
  }
  const start = /^\/studio\/oauth\/(ebay|etsy)\/start$/.exec(pathname);
  if (start && request.method === "POST") {
    if (await ipRateLimited(request, env.OAUTH_START_LIMITER)) return rateLimitResponse();
    return handleOAuthStart(env, deviceId, start[1], url);
  }
  const refresh = /^\/studio\/oauth\/(ebay|etsy)\/refresh$/.exec(pathname);
  if (refresh && request.method === "POST") return handleOAuthRefresh(request, env, url, deviceId, refresh[1], ctx);
  if (pathname.startsWith("/studio/etsy/v3/application/")) {
    return handleEtsyProxy(request, env, deviceId, pathname.slice("/studio/etsy/v3/application/".length));
  }
  return json({ error: "not found" }, 404);
}

async function routeRequest(request, env, ctx) {
  const url = new URL(request.url);
  const { pathname } = url;
  if (pathname === "/" || pathname === "/health") return json({ ok: true, ebayEnv: resolveEbayEnv(env) });
  if (pathname === "/privacy") return privacyPage();
  if (pathname === "/ebay") {
    if (request.method === "GET") return handleEbayChallenge(env, url);
    if (request.method === "POST") return handleEbayNotification(request, env);
  }
  if (pathname === "/etsy" && request.method === "POST") return handleEtsyWebhook(request, env);
  const callback = /^\/oauth\/(ebay|etsy)\/callback$/.exec(pathname);
  if (callback && request.method === "GET") {
    if (await ipRateLimited(request, env.OAUTH_CALLBACK_LIMITER)) return rateLimitResponse();
    return handleOAuthCallback(env, callback[1], url);
  }
  if (pathname === "/devices" && request.method === "POST") return handleRegister(request, env);
  if (pathname === "/studio/oauth/result" && request.method === "GET") {
    const token = bearer(request);
    if (!token) return json({ error: "unauthorized" }, 401);
    if (await ipRateLimited(request, env.STUDIO_AUTH_LIMITER)) return rateLimitResponse();
    const state = url.searchParams.get("state") ?? "";
    const claim = url.searchParams.get("claim");
    const outcome = await directory(env).takeResultForToken(
      await sha256Hex(token),
      state,
      claim ? await sha256Hex(claim) : null,
    );
    return oauthResultResponse(outcome);
  }
  if (pathname.startsWith("/studio/")) {
    const token = bearer(request);
    if (!token) return json({ error: "unauthorized" }, 401);
    // The Directory lookup decides whether the bearer is valid, so bound lookups here.
    if (await ipRateLimited(request, env.STUDIO_AUTH_LIMITER)) return rateLimitResponse();
    const deviceId = await directory(env).deviceForToken(await sha256Hex(token));
    if (!deviceId) return json({ error: "unauthorized" }, 401);
    return handleStudio(request, env, url, deviceId, ctx);
  }
  return json({ error: "not found" }, 404);
}

export default {
  async fetch(request, env, ctx) {
    const cid = resolveCorrelationId(request, randomToken);
    const response = await routeRequest(request, env, ctx);
    return withCorrelationHeader(response, cid);
  },
};
