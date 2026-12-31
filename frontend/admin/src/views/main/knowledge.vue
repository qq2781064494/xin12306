<template>
  <section class="kb">
    <h1 v-if="!identity"><ReadOutlined /> 文档知识库</h1>
    <a-form v-if="!identity" layout="vertical" class="access-form" @finish="connect">
      <a-form-item label="身份来源">
        <a-radio-group v-model:value="authMode" button-style="solid">
          <a-radio-button value="mcp">MCP 凭证</a-radio-button>
          <a-radio-button value="member">会员登录凭证</a-radio-button>
        </a-radio-group>
      </a-form-item>
      <a-form-item label="访问凭证">
        <a-input-password v-model:value="credential" autocomplete="off" style="width: 100%" />
      </a-form-item>
      <a-form-item><a-button type="primary" html-type="submit" :loading="connecting"><LoginOutlined /> 连接</a-button></a-form-item>
    </a-form>
    <a-alert v-if="!identity && error" type="error" :message="error" show-icon />
    <template v-if="identity">
    <a-alert v-if="!spaces.length" type="info" message="尚未授权知识空间，请联系管理员" show-icon />
    <div class="heading">
      <h1><ReadOutlined /> 文档知识库</h1>
      <a-space wrap>
        <a-select
          v-model:value="space"
          style="min-width: 160px"
          placeholder="知识空间"
          @change="changeSpace"
        >
          <a-select-option v-for="s in spaces" :key="s">{{
            s
          }}</a-select-option>
        </a-select>
        <a-button v-if="has('spaces.create')" @click="newName('space')"><PlusOutlined /> 新建空间</a-button>
        <a-button @click="accessOpen = true"><KeyOutlined /> 凭证与授权</a-button>
        <a-tooltip title="退出当前身份"><a-button @click="disconnect"><LogoutOutlined /></a-button></a-tooltip>
        <a-tooltip title="刷新"
          ><a-button :loading="loading" @click="reload"
            ><ReloadOutlined /></a-button
        ></a-tooltip>
      </a-space>
    </div>
    <a-alert
      v-if="error"
      type="error"
      :message="error"
      closable
      show-icon
      @close="error = ''"
    />
    <a-tabs v-model:activeKey="tab">
      <a-tab-pane key="docs" tab="文档">
        <div class="tools">
          <a-input-search
            v-model:value="filter"
            placeholder="搜索标题、文件名或标签"
            allow-clear
            style="max-width: 300px"
          />
          <a-select
            v-model:value="category"
            allow-clear
            placeholder="全部分类"
            style="min-width: 150px"
          >
            <a-select-option v-for="c in categories" :key="c.name">{{
              c.name
            }}</a-select-option>
          </a-select>
          <a-button v-if="canUpload" @click="newName('category')"
            ><FolderAddOutlined /> 新增分类</a-button
          >
          <a-button v-if="canUpload" type="primary" :disabled="!space" @click="uploadOpen = true"
            ><UploadOutlined /> 上传文档</a-button
          >
        </div>
        <a-table
          :data-source="filtered"
          :columns="columns"
          row-key="id"
          size="middle"
          :scroll="{ x: 850 }"
        >
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'title'"
              ><a @click="openDocument(record)">{{ record.title }}</a>
              <div class="muted">{{ record.filename }}</div></template
            >
            <template v-if="column.key === 'state'"
              ><a-tag
                :color="
                  record.error
                    ? 'red'
                    : record.state === 'published_demo'
                    ? 'green'
                    : 'blue'
                "
                >{{ stateLabel(record) }}</a-tag
              >
              <div v-if="record.error" class="error">
                {{ record.error }}
              </div></template
            >
            <template v-if="column.key === 'version'"
              >v{{ record.number }}
              <div class="muted">
                {{
                  record.published_version === record.id
                    ? "当前可检索"
                    : "待发布或历史版本"
                }}
              </div></template
            >
            <template v-if="column.key === 'actions'"
              ><a-space
                ><a @click="openDocument(record)">查看与编辑</a
                ><a @click="downloadOriginal(record)">下载</a></a-space
              ></template
            >
          </template>
        </a-table>
      </a-tab-pane>
      <a-tab-pane key="jobs" tab="处理任务">
        <a-table
          :data-source="jobs"
          row-key="id"
          :scroll="{ x: 700 }"
          :columns="jobColumns"
        >
          <template #bodyCell="{ column, record }"
            ><template v-if="column.key === 'detail'">
              <span v-if="record.error" class="error">{{ record.error }}</span
              ><span v-else>{{ jobSummary(record) }}</span>
            </template></template
          >
        </a-table>
      </a-tab-pane>
      <a-tab-pane key="background" tab="后台任务">
        <a-space class="tools">
          <a-button v-if="has('backup.manage')" :loading="backupBusy" @click="createBackup"><SaveOutlined /> 创建备份</a-button>
          <a-tooltip title="刷新任务"><a-button @click="loadTasks"><ReloadOutlined /></a-button></a-tooltip>
        </a-space>
        <a-table :data-source="taskRows" :columns="taskColumns" row-key="id" :scroll="{ x: 760 }">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'kind'">{{ taskKind(record.kind) }}</template>
            <template v-if="column.key === 'state'">{{ taskState(record.state) }}</template>
            <template v-if="column.key === 'updated'">{{ new Date(record.updated * 1000).toLocaleString() }}</template>
            <template v-if="column.key === 'actions'">
              <a v-if="record.state === 'failed'" @click="retryTask(record)">重试</a>
              <a v-if="record.state === 'queued'" @click="cancelTask(record)">取消</a>
            </template>
          </template>
        </a-table>
      </a-tab-pane>
      <a-tab-pane key="search" tab="检索验证">
        <!-- Space's wrap mode adds a negative margin that Tabs clips when no results are shown. -->
        <form class="search-toolbar" @submit.prevent="search">
          <a-input
            v-model:value="question"
            class="search-question"
            aria-label="检索问题"
            placeholder="输入要查找的问题"
          />
          <a-select
            v-model:value="searchCategory"
            class="search-category"
            aria-label="检索分类"
            allow-clear
            placeholder="所有分类"
          >
            <a-select-option v-for="c in categories" :key="c.name">{{
              c.name
            }}</a-select-option>
          </a-select>
          <a-button type="primary" html-type="submit" :loading="searching"
            ><SearchOutlined /> 检索</a-button
          >
        </form>
        <a-empty
          v-if="result && !result.citations.length"
          description="当前已发布资料没有匹配内容"
        />
        <article
          v-for="c in result?.citations || []"
          :key="c.evidence_id"
          class="evidence"
        >
          <h3>{{ c.document_title }} · {{ c.title }}</h3>
          <p class="muted">
            {{ c.filename }} · v{{ c.version }} · {{ c.category }} ·
            {{ location(c.sources[0].locator) }}
          </p>
          <pre>{{ c.sources[0].quote }}</pre>
          <a-tag v-for="n in c.concepts" :key="n.id">{{ n.title }}</a-tag>
          <p v-if="c.bridge_term" class="muted">补查词 {{ c.bridge_term }}</p>
        </article>
        <a-collapse v-if="result"
          ><a-collapse-panel key="trace" header="查看检索过程">
            <div v-for="s in result.trace" :key="s.hop">
              第 {{ s.hop + 1 }} 轮 · {{ s.pool_ids.length }} 条候选
              <span v-for="t in s.keyword_queries" :key="t.term">
                · {{ t.term }}</span
              >
            </div>
          </a-collapse-panel></a-collapse
        >
      </a-tab-pane>
      <a-tab-pane v-if="has('sources.manage') || has('code.read') || has('sources.refresh')" key="sources" tab="代码来源">
        <KnowledgeSources :api="api" :identity="identity" @updated="refreshIdentity" @task="loadTasks" />
      </a-tab-pane>
    </a-tabs>

    <a-modal
      v-model:visible="uploadOpen"
      title="上传文档"
      :confirm-loading="uploading"
      @ok="upload"
    >
      <a-form layout="vertical">
        <a-form-item label="文件"
          ><input
            ref="fileInput"
            type="file"
            multiple
            accept=".txt,.md,.pdf,.ppt,.pptx,.html,.htm"
        /></a-form-item>
        <a-form-item label="追加到已有文档（可选）"
          ><a-select
            v-model:value="targetDoc"
            allow-clear
            placeholder="作为新文档保存"
          >
            <a-select-option v-for="d in logicalDocs" :key="d.document_id">{{
              d.title
            }}</a-select-option>
          </a-select></a-form-item
        >
        <a-form-item label="分类"
          ><a-auto-complete
            v-model:value="uploadCategory"
            allow-clear
            :options="categoryOptions"
            :filter-option="filterCategory"
            placeholder="默认分类"
            style="width: 100%"
        /></a-form-item>
      </a-form>
    </a-modal>
    <a-modal
      v-model:visible="nameOpen"
      :title="nameKind === 'space' ? '新建知识空间' : '新增分类'"
      @ok="saveName"
    >
      <a-input
        v-model:value="nameValue"
        :placeholder="
          nameKind === 'space' ? '空间标识，如 customer-service' : '分类名称'
        "
        @pressEnter="saveName"
      />
    </a-modal>
    <a-drawer
      v-model:visible="drawer"
      :title="selected?.title"
      width="94vw"
      :destroy-on-close="true"
    >
      <template v-if="selected">
        <a-alert
          v-if="draft?.extraction?.warnings?.length"
          type="warning"
          show-icon
          message="部分内容需要核对"
          class="notice"
        >
          <template #description
            ><div v-for="(w, i) in draft.extraction.warnings" :key="i">
              {{ location(w.locator) }} · {{ w.reason }}
            </div></template
          >
        </a-alert>
        <a-tabs v-model:activeKey="detailTab">
          <a-tab-pane key="meta" tab="资料信息">
            <a-form layout="vertical" class="meta-form">
              <a-form-item label="标题"
                ><a-input v-model:value="form.title"
              /></a-form-item>
              <a-form-item label="主分类"
                ><a-auto-complete
                  v-model:value="form.category"
                  allow-clear
                  :options="categoryOptions"
                  :filter-option="filterCategory"
                  placeholder="默认分类"
                  style="width: 100%"
              /></a-form-item>
              <a-form-item label="资料类型"
                ><a-input
                  v-model:value="form.kind"
                  placeholder="操作手册、规章、FAQ…"
              /></a-form-item>
              <a-form-item label="标签"
                ><a-select v-model:value="form.tags" mode="tags"
              /></a-form-item>
              <a-form-item label="来源网址"
                ><a-input v-model:value="form.source_url"
              /></a-form-item>
              <a-form-item v-if="selected.can_edit" label="可见范围">
                <a-select :value="selected.visibility || 'private'" @change="setVisibility">
                  <a-select-option value="private">仅本人及空间管理者</a-select-option>
                  <a-select-option value="space">空间成员可读</a-select-option>
                </a-select>
              </a-form-item>
              <a-space wrap
                ><a-button v-if="selected.can_edit" type="primary" @click="saveClassification"
                  ><SaveOutlined /> 保存分类与标签</a-button
                ><a @click="downloadOriginal(selected)"
                  ><DownloadOutlined /> 下载原件</a
                ></a-space
              >
              <a-divider />
              <a-space wrap
                ><a-checkbox v-model:checked="options.ocr"
                  >识别图片文字</a-checkbox
                ><a-checkbox v-model:checked="options.notes"
                  >包含演讲者备注</a-checkbox
                ><a-checkbox v-model:checked="options.hidden_slides"
                  >包含隐藏页</a-checkbox
                ></a-space
              >
              <a-form-item label="文本编码"
                ><a-select v-model:value="options.encoding">
                  <a-select-option value="auto">自动</a-select-option
                  ><a-select-option value="utf-8">UTF-8</a-select-option>
                  <a-select-option value="gb18030">GB18030</a-select-option
                  ><a-select-option value="utf-16">UTF-16</a-select-option>
                </a-select></a-form-item
              >
              <p v-if="!selected.category_id" class="muted">
                待分类，暂不能生成知识草稿
              </p>
              <a-button
                :loading="processing"
                :disabled="!selected.category_id || !selected.can_edit"
                @click="process"
                ><PlayCircleOutlined /> 生成算法草稿</a-button
              >
            </a-form>
          </a-tab-pane>
          <a-tab-pane
            v-if="selected.file_type === 'pdf'"
            key="original"
            tab="PDF 原件"
          >
            <iframe
              class="original-pdf"
              :src="previewUrl"
              title="PDF 原件预览"
            />
          </a-tab-pane>
          <a-tab-pane v-if="selected.can_edit" key="notes" tab="原文与知识">
            <div class="tools">
              <a-select
                v-model:value="runId"
                style="min-width: 240px; max-width: 65vw"
                @change="loadDraft"
              >
                <a-select-option
                  v-for="r in runs.filter((r) =>
                    ['draft', 'published_demo'].includes(r.status)
                  )"
                  :key="r.id"
                  >{{ r.created_at }} ·
                  {{
                    r.status === "published_demo" ? "已发布" : "草稿"
                  }}</a-select-option
                >
              </a-select>
              <a-button @click="selectDraft" :disabled="!isDraft || editable"
                >选择此稿</a-button
              >
              <a-button :disabled="!editable" @click="check"
                ><CheckCircleOutlined /> 检查</a-button
              >
              <a-button
                type="primary"
                :disabled="!has('release.publish') || !editable || !draft?.check?.startsWith('pass')"
                @click="publish"
                ><CloudUploadOutlined /> 发布演示</a-button
              >
            </div>
            <a-empty v-if="!draft" description="保存分类后生成算法草稿" />
            <div v-else class="workbench">
              <div class="source-panel">
                <h3>原文</h3>
                <article
                  v-for="(b, id) in draft.blocks"
                  :key="id"
                  class="source-block"
                >
                  <h4>{{ b.title }}</h4>
                  <span class="muted">{{ location(b.locator) }}</span>
                  <pre>{{ b.text }}</pre>
                </article>
              </div>
              <div class="note-panel">
                <a-select
                  v-model:value="noteId"
                  style="width: 100%"
                  @change="loadNote"
                  ><a-select-option v-for="n in draft.notes" :key="n.id">{{
                    noteTitle(n)
                  }}</a-select-option></a-select
                >
                <a-form v-if="note" layout="vertical">
                  <a-form-item label="知识标题"
                    ><a-input v-model:value="note.meta.title"
                  /></a-form-item>
                  <a-form-item label="别名"
                    ><a-select v-model:value="note.meta.aliases" mode="tags"
                  /></a-form-item>
                  <a-form-item label="关联知识"
                    ><a-select v-model:value="note.meta.related" mode="multiple"
                      ><a-select-option
                        v-for="n in draft.notes.filter((n) => n.id !== noteId)"
                        :key="n.id"
                        >{{ noteTitle(n) }}</a-select-option
                      ></a-select
                    ></a-form-item
                  >
                  <a-form-item
                    label="原文摘录"
                    v-for="(c, i) in note.meta.evidence"
                    :key="i"
                    ><a-textarea
                      v-model:value="c.quote"
                      :auto-size="{ minRows: 2, maxRows: 7 }"
                  /></a-form-item>
                  <a-form-item label="结论"
                    ><a-textarea
                      v-model:value="note.summary"
                      :auto-size="{ minRows: 3, maxRows: 8 }"
                  /></a-form-item>
                  <a-form-item label="适用边界"
                    ><a-textarea
                      v-model:value="note.boundary"
                      :auto-size="{ minRows: 2, maxRows: 6 }"
                  /></a-form-item>
                  <a-form-item label="待核实事项"
                    ><a-textarea
                      v-model:value="note.open"
                      :auto-size="{ minRows: 2, maxRows: 6 }"
                  /></a-form-item>
                  <p
                    v-for="(c, i) in note.meta.relation_candidates || []"
                    :key="i"
                    class="muted"
                  >
                    建议关联
                    {{ c.document_title || draft.blocks[c.block]?.title }} ·
                    {{ c.shared_terms.join("、") }}
                    <a @click="acceptRelation(c)">采纳</a>
                  </p>
                  <p
                    v-for="(c, i) in note.meta.external_related || []"
                    :key="'external-' + i"
                    class="muted"
                  >
                    已关联 {{ c.document_title }} · {{ c.title }}
                    <a
                      v-if="editable"
                      @click="note.meta.external_related.splice(i, 1)"
                      >移除关联</a
                    >
                  </p>
                  <a-button
                    type="primary"
                    :disabled="!editable"
                    @click="saveNote"
                    ><SaveOutlined /> 保存笔记</a-button
                  >
                </a-form>
              </div>
            </div>
            <pre v-if="draft?.check" class="check-result">{{
              draft.check
            }}</pre>
          </a-tab-pane>
          <a-tab-pane key="history" tab="版本与处理记录">
            <p>
              原始文件 v{{ selected.number }} ·
              {{ selected.file_type?.toUpperCase() }} · {{ selected.size }} 字节
            </p>
            <a-table
              :data-source="runs"
              row-key="id"
              size="small"
              :scroll="{ x: 600 }"
              :columns="runColumns"
            />
          </a-tab-pane>
        </a-tabs>
      </template>
    </a-drawer>
    <KnowledgeAccess v-model:visible="accessOpen" :api="api" :identity="identity" :spaces="spaces" @updated="refreshIdentity" />
    </template>
  </section>
