// Mercari draft saving from the extension worker, with no marketplace tab.
// Operations, canonical GraphQL documents, and their persisted-query hashes
// come from Mercari's own web client (re-verified 2026-12-08 on build
// r-v3.106.82). Each operation reads a fresh session from Mercari's own
// /v1/initialize with the seller's cookies; nothing is stored.
const MERCARI_API = 'https://www.mercari.com/v1/api';
const MERCARI_INITIALIZE = 'https://www.mercari.com/v1/initialize';
const MERCARI_SESSION_RETRY_MS = 2000;
const MERCARI_PHOTO_CONCURRENCY = 3;
// This operation's session, as a promise so parallel uploads share one read.
let mercariSession = null;
// Earlier builds kept a captured bearer token; it is no longer used.
chrome.storage.local.remove('mercari_session').catch(() => {});
const MERCARI_OPERATIONS = {
  uploadDraftItemImageMutation: '03efaac0867744458287998448d0d8af22779b8503403a41e4baac0f6e63fa10',
  addDraftItemMutation: '2b7de5aa72261ef11ab70a37cd06eb470bf6c57097d3e9f346f57025c4fc9a97',
  editDraftItemMutation: 'ffa6c1877d5e39fdc8a6dbc0b875cf3612c3733282ace58d2cb08430a7bd6506',
  draftItemQuery: '2b70a457f8dc235775739039febdeb2e632648648085b92b46f8b1393734eeb4',
  listDraftItemMutation: '4278f248431b9448e423c8466457e2d4b819158cce67c38084d060b211e225a3',
  editListing: '53785e33b5b6ddeaedd8a31b9cfdccc0b00cd6e571810e369c87e5c74ddf591d',
  UpdateItemStatusMutation: '55bd4e7d2bc2936638e1451da3231e484993635d7603431d1a2978e3d59656f8',
};
// Canonical Apollo APQ query documents whose SHA-256 digests match
// MERCARI_OPERATIONS above. Sent on PersistedQueryNotFound so Mercari's APQ
// gateway re-registers and executes the operation even after a client build
// rotates hashes or evicts its APQ cache.
const MERCARI_DRAFT_ITEM_FRAGMENT = `fragment DraftItemFragment on Item {
  id
  name
  price
  status
  updated
  subStatus
  itemType
  isAutoPriceDrop
  photos {
    thumbnail
    __typename
  }
  draftItemType
  draftItemStatus
  draftItemWarnings {
    field
    message
    __typename
  }
  draftItemActionsRequired {
    field
    message
    __typename
  }
  __typename
}`;
const MERCARI_OPERATION_QUERIES = {
  uploadDraftItemImageMutation: `mutation uploadDraftItemImageMutation($input: UploadDraftItemImageInput!) {
  uploadDraftItemImage(input: $input) {
    images {
      id
      imageUrl
      __typename
    }
    __typename
  }
}`,
  addDraftItemMutation: `mutation addDraftItemMutation($input: AddDraftItemInput!) {
  addDraftItem(input: $input) {
    item {
      ...DraftItemFragment
      __typename
    }
    __typename
  }
}

${MERCARI_DRAFT_ITEM_FRAGMENT}`,
  editDraftItemMutation: `mutation editDraftItemMutation($input: EditDraftItemInput!) {
  editDraftItem(input: $input) {
    ...DraftItemFragment
    __typename
  }
}

${MERCARI_DRAFT_ITEM_FRAGMENT}`,
  draftItemQuery: `query draftItemQuery($input: DraftItemInput!) {
  draftItem(input: $input) {
    itemId: id
    name
    description
    photos {
      id
      imageUrl
      base64
      __typename
    }
    itemCondition {
      id
      name
      __typename
    }
    shippingPayer {
      id
      __typename
    }
    price
    itemSize {
      id
      __typename
    }
    brand {
      id
      name
      initials
      alternateString
      displayOrder
      __typename
    }
    itemCategory {
      id
      name
      level
      parentId
      displayOrder
      itemSizeGroupId
      __typename
    }
    shippingClasses {
      id
      name
      fee
      maxWeight
      etaForSeller
      carrierDisplayName
      handlingType
      __typename
    }
    shippingPackageWeight {
      weight
      unit
      __typename
    }
    shippingPackageDimension {
      length
      width
      height
      unit
      __typename
    }
    seller {
      id
      zipCode
      __typename
    }
    imei
    isAutoPriceDrop
    minPriceForAutoPriceDrop
    shippingProtectionStatus
    draftItemWarnings {
      field
      message
      __typename
    }
    draftItemActionsRequired {
      field
      message
      __typename
    }
    draftItemType
    draftItemStatus
    externalItemId
    importSource
    __typename
  }
}`,
  listDraftItemMutation: `mutation listDraftItemMutation($input: ListDraftItemInput!) {
  listDraftItem(input: $input)
}`,
  editListing: `mutation editListing($input: EditListingInput!) {
  editListing(input: $input) {
    id
    seller {
      id
      numSellItems
      __typename
    }
    __typename
  }
}`,
  UpdateItemStatusMutation: `mutation UpdateItemStatusMutation($input: UpdateItemStatusInput!) {
  updateItemStatus(input: $input) {
    status
    __typename
  }
}`,
};
const MERCARI_PHOTO_EDGE = 1200;

// Mercari's masterQuery fields, read from its web client (2026-10-26).
// This public catalog contains no seller information. Always validate direct
// listings against Mercari's own categories, sizes, and brand ids.
const MERCARI_MASTER_QUERY = `query masterQuery {
  master {
    itemCategories { id name parentId itemSizeGroupId displayOrder }
    itemSizeGroups { id title category sizeIds subGroupIds }
    itemSizeSubGroups { id title sizeIds }
    itemSizes { id title subtitle itemSizeGroupId itemSizeSubGroupId displayOrder }
    itemBrands { id name }
  }
}`;
const MERCARI_SHIPPING_QUERY = `query availableShippingClassesV2($input: AvailableShippingClassesInput!) {
  availableShippingClassesV2(input: $input) {
    shippingClasses { id name minWeight maxWeight fee carrier carrierDisplayName requiresDimensions packageSize handlingType rateType etaForSeller standardFee nonPromotionalFee }
  }
}`;

function mercariCatalogData(deadline) {
  return marketplaceCatalog('mercari:master', async () => {
    const data = await mercariRequest({ operationName: 'masterQuery', variables: {}, query: MERCARI_MASTER_QUERY }, { deadline, retry: true });
    const master = data.master;
    if (!master || !['itemCategories', 'itemSizeGroups', 'itemSizeSubGroups', 'itemSizes', 'itemBrands']
      .every(key => Array.isArray(master[key])) || !master.itemCategories.length) {
      throw marketplaceError('Mercari did not return its category, size and brand catalog.', { code: 'schema_drift' });
    }
    return master;
  });
}

// Every category in the order Mercari's category picker shows it: top-level
// categories as listed, each one's subcategories by display order, and a
// category with subcategories after them, where its "All ..." row sits.
function mercariCatalogCategories(master) {
  const categories = new Map(master.itemCategories.map(row => [Number(row.id), row]));
  const parents = new Set(master.itemCategories.map(row => Number(row.parentId)));
  const children = new Map();
  for (const row of master.itemCategories) {
    const parent = categories.has(Number(row.parentId)) ? Number(row.parentId) : 0;
    if (!children.has(parent)) children.set(parent, []);
    children.get(parent).push(row);
  }
  const ordered = [];
  const visit = row => {
    const below = (children.get(Number(row.id)) || []).slice().sort((a, b) => Number(a.displayOrder) - Number(b.displayOrder));
    for (const child of below) visit(child);
    ordered.push(row);
  };
  for (const row of children.get(0) || []) visit(row);
  return ordered.map(row => {
    const names = [], seen = new Set();
    let current = row;
    while (current && !seen.has(current.id)) {
      seen.add(current.id);
      names.unshift(current.name);
      current = categories.get(Number(current.parentId));
    }
    return { label: names.join(' > '), value: row.id, parent: parents.has(Number(row.id)) };
  });
}

function mercariCatalogListing(listing, master) {
  const id = mercariCategoryId(listing);
  const category = master.itemCategories.find(row => Number(row.id) === id);
  const children = master.itemCategories.filter(row => Number(row.parentId) === id);
  const group = master.itemSizeGroups.find(row => Number(row.id) === Number(category?.itemSizeGroupId));
  const byId = new Map(master.itemSizes.map(row => [Number(row.id), row]));
  const subgroups = new Map(master.itemSizeSubGroups.map(row => [Number(row.id), row]));
  const sizes = (group?.sizeIds || []).map(sizeId => {
    const row = byId.get(Number(sizeId));
    if (!row) return null;
    const label = [row.title, row.subtitle].filter(Boolean).join(' ');
    return { id: row.id, name: label, title: label, group: row.itemSizeSubGroupId,
      group_name: subgroups.get(Number(row.itemSizeSubGroupId))?.title || '' };
  }).filter(Boolean);
  return { ...listing, form: { ...listing.form, sizes, overrides: { ...listing.form?.overrides,
    categoryV2: { id, hasChildren: children.length > 0, children: children.map(row => row.name),
      displayPath: mercariCatalogCategories(master).find(row => Number(row.value) === id)?.label.split(' > ') || [] },
  } } };
}

