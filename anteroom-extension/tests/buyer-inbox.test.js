const test = require('node:test');
const assert = require('node:assert/strict');
const { loadWorker } = require('./worker-context');
const protocol = require('../cloud-marketplace-protocol');
const plain = value => JSON.parse(JSON.stringify(value));

test('relayed buyer inbox reads and confirmed replies stay bounded', () => {
  const messageId = 'a'.repeat(32);
  const read = { type: 'marketplace.buyer_inbox', job_id: null, message_id: messageId,
    payload: { request_id: messageId, marketplace: 'poshmark', seller_region: 'CA' } };
  assert.ok(protocol.command(read));
  assert.equal(protocol.command({ ...read, payload: { ...read.payload, marketplace: 'ebay' } }), null);
  assert.equal(protocol.command({ ...read, payload: { ...read.payload, url: 'https://example.com' } }), null);
  const reply = { type: 'marketplace.buyer_inbox.reply', job_id: 'reply-1', message_id: messageId,
    payload: { request_id: messageId, job_id: 'reply-1', marketplace: 'poshmark', action: 'buyer_inbox_reply',
      listing_id: 'a'.repeat(24), thread_id: 'thread-1', message: 'Still available', confirm: true,
      client_request_id: 'client-1' } };
  assert.ok(protocol.command(reply));
  assert.equal(protocol.command({ ...reply, payload: { ...reply.payload, confirm: false } }), null);
  assert.equal(protocol.command({ ...reply, job_id: null }), null);
  assert.equal(protocol.command({ ...reply, payload: { ...reply.payload, message: 'x'.repeat(4001) } }), null);
  const offerAction = {
    type: 'marketplace.buyer_offer_action', job_id: 'offer-1', message_id: messageId,
    payload: {
      request_id: messageId, job_id: 'offer-1', marketplace: 'poshmark',
      action: 'buyer_offer_action', decision: 'counter', listing_id: 'a'.repeat(24),
      thread_id: 'thread-1', offer_id: 'offer-9', offer_message_id: 'offer-offer-9',
      offer_amount_cents: 2000, counter_amount_cents: 3000, currency: 'USD',
      confirm: true, client_request_id: 'client-1',
    },
  };
  assert.ok(protocol.command(offerAction));
  assert.equal(protocol.command({ ...offerAction, payload: { ...offerAction.payload, confirm: false } }), null);
  assert.equal(protocol.command({ ...offerAction, payload: { ...offerAction.payload, decision: 'counter', counter_amount_cents: 0 } }), null);
  assert.equal(protocol.command({ ...offerAction, payload: { ...offerAction.payload, decision: 'accept', counter_amount_cents: 3000 } }), null);
  assert.equal(protocol.command({ ...offerAction, payload: { ...offerAction.payload, marketplace: 'etsy' } }), null);
});

test('buyer inbox normalizes messages and offers without dropping seller-scoped data', () => {
  const c = loadWorker();
  const threads = c.buyerInboxThreads({
    threads: [{
      id: 'thread-1', buyer: { username: 'Ada' }, listing: { id: 'a'.repeat(24), title: 'Wool coat' },
      messages: [
        { id: 'm-1', body: 'Is this available?', created_at: '2026-12-17T11:00:00Z', unread: true },
        { id: 'm-2', from_buyer: false, body: 'Yes!', created_at: '2026-12-17T11:01:00Z' },
      ],
    }],
    offers: [{
      id: 'offer-1', listing: { id: 'a'.repeat(24), title: 'Wool coat' }, buyer: { username: 'Ada' },
      amount: { val: '20.00', currency_code: 'USD' }, created_at: '2026-12-17T11:05:00Z',
    }],
  }, 'poshmark');
  assert.equal(threads.length, 2);
  assert.equal(threads[0].buyer, 'Ada');
  assert.deepEqual(threads[0].messages.map(m => m.id), ['m-1', 'm-2']);
  assert.equal(threads[0].messages[0].unread, true);
  assert.equal(threads[1].messages[0].kind, 'offer');
  assert.equal(threads[1].messages[0].offer_amount_cents, 2000);
  assert.equal(threads[1].messages[0].currency, 'USD');
});

