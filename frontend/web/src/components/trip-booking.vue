<template>
  <section v-if="next || operations.length || message" aria-label="我的购票进度">
    <div class="row">
      <h3><lock-outlined /> 我的购票进度</h3>
      <a-tag v-if="!enabled">仅核单</a-tag>
    </div>
    <a-alert v-if="message" type="warning" show-icon :message="message" />
    <div v-if="next" class="row option">
      <trip-legs :legs="[next.leg]" />
      <a-button type="primary" :disabled="locked" @click="start()">
        <shopping-cart-outlined /> 为第 {{ next.slot + 1 }} 程购票
      </a-button>
    </div>
    <div v-for="op in operations" :key="op.id" class="row option">
      <div>
        <strong>第 {{ op.slot + 1 }} 程 · {{ op.type === 'CANCEL' ? '取消排队' : '购票' }}</strong>
        <a-tag :color="op.status === 'ISSUED' ? 'green' : 'default'">
          {{ uncertain === op.id ? '结果待核对' : op.cancel_eligible && op.type === 'PURCHASE'
            ? '排队中' : phase[op.status] || '待核对' }}
        </a-tag>
        <trip-legs :legs="[op.leg]" />
        <small v-if="op.checked_at">上次核对 {{ railwayDateTime(op.checked_at) }}</small>
        <p v-if="op.needs_review">原操作尚未核清，请本人核对。</p>
      </div>
      <div v-if="!closed(op)" class="row controls">
        <a-button v-if="continuable(op)" :disabled="locked" @click="resume(op)">
          {{ op.type === 'CANCEL' ? '继续取消排队' : '继续购票' }}
        </a-button>
        <a-button v-else-if="op.needs_access && (!beforeSubmit(op) || op.status === 'PREPARED')" :disabled="locked" @click="openAccess(op, true)">
          续权核单
        </a-button>
        <a-button :disabled="locked" @click="reconcile(op)"><reload-outlined /> 核对原单</a-button>
        <a-button v-if="enabled && !uncertain && cancelable(op, operations)" danger :disabled="locked" @click="start(op)">
          申请取消排队
        </a-button>
      </div>
    </div>
    <a-modal v-if="current" :visible="true" :mask-closable="false" :width="490" :footer="null"
             :title="renewOnly ? '续期本人核单授权' : cancel ? '本人取消排队' : '本人购票确认'"
             :closable="!working" :keyboard="!working" @cancel="close">
      <div class="summary">
        <strong>第 {{ current.slot + 1 }} 程 · 1 人</strong>
        <trip-legs :legs="[current.leg]" />
        <small>列车始发日 {{ current.leg.run_date }} · 实际上车 {{ railwayDateTime(current.leg.departure) }}</small>
        <p v-if="renewOnly">仅查询本次操作的处理结果，有效期最长 1 小时。</p>
        <p v-else-if="cancel">仅申请取消这笔仍在排队的订单，不能用于退票。</p>
        <p v-else>本次只购买这一程。其他成员和其他乘车段仍需分别确认。</p>
        <a-alert v-if="error" type="warning" show-icon :message="error" />
        <template v-if="stage === 'ACCESS'">
          <p v-if="!renewOnly">{{ cancel ? '授权核对原订单并取消本次排队' : '授权读取本人乘车人、提交本程购票并核单' }}，有效期最长 1 小时。</p>
          <a-button type="primary" block :disabled="busy" :loading="working" @click="authorize">
            {{ renewOnly ? '授权查询原单' : cancel ? '授权本次取消' : '授权本次购票' }}
          </a-button>
        </template>
        <template v-else-if="stage === 'PREPARE'">
          <template v-if="!cancel">
            <a-select v-model:value="passenger" placeholder="选择本人乘车人" :disabled="working"
                      :options="passengers" aria-label="选择本人乘车人" />
            <p v-if="!passengers.length">暂无可选乘车人，请先核对乘车人资料。</p>
          </template>
          <a-button type="primary" block :disabled="busy || (!cancel && !passenger)" :loading="working" @click="prepare">
            {{ cancel ? '核对取消信息' : '核对票价与乘车人' }}
          </a-button>
        </template>
        <template v-else-if="stage === 'REVIEW' && review">
          <strong>乘车人：{{ review.passenger }}</strong>
          <span>确认有效至 {{ railwayDateTime(review.expiresAt) }}</span>
          <div class="challenge">
            <a-input v-model:value="code" placeholder="图片验证码" :maxlength="4" autocomplete="off" :disabled="working" />
            <button type="button" aria-label="更换图片验证码" :disabled="working" @click="refreshCode">
              <img v-if="image" :src="image" alt="验证码" width="90" height="28" />
              <reload-outlined />
            </button>
          </div>
          <a-button type="primary" block :danger="cancel" :disabled="busy || !image || !validCode" :loading="working" @click="submit">
            {{ cancel ? '确认取消本次排队' : '确认购买本程车票' }}
          </a-button>
        </template>
      </div>
    </a-modal>
  </section>