async function mercariShippingClasses(listing, deadline) {
  if (listing.mercari_specifics?.shippingMethod === 'SOYO') return [];
  const weight = mercariWeightOz(listing), dimensions = mercariDimensions(listing);
  // The picker will not load labels until the shoebox question is answered.
  // An unanswered package is not the same as Skip, which sends 0 x 0 x 0.
  if (!weight || !mercariCategoryId(listing) || !dimensions.unit) return [];
  const { length, width, height } = dimensions;
  const data = await mercariRequest({ operationName: 'availableShippingClassesV2', query: MERCARI_SHIPPING_QUERY,
    variables: { input: { categoryId: mercariCategoryId(listing), packageSize: length * width * height,
      dimension: { length, width, height }, packageWeight: weight } } }, { deadline, retry: true });
  const rows = data.availableShippingClassesV2?.shippingClasses;
  if (!Array.isArray(rows)) throw marketplaceError('Mercari did not return its shipping labels.', { code: 'schema_drift' });
  const skipped = length === 0 && width === 0 && height === 0;
  return rows.filter(row => Number(row.id) > 0 && Number(row.maxWeight) >= weight
    && (skipped || !row.requiresDimensions || length > 0 && width > 0 && height > 0));
}

function mercariShippingListing(listing, classes) {
  const selected = listing.mercari_specifics?.shippingClassId;
  const preferred = classes.find(row => String(row.id) === String(selected));
  // A saved default is a carrier, not one tier's id: Mercari only offers the
  // tiers that carry this package, so the same label has a different id at
  // another weight. An explicit id on the listing still wins, and stays blank
  // when this package cannot use it.
  const savedLabel = String(listing.form?.mercari_shipping_label?.label || '').trim();
  const saved = savedLabel
    ? classes.find(row => (row.carrierDisplayName || row.name) === savedLabel)
    : undefined;
  const automatic = classes.find(row => row.carrierDisplayName === 'USPS Ground Advantage');
  const label = selected != null && selected !== '' ? preferred : (saved || automatic);
  return { ...listing, form: { ...listing.form, shipping_classes: classes,
    specifics: { ...listing.form?.specifics, shipping: { ...listing.form?.specifics?.shipping,
      carrierId: label?.id ?? null } } } };
}

async function mercariPreparedListing(listing, deadline) {
  const prepared = mercariCatalogListing(listing, await mercariCatalogData(deadline));
  return mercariShippingListing(prepared, await mercariShippingClasses(prepared, deadline));
}

function mercariDraftId(draftUrl) {
  return String(draftUrl || '').match(/^https:\/\/www\.mercari\.com\/sell\/draft\/([A-Za-z0-9_-]{1,80})\/?$/)?.[1] || null;
}

// Mercari's form sends prices in cents (whole dollars only).
function mercariPriceCents(price) {
  if (price == null || price === '') return null;
  const dollars = Math.round(Number(price));
  return Number.isFinite(dollars) && dollars > 0 ? dollars * 100 : null;
}

// Mercari item conditions: 1 New (with tags), 2 Like new (without tags,
// unused), 3 Good, 4 Fair, 5 Poor. Worn items never map to Like new.
function mercariConditionId(condition) {
  const text = String(condition || '').trim().toLowerCase();
  if (!text) return null;
  if (/^[1-5]$/.test(text)) return Number(text);
  if (/poor|major flaw/.test(text)) return 5;
  if (/fair/.test(text)) return 4;
  if (/new with tags|nwt/.test(text) && !/without/.test(text)) return 1;
  if (/new without tags|nwot|like new/.test(text)) return 2;
  if (/good|excellent|imperfection|pre-owned|used/.test(text)) return 3;
  if (/^new\b/.test(text)) return 1;
  return null;
}

const MERCARI_SHIPPING_PAYER = { SELLER: 2, BUYER: 1 };

// The leaf a direct list sends: the Mercari id Anteroom stored. A category with
// subcategories is too broad: Mercari then lists it with no size. Only the
// catalog row this extension attached for the same id says so.
function mercariCategory(listing) {
  const id = String(listing.direct_category_ids?.mercari ?? '');
  if (!/^\d{1,6}$/.test(id)) return null;
  const resolved = listing.form?.overrides?.categoryV2;
  // Mercari's sell page offers a category with subcategories through its "All ..."
  // row, except at the top level (read 2026-10-27).
  return { id: Number(id), parent: resolved?.hasChildren === true && String(resolved.id) === id
    && (resolved.displayPath || []).length <= 1 };
}

// The ZIP the item ships from: the Mercari form's own, else the ones Studio filled.
function mercariShipsFrom(listing) {
  return [listing.mercari_specifics?.shipsFrom, listing.form?.ships_from_zip, listing.zipCode, listing.form?.specifics?.shipping?.location]
    .map(value => String(value ?? '').trim()).find(value => /^\d{5}$/.test(value)) || '';
}

function mercariCategoryId(listing) {
  return mercariCategory(listing)?.id ?? null;
}

// Package weight in whole ounces. Mercari's server fails the draft save
// without it (verified 2026-10-24); its form sends ounces with no unit.
function mercariOunces(pounds, ounces) {
  const total = Math.ceil((Number.isFinite(pounds) ? pounds : 0) * 16 + (Number.isFinite(ounces) ? ounces : 0));
  return total > 0 ? total : null;
}

// The package as Mercari's label picker takes it, typed on the Mercari tab.
// Each part falls back to Item Details until it is set there.
function mercariOwnPackage(listing) {
  const own = listing?.mercari_specifics?.package;
  return own && typeof own === 'object' && !Array.isArray(own) ? own : {};
}

const MERCARI_SHOEBOX = { length: 14, width: 10, height: 5 };

// The package sides from Item Details ("13x10x3" or the form's own), in inches.
function mercariDetailSides(listing) {
  const form = listing.form?.overrides?.dimensions || {};
  let sides = [form.length, form.width, form.height];
  if (!sides.every(side => Number(side) > 0)) sides = String(listing.package_dimensions_in || '').split(/\s*[x×*]\s*/i);
  sides = sides.map(Number);
  return sides.length === 3 && sides.every(side => Number.isFinite(side) && side > 0) ? sides : null;
}

// The seller's own answer. Item Details never answer it: the page shows no size until they do.
function mercariShoeboxAnswer(listing) {
  // A saved radio label ("Yes") is the same answer as its value ("yes").
  const own = String(mercariOwnPackage(listing).fitsShoebox ?? '').trim().toLowerCase();
  return own === 'yes' || own === 'no' ? own : '';
}

function mercariWeightOz(listing) {
  const own = mercariOwnPackage(listing);
  if ((own.pounds ?? '') !== '' || (own.ounces ?? '') !== '') {
    return mercariOunces(Number(own.pounds || 0), Number(own.ounces || 0));
  }
  return mercariOunces(Number(listing.weight_lb || 0), Number(listing.weight_oz || 0))
    || mercariOunces(Number(listing.form?.overrides?.weight?.pounds || 0), Number(listing.form?.overrides?.weight?.ounces || 0));
}

// Mercari sizes whose own numbers hold one of the seller's: kids' "XL (18/20)"
// is Mercari's "2XL (18)", not the "XL (14-16)" a bare XL would pick. Mercari
// spells a letter size's numbers in its own label ("S (4-6)"), so a tag that
// reads just "6" is that size too — unless the category lists a size called 6.
function mercariNumberedSizes(wanted, sizes) {
  const text = String(wanted || '').trim();
  const inner = /\(([^)]*)\)/.exec(text)?.[1];
  const bare = !inner && /^\d+(?:\.\d+)?$/.test(text);
  if (bare && sizes.some(size => [size?.name, size?.title]
    .some(label => sizeKey(label) === sizeKey(text)))) return [];
  const numbers = (bare ? text : inner || '').split(/[/,]|\s-\s|-/).map(part => part.trim()).filter(part => /^\d+(?:\.\d+)?$/.test(part)).map(Number);
  if (!numbers.length) return [];
  return sizes.filter(size => {
    const range = /\((\d+(?:\.\d+)?)(?:\s*-\s*(\d+(?:\.\d+)?))?\)\s*$/.exec(String(size.name || ''));
    if (!range) return false;
    const low = Number(range[1]);
    const high = Number(range[2] ?? range[1]);
    return numbers.some(number => number >= low && number <= high);
  });
}

