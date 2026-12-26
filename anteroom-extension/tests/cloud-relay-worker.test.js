const test = require('node:test');
const assert = require('node:assert/strict');
const { createCloudConnection, ORIGIN, RELAY_CAPABILITIES } = require('../background/cloud-connection');
const Protocol = require('../cloud-marketplace-protocol');
const ALICE = '11111111-1111-4111-8111-111111111111';
const BOB = '22222222-2222-4222-8222-222222222222';
const REQUEST = '33333333-3333-4333-8333-333333333333';
const MESSAGE = 'a'.repeat(32);
const TOKEN = `${ALICE}.${'s'.repeat(32)}`;

const waitFor = async (check, attempts = 100) => {
  for (let i = 0; i < attempts; i += 1) {
    if (check()) return;
    await new Promise(resolve => setImmediate(resolve));
  }
  throw new Error('condition was not met');
};

function setup({ fetchHandler = null, runCommand = null, verifyApproval = null, local = null } = {}) {
  const storage = {
    session: {},
    local: local || {
      anteroom_cloud_approvals: { [ALICE]: { connectionId: REQUEST, approvedAt: 1000 } },
    },
  };
  const calls = [];
  const timeouts = new Map();
  const intervals = new Map();
  const alarmEvents = [];
  const timerDelays = [];
  const intervalDelays = [];
  let nextTimer = 1;
  const relayFetch = async (url, options = {}) => {
    calls.push({ url: String(url), options });
    if (fetchHandler) return fetchHandler(String(url), options, calls);
    if (String(url).endsWith('/heartbeat') || String(url).endsWith('/replies')) return { ok: true, status: 200 };
    if (String(url).includes('/next?')) return new Promise(() => {});
    return { ok: true, status: 200, arrayBuffer: async () => new ArrayBuffer(0), json: async () => ({}) };
  };
  const api = {
    runtime: {
      id: 'bridge', getURL: path => 'chrome-extension://bridge/' + path,
      getManifest: () => ({ version: '0.2.131' }), getPlatformInfo: async () => ({}),
    },
    storage: {
      session: {
        get: async key => ({ [key]: structuredClone(storage.session[key]) }),
        set: async value => { Object.assign(storage.session, structuredClone(value)); },
      },
      local: {
        get: async key => ({ [key]: structuredClone(storage.local[key]) }),
        set: async value => { Object.assign(storage.local, structuredClone(value)); },
      },
    },
    alarms: {
      create: (name, info) => alarmEvents.push({ kind: 'create', name, info }),
      clear: name => alarmEvents.push({ kind: 'clear', name }),
    },
    windows: { create: async () => ({ id: 9 }), remove: async () => {} },
    tabs: { get: async () => ({ url: ORIGIN + '/' }), sendMessage: async () => ({ current: true }) },
  };
  const create = () => createCloudConnection(api, {
    now: () => 1000, randomId: () => REQUEST,
    runCommand: runCommand || (async () => ({ ok: true })),
    verifyApproval: verifyApproval || (async () => null),
    protocol: Protocol, relayFetch, deadline: () => undefined,
    timers: {
      setTimeout: (fn, ms) => { const id = nextTimer++; timeouts.set(id, fn); timerDelays.push(ms); return id; },
      clearTimeout: id => timeouts.delete(id),
      setInterval: (fn, ms) => { const id = nextTimer++; intervals.set(id, fn); intervalDelays.push(ms); return id; },
      clearInterval: id => intervals.delete(id),
    },
  });
  const bridge = create();
  const sender = { id: 'bridge', tab: { id: 7, url: ORIGIN + '/' }, url: ORIGIN + '/', frameId: 0,
    documentId: 'doc', origin: ORIGIN };
  const page = (action, accountId = ALICE, extra = {}) => bridge.handle({
    type: 'cloud.connection', action, accountId, ...extra,
  }, sender);
  return { bridge, create, page, sender, storage, calls, timeouts, intervals, alarmEvents, timerDelays, intervalDelays };
}

