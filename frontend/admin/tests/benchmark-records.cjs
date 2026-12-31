// 管理端两个生产包的离线回放。所有静态资源和接口都由本脚本提供。
const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');
const path = require('node:path');

const routes = [
  'base/station',
  'base/train',
  'base/train-station',
  'base/train-carriage',
  'base/train-seat',
  'business/confirm-order',
  'business/sk-token',
  'business/daily-train-seat',
  'business/daily-train-station',
  'business/daily-train-carriage',
  'business/daily-train-ticket'
];
const row = {
  id: '9007199254740993',
  memberId: '9007199254740995',
  dailyTrainTicketId: '9007199254740997',
  name: '上海',
  namePinyin: 'shanghai',
  namePy: 'sh',
  code: 'G8',
  trainCode: 'G8',
  type: 'G',
  index: '2',
  date: '2036-01-02',
  start: '南京',
  end: '上海',
  startPinyin: 'nanjing',
  endPinyin: 'shanghai',
  startTime: '23:40:00',
  endTime: '01:20:00',
  inTime: '23:58:00',
  outTime: '00:02:00',
  stopTime: '00:04:00',
  arrivalDayOffset: 0,
  departureDayOffset: 1,
  km: 130,
  seatType: '2',
  col: 'B',
  row: '03',
  sell: '0001',
  seatCount: 30,
  rowCount: 6,
  colCount: 5,
  carriageIndex: 1,
  carriageSeatIndex: 12,
  ydz: -1,
  edz: 0,
  edzPrice: 90,
  rw: 1,
  rwPrice: 120,
  yw: 3,
  ywPrice: 20,
  status: 'S',
  count: 10,
  tickets: '[]'
};

async function open(browser, build, route, large = false) {
  const page = await browser.newPage();
  const errors = [],
    queries = [],
    writes = [];
  const api = '/business/admin/' + route.split('/')[1];
  page.setDefaultTimeout(5000);
  page.on('pageerror', (e) => errors.push(e.message));
  // 只记录列表请求数和最后一次响应；用两次动画帧等待 Vue 提交和浏览器绘制。
  await page.addInitScript(() => {
    const open = XMLHttpRequest.prototype.open;
    window.stats = {pending: 0, count: 0};
    XMLHttpRequest.prototype.open = function (method, url, ...args) {
      if (url.includes('/query-list')) {
        window.stats.pending++;
        window.stats.count++;
        this.addEventListener('loadend', () => window.stats.pending--, {once: true});
      }
      return open.call(this, method, url, ...args);
    };
  });
  await page.route('**/*', (r) => {
    const req = r.request(),
      url = new URL(req.url()),
      p = url.pathname;
    const reply = (content) => r.fulfill({json: {success: true, content}});
    if (p === '/' + route) return r.fulfill({path: path.join(build, 'index.html')});
    if (p === '/app-config.json') return r.fulfill({json: {apiBase: '/', knowledgeBase: '/kb-api'}});
    if (!p.startsWith('/business/admin/')) return r.fulfill({path: path.join(build, p)});
    if (p.endsWith('/query-all')) return reply([row]);
    if (p === api + '/query-list') {
      const params = Object.fromEntries(url.searchParams);
      queries.push(params);
      const list = large
        ? Array.from({length: Number(params.size)}, (_, i) => ({...row, id: 's' + i, carriageSeatIndex: i + 1}))
        : [row];
      return reply({list, total: 200});
    }
    writes.push([req.method(), p, req.postDataJSON()]);
    return reply(null);
  });
  await page.goto('https://isolated.test/' + route);
  await page.locator('.ant-table-row').first().waitFor();
  return {page, errors, queries, writes};
}

