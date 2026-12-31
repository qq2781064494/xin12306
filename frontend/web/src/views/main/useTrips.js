import {computed, onBeforeUnmount, onMounted, ref, watch} from 'vue';
import {useStore} from 'vuex';
import {notification} from 'ant-design-vue';
import {readTrip, writeTrip} from '@/utils/trips.mjs';

// 不把 API 的请求体、地址或完整异常写到页面或日志，以免泄露私人条件和邀请码。
function failureMessage(error, writing = false) {
  const status = error.response?.status;
  const detail = error.response?.data?.detail;
  if (typeof detail === 'string') return detail;
  if (status === 409) return '安排已更新，请核对最新版本。';
  if (status === 403) return '没有执行该操作的权限。';
  if (status === 404) return '计划或邀请已失效。';
  if (status === 422) return '请核对输入的条件。';
  if (error.config?.url === '/ticketing-auth/delegations') return '票务授权暂不可用，未提交委托。';
  if (writing && !status) return '操作结果待核对，请刷新计划查看最新进展。';
  return '同行服务暂不可用，请稍后刷新。';
}

export default function useTrips() {
  const store = useStore();
  const trips = ref([]);
  const trip = ref();
  const me = ref();
  const events = ref([]);
  const scopeId = ref();
  const scope = computed(() => trip.value?.scopes.find(item => item.id === scopeId.value));
  const mine = computed(() => me.value?.scopes.find(item => item.id === scopeId.value));
  const member = computed(() => trip.value?.members.find(item => item.id === me.value?.member_id));
  const busy = ref(false);
  const loading = ref(false);
  const error = ref('');
  let cursor = 0;
  let lastSnapshot = 0;
  let controller;
  let writing;
  let timer;
  let followup;
  let stopped = false;

  function clearTrip() {
    trip.value = me.value = scopeId.value = undefined;
    events.value = [];
    cursor = 0;
  }

  function cancelRead() {
    clearTimeout(followup);
    followup = undefined;
    controller?.abort();
    controller = undefined;
    loading.value = false;
  }

  // 游标按旅行隔离。先取事件再刷新快照，避免把并发到达的事件误计为已读。
  async function load(id = trip.value?.id, mode = 'refresh', targetScope) {
    const polling = mode !== 'refresh';
    if (stopped || !store.state.member.token) return;
    if (polling && (controller || busy.value || document.hidden || id !== trip.value?.id)) return;
    cancelRead();
    controller = new AbortController();
    const {signal} = controller;
    loading.value = !polling;
    if (id !== trip.value?.id) clearTrip();
    try {
      if (!polling) {
        const list = await readTrip('/trips', signal);
        if (signal.aborted) return;
        trips.value = list.trips;
        if (!list.trips.some(item => item.id === id)) {
          clearTrip();
          id = list.trips[0]?.id;
        }
      }
      if (id) {
        const path = '/trips/' + id;
        let feed, reset = false;
        try {
          feed = await readTrip(path + '/events?after=' + cursor, signal);
        } catch (failure) {
          // 旧计划迟到的 409 不得清空当前游标；等重读事件和快照都成功再整体替换。
          if (signal.aborted) return;
          if (!cursor || failure.response?.status !== 409) throw failure;
          reset = true;
          feed = await readTrip(path + '/events?after=0', signal);
        }
        if (signal.aborted) return;
        // 复核延期、授权到期等变化可能没有事件；动作后的回查和每分钟兜底仍取快照。
        if (mode !== 'idle' || reset || Date.now() - lastSnapshot >= 60000 || feed.events.length || error.value) {
          const [shared, own] = await Promise.all([readTrip(path, signal), readTrip(path + '/me', signal)]);
          if (signal.aborted) return;
          trip.value = shared;
          me.value = own;
          lastSnapshot = Date.now();
          const entry = trips.value.find(item => item.id === id);
          if (entry) entry.status = shared.status;
          const selected = targetScope || scopeId.value;
          scopeId.value = shared.scopes.find(item => item.id === selected)?.id || shared.scopes[0]?.id;
        }
        if (reset || feed.events.length) {
          events.value = [...feed.events].reverse().concat(reset ? [] : events.value).slice(0, 100);
        }
        cursor = feed.cursor;
      }
      error.value = '';
      return true;
    } catch (failure) {
      if (signal.aborted) return;
      if ([401, 403, 404].includes(failure.response?.status)) clearTrip();
      error.value = failureMessage(failure);
    } finally {
      if (!signal.aborted) {
        loading.value = false;
        controller = undefined;
      }
    }
  }

  // 写后仅追读本计划。首次仍有到期任务时再查一次，等待其他人答复不加快轮询。
  function follow(id, sid, last = false) {
    if (!id || id !== trip.value?.id || document.hidden || me.value?.mode === 'LOCAL_PLANNING') return;
    followup = setTimeout(async () => {
      followup = undefined;
      const updated = await load(id, 'follow');
      if (!last && updated && trip.value?.scopes.some(item => item.id === sid && Date.parse(item.next_check) <= Date.now())) {
        follow(id, sid, true);
      }
    }, last ? 700 : 200);
  }

  async function submit({path, body, method, grant, success, leave}) {
    if (busy.value || stopped || !store.state.member.token) return;
    busy.value = true;
    cancelRead();
    writing = new AbortController();
    const {signal} = writing;
    const id = trip.value?.id;
    const sid = scopeId.value;
    try {
      const result = await writeTrip(path, body, method, grant, signal);
      if (signal.aborted || id !== trip.value?.id) return;
      if (leave) clearTrip();
      if (success) notification.success({message: success});
      const updated = await load(result.trip_id || trip.value?.id, 'refresh', result.scope_id);
      if (signal.aborted) return;
      const item = trip.value?.scopes.find(s => s.id === sid);
      const verify = body?.decision === 'CONFIRM' && item?.pending &&
        item.participants.every(mid => item.pending.confirmed.includes(mid));
      if (updated && (verify || /\/(?:me\/(?:mandate|access|resume)|proposals|responses|withdraw)$/.test(path))) {
        follow(id, sid);
      }
      return result;
    } catch (failure) {
      if (signal.aborted || id !== trip.value?.id) return;
      notification.error({message: failureMessage(failure, true)});
      // 只读回查，绝不因写超时自动重发创建、表态或撤回操作。
      if (!failure.response || failure.response.status === 409) await load();
    } finally {
      if (!signal.aborted) busy.value = false;
    }
  }

  function onVisibility() {
    if (document.hidden && !loading.value) cancelRead();
  }

  // 路由跳转前会员令牌就可能失效，立即隔离在途请求、计划列表和私人视图。
  watch(() => store.state.member.token, token => {
    cancelRead();
    writing?.abort();
    busy.value = false;
    trips.value = [];
    clearTrip();
    error.value = '';
    if (token) load();
  }, {flush: 'sync'});

  onMounted(() => {
    load();
    document.addEventListener('visibilitychange', onVisibility);
    // 无人在场时由 Worker 推进任务，页面只订阅有权查看的新增事件。
    timer = setInterval(() => {
      if (trip.value && !followup) load(trip.value.id, 'idle');
    }, 8000);
  });
  onBeforeUnmount(() => {
    stopped = true;
    clearInterval(timer);
    document.removeEventListener('visibilitychange', onVisibility);
    cancelRead();
    writing?.abort();
  });
  return {trips, trip, me, member, scopeId, scope, mine, events, busy, loading, error, load, submit};
}
