import { createApp } from 'vue';
import App from './App.vue';

// 入口和异步会员布局共享同一实例；这里不导入路由，避免循环依赖。
export default createApp(App);
