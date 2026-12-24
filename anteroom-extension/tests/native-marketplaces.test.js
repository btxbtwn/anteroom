const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const { loadWorker, call, reply } = require('./worker-context');
const MERCARI = 'https://www.mercari.com/sell/draft/testDraft/';

function setup(platform = 'mercari') {
  const context = loadWorker();
  const stored = {};
  const actions = [];
  const replies = [];
  let url = MERCARI;
  let documentId = 0;
  context.chrome.storage.local.get = async key => ({ [key]: stored[key] });
  context.chrome.storage.local.set = async values => Object.assign(stored, values);
  context.chrome.tabs = {
    create: async options => { url = options.url; return { id: 4, url, status: 'complete' }; },
    get: async () => ({ id: 4, url, status: 'complete' }),
    update: async (_id, options) => { url = options.url; documentId++; return { id: 4, url, status: 'complete' }; },
  };
  context.chrome.scripting = { executeScript: async ({ args }) => {
    const [, action] = args;
    actions.push(action);
    if (action === 'find_draft') url = MERCARI;
    if (action === 'publish') url = 'https://www.mercari.com/us/item/m123456789/';
    return [{ result: action === 'inspect' ? { title: 'Test', description: 'Test description', price: '12.00', url, document_id: String(documentId) }
      : action === 'posh_read' ? { status: 'user_draft', price: 12, title: 'Test', description: 'Test description' }
      : { ok: true, url } }];
  } };
  context.sendBrowserResult = (_msg, reply) => replies.push(reply);
  const payload = { operation_id: 'abc123', marketplace: platform, action: 'save_draft', draft_url: url,
    listing: { title: 'Test', description: 'Test description', price: 12 }, confirm: false };
  return { context, stored, actions, replies, msg: { type: 'marketplace.execute', job_id: 'abc123', payload } };
}

test('native links accept only the correct marketplace and durable draft route', () => {
  const c = loadWorker();
  assert.equal(call(c, 'nativeDraftUrl', 'mercari', MERCARI), MERCARI);
  for (const url of ['https://poshmark.com/edit-listing/6adc371572e62463d992ffef', 'https://www.mercari.com.evil/sell/draft/testDraft/']) {
    assert.equal(call(c, 'nativeDraftUrl', 'mercari', url), '');
  }
  assert.equal(call(c, 'nativeDraftUrl', 'poshmark', 'https://poshmark.com/edit-listing/6adc371572e62463d992ffef'), 'https://poshmark.com/edit-listing/6adc371572e62463d992ffef');
});

test('an interrupted worker is never replayed, and checking a result does no page work', async () => {
  const s = setup();
  s.stored.native_operation_abc123 = { finished: false };
  await s.context.handleNativeMarketplaceMessage(s.msg);
  assert.equal(s.replies[0].ok, false);
  assert.equal(s.replies[0].safe_to_retry, false);
  assert.equal(s.replies[0].error_code, 'uncertain');
  s.msg.type = 'marketplace.result';
  await s.context.handleNativeMarketplaceMessage(s.msg);
  assert.equal(s.replies[1].finished, false);
  assert.equal(s.actions.length, 0);
});

test('a finished Depop publish without a link reads the public product URL', async () => {
  const s = setup('depop');
  const draft = 'https://www.depop.com/sellinghub/drafts/edit/123456/';
  s.stored.native_operation_abc123 = {
    finished: true, publish_job_id: 'job-1',
    context: { marketplace: 'depop', action: 'publish', draft_url: draft },
    result: { ok: true, state: 'published', draft_url: draft },
  };
  s.context.chrome.cookies = { get: async () => ({ value: 'private-session' }) };
  s.context.fetch = async url => {
    const { pathname } = new URL(url);
    if (pathname === '/presentation/api/v1/drafts/products/job-1/status/') {
      return reply(200, { count_by_status: { COMPLETE: 1, PENDING: 0 }, products: [{ slug: 'seller-columbia-xl', draft_id: '123456' }] });
    }
    throw new Error(pathname);
  };
  s.msg.type = 'marketplace.result';
  s.msg.payload = { operation_id: 'abc123', context: { marketplace: 'depop', listing: { title: 'Test', description: 'Private draft', price: 12 } } };
  await s.context.handleNativeMarketplaceMessage(s.msg);
  assert.equal(s.replies[0].result.listing_url, 'https://www.depop.com/products/seller-columbia-xl/');
  assert.equal(s.stored.native_operation_abc123.result.listing_url, 'https://www.depop.com/products/seller-columbia-xl/');
});

