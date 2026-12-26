const test = require('node:test');
const assert = require('node:assert/strict');
const { createCloudConnection, reinjectCloudTabs, ORIGIN } = require('../background/cloud-connection');
const ALICE = '11111111-1111-4111-8111-111111111111';
const BOB = '22222222-2222-4222-8222-222222222222';
const REQUEST = '33333333-3333-4333-8333-333333333333';
function setup() {
  let data = {};
  let approvals = {};
  let time = 1000;
  const opened = [];
  const closed = [];
  const api = {
    runtime: { id: 'bridge', getURL: path => 'chrome-extension://bridge/' + path, getManifest: () => ({ version: '0.2.38' }) },
    storage: {
      session: { get: async () => structuredClone(data), set: async value => { data = structuredClone(value); } },
      local: { get: async () => structuredClone(approvals), set: async value => { approvals = structuredClone(value); } },
    },
    windows: { create: async options => { opened.push(options); return { id: 9 }; }, remove: async id => closed.push(id) },
    tabs: { get: async () => ({ url: ORIGIN + '/' }), sendMessage: async () => ({ current: true }) },
  };
  const bridge = createCloudConnection(api, { now: () => time, randomId: () => REQUEST });
  const sender = { id: 'bridge', tab: { id: 7, url: ORIGIN + '/' }, url: ORIGIN + '/', frameId: 0, documentId: 'original-document', origin: ORIGIN };
  const popup = { id: 'bridge', url: api.runtime.getURL('cloud-connect.html') + '#' + REQUEST };
  const page = (action, accountId = ALICE, extra = {}) => bridge.handle({ type: 'cloud.connection', action, accountId,
    ...(action === 'connect' ? { email: accountId === ALICE ? 'alice@example.com' : 'bob@example.com' } : {}), ...extra }, sender);
  const approval = action => bridge.handle({ type: 'cloud.connection', action, requestId: REQUEST }, popup);
  return { bridge, api, sender, popup, page, approval, opened, closed, advance: value => { time += value; }, records: () => data,
    restart: () => { data = {}; return createCloudConnection(api, { now: () => time, randomId: () => REQUEST }); }, approvals: () => approvals };
}

test('approved account reconnects after tab close, Chrome restart and extension reload without another popup', async () => {
  const s = setup();
  await s.page('connect'); await s.approval('approve');
  await s.bridge.clear(7);
  const nextTab = { ...s.sender, tab: { id: 8, url: ORIGIN + '/' }, documentId: 'new-document' };
  const message = { type: 'cloud.connection', action: 'status', accountId: ALICE };
  assert.equal((await s.bridge.handle(message, nextTab)).state, 'connected');
  const restarted = s.restart();
  assert.equal((await restarted.handle(message, nextTab)).state, 'connected');
  assert.equal(s.opened.length, 1);
  assert.equal(JSON.stringify(s.approvals()).includes('alice@example.com'), false);
  assert.equal((await restarted.handle({ ...message, accountId: BOB }, nextTab)).state, 'disconnected');
});

test('disconnect revokes remembered approval in every tab and after restarting Chrome', async () => {
  const s = setup();
  await s.page('connect'); await s.approval('approve');
  const second = { ...s.sender, tab: { id: 8, url: ORIGIN + '/' }, documentId: 'second-document' };
  const message = { type: 'cloud.connection', action: 'status', accountId: ALICE };
  assert.equal((await s.bridge.handle(message, second)).state, 'connected');
  await s.page('disconnect');
  assert.equal((await s.bridge.handle(message, second)).state, 'disconnected');
  assert.equal((await s.restart().handle(message, second)).state, 'disconnected');
});

test('unapproved requests never become remembered permissions', async () => {
  const s = setup();
  await s.page('connect');
  assert.deepEqual(s.approvals(), {});
  assert.equal((await s.restart().handle({ type: 'cloud.connection', action: 'status', accountId: ALICE }, s.sender)).state, 'disconnected');
});

test('connection requires approval from the extension page and targets the requesting document', async () => {
  const s = setup();
  assert.equal((await s.page('status')).state, 'disconnected');
  assert.equal((await s.page('connect')).state, 'pending');
  assert.equal(s.opened.length, 1);
  await s.page('connect');
  assert.equal(s.opened.length, 1, 'duplicate clicks reuse pending approval');
  assert.deepEqual(await s.bridge.handle({ type: 'cloud.connection', action: 'approve', requestId: REQUEST }, s.sender), { ok: false });
  assert.equal((await s.page('status')).state, 'pending');
  assert.equal((await s.approval('details')).email, 'alice@example.com');
  let probe;
  s.api.tabs.sendMessage = async (...args) => { probe = args; return { current: true }; };
  assert.deepEqual(await s.approval('approve'), { ok: true });
  assert.deepEqual(probe, [7, { type: 'cloud.connection.probe', accountId: ALICE }, { documentId: 'original-document' }]);
  const connected = await s.page('status');
  assert.equal(connected.state, 'connected');
  assert.deepEqual(connected.supportedActions, []);
  assert.equal(JSON.stringify(connected).includes('alice'), false);
});

