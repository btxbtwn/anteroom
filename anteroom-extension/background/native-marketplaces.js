// Native forms use the seller's active session (Chrome locally, or encrypted
// Poshmark Cloud session when explicitly connected by the seller).
// Single-use mutation commands are journaled; reconnects only read results.
// A listing action holds only its own marketplace, so different marketplaces run
// side by side. Delist and promotions hold every marketplace ('*').
const nativeOperations = new Map();

function nativeOperationFor(marketplace) {
  return nativeOperations.get(marketplace) || nativeOperations.get('*') || null;
}

function nativeOperationsRunning() {
  return nativeOperations.size > 0;
}

// Answers a request from Anteroom. Anteroom matches the reply by request_id.
function sendBrowserResult(msg, result) {
  const payload = msg.payload || {};
  send({
    version: 1,
    type: 'browser.result',
    job_id: msg.job_id || payload.job_id || null,
    message_id: payload.request_id || Date.now().toString(36),
    sent_at: new Date().toISOString(),
    payload: { ...result, request_id: payload.request_id || null },
  });
}

// Returns the claimed operation, or null when Chrome is busy for that scope.
function claimNativeOperation(scope, id) {
  if (nativeOperations.has('*') || (scope === '*' ? nativeOperations.size > 0 : nativeOperations.has(scope))) return null;
  const config = typeof currentBridgeConfig === 'function' ? currentBridgeConfig() : null;
  const operation = { id, scope, tabId: null, cancelled: false, controller: new AbortController(), config };
  nativeOperations.set(scope, operation);
  return operation;
}

// Claims after the stored Bridge config is read, so a restarted worker pins the
// seller's current config (kill-switches, versions) rather than bundled defaults.
async function claimNativeOperationReady(scope, id) {
  if (typeof hydrateBridgeConfig === 'function') await hydrateBridgeConfig();
  return claimNativeOperation(scope, id);
}

function releaseNativeOperation(operation) {
  if (operation && nativeOperations.get(operation.scope) === operation) nativeOperations.delete(operation.scope);
  if (!nativeOperationsRunning() && typeof schedulePendingExtensionUpdateReload === 'function') {
    schedulePendingExtensionUpdateReload();
  }
}

function nativeDraftUrl(platform, raw) {
  try {
    const url = new URL(raw);
    const valid = platform === 'mercari' ? url.origin === 'https://www.mercari.com' && /^\/sell\/draft\/[A-Za-z0-9_-]+\/$/.test(url.pathname)
      : platform === 'depop' ? url.origin === 'https://www.depop.com' && /^\/sellinghub\/drafts\/edit\/[A-Za-z0-9_-]{1,80}\/?$/.test(url.pathname)
      : platform === 'poshmark' && ['https://poshmark.com', 'https://poshmark.ca'].includes(url.origin) && /^\/edit-listing\/[a-f0-9]{24}$/.test(url.pathname) && !url.search && !url.hash;
    return valid ? `${url.origin}${url.pathname}` : '';
  } catch { return ''; }
}

async function nativeWait(tabId, test, deadline) {
  while (Date.now() < deadline) {
    const tab = await chrome.tabs.get(tabId);
    if (test(tab)) return tab;
    await new Promise(resolve => setTimeout(resolve, 200));
  }
  throw new Error('Chrome did not confirm the marketplace navigation.');
}

// A hosted listing's video is read from the seller's private Storage through the
// short-lived signed link in the approved command; nothing else is fetched that way.
function nativeVideoLink(url) {
  let parsed;
  try {
    parsed = new URL(String(url));
  } catch {
    return null;
  }
  const loopback = parsed.protocol === 'http:' && ['127.0.0.1', 'localhost'].includes(parsed.hostname);
  const supabase = parsed.protocol === 'https:' && /^[a-z0-9-]+\.supabase\.co$/.test(parsed.hostname);
  if (!(loopback || supabase) || !parsed.pathname.startsWith('/storage/v1/object/sign/anteroom-photos/')) return null;
  return parsed.href;
}

