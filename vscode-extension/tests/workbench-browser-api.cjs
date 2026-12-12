const { test } = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const path = require('node:path');
const { buildSync } = require('esbuild');
const output = buildSync({ entryPoints: [path.join(__dirname, '../src/webview/vscodeApi.ts')],
  bundle: true, write: false, platform: 'browser', format: 'cjs' }).outputFiles[0].text;
const tick = () => new Promise(resolve => setImmediate(resolve));
const overview = { type: 'overview', archives: [], searchQuery: '', status: { session_id: 'active-owner', source_db: 'tapl-local.db',
  active_run: { id: 'active', session_id: 'active-owner' }, plans: [], tasks: [], findings: [] } };
const run = { type: 'run', snapshot: { run: { id: 'past', session_id: 'past-owner', status: 'archived', source_db: 'tapl-peer.db' }, readonly: true } };
const records = { type: 'records', query: '50%_', scope: 'run', runId: 'past', source_db: 'tapl-peer.db', offset: 50, limit: 15,
  total: 65, records: [], runs: [], context: run.snapshot };
const reply = view => ({ type: 'view:update', locale: 'en', layout: 'auto', workspace: '/work', capabilities: { associativeMemory: true, discardRun: true }, view });

const historyKey = 'tapl.viewer.history.v1';

function harness(initial, { history, installed = false } = {}) {
  const calls = [], messages = [], pending = [], timers = new Map();
  const storage = () => { const data = new Map(); return { getItem: key => data.get(key) ?? null, setItem: (key, value) => data.set(key, value) }; };
  const localStorage = storage(), sessionStorage = storage();
  localStorage.setItem('tapl.viewer.workspace.v1', JSON.stringify('/work'));
  if (initial) sessionStorage.setItem('tapl.viewer.state.v1', JSON.stringify(initial));
  if (history) sessionStorage.setItem(historyKey, JSON.stringify(history));
  let api, timerId = 0;
  const context = vm.createContext({ module: { exports: {} }, Error, localStorage, sessionStorage, navigator: { language: 'en' },
    document: { visibilityState: 'visible', addEventListener() {}, removeEventListener() {} },
    MessageEvent: class { constructor(type, options) { this.type = type; this.data = options.data; } },
    window: { addEventListener() {}, removeEventListener() {}, setTimeout(fn) { timers.set(++timerId, fn); return timerId; }, clearTimeout(id) { timers.delete(id); }, dispatchEvent(event) {
      messages.push(event.data);
      if (event.data.view) api.setState({ view: event.data.view, workspace: event.data.workspace, capabilities: event.data.capabilities, locale: 'en', layout: 'auto' });
    } },
    fetch(url, options) { calls.push({ url, request: JSON.parse(options.body) }); return new Promise((resolve, reject) => pending.push({ resolve, reject })); }
  });
  if (installed) {
    const channel = 'a'.repeat(32);
    let receive;
    context.window.addEventListener = (type, fn) => { if (type === 'message') receive = fn; };
    context.document.querySelector = selector => ({ content: selector.includes('protocol') ? '1' : channel });
    context.acquireVsCodeApi = () => ({
      getState: () => initial, setState() {},
      postMessage({ message, requestId }) {
        calls.push({ request: message });
        pending.push({ resolve: payload => receive({ data: { type: 'viewer:response', channel, requestId, payload } }) });
      }
    });
  }
  vm.runInContext(output, context);
  api = context.module.exports.vscodeApi();
  api.subscribe?.(data => context.window.dispatchEvent({ data }));
  async function resolve(payload) {
    assert.ok(pending.length);
    pending.shift().resolve(installed ? payload : { ok: true, async json() { return payload; } });
    await tick(); await tick();
  }
  return { api, calls, messages, pending, timers, resolve, sessionStorage };
}

async function assertBackHistory(h, previous) {
  for (const view of [...previous].reverse()) {
    h.api.postMessage({ command: 'back' });
    const { request } = h.calls.at(-1);
    assert.equal(request.command, 'refresh');
    assert.equal(request.viewType, view.type);
    assert.equal(request.runId, view.runId ?? view.snapshot.run.id);
    assert.equal(request.source_db, records.source_db);
    assert.equal(request.offset, view.offset);
    await h.resolve(reply(view));
  }
  h.api.postMessage({ command: 'back' });
  assert.equal(h.calls.at(-1).request.command, 'ready');
}