test('the extension worker relays commands from the hosted API with its scoped token and no page tab', async () => {
  const command = {
    type: 'marketplace.sales_history', job_id: null, message_id: MESSAGE,
    payload: { request_id: MESSAGE, marketplace: 'mercari', settled: [], approval: 'signed' },
  };
  const replies = [];
  const ran = [];
  let nextCalls = 0;
  const s = setup({
    fetchHandler: async (url, options) => {
      if (url.includes('/next?')) {
        nextCalls += 1;
        if (nextCalls === 1) return { ok: true, status: 200, json: async () => command };
        return new Promise(() => {});
      }
      if (url.endsWith('/heartbeat')) return { ok: true, status: 200 };
      if (url.endsWith('/replies')) { replies.push(JSON.parse(options.body)); return { ok: true, status: 200 }; }
      throw new Error('unexpected relay request: ' + url);
    },
    verifyApproval: async (received, accountId, photos) => {
      assert.equal(accountId, ALICE);
      assert.deepEqual(photos, []);
      assert.equal(received.payload.approval, 'signed');
      return null;
    },
    runCommand: async (received, photos) => {
      ran.push({ received, photos });
      return { ok: true, orders: [], more: false };
    },
  });
  assert.equal((await s.page('relay_token', ALICE, { token: TOKEN })).ok, true);
  await waitFor(() => replies.length === 1);
  assert.equal(s.calls.filter(call => call.url.endsWith('/heartbeat'))[0].options.body,
    JSON.stringify({ capabilities: RELAY_CAPABILITIES, version: '0.2.131' }));
  const next = s.calls.find(call => call.url.includes('/next?'));
  assert.equal(next.url, `${ORIGIN}/api/bridge-relay/next?capabilities=${RELAY_CAPABILITIES.join(',')}&version=0.2.131`);
  assert.equal(next.options.headers['X-Anteroom-Relay-Token'], TOKEN);
  assert.equal(ran.length, 1);
  assert.equal(ran[0].received.payload.approval, undefined);
  assert.equal(ran[0].received.type, 'marketplace.sales_history');
  assert.equal(replies[0].request_id, MESSAGE);
  assert.deepEqual(replies[0].payload, { ok: true, orders: [], more: false });
  assert.deepEqual(Object.keys(replies[0].timing).sort(), ['chrome_ms', 'photo_bytes', 'photos_ms']);
  const status = await s.page('status');
  assert.equal(status.state, 'connected');
  assert.equal(status.relay, true);
  await s.page('disconnect');
  assert.ok(s.calls.some(call => call.url === `${ORIGIN}/api/bridge-relay/token` && call.options.method === 'DELETE'
    && call.options.headers['X-Anteroom-Relay-Token'] === TOKEN));
  assert.equal(s.intervals.size, 0);
});

test('a background worker wake resumes an approved account without any open Anteroom tab', async () => {
  const replies = [];
  let nextCalls = 0;
  const command = {
    type: 'marketplace.sessions', job_id: null, message_id: MESSAGE,
    payload: { request_id: MESSAGE, approval: 'signed' },
  };
  const s = setup({
    local: {
      anteroom_cloud_approvals: { [ALICE]: { connectionId: REQUEST, approvedAt: 1000 } },
      anteroom_cloud_relay_tokens: { [ALICE]: { token: TOKEN } },
    },
    fetchHandler: async (url, options) => {
      if (url.includes('/next?')) {
        nextCalls += 1;
        if (nextCalls === 1) return { ok: true, status: 200, json: async () => command };
        return new Promise(() => {});
      }
      if (url.endsWith('/heartbeat')) return { ok: true, status: 200 };
      if (url.endsWith('/replies')) { replies.push(JSON.parse(options.body)); return { ok: true, status: 200 }; }
      return { ok: true, status: 200 };
    },
  });
  const restarted = s.create();
  await restarted.wake();
  await waitFor(() => replies.length === 1);
  assert.equal(replies[0].payload.ok, true);
  assert.ok(s.calls.some(call => call.options.headers['X-Anteroom-Relay-Token'] === TOKEN));
  await restarted.handle({ type: 'cloud.connection', action: 'disconnect', accountId: ALICE }, s.sender);
});

