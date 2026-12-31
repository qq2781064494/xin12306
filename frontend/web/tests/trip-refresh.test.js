// 挂载真实组合函数和 Vue 响应式状态；只替换请求、生命周期入口与计时器。
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {runInNewContext} = require('node:vm');
const {transformFileSync} = require('@babel/core');
const vue = require('vue');
const {code} = transformFileSync(require.resolve('../src/views/main/useTrips'), {
  babelrc: false,
  configFile: false,
  plugins: [require.resolve('@babel/plugin-transform-modules-commonjs')]
});
const proposal = {path: '/scopes/S/proposals', body: {refresh: true}};
const conflict = {response: {status: 409}};

async function setup(mode = 'SIMULATED') {
  const exports = {},
    document = new EventTarget(),
    store = vue.reactive({state: {member: {token: 'one'}}});
  const reads = [],
    writes = [],
    timers = new Map();
  const scope = {id: 'S', status: 'NEGOTIATING', participants: ['1', '2'], next_check: '2020-01-01T00:00:00Z'};
  let mount, dispose, idle;
  // 可刻意晚回已取消的请求，保证正确性不依赖 HTTP 适配器及时终止。
  const api = {
    async readTrip(path, signal) {
      reads.push({path, signal});
      if (path === '/trips') return {trips: [{id: 'A'}, {id: 'B'}]};
      const id = path.split('/')[2],
        seq = id === 'A' ? 7 : 13;
      if (path.includes('/events')) {
        if (api.feed) return api.feed(path);
        return {cursor: seq, events: path.endsWith('=0') ? [{seq}] : []};
      }
      if (path.endsWith('/me')) return {mode, scopes: [{id: 'S'}]};
      return {id, scopes: [structuredClone(scope)]};
    },
    async writeTrip(path) {
      writes.push(path);
      return {};
    }
  };
  const deps = {
    vue: {
      ...vue,
      onMounted: (fn) => {
        mount = fn;
      },
      onBeforeUnmount: (fn) => {
        dispose = fn;
      }
    },
    vuex: {useStore: () => store},
    '@/utils/trips.mjs': api,
    'ant-design-vue': {notification: {error() {}}}
  };
  runInNewContext(code, {
    exports,
    require: (name) => deps[name],
    document,
    AbortController,
    setInterval(fn, delay) {
      assert.equal(delay, 8000);
      idle = fn;
    },
    clearInterval() {
      idle = null;
    },
    setTimeout(fn, delay) {
      timers.set(fn, delay);
      return fn;
    },
    clearTimeout: (fn) => timers.delete(fn)
  });
  const view = exports.default();
  mount();
  await new Promise((resolve) => setImmediate(resolve));
  function advance(delay) {
    assert.deepEqual([...timers.values()], [delay]);
    const [fn] = timers.keys();
    timers.delete(fn);
    return fn();
  }
  return {api, view, scope, reads, writes, timers, advance, store, document, dispose, idle};
}

test('动作后可见无事件的快照变化；未决只补一次，空闲只取增量，绝不重写', async () => {
  for (const slow of [false, true]) {
    const {view, scope, reads, writes, timers, advance, idle} = await setup();
    await view.submit(proposal);
    reads.length = 0;
    idle();
    assert.equal(reads.length, 0);
    if (!slow) Object.assign(scope, {status: 'PENDING', next_check: null});
    await advance(200);
    assert.equal(view.scope.value.status, scope.status);
    assert.deepEqual(
      reads.map((r) => r.path),
      ['/trips/A/events?after=7', '/trips/A', '/trips/A/me']
    );
    if (slow) await advance(700);
    assert.equal(timers.size, 0);
    reads.length = 0;
    idle();
    await new Promise((resolve) => setImmediate(resolve));
    assert.deepEqual(
      reads.map((r) => r.path),
      ['/trips/A/events?after=7']
    );
    assert.deepEqual(writes, [proposal.path]);
  }
});

