import test from 'node:test';
import assert from 'node:assert/strict';
import axios from 'axios';
import {authorizeBooking, cancelable, confirmBooking, nextPurchase, prepareBooking,
  reconcileBooking, reviewBooking, startCancellation, startPurchase} from '../src/utils/trip-booking.mjs';
import {captchaBlob} from '../src/utils/ticket-captcha.mjs';

const leg = {train: 'D1', start: '武昌', end: '长沙', run_date: '2031-01-01',
  departure: '2031-01-02T00:58:00+08:00', arrival: '2031-01-02T04:12:00+08:00', seat: '2', price: 6500};
const op = {id: 'purchase01', intent_id: 'intent01', type: 'PURCHASE', slot: 0, leg, version: 1, status: 'PREPARED'};
const cancel = {...op, id: 'cancel01', intent_id: 'intent02', type: 'CANCEL', original_id: op.id};
const expiresAt = '2099-01-01T00:00:00Z';
const status = {operationId: op.id, intentId: op.intent_id, operationType: op.type, quantity: 1,
  trainCode: 'D1', start: '武昌', end: '长沙', seatType: '2', unitPriceCents: 6500, totalCents: 6500,
  runDate: leg.run_date, departureDateTime: leg.departure, arrivalDateTime: leg.arrival,
  version: 1, expiresAt, operationTerminal: false, businessState: 'AWAITING_CONFIRMATION'};

// 测试只用 axios 进程内适配器，不访问票务和用户资料。
function intercept(t, handler) {
  const previous = axios.defaults.adapter;
  t.after(() => { axios.defaults.adapter = previous; });
  const calls = [];
  axios.defaults.adapter = async request => {
    const entry = {method: request.method, url: request.url, body: request.data && JSON.parse(request.data),
      key: request.headers.get('X-Operation-Id')};
    calls.push(entry);
    return {data: handler(entry)};
  };
  return calls;
}

test('只有本人已达成版本的首个未购段可以启动；改版、未知和出票回执未落账不放行', () => {
  const scope = {status: 'AGREED', blocked: [], active: {id: 'plan01', paths: [
    {member_id: 'other', legs: [{train: 'D7'}]}, {member_id: 'me', legs: [leg, {train: 'G8'}]}
  ]}};
  const mine = {fixed_count: 0, operations: []};
  assert.deepEqual(nextPurchase(scope, mine, 'me'), {leg, plan_id: 'plan01', slot: 0});
  for (const status of ['NEEDS_ACCESS', 'SUBMITTING', 'UNKNOWN', 'ISSUED', 'UNRECOGNIZED']) {
    mine.operations = [{...op, status, plan_id: 'old-version'}];
    assert.equal(nextPurchase(scope, mine, 'me'), null);
  }
  mine.operations = [{...op, status: 'ISSUED'}];
  mine.fixed_count = 1;
  assert.equal(nextPurchase(scope, mine, 'me').leg.train, 'G8');
  assert.equal(nextPurchase({...scope, pending: {id: 'plan02'}}, mine, 'me'), null);
  assert.equal(nextPurchase({...scope, blocked: ['other']}, mine, 'me'), null);
});

test('取消需本人有效的初始订单资格；未核清的取消和出票均不可二次取消', () => {
  const eligible = {...op, status: 'ACCEPTED', cancel_eligible: true};
  assert.equal(cancelable(eligible, [eligible]), true);
  assert.equal(cancelable(eligible, [eligible, cancel]), false);
  assert.equal(cancelable(eligible, [eligible, {...cancel, status: 'CANCEL_DENIED'}]), false);
  assert.equal(cancelable(eligible, [eligible, {...cancel, status: 'CANCELED'}]), false);
  for (const status of ['UNKNOWN', 'SUBMITTING', 'ISSUED', 'CANCELED']) {
    assert.equal(cancelable({...eligible, status}, []), false);
  }
  assert.equal(cancelable({...eligible, cancel_eligible: false}, []), false);
});

