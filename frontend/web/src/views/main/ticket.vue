<template>
  <a-tabs v-model:activeKey="activeTab">
    <a-tab-pane key="journey" tab="中转方案">
      <journey-search-view />
    </a-tab-pane>
    <a-tab-pane key="direct" tab="单程余票">
  <p>
    <a-space wrap>
      <a-date-picker v-model:value="params.date" valueFormat="YYYY-MM-DD" :disabled-date="disabledDate" placeholder="请选择日期"></a-date-picker>
      <station-select-view v-model="params.start" width="200px"></station-select-view>
      <station-select-view v-model="params.end" width="200px"></station-select-view>
      <a-button type="primary" @click="handleQuery()">查找</a-button>
    </a-space>
  </p>
  <a-table class="railway-ticket-table" :dataSource="dailyTrainTickets"
           :columns="columns"
           :scroll="{x: 1100}"
           :pagination="pagination"
           @change="handleTableChange"
           :loading="loading">
    <template #bodyCell="{ column, record }">
      <template v-if="column.dataIndex === 'operation'">
        <a-space>
          <a-button type="primary" @click="toOrder(record)" :disabled="isExpire(record)">{{isExpire(record) ? "过期" : "预订"}}</a-button>
          <a-tooltip title="座位销售图">
            <router-link :to="{
            path: '/seat',
            query: {
              date: record.date,
              trainCode: record.trainCode,
              start: record.start,
              startIndex: record.startIndex,
              end: record.end,
              endIndex: record.endIndex
            }
          }">
              <a-button aria-label="座位销售图"><bar-chart-outlined /></a-button>
            </router-link>
          </a-tooltip>
          <a-tooltip title="途经车站">
            <a-button aria-label="途经车站" @click="showStation(record)"><environment-outlined /></a-button>
          </a-tooltip>
        </a-space>
      </template>
      <template v-else-if="column.dataIndex === 'station'">
        {{record.start}}<br/>
        {{record.end}}
      </template>
      <template v-else-if="column.dataIndex === 'time'">
        {{boardingDate(record)}} {{record.startTime}}<br/>
        {{arrivalDate(record)}} {{record.endTime}}
      </template>
      <template v-else-if="column.dataIndex === 'duration'">
        {{durationText(record)}}<br/>
        {{arrivalLabel(record)}}
      </template>
      <template v-else-if="column.dataIndex === 'ydz'">
        <div v-if="record.ydz >= 0">
          {{record.ydz}}<br/>
          {{record.ydzPrice}}￥
        </div>
        <div v-else>
          --
        </div>
      </template>
      <template v-else-if="column.dataIndex === 'edz'">
        <div v-if="record.edz >= 0">
          {{record.edz}}<br/>
          {{record.edzPrice}}￥
        </div>
        <div v-else>
          --
        </div>
      </template>
      <template v-else-if="column.dataIndex === 'rw'">
        <div v-if="record.rw >= 0">
          {{record.rw}}<br/>
          {{record.rwPrice}}￥
        </div>
        <div v-else>
          --
        </div>
      </template>
      <template v-else-if="column.dataIndex === 'yw'">
        <div v-if="record.yw >= 0">
          {{record.yw}}<br/>
          {{record.ywPrice}}￥
        </div>
        <div v-else>
          --
        </div>
      </template>
      <template v-else-if="column.dataIndex === 'yz'">
        <div v-if="record.yz > 0">{{record.yz}}<br/>{{record.yzPrice}}￥</div>
        <div v-else>--</div>
      </template>
    </template>
  </a-table>

  <!-- 途经车站 -->
  <a-modal style="top: 30px" :width="720" v-model:visible="visible" :title="null" :footer="null" :closable="false">
    <a-table class="railway-station-table" :data-source="stations" :pagination="false" :scroll="{x: 660}">
      <a-table-column key="index" title="站序" data-index="index" :width="60" />
      <a-table-column key="name" title="站名" data-index="name" :width="120" />
      <a-table-column key="inTime" title="进站时间" data-index="inTime" :width="170">
        <template #default="{ record }">
          {{stopTimeText(record.inTime, record.arrivalDayOffset)}}
        </template>
      </a-table-column>
      <a-table-column key="outTime" title="出站时间" data-index="outTime" :width="170">
        <template #default="{ record }">
          {{stopTimeText(record.outTime, record.departureDayOffset)}}
        </template>
      </a-table-column>
      <a-table-column key="stopTime" title="停站时长" data-index="stopTime" :width="120">
        <template #default="{ record }">
          {{record.index === 1 || record.index === stations.length ? '-' : record.stopTime}}
        </template>
      </a-table-column>
    </a-table>
  </a-modal>
    </a-tab-pane>
  </a-tabs>
</template>

<script>
import { defineComponent, ref, onMounted } from 'vue';
import {notification} from "ant-design-vue";
import axios from "axios";
import StationSelectView from "@/components/station-select";
import dayjs from "dayjs";
import router from "@/router";
import JourneySearchView from "@/components/journey-search.vue";
import {boardingDate, arrivalDate, durationText, arrivalLabel, isExpired, stopTimeText} from "@/utils/railway-time.mjs";

