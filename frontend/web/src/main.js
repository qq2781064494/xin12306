import { createApp } from 'vue'
import App from './App.vue'
import router from './router'
import store from './store'
import Antd, {notification} from 'ant-design-vue';
import 'ant-design-vue/dist/antd.css';
import * as Icons from '@ant-design/icons-vue';
import axios from 'axios';
import './assets/js/enums';
import { loadPublicConfig } from '../../runtime-config';

const app = createApp(App);
app.use(Antd).use(store).use(router);

// 全局使用图标
const icons = Icons;
for (const i in icons) {
  app.component(i, icons[i]);
}

/**
 * axios拦截器
 */
axios.interceptors.request.use(function (config) {
  const _token = store.state.member.token;
  if (_token) {
    config.headers.token = _token;
  }
  return config;
}, error => {
  return Promise.reject(error);
});
axios.interceptors.response.use(function (response) {
  return response;
}, error => {
  const response = error.response;
  const status = response?.status;
  if (status === 401) {
    // 判断状态码是401 跳转到登录页
    console.log("未登录或登录超时，跳到登录页");
    store.commit("setMember", {});
    notification.error({ description: "未登录或登录超时" });
    router.push('/login');
  }
  return Promise.reject(error);
});
// Both applications consume the same allowlisted, non-secret runtime projection.
loadPublicConfig().then(config => {
  axios.defaults.baseURL = config.apiBase;
  app.mount('#app');
}).catch(() => {
  document.getElementById('app').textContent = '服务配置加载失败，请检查网关';
});

