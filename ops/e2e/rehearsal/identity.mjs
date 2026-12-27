#!/usr/bin/env node
// Sign-in on a disposable stack: issuers, sessions, an external identity provider and the pages.
//
//   node rehearsal/identity.mjs --output reports/identity [--only issuers]
//   node rehearsal/identity.mjs --output reports/identity --only sessions --state state.json
//
// The external provider is a second realm of the same Keycloak, joined to CEDAR's as an OpenID
// Connect provider. With --state, the account the seed created signs in as well.
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { parseArgs } from 'node:util';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';
import { compareImages, decodePng } from '../../testing/review-visual-baselines.mjs';
import { pageDifference } from './compare.mjs';
import { actors, call, check, checkStatus, enc, HOST, RUN, suite, summary, USER_SERVER } from '../rest/lib.mjs';
import { KEYCLOAK, keycloakAdmin, REALM, signInAs } from './accounts.mjs';
import { foreignToken, issuerChecks } from './issuers.mjs';

const AREAS = ['issuers', 'sessions', 'broker', 'pages'];
const { values: options } = parseArgs({ options: {
  output: { type: 'string' }, only: { type: 'string', multiple: true }, state: { type: 'string' },
} });
if (!options.output) throw new Error('--output is required');
const areas = options.only ?? AREAS;
for (const area of areas) if (!AREAS.includes(area)) throw new Error(`unknown area ${area}`);
mkdirSync(options.output, { recursive: true });

const WORKSPACE = `https://workspace.${HOST}`;
const MONITORING = `https://monitoring.${HOST}`;
const AUTH = `https://auth.${HOST}`;
const BASELINES = fileURLToPath(new URL('./baselines/', import.meta.url));

const run = RUN.toLowerCase();
const keycloak = await keycloakAdmin();
const browser = await chromium.launch();
const claimsOf = token => JSON.parse(Buffer.from(token.split('.')[1], 'base64url'));

/** A browser with an empty cookie jar, and the tokens Keycloak hands to the pages it opens. */
async function visitor(viewport = { width: 1440, height: 1000 }) {
  const context = await browser.newContext({ ignoreHTTPSErrors: true, viewport, reducedMotion: 'reduce' });
  context.setDefaultTimeout(60_000);
  const issued = [];
  context.on('response', async response => {
    if (!response.url().endsWith(`/realms/${REALM}/protocol/openid-connect/token`) || response.status() !== 200) return;
    const body = await response.json().catch(() => null);
    if (body?.access_token) issued.push({ ...body, client: claimsOf(body.access_token).azp });
  });
  const tokenFor = async client => {
    for (let waited = 0; waited < 60; waited++) {
      const found = issued.findLast(entry => entry.client === client);
      if (found) return found;
      await new Promise(resolve => setTimeout(resolve, 500));
    }
    throw new Error(`no token was issued to ${client}`);
  };
  return { context, tokenFor };
}

const refresh = (client, token) => fetch(`${KEYCLOAK}/realms/${REALM}/protocol/openid-connect/token`, {
  method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
  body: new URLSearchParams({ client_id: client, grant_type: 'refresh_token', refresh_token: token }),
});

async function password(page, { username, password: secret }) {
  await page.locator('#username').fill(username);
  await page.locator('#password').fill(secret);
  await page.locator('#kc-login').click();
}

/** Sign in, renew, move to a second application, sign out. `enter` completes the sign-in page. */
async function session(who, enter) {
  const { context, tokenFor } = await visitor();
  try {
    const page = await context.newPage();
    await page.goto(WORKSPACE);
    await page.locator('#username').waitFor();
    await enter(page);
    await page.locator('.destinations').waitFor();
    const client = 'cedar-angular-app';
    const first = await tokenFor(client);
    const claims = claimsOf(first.access_token);
    check(claims.iss === `${AUTH}/realms/${REALM}`, `${who}: signs in to Workspace`, `issuer ${claims.iss}`);

    const me = await call(first.access_token, 'GET', '/users/me', undefined, { base: USER_SERVER });
    check(me.status === 200 && me.body['@id']?.endsWith(claims.sub) && me.body.homeFolderId, `${who}: has a CEDAR profile with a home folder`,
      `${me.status} ${JSON.stringify(me.body)?.slice(0, 200)}`);

    const renewed = await refresh(client, first.refresh_token);
    const next = renewed.ok ? await renewed.json() : null;
    check(next && claimsOf(next.access_token).sub === claims.sub && claimsOf(next.access_token).sid === claims.sid
      && next.access_token !== first.access_token, `${who}: renews its token in the same session`, `${renewed.status}`);
    if (next) checkStatus(await call(next.access_token, 'GET', '/search?q=a&limit=1'), 200, `${who}: the renewed token is accepted`);

    const second = await context.newPage();
    await second.goto(MONITORING);
    const other = claimsOf((await tokenFor('cedar-frontend-monitoring')).access_token);
    check(other.sub === claims.sub && other.sid === claims.sid && await second.locator('#password').count() === 0,
      `${who}: Monitoring opens without another sign-in`, `session ${other.sid} instead of ${claims.sid}`);

    await page.locator('summary[aria-label="User menu"]').click();
    await page.getByRole('link', { name: 'Logout', exact: true }).click();
    await page.locator('#username').waitFor();
    check(true, `${who}: signs out to the sign-in page`);
    const late = await refresh(client, (next ?? first).refresh_token);
    check(late.status === 400, `${who}: a token cannot be renewed after sign-out`, `expected 400, got ${late.status}`);
    await second.goto(MONITORING);
    await second.locator('#username').waitFor();
    check(true, `${who}: sign-out reaches Monitoring too`);
    return { sub: claims.sub, profile: me.body };
  } finally {
    await context.close();
  }
}