// Mercari leaves a draft's brand unchanged when brandId is omitted or null.
// Zero is the empty brand its form sends to clear one.
const MERCARI_EMPTY_BRAND = 0;
const MERCARI_NO_BRAND_KEYS = new Set(['', 'unbranded', 'no brand', 'not sure', 'no brand not sure', 'no brand/not sure',
  'none', 'n a', 'na', 'unknown']);

function mercariBrandKey(value) {
  return String(value ?? '').trim().toLowerCase().replace(/[^a-z0-9]+/g, ' ').replace(/\s+/g, ' ').trim();
}

function mercariBrandIsBlank(value) {
  return MERCARI_NO_BRAND_KEYS.has(mercariBrandKey(value));
}

// Mercari's own brand, or an explicit decision to list with none. A cleared
// Mercari brand stays cleared (the main brand is a different marketplace).
// A name Mercari does not list is omitted later; this only decides what to look up.
function mercariBrandRequest(listing) {
  const specifics = listing?.mercari_specifics || {};
  if (specifics.noBrand === true) return { omit: true, explicit: true };
  const locked = Array.isArray(listing?.seller_fields) && listing.seller_fields.includes('mercari_specifics.brand');
  const hasOwn = Object.hasOwn(specifics, 'brand');
  if (hasOwn || locked) {
    if (mercariBrandIsBlank(specifics.brand)) return { omit: true, explicit: true };
    return { name: String(specifics.brand).trim() };
  }
  const general = String(listing?.brand || '').trim();
  if (mercariBrandIsBlank(general)) return { omit: true, explicit: false };
  return { name: general };
}

function mercariGroupText(size) {
  return String(size?.group_name || '').trim().toLowerCase();
}

function mercariRegularRank(size) {
  const label = mercariGroupText(size);
  if (!label || /petite|plus|maternity|junior|\bbig\b|\btall\b/.test(label)) return 0;
  if (/\b(regular|standard|normal)\b/.test(label)) return 2;
  if (/^(women'?s?|men'?s?|adult|unisex)$/.test(label)) return 1;
  return 0;
}

function mercariFitToken(value) {
  const text = String(value || '').trim().toLowerCase();
  if (!text || /^(regular|standard|normal)$/.test(text)) return 'regular';
  if (/petite/.test(text)) return 'petite';
  if (/plus/.test(text)) return 'plus';
  if (/maternity/.test(text)) return 'maternity';
  if (/junior/.test(text)) return 'juniors';
  if (/big/.test(text)) return 'big';
  if (/tall/.test(text)) return 'tall';
  return text;
}

function mercariGroupMatches(size, fit) {
  const label = mercariGroupText(size);
  const id = String(size?.group ?? '').trim().toLowerCase();
  if (fit === 'regular') return mercariRegularRank(size) > 0;
  if (fit === 'petite') return /petite/.test(label);
  if (fit === 'plus') return /plus/.test(label);
  if (fit === 'maternity') return /maternity/.test(label);
  if (fit === 'juniors') return /junior/.test(label);
  if (fit === 'big') return /\bbig\b/.test(label);
  if (fit === 'tall') return /\btall\b/.test(label);
  return label === fit || id === fit || Boolean(label && label.includes(fit));
}

// Mercari's own size type or group, when the seller set one. When that is
// blank, the item's size type (Petite, Plus, Tall, and the rest) chooses the
// group. A blank size type everywhere still means regular or standard.
function mercariWantedFit(listing) {
  const specifics = listing?.mercari_specifics || {};
  const named = [specifics.sizeType, specifics.sizeGroup, specifics.size_group, listing?.sizeType]
    .map(value => String(value || '').trim()).find(Boolean);
  return named ? mercariFitToken(named) : '';
}

function mercariSizeChoice(size) {
  const name = String(size?.name || size?.title || 'size');
  const group = String(size?.group_name || '').trim();
  if (group) return `${name} (${group})`;
  if (size?.group != null && size.group !== '') return `${name} (group ${size.group})`;
  return name;
}

function mercariPickGroup(found, fit) {
  if (fit && fit !== 'regular') return found.filter(entry => mercariGroupMatches(entry.size, fit));
  const ranked = found.map(entry => ({ entry, rank: mercariRegularRank(entry.size) })).filter(row => row.rank > 0);
  const best = ranked.reduce((rank, row) => Math.max(rank, row.rank), 0);
  return best ? ranked.filter(row => row.rank === best).map(row => row.entry) : [];
}

// What the Mercari Size row shows: the size the listing will send. A letter the
// picker cannot hold (a tag reading "S" beside Mercari's "S (4-6)") is stored
// as that size, so the row agrees with List instead of showing a value that
// fails when pressed.
function mercariSizeValue(size) {
  return size?.id ?? '';
}

// The text the row used to hold, and the choice it stands for. The row shows
// "S (4-6)" for a tag that said "S", and leaving it untouched still saves the
// size Mercari can use. Text that is not the item's own size is no alias, so it
// cannot turn an untouched row into a different size.
function mercariSizeAlias(listing, size) {
  const stored = String(listing?.mercari_specifics?.nativeSizeId ?? '').trim();
  if (!size?.id || !stored || stored === String(size.id)) return {};
  if (stored.toLowerCase() !== mercariWantedSize(listing).toLowerCase()) return {};
  return { [stored]: String(size.id) };
}

// Mercari's size id: the seller's label among the category's own sizes first
// (Studio sends them as form.sizes, in
// Mercari's order), its numbers before its letters. The same label in several
// groups resolves from Mercari's size type or group, then the item's size type,
// otherwise the regular or standard group. ``none: 'unknown'`` means Studio could not read the sizes.
function mercariSize(listing, categoryId) {
  const sizes = listing.form?.sizes;
  if (!Array.isArray(sizes) || !sizes.length) return { none: !Array.isArray(sizes) ? 'unknown' : 'none' };
  // A size picked from this list is exact. Any other stored text is stale: a
  // letter where Mercari stores a number (a tag reading "S" beside its
  // "S (4-6)"), or a size left over from another category. It counts only when
  // it is the item's own size, so the list resolves that label; anything else
  // is a problem, never a silent substitution.
  const specifics = listing.mercari_specifics || {};
  const wanted = mercariWantedSize(listing);
  const stored = String(specifics.nativeSizeId ?? '').trim();
  const picked = mercariPickedSize(specifics);
  if (picked != null) {
    if (sizes.some(size => Number(size.id) === picked)) return { id: picked };
    return { problem: 'a size Mercari offers in this category' };
  }
  const stale = Object.hasOwn(specifics, 'nativeSizeId');
  if (stale && (!wanted || stored.toLowerCase() !== wanted.toLowerCase())) {
    return { problem: 'a size Mercari offers in this category' };
  }
  if (!wanted) {
    const coded = Number(listing.form?.aspects?.[`${categoryId}_Size`]);
    return coded && sizes.some(size => Number(size.id) === coded) ? { id: coded } : { problem: 'a size' };
  }
  return mercariSizeFromLabel(listing, sizes, wanted);
}

// Mercari's picked size id. A cleared size keeps the key with no value, and
// that is no pick at all.
function mercariPickedSize(specifics) {
  const text = String(specifics?.nativeSizeId ?? '').trim();
  return /^\d{1,9}$/.test(text) ? Number(text) : null;
}

// The category's own size for the seller's label.
function mercariSizeFromLabel(listing, sizes, wanted) {
  const entries = sizes.map(size => ({ size, keys: sizeEntryKeys([size.name, size.title]) }));
  const numbered = mercariNumberedSizes(wanted, sizes);
  const found = numbered.length ? entries.filter(entry => numbered.includes(entry.size)) : matchSize(wanted, entries);
  if (!found.length) return { problem: 'a size Mercari offers in this category' };
  const groups = new Set(found.map(entry => String(entry.size.group)));
  if (groups.size <= 1) return { id: Number(found[0].size.id) };
  const fit = mercariWantedFit(listing) || 'regular';
  const narrowed = mercariPickGroup(found, fit);
  const poolGroups = new Set(narrowed.map(entry => String(entry.size.group)));
  if (narrowed.length && poolGroups.size === 1) return { id: Number(narrowed[0].size.id) };
  const named = (narrowed.length ? narrowed : found).map(entry => mercariSizeChoice(entry.size));
  return { problem: `which of Mercari's ${named.join(' or ')} sizes this is` };
}

function mercariWantedSize(listing) {
  return String(listing.mercari_specifics?.size || listing.size || '').trim();
}

// What Mercari's label picker sends, in inches. Unanswered sends no size (Next stays
// disabled). Yes sends a 14 x 10 x 5 in box. No sends the sides under "How big will
// the package be?" (the typed ones, or Item Details when those inputs are still
// prefilled), or 0 x 0 x 0 after "Skip dimension input".
function mercariDimensions(listing) {
  const answer = mercariShoeboxAnswer(listing);
  if (answer === 'yes') return { unit: 'INCH', ...MERCARI_SHOEBOX };
  if (answer !== 'no') return {};
  const own = mercariOwnPackage(listing);
  if (own.skipDimensions === true || own.skipDimensions === 'true') return { unit: 'INCH', length: 0, width: 0, height: 0 };
  const details = mercariDetailSides(listing) || [];
  const sides = ['length', 'width', 'height'].map((key, index) => Number((own[key] ?? '') !== '' ? own[key] : details[index]));
  if (!sides.every(side => Number.isFinite(side) && side > 0)) return {};
  const [length, width, height] = sides;
  return { unit: 'INCH', length, width, height };
}