// Binary video delivery is scoped to the job's selected immutable revision.
async function nativeVideo(jobId, video, deadline) {
  if (!/^[a-f0-9-]+$/i.test(String(video.id))) throw marketplaceError('Invalid video ID.');
  // ``url`` is Anteroom's own preview address; only ``download_url`` is a signed Storage link.
  const link = video.download_url ? nativeVideoLink(video.download_url) : null;
  if (video.download_url && !link) throw marketplaceError('Could not load the video selected for this revision.');
  let response;
  try {
    response = await fetch(link || `${STUDIO_URL}/api/jobs/${encodeURIComponent(jobId)}/videos/${encodeURIComponent(video.id)}`,
      // A signed link answers with the file itself; a redirect would leave the checked path.
      { credentials: 'omit', redirect: link ? 'error' : 'follow', signal: AbortSignal.timeout(Math.max(1000, Math.min(60000, deadline - Date.now()))) });
  } catch {
    throw marketplaceError('Anteroom could not load the selected video in time.', { code: 'network' });
  }
  if (!response.ok) throw marketplaceError('Could not load the video selected for this revision.', { code: 'network' });
  const blob = await response.blob();
  if (blob.size !== video.size_bytes || !blob.type.startsWith('video/')) throw marketplaceError('The listing video changed. Choose it again before listing.');
  return blob;
}

// Photos the hosted Anteroom page read for a relayed job, by job and photo id.
// The web app has no loopback server for the Bridge to read them from.
const relayedPhotos = new Map();

async function nativePhoto(jobId, photo, deadline = Date.now() + 30000) {
  if (!/^[a-f0-9-]+$/i.test(String(photo.id))) throw marketplaceError('Invalid photo ID.');
  const relayed = relayedPhotos.get(String(jobId))?.get(String(photo.id));
  if (relayed) return { ...relayed, name: `${photo.id}.${relayed.mime_type === 'image/png' ? 'png' : 'jpg'}` };
  let response;
  try {
    response = await fetch(`${STUDIO_URL}/api/jobs/${encodeURIComponent(jobId)}/photos/${encodeURIComponent(photo.id)}`,
      { signal: AbortSignal.timeout(Math.max(1000, Math.min(30000, deadline - Date.now()))) });
  } catch {
    throw marketplaceError('Anteroom could not load a listing photo in time.', { code: 'network' });
  }
  if (!response.ok) throw marketplaceError('Could not load a listing photo.', { code: 'network' });
  const bytes = new Uint8Array(await response.arrayBuffer());
  if (bytes.length > 20 * 1024 * 1024) throw marketplaceMissing('', [{ field: 'photos', needs: 'photos under 20 MB each' }]);
  let binary = '';
  for (let i = 0; i < bytes.length; i += 32768) binary += String.fromCharCode(...bytes.subarray(i, i + 32768));
  return { base64: btoa(binary), name: `${photo.id}.${photo.mime_type === 'image/png' ? 'png' : 'jpg'}`, mime_type: photo.mime_type || 'image/jpeg' };
}

function nativeRefusal(error) {
  return marketplaceFailure(marketplaceError(error), true);
}

async function recoverNativeMarketplace(context) {
  if (context.marketplace === 'depop') return await runDepopNative({ payload: context }, true);
  if (context.marketplace === 'poshmark') return await runPoshmarkApi({ payload: context }, true);
  if (context.marketplace === 'mercari') return await runMercariNative({ payload: context }, true);
  return nativeRefusal('Unsupported marketplace.');
}

// The live listing an Update writes onto, by each marketplace's own listing id.
const NATIVE_UPDATE_LISTING = {
  poshmark: ['Poshmark', /^[a-f0-9]{24}$/],
  depop: ['Depop', /^[a-z0-9][a-z0-9-]{0,200}$/i],
  mercari: ['Mercari', /^m\d{6,}$/],
};

const NATIVE_ACTIONS = {
  poshmark: ['list', 'update', 'save_draft'],
  mercari: ['save_draft', 'prepare_relist', 'delete_for_relist', 'publish_relist', 'publish', 'update'],
  depop: ['save_draft', 'publish', 'update'],
};

