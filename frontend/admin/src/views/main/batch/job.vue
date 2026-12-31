<template>
  <div class="job">
    <p>
      <a-button type="primary" @click="handleAdd()">
        新增
      </a-button>&nbsp;
      <a-button type="primary" :loading="loading" @click="handleQuery()">
        刷新
      </a-button>
    </p>
    <a-alert v-if="queryError" type="error" show-icon :message="queryError" style="margin-bottom: 16px" />
    <a-table :dataSource="jobs"
             :columns="columns"
             :row-key="record => record.group + ':' + record.name"
             :loading="loading">
      <template #bodyCell="{ column, record }">
        <template v-if="column.dataIndex === 'operation'">
          <a-space>
            <a-popconfirm
                title="手动执行会立即执行一次，确定执行？"
                ok-text="是"
                cancel-text="否"
                @confirm="handleRun(record)"
            >
              <a-button type="primary" size="small">
                手动执行
              </a-button>
            </a-popconfirm>
            <a-popconfirm
                title="确定重启？"
                ok-text="是"
                cancel-text="否"
                @confirm="handleResume(record)"
            >
              <a-button v-show="record.state === 'PAUSED' || record.state === 'ERROR'" type="primary" size="small">
                重启
              </a-button>
            </a-popconfirm>
            <a-popconfirm
                title="确定暂停？"
                ok-text="是"
                cancel-text="否"
                @confirm="handlePause(record)"
            >
              <a-button v-show="record.state === 'NORMAL' || record.state === 'BLOCKED'" type="primary" size="small">
                暂停
              </a-button>
            </a-popconfirm>
            <a-button type="primary" @click="handleEdit(record)" size="small">
              编辑
            </a-button>
            <a-popconfirm
                title="删除后不可恢复，确认删除?"
                ok-text="是"
                cancel-text="否"
                @confirm="handleDelete(record)"
            >
              <a-button type="danger" size="small">
                删除
              </a-button>
            </a-popconfirm>
          </a-space>
        </template>
      </template>
    </a-table>

    <a-modal
        title="定时任务"
        v-model:visible="modalVisible"
        :confirm-loading="modalLoading"
        @ok="handleModalOk"
    >
      <a-form :model="job" :label-col="{ span: 6 }" :wrapper-col="{ span: 18 }">
        <a-form-item label="类名">
          <a-input v-model:value="job.name" />
        </a-form-item>
        <a-form-item label="描述">
          <a-input v-model:value="job.description" />
        </a-form-item>
        <a-form-item label="分组">
          <a-input v-model:value="job.group" :disabled="!!job.state"/>
        </a-form-item>
        <a-form-item label="表达式">
          <a-input v-model:value="job.cronExpression" />
          <div class="ant-alert ant-alert-success">
            每5秒执行一次：0/5 * * * * ?
            <br>
            每5分钟执行一次：* 0/5 * * * ?
          </div>
        </a-form-item>
      </a-form>
    </a-modal>
  </div>
</template>

<script>
// 随当前路由加载重型控件，首屏不再统一注册。
import ATable from 'ant-design-vue/es/table';
import 'ant-design-vue/es/table/style/css';
import { defineComponent, onMounted, ref } from 'vue';
import axios from 'axios';
import { notification } from 'ant-design-vue';

export default defineComponent({
  components: {ATable},
  name: 'batch-job-view',
  setup () {
    const jobs = ref([]);
    const loading = ref(false);
    const queryError = ref('');
    const requestOptions = {timeout: 15000};

    // Every failed request must release its loading state and show an actionable message.
    const requestError = (error, action) => {
      if (error.code === 'ECONNABORTED') return action + '：请求超时，请检查跑批服务后重试';
      const status = error.response?.status;
      if (status === 404) return action + '（HTTP 404）：接口不存在，请检查票务网关地址';
      if (status === 503) return action + '（HTTP 503）：跑批服务不可用，请检查服务是否启动';
      if (!error.response) return action + '：无法连接票务服务，请检查网关后重试';
      return action + '（HTTP ' + status + '）：' + (error.response.data?.message || '请稍后重试');
    };

    const columns = [{
      title: '分组',
      dataIndex: 'group',
    }, {
      title: '类名',
      dataIndex: 'name',
    }, {
      title: '描述',
      dataIndex: 'description',
    }, {
      title: '状态',
      dataIndex: 'state',
    }, {
      title: '表达式',
      dataIndex: 'cronExpression',
    }, {
      title: '上次时间',
      dataIndex: 'preFireTime',
    }, {
      title: '下次时间',
      dataIndex: 'nextFireTime',
    }, {
      title: '操作',
      dataIndex: 'operation'
    }];

    const handleQuery = async () => {
      if (loading.value) return;
      loading.value = true;
      queryError.value = '';
      try {
        const {data} = await axios.get('/batch/admin/job/query', requestOptions);
        if (data.success) {
          jobs.value = data.content;
        } else {
          queryError.value = data.message || '任务列表加载失败';
        }
      } catch (error) {
        queryError.value = requestError(error, '任务列表加载失败');
      } finally {
        loading.value = false;
      }
    };

    // -------- 表单 ---------
    const job = ref();
    job.value = {};
    const modalVisible = ref(false);
    const modalLoading = ref(false);
    const postJob = async (action, payload, successText) => {
      try {
        const {data} = await axios.post('/batch/admin/job/' + action, payload, requestOptions);
        if (!data.success) {
          notification.error({description: data.message || '操作失败'});
          return false;
        }
        notification.success({description: successText});
        return true;
      } catch (error) {
        notification.error({description: requestError(error, '任务操作失败')});
        return false;
      }
    };

    const handleModalOk = async () => {
      if (modalLoading.value) return;
      modalLoading.value = true;
      try {
        const action = job.value.state ? 'reschedule' : 'add';
        if (await postJob(action, job.value, '保存成功！')) {
          modalVisible.value = false;
          await handleQuery();
        }
      } finally {
        modalLoading.value = false;
      }
    };

    /**
     * 新增
     */
    const handleAdd = () => {
      modalVisible.value = true;
      job.value = {
        group: 'DEFAULT'
      };
    };

    /**
     * 编辑
     */
    const handleEdit = (record) => {
      modalVisible.value = true;
      job.value = Tool.copy(record);
    };

    /**
     * 删除
     */
    const handleDelete = async (record) => {
      if (await postJob('delete', {
        name: record.name,
        group: record.group
      }, '删除成功！')) await handleQuery();
    };

    /**
     * 暂停
     */
    const handlePause = async (record) => {
      if (await postJob('pause', {
        name: record.name,
        group: record.group
      }, '暂停成功！')) await handleQuery();
    };

    /**
     * 重启
     */
    const handleResume = async (record) => {
      // Resuming a paused trigger uses /resume; /reschedule edits its cron schedule.
      if (await postJob('resume', record, '重启成功！')) await handleQuery();
    };

    /**
     * 手动执行
     */
    const handleRun = async (record) => {
      await postJob('run', record, '手动执行成功！');
    };

    const getEnumValue = (key, obj) => {
      return Tool.getEnumValue(key, obj);
    };

    onMounted(() => {
      console.log('index mounted!');
      handleQuery();
    });

    return {
      columns,
      jobs,
      loading,
      queryError,
      handleQuery,

      handleAdd,
      handleEdit,
      handleDelete,
      handleResume,
      handlePause,
      job,
      modalVisible,
      modalLoading,
      handleModalOk,
      getEnumValue,
      handleRun
    };
  }
})
</script>

<style scoped>
</style>