</template>

<script setup>
// 随当前路由加载重型控件，首屏不再统一注册。
import ATable from 'ant-design-vue/es/table';
import 'ant-design-vue/es/table/style/css';
import { ref, computed, onMounted, onUnmounted } from "vue";
import axios from "axios";
import { message } from "ant-design-vue";
import KnowledgeAccess from "@/components/knowledge-access.vue";
import KnowledgeSources from "@/components/knowledge-sources.vue";
// The browser stays on the admin origin while Vue proxies the document service.
const api = axios.create({ baseURL: "/kb-api" });
// Keep credentials scoped to this application tab; never put them in download URLs.
const credential = ref(sessionStorage.getItem("kb.credential") || "");
const authMode = ref("mcp");
const identity = ref(null), connecting = ref(false), accessOpen = ref(false);
const previewUrl = ref("");
let authEpoch = 0;
api.interceptors.request.use((config) => {
  config.kbAuthEpoch = authEpoch;
  if (credential.value) config.headers.Authorization = "Bearer " + credential.value.trim();
  return config;
});
api.interceptors.response.use((response) => {
  if (response.config.kbAuthEpoch !== authEpoch) return Promise.reject(new axios.CanceledError("Identity changed"));
  return response;
}, (error) => {
  if (error.response?.status === 401 && error.config?.kbAuthEpoch === authEpoch) disconnect();
  return Promise.reject(error);
});
const has = (capability) => identity.value?.capabilities.includes(capability);
const canUpload = computed(() => has("documents.upload") && ["write", "manage"].includes(identity.value?.space_grants[space.value]));
const spaces = ref([]),
  space = ref(""),
  categories = ref([]),
  documents = ref([]),
  jobs = ref([]);
