const test = require('node:test');
const assert = require('node:assert/strict');
const { loadWorker, call } = require('./worker-context');

const worker = loadWorker();

test('reconnect alarm is registered for MV3 wakeups', () => {
  call(worker, 'ensureReconnectAlarm');
  const alarms = worker.__alarms.filter((alarm) => alarm.name === 'studio-reconnect');
  assert.ok(alarms.length >= 1);
  assert.equal(alarms[0].periodInMinutes, 0.5);
  assert.ok(worker.__alarmListeners.length >= 1);
});

test('ensureStudioConnection resets backoff and opens a socket when idle', async () => {
  const vm = require('node:vm');
  vm.runInContext('reconnectAttempt = 4; paired = false; ws = null;', worker);
  const result = JSON.parse(JSON.stringify(await vm.runInContext(
    "ensureStudioConnection({ resetBackoff: true })",
    worker,
  )));
  assert.equal(vm.runInContext('reconnectAttempt', worker), 0);
  assert.equal(result.ok, true);
  assert.equal(result.connecting, true);
  assert.ok(vm.runInContext('ws', worker));
});

// A worker that pairs and drops straight away used to reconnect every 500ms
// forever, so only a socket that stays up clears the backoff.
function openAndCloseWorkerSocket(worker, livedMs) {
  const vm = require('node:vm');
  vm.runInContext('sendIdent = async () => {}; sendPendingObservations = async () => {};', worker);
  vm.runInContext('ws = null; paired = false; reconnectTimer = null; socketOpenedAt = 0;', worker);
  const realNow = vm.runInContext('Date.now', worker);
  worker.__realNow = realNow;
  vm.runInContext('Date.now = () => 1000;', worker);
  vm.runInContext('connect()', worker);
  vm.runInContext('ws.onopen();', worker);
  vm.runInContext(`Date.now = () => ${1000 + livedMs};`, worker);
  vm.runInContext('ws.onclose({ code: 1006 });', worker);
  vm.runInContext('Date.now = __realNow', worker);
  return vm.runInContext('reconnectAttempt', worker);
}

test('a socket that drops at once keeps the retry backoff', () => {
  const vm = require('node:vm');
  vm.runInContext('reconnectAttempt = 3;', worker);
  assert.equal(openAndCloseWorkerSocket(worker, 200), 4);
});

test('a socket that stays up clears the retry backoff', () => {
  const vm = require('node:vm');
  vm.runInContext('reconnectAttempt = 3;', worker);
  // Reset on close, then the retry it schedules counts as the first one.
  assert.equal(openAndCloseWorkerSocket(worker, 20000), 1);
});

test('a refused duplicate copy stands down until the reconnect alarm', async () => {
  const vm = require('node:vm');
  const duplicate = { type: 'error', duplicate_bridge: true, message: 'Another copy of the Anteroom Bridge is loaded in Chrome.' };
  assert.equal(call(worker, 'isDuplicateCopyError', duplicate), true);
  assert.equal(call(worker, 'isDuplicateCopyError', { type: 'error', message: 'Another copy of the Anteroom Bridge is loaded in Chrome.' }), true);
  assert.equal(call(worker, 'isDuplicateCopyError', { type: 'error', message: 'Invalid pairing token' }), false);
  assert.equal(call(worker, 'isDuplicateCopyError', { type: 'connection.accepted' }), false);

  vm.runInContext('paired = true; duplicateBridge = false; ws = null;', worker);
  call(worker, 'standDownForDuplicateCopy');
  assert.equal(vm.runInContext('duplicateBridge', worker), true);
  assert.equal(vm.runInContext('paired', worker), false);

  // A quick retry here would restart the fight with the copy Studio is using.
  const quiet = JSON.parse(JSON.stringify(await vm.runInContext('ensureStudioConnection()', worker)));
  assert.equal(quiet.duplicateBridge, true);
  assert.equal(vm.runInContext('ws', worker), null);

  // The alarm is the one place that tries again.
  const retried = JSON.parse(JSON.stringify(await vm.runInContext('ensureStudioConnection({ fromAlarm: true })', worker)));
  assert.equal(retried.connecting, true);
  assert.equal(vm.runInContext('duplicateBridge', worker), false);
  assert.ok(vm.runInContext('ws', worker));
});

