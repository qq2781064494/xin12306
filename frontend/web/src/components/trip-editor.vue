<template>
  <a-modal :visible="true" :title="titles[kind]" :width="560" :confirm-loading="busy"
           :ok-text="commands[kind]" :ok-button-props="{disabled: interpreting}" cancel-text="取消" :mask-closable="false"
           :closable="!busy" :cancel-button-props="{disabled: busy}" @cancel="!busy && emit('close')" @ok="save">
    <a-form ref="editor" layout="vertical" :model="draft" class="trip-fields" @finish="save">
      <template v-if="kind === 'join'">
        <a-form-item label="一次性邀请码" class="wide" name="code" :rules="required">
          <a-input v-model:value="draft.code" autocomplete="off" :maxlength="128" />
        </a-form-item>
      </template>
      <template v-if="kind === 'create' || kind === 'return'">
        <a-form-item :label="kind === 'create' ? '计划名称' : '议题名称'" name="title" class="wide" :rules="required">
          <a-input v-model:value="draft.title" :maxlength="50" placeholder="上海会合" />
        </a-form-item>
        <a-form-item v-if="kind === 'return'" label="同行成员" name="participants" class="wide">
          <a-checkbox-group v-model:value="draft.participants" :options="participants" />
        </a-form-item>
        <a-form-item label="会合站" name="destination" :rules="required">
          <a-input v-model:value="draft.destination" :maxlength="20" placeholder="上海虹桥" />
        </a-form-item>
        <a-form-item label="乘车日期" name="date" :rules="required">
          <a-input v-model:value="draft.date" type="date" :min="today" />
        </a-form-item>
        <a-form-item label="最晚到达" name="latest" :rules="required">
          <a-input v-model:value="draft.latest" type="time" />
        </a-form-item>
        <a-form-item label="到站时差上限（分钟）" name="max_gap" :rules="numberRequired">
          <a-input-number v-model:value="draft.max_gap" :min="0" :max="1440" :precision="0" />
        </a-form-item>
        <a-form-item class="wide">
          <a-checkbox v-model:checked="draft.same_train">所有成员必须同车</a-checkbox>
        </a-form-item>
      </template>
      <a-form-item v-if="kind === 'create' || kind === 'join'" class="wide" label="我的同行昵称" name="alias" :rules="required">
        <a-input v-model:value="draft.alias" :maxlength="20" />
      </a-form-item>
      <template v-if="kind === 'mandate'">
        <p class="wide"><lock-outlined /> {{ scope.title }} · {{ scope.date }} 至 {{ scope.destination }}</p>
        <div v-if="draftModel?.enabled" class="wide request">
          <label for="mandate-text">出行要求</label>
          <a-textarea id="mandate-text" v-model:value="text" :maxlength="500" :disabled="busy || interpreting"
                      :auto-size="{minRows: 2, maxRows: 5}" @keydown.enter.stop
                      placeholder="例如：从杭州东出发，下午两点前到，二等座，预算 100 元。" />
          <div class="request-actions">
            <span>{{ modelName(draftModel.provider, draftModel.name) }}</span>
            <a-button :disabled="busy || !text.trim()" :loading="interpreting" html-type="button" @click="interpret">
              <robot-outlined /> {{ interpreting ? '提取中' : '提取到表单' }}
            </a-button>
          </div>
          <div aria-live="polite">
            <a-alert v-if="interpretError" type="warning" show-icon :message="interpretError" />
            <template v-else-if="review">
              <p>{{ review.status === 'CORRECTED' ? '经校正，' : '' }}{{ review.applied.length
                ? '已填入' + review.applied.join('、') + '，请核对后保存。' : '没有可填入的新条件。' }}</p>
              <p v-for="(question, index) in review.questions" :key="index" class="question">{{ question }}</p>
            </template>
          </div>
        </div>
        <a-form-item label="出发站" name="start" :rules="required">
          <a-input v-model:value="draft.start" placeholder="北京南" :maxlength="20" />
        </a-form-item>
        <a-form-item label="席别" name="seat_type">
          <a-select v-model:value="draft.seat_type" :options="seats" />
        </a-form-item>
        <a-form-item label="最早出发" name="earliest" :rules="required">
          <a-input v-model:value="draft.earliest" type="time" />
        </a-form-item>
        <a-form-item label="最晚到达" name="latest" :rules="required">
          <a-input v-model:value="draft.latest" type="time" />
        </a-form-item>
        <a-form-item label="独自最多等（分钟）" name="solo_wait" :rules="numberRequired">
          <a-input-number v-model:value="draft.solo_wait" :min="0" :max="1440" :precision="0" />
        </a-form-item>
        <a-form-item label="有人陪同最多等（分钟）" name="accompanied_wait" :rules="numberRequired">
          <a-input-number v-model:value="draft.accompanied_wait" :min="0" :max="1440" :precision="0" />
        </a-form-item>
        <a-form-item label="预算上限（元）" name="budget">
          <a-input-number v-model:value="draft.budget" :min="0" :max="100000" :precision="2" placeholder="不限" />
        </a-form-item>
        <a-form-item v-if="draft.transfer" label="至少换乘时间（分钟）" name="min_transfer" :rules="numberRequired">
          <a-input-number v-model:value="draft.min_transfer" :min="5" :max="720" :precision="0" />
        </a-form-item>
        <section v-if="assessment" class="wide extraction-feedback">
          <div role="group" aria-label="评价最近一次提取">
            <span>{{ interpretError ? '上次成功提取' : '本次提取' }}有帮助吗？（选填）</span>
            <a-button v-for="choice in ratings" :key="choice.id" size="small" html-type="button"
                      :aria-pressed="rating === choice.id" :disabled="busy || interpreting"
                      @click="rating = rating === choice.id ? '' : choice.id">
              {{ choice.label }}
            </a-button>
          </div>
          <!-- 原因直接显示，避免在弹窗中再开下拉框，按 Esc 时意外丢掉整份私人草稿。 -->
          <div v-if="assessment.changed.length" role="group" aria-labelledby="change-reason">
            <span id="change-reason">调整了{{ assessment.changed.join('、') }}，原因是？（选填）</span>
            <a-button v-for="choice in reasons" :key="choice.value" size="small" html-type="button"
                      :aria-pressed="reason === choice.value" :disabled="busy || interpreting"
                      @click="reason = reason === choice.value ? 'unspecified' : choice.value">
              {{ choice.label }}
            </a-button>
          </div>
          <small>提取结果经脱敏记录。保存委托时一并提交评价和修改差异。</small>
        </section>
        <div class="wide consent">
          <a-checkbox v-model:checked="draft.prefer_late">偏好晚出发</a-checkbox>
          <a-checkbox v-model:checked="draft.transfer">允许一次同站中转</a-checkbox>
          <a-checkbox v-if="me.mode !== 'LOCAL_PLANNING'" v-model:checked="draft.share">允许向本议题成员共享候选行程</a-checkbox>
          <a-checkbox v-if="!$store.state.member.demo && ['PLANNING_ONLY', 'BOOKING'].includes(me.mode)" v-model:checked="grant">
            {{ me.has_access ? '续期' : '授权' }}本计划只读查票，最长 1 小时
          </a-checkbox>
        </div>
      </template>
      <a-alert v-if="validation" class="wide" type="warning" show-icon :message="validation" />
    </a-form>
  </a-modal>
