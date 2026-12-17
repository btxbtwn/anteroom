import assert from "node:assert/strict";
import test from "node:test";

import { ebayAuthorizeUrl, resolveEbayEnv } from "../../src/ebay.js";

test("resolveEbayEnv defaults to production when unset and accepts sandbox", () => {
  assert.equal(resolveEbayEnv({}), "production");
  assert.equal(resolveEbayEnv({ EBAY_ENV: "production" }), "production");
  assert.equal(resolveEbayEnv({ EBAY_ENV: "sandbox" }), "sandbox");
  assert.equal(resolveEbayEnv({ EBAY_ENV: " SANDBOX " }), "sandbox");
});

test("resolveEbayEnv and hosts() fail closed on unknown EBAY_ENV", () => {
  for (const bad of ["", "staging", "prod", "sandbox2"]) {
    assert.throws(() => resolveEbayEnv({ EBAY_ENV: bad }), /Invalid EBAY_ENV/);
    assert.throws(
      () =>
        ebayAuthorizeUrl(
          { EBAY_ENV: bad, EBAY_CLIENT_ID: "cid", EBAY_RUNAME: "ru" },
          "state-1",
          [],
        ),
      /Invalid EBAY_ENV/,
    );
  }
});

test("ebayAuthorizeUrl routes to auth.sandbox.ebay.com in sandbox mode", () => {
  const url = ebayAuthorizeUrl(
    { EBAY_ENV: "sandbox", EBAY_CLIENT_ID: "cid", EBAY_RUNAME: "ru" },
    "state-1",
    [],
  );
  assert.ok(url.startsWith("https://auth.sandbox.ebay.com/oauth2/authorize?"));
});
