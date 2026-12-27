<template>
  <main class="trips">
    <div class="row toolbar">
      <h2>同行计划</h2>
      <a-tag v-if="localPlanning" color="blue">本机同行 · 仅规划</a-tag>
      <a-tag v-else-if="!demo && me?.mode === 'BOOKING'" color="green">本人逐程购票</a-tag>
      <a-tag v-else color="gold">{{ demo ? '模拟票务 · 仅规划' : '仅规划 · 不购票' }}</a-tag>
      <a-tag v-if="me" :color="draftModel?.enabled ? 'blue' : 'default'">
        {{ draftModel?.enabled ? '委托提取：' + modelName(draftModel.provider, draftModel.name) : '手动填写委托' }}
      </a-tag>
      <a-tooltip title="刷新同行计划">
        <a-button aria-label="刷新同行计划" :disabled="busy" :loading="loading" @click="load()"><reload-outlined /></a-button>
      </a-tooltip>
      <a-button :disabled="busy" @click="editor = 'join'"><link-outlined /> 加入计划</a-button>
      <a-button type="primary" :disabled="busy" @click="editor = 'create'"><plus-outlined /> 创建计划</a-button>
    </div>
    <a-alert v-if="error" type="error" show-icon :message="error" />
    <a-select v-if="trips.length" class="picker" aria-label="我的计划" :value="trip?.id" :disabled="busy || loading"
              :options="trips.map(item => ({value: item.id, label: item.title + ' · ' + tripStatus[item.status]}))"
              @change="id => load(id)" />
    <a-empty v-if="!trip && !loading && !error" description="暂无同行计划" />
    <template v-if="trip && me">
      <div class="row members">
        <span v-for="person in present" :key="person.id">
          <team-outlined /> {{ alias(person.id) }}{{ person.status === 'PAUSED' ? '（暂停）' : '' }}
        </span>
        <a-button v-if="me.is_owner && !paused && present.length < 5 && open" :disabled="busy" @click="invite">
          <user-add-outlined /> 邀请同行
        </a-button>
        <a-button v-if="me.is_owner && !paused && present.filter(item => item.status === 'ACTIVE').length > 1 && open"
                  :disabled="busy" @click="editor = 'return'">
          <plus-outlined /> 新增返程
        </a-button>
        <a-button v-if="open && paused" type="link" :disabled="busy" @click="membership('resume')">恢复参与</a-button>
        <a-popconfirm v-else-if="open" :title="localPlanning ? '确认暂停参与此计划？' : '暂停会清除查票授权并撤回陪同承诺。确认暂停？'" ok-text="暂停" cancel-text="取消"
                      @confirm="membership('pause')">
          <a-button type="link" :disabled="busy">暂停参与</a-button>
        </a-popconfirm>
        <a-popconfirm title="退出后不能重新加入，陪同承诺将撤回，已购车票不变。确认退出？" ok-text="退出" cancel-text="取消"
                      @confirm="membership('leave')">
          <a-button type="link" danger :disabled="busy">退出计划</a-button>
        </a-popconfirm>
      </div>
      <a-tabs v-if="scope" v-model:activeKey="scopeId">
        <a-tab-pane v-for="item in trip.scopes" :key="item.id">
          <template #tab>
            <a-badge :dot="needsResponse(item)">{{ item.title }}</a-badge>
          </template>
        </a-tab-pane>
      </a-tabs>
      <div v-if="scope && mine" :key="scope.id" class="workspace">
        <div>
          <div class="row goal">
            <h3>{{ scope.date }} · {{ scope.destination }}</h3>
            <a-tag color="blue">{{ scopeStatus[scope.status] }}</a-tag>
            <span>{{ scope.latest }} 前到达 · 时差 ≤ {{ scope.max_gap }} 分钟{{ scope.same_train ? ' · 同车' : '' }}</span>
          </div>
          <div v-if="mine.todo || scope.next_check || paused" class="todo" aria-live="polite">
            <strong v-if="paused">已暂停参与</strong>
            <strong v-else-if="mine.todo && mine.todo !== scope.reason">{{ needsResponse(scope) ? '我的待办' : '我的进度' }}：{{ mine.todo }}</strong>
            <div v-if="scope.next_check"><clock-circle-outlined /> 下次检查 {{ railwayDateTime(scope.next_check) }}</div>
          </div>
          <trip-plans :scope="scope" :me="me" :alias="alias" :can-act="canAct" :busy="busy" @submit="submit" />
          <trip-booking v-if="!demo && !localPlanning && (me.mode === 'BOOKING' || mine.operations?.length)"
                        :key="[trip.id, scope.id, me.member_id, me.mode].join(':')"
                        :scope="scope" :mine="mine" :me="me" :busy="busy || loading"
                        :can-act="canAct" @refresh="load()" />
          <a-popconfirm v-if="scope.status === 'AGREED' && !mine.completed && canAct && scope.date <= today()"
                        title="确认本人已完成本次出行？" ok-text="确认" cancel-text="取消"
                        @confirm="submit({path: '/scopes/' + scope.id + '/complete', success: '已记录出行完成'})">
            <a-button :disabled="busy">确认本人出行结束</a-button>
          </a-popconfirm>
          <p v-if="mine.completed">本人已完成出行</p>
          <trip-context v-if="!localPlanning && canAct && (me.context?.memory || me.context?.rule)"
                        :key="[trip.id, scope.id, me.member_id, me.context.memory, me.context.rule, me.model?.enabled].join(':')"
                        :trip-id="trip.id" :scope-id="scope.id" :sources="me.context"
                        :model-enabled="me.model?.enabled" :busy="busy" />
          <section>
            <div class="row">
              <h3><lock-outlined /> {{ localPlanning ? '私人委托' : '我的候选' }}</h3>
              <a-button v-if="canAct" :disabled="busy" :type="mine.mandate ? 'default' : 'primary'" @click="editor = 'mandate'">
                <form-outlined /> {{ mine.mandate ? '修改私人委托' : '填写私人委托' }}
              </a-button>
              <a-button v-if="!localPlanning && mine.mandate && canAct" :disabled="busy" @click="propose()">
                <reload-outlined /> 重新查票
              </a-button>
            </div>
            <div v-if="!demo && !localPlanning && canAct" class="row">
              <span>{{ me.has_access ? '已提交查票授权' : '尚未授权查票' }}</span>
              <a-popconfirm title="允许本计划只读查票，最长 1 小时？" ok-text="授权" cancel-text="取消"
                            @confirm="submit({path: '/trips/' + trip.id + '/me/access', method: 'PUT', grant: true, success: '已提交查票授权'})">
                <a-button :disabled="busy">{{ me.has_access ? '续期授权' : '授权查票' }}</a-button>
              </a-popconfirm>
            </div>
            <p v-if="localPlanning" class="muted">{{ mine.mandate ? '已保存你的出行要求。' : '填写出行要求，与同行者一起规划。' }}本机同行不查票、不购票。</p>
            <p v-if="!localPlanning && mine.observed_at" class="muted">上次查票 {{ railwayDateTime(mine.observed_at) }}</p>
            <p v-if="!localPlanning && mine.mandate && !mine.mandate.share" class="muted">候选行程仅本人可见</p>
            <div v-for="option in localPlanning ? [] : mine.options" :key="option.id" class="row option">
              <trip-legs :legs="option.legs" />
              <a-button v-if="canAct && mine.mandate?.share" :disabled="busy" @click="propose(option.id)">提议乘坐</a-button>
            </div>
            <p v-if="!localPlanning && !mine.options.length" class="muted">暂无候选车次</p>
          </section>
        </div>
        <aside>
          <div v-if="!localPlanning && mine.tool_plan" class="decision">
            <h3><search-outlined />查票计划</h3>
            <p>{{ mine.tool_plan.summary }}</p>
            <small class="muted">{{ mine.tool_plan.status === 'MODEL' ? '模型选择' :
              mine.tool_plan.status === 'FALLBACK' ? '模型不可用，按规则处理' : '根据委托范围确定' }}</small>
          </div>
          <!-- 只使用 /me 的私人决策；共同方案和动态里不混入模型给本人的理由。 -->
          <div v-if="mine.decision" class="decision" aria-live="polite">
            <h3><lock-outlined /> 我的助手</h3>
            <div class="decision-action">
              <strong>{{ actions[mine.decision.action] }} {{ mine.decision.train }}</strong>
              <a-tag :color="decisionStatus[mine.decision.status]?.color">
                {{ decisionStatus[mine.decision.status]?.label }}
              </a-tag>
            </div>
            <p v-if="mine.decision.issue" class="issue">{{ mine.decision.issue }}</p>
            <p>{{ mine.decision.reason }}</p>
            <!-- 仅本人可见。时差由本轮已公开的到站时刻计算，不从待签版本反推私人上限。 -->
            <p v-if="mine.decision.assessment" class="muted">{{ decisionFacts(mine.decision.assessment) }}</p>
            <div v-if="mine.decision.status !== 'RULE'" class="muted">{{ modelName(mine.decision.provider, mine.decision.model) }}</div>
            <div class="muted">{{ railwayDateTime(mine.decision.at) }} · {{ (mine.decision.elapsed_ms / 1000).toFixed(1) }} 秒</div>
          </div>
          <h3><history-outlined /> 计划动态</h3>
          <a-timeline>
            <a-timeline-item v-for="event in events" :key="event.seq">
              <div class="muted">{{ railwayDateTime(event.at) }}</div>
              {{ event.message }}
            </a-timeline-item>
          </a-timeline>
        </aside>
      </div>
      <a-empty v-else description="暂无本人参与的议题" />
    </template>
    <trip-editor v-if="editor" :kind="editor" :busy="busy" :trip="trip" :scope="scope" :me="me" :mine="mine"
                 @close="editor = ''" @save="save" />
    <a-modal v-if="invitation" :visible="true" title="一次性邀请码" :footer="null" @cancel="invitation = null">
      <a-typography-paragraph :copyable="{text: invitation.invitation_id}">
        {{ invitation.invitation_id }}
      </a-typography-paragraph>
      仅限一人使用，有效至 {{ railwayDateTime(invitation.expires_at) }}
    </a-modal>
  </main>
