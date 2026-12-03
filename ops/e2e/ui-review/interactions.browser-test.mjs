import {test} from 'node:test';
import assert from 'node:assert/strict';
import {chromium, firefox, webkit} from 'playwright';
import {waitForPage,selectWorkspaceRow,pointer} from './interactions.mjs';
import {launchOptions} from '../firefox-launch.mjs';

for (const [engine, type] of Object.entries({chromium, firefox, webkit}))
  test(`${engine}: readiness survives document replacement and still waits for the destination condition`, async t => {
    const browser = await type.launch(launchOptions(engine));
    t.after(() => browser.close());
    const page = await browser.newPage();
    await page.route('http://readiness.test/**', route => route.fulfill({contentType: 'text/html', body: '<!doctype html><p>Waiting</p>'}));
    await page.goto('http://readiness.test/start');
    let interruptions = 0;
    const evaluated = {evaluate: async (predicate, argument) => {
      try {return await page.evaluate(predicate, argument);}
      catch (error) {if (/Execution context was destroyed/.test(error.message)) interruptions++; throw error;}
    }};
    // Trigger replacement from inside the first evaluation, guaranteeing the interrupted read.
    const waiting = waitForPage(evaluated, () => {
      if (location.pathname === '/start') {
        location.href = '/destination';
        return new Promise(() => {});
      }
      return document.body.dataset.ready === 'yes';
    }, undefined, {timeout: 5000, interval: 10});
    await page.waitForURL('**/destination');
    let finished = false;
    waiting.then(() => {finished = true;});
    await page.waitForTimeout(100);
    assert.equal(finished, false);
    await page.evaluate(() => {document.body.dataset.ready = 'yes';});
    await waiting;
    assert(interruptions >= 1);
    assert.equal(await page.locator('body').getAttribute('data-ready'), 'yes');
  });

for (const [engine, type] of Object.entries({chromium, firefox, webkit}))
  test(`${engine}: selection settles before a collector decides whether to open Details`, async t => {
    const browser = await type.launch(launchOptions(engine));
    t.after(() => browser.close());
    const page = await browser.newPage();
    for (const automaticPanel of [true, false]) {
      await page.setContent(`<button aria-controls="workspace-information" aria-expanded="false">Information</button>
        <table><tbody><tr aria-selected="false"><td><button class="resource-icon">Resource</button></td></tr></tbody></table>
        <aside id="workspace-information" hidden>Details</aside>`);
      await page.evaluate(auto => {
        const row=document.querySelector('tr'),toggle=document.querySelector('[aria-controls]'),panel=document.querySelector('aside');
        const open=shown=>{toggle.setAttribute('aria-expanded',String(shown));panel.hidden=!shown;};
        toggle.onclick=()=>open(toggle.getAttribute('aria-expanded')!=='true');
        // Hold the render explicitly: pointer dispatch can finish before Angular publishes selection.
        document.querySelector('.resource-icon').onclick=()=>{row.dataset.pending='true';};
        window.finishSelection=()=>{row.setAttribute('aria-selected','true');if(auto)open(true);};
      },automaticPanel);
      const session={page,actions:[],flush:async()=>{}};
      let selected=false;
      const selecting=selectWorkspaceRow(session,page.locator('tr')).then(()=>{selected=true;});
      await page.locator('tr[data-pending="true"]').waitFor();
      await page.waitForTimeout(100);
      assert.equal(selected,false,'the row click alone must not establish rendered selection');
      await page.evaluate(()=>window.finishSelection());
      await selecting;
      const toggle=page.locator('[aria-controls]');
      if(await toggle.getAttribute('aria-expanded')!=='true')await pointer(session,toggle);
      assert.equal(await toggle.getAttribute('aria-expanded'),'true');
      assert.equal(await page.locator('aside').isVisible(),true);
      assert.equal(session.actions.length,automaticPanel?1:2,'do not close the automatically opened panel');
    }
  });
