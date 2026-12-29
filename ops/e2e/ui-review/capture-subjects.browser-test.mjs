import {test} from 'node:test';
import assert from 'node:assert/strict';
import {chromium} from 'playwright';
import {APPS, PROFILES, scenarios} from './catalog.mjs';
import {captureSubjects} from './capture-subjects.mjs';
import {measureSubjects} from './subject-visibility.mjs';

test('named checkpoints are guarded at every catalog width and diagnostics stay available', () => {
  const stub = new Proxy(() => {}, {get: () => stub, apply: () => stub});
  for (const profile of Object.keys(PROFILES)) for (const app of APPS) {
    for (const entry of scenarios(app, profile)) {
      const {id, category} = entry;
      const required = ['publication', 'authentication-and-recovery', 'validation', 'populated-interactions',
        'populated-fields', 'element-authoring', 'error'].includes(category) ||
        /^(term-picker-(?!done)|import-|default-term-|save-(conflict|unreachable|unconfirmed|status-checked)|folder-preview|vc-invalid|type-.*-invalid)/.test(id);
      // These four subjects are bound to the freshly written resource ID in recordVersion.
      const dynamic = /^(published|draft-created|publication-recovered|draft-creation-recovered)-\d+$/.test(id);
      if (required && !dynamic) assert.ok(captureSubjects(stub, app, id).length, app + '/' + id);
      assert.deepEqual(captureSubjects(stub, app, id + '-unreached'), []);
    }
  }
});

test('a nearby alert, different field, stale term or unrelated version cannot satisfy a checkpoint', async t => {
  const browser = await chromium.launch();
  t.after(() => browser.close());
  const page = await browser.newPage({viewport: {width: 375, height: 667}, offline: true});
  const check = async (app, id, valid) => {
    const subjects = captureSubjects(page, app, id + '-375');
    assert.ok(subjects.length);
    const results = await measureSubjects(page, subjects);
    assert.equal(results.every(x => !x.reason), valid, id + ' ' + JSON.stringify(results));
  };
  await page.setContent('<div role="alert">Only the owner</div><dialog class="action-dialog" open>' +
    '<input aria-label="Major" value="1"><input aria-label="Minor" value="0"><input aria-label="Patch" value="0">' +
    '<p role="alert">Other failure</p></dialog>');
  await check('workspace', 'publication-refused', false);
  await page.locator('p').evaluate(node => {node.textContent = 'Only the owner may publish';});
  await check('workspace', 'publication-refused', true);
  await check('workspace', 'draft-creation-refused', false);
  await page.setContent('<section role="tabpanel" aria-label="Version"><article>1.0.0</article>' +
    '<div class="previous-versions"><div class="detail-with-copy"><a href="#">0.9.0</a></div></div></section>');
  await check('workspace', 'draft-version-chain', false);
  await page.locator('a').evaluate(node => {node.textContent = 'Study · 1.0.0 · Published';});
  await check('workspace', 'draft-version-chain', true);

  await page.setContent('<cedar-embeddable-editor></cedar-embeddable-editor>');
  await page.locator('cedar-embeddable-editor').evaluate(host => {
    host.attachShadow({mode: 'open'}).innerHTML =
      '<input aria-label="Subject"><input aria-label="Other">' +
      '<app-cedar-input-controlled><input role="combobox" aria-label="Controlled term">' +
      '<button>Clear</button></app-cedar-input-controlled>';
  });
  await page.getByLabel('Other').focus();
  await check('metadata-editor', 'warning-jump', false);
  await page.getByLabel('Subject').focus();
  await check('metadata-editor', 'warning-jump', true);
  await check('metadata-editor', 'rich-term-selected', false);
  await page.getByRole('combobox').fill('melanoma');
  await check('metadata-editor', 'rich-term-selected', true);
  await check('metadata-editor', 'rich-term-cleared', false);

  await page.setContent('<cedar-embeddable-editor><app-cedar-input-email><input aria-label="Email" aria-invalid="true" value="not an address"></app-cedar-input-email>' +
    '<app-cedar-input-phone><mat-error>Value should be a valid phone number.</mat-error></app-cedar-input-phone></cedar-embeddable-editor>');
  await check('metadata-editor', 'type-email-invalid', false);
  await page.locator('app-cedar-input-email').evaluate(node => {
    node.insertAdjacentHTML('beforeend', '<mat-error>Value should be a valid email address.</mat-error>');
  });
  await check('metadata-editor', 'type-email-invalid', true);

  await page.setContent('<cedar-embeddable-editor><div role="radiogroup" aria-label="Radio">' +
    '<mat-radio-button style="display:block"><input type="radio" aria-label="Beta" style="opacity:0">Beta</mat-radio-button>' +
    '</div></cedar-embeddable-editor>');
  await check('metadata-editor', 'rich-populated-radio', false);
  await page.getByRole('radio').evaluate(node => {node.checked = true;});
  await check('metadata-editor', 'rich-populated-radio', true);
});
