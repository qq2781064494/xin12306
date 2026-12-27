<template>
  <section aria-label="本人参考资料">
    <a-button class="toggle" type="link" :aria-expanded="open" @click="toggle">
      <lock-outlined /> 本人参考资料 <up-outlined v-if="open" /><down-outlined v-else />
    </a-button>
    <div v-if="open">
      <a-radio-group v-model:value="kind" button-style="solid" aria-label="资料来源">
        <a-radio-button v-if="sources.memory" value="memory">历史偏好</a-radio-button>
        <a-radio-button v-if="sources.rule" value="rule">规则证据</a-radio-button>
      </a-radio-group>
      <div class="fields">
        <label>
          {{ kind === 'memory' ? '本人会话 ID' : '文档空间' }}
          <a-input v-model:value="target" :disabled="waiting" :maxlength="100" autocomplete="off" />
        </label>
        <label>
          {{ kind === 'memory' ? '个人记忆凭据' : '知识库凭据' }}（仅本次）
          <a-input-password v-model:value="credential" :disabled="waiting" autocomplete="off"
                            :visibility-toggle="false" :spellcheck="false" />
        </label>
        <label class="wide">
          问题
          <a-textarea v-model:value="query" :disabled="waiting" :maxlength="500" :auto-size="{minRows: 2, maxRows: 5}"
                      :placeholder="kind === 'memory' ? '例如：上次返程选了哪种席别？' : '例如：儿童票有哪些乘车条件？'" />
        </label>
      </div>
      <div class="row">
        <a-checkbox v-if="modelEnabled" v-model:checked="allowModel" :disabled="waiting">
          允许 Codex CLI 根据本次资料整理建议
        </a-checkbox>
        <a-button type="primary" :loading="waiting" :disabled="busy || !ready" @click="search">
          <search-outlined /> {{ waiting ? '查询中' : '查询资料' }}
        </a-button>
        <a-button type="link" @click="clear">{{ waiting ? '取消查询' : '清空' }}</a-button>
      </div>
      <div aria-live="polite">
        <a-alert v-if="error" type="warning" :message="error" show-icon />
        <template v-else-if="result">
          <a-alert v-if="result.coverage === 'no_evidence' || !result.items.length"
                   type="warning" message="没有找到相关资料，仍需本人核实。" show-icon />
          <template v-else>
            <div class="row">
              <strong>仅本人可见</strong>
              <a-tag v-if="result.coverage === 'unverified'" color="gold">规则待核实</a-tag>
              <a-tag v-else>历史偏好</a-tag>
              <span v-if="result.release" class="source">发布版本：{{ result.release }}</span>
            </div>
            <p v-if="result.status === 'FALLBACK'" class="notice">未获得可用的模型建议，仅显示原始资料。</p>
            <article v-for="item in result.items" :key="item.id">
              <div class="source">
                <span v-if="item.document_id">文档 {{ item.document_id }} · 版本 {{ item.version_id }} · </span>
                {{ kind === 'memory' ? '记忆' : '证据' }} {{ item.id }}
              </div>
              <p>{{ item.text }}</p>
              <div v-for="(suggestion, index) in item.suggestions" :key="index" class="suggestion">
                <strong><robot-outlined /> {{ describe(suggestion) }}</strong>
                <p>{{ suggestion.explanation }}</p>
              </div>
            </article>
          </template>
        </template>
      </div>
    </div>
  </section>
</template>

<script setup>
import {computed, onBeforeUnmount, ref, watch} from 'vue';
import {queryPrivateContext} from '@/utils/trips.mjs';

const props = defineProps(['tripId', 'scopeId', 'sources', 'modelEnabled', 'busy']);
const open = ref(false);
const kind = ref(props.sources.memory ? 'memory' : 'rule');
const target = ref('');
const query = ref('');
const credential = ref('');
const allowModel = ref(false);
const result = ref();
const error = ref('');
const waiting = ref(false);
let request;
const ready = computed(() => props.sources[kind.value] && target.value.trim() && query.value.trim() && credential.value.trim());

// 按会员和议题挂载；切换来源或关闭时立即释放资料和密码框。迟到的 HTTP 结果不得显示。
function clear() {
  request?.abort();
  target.value = query.value = credential.value = error.value = '';
  allowModel.value = waiting.value = false;
  result.value = undefined;
}

function toggle() {
  if (open.value) clear();
  open.value = !open.value;
}

watch(kind, clear);
watch([target, query], () => {
  result.value = undefined;
  error.value = '';
});
onBeforeUnmount(clear);

async function search() {
  if (props.busy || waiting.value || !ready.value) return;
  request = new AbortController();
  const {signal} = request;
  waiting.value = true;
  result.value = undefined;
  error.value = '';
  try {
    const pending = queryPrivateContext(props.tripId, {
      scope_id: props.scopeId, kind: kind.value, target: target.value, query: query.value,
      credential: credential.value, allow_model: props.modelEnabled && allowModel.value
    }, signal);
    credential.value = '';
    allowModel.value = false;
    const response = await pending;
    if (!signal.aborted) result.value = response;
  } catch (failure) {
    // 禁止显示或记录 Axios 异常、原始响应与服务端回显的凭据。
    if (signal.aborted) return;
    const status = failure.response?.status;
    if ([401, 403].includes(status)) error.value = '资料授权无效或已到期，请核对本人凭据。';
    else if (status === 422) error.value = '请核对资料来源、范围及凭据格式。';
    else error.value = '本次资料暂不可用，未修改委托。';
  } finally {
    if (!signal.aborted) waiting.value = false;
  }
}

function describe({field, value}) {
  if (field === 'seat_type') return '建议席别：' + (window.SEAT_TYPE_ARRAY.find(s => s.code === value)?.desc || value);
  if (field === 'prefer_late' && ['true', 'false'].includes(value)) return value === 'true' ? '建议优先晚出发' : '建议优先早出发';
  return '规则参考：' + value;
}
</script>

<style scoped>
.toggle { padding: 0; margin-bottom: 10px; }
.fields { display: grid; gap: 12px 16px; grid-template-columns: repeat(2, minmax(0, 1fr)); margin: 14px 0; }
.fields label { display: grid; gap: 6px; min-width: 0; }
.wide { grid-column: 1 / -1; }
.source { color: #596575; font-size: 13px; }
.notice { color: #a65009; }
article { border-top: 1px dashed #ddd; padding: 12px 0; }
article p { margin: 6px 0; white-space: pre-wrap; }
.suggestion { padding-left: 10px; border-left: 3px solid #1890ff; margin-top: 10px; }
@media (max-width: 590px) {
  .fields { grid-template-columns: minmax(0, 1fr); }
}
</style>
