<template>
  <a-select :value="modelValue" :style="{ width: width || '100%' }" show-search allow-clear
            :placeholder="train ? '请选择车次' : '请选择车站'" :options="filtered"
            :filter-option="false" @search="filter" @change="change" @dropdownVisibleChange="opened" />
</template>

<script>
/* global SessionStorage, SESSION_ALL_TRAIN */
import { inject, markRaw, onMounted, shallowRef } from 'vue';
import { notification } from 'ant-design-vue';
import axios from 'axios';

// 管理端多处选择器只共用在途请求，会员页另用本页提供的目录。
const adminPending = new Map();

function prepare(rows, train) {
  const byValue = new Map();
  const options = rows.map(row => {
    const [value, first, last] = train
      ? [row.code, row.start, row.end]
      : [row.name, row.namePinyin, row.namePy];
    // 车站没有 code；按 v-model 的实际值索引，清空时不得发出第一站。
    if (!byValue.has(value)) byValue.set(value, row);
    return {value, label: `${value} ${first} ~ ${last}`, search: (value + first + last).toUpperCase()};
  });
  return {options: markRaw(options), byValue};
}

async function load(url, train, admin) {
  // 仅管理端车次使用已有会话缓存，保留原会话的生命周期。
  if (admin && train) {
    try {
      const saved = SessionStorage.get(SESSION_ALL_TRAIN);
      if (Array.isArray(saved) && saved.length) return prepare(saved, true);
    } catch { /* 会话缓存损坏时重新请求。 */ }
  }
  const {data} = await axios.get(url, {timeout: 15000});
  if (!data.success || !Array.isArray(data.content)) {
    notification.error({description: data.message || '列表加载失败，请重新打开下拉框重试'});
    return null;
  }
  if (admin && train) {
    try { SessionStorage.set(SESSION_ALL_TRAIN, data.content); } catch { /* 不因缓存写满而丢弃本次结果。 */ }
  }
  return prepare(data.content, train);
}

export default {
  name: 'RailSelect',
  props: {modelValue: String, width: String, train: Boolean, admin: Boolean},
  emits: ['update:modelValue', 'change'],
  setup(props, {emit}) {
    // 大列表只整体替换，避免给每一行创建响应式代理和独立的 Option 节点。
    let choices = prepare([], props.train);
    const filtered = shallowRef(choices.options);
    let last = '';
    function filter(input) {
      // 追加输入只需在旧命中中找子串；退格、替换和清空重新从完整目录筛选。
      const term = input.toUpperCase();
      const source = term.startsWith(last) ? filtered.value : choices.options;
      const next = term ? source.filter(row => row.search.includes(term)) : choices.options;
      if (source !== filtered.value || next.length !== filtered.value.length) filtered.value = markRaw(next);
      last = term;
    }
    // 先共享 Promise 再等结果；新页面和新会员不能沿用上一页未完成的请求。
    const catalog = !props.admin && !props.train ? inject('ticketStations', null) : null;
    const requests = catalog || (props.admin ? adminPending : new Map());
    async function refresh() {
      const {admin, train} = props;
      const url = `/business/${admin ? 'admin/' : ''}${train ? 'train' : 'station'}/query-all`;
      if (!requests.has(url)) {
        requests.set(url, load(url, train, admin).catch(error => {
          // 会员 401 由拦截器处理。一个失败请求只提示一次，打开下拉框可以重试。
          if (admin || error.response?.status !== 401) {
            notification.error({description: (train ? '车次' : '车站') + '加载失败，请重新打开下拉框重试'});
          }
          return null;
        }).then(result => {
          if (!catalog || !result?.options.length) requests.delete(url);
          return result;
        }));
      }
      const result = await requests.get(url);
      if (!result) return;
      choices = result;
      // 请求未完成时用户也可以输入，数据到达后按当前关键字重算。
      filtered.value = choices.options;
      filter(last);
    }
    onMounted(refresh);
    function opened(show) {
      if (!show) filter('');
      else if (!choices.options.length) return refresh();
    }
    function change(value) {
      emit('update:modelValue', value);
      emit('change', choices.byValue.get(value) || {});
    }
    return {filtered, change, filter, opened};
  },
};
</script>
