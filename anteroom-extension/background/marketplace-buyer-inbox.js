// Seller buyer inbox captures and confirmed replies. Reads return buyer messages
// and incoming offers to the server; nothing is logged. Replies are sent once,
// only with confirm:true, and never retried here.
const BUYER_INBOX_ERRORS = new Set(['signed_out', 'challenge', 'rate_limited', 'schema_drift', 'network', 'rejected']);
const BUYER_INBOX_TIMEOUT_MS = 60000;

function buyerInboxErrorCode(error) {
  return BUYER_INBOX_ERRORS.has(error?.code) ? error.code : 'network';
}

async function buyerInboxResult(work) {
  try {
    return { ok: true, ...await work() };
  } catch (error) {
    return { ok: false, error_code: buyerInboxErrorCode(error) };
  }
}

function buyerInboxTime(value) {
  if (value == null || value === '') return new Date().toISOString();
  if (typeof value === 'number') return new Date(value > 1e12 ? value : value * 1000).toISOString();
  const parsed = new Date(value);
  return Number.isFinite(parsed.getTime()) ? parsed.toISOString() : new Date().toISOString();
}

function buyerInboxCents(value) {
  if (value == null) return null;
  if (typeof value === 'object') {
    if (value.val != null) return buyerInboxCents(value.val);
    if (value.amount != null) return buyerInboxCents(value.amount);
    return null;
  }
  const clean = String(value).replace(/[$,\s]/g, '');
  if (!/^\d+(\.\d{1,2})?$/.test(clean)) return null;
  const cents = Math.round(Number(clean) * 100);
  return cents > 0 ? cents : null;
}

function buyerInboxList(value, keys) {
  if (Array.isArray(value)) return value;
  if (!value || typeof value !== 'object') return [];
  for (const key of keys) if (Array.isArray(value[key])) return value[key];
  for (const key of ['data', 'result', 'payload']) {
    if (value[key] && typeof value[key] === 'object') {
      const nested = buyerInboxList(value[key], keys);
      if (nested.length) return nested;
    }
  }
  return [];
}

function buyerInboxText(value, limit) {
  if (value == null) return null;
  const text = String(value).trim();
  return text ? text.slice(0, limit) : null;
}

function buyerInboxMessage(raw, index, marketplace) {
  if (!raw || typeof raw !== 'object') return null;
  const id = raw.id ?? raw.message_id ?? raw.messageId ?? raw.uuid ?? raw.conversation_message_id;
  if (id == null || !String(id)) return null;
  const amount = buyerInboxCents(raw.offer_amount ?? raw.offerAmount ?? raw.amount ?? raw.price ?? raw.offer?.amount);
  const kind = raw.kind === 'offer' || raw.type === 'offer' || amount != null ? 'offer' : 'message';
  const fromBuyer = typeof raw.from_buyer === 'boolean' ? raw.from_buyer
    : typeof raw.fromBuyer === 'boolean' ? raw.fromBuyer
      : raw.direction === 'seller' || raw.mine === true || raw.sender === 'seller' ? false : true;
  const currencyRaw = raw.currency || raw.currency_code || raw.offer?.currency_code || raw.price?.currency_code || 'USD';
  const currency = String(currencyRaw).toUpperCase();
  const message = {
    id: String(id).slice(0, 256),
    from_buyer: fromBuyer,
    kind,
    body: buyerInboxText(raw.body ?? raw.text ?? raw.content ?? raw.message ?? raw.message_body, 4000),
    unread: raw.unread === true || raw.read === false || (raw.unread_count > 0 && fromBuyer),
    created_at: buyerInboxTime(raw.created_at ?? raw.createdAt ?? raw.timestamp ?? raw.sent_at ?? raw.date),
  };
  if (kind === 'offer') {
    if (!amount || !/^[A-Z]{3}$/.test(currency)) return null;
    message.offer_amount_cents = amount;
    message.currency = currency;
  }
  return message;
}