test('relayed listing photos come from the scoped job photo route and fail before Chrome on a missing photo', async () => {
  const command = {
    type: 'marketplace.execute', job_id: 'job-1', message_id: MESSAGE,
    payload: { request_id: MESSAGE, marketplace: 'mercari', action: 'list', confirm: true,
      photos: [{ id: '0f1e', mime_type: 'image/jpeg' }], approval: 'signed' },
  };
  let verifyPhotos = null;
  let run = null;
  const replies = [];
  let nextCalls = 0;
  const s = setup({
    local: {
      anteroom_cloud_approvals: { [ALICE]: { connectionId: REQUEST, approvedAt: 1000 } },
      anteroom_cloud_relay_tokens: { [ALICE]: { token: TOKEN } },
    },
    fetchHandler: async (url, options) => {
      if (url.includes('/next?')) {
        nextCalls += 1;
        if (nextCalls === 1) return { ok: true, status: 200, json: async () => command };
        return new Promise(() => {});
      }
      if (url.endsWith('/heartbeat')) return { ok: true, status: 200 };
      if (url.endsWith('/replies')) { replies.push(JSON.parse(options.body)); return { ok: true, status: 200 }; }
      if (url.endsWith('/jobs/job-1/photos/0f1e')) {
        assert.equal(options.headers['X-Anteroom-Relay-Token'], TOKEN);
        return { ok: true, status: 200, arrayBuffer: async () => new Uint8Array([1, 2, 3]).buffer };
      }
      throw new Error('unexpected relay request: ' + url);
    },
    verifyApproval: async (received, accountId, photos) => { verifyPhotos = photos; return null; },
    runCommand: async (received, photos) => { run = { received, photos }; return { ok: true, state: 'draft' }; },
  });
  await s.bridge.wake();
  await waitFor(() => replies.length === 1);
  assert.deepEqual(verifyPhotos, [{ id: '0f1e', mime_type: 'image/jpeg', bytes: new Uint8Array([1, 2, 3]) }]);
  assert.equal(run.received.payload.approval, undefined);
  assert.deepEqual(replies[0].payload, { ok: true, state: 'draft' });
  assert.equal(replies[0].timing.photo_bytes, 3);
  await s.bridge.handle({ type: 'cloud.connection', action: 'disconnect', accountId: ALICE }, s.sender);
});

test('the worker refuses token mismatches, deletes tokens on 401, and respects approval refusals', async () => {
  const s = setup();
  assert.deepEqual(await s.page('relay_token', ALICE, { token: `${BOB}.${'s'.repeat(32)}` }), { ok: false, relay: false });
  assert.deepEqual(await s.page('relay_token', ALICE, { token: `bad.${'s'.repeat(32)}` }), { ok: false, relay: false });

  let deniedNext = 0;
  const denied = setup({
    local: {
      anteroom_cloud_approvals: { [ALICE]: { connectionId: REQUEST, approvedAt: 1000 } },
      anteroom_cloud_relay_tokens: { [ALICE]: { token: TOKEN } },
    },
    fetchHandler: async url => {
      if (url.includes('/next?')) {
        deniedNext += 1;
        if (deniedNext === 1) return { ok: true, status: 200, json: async () => ({
          type: 'marketplace.sessions', job_id: null, message_id: MESSAGE, payload: { request_id: MESSAGE, approval: 'signed' },
        }) };
        return new Promise(() => {});
      }
      if (url.endsWith('/heartbeat')) return { ok: true, status: 200 };
      if (url.endsWith('/replies')) return { ok: true, status: 200 };
      return new Promise(() => {});
    },
    verifyApproval: async () => ({ ok: false, safe_to_retry: true, error: 'refused', error_code: 'rejected' }),
    runCommand: async () => { throw new Error('must not run'); },
  });
  await denied.bridge.wake();
  await waitFor(() => denied.calls.some(call => call.url.endsWith('/replies')));
  assert.equal(denied.calls.filter(call => call.url.endsWith('/replies')).length, 1);

  const unauthorized = setup({
    local: {
      anteroom_cloud_approvals: { [ALICE]: { connectionId: REQUEST, approvedAt: 1000 } },
      anteroom_cloud_relay_tokens: { [ALICE]: { token: TOKEN } },
    },
    fetchHandler: async url => {
      if (url.includes('/next?')) return { ok: false, status: 401 };
      if (url.endsWith('/heartbeat')) return { ok: false, status: 401 };
      return new Promise(() => {});
    },
  });
  await unauthorized.bridge.wake();
  await waitFor(() => unauthorized.storage.local.anteroom_cloud_relay_tokens[ALICE] === undefined);
  assert.equal(unauthorized.intervals.size, 0);
});