// What the seller filled in Anteroom, in Mercari's form fields. Anteroom's
// form carries Mercari's codes: condition id, the Ground Advantage class for
// the weight, who pays, and the ships-from ZIP. ``brandId`` is added once
// Mercari's id for the brand is known. The shipping class goes inside
// ``shipping`` as ``classIds`` and ``suggestedClassIds``, the way Mercari's
// own draft form sends it (recorded 2026-10-24): without it Mercari saves
// the draft as ship-on-your-own and makes the seller pay.
function mercariCommon(listing) {
  const specifics = listing.form?.specifics || {};
  const smart = listing.mercari_specifics?.smartPricing;
  const common = { name: String(marketplaceCopy(listing, 'mercari', 'title') || '').trim(), isAutoPriceDrop: smart?.enabled === true };
  if (common.isAutoPriceDrop) common.minPriceForAutoPriceDrop = mercariPriceCents(smart.minimumPrice);
  if (listing.mercari_specifics?.noBrand === true || Object.hasOwn(listing, 'brand') && !String(listing.brand || '').trim()) common.brandId = MERCARI_EMPTY_BRAND;
  const description = marketplaceCopy(listing, 'mercari', 'description');
  if (description) common.description = String(description).trim();
  const price = mercariPriceCents(listing.mercari_specifics?.price ?? listing.price);
  if (price != null) common.price = price;
  const categoryId = mercariCategoryId(listing);
  if (categoryId != null) common.categoryId = categoryId;
  const conditionId = mercariConditionId(listing.mercari_specifics?.condition || listing.form?.overrides?.condition || listing.condition);
  if (conditionId != null) common.conditionId = conditionId;
  if (categoryId != null) {
    const size = mercariSize(listing, categoryId);
    const selected = Number(listing.mercari_specifics?.nativeSizeId);
    if (size.id) common.sizeId = size.id;
    else if (Number.isInteger(selected) && selected > 0) common.sizeId = selected;
  } else {
    // Without a category there is no size list to read, so a stored id is the
    // only size this item has.
    const held = Number(listing.mercari_specifics?.nativeSizeId);
    if (Number.isInteger(held) && held > 0) common.sizeId = held;
  }
  const zip = mercariShipsFrom(listing);
  const weight = mercariWeightOz(listing);
  const ownShipping = listing.mercari_specifics?.shippingMethod === 'SOYO';
  const chosenPayer = listing.mercari_specifics?.shippingPayerId ?? specifics.shipping?.payerId;
  const payerId = ownShipping ? MERCARI_SHIPPING_PAYER.SELLER : [MERCARI_SHIPPING_PAYER.BUYER, MERCARI_SHIPPING_PAYER.SELLER].includes(Number(chosenPayer))
    ? Number(chosenPayer) : MERCARI_SHIPPING_PAYER.BUYER;
  const carrierId = Number(specifics.shipping?.carrierId);
  const classIds = ownShipping ? [0] : Number.isInteger(carrierId) && carrierId > 0 ? [carrierId] : null;
  common.shipping = { payerId, ...(classIds ? { classIds, suggestedClassIds: classIds } : {}), ...(zip ? { zipCode: zip } : {}),
    dimensions: mercariDimensions(listing), ...(weight ? { weight: { weight } } : {}) };
  if (ownShipping) {
    common.shipping.suggestedClassIds = [];
    delete common.shipping.dimensions.unit;
  }
  return common;
}

// Only an exact name from Mercari's own catalog is accepted. Encoded brand
// ids from other services are not a substitute for checking the name.
async function mercariBrandSelection(listing, deadline) {
  const wanted = mercariBrandRequest(listing);
  if (wanted.omit) return { id: null, explicit: wanted.explicit };
  const id = await mercariBrandLookup(wanted.name, deadline);
  // Mercari accepts a listing with no brand. An unmatched name is left off,
  // including on a draft that already has some other brand.
  if (!id) return { id: null, explicit: true };
  return { id, explicit: false };
}

async function mercariBrandId(listing, deadline) {
  return (await mercariBrandSelection(listing, deadline)).id;
}

function applyMercariBrand(common, brand) {
  if (brand.id) common.brandId = brand.id;
  else if (brand.explicit) common.brandId = MERCARI_EMPTY_BRAND;
}

function mercariBrandPresent(id) {
  if (id == null || id === '') return false;
  const number = Number(id);
  return Number.isFinite(number) ? number > 0 : String(id).trim() !== '';
}

function mercariBrandLookup(name, deadline) {
  return mercariCatalogData(deadline).then(master => {
    const key = marketplaceNameKey(name);
    let hit = master.itemBrands.find(entry => marketplaceNameKey(entry.name) === key);
    if (!hit && /\s+by\s+/i.test(String(name || ''))) {
      const withoutBy = marketplaceNameKey(String(name).replace(/\s+by\s+/gi, ' '));
      hit = master.itemBrands.find(entry => marketplaceNameKey(entry.name) === withoutBy);
    }
    const id = Number(hit?.id);
    return Number.isInteger(id) && id > 0 ? id : null;
  });
}

// The session Mercari's web client starts with: a CSRF token, the access
// token for its API, and the signed-in user.
async function mercariInitialize(deadline, step = 'initialize') {
  const { data } = await marketplaceFetch(MERCARI_INITIALIZE, { marketplace: 'mercari', step, deadline, timeoutMs: 15000,
    headers: { Accept: 'application/json' } });
  if (!data.csrf || !data.user?.userId || !data.user?.name) {
    throw marketplaceError('Sign in to Mercari in Chrome, then reconnect it in Anteroom. Listing actions will not open a tab.', { code: 'signed_out' });
  }
  if (data.user.name === 'Inactive user') {
    throw marketplaceError('Mercari reports this account as inactive. Check your Mercari account.', { code: 'rejected', marketplace_message: data.user.name });
  }
  return { csrf: String(data.csrf), accessToken: data.accessToken ? String(data.accessToken) : '', user: data.user };
}

function mercariCurrentSession(deadline, fresh = false) {
  if (fresh || !mercariSession) {
    const pending = mercariInitialize(deadline, fresh ? 'reinitialize' : 'initialize');
    mercariSession = pending;
    pending.catch(() => { if (mercariSession === pending) mercariSession = null; });
  }
  return mercariSession;
}

function mercariHeaders(session) {
  return {
    accept: 'application/json',
    'x-csrf-token': session.csrf,
    ...(session.accessToken ? { authorization: `Bearer ${session.accessToken}` } : {}),
    'x-platform': 'web',
    'x-app-version': '1',
    'x-double-web': '1',
    'x-gql-migration': '1',
    'apollo-require-preflight': 'true',
  };
}

const MERCARI_TEMPORARY_READ_ERROR = 'Oops, an error has occurred. Please try again.';
// Persisted read-only operations whose names do not end in "Query".
const MERCARI_READ_OPERATIONS = new Set(['offerToLikerable', 'offerToLikerInit']);

const MERCARI_REFUSAL_FIELD_RULES = [
  [/\bprice\b/i, 'price', 'Adjust the Mercari price.'],
  [/\btitle\b|\bitem name\b/i, 'mercari_specifics.title', 'Adjust the Mercari title.'],
  [/\bdescription\b/i, 'mercari_specifics.description', 'Adjust the Mercari description.'],
  [/\bsize\b/i, 'mercari_specifics.nativeSizeId', 'Choose a Mercari size.'],
  [/\bcategory\b/i, 'direct_category_ids.mercari', 'Choose a Mercari category.'],
  [/\bbrand\b/i, 'mercari_specifics.brand', 'Choose a Mercari brand.'],
  [/\bcondition\b/i, 'mercari_specifics.condition', 'Choose a Mercari condition.'],
  [/\bshipping\b|\bweight\b/i, 'mercari_specifics.shippingClassId', 'Check Mercari shipping settings.'],
  [/\bphotos?\b|\bimages?\b/i, 'photos', 'Check the listing photos.'],
];

function mercariRefusalFields(text) {
  const out = [];
  for (const [pattern, field, message] of /** @type {[RegExp, string, string][]} */ (MERCARI_REFUSAL_FIELD_RULES)) {
    if (pattern.test(text || '')) out.push({ field, message });
  }
  return out.length ? out : null;
}

