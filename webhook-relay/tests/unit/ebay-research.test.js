import assert from "node:assert/strict";
import { test } from "node:test";
import { ebayResearch } from "../../src/ebay.js";

function research(t, response) {
  t.mock.method(globalThis, "fetch", async url => String(url).endsWith("/oauth2/token")
    ? Response.json({ access_token: "test", expires_in: 3600 }) : response);
  return ebayResearch({ EBAY_ENV: "sandbox" }, { operation: "search" });
}

for (const status of [204, 205]) {
  test(`research preserves a bodyless ${status}`, async t => {
    const result = await research(t, new Response(null, { status }));
    assert.equal(result.status, status);
    assert.equal(result.body, null);
  });
}

test("research cancels discarded upstream errors without forwarding their contents", async t => {
  let cancelled = false;
  const stream = new ReadableStream({ cancel() { cancelled = true; } });
  const result = await research(t, new Response(stream, { status: 429 }));
  assert.equal(cancelled, true);
  assert.equal(result.status, 429);
  assert.deepEqual(await result.json(), { error: "eBay research unavailable" });
});
