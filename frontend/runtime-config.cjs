// Node-only development projection. The file contains addresses/ports, never Nacos credentials.
const fs = require('node:fs');
const path = require('node:path');
module.exports = function (application) {
  const serving = process.argv.includes('serve');
  const file = path.resolve(__dirname, '../config/local/public.json');
  const settings = fs.existsSync(file) ? JSON.parse(fs.readFileSync(file, 'utf8')) : null;
  if (serving && !settings) throw new Error('Run tools/devctl config before starting the frontend');
  const proxy = {};
  if (settings) for (const prefix of ['/app-config.json', '/member', '/business', '/batch', '/kb-api']) {
    proxy[prefix] = { target: settings.gatewayUrl, changeOrigin: true };
  }
  return { transpileDependencies: true, devServer: { host: '127.0.0.1',
    port: settings?.[application + 'Port'], proxy } };
};
