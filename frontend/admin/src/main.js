import { createApp } from 'vue'
import App from './App.vue'
import router from './router'
import store from './store'
import Antd from 'ant-design-vue';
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
  return config;
}, error => {
  return Promise.reject(error);
});
axios.interceptors.response.use(function (response) {
  return response;
}, error => {
  return Promise.reject(error);
});
// Configure the client before any mounted view can issue its first request.
loadPublicConfig().then(config => {
  axios.defaults.baseURL = config.apiBase;
  app.mount('#app');
}).catch(() => {
  document.getElementById('app').textContent = '服务配置加载失败，请检查网关';
});