// Mercari's GraphQL errors, classified. Its messages pass through as its own words.
function mercariFailure(operationName, errors, write, { readOnly = false } = {}) {
  const list = Array.isArray(errors) ? errors : [];
  const text = JSON.stringify(list).slice(0, 4000);
  const own = list.map(entry => {
    const message = String(entry?.message || '');
    return message.match(/Field "[^"]+" is not defined by type "[^"]+"[^]*$/)?.[0] || message;
  }).filter(Boolean).join(' ');
  if (/PersistedQueryNotFound|PERSISTED_QUERY|is not defined by type|Unknown field|GRAPHQL_VALIDATION_FAILED/i.test(text)) {
    return marketplaceError('Mercari changed its listing form. Anteroom needs an update before listing there.', { code: 'schema_drift', marketplace_message: own });
  }
  if (/unauthenticated|unauthori[sz]ed/i.test(text)) {
    return marketplaceError('Mercari asked to sign in again. Reconnect Mercari in Anteroom.', { code: 'signed_out', marketplace_message: own });
  }
  if (/captcha|verify you|challenge/i.test(text)) {
    return marketplaceError('Mercari asked for a browser check. Open Mercari in Chrome, finish the check, then try again.', { code: 'challenge', marketplace_message: own });
  }
  if (/too many|rate limit/i.test(text)) {
    return marketplaceError('Mercari is limiting requests right now. Wait a few minutes, then try again.', { code: 'rate_limited', marketplace_message: own });
  }
  if (list.some(entry => entry?.message === 'Unable to contact API')) {
    // Mercari's edge could not reach its service; a write may still have landed.
    return marketplaceError('Mercari could not reach its own service.', { code: write ? 'uncertain' : 'network', rejected: !write, marketplace_message: own });
  }
  if (readOnly && list.some(entry => entry?.message === MERCARI_TEMPORARY_READ_ERROR)) {
    return marketplaceError('Mercari returned a temporary error. Try again.', { code: 'network', rejected: true, marketplace_message: own });
  }
  const label = { addDraftItemMutation: 'the draft', editDraftItemMutation: 'the draft update', listDraftItemMutation: 'the listing',
    editListing: 'the update',
    uploadDraftItemImageMutation: 'a photo', UpdateItemStatusMutation: 'the delete' }[operationName] || 'the request';
  const fields = mercariRefusalFields(own);
  return marketplaceError(`Mercari refused ${label}.`, { code: 'rejected', marketplace_message: own || 'Mercari returned no data.', fields });
}

function mercariWithQuery(body, multipart, operationName) {
  const query = MERCARI_OPERATION_QUERIES[operationName];
  if (!query) return { body, multipart };
  if (multipart) {
    const raw = multipart.get('operations');
    if (typeof raw !== 'string') return { body, multipart };
    let ops;
    try { ops = JSON.parse(raw); } catch { return { body, multipart }; }
    if (ops?.query) return { body, multipart };
    const next = new FormData();
    for (const [key, value] of multipart.entries()) {
      next.append(key, key === 'operations' ? JSON.stringify({ ...ops, query }) : value);
    }
    return { body, multipart: next };
  }
  if (!body || body.query) return { body, multipart };
  return { body: { ...body, query }, multipart };
}

// One GraphQL request. A rejected session ("Unauthorized", HTTP 401/403) is
// read again from /v1/initialize after a short wait and the request sent again,
// at most twice: Mercari refused it before doing anything. A safe request is
// also sent again when Mercari could not reach its own API, and read-only
// requests retry Mercari's temporary GraphQL error. When Mercari answers a
// persisted-query hash with PersistedQueryNotFound, it ran nothing; we resend
// once with the canonical GraphQL query document attached (standard Apollo APQ
// registration) before counting it as a changed form. That fallback is safe
// even when ``resend: false`` limits other retries, because a persisted-query
// miss is rejected before the mutation executes.
async function mercariRequest(body, { multipart = null, deadline, operationName = body?.operationName, retry = false, resend = true }) {
  const write = !operationName.endsWith('Query') && !/^\s*query\b/.test(body?.query || '');
  const isRead = !multipart && (
    String(operationName || '').endsWith('Query')
    || /^\s*query\b/.test(body?.query || '')
    || MERCARI_READ_OPERATIONS.has(operationName)
  );
  const readOnly = retry && isRead;
  let queryMissed = false;
  let requestBody = body;
  let requestMultipart = multipart;
  for (let attempt = 0; ; attempt += 1) {
    const headers = mercariHeaders(await mercariCurrentSession(deadline));
    if (!requestMultipart) headers['content-type'] = 'application/json';
    let failure;
    try {
      const { data } = await marketplaceFetch(MERCARI_API, { marketplace: 'mercari', step: operationName, method: 'POST', headers,
        body: requestMultipart || JSON.stringify(requestBody), deadline, timeoutMs: requestMultipart ? 45000 : 25000, retry });
      if (!data.errors?.length && data.data) return data.data;
      failure = mercariFailure(operationName, data.errors, write && !retry, { readOnly });
    } catch (error) {
      failure = error;
    }
    const sessionRefused = failure.code === 'signed_out';
    const unreachable = retry && failure.code === 'network' && failure.marketplace_message === 'Unable to contact API';
    const temporaryRead = readOnly && failure.code === 'network' && failure.marketplace_message === MERCARI_TEMPORARY_READ_ERROR;
    const missed = !queryMissed && failure.code === 'schema_drift'
      && /PersistedQueryNotFound|PERSISTED_QUERY_NOT_FOUND/i.test(failure.marketplace_message || '')
      && Boolean(MERCARI_OPERATION_QUERIES[operationName]) && !requestBody?.query;
    const mayResend = resend || missed;
    if (!mayResend || attempt >= 2 || !(sessionRefused || unreachable || temporaryRead || missed) || Date.now() + MERCARI_SESSION_RETRY_MS + 1000 >= deadline) throw failure;
    marketplaceLog('mercari', operationName, { retry: attempt + 1, error_code: failure.code });
    await marketplaceSleep(MERCARI_SESSION_RETRY_MS);
    if (missed) {
      queryMissed = true;
      ({ body: requestBody, multipart: requestMultipart } = mercariWithQuery(requestBody, requestMultipart, operationName));
    } else await mercariCurrentSession(deadline, true);
  }
}

function mercariOperation(operationName, variables) {
  return { operationName, variables, extensions: { persistedQuery: { version: 1, sha256Hash: MERCARI_OPERATIONS[operationName] } } };
}

async function mercariPhotoBlob(photo) {
  return marketplacePhotoBlob(photo, { maxEdge: MERCARI_PHOTO_EDGE, quality: 0.92 });
}

// GraphQL multipart request: one "operations" part, a "map", then the file.
// One photo per request, a few at a time, in the seller's order. An upload
// only stores an image for a later draft save, so it is safe to repeat.
async function mercariUploadPhoto(jobId, photo, deadline) {
  const blob = await mercariPhotoBlob(await nativePhoto(jobId, photo, deadline));
  const form = new FormData();
  form.append('operations', JSON.stringify(mercariOperation('uploadDraftItemImageMutation', { input: { photos: [null] } })));
  form.append('map', JSON.stringify({ 0: ['variables.input.photos.0'] }));
  form.append('0', blob, '0_photo.jpg');
  const data = await mercariRequest(null, { multipart: form, deadline, operationName: 'uploadDraftItemImageMutation', retry: true });
  const id = String(data.uploadDraftItemImage?.images?.[0]?.id || '');
  if (!/^[A-Za-z0-9_-]{1,120}$/.test(id)) throw marketplaceError('Mercari did not confirm a photo upload.', { code: 'schema_drift' });
  return id;
}

async function mercariUploadPhotos(jobId, photos, deadline) {
  const ids = Array.from({ length: photos.length });
  let next = 0;
  let failed = false;
  const worker = async () => {
    while (!failed && next < photos.length) {
      const index = next++;
      try { ids[index] = await mercariUploadPhoto(jobId, photos[index], deadline); }
      catch (error) { failed = true; throw error; }
    }
  };
  await Promise.all(Array.from({ length: Math.min(MERCARI_PHOTO_CONCURRENCY, photos.length) }, worker));
  return ids;
}

async function readMercariDraft(id, deadline) {
  const data = await mercariRequest(mercariOperation('draftItemQuery', { input: { draftItemId: id } }), { deadline, retry: true });
  const draft = data.draftItem;
  if (!draft) throw marketplaceError('Mercari did not return the saved draft.', { code: 'schema_drift' });
  return { itemId: draft.itemId, name: draft.name, description: draft.description, price: draft.price,
    conditionId: draft.itemCondition?.id ?? null, photo_count: draft.photos?.length || 0,
    photo_ids: (draft.photos || []).map(photo => photo?.id),
    categoryId: draft.itemCategory?.id ?? null,
    // Mercari reads an explicitly cleared brand back as its No Brand id, 0.
    brandId: Number(draft.brand?.id) === 0 ? null : draft.brand?.id ?? null, sizeId: draft.itemSize?.id ?? null,
    payerId: draft.shippingPayer?.id ?? null,
    isAutoPriceDrop: draft.isAutoPriceDrop === true, minPriceForAutoPriceDrop: draft.minPriceForAutoPriceDrop,
    classIds: (draft.shippingClasses || []).map(entry => Number(entry?.id)).filter(classId => classId > 0),
    status: draft.draftItemStatus || null,
    actions_required: (draft.draftItemActionsRequired || []).map(action => String(action.field || '')).filter(Boolean) };
}

