import { createRouter, createWebHistory } from 'vue-router'
import store from "@/store";
import {notification} from "ant-design-vue";

const routes = [{
    path: '/login',
    component: () => import('../views/login.vue')
  }, {
    path: '/',
    component: () => import('../views/main.vue'),
    meta: {
      loginRequire: true
    },
    children: [{
      path: 'welcome',
      component: () => import('../views/main/welcome.vue'),
    }, {
      path: 'passenger',
      component: () => import('../views/main/passenger.vue'),
    }, {
      path: 'ticket',
      component: () => import('../views/main/ticket.vue'),
    }, {
      // 同行页沿用会员登录校验，邀请与私人委托只交给 Agent API。
      path: 'trips',
      component: () => import('../views/main/trips.vue')
    }, {
      path: 'order',
      component: () => import('../views/main/order.vue'),
    }, {
      path: 'my-ticket',
      component: () => import('../views/main/my-ticket.vue')
    }, {
      path: 'seat',
      component: () => import('../views/main/seat.vue')
    }, {
      path: 'admin',
      component: () => import('../views/main/admin.vue')
    }]
  }, {
    path: '',
    redirect: '/welcome'
  }];

const router = createRouter({
  history: createWebHistory(process.env.BASE_URL),
  routes
})

// 路由登录拦截
router.beforeEach((to, from, next) => {
  // 不把含 token 的会员对象写到控制台。
  if (to.matched.some(item => item.meta.loginRequire) && !store.state.member.token) {
    notification.error({ description: "未登录或登录超时" });
    // 从同行链接进入时，登录成功只回到固定的站内页面，不接受任意跳转地址。
    next(to.path === '/trips' ? {path: '/login', query: {from: 'trips'}} : '/login');
  } else {
    next();
  }
});

export default router
