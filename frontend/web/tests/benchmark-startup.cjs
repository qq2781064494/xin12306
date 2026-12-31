// 离线生产包对照。每次创建全新上下文，拦截页面、公开配置与全部 API。
const { chromium } = require("playwright-core");
const path = require('node:path');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { gzipSync } = require('node:zlib');

const pages = {
  web: {login: '.login-main input', welcome: 'main h3', ticket: '.journey-fields .ant-select',
        trips: '.trips h2', passenger: '.ant-table', 'my-ticket': '.ant-table'},
  admin: {welcome: 'main h1', 'base/station': '.ant-table', 'business/daily-train-ticket': '.ant-picker',
          'business/daily-train': '.ant-picker', 'member/ticket': '.ant-table',
          'batch/job': '.ant-table', knowledge: '.access-form'}
};

async function openPage(browser, app, base, [route, selector], shot) {
  const page = await browser.newPage({timezoneId:'Asia/Shanghai',viewport:{width:1440,height:900}});
  const errors = [], assets = new Set();
  page.setDefaultTimeout(6000);
  // 在页面内测量首次控件出现到两帧绘制完成，避免把 Playwright 轮询间隔当成首屏成本。
  await page.addInitScript(selector => {
    window.controlReady=new Promise(resolve=>{
      const observer=new MutationObserver(()=>{
        const node=document.querySelector(selector);
        if (!node || !node.getClientRects().length) return;
        observer.disconnect();
        requestAnimationFrame(()=>requestAnimationFrame(()=>resolve(performance.now())));
      });
      observer.observe(document,{subtree:true,childList:true,attributes:true});
    });
  },selector);
  page.on('pageerror', e => errors.push(e.message));
  if(app==='web' && route!=='login') await page.addInitScript(() => {
    sessionStorage.setItem('MEMBER',JSON.stringify({id:'1',token:'fixture',mobile:'19900000001'}));
  });
  await page.route('**/*', async r => {
    const p = new URL(r.request().url()).pathname;
    // 模拟每次请求各自相同的等待，允许浏览器并行，不模拟带宽传输。
    const delay = Number(process.env.LOAD_DELAY_MS || 0);
    if (delay) await new Promise(resolve => setTimeout(resolve, delay));
    if (p==='/'+route) return r.fulfill({path:path.join(base,'index.html')});
    if (p==='/app-config.json') return r.fulfill({json:{apiBase:'/',knowledgeBase:'/kb-api'}});
    if (p.startsWith('/agent-api/')) return r.fulfill({json:{trips:[]}});
    if (/^\/(business|member|batch|kb-api)\//.test(p)) {
      const content = p.endsWith('/query-list') ? {total:0,list:[]} :
        p.includes('/timetable') ? {enabled:true,history:[],running:null} : [];
      return r.fulfill({json:{success:true,content}});
    }
    const file=path.resolve(base,'.'+p);
    if (!file.startsWith(base+path.sep) || !fs.existsSync(file)) return r.abort();
    if (/\.(css|js)$/.test(p)) assets.add(file);
    return r.fulfill({path:file});
  });
  try {
    await page.goto('https://local.test/'+route);
    await page.locator(selector).first().waitFor();
    const ready = await page.evaluate(()=>window.controlReady);
    const unknown=await page.evaluate(()=>[...document.querySelectorAll('*')].map(el=>el.localName)
        .filter(name=>name.startsWith('a-')));
    assert.deepEqual(unknown,[]);
    assert.deepEqual(errors,[]);
    if (shot) await page.waitForTimeout(1000);
    if (shot) await page.screenshot({path:path.join(shot,path.basename(base)+'-'+route.replace('/','-')+'.png'),
                                    animations:'disabled',caret:'hide'});
    const files=[...assets].map(p=>fs.readFileSync(p));
    return {app,route,version:path.basename(base),ready:Math.round(ready*10)/10,
      files:files.length,bytes:files.reduce((n,f)=>n+f.length,0),gzip:files.reduce((n,f)=>n+gzipSync(f).length,0)};
  } catch(e) {
    throw new Error(route+' '+e.message+' '+errors.join(',')+' '+(await page.locator('body').innerText()).slice(0,180));
  } finally {
    await page.close();
  }
}

(async()=>{
  // both 模式的每个路径是公共前缀，会在其后分别拼接 web、admin。
  const [app,...builds]=process.argv.slice(2);
  assert((app==='both'||pages[app]) && builds.length);
  const browser=await chromium.launch({executablePath:process.env.TICKET_CHROMIUM});
  try {
    for(let i=0;i<Number(process.env.ROUNDS || 1);i++) {
      for(const target of app==='both'?['web','admin']:[app]) for(const entry of Object.entries(pages[target])) {
        if (process.env.ONLY && !process.env.ONLY.split(',').includes(entry[0])) continue;
        for (const root of i%2?[...builds].reverse():builds) {
          const result=await openPage(browser,target,path.resolve(app==='both'?root+target:root),entry,i===0&&process.env.UI_SHOTS);
          console.log(JSON.stringify({round:i,...result}));
        }
      }
    }
  } finally {await browser.close();}
})().catch(err=>{console.error(err);process.exitCode=1;});
