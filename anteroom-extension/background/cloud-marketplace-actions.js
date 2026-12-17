// Named commands other than marketplace actions: read-only choices for the seller's
// editor and Connections, from their own marketplace sessions, and opening a sign-in page.
const CLOUD_READS = {
  'marketplace.sales_history': ({ marketplace, settled, seller_region }) => readMarketplaceOrderHistory(marketplace, settled, seller_region),
  'marketplace.buyer_inbox': ({ marketplace, seller_region }) => readMarketplaceBuyerInbox({ marketplace, seller_region }),
  // Settings → Connections: sign-in status only, never cookie or token values.
  'marketplace.sessions': async ({ seller_region }) => ({ sessions: await readExtensionSessions(undefined, seller_region) }),
  'marketplace.form': payload => new Promise(resolve => handleNativeMarketplaceForm({ payload }, resolve)),
  // The seller asked to sign in: open that marketplace's sign-in page in this Chrome, as the Mac does.
  'marketplace.connect': ({ marketplace, seller_region }) => new Promise(resolve => handleMarketplaceConnect({ payload: { marketplace, seller_region } }, resolve)),
  // Inventory import: the same reads the Mac's import makes, each listing checked against the signed-in account.
  // Their errors are the Bridge's own words, as the Mac shows them; nothing the marketplace said.
  'marketplace.import.page': async ({ marketplace, cursor }) => importReply(await readMarketplaceImportPage(marketplace, cursor ?? null)),
  'marketplace.import.listing': async ({ marketplace, listing_id }) => importReply(await readMarketplaceImportListing(marketplace, listing_id)),
};

function importReply(result) {
  return result.ok ? result : { ok: false, error: String(result.error || '').slice(0, 300), error_code: String(result.error_code || 'rejected').slice(0, 30) };
}

const CLOUD_READ_ERRORS = new Set(['signed_out', 'challenge', 'rate_limited', 'schema_drift', 'network']);

// Only fixed error codes go back: the marketplace's own words and headers stay in Chrome.
async function runCloudRead(command) {
  try {
    return { ok: true, ...await CLOUD_READS[command.type](command.payload) };
  } catch (error) {
    return { ok: false, error_code: CLOUD_READ_ERRORS.has(error?.code) ? error.code : 'network' };
  }
}

// Runs the seller's relayed marketplace command with the same handlers the Mac's
// socket uses, and returns the Bridge's reply instead of sending it to a socket.
// The hosted API approved the action; the handlers still check its confirmation.
async function runCloudMarketplaceCommand(command, photos) {
  if (Object.hasOwn(CLOUD_READS, command.type)) return runCloudRead(command);
  if (command.type === 'marketplace.like_events') return readMarketplaceLikes(command.payload);
  if (command.type === 'marketplace.buyer_inbox.reply') {
    try {
      return await replyMarketplaceBuyerInbox(command.payload || {});
    } catch (error) {
      return { ok: false, error_code: CLOUD_READ_ERRORS.has(error?.code) ? error.code : 'network' };
    }
  }
  if (command.type === 'marketplace.buyer_offer_action') {
    try {
      return await actMarketplaceBuyerOffer(command.payload || {});
    } catch (error) {
      return { ok: false, error_code: CLOUD_READ_ERRORS.has(error?.code) ? error.code : 'network' };
    }
  }
  if (['marketplace.promotion_check', 'marketplace.promote', 'marketplace.promotion_result'].includes(command.type)) {
    let result = null;
    await handleMarketplacePromotion(command, value => { result = value; });
    return result || { ok: false, error_code: 'network' };
  }
  const jobId = String(command.job_id);
  if (command.type === 'job.cancel') {
    await cancelNativeMarketplaceOperation(String(command.payload.job_id));
    return { ok: true };
  }
  if (photos.length) {
    relayedPhotos.set(jobId, new Map(photos.map(photo => [photo.id, { base64: photo.base64, mime_type: photo.mime_type }])));
  }
  let result = null;
  const reply = value => { result = value; };
  try {
    if (command.type === 'marketplace.delete') await handleMarketplaceDelete(command, reply);
    else await handleNativeMarketplaceMessage(command, reply);
  } finally {
    relayedPhotos.delete(jobId);
  }
  return result || marketplaceFailure(marketplaceError('The Bridge did not answer this action.'), false);
}