async function sessions() {
  suite('identity: sessions of a password account');
  await session('an account of the realm', page => password(page, {
    username: process.env.CEDAR_FRONTEND_local_USER1_LOGIN || 'test1@test.com', password: process.env.CEDAR_FRONTEND_local_USER1_PASSWORD || 'test1' }));

  const account = { username: `registered-${run}@test.com`, password: `registered-${run}` };
  const joined = await session('a new registration', async page => {
    await page.locator('#kc-registration a').click();
    await page.locator('#firstName').fill('Registered');
    await page.locator('#lastName').fill(run);
    await page.locator('#email').fill(account.username);
    await page.locator('#password').fill(account.password);
    await page.locator('#password-confirm').fill(account.password);
    await page.locator('#kc-register-form [type=submit]').click();
  });
  const again = await session('the same person later', page => password(page, account));
  check(again.sub === joined.sub && again.profile.homeFolderId === joined.profile.homeFolderId,
    'a returning person keeps their account and home folder', `${again.sub} instead of ${joined.sub}`);

  // Home folders are siblings named after their owners, so a second person of one name needs a name of their own.
  const namesake = { username: `namesake-${run}@test.com`, password: `namesake-${run}`, firstName: 'Registered', lastName: run };
  await keycloak.createUser(namesake);
  const second = await signInAs(namesake).catch(error => ({ error }));
  const home = second.error ? null : await call(second.auth, 'GET', `/folders/${enc(second.profile.homeFolderId)}`);
  check(home?.status === 200 && home.body['schema:name'] === `Registered ${run} (2)`,
    'a second person of the same name gets a home folder', second.error?.message ?? `${home.status} ${home.body?.['schema:name']}`);

  if (options.state) {
    const state = JSON.parse(readFileSync(options.state, 'utf8'));
    const seeded = await session('an account from before the upgrade', page => password(page, state.joined));
    check(seeded.profile['@id'] === state.users.user3.id && seeded.profile.homeFolderId === state.users.user3.homeFolderId,
      'an account from before the upgrade keeps its home folder', JSON.stringify(seeded.profile).slice(0, 200));
  }
}

const external = { realm: `external-${run}`, client: 'cedar', secret: `secret-${run}`, alias: 'rehearsal',
  username: `external-${run}@example.org`, password: `external-${run}` };

async function createExternalProvider() {
  await keycloak.request('POST', '', {
    realm: external.realm, enabled: true, sslRequired: 'external',
    users: [{ username: external.username, email: external.username, emailVerified: true, enabled: true, firstName: 'External', lastName: run,
      credentials: [{ type: 'password', value: external.password, temporary: false }] }],
    clients: [
      { clientId: external.client, secret: external.secret, publicClient: false, standardFlowEnabled: true,
        redirectUris: [`${AUTH}/realms/${REALM}/broker/${external.alias}/endpoint*`], attributes: { 'post.logout.redirect.uris': '+' } },
      { clientId: 'direct', publicClient: true, standardFlowEnabled: false, directAccessGrantsEnabled: true },
    ],
  });
  await keycloak.renew();
}

