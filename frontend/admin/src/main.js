import '../../browser-tools';
import { createApp } from 'vue'
import App from './App.vue'
import router from './router'
import store from './store'
import { AutoComplete, Collapse, Drawer, Progress } from 'ant-design-vue';
import 'ant-design-vue/es/auto-complete/style/css';
import 'ant-design-vue/es/collapse/style/css';
import 'ant-design-vue/es/drawer/style/css';
import 'ant-design-vue/es/progress/style/css';
import * as icons from './icons';
import './assets/js/enums';
import controls from '../../rail-controls';
import { startApp } from '../../start-app';

// 保持原会话键名，兼容升级前已打开的标签页。
window.SESSION_ALL_TRAIN = 'SESSION_ALL_TRAIN';

startApp(createApp(App), store, router, icons, [...controls, AutoComplete, Collapse, Drawer, Progress]);