async function runNativeMarketplace(msg) {
  const p = msg.payload || {};
  if (!Object.hasOwn(NATIVE_ACTIONS, p.marketplace) || !NATIVE_ACTIONS[p.marketplace].includes(p.action)) {
    return nativeRefusal('Unsupported marketplace action.');
  }
  if (p.action === 'list' && p.confirm !== true) return nativeRefusal('Confirm listing on this marketplace.');
  if (p.action === 'update') {
    const [name, pattern] = NATIVE_UPDATE_LISTING[p.marketplace];
    if (p.confirm !== true || !pattern.test(String(p.listing_id || ''))) return nativeRefusal(`Confirm updating the live ${name} listing.`);
  }
  if (['publish', 'publish_relist'].includes(p.action) && (p.confirm !== true || !nativeDraftUrl(p.marketplace, p.draft_url))) {
    return nativeRefusal('Confirm publishing an existing native draft.');
  }
  if (p.draft_url && !nativeDraftUrl(p.marketplace, p.draft_url)) return nativeRefusal('Invalid native draft link.');
  if (p.marketplace === 'depop') return await runDepopNative(msg);
  if (p.marketplace === 'poshmark') return await runPoshmarkApi(msg);
  return await runMercariNative(msg);
}

const NATIVE_OPERATION_JOURNAL_PREFIX = 'native_operation_';
const NATIVE_OPERATION_JOURNAL_LIMIT = 200;
const NATIVE_OPERATION_JOURNAL_TTL_MS = 7 * 24 * 60 * 60 * 1000;
const NATIVE_SHOP_BEFORE_TTL_MS = 24 * 60 * 60 * 1000;
const NATIVE_SHOP_BEFORE_MAX_SLUGS = 200;

function isStorageJournalSettled(entry) {
  return Boolean(entry?.finished && (entry.result?.ok === true || entry.result?.safe_to_retry === true));
}

function shopBeforeTimestamp(entry) {
  const captured = Number(entry?.shop_before?.captured_at);
  if (Number.isFinite(captured) && captured > 0) return captured;
  const at = Number(entry?.at);
  return Number.isFinite(at) && at > 0 ? at : 0;
}

function isShopBeforeExpired(entry, now = Date.now()) {
  if (!entry || !Object.hasOwn(entry, 'shop_before') || entry.shop_before == null) return false;
  const at = shopBeforeTimestamp(entry);
  return at > 0 && now - at > NATIVE_SHOP_BEFORE_TTL_MS;
}

function sanitizeJournalShopBefore(entry, now = Date.now()) {
  if (!entry || !Object.hasOwn(entry, 'shop_before')) return entry;
  if (isStorageJournalSettled(entry) || entry.shop_before == null || isShopBeforeExpired(entry, now)) {
    const { shop_before: _dropped, ...compact } = entry;
    return compact;
  }
  const raw = entry.shop_before;
  if (typeof raw !== 'object' || !Array.isArray(raw.seen)) return entry;
  if (raw.seen.length <= NATIVE_SHOP_BEFORE_MAX_SLUGS) return entry;
  return { ...entry, shop_before: { ...raw, seen: raw.seen.slice(0, NATIVE_SHOP_BEFORE_MAX_SLUGS), head_only: true } };
}

// Bound persisted journal entries by TTL and count so chrome.storage.local never
// fills its 10 MB quota. Unsettled / in-flight entries are never pruned.
//
// A small settled journal index (anteroom_journal_index_<prefix>) avoids reading
// all of chrome.storage.local on every save: the first save after upgrade scans
// once to build the index, then each save reads only the index and writes the
// entry and index together.
const JOURNAL_INDEX_PREFIX = 'anteroom_journal_index_';
const journalSaveChains = new Map();

function journalIndexKey(prefix) {
  return `${JOURNAL_INDEX_PREFIX}${prefix}`;
}

function queueJournalSave(prefix, work) {
  const previous = journalSaveChains.get(prefix) || Promise.resolve();
  const run = previous.catch(() => {}).then(work);
  const tracked = run.catch(() => {});
  journalSaveChains.set(prefix, tracked);
  return run.finally(() => {
    if (journalSaveChains.get(prefix) === tracked) journalSaveChains.delete(prefix);
  });
}

