const test = require('node:test');
const assert = require('node:assert/strict');
const { createBridgeConfigStore, BUNDLED_BRIDGE_CONFIG } = require('../background/bridge-config');
const { createApprovalVerifier } = require('../background/cloud-approvals');
const { loadWorker, reply } = require('./worker-context');

const encode = value => Buffer.from(value).toString('base64url');

async function configSigner() {
  const keys = await crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, true, ['sign', 'verify']);
  const publicKey = Buffer.from(await crypto.subtle.exportKey('spki', keys.publicKey)).toString('base64');
  async function sign(claims, { header = { alg: 'ES256', typ: 'anteroom-bridge-config+jwt' }, privateKey = keys.privateKey } = {}) {
    const head = encode(JSON.stringify(header));
    const body = encode(JSON.stringify(claims));
    const sig = await crypto.subtle.sign({ name: 'ECDSA', hash: 'SHA-256' }, privateKey, new TextEncoder().encode(`${head}.${body}`));
    return `${head}.${body}.${encode(new Uint8Array(sig))}`;
  }
  return { publicKey, privateKey: keys.privateKey, sign };
}

function memoryApi(version = '0.2.112', initial = {}) {
  const data = { ...initial };
  return {
    data,
    api: {
      runtime: { getManifest: () => ({ version }) },
      storage: {
        local: {
          get: async key => ({ [key]: data[key] }),
          set: async obj => Object.assign(data, obj),
        },
      },
    },
  };
}

function baseClaims(nowS, overrides = {}) {
  return {
    iss: 'anteroom',
    aud: 'anteroom-bridge-config',
    schema: 1,
    rev: 1,
    iat: nowS,
    exp: nowS + 7 * 86400,
    cfg: {
      poshmark: {
        app_version: '2.60',
        offer_app_version: '5.10',
        pm_version: '2026.44.00',
        likes_pm_version: 'vue3.2026.44.00',
      },
      disabled_marketplaces: [],
    },
    ...overrides,
  };
}

test('signed bridge config verifies, persists atomically, and rejects downgrades', async () => {
  const signer = await configSigner();
  let nowMs = 1_800_000_000_000;
  const nowS = Math.floor(nowMs / 1000);
  const { api, data } = memoryApi('0.2.112');
  const store = createBridgeConfigStore(api, { publicKey: signer.publicKey, now: () => nowMs });

  const rev2 = await signer.sign(baseClaims(nowS, { rev: 2 }));
  const applied = await store.apply(rev2);
  assert.deepEqual(applied, { ok: true, rev: 2 });
  assert.equal(store.snapshot().poshmark.pm_version, '2026.44.00');
  assert.equal(Object.isFrozen(store.snapshot()), true);
  assert.equal(Object.isFrozen(store.snapshot().poshmark), true);
  assert.equal(data.anteroom_bridge_config.rev, 2);

  // Older revision is rejected as a downgrade.
  const rev1 = await signer.sign(baseClaims(nowS, { rev: 1 }));
  assert.deepEqual(await store.apply(rev1), { ok: false, reason: 'downgrade' });
  assert.equal(store.snapshot().poshmark.pm_version, '2026.44.00');

  // Same revision with modified config is rejected; same revision with identical config & newer exp refreshes.
  const sameRevTampered = await signer.sign(baseClaims(nowS, {
    rev: 2,
    exp: nowS + 8 * 86400,
    cfg: { ...baseClaims(nowS).cfg, disabled_marketplaces: ['depop'] },
  }));
  assert.deepEqual(await store.apply(sameRevTampered), { ok: false, reason: 'downgrade' });
  const sameRevRefresh = await signer.sign(baseClaims(nowS, { rev: 2, exp: nowS + 8 * 86400 }));
  assert.deepEqual(await store.apply(sameRevRefresh), { ok: true, rev: 2 });

  // Newer revision can restore an earlier value deliberately.
  const rev3 = await signer.sign(baseClaims(nowS, {
    rev: 3,
    cfg: { ...BUNDLED_BRIDGE_CONFIG, disabled_marketplaces: [] },
  }));
  assert.deepEqual(await store.apply(rev3), { ok: true, rev: 3 });
  assert.equal(store.snapshot().poshmark.pm_version, BUNDLED_BRIDGE_CONFIG.poshmark.pm_version);

  // Expired stored config falls back to bundled defaults.
  nowMs = (nowS + 10 * 86400) * 1000;
  assert.deepEqual(store.snapshot(), BUNDLED_BRIDGE_CONFIG);
});

