<template>
  <a-layout id="components-layout-demo-top-side-2">
    <!-- 隔离演示不提供普通票务服务。新标签页保留各自的 sessionStorage 登录状态。 -->
    <a-layout-header v-if="demo" class="demo-header">
      <strong>12306 同行演示</strong>
      <nav aria-label="演示会员">
        <template v-for="id in ['1', '2', '3']" :key="id">
          <span v-if="demo === id" aria-current="page">会员 {{ id }}（我）</span>
          <a v-else :href="'/demo/' + id" target="_blank" rel="noopener noreferrer">
            会员 {{ id }} <export-outlined />
          </a>
        </template>
      </nav>
    </a-layout-header>
    <!-- 独立入口沿用站内会员认证，限制导航为其实际托管的同行页面。 -->
    <a-layout-header v-else-if="localPlanning" class="demo-header">
      <strong>12306 多人同行</strong>
      <nav aria-label="同行导航">
        <router-link to="/trips">同行计划</router-link>
        <router-link to="/login" @click="signOut">退出登录</router-link>
      </nav>
    </a-layout-header>
    <the-header-view v-else></the-header-view>
    <a-layout>
      <the-sider-view v-if="!demo && !localPlanning"></the-sider-view>
      <a-layout-content
          class="railway-content"
          :style="{ background: '#fff', padding: '24px', margin: 0, minHeight: '280px', minWidth: 0 }"
      >
        <router-view></router-view>
      </a-layout-content>
    </a-layout>
  </a-layout>
</template>
<script>
import { defineComponent } from 'vue';
import { useStore } from 'vuex';
import TheHeaderView from "@/components/the-header";
import TheSiderView from "@/components/the-sider";
import {publicConfig} from '../../../runtime-config';

// 会员页路由首次打开时一次性注册；表格、日期选择仍由具体页面加载。
import controls from '../../../rail-controls';
import app from '../app';
import { Spin, Switch, Timeline, Typography } from 'ant-design-vue';
import 'ant-design-vue/es/switch/style/css';
import 'ant-design-vue/es/timeline/style/css';
import 'ant-design-vue/es/typography/style/css';

for (const group of [...controls, Spin, Switch, Timeline, Typography]) app.use(group);

export default defineComponent({
  components: {
    TheSiderView,
    TheHeaderView,
  },
  setup() {
    const store = useStore();
    return {
      demo: store.state.member.demo,
      localPlanning: publicConfig.features.localPlanning,
      signOut: () => store.commit('setMember', {})
    };
  },
});
</script>
<style>
.demo-header.ant-layout-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  height: auto;
  padding: 10px 24px;
  line-height: 36px;
  color: #fff;
}
.demo-header strong { font-size: 18px; }
.demo-header nav { display: flex; flex-wrap: wrap; gap: 0 18px; }
.demo-header a { color: #93d5ff; }
/* Let the dated ticket tables own horizontal scrolling on small viewports. */
@media (max-width: 767px) {
  #components-layout-demo-top-side-2 .ant-layout-sider { display: none; }
  #components-layout-demo-top-side-2 .railway-content { padding: 12px !important; }
}
</style>