async function broker() {
  suite('identity: an external identity provider');
  // Browsers reach the provider by its public name. Keycloak calls itself from inside its container.
  const at = base => `${base}/realms/${external.realm}/protocol/openid-connect`;
  const inside = `http://localhost:${process.env.CEDAR_KEYCLOAK_HTTP_PORT ?? 8080}`;
  await keycloak.request('POST', `/${REALM}/identity-provider/instances`, {
    alias: external.alias, displayName: 'External', providerId: 'oidc', enabled: true, trustEmail: true, storeToken: false,
    config: { clientId: external.client, clientSecret: external.secret, clientAuthMethod: 'client_secret_post', defaultScope: 'openid email profile',
      issuer: `${AUTH}/realms/${external.realm}`, authorizationUrl: `${at(AUTH)}/auth`, logoutUrl: `${at(AUTH)}/logout`,
      tokenUrl: `${at(inside)}/token`, jwksUrl: `${at(inside)}/certs`, useJwksUrl: 'true', validateSignature: 'true',
      disableUserInfo: 'true', syncMode: 'IMPORT', pkceEnabled: 'true', pkceMethod: 'S256' },
  });
  try {
    const enter = async page => {
      await page.locator(`#social-${external.alias}`).click();
      await page.waitForURL(url => url.pathname.includes(`/realms/${external.realm}/`));
      await password(page, external);
    };
    const first = await session('an external account', enter);
    const { body: links } = await keycloak.request('GET', `/${REALM}/users/${first.sub}/federated-identity`);
    check(links.length === 1 && links[0].identityProvider === external.alias, 'the account is linked to its provider', JSON.stringify(links));
    // The provider's page has to appear again, which shows that signing out ended that session as well.
    const again = await session('the same external account later', enter);
    check(again.sub === first.sub && again.profile.homeFolderId === first.profile.homeFolderId,
      'a returning external person keeps their account and home folder', `${again.sub} instead of ${first.sub}`);

    const address = (process.env.CEDAR_FRONTEND_local_USER2_LOGIN || 'test2@test.com');
    const { body: before } = await keycloak.request('GET', `/${REALM}/users?email=${encodeURIComponent(address)}&exact=true`);
    await keycloak.request('POST', `/${external.realm}/users`, { username: address, email: address, emailVerified: true, enabled: true,
      firstName: 'Claims', lastName: 'Another', credentials: [{ type: 'password', value: external.password, temporary: false }] });
    const { context } = await visitor();
    try {
      const page = await context.newPage();
      await page.goto(WORKSPACE);
      await page.locator(`#social-${external.alias}`).click();
      await page.waitForURL(url => url.pathname.includes(`/realms/${external.realm}/`));
      await password(page, { username: address, password: external.password });
      await page.waitForURL(url => url.pathname.includes(`/realms/${REALM}/`));
      await page.waitForLoadState('networkidle');
      const { body: joined } = await keycloak.request('GET', `/${REALM}/users/${before[0].id}/federated-identity`);
      check(joined.length === 0 && await page.locator('.destinations').count() === 0,
        'an external account cannot take over a CEDAR account by its address', `linked: ${JSON.stringify(joined)}`);
    } finally { await context.close(); }
  } finally {
    await keycloak.request('DELETE', `/${REALM}/identity-provider/instances/${external.alias}`);
  }
}

/** The four states a person meets before they are signed in, at the widths of a desktop and a phone. */
async function pages() {
  suite('identity: sign-in and registration pages');
  for (const [size, viewport] of Object.entries({ desktop: { width: 1440, height: 1000 }, phone: { width: 375, height: 667 } })) {
    const { context } = await visitor(viewport);
    const page = await context.newPage();
    const compare = async name => {
      await page.waitForLoadState('networkidle');
      await page.evaluate(() => { document.activeElement?.blur(); return document.fonts.ready; });
      const file = `${name}-${size}.png`;
      const image = await page.screenshot({ path: join(options.output, file), fullPage: true, animations: 'disabled', caret: 'hide' });
      if (!check(existsSync(join(BASELINES, file)), `${name} (${size}): has an approved baseline`, `none at rehearsal/baselines/${file}`)) return;
      const difference = pageDifference(compareImages(decodePng(readFileSync(join(BASELINES, file))), decodePng(image)));
      check(difference === null, `${name} (${size}): matches its baseline`, difference);
    };
    await page.goto(WORKSPACE);
    await page.locator('#username').waitFor();
    await compare('login');
    await password(page, { username: 'nobody@test.com', password: 'not a password' });
    await page.locator('.kc-feedback-text, .alert-error, #input-error').first().waitFor();
    await compare('login-refused');
    await page.locator('#kc-registration a').click();
    await page.locator('#kc-register-form').waitFor();
    await compare('register');
    await page.locator('#kc-register-form [type=submit]').click();
    await page.locator('#input-error-email').waitFor();
    await compare('register-refused');
    await context.close();
  }
}

const failures = [];
const attempt = async (name, action) => {
  if (!areas.includes(name)) return;
  try { await action(); } catch (error) {
    failures.push(name);
    check(false, `${name}: runs to the end`, error.stack?.split('\n').slice(0, 6).join('\n      '));
  }
};
try {
  if (areas.includes('issuers') || areas.includes('broker')) await createExternalProvider();
  await attempt('issuers', async () => {
    const { user1 } = await actors();
    await issuerChecks({ keycloak, auth: user1.auth, foreign: await foreignToken({ ...external, client: 'direct' }) });
  });
  // The pages are captured before a provider is added, since a provider adds a button to them.
  await attempt('pages', pages);
  await attempt('sessions', sessions);
  await attempt('broker', broker);
} finally {
  await browser.close();
  if (areas.includes('issuers') || areas.includes('broker')) await keycloak.request('DELETE', `/${external.realm}`);
}
const result = summary();
writeFileSync(join(options.output, 'results.json'), `${JSON.stringify(result, null, 1)}\n`);
console.log(`\n${result.failed ? 'FAIL' : 'PASS'}: ${result.passed} passed, ${result.failed} failed`);
process.exit(result.failed ? 1 : 0);
