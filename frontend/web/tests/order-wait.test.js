// 真实 SFC + 可控请求和时钟：只替换网络，不改变订单处理函数。
const test = require('node:test');
const assert = require('node:assert/strict');
const {runInNewContext} = require('node:vm');
const {readFileSync} = require('node:fs');
const {parse} = require('@vue/compiler-sfc');
const {transformSync} = require('@babel/core');
const {descriptor} = parse(readFileSync(require.resolve('../src/views/main/order.vue'), 'utf8'));
const {code} = transformSync(descriptor.script.content, {
  babelrc:false, configFile:false, plugins:[require.resolve('@babel/plugin-transform-modules-commonjs')]
});
const order = '900000000000000012', request = 'b'.repeat(64);
const tick = () => new Promise(resolve => setImmediate(resolve));

function setup(queued = false) {
  const calls = [], timers = new Map(), notices = [], exports = {};
  const store = require('vue').reactive({state:{member:{id:'1', token:'test-only'}}});
  let dispose, token = 0;
  const images = [], revoked = [];
  const api = (url, body, opts) => new Promise((resolve, reject) => calls.push({
    url, body, ...opts, reject, send: content => resolve({data:{success:true, content}})
  }));
  const notify = ({description}) => notices.push(description);
  const deps = {
    vue: {...require('vue'), onMounted() {}, onBeforeUnmount(fn) { dispose = fn; }},
    vuex: {useStore:() => store},
    axios: {post:api, get:(url, opts) => api(url, null, opts)},
    '@/utils/railway-time.mjs': {},
    '@/utils/ticket-captcha.mjs': {captchaBlob: (challenge, signal) =>
      new Promise((resolve, reject) => images.push({challenge, signal, resolve, reject}))},
    'ant-design-vue': {notification:{error:notify, success:notify, warning:notify}},
    '../../../../runtime-config': {publicConfig:{features:{queuedAdmission:queued}}}
  };
  runInNewContext(code, {
    exports, require: name => deps[name], AbortController, window: {SEAT_TYPE:{}, SEAT_COL_ARRAY:[]},
    URL: {createObjectURL: data => 'blob:' + data, revokeObjectURL: url => revoked.push(url)},
    SESSION_ORDER:'order', SessionStorage:{get:()=>({date:'2031-12-31'})}, Tool:{isEmpty:v=>!v, uuid:()=>String(++token)},
    setTimeout(fn, delay) { timers.set(fn, delay); return fn; }, clearTimeout: fn => timers.delete(fn)
  });
  const view = exports.default.setup();
  view.imageCodeSrc.value = 'blob:synthetic';
  view.imageCode.value = 'test';
  view.tickets.value = [{passengerId:'7', seatTypeCode:'2'}];
  function advance() {
    assert.equal(timers.size, 1);
    const [fn] = timers.keys();
    timers.delete(fn);
    fn();
  }
  return {calls, view, timers, notices, dispose, advance, images, revoked, store};
}

test('400/403 暂停自动读并保留原号，同一会员手动核对不会取消、重提或泄露服务端错误', async () => {
  for (const queued of [false, true]) {
    const {view, calls, timers, notices} = setup(queued);
    const submit = view.handleOk();
    calls[0].send(queued ? {requestId:request} : order);
    await submit;
    const path = calls[1].url;
    for (const status of [400, 403, 429]) {
      calls.at(-1).reject({response:{status, data:{message:'private'}}});
      await tick();
      assert.ok(view.recheck.value);
      assert.ok(view.lineModalVisible.value);
      assert.equal(view.confirmOrderId.value, queued ? undefined : order);
      assert.equal(timers.size, 0);
      const count = calls.length;
      await view.handleOk();
      await view.onCancelOrder();
      view.checkAgain();
      await view.checkAgain();
      assert.equal(calls.length, count + 1);
      assert.equal(calls.at(-1).url, path);
    }
    if (queued) {
      calls.at(-1).send({status:'ACCEPTED', orderId:order});
      await tick();
    }
    assert.ok(calls.at(-1).url.endsWith('/query-line-count/' + order));
    calls.at(-1).send(-1);
    await tick();
    assert.equal(view.lineModalVisible.value, false);
    assert.deepEqual(notices, ['本次核对未完成，请稍后重试', '购票成功！']);
    assert.equal(calls.filter(c => c.body).length, 1);
  }
});

test('手动复查遇 401、换会员或卸载即作废，迟到的回执不能以新身份读旧订单', async () => {
  for (const reason of ['401', 'member', 'unmount']) {
    const {view, calls, timers, store, dispose, notices} = setup(true);
    const submit = view.handleOk();
    calls[0].send({requestId:request});
    await submit;
    calls[1].reject({response:{status:403}});
    await tick();
    const pending = view.checkAgain();
    if (reason === '401') calls[2].reject({response:{status:401}});
    else {
      if (reason === 'member') store.state.member = {id:'2', token:'other'};
      else dispose();
      calls[2].send({status:'ACCEPTED', orderId:order});
    }
    await pending;
    await view.checkAgain();
    assert.ok(calls[2].signal.aborted);
    assert.equal(calls.length, 3);
    assert.equal(timers.size, 0);
    assert.equal(view.recheck.value, undefined);
    assert.equal(view.confirmOrderId.value, undefined);
    assert.deepEqual(notices, []);
  }
});