</template>

<script setup>
import {computed, onBeforeUnmount, ref, watch} from 'vue';
import TripLegs from '@/components/trip-legs.vue';
import {railwayDateTime} from '@/utils/trips.mjs';
import {captchaBlob} from '@/utils/ticket-captcha.mjs';
import {authorizeBooking, beforeSubmit, bookingRecord, cancelable, closed, confirmBooking,
  nextPurchase, phase, prepareBooking, reconcileBooking, reviewBooking, startCancellation,
  startPurchase} from '@/utils/trip-booking.mjs';

const props = defineProps(['scope', 'mine', 'me', 'busy', 'canAct']);
const emit = defineEmits(['refresh']);
const operations = computed(() => props.mine.operations || []);
const enabled = computed(() => props.me.mode === 'BOOKING' && props.canAct && !props.mine.completed);
const working = ref(false);
const locked = computed(() => props.busy || working.value);
const current = ref(null);
const uncertain = ref('');
const checking = ref('');
const next = computed(() => enabled.value && !uncertain.value && !current.value &&
  nextPurchase(props.scope, props.mine, props.me.member_id));
const cancel = computed(() => current.value?.type === 'CANCEL');
const renewOnly = ref(false);
const stage = ref('');
const passenger = ref();
const passengers = computed(() => current.value?.passengers?.map(p => ({label: p.label, value: p.passenger_ref})) || []);
const message = ref('');
const error = ref('');
const review = ref();
const image = ref('');
const code = ref('');
const validCode = computed(() => /^[A-Za-z0-9]{4}$/.test(code.value));
let challenge;
let controller;
let lastCheck;

function continuable(op) {
  if (!enabled.value || uncertain.value || !beforeSubmit(op)) return false;
  if (op.type === 'CANCEL') {
    // 核对原订单的最新状态，避免继续使用出票前取得的取消挑战。
    const source = operations.value.find(record => record.id === op.original_id);
    return source?.cancel_eligible === true && ['QUEUED', 'ACCEPTED'].includes(source.status);
  }
  return op.type === 'PURCHASE' && props.scope.status === 'AGREED' && props.scope.active?.id === op.plan_id &&
    !props.scope.pending && !props.scope.blocked.length && op.slot === props.mine.fixed_count;
}

function releaseCode() {
  if (image.value) URL.revokeObjectURL(image.value);
  image.value = code.value = '';
  challenge = undefined;
}

function close() {
  controller?.abort();
  releaseCode();
  current.value = passenger.value = review.value = undefined;
  stage.value = error.value = '';
  working.value = renewOnly.value = false;
}
onBeforeUnmount(close);

// 成员、版本或状态变化时销毁旧挑战。票务已受理的操作只核对，不恢复旧提交界面。
watch(() => [props.scope.active?.id, props.scope.status, props.canAct, props.mine.operations], () => {
  const op = current.value;
  const fresh = operations.value.find(item => item.id === op?.id);
  if (op && !renewOnly.value && (!continuable(op) || (fresh && !beforeSubmit(fresh)))) close();
  // 请求核单只表示工作已登记，必须等到回读状态变化或有更新的核验时间才解除本地阻断。
  const checked = operations.value.find(item => item.id === uncertain.value);
  if ((uncertain.value === 'creating' && operations.value.some(item => !closed(item))) ||
      (checked && (!beforeSubmit(checked) || (checked.checked_at && checked.checked_at !== lastCheck)))) {
    uncertain.value = '';
    message.value = '';
  }
  // 请求核对不是核对完成；只在同一原操作的权威终态回读后清除等待提示。
  const reconciled = operations.value.find(item => item.id === checking.value);
  if (reconciled && closed(reconciled)) {
    checking.value = message.value = '';
  }
});