for (const installed of [false, true]) {
  test(`${installed ? 'installed' : 'browser'} Viewer keeps only the latest 20 previous views`, async () => {
    const h = harness(undefined, { installed });
    h.api.postMessage({ command: 'ready' }); await h.resolve(reply(overview));
    const views = [];
    for (let i = 0; i < 12; i++) {
      const runId = `past-${i}`, source_db = records.source_db;
      const snapshot = { ...run.snapshot, run: { ...run.snapshot.run, id: runId } };
      views.push({ type: 'run', snapshot }, { ...records, runId, context: snapshot });
      h.api.postMessage({ command: 'openRun', runId, source_db }); await h.resolve(reply(views.at(-2)));
      h.api.postMessage({ command: 'records', scope: 'run', runId, source_db }); await h.resolve(reply(views.at(-1)));
    }
    const previous = views.slice(-21, -1);
    assert.deepEqual(JSON.parse(h.sessionStorage.getItem(historyKey)), installed ? null : previous);
    await assertBackHistory(h, previous);
  });
}

test('restoring history and opening the workspace chooser each retain only 20 previous views', async () => {
  for (const choose of [false, true]) {
    const history = Array.from({ length: choose ? 20 : 24 }, (_, offset) => ({ ...records, offset }));
    const h = harness({ workspace: '/work', view: run }, { history });
    h.api.postMessage({ command: 'ready' }); await h.resolve(reply(overview)); await h.resolve(reply(run));
    if (choose) h.api.postMessage({ command: 'chooseWorkspace' });
    await assertBackHistory(h, choose ? [...history.slice(1), run] : history.slice(-20));
  }
});

test('browser exact routes preserve source/page and active owner across refresh/back', async () => {
  const h = harness();
  h.api.postMessage({ command: 'ready' }); await h.resolve(reply(overview));
  h.api.setState({ ...h.api.getState(), workbench: { expanded: ['past'], custom: true } });
  h.api.postMessage({ command: 'openRun', runId: 'past', source_db: 'tapl-peer.db' }); await h.resolve(reply(run));
  assert.equal(h.api.getState().selectedSessionId, 'active-owner');
  assert.equal(h.api.getState().selectedSourceDb, 'tapl-local.db');
  assert.equal(h.api.getState().workbench.custom, true);
  h.api.postMessage({ command: 'refresh' });
  assert.equal(h.calls.at(-1).request.runId, 'past');
  assert.equal(h.calls.at(-1).request.source_db, 'tapl-peer.db');
  assert.equal(h.calls.at(-1).request.viewType, 'run');
  await h.resolve(reply(run));
  h.api.postMessage({ command: 'records', query: '50%_', scope: 'run', runId: 'past', source_db: 'tapl-peer.db', offset: 50, limit: 15 });
  await h.resolve(reply(records));
  h.api.postMessage({ command: 'refresh' });
  assert.deepEqual(h.calls.at(-1).request, { command: 'refresh', sessionId: 'active-owner', workspace: '/work', locale: 'en',
    viewType: 'records', query: '50%_', scope: 'run', runId: 'past', source_db: 'tapl-peer.db', offset: 50, limit: 15 });
  await h.resolve(reply(records));
  h.api.postMessage({ command: 'openSearchResult', itemId: 1, source_db: 'tapl-peer.db' });
  await h.resolve(reply({ type: 'searchItem', result: { id: 1, run_id: 'past', source_db: 'tapl-peer.db' }, context: run.snapshot }));
  h.api.postMessage({ command: 'back' });
  assert.equal(h.calls.at(-1).request.offset, 50);
  assert.equal(h.calls.at(-1).request.viewType, 'records');
  await h.resolve(reply(records));
  h.api.postMessage({ command: 'records' });
  assert.equal(h.calls.at(-1).request.source_db, undefined, 'all scope must not inherit selected source');
  await h.resolve(reply({ ...records, scope: 'all', runId: undefined, source_db: undefined, offset: 0 }));
  h.api.postMessage({ command: 'openRun', runId: 'local' });
  assert.equal(h.calls.at(-1).request.source_db, undefined, 'omitted exact-read selector means local history');
});

