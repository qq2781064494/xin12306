import {ref, watch} from 'vue';
import {pinyin} from 'pinyin-pro';

// 只在站名变化时计算派生字段；始发/终点站和经停站沿用同一无声调格式。
export function usePinyin(fields, initials = false) {
  const form = ref({});
  for (const field of fields) {
    watch(() => form.value[field], value => {
      const name = window.Tool.isNotEmpty(value) ? value : '';
      form.value[field + 'Pinyin'] = pinyin(name, {toneType: 'none'}).replaceAll(' ', '');
      if (initials) form.value.namePy = pinyin(name, {pattern: 'first', toneType: 'none'}).replaceAll(' ', '');
    }, {immediate: true});
  }
  return form;
}