// What Mercari kept differently from what was sent, as the seller names it.
function mercariDraftDifferences(draft, common, expectedPhotos) {
  const differ = [];
  if (marketplaceText(draft.name) !== marketplaceText(common.name)) differ.push('title');
  if (common.description != null && marketplaceText(draft.description) !== marketplaceText(common.description)) differ.push('description');
  if (common.price != null && Number(draft.price) !== common.price) differ.push('price');
  if (expectedPhotos != null && draft.photo_count !== expectedPhotos) differ.push('photos');
  if (common.categoryId != null && Number(draft.categoryId) !== common.categoryId) differ.push('category');
  if (common.conditionId != null && Number(draft.conditionId) !== common.conditionId) differ.push('condition');
  if (mercariBrandPresent(common.brandId)) {
    if (Number(draft.brandId) !== Number(common.brandId)) differ.push('brand');
  } else if (Object.hasOwn(common, 'brandId') && mercariBrandPresent(draft.brandId)) differ.push('brand');
  if (common.sizeId != null && Number(draft.sizeId) !== common.sizeId) differ.push('size');
  if (Boolean(draft.isAutoPriceDrop) !== Boolean(common.isAutoPriceDrop)
    || common.isAutoPriceDrop && Number(draft.minPriceForAutoPriceDrop) !== common.minPriceForAutoPriceDrop) differ.push('Smart Pricing');
  // The native client sends [0] for SOYO; the draft reader omits that sentinel.
  const sent = (common.shipping.classIds || []).filter(classId => classId > 0);
  if (Number(draft.payerId) !== common.shipping.payerId || sent.length !== draft.classIds.length
      || sent.some(classId => !draft.classIds.includes(classId))) differ.push('shipping');
  return differ;
}

function mercariDraftMatches(draft, common, expectedPhotos) {
  return !mercariDraftDifferences(draft, common, expectedPhotos).length;
}

// The draft Mercari should hold for this listing, brand included.
async function mercariExpected(listing, deadline) {
  const common = mercariCommon(await mercariPreparedListing(listing, deadline));
  applyMercariBrand(common, await mercariBrandSelection(listing, deadline));
  return common;
}

// Upload IDs are the evidence for the approved bytes and order. An unreadable
// ID, even in a READY draft with the right count, cannot prove a replacement.
function verifyMercariReplacement(draft, draftId, common, ids) {
  if (draft.itemId !== draftId) throw marketplaceError('Mercari did not return the approved replacement draft.', { code: 'rejected' });
  if (!Array.isArray(ids) || !ids.length || new Set(ids).size !== ids.length
      || ids.length !== draft.photo_ids.length || ids.some((id, i) =>
        typeof id !== 'string' || !/^[A-Za-z0-9_-]{1,120}$/.test(id) || draft.photo_ids[i] !== id)) {
    throw marketplaceError('Mercari could not verify the saved draft photos against the approved uploads.', { code: 'rejected' });
  }
  const mismatch = mercariDraftMismatch(draft, common, ids.length, 'The Mercari replacement draft changed');
  if (mismatch) throw Object.assign(mismatch, { code: 'rejected' });
  requireMercariReady(draft);
}

function mercariDraftMismatch(draft, common, expectedPhotos, lead) {
  const differ = mercariDraftDifferences(draft, common, expectedPhotos);
  if (!differ.length) return null;
  const soyo = differ.includes('shipping') && common.shipping.classIds?.some(id => id > 0) && !draft.classIds.length;
  const detail = soyo
    ? ' Mercari has it as ship-on-your-own with the seller paying, not the prepaid label Anteroom sent.'
    : '';
  return marketplaceError(`${lead} (${differ.join(', ')}).${detail} Nothing was listed. Check the draft and list again.`,
    { code: 'uncertain', marketplace_message: `draft differs: ${differ.join(', ')}` });
}

async function runMercariNative(msg, recovery = false) {
  const payload = { ...msg.payload, deadline: Date.now() + (msg.payload.action === 'delete_for_relist' ? DELETE_DEADLINE_MS : 120000) };
  const key = `native_operation_${payload.operation_id}`;
  const storeReceipt = async receipt => {
    const journal = (await chrome.storage.local.get(key))[key] || {};
    await chrome.storage.local.set({ [key]: { ...journal, ...receipt } });
  };
  mercariSession = null;
  // prepare -> writing (the draft mutation is in flight) -> written
  let stage = 'prepare';
  try {
    if (['publish', 'publish_relist'].includes(payload.action)) return await publishMercariDraft(payload, storeReceipt, recovery);
    if (payload.action === 'delete_for_relist') {
      if (recovery) return marketplaceFailure(new Error('Check whether the original Mercari listing is still live.'), false);
      const id = mercariDraftId(payload.draft_url);
      if (!id || payload.confirm !== true || !/^m\d{6,}$/.test(payload.listing_id)) return nativeRefusal('Confirm the original listing and replacement draft.');
      const common = await mercariExpected(payload.listing, payload.deadline);
      return await deleteMercari(payload.listing_id, payload.deadline, undefined, false, async () => {
        verifyMercariReplacement(await readMercariDraft(id, payload.deadline), id, common, payload.expected_photo_ids);
        stage = 'writing';
      }, payload.expected_account_id);
    }
    if (payload.action === 'update') return await updateMercariItem(payload, recovery);
    const replacement = payload.action === 'prepare_relist';
    if (payload.action !== 'save_draft' && !replacement) return null;
    let id = mercariDraftId(payload.draft_url);
    if (recovery) {
      if (!id) return marketplaceFailure(new Error('Mercari did not confirm a draft. Check your Mercari drafts before trying again.'), false);
      const draft = await readMercariDraft(id, payload.deadline);
      const common = await mercariExpected(payload.listing, payload.deadline);
      if (replacement) {
        verifyMercariReplacement(draft, id, common, payload.expected_photo_ids);
        return { ok: true, state: 'draft', draft_url: payload.draft_url, photo_ids: payload.expected_photo_ids };
      }
      if (!mercariDraftMatches(draft, common, payload.expected_photo_count)) {
        return marketplaceFailure(new Error('Mercari\'s listing does not match this revision. List again.'), false, { draft_url: payload.draft_url });
      }
      return { ok: true, state: 'draft', draft_url: payload.draft_url };
    }
    const session = await mercariCurrentSession(payload.deadline);
    const observedAccountId = assertExpectedAccount('mercari', session.user.userId, payload.expected_account_id);
    const listing = await mercariPreparedListing(payload.listing, payload.deadline);
    const common = mercariCommon(listing);
    applyMercariBrand(common, await mercariBrandSelection(payload.listing, payload.deadline));
    const photos = payload.photos || [];
    // Mercari replaces the image list on edit too; leaving it out clears the draft's photos.
    common.imageIds = await mercariUploadPhotos(msg.job_id, photos, payload.deadline);
    const expectedPhotos = photos.length;
    if (id) {
      stage = 'writing';
      const data = await mercariRequest(mercariOperation('editDraftItemMutation', { input: { id, common } }), { deadline: payload.deadline });
      stage = 'written';
      if (String(data.editDraftItem?.id || '') !== id) throw new Error('Mercari did not confirm the draft update. Check the draft before trying again.');
    } else {
      stage = 'writing';
      const data = await mercariRequest(mercariOperation('addDraftItemMutation', { input: { common } }), { deadline: payload.deadline });
      stage = 'written';
      id = String(data.addDraftItem?.item?.id || '');
      if (!/^[A-Za-z0-9_-]{1,80}$/.test(id)) throw new Error('Mercari did not confirm a new draft. Check your Mercari drafts before trying again.');
      payload.draft_url = `https://www.mercari.com/sell/draft/${id}/`;
    }
    await storeReceipt({ receipt_url: payload.draft_url, expected_photo_count: expectedPhotos,
      ...(replacement ? { expected_photo_ids: common.imageIds } : {}) });
    const draft = await readMercariDraft(id, payload.deadline);
    if (replacement) {
      verifyMercariReplacement(draft, id, common, common.imageIds);
      return { ok: true, state: 'draft', draft_url: payload.draft_url, photo_ids: common.imageIds, observedAccountId };
    }
    const mismatch = mercariDraftMismatch(draft, common, expectedPhotos, 'Mercari did not keep everything this listing sent');
    if (mismatch) throw mismatch;
    return { ok: true, state: 'draft', draft_url: payload.draft_url, observedAccountId };
  } catch (error) {
    // A draft mutation Mercari clearly refused wrote nothing.
    const safe = !recovery && (stage === 'prepare' || (stage === 'writing' && error.rejected === true));
    return marketplaceFailure(error, safe, { draft_url: payload.draft_url || null });
  }
}