test('browser reload restores the exact record page rather than selecting its former session', async () => {
  const h = harness({ view: records, workspace: '/work', selectedSessionId: 'active-owner', selectedSourceDb: 'tapl-local.db' });
  h.api.postMessage({ command: 'ready' });
  await h.resolve(reply(overview));
  assert.equal(h.calls.at(-1).request.command, 'refresh');
  assert.equal(h.calls.at(-1).request.runId, 'past');
  assert.equal(h.calls.at(-1).request.source_db, 'tapl-peer.db');
  assert.equal(h.calls.at(-1).request.offset, 50);
  await h.resolve(reply(records));
  assert.equal(h.api.getState().view.type, 'records');
  assert.equal(h.api.getState().selectedSessionId, 'active-owner');
});

test('revision polling refreshes exact selectors and stale pages cannot overwrite navigation', async () => {
  const h = harness();
  h.api.postMessage({ command: 'ready' }); await h.resolve(reply(overview));
  h.api.postMessage({ command: 'records', query: '50%_', scope: 'run', runId: 'past', source_db: 'tapl-peer.db', offset: 50, limit: 15 });
  await h.resolve(reply(records));
  h.api.setPollingActive(true);
  const [timerId, poll] = [...h.timers.entries()][0]; h.timers.delete(timerId); poll();
  assert.equal(h.calls.at(-1).request.command, 'revision');
  await h.resolve({ type: 'revision', workspace: '/work', workspaceValid: true, revision: 'changed', message: '' });
  assert.equal(h.calls.at(-1).request.viewType, 'records');
  assert.equal(h.calls.at(-1).request.offset, 50);
  const stale = h.pending.shift();
  h.api.postMessage({ command: 'openRun', runId: 'past', source_db: 'tapl-peer.db' });
  await h.resolve(reply(run));
  stale.resolve({ ok: true, async json() { return reply(records); } });
  await tick(); await tick();
  assert.equal(h.api.getState().view.type, 'run');
  assert.equal(h.api.getState().selectedSessionId, 'active-owner');
  h.api.setPollingActive(false);
});

test('browser active selections and polls use exact RUN keys across mixed hosts', async () => {
  const h = harness();
  const claudeRun = { id: 'claude-run', session_id: 'claude-code:owner', source_db: 'tapl-shared.db', status: 'active' };
  const mixed = { ...overview, status: { ...overview.status, active_run: claudeRun, session_id: claudeRun.session_id,
    active_runs: [overview.status.active_run, claudeRun] } };
  h.api.postMessage({ command: 'ready' }); await h.resolve(reply(overview));
  h.api.postMessage({ command: 'refresh' });
  const stale = h.pending.shift();
  assert.equal(h.calls.at(-1).request.runId, 'active');
  assert.equal(h.calls.at(-1).request.source_db, 'tapl-local.db');
  h.api.postMessage({ command: 'selectRun', runId: claudeRun.id, sessionId: claudeRun.session_id, source_db: claudeRun.source_db });
  assert.equal(h.calls.at(-1).request.runId, claudeRun.id);
  assert.equal(h.calls.at(-1).request.source_db, claudeRun.source_db);
  assert.equal(h.calls.at(-1).request.sessionId, claudeRun.session_id);
  await h.resolve(reply(mixed));
  stale.resolve({ ok: true, async json() { return reply(overview); } }); await tick(); await tick();
  assert.equal(h.api.getState().view.status.active_run.id, claudeRun.id);
  h.api.postMessage({ command: 'refresh' });
  assert.equal(h.calls.at(-1).request.viewType, 'overview');
  assert.equal(h.calls.at(-1).request.runId, claudeRun.id);
  assert.equal(h.calls.at(-1).request.source_db, claudeRun.source_db);
  await h.resolve(reply(mixed));

  h.api.postMessage({ command: 'selectRun', sessionId: '' });
  assert.equal(h.calls.at(-1).request.runId, undefined);
  assert.equal(h.calls.at(-1).request.source_db, undefined);
  assert.equal(h.calls.at(-1).request.sessionId, '');
  await h.resolve(reply(overview));
});

