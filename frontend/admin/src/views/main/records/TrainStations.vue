<template>
  <record-list :resource="daily ? 'daily-train-station' : 'train-station'" :fields="fields"
               :title="daily ? '每日车站' : '火车车站'" :query-text="daily ? '刷新' : '查找'"
               v-model:form="station" :defaults="{arrivalDayOffset: 0, departureDayOffset: 0}">
    <template #filters="{filters}">
      <a-date-picker v-if="daily" v-model:value="filters.date" valueFormat="YYYY-MM-DD" placeholder="请选择日期" />
      <train-select-view v-model="filters.trainCode" width="200px" />
    </template>
    <template #inTime="{record, text}">{{clock(text, record.arrivalDayOffset)}}</template>
    <template #outTime="{record, text}">{{clock(text, record.departureDayOffset)}}</template>
    <a-form-item v-if="daily" label="日期">
      <a-date-picker v-model:value="station.date" valueFormat="YYYY-MM-DD" placeholder="请选择日期" />
    </a-form-item>
    <a-form-item label="车次编号">
      <train-select-view v-model="station.trainCode" />
    </a-form-item>
    <a-form-item label="站序">
      <a-input v-if="daily" v-model:value="station.index" />
      <a-input-number v-else v-model:value="station.index" :min="1" :max="512" />
    </a-form-item>
    <a-form-item label="站名">
      <a-input v-if="daily" v-model:value="station.name" />
      <station-select-view v-else v-model="station.name" />
    </a-form-item>
    <a-form-item label="站名拼音">
      <a-input v-model:value="station.namePinyin" disabled />
    </a-form-item>
    <a-form-item label="进站时间">
      <a-time-picker v-model:value="station.inTime" valueFormat="HH:mm:ss" placeholder="请选择时间" />
    </a-form-item>
    <a-form-item label="到达跨天">
      <a-input-number v-model:value="station.arrivalDayOffset" :min="0" :max="14" />
    </a-form-item>
    <a-form-item label="出站时间">
      <a-time-picker v-model:value="station.outTime" valueFormat="HH:mm:ss" placeholder="请选择时间" />
    </a-form-item>
    <a-form-item label="出发跨天">
      <a-input-number v-model:value="station.departureDayOffset" :min="0" :max="14" />
    </a-form-item>
    <a-form-item label="停站时长">
      <a-time-picker v-model:value="station.stopTime" valueFormat="HH:mm:ss" placeholder="请选择时间" disabled />
    </a-form-item>
    <a-form-item label="里程（公里）">
      <a-input v-model:value="station.km" />
    </a-form-item>
  </record-list>
</template>

<script setup>
// 随当前路由加载重型控件，首屏不再统一注册。
import ADatePicker from 'ant-design-vue/es/date-picker';
import 'ant-design-vue/es/date-picker/style/css';
import ATimePicker from 'ant-design-vue/es/time-picker';
import 'ant-design-vue/es/time-picker/style/css';
import {watchEffect} from 'vue';
import {stopDuration} from '@/utils/railway-time';
import TrainSelectView from '@/components/train-select.vue';
import StationSelectView from '@/components/station-select.vue';
import RecordList from './RecordList.vue';
import {usePinyin} from './usePinyin';

const props = defineProps({daily: Boolean});
const fields = {
  ...(props.daily ? {date: '日期'} : {}), trainCode: '车次编号', index: '站序', name: '站名', namePinyin: '站名拼音',
  inTime: '进站时间', outTime: '出站时间', stopTime: '停站时长', km: '里程（公里）'
};
const station = usePinyin(['name']);
const clock = (time, offset) => time ? `第${offset + 1}天 ${time}` : '-';

// 到达和出发可能跨午夜；时刻或任一偏移变化后重算停站时间。
watchEffect(() => {
  station.value.stopTime = stopDuration(station.value);
});
</script>
