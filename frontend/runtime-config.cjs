// Node-only development projection. The file contains addresses/ports, never Nacos credentials.
const fs = require('node:fs');
const path = require('node:path');
module.exports = function (application) {
  const serving = process.argv.includes('serve');
  const file = path.resolve(__dirname, '../config/local/public.json');
  const settings = fs.existsSync(file) ? JSON.parse(fs.readFileSync(file, 'utf8')) : null;
  if (serving && !settings) throw new Error('Run tools/devctl config before starting the frontend');
  const proxy = {};
  // 同行计划与票务只读授权都通过会员网关，浏览器不接触各服务的内部地址。
  if (settings) for (const prefix of ['/app-config.json', '/member', '/business', '/batch', '/kb-api', '/agent-api', '/ticketing-auth']) {
    proxy[prefix] = { target: settings.gatewayUrl, changeOrigin: true };
  }
  // 仅开发中的用户端分流到同机会员鉴权网关。只读取明确的布尔开关，
  // 不允许本机配置指定转发目标，更不把服务端配置或异常原文带到浏览器。
  if (serving && application === 'web' && process.env.NODE_ENV === 'development') {
    const live = path.resolve(__dirname, '../config/local/gprsi-live.json');
    if (fs.existsSync(live)) {
      try {
        if (JSON.parse(fs.readFileSync(live, 'utf8'))?.enabled === true) {
          proxy['/agent-api'].target = 'http://127.0.0.1:18029';
        }
      } catch {
        throw new Error('本机同行开关读取失败，请检查配置文件格式和权限');
      }
    }
  }
  // 两个应用共享依赖，但各自隔离构建缓存；配置变动时由 webpack 重新编译。
  const build = { cache: {
    type: 'filesystem',
    name: `${application}-${process.env.NODE_ENV}`,
    buildDependencies: { config: [__filename, path.resolve(__dirname, application, 'vue.config.js')] },
  }};
  // 项目代码仍走 Babel；只转译实际使用的 UI 依赖，避免遍历所有第三方包。
  return { transpileDependencies: ['ant-design-vue', '@ant-design/icons-vue'], configureWebpack: build, devServer: { host: '127.0.0.1',
    port: settings?.[application + 'Port'], proxy } };
};
