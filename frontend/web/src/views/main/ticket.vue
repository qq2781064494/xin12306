<template>
  <a-tabs v-model:activeKey="activeTab">
    <a-tab-pane key="journey" tab="中转方案">
      <journey-search-view />
    </a-tab-pane>
    <a-tab-pane key="direct" tab="单程余票">
      <p>
        <a-space wrap>
          <a-date-picker v-model:value="params.date" value-format="YYYY-MM-DD"
                         :disabled-date="disabledDate" placeholder="请选择日期" />
          <station-select-view v-model="params.start" width="200px" />
          <station-select-view v-model="params.end" width="200px" />
          <a-button type="primary" @click="search()">查找</a-button>
        </a-space>
      </p>
      <a-table class="railway-ticket-table" row-key="id" :data-source="tickets" :columns="columns"
               :scroll="{x: 1100}" :pagination="pagination" @change="search" :loading="loading">
        <template #bodyCell="{ column, record }">
          <div v-if="column.dataIndex === 'operation'" class="ticket-actions">
            <a-button v-if="isExpired(record)" type="primary" disabled>过期</a-button>
            <a-button v-else type="primary" @click="toOrder(record)">预订</a-button>
            <a-tooltip title="座位销售图">
              <router-link :to="seatLink(record)">
                <a-button aria-label="座位销售图"><bar-chart-outlined /></a-button>
              </router-link>
            </a-tooltip>
            <a-tooltip title="途经车站">
              <a-button aria-label="途经车站" @click="showStation(record)"><environment-outlined /></a-button>
            </a-tooltip>
          </div>
          <template v-else-if="column.dataIndex === 'station'">
            {{ record.start }}<br/>{{ record.end }}
          </template>
          <template v-else-if="column.dataIndex === 'time'">
            {{ boardingDate(record) }} {{ record.startTime }}<br/>
            {{ arrivalDate(record) }} {{ record.endTime }}
          </template>
          <template v-else-if="column.dataIndex === 'duration'">
            {{ durationText(record) }}<br/>{{ arrivalLabel(record) }}
          </template>
          <template v-else-if="column.price">
            <!-- 硬座为零时不展示；其他席别零余票仍显示价格，负数代表未配置。 -->
            <div v-if="column.dataIndex === 'yz' ? record.yz > 0 : record[column.dataIndex] >= 0">
              {{ record[column.dataIndex] }}<br/>{{ record[column.price] }}￥
            </div>
            <div v-else>--</div>
          </template>
        </template>
      </a-table>

      <a-modal style="top: 30px" :width="720" v-model:visible="visible" :title="null" :footer="null" :closable="false">
        <a-table class="railway-station-table" row-key="index" :data-source="stations" :pagination="false" :scroll="{x: 660}">
          <a-table-column key="index" title="站序" data-index="index" :width="60" />
          <a-table-column key="name" title="站名" data-index="name" :width="120" />
          <a-table-column key="inTime" title="进站时间" data-index="inTime" :width="170">
            <template #default="{ record }">{{ stopTimeText(record.inTime, record.arrivalDayOffset) }}</template>
          </a-table-column>
          <a-table-column key="outTime" title="出站时间" data-index="outTime" :width="170">
            <template #default="{ record }">{{ stopTimeText(record.outTime, record.departureDayOffset) }}</template>
          </a-table-column>
          <a-table-column key="stopTime" title="停站时长" data-index="stopTime" :width="120">
            <template #default="{ record }">
              {{ record.index === 1 || record.index === stations.length ? '-' : record.stopTime }}
            </template>
          </a-table-column>
        </a-table>
      </a-modal>
    </a-tab-pane>
  </a-tabs>
</template>

<script setup>
// 随当前路由加载重型控件，首屏不再统一注册。
import ATable, {TableColumn as ATableColumn} from 'ant-design-vue/es/table';
import 'ant-design-vue/es/table/style/css';
import ADatePicker from 'ant-design-vue/es/date-picker';
import 'ant-design-vue/es/date-picker/style/css';
import {onBeforeUnmount, onMounted, provide, ref, shallowRef} from 'vue';
import {notification} from 'ant-design-vue';
import axios from 'axios';
import dayjs from 'dayjs';
import StationSelectView from '@/components/station-select';
import JourneySearchView from '@/components/journey-search.vue';
import router from '@/router';
import {boardingDate, arrivalDate, durationText, arrivalLabel, isExpired, stopTimeText} from '@/utils/railway-time.mjs';

