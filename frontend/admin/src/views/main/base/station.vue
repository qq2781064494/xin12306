<template>
  <record-list resource="station" title="车站" v-model:form="station" :fields="fields">
    <a-form-item label="站名">
      <a-input v-model:value="station.name" />
    </a-form-item>
    <a-form-item label="站名拼音">
      <a-input v-model:value="station.namePinyin" disabled/>
    </a-form-item>
    <a-form-item label="拼音首字母">
      <a-input v-model:value="station.namePy" disabled/>
    </a-form-item>
  </record-list>
</template>

<script setup>
import RecordList from '../records/RecordList.vue';
import {usePinyin} from '../records/usePinyin';

const fields = {name: '站名', namePinyin: '站名拼音', namePy: '站名拼音首字母'};
// 车站目录除全拼外，还需要生成首字母供下拉搜索。
const station = usePinyin(['name'], true);
</script>
