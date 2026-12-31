<template>
  <p>
    <a-space>
      <slot name="filters" :filters="filters" />
      <a-button type="primary" @click="query()">{{queryText}}</a-button>
      <a-button v-if="title && !editOnly" type="primary" @click="edit()">新增</a-button>
    </a-space>
  </p>
  <a-table :data-source="rows" :columns="columns" :pagination="pagination" row-key="id"
           :loading="loading || writing" @change="page => query(page)">
    <template #bodyCell="{column, record, text}">
      <a-space v-if="column.dataIndex === 'operation'">
        <a-popconfirm v-if="!editOnly" title="删除后不可恢复，确认删除?" @confirm="remove(record)"
                      ok-text="确认" cancel-text="取消">
          <a style="color: red">删除</a>
        </a-popconfirm>
        <a @click="edit(record)">{{editText}}</a>
        <slot name="actions" :record="record" :write="write" />
      </a-space>
      <slot v-else-if="$slots[column.dataIndex]" :name="column.dataIndex" :record="record" :text="text" />
    </template>
  </a-table>
  <a-modal v-if="title" v-model:visible="visible" :title="title" @ok="save"
           :confirm-loading="writing" ok-text="确认" cancel-text="取消">
    <a-form :model="form" :label-col="{span: 4}" :wrapper-col="{span: 20}">
      <slot />
    </a-form>
  </a-modal>
</template>

<script setup>
// 随当前路由加载重型控件，首屏不再统一注册。
import ATable from 'ant-design-vue/es/table';
import 'ant-design-vue/es/table/style/css';
import {ref} from 'vue';
import axios from 'axios';
import {useRecords} from './useRecords';

// 没有编辑标题的页面只读；令牌页只允许编辑现有行。字段顺序即表头顺序。
const props = defineProps({
  resource: String, fields: Object, title: String, form: Object, defaults: Object, editOnly: Boolean,
  queryText: {type: String, default: '刷新'}, editText: {type: String, default: '编辑'}
});
const emit = defineEmits(['update:form']);
const {endpoint, filters, rows, pagination, loading, writing, query, write} = useRecords(props.resource);
const columns = Object.entries(props.fields).map(([key, title]) => ({key, title, dataIndex: key}));
if (props.title) columns.push({title: '操作', dataIndex: 'operation'});
const visible = ref(false);

function edit(record) {
  if (writing.value) return;
  emit('update:form', record ? window.Tool.copy(record) : {...props.defaults});
  visible.value = true;
}

async function save() {
  if (await write(() => axios.post(endpoint + '/save', props.form), '保存成功！')) visible.value = false;
}

function remove(record) {
  write(() => axios.delete(endpoint + '/delete/' + record.id), '删除成功！');
}
</script>
