<template>
  <section>
    <a-alert v-if="error" type="error" :message="error" show-icon />
    <a-form v-if="canManage" layout="vertical" class="source-register" @finish="register">
      <a-form-item label="来源配置"><a-select v-model:value="configRef" :options="configs.map(c => ({ value: c.id, label: c.id + ' · ' + c.kind }))" style="width: 100%" /></a-form-item>
      <a-form-item><a-button html-type="submit" :loading="busy"><PlusOutlined /> 登记来源</a-button></a-form-item>
    </a-form>
    <a-table :data-source="rows" :columns="columns" row-key="id" :scroll="{ x: 950 }">
      <template #bodyCell="{ column, record }">
        <template v-if="column.key === 'schedule'">
          <span>{{ record.enabled ? record.interval_seconds / 60 + ' 分钟' : '已暂停' }}</span>
        </template>
        <template v-if="column.key === 'revision'">{{ record.release_id || '尚未发布' }}</template>
        <template v-if="column.key === 'checked'">{{ record.last_checked ? new Date(record.last_checked * 1000).toLocaleString() : '尚未同步' }}</template>
        <template v-if="column.key === 'coverage'"><a-tag v-if="record.counts?.warnings" color="orange">{{ record.counts.warnings }} 项待核对</a-tag><span v-else>静态来源</span></template>
        <template v-if="column.key === 'actions'"><a v-if="canRefresh" @click="refresh(record)">立即同步</a></template>
      </template>
    </a-table>
  </section>
</template>

<script setup>
// 随当前路由加载重型控件，首屏不再统一注册。
import ATable from 'ant-design-vue/es/table';
import 'ant-design-vue/es/table/style/css';
import { computed, onMounted, onUnmounted, ref } from "vue";
const props = defineProps({ api: Object, identity: Object });
const emit = defineEmits(["updated", "task"]);
const rows = ref([]), configs = ref([]), configRef = ref(), error = ref(""), busy = ref(false);
const canManage = computed(() => props.identity?.capabilities.includes("sources.manage"));
const canRefresh = computed(() => canManage.value || props.identity?.capabilities.includes("sources.refresh"));
const columns = [{ title: "来源", dataIndex: "id" }, { title: "项目", dataIndex: "project" },
  { title: "周期", key: "schedule" }, { title: "当前快照", key: "revision" },
  { title: "最近检查", key: "checked" }, { title: "覆盖", key: "coverage" }, { title: "错误", dataIndex: "last_error" }, { title: "操作", key: "actions" }];
async function perform(action) {
  busy.value = true; error.value = "";
  try { await action(); } catch (e) {
    const detail = e.response?.data?.detail;
    error.value = Array.isArray(detail) ? detail.map(item => item.msg).join("；") : detail || e.message;
  }
  finally { busy.value = false; }
}
async function load() { rows.value = (await props.api.get("/auth/sources")).data; }
async function register() {
  await perform(async () => { await props.api.post("/admin/sources", { config_ref: configRef.value }); await load(); emit("updated"); });
}
async function refresh(row) {
  await perform(async () => { await props.api.post("/auth/tasks/source-refresh", { source_id: row.id }); await load(); emit("task"); });
}
let timer;
onMounted(async () => {
  await perform(async () => {
    await load();
    if (canManage.value) configs.value = (await props.api.get("/admin/source-configs")).data;
  });
  timer = setInterval(() => perform(load), 15000);
});
onUnmounted(() => clearInterval(timer));
</script>

<style scoped>
.source-register { display: grid; grid-template-columns: minmax(0, 280px) max-content; gap: 12px; align-items: end; }
@media (max-width: 600px) { .source-register { grid-template-columns: minmax(0, 1fr); } }
</style>
