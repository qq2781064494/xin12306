// Exercise request failures without running, pausing, or deleting any real scheduled job.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const {parse} = require('@vue/compiler-sfc');
const {transformSync} = require('@babel/core');

const filename = path.join(__dirname, '../src/views/main/batch/job.vue');
const {descriptor} = parse(fs.readFileSync(filename, 'utf8'));
const {code} = transformSync(descriptor.script.content, {
  filename,
  babelrc: false,
  configFile: false,
  plugins: [require.resolve('@babel/plugin-transform-modules-commonjs')]
});

function setup(api) {
  const errors = [], successes = [];
  const module = {exports: {}};
  const dependencies = {
    vue: {...require('vue'), onMounted() {}},
    axios: api,
    'ant-design-vue': {notification: {
      error(value) { errors.push(value.description); },
      success(value) { successes.push(value.description); }
    }}
  };
  vm.runInNewContext(code, {
    module, exports: module.exports,
    require(name) { return dependencies[name]; },
    Tool: {copy: structuredClone}, console
  }, {filename});
  return {view: module.exports.default.setup(), errors, successes};
}

for (const status of [404, 503]) {
  test(`HTTP ${status} stops the table spinner and reports the cause`, async () => {
    const {view} = setup({get: async () => { throw {response: {status}}; }});
    await view.handleQuery();
    assert.equal(view.loading.value, false);
    assert.match(view.queryError.value, new RegExp(String(status)));
    assert.equal(view.jobs.value.length, 0);
  });
}

test('timeout and network failures stop loading and permit another query', async () => {
  let nextError = {code: 'ECONNABORTED'};
  const {view} = setup({get: async (url, options) => {
    assert.equal(options.timeout, 15000);
    if (nextError) throw nextError;
    return {data: {success: true, content: [{name: 'SampleJob', group: 'DEFAULT'}]}};
  }});
  await view.handleQuery();
  assert.equal(view.loading.value, false);
  assert.match(view.queryError.value, /超时/);
  nextError = new Error('network unavailable');
  await view.handleQuery();
  assert.equal(view.loading.value, false);
  assert.match(view.queryError.value, /无法连接/);
  nextError = null;
  await view.handleQuery();
  assert.equal(view.queryError.value, '');
  assert.equal(view.jobs.value[0].name, 'SampleJob');
});

test('a pending refresh cannot start duplicate list requests', async () => {
  let complete, calls = 0;
  const {view} = setup({get: () => {
    calls++;
    return new Promise(resolve => { complete = resolve; });
  }});
  const pending = view.handleQuery();
  assert.equal(view.loading.value, true);
  await view.handleQuery();
  assert.equal(calls, 1);
  complete({data: {success: true, content: []}});
  await pending;
  assert.equal(view.loading.value, false);
});

test('failed save releases modal loading and keeps the form open', async () => {
  const {view, errors} = setup({post: async () => { throw {response: {status: 503}}; }});
  view.handleAdd();
  await view.handleModalOk();
  assert.equal(view.modalLoading.value, false);
  assert.equal(view.modalVisible.value, true);
  assert.match(errors[0], /503/);
});

test('all job actions handle rejected requests', async () => {
  const {view, errors} = setup({post: async () => { throw {response: {status: 404}}; }});
  const record = {name: 'SampleJob', group: 'DEFAULT', state: 'PAUSED'};
  for (const action of ['handleDelete', 'handlePause', 'handleResume', 'handleRun']) {
    await view[action](record);
  }
  assert.equal(errors.length, 4);
});

test('resume calls the resume endpoint and refreshes the list', async () => {
  let target, queries = 0;
  const {view} = setup({
    post: async url => { target = url; return {data: {success: true}}; },
    get: async () => { queries++; return {data: {success: true, content: []}}; }
  });
  await view.handleResume({name: 'SampleJob', group: 'DEFAULT'});
  assert.equal(target, '/batch/admin/job/resume');
  assert.equal(queries, 1);
});