const MERCARI_ACTION_LABELS = { categoryId: 'a category', conditionId: 'a condition', brandId: 'a brand', sizeId: 'a size',
  shipping: 'shipping', shippingClassIds: 'shipping', photos: 'photos', price: 'a price', name: 'a title', description: 'a description' };

function requireMercariReady(draft) {
  if (draft.status === 'DRAFT_ITEM_STATUS_READY') return;
  const fields = [...new Set(draft.actions_required)];
  throw marketplaceMissing('mercari', (fields.length ? fields : ['details']).map(field => ({ field,
    needs: MERCARI_ACTION_LABELS[field] || String(field).replace(/([a-z])([A-Z])/g, '$1 $2').toLowerCase() })),
  fields.length ? `draftItemActionsRequired: ${fields.join(', ')}` : String(draft.status || ''));
}

// Publishing lists an existing READY draft with one listDraftItemMutation and
// the draft ID. Seller-confirmed only, sent at most once, and never retried
// when the reply is lost. The draft is read back first and must hold what
// this revision sends: category, brand, size, the prepaid label and who pays.
// Mercari's own drafts page also sends a ``createListingInput`` built from its
// form; the draft alone has listed correctly, so that input is not rebuilt.
async function publishMercariDraft(payload, storeReceipt, recovery) {
  const id = mercariDraftId(payload.draft_url);
  if (!id) return marketplaceFailure(marketplaceError('Mercari did not confirm a listing to publish. List again.'), true);
  if (recovery) {
    const journal = (await chrome.storage.local.get(`native_operation_${payload.operation_id}`))[`native_operation_${payload.operation_id}`] || {};
    if (journal.listing_url) return { ok: true, state: 'published', draft_url: payload.draft_url, listing_url: journal.listing_url };
    return marketplaceFailure(new Error('Mercari did not confirm the listing. Check your Mercari listings before trying again.'), false, { draft_url: payload.draft_url });
  }
  if (payload.confirm !== true) return marketplaceFailure(marketplaceError('Confirm publishing on Mercari.'), true);
  let stage = 'prepare';
  try {
    const session = await mercariCurrentSession(payload.deadline);
    const observedAccountId = assertExpectedAccount('mercari', session.user.userId, payload.expected_account_id);
    const listing = await mercariPreparedListing(payload.listing, payload.deadline);
    const common = mercariCommon(listing);
    applyMercariBrand(common, await mercariBrandSelection(payload.listing, payload.deadline));
    const draft = await readMercariDraft(id, payload.deadline);
    if (payload.action === 'publish_relist') verifyMercariReplacement(draft, id, common, payload.expected_photo_ids);
    else {
      const mismatch = mercariDraftMismatch(draft, common, null, 'Mercari\'s draft does not match this revision');
      if (mismatch) throw Object.assign(mismatch, { code: 'rejected' });
      requireMercariReady(draft);
    }
    stage = 'publishing';
    const data = await mercariRequest(mercariOperation('listDraftItemMutation', { input: { draftItemId: id } }),
      { deadline: payload.deadline, resend: payload.action !== 'publish_relist' });
    stage = 'published';
    const itemId = String(data.listDraftItem || '');
    if (!/^m\d{6,}$/.test(itemId)) throw new Error('Mercari did not confirm the new listing. Check your Mercari listings before trying again.');
    const listingUrl = `https://www.mercari.com/us/item/${itemId}/`;
    await storeReceipt({ listing_url: listingUrl });
    return { ok: true, state: 'published', draft_url: payload.draft_url, listing_url: listingUrl, observedAccountId };
  } catch (error) {
    const safe = stage === 'prepare' || (stage === 'publishing' && error.rejected === true);
    return marketplaceFailure(error, safe, { draft_url: payload.draft_url });
  }
}

// Editing a listed item the way Mercari's /sell/edit/[itemId] page does
// (build r-v3.106.77): it reads the item with sellFetchItemsDetails, asks
// smartSalesFeeQuery for the selling fee on the item it is about to send, and
// sends the whole form as one editListing. The form drops empty values, so a
// field left out is cleared: every value starts from the live item and only
// what this revision changes replaces it. photoIds are Mercari's own photo
// IDs, derived from each live photo's image URL; ItemDetailPhoto does not
// expose an id field. This keeps the photos already on the listing.
const MERCARI_LIVE_ITEM_QUERY = `query sellFetchItemsDetails($itemId: String!) {
  item(id: $itemId) {
    itemId: id
    name
    description
    photos { imageUrl }
    status
    itemCondition { id }
    shippingPayer { id }
    price
    itemSize { id }
    brand { id }
    itemCategory { id }
    shippingClasses { id }
    shippingPackageWeight { weight unit }
    shippingPackageDimension { length width height unit }
    seller { id zipCode }
    isAutoPriceDrop
    minPriceForAutoPriceDrop
  }
}`;
const MERCARI_SMART_SALES_FEE_QUERY = `query smartSalesFeeQuery($input: SalesFeeInput) {
  smartSalesFee(input: $input) {
    version
    minPrice
    maxPrice
    promotionBannerText
    fees {
      message
      extraMessage
      calculatedFee
      faqId
      rate
      preDiscountRate
    }
  }
}`;
const MERCARI_LIVE_READ_WAITS_MS = [0, 1500, 3000];
const MERCARI_LIVE_LABELS = { name: 'title', description: 'description', price: 'price', categoryId: 'category',
  conditionId: 'condition', sizeId: 'size', brandId: 'brand', isAutoPriceDrop: 'Smart Pricing', minPriceForAutoPriceDrop: 'Smart Pricing',
  shippingPayerId: 'shipping', shippingClassIds: 'shipping', zipCode: 'ships-from ZIP', shippingPackageLength: 'package size',
  shippingPackageWidth: 'package size', shippingPackageHeight: 'package size', shippingDimensionUnit: 'package size',
  shippingPackageWeight: 'package weight', shippingWeightUnit: 'package weight' };

async function readMercariItem(id, deadline) {
  const data = await mercariRequest({ operationName: 'sellFetchItemsDetails', variables: { itemId: id }, query: MERCARI_LIVE_ITEM_QUERY },
    { deadline, retry: true });
  const item = data?.item;
  if (data != null && Object.hasOwn(data, 'item') && data.item === null) {
    throw Object.assign(marketplaceError('Mercari did not return this listing.', { code: 'schema_drift' }), { missing: true });
  }
  if (String(item?.itemId ?? '') !== id) throw marketplaceError('Mercari did not return this listing.', { code: 'schema_drift' });
  return item;
}

