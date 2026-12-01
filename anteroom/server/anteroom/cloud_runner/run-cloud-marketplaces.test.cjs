'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { executeMarketplaceOperation } = require('./marketplace-runner.cjs');

for (const [marketplace, cookieName, listingId] of [
  ['depop', 'access_token', 'seller-coat'],
  ['mercari', '_mwus', 'm123456'],
]) {
  for (const type of [
    'marketplace.verify_session', 'marketplace.sales_history', 'marketplace.import.page',
    'marketplace.execute', 'marketplace.delete', 'marketplace.promotion_check',
  ]) {
    test(`the cloud runner refuses ${marketplace} ${type} before any request`, async () => {
      const cookies = [{ name: cookieName, value: 'test-session', domain: `www.${marketplace}.com`, secure: true }];
      const outcome = await executeMarketplaceOperation({
        marketplace, cookies,
        command: { type, payload: { marketplace, listing_id: listingId, confirm: true } },
        httpFetch: () => assert.fail('Unexpected request'),
      });
      assert.deepEqual(outcome, {
        result: { ok: false, safe_to_retry: true, error_code: 'rejected', error: 'Unsupported cloud marketplace.' },
        cookies_changed: false, cookies,
      });
    });
  }
}
