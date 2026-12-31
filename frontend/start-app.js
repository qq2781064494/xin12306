import axios from 'axios';
import { Button, Col, Form, Input, Modal, Row, message, notification } from 'ant-design-vue';
import 'ant-design-vue/es/button/style/css';
import 'ant-design-vue/es/col/style/css';
import 'ant-design-vue/es/form/style/css';
import 'ant-design-vue/es/input/style/css';
import 'ant-design-vue/es/message/style/css';
import 'ant-design-vue/es/modal/style/css';
import 'ant-design-vue/es/notification/style/css';
import 'ant-design-vue/es/row/style/css';
import {loadPublicConfig} from './runtime-config';

// 登录表单和全局弹窗必须在首次导航前就绪。
const shared = [Button, Col, Form, Input, Modal, Row];

export function startApp(app, store, router, icons, extra = []) {
  for (const group of [...shared, ...extra]) app.use(group);
  for (const [name, icon] of Object.entries(icons)) app.component(name, icon);
  // 保留整库安装时的消息与对话框入口。
  const globals = app.config.globalProperties;
  globals.$notification = notification;
  globals.$message = message;
  for (const key of ['info', 'success', 'error', 'warning', 'confirm', 'destroyAll']) {
    globals['$' + key] = Modal[key];
  }
  app.use(store).use(router);
  // 公开配置加载成功后才挂载，避免组件以错误的 API 前缀发出首个请求。
  loadPublicConfig().then(config => {
    axios.defaults.baseURL = config.apiBase;
    app.mount('#app');
  }).catch(() => {
    document.getElementById('app').textContent = '服务配置加载失败，请检查网关';
  });
}
