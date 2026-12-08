// Find which of the seller's listings have sold. Returns listing IDs only.
// Prices, names, and messages stay in Chrome.
//
// Each check costs a few requests however many listings the seller has. The
// seller's account comes from one of their own listings, so no sign-in is
// needed. Recorded against live and sold listings on 2026-10-25:
//   Depop     shop sold list, newest sale first; status "STATUS_PURCHASED" or "STATUS_MARKED_AS_SOLD".
//   Mercari   the seller's items in "trading" (sold, not yet completed). Every
//             sale passes through it for days. The item page carries the
//             access token and seller this search needs.
//   Poshmark  the seller's live closet; a known listing missing from it is read
//             on its own, sold when data.inventory.status is "sold_out".

const SALE_LISTING_ID = {
  poshmark: /^[a-f0-9]{24}$/,
  mercari: /^m\d{6,}$/,
  depop: /^[a-z0-9][a-z0-9-]{0,200}$/,
};
const SALE_MAX_LISTINGS = 5000;
const SALE_MAX_PAGES = 40;
const SALE_MAX_CONFIRM = 40;
const MERCARI_PROFILE_SEARCH = 'ddf46d28377df85dd43bbd8a9750c0eb1c0a95e669d6509ea1b15af6d0fd507f';

// A short wait between requests. Tests replace setTimeout with a stub that
// returns 0 and never fires, so the wait is skipped there.
async function salePause(betweenPages) {
  const ms = betweenPages
    ? 800 + Math.floor(Math.random() * 1700)
    : 300 + Math.floor(Math.random() * 600);
  await new Promise(/** @param {(value?: void) => void} resolve */ resolve => {
    const timer = setTimeout(resolve, ms);
    if (timer === 0) resolve();
  });
}

async function saleRead(url, options = {}) {
  let response;
  try {
    response = await fetch(url, { signal: AbortSignal.timeout(15000), ...options });
  } catch (error) {
    throw marketplaceError(`Marketplace read failed${error?.name === 'TimeoutError' ? ' (timeout)' : ''}.`,
      { code: 'network', rejected: false });
  }
  if (response.status === 404) return null;
  if (!response.ok) {
    const status = response.status;
    let body = '';
    if ([401, 403, 429, 503].includes(status) && typeof response.text === 'function') {
      try { body = await response.text(); } catch { body = ''; }
    }
    const challenged = [401, 403, 429, 503].includes(status)
      && typeof MARKETPLACE_CHALLENGE !== 'undefined' && MARKETPLACE_CHALLENGE.test(body);
    const code = challenged ? 'challenge'
      : (status === 401 || status === 403) ? 'signed_out'
      : status === 429 ? 'rate_limited'
      : (status >= 500 || status === 408) ? 'network'
      : 'rejected';
    throw marketplaceError(`HTTP ${status}`, { code, status, rejected: code !== 'network' });
  }
  return response;
}

async function saleJson(url, options = {}) {
  const response = await saleRead(url, { ...options, headers: { Accept: 'application/json', ...options.headers } });
  return response ? response.json() : null;
}

const SALE_ERROR_CODES = new Set(['signed_out', 'challenge', 'rate_limited', 'network', 'schema_drift', 'rejected']);

// The first of the seller's listings that names its account.
async function sellerFrom(ids, read) {
  let lastError = null;
  for (const id of ids.slice(0, 5)) {
    try {
      const seller = await read(id);
      if (seller) return seller;
    } catch (error) {
      if (error?.code === 'signed_out' || error?.code === 'challenge' || error?.code === 'rate_limited') throw error;
      lastError = error;
    }
  }
  if (lastError) throw lastError;
  throw new Error('Seller not found');
}

// Known listings missing from the live list, each confirmed on its own.
async function soldAmongMissing(ids, live, isSold) {
  const sales = [];
  for (const id of ids.filter(id => !live.has(id)).slice(0, SALE_MAX_CONFIRM)) {
    await salePause(false);
    try {
      if (await isSold(id)) sales.push({ listing_id: id });
    } catch (error) {
      if (SALE_ERROR_CODES.has(error?.code)) throw error;
    }
  }
  return sales;
}

async function depopJson(path) {
  try {
    const { data } = await marketplaceFetch(`https://webapi.depop.com/presentation/api/v1/${path}`, {
      marketplace: 'depop', step: 'sales', credentials: 'omit', headers: { Accept: 'application/json' },
      deadline: Date.now() + 15000, retry: false,
    });
    return data;
  } catch (error) {
    if (error.status === 404) return null;
    throw error;
  }
}

async function depopSales(slugs) {
  const shop = await sellerFrom(slugs, async slug => {
    const id = String((await depopJson(`products/by-slug/${slug}/`))?.user_id ?? '');
    return /^\d{1,15}$/.test(id) ? id : null;
  });
  await salePause(true);
  const sold = await depopJson(`shops/${shop}/products/by-status/sold/?limit=24`);
  if (!Array.isArray(sold?.objects)) throw new Error('Depop sold items missing');
  return sold.objects
    .filter(product => ['STATUS_PURCHASED', 'STATUS_MARKED_AS_SOLD'].includes(product?.status))
    .map(product => String(product?.slug ?? ''))
    .filter(slug => SALE_LISTING_ID.depop.test(slug))
    .map(slug => ({ listing_id: slug }));
}