</template>

<script setup>
import {computed, ref, watch} from 'vue';
import {useStore} from 'vuex';
import TripBooking from '@/components/trip-booking.vue';
import TripContext from '@/components/trip-context.vue';
import TripEditor from '@/components/trip-editor.vue';
import TripLegs from '@/components/trip-legs.vue';
import TripPlans from '@/components/trip-plans.vue';
import {decisionFacts, modelName, railwayDateTime, scopeStatus, tripStatus} from '@/utils/trips.mjs';
import useTrips from './useTrips';

const {trips, trip, me, member, scopeId, scope, mine, events, busy, loading, error, load, submit} = useTrips();
const store = useStore();
const demo = computed(() => !!store.state.member.demo || me.value?.mode === 'SIMULATED');
// 本机计划沿用真实会员身份，仅允许维护私人出行条件，不提供查票或订单操作。
const localPlanning = computed(() => me.value?.mode === 'LOCAL_PLANNING');
const draftModel = computed(() => me.value?.mandate_model ?? me.value?.model);
const invitation = ref();
const editor = ref('');
const actions = {
  PROPOSE: '建议乘坐', COUNTER: '提出替代方案', ASK_COMMITMENT: '请求陪同', ASK_USER: '待本人答复', WAIT: '继续等待'
};
const decisionStatus = {
  RULE: {label: '规则判断', color: 'default'},
  MODEL: {label: '模型建议', color: 'green'}, CORRECTED: {label: '建议已校正', color: 'blue'},
  FALLBACK: {label: '已改用规则', color: 'gold'}
};
const present = computed(() => trip.value?.members.filter(item => item.status !== 'LEFT') || []);
const paused = computed(() => member.value?.status === 'PAUSED');
const open = computed(() => ['INVITING', 'ACTIVE', 'PAUSED'].includes(trip.value?.status));
const canAct = computed(() => open.value && !paused.value && !['COMPLETED', 'EXPIRED'].includes(scope.value?.status));
const today = () => railwayDateTime(new Date().toISOString()).slice(0, 10);
const alias = id => (trip.value?.members.find(item => item.id === id)?.alias || '同行成员')
  + (me.value?.member_id === id ? '（我）' : '');

