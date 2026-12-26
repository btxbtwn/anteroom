// Poshmark's own editor flow. Saving a user_draft never calls published.
// Publishing is seller-confirmed only, sent once, never retried.
const POSHMARK = 'https://poshmark.com';
function poshmarkOrigin(region) {
  return region === 'CA' ? 'https://poshmark.ca' : POSHMARK;
}
function poshmarkVersionConfig() {
  const cfg = typeof pinnedBridgeConfig === 'function' ? pinnedBridgeConfig('poshmark') : null;
  return cfg?.poshmark || {
    app_version: '2.55',
    offer_app_version: '5.04',
    pm_version: '2026.43.00',
    likes_pm_version: 'vue3.2026.43.00',
  };
}

function poshmarkQuery() {
  const { app_version: appVersion, pm_version: pmVersion } = poshmarkVersionConfig();
  return `app_version=${appVersion}&pm_version=${pmVersion}`;
}
const POSHMARK_CONDITIONS = new Set(['nwt', 'uln', 'ug', 'uf']);
const POSHMARK_STYLE_TAG = /^[A-Za-z0-9\-, ']{1,25}$/;

// Poshmark's public catalog: departments, categories, size sets and colours.
async function poshmarkCatalogData(deadline, origin = POSHMARK, refresh = false) {
  return await marketplaceCatalog(`poshmark:catalog:${origin}`, () => marketplaceCatalogRead('poshmark', 'category list', async () => {
    const { data } = await marketplaceFetch(`${origin}/vm-rest/meta/catalog_v2`, { marketplace: 'poshmark', step: 'catalog',
      credentials: 'omit', headers: { Accept: 'application/json' }, deadline, timeoutMs: 30000 });
    const catalog = data.data || data;
    if (!Array.isArray(catalog?.catalog?.departments)) {
      throw marketplaceError('Poshmark\'s category list changed.', { code: 'schema_drift' });
    }
    return catalog;
  }), refresh);
}

// The order and grouping Poshmark's listing page shows its categories in
// (departments, categories, and groups such as Global & Traditional Wear).
async function poshmarkCatalogDisplay(deadline, origin = POSHMARK, refresh = false) {
  return await marketplaceCatalog(`poshmark:catalog_display:${origin}`, () => marketplaceCatalogRead('poshmark', 'category order', async () => {
    const { data } = await marketplaceFetch(`${origin}/vm-rest/meta/catalog_display`, { marketplace: 'poshmark', step: 'catalog',
      credentials: 'omit', headers: { Accept: 'application/json' }, deadline, timeoutMs: 30000 });
    const display = data?.data?.[origin === POSHMARK ? 'us' : 'ca']?.catalog_display;
    if (!Array.isArray(display?.children)) throw marketplaceError('Poshmark\'s category list changed.', { code: 'schema_drift' });
    return display;
  }), refresh);
}

// Poshmark's own style tags. Free text is accepted too, so a failed read
// only means the listing's tags go as the seller wrote them.
async function poshmarkStyleTags(deadline, origin = POSHMARK, refresh = false) {
  try {
    return await marketplaceCatalog(`poshmark:style_tags:${origin}`, async () => {
      const { data } = await marketplaceFetch(`${origin}/vm-rest/meta/style_tags/top?${poshmarkQuery()}`, { marketplace: 'poshmark',
        step: 'style-tags', credentials: 'omit', headers: { Accept: 'application/json' }, deadline, timeoutMs: 10000 });
      return Array.isArray(data.data) ? data.data.map(String) : [];
    }, refresh);
  } catch (error) {
    if (refresh) throw error;
    marketplaceLog('poshmark', 'style-tags', { error_code: error.code || 'failed' });
    return [];
  }
}

async function poshmarkShippingDiscounts(deadline, origin = POSHMARK) {
  const account = await poshmarkAccount(origin);
  const rows = await poshmarkClient(deadline, '', origin).call('GET', `/vm-rest/users/${account.user_id}/seller_shipping_discounts/post`, undefined,
    { step: 'shipping-discounts', what: 'shipping discounts' });
  if (!Array.isArray(rows) || rows.some(row => !/^[a-f0-9]{24}$/.test(String(row.id)) || typeof row.label !== 'string')) {
    throw marketplaceError('Poshmark’s shipping discounts changed. Reopen the listing to try again.', { code: 'schema_drift' });
  }
  return rows.filter(row => row.enabled !== false);
}

// Poshmark's own spelling of the brand (brand search, read 2026-10-25). Brand
// is a free string on a post, so a brand Poshmark does not know, or a failed
// search, keeps the seller's spelling.
async function poshmarkBrand(listing, deadline, origin = POSHMARK) {
  const specifics = listing?.poshmark_specifics || {};
  const wanted = String(Object.hasOwn(specifics, 'brand') ? specifics.brand ?? ''
    : Object.hasOwn(listing, 'brand') ? listing.brand ?? ''
    : specifics.poshmarkBrand ?? listing.form?.overrides?.brand ?? '').trim();
  if (!wanted || /^(?:unbranded|no brand|none|other|n\/a)$/i.test(wanted)) return '';
  try {
    const brands = await marketplaceCatalog(`poshmark:brand:${origin}:${marketplaceNameKey(wanted)}`, async () => {
      const { data } = await marketplaceFetch(`${origin}/vm-rest/searches/brands/suggested?query=${encodeURIComponent(wanted)}&count=10&${poshmarkQuery()}`,
        { marketplace: 'poshmark', step: 'brand', credentials: 'omit', headers: { Accept: 'application/json' }, deadline, timeoutMs: 10000 });
      return Array.isArray(data.data) ? data.data : [];
    });
    const match = brands.find(entry => marketplaceNameKey(entry?.brand_name) === marketplaceNameKey(wanted));
    return match ? String(match.brand_name) : wanted;
  } catch (error) {
    marketplaceLog('poshmark', 'brand', { error_code: error.code || 'failed' });
    return wanted;
  }
}

// Up to three style tags: the seller's Poshmark tags, else the listing's tags
// Poshmark already has, in its spelling, else the first three tags, which
// Poshmark takes as free text.
function poshmarkPostStyleTags(listing, known) {
  const valid = values => values.map(tag => String(tag).trim()).filter(tag => POSHMARK_STYLE_TAG.test(tag));
  const byKey = new Map(known.map(tag => [marketplaceNameKey(tag), tag]));
  const spelled = tag => byKey.get(marketplaceNameKey(tag)) || tag;
  const own = valid(Array.isArray(listing.poshmark_specifics?.styleTags) ? listing.poshmark_specifics.styleTags : []);
  if (Array.isArray(listing.poshmark_specifics?.styleTags)) return [...new Set(own.map(spelled))].slice(0, 3);
  const general = valid(listingTags(listing));
  const matched = [...new Set(general.map(tag => byKey.get(marketplaceNameKey(tag))).filter(Boolean))];
  return (matched.length ? matched : [...new Set(general)]).slice(0, 3);
}

// The signed-in account from Poshmark's jwt cookie, checked before any request.
async function poshmarkAccount(origin = POSHMARK) {
  const claims = jwtClaims(cookieToken(await chrome.cookies.get({ url: `${origin}/`, name: 'jwt' })));
  if (!/^[a-f0-9]{24}$/.test(String(claims?.user_id))) {
    throw marketplaceError('Reconnect Poshmark in Anteroom first. No tab will be opened automatically.', { code: 'signed_out' });
  }
  if (Number.isFinite(claims.exp) && claims.exp * 1000 <= Date.now()) {
    throw marketplaceError('Your Poshmark sign-in has expired. Reconnect Poshmark in Anteroom.', { code: 'signed_out' });
  }
  return { user_id: String(claims.user_id) };
}

// Poshmark's listing page carries the session's request token in its initial
// state; its own editor sends it as X-XSRF-TOKEN on every write.
async function poshmarkCsrf(deadline, origin = POSHMARK) {
  const { data: page } = await marketplaceFetch(`${origin}/create-listing`, { marketplace: 'poshmark', step: 'session',
    headers: { Accept: 'text/html' }, expect: 'text', deadline, timeoutMs: 15000 });
  let state = null;
  try { state = JSON.parse(/__INITIAL_STATE__\s*=\s*({[^<]*});/.exec(page)?.[1] || 'null'); } catch {}
  if (!state || typeof state !== 'object') {
    throw marketplaceError('Poshmark\'s listing page changed. Anteroom needs an update before listing there.', { code: 'schema_drift' });
  }
  const user = state.userCookies?.userInfo || {};
  if (!(user.uid || user.id)) throw marketplaceError('Poshmark asked to sign in again. Reconnect Poshmark in Anteroom.', { code: 'signed_out' });
  if (typeof state.csrftoken !== 'string' || !state.csrftoken) marketplaceLog('poshmark', 'session', { csrf: 'missing' });
  return typeof state.csrftoken === 'string' ? state.csrftoken : '';
}

const POSHMARK_WIRE_FIELDS = {
  price_amount: 'poshmark_specifics.poshmarkPrice',
  price: 'poshmark_specifics.poshmarkPrice',
  original_price_amount: 'poshmark_specifics.originalPrice',
  department: 'direct_category_ids.poshmark',
  category: 'direct_category_ids.poshmark',
  category_v2: 'direct_category_ids.poshmark',
  colors: 'poshmark_specifics.colors',
  color: 'poshmark_specifics.colors',
  size: 'poshmark_specifics.inventoryRows',
  inventory: 'poshmark_specifics.inventoryRows',
  title: 'poshmark_specifics.title',
  description: 'poshmark_specifics.description',
  brand: 'poshmark_specifics.brand',
  photos: 'photos',
  cover_shot: 'photos',
};

// Poshmark answers most refusals with HTTP 200 and an error body.
function poshmarkRefusal(error, what) {
  const type = String(error?.errorType || '');
  const own = marketplaceBodyMessage({ error });
  const code = /auth|session|login|signin/i.test(type) ? 'signed_out' : /rate|limit|toomany/i.test(type) ? 'rate_limited' : 'rejected';
  // A validation refusal names what the listing lacks; Anteroom can ask for it.
  // Poshmark's own words lead, since they say what to change. Smart Sell's
  // refusal names no field, so it is pointed at Lowest Price here; any other
  // refusal without a field gets none (its error type is not a field).
  const said = marketplaceScrub(own);
  const smartSell = /smart\s*sell/i.test(own);
  const rawField = String(error.field || error.param || '');
  const field = smartSell ? 'poshmark_specifics.smartSell.minimumPrice' : (POSHMARK_WIRE_FIELDS[rawField] || rawField);
  const refusal = /validation|missing|invalid(?:input|param|field)/i.test(type)
    ? marketplaceError(smartSell
      ? 'Poshmark won\'t turn on Smart Sell at this Lowest Price: it has to cover Poshmark\'s fee and shipping. Raise the Lowest Price, or turn Smart Sell off.'
      : `Poshmark needs more details before it can list this${said && said !== type ? `: ${said}` : '.'}`,
    { code: 'missing_fields', marketplace_message: own,
      fields: field ? [{ field, message: said || 'Poshmark needs more details' }] : null })
    : marketplaceError(code === 'signed_out' ? 'Poshmark asked to sign in again. Reconnect Poshmark in Anteroom.'
      : `Poshmark refused ${what}.`, { code, marketplace_message: own });
  return Object.assign(refusal, { marketplace_type: type });
}

function poshmarkClient(deadline, csrf, origin = POSHMARK) {
  const client = { csrf };
  client.call = async (method, path, body, { step = 'request', what = 'the request', retry = method === 'GET', guard = true, timeoutMs = 25000, envelope = false } = {}) => {
    const multipart = body instanceof FormData;
    const { data } = await marketplaceFetch(`${origin}${path}${path.includes('?') ? '&' : '?'}${poshmarkQuery()}`, {
      marketplace: 'poshmark', step, method, retry, guard, timeoutMs, deadline: guard ? deadline : Date.now() + timeoutMs,
      headers: { Accept: 'application/json', ...(method !== 'GET' && client.csrf ? { 'X-XSRF-TOKEN': client.csrf } : {}),
        ...(!multipart && method !== 'GET' ? { 'Content-Type': 'application/json' } : {}) },
      ...(body === undefined ? {} : { body: multipart ? body : JSON.stringify(body) }) });
    if (data.error) throw poshmarkRefusal(data.error, what);
    return envelope ? data : (data.data || data);
  };
  // Photo uploads are safe to repeat. A 400 usually means a stale request
  // token, so the token is read again once, as Poshmark's own editor does.
  client.photo = async (postId, image) => {
    const bytes = image.bytes instanceof Uint8Array
      ? image.bytes
      : Uint8Array.from(atob(image.base64), char => char.charCodeAt(0));
    for (let attempt = 0; ; attempt += 1) {
      const form = new FormData();
      form.append('file', new Blob([bytes], { type: image.mime_type }), image.name);
      try {
        const uploaded = await client.call('POST', `/api/posts/${postId}/media/scratch?app_type=web`, form, { step: 'photo', what: 'a photo', retry: true });
        if (!/^[a-f0-9]{24}$/.test(String(uploaded.id))) {
          throw marketplaceError('Poshmark did not confirm a photo upload.', { code: 'schema_drift' });
        }
        return String(uploaded.id);
      } catch (error) {
        if (error.status !== 400 || attempt) throw error;
        client.csrf = await poshmarkCsrf(deadline, origin);
      }
    }
  };
  client.video = async (postId, video, jobId, created) => {
    const blob = await nativeVideo(jobId, video, deadline);
    const asset = await client.call('POST', `/vm-rest/posts/${postId}/videos`, {}, { step: 'video', what: 'a new video' });
    if (!/^[a-f0-9]{24}$/.test(String(asset.id))) throw marketplaceError('Poshmark did not confirm the video asset.', { code: 'schema_drift' });
    await created(asset.id);
    const form = new FormData();
    const extension = { 'video/mp4': 'mp4', 'video/quicktime': 'mov', 'video/webm': 'webm' }[video.mime_type] || 'video';
    form.append('file', blob, `${video.id}.${extension}`);
    await client.call('POST', `/api/posts/${postId}/videos/${asset.id}/media`, form, { step: 'video-upload', what: 'the video upload', timeoutMs: 60000 });
    await client.call('POST', `/vm-rest/posts/${postId}/videos/${asset.id}`, { input: { status: 'submitted' } },
      { step: 'video-submit', what: 'the video for processing' });
    return String(asset.id);
  };
  return client;
}

function poshmarkVideoData(payload) {
  const specifics = payload.listing?.poshmark_specifics || {};
  if (!Object.hasOwn(specifics, 'videoId')) return undefined;
  if (!specifics.videoId) return null;
  const video = payload.video || payload.listing?._native_video;
  if (!video || video.id !== specifics.videoId || !(video.duration_seconds > 0 && video.duration_seconds < 15)
      || !(video.size_bytes > 0) || !video.checksum || !String(video.mime_type).startsWith('video/')) {
    throw marketplaceMissing('poshmark', [{ field: 'poshmark_specifics.videoId', needs: 'the selected video, shorter than 15 seconds' }]);
  }
  return video;
}

function poshmarkExpectedVideo(post, payload, journal) {
  const video = poshmarkVideoData(payload);
  if (video === undefined) return;
  if (video === null) { post.videos = []; return; }
  if (!journal?.poshmark_video_id || journal.poshmark_video_checksum !== video.checksum) {
    throw marketplaceError('Poshmark has not confirmed the video for this revision. Check its draft before trying again.');
  }
  post.videos = [{ id: journal.poshmark_video_id }];
}

async function poshmarkSendVideo(client, postId, payload, jobId, post, key) {
  const video = poshmarkVideoData(payload);
  if (video === undefined) return;
  if (video === null) { post.videos = []; return; }
  await client.video(postId, video, jobId, async id => {
    const journal = (await chrome.storage.local.get(key))[key] || {};
    await chrome.storage.local.set({ [key]: { ...journal, poshmark_video_id: id, poshmark_video_checksum: video.checksum } });
  });
  poshmarkExpectedVideo(post, payload, (await chrome.storage.local.get(key))[key]);
}

function poshmarkVideoPending(post, expected) {
  if (!expected.videos?.length) return false;
  const video = post.videos?.find(row => row.id === expected.videos[0].id);
  if (['failed', 'upload_failed'].includes(video?.media?.processing_status)) throw marketplaceError('Poshmark could not process this video. Replace it before listing.');
  return video?.status !== 'ready';
}

async function poshmarkWaitForVideo(client, postId, expected, deadline) {
  if (!expected.videos?.length) return;
  while (Date.now() < deadline - 10000) {
    const saved = await client.call('GET', `/vm-rest/posts/${postId}`, undefined, { step: 'video-processing' });
    if (!poshmarkVideoPending(saved, expected)) return;
    await marketplaceSleep(1000);
  }
  throw marketplaceError('Poshmark is still processing this video. Check its draft before listing.');
}

// Anteroom condition labels to Poshmark's own codes. The condition the
// seller chose on the Poshmark tab wins, then the code Studio's form carries,
// then the listing's own condition.
function poshmarkCondition(listing) {
  const own = String(listing.poshmark_specifics?.condition || '').toLowerCase();
  if (POSHMARK_CONDITIONS.has(own)) return own;
  if (Object.hasOwn(listing.poshmark_specifics || {}, 'condition')) return poshmarkConditionFromText(own);
  const chosen = poshmarkConditionFromText(listing.poshmark_specifics?.poshmarkCondition);
  if (chosen) return chosen;
  const form = String(listing.form?.overrides?.condition || '').toLowerCase();
  if (POSHMARK_CONDITIONS.has(form)) return form;
  return poshmarkConditionFromText(listing.condition);
}

function poshmarkConditionFromText(value) {
  const text = String(value || '').toLowerCase();
  if (/new with tags|\bnwt\b/.test(text) && !/without/.test(text)) return 'nwt';
  if (/new without tags|\bnwot\b|like new|excellent/.test(text)) return 'uln';
  if (/fair|poor/.test(text)) return 'uf';
  if (/good|imperfection|defect|pre-owned|used/.test(text)) return 'ug';
  if (/^new\b|brand new/.test(text)) return 'nwt';
  return null;
}

// The listing's Poshmark colors, up to two: the Poshmark tab's Color picks,
// otherwise General's primary and secondary color.
function poshmarkColors(listing, catalog) {
  const names = new Set((catalog.colors || []).map(color => color.name));
  const specifics = listing.poshmark_specifics || {};
  const picked = Array.isArray(specifics.colors) ? specifics.colors
    : [specifics.poshmarkColor ?? listing.primaryColor, specifics.poshmarkSecondaryColor ?? listing.secondaryColor];
  return [...new Set(picked.map(value => ({ Grey: 'Gray', Beige: 'Tan' })[value] || value).filter(value => names.has(value)))].slice(0, 2);
}

// Poshmark takes whole dollars only; round to the nearest one.
function poshmarkPrice(listing) {
  return Math.round(Number(listing?.poshmark_specifics?.poshmarkPrice ?? listing?.price));
}

function poshmarkOriginalPrice(listing) {
  return Array.isArray(listing.seller_fields) && listing.seller_fields.includes('poshmark_specifics.originalPrice')
    ? Number(listing.poshmark_specifics?.originalPrice ?? 0) : 0;
}

function poshmarkKey(value) {
  return String(value || '').toLowerCase().replace(/[^a-z0-9]/g, '');
}

// A department, category, and optional feature that exist in Poshmark's catalog.
// A "Global & Traditional Wear" id is a grouping node, not a catalog level.
function poshmarkFromIds(catalog, ids) {
  const clean = (Array.isArray(ids) ? ids : []).map(String).filter(id => id && !id.startsWith('group:'));
  if (clean.length < 2 || clean.length > 3) return null;
  const department = catalog.catalog?.departments?.find(entry => entry.id === clean[0]);
  const category = department?.categories?.find(entry => entry.id === clean[1]);
  if (!category) return null;
  const feature = clean[2] && clean[2] !== clean[1] ? category.category_features?.find(entry => entry.id === clean[2]) : null;
  if (clean[2] && clean[2] !== clean[1] && !feature) return null;
  return { department, category, leaf: feature ? feature.id : category.id,
    catalog: { department: department.id, category: category.id, category_features: feature ? [feature.id] : [] } };
}

// Poshmark's own category for a direct list: the id Anteroom stored, checked
// against the live catalog. Legacy marketplace categories are never read here.
function poshmarkCategory(catalog, listing) {
  const direct = listing.direct_category_ids?.poshmark;
  const directIds = typeof direct === 'string' ? direct.split('/') : Array.isArray(direct) ? direct : [];
  const fromDirect = poshmarkFromIds(catalog, directIds);
  // A stored id that already names the leaf wins. An older sub-category value
  // only fills in when that id stopped at the parent category.
  if (fromDirect?.leaf && fromDirect.leaf !== fromDirect.category.id) return fromDirect;
  return fromDirect && poshmarkWithSubcategory(catalog, fromDirect, listing.poshmark_specifics?.subcategory);
}

// The sub-category the seller chose on the Poshmark tab, inside the category
// already found. "None" leaves it off; a name the category lacks changes nothing.
function poshmarkWithSubcategory(catalog, found, wanted) {
  const name = String(wanted || '').trim();
  if (!name) return found;
  const ids = [found.department.id, found.category.id];
  if (/^none$/i.test(name)) return poshmarkFromIds(catalog, ids);
  const feature = (found.category.category_features || []).find(entry => poshmarkKey(entry.display) === poshmarkKey(name));
  return feature ? poshmarkFromIds(catalog, [...ids, feature.id]) : found;
}

// The label the Poshmark tab shows for a size set. Its picker offers this text
// but stores the set's id, so a value coming back as this text is the same set.
function poshmarkSetLabel(set) {
  return String(set?.name || (set?.tags || []).join(' / ') || set?.id || '');
}

// The size set a stored sizeSetId names. The seller picks it from a list that
// shows the set's label and stores its id, but older drafts and imported rows
// carry the label itself. Match either, so a chosen group is never "missing".
function poshmarkSizeSet(sets, wanted) {
  const name = String(wanted ?? '').trim();
  if (!name) return null;
  const exact = sets.find(set => String(set.id) === name);
  if (exact) return exact;
  const key = poshmarkKey(name);
  return sets.find(set => poshmarkKey(poshmarkSetLabel(set)) === key)
    || sets.find(set => poshmarkKey(set.display) === key)
    || sets.find(set => poshmarkKey(set.id) === key)
    || null;
}

const POSHMARK_FIT_LABELS = { petite: 'Petite', plus: 'Plus', 'big_&_tall': 'Big & Tall', maternity: 'Maternity', juniors: 'Juniors' };

// A size inside the category's own size sets, as { set, size } or { problem }.
// An explicit direct-editor size wins over an older imported coded size.
// Otherwise the seller's size is matched only inside the sets their listing
// allows: a kids' size inside the boys' or girls' set the listing names, a
// fit (Petite, Plus, Big & Tall...) inside that set. Nothing crosses them.
function poshmarkSize(category, listing, { kids = false, leaf = category.id } = {}) {
  const specifics = listing.poshmark_specifics || {};
  const aspects = listing.form?.aspects || {};
  const sets = category.size_sets || [];
  const sizesOf = set => set.size_systems?.us?.sizes || [];
  const all = sets.flatMap(set => sizesOf(set).map(size => ({ set, size })));
  if (all.length && all.every(entry => entry.size.id === 'OS')) return { ...all[0], quantity: true };
  if (Object.hasOwn(specifics, 'sizeSetId')) {
    const selected = poshmarkSizeSet(sets, specifics.sizeSetId);
    if (!selected) return { problem: 'a size group Poshmark offers in this category' };
    const wanted = String(specifics.nativeSizeId || '').trim();
    const found = sizesOf(selected).find(size => size.id === wanted)
      || matchSize(wanted, sizesOf(selected).map(size => ({ size, keys: sizeEntryKeys([size.id, size.display, size.short]) })))[0]?.size;
    return found ? { set: selected, size: found } : { problem: 'a size from the selected Poshmark size group' };
  }
  const coded = String(aspects[`${leaf}_size`] ?? '').trim();
  const codedScale = String(aspects[`${leaf}_size_scale`] ?? '').trim();
  if (coded && codedScale === 'customSize') return { set: { tags: [] }, size: { id: coded, display: coded } };
  if (coded) {
    const found = all.find(entry => entry.size.id === coded && (!codedScale || entry.set.tags?.includes(codedScale)));
    if (found) return found;
  }
  const wanted = String(specifics[`${category.id}Size`] || specifics.size || listing.size || '').trim();
  if (!wanted) return null;
  const tagged = tag => sets.filter(set => set.tags?.includes(tag));
  const scale = String(specifics[`${category.id}SizeScale`] || '').trim() || codedScale;
  let groups;
  if (scale) {
    groups = [tagged(scale)];
  } else if (kids && sets.some(set => set.tags?.includes('boys') || set.tags?.includes('girls'))) {
    const gender = listingKidsGender(listing);
    if (!gender) return { problem: 'whether this is a boys\' or girls\' size' };
    groups = [tagged(gender), tagged('baby')];
  } else {
    const fit = listingSizeFit(listing);
    if (fit) {
      if (!tagged(fit).length) return { problem: `a size from a set Poshmark offers here (it has no ${POSHMARK_FIT_LABELS[fit] || fit} sizes in this category)` };
      groups = [tagged(fit)];
    } else {
      const standard = tagged('standard');
      // Past the standard range, Poshmark keeps larger sizes in Plus or Big & Tall.
      groups = standard.length ? [standard, [...tagged('plus'), ...tagged('big_&_tall')]] : [sets];
    }
  }
  for (const group of groups) {
    const entries = group.flatMap(set => sizesOf(set).map(size => ({ set, size,
      keys: sizeEntryKeys([size.id, size.short, size.display], { petite: set.tags?.includes('petite') }) })));
    const found = matchSize(wanted, entries);
    if (found.length) return { set: found[0].set, size: found[0].size };
  }
  return null;
}

// Smart Pricing's lowest accepted offer in whole dollars, or 0 for off. The
// listing's form decides when it has the setting, off included; otherwise the
// Poshmark specifics' minimum. Poshmark validates the selected amount.
function poshmarkSmartMinimum(listing) {
  if (listing.poshmark_specifics?.availability === 'not_for_sale') return 0;
  const direct = listing.poshmark_specifics?.smartSell;
  if (direct && typeof direct.enabled === 'boolean') {
    const value = direct.enabled ? Math.round(Number(direct.minimumPrice)) : 0;
    return value;
  }
  const smart = listing.form?.specifics?.smartSell;
  const minimum = smart && typeof smart === 'object'
    ? (smart.enabled ? Math.round(Number(smart.minPrice)) : 0)
    : Math.round(Number(listing.poshmark_specifics?.smartSellMinimumPrice || listing.poshmark_specifics?.smartSell?.minimumPrice || 0));
  return minimum;
}

// What the saved post says about Smart Pricing, when it differs from what was
// sent. A post that does not say leaves nothing to compare.
function poshmarkSmartWarning(post, saved) {
  if (typeof saved?.offer_auto_actions_v2_enabled !== 'boolean') {
    marketplaceLog('poshmark', 'smart-pricing', { read_back: 'missing' });
    return null;
  }
  const sent = post.offer_auto_actions_v2_enabled ? Number(post.offer_auto_actions_min_price_amount.val) : 0;
  const kept = saved.offer_auto_actions_v2_enabled ? Number(saved.offer_auto_actions_min_price_amount?.val) || 0 : 0;
  if (sent === kept) return null;
  return sent ? `Poshmark did not keep Smart Pricing at a $${sent} minimum. Check it in the listing.`
    : 'Poshmark left Smart Pricing on. Turn it off in the listing if you do not want it.';
}

function poshmarkMultiItem(listing, sizes) {
  const flag = listing.poshmark_specifics?.multiItem;
  if (flag === true || flag === 'true') return true;
  if (flag === false || flag === 'false') return false;
  const quantity = sizes.reduce((total, row) => total + Number(row.quantity_available) || 0, 0);
  return sizes.length > 1 || quantity > 1;
}

function poshmarkInventory(category, listing) {
  let rows = listing.poshmark_specifics?.inventoryRows;
  if (Object.hasOwn(listing.poshmark_specifics || {}, 'inventoryRows') && !Array.isArray(rows)) {
    return [];
  }
  const system = poshmarkSizeSystem(listing);
  const single = listing.poshmark_specifics?.multiItem === false || listing.poshmark_specifics?.multiItem === 'false';
  if (!Array.isArray(rows)) {
    const picked = poshmarkSize(category?.category || {}, listing, { kids: category?.department?.display === 'Kids', leaf: category?.leaf });
    const id = picked?.size?.id ?? String(listing.poshmark_specifics?.nativeSizeId ?? marketplaceCopy(listing, 'poshmark', 'size') ?? '').trim();
    const quantity = single ? 1 : Number(listing.quantity ?? 1);
    return [{ size_id: id, ...(picked?.size ? { size_obj: picked.size } : {}), size_system: picked?.size?.size_system || system,
      quantity_available: quantity, quantity_sold: 0, size_set_tags: picked?.set?.tags || [], seller_inventory_private_info: {} }];
  }
  if (single) rows = rows.slice(0, 1);
  const inventory = rows.map(row => {
    const custom = row?.sizeSetId === 'custom';
    const set = category?.category?.size_sets?.find(set => set.id === row?.sizeSetId);
    const id = String(row?.sizeId ?? '').trim();
    const size = custom && id ? { id, display: id, display_with_size_set: id, size_system: system }
      : set?.size_systems?.[system]?.sizes?.find(size => size.id === id);
    const quantity = single ? 1 : Number(row?.quantity);
    const sku = String(row?.sku ?? '').trim();
    return { size_id: id, ...(size ? { size_obj: size } : {}), size_system: system, quantity_available: quantity, quantity_sold: 0,
      size_set_tags: custom ? [] : set?.tags || [], seller_inventory_private_info: { sku } };
  });
  return inventory;
}

function poshmarkPostFields(catalog, listing, { brand = '', styleTags = [], draft = false } = {}) {
  const category = poshmarkCategory(catalog, listing);
  const categoryIds = String(listing.direct_category_ids?.poshmark || '').split('/');
  // Poshmark answers a post with no category with a bare ValidationError that
  // names nothing, and the sizes come from the category. Stop before writing.
  // A private draft may still be saved without one.
  if (!draft && !category && !categoryIds[0]) {
    throw marketplaceError('Poshmark needs a category from its own list. Choose one on the Poshmark tab.', {
      code: 'missing_fields',
      fields: [{ field: 'direct_category_ids.poshmark', message: 'Poshmark needs a category from its own list.' }],
    });
  }
  const sizes = poshmarkInventory(category, listing);
  const condition = poshmarkCondition(listing);
  const price = poshmarkPrice(listing);
  const title = String(marketplaceCopy(listing, 'poshmark', 'title') || '').trim();
  const description = String(marketplaceCopy(listing, 'poshmark', 'description') || '').trim();
  const originalPrice = poshmarkOriginalPrice(listing);
  const sku = String(listing.poshmark_specifics?.poshmarkSku ?? listing.sku ?? '').trim();
  const availability = listing.poshmark_specifics?.availability || 'available';
  let makeAvailableAt = '';
  if (availability === 'coming_soon') {
    const raw = String(listing.poshmark_specifics?.makeAvailableAt || '');
    const at = Date.parse(raw);
    makeAvailableAt = Number.isFinite(at) ? new Date(at).toISOString() : raw;
  }
  const cost = Number(listing.cost);
  const hasCost = Object.hasOwn(listing, 'cost');
  const blankCost = listing.cost == null || listing.cost === '';
  const colors = poshmarkColors(listing, catalog);
  const minimum = poshmarkSmartMinimum(listing);
  const smartEnabled = availability !== 'not_for_sale'
    && (minimum > 0 || listing.poshmark_specifics?.smartSell?.enabled === true);
  // The item's cost (Anteroom's share of the box price), in dollars and cents as Poshmark's editor keeps it.
  const currency = listing._seller_region === 'CA' ? 'CAD' : 'USD';
  const privateFields = {
    ...(sku || Object.hasOwn(listing.poshmark_specifics || {}, 'poshmarkSku') ? { sku } : {}),
    ...(hasCost ? { cost_price_amount: blankCost ? null : { val: cost.toFixed(2), currency_code: currency, currency_symbol: '$' } } : {}),
    ...(Object.hasOwn(listing.poshmark_specifics || {}, 'sellerNotes')
      ? { other_info: String(listing.poshmark_specifics.sellerNotes ?? '') } : {}),
  };
  return {
    title, description,
    catalog: category?.catalog || { department: categoryIds[0] || null, category: categoryIds[1] || null,
      category_features: categoryIds[2] ? [categoryIds[2]] : [] },
    inventory: { status: availability, multi_item: poshmarkMultiItem(listing, sizes), size_quantity_revision: 0, size_quantities: sizes },
    price_amount: { val: String(price), currency_code: currency, currency_symbol: '$' },
    original_price_amount: { val: String(originalPrice), currency_code: currency, currency_symbol: '$' },
    condition,
    brand,
    colors: [...new Set(colors)].slice(0, 2),
    style_tags: styleTags,
    offer_auto_actions_v2_enabled: smartEnabled,
    offer_auto_actions_min_price_amount: smartEnabled
      ? { val: String(minimum || listing.poshmark_specifics?.smartSell?.minimumPrice || 0), currency_code: currency } : null,
    ...(makeAvailableAt ? { make_available_at: makeAvailableAt } : {}),
    ...(Object.keys(privateFields).length ? { seller_private_info: privateFields } : {}),
  };
}

// Every catalog read the post needs, before anything is written.
async function poshmarkPreparedPost(listing, deadline, origin = POSHMARK, { draft = false } = {}) {
  const catalog = await poshmarkCatalogData(deadline, origin);
  const brand = await poshmarkBrand(listing, deadline, origin);
  const styleTags = poshmarkPostStyleTags(listing, await poshmarkStyleTags(deadline, origin));
  /** @type {Record<string, any>} */
  const post = poshmarkPostFields(catalog, listing, { brand, styleTags, draft });
  const discountId = listing.poshmark_specifics?.shippingDiscountId;
  if (Object.hasOwn(listing.poshmark_specifics || {}, 'shippingDiscountId')) {
    const discounts = await poshmarkShippingDiscounts(deadline, origin);
    const selected = discountId ? discounts.find(row => row.id === discountId)
      : discounts.find(row => Number(row.discount_amount?.val) === 0);
    if (!selected) throw marketplaceMissing('poshmark', [{
      field: 'poshmark_specifics.shippingDiscountId', needs: 'an available shipping discount option',
    }]);
    post.seller_shipping_discount = { id: selected.id };
  }
  return post;
}

function poshmarkListingUrl(id, origin = POSHMARK) {
  return `${origin}/listing/${id}`;
}

function poshmarkDraftUrl(id, origin = POSHMARK) {
  return `${origin}/edit-listing/${id}`;
}

function poshmarkPostDifferences(actual, expected, photoCount) {
  const text = value => marketplaceText(String(value ?? ''));
  const strings = values => (values || []).map(value => String(value?.name ?? value)).sort();
  const sizes = inventory => (inventory?.size_quantities || []).map(row => ({
    id: String(row.size_id ?? row.size_obj?.id ?? ''), quantity: Number(row.quantity_available),
    system: String(row.size_system || 'us'),
    tags: strings(row.size_set_tags), sku: String(row.seller_inventory_private_info?.sku ?? ''),
  })).sort((a, b) => a.id.localeCompare(b.id));
  const instant = value => {
    const at = Date.parse(String(value || ''));
    return Number.isFinite(at) ? Math.round(at / 60000) : null;
  };
  /** @type {Record<string, any>} */
  const fields = {
    title: [text(actual.title), text(expected.title)],
    description: [text(actual.description), text(expected.description)],
    brand: [text(actual.brand).toLowerCase(), text(expected.brand).toLowerCase()],
    condition: [actual.condition, expected.condition],
    category: [['department', 'category'].map(k => actual.catalog?.[k]), ['department', 'category'].map(k => expected.catalog?.[k])],
    subcategory: [strings(actual.catalog?.category_features), strings(expected.catalog?.category_features)],
    sizes: [sizes(actual.inventory), sizes(expected.inventory)],
    availability: [actual.inventory?.status, expected.inventory?.status],
    ...(expected.make_available_at ? { 'drop time': [instant(actual.make_available_at), instant(expected.make_available_at)] } : {}),
    colors: [strings(actual.colors), strings(expected.colors)],
    'style tags': [strings(actual.style_tags), strings(expected.style_tags)],
    price: [Number(actual.price_amount?.val), Number(expected.price_amount?.val)],
    'original price': [Number(actual.original_price_amount?.val), Number(expected.original_price_amount?.val)],
    photos: [(actual.cover_shot?.id ? 1 : 0) + (actual.pictures?.length || 0), photoCount],
  };
  if (expected.seller_shipping_discount) fields['shipping discount'] = [actual.seller_shipping_discount?.id, expected.seller_shipping_discount.id];
  if (Object.hasOwn(expected, 'videos')) fields.videos = [(actual.videos || []).map(video => video.id).sort(), expected.videos.map(video => video.id).sort()];
  for (const key of ['sku', 'cost_price_amount', 'other_info']) {
    if (expected.seller_private_info?.[key] !== undefined) {
      const amount = value => value?.val == null || value.val === '' ? null : Number(value.val);
      fields[key] = key === 'cost_price_amount'
        ? [amount(actual.seller_private_info?.[key]), amount(expected.seller_private_info[key])]
        : [String(actual.seller_private_info?.[key] ?? ''), String(expected.seller_private_info[key])];
    }
  }
  return Object.entries(fields).filter(([, pair]) => JSON.stringify(pair[0]) !== JSON.stringify(pair[1])).map(([field]) => field);
}

// Edit the post that is already published. The same field save the editor uses,
// without creating a post and without calling publish again.
async function updatePoshmarkPost(msg, recovery = false) {
  const p = msg.payload;
  const origin = poshmarkOrigin(p.listing?._seller_region);
  const deadline = Date.now() + 150000;
  const id = String(p.listing_id || '');
  const key = `native_operation_${p.operation_id}`;
  let stage = 'prepare';
  try {
    if (!/^[a-f0-9]{24}$/.test(id) || (p.confirm !== true && !recovery)) {
      return marketplaceFailure(marketplaceError('Confirm updating the live Poshmark listing.'), true);
    }
    const account = await poshmarkAccount(origin);
    assertExpectedAccount('poshmark', account.user_id, p.expected_account_id);
    const client = poshmarkClient(deadline, '', origin);
    const existing = await client.call('GET', `/vm-rest/posts/${id}`, undefined, { step: 'read' });
    if (String(existing.creator_id) !== account.user_id) throw marketplaceError('This Poshmark listing belongs to another account.');
    const sold = (existing.inventory?.size_quantities || []).some(entry => Number(entry.quantity_sold) > 0);
    if (sold || existing.status !== 'published') throw marketplaceError('This Poshmark listing is not live. It was not changed.');
    const post = await poshmarkPreparedPost(p.listing || {}, deadline, origin);
    poshmarkVideoData(p);
    if (recovery) poshmarkExpectedVideo(post, p, (await chrome.storage.local.get(key))[key]);
    const matches = saved => saved.status === 'published'
      && !poshmarkPostDifferences(saved, post, p.photos?.length ?? p.expected_photo_count).length;
    if (recovery) {
      if (!matches(existing)) return marketplaceFailure(new Error('Poshmark has not confirmed the update. Check the live listing before trying again.'), false);
      const warning = [poshmarkSmartWarning(post, existing), poshmarkVideoPending(existing, post) ? 'Poshmark is still processing the video.' : ''].filter(Boolean).join(' ');
      return { ok: true, state: 'published', listing_url: poshmarkListingUrl(id, origin), observedAccountId: account.user_id, ...(warning ? { warning } : {}) };
    }
    post.inventory.size_quantity_revision = Number(existing.inventory?.size_quantity_revision) || 0;
    client.csrf = await poshmarkCsrf(deadline, origin);
    await poshmarkSendVideo(client, id, p, msg.job_id, post, key);
    const ids = [];
    for (const photo of p.photos) ids.push(await client.photo(id, await nativePhoto(msg.job_id, photo, deadline)));
    const journal = (await chrome.storage.local.get(key))[key] || {};
    await chrome.storage.local.set({ [key]: { ...journal, poshmark_post_id: id, poshmark_update_sent: true } });
    stage = 'saving';
    await client.call('POST', `/vm-rest/posts/${id}`, { post: { ...post, cover_shot: { id: ids[0] }, pictures: ids.slice(1).map(photoId => ({ id: photoId })) } },
      { step: 'save', what: 'the update' });
    stage = 'saved';
    const saved = await client.call('GET', `/vm-rest/posts/${id}`, undefined, { step: 'read-back' });
    if (!matches(saved)) throw new Error('Poshmark did not keep this listing revision. Check the live listing before trying again.');
    const warning = [poshmarkSmartWarning(post, saved), poshmarkVideoPending(saved, post) ? 'Poshmark is still processing the video.' : ''].filter(Boolean).join(' ');
    return { ok: true, state: 'published', listing_url: poshmarkListingUrl(id, origin), observedAccountId: account.user_id, ...(warning ? { warning } : {}) };
  } catch (error) {
    const safe = stage === 'prepare' || (stage === 'saving' && error.rejected === true);
    return marketplaceFailure(error, safe && !recovery);
  }
}

async function runPoshmarkApi(msg, recovery = false) {
  if (msg.payload?.action === 'update') return await updatePoshmarkPost(msg, recovery);
  const p = msg.payload;
  const origin = poshmarkOrigin(p.listing?._seller_region);
  const deadline = Date.now() + 150000;
  const key = `native_operation_${p.operation_id}`;
  let created = null;
  let existingDraft = false;
  const draftOnly = p.action === 'save_draft';
  // prepare -> creating -> created -> publishing -> published
  let stage = 'prepare';
  let client = poshmarkClient(deadline, '', origin);
  try {
    if (!['list', 'save_draft'].includes(p.action)) return marketplaceFailure(marketplaceError('Unsupported Poshmark action.'), true);
    if (recovery) {
      const journal = (await chrome.storage.local.get(key))[key] || {};
      if (!journal.poshmark_post_id) return marketplaceFailure(new Error('Poshmark did not confirm a listing. Check your Poshmark closet before trying again.'), false);
      const post = await client.call('GET', `/vm-rest/posts/${journal.poshmark_post_id}`, undefined, { step: 'recover' });
      if (draftOnly) {
        const account = await poshmarkAccount(origin);
        const expected = await poshmarkPreparedPost(p.listing || {}, deadline, origin, { draft: true });
        poshmarkExpectedVideo(expected, p, journal);
        if (String(post.creator_id) !== account.user_id || post.status !== 'user_draft'
            || poshmarkPostDifferences(post, expected, p.photos?.length ?? p.expected_photo_count).length) {
          return marketplaceFailure(marketplaceError('Poshmark has not confirmed this draft revision. Check your Poshmark drafts before trying again.'), false);
        }
        const pendingVideo = poshmarkVideoPending(post, expected);
        return { ok: true, state: 'draft', draft_url: poshmarkDraftUrl(journal.poshmark_post_id, origin), observedAccountId: account.user_id,
          ...(pendingVideo ? { warning: 'Poshmark is still processing the video. List will wait for it to finish.' } : {}) };
      }
      if (post.status === 'published') return { ok: true, state: 'published', listing_url: poshmarkListingUrl(journal.poshmark_post_id, origin) };
      return marketplaceFailure(new Error(`Poshmark has post ${journal.poshmark_post_id} but it is not listed. Check your Poshmark closet before trying again.`), false);
    }
    if (!draftOnly && p.confirm !== true) return marketplaceFailure(marketplaceError('Confirm listing on Poshmark.'), true);
    const account = await poshmarkAccount(origin);
    assertExpectedAccount('poshmark', account.user_id, p.expected_account_id);
    const post = await poshmarkPreparedPost(p.listing || {}, deadline, origin, { draft: draftOnly });
    poshmarkVideoData(p);
    client = poshmarkClient(deadline, await poshmarkCsrf(deadline, origin), origin);

    if (p.draft_url) {
      const match = String(p.draft_url).startsWith(origin + '/') && /^\/edit-listing\/([a-f0-9]{24})$/.exec(String(p.draft_url).slice(origin.length));
      if (!match) throw marketplaceError('Invalid native draft link.');
      const held = await client.call('GET', `/vm-rest/posts/${match[1]}`, undefined, { step: 'read-draft' });
      if (String(held.creator_id) !== account.user_id || held.status !== 'user_draft'
          || (held.inventory?.size_quantities || []).some(row => Number(row.quantity_sold) > 0)) {
        throw marketplaceError('This Poshmark post is not your private draft. It was not changed.');
      }
      created = match[1];
      existingDraft = true;
      post.inventory.size_quantity_revision = Number(held.inventory?.size_quantity_revision) || 0;
    } else {
      stage = 'creating';
      const fresh = await client.call('POST', `/vm-rest/users/${account.user_id}/posts`, {}, { step: 'create', what: 'a new listing' });
      if (!/^[a-f0-9]{24}$/.test(String(fresh.id))) throw marketplaceError('Poshmark did not confirm a new listing.', { code: 'schema_drift', rejected: false });
      created = String(fresh.id);
    }
    stage = 'created';
    const journal = (await chrome.storage.local.get(key))[key] || {};
    await chrome.storage.local.set({ [key]: { ...journal, poshmark_post_id: created } });
    await poshmarkSendVideo(client, created, p, msg.job_id, post, key);
    const ids = [];
    for (const photo of p.photos) ids.push(await client.photo(created, await nativePhoto(msg.job_id, photo, deadline)));
    const savedFields = { ...post, cover_shot: { id: ids[0] }, pictures: ids.slice(1).map(id => ({ id })) };
    await client.call('POST', `/vm-rest/posts/${created}`, { post: savedFields },
      { step: 'save', what: 'the listing details' });
    if (draftOnly) {
      stage = 'saving-draft';
      // Current native editor: publishAsDraft uses PUT with postRequestParams.
      await client.call('PUT', `/vm-rest/posts/${created}/status/user_draft`, { post: savedFields },
        { step: 'save-draft', what: 'to save the private draft' });
      const saved = await client.call('GET', `/vm-rest/posts/${created}`, undefined, { step: 'read-back' });
      const differences = poshmarkPostDifferences(saved, post, p.photos.length);
      if (saved.id !== created || String(saved.creator_id) !== account.user_id || saved.status !== 'user_draft' || differences.length) {
        throw marketplaceError(`Poshmark did not keep this draft revision${differences.length ? ` (${differences.join(', ')})` : ''}. Check your Poshmark drafts.`, { code: 'uncertain', rejected: false });
      }
      const pendingVideo = poshmarkVideoPending(saved, post);
      return { ok: true, state: 'draft', draft_url: poshmarkDraftUrl(created, origin), observedAccountId: account.user_id,
        ...(pendingVideo ? { warning: 'Poshmark is still processing the video. List will wait for it to finish.' } : {}) };
    }
    const checked = await client.call('GET', `/vm-rest/posts/${created}`, undefined, { step: 'verify-before-publish' });
    const differences = poshmarkPostDifferences(checked, post, p.photos.length);
    if (checked.id !== created || String(checked.creator_id) !== account.user_id
        || !['draft', 'user_draft'].includes(checked.status) || differences.length) {
      throw marketplaceError(`Poshmark’s draft does not match this revision${differences.length ? ` (${differences.join(', ')})` : ''}. It was not published.`);
    }
    await poshmarkWaitForVideo(client, created, post, deadline);
    stage = 'publishing';
    // Poshmark's own editor certifies the listing when it publishes.
    await client.call('PUT', `/vm-rest/posts/${created}/status/published?user_certified=true`, {}, { step: 'publish', what: 'to list it' });
    stage = 'published';
    const published = await client.call('GET', `/vm-rest/posts/${created}`, undefined, { step: 'read-back' });
    if (published.status !== 'published') throw new Error('Poshmark has not confirmed the listing.');
    if (Object.hasOwn(post, 'videos') && poshmarkPostDifferences(published, post, p.photos.length).includes('videos')) {
      throw new Error('Poshmark did not keep the selected video. Check the live listing before trying again.');
    }
    const warning = poshmarkSmartWarning(post, published);
    return { ok: true, state: 'published', listing_url: poshmarkListingUrl(created, origin), observedAccountId: account.user_id, ...(warning ? { warning } : {}) };
  } catch (error) {
    if (recovery) return marketplaceFailure(error, false);
    // Until the publish request, nothing is public; a clear refusal of it is safe too.
    let safe = stage === 'prepare' || (stage === 'creating' && error.rejected === true)
      || stage === 'created' || (stage === 'publishing' && error.rejected === true);
    if (existingDraft && stage !== 'prepare') safe = false;
    if (created && safe && !existingDraft) {
      // Remove the unlisted post so a retry starts clean. Runs after a cancel or
      // the deadline too, with its own short limit; only a confirmed removal is safe.
      try {
        await client.call('DELETE', `/vm-rest/posts/${created}?app_type=web`, undefined, { step: 'cleanup', what: 'the cleanup', guard: false, timeoutMs: 10000 });
      } catch (cleanup) {
        marketplaceLog('poshmark', 'cleanup', { error_code: cleanup.code || 'failed' });
        safe = false;
      }
    }
    const result = marketplaceFailure(error, safe);
    if (created && !safe) result.error = `${result.error} Check post ${created} in your Poshmark closet before trying again.`;
    return result;
  }
}

const POSHMARK_MAX_DAILY_FOLLOWS = 1000;
const POSHMARK_MAX_DAILY_UNFOLLOWS = 1000;

async function poshmarkActiveParty(client) {
  const data = await client.call('GET', '/vm-rest/parties?app_type=web&status=active', undefined, { step: 'party-list', what: 'active Posh Parties' });
  const list = Array.isArray(data) ? data : Array.isArray(data?.data) ? data.data : Array.isArray(data?.parties) ? data.parties : [];
  const live = list.find(party => party && (party.id || party.event_id) && party.status !== 'ended');
  return live ? String(live.id || live.event_id) : null;
}

async function poshmarkShareToParty(client, postId, partyId) {
  await client.call('PUT', `/vm-rest/users/self/shared_posts/${postId}?event_id=${encodeURIComponent(partyId)}`, {},
    { step: 'party-share', what: 'the Posh Party share' });
  return { ok: true, state: 'done', share_mode: 'party', party_id: partyId };
}

async function poshmarkCommunityShares(client, account, maxShares) {
  const limit = Math.max(1, Math.min(100, Number(maxShares) || 25));
  const feed = await client.call('GET', `/vm-rest/users/${account.user_id}/newsfeed?type=share&app_type=web&count=${limit}`,
    undefined, { step: 'community-feed', what: 'recent sharers' });
  const events = Array.isArray(feed) ? feed : Array.isArray(feed?.data) ? feed.data : Array.isArray(feed?.events) ? feed.events : [];
  const sharers = [];
  const seen = new Set();
  for (const event of events) {
    const actor = String(event?.actor_id || event?.user_id || event?.user?.id || '');
    const postId = String(event?.return_post_id || event?.target_post_id || '');
    if (!actor || actor === account.user_id || seen.has(actor)) continue;
    seen.add(actor);
    sharers.push({ actor, postId });
    if (sharers.length >= limit) break;
  }
  let shared = 0;
  for (const entry of sharers) {
    let targetPost = entry.postId;
    if (!targetPost) {
      const closet = await client.call('GET', `/vm-rest/users/${entry.actor}/posts?app_type=web&count=1`,
        undefined, { step: 'community-closet', what: 'a sharer closet' });
      const posts = Array.isArray(closet) ? closet : Array.isArray(closet?.data) ? closet.data : [];
      targetPost = posts[0]?.id ? String(posts[0].id) : '';
    }
    if (!/^[a-f0-9]{24}$/.test(targetPost)) continue;
    await client.call('PUT', `/vm-rest/users/self/shared_posts/${targetPost}`, {},
      { step: 'community-share', what: 'the community return share' });
    shared += 1;
  }
  return { ok: true, state: 'done', share_mode: 'community', recipient_count: shared };
}

function poshmarkCents(amount) {
  const value = Number(amount?.val ?? amount);
  return Number.isFinite(value) && value > 0 ? Math.round(value * 100) : 0;
}

// Whole dollars, as Poshmark's own offer form computes them.
function poshmarkOfferCents(priceCents, percent) {
  return Math.floor((priceCents / 100) * (100 - percent) / 100) * 100;
}

async function poshmarkSendPrivateBundleOffer(client, account, payload) {
  const listingId = String(payload.listing_id || '');
  const reviewedPriceCents = Number(payload.price_cents);
  const reviewedOfferCents = Number(payload.offer_price_cents);
  const reviewedFloorCents = Number(payload.floor_cents);
  const pauseMinutes = Math.max(1, Number(payload.bundle_pause_minutes) || 15);
  const minItems = Math.max(1, Number(payload.bundle_min_items) || 1);
  const bundleComment = typeof payload.bundle_comment === 'string' ? payload.bundle_comment.trim().slice(0, 500) : '';
  const likesResp = await client.call('GET', `/vm-rest/posts/${listingId}/likes?app_type=web&count=25`,
    undefined, { step: 'bundle-likers', what: 'recent likers' });
  const likes = Array.isArray(likesResp) ? likesResp : Array.isArray(likesResp?.data) ? likesResp.data : [];
  const cutoff = Date.now() - pauseMinutes * 60 * 1000;
  const eligibleBuyers = likes.filter(item => {
    const raw = item?.created_at || item?.liked_at;
    if (typeof raw !== 'string' || !raw.trim()) return false;
    const likedAt = Date.parse(raw);
    return Number.isFinite(likedAt) && likedAt <= cutoff;
  });
  if (!eligibleBuyers.length) {
    throw marketplaceError('Waiting for buyer like activity to pause before sending a bundle offer.', { code: 'bundle_waiting' });
  }
  const buyer = eligibleBuyers[0];
  const buyerId = String(buyer.user_id || buyer.id || '');
  const buyerHandle = String(buyer.username || buyer.handle || '');
  if (!buyerId) throw marketplaceError('Poshmark did not return a buyer for this bundle offer.');
  const bundleResp = await client.call('POST', `/vm-rest/users/${account.user_id}/bundles`, {
    buyer_id: buyerId,
    post_ids: [listingId],
  }, { step: 'bundle-create', what: 'creating the private bundle' });
  let bundle = bundleResp?.bundle || bundleResp;
  const bundleId = String(bundle?.id || '');
  if (!bundleId) throw marketplaceError('Poshmark did not return a bundle ID.');
  let posts = Array.isArray(bundle?.posts) ? bundle.posts : null;
  let itemCount = Number(bundle?.item_count ?? (posts ? posts.length : NaN));
  if (!Number.isInteger(itemCount) || itemCount < 1) {
    throw marketplaceError('Poshmark did not return the bundle item count.');
  }
  if (!posts || posts.length !== itemCount) {
    try {
      const detailResp = await client.call('GET', `/vm-rest/bundles/${bundleId}?app_type=web`,
        undefined, { step: 'bundle-read', what: 'reading the private bundle' });
      const detail = detailResp?.bundle || detailResp;
      if (Array.isArray(detail?.posts)) {
        bundle = { ...bundle, ...detail };
        posts = detail.posts;
        itemCount = Number(detail.item_count ?? posts.length);
      }
    } catch {
      // Fall through to strict refusal below when bundle membership cannot be verified.
    }
  }
  if (!Array.isArray(posts) || posts.length !== itemCount) {
    throw marketplaceError('Anteroom could not verify every item in this Poshmark bundle.');
  }
  if (itemCount < minItems) {
    throw marketplaceError(`Bundle has ${itemCount} item(s), below the ${minItems}-item minimum.`);
  }

  let finalOfferCents = reviewedOfferCents;
  let combinedPriceCents = reviewedPriceCents;
  let combinedFloorCents = reviewedFloorCents;

  if (itemCount === 1) {
    if (String(posts[0]?.id || '') !== listingId) {
      throw marketplaceError('Anteroom could not verify a single-item bundle at the reviewed price.');
    }
    let currentPrice = poshmarkCents(posts[0]?.price_amount)
      || poshmarkCents(bundle?.total_price_amount);
    if (!currentPrice) {
      const fetched = await client.call('GET', `/vm-rest/posts/${listingId}?app_type=web`,
        undefined, { step: 'bundle-item-read', what: 'reading the bundle listing' });
      if (String(fetched?.creator_id || '') !== account.user_id) {
        throw marketplaceError('This Poshmark listing belongs to another account.');
      }
      currentPrice = poshmarkCents(fetched?.price_amount);
    }
    if (!currentPrice || currentPrice !== reviewedPriceCents) {
      throw marketplaceError('The reviewed Poshmark listing price changed inside the bundle. Review the bundle offer again.');
    }
  } else {
    const discountPercent = Number(payload.discount_percent);
    if (!Number.isInteger(discountPercent) || discountPercent < 1 || discountPercent > 99) {
      throw marketplaceError('Anteroom requires a verified discount percentage for multi-item bundles.');
    }
    const floorsMap = payload.bundle_item_floors && typeof payload.bundle_item_floors === 'object' && !Array.isArray(payload.bundle_item_floors)
      ? payload.bundle_item_floors
      : null;
    if (!floorsMap) {
      throw marketplaceError('Anteroom could not verify per-item floors for this multi-item bundle.');
    }
    const seenIds = new Set();
    let totalPrice = 0;
    let totalFloor = 0;
    for (const item of posts) {
      const postId = String(item?.id || '');
      if (!/^[a-f0-9]{24}$/.test(postId) || seenIds.has(postId)) {
        throw marketplaceError('Anteroom could not verify every listing ID in this multi-item bundle.');
      }
      seenIds.add(postId);
      let itemPrice = poshmarkCents(item?.price_amount);
      if (!itemPrice) {
        const fetched = await client.call('GET', `/vm-rest/posts/${postId}?app_type=web`,
          undefined, { step: 'bundle-item-read', what: 'reading a bundle listing' });
        if (String(fetched?.creator_id || '') !== account.user_id) {
          throw marketplaceError('A listing in this bundle belongs to another account.');
        }
        itemPrice = poshmarkCents(fetched?.price_amount);
      }
      if (!itemPrice) {
        throw marketplaceError('Anteroom could not verify the price of every item in this multi-item bundle.');
      }
      if (postId === listingId && itemPrice !== reviewedPriceCents) {
        throw marketplaceError('The reviewed Poshmark listing price changed inside the bundle.');
      }
      const rawFloor = Object.hasOwn(floorsMap, postId)
        ? floorsMap[postId]
        : (postId === listingId ? reviewedFloorCents : null);
      const itemFloor = Number(rawFloor);
      if (!Number.isInteger(itemFloor) || itemFloor <= 0) {
        throw marketplaceError('Anteroom could not verify a seller floor for every item in this multi-item bundle.');
      }
      totalPrice += itemPrice;
      totalFloor += itemFloor;
    }
    if (!seenIds.has(listingId)) {
      throw marketplaceError('The reviewed listing was not found in this Poshmark bundle.');
    }
    combinedPriceCents = totalPrice;
    combinedFloorCents = totalFloor;
    finalOfferCents = poshmarkOfferCents(combinedPriceCents, discountPercent);
    if (!Number.isInteger(finalOfferCents) || finalOfferCents <= 0 || finalOfferCents % 100 !== 0 || finalOfferCents < combinedFloorCents) {
      throw marketplaceError('This multi-item bundle offer is below your combined seller floor.');
    }
  }

  const offerBody = {
    offer_amount: { val: String(finalOfferCents / 100), currency_code: 'USD' },
    offer_api_version: 3,
  };
  if (payload.shipping_discount_id) {
    offerBody.seller_shipping_discount = { id: String(payload.shipping_discount_id) };
  }
  await client.call('POST', `/vm-rest/bundles/${bundleId}/offers`, offerBody,
    { step: 'bundle-offer', what: 'the private bundle offer' });
  const isFirstBundle = bundle?.is_first_bundle !== false && Number(bundle?.comment_count || 0) === 0;
  if (bundleComment && isFirstBundle) {
    await client.call('POST', `/vm-rest/bundles/${bundleId}/comments`, { comment: bundleComment },
      { step: 'bundle-comment', what: 'the first bundle comment' });
  }
  return {
    ok: true,
    state: 'done',
    confirmation: 'request_accepted',
    recipient_count: 1,
    buyer_handle: buyerHandle || buyerId,
    bundle_id: bundleId,
    bundle_item_count: itemCount,
    bundle_total_price_cents: combinedPriceCents,
    bundle_floor_cents: combinedFloorCents,
    bundle_offer_price_cents: finalOfferCents,
  };
}

async function poshmarkRunFollows(client, account, config = {}) {
  const reciprocal = Boolean(config.reciprocal_24h);
  const newCap = Math.max(0, Math.min(POSHMARK_MAX_DAILY_FOLLOWS, Number(config.new_active_sellers_cap) || 0));
  const unfollowCap = Math.max(0, Math.min(POSHMARK_MAX_DAILY_UNFOLLOWS, Number(config.unfollow_cap) || 0));
  const unsubLive = Boolean(config.unsubscribe_live_shows);

  const totalCap = config.remaining_follow_cap === undefined ? POSHMARK_MAX_DAILY_FOLLOWS
    : Math.max(0, Math.min(POSHMARK_MAX_DAILY_FOLLOWS, Math.trunc(Number(config.remaining_follow_cap)) || 0));
  let activeFollowed = 0;
  let followed = 0;
  let unfollowed = 0;

  if (reciprocal && totalCap > 0) {
    const feed = await client.call('GET', `/vm-rest/users/${account.user_id}/newsfeed?type=follow&app_type=web&count=100`,
      undefined, { step: 'follow-feed', what: 'recent followers' });
    const events = Array.isArray(feed) ? feed : Array.isArray(feed?.data) ? feed.data : [];
    const since = Date.now() - 24 * 60 * 60 * 1000;
    for (const ev of events) {
      const uid = String(ev?.actor_id || ev?.user_id || ev?.user?.id || '');
      const created = Date.parse(ev?.created_at || '');
      if (!uid || uid === account.user_id || (Number.isFinite(created) && created < since)) continue;
      if (followed >= totalCap) break;
      await client.call('PUT', `/vm-rest/users/self/followed_users/${uid}`, {},
        { step: 'follow-reciprocal', what: 'following back a recent follower' });
      followed += 1;
    }
  }

  if (newCap > 0) {
    const remaining = Math.min(newCap, totalCap - followed);
    if (remaining > 0) {
      const active = await client.call('GET', `/vm-rest/users/active?app_type=web&count=${remaining}`,
        undefined, { step: 'active-sellers', what: 'active Poshmark sellers' });
      const users = Array.isArray(active) ? active : Array.isArray(active?.data) ? active.data : [];
      for (const user of users.slice(0, remaining)) {
        const uid = String(user?.id || user?.user_id || '');
        if (!uid || uid === account.user_id) continue;
        await client.call('PUT', `/vm-rest/users/self/followed_users/${uid}`, {},
          { step: 'follow-active', what: 'following an active seller' });
        activeFollowed += 1;
        followed += 1;
      }
    }
  }

  if (unfollowCap > 0) {
    const following = await client.call('GET', `/vm-rest/users/${account.user_id}/following?app_type=web&count=${unfollowCap}`,
      undefined, { step: 'following-list', what: 'followed accounts' });
    const users = Array.isArray(following) ? following : Array.isArray(following?.data) ? following.data : [];
    for (const user of users.slice(0, unfollowCap)) {
      const uid = String(user?.id || user?.user_id || '');
      if (!uid || uid === account.user_id) continue;
      await client.call('DELETE', `/vm-rest/users/self/followed_users/${uid}`, undefined,
        { step: 'unfollow', what: 'unfollowing an account' });
      unfollowed += 1;
    }
  }

  if (unsubLive) {
    await client.call('PUT', '/vm-rest/users/self/notification_settings', { live_show_notifications: false },
      { step: 'live-show-unsub', what: 'unsubscribing from Live Show notifications' });
  }

  return {
    ok: true,
    state: 'done',
    followed_count: followed,
    active_followed_count: activeFollowed,
    unfollowed_count: unfollowed,
    unsubscribed_live_shows: unsubLive,
  };
}

