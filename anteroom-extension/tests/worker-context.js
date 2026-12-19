// Load the MV3 service worker scripts into one VM context with a stubbed chrome API,
// the same way Chrome shares globals across importScripts().
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '..');

function stubApi() {
  return new Proxy(function stub() {}, {
    get: (_target, key) => (key === 'addListener' ? () => {} : stubApi()),
    apply: () => Promise.resolve({}),
  });
}

function loadWorker({ apiOrigin } = {}) {
  const alarms = [];
  const clearedAlarms = [];
  const alarmListeners = [];
  const messageListeners = [];
  const updateAvailableListeners = [];
  const storageAccess = [];
  const context = {
    ...(apiOrigin ? { STUDIO_API_ORIGIN: apiOrigin } : {}),
    console: { log() {}, error() {}, warn() {} },
    chrome: {
      alarms: {
        create(name, info) {
          alarms.push({ name, ...info });
        },
        clear(name) {
          clearedAlarms.push(name);
          return Promise.resolve(true);
        },
        onAlarm: {
          addListener(fn) {
            alarmListeners.push(fn);
          },
        },
      },
      runtime: {
        id: 'test-extension-id',
        onInstalled: { addListener() {} },
        onStartup: { addListener() {} },
        onUpdateAvailable: { addListener(fn) { updateAvailableListeners.push(fn); } },
        onMessage: { addListener(fn) { messageListeners.push(fn); } },
        getManifest: () => ({ version: '0.0.0' }),
        reload() {},
        sendMessage() { return Promise.resolve({}); },
        lastError: null,
      },
      storage: {
        local: {
          get: async () => ({}),
          set: async () => {},
          remove: async () => {},
          setAccessLevel: async (options) => { storageAccess.push(options); },
        },
      },
      tabs: stubApi(),
      windows: { getAll: async () => [{ id: 1, focused: true }] },
      declarativeNetRequest: { updateSessionRules: async () => {} },
      scripting: stubApi(),
      system: { display: stubApi() },
    },
    // Timers never fire: tests only call pure helpers, and the worker's
    // reconnect loop must not keep the test process alive.
    setTimeout: () => 0,
    clearTimeout: () => {},
    setInterval: () => 0,
    clearInterval: () => {},
    fetch: async () => ({ ok: false, json: async () => ({}) }),
    WebSocket: function WebSocket() {
      this.readyState = 0;
      this.close = () => { this.readyState = 3; };
    },
    URL,
    URLSearchParams,
    Blob,
    FormData,
    Response,
    Headers,
    AbortSignal,
    AbortController,
    atob,
    btoa,
    TextEncoder,
    crypto: globalThis.crypto,
  };
  context.WebSocket.CONNECTING = 0;
  context.WebSocket.OPEN = 1;
  context.WebSocket.CLOSING = 2;
  context.WebSocket.CLOSED = 3;
  context.self = context;
  context.importScripts = (...files) => {
    for (const file of files) {
      vm.runInContext(fs.readFileSync(path.join(ROOT, file), 'utf8'), context, { filename: file });
    }
  };
  context.__messageListeners = messageListeners;
  context.__updateAvailableListeners = updateAvailableListeners;
  context.__alarms = alarms;
  context.__clearedAlarms = clearedAlarms;
  context.__alarmListeners = alarmListeners;
  context.__storageAccess = storageAccess;
  vm.createContext(context);
  context.importScripts('background.js');
  // Retry pauses return at once; tests that count them replace this.
  context.marketplaceSleep = async () => {};
  return context;
}

/** A marketplace reply the way fetch() returns it. */
function reply(status, body, headers = {}) {
  const empty = body === undefined || body === null || [204, 205, 304].includes(status);
  const text = typeof body === 'string';
  return new Response(empty ? null : text ? body : JSON.stringify(body), { status,
    headers: { ...(empty || text ? {} : { 'content-type': 'application/json' }), ...headers } });
}

/** Call a worker function and return a plain value (VM arrays/objects have their own prototypes). */
function call(context, name, ...args) {
  context.__args = JSON.parse(JSON.stringify(args));
  const result = vm.runInContext(`${name}(...__args)`, context);
  return result === undefined ? undefined : JSON.parse(JSON.stringify(result));
}

module.exports = { loadWorker, call, reply };
