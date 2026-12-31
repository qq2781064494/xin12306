// 运行实际列表组合函数，模拟适配器忽略 abort 的异常时序。
const test = require('node:test');
const assert = require('node:assert/strict');
const {runInNewContext} = require('node:vm');
const {transformFileSync} = require('@babel/core');
const {code} = transformFileSync(require.resolve('../src/views/main/records/useRecords'), {
  babelrc: false,
  configFile: false,
  plugins: [require.resolve('@babel/plugin-transform-modules-commonjs')]
});

function start() {
  const exports = {},
    calls = [],
    errors = [];
  let dispose, mounted;
  const deps = {
    vue: {
      ...require('vue'),
      onMounted(fn) {
        mounted = fn;
      },
      onBeforeUnmount(fn) {
        dispose = fn;
      }
    },
    axios: {
      get: (url, options) =>
        new Promise((resolve, reject) =>
          calls.push({
            url,
            ...options,
            reject,
            send: (list) => resolve({data: {success: true, content: {list, total: 100}}})
          })
        )
    },
    'ant-design-vue': {notification: {error: (n) => errors.push(n.description), success() {}}}
  };
  runInNewContext(code, {exports, require: (name) => deps[name], AbortController});
  const view = exports.useRecords('train-seat');
  return {view, calls, errors, dispose, first: mounted()};
}

test('只合并相同在途读取，换条件取消旧请求，旧回包不能影响分页、内容和加载状态', async () => {
  const {view, calls, errors, first} = start();
  await view.query();
  assert.equal(calls.length, 1);
  view.filters.trainCode = 'G9';
  const second = view.query({current: 2, pageSize: 20});
  assert.equal(calls[0].signal.aborted, true);
  calls[0].send([{id: 'old'}]);
  await first;
  assert.equal(view.loading.value, true);
  assert.equal(view.rows.value.length, 0);
  assert.deepEqual({...calls[1].params}, {page: 2, size: 20, trainCode: 'G9'});
  calls[1].send([{id: '9007199254740993'}]);
  await second;
  assert.deepEqual({...view.pagination}, {current: 2, pageSize: 20, total: 100});
  assert.equal(view.rows.value[0].id, '9007199254740993');
  const refresh = view.query();
  assert.equal(calls[2].params.page, 1);
  assert.equal(calls[2].params.size, 20);
  calls[2].reject(new Error('offline'));
  await refresh;
  assert.equal(errors.length, 1);
  assert.equal(view.loading.value, false);
});

test('写成功强制重取同一页，写失败可手动重试，卸载后迟到请求不再提示或渲染', async () => {
  const {view, calls, first, errors, dispose} = start();
  let writes = 0;
  const send = async () => ({data: {success: ++writes === 2, message: '校验失败'}});
  assert.equal(await view.write(send, '保存成功！'), false);
  assert.deepEqual(errors, ['校验失败']);
  assert.equal(calls.length, 1);
  const saved = view.write(send, '保存成功！');
  await view.write(send, '保存成功！');
  assert.equal(await saved, true);
  assert.equal(writes, 2);
  assert.equal(calls.length, 2);
  assert.ok(calls[0].signal.aborted);
  calls[0].reject(new Error('late'));
  await first;
  dispose();
  assert.ok(calls[1].signal.aborted);
  calls[1].send([{id: 'late'}]);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(view.rows.value.length, 0);
  assert.deepEqual(errors, ['校验失败']);
});
