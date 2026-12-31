<template>
  <div class="order-train">
    <span class="order-train-main">{{boardingDate(dailyTrainTicket)}}</span>&nbsp;
    <span class="order-train-main">{{dailyTrainTicket.trainCode}}</span>次&nbsp;
    <span class="order-train-main">{{dailyTrainTicket.start}}</span>站
    <span class="order-train-main">({{dailyTrainTicket.startTime}})</span>&nbsp;
    <span class="order-train-main">——</span>&nbsp;
    <span class="order-train-main">{{dailyTrainTicket.end}}</span>站
    <span class="order-train-main">({{arrivalDate(dailyTrainTicket)}} {{dailyTrainTicket.endTime}})</span>&nbsp;

    <div class="order-train-ticket">
      <span v-for="item in seatTypes" :key="item.type">
        <span>{{item.desc}}</span>：
        <span class="order-train-ticket-main">{{item.price}}￥</span>&nbsp;
        <span class="order-train-ticket-main">{{item.count}}</span>&nbsp;张票&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;
      </span>
    </div>
  </div>
  <a-divider></a-divider>
  <b>勾选要购票的乘客：</b>&nbsp;
  <a-checkbox-group v-model:value="passengerChecks" :options="passengerOptions" />

  <div class="order-tickets">
    <a-row class="order-tickets-header" v-if="tickets.length > 0">
      <a-col :span="2">乘客</a-col>
      <a-col :span="6">身份证</a-col>
      <a-col :span="4">票种</a-col>
      <a-col :span="4">座位类型</a-col>
    </a-row>
    <a-row class="order-tickets-row" v-for="ticket in tickets" :key="ticket.passengerId">
      <a-col :span="2">{{ticket.passengerName}}</a-col>
      <a-col :span="6">{{ticket.passengerIdCard}}</a-col>
      <a-col :span="4">
        <a-select v-model:value="ticket.passengerType" style="width: 100%">
          <a-select-option v-for="item in PASSENGER_TYPE_ARRAY" :key="item.code" :value="item.code">
            {{item.desc}}
          </a-select-option>
        </a-select>
      </a-col>
      <a-col :span="4">
        <a-select v-model:value="ticket.seatTypeCode" style="width: 100%">
          <a-select-option v-for="item in seatTypes" :key="item.code" :value="item.code">
            {{item.desc}}
          </a-select-option>
        </a-select>
      </a-col>
    </a-row>
  </div>
  <div v-if="tickets.length > 0">
    <a-button type="primary" size="large" @click="finishCheckPassenger">提交订单</a-button>
  </div>

  <a-modal v-model:visible="visible" title="请核对以下信息"
           style="top: 50px; width: 800px"
           ok-text="确认" cancel-text="取消"
           @ok="showFirstImageCodeModal">
    <div class="order-tickets">
      <a-row class="order-tickets-header" v-if="tickets.length > 0">
        <a-col :span="3">乘客</a-col>
        <a-col :span="15">身份证</a-col>
        <a-col :span="3">票种</a-col>
        <a-col :span="3">座位类型</a-col>
      </a-row>
      <a-row class="order-tickets-row" v-for="ticket in tickets" :key="ticket.passengerId">
        <a-col :span="3">{{ticket.passengerName}}</a-col>
        <a-col :span="15">{{ticket.passengerIdCard}}</a-col>
        <a-col :span="3">
          <span v-for="item in PASSENGER_TYPE_ARRAY" :key="item.code">
            <span v-if="item.code === ticket.passengerType">
              {{item.desc}}
            </span>
          </span>
        </a-col>
        <a-col :span="3">
          <span v-for="item in seatTypes" :key="item.code">
            <span v-if="item.code === ticket.seatTypeCode">
              {{item.desc}}
            </span>
          </span>
        </a-col>
      </a-row>
      <br/>
      <div v-if="chooseSeatType === 0" style="color: red;">
        您购买的车票不支持选座
        <div>12306规则：只有全部是一等座或全部是二等座才支持选座</div>
        <div>12306规则：余票小于一定数量时，不允许选座（本项目以20为例）</div>
      </div>
      <div v-else style="text-align: center">
        <a-switch class="choose-seat-item" v-for="item in SEAT_COL_ARRAY" :key="item.code"
                  v-model:checked="chooseSeatObj[item.code + '1']" :checked-children="item.desc" :un-checked-children="item.desc" />
        <div v-if="tickets.length > 1">
          <a-switch class="choose-seat-item" v-for="item in SEAT_COL_ARRAY" :key="item.code"
                    v-model:checked="chooseSeatObj[item.code + '2']" :checked-children="item.desc" :un-checked-children="item.desc" />
        </div>
        <div style="color: #999999">提示：您可以选择{{tickets.length}}个座位</div>
      </div>
    </div>
  </a-modal>

  <!-- 第二层验证码 后端 -->
  <a-modal v-model:visible="imageCodeModalVisible" :mask-closable="!submitting" :keyboard="!submitting" :title="null" :footer="null" :closable="false"
           style="top: 50px; width: 400px">
    <p style="text-align: center; font-weight: bold; font-size: 18px">
      使用服务端验证码削弱瞬时高峰<br/>
      防止机器人刷票
    </p>
    <p>
      <a-input v-model:value="imageCode" :disabled="submitting" placeholder="图片验证码">
        <template #suffix>
          <img v-if="imageCodeSrc" :src="imageCodeSrc" alt="验证码" @click="loadImageCode"/>
          <a-button v-else type="link" :loading="imageLoading" @click="loadImageCode">重新加载</a-button>
        </template>
      </a-input>
    </p>
    <a-button type="danger" block :loading="submitting" :disabled="!imageCodeSrc" @click="handleOk">输入验证码后开始购票</a-button>
  </a-modal>

  <!-- 第一层验证码 纯前端 -->
  <a-modal v-model:visible="firstImageCodeModalVisible" :title="null" :footer="null" :closable="false"
           style="top: 50px; width: 400px">
    <p style="text-align: center; font-weight: bold; font-size: 18px">
      使用纯前端验证码削弱瞬时高峰<br/>
      减小后端验证码接口的压力
    </p>
    <p>
      <a-input v-model:value="firstImageCodeTarget" placeholder="验证码">
        <template #suffix>
          {{firstImageCodeSourceA}} + {{firstImageCodeSourceB}}
        </template>
      </a-input>
    </p>
    <a-button type="danger" block @click="validFirstImageCode">提交验证码</a-button>
  </a-modal>

  <a-modal v-model:visible="lineModalVisible" title="排队购票" :footer="null" :maskClosable="false" :closable="false" :keyboard="false"
           style="top: 50px; width: 400px">
    <div class="book-line">
      <div v-if="recheck" role="status">暂时无法核对购票结果，请勿重复提交。可重新核对或查看本人车票。</div>
      <div v-else-if="retrying"><loading-outlined /> 状态暂不可用，正在重试查询...</div>
      <div v-else-if="confirmOrderLineCount < 0">
        <loading-outlined /> 系统正在处理中...
      </div>
      <div v-else>
        <loading-outlined /> 您前面还有{{confirmOrderLineCount}}位用户在购票，排队中，请稍候
      </div>
    </div>
    <br/>
    <a-space v-if="recheck">
      <a-button type="primary" :loading="checking" @click="checkAgain">重新核对</a-button>
      <router-link to="/my-ticket">我的车票</router-link>
    </a-space>
    <a-button v-else type="danger" :disabled="!confirmOrderId" :loading="cancelling" @click="onCancelOrder">取消购票</a-button>
  </a-modal>