export default defineComponent({
  name: "ticket-view",
  components: {StationSelectView, JourneySearchView},
  setup() {
    const activeTab = ref("journey");
    const visible = ref(false);
    let dailyTrainTicket = ref({
      id: undefined,
      date: undefined,
      trainCode: undefined,
      start: undefined,
      startPinyin: undefined,
      startTime: undefined,
      startIndex: undefined,
      end: undefined,
      endPinyin: undefined,
      endTime: undefined,
      endIndex: undefined,
      ydz: undefined,
      ydzPrice: undefined,
      edz: undefined,
      edzPrice: undefined,
      rw: undefined,
      rwPrice: undefined,
      yw: undefined,
      ywPrice: undefined,
      createTime: undefined,
      updateTime: undefined,
    });
    const dailyTrainTickets = ref([]);
    // 分页的三个属性名是固定的
    const pagination = ref({
      total: 0,
      current: 1,
      pageSize: 10,
    });
    let loading = ref(false);
    const params = ref({});
    const columns = [
    {
      title: '车次编号',
      dataIndex: 'trainCode',
      key: 'trainCode',
      width: 90,
    },
    {
      title: '车站',
      dataIndex: 'station',
      width: 100,
    },
    {
      title: '时间',
      dataIndex: 'time',
      width: 210,
    },
    {
      title: '历时',
      dataIndex: 'duration',
      width: 130,
    },
    {
      title: '一等座',
      dataIndex: 'ydz',
      key: 'ydz',
      width: 90,
    },
    {
      title: '二等座',
      dataIndex: 'edz',
      key: 'edz',
      width: 90,
    },
    {
      title: '软卧',
      dataIndex: 'rw',
      key: 'rw',
      width: 90,
    },
    {
      title: '硬卧',
      dataIndex: 'yw',
      key: 'yw',
      width: 90,
    },
    {
      title: '硬座',
      dataIndex: 'yz',
      key: 'yz',
    },
    {
      title: '操作',
      dataIndex: 'operation',
      width: 180,
    },
    ];


    const handleQuery = (param) => {
      if (Tool.isEmpty(params.value.date)) {
        notification.error({description: "请输入日期"});
        return;
      }
      if (Tool.isEmpty(params.value.start)) {
        notification.error({description: "请输入出发地"});
        return;
      }
      if (Tool.isEmpty(params.value.end)) {
        notification.error({description: "请输入目的地"});
        return;
      }
      if (!param) {
        param = {
          page: 1,
          size: pagination.value.pageSize
        };
      }

      // 保存查询参数
      SessionStorage.set(SESSION_TICKET_PARAMS, params.value);

      loading.value = true;
      axios.get("/business/daily-train-ticket/query-list", {
        params: {
          page: param.page,
          size: param.size,
          trainCode: params.value.trainCode,
          date: params.value.date,
          start: params.value.start,
          end: params.value.end
        }
      }).then((response) => {
        loading.value = false;
        let data = response.data;
        if (data.success) {
          dailyTrainTickets.value = data.content.list;
          // 设置分页控件的值
          pagination.value.current = param.page;
          pagination.value.total = data.content.total;
        } else {
          notification.error({description: data.message});
        }
      });
    };

    const handleTableChange = (page) => {
      // console.log("看看自带的分页参数都有啥：" + JSON.stringify(page));
      pagination.value.pageSize = page.pageSize;
      handleQuery({
        page: page.current,
        size: page.pageSize
      });
    };

    const toOrder = (record) => {
      dailyTrainTicket.value = Tool.copy(record);
      SessionStorage.set(SESSION_ORDER, dailyTrainTicket.value);
      router.push("/order")
    };

    // ---------------------- 途经车站 ----------------------
    const stations = ref([]);
    const showStation = record => {
      visible.value = true;
      axios.get("/business/daily-train-station/query-by-train-code", {
        params: {
          date: record.date,
          trainCode: record.trainCode
        }
      }).then((response) => {
        let data = response.data;
        if (data.success) {
          stations.value = data.content;
        } else {
          notification.error({description: data.message});
        }
      });
    };

    // 不能选择今天以前及两周以后的日期
    const disabledDate = current => {
      return current && (current <= dayjs().add(-1, 'day') || current > dayjs().add(14, 'day'));
    };

    // 判断是否过期
    const isExpire = (record) => {
      // A passenger boarding after midnight must not expire on the original departure date.
      return isExpired(record);
    };

    onMounted(() => {
      //  "|| {}"是常用技巧，可以避免空指针异常
      params.value = SessionStorage.get(SESSION_TICKET_PARAMS) || {};
      if (Tool.isNotEmpty(params.value)) {
        handleQuery({
          page: 1,
          size: pagination.value.pageSize
        });
      }
    });

    return {
      activeTab,
      dailyTrainTicket,
      visible,
      dailyTrainTickets,
      pagination,
      columns,
      handleTableChange,
      handleQuery,
      loading,
      params,
      boardingDate,
      arrivalDate,
      durationText,
      arrivalLabel,
      stopTimeText,
      toOrder,
      showStation,
      stations,
      disabledDate,
      isExpire
    };
  },
});
</script>

<style scoped>
/* Keep real travel dates legible; narrow screens scroll the table rather than squeezing its cells. */
.railway-ticket-table :deep(.ant-table-cell),
.railway-station-table :deep(.ant-table-cell) {
  white-space: nowrap;
}
</style>
