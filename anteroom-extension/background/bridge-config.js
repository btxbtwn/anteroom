/* Signed remote config for safe, non-executable Anteroom Bridge parameters.
   Only bounded Poshmark version tokens and emergency marketplace kill-switches
   are accepted here. Executable logic, URLs, headers, selectors, and Mercari
   GraphQL operation hashes remain packaged in this extension.
   Verified with its own dedicated ES256 keypair (separate from cloud-approvals.js),
   with strict protected `typ`, audience, schema, Bridge version range, expiry,
   monotonic revision (no downgrades), atomic storage, and per-operation pinning. */
(function () {
  // Dedicated ECDSA P-256 public key for ANTEROOM_BRIDGE_CONFIG_SIGNING_KEY
  // (docs/hosted-production.md). Never share with BRIDGE_APPROVAL_PUBLIC_KEY.
  // While empty, or when offline, the Bridge safely uses BUNDLED_BRIDGE_CONFIG.
  const BRIDGE_CONFIG_PUBLIC_KEY = '';
  const CONFIG_URL = 'https://myanteroom.com/api/bridge-config';
  const STORAGE_KEY = 'anteroom_bridge_config';
  const TOKEN_TYPE = 'anteroom-bridge-config+jwt';
  const ISSUER = 'anteroom';
  const AUDIENCE = 'anteroom-bridge-config';
  const SCHEMA_VERSION = 1;
  const LEEWAY_S = 60;
  const MAX_LIFE_S = 30 * 86400;
  const REFRESH_TIMEOUT_MS = 10000;
  const TOKEN_RE = /^[A-Za-z0-9_-]{10,200}\.[A-Za-z0-9_-]{10,4000}\.[A-Za-z0-9_-]{80,90}$/;
  const APP_VERSION_RE = /^\d{1,3}\.\d{1,4}(?:\.\d{1,4})?$/;
  const PM_VERSION_RE = /^\d{4}\.\d{1,3}\.\d{1,3}$/;
  const LIKES_PM_VERSION_RE = /^[a-z0-9]{1,12}\.\d{4}\.\d{1,3}\.\d{1,3}$/;
  const SEMVER_RE = /^\d{1,4}\.\d{1,4}\.\d{1,4}$/;
  const MARKETPLACES = new Set(['poshmark', 'mercari', 'depop']);

  function deepFreeze(value) {
    if (value && typeof value === 'object') {
      Object.freeze(value);
      for (const child of Object.values(value)) deepFreeze(child);
    }
    return value;
  }

  const BUNDLED_BRIDGE_CONFIG = deepFreeze({
    poshmark: {
      app_version: '2.55',
      offer_app_version: '5.04',
      pm_version: '2026.43.00',
      likes_pm_version: 'vue3.2026.43.00',
    },
    disabled_marketplaces: [],
  });

  function bytes(text) {
    const base64 = text.replace(/-/g, '+').replace(/_/g, '/');
    return Uint8Array.from(atob(base64 + '='.repeat((4 - base64.length % 4) % 4)), char => char.charCodeAt(0));
  }

  function compareSemver(a, b) {
    const pa = String(a || '').split('.').map(Number);
    const pb = String(b || '').split('.').map(Number);
    for (let i = 0; i < 3; i += 1) {
      if ((pa[i] || 0) !== (pb[i] || 0)) return (pa[i] || 0) - (pb[i] || 0);
    }
    return 0;
  }

  function versionInRange(version, minBridge, maxBridge) {
    if (!SEMVER_RE.test(String(version || ''))) return true;
    if (minBridge && compareSemver(version, minBridge) < 0) return false;
    if (maxBridge && compareSemver(version, maxBridge) > 0) return false;
    return true;
  }

  function validateConfigObject(raw) {
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
    for (const key of Object.keys(raw)) {
      if (key !== 'poshmark' && key !== 'disabled_marketplaces') return null;
    }
    const poshmark = { ...BUNDLED_BRIDGE_CONFIG.poshmark };
    if (Object.hasOwn(raw, 'poshmark')) {
      const p = raw.poshmark;
      if (!p || typeof p !== 'object' || Array.isArray(p)) return null;
      const rules = {
        app_version: APP_VERSION_RE,
        offer_app_version: APP_VERSION_RE,
        pm_version: PM_VERSION_RE,
        likes_pm_version: LIKES_PM_VERSION_RE,
      };
      for (const key of Object.keys(p)) {
        if (!Object.hasOwn(rules, key)) return null;
        if (typeof p[key] !== 'string' || !rules[key].test(p[key])) return null;
        poshmark[key] = p[key];
      }
    }
    let disabled = [];
    if (Object.hasOwn(raw, 'disabled_marketplaces')) {
      const list = raw.disabled_marketplaces;
      if (!Array.isArray(list) || list.length > MARKETPLACES.size) return null;
      const seen = new Set();
      for (const entry of list) {
        if (typeof entry !== 'string' || !MARKETPLACES.has(entry) || seen.has(entry)) return null;
        seen.add(entry);
      }
      disabled = [...seen];
    }
    return deepFreeze({ poshmark, disabled_marketplaces: disabled });
  }

  function createBridgeConfigStore(api, {
    publicKey = BRIDGE_CONFIG_PUBLIC_KEY,
    now = Date.now,
    subtle = crypto.subtle,
    bridgeVersion = null,
    fetchImpl = null,
    configUrl = CONFIG_URL,
  } = {}) {
    let importedKey = null;
    let cachedRecord = null;
    let highestRev = 0;
    let hydrated = null;
    let tail = Promise.resolve();

    function currentVersion() {
      return bridgeVersion || api?.runtime?.getManifest?.()?.version || '';
    }

    function recordUsable(record) {
      if (!record || typeof record !== 'object') return false;
      if (!Number.isSafeInteger(record.rev) || record.rev < 1) return false;
      if (!Number.isFinite(record.exp) || now() / 1000 > record.exp + LEEWAY_S) return false;
      if (!versionInRange(currentVersion(), record.min_bridge, record.max_bridge)) return false;
      return Boolean(validateConfigObject(record.cfg));
    }

    // One shared read: concurrent cold-start callers all wait for the stored record.
    function hydrate() {
      hydrated ||= load();
      return hydrated;
    }

    async function load() {
      try {
        const stored = (await api?.storage?.local?.get?.(STORAGE_KEY))?.[STORAGE_KEY];
        if (stored && Number.isSafeInteger(stored.rev) && stored.rev > highestRev) {
          highestRev = stored.rev;
        }
        if (recordUsable(stored)) {
          cachedRecord = { ...stored, cfg: validateConfigObject(stored.cfg) };
        }
      } catch {
        // Offline or storage unavailable: keep bundled defaults.
      }
      return cachedRecord;
    }

    function snapshot() {
      if (cachedRecord && recordUsable(cachedRecord)) return cachedRecord.cfg;
      return BUNDLED_BRIDGE_CONFIG;
    }

    function apply(token) {
      const run = tail.then(async () => {
        if (!publicKey) return { ok: false, reason: 'no_key' };
        if (typeof token !== 'string' || !TOKEN_RE.test(token)) return { ok: false, reason: 'invalid' };
        const [head, body, signature] = token.split('.');
        let header;
        let claims;
        try {
          header = JSON.parse(new TextDecoder().decode(bytes(head)));
          claims = JSON.parse(new TextDecoder().decode(bytes(body)));
        } catch {
          return { ok: false, reason: 'invalid' };
        }
        if (header?.alg !== 'ES256' || header?.typ !== TOKEN_TYPE || !claims || typeof claims !== 'object') {
          return { ok: false, reason: 'invalid' };
        }
        try {
          importedKey ||= subtle.importKey('spki', bytes(publicKey), { name: 'ECDSA', namedCurve: 'P-256' }, false, ['verify']);
          const valid = await subtle.verify(
            { name: 'ECDSA', hash: 'SHA-256' },
            await importedKey,
            bytes(signature),
            new TextEncoder().encode(`${head}.${body}`),
          );
          if (!valid) return { ok: false, reason: 'invalid' };
        } catch {
          importedKey = null;
          return { ok: false, reason: 'invalid' };
        }

        if (claims.iss !== ISSUER || claims.aud !== AUDIENCE || claims.schema !== SCHEMA_VERSION) {
          return { ok: false, reason: 'invalid' };
        }
        if (!Number.isSafeInteger(claims.rev) || claims.rev < 1
            || !Number.isInteger(claims.iat) || !Number.isInteger(claims.exp)
            || claims.exp <= claims.iat || claims.exp - claims.iat > MAX_LIFE_S) {
          return { ok: false, reason: 'invalid' };
        }
        const seconds = now() / 1000;
        if (seconds > claims.exp + LEEWAY_S || claims.iat > seconds + LEEWAY_S) {
          return { ok: false, reason: 'expired' };
        }
        const minBridge = Object.hasOwn(claims, 'min_bridge') ? claims.min_bridge : null;
        const maxBridge = Object.hasOwn(claims, 'max_bridge') ? claims.max_bridge : null;
        if ((minBridge !== null && (typeof minBridge !== 'string' || !SEMVER_RE.test(minBridge)))
            || (maxBridge !== null && (typeof maxBridge !== 'string' || !SEMVER_RE.test(maxBridge)))) {
          return { ok: false, reason: 'invalid' };
        }
        if (!versionInRange(currentVersion(), minBridge, maxBridge)) {
          return { ok: false, reason: 'incompatible_version' };
        }
        const cfg = validateConfigObject(claims.cfg);
        if (!cfg) return { ok: false, reason: 'invalid_config' };

        await hydrate();
        const existing = cachedRecord;
        if (claims.rev < highestRev) return { ok: false, reason: 'downgrade' };
        if (existing && claims.rev === existing.rev) {
          if (JSON.stringify(cfg) !== JSON.stringify(existing.cfg) || claims.exp < existing.exp) {
            return { ok: false, reason: 'downgrade' };
          }
        }

        const nextRecord = { rev: claims.rev, exp: claims.exp, min_bridge: minBridge, max_bridge: maxBridge, cfg };
        await api?.storage?.local?.set?.({ [STORAGE_KEY]: nextRecord });
        cachedRecord = nextRecord;
        highestRev = Math.max(highestRev, claims.rev);
        return { ok: true, rev: claims.rev };
      });
      tail = run.then(() => undefined, () => undefined);
      return run;
    }

    async function refresh() {
      if (!publicKey) return { ok: false, reason: 'no_key' };
      const fn = fetchImpl || globalThis.fetch;
      if (typeof fn !== 'function') return { ok: false, reason: 'offline' };
      try {
        const response = await fn(configUrl, {
          credentials: 'omit',
          cache: 'no-store',
          signal: AbortSignal.timeout(REFRESH_TIMEOUT_MS),
        });
        if (!response?.ok) return { ok: false, reason: 'http_error' };
        const data = await response.json();
        if (!data || typeof data.token !== 'string') return { ok: false, reason: 'empty' };
        return await apply(data.token);
      } catch {
        return { ok: false, reason: 'offline' };
      }
    }

    function setForTest(raw) {
      const cfg = validateConfigObject(raw);
      if (!cfg) throw new Error('Invalid test Bridge config');
      cachedRecord = { rev: 999999, exp: Math.floor(now() / 1000) + 3600, min_bridge: null, max_bridge: null, cfg };
      hydrated = Promise.resolve(cachedRecord);
      return cfg;
    }

    return { hydrate, snapshot, apply, refresh, setForTest };
  }

  const defaultStore = typeof chrome !== 'undefined' ? createBridgeConfigStore(chrome) : null;

  function currentBridgeConfig() {
    return defaultStore ? defaultStore.snapshot() : BUNDLED_BRIDGE_CONFIG;
  }

  async function hydrateBridgeConfig() {
    if (defaultStore) await defaultStore.hydrate();
    return currentBridgeConfig();
  }

  async function refreshBridgeConfig() {
    return defaultStore ? await defaultStore.refresh() : { ok: false, reason: 'no_store' };
  }

  function pinnedBridgeConfig(marketplace) {
    const op = typeof nativeOperationFor === 'function' ? nativeOperationFor(marketplace) : null;
    return op?.config || currentBridgeConfig();
  }

  function setBridgeConfigForTest(raw) {
    if (!defaultStore) throw new Error('Bridge config store unavailable');
    return defaultStore.setForTest(raw);
  }

  const exportsObj = {
    BUNDLED_BRIDGE_CONFIG,
    BRIDGE_CONFIG_PUBLIC_KEY,
    createBridgeConfigStore,
    validateConfigObject,
  };
  if (typeof module !== 'undefined') module.exports = exportsObj;
  else {
    globalThis.BridgeConfig = exportsObj;
    globalThis.BUNDLED_BRIDGE_CONFIG = BUNDLED_BRIDGE_CONFIG;
    globalThis.currentBridgeConfig = currentBridgeConfig;
    globalThis.hydrateBridgeConfig = hydrateBridgeConfig;
    globalThis.refreshBridgeConfig = refreshBridgeConfig;
    globalThis.pinnedBridgeConfig = pinnedBridgeConfig;
    globalThis.setBridgeConfigForTest = setBridgeConfigForTest;
  }
})();
