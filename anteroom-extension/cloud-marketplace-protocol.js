/* The hosted page's data contracts: form reads, and the seller's relayed marketplace commands.
   No credentials or arbitrary URLs. Commands are only the ones the hosted API relays. */
(function () {
  const strings = new Set(['title', 'description', 'brand', 'condition', 'primaryColor', 'secondaryColor', 'size', 'sku', 'zipCode', 'category_path', 'department', 'package_dimensions_in']);
  const numbers = new Set(['price', 'cost', 'quantity', 'weight_oz']);
  const fieldKeys = new Set(['key', 'path', 'label', 'value', 'required', 'multi', 'selection_only', 'options', 'input_type',
    'inventory_groups', 'min_value', 'max_value', 'step', 'locked', 'option_values', 'clears', 'help', 'max_values', 'max_length',
    'options_source', 'on_form', 'option_groups', 'option_aliases', 'reveal', 'slot_labels', 'accept', 'section', 'width',
    'control_width', 'cascade', 'option_amounts', 'group', 'group_help', 'section_help', 'placeholder', 'prefix', 'suffix',
    'label_hidden', 'counter', 'presentation', 'option_help', 'category_specific']);
  function listing(value) {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
    const result = {};
    for (const [key, item] of Object.entries(value)) {
      if (strings.has(key)) {
        const max = key === 'description' ? 20000 : key === 'category_path' ? 1000 : 200;
        if (typeof item !== 'string' || item.length > max) return null;
      } else if (numbers.has(key)) {
        if (item !== null && (typeof item !== 'number' || !Number.isFinite(item) || item < 0 || item > 2147483647
          || (key === 'quantity' && (!Number.isInteger(item) || item < 1)))) return null;
      } else return null;
      result[key] = item;
    }
    return result;
  }
  function form(value) {
    if (value?.marketplace !== 'poshmark' || value.native !== true || !Array.isArray(value.fields) || value.fields.length > 100) return null;
    const fields = [];
    for (const field of value.fields) {
      if (!field || typeof field.key !== 'string' || field.key.length > 160 || typeof field.label !== 'string'
          || !/^(price|cost|direct_category_ids\.poshmark|marketplace_photos\.poshmark|poshmark_specifics\.[a-zA-Z0-9_.]+)$/.test(field.key)
          || /token|secret|cookie|password|authorization/i.test(field.key) || !Array.isArray(field.options)) return null;
      fields.push(Object.fromEntries(Object.entries(field).filter(([key]) => fieldKeys.has(key))));
    }
    const result = { marketplace: 'poshmark', native: true, known: value.known === true, page_labels: value.page_labels === true,
      category_id: String(value.category_id || ''), fields };
    try { return JSON.stringify(result).length <= 6_000_000 ? result : null; } catch { return null; }
  }
  // Marketplace commands the hosted API relays, approved and confirmed there and signed (background/cloud-approvals.js).
  const COMMANDS = new Set(['marketplace.execute', 'marketplace.result', 'marketplace.delete', 'job.cancel']);
  // The marketplaces the web reaches only through the seller's Chrome.
  const MARKETPLACES = new Set(['poshmark', 'mercari', 'depop']);
  // Named commands other than marketplace actions, each with exactly the inputs it takes:
  // a maximum string length, the set of values allowed, or the pattern a value must match.
  const READS = {
    'marketplace.sales_history': { marketplace: new Set(['depop', 'poshmark', 'mercari']), settled: 'order_ids', seller_region: new Set(['CA']) },
    'marketplace.buyer_inbox': { marketplace: new Set(['poshmark', 'mercari', 'depop', 'etsy']), seller_region: new Set(['CA']) },
    'marketplace.sessions': { seller_region: new Set(['CA']) },
    'marketplace.connect': { marketplace: MARKETPLACES, seller_region: new Set(['CA']) },
    // Inventory import: a page of the seller's own active listings, or one of them.
    'marketplace.import.page': { marketplace: MARKETPLACES, cursor: 300 },
    'marketplace.import.listing': { marketplace: MARKETPLACES, listing_id: /^[a-z0-9][a-z0-9-]{0,200}$/ },
  };
  const PROMOTION_COMMANDS = new Set([
    'marketplace.promotion_check',
    'marketplace.promote',
    'marketplace.promotion_result',
    'marketplace.like_events',
  ]);
  function promotion(value) {
    const p = value.payload;
    const id = /^[A-Za-z0-9-]{1,64}$/;
    const maxBytes = value.type === 'marketplace.promote' && p?.action === 'bundle_offer' ? 200000 : 10000;
    if (typeof value.job_id !== 'string' || !id.test(value.job_id) || p.job_id !== value.job_id || size(value) > maxBytes) return false;
    const ids = { poshmark: /^[a-f0-9]{24}$/, mercari: /^m\d{6,}$/, depop: /^[a-z0-9][a-z0-9-]{0,200}$/ };
    const cents = n => Number.isInteger(n) && n > 0 && n <= 2147483647;
    let keys = ['job_id', 'request_id', 'approval'];
    if (value.type === 'marketplace.promotion_result') {
      keys.push('action_id');
      if (!/^[A-Za-z0-9-]{6,64}$/.test(p.action_id || '')) return false;
    } else if (value.type === 'marketplace.like_events') {
      keys.push('marketplace');
      if (!['poshmark', 'depop'].includes(p.marketplace)) return false;
    } else if (value.type === 'marketplace.promote' && p.action === 'follow') {
      keys.push('marketplace', 'action', 'listing_id', 'action_id', 'confirm', 'follow_config');
      const cfg = p.follow_config;
      const cap = n => Number.isInteger(n) && n >= 0 && n <= 1000;
      if (p.marketplace !== 'poshmark' || p.listing_id !== '__account__' || p.confirm !== true
          || !/^[A-Za-z0-9-]{6,64}$/.test(p.action_id || '') || !plain(cfg)
          || typeof cfg.reciprocal_24h !== 'boolean' || typeof cfg.unsubscribe_live_shows !== 'boolean'
          || !cap(cfg.remaining_follow_cap) || !cap(cfg.new_active_sellers_cap) || !cap(cfg.unfollow_cap)
          || cfg.new_active_sellers_cap > cfg.remaining_follow_cap
          || Object.keys(cfg).length !== 5) return false;
    } else if (value.type === 'marketplace.promote' && p.action === 'share' && p.listing_id === '__account__') {
      keys.push('marketplace', 'action', 'listing_id', 'action_id', 'confirm', 'share_mode', 'max_shares');
      if (p.marketplace !== 'poshmark' || p.confirm !== true || p.share_mode !== 'community'
          || !/^[A-Za-z0-9-]{6,64}$/.test(p.action_id || '')) return false;
      if (Object.hasOwn(p, 'max_shares') && (!Number.isInteger(p.max_shares) || p.max_shares < 1 || p.max_shares > 500)) return false;
    } else if (value.type === 'marketplace.promote' && p.action === 'bundle_offer') {
      keys.push('marketplace', 'action', 'listing_id', 'action_id', 'confirm', 'price_cents', 'offer_price_cents',
        'floor_cents', 'shipping_discount_id', 'discount_percent', 'waterfall_step',
        'bundle_pause_minutes', 'bundle_min_items', 'bundle_comment', 'bundle_item_floors');
      if (p.marketplace !== 'poshmark' || typeof p.listing_id !== 'string' || !ids.poshmark.test(p.listing_id)
          || p.confirm !== true || !/^[A-Za-z0-9-]{6,64}$/.test(p.action_id || '')
          || !cents(p.price_cents) || !cents(p.offer_price_cents) || !cents(p.floor_cents)
          || p.offer_price_cents < p.floor_cents) return false;
      if (p.shipping_discount_id !== null && (typeof p.shipping_discount_id !== 'string' || !/^[A-Za-z0-9-]{1,40}$/.test(p.shipping_discount_id))) return false;
      if (Object.hasOwn(p, 'discount_percent') && (!Number.isInteger(p.discount_percent) || p.discount_percent < 1 || p.discount_percent > 99)) return false;
      if (Object.hasOwn(p, 'waterfall_step') && (!Number.isInteger(p.waterfall_step) || p.waterfall_step < 1 || p.waterfall_step > 5)) return false;
      if (Object.hasOwn(p, 'bundle_pause_minutes') && (!Number.isInteger(p.bundle_pause_minutes) || p.bundle_pause_minutes < 1 || p.bundle_pause_minutes > 1440)) return false;
      if (Object.hasOwn(p, 'bundle_min_items') && (!Number.isInteger(p.bundle_min_items) || p.bundle_min_items < 1 || p.bundle_min_items > 50)) return false;
      if (Object.hasOwn(p, 'bundle_comment') && (typeof p.bundle_comment !== 'string' || p.bundle_comment.length > 500)) return false;
      if (Object.hasOwn(p, 'bundle_item_floors')) {
        if (!plain(p.bundle_item_floors)) return false;
        const entries = Object.entries(p.bundle_item_floors);
        if (entries.length > 5000 || entries.some(([k, v]) => !ids.poshmark.test(k) || !cents(v))) return false;
      }
    } else {
      keys.push('marketplace', 'action', 'listing_id');
      if (!Object.hasOwn(ids, p.marketplace) || typeof p.listing_id !== 'string' || !ids[p.marketplace].test(p.listing_id)
          || !['share', 'offer'].includes(p.action) || (p.action === 'share' && p.marketplace !== 'poshmark')) return false;
      if (value.type === 'marketplace.promotion_check') {
        if (p.action === 'offer') {
          keys.push('discount_percent');
          if (!Number.isInteger(p.discount_percent) || p.discount_percent < 1 || p.discount_percent > 99) return false;
        }
      } else {
        keys.push('action_id', 'confirm', 'price_cents', 'offer_price_cents', 'floor_cents', 'shipping_discount_id', 'gap_ms');
        if (p.action === 'share') keys.push('share_modes', 'party_window');
        if (p.action === 'offer') keys.push('discount_percent', 'waterfall_step');
        if (p.confirm !== true || !/^[A-Za-z0-9-]{6,64}$/.test(p.action_id || '') || !cents(p.price_cents)) return false;
        if (p.action === 'offer' ? (!cents(p.offer_price_cents) || !cents(p.floor_cents) || p.offer_price_cents < p.floor_cents)
            : (p.offer_price_cents !== null || p.floor_cents !== null)) return false;
        if (p.shipping_discount_id !== null && (typeof p.shipping_discount_id !== 'string' || !/^[A-Za-z0-9-]{1,40}$/.test(p.shipping_discount_id))) return false;
        if (Object.hasOwn(p, 'gap_ms') && (p.action !== 'share' || !Number.isInteger(p.gap_ms) || p.gap_ms < 4000 || p.gap_ms > 30000)) return false;
        if (Object.hasOwn(p, 'share_modes') && (!Array.isArray(p.share_modes) || !p.share_modes.length || p.share_modes.length > 3
            || !p.share_modes.every(m => ['self', 'party', 'community'].includes(m)))) return false;
        if (Object.hasOwn(p, 'party_window') && p.party_window !== null
            && (typeof p.party_window !== 'string' || !/^\d{2}:\d{2}$/.test(p.party_window))) return false;
        if (Object.hasOwn(p, 'discount_percent') && (!Number.isInteger(p.discount_percent) || p.discount_percent < 1 || p.discount_percent > 99)) return false;
        if (Object.hasOwn(p, 'waterfall_step') && (!Number.isInteger(p.waterfall_step) || p.waterfall_step < 1 || p.waterfall_step > 5)) return false;
      }
    }
    return Object.keys(p).every(key => keys.includes(key));
  }
  const MIMES = new Set(['image/jpeg', 'image/png', 'image/webp']);
  function plain(value) { return Boolean(value) && typeof value === 'object' && !Array.isArray(value); }
  function size(value) { try { return JSON.stringify(value).length; } catch { return Infinity; } }
  function command(value) {
    if (!plain(value) || Object.keys(value).some(key => !['type', 'job_id', 'message_id', 'payload'].includes(key))) return null;
    const payload = value.payload;
    if (!/^[0-9a-f]{32}$/.test(value.message_id || '') || !plain(payload) || payload.request_id !== value.message_id) return null;
    // The hosted API's signed approval of the command, checked by the worker before it runs.
    if (Object.hasOwn(payload, 'approval') && (typeof payload.approval !== 'string' || payload.approval.length > 11000)) return null;
    if (PROMOTION_COMMANDS.has(value.type)) return promotion(value) ? value : null;
    if (value.type === 'marketplace.buyer_inbox.reply') {
      const p = value.payload;
      const fields = ['marketplace', 'action', 'listing_id', 'thread_id', 'message', 'confirm',
        'client_request_id', 'job_id', 'request_id', 'approval', 'seller_region'];
      return /^[A-Za-z0-9-]{1,64}$/.test(String(value.job_id || '')) && size(value) <= 10000
        && ['poshmark', 'mercari', 'depop', 'etsy'].includes(p.marketplace)
        && p.action === 'buyer_inbox_reply' && p.confirm === true
        && typeof p.thread_id === 'string' && p.thread_id.length > 0 && p.thread_id.length <= 256
        && ![...p.thread_id].some(ch => ch.charCodeAt(0) < 32)
        && typeof p.listing_id === 'string' && p.listing_id.length > 0 && p.listing_id.length <= 256
        && typeof p.message === 'string' && p.message.trim().length > 0 && p.message.length <= 4000
        && typeof p.client_request_id === 'string' && /^[A-Za-z0-9-]{1,64}$/.test(p.client_request_id)
        && (p.seller_region === undefined || (p.marketplace === 'poshmark' && p.seller_region === 'CA'))
        && Object.keys(p).every(key => fields.includes(key)) ? value : null;
    }
    if (value.type === 'marketplace.buyer_offer_action') {
      const p = value.payload;
      const fields = ['marketplace', 'action', 'decision', 'listing_id', 'thread_id', 'offer_id',
        'offer_message_id', 'offer_amount_cents', 'counter_amount_cents', 'currency', 'confirm',
        'client_request_id', 'job_id', 'request_id', 'approval', 'seller_region'];
      const cents = n => Number.isInteger(n) && n > 0 && n <= 100000000;
      return /^[A-Za-z0-9-]{1,64}$/.test(String(value.job_id || '')) && size(value) <= 10000
        && ['poshmark', 'mercari', 'depop', 'ebay'].includes(p.marketplace)
        && p.action === 'buyer_offer_action' && p.confirm === true
        && ['accept', 'decline', 'counter'].includes(p.decision)
        && typeof p.thread_id === 'string' && p.thread_id.length > 0 && p.thread_id.length <= 256
        && ![...p.thread_id].some(ch => ch.charCodeAt(0) < 32)
        && typeof p.offer_id === 'string' && p.offer_id.length > 0 && p.offer_id.length <= 256
        && ![...p.offer_id].some(ch => ch.charCodeAt(0) < 32)
        && typeof p.offer_message_id === 'string' && p.offer_message_id.length > 0 && p.offer_message_id.length <= 256
        && typeof p.listing_id === 'string' && p.listing_id.length > 0 && p.listing_id.length <= 256
        && cents(p.offer_amount_cents)
        && (p.decision === 'counter' ? cents(p.counter_amount_cents) : p.counter_amount_cents === undefined)
        && typeof p.currency === 'string' && /^[A-Z]{3}$/.test(p.currency)
        && typeof p.client_request_id === 'string' && /^[A-Za-z0-9-]{1,64}$/.test(p.client_request_id)
        && (p.seller_region === undefined || (p.marketplace === 'poshmark' && p.seller_region === 'CA'))
        && Object.keys(p).every(key => fields.includes(key)) ? value : null;
    }
    if (value.type === 'marketplace.form') {
      const fields = ['marketplace', 'listing', 'refresh', 'request_id', 'approval', 'check_relist_shipping'];
      return value.job_id === null && ['poshmark', 'depop'].includes(payload.marketplace)
        && payload.refresh === true && plain(payload.listing) && size(value) <= 200_000
        && (!Object.hasOwn(payload, 'check_relist_shipping')
          || (payload.marketplace === 'depop' && payload.check_relist_shipping === true))
        && Object.keys(payload).every(key => fields.includes(key)) ? value : null;
    }
    if (Object.hasOwn(READS, value.type)) {
      if (value.type === 'marketplace.sales_history' && (!Object.hasOwn(payload, 'marketplace') || !Object.hasOwn(payload, 'settled'))) return null;
      const inputs = READS[value.type];
      for (const [key, item] of Object.entries(payload)) {
        if (key === 'request_id' || key === 'approval' || (key === 'job_id' && item === null)) continue;
        if (!Object.hasOwn(inputs, key)) return null;
        const rule = inputs[key];
        if (rule === 'order_ids') {
          if (!Array.isArray(item) || item.length > 2000 || !item.every(id => typeof id === 'string' && /^[A-Za-z0-9-]{1,64}$/.test(id))) return null;
          continue;
        }
        if (typeof item !== 'string') return null;
        if (rule instanceof Set ? !rule.has(item) : rule instanceof RegExp ? !rule.test(item) : item.length > rule) return null;
      }
      return value.job_id === null ? value : null;
    }
    if (!COMMANDS.has(value.type) || !/^[A-Za-z0-9-]{1,64}$/.test(String(value.job_id || ''))
        || size(value) > 2_000_000) return null;
    if (value.type === 'job.cancel') return /^[A-Za-z0-9-]{1,64}$/.test(String(payload.job_id || '')) ? value : null;
    // Video is not part of the web app; a relayed List never carries one.
    if (!MARKETPLACES.has(payload.marketplace) || payload.video) return null;
    if (Object.hasOwn(payload, 'expected_account_id') && payload.expected_account_id != null &&
        (typeof payload.expected_account_id !== 'string' || !/^[A-Za-z0-9_-]{1,64}$/.test(payload.expected_account_id))) return null;
    if (value.type === 'marketplace.delete' && Object.hasOwn(payload, 'seller_region') &&
        (payload.marketplace !== 'poshmark' || payload.seller_region !== 'CA')) return null;
    return value;
  }
  function photos(value) {
    if (!Array.isArray(value) || value.length > 30) return null;
    let total = 0;
    for (const photo of value) {
      if (!plain(photo) || Object.keys(photo).some(key => !['id', 'mime_type', 'base64'].includes(key))
          || !/^[a-f0-9-]{1,64}$/i.test(photo.id || '') || !MIMES.has(photo.mime_type)
          || typeof photo.base64 !== 'string' || !/^[A-Za-z0-9+/]*={0,2}$/.test(photo.base64)) return null;
      total += photo.base64.length;
      if (photo.base64.length > 28_000_000 || total > 80_000_000) return null;
    }
    return value;
  }
  // The Bridge's own reply, forwarded to the hosted API, which records it.
  function reply(value) { return plain(value) && size(value) <= 1_000_000 ? value : null; }
  const protocol = { listing, form, command, photos, reply };
  if (typeof module !== 'undefined') module.exports = protocol;
  else globalThis.CloudMarketplaceProtocol = protocol;
})();