function buyerInboxThreads(raw, marketplace) {
  const threads = buyerInboxList(raw, ['threads', 'conversations', 'chats', 'inbox']).map((item, index) => {
    if (!item || typeof item !== 'object') return null;
    const id = item.id ?? item.thread_id ?? item.conversation_id ?? item.conversationId ?? item.chat_id;
    if (id == null || !String(id)) return null;
    const other = item.buyer || item.other_user || item.otherUser || item.user || item.participant || {};
    const buyer = typeof other === 'string' ? other
      : other.username || other.handle || other.name || item.buyer_name || item.username || item.title;
    const listing = item.listing || item.item || item.post || item.product || {};
    const listingId = item.listing_id ?? item.listingId ?? item.item_id ?? item.itemId ?? item.post_id ?? item.postId ?? listing.id;
    const listingTitle = item.listing_title ?? item.listingTitle ?? listing.title ?? item.subject;
    const messages = buyerInboxList(item, ['messages', 'items'])
      .map((entry, messageIndex) => buyerInboxMessage(entry, messageIndex, marketplace))
      .filter(Boolean);
    return {
      id: String(id).slice(0, 256),
      buyer: buyerInboxText(buyer, 200),
      listing_id: listingId == null ? null : String(listingId).slice(0, 256),
      listing_title: buyerInboxText(listingTitle, 500),
      messages,
    };
  }).filter(thread => thread && thread.messages.length);
  const offers = buyerInboxList(raw, ['offers', 'incoming_offers', 'received_offers']).map(offer => {
    if (!offer || typeof offer !== 'object') return null;
    const listing = offer.listing || offer.item || offer.post || offer.product || {};
    const buyer = offer.buyer || offer.user || offer.from || {};
    const listingId = offer.listing_id ?? offer.listingId ?? offer.item_id ?? offer.post_id ?? listing.id;
    const offerId = offer.id ?? offer.offer_id ?? offer.offerId;
    const amount = buyerInboxCents(offer.offer_amount ?? offer.amount ?? offer.price ?? offer.value);
    if (!listingId || !offerId || !amount) return null;
    const currency = String(offer.currency || offer.currency_code || offer.price?.currency_code || 'USD').toUpperCase();
    if (!/^[A-Z]{3}$/.test(currency)) return null;
    const buyerName = typeof buyer === 'string' ? buyer : buyer.username || buyer.handle || buyer.name || null;
    return {
      id: `offer-${offerId}`.slice(0, 256),
      buyer: buyerInboxText(buyerName, 200),
      listing_id: String(listingId).slice(0, 256),
      listing_title: buyerInboxText(offer.listing_title ?? listing.title, 500),
      messages: [{
        id: `offer-${offerId}`.slice(0, 256),
        from_buyer: true,
        kind: 'offer',
        body: buyerInboxText(offer.message ?? offer.note, 4000),
        offer_amount_cents: amount,
        currency,
        unread: offer.unread === true || offer.read === false,
        created_at: buyerInboxTime(offer.created_at ?? offer.createdAt ?? offer.timestamp),
      }],
    };
  }).filter(Boolean);
  const seen = new Set();
  return [...threads, ...offers].filter(thread => {
    if (seen.has(thread.id)) return false;
    seen.add(thread.id);
    return true;
  }).slice(0, 200);
}

