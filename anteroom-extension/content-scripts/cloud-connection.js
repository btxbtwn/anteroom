/* Narrow page-to-extension transport. Only connection, form reads, relayed commands, and cloud-session connect triggers. */
(function () {
  const ORIGIN = 'https://myanteroom.com';
  if (window !== window.top || location.origin !== ORIGIN) return;
  const RUNTIME_ID = typeof chrome !== 'undefined' && chrome.runtime?.id;
  if (!RUNTIME_ID || globalThis.__anteroomCloudConnectionId === RUNTIME_ID) return;
  globalThis.__anteroomCloudConnectionId = RUNTIME_ID;
  const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
  let accountId = null;
  let tornDown = false;
  function isContextInvalidated(err) {
    return !chrome.runtime?.id || /Extension context invalidated/i.test(String(err?.message || err || ''));
  }
  function teardown() {
    if (tornDown) return;
    tornDown = true;
    window.removeEventListener?.('message', onWindowMessage);
    chrome.runtime?.onMessage?.removeListener?.(onRuntimeMessage);
  }
  function onWindowMessage(event) {
    if (tornDown || !chrome.runtime?.id) { teardown(); return; }
    const data = event.data;
    if (event.source !== window || event.origin !== ORIGIN || !data || data.source !== 'anteroom-cloud' || data.version !== 1
        || !UUID.test(data.requestId || '') || !UUID.test(data.accountId || '')
        || !['status', 'connect', 'disconnect', 'poshmark_form', 'marketplace_command', 'cloud_session_connect', 'relay_token'].includes(data.action)) return;
    const relay = data.action === 'marketplace_command';
    const cloudSession = data.action === 'cloud_session_connect';
    const relayToken = data.action === 'relay_token';
    const keys = ['source', 'version', 'requestId', 'action', 'accountId',
      ...(data.action === 'connect' ? ['email'] : []),
      ...(cloudSession ? ['email', 'marketplace', 'uploadToken', 'sellerRegion'] : []),
      ...(relayToken ? ['token'] : []),
      ...(data.action === 'poshmark_form' ? ['listing'] : []),
      ...(relay ? ['command', 'photos'] : [])];
    if (Object.keys(data).some(key => !keys.includes(key))) return;
    if ((data.action === 'connect' || cloudSession) && (typeof data.email !== 'string' || data.email.length > 254)) return;
    if (cloudSession && (data.marketplace !== 'poshmark' || typeof data.uploadToken !== 'string'
        || data.uploadToken.length > 260 || (data.sellerRegion !== undefined && data.sellerRegion !== 'CA'))) return;
    if (relayToken && (typeof data.token !== 'string' || data.token.length > 260
        || !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.[A-Za-z0-9_-]{20,200}$/i.test(data.token)
        || data.token.slice(0, 36).toLowerCase() !== data.accountId.toLowerCase())) return;
    const listing = data.action === 'poshmark_form' ? CloudMarketplaceProtocol.listing(data.listing) : null;
    if (data.action === 'poshmark_form' && !listing) return;
    const command = relay ? CloudMarketplaceProtocol.command(data.command) : null;
    const photos = relay ? CloudMarketplaceProtocol.photos(data.photos) : null;
    // A command the Bridge will not take is refused out loud, so the hosted API stops waiting at once.
    if (relay && (!command || !photos)) { respond({ ok: false, error_code: 'invalid_input' }); return; }
    if (data.action === 'disconnect') {
      if (accountId === data.accountId) accountId = null;
    } else if (data.action !== 'poshmark_form' && !relay) accountId = data.accountId;
    const message = { type: 'cloud.connection', action: data.action, accountId: data.accountId,
      ...(data.action === 'connect' ? { email: data.email } : {}),
      ...(cloudSession ? { email: data.email, marketplace: data.marketplace, uploadToken: data.uploadToken, ...(data.sellerRegion === 'CA' ? { sellerRegion: 'CA' } : {}) } : {}),
      ...(relayToken ? { token: data.token } : {}),
      ...(listing ? { listing } : {}), ...(relay ? { command, photos } : {}) };
    if ((data.action === 'poshmark_form' || relay) && accountId !== data.accountId) {
      respond({ ok: false, error_code: 'account_changed' }); return;
    }
    function respond(result) {
      if (cloudSession) {
        window.postMessage({ source: 'anteroom-extension', version: 1, requestId: data.requestId, live: true,
          ok: result?.ok === true, state: result?.state === 'pending' ? 'pending' : 'unavailable',
          ...(typeof result?.error === 'string' ? { error: result.error.slice(0, 200) } : {}) }, ORIGIN);
        return;
      }
      if (relay) {
        // The Bridge's reply goes to the hosted API, which records what the marketplace did.
        const reply = result?.ok ? CloudMarketplaceProtocol.reply(result.reply) : null;
        const code = ['not_connected', 'invalid_input', 'account_changed'].includes(result?.error_code) ? result.error_code : 'unavailable';
        window.postMessage({ source: 'anteroom-extension', version: 1, requestId: data.requestId, live: true,
          ok: Boolean(reply), ...(reply ? { reply } : { error_code: code }) }, ORIGIN);
        return;
      }
      if (relayToken) {
        window.postMessage({ source: 'anteroom-extension', version: 1, requestId: data.requestId, live: true,
          ok: result?.ok === true, relay: result?.relay === true }, ORIGIN);
        return;
      }
      if (data.action === 'poshmark_form') {
        const changed = accountId !== data.accountId;
        const form = !changed && result?.ok ? CloudMarketplaceProtocol.form(result.form) : null;
        const code = changed ? 'account_changed' : ['not_connected', 'invalid_input', 'account_changed', 'busy', 'signed_out', 'challenge', 'rate_limited', 'schema_drift', 'network'].includes(result?.error_code) ? result.error_code : 'unavailable';
        window.postMessage({ source: 'anteroom-extension', version: 1, requestId: data.requestId, live: true,
          ok: Boolean(form), ...(form ? { form } : { error_code: code }) }, ORIGIN);
        return;
      }
      window.postMessage({ source: 'anteroom-extension', version: 1, requestId: data.requestId, live: true,
        ok: result?.ok === true, state: ['connected', 'disconnected', 'pending'].includes(result?.state) ? result.state : 'unavailable',
        extensionVersion: typeof result?.extensionVersion === 'string' ? result.extensionVersion.slice(0, 30) : '',
        supportedActions: Array.isArray(result?.supportedActions) ? result.supportedActions.filter(action => ['poshmark.form.read', 'marketplace.actions', 'marketplace.regions', 'marketplace.sessions', 'marketplace.sales_history', 'marketplace.promotions', 'marketplace.import', 'marketplace.form.read', 'marketplace.signed_commands', 'marketplace.cloud_connect', 'marketplace.buyer_inbox', 'marketplace.buyer_offer_actions'].includes(action)) : [],
        relay: result?.relay === true }, ORIGIN);
    }
    try {
      chrome.runtime.sendMessage(message).then(respond).catch(err => {
        if (isContextInvalidated(err)) teardown();
        else respond(null);
      });
    } catch (err) {
      if (isContextInvalidated(err)) teardown();
      else respond(null);
    }
  }
  function onRuntimeMessage(message, sender, respond) {
    if (tornDown || !chrome.runtime?.id) { teardown(); return; }
    if (sender.id === chrome.runtime.id && message?.type === 'cloud.connection.probe') {
      respond({ current: accountId !== null && message.accountId === accountId });
    } else if (sender.id === chrome.runtime.id && message?.type === 'cloud.session.settled') {
      window.postMessage({
        source: 'anteroom-extension',
        version: 1,
        event: 'cloud_session_settled',
        marketplace: typeof message.marketplace === 'string' ? message.marketplace : '',
        ok: message.ok === true,
        ...(message.cancelled ? { cancelled: true } : {}),
        ...(typeof message.error === 'string' ? { error: message.error.slice(0, 200) } : {}),
      }, ORIGIN);
    }
  }
  window.addEventListener('message', onWindowMessage);
  chrome.runtime.onMessage.addListener(onRuntimeMessage);
  window.postMessage({ source: 'anteroom-extension', version: 1, event: 'ready' }, ORIGIN);
})();
