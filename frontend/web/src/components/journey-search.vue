<template>
  <section class="journey-search" aria-label="中转查询">
    <a-form :model="params" layout="vertical" class="journey-form" @finish="search">
      <div class="journey-fields">
        <a-form-item label="出发日期" name="date">
          <a-date-picker v-model:value="params.date" value-format="YYYY-MM-DD" :allow-clear="false"
                         :disabled-date="disabledDate" style="width: 100%" />
        </a-form-item>
        <a-form-item label="出发站" name="start">
          <station-select-view v-model="params.start" width="100%" />
        </a-form-item>
        <a-tooltip title="交换出发站和到达站">
          <a-button class="swap-stations" aria-label="交换出发站和到达站" @click="swapStations">
            <swap-outlined />
          </a-button>
        </a-tooltip>
        <a-form-item label="到达站" name="end">
          <station-select-view v-model="params.end" width="100%" />
        </a-form-item>
        <a-form-item label="乘车人数" name="passengers">
          <a-input-number v-model:value="params.passengers" :min="1" :max="5" :precision="0" style="width: 100%" />
        </a-form-item>
        <a-button class="search-button" type="primary" html-type="submit" :loading="loading">
          <template #icon><search-outlined /></template>查询
        </a-button>
      </div>
      <div class="journey-filters">
        <div class="filter-group">
          <span class="filter-label">车种</span>
          <a-radio-group v-model:value="params.trainCategory" button-style="solid" @change="filterChanged">
            <a-radio-button value="ALL">全部</a-radio-button>
            <a-radio-button value="HIGH_SPEED">高铁 / 动车</a-radio-button>
            <a-radio-button value="CONVENTIONAL">普速</a-radio-button>
          </a-radio-group>
        </div>
        <div class="filter-group">
          <span class="filter-label">席位</span>
          <a-radio-group v-model:value="params.seatPolicy" button-style="solid" @change="filterChanged">
            <a-radio-button value="SEATED_ONLY">有座 / 卧铺</a-radio-button>
            <a-radio-button value="ALLOW_STANDING">允许无座</a-radio-button>
            <a-radio-button value="STANDING_ONLY">仅无座</a-radio-button>
          </a-radio-group>
        </div>
      </div>
    </a-form>

    <a-alert v-if="error" type="error" :message="error" show-icon class="journey-error" />
    <div v-if="searched" class="results-heading" aria-live="polite">
      <span><strong>{{ queried.start }}</strong><arrow-right-outlined /><strong>{{ queried.end }}</strong></span>
      <span class="muted">{{ items.length }} 个方案{{ hasMore ? '以上' : '' }} · 总耗时从短到长</span>
    </div>
    <a-spin :spinning="loading">
      <div class="journey-results" :aria-busy="loading">
        <a-empty v-if="!items.length && !error" :description="searched ? '没有符合条件的方案' : '暂无查询结果'" />
        <article v-for="journey in items" :key="journey.id" class="journey-result">
          <div class="journey-summary">
            <div class="journey-endpoint">
              <strong class="clock">{{ clockText(journey.departureDateTime) }}</strong>
              <span>{{ dateText(journey.departureDateTime) }}</span>
              <strong>{{ journey.legs[0].start }}</strong>
            </div>
            <div class="journey-route">
              <span>{{ minutesText(journey.durationMinutes) }}</span>
              <div class="route-line"><arrow-right-outlined /></div>
              <span v-if="journey.transferCount === 0" class="direct-label">直达</span>
              <span v-else>{{ journey.transferCount }} 次中转 · {{ transferStations(journey) }}</span>
            </div>
            <div class="journey-endpoint">
              <strong class="clock">{{ clockText(journey.arrivalDateTime) }}</strong>
              <span>{{ dateText(journey.arrivalDateTime) }}</span>
              <strong>{{ journey.legs[journey.legs.length - 1].end }}</strong>
            </div>
            <div class="journey-price">
              <strong>¥{{ moneyText(journey.price) }}</strong><span class="muted">/ 人</span>
              <a-button type="link" :aria-expanded="expanded.has(journey.id)" @click="toggle(journey.id)">
                行程详情 <up-outlined v-if="expanded.has(journey.id)" /><down-outlined v-else />
              </a-button>
            </div>
          </div>
          <div v-if="expanded.has(journey.id)" class="journey-legs">
            <template v-for="(leg, index) in journey.legs" :key="leg.ticketId">
              <div v-if="index > 0" class="transfer-wait">
                <swap-outlined /> {{ leg.start }}换乘 · 等待 {{ minutesText(leg.waitMinutes) }}
              </div>
              <div class="journey-leg">
                <div class="leg-train">
                  <strong>{{ leg.trainCode }}</strong>
                  <a-tag :color="['G', 'D', 'C'].includes(leg.trainType) ? 'blue' : 'green'">
                    {{ ['G', 'D', 'C'].includes(leg.trainType) ? '高铁 / 动车' : '普速' }}
                  </a-tag>
                </div>
                <div class="leg-route">
                  <div><strong>{{ leg.start }}</strong><span>{{ leg.departureDate }} {{ leg.startTime.slice(0, 5) }}</span></div>
                  <arrow-right-outlined />
                  <div><strong>{{ leg.end }}</strong><span>{{ leg.arrivalDate }} {{ leg.endTime.slice(0, 5) }}</span></div>
                </div>
                <div class="leg-offers">
                  <span v-for="offer in leg.offers" :key="offer.code" :class="{ standing: offer.code === 'WZ' }">
                    {{ offer.name }} {{ offer.remaining }} 张 · ¥{{ moneyText(offer.price) }}
                  </span>
                </div>
                <a-tooltip :title="canBook(leg) ? '单独预订这一程' : '当前仅提供无座余量查询'">
                  <a-button :disabled="!canBook(leg)" @click="bookLeg(leg)">预订本程</a-button>
                </a-tooltip>
              </div>
            </template>
          </div>
        </article>
        <div v-if="hasMore" class="load-more">
          <a-button :loading="loading" @click="showMore">更多方案</a-button>
        </div>
      </div>
    </a-spin>
  </section>