test('checking a Depop publish with a 404 and a remaining draft never replays it', async () => {
  const s = setup('depop');
  const draft = 'https://www.depop.com/sellinghub/drafts/edit/123456/';
  const context = { ...s.msg.payload, action: 'publish', draft_url: draft };
  s.stored.native_operation_abc123 = {
    finished: true, publish_job_id: 'job-1', context,
    result: { ok: false, safe_to_retry: false, error_code: 'uncertain', draft_url: draft },
  };
  s.context.chrome.cookies = { get: async () => ({ value: 'private-session' }) };
  s.context.marketplaceSleep = async () => {};
  const requests = [];
  s.context.fetch = async (url, options) => {
    const { pathname } = new URL(url);
    requests.push({ method: options.method, pathname });
    if (pathname === '/presentation/api/v1/drafts/products/job-1/status/') return reply(404, '');
    if (pathname === '/presentation/api/v1/drafts/123456/') return reply(200, { id: '123456' });
    throw new Error(pathname);
  };
  const check = { ...s.msg, type: 'marketplace.result', payload: { operation_id: 'abc123', context } };
  await s.context.handleNativeMarketplaceMessage(check);
  // Even a redelivery of the original confirmed request must use the journal.
  await s.context.handleNativeMarketplaceMessage({ ...s.msg, payload: { ...context, confirm: true } });
  const [checked, redelivered] = s.replies;
  assert.equal(checked.finished, true);
  assert.equal(checked.result.ok, false);
  assert.equal(checked.result.safe_to_retry, false);
  assert.equal(checked.result.error_code, 'uncertain');
  assert.equal(checked.result.draft_url, draft);
  assert.equal(checked.result.listing_url, undefined);
  assert.equal(checked.result.marketplace_message, 'publish status: HTTP 404; draft: still in drafts');
  assert.deepEqual(redelivered, checked.result);
  assert.ok(requests.some(({ pathname }) => pathname === '/presentation/api/v1/drafts/123456/'));
  assert.ok(requests.every(({ method }) => method === 'GET'));
});

test('another running job blocks native work', async () => {
  const s = setup();
  s.context.claimNativeOperation('*', 'another');
  await s.context.handleNativeMarketplaceMessage(s.msg);
  assert.equal(s.replies[0].safe_to_retry, true);
  assert.equal(s.replies[0].error_code, 'rejected');
  assert.equal(s.actions.length, 0);
});

test('Etsy listing writes are unavailable in the browser worker', async () => {
  const s = setup();
  for (const action of ['save_draft', 'publish']) {
    const result = await s.context.runNativeMarketplace({ payload: { ...s.msg.payload, marketplace: 'etsy', action, confirm: true } });
    assert.equal(result.ok, false);
    assert.match(result.error, /Unsupported/);
  }
  assert.equal(s.actions.length, 0);
  assert.equal(call(s.context, 'nativeDraftUrl', 'etsy', 'https://www.etsy.com/your/shops/me/listing-editor/edit/123456'), '');
});

test('Poshmark keeps publication confirmed and accepts its private draft action', async () => {
  const s = setup();
  const unsupported = await s.context.runNativeMarketplace({ payload: { ...s.msg.payload, marketplace: 'poshmark', action: 'publish' } });
  assert.match(unsupported.error, /Unsupported/);
  s.context.runPoshmarkApi = async msg => ({ ok: true, state: 'draft', action: msg.payload.action });
  const draft = await s.context.runNativeMarketplace({ payload: { ...s.msg.payload, marketplace: 'poshmark', action: 'save_draft', confirm: false,
    draft_url: 'https://poshmark.com/edit-listing/6adc371572e62463d992ffef' } });
  assert.equal(draft.action, 'save_draft');
  const unconfirmed = await s.context.runNativeMarketplace({ payload: { ...s.msg.payload, marketplace: 'poshmark', action: 'list', confirm: false } });
  assert.match(unconfirmed.error, /Confirm/);
  const missing = await s.context.runNativeMarketplace({ payload: { ...s.msg.payload, marketplace: 'poshmark', action: 'update', confirm: true } });
  assert.match(missing.error, /Confirm updating/);
});