function journalPrunePlan(entries, { maxSettled, ttlMs, keepKey, keepSettled, now }) {
  const expired = [];
  const retained = [];
  for (const [key, at] of Object.entries(entries)) {
    if (key === keepKey) continue;
    if (Number.isFinite(at) && at > 0 && now - at > ttlMs) {
      expired.push(key);
    } else {
      retained.push([key, Number.isFinite(at) ? at : 0]);
    }
  }
  retained.sort((a, b) => b[1] - a[1]);
  const limit = keepKey && keepSettled ? Math.max(0, maxSettled - 1) : maxSettled;
  const remove = new Set([...expired, ...retained.slice(limit).map(([key]) => key)]);
  const next = {};
  for (const [key, at] of Object.entries(entries)) {
    if (key !== keepKey && remove.has(key)) continue;
    next[key] = at;
  }
  return { remove: [...remove], next };
}

async function readStorageJournalIndex(prefix) {
  if (typeof chrome.storage?.local?.get !== 'function') return null;
  try {
    const indexKey = journalIndexKey(prefix);
    const stored = await chrome.storage.local.get(indexKey);
    const raw = stored?.[indexKey];
    if (!raw || raw.v !== 1 || !raw.settled || typeof raw.settled !== 'object') return null;
    const entries = {};
    for (const [key, value] of Object.entries(raw.settled)) {
      if (!key.startsWith(prefix)) continue;
      const at = Number(value);
      entries[key] = Number.isFinite(at) ? at : 0;
    }
    return entries;
  } catch {
    return null;
  }
}

// One-time (or quota-fallback) full scan used to build/repair the settled index.
async function scanStorageJournal(prefix, { maxSettled, ttlMs, keepKey, isSettled }, now, pending) {
  let all;
  try {
    all = await chrome.storage.local.get(null);
  } catch {
    return null;
  }
  if (!all || typeof all !== 'object') return null;
  const entries = {};
  for (const [key, entry] of Object.entries(all)) {
    if (!key.startsWith(prefix) || !isSettled(entry)) continue;
    const at = Number(entry?.at);
    entries[key] = Number.isFinite(at) ? at : 0;
  }
  if (pending?.settled) entries[pending.key] = pending.at;
  else if (pending) delete entries[pending.key];
  const keepSettled = pending?.key === keepKey
    ? Boolean(pending.settled)
    : Boolean(all[keepKey] && isSettled(all[keepKey]));
  return journalPrunePlan(entries, { maxSettled, ttlMs, keepKey, keepSettled, now });
}

async function pruneStorageJournal(prefix, { maxSettled, ttlMs, keepKey, isSettled = isStorageJournalSettled }) {
  if (typeof chrome.storage?.local?.get !== 'function' || typeof chrome.storage?.local?.remove !== 'function') return;
  const now = Date.now();
  const index = await readStorageJournalIndex(prefix);
  if (index === null) {
    const plan = await scanStorageJournal(prefix, { maxSettled, ttlMs, keepKey, isSettled }, now, null);
    if (!plan) return;
    if (plan.remove.length) {
      try { await chrome.storage.local.remove(plan.remove); } catch { /* Best-effort cleanup; the next write retries. */ }
    }
    return;
  }
  const { remove, next } = journalPrunePlan(index, {
    maxSettled, ttlMs, keepKey, keepSettled: false, now,
  });
  if (remove.length) {
    try { await chrome.storage.local.remove(remove); } catch { /* Best-effort cleanup; the next write retries. */ }
  }
  try {
    await chrome.storage.local.set({ [journalIndexKey(prefix)]: { v: 1, settled: next } });
  } catch { /* Best-effort cleanup; the next write retries. */ }
}

