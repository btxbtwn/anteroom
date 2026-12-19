/* Browser-local site permission, form reads, relayed commands, and opt-in marketplace Cloud session upload. */
(function () {
  const ORIGIN = 'https://myanteroom.com';
  const KEY = 'anteroom_cloud_connections';
  const APPROVALS_KEY = 'anteroom_cloud_approvals';
  const CLOUD_SESSION_KEY = 'anteroom_cloud_session_connects';
  const RELAY_TOKENS_KEY = 'anteroom_cloud_relay_tokens';
  const TTL = 2 * 60 * 1000;
  const CLOUD_SESSION_TTL = 3 * 60 * 1000;
  // A remembered approval lasts this long; then the seller approves the account again.
  const APPROVAL_TTL = 30 * 24 * 60 * 60 * 1000;
  const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
  const UPLOAD_TOKEN_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.[A-Za-z0-9_-]{20,200}$/i;
  const RELAY_TOKEN_RE = UPLOAD_TOKEN_RE;
  // Local keepalive runs under MV3's 30-second idle timeout; the network beat
  // reports presence less often than that, while active /next polling also refreshes it.
  const RELAY_HEARTBEAT_MS = 20000;
  const RELAY_BEAT_REPORT_MS = 60000;
  const RELAY_RETRY_MS = 3000;
  const RELAY_IDLE_BASE_MS = 1000;
  const RELAY_IDLE_MAX_MS = 5000;
  const CLOUD_RELAY_ALARM = 'anteroom-cloud-relay';
  const CLOUD_RELAY_ALARM_PERIOD_MINUTES = 1;
  const RELAY_MAX_RUNNING = 8;
  const CLOUD_SESSION_MARKET = 'poshmark';
  const PAGE_ACTIONS = new Set(['status', 'connect', 'disconnect']);
  const APPROVAL_ACTIONS = new Set(['details', 'approve', 'deny']);
  const CLOUD_SESSION_APPROVAL_ACTIONS = new Set(['cloud_session_details', 'cloud_session_approve', 'cloud_session_deny']);
  // What a relaying Bridge runs: marketplace actions, and each named read under its own name,
  // and how it checks them: a signed approval on every relayed command, binding the photos
  // relayed with it (background/cloud-approvals.js). It no longer declares the writes-only
  // `marketplace.signed_approvals` of Bridges 0.2.56 to 0.2.67, which the server drops later.
  const RELAY_CAPABILITIES = ['marketplace.actions', 'marketplace.regions', 'marketplace.sessions', 'marketplace.sales_history', 'marketplace.promotions', 'marketplace.import', 'marketplace.form.read', 'marketplace.signed_commands', 'marketplace.cloud_connect'];

  function isHostedOrigin(value) {
    try { return new URL(value).origin === ORIGIN; } catch { return false; }
  }

  async function reinjectCloudTabs(api) {
    if (!api?.tabs?.query || !api?.scripting?.executeScript) return 0;
    let tabs;
    try {
      tabs = await api.tabs.query({ url: `${ORIGIN}/*` });
    } catch {
      return 0;
    }
    let injected = 0;
    for (const tab of Array.isArray(tabs) ? tabs : []) {
      if (!Number.isInteger(tab?.id) || !isHostedOrigin(tab.url)) continue;
      try {
        await api.scripting.executeScript({
          target: { tabId: tab.id, allFrames: false },
          files: ['cloud-marketplace-protocol.js', 'content-scripts/cloud-connection.js'],
        });
        injected += 1;
      } catch {
        // Tab closed, navigated away, or discarded mid-injection; keep going for the rest.
      }
    }
    return injected;
  }

  function isMarketplaceCookieDomain(domain, root) {
    const clean = String(domain || '').trim().toLowerCase().replace(/^\./, '');
    return clean === root || clean.endsWith(`.${root}`);
  }

  async function defaultUploadCloudSession(api, { marketplace, uploadToken, sellerRegion }) {
    if (marketplace !== CLOUD_SESSION_MARKET) return { ok: false, error: 'Unsupported cloud marketplace.' };
    if (!api.cookies?.getAll) return { ok: false, error: 'Chrome cookies API is unavailable.' };
    const domain = sellerRegion === 'CA' ? 'poshmark.ca' : 'poshmark.com';
    const rawCookies = await api.cookies.getAll({ domain });
    const cookies = (Array.isArray(rawCookies) ? rawCookies : [])
      .filter(cookie => cookie && typeof cookie.name === 'string' && typeof cookie.value === 'string' && isMarketplaceCookieDomain(cookie.domain, domain))
      .map(cookie => ({
        name: cookie.name,
        value: cookie.value,
        domain: cookie.domain,
        path: cookie.path || '/',
        secure: Boolean(cookie.secure),
        httpOnly: Boolean(cookie.httpOnly),
        sameSite: cookie.sameSite || 'unspecified',
        ...(Number.isFinite(cookie.expirationDate) ? { expirationDate: cookie.expirationDate } : {}),
      }));
    if (!cookies.some(cookie => cookie.value && cookie.name === 'jwt')) {
      return { ok: false, error: 'Sign in to Poshmark in Chrome first, then try again.' };
    }
    const userAgent = typeof navigator !== 'undefined' && typeof navigator.userAgent === 'string' ? navigator.userAgent : '';
    const response = await fetch(`${ORIGIN}/api/cloud-sessions/${marketplace}/upload`, {
      method: 'POST',
      credentials: 'omit',
      redirect: 'error',
      signal: AbortSignal.timeout(55000),
      headers: {
        'Content-Type': 'application/json',
        'X-Cloud-Upload-Token': uploadToken,
      },
      body: JSON.stringify({ cookies, user_agent: userAgent }),
    });
    const data = await response.json().catch(() => null);
    if (!response.ok || data?.ok !== true) {
      return { ok: false, error: typeof data?.detail === 'string' ? data.detail : `Upload failed (HTTP ${response.status}).` };
    }
    return { ok: true };
  }

  function createCloudConnection(api, { now = Date.now, randomId = () => crypto.randomUUID(), readForm = null, runCommand = null,
    verifyApproval = null, uploadCloudSession = null, relayFetch = null, deadline = null,
    timers = null, protocol = null } = {}) {
    // A Bridge that runs relayed commands must check the hosted API's signature on each one.
    if (runCommand && !verifyApproval) throw new Error('Relayed commands need an approval check.');
    const performCloudUpload = uploadCloudSession || (opts => defaultUploadCloudSession(api, opts));
    const fetchRelay = relayFetch || ((url, options) => fetch(url, options));
    const clock = timers || {
      setTimeout: (fn, ms) => setTimeout(fn, ms),
      clearTimeout: id => clearTimeout(id),
      setInterval: (fn, ms) => setInterval(fn, ms),
      clearInterval: id => clearInterval(id),
    };
    const timeoutSignal = deadline || (ms => (typeof AbortSignal !== 'undefined' && AbortSignal.timeout
      ? AbortSignal.timeout(ms) : undefined));
    const RelayProtocol = protocol || (typeof CloudMarketplaceProtocol !== 'undefined' ? CloudMarketplaceProtocol : null);
    // Serializing state changes prevents two tabs from overwriting each other's
    // session records across asynchronous chrome.storage operations.
    let tail = Promise.resolve();
    /**
     * @template T
     * @param {() => Promise<T>} task
     * @returns {Promise<T>}
     */
    const serial = task => {
      const result = tail.then(task);
      tail = result.then(() => undefined, () => undefined);
      return result;
    };
    const site = isHostedOrigin;
    const popup = sender => sender.id === api.runtime.id && typeof sender.url === 'string'
      && sender.url.split('#')[0] === api.runtime.getURL('cloud-connect.html');
    const sessionPopup = sender => sender.id === api.runtime.id && typeof sender.url === 'string'
      && sender.url.split('#')[0] === api.runtime.getURL('cloud-session-connect.html');
    const page = sender => sender.id === api.runtime.id && Number.isInteger(sender.tab?.id)
      && sender.frameId === 0 && typeof sender.documentId === 'string'
      && site(sender.url) && site(sender.tab.url) && (!sender.origin || sender.origin === ORIGIN);
    const status = (state, relay = false) => ({ ok: true, state, extensionVersion: api.runtime.getManifest().version,
      supportedActions: [...(readForm ? ['poshmark.form.read'] : []), ...(runCommand ? RELAY_CAPABILITIES : [])], relay });
    async function read() { return (await api.storage.session.get(KEY))[KEY] || {}; }
    async function write(records) { await api.storage.session.set({ [KEY]: records }); }
    async function readCloudSessions() { return (await api.storage.session.get(CLOUD_SESSION_KEY))[CLOUD_SESSION_KEY] || {}; }
    async function writeCloudSessions(records) { await api.storage.session.set({ [CLOUD_SESSION_KEY]: records }); }
    async function readApprovals() { return (await api.storage.local.get(APPROVALS_KEY))[APPROVALS_KEY] || {}; }
    async function writeApprovals(records) { await api.storage.local.set({ [APPROVALS_KEY]: records }); }
    async function readRelayTokens() { return (await api.storage.local.get(RELAY_TOKENS_KEY))[RELAY_TOKENS_KEY] || {}; }
    async function writeRelayTokens(records) { await api.storage.local.set({ [RELAY_TOKENS_KEY]: records }); }
    async function readRelayState() {
      try {
        const stored = await api.storage.local.get([RELAY_TOKENS_KEY, APPROVALS_KEY]);
        const tokens = stored && typeof stored === 'object' ? stored[RELAY_TOKENS_KEY] : undefined;
        const approvals = stored && typeof stored === 'object' ? stored[APPROVALS_KEY] : undefined;
        if (tokens !== undefined || approvals !== undefined) {
          return { tokens: tokens || {}, approvals: approvals || {} };
        }
      } catch { /* Fall back to separate reads. */ }
      return { tokens: await readRelayTokens(), approvals: await readApprovals() };
    }
    function updateCloudRelayAlarm(active) {
      try {
        if (active) api.alarms?.create?.(CLOUD_RELAY_ALARM, { periodInMinutes: CLOUD_RELAY_ALARM_PERIOD_MINUTES });
        else api.alarms?.clear?.(CLOUD_RELAY_ALARM);
      } catch { /* Alarms unavailable. */ }
    }
    // An approval from before approvals expired has no time and counts as expired.
    const live = approval => UUID.test(approval?.connectionId || '') && Number.isFinite(approval.approvedAt)
      && now() - approval.approvedAt < APPROVAL_TTL && approval.approvedAt <= now();
    const workerRelays = new Map();
    const relayVersion = () => {
      try { return api.runtime.getManifest().version; } catch { return ''; }
    };
    async function revokeRelayToken(token) {
      try {
        await fetchRelay(`${ORIGIN}/api/bridge-relay/token`, {
          method: 'DELETE', credentials: 'omit', redirect: 'error', signal: timeoutSignal(3000),
          headers: { 'X-Anteroom-Relay-Token': token },
        });
      } catch { /* Best effort; the token also expires. */ }
    }
    function stopWorkerRelay(accountId) {
      const state = workerRelays.get(accountId);
      if (!state) return;
      state.active = false;
      if (state.beatTimer != null) clock.clearInterval(state.beatTimer);
      if (state.retryTimer != null) clock.clearTimeout(state.retryTimer);
      if (state.idleTimer != null) clock.clearTimeout(state.idleTimer);
      if (state.wakeRetry) { const wake = state.wakeRetry; state.wakeRetry = null; wake(); }
      if (state.wakeIdle) { const wake = state.wakeIdle; state.wakeIdle = null; wake(); }
      workerRelays.delete(accountId);
      if (!workerRelays.size) updateCloudRelayAlarm(false);
    }
    async function forgetRelayTokens(accountId, { revoke = true } = {}) {
      const tokens = await readRelayTokens();
      const entry = tokens[accountId];
      stopWorkerRelay(accountId);
      if (!entry) return;
      delete tokens[accountId];
      await writeRelayTokens(tokens);
      if (revoke && typeof entry.token === 'string' && entry.token) await revokeRelayToken(entry.token);
    }
    const relayPaused = state => new Promise(resolve => {
      const done = () => { state.retryTimer = null; state.wakeRetry = null; resolve(undefined); };
      state.wakeRetry = done;
      state.retryTimer = clock.setTimeout(done, RELAY_RETRY_MS);
    });
    const relayIdle = (state, delay) => new Promise(resolve => {
      if (!state.active) { resolve(undefined); return; }
      const done = () => { state.idleTimer = null; state.wakeIdle = null; resolve(undefined); };
      state.wakeIdle = done;
      state.idleTimer = clock.setTimeout(done, delay);
    });
    async function workerHeartbeat(accountId, state) {
      if (state && !state.active) return;
      const { tokens, approvals } = await readRelayState();
      const entry = tokens[accountId];
      if (state && !state.active) return;
      if (!entry?.token || !live(approvals[accountId])) {
        if (entry?.token) await forgetRelayTokens(accountId, { revoke: true });
        else stopWorkerRelay(accountId);
        return;
      }
      const nowMs = Date.now();
      if (!state?.lastBeatAt || nowMs - state.lastBeatAt >= RELAY_BEAT_REPORT_MS) {
        if (state) state.lastBeatAt = nowMs;
        try {
          const response = await fetchRelay(`${ORIGIN}/api/bridge-relay/heartbeat`, {
            method: 'POST', credentials: 'omit', redirect: 'error', signal: timeoutSignal(15000),
            headers: { 'Content-Type': 'application/json', 'X-Anteroom-Relay-Token': entry.token },
            body: JSON.stringify({ capabilities: RELAY_CAPABILITIES, version: relayVersion() }),
          });
          if (state && !state.active) return;
          if (response?.status === 401 || response?.status === 403) await forgetRelayTokens(accountId, { revoke: false });
        } catch { /* The relay loop retries; presence expires without another beat. */ }
      }
      // Chrome may end an idle worker; extension API calls reset its idle timer.
      try { await api.runtime?.getPlatformInfo?.(); } catch { /* Older test double. */ }
    }
    function bytesToBase64(bytes) {
      let binary = '';
      for (let index = 0; index < bytes.length; index += 32768) binary += String.fromCharCode(...bytes.subarray(index, index + 32768));
      return btoa(binary);
    }
    function approvedPhotoRefs(command) {
      if (command?.type !== 'marketplace.execute' || !Array.isArray(command.payload?.photos)) return [];
      return command.payload.photos.filter(photo => typeof photo?.id === 'string' && typeof photo?.mime_type === 'string');
    }
    async function relayPhoto(accountId, token, jobId, photo) {
      const response = await fetchRelay(
        `${ORIGIN}/api/bridge-relay/jobs/${encodeURIComponent(jobId)}/photos/${encodeURIComponent(photo.id)}`,
        { credentials: 'omit', redirect: 'error', signal: timeoutSignal(60000), headers: { 'X-Anteroom-Relay-Token': token } },
      );
      if (!response?.ok) throw new Error('Could not read a listing photo.');
      return { id: photo.id, mime_type: photo.mime_type, base64: bytesToBase64(new Uint8Array(await response.arrayBuffer())) };
    }
    async function postWorkerReply(token, requestId, payload, timing) {
      try {
        await fetchRelay(`${ORIGIN}/api/bridge-relay/replies`, {
          method: 'POST', credentials: 'omit', redirect: 'error', signal: timeoutSignal(30000),
          headers: { 'Content-Type': 'application/json', 'X-Anteroom-Relay-Token': token },
          body: JSON.stringify({ request_id: requestId, payload, timing }),
        });
      } catch { /* The server's waiting action settles on its own deadline. */ }
    }
    async function executeWorkerCommand(accountId, token, raw) {
      const timing = { photos_ms: 0, photo_bytes: 0, chrome_ms: 0 };
      let command = null;
      let reply = null;
      let sent = false;
      try {
        command = RelayProtocol?.command ? RelayProtocol.command(raw) : null;
        if (!command) {
          reply = { ok: false, safe_to_retry: true, error: 'Chrome refused this action before starting it. Reload Anteroom and try again.', error_code: 'rejected' };
        } else {
          const startingApproval = (await readApprovals())[accountId];
          if (!startingApproval || !live(startingApproval)) {
            reply = { ok: false, safe_to_retry: true, error: 'Chrome disconnected before starting this action.', error_code: 'rejected' };
          } else {
            const startedPhotos = now();
            const photos = await Promise.all(approvedPhotoRefs(command).map(photo => relayPhoto(accountId, token, String(command.job_id), photo)));
            const validPhotos = RelayProtocol.photos ? RelayProtocol.photos(photos) : photos;
            if (!validPhotos) {
              reply = { ok: false, safe_to_retry: true, error: 'Could not read the listing photos. Try again.' };
            } else {
              timing.photos_ms = Math.max(0, now() - startedPhotos);
              timing.photo_bytes = validPhotos.reduce((total, photo) => total + photo.base64.length, 0);
              const refusal = await verifyApproval(command, accountId, validPhotos);
              if (refusal) reply = refusal;
              else {
                const tokens = await readRelayTokens();
                const approvals = await readApprovals();
                const current = approvals[accountId];
                if (tokens[accountId]?.token !== token || !live(current)
                    || current?.connectionId !== startingApproval.connectionId) {
                  reply = { ok: false, safe_to_retry: true, error: 'Chrome disconnected before starting this action.', error_code: 'rejected' };
                } else {
                  const { approval: _approval, ...payload } = command.payload;
                  const startedRun = now();
                  sent = true;
                  try { reply = await runCommand({ ...command, payload }, validPhotos); }
                  catch { reply = { ok: false, safe_to_retry: false, error: 'Chrome did not finish this action.', error_code: 'uncertain' }; }
                  timing.chrome_ms = Math.max(0, now() - startedRun);
                }
              }
            }
          }
        }
      } catch {
        reply = sent
          ? { ok: false, safe_to_retry: false, error: 'Chrome did not finish this action.', error_code: 'uncertain' }
          : { ok: false, safe_to_retry: true, error: 'Could not read the listing photos. Try again.' };
      }
      if (command && reply && typeof raw?.message_id === 'string' && /^[0-9a-f]{32}$/.test(raw.message_id)) {
        await postWorkerReply(token, raw.message_id, reply, timing);
      }
    }
    function startWorkerRelay(accountId) {
      if (!runCommand || !verifyApproval || workerRelays.has(accountId)) return;
      const state = { active: true, beatTimer: null, retryTimer: null, idleTimer: null, wakeRetry: null, wakeIdle: null, idleDelay: 0 };
      workerRelays.set(accountId, state);
      updateCloudRelayAlarm(true);
      void workerHeartbeat(accountId, state);
      state.beatTimer = clock.setInterval(() => { if (state.active) void workerHeartbeat(accountId, state); }, RELAY_HEARTBEAT_MS);
      const running = new Set();
      void (async () => {
        while (state.active) {
          const { tokens, approvals } = await readRelayState();
          const entry = tokens[accountId];
          if (!entry?.token || !live(approvals[accountId])) {
            if (entry?.token) await forgetRelayTokens(accountId, { revoke: true });
            else stopWorkerRelay(accountId);
            return;
          }
          if (running.size >= RELAY_MAX_RUNNING) { await Promise.race(running); continue; }
          try {
            const response = await fetchRelay(
              `${ORIGIN}/api/bridge-relay/next?capabilities=${RELAY_CAPABILITIES.join(',')}&version=${encodeURIComponent(relayVersion())}`,
              { credentials: 'omit', redirect: 'error', cache: 'no-store', signal: timeoutSignal(45000),
                headers: { 'X-Anteroom-Relay-Token': entry.token } },
            );
            if (response?.status === 401 || response?.status === 403) {
              if (!state.active) return;
              await forgetRelayTokens(accountId, { revoke: false });
              return;
            }
            if (!state.active) {
              if (response?.ok && response.status !== 204) {
                try {
                  const command = await response.json();
                  const requestId = command?.message_id;
                  if (typeof requestId === 'string' && /^[0-9a-f]{32}$/.test(requestId)) {
                    await postWorkerReply(entry.token, requestId,
                      { ok: false, safe_to_retry: true, error: 'Chrome disconnected before starting this action.', error_code: 'rejected' },
                      { photos_ms: 0, photo_bytes: 0, chrome_ms: 0 });
                  }
                } catch { /* No reply could be posted; the server deadline settles it. */ }
              }
              return;
            }
            if (response?.status === 204) {
              state.idleDelay = state.idleDelay
                ? Math.min(RELAY_IDLE_MAX_MS, state.idleDelay * 2) : RELAY_IDLE_BASE_MS;
              await relayIdle(state, state.idleDelay);
              continue;
            }
            state.idleDelay = 0;
            if (!response?.ok) throw new Error(`The relay answered ${response?.status}.`);
            const command = await response.json();
            const work = executeWorkerCommand(accountId, entry.token, command)
              .catch(() => undefined).finally(() => running.delete(work));
            running.add(work);
          } catch {
            if (!state.active) return;
            await relayPaused(state);
          }
        }
      })();
    }
    async function wakeWorkerRelays() {
      if (!runCommand || !verifyApproval) return;
      const { tokens, approvals } = await readRelayState();
      for (const accountId of Object.keys(tokens)) {
        if (tokens[accountId]?.token && live(approvals[accountId])) startWorkerRelay(accountId);
        else if (tokens[accountId]?.token) await forgetRelayTokens(accountId, { revoke: true });
      }
      if (!workerRelays.size) updateCloudRelayAlarm(false);
      else updateCloudRelayAlarm(true);
    }
    async function closeApproval(record) {
      if (Number.isInteger(record?.pending?.windowId)) {
        try { await api.windows.remove(record.pending.windowId); } catch { /* Already closed. */ }
      }
    }
    async function closeWindow(windowId) {
      if (Number.isInteger(windowId)) {
        try { await api.windows.remove(windowId); } catch { /* Already closed. */ }
      }
    }
    async function notifyCloudSessionSettled(entry, outcome) {
      if (!entry || !Number.isInteger(entry.tabId) || !api.tabs?.sendMessage) return;
      try {
        await api.tabs.sendMessage(
          Number(entry.tabId),
          {
            type: 'cloud.session.settled',
            marketplace: entry.marketplace,
            ok: outcome?.ok === true,
            ...(outcome?.cancelled ? { cancelled: true } : {}),
            ...(typeof outcome?.error === 'string' ? { error: outcome.error } : {}),
          },
          entry.documentId ? { documentId: entry.documentId } : undefined,
        );
      } catch { /* Tab may have closed or navigated away. */ }
    }
    async function clearCloudSessionsForTab(tabId) {
      const pending = await readCloudSessions();
      let changed = false;
      for (const [reqId, item] of Object.entries(pending)) {
        if (item.tabId !== Number(tabId)) continue;
        delete pending[reqId];
        changed = true;
        await closeWindow(item.windowId);
      }
      if (changed) await writeCloudSessions(pending);
    }
    async function clear(tabId) {
      const records = await read();
      const record = records[tabId];
      delete records[tabId];
      await write(records);
      await closeApproval(record);
      await clearCloudSessionsForTab(tabId);
    }
    async function disconnect(accountId) {
      const approvals = await readApprovals();
      delete approvals[accountId];
      await writeApprovals(approvals);
      await forgetRelayTokens(accountId, { revoke: true });
      const records = await read();
      for (const [id, record] of Object.entries(records)) {
        if (record.accountId !== accountId) continue;
        delete records[id];
        await closeApproval(record);
      }
      await write(records);
      const pending = await readCloudSessions();
      let changed = false;
      for (const [reqId, item] of Object.entries(pending)) {
        if (item.accountId !== accountId) continue;
        delete pending[reqId];
        changed = true;
        await closeWindow(item.windowId);
      }
      if (changed) await writeCloudSessions(pending);
    }
    async function handleRelayToken(message, sender) {
      const allowed = ['type', 'action', 'accountId', 'token'];
      if (!page(sender) || !UUID.test(message.accountId || '') || Object.keys(message).some(key => !allowed.includes(key))
          || typeof message.token !== 'string' || message.token.length > 260 || !RELAY_TOKEN_RE.test(message.token)
          || message.token.slice(0, 36).toLowerCase() !== message.accountId.toLowerCase()) {
        return { ok: false, relay: false };
      }
      const approvals = await readApprovals();
      if (!live(approvals[message.accountId])) return { ok: false, relay: false };
      const tokens = await readRelayTokens();
      const previous = tokens[message.accountId]?.token;
      if (previous) {
        // Keep the active worker's token; revoke the extra one a second tab minted.
        if (previous !== message.token) void revokeRelayToken(message.token);
        if (!workerRelays.has(message.accountId)) startWorkerRelay(message.accountId);
        return { ok: true, relay: true };
      }
      tokens[message.accountId] = { token: message.token };
      await writeRelayTokens(tokens);
      startWorkerRelay(message.accountId);
      return { ok: true, relay: true };
    }
    async function handleCloudSessionConnect(message, sender) {
      const allowed = ['type', 'action', 'accountId', 'email', 'marketplace', 'uploadToken', 'sellerRegion'];
      if (!page(sender) || !UUID.test(message.accountId || '')
          || Object.keys(message).some(key => !allowed.includes(key))
          || typeof message.email !== 'string' || message.email.length > 254 || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(message.email)
          || message.marketplace !== CLOUD_SESSION_MARKET
          || (message.sellerRegion !== undefined && message.sellerRegion !== 'CA')
          || typeof message.uploadToken !== 'string' || !UPLOAD_TOKEN_RE.test(message.uploadToken)
          || message.uploadToken.slice(0, 36).toLowerCase() !== message.accountId.toLowerCase()) {
        return { ok: false, state: 'unavailable', error: 'Invalid cloud connect request.' };
      }
      const pending = await readCloudSessions();
      const currentTime = now();
      for (const [reqId, item] of Object.entries(pending)) {
        if (currentTime - item.createdAt >= CLOUD_SESSION_TTL || (item.tabId === sender.tab.id && item.marketplace === message.marketplace)) {
          delete pending[reqId];
          await closeWindow(item.windowId);
        }
      }
      const requestId = randomId();
      const entry = {
        requestId,
        tabId: sender.tab.id,
        documentId: sender.documentId,
        accountId: message.accountId,
        email: message.email,
        marketplace: message.marketplace,
        uploadToken: message.uploadToken,
        sellerRegion: message.sellerRegion,
        createdAt: currentTime,
      };
      pending[requestId] = entry;
      await writeCloudSessions(pending);
      try {
        const win = await api.windows.create({
          url: api.runtime.getURL('cloud-session-connect.html') + '#' + requestId,
          type: 'popup',
          width: 460,
          height: 460,
          focused: true,
        });
        entry.windowId = win.id;
        await writeCloudSessions(pending);
      } catch {
        delete pending[requestId];
        await writeCloudSessions(pending);
        return { ok: false, state: 'unavailable', error: 'Could not open confirmation window.' };
      }
      return { ok: true, state: 'pending' };
    }
    async function handleCloudSessionApproval(message, sender) {
      if (!sessionPopup(sender)
          || Object.keys(message).some(key => !['type', 'action', 'requestId'].includes(key))
          || !UUID.test(message.requestId || '')) {
        return { ok: false };
      }
      const pending = await readCloudSessions();
      const entry = pending[message.requestId];
      if (!entry) return { ok: false };
      if (entry.marketplace !== CLOUD_SESSION_MARKET) return { ok: false, error: 'Unsupported cloud marketplace.' };
      if (now() - entry.createdAt >= CLOUD_SESSION_TTL) {
        delete pending[message.requestId];
        await writeCloudSessions(pending);
        return { ok: false, error: 'This request expired. Return to Anteroom Settings and try again.' };
      }
      if (message.action === 'cloud_session_details') {
        return { ok: true, email: entry.email, marketplace: entry.marketplace };
      }
      delete pending[message.requestId];
      await writeCloudSessions(pending);
      if (message.action === 'cloud_session_deny') {
        await notifyCloudSessionSettled(entry, { ok: false, cancelled: true });
        return { ok: true };
      }
      try {
        const tab = await api.tabs.get(Number(entry.tabId));
        if (!site(tab.url)) throw new Error('Tab moved');
        const reply = await api.tabs.sendMessage(
          Number(entry.tabId),
          { type: 'cloud.connection.probe', accountId: entry.accountId },
          { documentId: entry.documentId },
        );
        if (reply?.current !== true) throw new Error('Account changed');
      } catch {
        const error = 'The page or account changed. Return to Anteroom Settings and try again.';
        await notifyCloudSessionSettled(entry, { ok: false, error });
        return { ok: false, error };
      }
      return async () => {
        const result = await performCloudUpload({ marketplace: entry.marketplace, uploadToken: entry.uploadToken, ...(entry.sellerRegion ? { sellerRegion: entry.sellerRegion } : {}) });
        await notifyCloudSessionSettled(entry, result);
        return result;
      };
    }
    async function handle(message, sender) {
      if (!message || typeof message !== 'object' || message.type !== 'cloud.connection') return undefined;
      if (message.action === 'cloud_session_connect') return handleCloudSessionConnect(message, sender);
      if (CLOUD_SESSION_APPROVAL_ACTIONS.has(message.action)) return handleCloudSessionApproval(message, sender);
      if (message.action === 'relay_token') return handleRelayToken(message, sender);
      if (PAGE_ACTIONS.has(message.action)) {
        const allowed = ['type', 'action', 'accountId', ...(message.action === 'connect' ? ['email'] : [])];
        if (!page(sender) || !UUID.test(message.accountId || '') || Object.keys(message).some(key => !allowed.includes(key))) return { ok: false };
        if (message.action === 'connect' && (typeof message.email !== 'string' || message.email.length > 254 || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(message.email))) return { ok: false };
        const records = await read();
        const id = sender.tab.id;
        let record = records[id];
        if (message.action === 'disconnect') {
          await disconnect(message.accountId);
          return status('disconnected');
        }
        // Identity labels are supplied by the signed-in page, not an API
        // credential. Never revive a different account's connection in this tab.
        if (record && record.accountId !== message.accountId) {
          await closeApproval(record);
          delete records[id];
          record = null;
          await write(records);
        }
        if (record?.pending && now() - record.pending.createdAt >= TTL) {
          await closeApproval(record);
          delete records[id];
          record = null;
          await write(records);
        }
        const approvals = await readApprovals();
        const approval = approvals[message.accountId];
        if (approval && !live(approval)) {
          // Expired: forget it, so Connect asks the seller in the extension's window again.
          delete approvals[message.accountId];
          await writeApprovals(approvals);
          await forgetRelayTokens(message.accountId, { revoke: true });
        }
        if (live(approval)) {
          await closeApproval(record);
          records[id] = { accountId: message.accountId, approved: true, connectionId: approval.connectionId };
          await write(records);
          const tokens = await readRelayTokens();
          return status('connected', Boolean(tokens[message.accountId]?.token));
        }
        if (record?.approved) {
          delete records[id];
          record = null;
          await write(records);
        }
        if (record?.pending) {
          if (message.action === 'connect') {
            if (record.pending.documentId === sender.documentId) {
              if (Number.isInteger(record.pending.windowId) && api.windows?.update) {
                try {
                  await api.windows.update(record.pending.windowId, { focused: true });
                  return status('pending');
                } catch {
                  // Window was closed or missing; replace it with a fresh approval popup below.
                  await closeApproval(record);
                  delete records[id];
                  record = null;
                  await write(records);
                }
              } else {
                return status('pending');
              }
            } else {
              // Different document (page reloaded): close the stale popup and recreate bound to sender.documentId.
              await closeApproval(record);
              delete records[id];
              record = null;
              await write(records);
            }
          } else {
            return status('pending');
          }
        }
        if (message.action === 'status') {
          await forgetRelayTokens(message.accountId, { revoke: true });
          return status('disconnected');
        }
        const requestId = randomId();
        const pending = { requestId, documentId: sender.documentId, createdAt: now(), email: message.email };
        records[id] = { accountId: message.accountId, pending };
        await write(records);
        try {
          const window = await api.windows.create({ url: api.runtime.getURL('cloud-connect.html') + '#' + requestId,
            type: 'popup', width: 460, height: 440, focused: true });
          pending.windowId = window.id;
          await write(records);
        } catch {
          delete records[id]; await write(records); return { ok: false };
        }
        return status('pending');
      }
      if (!APPROVAL_ACTIONS.has(message.action) || !popup(sender)
          || Object.keys(message).some(key => !['type', 'action', 'requestId'].includes(key)) || !UUID.test(message.requestId || '')) return { ok: false };
      const records = await read();
      const entry = Object.entries(records).find(([, record]) => record.pending?.requestId === message.requestId);
      if (!entry) return { ok: false };
      const [id, record] = entry;
      if (now() - record.pending.createdAt >= TTL) { await clear(id); return { ok: false }; }
      if (message.action === 'details') return { ok: true, email: record.pending.email };
      if (message.action === 'deny') { await clear(id); return { ok: true }; }
      try {
        const tab = await api.tabs.get(Number(id));
        if (!site(tab.url)) throw new Error('Tab moved');
        // Target the exact document that requested approval. Reloading, closing
        // or signing out before approving invalidates the outstanding request.
        const reply = await api.tabs.sendMessage(Number(id), { type: 'cloud.connection.probe', accountId: record.accountId },
          { documentId: record.pending.documentId });
        if (reply?.current !== true) throw new Error('Account changed');
      } catch { await clear(id); return { ok: false }; }
      const connectionId = randomId();
      const approvals = await readApprovals();
      approvals[record.accountId] = { connectionId, approvedAt: now() };
      await writeApprovals(approvals);
      records[id] = { accountId: record.accountId, approved: true, connectionId };
      await write(records);
      return { ok: true };
    }
    // A checker for the page's approved connection, document and account, or null when it has none.
    async function approvedPage(message, sender) {
      const granted = async () => {
        const record = (await read())[sender.tab.id];
        const approval = (await readApprovals())[message.accountId];
        return record?.approved && record.accountId === message.accountId && live(approval)
          && approval.connectionId === record.connectionId ? record.connectionId : null;
      };
      const connection = await serial(granted);
      if (!connection) return null;
      return async function current() {
        if (await serial(granted) !== connection) return false;
        try {
          const tab = await api.tabs.get(sender.tab.id);
          if (!site(tab.url)) return false;
          const reply = await api.tabs.sendMessage(sender.tab.id, { type: 'cloud.connection.probe', accountId: message.accountId }, { documentId: sender.documentId });
          if (reply?.current !== true) return false;
          return await serial(granted) === connection;
        } catch { return false; }
      };
    }
    async function readMarketplace(message, sender) {
      if (!readForm || !page(sender) || !UUID.test(message.accountId || '')
          || Object.keys(message).some(key => !['type', 'action', 'accountId', 'listing'].includes(key))) return { ok: false, error_code: 'not_connected' };
      const listing = CloudMarketplaceProtocol.listing(message.listing);
      if (!listing) return { ok: false, error_code: 'invalid_input' };
      const current = await approvedPage(message, sender);
      if (!current) return { ok: false, error_code: 'not_connected' };
      if (!await current()) return { ok: false, error_code: 'account_changed' };
      // Catalog I/O stays outside the state queue so sign-out can clear the
      // permission immediately. Recheck both connection and document afterwards.
      const result = await readForm(listing);
      if (!await current()) return { ok: false, error_code: 'account_changed' };
      return result;
    }
    async function relayCommand(message, sender) {
      if (!runCommand || !page(sender) || !UUID.test(message.accountId || '')
          || Object.keys(message).some(key => !['type', 'action', 'accountId', 'command', 'photos'].includes(key))) return { ok: false, error_code: 'not_connected' };
      const command = CloudMarketplaceProtocol.command(message.command);
      const photos = CloudMarketplaceProtocol.photos(message.photos);
      if (!command || !photos) return { ok: false, error_code: 'invalid_input' };
      const current = await approvedPage(message, sender);
      if (!current) return { ok: false, error_code: 'not_connected' };
      if (!await current()) return { ok: false, error_code: 'account_changed' };
      // A command runs only with the hosted API's signed approval for this account,
      // exactly this command and exactly these photos. The refusal goes back to the
      // hosted API, which shows it.
      const refusal = await verifyApproval(command, message.accountId, photos);
      if (refusal) return { ok: true, reply: refusal };
      const { approval: _approval, ...payload } = command.payload;
      // The marketplace call runs outside the state queue, like a form read. Its
      // reply goes back to the hosted API even if the page then signs out, so
      // a finished List is never mistaken for one that did not happen.
      const reply = await runCommand({ ...command, payload }, photos);
      if (command.type === 'marketplace.form' && !await current()) return { ok: false, error_code: 'account_changed' };
      return { ok: true, reply };
    }
    return {
      handle: (message, sender) => message?.type === 'cloud.connection' && message.action === 'poshmark_form'
        ? readMarketplace(message, sender)
        : message?.type === 'cloud.connection' && message.action === 'marketplace_command'
          ? relayCommand(message, sender) : serial(() => handle(message, sender)).then(result => typeof result === 'function' ? result() : result),
      wake: () => wakeWorkerRelays(),
      clear: id => serial(() => clear(id)),
      navigated: (id, change) => change.url && !site(change.url) ? serial(() => clear(id)) : Promise.resolve(),
      closedApproval: windowId => serial(async () => {
        const records = await read();
        let changed = false;
        for (const [id, record] of Object.entries(records)) {
          if (record.pending?.windowId === windowId) { delete records[id]; changed = true; }
        }
        if (changed) await write(records);
        const pending = await readCloudSessions();
        let sessionChanged = false;
        const closedEntries = [];
        for (const [reqId, item] of Object.entries(pending)) {
          if (item.windowId === windowId) { delete pending[reqId]; closedEntries.push(item); sessionChanged = true; }
        }
        if (sessionChanged) {
          await writeCloudSessions(pending);
          for (const item of closedEntries) {
            await notifyCloudSessionSettled(item, { ok: false, cancelled: true });
          }
        }
      }),
    };
  }
  if (typeof module !== 'undefined') module.exports = { createCloudConnection, defaultUploadCloudSession, reinjectCloudTabs, ORIGIN, RELAY_CAPABILITIES };
  else {
    const bridge = createCloudConnection(chrome, { readForm: readCloudPoshmarkForm, runCommand: runCloudMarketplaceCommand,
      verifyApproval: CloudApprovals.createApprovalVerifier(chrome).verify, protocol: CloudMarketplaceProtocol });
    chrome.alarms?.onAlarm?.addListener?.(alarm => {
      if (alarm?.name === CLOUD_RELAY_ALARM) void bridge.wake();
    });
    chrome.runtime.onStartup?.addListener?.(() => { void bridge.wake(); });
    chrome.runtime.onInstalled?.addListener?.(() => { void bridge.wake(); });
    chrome.runtime.onMessage.addListener((message, sender, reply) => {
      if (message?.type !== 'cloud.connection') return;
      if (typeof beginBridgeRequest === 'function') beginBridgeRequest();
      bridge.handle(message, sender).then(reply, () => reply({ ok: false })).finally(() => {
        if (typeof endBridgeRequest === 'function') endBridgeRequest();
      });
      return true;
    });
    chrome.runtime.onInstalled?.addListener?.(details => {
      if (details?.reason === 'install' || details?.reason === 'update') {
        void reinjectCloudTabs(chrome).catch(() => {});
      }
    });
    chrome.tabs.onRemoved.addListener(id => { void bridge.clear(id).catch(() => {}); });
    chrome.tabs.onUpdated.addListener((id, change) => { void bridge.navigated(id, change).catch(() => {}); });
    chrome.windows.onRemoved?.addListener(id => { void bridge.closedApproval(id).catch(() => {}); });
  }
})();