test('the controller never repeats a Poshmark listing after a completed or interrupted one', async () => {
  for (const fail of [false, true]) {
    const s = setup();
    Object.assign(s.msg.payload, { marketplace: 'poshmark', action: 'list', confirm: true, draft_url: null, photos: [{ id: 'a1' }] });
    let calls = 0;
    s.context.runPoshmarkApi = async () => {
      calls++;
      return fail ? { ok: false, safe_to_retry: false, error: 'Interrupted' }
        : { ok: true, state: 'published', listing_url: 'https://poshmark.com/listing/6adc371572e62463d992ffef' };
    };
    await s.context.handleNativeMarketplaceMessage(s.msg);
    assert.equal(s.replies[0].state, fail ? undefined : 'published');
    if (fail) assert.equal(s.replies[0].safe_to_retry, false);
    await s.context.handleNativeMarketplaceMessage(s.msg);
    assert.equal(calls, 1);
  }
});

test('a cancel aborts the request in flight', async () => {
  const s = setup();
  vm.runInContext("claimNativeOperation('depop', 'op-9')", s.context);
  let signal;
  s.context.fetch = (_url, options) => new Promise((_resolve, reject) => {
    signal = options.signal;
    options.signal.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
  });
  const pending = s.context.marketplaceFetch('https://webapi.depop.com/presentation/api/v1/drafts/', { marketplace: 'depop', step: 'create',
    method: 'POST', body: '{}', deadline: Date.now() + 60000 });
  await new Promise(resolve => setImmediate(resolve));
  await s.context.cancelNativeMarketplaceOperation('op-9');
  const error = await pending.catch(value => value);
  assert.equal(signal.aborted, true);
  assert.equal(error.code, 'uncertain');
});

test('different marketplaces run side by side, but one marketplace runs one action at a time', async () => {
  const s = setup();
  const finish = {};
  s.context.runNativeMarketplace = msg => new Promise(resolve => {
    finish[msg.payload.marketplace] = () => resolve({ ok: true, state: 'draft' });
  });
  const message = (id, marketplace) => ({ type: 'marketplace.execute', job_id: id,
    payload: { ...s.msg.payload, operation_id: id, marketplace } });
  const posh = s.context.handleNativeMarketplaceMessage(message('a1', 'poshmark'));
  const mercari = s.context.handleNativeMarketplaceMessage(message('b2', 'mercari'));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(typeof finish.poshmark, 'function');
  assert.equal(typeof finish.mercari, 'function');
  await s.context.handleNativeMarketplaceMessage(message('c3', 'poshmark'));
  assert.equal(s.replies[0].ok, false);
  assert.match(s.replies[0].error, /Another Poshmark action/);
  assert.equal(call(s.context, 'claimNativeOperation', '*', 'delete-1'), null);
  await s.context.cancelNativeMarketplaceOperation('b2');
  assert.equal(s.context.nativeOperationFor('mercari').cancelled, true);
  assert.equal(s.context.nativeOperationFor('poshmark').cancelled, false);
  finish.poshmark();
  finish.mercari();
  await Promise.all([posh, mercari]);
  assert.equal(call(s.context, 'nativeOperationsRunning'), false);
});

test('a delist holds every marketplace', () => {
  const c = loadWorker();
  const operation = c.claimNativeOperation('*', 'delete-1');
  assert.ok(operation);
  assert.equal(call(c, 'claimNativeOperation', 'mercari', 'op'), null);
  assert.equal(c.nativeOperationFor('depop'), operation);
  c.releaseNativeOperation(operation);
  assert.ok(call(c, 'claimNativeOperation', 'mercari', 'op'));
});

function fullStorage(context, initial = {}) {
  const store = { ...initial };
  context.chrome.storage.local.get = async key => (key == null
    ? structuredClone(store)
    : (Object.hasOwn(store, key) ? { [key]: structuredClone(store[key]) } : {}));
  context.chrome.storage.local.set = async values => {
    for (const [key, value] of Object.entries(values)) store[key] = structuredClone(value);
  };
  context.chrome.storage.local.remove = async keys => {
    for (const key of (Array.isArray(keys) ? keys : [keys])) delete store[key];
  };
  return store;
}

