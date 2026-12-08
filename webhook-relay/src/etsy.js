// Etsy calls that need the shared secret, which never leaves the relay:
// sign-in code exchange, refresh, shop lookup, and forwarding Anteroom's
// API calls with the app's x-api-key attached.

import { fetchWithDeadline, isTimeout, timeoutResponse } from "./deadline.js";

const ETSY_API = "https://api.etsy.com";
// Forwarded calls include listing image uploads, so they get longer.
const FORWARD_TIMEOUT_MS = 60_000;

// Listings (drafts, publish, delist), sales, and shop details. No shipping
// addresses or email.
export const ETSY_SCOPES = ["listings_r", "listings_w", "listings_d", "transactions_r", "shops_r"];

export function etsyConfigured(env) {
  return Boolean(env.ETSY_KEYSTRING && env.ETSY_SHARED_SECRET);
}

function apiKey(env) {
  return `${env.ETSY_KEYSTRING}:${env.ETSY_SHARED_SECRET}`;
}

export function etsyCallbackUrl(origin) {
  return `${origin}/oauth/etsy/callback`;
}

export function etsyAuthorizeUrl(env, { state, challenge, redirectUri }) {
  const url = new URL("https://www.etsy.com/oauth/connect");
  url.searchParams.set("response_type", "code");
  url.searchParams.set("client_id", env.ETSY_KEYSTRING);
  url.searchParams.set("redirect_uri", redirectUri);
  url.searchParams.set("scope", ETSY_SCOPES.join(" "));
  url.searchParams.set("state", state);
  url.searchParams.set("code_challenge", challenge);
  url.searchParams.set("code_challenge_method", "S256");
  return url.toString();
}

async function tokenRequest(env, params) {
  const response = await fetchWithDeadline("Etsy token request", `${ETSY_API}/v3/public/oauth/token`, {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded", "x-api-key": apiKey(env) },
    body: new URLSearchParams({ client_id: env.ETSY_KEYSTRING, ...params }).toString(),
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = Object.assign(
      new Error(`Etsy token request failed: ${response.status} ${body.error ?? ""}`.trim()),
      { status: response.status },
    );
    throw error;
  }
  return body;
}

export function etsyExchangeCode(env, { code, verifier, redirectUri }) {
  return tokenRequest(env, {
    grant_type: "authorization_code",
    code,
    code_verifier: verifier,
    redirect_uri: redirectUri,
  });
}

export function etsyRefresh(env, refreshToken) {
  return tokenRequest(env, { grant_type: "refresh_token", refresh_token: refreshToken });
}

// Etsy access tokens start with the numeric user ID: "12345678.abc...".
export function etsyUserIdFromToken(accessToken) {
  const match = /^(\d+)\./.exec(accessToken ?? "");
  return match ? match[1] : null;
}

export async function etsyShop(env, accessToken) {
  const userId = etsyUserIdFromToken(accessToken);
  if (!userId) throw new Error("Etsy token has no user ID");
  const response = await fetchWithDeadline("Etsy shop lookup", `${ETSY_API}/v3/application/users/${userId}/shops`, {
    headers: { authorization: `Bearer ${accessToken}`, "x-api-key": apiKey(env) },
  });
  if (!response.ok) throw new Error(`Etsy shop lookup failed: ${response.status}`);
  const body = await response.json();
  const shop = Array.isArray(body.results) ? body.results[0] : body;
  if (!shop?.shop_id) throw new Error("This Etsy account has no shop");
  return { userId, shopId: String(shop.shop_id), shopName: typeof shop.shop_name === "string" ? shop.shop_name : null };
}

const FORWARDED_REQUEST_HEADERS = ["content-type", "accept", "if-none-match"];
const QUOTA_HEADERS = ["x-limit-per-second", "x-remaining-this-second", "x-remaining-this-secon", "x-limit-per-day", "x-remaining-today"];
const FORWARDED_RESPONSE_HEADERS = ["content-type", "etag", ...QUOTA_HEADERS, "retry-after"];
export const ETSY_THROTTLE_SOURCE = "x-anteroom-etsy-throttle-source";
let nextQuotaSample = 0;

export function logEtsyQuota(source, status, headers) {
  const now = Date.now();
  if (status !== 429 && (status < 200 || status >= 300 || now < nextQuotaSample)) return;
  const quota = {};
  for (const name of [...QUOTA_HEADERS, "retry-after"]) {
    const value = headers.get(name);
    if (/^\d{1,10}$/.test(value ?? "")) quota[name] = Number(value);
  }
  if (status !== 429) {
    if (!QUOTA_HEADERS.some((name) => Object.hasOwn(quota, name))) return;
    nextQuotaSample = now + 60_000;
  }
  console.info({ event: "etsy_api_quota", source, status, ...quota });
}

// Forwards one call to api.etsy.com/v3/application/... with the app key.
export async function etsyForward(env, request, path, etsyToken) {
  const source = new URL(request.url);
  const target = new URL(`${ETSY_API}/v3/application/${path}`);
  target.search = source.search;
  const headers = new Headers({ authorization: `Bearer ${etsyToken}`, "x-api-key": apiKey(env) });
  for (const name of FORWARDED_REQUEST_HEADERS) {
    const value = request.headers.get(name);
    if (value) headers.set(name, value);
  }
  const hasBody = !["GET", "HEAD"].includes(request.method);
  let upstream;
  try {
    upstream = await fetchWithDeadline("Etsy API call", target, {
      method: request.method,
      redirect: "manual",
      headers,
      body: hasBody ? request.body : undefined,
    }, FORWARD_TIMEOUT_MS);
  } catch (error) {
    if (!isTimeout(error)) throw error;
    console.error("[ETSY]", error.message);
    return timeoutResponse("Etsy");
  }
  if (upstream.status >= 300 && upstream.status < 400 && upstream.status !== 304) {
    await upstream.body?.cancel?.().catch(() => {});
    return new Response(JSON.stringify({ error: "Etsy API unavailable" }), {
      status: 502,
      headers: { "content-type": "application/json", "cache-control": "no-store" },
    });
  }
  const responseHeaders = new Headers();
  for (const name of FORWARDED_RESPONSE_HEADERS) {
    const value = upstream.headers.get(name);
    if (value) responseHeaders.set(name, value);
  }
  if (upstream.status === 429) responseHeaders.set(ETSY_THROTTLE_SOURCE, "etsy");
  logEtsyQuota("etsy", upstream.status, responseHeaders);
  const responseBody = upstream.status === 204 || upstream.status === 304 ? null : upstream.body;
  return new Response(responseBody, { status: upstream.status, headers: responseHeaders });
}