function buyerInboxEmbeddedState(html) {
  const patterns = [
    /<script[^>]+id=["']__NEXT_DATA__["'][^>]*>([\s\S]*?)<\/script>/i,
    /__INITIAL_STATE__\s*=\s*({[\s\S]*?});/,
    /window\.__APOLLO_STATE__\s*=\s*({[\s\S]*?});/,
  ];
  for (const pattern of patterns) {
    const match = pattern.exec(html);
    if (!match) continue;
    try { return JSON.parse(match[1]); } catch {}
  }
  return null;
}

async function readPoshmarkBuyerInbox(sellerRegion) {
  const origin = poshmarkOrigin(sellerRegion);
  const deadline = Date.now() + BUYER_INBOX_TIMEOUT_MS;
  const account = await poshmarkAccount(origin);
  const client = poshmarkClient(deadline, '', origin);
  const optional = async path => {
    try {
      return await client.call('GET', path, undefined, { step: 'buyer_inbox', what: 'buyer messages' });
    } catch (error) {
      if (error?.status === 404) return [];
      throw error;
    }
  };
  const [messages, offers] = await Promise.all([
    optional(`/vm-rest/messages?user_id=${account.user_id}`),
    optional(`/vm-rest/users/${account.user_id}/offers/received`),
  ]);
  return { threads: buyerInboxThreads({ threads: buyerInboxList(messages, ['threads', 'conversations', 'messages']), offers: buyerInboxList(offers, ['offers', 'incoming_offers', 'received_offers']) }, 'poshmark') };
}

async function readPageBuyerInbox(marketplace, url) {
  const deadline = Date.now() + BUYER_INBOX_TIMEOUT_MS;
  const { data } = await marketplaceFetch(url, {
    marketplace, step: 'buyer_inbox', expect: 'text', deadline,
    headers: { Accept: 'text/html,application/xhtml+xml' },
  });
  const state = buyerInboxEmbeddedState(typeof data === 'string' ? data : '');
  if (!state) throw marketplaceError(`${marketplaceLabel(marketplace)} returned a page Anteroom can't read.`, { code: 'schema_drift' });
  return { threads: buyerInboxThreads(state, marketplace) };
}

async function readMarketplaceBuyerInbox(payload = {}) {
  const marketplace = String(payload.marketplace || '');
  if (marketplace === 'poshmark') return await readPoshmarkBuyerInbox(payload.seller_region);
  if (marketplace === 'mercari') return await readPageBuyerInbox('mercari', 'https://www.mercari.com/messages/');
  if (marketplace === 'depop') return await readPageBuyerInbox('depop', 'https://www.depop.com/messages/');
  if (marketplace === 'etsy') return await readPageBuyerInbox('etsy', 'https://www.etsy.com/conversations');
  throw marketplaceError('Buyer inbox is not read from this marketplace in Chrome.', { code: 'rejected' });
}

async function replyMarketplaceBuyerInbox(payload = {}) {
  if (payload.confirm !== true) return { ok: false, error_code: 'rejected' };
  const marketplace = String(payload.marketplace || '');
  const threadId = String(payload.thread_id || '');
  const message = String(payload.message || '').trim();
  if (!threadId || !message || message.length > 4000) return { ok: false, error_code: 'rejected' };
  const deadline = Date.now() + BUYER_INBOX_TIMEOUT_MS;
  if (marketplace === 'poshmark') {
    const origin = poshmarkOrigin(payload.seller_region);
    const client = poshmarkClient(deadline, await poshmarkCsrf(deadline, origin), origin);
    const result = await client.call('POST', `/vm-rest/messages/${encodeURIComponent(threadId)}`, { body: message },
      { step: 'buyer_inbox_reply', what: 'the reply', retry: false });
    const externalId = result?.id ?? result?.message_id ?? null;
    return { ok: true, ...(externalId != null ? { external_message_id: String(externalId) } : {}) };
  }
  const endpoint = {
    mercari: `https://www.mercari.com/messages/${encodeURIComponent(threadId)}`,
    depop: `https://webapi.depop.com/api/v1/messages/${encodeURIComponent(threadId)}/`,
    etsy: `https://www.etsy.com/conversations/${encodeURIComponent(threadId)}/reply`,
  }[marketplace];
  if (!endpoint) return { ok: false, error_code: 'rejected' };
  const { data } = await marketplaceFetch(endpoint, {
    marketplace, step: 'buyer_inbox_reply', method: 'POST', retry: false, deadline,
    headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
    body: JSON.stringify({ message, body: message, text: message }),
  });
  const externalId = data?.id ?? data?.message_id ?? data?.data?.id ?? null;
  return { ok: true, ...(externalId != null ? { external_message_id: String(externalId) } : {}) };
}

async function actMarketplaceBuyerOffer(payload = {}) {
  if (payload.confirm !== true) return { ok: false, error_code: 'rejected' };
  const marketplace = String(payload.marketplace || '');
  const decision = String(payload.decision || '');
  const offerId = String(payload.offer_id || '');
  const currency = String(payload.currency || 'USD');
  if (!['poshmark', 'mercari', 'depop'].includes(marketplace)
      || !['accept', 'decline', 'counter'].includes(decision)
      || !offerId || offerId.length > 256
      || !/^[A-Z]{3}$/.test(currency)
      || (decision === 'counter' && (!Number.isInteger(payload.counter_amount_cents)
        || payload.counter_amount_cents <= 0 || payload.counter_amount_cents > 100000000))) {
    return { ok: false, error_code: 'rejected' };
  }
  const deadline = Date.now() + BUYER_INBOX_TIMEOUT_MS;
  if (marketplace === 'poshmark') {
    const origin = poshmarkOrigin(payload.seller_region);
    const client = poshmarkClient(deadline, await poshmarkCsrf(deadline, origin), origin);
    const body = decision === 'counter' ? {
      offer_amount: { val: (payload.counter_amount_cents / 100).toFixed(2), currency_code: currency },
    } : {};
    const result = await client.call('POST', `/vm-rest/offers/${encodeURIComponent(offerId)}/${decision}`, body,
      { step: 'buyer_offer_action', what: 'the offer response', retry: false });
    const receipt = result?.id ?? result?.offer_id ?? offerId;
    return { ok: true, external_receipt_id: String(receipt) };
  }
  const endpoint = {
    mercari: `https://www.mercari.com/v1/api/offers/${encodeURIComponent(offerId)}/${decision}`,
    depop: `https://webapi.depop.com/presentation/api/v1/offers/${encodeURIComponent(offerId)}/${decision}/`,
  }[marketplace];
  const body = {
    decision, action: decision, offer_amount_cents: payload.offer_amount_cents,
    ...(decision === 'counter' ? {
      counter_amount_cents: payload.counter_amount_cents,
      amount: (payload.counter_amount_cents / 100).toFixed(2), currency,
    } : {}),
  };
  const { data } = await marketplaceFetch(endpoint, {
    marketplace, step: 'buyer_offer_action', method: 'POST', retry: false, deadline,
    headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const receipt = data?.id ?? data?.offer_id ?? data?.data?.id ?? offerId;
  return { ok: true, external_receipt_id: String(receipt) };
}
