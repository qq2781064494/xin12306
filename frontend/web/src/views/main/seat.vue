<template>
  <div v-if="!param.date">
    请到余票查询里选择一趟列车，
    <router-link to="/ticket">跳转到余票查询</router-link>
  </div>
  <div v-else>
    <p style="font-weight: bold;">
      日期：{{param.date}}，车次：{{param.trainCode}}，出发站：{{param.start}}，到达站：{{param.end}}
    </p>
    <table>
      <tr>
        <td style="width: 25px; background: #FF9900;"></td>
        <td>：已被购买</td>
        <td style="width: 20px;"></td>
        <td style="width: 25px; background: #999999;"></td>
        <td>：未被购买</td>
      </tr>
    </table>
    <br>
    <div v-for="(columns, carriage) in train" :key="carriage"
         style="border: 3px solid #99CCFF; margin-bottom: 30px; padding: 5px; border-radius: 4px">
      <div style="width: 50px; height: 10px; position: relative; top: -15px; text-align: center; background: white">
        {{carriage}}
      </div>
      <table>
        <tr>
          <td v-for="row in Object.values(columns)[0].length" :key="row" style="text-align: center">
            {{row}}
          </td>
        </tr>
        <tr v-for="(seats, col) in columns" :key="col">
          <td v-for="(sold, index) in seats" :key="index" :style="sold ? purchased : available">{{col}}</td>
        </tr>
      </table>
    </div>
  </div>
</template>

<script>
import {defineComponent, onMounted, shallowRef} from 'vue';
import axios from 'axios';
import {notification} from 'ant-design-vue';
import {useRoute} from 'vue-router';

const available = {textAlign: 'center', border: '2px solid white', padding: '0 4px', color: 'white', background: '#999999'};
const purchased = {...available, background: '#FF9900'};

export default defineComponent({
  name: 'seat-view',
  setup() {
    const param = useRoute().query;
    const train = shallowRef({});
    onMounted(async () => {
      const {date, trainCode, startIndex, endIndex} = param;
      if (!date) return;
      const {data} = await axios.get('/business/seat-sell/query', {params: {date, trainCode}});
      if (!data.success) return notification.error({description: data.message});

      // 站序从零开始，位图按相邻站区间编码，到达站之后的售卖不影响本段。
      const length = endIndex - startIndex;
      const grouped = Object.create(null);
      for (const {carriageIndex, col, sell} of data.content) {
        const columns = grouped['车箱' + carriageIndex] ??= Object.create(null);
        const seats = columns[col] ??= [];
        // 沿用旧图的数值判断，包括空区间和历史记录中不完整的位图。
        seats.push(parseInt(sell.substr(startIndex, length)) > 0);
      }
      // 按接口座序一次发布整张图，无需逐座建立深层响应式对象。
      train.value = grouped;
    });
    return {param, train, purchased, available};
  }
});
</script>