test('disconnecting while photos load prevents the worker from running the command', async () => {
  const command = {
    type: 'marketplace.execute', job_id: 'job-1', message_id: MESSAGE,
    payload: { request_id: MESSAGE, marketplace: 'mercari', action: 'list', confirm: true,
      photos: [{ id: '0f1e', mime_type: 'image/jpeg' }], approval: 'signed' },
  };
  let releasePhoto;
  const photoGate = new Promise(resolve => { releasePhoto = resolve; });
  const replies = [];
  let nextCalls = 0;
  let verifyCalls = 0;
  let runCalls = 0;
  const s = setup({
    local: {
      anteroom_cloud_approvals: { [ALICE]: { connectionId: REQUEST, approvedAt: 1000 } },
      anteroom_cloud_relay_tokens: { [ALICE]: { token: TOKEN } },
    },
    fetchHandler: async (url, options) => {
      if (url.includes('/next?')) {
        nextCalls += 1;
        if (nextCalls === 1) return { ok: true, status: 200, json: async () => command };
        return new Promise(() => {});
      }
      if (url.endsWith('/heartbeat')) return { ok: true, status: 200 };
      if (url.endsWith('/replies')) { replies.push(JSON.parse(options.body)); return { ok: true, status: 200 }; }
      if (url.endsWith('/token')) return { ok: true, status: 200 };
      if (url.endsWith('/jobs/job-1/photos/0f1e')) {
        await photoGate;
        return { ok: true, status: 200, arrayBuffer: async () => new Uint8Array([1, 2, 3]).buffer };
      }
      throw new Error('unexpected relay request: ' + url);
    },
    verifyApproval: async () => { verifyCalls += 1; return null; },
    runCommand: async () => { runCalls += 1; return { ok: true }; },
  });
  await s.bridge.wake();
  await waitFor(() => s.calls.some(call => call.url.endsWith('/jobs/job-1/photos/0f1e')));
  await s.page('disconnect');
  releasePhoto();
  await waitFor(() => replies.length === 1);
  assert.equal(verifyCalls, 1);
  assert.equal(runCalls, 0);
  assert.deepEqual(replies[0].payload, {
    ok: false, safe_to_retry: true, error: 'Chrome disconnected before starting this action.', error_code: 'rejected',
  });
});

test('cloud relay alarm is armed only while a relay is live and cleared on disconnect', async () => {
  const s = setup({
    local: {
      anteroom_cloud_approvals: { [ALICE]: { connectionId: REQUEST, approvedAt: 1000 } },
      anteroom_cloud_relay_tokens: { [ALICE]: { token: TOKEN } },
    },
    fetchHandler: async url => {
      if (url.includes('/next?')) return new Promise(() => {});
      if (url.endsWith('/heartbeat') || url.endsWith('/replies')) return { ok: true, status: 200 };
      return { ok: true, status: 200 };
    },
  });
  await s.bridge.wake();
  assert.ok(s.alarmEvents.some(event => event.kind === 'create' && event.name === 'anteroom-cloud-relay'));
  assert.ok(s.intervalDelays.length >= 1 && s.intervalDelays.every(ms => ms <= 25000),
    'heartbeat keepalive must stay under the MV3 idle timeout');
  await s.page('disconnect');
  assert.ok(s.alarmEvents.some(event => event.kind === 'clear' && event.name === 'anteroom-cloud-relay'));
  assert.equal(s.intervals.size, 0);
});

