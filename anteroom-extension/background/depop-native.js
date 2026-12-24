// Independently inspected Depop web request builders (2026-10-24).
// Session material stays in the extension worker. No marketplace tab is used.

const DEPOP_COLOURS = new Set(['black', 'grey', 'white', 'brown', 'tan', 'cream', 'yellow', 'red', 'burgundy', 'pink', 'purple', 'blue', 'navy', 'green', 'khaki', 'orange', 'silver', 'gold', 'multi']);

const DEPOP_CONDITIONS = new Set(['brand_new', 'used_like_new', 'used_excellent', 'used_good', 'used_fair']);

// Packaged safety bounds: accept canonical slugs sent by the server directly.
function depopCanonicalCondition(value) {
  const slug = String(value || '').trim().toLowerCase();
  return DEPOP_CONDITIONS.has(slug) ? slug : '';
}

function depopCanonicalColour(value) {
  const slug = String(value || '').trim().toLowerCase();
  return DEPOP_COLOURS.has(slug) ? slug : '';
}

// Removal note: Anteroom servers prior to 2026-12-03 sent raw labels instead of
// server-normalized slugs in depop_specifics; keep this label fallback for older
// servers and Depop API readback until 2027-03-01.
function depopCondition(value) {
  const canonical = depopCanonicalCondition(value);
  if (canonical) return canonical;
  const text = String(value || '').trim().toLowerCase();
  if (/defect|imperfection/.test(text)) return 'used_good';
  if (/fair|poor/.test(text)) return 'used_fair';
  if (/excellent/.test(text)) return 'used_excellent';
  if (/like new|nwot|new without/.test(text)) return 'used_like_new';
  if (/brand new|nwt|new with tags|^new\b/.test(text)) return 'brand_new';
  if (/good|pre-owned|preowned|used/.test(text)) return 'used_good';
  return '';
}

function depopColour(value) {
  const canonical = depopCanonicalColour(value);
  if (canonical) return canonical;
  const name = String(value || '').trim().toLowerCase().replace('gray', 'grey').replace('beige', 'tan')
    .replace(/^multi[- ]?colou?r(?:ed)?$/, 'multi');
  return DEPOP_COLOURS.has(name) ? name : '';
}

// Age, style, and source use Anteroom's option codes. Colour and condition
// are Depop's own slugs. Brand stays on the draft until Depop's brand id is known.
const DEPOP_CURRENCIES = { US: 'USD', CA: 'CAD', GB: 'GBP', AU: 'AUD' };

function depopRegion(listing) {
  const region = listing?._seller_region;
  return Object.hasOwn(DEPOP_CURRENCIES, region) ? region : 'US';
}

function depopPrice(listing) {
  const locked = Array.isArray(listing?.seller_fields) && listing.seller_fields.includes('depop_specifics.price');
  const override = listing?.depop_specifics?.price;
  if (locked && override != null && override !== '') return override;
  return listing?.price;
}

// Anteroom sends the Depop form's own photos in order; Depop keeps eight.
function depopChosenPhotos(photos) {
  const list = Array.isArray(photos) ? photos : [];
  return list.slice(0, 8);
}

function depopFormFields(listing, attributes) {
  const specifics = listing?.form?.specifics || {};
  const depopSpec = listing?.depop_specifics;
  const fields = {};
  // Prefer server-normalized canonical slugs on depop_specifics (including explicit clears).
  const own = depopSpec?.colour;
  const colour = (Array.isArray(own) ? own : [listing?.primaryColor, listing?.secondaryColor])
    .map(value => depopCanonicalColour(value) || depopColour(value)).filter(Boolean);
  if (colour.length || Array.isArray(own)) fields.colour = [...new Set(colour)].slice(0, 2);
  const hasOwnCondition = Boolean(depopSpec && Object.hasOwn(depopSpec, 'condition') && depopSpec.condition != null);
  const rawCondition = hasOwnCondition
    ? depopSpec.condition
    : (listing?.form?.overrides?.condition || listing?.condition);
  const condition = String(rawCondition ?? '').trim() === ''
    ? ''
    : (depopCanonicalCondition(rawCondition) || depopCondition(rawCondition));
  if (condition) fields.condition = condition;
  for (const key of ['age', 'source', 'style']) {
    const own = listing?.depop_specifics?.[key];
    const definition = attributes?.[key];
    const raw = definition?.attributes ? own ?? specifics[key] : Array.isArray(own) ? own : specifics[key];
    let values = (Array.isArray(raw) ? raw : typeof raw === 'string' ? [raw] : []).map(String).filter(Boolean);
    if (definition?.attributes) {
      values = values.map(value => definition.attributes.find(row => row.status !== 'inactive'
        && (marketplaceNameKey(row.id) === marketplaceNameKey(value) || marketplaceNameKey(depopName(row)) === marketplaceNameKey(value)))?.id).filter(Boolean);
    }
    if (values.length || Array.isArray(own)) fields[key] = [...new Set(values)].slice(0, Number(definition?.max_selection) || 3);
  }
  return fields;
}

// Anteroom stores Depop's own category id, such as kidswear_jackets. The draft
// wants the product type, whether it is kids', and male/female/unisex.
function depopCategoryFields(listing) {
  const id = String(listing?.direct_category_ids?.depop || '');
  const match = /^(kidswear|menswear|womenswear)_(.+)$/.exec(id);
  if (!match) return null;
  const kids = match[1] === 'kidswear';
  const listed = String(listing?.department || '');
  const gender = kids
    ? (/boy/i.test(listed) ? 'male' : /girl/i.test(listed) ? 'female' : 'unisex')
    : (match[1] === 'menswear' ? 'male' : 'female');
  return { product_type: match[2], is_kids: kids, gender };
}

function depopBrandLabel(row) {
  return String(row?.name_i18n?.['en-US'] ?? row?.name ?? row?.title ?? '').trim();
}

// Depop's catch-all brand. A catalog row named Other wins; otherwise the id Depop uses.
function depopOtherId(rows) {
  const other = rows.find(row => {
    const id = String(row.id || '').trim().toLowerCase();
    return id === 'other' || id === 'unbranded' || depopBrandLabel(row).toLowerCase() === 'other';
  });
  return other ? String(other.id) : 'other';
}

// Brand on the draft is Depop's brand id. "Columbia" is Columbia Sportswear
// when that is the only brand the word starts. Anything Depop does not list,
// including a blank brand, is Other.
function depopBrandId(brands, name) {
  const wanted = String(name || '').trim().toLowerCase();
  const rows = (Array.isArray(brands) ? brands : []).filter(row => row?.id && row.status !== 'inactive');
  if (wanted && wanted !== 'other') {
    const exact = rows.filter(row => [depopBrandLabel(row), row.id].some(value => String(value || '').trim().toLowerCase() === wanted));
    if (exact.length === 1) return String(exact[0].id);
    if (/\s+by\s+/.test(wanted)) {
      const withoutBy = wanted.replace(/\s+by\s+/g, ' ').trim();
      const byExact = rows.filter(row => [depopBrandLabel(row), row.id].some(value => String(value || '').trim().toLowerCase() === withoutBy));
      if (byExact.length === 1) return String(byExact[0].id);
    }
    const prefix = rows.filter(row => depopBrandLabel(row).toLowerCase().startsWith(`${wanted} `));
    if (prefix.length === 1) return String(prefix[0].id);
  }
  return depopOtherId(rows);
}

// The sell page asks Depop for sizes with the category's group and product type.
// Gender is only on men's and women's; kids' and everything else leave it off.
function depopShippingParams(category, region = 'US') {
  const params = new URLSearchParams(region === 'US' ? { ids: 'USPS' } : {});
  if (category?.group) params.set('group', category.group);
  const productType = category?.productType || category?.product_type;
  if (productType) params.set('product_type', productType);
  if (category?.department === 'menswear') params.set('gender', 'male');
  else if (category?.department === 'womenswear') params.set('gender', 'female');
  return params;
}

async function depopParcelQuote(listing, category, deadline, timeoutMs) {
  const region = depopRegion(listing);
  const params = depopShippingParams(category, region);
  const price = Number(depopPrice(listing));
  if (Number.isFinite(price) && price > 0) {
    params.set('item_cost', price.toFixed(2));
    params.set('item_currency', DEPOP_CURRENCIES[region]);
  }
  const providers = await depopAccountRead(`/presentation/api/v1/shipping/providers/depop/?${params}`, 'parcel sizes', deadline, timeoutMs);
  return depopParcelRows(providers).filter(row => region === 'US' || row.providerId);
}

// One parcel row as the sell page lists it: the id it posts, the title in the
// menu, the weight line under that title, and whether Depop suggested it.
function depopParcelRows(payload) {
  const providers = Array.isArray(payload) ? payload : payload?.objects || (payload ? [payload] : []);
  const listed = providers.some(row => row?.parcel_sizes || row?.parcelSizes)
    ? providers
    : [{ parcel_sizes: providers.filter(row => row?.title || row?.id) }];
  const rows = [];
  for (const provider of listed) {
    const sizes = provider?.parcel_sizes || provider?.parcelSizes || [];
    const suggestedId = String(provider?.estimated_parcel_size?.id || provider?.suggested_parcel_size || provider?.recommended_parcel_size || provider?.suggestedParcelSize || '');
    for (const size of sizes) {
      const title = String(size?.title || size?.name || '').trim();
      const id = String(size?.id ?? title).trim();
      if (!title || !id) continue;
      const subtitle = String(size?.subtitle || size?.sub_title || size?.description || size?.content || '').trim();
      const suggested = size?.suggested === true || size?.recommended === true || size?.is_suggested === true
        || (suggestedId !== '' && suggestedId === id);
      rows.push({ id, title, subtitle, suggested, cost: size?.cost,
        providerId: provider.id ?? provider.shipping_provider_id ?? size.providerId });
    }
  }
  return rows;
}

// The parcel the draft posts. A saved title or id wins; otherwise Depop's suggestion.
function depopParcelSize(sizes, listing) {
  const rows = depopParcelRows(sizes);
  const wanted = String(listing?.depop_specifics?.parcelSize || listing?.depop_specifics?.parcel_size || '').trim();
  if (!wanted) return rows.find(size => size.suggested) || null;
  const exact = rows.find(size => size.title === wanted) || rows.find(size => size.id === wanted);
  if (exact) return exact;
  const key = marketplaceNameKey(wanted);
  const matching = key ? rows.filter(size => marketplaceNameKey(size.title) === key) : [];
  return matching.length === 1 ? matching[0] : null;
}

// The ship-from line on the sell page: name, street, city, ST ZIP, country.
function depopShipFromLine(row) {
  if (!row || typeof row !== 'object') return '';
  const text = value => String(value ?? '').trim();
  const name = text(row.name || row.name_on_address || [row.first_name, row.last_name].filter(Boolean).join(' '));
  const street = text(row.address || row.line_1 || row.line1 || row.address1 || row.street);
  const city = text(row.city || row.town || row.locality);
  const state = text(row.state || row.province || row.state_code || row.region);
  const zip = text(row.postal_code || row.postalCode || row.zip_code || row.zip);
  const country = text(row.country_code || row.country || row.countryCode);
  const place = [city, [state, zip].filter(Boolean).join(' ')].filter(Boolean).join(', ');
  return [name, street, place, country].filter(Boolean).join(', ');
}

// The seller's country as Depop's listing site stores it: name, code, and
// the country's own coordinates. Empty when Depop does not name a country.
async function depopCountryLocation(request, deadline) {
  const account = await request('GET', '/presentation/api/v1/users/me/');
  const code = String(account?.country || '').toUpperCase();
  if (!/^[A-Z]{2}$/.test(code)) return {};
  const { data } = await marketplaceFetch('https://assets.depop.com/web/assets/listing/location/countries.json', {
    marketplace: 'depop', step: 'location', credentials: 'omit', deadline, retry: true,
  });
  const country = (Array.isArray(data) ? data : []).find(row => row?.countryCode === code);
  if (!country?.address || !country.country || !Number.isFinite(Number(country.geoLat)) || !Number.isFinite(Number(country.geoLng))) return {};
  return { address: country.address, country: country.country, country_code: country.countryCode,
    geo_lat: Number(country.geoLat), geo_lng: Number(country.geoLng) };
}

// Category, brand, country-level location, and Depop Shipping. Each lookup is
// skipped when Depop does not answer, so publish can still name what is missing.
async function depopListingFields(request, listing, deadline) {
  const fields = {};
  const category = depopCategoryFields(listing);
  if (category) Object.assign(fields, category);
  let attributes = null;
  try {
    attributes = await request('GET', '/presentation/api/v1/attributes/');
    const brand = depopBrandId(attributes?.brand, depopBrandText(listing));
    if (brand) fields.brand = brand;
  } catch { /* The publish check names a missing brand. */ }
  try {
    Object.assign(fields, await depopCountryLocation(request, deadline));
  } catch { /* The publish check names a missing location. */ }
  const catalogCategory = attributes ? depopCategory(listing, attributes) : null;
  if (catalogCategory) Object.assign(fields, depopMeasurementFields(listing, catalogCategory));
  try {
    Object.assign(fields, (await depopShippingFields(listing, catalogCategory || category, deadline)).fields);
  } catch { /* The publish check names missing shipping. */ }
  // Depop's listing site leaves sku off when it is blank, and so does Anteroom.
  const sku = String(listing?.depop_specifics?.sku ?? listing?.sku ?? '').trim();
  if (sku) fields.sku = sku;
  return fields;
}

/**
 * Whether a draft's only missing field is a shipping cost. Those are written from
 * this revision, so the count can be stale and asking again settles it; every
 * other answer (a category, a size) needs the seller, not another write.
 */
function depopOnlyShippingMissing(draft) {
  const fields = Array.isArray(draft?.missing_fields) ? draft.missing_fields.map(String) : null;
  if (!fields?.length) return false;
  const shipping = new Set(['national_shipping', 'national_shipping_cost', 'shipping', 'shipping_methods']);
  return fields.every(field => shipping.has(field));
}

/**
 * Depop's quoted cost for a parcel, as a dollar string the draft stores, or null
 * when the row names no price at all. Its providers answer with a bare number,
 * {amount}, or {price: {amount}}; a free label is the number 0.
 */
function depopQuotedCost(cost) {
  const value = cost == null || typeof cost !== 'object'
    ? cost
    : (cost.amount ?? cost.price?.amount ?? cost.price ?? cost.value);
  const scalar = value != null && typeof value === 'object' ? value.amount ?? value.value : value;
  if (typeof scalar !== 'number' && (typeof scalar !== 'string' || !scalar.trim())) return null;
  const amount = Number(scalar);
  if (!Number.isFinite(amount) || amount < 0) return null;
  // Two decimals, as Depop stores a money amount, so "1.9" is not a different price.
  return amount.toFixed(2);
}

