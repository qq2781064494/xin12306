import '../../browser-tools';
import app from './app'
import router from './router'
import store from './store'
import { notification } from 'ant-design-vue';
import * as icons from './icons';
import './assets/js/enums';
import { startApp } from '../../start-app';
import axios from 'axios';

// 保持原会话键名，兼容升级前已打开的标签页。
window.SESSION_ORDER = 'SESSION_ORDER';
window.SESSION_TICKET_PARAMS = 'SESSION_TICKET_PARAMS';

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
  // 旧会员的慢响应不得清除之后重新登录的会话。
  const headers = error.config?.headers;
  const sentToken = headers?.get?.('token') ?? headers?.token;
  if (status === 401 && sentToken === store.state.member.token) {
    console.log("未登录或登录超时，跳到登录页");
    store.commit("setMember", {});
    notification.error({ description: "未登录或登录超时" });
    router.push('/login');
  }
  return Promise.reject(error);
});

startApp(app, store, router, icons);
