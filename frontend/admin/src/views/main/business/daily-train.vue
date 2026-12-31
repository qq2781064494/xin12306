<template>
  <section class="timetable-batch">
    <a-space wrap size="large">
      <strong>车次日批</strong>
      <a-badge :status="batch.automaticEnabled ? 'success' : 'default'"
               :text="batch.automaticEnabled ? '自动执行已开启' : '自动执行已关闭'" />
      <span>基础模板 {{batch.templateCount || 0}} 趟</span>
      <span>滚动窗口 {{batch.horizonDays || 15}} 天</span>
      <span>下次执行 {{batch.nextRunAt || '-'}}</span>
      <a-button type="primary" :loading="batchSubmitting" :disabled="batch.lastRun?.status === 'RUNNING'" @click="runBatch">
        <template #icon><play-circle-outlined /></template>
        立即补跑
      </a-button>
      <a-tooltip title="刷新日批状态">
        <a-button aria-label="刷新日批状态" :loading="batchLoading" @click="refreshBatch">
          <reload-outlined />
        </a-button>
      </a-tooltip>
    </a-space>
    <div v-if="batch.lastRun" class="timetable-batch-progress">
      <a-space wrap>
        <a-tag :color="batchColor(batch.lastRun.status)">{{batchLabel(batch.lastRun.status)}}</a-tag>
        <span>{{triggerLabel(batch.lastRun.triggerType)}}</span>
        <span>进度 {{batch.lastRun.completedRuns}} / {{batch.lastRun.totalRuns}}</span>
        <span>新增 {{batch.lastRun.createdRuns}}</span>
        <span>已存在 {{batch.lastRun.skippedRuns}}</span>
        <span>未完成 {{batch.lastRun.failedRuns}}</span>
        <span>开始 {{batch.lastRun.startedAt}}</span>
        <span v-if="batch.lastRun.finishedAt">完成 {{batch.lastRun.finishedAt}}</span>
      </a-space>
      <a-progress v-if="batch.lastRun.status === 'RUNNING'"
                  :percent="Math.floor(100 * batch.lastRun.completedRuns / Math.max(1, batch.lastRun.totalRuns))"
                  status="active" size="small" />
      <a-alert v-if="batch.lastRun.errorMessage" :message="batch.lastRun.errorMessage"
               :type="batch.lastRun.status === 'FAILED' ? 'error' : 'warning'" show-icon />
    </div>
    <a-collapse v-if="batch.history?.length" ghost>
      <a-collapse-panel key="history" header="执行记录">
        <a-table :data-source="batch.history" :pagination="false" size="small" row-key="id" :scroll="{x: 1000}">
          <a-table-column title="触发方式" data-index="triggerType">
            <template #default="{record}">{{triggerLabel(record.triggerType)}}</template>
          </a-table-column>
          <a-table-column title="状态" data-index="status">
            <template #default="{record}">
              <a-tag :color="batchColor(record.status)">{{batchLabel(record.status)}}</a-tag>
            </template>
          </a-table-column>
          <a-table-column title="开始时间" data-index="startedAt" />
          <a-table-column title="完成时间" data-index="finishedAt" />
          <a-table-column title="新增运行" data-index="createdRuns" />
          <a-table-column title="已有运行" data-index="skippedRuns" />
          <a-table-column title="未完成" data-index="failedRuns" />
        </a-table>
      </a-collapse-panel>
    </a-collapse>
  </section>
  <p>
    <a-space wrap>
      <a-date-picker v-model:value="params.date" valueFormat="YYYY-MM-DD" placeholder="请选择日期" />
      <train-select-view v-model="params.code" width="200px"></train-select-view>
      <a-button type="primary" @click="handleQuery()">刷新</a-button>
      <router-link to="/base/train">
        <a-button><template #icon><plus-outlined /></template>录入基础车次</a-button>
      </router-link>
      <a-button @click="onClickGenDaily">指定日期补跑</a-button>
    </a-space>
  </p>
  <a-table :dataSource="dailyTrains"
           :columns="columns"
           :scroll="{x: 1200}"
           :pagination="pagination"
           @change="handleTableChange"
           :loading="loading">
    <template #bodyCell="{ column, record }">
      <template v-if="column.dataIndex === 'operation'">
        <a-space>
          <a-popconfirm
              title="删除后不可恢复，确认删除?"
              @confirm="onDelete(record)"
              ok-text="确认" cancel-text="取消">
            <a style="color: red">删除</a>
          </a-popconfirm>
          <a @click="onEdit(record)">编辑</a>
        </a-space>
      </template>
      <template v-else-if="column.dataIndex === 'type'">
        <span v-for="item in TRAIN_TYPE_ARRAY" :key="item.code">
          <span v-if="item.code === record.type">
            {{item.desc}}
          </span>
        </span>
      </template>
    </template>
  </a-table>
  <a-modal v-model:visible="visible" title="每日车次" @ok="handleOk"
           ok-text="确认" cancel-text="取消">
    <a-form :model="dailyTrain" :label-col="{span: 4}" :wrapper-col="{ span: 20 }">
      <a-form-item label="日期">
        <a-date-picker v-model:value="dailyTrain.date" valueFormat="YYYY-MM-DD" placeholder="请选择日期" />
      </a-form-item>
      <a-form-item label="车次编号">
        <train-select-view v-model="dailyTrain.code" @change="onChangeCode"></train-select-view>
      </a-form-item>
      <a-form-item label="车次类型">
        <a-select v-model:value="dailyTrain.type">
          <a-select-option v-for="item in TRAIN_TYPE_ARRAY" :key="item.code" :value="item.code">
            {{item.desc}}
          </a-select-option>
        </a-select>
      </a-form-item>
      <a-form-item label="始发站">
        <a-input v-model:value="dailyTrain.start" />
      </a-form-item>
      <a-form-item label="始发站拼音">
        <a-input v-model:value="dailyTrain.startPinyin" />
      </a-form-item>
      <a-form-item label="出发时间">
        <a-time-picker v-model:value="dailyTrain.startTime" valueFormat="HH:mm:ss" placeholder="请选择时间" />
      </a-form-item>
      <a-form-item label="终点站">
        <a-input v-model:value="dailyTrain.end" />
      </a-form-item>
      <a-form-item label="终点站拼音">
        <a-input v-model:value="dailyTrain.endPinyin" />
      </a-form-item>
      <a-form-item label="到站时间">
        <a-time-picker v-model:value="dailyTrain.endTime" valueFormat="HH:mm:ss" placeholder="请选择时间" />
      </a-form-item>
    </a-form>
  </a-modal>
  <a-modal v-model:visible="genDailyVisible" title="生成车次" @ok="handleGenDailyOk"
           :confirm-loading="genDailyLoading" ok-text="确认" cancel-text="取消">
    <a-form :model="genDaily" :label-col="{span: 4}" :wrapper-col="{ span: 20 }">
      <a-form-item label="日期">
        <a-date-picker v-model:value="genDaily.date" placeholder="请选择日期"/>
      </a-form-item>
    </a-form>
  </a-modal>
