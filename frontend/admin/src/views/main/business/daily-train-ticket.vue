<template>
  <record-list resource="daily-train-ticket" :fields="fields" query-text="查找">
    <template #filters="{filters}">
      <train-select-view v-model="filters.trainCode" width="200px" />
      <a-date-picker v-model:value="filters.date" valueFormat="YYYY-MM-DD" placeholder="请选择日期" />
      <station-select-view v-model="filters.start" width="200px" />
      <station-select-view v-model="filters.end" width="200px" />
    </template>
    <template #station="{record}">{{record.start}}<br/>{{record.end}}</template>
    <template #time="{record}">{{record.startTime}}<br/>{{record.endTime}}</template>
    <template #duration="{record}">
      {{duration(record.startTime, record.endTime)}}<br/>
      <div>{{record.startTime >= record.endTime ? '次日到达' : '当日到达'}}</div>
    </template>
    <template v-for="seat in Object.keys(seats)" :key="seat" #[seat]="{record, text}">
      <div v-if="text >= 0">{{text}}<br/>{{record[seat + 'Price']}}￥</div>
      <div v-else>--</div>
    </template>
  </record-list>
</template>

<script setup>
// 随当前路由加载重型控件，首屏不再统一注册。
import ADatePicker from 'ant-design-vue/es/date-picker';
import 'ant-design-vue/es/date-picker/style/css';
import dayjs from 'dayjs';
import StationSelectView from '@/components/station-select.vue';
import TrainSelectView from '@/components/train-select.vue';
import RecordList from '../records/RecordList.vue';

// 余量为零时依然展示价格，负数才表示没有该席别。
const seats = {ydz: '一等座', edz: '二等座', rw: '软卧', yw: '硬卧'};
const fields = {date: '日期', trainCode: '车次编号', station: '车站', time: '时间', duration: '历时', ...seats};

function duration(start, end) {
  const diff = dayjs(end, 'HH:mm:ss').diff(dayjs(start, 'HH:mm:ss'), 'seconds');
  return dayjs('00:00:00', 'HH:mm:ss').second(diff).format('HH:mm:ss');
}
</script>