async function writeStorageJournal(prefix, key, entry, { maxSettled, ttlMs, isSettled = isStorageJournalSettled }) {
  const now = Date.now();
  const indexKey = journalIndexKey(prefix);
  const settled = isSettled(entry);
  const at = Number.isFinite(Number(entry?.at)) ? Number(entry.at) : now;
  const pending = { key, settled, at };
  const index = await readStorageJournalIndex(prefix);
  if (index === null) {
    // Existing storage from before the index: keep the old set/prune-on-quota
    // contract, then scan once to prune and record the index.
    try {
      await chrome.storage.local.set({ [key]: entry });
    } catch (error) {
      if (error?.name !== 'QuotaExceededError' && !/quota/i.test(String(error?.message || error))) throw error;
      const plan = await scanStorageJournal(prefix, { maxSettled, ttlMs, keepKey: key, isSettled }, now, pending);
      if (plan?.remove.length) {
        try { await chrome.storage.local.remove(plan.remove); } catch { /* Best-effort cleanup. */ }
      }
      await chrome.storage.local.set({ [key]: entry, [indexKey]: { v: 1, settled: plan?.next || (settled ? { [key]: at } : {}) } });
      return;
    }
    const plan = await scanStorageJournal(prefix, { maxSettled, ttlMs, keepKey: key, isSettled }, now, pending);
    if (!plan) return;
    if (plan.remove.length) {
      try { await chrome.storage.local.remove(plan.remove); } catch { /* Best-effort cleanup. */ }
    }
    try {
      await chrome.storage.local.set({ [indexKey]: { v: 1, settled: plan.next } });
    } catch { /* Next save rescans if the index write failed. */ }
    return;
  }
  const entries = { ...index };
  if (settled) entries[key] = at;
  else delete entries[key];
  const { remove, next } = journalPrunePlan(entries, { maxSettled, ttlMs, keepKey: key, keepSettled: settled, now });
  if (remove.length) {
    try { await chrome.storage.local.remove(remove); } catch { /* Best-effort cleanup; the next write retries. */ }
  }
  try {
    await chrome.storage.local.set({ [key]: entry, [indexKey]: { v: 1, settled: next } });
  } catch (error) {
    if (error?.name !== 'QuotaExceededError' && !/quota/i.test(String(error?.message || error))) throw error;
    const plan = await scanStorageJournal(prefix, { maxSettled, ttlMs, keepKey: key, isSettled }, now, pending);
    if (plan?.remove.length) {
      try { await chrome.storage.local.remove(plan.remove); } catch { /* Best-effort cleanup. */ }
    }
    await chrome.storage.local.set({ [key]: entry, [indexKey]: { v: 1, settled: plan?.next || {} } });
  }
}

async function saveStorageJournal(prefix, key, entry, options) {
  return queueJournalSave(prefix, () => writeStorageJournal(prefix, key, entry, options));
}

const shopBeforeScannedPrefixes = new Set();

async function scanExpiredShopBeforeInStorage(prefix, now = Date.now(), { keepKey = '' } = {}) {
  if (typeof chrome.storage?.local?.get !== 'function' || typeof chrome.storage?.local?.set !== 'function') return;
  let all;
  try {
    all = await chrome.storage.local.get(null);
  } catch {
    return;
  }
  shopBeforeScannedPrefixes.add(prefix);
  if (!all || typeof all !== 'object') return;
  const trackKey = `${JOURNAL_INDEX_PREFIX}shop_before_${prefix}`;
  const tracked = {};
  const updates = {};
  for (const [k, item] of Object.entries(all)) {
    if (!k.startsWith(prefix) || !item || typeof item !== 'object') continue;
    if (!Object.hasOwn(item, 'shop_before') || item.shop_before == null) continue;
    if (k !== keepKey && (isStorageJournalSettled(item) || isShopBeforeExpired(item, now))) {
      const { shop_before: _dropped, ...compact } = item;
      updates[k] = compact;
    } else {
      const at = shopBeforeTimestamp(item) || now;
      tracked[k] = at;
    }
  }
  if (!Object.keys(updates).length && !Object.keys(tracked).length) return;
  updates[trackKey] = tracked;
  try {
    await chrome.storage.local.set(updates);
  } catch { /* Best-effort cleanup. */ }
}