test('native operation journal prunes expired and excess settled entries while preserving active and unsettled ones', async () => {
  const s = setup('poshmark');
  const now = Date.now();
  const eightDaysAgo = now - 8 * 24 * 60 * 60 * 1000;
  const seed = {
    studio_pairing_token: 'keep-unrelated',
    native_operation_a00001: { finished: false, at: eightDaysAgo, context: { marketplace: 'poshmark' } },
    native_operation_a00002: { finished: true, at: eightDaysAgo, result: { ok: false, safe_to_retry: false, error: 'uncertain' } },
    native_operation_a00003: { finished: true, at: eightDaysAgo, result: { ok: true, state: 'draft' } },
  };
  for (let i = 0; i < 205; i += 1) {
    const id = `b${String(i).padStart(5, '0')}`;
    seed[`native_operation_${id}`] = { finished: true, at: now - (205 - i) * 1000, result: { ok: true, state: 'draft' } };
  }
  const store = fullStorage(s.context, seed);
  s.context.runPoshmarkApi = async () => ({ ok: true, state: 'draft' });
  await s.context.handleNativeMarketplaceMessage({
    type: 'marketplace.execute',
    job_id: 'c00001',
    payload: { ...s.msg.payload, operation_id: 'c00001', marketplace: 'poshmark', action: 'save_draft', draft_url: null },
  });
  assert.equal(store.studio_pairing_token, 'keep-unrelated');
  assert.ok(store.native_operation_a00001, 'active in-flight operation must never be pruned');
  assert.ok(store.native_operation_a00002, 'unsettled operation must never be pruned');
  assert.equal(store.native_operation_a00003, undefined, 'expired settled entry must be pruned');
  assert.ok(store.native_operation_c00001?.finished, 'current operation must be retained');
  assert.equal(store.native_operation_b00000, undefined, 'oldest excess settled entry must be pruned');
  assert.ok(store.native_operation_b00204, 'newest settled entries must be retained');
  const settledCount = Object.entries(store)
    .filter(([key, value]) => key.startsWith('native_operation_') && value?.finished && (value.result?.ok || value.result?.safe_to_retry))
    .length;
  assert.equal(settledCount, 200);
});

test('journal saves after the first legacy scan read only the index, never all of storage', async () => {
  const s = setup('poshmark');
  s.msg.payload.draft_url = null;
  const store = fullStorage(s.context, {
    native_operation_expired: { finished: true, at: Date.now() - 8 * 24 * 60 * 60 * 1000, result: { ok: true } },
  });
  const get = s.context.chrome.storage.local.get;
  const keysRead = [];
  s.context.chrome.storage.local.get = async key => { keysRead.push(key); return get(key); };
  s.context.runPoshmarkApi = async () => ({ ok: true, state: 'draft' });

  await s.context.handleNativeMarketplaceMessage(s.msg);
  assert.equal(store.native_operation_expired, undefined);
  assert.ok(store.anteroom_journal_index_native_operation_, 'the settled index is built by the first scan');
  keysRead.length = 0;

  await s.context.handleNativeMarketplaceMessage({
    type: 'marketplace.execute', job_id: 'b0000002',
    payload: { ...s.msg.payload, operation_id: 'b0000002', marketplace: 'poshmark', action: 'save_draft', draft_url: null },
  });
  assert.ok(!keysRead.some(key => key == null), 'steady-state saves must not read the whole storage snapshot');
  assert.ok(keysRead.includes('anteroom_journal_index_native_operation_'));
});

