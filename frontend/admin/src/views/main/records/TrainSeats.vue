<template>
  <record-list :resource="daily ? 'daily-train-seat' : 'train-seat'" :fields="fields" query-text="查找">
    <template #filters="{filters}">
      <train-select-view v-model="filters.trainCode" width="200px" />
    </template>
    <template #col="{record}">{{seatColumn(record)}}</template>
    <template #seatType="{text}">{{seatTypes.get(text)}}</template>
  </record-list>
</template>

<script setup>
import TrainSelectView from '@/components/train-select.vue';
import RecordList from './RecordList.vue';

const props = defineProps({daily: Boolean});
const fields = {
  ...(props.daily ? {date: '日期'} : {}), trainCode: '车次编号', carriageIndex: props.daily ? '箱序' : '厢序',
  row: '排号', col: '列号', seatType: '座位类型', carriageSeatIndex: props.daily ? '同车箱座序' : '同车厢座序',
  ...(props.daily ? {sell: '售卖情况'} : {})
};
const seatTypes = new Map(window.SEAT_TYPE_ARRAY.map(item => [item.code, item.desc]));

// 同一个列号可能分属不同席别；不属于该席别的列号仍留空。
function seatColumn(row) {
  return window.SEAT_COL_ARRAY.find(item => item.type === row.seatType && item.code === row.col)?.desc;
}
</script>