test('仅全员同意后追读复核；本机静态、邀请及写失败无额外请求', async () => {
  const {view, scope, timers, api} = await setup();
  const act = {path: '/proposals/P/decisions', body: {decision: 'CONFIRM'}};
  scope.pending = {confirmed: ['1']};
  await view.submit(act);
  assert.equal(timers.size, 0);
  scope.pending.confirmed.push('2');
  await view.submit(act);
  assert.equal(timers.size, 1);
  await view.submit({path: '/trips/A/invitations'});
  assert.equal(timers.size, 0);
  api.writeTrip = async () => {
    throw conflict;
  };
  await view.submit(proposal);
  assert.equal(timers.size, 0);
  const local = await setup('LOCAL_PLANNING');
  await local.view.submit({path: '/trips/A/me/mandate', method: 'PUT'});
  assert.equal(local.timers.size, 0);
});

test('切换后旧 409 不清空新计划；当前 409 重建失败保留原游标和动态', async () => {
  const {view, api, reads, advance, timers} = await setup();
  await view.submit(proposal);
  let fail;
  api.feed = () =>
    new Promise((_, reject) => {
      fail = reject;
    });
  const stale = advance(200);
  const {signal} = reads.at(-1);
  delete api.feed;
  await view.load('B');
  assert.ok(signal.aborted);
  fail(conflict);
  await stale;
  assert.equal(view.events.value[0].seq, 13);
  assert.equal(timers.size, 0);
  api.feed = (path) => {
    throw path.endsWith('=0') ? new Error('offline') : conflict;
  };
  await view.load();
  assert.equal(view.events.value[0].seq, 13);
  assert.ok(view.error.value);
  api.feed = (path) => {
    if (path.endsWith('=13')) throw conflict;
    return {cursor: 1, events: [{seq: 1}]};
  };
  reads.length = 0;
  await view.load();
  assert.deepEqual(
    reads.slice(1, 3).map((r) => r.path),
    ['/trips/B/events?after=13', '/trips/B/events?after=0']
  );
  assert.equal(view.events.value.length, 1);
  assert.equal(view.events.value[0].seq, 1);
});

test('隐藏、登出或卸载时中止回查，迟到的正常响应不能继续读或恢复私人计划', async () => {
  for (const action of ['hide', 'logout', 'unmount']) {
    const {view, api, reads, advance, store, document, dispose, timers} = await setup();
    await view.submit({path: '/trips/A/me/mandate', method: 'PUT'});
    let finish;
    api.feed = () =>
      new Promise((resolve) => {
        finish = resolve;
      });
    const pending = advance(200);
    const count = reads.length;
    if (action === 'logout') store.state.member = {};
    if (action === 'unmount') dispose();
    if (action === 'hide') {
      document.hidden = true;
      document.dispatchEvent(new Event('visibilitychange'));
    }
    assert.ok(reads.at(-1).signal.aborted);
    finish({cursor: 8, events: [{seq: 8}]});
    await pending;
    assert.equal(reads.length, count);
    assert.equal(timers.size, 0);
    if (action === 'logout') {
      assert.equal(view.trip.value, undefined);
      assert.equal(view.me.value, undefined);
      assert.equal(view.trips.value.length, 0);
    }
  }
});

test('写入未完成时无轮询或重复提交，换会员后不再回查旧会员的写入结果', async () => {
  const {view, api, reads, idle, store, timers} = await setup();
  let finish,
    writes = 0;
  api.writeTrip = () =>
    new Promise((resolve) => {
      writes++;
      finish = resolve;
    });
  reads.length = 0;
  const old = view.submit(proposal);
  idle();
  await view.submit(proposal);
  assert.equal(reads.length, 0);
  assert.equal(writes, 1);
  store.state.member = {token: 'two'};
  await new Promise((resolve) => setImmediate(resolve));
  reads.length = 0;
  finish({trip_id: 'B'});
  await old;
  assert.equal(view.trip.value.id, 'A');
  assert.equal(reads.length, 0);
  assert.equal(timers.size, 0);
});
