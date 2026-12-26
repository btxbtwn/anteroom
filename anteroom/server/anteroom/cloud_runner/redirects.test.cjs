'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { buildCookieJar, createMarketplaceFetch } = require('./marketplace-runner.cjs');

test('five redirects may complete but a sixth fails without another request', async () => {
  for (const redirects of [5, 6]) {
    let calls = 0;
    const fetch = createMarketplaceFetch({
      jar: buildCookieJar([]),
      httpFetch: async () => ({
        status: ++calls <= redirects ? 302 : 200,
        headers: new Headers({ location: '/next' }),
      }),
    });
    const pending = fetch('https://poshmark.com/start');
    if (redirects === 5) assert.equal((await pending).status, 200);
    else await assert.rejects(pending, /Too many redirects/);
    assert.equal(calls, 6);
  }
});