</template>

<script>
// 随当前路由加载重型控件，首屏不再统一注册。
import ADatePicker from 'ant-design-vue/es/date-picker';
import 'ant-design-vue/es/date-picker/style/css';
import {defineComponent, onBeforeUnmount, ref} from 'vue';
import axios from 'axios';
import dayjs from 'dayjs';
import router from '@/router';
import StationSelectView from '@/components/station-select.vue';
import {bookingRecord, clockText, dateText, minutesText, moneyText} from '@/utils/journey.mjs';

const STORAGE_KEY = 'CSA_JOURNEY_PARAMS';

export default defineComponent({
  name: 'journey-search-view',
  components: {ADatePicker, StationSelectView},
  setup() {
    let saved = {};
    try { saved = JSON.parse(sessionStorage.getItem(STORAGE_KEY) || '{}'); } catch { /* 忽略旧缓存损坏。 */ }
    const params = ref({
      date: dayjs().add(1, 'day').format('YYYY-MM-DD'), start: undefined, end: undefined,
      trainCategory: 'ALL', seatPolicy: 'SEATED_ONLY', passengers: 1, ...saved
    });
    const items = ref([]);
    const queried = ref({});
    const loading = ref(false);
    const searched = ref(false);
    const hasMore = ref(false);
    const error = ref('');
    const expanded = ref(new Set());
    let limit = 20;
    let requestNumber = 0;
    let controller;

    const search = async () => {
      const currentRequest = ++requestNumber;
      controller?.abort();
      error.value = '';
      if (!params.value.date || !params.value.start || !params.value.end) {
        error.value = '请选择出发日期、出发站和到达站';
        loading.value = false;
        return;
      }
      if (params.value.start === params.value.end) {
        error.value = '出发站和到达站不能相同';
        loading.value = false;
        return;
      }
      if (!Number.isInteger(params.value.passengers) || params.value.passengers < 1 || params.value.passengers > 5) {
        error.value = '乘车人数须为1至5人';
        loading.value = false;
        return;
      }
      const query = {...params.value, limit};
      queried.value = {...params.value};
      sessionStorage.setItem(STORAGE_KEY, JSON.stringify(params.value));
      loading.value = true;
      searched.value = true;
      controller = new AbortController();
      try {
        const {data} = await axios.get('/business/journey/query', {
          params: query, signal: controller.signal, timeout: 10000
        });
        // 筛选变化会取消旧请求；即使响应已到达，也不能覆盖更新后的查询结果。
        if (currentRequest !== requestNumber) return;
        if (!data.success) throw new Error(data.message || '查询失败');
        items.value = data.content.items;
        hasMore.value = data.content.hasMore && limit < 50;
        expanded.value = new Set(items.value.length ? [items.value[0].id] : []);
      } catch (failure) {
        if (currentRequest !== requestNumber || axios.isCancel(failure)) return;
        items.value = [];
        hasMore.value = false;
        error.value = failure.code === 'ECONNABORTED' ? '查询超时，请重试'
          : failure.response?.status >= 500 ? '中转查询暂不可用，请稍后重试'
            : failure.response?.data?.message || failure.message || '查询失败，请稍后重试';
      } finally {
        if (currentRequest === requestNumber) loading.value = false;
      }
    };
    const filterChanged = () => {
      limit = 20;
      if (searched.value) search();
    };
    const swapStations = () => {
      [params.value.start, params.value.end] = [params.value.end, params.value.start];
      filterChanged();
    };
    const toggle = id => {
      const next = new Set(expanded.value);
      if (next.has(id)) next.delete(id); else next.add(id);
      expanded.value = next;
    };
    const showMore = () => { limit = Math.min(50, limit + 15); search(); };
    const canBook = leg => leg.offers.some(offer => offer.code !== 'WZ' && offer.remaining >= params.value.passengers);
    const bookLeg = leg => {
      SessionStorage.set(SESSION_ORDER, bookingRecord(leg));
      router.push('/order');
    };
    const disabledDate = current => current && (current.isBefore(dayjs(), 'day') || current.isAfter(dayjs().add(14, 'day'), 'day'));
    const transferStations = journey => journey.legs.slice(1).map(leg => leg.start).join('、');
    onBeforeUnmount(() => { requestNumber++; controller?.abort(); });
    return {
      params, queried, items, loading, searched, hasMore, error, expanded, search, filterChanged,
      swapStations, toggle, showMore, canBook, bookLeg, disabledDate, transferStations,
      clockText, dateText, minutesText, moneyText
    };
  }
});
</script>