test('workspace modal validation preserves the selected source, exact view and history until success', async () => {
  const h = harness({ workspace: '/work', selectedSessionId: 'active-owner', selectedSourceDb: 'tapl-local.db', view: records, locale: 'en', layout: 'auto' });
  const before = JSON.stringify(h.api.getState());
  h.api.postMessage({ command: 'selectWorkspace', workspace: '/invalid' });
  assert.equal(h.calls.at(-1).request.sessionId, undefined);
  assert.equal(h.calls.at(-1).request.source_db, undefined);
  assert.equal(JSON.stringify(h.api.getState()), before, 'validation leaves the current page untouched');
  await h.resolve({ ...reply({ type: 'workspace', workspace: '/invalid', message: 'No TAPL database' }), workspace: '' });
  assert.equal(h.messages.at(-1).type, 'workspace:result');
  assert.equal(h.messages.at(-1).ok, false);
  assert.equal(JSON.stringify(h.api.getState()), before);
  h.api.postMessage({ command: 'selectWorkspace', workspace: '/work' });
  await h.resolve(reply(overview));
  assert.equal(h.messages.at(-1).ok, true);
  assert.equal(JSON.stringify(h.api.getState()), before, 'same folder preserves exact record page');
  h.api.postMessage({ command: 'selectWorkspace', workspace: '/next' });
  await h.resolve({ ...reply(overview), workspace: '/next' });
  assert.equal(h.api.getState().workspace, '/next');
  assert.equal(h.api.getState().view.type, 'overview');
  assert.equal(h.messages.at(-1).type, 'workspace:result');
});

test('workspace transport failures stay inline and stale validation cannot replace newer navigation', async () => {
  const h = harness({ workspace: '/work', selectedSessionId: 'active-owner', view: run });
  const before = JSON.stringify(h.api.getState());
  h.api.postMessage({ command: 'selectWorkspace', workspace: '/invalid' });
  h.pending.shift().reject(new Error('Offline')); await tick(); await tick();
  assert.equal(h.messages.at(-1).type, 'workspace:result');
  assert.equal(h.messages.at(-1).message, 'Offline');
  assert.equal(JSON.stringify(h.api.getState()), before);
  h.api.postMessage({ command: 'selectWorkspace', workspace: '/other' });
  h.api.postMessage({ command: 'openRun', runId: 'newer', source_db: 'tapl-peer.db' });
  await h.resolve({ ...reply(overview), workspace: '/other' });
  assert.equal(h.api.getState().workspace, '/work');
  assert.equal(h.messages.at(-1).type, 'workspace:result');
  assert.equal(h.messages.at(-1).ok, false, 'invalidated latest selection settles its modal');
  await h.resolve(reply({ ...run, snapshot: { ...run.snapshot, run: { ...run.snapshot.run, id: 'newer' } } }));
  assert.equal(h.api.getState().view.snapshot.run.id, 'newer');
});

test('a revision predating folder validation cannot strand the modal or invalidate same-folder success', async () => {
  for (const revisionFirst of [true, false]) {
    const h = harness({ workspace: '/work', selectedSessionId: 'active-owner', selectedSourceDb: 'tapl-local.db', view: records });
    h.api.setPollingActive(true);
    const poll = [...h.timers.values()].at(-1); assert.ok(poll); poll(); await tick();
    assert.equal(h.calls.at(-1).request.command, 'revision');
    h.api.postMessage({ command: 'selectWorkspace', workspace: '/work' });
    const revision = h.pending.shift(), selection = h.pending.shift();
    const invalidRevision = { type: 'revision', workspace: '/work', revision: 'old', workspaceValid: false, message: 'Folder was temporarily unavailable' };
    const resolve = async (request, payload) => { request.resolve({ ok: true, async json() { return payload; } }); await tick(); await tick(); };
    if (revisionFirst) await resolve(revision, invalidRevision);
    await resolve(selection, reply(overview));
    if (!revisionFirst) await resolve(revision, invalidRevision);
    assert.equal(h.messages.at(-1).type, 'workspace:result');
    assert.equal(h.messages.at(-1).ok, true);
    assert.equal(h.api.getState().view.type, 'records');
    assert.equal(h.api.getState().workspace, '/work');
    assert.equal(h.api.getState().selectedSessionId, 'active-owner');
    assert.equal(h.messages.some(message => message.view?.type === 'workspace'), false);
  }
});