test('购票、取消、在途核单授权独立，取消关联原操作，均不透传其他会员与票价', async t => {
  const calls = intercept(t, req => req.url === '/ticketing-auth/delegations' ? {accessToken: 'tmp'} : op);
  await startPurchase('scope-id', {slot: 1, plan_id: 'plan', leg, member_id: 'other'});
  await authorizeBooking(op, false);
  await startCancellation(op);
  await authorizeBooking(cancel, false);
  await authorizeBooking(cancel, true);
  await prepareBooking({...cancel, status: 'READY_TO_PREPARE'});
  await prepareBooking({...op, status: 'NEEDS_PASSENGER'}, 'passenger_ref');
  assert.deepEqual(calls[0].body, {slot: 1, plan_id: 'plan'});
  assert.equal(calls[3].url, '/agent-api/booking-intents/purchase01/cancel-queue');
  const grants = calls.filter(req => req.url === '/ticketing-auth/delegations');
  assert.deepEqual(grants.map(req => req.body.operationIds), [[op.id], [cancel.id, op.id], [cancel.id, op.id]]);
  assert.deepEqual(grants.map(req => req.body.scopes), [
    ['rail:read', 'passengers:read', 'booking:read', 'booking:write'],
    ['rail:read', 'booking:read', 'booking:cancel'], ['rail:read', 'booking:read']
  ]);
  assert.deepEqual(calls.at(-2).body, {});
  assert.deepEqual(calls.at(-1).body, {passenger_ref: 'passenger_ref'});
  assert.ok(calls.every(req => req.key));
  assert.throws(() => prepareBooking({...op, status: 'UNKNOWN'}, 'passenger_ref'));
});

test('复核不一致时阻断，起始日按实际运行日校验；取消资格在出票时被收回', async t => {
  let changes = {};
  intercept(t, () => ({success: true, content: {passengerNames: ['甲'], status: {...status, ...changes}}}));
  const result = await reviewBooking(op);
  assert.deepEqual(result, {passenger: '甲', version: 1, expiresAt});
  for (changes of [{runDate: '2031-01-02'}, {totalCents: 6600}, {seatType: '3'}, {quantity: 2},
    {operationType: 'CANCEL'}, {operationId: 'foreign'}, {businessState: 'ISSUED'}, {intentId: 'wrong'}]) {
    await assert.rejects(reviewBooking(op), /票务信息已变化/);
  }
  changes = {operationType: 'CANCEL', operationId: cancel.id, intentId: cancel.intent_id, cancelEligible: false};
  await assert.rejects(reviewBooking(cancel), /票务信息已变化/);
});

test('图形挑战仅发票务；确认引用绑定版本，提交响应丢失后仅按原号核单', async t => {
  const proof = {operationId: op.id, intentId: op.intent_id, version: 2, confirmationRef: 'proof', expiresAt};
  const calls = intercept(t, ({url}) => {
    if (url.includes('/kaptcha/')) return new Blob(['image'], {type: 'image/jpeg'});
    if (url.startsWith('/business/')) return {success: true, content: proof};
    if (url.endsWith('/confirm')) throw new Error('断网');
    return {...op, status: 'UNKNOWN'};
  });
  await captchaBlob('randomkey');
  await assert.rejects(confirmBooking(op, status, 'randomkey', '1234'), /断网/);
  await reconcileBooking(op);
  assert.deepEqual(calls.map(c => c.url), ['/business/kaptcha/image-code/randomkey',
    '/business/internal/ticketing/intents/intent01/confirm', '/agent-api/booking-intents/purchase01/confirm',
    '/agent-api/booking-intents/purchase01/reconcile']);
  assert.deepEqual(calls[1].body, {operationId: op.id, version: 1, imageCodeToken: 'randomkey', imageCode: '1234'});
  assert.deepEqual(calls[2].body, {confirmation_ref: 'proof', version: 2});
  assert.deepEqual(calls[3].body, {});
  proof.version = 1;
  await assert.rejects(confirmBooking(op, status, 'newProof', '1234'), /凭据不可用/);
  assert.equal(calls.length, 5);
  await assert.rejects(confirmBooking({...op, status: 'UNKNOWN'}, status, 'newProof', '1234'), /过期/);
  assert.equal(calls.length, 5);
});