// Depop Shipping for this item: the seller's ship-from address and the parcel the
// quote names, which is the package size a draft cannot be published without.
// Empty when Depop does not answer; publishing names what is missing.
async function depopShippingFields(listing, category, deadline) {
  const region = depopRegion(listing);
  if (region === 'CA') {
    const cost = listing.depop_specifics?.domesticShippingPrice;
    const amount = cost == null || cost === '' ? null : depopQuotedCost(cost);
    return amount === null
      ? { fields: {}, problem: { field: 'depop_specifics.domesticShippingPrice', needs: 'a domestic shipping price' } }
      : { fields: { national_shipping_cost: amount, shipping_methods: [] } };
  }
  const query = region === 'US' ? '?providers=USPS' : '';
  const from = depopAddress(listing, await depopAccountRead('/api/v1/addresses/' + query, 'ship-from addresses', deadline));
  const rows = await depopParcelQuote(listing, category, deadline);
  const parcel = depopParcelSize(rows, listing);
  if (!from || !parcel?.id) return { from, parcel, fields: {}, problem: depopShippingProblem(from, parcel, listing, rows) };
  /** @type {Record<string, any>} */
  const fields = {
    shipping_methods: [{ payer: 'buyer', parcel_size: String(parcel.id),
      shipping_provider_id: region === 'US' ? 'USPS' : String(parcel.providerId), ship_from_address_id: from.id }],
    ...depopLocation(listing, from),
  };
  const cost = depopQuotedCost(parcel.cost);
  if (cost !== null || region === 'US') fields.national_shipping_cost = cost ?? '0.00';
  return { from, parcel, fields };
}

// Why Anteroom could not give a draft shipping, said so the seller knows where to
// fix it: a ship-from address lives in the Depop account, a package size in the form.
function depopShippingProblem(from, parcel, listing, rows) {
  if (!from) {
    const region = depopRegion(listing);
    const zip = region === 'US' ? String(listing?.form?.ships_from_zip || '').replace(/\D/g, '').slice(0, 5) : '';
    if (zip) {
      return {
        address: true,
        message: `Depop has no saved ship-from address matching ZIP ${zip}. Add an address with ZIP ${zip} in Depop (Settings → Shipping), then List again.`,
      };
    }
    return { address: true, message: 'Depop has no ship-from address Anteroom can use. Add or choose a default '
      + 'shipping address in Depop (Settings → Shipping), then List again.' };
  }
  if (!parcel?.id) {
    const wanted = String(listing?.depop_specifics?.parcelSize || listing?.depop_specifics?.parcel_size || '').trim();
    if (rows && !rows.length) return { needs: 'a shipping quote. Depop returned no package sizes for this item' };
    const choices = rows?.map(row => row.title).join(', ');
    const suggested = rows?.find(row => row.suggested)?.title;
    if (choices) {
      const reason = wanted ? ` (it does not offer ${wanted})` : '';
      const hint = suggested ? `. Depop suggests ${suggested}` : '';
      return { needs: `a package size it offers for this item${reason}. Choose from ${choices}${hint}` };
    }
    return { needs: wanted ? `a package size it offers for this item (it does not offer ${wanted})` : 'a package size' };
  }
  return null;
}

// Depop's shipping answers all come from the Package size row of the form.
const DEPOP_SHIPPING_FIELDS = new Set(['national_shipping', 'national_shipping_cost', 'shipping', 'shipping_methods', 'parcel_size']);
const DEPOP_PARCEL_FIELD = 'depop_specifics.parcelSize';

// The fields Depop says a draft lacks, named as the form names them, so the
// seller is taken to a row that exists. Shipping is said once, with its cause.
function depopMissingEntries(missing, shippingProblem) {
  const entries = [];
  for (const field of missing) {
    const shipping = DEPOP_SHIPPING_FIELDS.has(field);
    const entry = shipping
      ? { field: shippingProblem?.field || DEPOP_PARCEL_FIELD, needs: shippingProblem?.needs || (field === 'parcel_size' ? 'a package size' : 'shipping') }
      : { field, needs: depopFieldNeeds(field) };
    if (!entries.some(other => other.field === entry.field)) entries.push(entry);
  }
  return entries;
}

// Depop's names for the fields a draft still lacks, in plain words.
const DEPOP_FIELD_NEEDS = { brand: 'a brand', brand_id: 'a brand', category: 'a category', category_id: 'a category',
  product_type: 'a category', group: 'a category', condition: 'a condition', colour: 'a colour', size: 'a size',
  variants: 'a size', variant_set: 'a size', location: 'a location',
  address: 'a shipping address', age: 'an age', style: 'a style', source: 'a source', gender: 'a gender', pictures: 'photos',
  photos: 'photos', price: 'a price', price_amount: 'a price', description: 'a description', quantity: 'a quantity' };

function depopFieldNeeds(field) {
  return DEPOP_FIELD_NEEDS[field] || String(field).replace(/[_-]+/g, ' ').trim() || 'more details';
}

const DEPOP_LOCATION_KEYS = ['address', 'country', 'country_code', 'geo_lat', 'geo_lng'];

// Depop has no title. The description is the only text buyers see.
const DEPOP_MAX_DESCRIPTION = 1000;
const DEPOP_MAX_HASHTAGS = 5;
const DEPOP_PHOTO_HOSTS = ['.s3.amazonaws.com', '.s3-accelerate.amazonaws.com'];
const DEPOP_WEBAPI = 'https://webapi.depop.com';
// Reads of a draft Depop is still posting when its publish status read is unavailable.
const DEPOP_UNAVAILABLE_STATUS_POLLS = 8;
const DEPOP_DUPLICATE_SKU_MESSAGE = 'Depop reports a duplicate SKU. Use a new SKU or clear it in the Depop draft.';

function depopBaseDescription(listing) {
  return String(marketplaceCopy(listing, 'depop', 'description') || '').trim();
}