test('settled native operations strip shop_before while unsettled publishes keep it until recovery finishes', async () => {
  const s = setup('depop');
  const store = fullStorage(s.context);
  const draft = 'https://www.depop.com/sellinghub/drafts/edit/123456/';
  const shopBefore = { seller_id: '42', seen: ['seller-item-1', 'seller-item-2'] };
  // Unsettled Depop publish keeps shop_before so a later marketplace.result recovery can use it.
  s.context.runDepopNative = async () => {
    store.native_operation_d10001 = { ...store.native_operation_d10001, publish_job_id: 'job-1', shop_before: shopBefore };
    return { ok: false, safe_to_retry: false, error_code: 'uncertain', error: 'Not confirmed yet.' };
  };
  await s.context.handleNativeMarketplaceMessage({
    type: 'marketplace.execute',
    job_id: 'd10001',
    payload: { ...s.msg.payload, operation_id: 'd10001', marketplace: 'depop', action: 'publish', confirm: true, draft_url: draft },
  });
  assert.deepEqual(store.native_operation_d10001.shop_before, shopBefore);

  // Recovery receives shop_before, succeeds, and strips shop_before from storage.
  let seenInRecovery = null;
  s.context.runDepopNative = async (msg, recovery) => {
    assert.equal(recovery, true);
    seenInRecovery = msg.payload.shop_before;
    return { ok: true, state: 'published', draft_url: draft, listing_url: 'https://www.depop.com/products/seller-new/' };
  };
  await s.context.handleNativeMarketplaceMessage({
    type: 'marketplace.result',
    job_id: 'd10001',
    payload: { operation_id: 'd10001', context: { marketplace: 'depop', action: 'publish', draft_url: draft } },
  });
  assert.deepEqual(seenInRecovery, shopBefore);
  assert.equal(Object.hasOwn(store.native_operation_d10001, 'shop_before'), false);
  assert.equal(store.native_operation_d10001.result.ok, true);

  // A publish that settles immediately also strips shop_before.
  s.context.runDepopNative = async () => {
    store.native_operation_d10002 = { ...store.native_operation_d10002, publish_job_id: 'job-2', shop_before: shopBefore };
    return { ok: true, state: 'published', draft_url: draft, listing_url: 'https://www.depop.com/products/seller-two/' };
  };
  await s.context.handleNativeMarketplaceMessage({
    type: 'marketplace.execute',
    job_id: 'd10002',
    payload: { ...s.msg.payload, operation_id: 'd10002', marketplace: 'depop', action: 'publish', confirm: true, draft_url: draft },
  });
  assert.equal(Object.hasOwn(store.native_operation_d10002, 'shop_before'), false);
});

test('unsettled shop_before is bounded to 200 slugs and TTL-pruned after 24 hours without dropping the unsettled entry (#3179)', async () => {
  const s = setup('depop');
  const now = Date.now();
  const expiredAt = now - 25 * 60 * 60 * 1000;
  const store = fullStorage(s.context, {
    native_operation_old_unsettled: {
      finished: false,
      at: expiredAt,
      publish_job_id: 'job-old',
      context: { marketplace: 'depop', action: 'publish', draft_url: 'https://www.depop.com/sellinghub/drafts/edit/111111/' },
      shop_before: { seller_id: '42', seen: ['old-slug'], captured_at: expiredAt },
    },
    anteroom_journal_index_shop_before_native_operation_: {
      native_operation_old_unsettled: expiredAt,
    },
  });
  const hugeSeen = Array.from({ length: 400 }, (_, i) => `slug-${i}`);
  await s.context.saveNativeOperationJournal('native_operation_fresh_unsettled', {
    finished: false,
    publish_job_id: 'job-fresh',
    shop_before: { seller_id: '42', seen: hugeSeen, captured_at: now },
  });
  // Fresh unsettled entry is kept but bounded to 200 slugs.
  assert.equal(store.native_operation_fresh_unsettled.shop_before.seen.length, 200);
  // Expired unsettled entry keeps its journal record, but its stale shop_before payload is pruned.
  assert.equal(store.native_operation_old_unsettled.finished, false);
  assert.equal(store.native_operation_old_unsettled.publish_job_id, 'job-old');
  assert.equal(Object.hasOwn(store.native_operation_old_unsettled, 'shop_before'), false);
});

