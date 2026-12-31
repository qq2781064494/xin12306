<template>
  <record-list resource="train" title="车次" v-model:form="train" :fields="fields">
    <template #type="{text}">{{types.get(text)}}</template>
    <template #actions="{record, write}">
      <a-popconfirm title="生成座位将删除已有记录，确认生成座位?" @confirm="generate(record.code, write)"
                    ok-text="确认" cancel-text="取消">
        <a>生成座位</a>
      </a-popconfirm>
    </template>
    <a-form-item label="车次编号">
      <a-input v-model:value="train.code" :disabled="!!train.id"/>
    </a-form-item>
    <a-form-item label="车次类型">
      <a-select v-model:value="train.type">
        <a-select-option v-for="item in trainTypes" :key="item.code" :value="item.code">
          {{item.desc}}
        </a-select-option>
      </a-select>
    </a-form-item>
    <a-form-item label="始发站">
      <station-select-view v-model="train.start"></station-select-view>
    </a-form-item>
    <a-form-item label="始发站拼音">
      <a-input v-model:value="train.startPinyin" disabled/>
    </a-form-item>
    <a-form-item label="出发时间">
      <a-time-picker v-model:value="train.startTime" valueFormat="HH:mm:ss" placeholder="请选择时间" />
    </a-form-item>
    <a-form-item label="终点站">
      <station-select-view v-model="train.end"></station-select-view>
    </a-form-item>
    <a-form-item label="终点站拼音">
      <a-input v-model:value="train.endPinyin" disabled/>
    </a-form-item>
    <a-form-item label="到站时间">
      <a-time-picker v-model:value="train.endTime" valueFormat="HH:mm:ss" placeholder="请选择时间" />
    </a-form-item>
  </record-list>
</template>

<script setup>
// 随当前路由加载重型控件，首屏不再统一注册。
import ATimePicker from 'ant-design-vue/es/time-picker';
import 'ant-design-vue/es/time-picker/style/css';
import axios from 'axios';
import StationSelectView from '@/components/station-select.vue';
import RecordList from '../records/RecordList.vue';
import {usePinyin} from '../records/usePinyin';

const fields = {
  code: '车次编号', type: '车次类型', start: '始发站', startPinyin: '始发站拼音', startTime: '出发时间',
  end: '终点站', endPinyin: '终点站拼音', endTime: '到站时间'
};
const trainTypes = window.TRAIN_TYPE_ARRAY;
const types = new Map(trainTypes.map(item => [item.code, item.desc]));
const train = usePinyin(['start', 'end']);

// 此 GET 会覆盖座位，仅由二次确认触发，不参与列表查询合并或重试。
function generate(code, write) {
  write(() => axios.get('/business/admin/train/gen-seat/' + code), '生成成功！', false);
}
</script>
