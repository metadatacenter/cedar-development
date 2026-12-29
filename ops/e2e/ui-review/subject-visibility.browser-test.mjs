import {test} from 'node:test';
import assert from 'node:assert/strict';
import {mkdtemp, readFile, readdir, rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {chromium, firefox, webkit} from 'playwright';
import {launchOptions} from '../firefox-launch.mjs';
import {captureState} from './evidence.mjs';

async function fixture(t, html, engine = chromium) {
  const browser = await engine.launch(launchOptions(engine.name()));
  t.after(() => browser.close());
  const directory = await mkdtemp(join(tmpdir(), 'ui-review-subjects-'));
  t.after(() => rm(directory, {recursive: true, force: true}));
  const page = await browser.newPage({viewport: {width: 480, height: 320}, offline: true});
  await page.setContent('<!doctype html><style>body{margin:0}</style>' + html);
  const session = {page, directory, states: [], actions: [], flush: t.mock.fn(), regions: [], fullPage: false};
  const capture = (id, subjects) => captureState({...session, subjects}, id);
  const read = async file => JSON.parse(await readFile(join(directory, file), 'utf8'));
  return {page, directory, session, capture, read};
}

for (const engine of [chromium, firefox, webkit]) {
  test(`${engine.name()}: wrapped text and shadow descendants remain visible without disturbing the page`, async t => {
    const {page, capture, session, read} = await fixture(t, `
      <div style="height:500px"></div><button>Focus</button>
      <div style="width:180px"><span>private-text wraps<br>here</span></div>
      <div id="outer" style="overflow:auto;height:100px;border:3px solid">
        <div style="height:150px"></div><div id="host"></div>
      </div><div style="height:600px"></div>
      <script>
        const root = document.querySelector('#host').attachShadow({mode:'open'});
        root.innerHTML = '<section style="overflow:auto;height:80px"><div style="height:200px"></div><div id="inner"></div></section>';
        root.querySelector('#inner').attachShadow({mode:'open'}).innerHTML =
          '<article style="height:50px"><strong style="display:block;height:100%">private-child</strong></article>';
        root.querySelector('section').scrollTop = 170;
        document.querySelector('#outer').scrollTop = 130;
        scrollTo(0, 485);
      </script>`, engine);
    await page.locator('button').focus();
    await page.mouse.move(20, 25);
    const positions = () => page.evaluate(() => [
      scrollY, document.querySelector('#outer').scrollTop,
      document.querySelector('#host').shadowRoot.querySelector('section').scrollTop,
      document.activeElement.matches('button:hover')
    ]);
    const initial = await positions();
    assert.deepEqual(initial, [485, 130, 170, true]);
    const subjects = [{label: 'caption', locator: page.locator('span')},
      {label: 'panel', locator: page.locator('article')}, {label: 'host', locator: page.locator('#inner')}];
    await capture('visible', subjects);
    assert.deepEqual(await positions(), initial);
    assert.equal(session.states.length, 1);
    const metrics = await read(session.states[0].metrics);
    assert.deepEqual(metrics.subjects.map(s => s.label), ['caption', 'panel', 'host']);
    assert.doesNotMatch(JSON.stringify(metrics.subjects), /private-|#inner/);
    for (const {before, after} of metrics.subjects) {
      assert.deepEqual(before, after);
      assert.ok(before.box.width > 0 && before.hits.sampled >= 5);
      assert.equal(before.hits.matched, before.hits.sampled);
    }

    // One pixel lost at either scrolling ancestor is enough, even with every sample visible.
    for (const [id, selector, offset] of [['outer', '#outer', 129], ['inner', 'section', 169]]) {
      await page.locator(selector).evaluate((node, top) => {node.scrollTop = top;}, offset);
      const before = await positions();
      await assert.rejects(capture(id, subjects), /panel.*clipped/);
      assert.deepEqual(await positions(), before);
      await page.locator(selector).evaluate(node => {node.scrollTop++;});
    }
    assert.equal(session.states.length, 1);
  });
}

test('allows subpixel rounding and follows a slotted subject through its clipping ancestor', async t => {
  const {page, capture, read} = await fixture(t, `
    <div id="host"><span style="display:block;width:100px;height:40px">Slotted</span></div>
    <script>
      document.querySelector('#host').attachShadow({mode:'open'}).innerHTML =
        '<div style="overflow:hidden;width:100px"><slot></slot></div>';
    </script>`);
  const locator = page.locator('span');
  const subjects = [{label: 'slot content', locator}];
  await locator.evaluate(node => {node.style.marginLeft = '0.25px';});
  await capture('rounded', subjects);
  await locator.evaluate(node => {node.style.marginLeft = '1px';});
  await assert.rejects(capture('clipped', subjects), /slot content.*clipped/);
  const {subjects: [entry]} = await read('clipped.subjects.json');
  assert.equal(entry.before.bounds.right, 100);
  assert.equal(entry.before.box.x, 1);
});

test('rejects missing, ambiguous, hidden, clipped or obstructed subjects without taking a screenshot', async t => {
  const {page, directory, session, capture, read} = await fixture(t, `
    <style>section{position:absolute;width:100px;height:40px} aside{position:absolute;background:black}</style>
    <section id="private-selector" style="left:180px;top:80px"><input value="private-value"></section>
    <div hidden><span>private-text</span></div><div style="opacity:0"><button>private-text</button></div>
    <div style="visibility:hidden"><b style="visibility:visible">private-text</b></div>
    <div style="filter:opacity(0%)"><em>private-text</em></div>
    <section id="partial" style="left:381px"></section><section id="below" style="top:400px"></section>
    <div style="position:absolute;top:80px;overflow:clip;width:99px;height:50px"><section></section></div>
    <section id="center" style="top:150px"></section><aside style="top:165px;left:45px;width:10px;height:10px"></aside>
    <section id="edge" style="top:220px"></section><aside style="top:220px;width:20px;height:40px"></aside>`);
  const screenshot = t.mock.method(page, 'screenshot');
  const cases = [
    ['absent', 'missing', /found 0/], ['multiple', 'section', /expected one/],
    ['hidden', 'span', /hidden/], ['invisible', 'b', /hidden/], ['transparent', 'button', /transparent/],
    ['filtered', 'em', /transparent/],
    ['partial', '#partial', /viewport/], ['below', '#below', /viewport/],
    ['overflow', 'div section', /clipped/], ['center', '#center', /obstructed/],
    ['edge', '#edge', /obstructed/], ['invalid', '[private-selector', /evaluate/]
  ];
  const subjects = cases.map(([label, selector]) => ({label, locator: page.locator(selector)}));
  await assert.rejects(capture('refused', [{label: 'present', locator: page.locator('#private-selector')}, ...subjects]),
    /refused.*absent.*found 0/);
  assert.equal(screenshot.mock.callCount(), 0);
  assert.deepEqual(session.states, []);
  assert.equal(session.flush.mock.callCount(), 0);
  assert.deepEqual(await readdir(directory), ['refused.subjects.json']);
  const report = await read('refused.subjects.json');
  assert.equal(report.phase, 'before');
  assert.doesNotMatch(JSON.stringify(report), /private-|#center|div section/);
  assert.ok(report.subjects[0].before.hits.matched);
  for (const [label, , reason] of cases)
    assert.match(report.subjects.find(s => s.label === label).before.reason, reason, label);
  assert.equal(await page.evaluate(() => scrollY), 0);
});

test('a shadow sibling covering a subject after the shot leaves only safe diagnostics', async t => {
  const {page, directory, session, capture, read} = await fixture(t, `
    <div id="host"></div><script>
      document.querySelector('#host').attachShadow({mode:'open'}).innerHTML =
        '<button>private-text</button><div hidden style="position:fixed;inset:0;background:white">private-cover</div>';
    </script>`);
  const screenshot = page.screenshot.bind(page);
  page.screenshot = async options => {
    const png = await screenshot(options);
    await page.locator('#host').evaluate(host => {host.shadowRoot.querySelector('div').hidden = false;});
    return png;
  };
  await assert.rejects(capture('lost', [{label: 'action', locator: page.getByText('private-text')}]),
    /lost.*after.*action.*obstructed/);
  assert.deepEqual(session.states, []);
  assert.equal(session.flush.mock.callCount(), 0);
  assert.deepEqual(await readdir(directory), ['lost.subjects.json']);
  const report = await read('lost.subjects.json');
  assert.equal(report.phase, 'after');
  assert.doesNotMatch(JSON.stringify(report), /private-/);
  const [{before, after}] = report.subjects;
  assert.equal(before.hits.matched, before.hits.sampled);
  assert.equal(after.hits.matched, 0);
  assert.ok(after.hits.firstMiss);
});

test('credential refusal precedes even a missing subject diagnostic', async t => {
  const {page, directory, capture} = await fixture(t, '<input type="password" value="private-value">');
  await assert.rejects(capture('login', [{label: 'missing', locator: page.locator('button')}]), /nonempty password/);
  assert.deepEqual(await readdir(directory), []);
});

test('a modal escapes page overflow but still clips content within its own scrollport', async t => {
  const {page, capture} = await fixture(t, `
    <section style="overflow:hidden;width:10px;height:10px">
      <dialog style="width:180px;height:100px;overflow:hidden">
        <button>Text</button><div style="height:120px"></div><button>Hidden</button>
      </dialog>
    </section><script>document.querySelector('dialog').showModal()</script>`);
  const button = name => [{label: 'Choice', locator: page.getByRole('button', {name})}];
  await capture('modal', button('Text'));
  await assert.rejects(capture('clipped', button('Hidden')), /clipped by ancestor/);
});

test('a still visible subject cannot change position or value during capture', async t => {
  const {page, directory, capture, read} = await fixture(t, '<input value="private-before">');
  const screenshot = page.screenshot.bind(page);
  const input = page.locator('input');
  const subjects = [{label: 'Selection', locator: input, expectedValue: 'private-before'}];
  for (const [id, reason] of [['moved', /subject moved/], ['changed', /unexpected control value/]]) {
    page.screenshot = async options => {
      const png = await screenshot(options);
      if (id === 'moved') await input.evaluate(el => {el.style.marginLeft = '10px';});
      else await input.fill('private-after');
      return png;
    };
    await assert.rejects(capture(id, subjects), reason);
    const report = await read(id + '.subjects.json');
    assert.equal(report.phase, 'after');
    assert.doesNotMatch(JSON.stringify(report), /private/);
  }
  assert.deepEqual((await readdir(directory)).sort(), ['changed.subjects.json', 'moved.subjects.json']);
});

test('a fixed picker escapes the underlying overflow, unless a transform contains it', async t => {
  const {page, capture} = await fixture(t, `
    <section style="overflow:hidden;width:150px;height:30px">
      <input type="search" style="position:fixed;top:50px;width:120px">
    </section>`);
  const subjects = [{label:'Search', locator:page.getByRole('searchbox')}];
  await capture('fixed', subjects);
  await page.locator('section').evaluate(node => {node.style.transform = 'translateX(0)';});
  await assert.rejects(capture('contained', subjects), /clipped by ancestor/);
});
