// Browser smoke for the two Angular applications the other smokes never open.
//
// The credential-free cache smoke proves the origins answer, and the full
// journey drives the workbench and OpenView. Monitoring and Bridging sit behind
// Keycloak with nothing driving them, so a framework upgrade could blank either
// one and every gate would stay green: Angular 22 did exactly that to OpenView,
// building clean and then dying at bootstrap with an injector error.
//
// This opens each application as a real user and waits for content only its own
// components can produce, then fails on the console errors that mean a broken
// application rather than a noisy one.
//
//   cedarcli native status        # the stack has to be up
//   npm run smoke:frontend-app
//
// Every Monitoring page needs the MONITOR_READ capability, which the ordinary
// test users lack. Monitoring's dashboard is therefore opened as the local
// Monitor test account that the frontend runbook describes, read from
// CEDAR_PERF_MONITOR_LOGIN and _PASSWORD or from its secrets file under
// $CEDAR_HOME/.cedar/secrets. The ordinary test user then checks that Monitoring
// refuses it with its own no-access page. Bridging is opened as that user.
// Each account signs in through a browser context of its own.
//
// Override the origins with CEDAR_MONITORING_BASE and CEDAR_BRIDGING_BASE, the
// ordinary user with CEDAR_FRONTEND_local_USER1_LOGIN and _PASSWORD, and set
// HEADED=1 to watch it.

import { chromium } from 'playwright';
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as S from './selectors.mjs';

process.env.NODE_TLS_REJECT_UNAUTHORIZED = '0';

const host = process.env.CEDAR_HOST ?? 'metadatacenter.orgx';
const withoutTrailingSlash = value => value.replace(/\/$/, '');

const ordinaryUser = {
  user: process.env.CEDAR_FRONTEND_local_USER1_LOGIN ?? 'test1@test.com',
  password: process.env.CEDAR_FRONTEND_local_USER1_PASSWORD ?? 'test1',
};
const headed = !!process.env.HEADED;

// The account Monitoring's dashboard is opened as, or the reason there is none.
function monitorAccount() {
  const user = process.env.CEDAR_PERF_MONITOR_LOGIN;
  const password = process.env.CEDAR_PERF_MONITOR_PASSWORD;
  if (user && password) return { user, password };
  const home = process.env.CEDAR_HOME ?? fileURLToPath(new URL('../../../', import.meta.url));
  const dockerMode = Boolean(process.env.CEDAR_DOCKER_MODE)
    || existsSync(join(home, '.cedar', 'docker-deployment.json'));
  const file = join(home, '.cedar/secrets', dockerMode ? 'frontend-perf-monitor-docker.json' : 'frontend-perf-monitor.json');
  try {
    const stored = JSON.parse(readFileSync(file, 'utf8'));
    if (typeof stored.username === 'string' && typeof stored.password === 'string')
      return { user: stored.username, password: stored.password };
    return { missing: `${file} holds no username and password` };
  } catch (error) {
    return { missing: error.code === 'ENOENT'
      ? `no Monitor test account: set CEDAR_PERF_MONITOR_LOGIN and _PASSWORD, or create ${file} as the frontend runbook describes`
      : `${file} cannot be read: ${error.message}` };
  }
}

const applications = [
  {
    name: 'Monitoring',
    base: withoutTrailingSlash(process.env.CEDAR_MONITORING_BASE ?? `https://monitoring.${host}`),
    // The dashboard's Material cards, one per monitoring page.
    marker: 'Health Checks',
    account: monitorAccount(),
    // An account without MONITOR_READ reaches this page instead of the dashboard.
    deniedTo: ordinaryUser,
  },
  {
    name: 'Bridging',
    base: withoutTrailingSlash(process.env.CEDAR_BRIDGING_BASE ?? `https://bridging.${host}`),
    // Bridging's landing card, which explains that the flow starts in CEDAR.
    marker: 'Create Datacite DOI',
    // The landing page must not download the editor; the DOI browser journey proves its later load.
    deferredCustomElement: 'cedar-embeddable-editor',
    account: ordinaryUser,
  },
];

