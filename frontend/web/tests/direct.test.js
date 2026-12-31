// 编译真实页面，只替换浏览器环境和接口；模拟取消后仍会返回的慢请求。
const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {runInNewContext} = require('node:vm');
const {parse, compileScript} = require('@vue/compiler-sfc');
const {transformSync} = require('@babel/core');

const filename = require.resolve('../src/views/main/ticket.vue');
const {descriptor} = parse(readFileSync(filename, 'utf8'));
const {code} = transformSync(compileScript(descriptor, {id: 'direct'}).content, {
  babelrc: false, configFile: false, plugins: [require.resolve('@babel/plugin-transform-modules-commonjs')]
});

function setup() {
  const calls = [], errors = [], dispose = [], saved = {};
  const dependencies = {
    vue: {...require('vue'), provide() {}, onMounted() {}, onBeforeUnmount(fn) { dispose.push(fn); }},
    axios: {get: (url, opts) => new Promise((resolve, reject) => calls.push({
      ...opts, reject, send: content => resolve({data: {success: true, content}})
    }))},
    'ant-design-vue': {notification: {error: msg => errors.push(msg.description)}},
    '@/router': {push: path => { saved.path = path; }}
  };
  const exports = {};
  runInNewContext(code, {
    exports, AbortController, require: name => dependencies[name], Tool: {isEmpty: v => !v},
    SESSION_TICKET_PARAMS: 'params', SESSION_ORDER: 'order',
    SessionStorage: {get: () => ({date: '2031-01-01', start: '甲', end: '乙'}), set: (key, value) => { saved[key] = value; }}
  }, {filename});
  const view = exports.default.setup({}, {expose() {}});
  return {view, calls, errors, dispose, saved};
}

test('晚到的旧页不能覆盖新页，或提前结束加载', async () => {
  const {view, calls} = setup();
  const old = view.search(), next = view.search({current: 2, pageSize: 20});
  assert.ok(calls[0].signal.aborted);
  assert.equal(calls[1].params.page, 2);
  assert.equal(calls[1].params.size, 20);
  calls[0].send({list: [{id: 'old'}], total: 1});
  await old;
  assert.ok(view.loading.value);
  assert.equal(view.tickets.value.length, 0);
  calls[1].send({list: [{id: 'new'}], total: 21});
  await next;
  assert.equal(view.tickets.value[0].id, 'new');
  assert.equal(view.pagination.value.current, 2);
  assert.equal(view.pagination.value.total, 21);
  assert.equal(view.loading.value, false);
});

test('查询失败结束加载，重试和卸载不留下过期余票', async () => {
  const {view, calls, errors, dispose} = setup();
  const first = view.search();
  calls[0].reject(new Error('offline'));
  await first;
  assert.equal(errors.length, 1);
  assert.equal(view.loading.value, false);
  const next = view.search();
  dispose.forEach(fn => fn());
  calls[1].send({list: [{id: 'old'}], total: 1});
  await next;
  assert.ok(calls[1].signal.aborted);
  assert.equal(view.tickets.value.length, 0);
});

test('跨夜车次经停互不覆盖，座位图和预订保留始发日及长票号', async () => {
  const {view, calls, saved} = setup();
  const row = {id: '900000000000000001', date: '2030-12-31', departureDate: '2031-01-01', trainCode: 'G2'};
  const first = view.showStation({...row, trainCode: 'G1'}), second = view.showStation(row);
  assert.equal(calls[1].params.date, row.date);
  calls[1].send([{name: '新车站'}]);
  await second;
  calls[0].send([{name: '旧车站'}]);
  await first;
  assert.equal(view.stations.value[0].name, '新车站');
  assert.equal(view.seatLink(row).query.date, row.date);
  view.toOrder(row);
  assert.equal(saved.path, '/order');
  assert.deepEqual(saved.order, row);
});
