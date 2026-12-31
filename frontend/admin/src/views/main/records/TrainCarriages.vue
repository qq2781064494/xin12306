<template>
  <record-list :resource="daily ? 'daily-train-carriage' : 'train-carriage'" :fields="fields"
               :query-text="daily ? '刷新' : '查找'" :title="daily ? '每日车箱' : '火车车厢'" v-model:form="carriage">
    <template #filters="{filters}">
      <a-date-picker v-if="daily" v-model:value="filters.date" valueFormat="YYYY-MM-DD" placeholder="请选择日期" />
      <train-select-view v-model="filters.trainCode" width="200px" />
    </template>
    <template #seatType="{text}">{{seatTypes.get(text)}}</template>
    <a-form-item v-if="daily" label="日期">
      <a-date-picker v-model:value="carriage.date" valueFormat="YYYY-MM-DD" placeholder="请选择日期" />
    </a-form-item>
    <a-form-item label="车次编号">
      <train-select-view v-model="carriage.trainCode" :width="daily ? '200px' : undefined" />
    </a-form-item>
    <a-form-item :label="fields.index">
      <a-input v-model:value="carriage.index" />
    </a-form-item>
    <a-form-item label="座位类型">
      <a-select v-model:value="carriage.seatType">
        <a-select-option v-for="item in types" :key="item.code" :value="item.code">{{item.desc}}</a-select-option>
      </a-select>
    </a-form-item>
    <a-form-item label="排数">
      <a-input v-model:value="carriage.rowCount" />
    </a-form-item>
  </record-list>
</template>

<script setup>
// 随当前路由加载重型控件，首屏不再统一注册。
import ADatePicker from 'ant-design-vue/es/date-picker';
import 'ant-design-vue/es/date-picker/style/css';
import {ref} from 'vue';
import TrainSelectView from '@/components/train-select.vue';
import RecordList from './RecordList.vue';

const props = defineProps({daily: Boolean});
const carriage = ref({});
const types = window.SEAT_TYPE_ARRAY;
const seatTypes = new Map(types.map(item => [item.code, item.desc]));
// 座位总数及列数由服务端计算，仅出现在列表。
const fields = {
  ...(props.daily ? {date: '日期'} : {}), trainCode: '车次编号', index: props.daily ? '箱序' : '厢号',
  seatType: '座位类型', seatCount: '座位数', rowCount: '排数', colCount: '列数'
};
</script>
