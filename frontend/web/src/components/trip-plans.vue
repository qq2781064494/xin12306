<template>
  <section aria-label="共同方案">
    <div class="row">
      <h3>共同方案</h3>
      <a-tag v-if="scope.active" color="green">已达成 v{{ scope.active.version }}</a-tag>
      <a-tag v-if="scope.pending" color="blue">待确认 v{{ scope.pending.version }}</a-tag>
    </div>
    <a-alert v-if="scope.blocked.length" type="warning" show-icon
             :message="'暂停推进：' + scope.blocked.map(alias).join('、')" />
    <p v-if="scope.reason" class="reason">{{ scope.reason }}</p>
    <template v-if="scope.active || scope.pending">
      <div v-for="row in comparePlans(scope)" :key="row.id" class="comparison">
        <div>
          <strong>{{ alias(row.id) }}</strong>
          <div v-if="scope.pending" class="response">
            <span v-if="row.confirmed" class="agreed"><check-outlined /> 已确认</span>
            <span v-else>待确认</span>
          </div>
        </div>
        <div v-if="scope.active">
          <small>生效 v{{ scope.active.version }}</small>
          <trip-legs v-if="row.active" :legs="row.active.legs" />
          <span v-else>未参与</span>
        </div>
        <div v-if="scope.pending">
          <small :class="{changed: row.changed}">待确认 v{{ scope.pending.version }}
            {{ scope.active ? row.changed ? ' · 有变更' : ' · 不变' : '' }}
          </small>
          <trip-legs v-if="row.pending" :legs="row.pending.legs" />
        </div>
      </div>
      <div class="row">
        <span v-if="scope.active">原到站时差 {{ scope.active.gap }} 分钟</span>
        <strong v-if="scope.pending">拟到站时差 {{ scope.pending.gap }} 分钟</strong>
        <span>{{ capacity[(scope.pending || scope.active).capacity] }}</span>
        <small v-if="!scope.pending && scope.active?.checked_at">核验于 {{ railwayDateTime(scope.active.checked_at) }}</small>
      </div>
      <p v-for="(item, index) in (scope.pending || scope.active).conditions" :key="index">
        {{ alias(item.provider) }} 陪同 {{ alias(item.beneficiary) }} 在 {{ item.place }} 等到 {{ railwayDateTime(item.until) }}
      </p>
      <div v-if="scope.pending" :key="scope.pending.id" class="row">
        <span v-if="scope.pending.expires_at">答复截止 {{ railwayDateTime(scope.pending.expires_at) }}</span>
        <template v-if="!scope.pending.confirmed.includes(me.member_id) && canAct">
          <a-popconfirm :title="'确认同行方案 v' + scope.pending.version + '？此操作不购票。'" ok-text="确认" cancel-text="取消"
                        @confirm="decide(scope.pending, 'CONFIRM')">
            <a-button type="primary" :disabled="busy">确认 v{{ scope.pending.version }}</a-button>
          </a-popconfirm>
          <a-button :disabled="busy" @click="decide(scope.pending, 'DECLINE')">拒绝此版</a-button>
        </template>
      </div>
    </template>
    <p v-else-if="!scope.reason">暂无共同方案</p>
    <!-- 待承诺组合还没有签字版本，直接展示服务端按成员权限投影的候选。 -->
    <details v-if="scope.alternatives.length" :open="!scope.pending">
      <summary>候选组合（{{ scope.alternatives.length }}）</summary>
      <div v-for="plan in scope.alternatives" :key="plan.digest" class="alternative">
        <strong>时差 {{ plan.gap }} 分钟</strong>
        <div v-for="item in plan.conditions" :key="item.beneficiary">
          需要 {{ alias(item.provider) }} 在 {{ item.place }} 陪同 {{ alias(item.beneficiary) }} 至 {{ railwayDateTime(item.until) }}
        </div>
        <div v-for="path in plan.paths" :key="path.member_id" class="row">
          <small>{{ alias(path.member_id) }}</small>
          <trip-legs :legs="path.legs" />
        </div>
      </div>
    </details>
  </section>
  <section v-if="commitments.length" aria-label="陪同承诺">
    <h3>陪同承诺</h3>
    <div v-for="item in commitments" :key="item.id" class="row">
      <div>
        <strong>{{ alias(item.provider) }} 陪同 {{ alias(item.beneficiary) }}</strong>
        <div>{{ item.place }} · {{ item.from ? railwayDateTime(item.from) + ' 至 ' : '等到 ' }}{{ railwayDateTime(item.until) }}</div>
        <small v-if="item.status === 'PENDING'">答复截止 {{ railwayDateTime(item.expires_at) }}</small>
      </div>
      <a-tag>{{ commitmentStatus[item.status] }}</a-tag>
      <template v-if="me.member_id === item.provider">
        <template v-if="item.status === 'PENDING' && canAct">
          <a-button type="primary" :disabled="busy" @click="answer(item, true)">同意陪同</a-button>
          <a-button :disabled="busy" @click="answer(item, false)">拒绝陪同</a-button>
        </template>
        <a-popconfirm v-if="item.status === 'ACCEPTED'" title="撤回陪同承诺并重新协商？" ok-text="撤回" cancel-text="取消"
                      @confirm="emit('submit', {path: '/commitments/' + item.id + '/withdraw', success: '已撤回承诺'})">
          <a-button danger :disabled="busy">撤回承诺</a-button>
        </a-popconfirm>
      </template>
    </div>
  </section>
</template>

<script setup>
import {computed} from 'vue';
import TripLegs from '@/components/trip-legs.vue';
import {comparePlans, railwayDateTime} from '@/utils/trips.mjs';

const props = defineProps(['scope', 'me', 'alias', 'canAct', 'busy']);
const emit = defineEmits(['submit']);
const capacity = {UNVERIFIED: '全员余票未核验', UNKNOWN: '余票待核实', INSUFFICIENT: '全员余票不足',
  FEASIBLE_AT_CHECK: '核验时全员有票，未锁座'};
const commitmentStatus = {PENDING: '待答复', ACCEPTED: '已同意', WITHDRAWN: '已撤回', DECLINED: '已拒绝', EXPIRED: '已过期'};
const commitments = computed(() => props.me.commitments.filter(item => item.scope_id === props.scope.id));

// 上方确认弹层以提案 ID 为 key。轮询出现新提案时销毁旧弹层，不能把点击转给新版。
function decide(plan, decision) {
  emit('submit', {path: '/proposals/' + plan.id + '/decisions',
    body: {decision, digest: plan.digest}, success: '已记录本人答复'});
}

function answer(item, accept) {
  emit('submit', {path: '/commitments/' + item.id + '/responses', body: {accept}, success: '已答复陪同请求'});
}
</script>

<style scoped>
.comparison { display: grid; grid-template-columns: minmax(72px, 0.36fr) repeat(2, minmax(0, 1fr)); gap: 12px; border-top: 1px solid #eee; padding: 14px 0; }
.comparison > :nth-child(2):last-child { grid-column: 2 / -1; }
.response, small { font-size: 13px; color: #596575; }
.changed { color: #a65009; }
.agreed { color: #267544; }
.reason { margin: 10px 0; }
details { margin-top: 14px; }
.alternative { margin-top: 12px; padding-top: 12px; border-top: 1px solid #eee; }
summary { cursor: pointer; color: #1668b6; }
@media (max-width: 780px) {
  .comparison { grid-template-columns: minmax(0, 1fr); gap: 6px; }
  .comparison > :nth-child(2):last-child { grid-column: 1; }
  .response { display: inline; margin-left: 8px; }
}
</style>
