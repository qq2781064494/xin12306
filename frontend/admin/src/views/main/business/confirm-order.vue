<template>
  <record-list resource="confirm-order" :fields="fields">
    <template #status="{text}">{{statuses.get(text)}}</template>
  </record-list>
</template>

<script setup>
import RecordList from '../records/RecordList.vue';

// 订单只读，状态仍按票务枚举展示，保留服务端原始车票内容。
const fields = {
  memberId: '会员id', date: '日期', trainCode: '车次编号', start: '出发站', end: '到达站',
  dailyTrainTicketId: '余票ID', tickets: '车票', status: '订单状态'
};
const statuses = new Map(window.CONFIRM_ORDER_STATUS_ARRAY.map(item => [item.code, item.desc]));
</script>