<style scoped>
.journey-fields { display: grid; grid-template-columns: minmax(150px, 1fr) minmax(150px, 1fr) 32px minmax(150px, 1fr) 100px 96px; gap: 12px; align-items: end; }
.journey-fields :deep(.ant-form-item) { margin-bottom: 16px; min-width: 0; }
.swap-stations, .search-button { margin-bottom: 16px; }
.swap-stations { width: 32px; padding: 0; }
.journey-filters { display: flex; gap: 16px 28px; flex-wrap: wrap; padding: 0 0 20px; border-bottom: 1px solid #e8e8e8; }
.filter-group { display: flex; align-items: center; gap: 10px; min-width: 0; }
.filter-label { flex-shrink: 0; color: #666; }
.results-heading { display: flex; justify-content: space-between; gap: 12px; padding: 20px 0 12px; flex-wrap: wrap; }
.results-heading > span:first-child { display: flex; gap: 12px; align-items: center; }
.muted { color: #777; font-size: 13px; }
.journey-results { min-height: 180px; }
.journey-results :deep(.ant-empty) { padding: 42px 0; margin: 0; }
.journey-result { border: 1px solid #dedede; border-radius: 4px; margin-bottom: 14px; overflow: hidden; }
.journey-summary { display: grid; grid-template-columns: minmax(95px, 1fr) minmax(130px, 1.4fr) minmax(95px, 1fr) 135px; gap: 16px; align-items: center; padding: 20px; }
.journey-endpoint { display: flex; flex-direction: column; gap: 3px; min-width: 0; overflow-wrap: anywhere; }
.journey-endpoint > span { font-size: 12px; color: #777; }
.clock { font-size: 25px; font-variant-numeric: tabular-nums; line-height: 1.2; }
.journey-route { text-align: center; font-size: 13px; color: #666; overflow-wrap: anywhere; }
.route-line { border-top: 1px solid #b8c4c0; margin: 9px 0; height: 1px; position: relative; }
.route-line :deep(.anticon) { position: absolute; right: -2px; top: -7px; color: #788b81; }
.direct-label { color: #24864b; }
.journey-price { display: flex; flex-wrap: wrap; justify-content: flex-end; align-items: baseline; gap: 4px; }
.journey-price > strong { font-size: 22px; color: #c4472b; overflow-wrap: anywhere; }
.journey-price :deep(.ant-btn) { padding-right: 0; }
.journey-legs { border-top: 1px solid #ededed; padding: 8px 20px; background: #fafbfc; }
.journey-leg { display: grid; grid-template-columns: 115px minmax(250px, 1.5fr) minmax(160px, 1fr) 96px; align-items: center; gap: 16px; padding: 12px 0; }
.leg-train { display: flex; flex-direction: column; gap: 5px; align-items: flex-start; }
.leg-train > strong { font-size: 16px; overflow-wrap: anywhere; }
.leg-route { display: grid; grid-template-columns: 1fr 16px 1fr; gap: 10px; align-items: center; }
.leg-route > div { display: flex; flex-direction: column; gap: 3px; min-width: 0; overflow-wrap: anywhere; }
.leg-route span { font-size: 12px; color: #666; }
.leg-offers { display: flex; flex-direction: column; font-size: 12px; gap: 4px; color: #277849; }
.leg-offers .standing { color: #946318; }
.transfer-wait { color: #666; padding: 10px 0; border-top: 1px dashed #d8dddd; font-size: 13px; }
.transfer-wait :deep(.anticon) { margin-right: 8px; }
.load-more { text-align: center; padding: 10px 0; }
.journey-error { margin-top: 16px; }
@media (max-width: 1150px) {
  .journey-fields { grid-template-columns: minmax(130px, 1fr) minmax(130px, 1fr) 32px minmax(130px, 1fr); }
  .journey-fields :deep(.ant-form-item:nth-of-type(4)) { grid-column: 1 / 2; }
  .search-button { grid-column: 4 / 5; }
  .journey-leg { grid-template-columns: 100px minmax(220px, 1fr); }
  .leg-offers { grid-column: 2; }
  .journey-leg > :deep(.ant-btn) { grid-column: 2; justify-self: start; }
}
@media (max-width: 600px) {
  .journey-fields { grid-template-columns: minmax(0, 1fr) 32px minmax(0, 1fr); gap: 8px; }
  .journey-fields :deep(.ant-form-item:first-child) { grid-column: 1 / -1; }
  .journey-fields :deep(.ant-form-item:nth-of-type(4)) { grid-column: 1; }
  .search-button { grid-column: 3; }
  .journey-filters { gap: 12px; }
  .filter-group { align-items: flex-start; width: 100%; }
  .filter-group :deep(.ant-radio-group) { display: flex; flex: 1; }
  .filter-group :deep(.ant-radio-button-wrapper) { padding: 0 7px; text-align: center; font-size: 12px; flex: 1; white-space: nowrap; }
  .journey-summary { grid-template-columns: minmax(0, 1fr) minmax(80px, 1.2fr) minmax(0, 1fr); gap: 10px; padding: 14px; }
  .clock { font-size: 22px; }
  .journey-endpoint > span { font-size: 11px; }
  .journey-price { grid-column: 1 / -1; justify-content: flex-start; }
  .journey-price :deep(.ant-btn) { margin-left: auto; }
  .journey-legs { padding: 6px 14px; }
  .journey-leg { grid-template-columns: minmax(0, 1fr); gap: 10px; }
  .leg-train { flex-direction: row; align-items: center; }
  .leg-offers, .journey-leg > :deep(.ant-btn) { grid-column: 1; }
}
</style>