// The description, then up to five of the listing's tags as hashtags,
// as many as fit Depop's limit. The title is not included.
function depopDescription(listing) {
  let text = depopBaseDescription(listing).slice(0, DEPOP_MAX_DESCRIPTION);
  const tags = listingTags(listing).map(tag => tag.replace(/[^A-Za-z0-9]+/g, '').toLowerCase()).filter(Boolean);
  const chosen = [...new Set(tags)].slice(0, DEPOP_MAX_HASHTAGS).map(tag => `#${tag}`);
  while (chosen.length && `${text}\n\n${chosen.join(' ')}`.length > DEPOP_MAX_DESCRIPTION) chosen.pop();
  if (chosen.length && !/#\w/.test(text)) text = `${text}\n\n${chosen.join(' ')}`;
  return text;
}

const depopName = entry => String(entry?.name_i18n?.['en-US'] ?? entry?.name_i18n?.en ?? entry?.name ?? entry?.title ?? entry?.id ?? '');

// Depop's taxonomy. The partner host api.depop.com/api/v3/attributes/ answers
// 403 "not authorized" without a partner token, so a direct list never starts.
// The listing site splits the same document across two reads: categories,
// brands and attributes, then the category size sets. Both refuse a request
// that does not carry the seller's session, and the form then has no choices.
async function depopAttributes(deadline, refresh = false) {
  return await marketplaceCatalog('depop:attributes', () => marketplaceCatalogRead('depop', 'category and size list', async () => {
    const authorization = await depopBearer();
    const read = async path => {
      const { data } = await marketplaceFetch(`${DEPOP_WEBAPI}${path}`, {
        marketplace: 'depop', step: 'catalog', credentials: 'omit',
        headers: { Accept: 'application/json', Authorization: authorization }, deadline, timeoutMs: 12000,
      });
      return data && typeof data === 'object' ? data : {};
    };
    const [attributes, sizes] = await Promise.all([
      read('/presentation/api/v1/attributes/'),
      read('/presentation/api/v1/attributes/categories/size-mapping/'),
    ]);
    const data = { ...attributes, category_size_mapping: sizes.category_size_mapping, size_sets: sizes.size_sets };
    if (!['department', 'group', 'size_sets', 'category_size_mapping', 'generic_attributes'].every(key => Array.isArray(data[key]))) {
      throw marketplaceError('Depop\'s category list changed.', { code: 'schema_drift' });
    }
    return data;
  }, { signedIn: true }), refresh);
}

async function depopBearer() {
  const cookie = await chrome.cookies.get({ url: 'https://www.depop.com/', name: 'access_token' });
  if (!cookie?.value) throw marketplaceError('Sign in to Depop in Chrome first. No tab will be opened automatically.', { code: 'signed_out' });
  return `Bearer ${decodeURIComponent(cookie.value)}`;
}

// One signed-in read for the seller's own shipping options.
async function depopAccountRead(path, what, deadline, timeoutMs) {
  if (timeoutMs) deadline = Math.min(deadline, Date.now() + timeoutMs);
  return await marketplaceCatalogRead('depop', what, async () => {
    const { data } = await marketplaceFetch(`${DEPOP_WEBAPI}${path}`, { marketplace: 'depop', step: 'catalog', credentials: 'omit',
      headers: { Accept: 'application/json', Authorization: await depopBearer() }, deadline, ...(timeoutMs ? { timeoutMs } : {}) });
    return data;
  }, { signedIn: true });
}

function depopProduct(attributes, department, productType, leaf) {
  if (!department || !productType || !attributes.department?.some(entry => entry.id === department)) return null;
  const group = (attributes.group || []).find(entry => (!Array.isArray(entry.department) || entry.department.includes(department))
    && (entry.product_types || []).some(type => type.id === productType));
  if (!group) return null;
  const type = group.product_types.find(entry => entry.id === productType);
  return { leaf: leaf || `${department}_${productType}`, department, group: group.id, productType, attributeIds: type.attribute_ids || [], measurementIds: type.measurements || [] };
}

// The leaf's department and product type: Depop's own id Anteroom stored,
// such as menswear_tshirts, checked against Depop's live list. Legacy
// marketplace categories are never read here.
function depopCategory(listing, attributes) {
  const match = /^(kidswear|menswear|womenswear|everything-else)_(.+)$/.exec(String(listing.direct_category_ids?.depop || ''));
  return match ? depopProduct(attributes, match[1], match[2], match[0]) : null;
}

// The regional size set for the product type and the listing's size inside it.
function depopSize(listing, category, attributes) {
  const mapping = attributes.category_size_mapping.find(entry => entry.department === category.department && entry.product_type === category.productType);
  const setId = mapping?.size_set_by_region?.[depopRegion(listing)] ?? mapping?.size_set_by_region?.US;
  if (setId == null) return { none: true };
  const set = attributes.size_sets.find(entry => String(entry.id) === String(setId));
  if (!set) return { problem: 'a size Depop offers for this category' };
  const sizes = set.sizes || [];
  if (Object.hasOwn(listing.depop_specifics || {}, 'size')) {
    const wanted = sizeKey(listing.depop_specifics.size);
    if (!wanted) return { problem: 'a size' };
    // Depop can offer both a plain number and an inch size in the same set.
    const exact = sizes.filter(size => sizeKey(depopName(size)) === wanted);
    const key = marketplaceNameKey(wanted);
    const matches = exact.length || !key ? exact : sizes.filter(size => marketplaceNameKey(depopName(size)) === key);
    return matches.length === 1 ? { set: Number(set.id), id: Number(matches[0].id) }
      : { problem: 'a size Depop offers for this category' };
  }
  if (Object.hasOwn(listing.depop_specifics || {}, 'nativeSizeId')) {
    const id = String(listing.depop_specifics.nativeSizeId);
    return sizes.some(size => String(size.id) === id) ? { set: Number(set.id), id: Number(id) }
      : { problem: 'a size Depop offers for this category' };
  }
  const coded = String(listing.form?.aspects?.[`${category.leaf}_size`] ?? '').trim();
  if (coded && sizes.some(size => String(size.id) === coded)) return { set: Number(set.id), id: Number(coded) };
  // Anteroom writes Depop's own label (a kids' age such as "16 years") on the
  // Depop form; the tag size is the fallback. Other is never chosen for a tag.
  const wanted = [listing.depop_specifics?.size, listing.size].map(value => String(value || '').trim())
    .filter(value => value && value.toLowerCase() !== 'other');
  if (!wanted.length) return { problem: 'a size' };
  const entries = sizes.map(size => ({ size, keys: sizeEntryKeys([depopName(size)]) }));
  for (const label of wanted) {
    const found = matchSize(label, entries);
    if (found.length) return { set: Number(set.id), id: Number(found[0].size.id) };
  }
  return { problem: 'a size Depop offers for this category' };
}

// This form's brand, including a cleared one. Otherwise the imported override, then General.
function depopBrandText(listing) {
  const specifics = listing?.depop_specifics;
  if (specifics && typeof specifics === 'object' && !Array.isArray(specifics) && Object.hasOwn(specifics, 'brand')) {
    return specifics.brand ?? '';
  }
  return listing?.form?.overrides?.brand || listing?.brand || '';
}

// Depop's brand id for this listing. An unknown or blank brand is Other.
function depopBrand(listing, attributes) {
  const brands = Array.isArray(attributes?.brand) ? attributes.brand : attributes?.brands;
  return depopBrandId(brands, depopBrandText(listing));
}

const DEPOP_FIT_ATTRIBUTE = { petite: 'petite', plus: 'plussize', 'big_&_tall': 'tall', tall: 'tall', maternity: 'maternity' };

// Material, occasion, body fit and the product type's own type attribute
// (jacket-type, dress-type, …) as Depop's attribute value ids, limited to the
// attributes this product type has and to each one's maximum.
// The sell page's rule for a category field, read across every live category on
// 2026-10-27: retired fields and retired or nameless choices are left out, and a
// field shows only when one of its choices is for the category's department.
// Field names and choices use plain English ("Body fit", "Holiday").
const depopPageName = entry => String(entry?.name_i18n?.en ?? entry?.name_i18n?.['en-US'] ?? entry?.name ?? '').trim();
function depopShownChoices(attribute, category) {
  if (!attribute || attribute.status === 'inactive') return [];
  const options = (attribute.attributes || []).filter(option => option.status !== 'inactive' && depopPageName(option));
  const forDepartment = options.some(option => !Array.isArray(option.department) || option.department.includes(category?.department));
  return forDepartment ? options : [];
}

function depopAttributeValues(listing, category, attributes) {
  const specifics = listing.depop_specifics || {};
  const asList = value => (Array.isArray(value) ? value : String(value || '').split(',')).map(item => String(item).trim()).filter(Boolean);
  const fit = DEPOP_FIT_ATTRIBUTE[listingSizeFit(listing)];
  const wanted = { material: asList(specifics.material), occasion: asList(specifics.occasion), 'body-fit': fit ? [fit] : [] };
  const values = {};
  const missing = [];
  for (const id of category.attributeIds) {
    const attribute = attributes.generic_attributes.find(entry => entry.id === id);
    const options = depopShownChoices(attribute, category);
    if (!options.length) continue;
    const labels = Object.hasOwn(specifics.attributes || {}, id) ? asList(specifics.attributes[id])
      : wanted[id] || (id.endsWith('-type') ? asList(specifics.type) : []);
    const ids = [...new Set(labels.map(label => options.find(option => [depopPageName(option), depopName(option), option.id]
      .some(name => marketplaceNameKey(name) === marketplaceNameKey(label)))?.id).filter(Boolean))];
    const chosen = ids.slice(0, Math.max(1, Number(attribute.max_selection) || 1));
    if (chosen.length) values[id] = chosen;
    else if (attribute.is_mandatory) missing.push({ field: id, needs: `a ${depopName(attribute).toLowerCase() || id}` });
  }
  return { values, missing };
}

// The catalog names measurements per product type. Depop stores flat widths in cm.
function depopMeasurementInputs(specifics) {
  const aliases = { pit_to_pit: 'pit-to-pit', sleeve: 'sleeve-length', leg_opening: 'leg-opening', hip: 'hips' };
  const inputs = {};
  const copied = specifics?.measurements?.values;
  for (const row of Array.isArray(copied) ? copied : []) {
    if (!row?.id || row.value == null) continue;
    const value = String(row.value).trim();
    inputs[aliases[row.id] || row.id] = /(?:cm|inches|inch|in\.?|["″])$/i.test(value)
      ? value : `${value} ${row.unit || specifics.measurements.unit || 'in'}`;
  }
  return { ...inputs, ...specifics?.measurementInputs };
}

function depopMeasurementFields(listing, category) {
  const inputs = depopMeasurementInputs(listing.depop_specifics);
  const values = {};
  let supplied = false;
  for (const id of category.measurementIds) {
    if (!Object.hasOwn(inputs, id)) continue;
    supplied = true;
    const text = String(inputs[id] ?? '').trim();
    if (!text) continue;
    const match = /^(?:(?:(\d+)[ -])?(\d+)\/(\d+)|(\d+(?:\.\d+)?|\.\d+))\s*(cm|inches|inch|in\.?|["″])?$/i.exec(text);
    const amount = match?.[4] ? Number(match[4]) : Number(match?.[1] || 0) + Number(match?.[2]) / Number(match?.[3]);
    const cm = amount * (match?.[5]?.toLowerCase() === 'cm' ? 1 : 2.54);
    if (!Number.isFinite(cm) || cm <= 0) throw marketplaceMissing('depop', [{
      field: `depop_specifics.measurementInputs.${id}`, needs: `a positive ${id} measurement in inches or cm`,
    }]);
    values[id] = Number(cm.toFixed(6));
  }
  return supplied ? { measurements: values } : {};
}

function depopMeasurementsDiffer(actual, expected) {
  return Object.keys(actual || {}).length !== Object.keys(expected).length
    || Object.entries(expected).some(([id, cm]) => actual?.[id] == null || !(Math.abs(Number(actual[id]) - cm) < 0.001));
}

// The seller's ship-from address row. Depop can store several at the same ZIP
// and does not mark one as the default, so the most recently updated match is used.
function depopAddress(listing, data) {
  const raw = Array.isArray(data) ? data : data?.addresses || data?.objects || data?.data || [];
  const region = depopRegion(listing);
  const rows = (Array.isArray(raw) ? raw : []).filter(entry => entry?.id != null &&
    (region === 'US' || String(entry.country_code ?? entry.country ?? '').toUpperCase() === region));
  const zip = region === 'US' ? String(listing.form?.ships_from_zip || '').replace(/\D/g, '').slice(0, 5) : '';
  const postal = entry => String(entry?.postal_code ?? entry?.postalCode ?? entry?.zip ?? '').replace(/\D/g, '').slice(0, 5);
  const newest = group => group.slice().sort((a, b) => String(b.lastModified || b.last_modified || '').localeCompare(String(a.lastModified || a.last_modified || '')))[0];
  const matches = zip ? rows.filter(entry => postal(entry) === zip) : [];
  if (zip && !matches.length) return null;
  const chosen = matches.length ? newest(matches)
    : rows.length === 1 ? rows[0]
    : rows.find(entry => entry?.is_default === true || entry?.default === true || entry?.primary === true);
  return chosen?.id != null ? chosen : null;
}

// Where the item is, from the ship-from address: its city and state, never the
// street, or the listing's own location. Coordinates only when Depop's row has
// them; otherwise save falls back to the country's.
function depopLocation(listing, row) {
  const text = value => String(value ?? '').trim();
  const city = text(row?.city ?? row?.town ?? row?.locality);
  const state = text(row?.state ?? row?.state_code ?? row?.stateCode ?? row?.region ?? row?.county);
  const address = city ? [city, state].filter(Boolean).join(', ') : text(listing?.depop_specifics?.location);
  const location = address ? { address } : {};
  const number = value => (value == null || value === '' ? NaN : Number(value));
  const lat = number(row?.geo_lat ?? row?.geoLat ?? row?.latitude ?? row?.lat);
  const lng = number(row?.geo_lng ?? row?.geoLng ?? row?.longitude ?? row?.lng);
  if (Number.isFinite(lat) && Number.isFinite(lng)) Object.assign(location, { geo_lat: lat, geo_lng: lng });
  return location;
}

// Every Depop id the draft needs, read before the draft is created.
// The draft stores product type, gender, variant_set plus variants, and a
// shipping method whose parcel field is parcel_size.
async function depopResolvedFields(payload) {
  const listing = payload.listing || {};
  const quantity = Number(listing.quantity ?? 1);
  const worldwide = listing.depop_specifics?.worldwideShipping;
  const internationalPrice = Number(worldwide?.price);
  const attributes = await depopAttributes(payload.deadline);
  const category = depopCategory(listing, attributes);
  const fields = depopFormFields(listing, attributes);
  payload.depop_size_problem = null;
  if (category) {
    // The listing site stores product type, kids, and gender. Department and
    // group are how the catalog is organised, not fields on the draft.
    const gender = category.department === 'kidswear'
      ? (/boy/i.test(String(listing.department || '')) ? 'male' : /girl/i.test(String(listing.department || '')) ? 'female' : 'unisex')
      : category.department === 'menswear' ? 'male' : category.department === 'womenswear' ? 'female' : '';
    Object.assign(fields, { product_type: category.productType, is_kids: category.department === 'kidswear',
      ...(gender ? { gender } : {}) });
    const size = depopSize(listing, category, attributes);
    if (!size.problem && !size.none) Object.assign(fields, { variant_set: size.set, variants: { [size.id]: quantity } });
    else if (size.none) Object.assign(fields, { variant_set: null, variants: {}, quantity });
    else payload.depop_size_problem = size.problem;
    const extra = depopAttributeValues(listing, category, attributes);
    fields.attributes = extra.values;
    Object.assign(fields, depopMeasurementFields(listing, category));
  }
  fields.brand = depopBrand(listing, attributes);
  // Depop's listing site leaves sku off when it is blank, and so does Anteroom.
  const sku = String(listing.depop_specifics?.sku ?? listing.sku ?? '').trim();
  if (sku) fields.sku = sku;
  fields.international_shipping_cost = worldwide?.enabled === true ? internationalPrice.toFixed(2) : null;
  const shipping = await depopShippingFields(listing, category, payload.deadline);
  Object.assign(fields, shipping.fields);
  payload.depop_shipping_problem = shipping.problem || null;
  return fields;
}

// A quantity Depop stored as a number or as { quantity: n }.
function depopVariantQuantity(quantity) {
  if (quantity && typeof quantity === 'object') return depopVariantQuantity(quantity.quantity ?? quantity.value ?? quantity.qty);
  const number = Number(quantity);
  return Number.isFinite(number) ? number : NaN;
}

// Variant ids a draft holds: Depop stores { "<size id>": quantity }.
function depopVariantIds(variants) {
  if (Array.isArray(variants)) return variants.map(entry => String(entry?.id ?? entry?.variant_id ?? entry?.size_id ?? entry)).sort();
  if (!variants || typeof variants !== 'object') return [];
  return Object.entries(variants).filter(([, quantity]) => depopVariantQuantity(quantity) > 0).map(([id]) => String(id)).sort();
}

function depopAttributeMap(attributes) {
  if (Array.isArray(attributes)) {
    const map = {};
    for (const row of attributes) {
      if (!row || typeof row !== 'object') continue;
      const id = row.id ?? row.name;
      if (id == null || id === '') continue;
      map[String(id)] = row.values ?? row.value ?? row.attributes ?? [];
    }
    return map;
  }
  return attributes && typeof attributes === 'object' ? attributes : {};
}

// Depop's editor document is not one shape. The presentation draft can wrap
// the fields, name them in camelCase, or leave size and photos on the product
// the partner API uses. Reading only the top-level snake_case keys makes a
// saved draft look empty after a successful write.
function depopDraftDocument(payload) {
  if (Array.isArray(payload) || !payload || typeof payload !== 'object') return {};
  const wrappers = [payload.draft, payload.data, payload.object, payload.listing, payload.product, payload.item];
  const nested = wrappers.find(value => value && typeof value === 'object' && !Array.isArray(value)
    && (value.product_type != null || value.productType != null || value.pictures || value.pictureIds
      || value.picture_ids || value.media || value.description));
  const bare = payload.product_type == null && payload.productType == null && !payload.pictures && !payload.pictureIds && !payload.picture_ids;
  const source = nested && bare ? { ...payload, ...nested } : { ...payload };
  const category = source.category && typeof source.category === 'object' ? source.category : null;
  if (category) {
    if (source.product_type == null && source.productType == null) source.productType = category.productType ?? category.product_type;
    if (source.variant_set_id == null && source.variantSetId == null && source.variant_set == null) {
      source.variantSetId = category.variantSetId ?? category.variant_set_id ?? category.sizeSetId ?? category.size_set_id;
    }
    if (source.variants == null) source.variants = category.variants;
    if (source.gender == null) source.gender = category.gender;
    if (source.is_kids == null && source.isKids == null) source.isKids = category.isKids ?? category.is_kids;
  }
  const media = source.media && typeof source.media === 'object' ? source.media : null;
  if (!Array.isArray(source.pictures) && !Array.isArray(source.pictureIds) && !Array.isArray(source.picture_ids)) {
    const rows = media?.pictures || media?.photos || media?.images || source.images;
    if (Array.isArray(rows)) source.pictures = rows;
  }
  if (source.variants == null && (source.size_id != null || source.sizeId != null)) {
    source.variants = { [String(source.size_id ?? source.sizeId)]: source.quantity ?? 1 };
  }
  if (source.variant_set_id == null && source.variantSetId == null && source.variant_set == null
      && (source.size_set_id != null || source.sizeSetId != null)) {
    source.variantSetId = source.size_set_id ?? source.sizeSetId;
  }
  if (source.brand == null) source.brand = source.brand_id ?? source.brandId ?? source.brand_name ?? source.brandName;
  if (source.price_amount == null && source.priceAmount == null && source.price && typeof source.price === 'object') {
    source.priceAmount = source.price.priceAmount ?? source.price.price_amount ?? source.price.amount ?? null;
  }
  if (source.shipping_methods == null && Array.isArray(source.shippingMethods)) source.shipping_methods = source.shippingMethods;
  if (source.national_shipping_cost == null && source.nationalShippingCost != null) source.national_shipping_cost = source.nationalShippingCost;
  if (!Object.hasOwn(source, 'international_shipping_cost') && Object.hasOwn(source, 'internationalShippingCost')) {
    source.international_shipping_cost = source.internationalShippingCost;
  }
  return source;
}

// Picture ids in upload order. New drafts stay within Depop's eight. A live
// listing passes no cap so photos already on it are kept. Strings, numbers, and { id } all count.
function depopPictureRows(draftOrRows) {
  if (Array.isArray(draftOrRows)) return draftOrRows;
  const draft = depopDraftDocument(draftOrRows);
  for (const key of ['pictures', 'picture_ids', 'pictureIds', 'photos']) {
    if (Array.isArray(draft[key])) return draft[key];
  }
  return [];
}

function depopPictureIds(draftOrRows, limit = 8) {
  const ids = [];
  const cap = Number(limit);
  const limited = Number.isFinite(cap) && cap > 0;
  for (const row of depopPictureRows(draftOrRows)) {
    const raw = row && typeof row === 'object' ? (row.id ?? row.picture_id ?? row.pictureId) : row;
    const id = Number(raw);
    if (Number.isInteger(id) && id > 0 && !ids.includes(id)) ids.push(id);
    if (limited && ids.length === cap) break;
  }
  return ids;
}

// A picture row Depop returned with only a URL still counts. Numeric ids are
// what a write sends; a read-back often wraps those ids in formats.
function depopPictureCount(draftOrRows) {
  const ids = depopPictureIds(draftOrRows, null);
  return ids.length || depopPictureRows(draftOrRows).length;
}

function depopPhotosKept(saved, sentIds) {
  const wanted = depopPictureIds(sentIds);
  const kept = depopPictureIds(saved, null);
  if (kept.length) return kept.length === wanted.length && [...kept].sort((a, b) => a - b).join() === [...wanted].sort((a, b) => a - b).join();
  return depopPictureRows(saved).length === wanted.length;
}

function depopFieldId(value) {
  if (value == null || value === '') return '';
  if (typeof value === 'object') {
    const id = value.id ?? value.brand_id ?? value.brandId ?? value.picture_id ?? value.pictureId
      ?? value.variant_set_id ?? value.variantSetId ?? value.value_id ?? value.valueId;
    return id == null || typeof id === 'object' ? '' : String(id);
  }
  return String(value);
}

function depopAttributeIds(values) {
  return (Array.isArray(values) ? values : values == null || values === '' ? [] : [values])
    .map(value => {
      if (value && typeof value === 'object') {
        const id = value.id ?? value.value_id ?? value.valueId;
        if (id != null && id !== '') return String(id);
        const name = value.name ?? value.label ?? value.value;
        return name == null ? '' : String(name);
      }
      return String(value);
    })
    .filter(value => value !== '')
    .sort();
}

function depopSameList(left, right) {
  const key = values => depopAttributeIds(values).map(marketplaceNameKey).sort().join();
  return key(left) === key(right);
}

// Depop's draft read uses the names the form shows (objects, camelCase, value
// lists). Comparison uses the ids a write sent.
function depopDraftView(draft) {
  const source = depopDraftDocument(draft);
  const product = source.product_type ?? source.productType ?? source.category?.product_type ?? source.category?.productType ?? '';
  const set = source.variant_set_id ?? source.variantSetId ?? source.variant_set ?? source.variantSet;
  const conditionRaw = source.condition ?? source.condition_id ?? source.conditionId;
  const conditionId = depopFieldId(conditionRaw);
  const conditionName = conditionRaw && typeof conditionRaw === 'object' ? (conditionRaw.name || conditionRaw.label || '') : conditionRaw;
  const brand = source.brand ?? source.brand_id ?? source.brandId;
  return {
    product_type: product && typeof product === 'object' ? depopFieldId(product) : String(product || ''),
    variant_set: set == null || set === '' ? '' : (typeof set === 'object' ? depopFieldId(set) : String(set)),
    variants: source.variants ?? source.sizes,
    attributes: source.attributes?.additional_attributes ?? source.attributes,
    age: source.age, source: source.source, style: source.style,
    colour: source.colour ?? source.color ?? source.colours ?? source.colors,
    condition: depopCondition(conditionId) || depopCondition(conditionName) || conditionId,
    brand,
    sku: source.sku ?? '',
    quantity: source.quantity,
    national_shipping_cost: source.national_shipping_cost ?? source.nationalShippingCost,
    international_shipping_cost: source.international_shipping_cost ?? source.internationalShippingCost,
    description: source.description,
    price: source.price_amount ?? source.priceAmount ?? source.price,
    price_currency: source.price_currency ?? source.priceCurrency ?? source.price?.currency,
    shipping_methods: source.shipping_methods,
    measurements: source.measurements ?? source.attributes?.measurements,
  };
}

function depopBrandToken(value) {
  if (value && typeof value === 'object') {
    const id = depopFieldId(value);
    if (id) return marketplaceNameKey(id);
    return marketplaceNameKey(value.name ?? value.title ?? value.label ?? '');
  }
  return marketplaceNameKey(value);
}

function depopRequestAttributes(attributes) {
  const map = depopAttributeMap(attributes);
  const out = {};
  for (const [id, values] of Object.entries(map)) {
    const ids = depopAttributeIds(values).filter(value => value !== 'undefined');
    if (id) out[id] = ids;
  }
  return out;
}

function depopRequestVariants(variants) {
  if (Array.isArray(variants)) {
    const out = {};
    for (const entry of variants) {
      const id = depopFieldId(entry);
      const quantity = depopVariantQuantity(entry?.quantity ?? entry?.value ?? entry);
      if (id && Number.isFinite(quantity)) out[id] = quantity;
    }
    return out;
  }
  if (!variants || typeof variants !== 'object') return variants;
  const out = {};
  for (const [id, quantity] of Object.entries(variants)) {
    const number = depopVariantQuantity(quantity);
    if (Number.isFinite(number)) out[id] = number;
  }
  return out;
}

function depopCleanShipping(methods) {
  if (!Array.isArray(methods)) return methods;
  return methods.map(method => {
    if (!method || typeof method !== 'object') return method;
    const next = {
      payer: method.payer,
      parcel_size: method.parcel_size != null ? String(method.parcel_size)
        : method.parcelSize != null ? String(method.parcelSize)
        : (method.parcel_size_id != null ? String(method.parcel_size_id) : undefined),
      shipping_provider_id: method.shipping_provider_id ?? method.shippingProviderId,
      ship_from_address_id: method.ship_from_address_id ?? method.shipFromAddressId,
    };
    return Object.fromEntries(Object.entries(next).filter(([, value]) => value != null));
  });
}

// The draft body Depop's own listing site sends (its web bundle's draft
// request builder): snake_case names only, pictures as uploaded ids, and sku,
// gender, price, quantity and shipping costs only when they have a value. An
// empty sku is never sent: from the first save that sent sku "" (#801), Depop
// answered 200 and kept nothing but the description and price.
// Response objects from a previous draft (brand records, videos, repop
// metadata) are not copied in.
function depopDraftWriteBody(listing, fields, pictures, existing) {
  const source = { ...depopFormFields(listing), ...fields };
  const body = {
    description: depopDescription(listing),
    price_amount: String(depopPrice(listing) ?? ''),
    price_currency: DEPOP_CURRENCIES[depopRegion(listing)],
    pictures: depopPictureIds(pictures),
  };
  for (const key of ['address', 'age', 'attributes', 'brand', 'colour', 'condition', 'country', 'country_code',
    'gender', 'geo_lat', 'geo_lng', 'international_shipping_cost', 'is_kids',
    'measurements', 'national_shipping_cost', 'product_type', 'quantity', 'shipping_methods', 'source', 'style', 'variants']) {
    if (Object.hasOwn(source, key) && source[key] != null) body[key] = source[key];
  }
  const sku = String(source.sku ?? '').trim();
  if (sku) body.sku = sku;
  if (body.brand && typeof body.brand === 'object') body.brand = depopFieldId(body.brand);
  if (body.condition && typeof body.condition === 'object') {
    body.condition = depopCondition(depopFieldId(body.condition)) || depopCondition(body.condition.name) || depopFieldId(body.condition);
  }
  if (body.attributes) body.attributes = depopRequestAttributes(body.attributes);
  if (body.variants) body.variants = depopRequestVariants(body.variants);
  if (Array.isArray(body.shipping_methods)) body.shipping_methods = depopCleanShipping(body.shipping_methods);
  for (const key of ['age', 'source', 'style', 'colour']) {
    if (Array.isArray(body[key])) body[key] = body[key].map(value => (value && typeof value === 'object' ? depopFieldId(value) : value)).filter(Boolean);
  }
  if (body.international_shipping_cost == null) delete body.international_shipping_cost;
  const prior = depopDraftDocument(existing);
  if (!Array.isArray(body.shipping_methods) && Array.isArray(prior.shipping_methods) && prior.shipping_methods.length) {
    body.shipping_methods = depopCleanShipping(prior.shipping_methods);
  }
  if (body.national_shipping_cost == null && prior.national_shipping_cost != null && typeof prior.national_shipping_cost !== 'object') {
    body.national_shipping_cost = String(prior.national_shipping_cost);
  }
  if (Object.hasOwn(source, 'variant_set') && source.variant_set != null) {
    body.variant_set = typeof source.variant_set === 'object' ? depopFieldId(source.variant_set) : source.variant_set;
    delete body.quantity;
  } else if (Object.hasOwn(source, 'variant_set')) {
    body.variants = {};
    if (source.quantity != null) body.quantity = source.quantity;
  }
  // An empty gender is not sent. A shipping cost is sent whenever it is a number:
  // free shipping is "0.00", which is a value Depop needs, not a blank.
  if (!body.gender) delete body.gender;
  if (body.national_shipping_cost == null || body.national_shipping_cost === '') delete body.national_shipping_cost;
  return body;
}

// The draft fields that differ from this revision: description and price, and
// when the resolved fields are known, the category, size and attributes sent.
function depopDraftMismatch(draft, listing, fields) {
  const view = depopDraftView(draft);
  const wrong = [];
  if (marketplaceText(view.description) !== marketplaceText(depopDescription(listing))) wrong.push('description');
  if (depopPrice(listing) != null && Number(view.price) !== Number(depopPrice(listing))) wrong.push('price');
  if (view.price_currency && view.price_currency !== DEPOP_CURRENCIES[depopRegion(listing)]) wrong.push('currency');
  if (!fields) return wrong;
  if (fields.product_type != null && String(view.product_type) !== String(fields.product_type)) wrong.push('category');
  if (fields.variant_set != null) {
    if (String(view.variant_set) !== String(fields.variant_set)
      || depopVariantIds(view.variants).join() !== depopVariantIds(fields.variants).join()) wrong.push('size');
  } else if (Object.hasOwn(fields, 'variant_set') && (view.variant_set !== '' || depopVariantIds(view.variants).length)) {
    wrong.push('size');
  }
  if (Object.hasOwn(fields, 'attributes')) {
    const sent = depopAttributeMap(fields.attributes);
    const kept = depopAttributeMap(view.attributes);
    for (const id of new Set([...Object.keys(sent), ...Object.keys(kept)])) {
      if (!depopSameList(kept[id], sent[id])) wrong.push(id.replace(/-/g, ' '));
    }
  }
  for (const key of ['age', 'source', 'style', 'colour']) {
    if (Object.hasOwn(fields, key) && !depopSameList(view[key], fields[key])) wrong.push(key);
  }
  if (fields.condition != null && depopCondition(fields.condition) !== view.condition
    && marketplaceNameKey(fields.condition) !== marketplaceNameKey(view.condition)) wrong.push('condition');
  if (fields.brand != null && depopBrandToken(view.brand) !== depopBrandToken(fields.brand)) wrong.push('brand');
  // Depop takes a SKU once. A draft that carries none is still this revision's draft.
  if (fields.sku && String(view.sku || '').trim() && String(view.sku) !== String(fields.sku)) wrong.push('SKU');
  if (depopRegion(listing) !== 'US' && fields.national_shipping_cost != null &&
      depopQuotedCost(view.national_shipping_cost) !== depopQuotedCost(fields.national_shipping_cost)) wrong.push('domestic shipping');
  if (Object.hasOwn(fields, 'international_shipping_cost')) {
    const actual = view.international_shipping_cost;
    if (fields.international_shipping_cost == null ? actual != null && actual !== ''
      : actual == null || actual === '' || Number(actual) !== Number(fields.international_shipping_cost)) wrong.push('worldwide shipping');
  }
  if (fields.variants && depopVariantIds(fields.variants).some(id => view.variants && typeof view.variants === 'object' && !Array.isArray(view.variants)
    && Object.hasOwn(view.variants, id) && depopVariantQuantity(view.variants[id]) !== depopVariantQuantity(fields.variants[id]))) wrong.push('quantity');
  if (fields.quantity != null && Number(view.quantity) !== fields.quantity) wrong.push('quantity');
  if (Array.isArray(fields.shipping_methods)) {
    // A draft that lost its package size can be saved but never published.
    const parcel = methods => depopCleanShipping(methods).map(method => String(method?.parcel_size || '')).sort().join();
    if (Array.isArray(view.shipping_methods) && parcel(fields.shipping_methods) !== parcel(view.shipping_methods)) wrong.push('shipping');
  }
  if (fields.measurements && depopMeasurementsDiffer(view.measurements, fields.measurements)) wrong.push('measurements');
  return wrong;
}

// Keys that hold a person's name, street address, phone, email, or exact
// position. Their values never reach a job error.
const DEPOP_PRIVATE_KEYS = /^(?:address\d?|address_?line_?\d|line_?\d|street\d?|city|town|province|state|county|postal_?code|post_?code|zip(?:_?code)?|phone(?:_?number)?|telephone|email|first_?name|last_?name|full_?name|recipient(?:_?name)?|name_on_address|geo_(?:position_)?(?:lat|lng)|latitude|longitude|lat|lng)$/i;

// A Depop body for a job error: signed URLs lose their query, and addresses,
// names, contact details, coordinates and tokens are hidden.
function depopSanitizedBody(value) {
  let json = '';
  try {
    json = typeof value === 'string' ? value : JSON.stringify(value, (key, item) => {
      if (key && DEPOP_PRIVATE_KEYS.test(key) && item != null && item !== '') return '[hidden]';
      if (typeof item === 'string' && item.includes('?')) {
        try {
          const url = new URL(item);
          if (url.search) return `${url.origin}${url.pathname}`;
        } catch { /* A field that is not a URL. */ }
      }
      return item;
    });
  } catch { json = ''; }
  return marketplaceScrub(json || '');
}

function depopDraftMatches(draft, listing, fields) {
  return depopDraftMismatch(draft, listing, fields).length === 0;
}

// Which fields the read-back actually contained. This stays at the front of
// the job error so a long body still names what came back.
function depopReadDigest(body) {
  const source = depopDraftDocument(body);
  const names = ['product_type', 'productType', 'variantSetId', 'variant_set', 'size_id', 'pictures', 'pictureIds',
    'colour', 'condition', 'brand', 'age', 'source', 'style', 'attributes', 'measurements', 'shipping_methods',
    'description', 'price_amount', 'priceAmount'];
  const present = names.filter(name => {
    const value = source[name];
    if (value == null || value === '') return false;
    if (Array.isArray(value)) return value.length > 0;
    if (typeof value === 'object') return Object.keys(value).length > 0;
    return true;
  });
  return `read-back keys: ${present.join(', ') || '(none)'}`;
}

// The live edit body Depop's own listing site sends for
// PUT /products/by-slug/<slug>/ (its web bundle's product request builder):
// picture_ids rather than picture objects, geo_position_lat/lng, the country
// code as country, attributes as an object, and no department, size_set_id,
// size_id or camelCase copies. Every field comes from the same
// resolution a draft save uses, so a category move carries the new category's
// size set. Only the photo ids are taken from the live product.
function depopLiveWriteBody(product, listing, fields) {
  const stored = Array.isArray(product?.picture_ids) ? product.picture_ids : product;
  /** @type {Record<string, any>} */
  const body = {
    age: fields.age,
    address: fields.address,
    attributes: depopRequestAttributes(fields.attributes || {}),
    brand: fields.brand,
    colour: fields.colour,
    condition: fields.condition,
    country: fields.country_code,
    description: depopDescription(listing),
    ...(fields.gender ? { gender: fields.gender } : {}),
    geo_position_lat: fields.geo_lat,
    geo_position_lng: fields.geo_lng,
    is_kids: fields.is_kids,
    ...(fields.measurements ? { measurements: fields.measurements } : {}),
    picture_ids: depopPictureIds(stored, null),
    price_amount: String(depopPrice(listing) ?? ''),
    price_currency: DEPOP_CURRENCIES[depopRegion(listing)],
    product_type: fields.product_type,
    shipping_methods: depopCleanShipping(fields.shipping_methods || []),
    ...(fields.sku ? { sku: fields.sku } : {}),
    source: fields.source,
    style: fields.style,
    variant_set: fields.variant_set ?? null,
    variants: depopRequestVariants(fields.variants || {}),
  };
  if (fields.national_shipping_cost != null && depopRegion(listing) !== 'US') body.national_shipping_cost = fields.national_shipping_cost;
  if (Object.hasOwn(fields, 'international_shipping_cost')) body.international_shipping_cost = fields.international_shipping_cost;
  if (typeof fields.quantity === 'number') body.quantity = fields.quantity;
  // Depop's product request carries boost as { status: 'active' | 'inactive' }.
  // Sent only once the seller has set it, so an edit never turns it off by itself.
  const boost = listing?.depop_specifics?.boost;
  if (typeof boost === 'boolean') body.boost = { status: boost ? 'active' : 'inactive' };
  return Object.fromEntries(Object.entries(body).filter(([, value]) => value !== undefined));
}

// Depop's brand id on the live product. Its own debug view reads brand_id.
function depopProductBrand(product) {
  const id = product?.brand_id ?? depopFieldId(product?.brand);
  return id == null || id === '' ? '' : String(id);
}

// The product type a live product reports, wherever Depop put it.
function depopProductType(product) {
  const value = product?.attributes?.product_type ?? product?.product_type ?? product?.productType;
  return value == null || typeof value === 'object' ? '' : String(value);
}

// Waits before each read after a live edit: one read at once, then a few
// spaced retries while Depop's reads catch up with the write.
const DEPOP_LIVE_READ_WAITS_MS = [0, 1000, 2000, 4000];

// What a live edit sets, in the terms a read reports.
function depopLiveWanted(listing, fields) {
  const price = depopPrice(listing);
  const set = fields.variant_set;
  return { price: price == null || price === '' || !Number.isFinite(Number(price)) ? null : Number(price),
    product_type: fields.product_type ? String(fields.product_type) : '',
    variant_set: set == null || set === '' ? '' : String(set),
    measurements: fields.measurements, sizes: depopVariantIds(fields.variants || {}) };
}

// What fresh reads of a live product say, taking each field from the first
// read that has it. A field no read names stays unknown: never a mismatch.
function depopLiveState(docs) {
  const state = { price: null, product_type: '', variant_set: '', sizes: null };
  for (const doc of docs) {
    const source = depopDraftDocument(doc);
    state.measurements ??= source.measurements ?? source.attributes?.measurements;
    if (state.price == null) state.price = depopProductPrice(source);
    if (!state.product_type) state.product_type = depopProductType(source) || depopDraftView(doc).product_type;
    if (!state.variant_set) {
      const set = source.variant_set_id ?? source.variantSetId ?? source.variant_set;
      if (set != null && set !== '') state.variant_set = String(typeof set === 'object' ? depopFieldId(set) : set);
    }
    if (state.sizes == null) {
      const variants = Array.isArray(source.variants_all) ? source.variants_all : source.variants;
      const ids = variants == null ? [] : depopVariantIds(variants);
      if (ids.length) state.sizes = ids;
    }
  }
  return state;
}

// The fields a fresh read shows with a different value than the edit sent.
function depopLiveMismatch(state, wanted) {
  const parts = [];
  if (wanted.price != null && state.price != null && state.price !== wanted.price) parts.push('price');
  if (wanted.product_type && state.product_type && state.product_type !== wanted.product_type) parts.push('category');
  const setWrong = wanted.variant_set && state.variant_set && state.variant_set !== wanted.variant_set;
  const sizeWrong = wanted.sizes.length && state.sizes?.length && state.sizes.join(',') !== wanted.sizes.join(',');
  if (setWrong || sizeWrong) parts.push('size');
  if (wanted.measurements && state.measurements != null && depopMeasurementsDiffer(state.measurements, wanted.measurements)) parts.push('measurements');
  return parts;
}

// Canonical field paths only — seller-facing field hints live in the web app (marketplaceErrors.ts).
const DEPOP_MISMATCH_FIELD_MAP = {
  price: 'price',
  category: 'direct_category_ids.depop',
  size: 'depop_specifics.size',
  description: 'depop_specifics.description',
  photos: 'photos',
  brand: 'depop_specifics.brand',
  condition: 'depop_specifics.condition',
  colour: 'depop_specifics.colour',
  color: 'depop_specifics.colour',
  shipping: 'depop_specifics.parcelSize',
  'package size': 'depop_specifics.parcelSize',
};

function depopMismatchFields(parts) {
  const seen = new Set();
  const out = [];
  for (const raw of parts || []) {
    const field = DEPOP_MISMATCH_FIELD_MAP[String(raw || '').trim().toLowerCase()];
    if (!field || seen.has(field)) continue;
    seen.add(field);
    out.push({ field, message: '' });
  }
  return out.length ? out : null;
}

function depopLiveDigest(state) {
  return `price=${state.price ?? '?'} product_type=${state.product_type || '?'} variant_set=${state.variant_set || '?'} sizes=${state.sizes?.join('/') || '?'}`;
}

const DEPOP_PICTURE_CHECK = '/presentation/api/v1/pictures/validate/';

// Depop's listing site uploads a photo, then asks this endpoint until every id
// is valid and processing is complete (ten tries, 200 ms apart), and only then
// puts the ids on the draft. The valid ids come back in upload order.
async function depopProcessedPhotos(request, uploaded) {
  const ids = depopPictureIds(uploaded, null);
  let valid = [];
  for (let attempt = 0; attempt < 10; attempt += 1) {
    const answer = await request('POST', DEPOP_PICTURE_CHECK, { picture_ids: ids });
    valid = (Array.isArray(answer?.valid_picture_ids) ? answer.valid_picture_ids : []).map(Number);
    if (valid.length === ids.length && answer?.status === 'complete') break;
    if (attempt < 9) await marketplaceSleep(200);
  }
  return ids.filter(id => valid.includes(id));
}

// The country name, code and coordinates a draft needs beside the city.
async function depopWithCountry(request, fields, deadline) {
  if (!DEPOP_LOCATION_KEYS.some(key => fields[key] == null)) return fields;
  let located = {};
  try { located = await depopCountryLocation(request, deadline); } catch { /* The publish check names a missing location. */ }
  const out = { ...fields };
  for (const key of DEPOP_LOCATION_KEYS) {
    if (out[key] == null && located[key] != null) out[key] = located[key];
  }
  return out;
}

// A live edit resolves the listing exactly as a draft save does, including
// the size from the new category's size set: a size outside it stops the edit
// before anything is sent. A brand Depop does not list keeps the product's
// own brand, so a move never retitles Vassarette as Other.
async function depopLiveFields(request, payload, product) {
  if (payload.depop_fields) return await depopWithCountry(request, payload.depop_fields, payload.deadline);
  const fields = await depopWithCountry(request, await depopResolvedFields(payload), payload.deadline);
  const attributes = await depopAttributes(payload.deadline);
  const other = depopOtherId(Array.isArray(attributes?.brand) ? attributes.brand : attributes?.brands || []);
  const listing = payload.listing || {};
  const wanted = String(depopBrandText(listing) || '').trim().toLowerCase();
  const stored = depopProductBrand(product);
  if (fields.brand === other && wanted && wanted !== 'other' && wanted !== 'unbranded' && stored) fields.brand = stored;
  return fields;
}

// One Depop step. Returns its result, or { error, safe_to_retry, ... } where
// safe_to_retry means this step wrote nothing.
async function depopPhotoBlob(photo) {
  return marketplacePhotoBlob(photo, { squareSize: 1280, quality: 0.95 });
}

/** @returns {Promise<Record<string, any>>} */
async function depopApiAction(action, payload) {
  let wrote = false;
  // Narrowed to the publish-evidence budget once Depop's status read answers 404.
  let readDeadline = payload.deadline;
  try {
    const request = async (method, path, body, extraHeaders) => {
      const allowedRead = method === 'GET' && (/^\/presentation\/api\/v1\/drafts\/[A-Za-z0-9_-]{1,80}\/$/.test(path)
        || path === '/presentation/api/v1/drafts/?limit=24&sort_by=createdAt'
        || /^\/api\/v2\/drafts\/[A-Za-z0-9_-]{1,80}\/$/.test(path)
        || /^\/presentation\/api\/v1\/drafts\/products\/[A-Za-z0-9_-]+\/status\/$/.test(path)
        || path === '/presentation/api/v1/attributes/'
        || path === '/presentation/api/v1/users/me/'
        || depopShopRead(path)
        || path === '/presentation/api/v1/addresses/'
        || path === '/presentation/api/v1/users/me/settings/shipping/'
        || /^\/presentation\/api\/v1\/shipping\/providers\/depop\/\?[A-Za-z0-9._~%=&+-]+$/.test(path));
      const draftPath = /^\/presentation\/api\/v1\/drafts\/[A-Za-z0-9_-]{1,80}\/$/.test(path);
      const draftWrite = (payload.action === 'save_draft' && (
        (action === 'create' && method === 'POST' && path === '/presentation/api/v1/drafts/')
        || (action === 'photo' && method === 'POST' && path === '/presentation/api/v1/pictures/')
        || (action === 'save' && method === 'POST' && path === DEPOP_PICTURE_CHECK)
        || (action === 'save' && method === 'PUT' && draftPath)))
        // Publishing writes the draft once more when its only missing answer is the
        // shipping cost this revision supplies, so Depop recounts before refusing.
        || (action === 'publish' && payload.confirm === true && method === 'PUT' && draftPath);
      const publishWrite = action === 'publish' && payload.action === 'publish' && payload.confirm === true
        && method === 'POST' && path === '/presentation/api/v1/drafts/products/';
      // Live edit: read and PUT the product by the slug the seller opened.
      // PUT on the numeric presentation id answers 404.
      // The edit page itself reads by-slug/<slug>/edit-listing/, the owner's document with the price.
      const updateRead = ['update', 'check_update'].includes(action) && method === 'GET' && /^\/presentation\/api\/v1\/products\/(?:by-slug\/[a-z0-9][a-z0-9-]{0,200}\/(?:edit-listing\/)?|[0-9]+\/)$/i.test(path);
      const updateWrite = action === 'update' && payload.confirm === true && method === 'PUT'
        && /^\/presentation\/api\/v1\/products\/by-slug\/[a-z0-9][a-z0-9-]{0,200}\/$/i.test(path);
      if (!allowedRead && !draftWrite && !publishWrite && !updateRead && !updateWrite) throw marketplaceError('Unsupported Depop action.');
      const headers = { Accept: 'application/json', Authorization: await depopBearer(), ...extraHeaders };
      if (method !== 'GET') {
        headers['Content-Type'] = 'application/json';
        if (publishWrite) headers['Depop-Session-Id'] = '';
      }
      // A signed photo slot only reserves an upload address, so it may be asked for again.
      // Asking whether photos finished processing writes nothing either.
      const retry = method === 'GET' || action === 'photo' || path === DEPOP_PICTURE_CHECK;
      try {
        const { data } = await marketplaceFetch(`https://webapi.depop.com${path}`, { marketplace: 'depop', step: action, method, headers,
          credentials: 'omit', deadline: readDeadline, retry, ...(body === undefined ? {} : { body: JSON.stringify(body) }) });
        if (method !== 'GET' && !retry) wrote = true;
        return data;
      } catch (error) {
        if (method !== 'GET' && !retry && error.rejected !== true) wrote = true;
        if (draftPath && error?.status === 404) error.draft_gone = true;
        const detail = error?.response_data !== undefined ? depopSanitizedBody(error.response_data) : String(error?.response_body || '');
        // The field names a refused write carried, never their values, so the
        // next refusal can be compared with what Depop's own site sends.
        const sent = method !== 'GET' && body && typeof body === 'object' && error?.status >= 400 && error.status < 500
          ? `sent: ${Object.keys(body).sort().join(', ')}` : '';
        const extra = [detail && !String(error.marketplace_message || '').includes(detail) ? detail : '', sent].filter(Boolean);
        if (extra.length) error.marketplace_message = [error.marketplace_message, ...extra].filter(Boolean).join(' | ');
        // Logged even without a body: a bodiless 404 must still name the request that answered it.
        marketplaceLog('depop', action, { method, status: error.status || null, error_code: error.code || null,
          path: depopPathTemplate(path), body: detail, sent });
        throw error;
      }
    };
    const keptError = (parts, body, reply) => {
      const error = new Error(`Depop did not keep this listing's ${parts.join(', ')}.`);
      const answered = reply && typeof reply === 'object' && Object.keys(reply).length ? `write reply: ${depopSanitizedBody(reply)}` : '';
      const detail = [depopReadDigest(body), answered, depopSanitizedBody(body)].filter(Boolean).join(' ');
      if (detail) error.marketplace_message = detail;
      const fields = depopMismatchFields(parts);
      if (fields) error.fields = fields;
      marketplaceLog('depop', 'read-back', { body: detail || null });
      return error;
    };
    const readDraft = async (fields, first) => {
      const primary = first || await request('GET', path);
      const wanted = fields || payload.depop_fields;
      if (!wanted) return primary;
      // The summary document does not carry the package size, so a want that has one
      // counts as unresolved here until a read reports it.
      const score = draft => depopDraftMismatch(draft, payload.listing, wanted).length
        + (Array.isArray(wanted.shipping_methods) && !Array.isArray(depopDraftView(draft).shipping_methods) ? 1 : 0)
        + (payload.expected_photo_count != null && depopPictureCount(draft) !== payload.expected_photo_count ? 1 : 0);
      if (!score(primary)) return primary;
      // The presentation document can be a summary. The editor document is on v2.
      try {
        const fuller = await request('GET', `/api/v2/drafts/${id}/`);
        if (Array.isArray(wanted.shipping_methods) && Array.isArray(depopDraftView(fuller).shipping_methods)) return fuller;
        if (score(fuller) < score(primary)) return fuller;
      } catch { /* Keep the presentation document and show it on the error. */ }
      return primary;
    };
    const id = String(payload.draft_url || '').match(/\/sellinghub\/drafts\/edit\/([A-Za-z0-9_-]{1,80})\/?$/)?.[1];
    const path = `/presentation/api/v1/drafts/${id}/`;
    const description = depopDescription(payload.listing);
    const summary = draft => {
      const view = depopDraftView(draft);
      const pictureIds = depopPictureIds(draft, null);
      return { id: String(draft.id), description: draft.description, price: view.price, price_currency: view.price_currency,
        product_type: view.product_type, variant_set_id: view.variant_set, variants: view.variants,
        brand: view.brand, condition: view.condition, colour: view.colour, age: view.age, source: view.source, style: view.style,
        measurements: view.measurements, attributes: view.attributes, sku: view.sku, quantity: view.quantity,
        // The package size a draft cannot be published without, as the read saw it.
        shipping_methods: view.shipping_methods,
        national_shipping_cost: view.national_shipping_cost,
        international_shipping_cost: view.international_shipping_cost,
        picture_ids: pictureIds, photo_count: pictureIds.length || depopPictureRows(draft).length,
        missing_fields: draft.missing_fields || draft.missingFields || [] };
    };
    if (action === 'session') {
      await request('GET', '/presentation/api/v1/drafts/?limit=24&sort_by=createdAt');
      return { authenticated: true };
    }
    if (action === 'find' || action === 'reuse') {
      const drafts = await request('GET', '/presentation/api/v1/drafts/?limit=24&sort_by=createdAt');
      const rows = Array.isArray(drafts?.objects) ? drafts.objects : [];
      const found = rows.filter(draft => depopDraftMatches(draft, payload.listing) && /^[A-Za-z0-9_-]{1,80}$/.test(String(draft.id)));
      const draftLink = draft => ({ ...summary(draft), draft_url: `https://www.depop.com/sellinghub/drafts/edit/${draft.id}/` });
      if (action === 'reuse') {
        if (found.length <= 1) return found[0] ? draftLink(found[0]) : { draft_url: '' };
        // Several drafts share this description and price. The stored draft wins.
        // Otherwise the same id is chosen on every retry, never whichever was edited last.
        const stored = found.find(draft => String(draft.id) === id);
        const chosen = stored || [...found].sort((a, b) => String(a.id).localeCompare(String(b.id)))[0];
        if (!stored) marketplaceLog('depop', 'reuse', { matches: found.length, draft: chosen.id });
        return draftLink(chosen);
      }
      if (found.length !== 1) throw new Error('Depop could not identify this draft uniquely. Review drafts in Chrome.');
      return draftLink(found[0]);
    }
    if (action === 'create') {
      const draft = await request('POST', '/presentation/api/v1/drafts/', payload.depop_fields
        ? depopDraftWriteBody(payload.listing, payload.depop_fields, [])
        : { description, price_amount: String(depopPrice(payload.listing) ?? ''), price_currency: DEPOP_CURRENCIES[depopRegion(payload.listing)], pictures: [], quantity: 1 });
      if (!/^[A-Za-z0-9_-]{1,80}$/.test(String(draft.id))) throw marketplaceError('Depop did not confirm its new draft ID. Check drafts before trying again.', { code: 'schema_drift', rejected: false });
      return { draft_url: `https://www.depop.com/sellinghub/drafts/edit/${draft.id}/` };
    }
    if (action === 'shop_matches') {
      const options = payload.head_only === true ? { maxPages: 1, allowHeadOnly: true } : {};
      return { matches: await depopShopMatches(request, payload, options) };
    }
    if (!id && !['publish_status', 'update', 'check_update'].includes(action)) throw marketplaceError('A saved Depop draft link is required.');
    if (action === 'read') {
      const draft = await readDraft();
      const detail = [depopReadDigest(draft), depopSanitizedBody(draft)].filter(Boolean).join(' ');
      marketplaceLog('depop', 'read-back', { body: detail || null });
      return { ...summary(draft), read_back: detail };
    }
    if (action === 'photo') {
      const signed = await request('POST', '/presentation/api/v1/pictures/', {
        type: 'product', extension: 'jpg', dimensions: { width: 1280, height: 1280 },
      });
      let destination = null;
      try { destination = new URL(signed.url); } catch {}
      if (destination?.protocol !== 'https:' || !DEPOP_PHOTO_HOSTS.some(suffix => destination.hostname.endsWith(suffix)) || !/^\d+$/.test(String(signed.id))) {
        throw marketplaceError('Depop did not return a photo upload address Anteroom recognises.', { code: 'schema_drift' });
      }
      const file = await depopPhotoBlob(payload.photo);
      // A presigned PUT replaces the same object, so it is safe to repeat.
      await marketplaceFetch(destination.href, { marketplace: 'depop', step: 'photo-upload', method: 'PUT', credentials: 'omit',
        headers: { 'Content-Type': 'image/jpeg' }, body: file, deadline: payload.deadline, retry: true, expect: 'none' })
        .catch(error => { throw marketplaceStorageRefusal('depop', error); });
      return { id: signed.id };
    }
    if (action === 'save') {
      const existing = await request('GET', path);
      let fields = payload.depop_fields;
      // A direct save has no resolved fields yet: fill what Depop needs, package size
      // included, since a draft without one can be saved but never published.
      if (!fields) fields = await depopListingFields(request, payload.listing, payload.deadline);
      else fields = await depopWithCountry(request, fields, payload.deadline);
      // The run's verification compares against these too, so a save whose reply is
      // lost is checked against what this revision resolved, not against nothing.
      if (!payload.depop_fields) payload.depop_fields = fields;
      let pictures = existing;
      if (payload.uploaded_photo_ids?.length) {
        pictures = await depopProcessedPhotos(request, payload.uploaded_photo_ids);
        if (pictures.length !== depopPictureIds(payload.uploaded_photo_ids, null).length) {
          throw marketplaceError(`Depop has not finished processing ${depopPictureIds(payload.uploaded_photo_ids, null).length - pictures.length} of the photos. Try again in a minute.`,
            { code: 'rejected', marketplace_message: `valid picture ids: ${pictures.join(', ') || '(none)'}` });
        }
      }
      const draft = depopDraftWriteBody(payload.listing, fields, pictures, existing);
      if (draft.national_shipping_cost == null && existing?.national_shipping_cost
        && typeof existing.national_shipping_cost !== 'object') {
        draft.national_shipping_cost = String(existing.national_shipping_cost);
      }
      let reply;
      let withoutSku = false;
      try {
        reply = await request('PUT', path, draft);
      } catch (error) {
        // Depop's SKU is the seller's own inventory id and has to be unique across
        // their listings. A duplicate blocks the draft, not the item, so a new draft
        // is written again without it and the seller is told.
        if (!draft.sku || !depopSkuTaken(`${error?.message || ''} ${error?.marketplace_message || ''}`)) throw error;
        const stored = String(depopDraftView(existing).sku || '').trim();
        if (stored) {
          // A save never clears a SKU once Depop holds it, so the draft has to be fixed on Depop.
          throw marketplaceError(`Depop already has a listing with the SKU ${draft.sku}. Clear this draft's SKU `
            + 'on Depop or give it a new SKU.', {
            marketplace_message: error.marketplace_message,
            fields: [{ field: 'depop_specifics.sku', message: 'Choose a different SKU for Depop.' }],
          });
        }
        delete draft.sku;
        delete fields.sku;
        withoutSku = true;
        reply = await request('PUT', path, draft);
      }
      let saved = await readDraft(fields);
      for (let attempt = 0; attempt < 2 && !depopPhotosKept(saved, draft.pictures); attempt += 1) {
        await marketplaceSleep(300);
        saved = await readDraft(fields);
      }
      const wrong = depopDraftMismatch(saved, payload.listing, fields);
      const photosKept = depopPhotosKept(saved, draft.pictures);
      if (wrong.length || !photosKept) {
        const parts = [...wrong, ...(!photosKept ? ['photos'] : [])];
        throw keptError(parts, saved, reply);
      }
      return { ...summary(saved), ...(withoutSku ? { warning: `Depop already has the SKU ${payload.listing?.sku}, `
        + 'so this draft was saved without it. Depop only takes a SKU once.' } : {}) };
    }
    if (action === 'prepare_publish' || action === 'publish') {
      if (payload.action !== 'publish' || payload.confirm !== true) throw marketplaceError('Confirm listing on Depop.');
      if (payload.depop_size_problem) {
        throw marketplaceMissing('depop', [{ field: 'depop_specifics.size', needs: payload.depop_size_problem }]);
      }
      let draft = await request('GET', path);
      // Depop's missing list is what it computed at the last write, so a draft saved
      // before its shipping was complete keeps saying so after the fix. A shipping
      // cost is ours to supply: write it again and let Depop recount before refusing.
      if (depopOnlyShippingMissing(draft) && payload.depop_fields?.national_shipping_cost != null) {
        // The draft's own pictures, so the recount does not cost the item its photos.
        await request('PUT', path, depopDraftWriteBody(payload.listing, payload.depop_fields, draft, draft));
        draft = await request('GET', path);
      }
      const missing = [...(Array.isArray(draft.missing_fields) ? draft.missing_fields : []).map(String),
        ...(!draft.pictures?.length ? ['photos'] : []), ...(!(Number(draft.price_amount) > 0) ? ['price'] : [])];
      if (payload.depop_shipping_problem && !missing.some(field => DEPOP_SHIPPING_FIELDS.has(field))) missing.push('shipping');
      if (missing.length || !Array.isArray(draft.missing_fields)) {
        const named = Array.isArray(draft.missing_fields) ? draft.missing_fields.map(String).join(', ') : '';
        const problem = payload.depop_shipping_problem;
        // A missing ship-from address is fixed in the Depop account, not in any row here.
        if (problem?.address && missing.some(field => DEPOP_SHIPPING_FIELDS.has(field))) {
          throw marketplaceError(problem.message, { code: 'rejected', marketplace_message: named ? `missing_fields: ${named}` : '' });
        }
        throw marketplaceMissing('depop', depopMissingEntries([...new Set(missing.length ? missing : ['details'])], problem),
          named ? `missing_fields: ${named}` : '');
      }
      // The editor document is the one the draft page reads, and the one that shows
      // whether the package size is still there. Only a summary that does not report
      // it is read again.
      const reported = Array.isArray(depopDraftView(draft).shipping_methods);
      const needsMeasurements = payload.depop_fields?.measurements && !depopDraftView(draft).measurements;
      const wrong = depopDraftMismatch(needsMeasurements || (Array.isArray(payload.depop_fields?.shipping_methods) && !reported)
        ? await readDraft(null, draft) : draft, payload.listing, payload.depop_fields);
      if (wrong.length) throw marketplaceError(`Depop's draft has a different ${wrong.join(', ')} than this revision. List again.`,
        { code: 'rejected', marketplace_message: `fields: ${wrong.join(', ')}`, fields: depopMismatchFields(wrong) });
      if (action === 'prepare_publish') return { ok: true };
      const job = await request('POST', '/presentation/api/v1/drafts/products/', { draft_ids: [id] });
      if (!/^[A-Za-z0-9_-]+$/.test(String(job.id))) throw marketplaceError('Depop did not confirm the publish result. Check its result before trying again.', { code: 'schema_drift', rejected: false });
      return { publish_job_id: String(job.id) };
    }
    if (action === 'update' || action === 'check_update') {
      if (action === 'update' && payload.confirm !== true) throw marketplaceError('Confirm updating the live Depop listing.');
      const slug = String(payload.listing_id || '').trim().toLowerCase();
      if (!/^[a-z0-9][a-z0-9-]{0,200}$/.test(slug)) throw marketplaceError('A Depop listing link is required before updating.');
      const product = await request('GET', `/presentation/api/v1/products/by-slug/${slug}/`);
      const productId = String(product?.id || '');
      if (!/^[0-9]+$/.test(productId)) throw marketplaceError('Depop did not confirm this listing. Check it on Depop before trying again.', { code: 'schema_drift', rejected: false });
      const fields = await depopLiveFields(request, payload, product);
      const body = depopLiveWriteBody(product, payload.listing, fields);
      if (!body.picture_ids.length) {
        throw marketplaceError('Depop did not return this listing\'s photo ids, so nothing was changed. Check the listing on Depop.',
          { code: 'schema_drift', marketplace_message: depopReadDigest(product) });
      }
      const updated = action === 'update' ? await request('PUT', `/presentation/api/v1/products/by-slug/${slug}/`, body) : product;
      // The PUT answer can be the product as it was before the edit, without a
      // price, so it never decides the outcome. Fresh reads do, with a short
      // wait for Depop's read-after-write lag.
      const returned = String(updated?.slug || updated?.product_slug || '').trim().toLowerCase();
      const next = /^[a-z0-9][a-z0-9-]{0,200}$/.test(returned) ? returned : slug;
      const wanted = depopLiveWanted(payload.listing, fields);
      let state = {};
      let wrong = [];
      let read = null;
      for (const wait of DEPOP_LIVE_READ_WAITS_MS) {
        if (wait) {
          if (payload.deadline && Date.now() + wait > payload.deadline - 2000) break;
          await marketplaceSleep(wait);
        }
        const docs = [];
        for (const candidate of new Set([next, slug])) {
          for (const suffix of ['edit-listing/', '']) {
            try { docs.push(await request('GET', `/presentation/api/v1/products/by-slug/${candidate}/${suffix}`)); } catch { /* Try the other read. */ }
          }
          if (docs.length) break;
        }
        if (!docs.length) continue;
        read = docs[0];
        state = depopLiveState(docs);
        wrong = depopLiveMismatch(state, wanted);
        if (!wrong.length) break;
      }
      if (!read) {
        throw marketplaceError('Depop saved the edit but the listing could not be read back. Check the live listing.', { code: 'schema_drift', rejected: false });
      }
      if (wrong.length) {
        throw marketplaceError(`Depop did not keep this listing's ${wrong.join(', ')}. Check the live listing.`, { code: 'schema_drift', rejected: false,
          marketplace_message: `read back: ${depopLiveDigest(state)} | wanted: ${depopLiveDigest(wanted)} | ${depopSanitizedBody(read)}`,
          fields: depopMismatchFields(wrong) });
      }
      const unconfirmed = ['price', 'product_type', 'measurements'].filter(key => wanted[key] != null && wanted[key] !== '' && (state[key] == null || state[key] === ''));
      if (action === 'check_update' && unconfirmed.length) throw marketplaceError('Depop has not confirmed every changed field.');
      return { ok: true, state: 'published', listing_url: `https://www.depop.com/products/${next}/`, previous_slug: slug, price: state.price ?? null,
        ...(unconfirmed.length ? { warning: `Depop's read did not show the ${unconfirmed.map(key => key === 'product_type' ? 'category' : key).join(' or ')}. Check the live listing.` } : {}) };
    }
    if (action === 'publish_status') {
      if (!/^[A-Za-z0-9_-]+$/.test(String(payload.publish_job_id))) throw marketplaceError('A Depop publish receipt is required.');
      let status;
      try {
        status = await request('GET', `/presentation/api/v1/drafts/products/${payload.publish_job_id}/status/`);
      } catch (error) {
        // A 404 leaves the accepted publish unresolved. Read the draft and shop for evidence.
        if (error?.status !== 404) throw error;
        if (Number.isFinite(payload.evidence_until)) readDeadline = Math.min(payload.deadline, payload.evidence_until);
        return await depopPublishEvidence(request, payload, id ? path : '', () => Date.now() >= readDeadline);
      }
      // This request submitted one draft. A terminal answer accounts for exactly that draft.
      const counts = status?.count_by_status && typeof status.count_by_status === 'object' ? status.count_by_status : {};
      const reported = Object.entries(counts).filter(([, value]) => value !== 0 && value !== '0');
      const [outcome, total] = reported[0] ?? [];
      const settled = reported.length === 1 && (total === 1 || total === '1');
      const complete = settled && outcome === 'COMPLETE';
      const failed = settled && ['FAILED', 'ERROR', 'CANCELLED'].includes(outcome);
      // Depop's own words, so a job it refused is never a silent one.
      let reason = depopValidationReason(status);
      if (failed && !reason && id) {
        try {
          reason = depopValidationReason(await request('GET', path));
        } catch { /* Keep the confirmed publish refusal when the draft cannot be read. */ }
      }
      // Depop's counts are the only record of what its publish queue did. Keep them in the worker console.
      if (!complete) marketplaceLog('depop', 'publish-status', { counts: JSON.stringify(counts), ...(reason ? { said: reason } : {}) });
      // The status counts say the draft posted. The public link is a separate field, or the seller's selling list.
      // Publish status is only a count. The public link is on the product, or on the one shop row that is this listing.
      let listing_url = complete ? depopStatusUrl(status, id) : '';
      if (complete && !listing_url && id) {
        try {
          const draft = await request('GET', `/presentation/api/v1/drafts/${id}/`);
          listing_url = depopListingUrl(draft?.slug || draft?.product_slug || draft?.product?.slug || draft?.url);
        } catch { /* A posted draft is gone. The shop row is the remaining place to read the link. */ }
      }
      if (complete && !listing_url) listing_url = await depopShopUrl(request, payload);
      return { complete, failed, counts, ...(reason ? { reason } : {}), ...(listing_url ? { listing_url } : {}) };
    }
    throw marketplaceError('Unsupported Depop action.');
  } catch (error) {
    const extra = error?.draft_gone === true ? { draft_gone: true } : error?.status === 404 ? { draft_gone: false } : {};
    return marketplaceFailure(error, !wrote, extra);
  }
}

// Depop's own path words, with every id, slug and query left out of logs.
const DEPOP_PATH_WORDS = new Set(['presentation', 'api', 'v1', 'v2', 'drafts', 'products', 'status', 'by-slug',
  'edit-listing', 'shops', 'shop', 'by-status', 'selling', 'users', 'me', 'pictures', 'attributes', 'addresses',
  'settings', 'shipping', 'providers', 'depop', 'validate']);
function depopPathTemplate(path) {
  return String(path || '').split('?')[0].split('/')
    .map(part => (!part || DEPOP_PATH_WORDS.has(part) ? part : '{id}')).join('/');
}

// The publish status read is unavailable. Posting consumes the draft, so a draft
// that still reads is still queued (or was never posted), and a draft that is
// gone is posted only when its one matching product is in the seller's shop.
// Nothing here is a refusal: the publish was accepted, so the answer is either
// the listing or unconfirmed.
async function depopPublishEvidence(request, payload, draftPath, spent = () => false) {
  const unavailable = { complete: false, failed: false, counts: {}, status_unavailable: true };
  if (!draftPath) return unavailable;
  try {
    const draft = await request('GET', draftPath);
    const reason = depopValidationReason(draft);
    // The draft can explain the issue. Only the job status can confirm a refusal.
    return { ...unavailable, draft_present: true, ...(depopSkuTaken(reason) ? { reason } : {}) };
  } catch (error) {
    // Out of time for evidence: still unconfirmed, never a refusal.
    if (spent()) return unavailable;
    if (error?.status !== 404) throw error;
  }
  // Only a product that was not in the shop before this publish can be the one it made:
  // the seller may already have an identical listing live. Without that earlier
  // reading, nothing in the shop is evidence.
  const rawBefore = Array.isArray(payload.shop_before?.seen) && payload.shop_before.seller_id ? payload.shop_before : null;
  const beforeCapturedAt = Number(rawBefore?.captured_at);
  const beforeExpired = rawBefore && Number.isFinite(beforeCapturedAt) && beforeCapturedAt > 0
    && Date.now() - beforeCapturedAt > DEPOP_SHOP_BEFORE_TTL_MS;
  const before = beforeExpired ? null : rawBefore;
  const after = before
    ? await depopShopMatches(request, payload, before.head_only === true ? { maxPages: 1, allowHeadOnly: true } : {})
    : null;
  // Only the account that published: Chrome may be signed in to another Depop shop by now.
  // New means absent from the whole shop before posting, not only from its matches: a
  // listing repriced or reworded since then is not this publish's product.
  const existed = new Set((before?.seen || []).map(entry => depopListingUrl(entry) || entry));
  const beforeMaxId = Number(before?.max_id);
  const requireNewerId = before?.head_only === true;
  const made = after && after.seller_id === before.seller_id
    ? after.urls.filter(url => {
      if (existed.has(url)) return false;
      if (!requireNewerId) return true;
      const productId = Number(after.ids?.[url]);
      return Number.isSafeInteger(beforeMaxId) && beforeMaxId > 0
        && Number.isSafeInteger(productId) && productId > beforeMaxId;
    })
    : [];
  if (made.length > 1) return { ...unavailable, draft_posted: true,
    candidates: made.map(url => ({ url, photo: after.photos?.[url] || null })) };
  return made.length === 1 ? { ...unavailable, complete: true, listing_url: made[0] } : { ...unavailable, draft_posted: true };
}

// Read only error containers: draft descriptions, addresses and other seller
// data must never become error text just because the response is nested.
function depopValidationReason(document) {
  const messages = [];
  const collect = (value, depth = 0) => {
    if (depth > 8 || value == null) return;
    if (typeof value === 'string') {
      if (value.trim()) messages.push(value.trim());
    } else if (Array.isArray(value)) {
      value.forEach(item => collect(item, depth + 1));
    } else if (typeof value === 'object') {
      const named = ['message', 'detail', 'error', 'errors'].filter(key => Object.hasOwn(value, key));
      (named.length ? named.map(key => value[key]) : Object.values(value))
        .forEach(item => collect(item, depth + 1));
    }
  };
  for (const key of ['error', 'message', 'detail', 'errors']) collect(document?.[key]);
  return marketplaceScrub([...new Set(messages)].join(', '));
}

// Depop's own words when it refuses a SKU that another listing already carries.
function depopSkuTaken(message) {
  return /\bduplicate[ _]sku\b/i.test(message)
    || /\bsku (?:must|has to) be unique\b/i.test(message)
    || /\bsku (?:already (?:exists|belongs)|(?:is )?already (?:in use|used|taken)|has already been (?:used|taken))\b/i.test(message);
}

function depopDraftGone(error) {
  return error?.draft_gone === true
    || /could not find draft/i.test(`${error?.message || ''} ${error?.marketplace_message || ''}`);
}

function depopListingUrl(value) {
  const text = String(value || '').trim();
  const absolute = /^https:\/\/www\.depop\.com\/products\/([a-z0-9][a-z0-9-]{0,200})\/?$/i.exec(text);
  if (absolute) return `https://www.depop.com/products/${absolute[1].toLowerCase()}/`;
  const slug = text.toLowerCase();
  return /^[a-z0-9][a-z0-9-]{0,200}$/.test(slug) ? `https://www.depop.com/products/${slug}/` : '';
}

// One public product from a publish-status body. Several unnamed products stay unresolved.
function depopStatusUrl(status, draftId) {
  const rows = [];
  const lists = [status?.products, status?.drafts, status?.items, status?.objects];
  if (status?.product) lists.push([status.product]);
  for (const list of lists) {
    if (!Array.isArray(list)) continue;
    for (const row of list) {
      const url = depopListingUrl(row?.slug || row?.url || row?.listing_url);
      if (!url) continue;
      const draft = String(row?.draft_id || row?.draftId || '');
      rows.push({ url, prefer: Boolean(draftId) && draft === String(draftId) });
    }
  }
  const preferred = rows.filter(row => row.prefer);
  const chosen = preferred.length === 1 ? preferred : rows.length === 1 ? rows : [];
  return chosen[0]?.url || '';
}

function depopProductPrice(product) {
  const pricing = product?.pricing && typeof product.pricing === 'object' ? product.pricing : {};
  const raw = product?.price_amount ?? product?.price?.price_amount ?? pricing.price_amount
    ?? pricing.current_price ?? pricing.original_price?.price_amount ?? pricing.original_price
    ?? (typeof product?.price === 'string' || typeof product?.price === 'number' ? product.price : null);
  // No price on the document means the price is unknown, not zero.
  const value = raw && typeof raw === 'object' ? raw.price_amount ?? raw.price : raw;
  if (value == null || String(value).trim() === '') return null;
  const price = Number(value);
  return Number.isFinite(price) ? price : null;
}

function depopShopProduct(product, listing) {
  const text = String(product?.description || '');
  const base = depopBaseDescription(listing);
  const title = String(listing?.title || '').trim();
  const textMatch = (Boolean(base) && text.startsWith(base)) || (title.length > 8 && text.includes(title));
  if (!textMatch || !depopListingUrl(product?.slug || product?.url)) return false;
  if (product?.user_id != null && listing?.seller_id != null && String(product.user_id) !== String(listing.seller_id)) return false;
  const price = depopProductPrice(product);
  const wanted = Number(listing?.price);
  return price == null || !Number.isFinite(wanted) || price === wanted;
}

// Reads that can name the product a finished publish created. The selling list
// without a sort starts at the oldest rows, so the new one is not on that page.
function depopShopRead(path) {
  const selling = /^\/presentation\/api\/v1\/shops\/\d{1,15}\/products\/by-status\/selling\/\?limit=24$/;
  const shop = /^\/api\/v1\/shop\/\d{1,15}\/products\/\?limit=200(?:&offset_id=[A-Za-z0-9._~%-]{1,220})?$/;
  return selling.test(path) || shop.test(path);
}

function depopProductRows(page) {
  for (const key of ['objects', 'products', 'data']) {
    if (Array.isArray(page?.[key])) return page[key];
  }
  return [];
}

function depopCursorToken(value) {
  const text = encodeURIComponent(String(value ?? ''));
  return /^[A-Za-z0-9._~%-]{1,220}$/.test(text) ? text : '';
}

function depopShopMatch(page, listing) {
  const matches = [...new Set(depopProductRows(page)
    .filter(product => depopShopProduct(product, listing))
    .map(product => depopListingUrl(product?.slug || product?.url)))];
  return matches.length === 1 ? matches[0] : '';
}

// Publish status names no product. The selling list is a short window that can
// miss a listing just posted, so the shop inventory is what carries the slug.
async function depopShopUrl(request, payload) {
  const listing = payload.listing || {};
  if (!depopBaseDescription(listing) || !Number.isFinite(Number(listing.price))) return '';
  let me;
  try { me = await request('GET', '/presentation/api/v1/users/me/'); } catch { return ''; }
  const userId = String(me?.id ?? '');
  if (!/^\d{1,15}$/.test(userId)) return '';
  const scoped = { ...listing, seller_id: userId };
  const read = async path => {
    if (!depopShopRead(path)) return null;
    try { return await request('GET', path); } catch { return null; }
  };
  const early = depopShopMatch(await read(`/presentation/api/v1/shops/${userId}/products/by-status/selling/?limit=24`), scoped);
  if (early) return early;
  const inventory = `/api/v1/shop/${userId}/products/?limit=200`;
  let offset = '';
  let previousId;
  for (let pageNumber = 0; pageNumber < 8; pageNumber += 1) {
    const page = await read(offset ? `${inventory}&offset_id=${offset}` : inventory);
    const url = depopShopMatch(page, scoped);
    if (url) return url;
    const firstId = depopProductRows(page)[0]?.id;
    if (!page || (pageNumber && firstId != null && firstId === previousId) || page?.meta?.end === true) break;
    previousId = firstId;
    const next = depopCursorToken(page?.meta?.last_offset_id);
    if (!next || next === offset) break;
    offset = next;
  }
  return '';
}

const DEPOP_SHOP_BEFORE_MAX_SLUGS = 200;
const DEPOP_SHOP_BEFORE_CACHE_TTL_MS = 60 * 1000;
const DEPOP_SHOP_BEFORE_TTL_MS = 24 * 60 * 60 * 1000;
let depopShopBeforeCache = null;

function depopShopSlug(entry) {
  const prefix = 'https://www.depop.com/products/';
  return typeof entry === 'string' && entry.startsWith(prefix) && entry.endsWith('/')
    ? entry.slice(prefix.length, -1) : entry;
}

function recordDepopPublishedSlug(sellerId, listingUrl) {
  const slug = depopShopSlug(listingUrl);
  if (!sellerId || !slug || !depopShopBeforeCache || depopShopBeforeCache.seller_id !== String(sellerId)) return;
  const combined = [slug, ...depopShopBeforeCache.seen.filter(item => item !== slug)];
  const truncated = combined.length > DEPOP_SHOP_BEFORE_MAX_SLUGS;
  depopShopBeforeCache = {
    ...depopShopBeforeCache,
    seen: truncated ? combined.slice(0, DEPOP_SHOP_BEFORE_MAX_SLUGS) : combined,
    head_only: depopShopBeforeCache.head_only || truncated,
  };
}

function invalidateDepopShopBeforeCache(sellerId) {
  if (!depopShopBeforeCache) return;
  if (!sellerId || depopShopBeforeCache.seller_id === String(sellerId)) depopShopBeforeCache = null;
}

// Every product link in the signed-in seller's shop that this listing's text and price
// match, across every page read, with every link seen and that seller's id. Null when
// the shop could not be read in full (unless allowHeadOnly is set for bounded head snapshots).
async function depopShopMatches(request, payload, { maxPages = 8, allowHeadOnly = false } = {}) {
  // The price the publish sent: a locked Depop price, else General's.
  const listing = { ...payload.listing, price: depopPrice(payload.listing || {}) };
  if (!depopBaseDescription(listing) || !Number.isFinite(Number(listing.price))) return null;
  let me;
  try { me = await request('GET', '/presentation/api/v1/users/me/'); } catch { return null; }
  const userId = String(me?.id ?? '');
  if (!/^\d{1,15}$/.test(userId)) return null;
  const scoped = { ...listing, seller_id: userId };
  const matches = new Set();
  const seen = new Set();
  const photos = {};
  const ids = {};
  let maxId = 0;
  const inventory = `/api/v1/shop/${userId}/products/?limit=200`;
  let offset = '';
  let previousId;
  for (let pageNumber = 0; pageNumber < maxPages; pageNumber += 1) {
    const path = offset ? `${inventory}&offset_id=${offset}` : inventory;
    if (!depopShopRead(path)) return null;
    let page;
    try { page = await request('GET', path); } catch { return null; }
    // A page without a product list Anteroom knows is not an empty shop.
    if (!['objects', 'products', 'data'].some(key => Array.isArray(page?.[key]))) return null;
    for (const product of depopProductRows(page)) {
      const url = depopListingUrl(product?.slug || product?.url);
      if (url) seen.add(url);
      const numericId = Number(product?.id);
      if (Number.isSafeInteger(numericId) && numericId > maxId) maxId = numericId;
      if (depopShopProduct(product, scoped)) {
        matches.add(url);
        if (Number.isSafeInteger(numericId) && numericId > 0) ids[url] = numericId;
        const first = depopPictureRows(product.pictures ?? product.pictures_data ?? product)[0];
        const photo = first?.formats?.P0?.url || first?.url;
        if (photo) photos[url] = photo.split('?')[0];
      }
    }
    const snapshot = (headOnly = false) => ({
      seller_id: userId,
      urls: [...matches],
      seen: headOnly ? [...seen].slice(0, DEPOP_SHOP_BEFORE_MAX_SLUGS) : [...seen],
      ...(headOnly ? { head_only: true } : {}),
      ...(allowHeadOnly && maxId > 0 ? { max_id: maxId } : {}),
      ...(allowHeadOnly && Object.keys(ids).length ? { ids } : {}),
      ...(Object.keys(photos).length ? { photos } : {}),
    });
    if (page?.meta?.end === true) return snapshot(false);
    if (allowHeadOnly && pageNumber + 1 >= maxPages) return snapshot(true);
    // A page or cursor that repeats means the scan stopped advancing: not read in full.
    const firstId = depopProductRows(page)[0]?.id;
    if (pageNumber && firstId != null && firstId === previousId) return null;
    previousId = firstId;
    const next = depopCursorToken(page?.meta?.last_offset_id);
    // More pages, but no cursor that reaches them: not read in full.
    if (!next) return page?.meta?.end === false ? null : snapshot(false);
    if (next === offset) return null;
    offset = next;
  }
  // More pages than were read: a match could be on one not read.
  return null;
}

async function depopAction(action, payload) {
  if (nativeOperationFor('depop')?.cancelled) throw marketplaceError('Marketplace action cancelled.', { code: 'network' });
  const result = await depopApiAction(action, payload);
  if (!result || result.error) {
    const error = marketplaceError(result?.error || 'Depop did not confirm the result.', { code: result?.error_code || 'uncertain',
      rejected: result?.safe_to_retry === true, marketplace_message: result?.marketplace_message, retry_after_s: result?.retry_after_s, fields: result?.fields });
    if (typeof result?.draft_gone === 'boolean') error.draft_gone = result.draft_gone;
    throw error;
  }
  return result;
}

function compactDepopShopBefore(before) {
  if (!before?.seller_id || !Array.isArray(before.seen)) return null;
  const capturedAt = Number(before.captured_at);
  const maxId = Number(before.max_id);
  const truncated = before.seen.length > DEPOP_SHOP_BEFORE_MAX_SLUGS;
  return {
    seller_id: String(before.seller_id),
    seen: before.seen.slice(0, DEPOP_SHOP_BEFORE_MAX_SLUGS).map(depopShopSlug),
    ...(before.head_only === true || truncated ? { head_only: true } : {}),
    ...(Number.isSafeInteger(maxId) && maxId > 0 ? { max_id: maxId } : {}),
    ...(Number.isFinite(capturedAt) && capturedAt > 0 ? { captured_at: capturedAt } : {}),
  };
}

async function depopAccount(deadline) {
  const authorization = await depopBearer();
  const { data } = await marketplaceFetch('https://webapi.depop.com/presentation/api/v1/users/me/', {
    marketplace: 'depop', step: 'account', method: 'GET', credentials: 'omit', deadline,
    headers: { Accept: 'application/json', Authorization: authorization },
  });
  const id = String(data?.id ?? '').trim();
  if (!/^\d{1,20}$/.test(id)) {
    throw marketplaceError('Reconnect Depop in Anteroom first.', { code: 'signed_out' });
  }
  return { id };
}

async function runDepopNative(msg, recovery = false) {
  const payload = { ...msg.payload, deadline: Date.now() + 120000 };
  const key = `native_operation_${payload.operation_id}`;
  // Before the final save the draft has no photos, and a retry reuses it.
  let committed = recovery;
  let replacedDraft = false;
  let observedAccountId;
  const withAccount = result => (observedAccountId && result?.ok === true ? { ...result, observedAccountId } : result);
  const storeReceipt = async receipt => {
    if (typeof updateNativeOperationReceipt === 'function') {
      await updateNativeOperationReceipt(key, receipt);
      return;
    }
    const journal = (await chrome.storage.local.get(key))[key] || {};
    await chrome.storage.local.set({ [key]: { ...journal, ...receipt } });
  };
  const verify = async () => {
    const draft = await depopAction('read', payload);
    const wrong = depopDraftMismatch(draft, payload.listing, payload.depop_fields);
    const photos = payload.expected_photo_count != null && draft.photo_count !== payload.expected_photo_count;
    if (wrong.length || photos) {
      const parts = [...wrong, ...(photos ? ['photos'] : [])];
      const error = new Error(`Depop did not keep this listing's ${parts.join(', ')}. List again.`);
      if (draft.read_back) error.marketplace_message = draft.read_back;
      const fields = depopMismatchFields(parts);
      if (fields) error.fields = fields;
      throw error;
    }
    return { ok: true, state: 'draft', draft_url: payload.draft_url, ...(replacedDraft ? { draft_replaced: true } : {}) };
  };
  const openDraft = async () => {
      photosChosen();
      try {
        const created = await depopAction('create', payload);
        payload.draft_url = nativeDraftUrl('depop', created.draft_url);
      } catch (error) {
        // A create whose reply was lost may have made a draft Anteroom cannot name.
        if (error.rejected !== true) committed = true;
        throw error;
      }
      if (!payload.draft_url) { committed = true; throw new Error('Depop did not return a valid draft link.'); }
      payload.expected_photo_count = payload.photos.length;
      await storeReceipt({ receipt_url: payload.draft_url, expected_photo_count: payload.expected_photo_count });
    };
  const photosChosen = () => {
    payload.photos = depopChosenPhotos(payload.photos);
  };
  try {
    if (!recovery) {
      if (payload.expected_account_id) {
        const account = await depopAccount(payload.deadline);
        observedAccountId = assertExpectedAccount('depop', account.id, payload.expected_account_id);
      } else {
        try {
          observedAccountId = (await depopAccount(payload.deadline)).id;
        } catch { /* Best-effort account observation when no expected_account_id is pinned. */ }
      }
    }
    if (payload.action === 'update') {
      return withAccount(await depopAction(recovery ? 'check_update' : 'update', payload));
    }
    if (payload.action === 'save_draft') {
      if (!recovery) payload.depop_fields = await depopResolvedFields(payload);
      if (recovery) {
        if (!payload.draft_url) {
          const found = await depopAction('find', payload);
          payload.draft_url = found.draft_url;
          await storeReceipt({ receipt_url: found.draft_url });
        }
        const draft = await depopAction('read', payload);
        if (!depopDraftMatches(draft, payload.listing)) throw new Error('Depop\'s listing does not match this revision. List again.');
        if (draft.photo_count === 0) return marketplaceFailure(new Error('Depop kept the listing before its photos were saved. List again to finish the same one.'), true, { draft_url: payload.draft_url });
        return await verify();
      }
      if (!payload.draft_url) {
        const reused = await depopAction('reuse', payload);
        if (reused.draft_url) {
          payload.draft_url = nativeDraftUrl('depop', reused.draft_url);
          if (payload.draft_url) await storeReceipt({ receipt_url: payload.draft_url });
        }
      }
      if (!payload.draft_url) await openDraft();
      let existing;
      try {
        existing = await depopAction('read', payload);
      } catch (error) {
        // The seller deleted this draft. Start another instead of listing the missing one.
        if (!depopDraftGone(error)) throw error;
        payload.draft_url = '';
        replacedDraft = true;
        await openDraft();
        existing = await depopAction('read', payload);
      }
      // A reused draft with no picture ids still needs this listing's photos.
      // URL-only rows are not ids Depop will keep on the next write.
      if (!(existing.picture_ids || []).length) {
        photosChosen();
        payload.expected_photo_count = payload.photos.length;
        await storeReceipt({ expected_photo_count: payload.expected_photo_count });
        payload.uploaded_photo_ids = [];
        for (const photo of payload.photos) {
          const uploaded = await depopAction('photo', { ...payload, photo: await nativePhoto(msg.job_id, photo, payload.deadline) });
          payload.uploaded_photo_ids.push(uploaded.id);
        }
      }
      let saved;
      try { saved = await depopAction('save', payload); } catch (error) {
        if (error.rejected !== true) committed = true;
        throw error;
      }
      committed = true;
      const verified = await verify();
      // What the save had to leave off, such as a SKU Depop already holds, belongs on the answer.
      return withAccount(saved?.warning ? { ...verified, warning: saved.warning } : verified);
    }
    if (!recovery) {
      // What this revision resolves to on Depop, so publish refuses a draft
      // whose category, size or attributes are no longer the ones sent.
      payload.depop_fields = await depopResolvedFields(payload);
      await depopAction('prepare_publish', payload);
      // Bounded head snapshot (1 page max, short-TTL cached per seller) so a publish
      // whose status read returns 404 can distinguish its new product without scanning
      // the full shop on every happy-path publish. Read only.
      const now = Date.now();
      const cachedBefore = observedAccountId
        && depopShopBeforeCache
        && depopShopBeforeCache.seller_id === String(observedAccountId)
        && now - depopShopBeforeCache.at <= DEPOP_SHOP_BEFORE_CACHE_TTL_MS
        ? depopShopBeforeCache : null;
      if (cachedBefore) {
        payload.shop_before = {
          seller_id: cachedBefore.seller_id,
          seen: [...cachedBefore.seen],
          ...(cachedBefore.head_only ? { head_only: true } : {}),
          ...(cachedBefore.max_id ? { max_id: cachedBefore.max_id } : {}),
          captured_at: cachedBefore.at,
        };
      } else {
        const snap = (await depopAction('shop_matches', { ...payload, head_only: true }).catch(() => null))?.matches ?? null;
        payload.shop_before = snap ? compactDepopShopBefore({ ...snap, captured_at: now }) : null;
        if (payload.shop_before) {
          depopShopBeforeCache = {
            seller_id: payload.shop_before.seller_id,
            seen: [...payload.shop_before.seen],
            head_only: payload.shop_before.head_only === true,
            max_id: payload.shop_before.max_id || 0,
            at: payload.shop_before.captured_at || now,
          };
        }
      }
      await storeReceipt({ shop_before: compactDepopShopBefore(payload.shop_before) });
      try {
        const receipt = await depopAction('publish', payload);
        committed = true;
        payload.publish_job_id = receipt.publish_job_id;
        await storeReceipt(receipt);
      } catch (error) {
        if (error.rejected !== true) committed = true;
        throw error;
      }
    }
    if (!payload.publish_job_id) throw new Error('No confirmed Depop publish receipt is available. Review the native account.');
    let status = {};
    // Without Depop's status read, each poll reads the draft, and the whole shop once the
    // draft is gone. Bound them so a Check answers inside Anteroom's 65 s wait for Chrome.
    const evidenceUntil = Date.now() + 40000;
    let queuedPolls = 0;
    let postedPolls = 0;
    while (Date.now() < payload.deadline) {
      status = await depopAction('publish_status', { ...payload, evidence_until: evidenceUntil });
      if (status.candidates?.length > 1) return marketplaceFailure(
        marketplaceError('More than one new Depop listing matches this item.'), false, { candidates: status.candidates });
      if (status.complete) {
        const sellerId = observedAccountId || payload.shop_before?.seller_id;
        if (status.listing_url) recordDepopPublishedSlug(sellerId, status.listing_url);
        else invalidateDepopShopBeforeCache(sellerId);
        return withAccount({ ok: true, state: 'published', draft_url: payload.draft_url, ...(status.listing_url ? { listing_url: status.listing_url } : {}) });
      }
      if (status.status_unavailable && (Date.now() >= evidenceUntil
        || (status.draft_posted ? (postedPolls += 1) >= 2 : (queuedPolls += 1) >= DEPOP_UNAVAILABLE_STATUS_POLLS))) break;
      if (status.failed) {
        // Depop's job ended without posting this draft. The draft is untouched, so List can run again.
        const duplicateSku = depopSkuTaken(status.reason);
        const message = duplicateSku ? DEPOP_DUPLICATE_SKU_MESSAGE
          : `Depop could not publish this listing.${status.reason ? ` ${status.reason}` : ''}`;
        return marketplaceFailure(marketplaceError(message,
          { code: 'rejected', marketplace_message: status.reason || `counts: ${JSON.stringify(status.counts || {})}`,
            ...(duplicateSku ? { fields: [{ field: 'depop_specifics.sku', message: 'Choose a different SKU for Depop.' }] } : {}) }), true,
        { draft_url: payload.draft_url });
      }
      // Depop publishes in a queue of its own. Until it reports the job complete,
      // whether the item is live is unknown, so keep asking rather than guess.
      await marketplaceSleep(2000);
    }
    if (payload.action === 'publish' && committed) {
      invalidateDepopShopBeforeCache(observedAccountId || payload.shop_before?.seller_id);
    }
    if (status.draft_posted) {
      // The draft left Depop's drafts, but no one new product in the shop is this listing.
      throw Object.assign(marketplaceError('Depop took this draft for publishing, but Anteroom could not find the new listing. '
        + 'Check your Depop shop, then add the listing link here.',
      { code: 'uncertain', rejected: false, marketplace_message: 'publish status: HTTP 404; draft: no longer in drafts; shop: no single new matching listing' }),
      { publish_read: true });
    }
    let message = 'Depop has not confirmed publishing yet. Check its result later.';
    let detail = `counts: ${JSON.stringify(status.counts || {})}`;
    if (status.status_unavailable) {
      detail = 'publish status: HTTP 404';
      if (status.reason) {
        message = DEPOP_DUPLICATE_SKU_MESSAGE;
        detail = status.reason;
      } else if (status.draft_present) {
        message = 'Depop still has this draft. Open it in Depop’s Selling Hub to check for a listing error.';
        detail += '; draft: still in drafts';
      }
    }
    throw Object.assign(marketplaceError(message, { code: 'uncertain', rejected: false, marketplace_message: detail }),
      { publish_read: true });
  } catch (error) {
    if (payload.action === 'publish' && committed) {
      invalidateDepopShopBeforeCache(observedAccountId || payload.shop_before?.seller_id);
    }
    if (depopDraftGone(error) && !replacedDraft) payload.draft_url = '';
    // A write may have landed and the reply was lost. Read Depop before answering
    // so a finished action is a draft, a listing, or a refusal — never a guess.
    // A publish result already read to its end is not read again.
    if (committed && payload.draft_url && error.publish_read !== true) {
      try {
        if (payload.publish_job_id) {
          const status = await depopAction('publish_status', { ...payload, evidence_until: Date.now() + 10000 });
          if (status.complete) {
        const sellerId = observedAccountId || payload.shop_before?.seller_id;
        if (status.listing_url) recordDepopPublishedSlug(sellerId, status.listing_url);
        else invalidateDepopShopBeforeCache(sellerId);
        return withAccount({ ok: true, state: 'published', draft_url: payload.draft_url, ...(status.listing_url ? { listing_url: status.listing_url } : {}) });
      }
        } else if (payload.action === 'save_draft') {
          return await verify();
        }
      } catch (readError) {
        if (payload.action === 'save_draft') {
          if (depopDraftGone(readError)) return marketplaceFailure(readError, true, { draft_gone: true });
          return marketplaceFailure(readError, true, {
            draft_url: payload.draft_url, ...(replacedDraft ? { draft_replaced: true } : {}),
          });
        }
      }
    }
    const gone = depopDraftGone(error);
    return marketplaceFailure(error, !committed, {
      ...(gone && !payload.draft_url ? { draft_gone: true } : error?.draft_gone === false ? { draft_gone: false } : {}),
      ...(payload.draft_url ? { draft_url: payload.draft_url } : {}),
      ...(replacedDraft && payload.draft_url ? { draft_replaced: true } : {}),
    });
  }
}
