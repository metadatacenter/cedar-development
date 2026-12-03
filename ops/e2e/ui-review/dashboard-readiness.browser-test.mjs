import {test} from 'node:test';
import assert from 'node:assert/strict';
import {chromium,webkit} from 'playwright';
import {settledDashboard} from './dashboard-readiness.mjs';
for(const engine of [chromium,webkit]) {
 test(`${engine.name()}: dashboard readiness waits for every delayed report after an SPA transition`,async t=>{
  const browser=await engine.launch();t.after(()=>browser.close());
  const context=await browser.newContext();
  await context.route('https://fixture.invalid/**',route=>route.fulfill({contentType:'text/html',body:'<main>Previous route</main>'}));
  const page=await context.newPage();await page.goto('https://fixture.invalid/');await page.waitForLoadState('networkidle');
  let releaseFirst,releaseSecond,startedFirst,startedSecond;
  const first=new Promise(resolve=>{releaseFirst=resolve;});const second=new Promise(resolve=>{releaseSecond=resolve;});
  const firstStarted=new Promise(resolve=>{startedFirst=resolve;});const secondStarted=new Promise(resolve=>{startedSecond=resolve;});
  await context.route('**/templates/*/report',async route=>{
   if(route.request().url().includes('/one/')){startedFirst();await first;}else{startedSecond();await second;}
   await route.fulfill({json:{}});
  });
  let done=false;
  const pending=settledDashboard(page,'https://fixture.invalid',()=>page.evaluate(()=>{
   history.pushState({},'','/dashboard');
   document.body.innerHTML='<div class="table-scroll" aria-busy="false"><div data-resource-id="https://repo.test/templates/one"><span data-type="template">Template</span></div><div data-resource-id="https://repo.test/templates/two"><span data-type="template">Template</span></div></div>';
   void fetch('/templates/one/report').then(r=>r.json()).then(()=>fetch('/templates/two/report'));
  })).then(()=>{done=true;});
  await firstStarted;assert.equal(done,false);releaseFirst();
  await secondStarted;assert.equal(done,false);releaseSecond();
  await pending;assert.equal(done,true);
  assert.equal(page.listenerCount('response'),0);assert.equal(page.listenerCount('requestfailed'),0);
 });
 test(`${engine.name()}: dashboard report refusals fail readiness rather than becoming a quiet capture`,async t=>{
  const browser=await engine.launch();t.after(()=>browser.close());
  const context=await browser.newContext();
  await context.route('https://fixture.invalid/**',route=>route.fulfill({contentType:'text/html',body:'<main>Previous route</main>'}));
  const page=await context.newPage();await page.goto('https://fixture.invalid/');
  await context.route('**/templates/*/report',route=>route.fulfill({status:503,json:{message:'Unavailable'}}));
  await assert.rejects(settledDashboard(page,'https://fixture.invalid',()=>page.evaluate(()=>{
   document.body.innerHTML='<div class="table-scroll" aria-busy="false"><div data-resource-id="https://repo.test/templates/one"><span data-type="template">Template</span></div></div>';
   void fetch('/templates/one/report');
  })),/Template report returned 503/);
  assert.equal(page.listenerCount('response'),0);assert.equal(page.listenerCount('requestfailed'),0);
 });
}