</template>

<script>

import {defineComponent, ref, onMounted, onBeforeUnmount, watch, computed} from 'vue';
import {useStore} from 'vuex';
import axios from "axios";
import {notification} from "ant-design-vue";
import {boardingDate, arrivalDate} from "@/utils/railway-time.mjs";
import {captchaBlob} from "@/utils/ticket-captcha.mjs";
import {publicConfig} from '../../../../runtime-config';

export default defineComponent({
  name: "order-view",
  setup() {
    const passengers = ref([]);
    const passengerOptions = ref([]);
    const passengerChecks = ref([]);
    const dailyTrainTicket = SessionStorage.get(SESSION_ORDER) || {};

    const SEAT_TYPE = window.SEAT_TYPE;

    const seatTypes = Object.entries(SEAT_TYPE).map(([type, {code, desc}]) => {
      const key = type.toLowerCase();
      return {type, code, desc, count: dailyTrainTicket[key], price: dailyTrainTicket[key + 'Price']};
    }).filter(item => item.count >= 0);
    // 普速可能只有硬座；默认选择实际有票的席别。
    const defaultSeat = seatTypes.find(item => item.count > 0)?.code || seatTypes[0]?.code;
    const tickets = ref([]);
    const PASSENGER_TYPE_ARRAY = window.PASSENGER_TYPE_ARRAY;
    const visible = ref(false);
    const lineModalVisible = ref(false);
    const confirmOrderId = ref();
    const queuedAdmissionEnabled = publicConfig.features.queuedAdmission === true;
    const confirmOrderLineCount = ref(-1);

    watch(passengerChecks, selected => {
      tickets.value = selected.map(item => ({
        passengerId: item.id, passengerType: item.type, seatTypeCode: defaultSeat,
        passengerName: item.name, passengerIdCard: item.idCard
      }));
    });

    // 0：不支持选座；1：选一等座；2：选二等座
    const chooseSeatType = ref(0);
    // 根据选择的座位类型，计算出对应的列，比如要选的是一等座，就筛选出ACDF，要选的是二等座，就筛选出ABCDF
    const SEAT_COL_ARRAY = computed(() => {
      return window.SEAT_COL_ARRAY.filter(item => item.type === chooseSeatType.value);
    });
    // 选择的座位
    // {
    //   A1: false, C1: true，D1: false, F1: false，
    //   A2: false, C2: false，D2: true, F2: false
    // }
    const chooseSeatObj = ref({});
    watch(() => SEAT_COL_ARRAY.value, () => {
      chooseSeatObj.value = {};
      for (let i = 1; i <= 2; i++) {
        SEAT_COL_ARRAY.value.forEach((item) => {
          chooseSeatObj.value[item.code + i] = false;
        })
      }

    }, {immediate: true});

    const handleQueryPassenger = () => {
      axios.get("/member/passenger/query-mine", {signal: session.signal}).then((response) => {
        if (disposed) return;
        let data = response.data;
        if (data.success) {
          passengers.value = data.content;
          passengers.value.forEach((item) => passengerOptions.value.push({
            label: item.name,
            value: item
          }))
        } else {
          notification.error({description: data.message});
        }
      }).catch(error => {
        if (!disposed && error.response?.status !== 401) notification.error({description: '乘车人加载失败'});
      });
    };

    function finishCheckPassenger() {
      if (tickets.value.length > 5) return notification.error({description: '最多只能购买5张车票'});
      // 预检只累计本次需求，不修改从查票页带来的库存。
      const demand = new Map();
      for (const {seatTypeCode: code} of tickets.value) {
        const count = (demand.get(code) || 0) + 1;
        const seat = seatTypes.find(item => item.code === code);
        if (seat && count > seat.count) return notification.error({description: seat.desc + '余票不足'});
        demand.set(code, count);
      }
      const code = tickets.value[0]?.seatTypeCode;
      const available = seatTypes.find(item => item.code === code)?.count;
      // 一等或二等单一席别，且选座前至少有 20 张票时才显示座位布局。
      chooseSeatType.value = demand.size === 1 && available >= 20
        && [SEAT_TYPE.YDZ.code, SEAT_TYPE.EDZ.code].includes(code) ? code : 0;
      visible.value = true;
    }

    // 同一次提交的准备和等待互斥，不因双击、读超时或恢复连接而再提交订单。
    const submitting = ref(false);
    const cancelling = ref(false);
    const retrying = ref(false);
    const checking = ref(false);
    const recheck = ref();
    const session = new AbortController();
    const store = useStore();
    let disposed = false;
    let timer, reader;
    const prefix = '/business/confirm-order/';
    const terminal = {
      '-1': ['success', '购票成功！'],
      '-2': ['error', '购票失败！'],
      '-3': ['error', '抱歉，没票了！'],
      '-4': ['success', '订单已取消']
    };

    function stopReading() {
      clearTimeout(timer);
      reader?.abort();
      recheck.value = undefined;
    }

    // 只复查被拒绝的原 GET；身份和请求号由原调用保留，不接受界面传入其他编号。
    async function checkAgain() {
      if (disposed || checking.value || !recheck.value) return;
      checking.value = true;
      try { await recheck.value(); } finally { checking.value = false; }
    }

    function finish(method, description) {
      stopReading();
      lineModalVisible.value = false;
      confirmOrderId.value = undefined;
      notification[method]({description});
    }

    function observe(requestId, allowProbe = false) {
      stopReading();
      reader = new AbortController();
      const {signal} = reader;
      const path = requestId ? 'requests/' + requestId : 'query-line-count/' + confirmOrderId.value;
      let delay = 0;
      let deferred = 0;
      async function check() {
        if (signal.aborted) return;
        let probe = false;
        try {
          const {data} = await axios.get(prefix + path, {signal, timeout: 10000});
          if (signal.aborted) return;
          if (!data.success) throw new Error();
          const result = data.content;
          // 同一笔提交只提前一次；首查就受理时，允许把这次机会留给订单查询。
          probe = allowProbe && !delay && (requestId ? result?.status === 'PENDING_OR_UNKNOWN' : result === 0);
          if (requestId) {
            if (result?.status === 'REJECTED') return finish('error', result.message || '购票未受理');
            if (result?.status === 'ACCEPTED' && result.orderId) {
              confirmOrderId.value = result.orderId;
              // 请求号不能当订单号；只在受理成功后，以原订单号立即核验出票状态。
              return observe(undefined, allowProbe && !delay);
            }
            if (result?.status !== 'PENDING_OR_UNKNOWN') throw new Error();
          } else {
            if (!Number.isInteger(result)) throw new Error();
            if (terminal[result]) return finish(...terminal[result]);
            if (result < 0) throw new Error();
            confirmOrderLineCount.value = result;
          }
          retrying.value = false;
          recheck.value = undefined;
        } catch (error) {
          const status = error.response?.status;
          if (signal.aborted) return;
          if (status === 401) return closeSession();
          if (status === 400 || status === 403) {
            // 无权读取与原号不可查都不能推断出票失败，也不能借重试探测订单归属。
            allowProbe = false;
            recheck.value = check;
            return;
          }
          if (recheck.value) return notification.warning({description: '本次核对未完成，请稍后重试'});
          retrying.value = true;
        }
        // 每次请求完成后才安排下一次。短暂探测后逐步退避，加入抖动分散长队列流量。
        delay = retrying.value ? Math.max(1000, delay * 2) : delay ? delay * 2 : 300;
        delay = Math.min(delay, requestId || retrying.value ? 5000 : 2000);
        const wait = delay + Math.floor(Math.random() * 150);
        // 只前移第二次读取；若仍未决，下一次补回差值，长队列不增加轮询次数。
        const next = probe ? 60 + Math.floor(Math.random() * 31) : wait + deferred;
        deferred = probe ? wait - next : 0;
        timer = setTimeout(check, next);
      }
      check();
    }

    async function handleOk() {
      if (disposed || submitting.value || lineModalVisible.value || !imageCodeSrc.value) return;
      if (Tool.isEmpty(imageCode.value)) {
        notification.error({description: '验证码不能为空'});
        return;
      }
      // 保留原座位顺序；没有指定座位时为每位乘客提交 null。
      const selected = Object.keys(chooseSeatObj.value).filter(key => chooseSeatObj.value[key]);
      if (selected.length && selected.length !== tickets.value.length) {
        const relation = selected.length > tickets.value.length ? '大于' : '小于';
        notification.error({description: '所选座位数' + relation + '购票数'});
        return;
      }
      submitting.value = true;
      try {
        const {data} = await axios.post(prefix + (queuedAdmissionEnabled ? 'requests' : 'do'), {
          dailyTrainTicketId: dailyTrainTicket.id,
          // 跨夜上车也要用原始发日提交。
          date: dailyTrainTicket.date,
          trainCode: dailyTrainTicket.trainCode,
          start: dailyTrainTicket.start,
          end: dailyTrainTicket.end,
          tickets: tickets.value.map((ticket, i) => ({...ticket, seat: selected[i] || null})),
          imageCodeToken: imageCodeToken.value,
          imageCode: imageCode.value,
          // 两个入口都只接受 0，一次确认仅能提交一个订单。
          lineNumber: 0
        }, {timeout: 15000, signal: session.signal});
        if (disposed) return;
        if (!data.success) return notification.error({description: data.message});
        const id = queuedAdmissionEnabled ? data.content?.requestId : data.content;
        if (!id) throw new Error();
        visible.value = false;
        imageCodeModalVisible.value = false;
        lineModalVisible.value = true;
        confirmOrderLineCount.value = -1;
        confirmOrderId.value = queuedAdmissionEnabled ? undefined : id;
        retrying.value = false;
        observe(queuedAdmissionEnabled ? id : undefined, true);
      } catch (error) {
        if (error.response?.status === 401) return closeSession();
        if (!disposed) {
          notification.error({description: error.response?.data?.message || '提交未确认，请使用原请求重试'});
        }
      } finally {
        submitting.value = false;
      }
    }

    async function onCancelOrder() {
      const id = confirmOrderId.value;
      if (disposed || !id || cancelling.value || recheck.value) return;
      stopReading();
      cancelling.value = true;
      try {
        const {data} = await axios.get(prefix + 'cancel/' + id, {timeout: 10000, signal: session.signal});
        if (disposed) return;
        if (data.success && data.content === 1) return finish('success', '取消成功！');
        notification.error({description: data.message || '未能取消，正在核对订单状态'});
      } catch (error) {
        if (error.response?.status === 401) return closeSession();
        if (disposed) return;
        notification.warning({description: '取消未确认，正在核对订单状态'});
      } finally {
        cancelling.value = false;
      }
      // 取消和出票可能竞争。失败或丢包时只复查原单，不重复调用取消接口。
      observe();
    }

    function closeSession() {
      if (disposed) return;
      disposed = true;
      session.abort();
      stopReading();
      confirmOrderId.value = undefined;
      lineModalVisible.value = visible.value = imageCodeModalVisible.value = firstImageCodeModalVisible.value = false;
      passengers.value = [];
      passengerOptions.value = [];
      passengerChecks.value = [];
      tickets.value = [];
      imageRequest?.abort();
      if (imageCodeSrc.value) URL.revokeObjectURL(imageCodeSrc.value);
      imageCodeSrc.value = undefined;
    }
    // 登录状态会早于路由更新。切换会员时必须先作废原请求，避免重查携带新身份。
    watch([() => store.state.member.token, () => store.state.member.id], closeSession, {flush: 'sync'});
    onBeforeUnmount(closeSession);

    /* ------------------- 第二层验证码 --------------------- */
    const imageCodeModalVisible = ref();
    const imageCodeToken = ref();
    const imageCodeSrc = ref();
    const imageCode = ref();
    const imageLoading = ref(false);
    let imageRequest;
    // 两种入口均经会员拦截器取图；仅当前挑战能展示图片或报告错误。
    const loadImageCode = async () => {
      if (disposed || submitting.value) return;
      imageRequest?.abort();
      imageRequest = new AbortController();
      const {signal} = imageRequest;
      imageLoading.value = true;
      const challenge = Tool.uuid(8);
      imageCodeToken.value = challenge;
      if (imageCodeSrc.value) URL.revokeObjectURL(imageCodeSrc.value);
      imageCodeSrc.value = undefined;
      imageCode.value = '';
      try {
        const data = await captchaBlob(challenge, signal);
        if (!signal.aborted) imageCodeSrc.value = URL.createObjectURL(data);
      } catch (error) {
        if (!signal.aborted && error.response?.status !== 401) notification.error({description: '验证码加载失败'});
      } finally {
        if (!signal.aborted) imageLoading.value = false;
      }
    };

    const showImageCodeModal = () => {
      loadImageCode();
      imageCodeModalVisible.value = true;
    };

    /* ------------------- 第一层验证码 --------------------- */
    const firstImageCodeSourceA = ref();
    const firstImageCodeSourceB = ref();
    const firstImageCodeTarget = ref();
    const firstImageCodeModalVisible = ref();

    /**
     * 加载第一层验证码
     */
    const loadFirstImageCode = () => {
      // 获取1~10的数：Math.floor(Math.random()*10 + 1)
      firstImageCodeSourceA.value = Math.floor(Math.random()*10 + 1) + 10;
      firstImageCodeSourceB.value = Math.floor(Math.random()*10 + 1) + 20;
    };

    /**
     * 显示第一层验证码弹出框
     */
    const showFirstImageCodeModal = () => {
      loadFirstImageCode();
      firstImageCodeModalVisible.value = true;
    };

    /**
     * 校验第一层验证码
     */
    const validFirstImageCode = () => {
      if (parseInt(firstImageCodeTarget.value) === parseInt(firstImageCodeSourceA.value + firstImageCodeSourceB.value)) {
        // 第一层验证通过
        firstImageCodeModalVisible.value = false;
        showImageCodeModal();
      } else {
        notification.error({description: '验证码错误'});
      }
    };

    onMounted(() => {
      handleQueryPassenger();
    });

    return {
      passengers,
      dailyTrainTicket,
      boardingDate,
      arrivalDate,
      seatTypes,
      passengerOptions,
      passengerChecks,
      tickets,
      PASSENGER_TYPE_ARRAY,
      visible,
      finishCheckPassenger,
      chooseSeatType,
      chooseSeatObj,
      SEAT_COL_ARRAY,
      handleOk,
      imageCodeToken,
      imageCodeSrc,
      imageLoading,
      imageCode,
      showImageCodeModal,
      imageCodeModalVisible,
      loadImageCode,
      firstImageCodeSourceA,
      firstImageCodeSourceB,
      firstImageCodeTarget,
      firstImageCodeModalVisible,
      showFirstImageCodeModal,
      validFirstImageCode,
      lineModalVisible,
      confirmOrderId,
      confirmOrderLineCount,
      queuedAdmissionEnabled,
      onCancelOrder,
      submitting, cancelling, retrying, checking, recheck, checkAgain
    };
  },
});
</script>

<style>
.order-train .order-train-main {
  font-size: 18px;
  font-weight: bold;
}
.order-train .order-train-ticket {
  margin-top: 15px;
}
.order-train .order-train-ticket .order-train-ticket-main {
  color: red;
  font-size: 18px;
}

.order-tickets {
  margin: 10px 0;
}
.order-tickets .ant-col {
  padding: 5px 10px;
}
.order-tickets .order-tickets-header {
  background-color: cornflowerblue;
  border: solid 1px cornflowerblue;
  color: white;
  font-size: 16px;
  padding: 5px 0;
}
.order-tickets .order-tickets-row {
  border: solid 1px cornflowerblue;
  border-top: none;
  vertical-align: middle;
  line-height: 30px;
}

.order-tickets .choose-seat-item {
  margin: 5px 5px;
}
</style>
