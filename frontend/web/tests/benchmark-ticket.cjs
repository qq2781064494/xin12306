// 可选离线测速：显式传入一个或多个 web 生产构建目录。所有请求都在浏览器内拦截。
const {chromium} = require('playwright-core');
const path = require('node:path');
const assert = require('node:assert/strict');
const {stations} = require('../../../backend/data/railway/snapshot.json');

const day = offset => new Date(Date.now() + offset * 86400000)
  .toLocaleDateString('sv-SE', {timeZone: 'Asia/Shanghai'});
const date = day(1);
const rows = stations.map((s, i) => ({
  id: String(910000000000000001n + BigInt(i)), name: s.name, namePinyin: s.name_pinyin, namePy: s.name_py,
  createTime: '2026-12-20 00:00:00', updateTime: '2026-12-20 00:00:00'
}));
// 始发日、上车日和到达日不同；长票号完整传给下一页。
const tickets = Array.from({length: 10}, (_, i) => ({
  id: String(990000000000000111n + BigInt(i)), date: day(0), departureDate: date, arrivalDate: day(2),
  startTime: '22:00:00', endTime: '08:30:00', start: '北京南', end: '上海虹桥', startIndex: 2, endIndex: 6,
  trainCode: 'G' + (i + 1), ydz: 0, edz: 30, rw: -1, yw: -1, yz: i, ydzPrice: 117, edzPrice: 89, yzPrice: 60
}));
const items = tickets.map(t => ({
  id: t.id, durationMinutes: 630, transferCount: 0, price: 89,
  departureDateTime: date + 'T22:00:00', arrivalDateTime: day(2) + 'T08:30:00',
  legs: [{...t, ticketId: t.id, trainType: 'G', runDate: t.date,
    offers: [{name: '二等座', remaining: 30, code: '2', price: 89}]}]
}));

