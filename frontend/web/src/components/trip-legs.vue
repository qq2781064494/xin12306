<template>
  <div class="itinerary">
    <div v-for="(leg, index) in legs" :key="index">
      <strong>{{ leg.train }} · {{ leg.start }} <arrow-right-outlined /> {{ leg.end }}</strong>
      <span v-if="leg.seat"> {{ seats[leg.seat] }} </span>
      <span v-if="leg.price != null">¥{{ moneyText(leg.price / 100) }}</span>
      <div class="times">
        {{ railwayDateTime(leg.departure).slice(5) }} 至 {{ railwayDateTime(leg.arrival).slice(5) }}
      </div>
    </div>
  </div>
</template>

<script setup>
import {moneyText} from '@/utils/journey.mjs';
import {railwayDateTime} from '@/utils/trips.mjs';

// 共享行程可能只披露车次和时刻，不从私人候选补全未授权的价格、席别。
defineProps(['legs']);
const seats = Object.fromEntries(window.SEAT_TYPE_ARRAY.map(item => [item.code, item.desc]));
</script>

<style scoped>
.itinerary { display: grid; gap: 8px; }
.itinerary > div > span { margin-left: 6px; white-space: nowrap; }
.times { color: #596575; font-size: 13px; font-variant-numeric: tabular-nums; }
</style>