const taskRows = ref([]), backupBusy = ref(false);
const taskColumns = [{ title: "任务", key: "kind" }, { title: "状态", key: "state" },
  { title: "最近更新", key: "updated" }, { title: "详情", dataIndex: "error" }, { title: "操作", key: "actions" }];
const taskKind = value => ({ "document.prepare": "文档加工", "backup.create": "资料备份", "source.refresh": "代码来源同步" }[value] || value);
const taskState = value => ({ queued: "等待执行", running: "正在执行", succeeded: "已完成", failed: "失败", cancelled: "已取消" }[value] || value);
const loading = ref(false),
  error = ref(""),
  filter = ref(""),
  category = ref(),
  tab = ref("docs");
const drawer = ref(false),
  selected = ref(),
  detailTab = ref("meta"),
  form = ref({});
const runs = ref([]),
  runId = ref(),
  draft = ref(),
  noteId = ref(),
  note = ref();
const options = ref({
  ocr: true,
  notes: false,
  hidden_slides: false,
  encoding: "auto",
  languages: "eng",
});
const uploadOpen = ref(false),
  uploading = ref(false),
  fileInput = ref(),
  uploadCategory = ref(),
  targetDoc = ref();
const nameOpen = ref(false),
  nameKind = ref("space"),
  nameValue = ref("");