test('signed bridge config rejects wrong typ, aud, schema, unknown fields, version bounds, and bad signatures', async () => {
  const signer = await configSigner();
  const other = await configSigner();
  const nowS = Math.floor(Date.now() / 1000);
  const { api } = memoryApi('0.2.112');
  const store = createBridgeConfigStore(api, { publicKey: signer.publicKey, now: () => nowS * 1000 });

  const cases = [
    ['wrong typ', await signer.sign(baseClaims(nowS), { header: { alg: 'ES256', typ: 'JWT' } })],
    ['wrong key', await other.sign(baseClaims(nowS))],
    ['wrong aud', await signer.sign(baseClaims(nowS, { aud: 'anteroom-bridge' }))],
    ['wrong schema', await signer.sign(baseClaims(nowS, { schema: 2 }))],
    ['expired', await signer.sign(baseClaims(nowS, { iat: nowS - 1000, exp: nowS - 120 }))],
    ['too long ttl', await signer.sign(baseClaims(nowS, { exp: nowS + 40 * 86400 }))],
    ['min_bridge too high', await signer.sign(baseClaims(nowS, { min_bridge: '0.2.113' }))],
    ['max_bridge too low', await signer.sign(baseClaims(nowS, { max_bridge: '0.2.111' }))],
    ['unknown top-level cfg field', await signer.sign(baseClaims(nowS, { cfg: { ...baseClaims(nowS).cfg, extra: 1 } }))],
    ['unknown poshmark field', await signer.sign(baseClaims(nowS, {
      cfg: { poshmark: { ...baseClaims(nowS).cfg.poshmark, url: 'https://evil.example' }, disabled_marketplaces: [] },
    }))],
    ['injection in version', await signer.sign(baseClaims(nowS, {
      cfg: { poshmark: { ...baseClaims(nowS).cfg.poshmark, app_version: '2.55&x=1' }, disabled_marketplaces: [] },
    }))],
    ['unknown marketplace kill-switch', await signer.sign(baseClaims(nowS, {
      cfg: { ...baseClaims(nowS).cfg, disabled_marketplaces: ['ebay'] },
    }))],
  ];
  for (const [label, token] of cases) {
    const res = await store.apply(token);
    assert.equal(res.ok, false, `expected rejection for ${label}`);
  }
  assert.deepEqual(store.snapshot(), BUNDLED_BRIDGE_CONFIG);
});

test('command approval verifier explicitly rejects bridge-config JWT typ', async () => {
  const signer = await configSigner();
  const { api } = memoryApi('0.2.112');
  const verifier = createApprovalVerifier(api, { publicKey: signer.publicKey });
  const nowS = Math.floor(Date.now() / 1000);
  const configToken = await signer.sign(baseClaims(nowS));
  const refusal = await verifier.verify({
    type: 'marketplace.execute',
    job_id: 'job-1',
    message_id: 'a'.repeat(32),
    payload: { marketplace: 'poshmark', action: 'update', listing_id: 'b'.repeat(24), request_id: 'a'.repeat(32), approval: configToken },
  }, 'acct-1');
  assert.equal(refusal?.ok, false);
  assert.equal(refusal?.approval, 'invalid');
});

