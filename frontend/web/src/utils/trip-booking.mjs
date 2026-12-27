import axios from 'axios';
import {readTrip, writeTrip} from './trips.mjs';

export const phase = {
  NEEDS_ACCESS: '待本人授权', NEEDS_PASSENGER: '待选乘车人', READY_TO_PREPARE: '待准备',
  PREPARING: '准备中，待核对', PREPARED: '待本人验证', SUBMITTING: '提交中，待核对',
  UNKNOWN: '结果待核对', QUEUED: '已入队，待受理', ACCEPTED: '已受理，待出票',
  ISSUED: '已出票', FAILED: '未成功', CANCELED: '已取消排队', CANCEL_DENIED: '无法取消排队', EXPIRED: '已过期'
};

export const closed = op => ['ISSUED', 'FAILED', 'CANCELED', 'CANCEL_DENIED', 'EXPIRED'].includes(op.status);
export const beforeSubmit = op => ['NEEDS_ACCESS', 'NEEDS_PASSENGER', 'READY_TO_PREPARE', 'PREPARED'].includes(op.status);

export function nextPurchase(scope, mine, memberId) {
  // 只允许沿着本人已核实的出票前缀继续；改版不会清除同一目标上的未知结果。
  const slot = mine.fixed_count;
  if (scope.status !== 'AGREED' || !scope.active || scope.pending || scope.blocked.length ||
      mine.completed || !Number.isSafeInteger(slot) || slot < 0 || !Array.isArray(mine.operations) ||
      mine.operations.some(op => !closed(op) || (op.status === 'ISSUED' && op.slot >= slot))) return null;
  const legs = scope.active.paths.find(p => p.member_id === memberId)?.legs;
  return legs?.[slot] ? {slot, leg: legs[slot], plan_id: scope.active.id} : null;
}

export function cancelable(op, operations) {
  // 入队和已受理均不代表具备取消资格。只认可票务回查明确授予的本人初始订单。
  return op.type === 'PURCHASE' && op.cancel_eligible === true &&
    ['QUEUED', 'ACCEPTED'].includes(op.status) &&
    !operations.some(other => other.original_id === op.id && !['EXPIRED', 'FAILED'].includes(other.status));
}

function ref(id) {
  if (!/^[A-Za-z0-9_-]{8,64}$/.test(id || '')) throw new Error('操作引用无效');
  return id;
}

const resource = op => '/booking-intents/' + ref(op.id);
const challenge = op => '/business/internal/ticketing/intents/' + ref(op.intent_id);
const headers = () => ({'X-Operation-Id': crypto.randomUUID()});

export const bookingRecord = (op, signal) => readTrip(resource(op), signal);
export const reconcileBooking = (op, signal) => writeTrip(resource(op) + '/reconcile', {}, 'POST', false, signal);
export const startPurchase = (sid, {plan_id, slot}, signal) =>
  writeTrip('/scopes/' + ref(sid) + '/booking-intents', {plan_id, slot}, 'POST', false, signal);
export const startCancellation = (op, signal) => writeTrip(resource(op) + '/cancel-queue', {}, 'POST', false, signal);

export async function authorizeBooking(op, readOnly, signal) {
  const cancel = op.type === 'CANCEL';
  const scopes = readOnly ? ['rail:read', 'booking:read'] : cancel
    ? ['rail:read', 'booking:read', 'booking:cancel']
    : ['rail:read', 'passengers:read', 'booking:read', 'booking:write'];
  const operationIds = cancel ? [ref(op.id), ref(op.original_id)] : [ref(op.id)];
  const {data} = await axios.post('/ticketing-auth/delegations', {
    scopes, operationIds, orderIds: [], requestIds: [], ttlSeconds: 3600
  }, {signal, timeout: 12000, headers: headers()});
  if (!data.accessToken) throw new Error('本次授权未生效');
  return writeTrip(resource(op) + '/access', {access_token: data.accessToken, read_only: readOnly}, 'PUT', false, signal);
}

export function prepareBooking(op, passenger, signal) {
  if (!['NEEDS_PASSENGER', 'READY_TO_PREPARE'].includes(op.status)) throw new Error('请核对原操作');
  if (op.type === 'PURCHASE' && !passenger) throw new Error('请先选择本人乘车人');
  const body = op.type === 'CANCEL' ? {} : {passenger_ref: passenger};
  return writeTrip(resource(op) + '/prepare', body, 'POST', false, signal);
}

export async function reviewBooking(op, signal) {
  if (op.status !== 'PREPARED') throw new Error('不可验证');
  const {data} = await axios.get(challenge(op) + '/review',
    {params: {operationId: ref(op.id)}, timeout: 12000, signal});
  const status = data.content?.status;
  const names = data.content?.passengerNames;
  const leg = op.leg;
  // 票务侧做最终校验。页面也必须核实金额、运行实例和操作用途，再允许输入挑战。
  if (!data.success || !status || !leg || status.operationId !== op.id || status.intentId !== op.intent_id ||
      status.operationType !== op.type || !['AWAITING_CONFIRMATION', 'CONFIRMED'].includes(status.businessState) ||
      (op.type === 'CANCEL' && !status.cancelEligible) || status.operationTerminal ||
      !Number.isSafeInteger(status.version) || status.version < op.version || !(Date.parse(status.expiresAt) > Date.now()) ||
      status.trainCode !== leg.train || status.runDate !== leg.run_date || status.start !== leg.start ||
      status.end !== leg.end || status.seatType !== leg.seat || status.quantity !== 1 ||
      status.unitPriceCents !== leg.price || status.totalCents !== leg.price ||
      Date.parse(status.departureDateTime) !== Date.parse(leg.departure) ||
      Date.parse(status.arrivalDateTime) !== Date.parse(leg.arrival) ||
      !Array.isArray(names) || names.length !== 1 || !names[0]) throw new Error('票务信息已变化');
  return {passenger: names[0], version: status.version, expiresAt: status.expiresAt};
}

export async function confirmBooking(op, review, imageCodeToken, imageCode, signal) {
  if (op.status !== 'PREPARED' || !(Date.parse(review.expiresAt) > Date.now())) throw new Error('验证已过期');
  // 验证码仅发往登录会员的票务挑战。确认引用只在此调用内中转，不存入页面或浏览器缓存。
  const {data} = await axios.post(challenge(op) + '/confirm',
    {operationId: ref(op.id), version: review.version, imageCodeToken, imageCode},
    {timeout: 12000, signal, headers: headers()});
  if (data.success === false) return null;
  const proof = data.content;
  if (!data.success || !proof || proof.operationId !== op.id || proof.intentId !== op.intent_id ||
      proof.version !== review.version + 1 || !proof.confirmationRef ||
      !(Date.parse(proof.expiresAt) > Date.now())) throw new Error('确认凭据不可用');
  return writeTrip(resource(op) + '/confirm',
    {confirmation_ref: proof.confirmationRef, version: proof.version}, 'POST', false, signal);
}