const question = ref(""),
  searchCategory = ref(),
  result = ref(),
  searching = ref(false),
  processing = ref(false);
const columns = [
  { title: "文档", key: "title" },
  { title: "格式", dataIndex: "file_type" },
  { title: "分类", dataIndex: "category" },
  { title: "版本", key: "version" },
  { title: "状态", key: "state" },
  { title: "操作", key: "actions" },
];
const jobColumns = [
  { title: "任务", dataIndex: "id" },
  { title: "状态", dataIndex: "status" },
  { title: "提交时间", dataIndex: "created_at" },
  { title: "详情", key: "detail" },
];
const runColumns = [
  { title: "处理批次", dataIndex: "id" },
  { title: "时间", dataIndex: "created_at" },
  { title: "状态", dataIndex: "status" },
  { title: "错误", dataIndex: "error" },
];
const filtered = computed(() =>
  documents.value.filter(
    (d) =>
      (!category.value || d.category === category.value) &&
      [d.title, d.filename, ...d.tags]
        .join(" ")
        .toLowerCase()
        .includes(filter.value.toLowerCase())
  )
);
const logicalDocs = computed(() => [
  ...new Map(documents.value.map((d) => [d.document_id, d])).values(),
]);
const categoryOptions = computed(() =>
  categories.value.map((c) => ({ value: c.name }))
);
const filterCategory = (input, option) =>
  option.value.toLowerCase().includes(input.toLowerCase());