async function inspect(browser, build, route) {
  const {page, errors, queries, writes} = await open(browser, build, route);
  try {
    const read = (selector) => page.locator(selector).evaluateAll((nodes) => nodes.map((n) => n.innerText.trim()));
    const snapshot = {
      headers: await read('thead th'),
      cells: await read('.ant-table-row td'),
      buttons: await read('main p button'),
      filters: await read('main p .ant-select-selection-placeholder')
    };
    assert.deepEqual(queries, [{page: '1', size: '10'}]);
    if (route.includes('train-')) {
      await page.locator('main p .ant-select-selector').first().click();
      await page.locator('.ant-select-item-option').filter({hasText: /G8/}).first().click();
      await page.locator('main p button').first().click();
      await page.waitForFunction(() => window.stats.pending === 0 && window.stats.count === 2);
      assert.deepEqual(queries.at(-1), {page: '1', size: '10', trainCode: 'G8'});
    }
    await page.locator('.ant-pagination-item-2').click();
    await page.locator('.ant-pagination-item-2.ant-pagination-item-active').waitFor();
    const edit = page.locator('.ant-table-row a').filter({hasText: /编辑|修改令牌余量/});
    if (await edit.count()) {
      await edit.click();
      const dialog = page.locator('.ant-modal');
      await dialog.waitFor();
      snapshot.title = await dialog.locator('.ant-modal-title').innerText();
      snapshot.inputs = await dialog
        .locator('.ant-form-item')
        .evaluateAll((nodes) =>
          nodes.map((el) => [
            el.querySelector('label').innerText,
            el.querySelector('.ant-select-selection-item')?.innerText,
            Array.from(el.querySelectorAll('input'), (i) => [i.value, i.disabled, i.ariaValueMin, i.ariaValueMax])
          ])
        );
      if (route === 'base/station') await dialog.locator('input').first().fill('武汉');
      if (route === 'business/sk-token') await dialog.locator('input').last().fill('7');
      await dialog.locator('.ant-btn-primary').click();
      await dialog.waitFor({state: 'hidden'});
      assert.equal(writes[0][2].id, row.id);
      if (route === 'base/station') assert.equal(writes[0][2].namePy, 'wh');
      if (route === 'business/sk-token') assert.equal(writes[0][2].count, '7');
      assert.equal(queries.at(-1).page, '2');
    }
    // Ant Design 对两字按钮自动加空格；按实际角色查找，避免跳过新增场景。
    const add = page.getByRole('button', {name: /新\s*增/});
    const editable = route.endsWith('station') || route.endsWith('carriage') || route === 'base/train';
    assert.equal(await add.count(), Number(editable));
    if (editable) {
      await add.click();
      const dialog = page.locator('.ant-modal');
      await dialog.waitFor();
      snapshot.defaults = await dialog.locator('input').evaluateAll((nodes) => nodes.map((i) => i.value));
      await dialog.locator('.ant-modal-close').click();
      await dialog.waitFor({state: 'hidden'});
      for (const label of route === 'base/train' ? ['生成座位', '删除'] : ['删除']) {
        await page.getByText(label, {exact: true}).click();
        const confirm = page.locator('.ant-popover:visible .ant-btn-primary');
        await confirm.click();
        await confirm.waitFor({state: 'hidden'});
      }
    }
    assert.deepEqual(errors, []);
    return {...snapshot, queries, writes};
  } finally {
    await page.close();
  }
}

async function benchmark(browser, build) {
  const {page, errors} = await open(browser, build, 'business/daily-train-seat', true);
  try {
    await page.locator('.ant-pagination-options-size-changer').click();
    await page.locator('.ant-select-item-option').filter({hasText: /^100/}).click();
    await page.locator('.ant-table-row').nth(99).waitFor();
    const run = (clicks) =>
      page.getByRole('button', {name: /查\s*找/}).evaluate(
        (button, clicks) =>
          new Promise((resolve) => {
            const start = performance.now(),
              before = window.stats.count;
            for (let i = 0; i < clicks; i++) button.click();
            function settle() {
              if (window.stats.pending || before === window.stats.count) return requestAnimationFrame(settle);
              requestAnimationFrame(() => resolve({count: window.stats.count - before, ms: performance.now() - start}));
            }
            requestAnimationFrame(settle);
          }),
        clicks
      );
    for (const clicks of [1, 5]) {
      await run(clicks);
      const samples = [];
      for (let i = 0; i < 9; i++) samples.push(await run(clicks));
      console.log(
        path.basename(build),
        clicks,
        samples.map((s) => s.count),
        samples.map((s) => Number(s.ms.toFixed(1)))
      );
    }
    assert.equal(await page.locator('.ant-table-row').count(), 100);
    assert.deepEqual(errors, []);
  } finally {
    await page.close();
  }
}

(async () => {
  const browser = await chromium.launch({executablePath: process.env.TICKET_CHROMIUM});
  try {
    const builds = process.argv.slice(2);
    assert.equal(builds.length, 2);
    for (const route of routes) {
      const [before, after] = await Promise.all(builds.map((build) => inspect(browser, build, route)));
      assert.deepEqual(after, before, route + '\n' + JSON.stringify({before, after}));
      console.log(route, after.cells.join(' | '));
    }
    for (const build of builds) await benchmark(browser, build);
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
