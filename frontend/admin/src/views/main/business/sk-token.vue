<template>
  <!-- 令牌只允许修改余量，日期、车次及原记录主键保持不变。 -->
  <record-list resource="sk-token" title="秒杀令牌" v-model:form="skToken" :fields="fields"
               edit-only edit-text="修改令牌余量">
    <a-form-item label="日期">
      <a-date-picker v-model:value="skToken.date" valueFormat="YYYY-MM-DD" placeholder="请选择日期" disabled/>
    </a-form-item>
    <a-form-item label="车次编号">
      <a-input v-model:value="skToken.trainCode" disabled/>
    </a-form-item>
    <a-form-item label="令牌余量">
      <a-input v-model:value="skToken.count" />
    </a-form-item>
  </record-list>
</template>

<script setup>
// 随当前路由加载重型控件，首屏不再统一注册。
import ADatePicker from 'ant-design-vue/es/date-picker';
import 'ant-design-vue/es/date-picker/style/css';
import {ref} from 'vue';
import RecordList from '../records/RecordList.vue';

const fields = {date: '日期', trainCode: '车次编号', count: '令牌余量'};
const skToken = ref({});
</script>