async function perform(task, fallback, mutation = false) {
  if (locked.value) return;
  controller = new AbortController();
  const {signal} = controller;
  working.value = true;
  message.value = error.value = '';
  checking.value = '';
  try {
    await task(signal);
  } catch (failure) {
    if (signal.aborted) return;
    // 提交或准备的响应不明确时只允许回查。不得用另一操作号、另一验证码自动重发。
    if (mutation) {
      lastCheck = current.value?.checked_at;
      uncertain.value = failure.response?.status < 500 ? '' : current.value?.id || 'creating';
      close();
      message.value = fallback;
      emit('refresh');
    } else if (current.value) error.value = fallback;
    else message.value = fallback;
  } finally {
    if (!signal.aborted) working.value = false;
  }
}

function openAccess(op, renew = false) {
  current.value = op;
  renewOnly.value = renew;
  stage.value = 'ACCESS';
}

function start(original) {
  if (!enabled.value || uncertain.value || current.value ||
      (original ? !cancelable(original, operations.value) : !next.value)) return;
  perform(async signal => {
    const op = original ? await startCancellation(original, signal) : await startPurchase(props.scope.id, next.value, signal);
    if (signal.aborted) return;
    if (continuable(op)) openAccess(op);
    emit('refresh');
  }, '未确认是否已建立操作，请刷新并核对本人记录。', true);
}

function resume(op) {
  if (!continuable(op)) return;
  perform(async signal => {
    const refreshed = await bookingRecord(op, signal);
    if (signal.aborted) return;
    if (!continuable(refreshed)) return emit('refresh');
    // 重开页面后原委托可能仅有核单权限；本人再次授权后才可继续同一意图。
    openAccess(refreshed);
  }, '票务状态已变化，请核对原单。');
}

function authorize() {
  const op = current.value;
  if (!renewOnly.value && !continuable(op)) return;
  perform(async signal => {
    const updated = await authorizeBooking(op, renewOnly.value, signal);
    if (signal.aborted) return;
    if (renewOnly.value || !continuable(updated)) {
      if (!closed(updated)) await reconcileBooking(updated, signal);
      close();
    } else if (updated.status === 'PREPARED') await showReview(updated, signal);
    else {
      current.value = updated;
      stage.value = 'PREPARE';
    }
    emit('refresh');
  }, '暂时无法完成授权或核对，请检查会员登录状态。');
}

function prepare() {
  if (!continuable(current.value) || (!cancel.value && !passenger.value)) return;
  perform(async signal => {
    const updated = await prepareBooking(current.value, passenger.value, signal);
    if (signal.aborted) return;
    if (updated.status === 'PREPARED' && continuable(updated)) await showReview(updated, signal);
    else close();
    emit('refresh');
  }, '尚未核实乘车人、报价或排队状态，请先核对原单。', true);
}

async function loadCode(signal) {
  releaseCode();
  challenge = crypto.randomUUID().replaceAll('-', '');
  const blob = await captchaBlob(challenge, signal);
  if (!signal.aborted) image.value = URL.createObjectURL(blob);
}

function refreshCode() {
  perform(loadCode, '验证码加载失败，请更换验证码。');
}

async function showReview(op, signal) {
  const result = await reviewBooking(op, signal);
  if (signal.aborted) return;
  current.value = op;
  review.value = result;
  passenger.value = undefined;
  stage.value = 'REVIEW';
  try {
    await loadCode(signal);
  } catch {
    if (!signal.aborted) error.value = '验证码加载失败，请更换验证码。';
  }
}

function submit() {
  if (!image.value || !validCode.value || !continuable(current.value)) return;
  perform(async signal => {
    const op = current.value;
    const result = await confirmBooking(op, review.value, challenge, code.value, signal);
    if (signal.aborted) return;
    if (!result) {
      error.value = '验证未通过，请重新核对。';
      await loadCode(signal);
      return;
    }
    lastCheck = op.checked_at;
    uncertain.value = op.id;
    close();
    emit('refresh');
  }, '提交结果待核实，请核对原单，不要再次购买或取消。', true);
}

function reconcile(op) {
  perform(async signal => {
    const requested = await reconcileBooking(op, signal);
    if (signal.aborted) return;
    checking.value = closed(requested) ? '' : op.id;
    message.value = checking.value ? '已请求核对，等待原操作状态更新。' : '';
    emit('refresh');
  }, '核对暂不可用，原操作保留。');
}
</script>

<style scoped>
.summary { display: grid; gap: 12px; overflow-wrap: anywhere; }
.summary p { margin-bottom: 0; }
.ant-tag { margin-left: 8px; }
.challenge { display: flex; gap: 10px; }
.challenge button { background: white; cursor: pointer; padding: 0; display: flex; align-items: center; gap: 6px; border: none; }
.controls { margin-bottom: 0; }
small { color: #596575; }
</style>
