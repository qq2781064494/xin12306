// 用真实选择器的 setup 模拟多次挂载，所有请求仅返回合成站点。
const test = require('node:test');
const assert = require('node:assert/strict');
const {runInNewContext} = require('node:vm');
const {readFileSync} = require('node:fs');
const {parse} = require('@vue/compiler-sfc');
const {transformSync} = require('@babel/core');
const {descriptor} = parse(readFileSync(require.resolve('../../rail-select.vue'), 'utf8'));
const {code} = transformSync(descriptor.script.content, {
  configFile: false, babelrc: false, plugins: [require.resolve('@babel/plugin-transform-modules-commonjs')]
});

test('车站请求按页面共享，失效可重试，旧会员的慢响应不影响新页面', async () => {
  const calls = [], alerts = [], exports = {};
  let catalog, mount;
  const deps = {
    vue: {...require('vue'), inject: () => catalog, onMounted: fn => { mount = fn; }},
    'ant-design-vue': {notification: {error: e => alerts.push(e)}},
    axios: {get: (url, opts) => new Promise((resolve, reject) => calls.push({
      opts, reject, send: content => resolve({data: {success: true, content}})
    }))}
  };
  runInNewContext(code, {exports, require: name => deps[name]});
  function field(page) {
    catalog = page;
    const events = {};
    const view = exports.default.setup({}, {emit: (event, value) => { events[event] = value; }});
    return {...view, events, loaded: mount()};
  }
  const old = field(new Map()), current = new Map();
  const start = field(current), end = field(current);
  assert.equal(calls.length, 2);
  assert.ok(calls[1].opts.timeout > 0);
  calls[1].reject(new Error('offline'));
  await Promise.all([start.loaded, end.loaded]);
  assert.equal(alerts.length, 1);
  const retry = start.opened(true);
  start.filter('bjn');
  const row = {name: '北京南', namePinyin: 'beijingnan', namePy: 'BJN'};
  calls[2].send([row, {name: '上海', namePinyin: 'shanghai', namePy: 'SH'}]);
  await retry;
  calls[0].send([{name: '旧站', namePinyin: 'jiuzhan', namePy: 'JZ'}]);
  await old.loaded;
  const direct = field(current);
  await Promise.all([end.opened(true), direct.loaded]);
  assert.equal(calls.length, 3);
  assert.equal(start.filtered.value.length, 1);
  assert.equal(direct.filtered.value[0].value, '北京南');
  start.change('北京南');
  assert.equal(start.events.change, row);
  start.change(undefined);
  assert.equal(start.events['update:modelValue'], undefined);
  assert.equal(start.events.change.name, undefined);
  start.opened(false);
  assert.equal(start.filtered.value.length, 2);
});
