const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');
const root = path.resolve(__dirname, '..');
const source = file => fs.readFileSync(path.join(root, file), 'utf8');
function slice(file, start, end, exported = '') {
  const text = source(file), a = text.indexOf(start), b = text.indexOf(end, a + start.length);
  assert(a >= 0 && b > a, `fixture boundaries: ${file}`);
  return ts.transpileModule(text.slice(a, b) + exported, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS } }).outputText;
}
const ref = current => ({ current });
const settle = async () => { for (let i = 0; i < 12; i++) await Promise.resolve(); };
function network() {
  const requests = [];
  return { requests, fetch: (url, options = {}) => new Promise((resolve, reject) => requests.push({ url, signal: options.signal, resolve: data => resolve({ ok: true, json: async () => data }), reject })) };
}
function timers() {
  const pending = new Map(); let id = 0;
  return { pending, setTimeout: (fn, delay) => { pending.set(++id, { fn, delay }); return id; }, clearTimeout: id => pending.delete(id), run(maxDelay = Infinity) {
    for (const [key, timer] of [...pending]) {
      if (timer.delay <= maxDelay) { pending.delete(key); timer.fn(); }
    }
  } };
}

module.exports = async function workspaceBackground() {
  const api = 'components/ApiRequests.tsx', library = 'components/views/AssetCatalogView.tsx';
  const apiCode = slice(api, '  const refresh = useCallback', '  useEffect(() => {', '\nexports.refresh=refresh;exports.scheduleRefresh=scheduleRefresh;');
  const net = network(), clock = timers(), commits = [];
  const apiContext = { exports: {}, ...net, ...clock, AbortController, Date, document: { hidden: false }, foreground: true, foregroundRef: ref(true), keyRef: ref('q=first'), flight: ref(null), flightKey: ref(''), changedDuringRead: ref(false), confirmed: ref({ key: '', at: 0 }), queueRefresh: ref(null), timer: ref(null), loadingShape: ref({}), useCallback: fn => fn, setRefreshing() {}, setResult: value => commits.push(value), setError() {}, setBlocked() {}, setCheckedAt() {} };
  vm.runInNewContext(apiCode, apiContext);
  apiContext.exports.scheduleRefresh(0, true); clock.run(1000);
  for (let i = 0; i < 20; i++) apiContext.exports.scheduleRefresh();
  assert.equal([...clock.pending.values()].filter(timer => timer.delay < 1000).length, 1); clock.run(1000);
  assert.equal(net.requests.length, 1, 'live events share the current query');
  assert(!net.requests[0].signal.aborted, 'a slow valid query must not be restarted');
  const payload = { code: 0, data: { logs: [], endpoints: [] } };
  net.requests[0].resolve(payload); await settle();
  assert.equal(commits.length, 1); assert.equal(clock.pending.size, 1, 'changes during the read leave one trailing refresh');
  clock.run(1000); assert.equal(net.requests.length, 2);
  apiContext.keyRef.current = 'q=second';
  apiContext.exports.scheduleRefresh(0, true); clock.run(1000);
  assert(net.requests[1].signal.aborted); assert.equal(net.requests.length, 3);
  const current = apiContext.flight.current;
  net.requests[1].resolve(payload); await settle();
  assert.equal(commits.length, 1); assert.equal(apiContext.flight.current, current, 'old finally cannot unlock the new filter');
  net.requests[2].resolve(payload); await settle(); assert.equal(commits.at(-1).key, 'q=second');
  const deniedNet = network(), accessStates = [];
  const accessContext = { ...apiContext, exports: {}, flight: ref(null), confirmed: ref({key:'old',at:1}),
    fetch: async () => ({status:403}), setBlocked: state => accessStates.push(state), setResult() {} };
  vm.runInNewContext(apiCode, accessContext);
  await accessContext.exports.refresh();
  assert.equal(accessContext.confirmed.current.at, 0);
  accessContext.fetch = deniedNet.fetch;
  const retry = accessContext.exports.refresh();
  deniedNet.requests[0].resolve(payload); await retry;
  assert.deepEqual(accessStates, [true, false], 'a successful authorized retry restores the log view');
  const transient = [503, 200], recoveredStates = [];
  const busyContext = { ...apiContext, exports: {}, flight: ref(null), changedDuringRead: ref(false),
    fetch: async () => { const status = transient.shift(); return {status, ok: status === 200, json: async () => payload}; },
    setResult: value => recoveredStates.push(value) };
  vm.runInNewContext(apiCode, busyContext);
  const busyRetry = busyContext.exports.refresh();
  await settle(); clock.run(2_000); await busyRetry;
  assert.equal(recoveredStates.length, 1); assert.equal(transient.length, 0);
  const proxyErrors = [];
  busyContext.fetch = async () => ({status: 502, ok: false, json: async () => { throw new SyntaxError('HTML'); }});
  busyContext.setError = value => proxyErrors.push(value);
  const failedRetry = busyContext.exports.refresh();
  await settle(); clock.run(2_000); await failedRetry;
  assert.match(proxyErrors.at(-1), /暂时无法读取/);
  const cleanups = [];
  apiContext.useEffect = fn => cleanups.push(fn()); apiContext.filterKey = 'q=second';
  vm.runInNewContext(slice(api, '  useEffect(() => {\n    if (foreground)', '  useEffect(() => {'), apiContext);
  apiContext.exports.scheduleRefresh(0, true); clock.run(1000);
  apiContext.foregroundRef.current = false; cleanups.pop()();
  assert(net.requests.at(-1).signal.aborted); assert(![...clock.pending.values()].some(timer => timer.delay < 1000));
  net.requests.at(-1).resolve(payload); await settle(); assert.equal(commits.length, 2);
  apiContext.exports.scheduleRefresh(); await apiContext.exports.refresh(); assert.equal(net.requests.length, 4);
  const lastVisible = commits.at(-1), lastCheck = apiContext.confirmed.current.at;
  apiContext.foreground = false;
  vm.runInNewContext(slice(api, '  useEffect(() => {\n    if (foreground)', '  useEffect(() => {'), apiContext);
  assert.equal(commits.at(-1), lastVisible, 'leaving preserves the authorized result for the same filter');
  assert.equal(apiContext.confirmed.current.at, lastCheck, 'last successful read remains available on return');
  apiContext.foreground = true;
  apiContext.foregroundRef.current = true;
  vm.runInNewContext(slice(api, '  useEffect(() => {\n    if (foreground)', '  useEffect(() => {'), apiContext);
  assert(![...clock.pending.values()].some(timer => timer.delay < 1000), 'returning to a fresh log page does not reload');
  console.log('PASS live logs preserve their current page and cancel hidden or outdated reads');

  const pageContext = { exports: {}, URLSearchParams };
  vm.runInNewContext(slice(api, 'function sameLogPage', 'function Method', '\nexports.same=sameLogPage;'), pageContext);
  const same = pageContext.exports.same;
  assert(same('rPage=2&rAnchor=80', 'rSort=status&rDir=asc&rPage=2&rAnchor=80'));
  assert(same('rPage=2&rAnchor=80&heatmap=0', 'rPage=2&rAnchor=80'));
  for (const next of ['rQ=other', 'rPeriod=30d', 'rStatus=5xx', 'rPage=3&rAnchor=80', 'rPage=2&rAnchor=81']) {
    assert(!same('rPage=2&rAnchor=80', next));
  }
  const timeoutNet = network(), timeoutClock = timers(), errors = [], spins = [], snapshots = [];
  const timeoutContext = { ...apiContext, ...timeoutNet, ...timeoutClock, exports: {},
    foregroundRef:ref(true), flight:ref(null), changedDuringRead:ref(false), document:{hidden:false},
    setError: value=>errors.push(value), setRefreshing: value=>spins.push(value), setResult: value=>snapshots.push(value) };
  vm.runInNewContext(apiCode, timeoutContext);
  const timedOut = timeoutContext.exports.refresh();
  timeoutClock.run();
  assert(timeoutNet.requests[0].signal.aborted);
  timeoutNet.requests[0].reject(new Error('abort'));
  await timedOut;
  assert.match(errors.at(-1), /超时/); assert.equal(spins.at(-1), false);
  const recovered = timeoutContext.exports.refresh();
  timeoutNet.requests[1].resolve(payload); await recovered;
  assert.equal(snapshots.length,1); assert.equal(errors.at(-1),''); assert.equal(timeoutClock.pending.size,0);
  console.log('PASS only sort retains the current log page, stalled reads time out and a retry recovers');

  const streams = [], intervals = new Map(), connections = [], streamCleanups = [];
  class EventSource { constructor() { this.listeners = {}; this.closed = false; streams.push(this); } addEventListener(key, fn) { this.listeners[key] = fn; } close() { this.closed = true; } }
  Object.assign(apiContext, { foreground: true, foregroundRef: ref(true), live: true, blocked: false, hasSuccessfulRead: false, EventSource, setConnection: value => connections.push(value), setInterval: fn => { intervals.set(1, fn); return 1; }, clearInterval: id => intervals.delete(id), useEffect: fn => streamCleanups.push(fn()) });
  const streamCode = slice(api, '  useEffect(() => {\n    if (!foreground || !live', '  useEffect(() => () =>');
  vm.runInNewContext(streamCode, apiContext); assert.equal(streams.length, 0, 'first snapshot precedes live connection');
  apiContext.hasSuccessfulRead = true;
  vm.runInNewContext(streamCode, apiContext); assert.equal(streams.length, 1); assert.equal(intervals.size, 1);
  streamCleanups.pop()(); assert(streams[0].closed); assert.equal(intervals.size, 0);
  const connectionCount = connections.length, requestCount = net.requests.length;
  streams[0].onopen(); streams[0].onerror(); streams[0].listeners.change();
  assert.equal(connections.length, connectionCount); assert.equal(net.requests.length, requestCount);
  apiContext.foreground = false; vm.runInNewContext(streamCode, apiContext); assert.equal(streams.length, 1); assert.equal(connections.at(-1), 'paused');
  console.log('PASS cached request-log pages close SSE and fallback polling while hidden');

  let active = true, visible = true, installed = false, release;
  const documentEvents = new Map(), windowEvents = new Map();
  const hookContext = { exports: {}, require: name => name === 'react' ? { useState: () => [visible, value => { visible = value; }], useEffect: fn => { if (!installed) { installed = true; release = fn(); } } } : { useWorkspaceActive: () => active }, document: { hidden: false, addEventListener: (key, fn) => documentEvents.set(key, fn), removeEventListener: key => documentEvents.delete(key) }, window: { addEventListener: (key, fn) => windowEvents.set(key, fn), removeEventListener: key => windowEvents.delete(key) } };
  vm.runInNewContext(ts.transpileModule(source('lib/useWorkspaceForeground.ts'), { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS } }).outputText, hookContext);
  assert(hookContext.exports.useWorkspaceForeground()); active = false; assert(!hookContext.exports.useWorkspaceForeground()); active = true;
  hookContext.document.hidden = true; documentEvents.get('visibilitychange')(); assert(!hookContext.exports.useWorkspaceForeground());
  hookContext.document.hidden = false; windowEvents.get('pageshow')(); assert(hookContext.exports.useWorkspaceForeground());
  release(); assert.equal(documentEvents.size + windowEvents.size, 0);
  console.log('PASS common foreground hook follows workspace, document and BFCache visibility and cleans up');

  const workspace = source('components/RecordsApp.tsx');
  assert(!workspace.includes('reloadActivities'));
  assert(!source('lib/workspaceBootstrap.ts').includes('/api/activities'));
  assert(workspace.includes('<ApiRequests key={`${user.id}:${sessionCsrf}`}'));
  console.log('PASS logs open the admin request dashboard without loading retired activity panels');

  const assetNet=network(),assetCommits=[],assetCleanups=[];
  const materialExports={}; vm.runInNewContext(ts.transpileModule(source('lib/materialRead.ts'),{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.CommonJS}}).outputText,{exports:materialExports,fetch:assetNet.fetch,AbortController,DOMException,setTimeout,clearTimeout,Error,TypeError});
  const assets={exports:{},...assetNet,readMaterialResponse:materialExports.readMaterialResponse,AbortController,URLSearchParams,Date,document:{hidden:false},foreground:true,foregroundRef:ref(true),readKey:'stock|US',current:ref('stock|US'),type:'stock',market:'US',query:'',page:1,removed:false,review:false,searchPending:false,tick:0,seenTick:ref(0),pageCache:ref(new Map()),pendingMaterialCatalog(){},cacheEpoch:ref(0),ownerId:'fixture-owner',marketCountCache:ref(new Map()),setListing:data=>assetCommits.push(data),setLoadedKey(){},setLoadingKey(){},setError(){},setSelection(){},useEffect:fn=>assetCleanups.push(fn())};
  const effect=slice(library,'  useEffect(() => {\n    if (!foreground) return;\n    if (searchPending) return;','  useLayoutEffect(() => {\n    if (pending) return;');
  vm.runInNewContext(effect,assets);assert.equal(assetNet.requests.length,1);
  assetCleanups.pop()();assets.readKey='stock|HK';assets.current.current=assets.readKey;assets.market='HK';vm.runInNewContext(effect,assets);assert(assetNet.requests[0].signal.aborted);
  assetNet.requests[0].resolve({assets:[{id:'wrong'}]});await settle();assert.equal(assetCommits.length,0);
  assetNet.requests[1].resolve({assets:[{id:'hk'}],total:1,page:1});await settle();assert.equal(assetCommits.at(-1).assets[0].id,'hk');
  assetCleanups.pop()();vm.runInNewContext(effect,assets);assert.equal(assetNet.requests.length,2,'fresh category cache avoids another transport');assert.equal(assetCommits.at(-1).assets[0].id,'hk');
  assets.tick++;vm.runInNewContext(effect,assets);assert.equal(assetNet.requests.length,3,'manual refresh still fetches');
  assets.document.hidden=true;assetNet.requests[2].resolve({assets:[{id:'hidden'}]});await settle();assert.equal(assetCommits.at(-1).assets[0].id,'hk');assetCleanups.pop()();
  assets.foreground=false;vm.runInNewContext(effect,assets);assert.equal(assetNet.requests.length,3);
  assert(!source(library).includes('/api/quotes'));assert(!source(library).includes('/api/rates'));assert(!source(library).includes('/api/assets/sync'));
  console.log('PASS shared material browser caches categories, refreshes explicitly, rejects superseded/hidden reads and never loads quotes');

};
if (require.main === module) module.exports().catch(error => { console.error(error); process.exitCode = 1; });