// todo 也可能是后台等待说明。仅标记本人尚未答复的提案和承诺。
function needsResponse(item) {
  if (paused.value || ['COMPLETED', 'EXPIRED'].includes(item.status)) return false;
  const id = me.value.member_id;
  return (item.pending && !item.pending.confirmed.includes(id)) ||
    me.value.commitments.some(c => c.scope_id === item.id && c.provider === id && c.status === 'PENDING');
}

// 权限变更或退出后，及时清除旧议题的私人编辑状态。
watch(scopeId, () => {
  if (editor.value === 'mandate' || editor.value === 'return') editor.value = '';
});

async function save(action) {
  if (await submit(action)) editor.value = '';
}

async function invite() {
  invitation.value = await submit({path: '/trips/' + trip.value.id + '/invitations'});
}

function membership(action) {
  submit({path: '/trips/' + trip.value.id + '/me/' + action, leave: action === 'leave',
    success: {pause: '已暂停参与', resume: '已恢复参与', leave: '已退出计划'}[action]});
}

function propose(optionId) {
  // 提案绑定展示时的生效版本；共同方案只能由服务端协调器整体切换。
  const body = {base_version: scope.value.active?.version || 0};
  if (optionId) body.option_id = optionId;
  else body.refresh = true;
  submit({path: '/scopes/' + scope.value.id + '/proposals', body, success: optionId ? '已提交提议' : '已请求重新查票'});
}
</script>