// A console error naming one of these is the application failing to run, not a
// page being noisy. NG0201 is the injector error that blanked OpenView.
const FATAL = /NG0\d{3}|NullInjector|is not a known element|TypeError|ReferenceError|Cannot read propert/;

const failures = [];
const fail = message => {
  failures.push(message);
  console.error(`  FAIL  ${message}`);
};
const ok = what => console.log(`  ok  ${what}`);

// Opens the application and signs in as the account if Keycloak asks. False when neither the sign-in
// form nor `arrived` appeared, which is a failure already reported.
async function signIn(page, app, account, arrived) {
  await page.goto(app.base, { waitUntil: 'domcontentloaded' });
  const loginForm = page.locator(S.KC_USERNAME).first();
  const seen = await Promise.race([
    loginForm.waitFor({ state: 'visible', timeout: 30_000 }).then(() => 'login').catch(() => null),
    arrived.waitFor({ state: 'visible', timeout: 30_000 }).then(() => 'rendered').catch(() => null),
  ]);
  if (seen === 'login') {
    await loginForm.fill(account.user);
    await page.locator(S.KC_PASSWORD).first().fill(account.password);
    await page.locator(S.KC_SUBMIT).first().click();
    return true;
  }
  if (seen === 'rendered') return true;
  fail(`${app.name}: neither the Keycloak form nor the application appeared at ${app.base}`);
  return false;
}

async function openApplication(page, app, account) {
  const consoleErrors = [];
  page.on('console', message => {
    if (message.type() === 'error') consoleErrors.push(message.text());
  });
  page.on('pageerror', error => consoleErrors.push(String(error)));

  // A Material card title, which is a div rather than a heading, so it is
  // addressed by element and text rather than by role.
  const marker = page.locator('mat-card-title', { hasText: app.marker });
  if (!await signIn(page, app, account, marker.first())) return;

  try {
    await marker.first().waitFor({ state: 'visible', timeout: 60_000 });
  } catch {
    fail(`${app.name}: never rendered a ${JSON.stringify(app.marker)} card`);
    return;
  }
  ok(`${app.name} renders its ${JSON.stringify(app.marker)} card for a signed-in user`);
  // A card title is a heading below the page title, so it takes the shared large size at medium weight.
  const heading = await marker.first().evaluate(element => {
    const root = getComputedStyle(document.documentElement);
    const title = getComputedStyle(element);
    return {size: title.fontSize, weight: title.fontWeight,
      tokenSize: root.getPropertyValue('--cedar-font-size-large').trim(),
      tokenWeight: root.getPropertyValue('--cedar-font-weight-medium').trim()};
  });
  if (!heading.tokenSize || !heading.tokenWeight) {
    fail(`${app.name}: the page does not define the shared design tokens`);
  } else if (heading.size !== heading.tokenSize || heading.weight !== heading.tokenWeight) {
    fail(`${app.name}: card headings are ${heading.size} at weight ${heading.weight}, not the shared ` +
      `large size ${heading.tokenSize} at medium weight ${heading.tokenWeight}`);
  } else {
    ok(`${app.name} titles its cards in the shared large size at medium weight`);
  }

  if (await page.locator('app-header').count() === 0) {
    fail(`${app.name}: rendered its dashboard without its own header`);
  } else {
    ok(`${app.name} draws its header`);
  }

  const icons = await page.locator('mat-icon').evaluateAll(elements => elements.map(element => {
    const svg = element.querySelector('svg');
    const box = element.getBoundingClientRect();
    return {shared: element.classList.contains('cedar-icon'), svg: !!svg,
      viewBox: svg?.getAttribute('viewBox'), stroke: svg?.getAttribute('stroke-width'),
      width: box.width, height: box.height, text: element.textContent.trim()};
  }));
  if (!icons.length || icons.some(icon => !icon.shared || !icon.svg || icon.text ||
      icon.viewBox !== '0 0 24 24' || icon.stroke !== '2' || icon.width !== icon.height)) {
    fail(`${app.name}: icons must render shared, square SVGs without font ligatures`);
  } else {
    ok(`${app.name} renders ${icons.length} shared SVG icons`);
  }
  if (process.env.CEDAR_ICON_SCREENSHOTS) {
    await page.screenshot({path: `${process.env.CEDAR_ICON_SCREENSHOTS}/${app.name.toLowerCase()}-icons.png`, fullPage: true});
  }

  const home = page.getByRole('button', {name: 'Home', exact: true});
  await page.keyboard.press('Tab');
  await home.focus();
  const focus = await home.evaluate(element => getComputedStyle(element).outlineColor);
  if (focus !== 'rgb(255, 255, 255)') fail(`${app.name}: keyboard focus must contrast with the primary header`);
  else ok(`${app.name} preserves visible keyboard focus on its shared primary header`);

  if (app.deferredCustomElement) {
    const registered = await page.evaluate(
      name => !!customElements.get(name), app.deferredCustomElement);
    if (!registered) {
      ok(`${app.name} defers <${app.deferredCustomElement}> until the form opens`);
    } else {
      fail(`${app.name}: the landing page loaded <${app.deferredCustomElement}> unnecessarily`);
    }
  }

  const fatal = consoleErrors.filter(text => FATAL.test(text));
  const noise = consoleErrors.filter(text => !FATAL.test(text));
  if (fatal.length > 0) {
    fail(`${app.name}: ${fatal.length} console error(s) the application cannot run through`);
    for (const text of fatal.slice(0, 5)) console.error(`        ${text.split('\n')[0]}`);
  } else {
    ok(`${app.name} reaches its dashboard with no fatal console error`);
  }
  for (const text of noise.slice(0, 3)) console.log(`  note: ${app.name}: ${text.split('\n')[0]}`);
}