test('wrong origin, embedded frames, foreign extensions and credential payloads fail closed', async () => {
  const s = setup();
  const request = { type: 'cloud.connection', action: 'connect', accountId: ALICE, email: 'alice@example.com' };
  for (const sender of [{ ...s.sender, id: 'foreign' }, { ...s.sender, frameId: 1 }, { ...s.sender, origin: 'https://evil.example' },
    { ...s.sender, url: 'https://evil.example/' }, { ...s.sender, tab: { id: 7, url: 'https://evil.example' } }, { ...s.sender, documentId: undefined }]) {
    assert.deepEqual(await s.bridge.handle(request, sender), { ok: false });
  }
  assert.deepEqual(await s.page('connect', ALICE, { access_token: 'must-not-be-forwarded' }), { ok: false });
  assert.deepEqual(await s.page('publish', ALICE, { confirm: true }), { ok: false });
  assert.equal(s.opened.length, 0);
  assert.deepEqual(s.records(), {});
});

test('another account never receives the previous connection and late sign-out cannot disconnect its replacement', async () => {
  const s = setup();
  await s.page('connect'); await s.approval('approve');
  assert.equal((await s.page('status', BOB)).state, 'disconnected');
  await s.page('connect', BOB); await s.approval('approve');
  await s.page('disconnect', ALICE);
  assert.equal((await s.page('status', BOB)).state, 'connected');
  await s.page('disconnect', BOB);
  assert.equal((await s.page('status', BOB)).state, 'disconnected');
});

test('expired, closed, navigated and changed-account approval requests cannot connect', async () => {
  for (const invalidate of [
    async s => s.advance(120001),
    async s => s.bridge.closedApproval(9),
    async s => s.bridge.navigated(7, { url: 'https://evil.example' }),
    async s => { s.api.tabs.sendMessage = async () => ({ current: false }); },
    async s => { s.api.tabs.sendMessage = async () => { throw new Error('Document no longer exists'); }; },
    async s => s.bridge.clear(7),
  ]) {
    const s = setup(); await s.page('connect'); await invalidate(s);
    assert.equal((await s.approval('approve')).ok, false);
    assert.equal((await s.page('status')).state, 'disconnected');
  }
});

test('simultaneous tabs retain independent session records across worker reconstruction', async () => {
  const s = setup();
  const second = { ...s.sender, tab: { id: 8, url: ORIGIN + '/' } };
  await Promise.all([s.page('connect'), s.bridge.handle({ type: 'cloud.connection', action: 'connect', accountId: BOB, email: 'bob@example.com' }, second)]);
  assert.equal(Object.keys(s.records().anteroom_cloud_connections).length, 2);
  const restored = createCloudConnection(s.api, { now: () => 1000 });
  assert.equal((await restored.handle({ type: 'cloud.connection', action: 'status', accountId: ALICE }, s.sender)).state, 'pending');
});

test('a remembered approval expires after 30 days and Connect asks in the extension window again', async () => {
  const s = setup();
  await s.page('connect'); await s.approval('approve');
  assert.equal(typeof s.approvals().anteroom_cloud_approvals[ALICE].approvedAt, 'number');
  s.advance(29 * 24 * 60 * 60 * 1000);
  assert.equal((await s.page('status')).state, 'connected');
  s.advance(24 * 60 * 60 * 1000);
  assert.equal((await s.page('status')).state, 'disconnected');
  assert.deepEqual(s.approvals().anteroom_cloud_approvals, {}, 'the expired approval is forgotten');
  assert.equal((await s.page('connect')).state, 'pending');
  assert.equal(s.opened.length, 2);
  assert.equal(s.opened[1].url, 'chrome-extension://bridge/cloud-connect.html#' + REQUEST);
  assert.deepEqual(await s.approval('approve'), { ok: true });
  assert.equal((await s.page('status')).state, 'connected');
});

test('an approval remembered before approvals expired must be given again', async () => {
  const s = setup();
  await s.api.storage.local.set({ anteroom_cloud_approvals: { [ALICE]: { connectionId: REQUEST } } });
  assert.equal((await s.page('status')).state, 'disconnected');
  assert.equal((await s.page('connect')).state, 'pending');
});

test('reinjectCloudTabs injects top-frame hosted tabs in manifest order and tolerates closed tabs', async () => {
  const calls = [];
  const api = {
    tabs: {
      query: async filter => {
        assert.deepEqual(filter, { url: `${ORIGIN}/*` });
        return [
          { id: 10, url: `${ORIGIN}/listings` },
          { id: 11, url: 'https://evil.example/' },
          { id: 12, url: `${ORIGIN}/settings` },
          { id: 13, url: `${ORIGIN}/inventory` },
        ];
      },
    },
    scripting: {
      executeScript: async opts => {
        calls.push(opts);
        if (opts.target.tabId === 12) throw new Error('No tab with id: 12');
      },
    },
  };
  const injected = await reinjectCloudTabs(api);
  assert.equal(injected, 2);
  assert.deepEqual(calls, [
    { target: { tabId: 10, allFrames: false }, files: ['cloud-marketplace-protocol.js', 'content-scripts/cloud-connection.js'] },
    { target: { tabId: 12, allFrames: false }, files: ['cloud-marketplace-protocol.js', 'content-scripts/cloud-connection.js'] },
    { target: { tabId: 13, allFrames: false }, files: ['cloud-marketplace-protocol.js', 'content-scripts/cloud-connection.js'] },
  ]);
});

test('Bridge consent discloses background actions before connection', () => {
  const html = require('node:fs').readFileSync(require.resolve('../cloud-connect.html'), 'utf8');
  assert.doesNotMatch(html, /review any marketplace action/i);
  assert.match(html, /automations you enable.*without.*confirmation/i);
});
