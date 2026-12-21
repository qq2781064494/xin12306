<template>
  <a-layout id="components-layout-demo-top-side-2">
    <the-header-view></the-header-view>
    <a-layout>
      <the-sider-view></the-sider-view>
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
import TheHeaderView from "@/components/the-header";
import TheSiderView from "@/components/the-sider";

export default defineComponent({
  components: {
    TheSiderView,
    TheHeaderView,
  },
  setup() {
    return {
    };
  },
});
</script>
<style>
/* Let the dated ticket tables own horizontal scrolling on small viewports. */
@media (max-width: 767px) {
  #components-layout-demo-top-side-2 .ant-layout-sider { display: none; }
  #components-layout-demo-top-side-2 .railway-content { padding: 12px !important; }
}
</style>
