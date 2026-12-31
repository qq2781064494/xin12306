import {onBeforeUnmount, onMounted, reactive, ref, shallowRef} from 'vue';
import {notification} from 'ant-design-vue';
import axios from 'axios';

// 每个列表只维护自己的在途请求。服务端顺序原样展示；编辑使用副本，列表只整页替换。
export function useRecords(resource) {
  const endpoint = '/business/admin/' + resource;
  const filters = reactive({});
  const pagination = reactive({total: 0, current: 1, pageSize: 10});
  const rows = shallowRef([]);
  const loading = ref(false);
  const writing = ref(false);
  let pending, disposed = false;

  async function query({current = 1, pageSize = pagination.pageSize} = {}, force = false) {
    const params = {page: current, size: pageSize, ...filters};
    const key = JSON.stringify(params);
    if (disposed || (!force && key === pending?.key)) return;
    pending?.controller.abort();
    const controller = new AbortController();
    pending = {key, controller};
    loading.value = true;
    try {
      const {data} = await axios.get(endpoint + '/query-list', {params, signal: controller.signal, timeout: 15000});
      if (controller.signal.aborted) return;
      if (!data.success) return notification.error({description: data.message});
      rows.value = data.content.list;
      Object.assign(pagination, {current, pageSize, total: data.content.total});
    } catch (error) {
      if (!controller.signal.aborted) {
        notification.error({description: error.response?.data?.message || '列表加载失败，请重试'});
      }
    } finally {
      // 已取消请求即使晚回，也不能关闭新查询的加载状态。
      if (!controller.signal.aborted) {
        pending = undefined;
        loading.value = false;
      }
    }
  }

  async function write(send, success, refresh = true) {
    if (disposed || writing.value) return;
    writing.value = true;
    try {
      const {data} = await send();
      if (disposed) return;
      if (!data.success) {
        notification.error({description: data.message});
        return false;
      }
      notification.success({description: success});
      // 成功写入必须重新取当前页，不能复用已有的旧快照或重发写操作。
      if (refresh) query(pagination, true);
      return true;
    } catch (error) {
      if (!disposed) notification.error({description: error.response?.data?.message || '操作结果未确认，请刷新核对'});
    } finally {
      writing.value = false;
    }
  }

  onMounted(() => query());
  onBeforeUnmount(() => {
    disposed = true;
    pending?.controller.abort();
  });
  return {endpoint, filters, pagination, rows, loading, writing, query, write};
}