// 单程与中转共享本页车站名录。组件卸载后释放，重新进入查票页时重新取站。
provide('ticketStations', new Map());
const activeTab = ref('journey');
const visible = ref(false);
const params = ref(SessionStorage.get(SESSION_TICKET_PARAMS) || {});
const pagination = ref({total: 0, current: 1, pageSize: 10});
// 两张表只替换整批接口结果，避免在渲染时把每个字段包成响应式对象。
const tickets = shallowRef([]);
const stations = shallowRef([]);
const loading = ref(false);
const columns = [
  {title: '车次编号', dataIndex: 'trainCode', width: 90},
  {title: '车站', dataIndex: 'station', width: 100},
  {title: '时间', dataIndex: 'time', width: 210},
  {title: '历时', dataIndex: 'duration', width: 130},
  ...Object.entries({ydz: '一等座', edz: '二等座', rw: '软卧', yw: '硬卧', yz: '硬座'})
    .map(([key, title]) => ({title, dataIndex: key, price: key + 'Price', width: key === 'yz' ? undefined : 90})),
  {title: '操作', dataIndex: 'operation', width: 180},
];

// 余票和经停互不取消；同一列表只接受最近一次请求，晚到的响应也不能覆盖新数据。
function reader(url, fallback, busy) {
  let current;
  onBeforeUnmount(() => current?.abort());
  return async (query, apply) => {
    current?.abort();
    current = new AbortController();
    const {signal} = current;
    if (busy) busy.value = true;
    try {
      const {data} = await axios.get(url, {params: query, signal});
      if (signal.aborted) return;
      if (!data.success) notification.error({description: data.message || fallback});
      apply(data.success ? data.content : null);
    } catch (error) {
      if (signal.aborted) return;
      apply(null);
      // 401 由会员拦截器统一提示并返回登录页。
      if (error.response?.status !== 401) notification.error({description: fallback});
    } finally {
      if (busy && !signal.aborted) busy.value = false;
    }
  };
}

const readTickets = reader('/business/daily-train-ticket/query-list', '余票查询失败，请稍后重试', loading);
const readStations = reader('/business/daily-train-station/query-by-train-code', '经停查询失败，请稍后重试');

function search({current = 1, pageSize = pagination.value.pageSize} = {}) {
  const {date, start, end, trainCode} = params.value;
  for (const [value, label] of [[date, '日期'], [start, '出发地'], [end, '目的地']]) {
    if (Tool.isEmpty(value)) return notification.error({description: '请输入' + label});
  }
  SessionStorage.set(SESSION_TICKET_PARAMS, params.value);
  return readTickets({page: current, size: pageSize, trainCode, date, start, end}, content => {
    tickets.value = content?.list || [];
    pagination.value = {current: content ? current : 1, pageSize, total: content?.total || 0};
  });
}

// 预订、经停和座位图沿用列车始发日；仅展示和过期判断使用实际乘车日。
function showStation({date, trainCode}) {
  visible.value = true;
  stations.value = [];
  return readStations({date, trainCode}, list => { stations.value = list || []; });
}

function seatLink({date, trainCode, start, startIndex, end, endIndex}) {
  return {path: '/seat', query: {date, trainCode, start, startIndex, end, endIndex}};
}

function toOrder(record) {
  SessionStorage.set(SESSION_ORDER, record);
  router.push('/order');
}

const disabledDate = current => current && (current <= dayjs().add(-1, 'day') || current > dayjs().add(14, 'day'));
onMounted(() => { if (Tool.isNotEmpty(params.value)) search(); });
</script>

<style scoped>
/* 固定三项操作用与原组件相同的 8px 间距，避免每行再创建一层布局组件。 */
.ticket-actions { display: inline-flex; align-items: center; gap: 8px; }
/* Keep real travel dates legible; narrow screens scroll the table rather than squeezing its cells. */
.railway-ticket-table :deep(.ant-table-cell),
.railway-station-table :deep(.ant-table-cell) {
  white-space: nowrap;
}
</style>