</template>

<script>
// 随当前路由加载重型控件，首屏不再统一注册。
import ATable, {TableColumn as ATableColumn} from 'ant-design-vue/es/table';
import 'ant-design-vue/es/table/style/css';
import ADatePicker from 'ant-design-vue/es/date-picker';
import 'ant-design-vue/es/date-picker/style/css';
import ATimePicker from 'ant-design-vue/es/time-picker';
import 'ant-design-vue/es/time-picker/style/css';
import { defineComponent, ref, onMounted, onBeforeUnmount } from 'vue';
import {notification} from "ant-design-vue";
import axios from "axios";
import TrainSelectView from "@/components/train-select";
import dayjs from 'dayjs';

export default defineComponent({
  name: "daily-train-view",
  components: {ATable, ADatePicker, ATimePicker, ATableColumn, TrainSelectView},
  setup() {
    const batch = ref({});
    const batchLoading = ref(false);
    const batchSubmitting = ref(false);
    let batchTimer;
    let disposed = false;
    const batchLabel = status => ({
      RUNNING: '执行中', SUCCESS: '完成', PARTIAL: '部分完成', FAILED: '失败', INTERRUPTED: '已中断'
    }[status] || status);
    const batchColor = status => ({
      RUNNING: 'processing', SUCCESS: 'success', PARTIAL: 'warning', FAILED: 'error', INTERRUPTED: 'warning'
    }[status] || 'default');
    const triggerLabel = trigger => ({
      STARTUP: '启动补齐', DAILY: '每日定时', MANUAL: '手动补跑', RECOVERY: '中断恢复'
    }[trigger] || trigger);
    // 只在日批运行期间轮询；离开页面后释放定时器，后台任务继续独立执行。
    const applyBatch = data => {
      if (disposed) return;
      const wasRunning = batch.value.lastRun?.status === 'RUNNING';
      batch.value = data;
      clearTimeout(batchTimer);
      if (data.lastRun?.status === 'RUNNING') {
        batchTimer = setTimeout(refreshBatch, 2000);
      } else if (wasRunning) {
        handleQuery({page: pagination.value.current, size: pagination.value.pageSize});
      }
    };
    const refreshBatch = async () => {
      batchLoading.value = true;
      try {
        const {data} = await axios.get("/business/admin/daily-train/batch/status");
        if (data.success) applyBatch(data.content);
        else if (!disposed) notification.error({description: data.message});
      } catch (error) {
        if (!disposed) notification.error({description: error.response?.data?.message || '日批状态读取失败'});
      } finally {
        batchLoading.value = false;
      }
    };
    const runBatch = async () => {
      batchSubmitting.value = true;
      try {
        const {data} = await axios.post("/business/admin/daily-train/batch/run");
        if (data.success) applyBatch(data.content);
        else notification.error({description: data.message});
      } catch (error) {
        notification.error({description: error.response?.data?.message || '日批启动失败'});
      } finally {
        batchSubmitting.value = false;
      }
    };
    onBeforeUnmount(() => {
      disposed = true;
      clearTimeout(batchTimer);
    });
    const TRAIN_TYPE_ARRAY = window.TRAIN_TYPE_ARRAY;
    const visible = ref(false);
    let dailyTrain = ref({
      id: undefined,
      date: undefined,
      code: undefined,
      type: undefined,
      start: undefined,
      startPinyin: undefined,
      startTime: undefined,
      end: undefined,
      endPinyin: undefined,
      endTime: undefined,
      createTime: undefined,
      updateTime: undefined,
    });
    const dailyTrains = ref([]);
    // 分页的三个属性名是固定的
    const pagination = ref({
      total: 0,
      current: 1,
      pageSize: 10,
    });
    let loading = ref(false);
    let params = ref({
      code: null
    });
    const genDaily = ref({
      date: null
    });
    const genDailyVisible = ref(false);
    const genDailyLoading = ref(false);
    const columns = [
    {
      title: '日期',
      dataIndex: 'date',
      key: 'date',
    },
    {
      title: '车次编号',
      dataIndex: 'code',
      key: 'code',
    },
    {
      title: '车次类型',
      dataIndex: 'type',
      key: 'type',
    },
    {
      title: '始发站',
      dataIndex: 'start',
      key: 'start',
    },
    {
      title: '始发站拼音',
      dataIndex: 'startPinyin',
      key: 'startPinyin',
    },
    {
      title: '出发时间',
      dataIndex: 'startTime',
      key: 'startTime',
    },
    {
      title: '终点站',
      dataIndex: 'end',
      key: 'end',
    },
    {
      title: '终点站拼音',
      dataIndex: 'endPinyin',
      key: 'endPinyin',
    },
    {
      title: '到站时间',
      dataIndex: 'endTime',
      key: 'endTime',
    },
    {
      title: '操作',
      dataIndex: 'operation'
    }
    ];

    const onAdd = () => {
      dailyTrain.value = {};
      visible.value = true;
    };

    const onEdit = (record) => {
      dailyTrain.value = window.Tool.copy(record);
      visible.value = true;
    };

    const onDelete = (record) => {
      axios.delete("/business/admin/daily-train/delete/" + record.id).then((response) => {
        const data = response.data;
        if (data.success) {
          notification.success({description: "删除成功！"});
          handleQuery({
            page: pagination.value.current,
            size: pagination.value.pageSize,
          });
        } else {
          notification.error({description: data.message});
        }
      });
    };

    const handleOk = () => {
      axios.post("/business/admin/daily-train/save", dailyTrain.value).then((response) => {
        let data = response.data;
        if (data.success) {
          notification.success({description: "保存成功！"});
          visible.value = false;
          handleQuery({
            page: pagination.value.current,
            size: pagination.value.pageSize
          });
        } else {
          notification.error({description: data.message});
        }
      });
    };

    const handleQuery = (param) => {
      if (!param) {
        param = {
          page: 1,
          size: pagination.value.pageSize
        };
      }
      loading.value = true;
      axios.get("/business/admin/daily-train/query-list", {
        params: {
          page: param.page,
          size: param.size,
          code: params.value.code,
          date: params.value.date
        }
      }).then((response) => {
        loading.value = false;
        let data = response.data;
        if (data.success) {
          dailyTrains.value = data.content.list;
          // 设置分页控件的值
          pagination.value.current = param.page;
          pagination.value.total = data.content.total;
        } else {
          notification.error({description: data.message});
        }
      });
    };

    const handleTableChange = (pagination) => {
      // console.log("看看自带的分页参数都有啥：" + pagination);
      handleQuery({
        page: pagination.current,
        size: pagination.pageSize
      });
    };

    const onChangeCode = (train) => {
      // 清空选择只清除车次号；切换模板时保留当前运行记录的主键。
      if (!train?.code) return;
      const template = {...train};
      delete template.id;
      Object.assign(dailyTrain.value, template);
    };

    const onClickGenDaily = () => {
      genDailyVisible.value = true;
    };

    const handleGenDailyOk = () => {
      if (!genDaily.value.date) {
        notification.warning({description: '请选择始发日期'});
        return;
      }
      let date = dayjs(genDaily.value.date).format("YYYY-MM-DD");
      genDailyLoading.value = true;
      axios.get("/business/admin/daily-train/gen-daily/" + date).then((response) => {
        genDailyLoading.value = false;
        let data = response.data;
        if (data.success) {
          notification.success({description: "生成成功！"});
          genDailyVisible.value = false;
          handleQuery({
            page: pagination.value.current,
            size: pagination.value.pageSize
          });
        } else {
          notification.error({description: data.message});
        }
      });
    };

    onMounted(() => {
      refreshBatch();
      handleQuery({
        page: 1,
        size: pagination.value.pageSize
      });
    });

    return {
      batch,
      batchLoading,
      batchSubmitting,
      batchLabel,
      batchColor,
      triggerLabel,
      refreshBatch,
      runBatch,
      TRAIN_TYPE_ARRAY,
      dailyTrain,
      visible,
      dailyTrains,
      pagination,
      columns,
      handleTableChange,
      handleQuery,
      loading,
      onAdd,
      handleOk,
      onEdit,
      onDelete,
      onChangeCode,
      params,
      genDaily,
      genDailyVisible,
      handleGenDailyOk,
      onClickGenDaily,
      genDailyLoading
    };
  },
});
</script>

<style scoped>
/* 日批元数据与运行列表使用整行区域，长日期和进度在窄屏自然换行。 */
.timetable-batch {
  padding: 0 0 16px;
  margin-bottom: 16px;
  border-bottom: 1px solid #e8e8e8;
}
.timetable-batch-progress { margin-top: 12px; }
</style>
