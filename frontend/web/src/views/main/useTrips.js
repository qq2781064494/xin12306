import {computed, onBeforeUnmount, onMounted, ref} from 'vue';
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
  let stopped = false;

  function clearTrip() {
    trip.value = me.value = scopeId.value = undefined;
    events.value = [];
    cursor = 0;
  }

  // 游标按旅行隔离。先取事件再刷新快照，避免把并发到达的事件误计为已读。
  async function load(id = trip.value?.id, polling = false, targetScope) {
    if (stopped || (polling && controller)) return;
    controller?.abort();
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
        let feed;
        try {
          feed = await readTrip(path + '/events?after=' + cursor, signal);
        } catch (failure) {
          // 服务端清理旧事件后从最新可用历史重建快照。
          if (!cursor || failure.response?.status !== 409) throw failure;
          cursor = 0;
          events.value = [];
          feed = await readTrip(path + '/events?after=0', signal);
        }
        // 授权到期等时间驱动状态不一定产生事件；无新事件时也要定期复核。
        if (!polling || Date.now() - lastSnapshot >= 60000 || feed.events.length || error.value) {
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
        if (signal.aborted) return;
        events.value = [...feed.events].reverse().concat(events.value).slice(0, 100);
        cursor = feed.cursor;
      }
      error.value = '';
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

  async function submit({path, body, method, grant, success, leave}) {
    if (busy.value || stopped) return;
    busy.value = true;
    controller?.abort();
    controller = undefined;
    loading.value = false;
    writing = new AbortController();
    try {
      const result = await writeTrip(path, body, method, grant, writing.signal);
      if (stopped) return;
      if (leave) clearTrip();
      if (success) notification.success({message: success});
      await load(result.trip_id || trip.value?.id, false, result.scope_id);
      return result;
    } catch (failure) {
      if (stopped) return;
      notification.error({message: failureMessage(failure, true)});
      // 只读回查，绝不因写超时自动重发创建、表态或撤回操作。
      if (!failure.response || failure.response.status === 409) await load();
    } finally {
      busy.value = false;
    }
  }

  onMounted(() => {
    load();
    // 无人在场时由 Worker 推进任务，页面只订阅有权查看的新增事件。
    timer = setInterval(() => {
      if (trip.value && !document.hidden && !busy.value && !loading.value) load(trip.value.id, true);
    }, 8000);
  });
  onBeforeUnmount(() => {
    stopped = true;
    clearInterval(timer);
    controller?.abort();
    writing?.abort();
  });
  return {trips, trip, me, member, scopeId, scope, mine, events, busy, loading, error, load, submit};
}
