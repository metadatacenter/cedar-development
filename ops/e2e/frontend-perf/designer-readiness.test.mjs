import assert from 'node:assert/strict';
import {test} from 'node:test';
import {chromium} from 'playwright';
import {scenarios} from './scenarios.mjs';

const designer = scenarios('local.invalid', {small:'small', large:'large'}, 'folder')
  .find(scenario => scenario.id === 'designer-small');

test('Designer observes the visible status and field on frames and still requires every summary', async () => {
  const browser = await chromium.launch({headless:true});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(5000);
    await page.setContent('<span id="state" hidden>Unmodified</span><cedar-embeddable-designer></cedar-embeddable-designer>');
    await page.evaluate(() => {
      const host = document.querySelector('cedar-embeddable-designer');
      host.currentTemplate = {_ui:{order:['Field 001']}};
      host.attachShadow({mode:'open'}).innerHTML = '<input class="field-name" value="Field 001">';
    });

    // Exercise the actual readiness predicate in Chromium without a wall-clock threshold.
    // A locator retry would miss a state change between its increasingly spaced probes.
    let observed = false;
    const probe = {
      locator: selector => page.locator(selector),
      async waitForFunction(predicate, arg, options) {
        if (!observed) {
          observed = true;
          assert.equal(options?.polling, 'raf');
          assert.equal(await page.evaluate(predicate, arg), false, 'hidden status');
          await page.evaluate(() => {
            document.getElementById('state').hidden = false;
            document.getElementById('state').textContent = 'Loading';
          });
          assert.equal(await page.evaluate(predicate, arg), false, 'wrong status');
          await page.evaluate(() => {
            document.getElementById('state').textContent = 'Unmodified';
            document.querySelector('cedar-embeddable-designer').shadowRoot.querySelector('input').hidden = true;
          });
          assert.equal(await page.evaluate(predicate, arg), false, 'hidden field');
          await page.locator('input').evaluate(el => { el.hidden = false; });
        }
        return page.waitForFunction(predicate, arg, options);
      },
    };
    await designer.ready(probe);
    assert.ok(observed);
    await page.locator('input').evaluate(el => { el.disabled = true; });
    await assert.rejects(designer.ready(page), assert.AssertionError);
    await page.locator('input').evaluate(el => { el.disabled = false; });
    await page.evaluate(() => {
      const root = document.querySelector('cedar-embeddable-designer').shadowRoot;
      root.querySelector('input').insertAdjacentHTML('afterend', '<app-field-summary><cedar-embeddable-field></cedar-embeddable-field></app-field-summary>'.repeat(5));
    });
    await designer.settled({
      async waitForFunction(predicate, count) {
        assert.equal(count, 5);
        assert.equal(await page.evaluate(predicate, count), false);
        await page.locator('cedar-embeddable-field').evaluateAll(fields => {
          for (const field of fields) field.attachShadow({mode:'open'}).innerHTML = '<div class="cee-spec-box"></div>';
        });
        return page.waitForFunction(predicate, count);
      },
    });
  } finally { await browser.close(); }
});