async function pruneExpiredShopBefore(prefix, now = Date.now(), { keepKey = '' } = {}) {
  if (typeof chrome.storage?.local?.get !== 'function' || typeof chrome.storage?.local?.set !== 'function') return;
  const trackKey = `${JOURNAL_INDEX_PREFIX}shop_before_${prefix}`;
  let tracked;
  try {
    tracked = (await chrome.storage.local.get(trackKey))?.[trackKey];
  } catch {
    return;
  }
  if (!tracked || typeof tracked !== 'object') {
    if (!shopBeforeScannedPrefixes.has(prefix)) {
      await scanExpiredShopBeforeInStorage(prefix, now, { keepKey });
    }
    return;
  }
  const expiredKeys = [];
  const nextTracked = {};
  for (const [k, rawAt] of Object.entries(tracked)) {
    const at = Number(rawAt);
    if (k !== keepKey && Number.isFinite(at) && at > 0 && now - at > NATIVE_SHOP_BEFORE_TTL_MS) {
      expiredKeys.push(k);
    } else if (Number.isFinite(at) && at > 0) {
      nextTracked[k] = at;
    }
  }
  if (!expiredKeys.length) return;
  try {
    const stored = await chrome.storage.local.get(expiredKeys);
    const updates = { [trackKey]: nextTracked };
    for (const k of expiredKeys) {
      const item = stored?.[k];
      if (item && Object.hasOwn(item, 'shop_before')) {
        const { shop_before: _dropped, ...compact } = item;
        updates[k] = compact;
      }
    }
    await chrome.storage.local.set(updates);
  } catch { /* Best-effort cleanup; next write retries. */ }
}

async function trackShopBeforeEntry(prefix, key, entry, now = Date.now()) {
  if (typeof chrome.storage?.local?.get !== 'function' || typeof chrome.storage?.local?.set !== 'function') return;
  const trackKey = `${JOURNAL_INDEX_PREFIX}shop_before_${prefix}`;
  let tracked = {};
  try {
    const raw = (await chrome.storage.local.get(trackKey))?.[trackKey];
    if (raw && typeof raw === 'object') tracked = { ...raw };
  } catch {
    return;
  }
  const hasShopBefore = Boolean(entry && Object.hasOwn(entry, 'shop_before') && entry.shop_before != null);
  const hadKey = Object.hasOwn(tracked, key);
  if (hasShopBefore) {
    tracked[key] = shopBeforeTimestamp(entry) || now;
  } else if (hadKey) {
    delete tracked[key];
  } else {
    return;
  }
  try {
    await chrome.storage.local.set({ [trackKey]: tracked });
  } catch { /* Best-effort index maintenance. */ }
}

async function updateNativeOperationReceipt(key, receipt) {
  return queueJournalSave(NATIVE_OPERATION_JOURNAL_PREFIX, async () => {
    const now = Date.now();
    const journal = (await chrome.storage.local.get(key))?.[key] || {};
    const merged = sanitizeJournalShopBefore({ ...journal, ...receipt }, now);
    await chrome.storage.local.set({ [key]: merged });
    await trackShopBeforeEntry(NATIVE_OPERATION_JOURNAL_PREFIX, key, merged, now);
    return merged;
  });
}

async function saveNativeOperationJournal(key, entry) {
  return queueJournalSave(NATIVE_OPERATION_JOURNAL_PREFIX, async () => {
    const now = Date.now();
    const sanitized = sanitizeJournalShopBefore(entry, now);
    const next = { ...sanitized, at: now };
    // Prune expired shop_before payloads first so QuotaExceededError writes have room.
    await pruneExpiredShopBefore(NATIVE_OPERATION_JOURNAL_PREFIX, now, { keepKey: key });
    await writeStorageJournal(NATIVE_OPERATION_JOURNAL_PREFIX, key, next, {
      maxSettled: NATIVE_OPERATION_JOURNAL_LIMIT,
      ttlMs: NATIVE_OPERATION_JOURNAL_TTL_MS,
    });
    await trackShopBeforeEntry(NATIVE_OPERATION_JOURNAL_PREFIX, key, next, now);
    return next;
  });
}