<style scoped>
.trips { max-width: 1440px; overflow-wrap: anywhere; }
.trips :deep(.row) { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; margin-bottom: 16px; }
.trips :deep(h3), h2 { margin: 0; font-weight: 600; }
.trips :deep(h3) { font-size: 16px; }
.toolbar .ant-tag { max-width: 100%; white-space: normal; margin-right: 0; }
.toolbar .ant-tag:last-of-type { margin-right: auto; }
.picker { width: min(100%, 410px); margin: 10px 0 16px; }
.members :deep(.ant-btn-link) { padding: 0; }
.workspace { display: grid; grid-template-columns: minmax(0, 1fr) minmax(230px, 26%); gap: 32px; }
.todo { padding: 10px 14px; background: #f0f8ff; border-left: 3px solid #1890ff; color: #193d63; }
.trips :deep(section) { margin-top: 20px; padding-top: 18px; border-top: 1px solid #e5e7eb; }
.trips :deep(.option) { justify-content: space-between; padding-top: 12px; border-top: 1px dashed #ddd; }
aside { border-left: 1px solid #e5e7eb; padding-left: 24px; }
.decision { margin-bottom: 18px; padding-bottom: 14px; border-bottom: 1px solid #e5e7eb; }
.decision-action { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin: 12px 0 8px; }
.decision p { margin-bottom: 8px; }
.issue { color: #a65009; }
aside .ant-timeline { margin-top: 22px; max-height: 650px; overflow: auto; padding: 8px 0; }
.muted { color: #596575; font-size: 13px; }
@media (max-width: 1120px) {
  .workspace { grid-template-columns: minmax(0, 1fr); gap: 16px; }
  aside { padding: 16px 0; border-left: none; border-top: 1px solid #e5e7eb; }
}
</style>