</template>

<script setup>
import {computed, onBeforeUnmount, ref, watch} from 'vue';
import {interpretMandate, mandateDraft, mandateFeedback, mandatePayload, modelName, railwayDateTime, reviewMandate} from '@/utils/trips.mjs';

const props = defineProps(['kind', 'busy', 'trip', 'scope', 'me', 'mine']);
// 只有私人委托提取使用单独的模型配置。旧版 API 没有该字段时仍沿用原模型。
const draftModel = computed(() => props.me?.mandate_model ?? props.me?.model);
const emit = defineEmits(['close', 'save']);
const titles = {create: '创建同行计划', join: '加入同行计划', return: '新增返程议题', mandate: '我的私人委托'};
const commands = {create: '创建计划', join: '加入计划', return: '新增返程', mandate: '保存委托'};
const seats = window.SEAT_TYPE_ARRAY.map(item => ({label: item.desc, value: item.code}));
const today = railwayDateTime(new Date().toISOString()).slice(0, 10);
const required = [{required: true, whitespace: true, message: '请填写此项'}];
const numberRequired = [{required: true, type: 'number', message: '请填写分钟数'}];
const editor = ref();
const validation = ref('');
const grant = ref(false);
const participants = (props.trip?.members || []).filter(item => item.status === 'ACTIVE')
  .map(item => ({label: item.alias, value: item.id}));

// 弹窗只在打开时复制草稿，关闭即释放，不把其他议题或会员的条件带入下次编辑。
function initialDraft() {
  if (props.kind === 'mandate') return mandateDraft(props.scope, props.mine?.mandate);
  if (props.kind === 'join') return {alias: '', code: ''};
  const target = {destination: '', date: today, latest: '23:59', max_gap: 30, same_train: false};
  return props.kind === 'return'
    ? {...target, title: '返程', participants: participants.map(item => item.value)}
    : {...target, title: '', alias: ''};
}
const draft = ref(initialDraft());
const text = ref('');
const interpreting = ref(false);
const review = ref();
const interpretError = ref('');
const origins = ref({});
const latest = ref();
const rating = ref('');
const reason = ref('unspecified');
const ratings = [{id: 'good', label: '有帮助'}, {id: 'bad', label: '没帮助'}];
const reasons = [
  {value: 'misunderstood', label: '原要求被误解或漏填'},
  {value: 'changed_mind', label: '我改主意了'}, {value: 'new_condition', label: '新增了条件'}
];
const assessment = computed(() => mandateFeedback(draft.value, origins.value, latest.value, reason.value, rating.value));
// 变更范围扩大或缩小时不把旧原因套到其他字段上。
watch(() => assessment.value?.changed.join(','), () => { reason.value = 'unspecified'; });
let request;

