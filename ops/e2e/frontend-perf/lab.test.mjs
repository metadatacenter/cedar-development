import {test} from 'node:test';
import assert from 'node:assert/strict';
import {mkdtemp, writeFile, rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {chromium} from 'playwright';
import {serve} from './lab.mjs';
import {modernHostResolverRules} from './loading.mjs';
import {instrumentation, profiles, pageMetrics} from './metrics.mjs';
import {template, scenarios, authenticationCases} from './scenarios.mjs';

test('fixed fixtures scale actual fields and scenarios exclude legacy applications', () => {
  for (const n of [5,100]) {
    const t = template(n);
    assert.equal(t._ui.order.length,n);
    for (const name of t._ui.order) {
      assert.ok(t.properties[name]); assert.ok(t.required.includes(name));
      assert.ok(t.properties['@context'].properties[name]);
    }
  }
  const cases = scenarios('metadatacenter.orgx',{small:'small',large:'large'});
  assert.equal(cases.length,17);
  assert.ok(cases.some(s => s.id === 'cee-standalone-large'));
  assert.ok(cases.some(s => s.id === 'ced-standalone-large'));
  assert.ok(cases.some(s => s.id === 'ced-integrated-large' && s.settled));
  assert.ok(cases.every(s => !s.url.includes('://cedar.')));
});

test('large-only selections authenticate and a small/large pair authenticates once', () => {
  const cases = scenarios('metadatacenter.orgx',{small:'small',large:'large'});
  const large = cases.filter(s => s.id === 'designer-large');
  assert.equal(authenticationCases(large).length,1);
  assert.equal(authenticationCases(large)[0].id,'designer-large');
  assert.equal(authenticationCases(cases).filter(s => s.id.startsWith('designer-')).length,1);
  assert.equal(authenticationCases(cases).filter(s => s.id.startsWith('ced-integrated-')).length,0);
});

test('browser-private production origin serves gzip, preserves warm cache and observes real paint', async () => {
  const directory = await mkdtemp(join(tmpdir(),'cedar-perf-test-'));
  let lab, untrusted, browser;
  try {
    await writeFile(join(directory,'index.html'), '<!doctype html><link rel="icon" href="data:,"><h1>Measurement fixture</h1><script src="/payload.js"></script>');
    await writeFile(join(directory,'payload.js'), 'window.payload=true;\n'+Array.from({length:10000},(_,i) => `// payload ${i}`).join('\n'));
    await writeFile(join(directory,'font.woff2'),'font fixture');
    lab = await serve({'perf.invalid':directory,'fonts.invalid':directory},directory);
    untrusted = await serve({'untrusted.invalid':directory},await mkdtemp(join(directory,'untrusted-')));
    // The fallback resolves only to this fixture if the production block regresses; the test
    // must never contact an actual production server.
    const rules=modernHostResolverRules(lab.rules+','+untrusted.rules+','+lab.rules.replace('perf.invalid','auth.metadatacenter.org'));
    assert.ok(rules.includes('MAP auth.metadatacenter.org 127.0.0.1:'));
    browser = await chromium.launch({args:['--host-resolver-rules='+rules,'--no-proxy-server',
      '--ignore-certificate-errors-spki-list='+lab.certificateSpki]});
    const context = await browser.newContext();
    let page = await context.newPage();
    let meter = await instrumentation(context,page,profiles.normal);
    await meter.cold();
    const samples = [];
    for (let i=0;i<2;i++) {
      await page.goto('about:blank');
      meter.start();
      await page.goto('https://perf.invalid/');
      await page.waitForFunction(() => window.payload);
      await page.waitForTimeout(200);
      samples.push(pageMetrics(await page.evaluate(() => window.__cedarPerf.snapshot()),1,meter.snapshot()));
      meter.stop();
      assert.equal(await page.evaluate(async () => (await fetch('/no-such.js')).status),404);
      if (i === 0) {
        // A new page cannot reuse the old renderer's memory cache. The lab's
        // certificate must permit the browser's HTTP cache to retain the script.
        await page.close();
        page = await context.newPage();
        meter = await instrumentation(context,page,profiles.normal);
      }
    }
    assert.ok(samples[0].fcpMs > 0);
    assert.ok(samples[0].transferBytes > samples[1].transferBytes);
    assert.ok(samples[1].cachedRequests > 0);
    const payload = samples[1].resources.find(resource => resource.url.endsWith('/payload.js'));
    assert.equal(payload.cached,true);
    assert.equal(payload.transferBytes,0);
    assert.deepEqual(samples[0].networkFailures,[]);
    assert.equal(await page.evaluate(async () => (await fetch('https://fonts.invalid/font.woff2')).text()),'font fixture');
    await assert.rejects(page.goto('https://untrusted.invalid/'),/ERR_CERT_/);
    await assert.rejects(page.goto('https://auth.metadatacenter.org/'),/ERR_NAME_NOT_RESOLVED/);
    await context.close();
  } finally {
    await browser?.close();
    if (lab) await new Promise(resolve => lab.server.close(resolve));
    if (untrusted) await new Promise(resolve => untrusted.server.close(resolve));
    await rm(directory,{recursive:true,force:true});
  }
});
