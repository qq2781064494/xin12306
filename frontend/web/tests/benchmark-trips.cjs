// 离线回放真实生产包，150ms 后提供新事件与快照，不访问网关或真实服务。
const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');
const path = require('node:path');

async function run(browser, build, confirm) {
  const page = await browser.newPage();
  const errors = [],
    calls = [];
  let readyAt = Infinity;
  page.setDefaultTimeout(11000);
  page.on('pageerror', (e) => errors.push(e.message));
  await page.addInitScript(() => {
    sessionStorage.MEMBER = JSON.stringify({token: 'test-only', demo: '1'});
  });
  await page.route('**/*', (route) => {
    const req = route.request(),
      url = new URL(req.url()),
      p = url.pathname;
    if (p === '/trips') return route.fulfill({path: path.join(build, 'index.html')});
    if (p === '/app-config.json') return route.fulfill({json: {apiBase: '/', knowledgeBase: '/kb-api'}});
    if (!p.startsWith('/agent-api/')) return route.fulfill({path: path.join(build, p)});
    const reply = (json) => route.fulfill({json});
    assert.equal(req.headers().token, 'test-only');
    calls.push(req.method() + ' ' + p);
    if (req.method() === 'POST') {
      assert.equal(p, confirm ? '/agent-api/proposals/P/decisions' : '/agent-api/scopes/S/proposals');
      assert.deepEqual(req.postDataJSON(), confirm ? {decision: 'CONFIRM', digest: 'D'} : {refresh: true, base_version: 0});
      readyAt = performance.now() + 150;
      return reply(confirm ? {status: 'CONFIRMED'} : {base_version: 0, revision: 2});
    }
    const done = performance.now() >= readyAt;
    const item = {id: 'T', title: '出行', status: 'ACTIVE'};
    if (p === '/agent-api/trips') return reply({trips: [item]});
    if (p.endsWith('/events')) {
      const cursor = done ? 2 : 1;
      const events = Number(url.searchParams.get('after')) < cursor ? [{seq: cursor, message: '合成事件'}] : [];
      return reply({events, cursor});
    }
    if (p.endsWith('/me'))
      return reply({
        mode: 'SIMULATED',
        member_id: 'A',
        commitments: [],
        scopes: [{id: 'S', mandate: {share: true}, options: []}]
      });
    assert.equal(p, '/agent-api/trips/T');
    const participants = ['A', 'B'];
    const plan = {
      id: 'P',
      version: 1,
      digest: 'D',
      paths: [],
      conditions: [],
      changed: participants,
      confirmed: confirm ? (readyAt === Infinity ? ['B'] : participants) : []
    };
    const status = confirm ? (done ? 'AGREED' : 'PENDING') : done ? 'PENDING' : 'NEGOTIATING';
    return reply({
      ...item,
      members: participants.map((id) => ({id, status: 'ACTIVE', alias: id})),
      scopes: [
        {
          id: 'S',
          participants,
          status,
          date: '2035-01-01',
          title: '去程',
          blocked: [],
          alternatives: [],
          pending: status === 'PENDING' ? plan : null,
          active: status === 'AGREED' ? plan : null,
          next_check: !done && readyAt !== Infinity ? '2020-01-01T00:00:00Z' : null
        }
      ]
    });
  });
  try {
    await page.goto('https://isolated.test/trips');
    if (confirm) await page.getByText('确认 v1', {exact: true}).click();
    const action = confirm ? page.locator('.ant-popover button.ant-btn-primary') : page.getByText('重新查票');
    await action.waitFor();
    calls.length = 0;
    const ms = await action.evaluate(
      (button, target) =>
        new Promise((resolve) => {
          const tag = document.querySelector('.goal .ant-tag');
          const obs = new MutationObserver(() => {
            if (tag.textContent === target) {
              obs.disconnect();
              resolve(performance.now() - start);
            }
          });
          obs.observe(tag, {childList: true, characterData: true, subtree: true});
          const start = performance.now();
          button.click();
          setTimeout(() => resolve(null), 10000);
        }),
      confirm ? '已达成' : '待确认'
    );
    assert.notEqual(ms, null);
    assert.deepEqual(errors, []);
    assert.equal(calls.filter((c) => c.startsWith('POST')).length, 1);
    assert.equal(calls.length, 8);
    console.log(path.basename(build), confirm ? 'agree' : 'refresh', ms.toFixed(1), calls.length);
  } catch (error) {
    console.error(errors, calls);
    throw error;
  } finally {
    await page.close();
  }
}

(async () => {
  const browser = await chromium.launch({executablePath: process.env.TICKET_CHROMIUM});
  try {
    const builds = process.argv.slice(2);
    assert.ok(builds.length, '请提供至少一个用户端生产包目录');
    for (let i = 0; i < Number(process.env.ROUNDS || 5); i++) {
      await Promise.all(builds.flatMap((build) => [false, true].map((confirm) => run(browser, build, confirm))));
      builds.reverse();
    }
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