for (const failure of ['quota', 'persistent quota', 'unrelated']) {
  test(`native journal handles ${failure} write failure before marketplace execution`, async () => {
    const s = setup('poshmark');
    s.msg.payload.draft_url = null;
    const expired = { finished: true, at: Date.now() - 8 * 24 * 60 * 60 * 1000, result: { ok: true } };
    const store = fullStorage(s.context, {
      native_operation_dead: expired,
      native_operation_active: { finished: false, at: expired.at },
      native_operation_uncertain: { ...expired, result: { ok: false, safe_to_retry: false } },
      unrelated: 'keep',
    });
    const save = s.context.chrome.storage.local.set;
    let writes = 0;
    let executions = 0;
    s.context.chrome.storage.local.set = async values => {
      writes++;
      if (failure !== 'quota' || store.native_operation_dead) {
        throw new Error(failure === 'unrelated' ? 'Storage unavailable' : 'QUOTA_BYTES quota exceeded');
      }
      await save(values);
    };
    s.context.runPoshmarkApi = async () => {
      executions++;
      assert.ok(store.native_operation_abc123, 'journal must persist before execution');
      return { ok: true, state: 'draft' };
    };
    if (failure === 'quota') {
      await s.context.handleNativeMarketplaceMessage(s.msg);
      assert.equal(executions, 1);
      assert.equal(writes, 3); // initial failure, retry, settlement
      assert.equal(store.native_operation_dead, undefined);
    } else {
      await s.context.handleNativeMarketplaceMessage(s.msg);
      assert.equal(executions, 0);
      assert.equal(writes, failure === 'unrelated' ? 1 : 2);
      assert.equal(Boolean(store.native_operation_dead), failure === 'unrelated');
      assert.equal(s.replies.length, 1);
      assert.equal(s.replies[0].ok, false);
      assert.equal(s.replies[0].safe_to_retry, true);
      assert.match(s.replies[0].error, /quota exceeded|Storage unavailable/);
    }
    assert.ok(store.native_operation_active);
    assert.ok(store.native_operation_uncertain);
    assert.equal(store.unrelated, 'keep');
    assert.equal(call(s.context, 'nativeOperationsRunning'), false);
  });
}

test('final journal save failure still delivers marketplace reply and releases lock', async () => {
  const s = setup('poshmark');
  s.msg.payload.draft_url = null;
  fullStorage(s.context);
  const save = s.context.chrome.storage.local.set;
  let writes = 0;
  s.context.chrome.storage.local.set = async values => {
    writes += 1;
    if (writes > 1) throw new Error('Storage write failed after execution');
    await save(values);
  };
  s.context.runPoshmarkApi = async () => ({ ok: true, state: 'draft', draft_url: 'https://poshmark.com/create-listing' });
  await s.context.handleNativeMarketplaceMessage(s.msg);
  assert.equal(s.replies.length, 1);
  assert.equal(s.replies[0].ok, true);
  assert.equal(s.replies[0].state, 'draft');
  assert.equal(call(s.context, 'nativeOperationsRunning'), false);
});

test('a hosted listing video is read only through a signed link to the private photo bucket', async () => {
  const c = loadWorker();
  const signed = 'https://abcdefgh.supabase.co/storage/v1/object/sign/anteroom-photos/u/l/0123.video?token=t';
  assert.equal(call(c, 'nativeVideoLink', signed), signed);
  assert.equal(call(c, 'nativeVideoLink', 'http://127.0.0.1:54321/storage/v1/object/sign/anteroom-photos/u/l/v.video?token=t'),
    'http://127.0.0.1:54321/storage/v1/object/sign/anteroom-photos/u/l/v.video?token=t');
  for (const url of ['https://evil.example/storage/v1/object/sign/anteroom-photos/x', 'http://abcdefgh.supabase.co/storage/v1/object/sign/anteroom-photos/x',
    'https://abcdefgh.supabase.co/storage/v1/object/public/anteroom-photos/x', 'https://abcdefgh.supabase.co.evil.example/storage/v1/object/sign/anteroom-photos/x', 'not a url']) {
    assert.equal(call(c, 'nativeVideoLink', url), null, url);
  }
  const fetched = [];
  c.fetch = async (url, options) => {
    fetched.push([url, options.credentials, options.redirect]);
    return { ok: true, blob: async () => ({ size: 4, type: 'video/mp4' }) };
  };
  const video = { id: 'abc-123', size_bytes: 4, url: '/api/videos/abc-123', download_url: signed };
  const load = value => {
    c.__args = ['job-1', value, Date.now() + 5000];
    return vm.runInContext('nativeVideo(...__args)', c);
  };
  assert.equal((await load(video)).size, 4);
  assert.deepEqual(fetched, [[signed, 'omit', 'error']]);
  await assert.rejects(load({ ...video, download_url: 'https://evil.example/x.video' }), /Could not load the video/);
  assert.equal(fetched.length, 1);
  // The Mac's own preview address never replaces its job-scoped loopback download.
  await load({ id: 'abc-123', size_bytes: 4, url: '/api/videos/abc-123' });
  assert.match(fetched[1][0], /\/api\/jobs\/job-1\/videos\/abc-123$/);
});