// 关闭或切换议题时丢弃未完成的提取，避免迟到响应进入另一份私人草稿。
onBeforeUnmount(() => request?.abort());

async function interpret() {
  if (props.busy || interpreting.value || !text.value.trim()) return;
  const before = {...draft.value};
  request = new AbortController();
  interpreting.value = true;
  review.value = null;
  validation.value = interpretError.value = '';
  try {
    const result = await interpretMandate(props.trip.id, before.scope_id, text.value, request.signal);
    if (request.signal.aborted) return;
    const {next, applied, origins: sources} = reviewMandate(draft.value, before, result.fields, result.draft_id, origins.value);
    draft.value = next;
    origins.value = sources;
    latest.value = result.draft_id;
    reason.value = 'unspecified';
    rating.value = '';
    review.value = {applied, questions: result.questions, status: result.status};
    editor.value.clearValidate();
  } catch (error) {
    if (request.signal.aborted) return;
    const detail = error.response?.data?.detail;
    interpretError.value = typeof detail === 'string' ? detail : '暂时无法提取，仍可手动填写。';
  } finally {
    interpreting.value = false;
  }
}

async function save() {
  if (props.busy || interpreting.value) return;
  validation.value = '';
  try { await editor.value.validate(); } catch { return; }
  const body = {...draft.value};
  if (body.alias) body.alias = body.alias.trim();
  if (props.kind === 'join') {
    // 仅将单段邀请码放入路径，不能由输入决定 API 地址。
    if (!/^[A-Za-z0-9_-]+$/.test(body.code.trim())) {
      validation.value = '邀请码格式有误。';
      return;
    }
    emit('save', {path: '/invitations/' + body.code.trim() + '/accept', body: {alias: body.alias}, success: '已加入同行计划'});
  } else if (props.kind === 'mandate') {
    if (body.start.trim() === props.scope.destination) {
      validation.value = '出发站和会合站不能相同。';
      return;
    }
    if (body.earliest > body.latest) {
      validation.value = '最早出发不能晚于最晚到达。';
      return;
    }
    if (body.solo_wait > body.accompanied_wait) {
      validation.value = '陪同等待上限不能少于独自等待上限。';
      return;
    }
    if (!body.transfer && !body.min_transfer) body.min_transfer = 30;
    if (assessment.value) body.feedback = assessment.value.feedback;
    emit('save', {path: '/trips/' + props.trip.id + '/me/mandate', method: 'PUT',
      body: mandatePayload(body), grant: grant.value, success: '已保存私人委托'});
  } else {
    if (body.date < today || body.participants?.length < 2) {
      validation.value = body.date < today ? '乘车日期不能早于今天。' : '请至少选择两位同行成员。';
      return;
    }
    body.title = body.title.trim();
    body.destination = body.destination.trim();
    const path = props.kind === 'return' ? '/trips/' + props.trip.id + '/scopes' : '/trips';
    emit('save', {path, body, success: props.kind === 'return' ? '已新增返程议题' : '已创建同行计划'});
  }
}
</script>

<style scoped>
.trip-fields { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 16px; }
.trip-fields :deep(.ant-form-item) { min-width: 0; margin-bottom: 16px; }
.trip-fields :deep(.ant-input-number) { width: 100%; }
.wide { grid-column: 1 / -1; overflow-wrap: anywhere; }
.request { margin-bottom: 16px; padding-bottom: 12px; border-bottom: 1px solid #e5e7eb; }
.request label { display: block; margin-bottom: 8px; }
.request-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-top: 8px; }
.request-actions span { flex: 1 1 120px; font-size: 13px; color: #596575; }
.request p, .request .ant-alert { margin: 8px 0 0; }
.question { color: #a65009; }
.extraction-feedback { display: grid; gap: 8px; padding: 12px; margin-bottom: 16px; background: #f4f7fb; border-radius: 6px; }
.extraction-feedback > div { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; }
.extraction-feedback > div > span { flex: 1 1 130px; }
.extraction-feedback #change-reason { flex-basis: 100%; }
.extraction-feedback button { min-height: 32px; }
.extraction-feedback button[aria-pressed="true"] { color: #16599e; border-color: #2878bd; background: #eaf4ff; }
.extraction-feedback small { color: #53677d; }
.consent { display: grid; gap: 10px; }
.consent :deep(.ant-checkbox-wrapper) { margin: 0; }
@media (max-width: 480px) {
  .trip-fields { grid-template-columns: minmax(0, 1fr); }
}
</style>