async function measure(browser, base) {
  const page = await browser.newPage({timezoneId: 'Asia/Shanghai', viewport: {width: 1500, height: 950}});
  page.setDefaultTimeout(6000);
  const calls = [], errors = [];
  await page.addInitScript(() => sessionStorage.setItem('MEMBER', JSON.stringify({id: '1', token: 'stub'})));
  page.on('pageerror', e => errors.push(e.message));
  await page.route('**/*', route => {
    const {pathname: p, searchParams: q} = new URL(route.request().url());
    if (p === '/ticket' || p === '/seat') return route.fulfill({path: base + '/index.html'});
    if (p === '/app-config.json') return route.fulfill({json: {apiBase: '/', knowledgeBase: '/kb-api'}});
    if (p.startsWith('/business/')) {
      calls.push([p, Object.fromEntries(q)]);
      if (p === '/business/seat-sell/query') {
        // 查询区间 [2, 6)：两头相邻区间已售不影响本段，车厢内同列按座序排列。
        const content = ['1100001', '0010000', '0000010', '0000001'].map((sell, i) => ({
          carriageIndex: i < 3 ? 1 : 2, col: i === 1 ? 'C' : 'A', sell
        }));
        return route.fulfill({json: {success: true, content}});
      }
      const content = p.endsWith('/station/query-all') ? rows : p.endsWith('/journey/query')
        ? {items, hasMore: false} : {total: 10, list: tickets};
      return route.fulfill({json: {success: true, content}});
    }
    if (p.startsWith('/member/')) return route.fulfill({json: {success: true, content: {list: []}}});
    return route.fulfill({path: base + p});
  });
  const stamp = () => page.evaluate(() => performance.now());
  const metrics = {phase: path.basename(base)};
  await page.addInitScript(() => { window.ticketTimes = {}; });
  await page.goto('http://local.test/ticket');
  const trip = page.locator('.journey-fields');
  await trip.locator('.ant-select').first().waitFor();
  metrics.open = await stamp();

  async function pick(select, phrase, name) {
    await select.click();
    const start = await stamp();
    await page.keyboard.type(phrase);
    // 等当前输入框对应的候选，不能误用正在关闭的另一个下拉框。
    const id = await select.locator('input').getAttribute('aria-controls');
    await page.locator('.ant-select-dropdown').filter({has: page.locator('[id="' + id + '"]')})
      .locator('.ant-select-item-option-content').filter({hasText: name}).first().waitFor();
    const elapsed = await stamp() - start;
    await page.keyboard.press('Enter');
    await select.locator('.ant-select-selection-item').filter({hasText: name}).waitFor();
    return elapsed;
  }
  const both = async s => [await pick(s.first(), 'beijingnan', '北京南'), await pick(s.nth(1), 'shanghaihongqiao', '上海虹桥')];
  metrics.typing = await both(trip.locator('.ant-select'));
  let t = await stamp();
  await trip.locator('.search-button').evaluate(b => b.click());
  await page.locator('.journey-result').nth(9).waitFor();
  metrics.journey = await stamp() - t;
  t = await stamp();
  await page.getByRole('tab', {name: '单程余票'}).evaluate(b => b.click());
  const direct = page.locator('.ant-tabs-tabpane-active');
  await direct.locator('.railway-ticket-table').waitFor();
  metrics.directTab = await stamp() - t;
  const picker = direct.locator('.ant-picker-input input');
  await picker.click();
  await picker.fill(date);
  await picker.press('Enter');
  metrics.directTyping = await both(direct.locator('.ant-select'));
  t = await stamp();
  await direct.locator('button.ant-btn-primary').first().evaluate(b => {
    const start = performance.now();
    const observer = new MutationObserver(() => {
      if (document.querySelectorAll('.railway-ticket-table tbody .ant-table-row').length === 10) {
        window.ticketTimes.inserted = performance.now() - start;
        observer.disconnect();
      }
    });
    observer.observe(document.body, {subtree: true, childList: true});
    b.click();
  });
  const result = page.locator('.railway-ticket-table tbody .ant-table-row');
  await result.nth(9).waitFor();
  metrics.direct = await stamp() - t;
  metrics.inserted = await page.evaluate(() => window.ticketTimes.inserted);
  const cells = (await result.first().locator('td').allInnerTexts()).map(text => text.replace(/\s+/g, ''));
  assert.equal(cells[0], 'G1');
  assert.equal(cells[4], '0117￥');
  assert.equal(cells[8], '--');
  assert.ok(cells[2].includes(day(2)));
  metrics.stationCalls = calls.filter(([p]) => p.endsWith('station/query-all')).length;
  const query = calls.find(([p]) => p.endsWith('/daily-train-ticket/query-list'))[1];
  assert.equal(query.date, date);
  assert.equal(query.start, '北京南');
  assert.equal(query.end, '上海虹桥');
  const seatLink = await result.first().locator('a[href^="/seat?"]').getAttribute('href');
  assert.deepEqual(errors, []);
  await result.first().locator('button.ant-btn-primary').click();
  const order = await page.evaluate(() => JSON.parse(sessionStorage.SESSION_ORDER));
  assert.equal(order.id, tickets[0].id);
  assert.equal(order.date, tickets[0].date);
  // 跨夜票依然用列车始发日期查座位，不使用旅客上车日期。
  await page.goto(new URL(seatLink, 'http://local.test').href);
  const seats = page.locator('main table tr:not(:first-child) td');
  await seats.nth(3).waitFor();
  assert.deepEqual(calls.filter(([p]) => p.endsWith('/seat-sell/query')),
    [['/business/seat-sell/query', {date: tickets[0].date, trainCode: 'G1'}]]);
  const free = 'rgb(153, 153, 153)', sold = 'rgb(255, 153, 0)';
  assert.deepEqual(await seats.evaluateAll(cells => cells.map(td => [td.textContent, getComputedStyle(td).backgroundColor])),
    [['A', free], ['A', sold], ['C', sold], ['A', free]]);
  assert.deepEqual(errors, []);
  console.log(JSON.stringify(metrics));
  await page.close();
}

(async () => {
  const builds = process.argv.slice(2);
  assert.ok(builds.length, '请传入 web 生产构建目录');
  const browser = await chromium.launch({executablePath: process.env.TICKET_CHROMIUM});
  try {
    for (const dir of builds) await measure(browser, path.resolve(dir));
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
