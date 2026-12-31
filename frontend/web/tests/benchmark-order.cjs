// 本地对比两个完整生产包，测试会员及全部接口仅通过 Playwright 替身，不启动业务服务。
const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');
const path = require('node:path');
const orderId = '900000000000000012';
const requestId = 'b'.repeat(64);
// 默认模拟即时回执。设置 ORDER_WAIT_MS=40 可模拟提交后仍需等待的真实时序。
const lag = Number(process.env.ORDER_WAIT_MS || 0);
// 队列受理与出票是两个时刻。还可模拟前方有排队者，或第 N 次读取被限流。
const acceptance = Number(process.env.ORDER_ACCEPT_MS ?? lag);
const ahead = Number(process.env.ORDER_AHEAD || 0);
const limited = Number(process.env.ORDER_LIMIT_AT || 0);
const denied = Number(process.env.ORDER_DENY || 0);
assert.ok(Number.isFinite(lag) && lag >= 0);
assert.ok(acceptance >= 0 && acceptance <= lag);
assert.ok(Number.isInteger(ahead) && ahead >= 0 && Number.isInteger(limited) && limited >= 0);
assert.ok([0,400,403].includes(denied));
async function run(browser, build, queued) {
  const page = await browser.newPage();
  page.setDefaultTimeout(5500);
  const errors = [], calls = [];
  let submittedAt, receipts = 0, orders = 0, reads = 0;
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => {
    sessionStorage.MEMBER = JSON.stringify({id:'1',token:'test-only'});
    sessionStorage.SESSION_ORDER = JSON.stringify({id:'900000000000000111', date:'2035-12-31', departureDate:'2036-01-01',
      arrivalDate:'2036-01-02', start:'甲', end:'乙', trainCode:'G1', edz:20, edzPrice:100,
      startTime:'23:00:00',endTime:'02:00:00'});
  });
  await page.route('**/*', route => {
    const request = route.request(), p = new URL(request.url()).pathname;
    if (p==='/order') return route.fulfill({path:path.join(build,'index.html')});
    if (p==='/app-config.json') return route.fulfill({json:{apiBase:'/',knowledgeBase:'/kb-api',features:{queuedAdmission:queued}}});
    if (p.startsWith('/business/kaptcha/')) {
      // 受保护的图片必须附加登录头；返回合成数据，绝不访问真实验证码服务。
      if (process.env.REQUIRE_CAPTCHA_AUTH === '1') assert.equal(request.headers().token, 'test-only');
      return route.fulfill({contentType:'image/jpeg',body:'demo'});
    }
    if (p.startsWith('/member/')) return route.fulfill({json:{success:true,content:[{id:'7',name:'测试旅客',type:'1',idCard:'DEMO'}]}});
    if (!p.startsWith('/business/')) return route.fulfill({path:path.join(build,p)});
    assert.equal(request.headers().token, 'test-only');
    calls.push(p);
    if (request.method()==='POST') {
      assert.equal(submittedAt, undefined);
      const data=request.postDataJSON();
      assert.equal(data.lineNumber,0);
      assert.equal(data.date,'2035-12-31');
      submittedAt = performance.now();
      return route.fulfill({status:queued?202:200,json:{success:true,content:queued?{requestId,status:'QUEUED'}:orderId}});
    }
    const receipt = p.endsWith(requestId);
    if (receipt) receipts++;
    else orders++;
    if (++reads === limited) return route.fulfill({status:429, json:{success:false}});
    if (reads === 1 && denied) return route.fulfill({status:denied, json:{success:false, message:'private'}});
    const waiting = performance.now() - submittedAt < (receipt ? acceptance : lag);
    const content = receipt
      ? waiting ? {requestId, status:'PENDING_OR_UNKNOWN'} : {requestId,status:'ACCEPTED',orderId}
      : waiting ? ahead : -1;
    return route.fulfill({json:{success:true,content}});
  });
  try {
    await page.goto('http://local.test/order');
    await page.getByText('测试旅客').first().click();
    await page.locator('button.ant-btn-primary:visible').first().click();
    await page.locator('.ant-modal-footer .ant-btn-primary').waitFor();
    // 仅旧包有可编辑的演示参数，两个版本实际提交的值必须均为 0。
    const demo = page.locator('.ant-modal .ant-input-number-input');
    if (!queued && await demo.count()) await demo.fill('0');
    await page.locator('.ant-modal-footer .ant-btn-primary').click();
    const first=page.getByPlaceholder('验证码',{exact:true});
    await first.fill(String((await first.locator('..').innerText()).split('+').map(Number).reduce((a,b)=>a+b)));
    await page.getByText('提交验证码').click();
    await page.locator('img[alt="验证码"][src]').waitFor({state:'attached'});
    await page.getByPlaceholder('图片验证码').fill('test');
    let action = page.getByText('输入验证码后开始购票');
    if (denied) {
      await action.click();
      action = page.getByRole('button',{name:'重新核对'});
      await action.waitFor();
      assert.match(await page.locator('.book-line').innerText(), /无法核对/);
      assert.ok(!(await page.locator('body').innerText()).includes('private'));
      // 等过旧版首轮失败退避的 1000–1149ms，确认拒绝后不会再自动发请求。
      await page.waitForTimeout(1250);
      assert.equal(reads,1);
    }
    const elapsed = await action.evaluate(button => new Promise(resolve => {
      const observer = new MutationObserver(() => {
        if ([...document.querySelectorAll('.ant-notification-notice-description')].some(n => n.textContent.includes('购票成功'))) {
          observer.disconnect();
          resolve(performance.now()-start);
        }
      });
      observer.observe(document.body,{childList:true,subtree:true});
      const start = performance.now();
      button.click();
      setTimeout(() => resolve(null), 5500);
    }));
    assert.notEqual(elapsed,null,JSON.stringify({build:path.basename(build),queued,calls,errors}));
    assert.deepEqual(errors,[]);
    const prefix='/business/confirm-order/';
    assert.equal(receipts > 0,queued);
    assert.ok(orders > 0);
    if (denied) assert.equal(calls[1],calls[2]);
    const chain = [queued ? 'requests' : 'do',
      ...Array(receipts).fill('requests/'+requestId), ...Array(orders).fill('query-line-count/'+orderId)];
    assert.deepEqual(calls,chain.map(p=>prefix+p));
    console.log(path.basename(build),queued?'queued':'direct',elapsed.toFixed(2),'receipt/order',receipts,orders);
  } finally {await page.close();}
}
(async()=>{
  const browser=await chromium.launch({executablePath:process.env.TICKET_CHROMIUM});
  try {
    const builds=process.argv.slice(2);
    assert.ok(builds.length);
    for (let round=0;round<5;round++){
      // 可选并行版让同一轮的两个包与两个入口在各自页面同时运行。
      if (process.env.ORDER_PARALLEL === '1') {
        await Promise.all(builds.flatMap(build => [false, true].map(queued => run(browser, build, queued))));
      } else {
        for(const build of builds) for(const queued of [false,true])await run(browser,build,queued);
      }
      builds.reverse();
    }
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