// An account without the application's capability must reach the application's own no-access page,
// never its dashboard.
async function openDenied(page, app, account) {
  const denial = page.locator('app-no-access');
  if (!await signIn(page, app, account, denial)) return;
  try {
    await denial.waitFor({ state: 'visible', timeout: 60_000 });
  } catch {
    fail(`${app.name}: never showed its no-access page to ${account.user}`);
    return;
  }
  if (await page.locator('mat-card-title', { hasText: app.marker }).count() > 0) {
    fail(`${app.name}: showed its dashboard to ${account.user}, which lacks the capability`);
  } else {
    ok(`${app.name} refuses ${account.user} with its own no-access page`);
  }
}

const browser = await chromium.launch({ headless: !headed });

// Each account signs in through a context of its own, so no session carries over between them.
async function inContext(run) {
  const context = await browser.newContext({
    ignoreHTTPSErrors: true,
    viewport: { width: 1280, height: 900 },
  });
  // The workbench's livereload socket is not part of this contract.
  await context.route('**://*:35729/**', route => route.abort());
  try {
    await run(await context.newPage());
  } finally {
    await context.close();
  }
}

try {
  for (const app of applications) {
    console.log(`\n${app.name} — ${app.base}`);
    if (app.account.missing) fail(`${app.name}: ${app.account.missing}`);
    else await inContext(page => openApplication(page, app, app.account));
    if (app.deniedTo) await inContext(page => openDenied(page, app, app.deniedTo));
  }
} finally {
  await browser.close();
}

console.log('');
if (failures.length > 0) {
  console.error(`FAIL: ${failures.length} problem(s) in the Monitoring and Bridging applications`);
  process.exit(1);
}
console.log('PASS: Monitoring and Bridging both sign in and render their own dashboards');