function mercariPageData(html) {
  const match = /<script id="__NEXT_DATA__" type="application\/json"[^>]*>([\s\S]*?)<\/script>/.exec(html);
  return match ? JSON.parse(match[1])?.props?.pageProps : null;
}

async function mercariSales(ids) {
  const { token, seller } = await sellerFrom(ids, async id => {
    // Mercari answers HTTP 500 when the request asks for text/html explicitly.
    const response = await saleRead(`https://www.mercari.com/us/item/${id}/`, { credentials: 'include' });
    const page = response ? mercariPageData(await response.text()) : null;
    const ref = String(page?.serverState?.[`ItemDetail:${id}`]?.seller?.__ref ?? '');
    const sellerId = /^PublicUser:(\d{1,15})$/.exec(ref)?.[1];
    return sellerId && page?.req?.accessToken ? { token: page.req.accessToken, seller: Number(sellerId) } : null;
  });
  await salePause(true);
  await ensureMarketplaceRequestContext();
  const response = await saleRead('https://www.mercari.com/v1/api', {
    method: 'POST', credentials: 'include',
    headers: { authorization: `Bearer ${token}`, 'content-type': 'application/json', 'x-platform': 'web',
      'x-double-web': '1', 'apollo-require-preflight': 'true' },
    body: JSON.stringify({ operationName: 'publicProfileSearchQuery',
      variables: { criteria: { itemStatuses: [2], sellerIds: [seller], length: 200 }, userId: seller },
      extensions: { persistedQuery: { version: 1, sha256Hash: MERCARI_PROFILE_SEARCH } } }),
  });
  const items = response ? (await response.json())?.data?.search?.itemsList : null;
  if (!Array.isArray(items)) throw new Error('Mercari items missing');
  return items
    .filter(item => item?.status === 'trading' && SALE_LISTING_ID.mercari.test(String(item.id)))
    .map(item => ({ listing_id: item.id }));
}

async function poshmarkPost(id, origin) {
  await ensureMarketplaceRequestContext();
  return (await saleJson(`${origin}/vm-rest/posts/${id}?app_version=${poshmarkVersionConfig().app_version}`, { credentials: 'include' }))?.data;
}

async function poshmarkSales(ids, region) {
  const origin = poshmarkOrigin(region);
  await ensureMarketplaceRequestContext();
  const seller = await sellerFrom(ids, async id => {
    const creator = String((await poshmarkPost(id, origin))?.creator_id ?? '');
    return SALE_LISTING_ID.poshmark.test(creator) ? creator : null;
  });
  const pending = new Set(ids);
  const live = new Set();
  let maxId = null;
  for (let page = 0; page < SALE_MAX_PAGES && pending.size; page += 1) {
    if (page > 0) await salePause(true);
    const request = { filters: { department: 'All', inventory_status: ['available'] }, sort_by: 'added_desc',
      experience: 'all', count: 200, ...(maxId ? { max_id: maxId } : {}) };
    const body = await saleJson(`${origin}/vm-rest/users/${seller}/posts/filtered?request=${encodeURIComponent(JSON.stringify(request))}&summarize=true&app_version=${poshmarkVersionConfig().app_version}`, { credentials: 'include' });
    if (!Array.isArray(body?.data)) throw new Error('Poshmark closet missing');
    body.data.forEach(post => {
      const id = String(post?.id ?? '');
      live.add(id);
      pending.delete(id);
    });
    maxId = body.more?.next_max_id || null;
    if (!maxId) break;
  }
  // A page still waiting means the closet was not finished, so a missing id
  // might be further down rather than sold.
  if (pending.size && maxId) throw new Error('Poshmark closet too large to read');
  return soldAmongMissing(ids, live, async id => (await poshmarkPost(id, origin))?.inventory?.status === 'sold_out');
}


const SALE_READERS = { depop: depopSales, mercari: mercariSales, poshmark: poshmarkSales };

async function readMarketplaceSales(marketplace, listingIds, region) {
  if (nativeOperationsRunning()) return { ok: true, sales: [], skipped: true };
  const read = SALE_READERS[marketplace];
  if (!read) return { ok: false, error: 'Could not check sales.' };
  const ids = (Array.isArray(listingIds) ? listingIds : [])
    .filter(id => typeof id === 'string' && SALE_LISTING_ID[marketplace].test(id))
    .slice(0, SALE_MAX_LISTINGS);
  if (!ids.length) return { ok: true, sales: [] };
  try {
    return { ok: true, sales: await read(ids, region) };
  } catch (error) {
    const code = SALE_ERROR_CODES.has(error?.code) ? error.code : null;
    return { ok: false, error: 'Could not check sales.', ...(code ? { error_code: code } : {}) };
  }
}

async function handleMarketplaceSales(msg) {
  try {
    const payload = msg.payload || {};
    sendBrowserResult(msg, await readMarketplaceSales(payload.marketplace, payload.listing_ids, payload.seller_region));
  } catch {
    sendBrowserResult(msg, { ok: false, error: 'Could not check sales.' });
  }
}
