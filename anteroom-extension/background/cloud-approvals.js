/* The hosted API's signed approval on each relayed command, checked before the Bridge runs it.
   Any script on the Anteroom page can hand the Bridge a command, so the page's own
   `confirm: true` is not the seller's confirmation. The hosted API signs the command
   it accepted (services/bridge_approvals.py); this checks that signature, its expiry,
   the account, command, marketplace, action and listing it names, a hash of the whole
   command, the SHA-256 of each photo relayed beside it, and that the approval has not
   been used before. */
(function () {
  // The hosted API's ES256 public key: the base64 body of the PEM that
  // `openssl ec -in bridge-signing.pem -pubout` prints, without its BEGIN/END lines.
  // Set it before releasing the Bridge (docs/hosted-production.md, **Bridge approval key**).
  // While it is empty, the Bridge refuses every command the web relays.
  const BRIDGE_APPROVAL_PUBLIC_KEY = 'MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAETSODemzvbkZtbvrN9kXt4ERklx7tQbbrqLkgX6QwByD/MFVX1TWzNeYgtsP5Gx0G4eLKXbCrCT1emOHbRIYq+A==';
  const USED_KEY = 'anteroom_used_approvals';
  const BUCKETS_KEY = 'anteroom_approval_buckets';
  // Allowed clock difference between this computer and the server.
  const LEEWAY_S = 60;
  // The longest life an approval may claim; the server issues five minutes.
  const MAX_LIFE_S = 600;
  // Cap stored nonces alongside the 660 s TTL so a burst cannot fill chrome.storage.local.
  const MAX_USED_APPROVALS = 2000;
  // Bound both replay maps to 1 MiB of the shared local storage quota, leaving
  // room for journals. Ordinary commands cannot consume the last eighth, which
  // is reserved for cancellation. Never evict a live nonce to admit new work.
  const MAX_REPLAY_BYTES = 1024 * 1024;
  // The claims carry an id and SHA-256 for each of up to 30 photos.
  const TOKEN = /^[A-Za-z0-9_-]{10,200}\.[A-Za-z0-9_-]{10,10000}\.[A-Za-z0-9_-]{80,90}$/;
  const REFUSALS = {
    no_key: 'This copy of Anteroom Bridge has no approval key, so it does not run marketplace actions from the web. Install the released Anteroom Bridge.',
    unsigned: 'Anteroom did not sign this action, so Chrome did not run it. Reload Anteroom and try again.',
    expired: 'This action\'s approval expired before Chrome received it. Check this computer\'s clock, then try again.',
    invalid: 'Chrome did not run this action because its approval is not valid. Reload Anteroom and try again.',
    mismatch: 'Chrome did not run this action because it is not the one Anteroom approved. Reload Anteroom and try again.',
    capacity: 'Chrome cannot accept more approvals yet. Wait a few minutes, then start the action again in Anteroom.',
    replayed: 'Chrome already ran this approval once. Start the action again in Anteroom.',
    photos: 'Chrome did not run this action because its photos are not the ones Anteroom approved. Reload Anteroom and try again.',
  };

  function bytes(text) {
    const base64 = text.replace(/-/g, '+').replace(/_/g, '/');
    return Uint8Array.from(atob(base64 + '='.repeat((4 - base64.length % 4) % 4)), char => char.charCodeAt(0));
  }
  function base64Bytes(text) {
    const binary = atob(text);
    const data = new Uint8Array(binary.length);
    for (let index = 0; index < binary.length; index += 1) data[index] = binary.charCodeAt(index);
    return data;
  }
  function base64url(data) {
    return btoa(String.fromCharCode(...data)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  }
  // Sorted-key JSON of the parsed command, as the server writes it before hashing.
  function canonical(value) {
    if (value === undefined) return 'null';
    if (Array.isArray(value)) return '[' + value.map(canonical).join(',') + ']';
    if (value && typeof value === 'object') {
      return '{' + Object.keys(value).sort().map(key => JSON.stringify(key) + ':' + canonical(value[key])).join(',') + '}';
    }
    return JSON.stringify(value);
  }

  function createApprovalVerifier(api, { publicKey = BRIDGE_APPROVAL_PUBLIC_KEY, now = Date.now, subtle = crypto.subtle, maxUsed = MAX_USED_APPROVALS, maxStorageBytes = MAX_REPLAY_BYTES } = {}) {
    let key = null;
    let tail = Promise.resolve();
    async function commandHash(command) {
      const { approval: _approval, ...payload } = command.payload;
      const body = canonical({ type: command.type, job_id: command.job_id, message_id: command.message_id, payload });
      return base64url(new Uint8Array(await subtle.digest('SHA-256', new TextEncoder().encode(body))));
    }
    // Each relayed photo must be one the approval names, with exactly the bytes it hashed.
    async function photosMatch(claims, photos) {
      if (!photos.length) return true;
      if (!Array.isArray(claims.pho)) return false;
      const approved = new Map();
      for (const entry of claims.pho) {
        if (!entry || typeof entry.id !== 'string' || typeof entry.sha256 !== 'string') return false;
        approved.set(entry.id, entry.sha256.toLowerCase());
      }
      for (const photo of photos) {
        if (!approved.has(photo.id)) return false;
        let rawBytes;
        if (photo.bytes instanceof Uint8Array) {
          rawBytes = photo.bytes;
        } else if (typeof photo.base64 === 'string') {
          if (photo.base64.length > 28_000_000) return false;
          rawBytes = base64Bytes(photo.base64);
        } else {
          return false;
        }
        const digest = new Uint8Array(await subtle.digest('SHA-256', rawBytes));
        if ([...digest].map(byte => byte.toString(16).padStart(2, '0')).join('') !== approved.get(photo.id)) return false;
      }
      return true;
    }
    // Remember each approval until it expires, so a copy of it cannot run again.
    // Partition capacity per account and reserve a separate bucket for Cancel so one
    // high-volume account cannot exhaust another bucket. The shared byte budget
    // below still bounds physical storage across all accounts.
    function use(id, expires, bucket) {
      const result = tail.then(async () => {
        const used = (await api.storage.local.get(USED_KEY))[USED_KEY] || {};
        const buckets = (await api.storage.local.get(BUCKETS_KEY))[BUCKETS_KEY] || {};
        const seconds = now() / 1000;
        let migrated = false;
        let bucketCount = 0;
        for (const [nonce, raw] of Object.entries(used)) {
          const until = typeof raw === 'number' ? raw : raw?.exp;
          const entryBucket = typeof raw === 'number' ? (buckets[nonce] || '') : (raw?.b || '');
          if (!Number.isFinite(until) || until + LEEWAY_S < seconds) {
            delete used[nonce];
          } else {
            if (typeof raw !== 'number') {
              used[nonce] = until;
              buckets[nonce] = entryBucket;
              migrated = true;
            }
            if (entryBucket === bucket) bucketCount += 1;
          }
        }
        for (const nonce of Object.keys(buckets)) {
          if (!Object.hasOwn(used, nonce)) delete buckets[nonce];
        }
        // Keep the original numeric map readable by installed older versions.
        // Normalize records from the object format before any early refusal too.
        if (migrated) await api.storage.local.set({ [USED_KEY]: used, [BUCKETS_KEY]: buckets });
        if (Object.hasOwn(used, id)) return 'replayed';
        const cap = Number.isInteger(maxUsed) && maxUsed > 0 ? maxUsed : MAX_USED_APPROVALS;
        if (bucketCount >= cap) return 'capacity';
        used[id] = expires;
        buckets[id] = bucket;
        const budget = Number.isInteger(maxStorageBytes) && maxStorageBytes > 0 ? maxStorageBytes : MAX_REPLAY_BYTES;
        const limit = bucket === 'cancel' || bucket.startsWith('cancel:') ? budget : Math.floor(budget * 7 / 8);
        const storedBytes = new TextEncoder().encode(
          USED_KEY + JSON.stringify(used) + BUCKETS_KEY + JSON.stringify(buckets),
        ).byteLength;
        if (storedBytes > limit) return 'capacity';
        await api.storage.local.set({ [USED_KEY]: used, [BUCKETS_KEY]: buckets });
        return null;
      });
      tail = result.then(() => undefined, () => undefined);
      return result;
    }
    async function check(command, accountId, photos) {
      if (!publicKey) return 'no_key';
      const token = command.payload.approval;
      if (typeof token !== 'string') return 'unsigned';
      if (!TOKEN.test(token)) return 'invalid';
      const [head, body, signature] = token.split('.');
      let header; let claims;
      try {
        header = JSON.parse(new TextDecoder().decode(bytes(head)));
        claims = JSON.parse(new TextDecoder().decode(bytes(body)));
      } catch { return 'invalid'; }
      if (header?.alg !== 'ES256' || (header?.typ !== undefined && header.typ !== 'JWT') || !claims || typeof claims !== 'object') return 'invalid';
      try {
        key ||= subtle.importKey('spki', bytes(publicKey), { name: 'ECDSA', namedCurve: 'P-256' }, false, ['verify']);
        const valid = await subtle.verify({ name: 'ECDSA', hash: 'SHA-256' }, await key, bytes(signature),
          new TextEncoder().encode(`${head}.${body}`));
        if (!valid) return 'invalid';
      } catch { key = null; return 'invalid'; }
      if (claims.iss !== 'anteroom' || claims.aud !== 'anteroom-bridge' || !Number.isInteger(claims.iat)
          || !Number.isInteger(claims.exp) || claims.exp <= claims.iat || claims.exp - claims.iat > MAX_LIFE_S
          || typeof claims.jti !== 'string' || !/^[0-9a-f]{32}$/.test(claims.jti)) return 'invalid';
      const seconds = now() / 1000;
      if (seconds > claims.exp + LEEWAY_S || claims.iat > seconds + LEEWAY_S) return 'expired';
      const p = command.payload;
      if (String(claims.sub || '').toLowerCase() !== String(accountId || '').toLowerCase() || claims.cmd !== command.type
          || claims.mkt !== (p.marketplace ?? null) || claims.act !== (p.action ?? null) || claims.lid !== (p.listing_id ?? null)
          || claims.job !== (command.job_id ?? null) || claims.mid !== command.message_id
          || claims.sha !== await commandHash(command)) return 'mismatch';
      // Checked before the approval is used, so the page can still send the approved bytes.
      if (!await photosMatch(claims, photos)) return 'photos';
      const acct = String(accountId || '').toLowerCase();
      const bucket = command.type === 'job.cancel'
        ? (acct ? `cancel:${acct}` : 'cancel')
        : acct ? `acct:${acct}` : '';
      return await use(claims.jti, claims.exp, bucket);
    }
    return {
      // Null when the command may run with `photos`; otherwise the Bridge's refusal, which
      // reaches the hosted API. Every relayed command needs one, reads and Cancel included.
      async verify(command, accountId, photos = []) {
        const code = await check(command, accountId, photos);
        if (!code) return null;
        console.warn(`[BRIDGE] Refused ${command.type}: approval ${code}`);
        return { ok: false, safe_to_retry: true, error: REFUSALS[code], error_code: 'rejected', approval: code };
      },
    };
  }
  const exported = { createApprovalVerifier, canonical, BRIDGE_APPROVAL_PUBLIC_KEY };
  if (typeof module !== 'undefined') module.exports = exported;
  else globalThis.CloudApprovals = exported;
})();
