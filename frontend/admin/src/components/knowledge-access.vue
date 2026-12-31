<template>
  <a-drawer :visible="visible" title="凭证与授权" width="min(760px, 100vw)" @close="close">
    <a-alert v-if="error" type="error" :message="error" show-icon />
    <a-alert v-if="issued" type="success" message="新访问凭证" show-icon>
      <template #description>
        <a-input-password :value="issued" readonly autocomplete="off" />
        <a-button @click="copy"><CopyOutlined /> 复制</a-button>
      </template>
    </a-alert>
    <a-tabs>
      <a-tab-pane key="tokens" tab="个人凭证">
        <a-form layout="inline" @finish="issueOwn">
          <a-form-item label="名称"><a-input v-model:value="label" /></a-form-item>
          <a-form-item label="有效天数"><a-input-number v-model:value="days" :min="1" :max="90" /></a-form-item>
          <a-form-item><a-button type="primary" html-type="submit" :loading="busy"><PlusOutlined /> 创建</a-button></a-form-item>
        </a-form>
        <a-table :data-source="tokens" :columns="tokenColumns" row-key="id" size="small" :scroll="{ x: 560 }">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'expires'">{{ new Date(record.expires * 1000).toLocaleString() }}</template>
            <template v-if="column.key === 'actions'">
              <a-tag v-if="record.revoked">已撤销</a-tag>
              <a-popconfirm v-else title="撤销这份凭证？" @confirm="revoke(record)"><a>撤销</a></a-popconfirm>
            </template>
          </template>
        </a-table>
      </a-tab-pane>
      <a-tab-pane v-if="canManage" key="users" tab="用户与空间">
        <a-form layout="vertical" @finish="createPrincipal">
          <a-row :gutter="12">
            <a-col :xs="24" :sm="8"><a-form-item label="用户标识"><a-input v-model:value="principal.id" /></a-form-item></a-col>
            <a-col :xs="24" :sm="8"><a-form-item label="名称"><a-input v-model:value="principal.name" /></a-form-item></a-col>
            <a-col :xs="24" :sm="8"><a-form-item label="会员 ID"><a-input v-model:value="principal.member_id" /></a-form-item></a-col>
          </a-row>
          <a-form-item label="角色"><a-checkbox-group v-model:value="principal.roles" :options="roles" /></a-form-item>
          <a-button html-type="submit" :loading="busy"><UserAddOutlined /> 创建用户</a-button>
        </a-form>
        <a-divider />
        <a-form layout="inline" @finish="saveGrant">
          <a-form-item label="用户"><a-select v-model:value="grant.principal_id" style="width: 160px" :options="principalOptions" /></a-form-item>
          <a-form-item label="空间"><a-select v-model:value="grant.space" style="width: 150px" :options="spaces.map(value => ({ value }))" /></a-form-item>
          <a-form-item label="权限"><a-select v-model:value="grant.access" style="width: 120px" :options="levels" /></a-form-item>
          <a-form-item><a-button html-type="submit" :loading="busy"><SaveOutlined /> 保存授权</a-button></a-form-item>
          <a-form-item><a-button :disabled="!grant.principal_id || !grant.space" @click="revokeGrant"><DeleteOutlined /> 撤销</a-button></a-form-item>
        </a-form>
        <a-divider />
        <a-form layout="inline" @finish="saveProjectGrant">
          <a-form-item label="用户"><a-select v-model:value="projectGrant.principal_id" style="width: 150px" :options="principalOptions" /></a-form-item>
          <a-form-item label="代码项目"><a-select v-model:value="projectGrant.project" style="width: 160px" :options="projects.map(value => ({ value }))" /></a-form-item>
          <a-form-item label="项目权限"><a-select v-model:value="projectGrant.access" style="width: 130px" :options="projectLevels" /></a-form-item>
          <a-form-item><a-button html-type="submit" :loading="busy"><SaveOutlined /> 保存项目授权</a-button></a-form-item>
          <a-form-item><a-button :disabled="!projectGrant.principal_id || !projectGrant.project" @click="revokeProjectGrant"><DeleteOutlined /> 撤销</a-button></a-form-item>
        </a-form>
        <a-table :data-source="principals" :columns="principalColumns" row-key="id" size="small" :scroll="{ x: 560 }">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'actions'">
              <a-space><a @click="issueFor(record)">签发凭证</a>
                <a-popconfirm :title="record.enabled ? '停用该用户？' : '启用该用户？'" @confirm="toggle(record)">
                  <a v-if="record.id !== identity.principal_id">{{ record.enabled ? '停用' : '启用' }}</a>
                </a-popconfirm>
              </a-space>
            </template>
            <template v-if="column.key === 'roles'">
              <a-select mode="multiple" :value="record.roles" :options="roles" style="min-width: 180px" @change="value => saveRoles(record, value)" />
            </template>
          </template>
        </a-table>
      </a-tab-pane>
    </a-tabs>
  </a-drawer>