async function handleNativeMarketplaceMessage(msg, reply = result => sendBrowserResult(msg, result)) {
  const operationId = String(msg.payload?.operation_id || '');
  if (!/^[a-f0-9-]+$/i.test(operationId)) {
    reply(nativeRefusal('Invalid operation ID.'));
    return;
  }
  const key = `${NATIVE_OPERATION_JOURNAL_PREFIX}${operationId}`;
  if (msg.type === 'marketplace.result' && msg.payload.context?.action === 'check_removal') {
    reply(await checkMarketplaceRemoval(msg.payload.context));
    return;
  }
  let stored = (await chrome.storage.local.get(key))[key];
  if (msg.type === 'marketplace.result') {
    if (!stored && msg.payload.context?.draft_url) stored = { finished: false, context: msg.payload.context };
    if (stored && !stored.context && msg.payload.context) stored = { ...stored, context: msg.payload.context };
    const recovery = stored?.context && (!stored.finished || (!stored.result?.ok && !stored.result?.safe_to_retry))
      ? await claimNativeOperationReady(stored.context.marketplace, operationId) : null;
    if (recovery) {
      try {
        const recovered = await recoverNativeMarketplace({ ...stored.context, ...msg.payload.context,
          draft_url: msg.payload.context?.draft_url || stored.receipt_url || stored.context.draft_url,
          expected_photo_count: stored.expected_photo_count ?? msg.payload.context?.expected_photo_count,
          expected_photo_ids: stored.expected_photo_ids,
          publish_job_id: stored.publish_job_id,
          shop_before: isShopBeforeExpired(stored) ? null : stored.shop_before });
        if (recovered) {
          const latest = (await chrome.storage.local.get(key))[key];
          await saveNativeOperationJournal(key, { ...stored, ...latest, finished: true, result: recovered });
          reply({ finished: true, result: recovered });
          return;
        }
      } finally { releaseNativeOperation(recovery); }
    }
    // A finished Depop publish used to keep only the draft link. Read the public product before answering.
    if (stored?.finished && stored.result?.ok && stored.result.state === 'published' && stored.context?.marketplace === 'depop'
        && !stored.result.listing_url && stored.publish_job_id) {
      const reading = await claimNativeOperationReady('depop', operationId);
      if (reading) try {
        const status = await depopApiAction('publish_status', {
          ...stored.context, ...msg.payload.context, publish_job_id: stored.publish_job_id,
          action: 'publish', deadline: Date.now() + 50000,
        });
        if (status?.listing_url) {
          stored = await saveNativeOperationJournal(key, { ...stored, result: { ...stored.result, listing_url: status.listing_url } });
        }
      } catch { /* The listing is already live. A missing link stays missing. */ }
      finally { releaseNativeOperation(reading); }
    }
    reply(stored?.finished ? { finished: true, result: stored.result } : { finished: false });
    return;
  }
  if (stored) {
    reply(stored.finished ? stored.result
      : marketplaceFailure(new Error('This action is already in progress or interrupted. Check its result.'), false));
    return;
  }
  const marketplace = msg.payload.marketplace;
  const operation = await claimNativeOperationReady(msg.payload.action === 'delete_for_relist' ? '*' : marketplace, operationId);
  if (!operation) {
    reply(nativeRefusal(nativeOperations.has('*')
      ? 'Another automation job is running.' : `Another ${marketplaceLabel(marketplace)} action is running.`));
    return;
  }
  try {
    const context = { marketplace: msg.payload.marketplace, action: msg.payload.action, draft_url: msg.payload.draft_url,
      listing_id: msg.payload.listing_id, local_draft_id: msg.payload.local_draft_id, revision_id: msg.payload.revision_id,
      operation_id: operationId };
    try {
      await saveNativeOperationJournal(key, { finished: false, context });
    } catch (error) {
      // Do not run the marketplace action if the initial journal entry could not be persisted;
      // reply cleanly with safe_to_retry=true so the caller is never left waiting.
      reply(marketplaceFailure(error, true));
      return;
    }
    const result = await runNativeMarketplace(msg);
    try {
      const journal = (await chrome.storage.local.get(key))[key];
      await saveNativeOperationJournal(key, { ...journal, finished: true, result });
    } catch (error) {
      console.warn('[BRIDGE] Failed to save finished native operation journal:', error);
    }
    reply(result);
  } finally { releaseNativeOperation(operation); }
}

async function cancelNativeMarketplaceOperation(jobId) {
  const operation = [...nativeOperations.values()].find(candidate => candidate.id === jobId);
  if (!operation) return;
  operation.cancelled = true;
  operation.controller?.abort();
  const tabId = operation.tabId;
  if (tabId != null) {
    await chrome.scripting.executeScript({ target: { tabId }, world: 'MAIN',
      func: id => { globalThis.__anteroomCancelledNativeOperation = id; }, args: [jobId] }).catch(() => {});
  }
}