test('a paired socket clears the reconnect alarm and does not rearm it on the next tick', async () => {
  const vm = require('node:vm');
  const w = loadWorker();
  w.__alarms.length = 0;
  w.__clearedAlarms.length = 0;
  vm.runInContext('paired = true; ws = { readyState: WebSocket.OPEN };', w);
  const result = JSON.parse(JSON.stringify(await vm.runInContext('ensureStudioConnection()', w)));
  assert.equal(result.paired, true);
  assert.ok(w.__clearedAlarms.includes('studio-reconnect'));
  assert.equal(w.__alarms.filter(alarm => alarm.name === 'studio-reconnect').length, 0);
});

test('onUpdateAvailable reloads immediately when no native operation is running', () => {
  const vm = require('node:vm');
  const w = loadWorker();
  let reloads = 0;
  w.chrome.runtime.reload = () => { reloads += 1; };

  assert.equal(w.__updateAvailableListeners.length, 1);
  w.__updateAvailableListeners[0]({ version: '0.2.123' });

  assert.equal(reloads, 1);
  assert.equal(vm.runInContext('pendingExtensionUpdateVersion', w), null);
});

test('onUpdateAvailable defers reload while a native operation is running and reloads once idle', () => {
  const vm = require('node:vm');
  const w = loadWorker();
  let reloads = 0;
  const scheduled = [];
  w.chrome.runtime.reload = () => { reloads += 1; };
  w.setTimeout = (fn, ms) => {
    scheduled.push({ fn, ms });
    return scheduled.length;
  };

  const op = vm.runInContext("claimNativeOperation('mercari', 'op-1')", w);
  assert.ok(op);

  w.__updateAvailableListeners[0]({ version: '0.2.123' });
  assert.equal(reloads, 0);
  assert.equal(vm.runInContext('pendingExtensionUpdateVersion', w), '0.2.123');
  assert.equal(scheduled.length, 0);

  // Releasing the operation schedules a short grace delay so replies flush before reload.
  vm.runInContext("releaseNativeOperation(nativeOperations.get('mercari'))", w);
  assert.equal(reloads, 0);
  assert.equal(scheduled.length, 1);

  // If another operation starts before the grace timer fires, reload stays deferred.
  vm.runInContext("claimNativeOperation('poshmark', 'op-2')", w);
  scheduled[0].fn();
  assert.equal(reloads, 0);
  assert.equal(vm.runInContext('pendingExtensionUpdateVersion', w), '0.2.123');

  // Releasing the second operation and letting the grace timer fire reloads the extension.
  vm.runInContext("releaseNativeOperation(nativeOperations.get('poshmark'))", w);
  assert.equal(scheduled.length, 2);
  scheduled[1].fn();
  assert.equal(reloads, 1);
  assert.equal(vm.runInContext('pendingExtensionUpdateVersion', w), null);
});

test('reconnect alarm applies a deferred extension update when idle', () => {
  const vm = require('node:vm');
  const w = loadWorker();
  let reloads = 0;
  w.chrome.runtime.reload = () => { reloads += 1; };

  vm.runInContext("claimNativeOperation('mercari', 'op-3')", w);
  w.__updateAvailableListeners[0]({ version: '0.2.123' });
  assert.equal(reloads, 0);

  // Still busy when the alarm fires: stays deferred.
  w.__alarmListeners.forEach((fn) => fn({ name: 'studio-reconnect' }));
  assert.equal(reloads, 0);

  // Once idle, the next reconnect alarm applies the pending update.
  vm.runInContext("nativeOperations.clear()", w);
  w.__alarmListeners.forEach((fn) => fn({ name: 'studio-reconnect' }));
  assert.equal(reloads, 1);
});

test('onUpdateAvailable defers during in-flight bridge requests and alarm respects the grace timer', () => {
  const vm = require('node:vm');
  const w = loadWorker();
  let reloads = 0;
  const scheduled = [];
  w.chrome.runtime.reload = () => { reloads += 1; };
  w.setTimeout = (fn, ms) => {
    scheduled.push({ fn, ms });
    return scheduled.length;
  };

  vm.runInContext('beginBridgeRequest()', w);
  w.__updateAvailableListeners[0]({ version: '0.2.123' });
  assert.equal(reloads, 0);
  assert.equal(scheduled.length, 0);

  // Finishing the request schedules the grace timer so replies can flush.
  vm.runInContext('endBridgeRequest()', w);
  assert.equal(reloads, 0);
  assert.equal(scheduled.length, 1);

  // Reconnect alarm firing during the grace window must not preempt the timer.
  w.__alarmListeners.forEach((fn) => fn({ name: 'studio-reconnect' }));
  assert.equal(reloads, 0);

  // Letting the grace timer fire applies the update.
  scheduled[0].fn();
  assert.equal(reloads, 1);
  assert.equal(vm.runInContext('pendingExtensionUpdateVersion', w), null);
});