// A published run remains visible for comparison, while only the selected draft is writable.
const isDraft = computed(() =>
  runs.value.some((r) => r.id === runId.value && r.status === "draft")
);
const editable = computed(
  () => selected.value?.can_edit && isDraft.value && selected.value?.draft_run === runId.value
);
const stateLabel = (d) =>
  ({
    unclassified: "待分类",
    ready: "待整理",
    draft: "待检查",
    preparing: "整理中",
    published_demo: "已发布",
    failed: "处理失败",
    awaiting_parser: "待解析",
  }[d.state] || d.state);
const base = () => "/" + space.value;
function clearPreview() {
  if (previewUrl.value) URL.revokeObjectURL(previewUrl.value);
  previewUrl.value = "";
}
async function downloadOriginal(d) {
  try {
    const response = await api.get(base() + "/versions/" + d.id + "/raw", { responseType: "blob" });
    const url = URL.createObjectURL(response.data);
    const link = document.createElement("a");
    link.href = url; link.download = d.filename; link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (e) { fail(e); }
}
async function refreshIdentity() {
  identity.value = (await api.get("/auth/me")).data;
}
function disconnect() {
  // Ignore late responses from the previous actor after a credential switch.
  authEpoch++;
  identity.value = null; credential.value = ""; sessionStorage.removeItem("kb.credential");
  documents.value = []; jobs.value = []; categories.value = []; spaces.value = [];
  taskRows.value = [];
  result.value = null; drawer.value = false; draft.value = null; accessOpen.value = false;
  clearPreview();
}
async function connect() {
  authEpoch++;
  connecting.value = true;
  try {
    if (authMode.value === "member") {
      credential.value = (await api.post("/auth/exchange")).data.token;
      authMode.value = "mcp";
    }
    await refreshIdentity();
    sessionStorage.setItem("kb.credential", credential.value.trim());
    spaces.value = (await api.get("/spaces")).data;
    space.value = spaces.value.includes("rail-demo") ? "rail-demo" : spaces.value[0];
    error.value = "";
    await reload();
    await loadTasks();
  } catch (e) { fail(e); } finally { connecting.value = false; }
}
async function loadTasks() {
  try { taskRows.value = (await api.get("/auth/tasks")).data; } catch (e) { fail(e); }
}
async function createBackup() {
  backupBusy.value = true;
  try { await api.post("/auth/tasks/backup"); await loadTasks(); }
  catch (e) { fail(e); } finally { backupBusy.value = false; }
}
async function retryTask(task) {
  try { await api.post("/auth/tasks/" + task.id + "/retry"); await loadTasks(); }
  catch (e) { fail(e); }
}
async function cancelTask(task) {
  try { await api.delete("/auth/tasks/" + task.id); await loadTasks(); }
  catch (e) { fail(e); }
}
async function setVisibility(value) {
  try {
    await api.put(base() + "/documents/" + selected.value.document_id + "/visibility", { visibility: value });
    selected.value.visibility = value; await reload(); message.success("可见范围已保存");
  } catch (e) { fail(e); }
}
const jobSummary = (j) => {
  if (!j.result)
    return j.status === "running" ? "正在解析和整理原文" : "等待处理";
  const r = JSON.parse(j.result);
  return (
    r.blocks +
    " 段原文 · " +
    r.concepts +
    " 张笔记" +
    (r.warnings.length ? " · 有待核对内容" : "")
  );
};
const location = (l) =>
  l.slide
    ? "第 " + l.slide + " 张幻灯片" + (l.notes ? " · 备注" : "")
    : l.page
    ? "第 " + l.page + " 页"
    : l.line_start
    ? "第 " + l.line_start + "—" + l.line_end + " 行"
    : "第 " +
      (l.question || "-") +
      " 问 · 网页第 " +
      (l.html_line || "-") +
      " 行";
function fail(e) {
  const d = e.response?.data?.detail;
  // FastAPI validation errors carry field locations rather than a single detail string.
  const labels = {
    category: "主分类",
    title: "标题",
    tags: "标签",
    kind: "资料类型",
    source_url: "来源网址",
  };
  const messages = {
    string_type: "应填写文字",
    missing: "不能为空",
    list_type: "应为列表",
  };
  error.value = Array.isArray(d)
    ? d
        .map((issue) => {
          const field = issue.loc?.filter((part) => part !== "body").join(".");
          return (
            (labels[field] || field || "输入") +
            "：" +
            (messages[issue.type] || issue.msg)
          );
        })
        .join("；")
    : typeof d === "string"
    ? d
    : e.message;
  message.error(error.value);
}
async function reload() {
  if (!space.value) return;
  loading.value = true;
  try {
    [categories.value, documents.value, jobs.value] = await Promise.all(
      ["categories", "documents", "jobs"].map((p) =>
        api.get(base() + "/" + p).then((r) => r.data)
      )
    );
  } catch (e) {
    fail(e);
  } finally {
    loading.value = false;
  }
}
async function changeSpace() {
  category.value = undefined;
  searchCategory.value = undefined;
  uploadCategory.value = undefined;
  targetDoc.value = undefined;
  result.value = undefined;
  error.value = "";
  drawer.value = false;
  selected.value = undefined;
  await reload();
}
function newName(kind) {
  nameKind.value = kind;
  nameValue.value = "";
  nameOpen.value = true;
}
async function saveName() {
  try {
    if (nameKind.value === "space") {
      await api.post("/spaces/" + encodeURIComponent(nameValue.value));
      await refreshIdentity();
      spaces.value = (await api.get("/spaces")).data;
      space.value = nameValue.value;
      await changeSpace();
    } else await api.post(base() + "/categories", { content: nameValue.value });
    nameOpen.value = false;
    await reload();
  } catch (e) {
    fail(e);
  }
}
async function upload() {
  const files = [...(fileInput.value?.files || [])];
  if (!files.length) return message.warning("请选择文件");
  if (targetDoc.value && files.length !== 1)
    return message.warning("追加版本时请选择一个文件");
  uploading.value = true;
  try {
    for (const file of files) {
      const data = new FormData();
      data.append("file", file);
      if (targetDoc.value) data.append("document_id", targetDoc.value);
      // Save the typed or default classification with the original in one request.
      if (uploadCategory.value?.trim())
        data.append("category", uploadCategory.value.trim());
      await api.post(base() + "/upload", data);
    }
    uploadOpen.value = false;
    error.value = "";
    message.success("文件已保存");
    await reload();
  } catch (e) {
    fail(e);
  } finally {
    uploading.value = false;
  }
}
async function openDocument(d) {
  clearPreview();
  selected.value = d;
  form.value = {
    title: d.title,
    category: d.category,
    kind: d.kind || "",
    tags: [...d.tags],
    source_url: d.source_url || "",
  };
  drawer.value = true;
  detailTab.value = "meta";
  draft.value = null;
  if (d.can_edit) await loadRuns();
  else { runs.value = []; runId.value = undefined; }
  if (d.file_type === "pdf") {
    const response = await api.get(base() + "/versions/" + d.id + "/raw?inline=true", { responseType: "blob" });
    previewUrl.value = URL.createObjectURL(response.data);
  }
}
async function loadRuns() {
  runs.value = (
    await api.get(base() + "/versions/" + selected.value.id + "/runs")
  ).data;
  runId.value =
    selected.value.draft_run ||
    runs.value.find((r) => r.status === "published_demo")?.id;
  if (runId.value) await loadDraft();
}
async function saveClassification() {
  try {
    selected.value = (
      await api.put(base() + "/versions/" + selected.value.id, form.value)
    ).data;
    selected.value.can_edit = true;
    error.value = "";
    message.success("已保存");
    await reload();
    await loadRuns();
  } catch (e) {
    fail(e);
  }
}
async function process() {
  if (!selected.value.category_id)
    return message.warning("请先选择并保存主分类");
  processing.value = true;
  try {
    await api.post(
      base() + "/versions/" + selected.value.id + "/prepare",
      options.value
    );
    message.success("已提交后台任务");
    await reload();
  } catch (e) {
    fail(e);
  } finally {
    processing.value = false;
  }
}
async function loadDraft() {
  if (!runId.value) return;
  try {
    draft.value = (await api.get(base() + "/runs/" + runId.value)).data;
    noteId.value = draft.value.notes[0]?.id;
    loadNote();
  } catch (e) {
    fail(e);
  }
}
function parseNote(n) {
  const split = n.content.slice(4).split("\n---\n");
  return { meta: JSON.parse(split[0]), body: split.slice(1).join("\n---\n") };
}
const noteTitle = (n) => {
  try {
    return parseNote(n).meta.title;
  } catch {
    return n.id;
  }
};
function loadNote() {
  const n = draft.value?.notes.find((n) => n.id === noteId.value);
  if (!n) {
    note.value = null;
    return;
  }
  try {
    const { meta, body } = parseNote(n);
    const part = (h) => {
      const m = body.match(
        new RegExp("## " + h + "\\s*\\n([\\s\\S]*?)(?=\\n## |$)")
      );
      return m?.[1]?.trim() || "";
    };
    note.value = {
      meta,
      summary: part("结论"),
      boundary: part("适用边界"),
      open: part("待核实事项"),
    };
  } catch (e) {
    fail(e);
  }
}
function acceptRelation(c) {
  if (!editable.value) return;
  if (c.version_id) {
    const targets = note.value.meta.external_related || [];
    if (
      !targets.some((t) => t.version_id === c.version_id && t.block === c.block)
    )
      targets.push({ ...c, status: "accepted" });
    note.value.meta.external_related = targets;
    return;
  }
  const ids = draft.value.notes
    .filter(
      (n) =>
        n.id !== noteId.value &&
        parseNote(n).meta.evidence.some((e) => e.block === c.block)
    )
    .map((n) => n.id);
  note.value.meta.related = [...new Set([...note.value.meta.related, ...ids])];
}
async function saveNote() {
  try {
    const n = note.value;
    const content =
      "---\n" +
      JSON.stringify(n.meta, null, 2) +
      "\n---\n# " +
      n.meta.title +
      "\n\n## 结论\n\n" +
      n.summary +
      "\n\n## 适用边界\n\n" +
      n.boundary +
      "\n\n## 待核实事项\n\n" +
      n.open +
      "\n";
    await api.put(base() + "/runs/" + runId.value + "/notes/" + noteId.value, {
      content,
    });
    const id = noteId.value;
    await loadDraft();
    noteId.value = id;
    loadNote();
    message.success("笔记已保存，请重新检查");
  } catch (e) {
    fail(e);
  }
}
async function selectDraft() {
  try {
    await api.post(base() + "/runs/" + runId.value + "/select");
    await reload();
    selected.value =
      documents.value.find((d) => d.id === selected.value.id) || selected.value;
    message.success("已选择当前稿件");
  } catch (e) {
    fail(e);
  }
}
async function check() {
  try {
    await api.post(base() + "/runs/" + runId.value + "/check");
    await loadDraft();
    message.success("检查通过");
  } catch (e) {
    fail(e);
    await loadDraft();
  }
}
async function publish() {
  try {
    await api.post(base() + "/runs/" + runId.value + "/publish");
    await reload();
    await loadRuns();
    message.success("已发布，可在检索验证中查询");
  } catch (e) {
    fail(e);
  }
}
async function search() {
  if (!question.value.trim() || !space.value) return;
  searching.value = true;
  try {
    result.value = (
      await api.post(base() + "/search", {
        question: question.value,
        category: searchCategory.value || null,
      })
    ).data;
  } catch (e) {
    fail(e);
  } finally {
    searching.value = false;
  }
}
let timer;
onMounted(async () => {
  if (credential.value) await connect();
  timer = setInterval(async () => {
    if (identity.value && taskRows.value.some(task => ["queued", "running"].includes(task.state))) await loadTasks();
    if (jobs.value.some((j) => ["queued", "running"].includes(j.status))) {
      await reload();
      if (selected.value) {
        selected.value =
          documents.value.find((d) => d.id === selected.value.id) ||
          selected.value;
        if (selected.value.can_edit) await loadRuns();
      }
    }
  }, 2500);
});
onUnmounted(() => { clearInterval(timer); clearPreview(); });
</script>

<style scoped>
.kb {
  min-width: 0;
  color: #222;
  letter-spacing: 0;
}
.access-form {
  display: grid;
  grid-template-columns: minmax(0, 240px) minmax(0, 320px) max-content;
  gap: 12px;
  align-items: end;
  margin-bottom: 20px;
}
@media (max-width: 800px) {
  .access-form { grid-template-columns: minmax(0, 1fr); }
}
.heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 18px;
  flex-wrap: wrap;
}
h1 {
  font-size: 24px;
  margin: 0 0 16px;
}
h3 {
  font-size: 17px;
  margin: 8px 0;
}
h4 {
  font-size: 15px;
  margin: 8px 0;
}
.tools {
  display: flex;
  gap: 12px;
  flex-wrap: wrap;
  margin: 12px 0 20px;
}
/* Padding keeps the last control inside the tab's clipping box, including the empty state. */
.search-toolbar {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(140px, 180px) max-content;
  align-items: center;
  gap: 12px;
  padding: 12px 0 20px;
}
.search-question,
.search-category {
  width: 100%;
  min-width: 0;
}
.muted {
  color: #727772;
  font-size: 12px;
  overflow-wrap: anywhere;
}
.error {
  color: #bd3434;
  font-size: 12px;
  max-width: 350px;
  overflow-wrap: anywhere;
}
.meta-form {
  max-width: 680px;
}
.meta-form .ant-form-item {
  margin-top: 16px;
}
.workbench {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: 28px;
}
.source-panel {
  max-height: 72vh;
  overflow: auto;
  border-right: 1px solid #ddd;
  padding-right: 20px;
}
.note-panel {
  min-width: 0;
}
.note-panel .ant-form-item {
  margin-top: 16px;
}
.source-block,
.evidence {
  border-bottom: 1px solid #ddd;
  padding: 12px 0;
}
pre {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font-family: inherit;
  font-size: 14px;
}
.check-result {
  padding: 12px;
  background: #f4f7f4;
}
.notice {
  margin-bottom: 15px;
}
.original-pdf {
  width: 100%;
  height: 76vh;
  border: 0;
}
@media (max-width: 760px) {
  .search-toolbar {
    grid-template-columns: minmax(0, 1fr) max-content;
  }
  .search-question {
    grid-column: 1 / -1;
  }
  .workbench {
    grid-template-columns: minmax(0, 1fr);
  }
  .source-panel {
    max-height: 35vh;
    border-right: 0;
    border-bottom: 1px solid #ddd;
  }
  .tools > * {
    max-width: 100%;
  }
}
</style>