test('自动读取遭限流、超时和服务器故障保留原退避，成功受理后核对原单', async () => {
  const {calls, view, timers, advance, notices} = setup(true);
  const submit = view.handleOk();
  calls[0].send({requestId:request});
  await submit;
  for (const [status, base] of [[429,1000], [0,2000], [503,4000], [429,5000]]) {
    calls.at(-1).reject(status ? {response:{status}} : new Error('timeout'));
    await tick();
    const [delay] = timers.values();
    assert.ok(delay >= base && delay < base + 150);
    advance();
  }
  calls.at(-1).send({status:'ACCEPTED', orderId:order});
  await tick();
  calls.at(-1).send(0);
  await tick();
  const [delay] = timers.values();
  assert.ok(delay >= 300 && delay < 450);
  advance();
  calls.at(-1).send(-1);
  await tick();
  assert.equal(calls.filter(c => c.body).length, 1);
  assert.deepEqual(notices, ['购票成功！']);
});

test('两种入口均通过会员取图；失败阻止提交，旧请求不能覆盖重试后的图片', async () => {
  for (const queued of [false, true]) {
    const {view, images, calls, notices, revoked, dispose} = setup(queued);
    const failed = view.loadImageCode();
    images[0].reject(new Error('offline'));
    await failed;
    view.imageCode.value = 'old';
    await view.handleOk();
    assert.equal(calls.length, 0);
    assert.deepEqual(notices, ['验证码加载失败']);
    const earlier = view.loadImageCode(), latest = view.loadImageCode();
    assert.ok(images[1].signal.aborted);
    images[2].resolve('new');
    await latest;
    images[1].resolve('late');
    await earlier;
    assert.equal(view.imageCodeSrc.value, 'blob:new');
    assert.equal(view.imageCodeToken.value, images[2].challenge);
    assert.equal(view.imageCode.value, '');
    dispose();
    assert.deepEqual(revoked, ['blob:synthetic', 'blob:new']);
  }
});

test('只前移一次队首或未决回执，持续等待保留原查询预算，取消清除定时器', async () => {
  for (const state of [0, 12, 'PENDING_OR_UNKNOWN']) {
    const queued = typeof state === 'string';
    const {view, calls, timers, advance, dispose} = setup(queued);
    const submit = view.handleOk();
    calls[0].send(queued ? {requestId:request} : order);
    await submit;
    const respond = async () => {
      calls.at(-1).send(queued ? {status:state} : state);
      await tick();
      return [...timers.values()][0];
    };
    const first = await respond();
    assert.ok(state === 12 ? first >= 300 && first < 450 : first >= 60 && first <= 90);
    advance();
    const second = await respond();
    assert.ok(first + second >= 900 && first + second <= 1198);
    advance();
    assert.ok(await respond() >= 1200);
    if (queued) dispose();
    else {
      const cancel = view.onCancelOrder();
      calls.at(-1).send(1);
      await cancel;
    }
    assert.equal(timers.size, 0);
    assert.equal(calls.filter(c => c.body).length, 1);
  }
});

test('普通下单双击只提交一次，慢查询不交叠，取消成功隔离迟到结果', async () => {
  const {calls, view, timers, notices} = setup();
  const submit = view.handleOk();
  await view.handleOk();
  assert.equal(calls.length, 1);
  assert.equal(calls[0].body.lineNumber, 0);
  calls[0].send(order);
  await submit;
  assert.ok(calls[1].url.endsWith('/query-line-count/' + order));
  assert.equal(timers.size, 0);
  const cancel = view.onCancelOrder();
  await view.onCancelOrder();
  assert.ok(calls[1].signal.aborted);
  assert.equal(calls.length, 3);
  calls[2].send(1);
  await cancel;
  calls[1].send(-1);
  await tick();
  assert.deepEqual(notices, ['取消成功！']);
  assert.equal(timers.size, 0);
});

test('先入队须得到受理回执才查订单，查询超时只重查原单，取消丢包识别 -4', async () => {
  const {calls, view, timers, notices, advance} = setup(true);
  const submit = view.handleOk();
  calls[0].send({requestId:request, status:'QUEUED'});
  await submit;
  await view.onCancelOrder();
  assert.ok(calls[1].url.endsWith('/requests/' + request));
  calls[1].send({status:'PENDING_OR_UNKNOWN'});
  await tick();
  advance();
  calls[2].send({status:'ACCEPTED', orderId:order});
  await tick();
  assert.ok(calls[3].url.endsWith('/query-line-count/' + order));
  assert.ok(calls[3].timeout > 0);
  calls[3].reject(new Error('timeout'));
  await tick();
  assert.ok(view.retrying.value);
  advance();
  calls[4].send(0);
  await tick();
  assert.equal(view.confirmOrderLineCount.value, 0);
  const cancel = view.onCancelOrder();
  calls[5].reject(new Error('timeout'));
  await cancel;
  assert.equal(calls[6].url, calls[3].url);
  calls[6].send(-4);
  await tick();
  assert.equal(notices.at(-1), '订单已取消');
  assert.equal(calls.filter(c => c.body).length, 1);
  assert.equal(calls.filter(c => c.url.includes('/cancel/')).length, 1);
  assert.equal(timers.size, 0);
});

test('拒绝、登录失效和卸载后均停止读取；提交未确认不得自动重放', async () => {
  for (const mode of ['reject', 'expired', 'unmount', 'lost']) {
    const {calls, view, timers, notices, dispose} = setup(true);
    const submit = view.handleOk();
    if (mode === 'lost') calls[0].reject(new Error('timeout'));
    else calls[0].send({requestId:request, status:'QUEUED'});
    await submit;
    if (mode === 'reject') calls[1].send({status:'REJECTED', message:'售罄'});
    if (mode === 'expired') calls[1].reject({response:{status:401}});
    if (mode === 'unmount') {
      dispose();
      calls[1].send({status:'ACCEPTED', orderId:order});
    }
    await tick();
    if (mode === 'reject') assert.deepEqual(notices, ['售罄']);
    assert.equal(calls.length, mode === 'lost' ? 1 : 2);
    assert.equal(timers.size, 0);
    assert.equal(view.submitting.value, false);
  }
});