test('worker pins config per operation, enforces kill-switches before fetch, and uses configured Poshmark versions', async () => {
  const c = loadWorker();
  const requests = [];
  c.fetch = async url => {
    requests.push(String(url));
    return reply(200, { data: { styles: [] } });
  };

  // Pin config on an active operation, then mutate store config — running op keeps its pinned snapshot.
  const op = c.claimNativeOperation('poshmark', 'op-1');
  assert.equal(op.config.poshmark.pm_version, BUNDLED_BRIDGE_CONFIG.poshmark.pm_version);
  c.setBridgeConfigForTest({
    poshmark: {
      app_version: '2.99',
      offer_app_version: '5.99',
      pm_version: '2026.99.00',
      likes_pm_version: 'vue3.2026.99.00',
    },
    disabled_marketplaces: ['depop'],
  });
  assert.equal(c.pinnedBridgeConfig('poshmark').poshmark.pm_version, BUNDLED_BRIDGE_CONFIG.poshmark.pm_version);
  c.releaseNativeOperation(op);

  // Next operation sees the new config and sends updated Poshmark version query params.
  assert.equal(c.pinnedBridgeConfig('poshmark').poshmark.pm_version, '2026.99.00');
  assert.equal(c.poshmarkQuery(), 'app_version=2.99&pm_version=2026.99.00');

  // Kill-switch refuses Depop before any fetch() call runs.
  let fetchCalled = false;
  c.fetch = async () => { fetchCalled = true; return reply(200, {}); };
  await assert.rejects(
    () => c.marketplaceFetch('https://webapi.depop.com/api/v2/test', { marketplace: 'depop', step: 'test', deadline: Date.now() + 5000 }),
    error => error.code === 'rejected' && error.rejected === true && /paused/i.test(error.message),
  );
  assert.equal(fetchCalled, false);
});

test('a restarted worker reads the stored config before pinning an operation, even for concurrent claims', async () => {
  const c = loadWorker();
  const nowS = Math.floor(Date.now() / 1000);
  const stored = {
    rev: 5, exp: nowS + 3600, min_bridge: null, max_bridge: null,
    cfg: { ...baseClaims(nowS).cfg, disabled_marketplaces: ['depop'] },
  };
  let reads = 0;
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  c.chrome.storage.local.get = async key => {
    reads += 1;
    await gate;
    return key === 'anteroom_bridge_config' ? { [key]: stored } : {};
  };
  let fetchCalled = false;
  c.fetch = async () => { fetchCalled = true; return reply(200, {}); };

  const claims = [c.claimNativeOperationReady('depop', 'op-cold'), c.claimNativeOperationReady('poshmark', 'op-cold-2')];
  release();
  const [depop, poshmark] = await Promise.all(claims);
  assert.equal(reads, 1);
  assert.deepEqual([...depop.config.disabled_marketplaces], ['depop']);
  assert.equal(poshmark.config.poshmark.pm_version, '2026.44.00');
  await assert.rejects(
    () => c.marketplaceFetch('https://webapi.depop.com/api/v2/test', { marketplace: 'depop', step: 'test', deadline: Date.now() + 5000 }),
    error => error.code === 'rejected' && /paused/i.test(error.message),
  );
  assert.equal(fetchCalled, false);
});

test('refresh() fetches signed token, tolerates offline errors, and expired rev still blocks downgrade', async () => {
  const signer = await configSigner();
  let nowMs = 1_800_000_000_000;
  const nowS = Math.floor(nowMs / 1000);
  const rev2 = await signer.sign(baseClaims(nowS, { rev: 2, exp: nowS + 3600 }));
  const { api } = memoryApi('0.2.112');

  // Offline failure does not throw and keeps bundled defaults.
  const offlineStore = createBridgeConfigStore(api, {
    publicKey: signer.publicKey,
    now: () => nowMs,
    fetchImpl: async () => { throw new Error('network down'); },
  });
  assert.deepEqual(await offlineStore.refresh(), { ok: false, reason: 'offline' });
  assert.deepEqual(offlineStore.snapshot(), BUNDLED_BRIDGE_CONFIG);

  // Successful refresh applies token and persists it.
  const onlineStore = createBridgeConfigStore(api, {
    publicKey: signer.publicKey,
    now: () => nowMs,
    fetchImpl: async () => reply(200, { token: rev2 }),
  });
  assert.deepEqual(await onlineStore.refresh(), { ok: true, rev: 2 });
  assert.equal(onlineStore.snapshot().poshmark.pm_version, '2026.44.00');

  // Even after rev 2 expires, a fresh store hydrating from storage falls back to defaults
  // AND still rejects a downgrade replay of rev 1.
  nowMs = (nowS + 7200) * 1000;
  const restarted = createBridgeConfigStore(api, { publicKey: signer.publicKey, now: () => nowMs });
  await restarted.hydrate();
  assert.deepEqual(restarted.snapshot(), BUNDLED_BRIDGE_CONFIG);
  const rev1Replay = await signer.sign(baseClaims(nowS + 7200, { rev: 1 }));
  assert.deepEqual(await restarted.apply(rev1Replay), { ok: false, reason: 'downgrade' });
});