</template>

<script setup>
// 随当前路由加载重型控件，首屏不再统一注册。
import ATable from 'ant-design-vue/es/table';
import 'ant-design-vue/es/table/style/css';
import { computed, ref, watch } from "vue";
import { message } from "ant-design-vue";
const props = defineProps({ visible: Boolean, api: Object, identity: Object, spaces: Array });
const emit = defineEmits(["update:visible", "updated"]);
const tokens = ref([]), principals = ref([]), issued = ref(""), error = ref(""), busy = ref(false);
const label = ref("MCP"), days = ref(30);
const principal = ref({ id: "", name: "", member_id: "", roles: ["member"] });
const grant = ref({ principal_id: undefined, space: undefined, access: "read" });
const projectGrant = ref({ principal_id: undefined, project: undefined, access: "read" });
const projects = ref([]);
const projectLevels = [{ label: "读取源码", value: "read" }, { label: "周期同步", value: "refresh" }, { label: "维护来源", value: "manage" }];
const canManage = computed(() => props.identity?.capabilities.includes("access.manage"));
const principalOptions = computed(() => principals.value.map(p => ({ value: p.id, label: p.name })));
const roles = [{ label: "普通用户", value: "member" }, { label: "开发者", value: "developer" },
  { label: "运维", value: "operator" }, { label: "知识管理员", value: "kb_admin" }, { label: "调度服务", value: "scheduler" }];
const levels = [{ label: "可读", value: "read" }, { label: "可上传", value: "write" }, { label: "空间管理", value: "manage" }];
const tokenColumns = [{ title: "名称", dataIndex: "label" }, { title: "到期", key: "expires" }, { title: "状态", key: "actions" }];
const principalColumns = [{ title: "用户", dataIndex: "name" }, { title: "标识", dataIndex: "id" },
  { title: "会员 ID", dataIndex: "member_id" }, { title: "角色", key: "roles" }, { title: "操作", key: "actions" }];
async function perform(action) {
  busy.value = true; error.value = "";
  try { await action(); } catch (e) {
    const detail = e.response?.data?.detail;
    error.value = Array.isArray(detail) ? detail.map(item => item.msg).join("；") : detail || e.message;
  }
  finally { busy.value = false; }
}
async function load() {
  tokens.value = (await props.api.get("/auth/credentials")).data;
  if (canManage.value) {
    principals.value = (await props.api.get("/admin/principals")).data;
    projects.value = [...new Set((await props.api.get("/auth/sources")).data.map(s => s.project))];
  }
}
function close() {
  // A generated secret is shown only in this open drawer and is never added to list data.
  issued.value = ""; emit("update:visible", false);
}
async function issueOwn() {
  await perform(async () => { issued.value = (await props.api.post("/auth/credentials", { label: label.value, lifetime: days.value * 86400 })).data.token; await load(); });
}
async function revoke(row) {
  await perform(async () => { await props.api.delete("/auth/credentials/" + row.id); await load(); });
}
async function createPrincipal() {
  await perform(async () => {
    await props.api.post("/admin/principals", { ...principal.value, member_id: principal.value.member_id || null });
    principal.value = { id: "", name: "", member_id: "", roles: ["member"] }; await load();
  });
}
async function saveGrant() {
  await perform(async () => { await props.api.put("/admin/grants", grant.value); emit("updated"); message.success("授权已保存"); });
}
async function saveProjectGrant() {
  await perform(async () => { await props.api.put("/admin/project-grants", projectGrant.value); emit("updated"); message.success("项目授权已保存"); });
}
async function revokeGrant() {
  await perform(async () => { await props.api.delete("/admin/grants/" + encodeURIComponent(grant.value.principal_id) + "/" + encodeURIComponent(grant.value.space)); emit("updated"); message.success("空间授权已撤销"); });
}
async function revokeProjectGrant() {
  await perform(async () => { await props.api.delete("/admin/project-grants/" + encodeURIComponent(projectGrant.value.principal_id) + "/" + encodeURIComponent(projectGrant.value.project)); emit("updated"); message.success("项目授权已撤销"); });
}
async function issueFor(row) {
  await perform(async () => { issued.value = (await props.api.post("/admin/principals/" + encodeURIComponent(row.id) + "/credentials", { label: label.value, lifetime: days.value * 86400 })).data.token; });
}
async function toggle(row) {
  await perform(async () => { await props.api.put("/admin/principals/" + encodeURIComponent(row.id) + "/state", { enabled: !row.enabled }); await load(); });
}
async function saveRoles(row, roles) {
  await perform(async () => { await props.api.put("/admin/principals/" + encodeURIComponent(row.id) + "/roles", { roles }); await load(); emit("updated"); });
}
async function copy() {
  try { await navigator.clipboard.writeText(issued.value); message.success("已复制"); }
  catch { message.error("复制失败"); }
}
watch(() => props.visible, async value => { issued.value = ""; if (value) await perform(load); });
</script>