test('buyer inbox reply refuses without explicit confirmation', async () => {
  const c = loadWorker();
  const result = await c.replyMarketplaceBuyerInbox({
    marketplace: 'poshmark', thread_id: 'thread-1', message: 'Hello', confirm: false,
  });
  assert.deepEqual(plain(result), { ok: false, error_code: 'rejected' });
});

test('buyer inbox reply sends once through the marketplace session with confirmation', async () => {
  const c = loadWorker();
  const calls = [];
  c.poshmarkOrigin = () => 'https://poshmark.com';
  c.poshmarkCsrf = async () => 'csrf';
  c.poshmarkClient = () => ({
    call: async (method, path, body, options) => {
      calls.push({ method, path, body, options });
      return { id: 'sent-1' };
    },
  });
  const result = await c.replyMarketplaceBuyerInbox({
    marketplace: 'poshmark', thread_id: 'thread-1', message: 'Still available', confirm: true,
  });
  assert.deepEqual(plain(result), { ok: true, external_message_id: 'sent-1' });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].method, 'POST');
  assert.equal(calls[0].body.body, 'Still available');
  assert.equal(calls[0].options.retry, false);
});

test('buyer inbox capture returns fixed error codes and never marketplace text', async () => {
  const c = loadWorker();
  c.poshmarkAccount = async () => { throw c.marketplaceError('secret seller text', { code: 'signed_out' }); };
  const result = await c.buyerInboxResult(() => c.readMarketplaceBuyerInbox({ marketplace: 'poshmark' }));
  assert.deepEqual(plain(result), { ok: false, error_code: 'signed_out' });
  assert.equal(JSON.stringify(result).includes('secret'), false);
});

test('buyer offer actions require confirmation and send once through the marketplace', async () => {
  const c = loadWorker();
  const rejected = await c.actMarketplaceBuyerOffer({
    marketplace: 'poshmark', decision: 'accept', offer_id: 'offer-9', currency: 'USD', confirm: false,
  });
  assert.deepEqual(plain(rejected), { ok: false, error_code: 'rejected' });

  const calls = [];
  c.poshmarkOrigin = () => 'https://poshmark.com';
  c.poshmarkCsrf = async () => 'csrf';
  c.poshmarkClient = () => ({
    call: async (method, path, body, options) => {
      calls.push({ method, path, body, options });
      return { id: 'offer-9' };
    },
  });
  const accepted = await c.actMarketplaceBuyerOffer({
    marketplace: 'poshmark', decision: 'accept', offer_id: 'offer-9', currency: 'USD', confirm: true,
  });
  assert.deepEqual(plain(accepted), { ok: true, external_receipt_id: 'offer-9' });
  assert.equal(calls[0].method, 'POST');
  assert.equal(calls[0].path, '/vm-rest/offers/offer-9/accept');
  assert.equal(calls[0].options.retry, false);

  const fetched = [];
  c.marketplaceFetch = async (url, options) => {
    fetched.push({ url, options });
    return { data: { offer_id: 'offer-8' } };
  };
  const countered = await c.actMarketplaceBuyerOffer({
    marketplace: 'depop', decision: 'counter', offer_id: 'offer-8', offer_amount_cents: 2000,
    counter_amount_cents: 3000, currency: 'USD', confirm: true,
  });
  assert.deepEqual(plain(countered), { ok: true, external_receipt_id: 'offer-8' });
  assert.equal(fetched[0].options.method, 'POST');
  assert.equal(fetched[0].options.retry, false);
  assert.match(fetched[0].url, /offers\/offer-8\/counter\/$/);
  assert.equal(JSON.parse(fetched[0].options.body).counter_amount_cents, 3000);
});