// Mercari's photo ID from a live photo object or URL, or from an uploaded
// photo ID. Draft uploads return IDs directly; live reads may carry either.
function mercariPhotoId(photo) {
  if (photo && typeof photo === 'object') {
    return mercariPhotoId(photo.id) || mercariPhotoId(photo.photoId)
      || mercariPhotoId(photo.imageUrl) || mercariPhotoId(photo.url);
  }
  const value = String(photo ?? '').trim();
  if (!value) return '';
  if (!/^(?:https?:)?\/\//i.test(value)) return /^[A-Za-z0-9_-]{1,120}$/.test(value) ? value : '';
  try {
    const url = new URL(value.startsWith('//') ? `https:${value}` : value);
    const name = decodeURIComponent(url.pathname.split('/').filter(Boolean).pop() || '');
    const id = name.replace(/\.[A-Za-z0-9]+$/, '');
    return /^[A-Za-z0-9_-]{1,120}$/.test(id) ? id : '';
  } catch {
    return '';
  }
}

function mercariPhotoIds(photos) {
  return (Array.isArray(photos) ? photos : []).map(mercariPhotoId).filter(Boolean);
}

// The edit form's values for the item as Mercari has it now.
function mercariLiveForm(item) {
  const dimension = item.shippingPackageDimension || {};
  const weight = item.shippingPackageWeight || {};
  const brandId = Number(item.brand?.id);
  return {
    id: String(item.itemId),
    photoIds: mercariPhotoIds(item.photos),
    name: item.name ?? '', description: item.description ?? '', price: Number(item.price) || 0,
    categoryId: Number(item.itemCategory?.id) || 0, conditionId: Number(item.itemCondition?.id) || 0,
    brandId: brandId > 0 ? brandId : null, sizeId: Number(item.itemSize?.id) || null,
    zipCode: item.seller?.zipCode || null, shippingPayerId: Number(item.shippingPayer?.id) || null,
    shippingClassIds: (item.shippingClasses || []).map(entry => Number(entry?.id)).filter(Number.isInteger),
    shippingPackageLength: Number(dimension.length) || null, shippingPackageWidth: Number(dimension.width) || null,
    shippingPackageHeight: Number(dimension.height) || null, shippingDimensionUnit: dimension.unit || null,
    shippingPackageWeight: Number(weight.weight) || null, shippingWeightUnit: weight.unit || null,
    isAutoPriceDrop: item.isAutoPriceDrop === true, minPriceForAutoPriceDrop: Number(item.minPriceForAutoPriceDrop) || 0,
  };
}

// What this revision sets, in the same fields. Undefined leaves the live value;
// a null brand clears it.
function mercariRevisionForm(common) {
  const shipping = common.shipping || {};
  const dimensions = shipping.dimensions || {};
  return {
    name: common.name, description: common.description, price: common.price, categoryId: common.categoryId,
    conditionId: common.conditionId, sizeId: common.sizeId,
    brandId: Object.hasOwn(common, 'brandId') ? (mercariBrandPresent(common.brandId) ? Number(common.brandId) : null) : undefined,
    isAutoPriceDrop: common.isAutoPriceDrop, minPriceForAutoPriceDrop: common.isAutoPriceDrop ? common.minPriceForAutoPriceDrop : undefined,
    shippingPayerId: shipping.payerId, shippingClassIds: shipping.classIds ?? undefined, zipCode: shipping.zipCode,
    ...(dimensions.length ? { shippingPackageLength: dimensions.length, shippingPackageWidth: dimensions.width,
      shippingPackageHeight: dimensions.height, shippingDimensionUnit: 'INCH' } : {}),
    ...(shipping.weight?.weight ? { shippingPackageWeight: shipping.weight.weight, shippingWeightUnit: 'OUNCE' } : {}),
  };
}

function mercariSame(key, a, b) {
  const empty = value => value == null || value === '' || value === 0 || value === false || (Array.isArray(value) && !value.length);
  if (empty(a) && empty(b)) return true;
  if (Array.isArray(a) || Array.isArray(b)) {
    const left = (a || []).map(Number).sort(), right = (b || []).map(Number).sort();
    return left.length === right.length && left.every((value, index) => value === right[index]);
  }
  if (key === 'name' || key === 'description') return marketplaceText(a) === marketplaceText(b);
  return String(a) === String(b) || (a !== '' && b !== '' && Number(a) === Number(b));
}

// The fields of ``wanted`` that differ from ``form``, by field.
function mercariLiveChanges(form, wanted, skip = []) {
  const changed = {};
  for (const [key, value] of Object.entries(wanted)) {
    if (value === undefined || skip.includes(key)) continue;
    if (!mercariSame(key, form[key], value)) changed[key] = value;
  }
  return changed;
}

// What Mercari holds differently from ``wanted``, as the seller names it.
// Photos are counted: their URLs are Mercari's own and may change.
function mercariLiveDifferences(form, wanted, photoCount = null) {
  const skip = ['id', 'photoIds', 'shippingDimensionUnit', 'shippingWeightUnit', ...(wanted.isAutoPriceDrop ? [] : ['minPriceForAutoPriceDrop'])];
  const labels = Object.keys(mercariLiveChanges(form, wanted, skip)).map(key => MERCARI_LIVE_LABELS[key] || key);
  if (photoCount != null && form.photoIds.length !== photoCount) labels.push('photos');
  return [...new Set(labels)];
}

// The edit form's own submit: empty values dropped (a zero category or
// condition kept), and ship-on-your-own sent as class 0 with no units.
function mercariEditInput(form, changed) {
  const merged = { ...form, ...changed };
  const soyo = merged.shippingClassIds?.[0] === 0;
  const input = {};
  for (const [key, value] of Object.entries({ ...merged, isShippingSoyo: soyo || !merged.shippingClassIds?.length })) {
    if ((key === 'categoryId' || key === 'conditionId') && value === 0) input[key] = 0;
    else if (value && !(Array.isArray(value) && !value.length)) input[key] = value;
  }
  if (soyo) {
    input.shippingClassIds = [0];
    delete input.shippingDimensionUnit;
    delete input.shippingWeightUnit;
  }
  return input;
}

// The input Mercari's edit page sends to smartSalesFeeQuery for the item it is
// about to update. Text fields stay out of the quote.
function mercariLiveFeeInput(itemId, input) {
  const { name, description, salesFee, ...sellItem } = input;
  const soyo = input.isShippingSoyo === true || !input.shippingClassIds?.length || input.shippingClassIds[0] === 0;
  return {
    input: {
      itemId,
      sellItem: {
        ...sellItem,
        shippingDeliveryType: soyo ? 'SOYO' : 'MERCARI',
      },
    },
  };
}

// Mercari's edit form puts the sum of its quoted fees into salesFee (cents).
function mercariSalesFee(data) {
  const quote = data?.smartSalesFee;
  if (!quote || typeof quote !== 'object' || Array.isArray(quote)) {
    throw marketplaceError('Mercari did not return its selling fee.', { code: 'schema_drift' });
  }
  const fees = quote.fees ?? [];
  if (!Array.isArray(fees)) throw marketplaceError('Mercari did not return its selling fee.', { code: 'schema_drift' });
  const total = fees.reduce((sum, row) => {
    const value = Number(row?.calculatedFee);
    return Number.isFinite(value) ? sum + value : sum;
  }, 0);
  const fee = Math.round(total);
  return fee === 0 ? 0 : fee;
}

// Seller-confirmed only, sent at most once. A lost reply is answered by
// reading the item, never by sending the edit again.
async function updateMercariItem(payload, recovery) {
  const id = String(payload.listing_id || '');
  if (!/^m\d{6,}$/.test(id)) return marketplaceFailure(marketplaceError('A Mercari listing link is required before updating.'), true);
  const listingUrl = `https://www.mercari.com/us/item/${id}/`;
  let stage = 'prepare';
  try {
    if (!recovery && payload.confirm !== true) throw marketplaceError('Confirm updating the live Mercari listing.');
    const listing = await mercariPreparedListing(payload.listing, payload.deadline);
    const common = mercariCommon(listing);
    applyMercariBrand(common, await mercariBrandSelection(payload.listing, payload.deadline));
    const wanted = mercariRevisionForm(common);
    const session = await mercariCurrentSession(payload.deadline);
    const observedAccountId = assertExpectedAccount('mercari', session.user.userId, payload.expected_account_id);
    const item = await readMercariItem(id, payload.deadline);
    if (String(item.seller?.id ?? '') !== observedAccountId) {
      throw marketplaceError('This Mercari listing belongs to another account. Nothing was changed.');
    }
    const form = mercariLiveForm(item);
    if (recovery) {
      const left = mercariLiveDifferences(form, wanted);
      if (!left.length) return { ok: true, state: 'published', listing_url: listingUrl, observedAccountId };
      return marketplaceFailure(marketplaceError(`Mercari has not confirmed the update (${left.join(', ')} still differ). Check the live listing.`,
        { code: 'uncertain', rejected: false }), false);
    }
    if (item.status !== 'on_sale') {
      throw marketplaceError(`This Mercari listing is not on sale${item.status ? ` (${item.status})` : ''}. Nothing was changed.`);
    }
    if (!form.photoIds.length) {
      throw marketplaceError('Mercari did not return this listing\'s photos, so nothing was changed. Check the listing on Mercari.', { code: 'schema_drift' });
    }
    const changed = mercariLiveChanges(form, wanted);
    if (!Object.keys(changed).length) return { ok: true, state: 'published', listing_url: listingUrl, observedAccountId };
    const input = mercariEditInput(form, changed);
    const fees = await mercariRequest({
      operationName: 'smartSalesFeeQuery',
      variables: mercariLiveFeeInput(id, input),
      query: MERCARI_SMART_SALES_FEE_QUERY,
    }, { deadline: payload.deadline, retry: true });
    input.salesFee = mercariSalesFee(fees);
    stage = 'writing';
    await mercariRequest(mercariOperation('editListing', { input }), { deadline: payload.deadline });
    stage = 'written';
    // The reply only names the item. Fresh reads decide the outcome.
    let differ = ['listing'];
    for (const wait of MERCARI_LIVE_READ_WAITS_MS) {
      if (wait) {
        if (Date.now() + wait > payload.deadline - 2000) break;
        await marketplaceSleep(wait);
      }
      differ = mercariLiveDifferences(mercariLiveForm(await readMercariItem(id, payload.deadline)), { ...form, ...changed }, form.photoIds.length);
      if (!differ.length) break;
    }
    if (differ.length) {
      throw marketplaceError(`Mercari did not keep this listing's ${differ.join(', ')}. Check the live listing.`,
        { code: 'uncertain', rejected: false, marketplace_message: `read back differs: ${differ.join(', ')}` });
    }
    return { ok: true, state: 'published', listing_url: listingUrl, observedAccountId };
  } catch (error) {
    const safe = !recovery && (stage === 'prepare' || (stage === 'writing' && error.rejected === true));
    return marketplaceFailure(error, safe);
  }
}