test('204 relay polls back off instead of re-polling immediately', async () => {
  let nextCalls = 0;
  const s = setup({
    local: {
      anteroom_cloud_approvals: { [ALICE]: { connectionId: REQUEST, approvedAt: 1000 } },
      anteroom_cloud_relay_tokens: { [ALICE]: { token: TOKEN } },
    },
    fetchHandler: async url => {
      if (url.includes('/next?')) { nextCalls += 1; return { ok: true, status: 204 }; }
      if (url.endsWith('/heartbeat') || url.endsWith('/replies')) return { ok: true, status: 200 };
      return { ok: true, status: 200 };
    },
  });
  await s.bridge.wake();
  await waitFor(() => nextCalls === 1);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(nextCalls, 1, 'no immediate re-poll after 204');
  assert.ok(s.timerDelays.length >= 1);
  assert.ok(s.timerDelays[0] >= 1000, `first idle wait ${s.timerDelays[0]}ms`);
  const firstTimer = [...s.timeouts.values()][0];
  firstTimer();
  await waitFor(() => nextCalls === 2);
  assert.ok(s.timerDelays.some(ms => ms >= 2000), 'repeated 204 backs off further');
  await s.page('disconnect');
});

test('a second minted token does not replace or revoke the active worker token', async () => {
  const second = `${ALICE}.${'t'.repeat(32)}`;
  const s = setup({
    local: {
      anteroom_cloud_approvals: { [ALICE]: { connectionId: REQUEST, approvedAt: 1000 } },
      anteroom_cloud_relay_tokens: { [ALICE]: { token: TOKEN } },
    },
    fetchHandler: async url => {
      if (url.endsWith('/token')) return { ok: true, status: 200 };
      if (url.endsWith('/heartbeat')) return { ok: true, status: 200 };
      if (url.includes('/next?')) return new Promise(() => {});
      return { ok: true, status: 200 };
    },
  });
  await s.bridge.wake();
  const result = await s.page('relay_token', ALICE, { token: second });
  assert.deepEqual(result, { ok: true, relay: true });
  await waitFor(() => s.calls.some(call => call.url === `${ORIGIN}/api/bridge-relay/token`));
  assert.equal(s.storage.local.anteroom_cloud_relay_tokens[ALICE].token, TOKEN);
  const revokes = s.calls.filter(call => call.url === `${ORIGIN}/api/bridge-relay/token`);
  assert.equal(revokes.length, 1);
  assert.equal(revokes[0].options.headers['X-Anteroom-Relay-Token'], second);
  assert.equal((await s.page('status')).relay, true);
  await s.page('disconnect');
});

test('invalid commands get a refusal only when the relay can identify the request', async () => {
  const ids = ['invalid', MESSAGE];
  let runs = 0;
  const s = setup({
    fetchHandler: async url => {
      if (!url.includes('/next?')) return { ok: true, status: 200 };
      if (!ids.length) return new Promise(() => {});
      return { ok: true, status: 200, json: async () => ({ type: 'unknown', message_id: ids.shift() }) };
    },
    runCommand: async () => { runs++; },
  });
  await s.page('relay_token', ALICE, { token: TOKEN });
  await waitFor(() => s.calls.filter(call => call.url.includes('/next?')).length === 3);
  const replies = s.calls.filter(call => call.url.endsWith('/replies')).map(call => JSON.parse(call.options.body));
  assert.equal(runs, 0);
  assert.equal(replies.length, 1);
  assert.equal(replies[0].request_id, MESSAGE);
  assert.equal(replies[0].payload.error_code, 'rejected');
  assert.equal(replies[0].payload.safe_to_retry, true);
});
