import assert from 'node:assert/strict';
import { randomBytes } from 'node:crypto';
import { mkdirSync, readFileSync, writeFileSync, chmodSync, existsSync } from 'node:fs';
import { join } from 'node:path';
import { withAuthentication } from '../../auth-activity.mjs';
import { TEST_CLIENT, signIn } from '../../keycloak-session.mjs';

// One reusable local test identity, like test1/test2. Its credentials are never part of a report.
// Do not reset the password of an existing account unless our private receipt owns that identity.
export async function observerIdentity({ env = process.env, fetchImpl = fetch, authenticate = withAuthentication } = {}) {
  assert.ok(env.CEDAR_HOME, 'CEDAR_HOME is required for protected identity storage');
  const dockerMode = Boolean(env.CEDAR_DOCKER_MODE)
    || existsSync(join(env.CEDAR_HOME, '.cedar', 'docker-deployment.json'));
  const keycloakHost = dockerMode ? '127.0.0.1' : (env.CEDAR_KEYCLOAK_HOST ?? '127.0.0.1');
  const keycloak = env.CEDAR_KEYCLOAK_BASE ?? `http://${keycloakHost}:${env.CEDAR_KEYCLOAK_HTTP_PORT ?? '8080'}`;
  const userBase = env.CEDAR_USER_BASE ?? `https://user.${env.CEDAR_HOST ?? 'metadatacenter.orgx'}`;
  const realm = env.CEDAR_KEYCLOAK_REALM ?? 'CEDAR';
  for (const base of [keycloak, userBase]) {
    const host = new URL(base).hostname;
    assert.ok(['localhost', '127.0.0.1', '[::1]', 'metadatacenter.orgx'].includes(host) || host.endsWith('.metadatacenter.orgx'),
      'Automatic search-test identity provisioning is local-only');
  }
  const directory = join(env.CEDAR_HOME, '.cedar', 'test-identities');
  mkdirSync(directory, { recursive: true, mode: 0o700 });
  const path = join(directory, dockerMode ? 'search-observer-docker.json' : 'search-observer.json');
  let receipt = existsSync(path) ? JSON.parse(readFileSync(path, 'utf8')) : null;
  if (receipt) {
    assert.equal(receipt.realm, realm, 'Observer receipt belongs to another realm');
    assert.equal(receipt.keycloak, keycloak, 'Observer receipt belongs to another Keycloak deployment');
  }
  const save = () => { writeFileSync(path, JSON.stringify(receipt), { mode: 0o600 }); chmodSync(path, 0o600); };
  const send = async (url, options = {}) => {
    const response = await fetchImpl(url, { ...options, signal: AbortSignal.timeout(30000) });
    assert.ok(response.ok, `Search-test identity request failed with HTTP ${response.status}`);
    return response;
  };
  const token = async (realmName, client, username, password) => {
    const response = await send(`${keycloak}/realms/${realmName}/protocol/openid-connect/token`, { method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams({ grant_type: 'password', client_id: client, username, password }) });
    return (await response.json()).access_token;
  };
  return authenticate('search observer identity', async () => {
    if (!receipt?.ready) {
      assert.ok(env.CEDAR_KEYCLOAK_ADMIN_USER && env.CEDAR_KEYCLOAK_ADMIN_PASSWORD,
        'Local Keycloak administrator credentials are required to provision the search observer');
      const admin = await token('master', 'admin-cli', env.CEDAR_KEYCLOAK_ADMIN_USER, env.CEDAR_KEYCLOAK_ADMIN_PASSWORD);
      const request = (method, suffix, body) => send(`${keycloak}/admin/realms/${realm}${suffix}`, {
        method, headers: { Authorization: `Bearer ${admin}`, ...(body === undefined ? {} : { 'Content-Type': 'application/json' }) },
        ...(body === undefined ? {} : { body: JSON.stringify(body) }),
      });
      const username = 'cedar-search-observer@test.com';
      const users = await (await request('GET', `/users?username=${encodeURIComponent(username)}&exact=true`)).json();
      let user = users.find(item => item.username === username);
      if (user) assert.equal(receipt?.subject, user.id, 'An existing observer account is not owned by this test receipt; refusing to alter it');
      else {
        assert.ok(!receipt?.subject, 'The recorded observer identity disappeared; refusing to replace it silently');
        receipt ??= { username, password: randomBytes(32).toString('base64url'), realm, keycloak };
        save();
        const response = await request('POST', '/users', { username, email: username, firstName: 'Search', lastName: 'Observer', enabled: true, emailVerified: true });
        const subject = response.headers.get('location')?.split('/').at(-1);
        assert.ok(subject, 'Observer create omitted its identity; inspect the retained receipt before retrying');
        receipt.subject = subject; save(); user = { id: subject };
      }
      const role = await (await request('GET', '/roles/normal')).json();
      await request('POST', `/users/${user.id}/role-mappings/realm`, [role]);
      await request('PUT', `/users/${user.id}/reset-password`, { type: 'password', value: receipt.password, temporary: false });
      receipt.ready = true; save();
    }
    assert.equal(receipt.realm, realm, 'Observer receipt belongs to another realm');
    assert.equal(receipt.keycloak, keycloak, 'Observer receipt belongs to another Keycloak deployment');
    const auth = await signIn({ keycloak, realm, username: receipt.username, password: receipt.password,
      client: env.CEDAR_KEYCLOAK_CLIENT ?? TEST_CLIENT, fetchImpl });
    const subject = JSON.parse(Buffer.from(auth.split('.')[1], 'base64url').toString()).sub;
    assert.equal(subject, receipt.subject);
    for (let attempt = 0; attempt < 20; attempt++) {
      const response = await fetchImpl(`${userBase}/users/${subject}`, { headers: { Authorization: `Bearer ${auth}` }, signal: AbortSignal.timeout(30000) });
      if (response.ok) {
        const profile = await response.json();
        if (profile.homeFolderId) return { auth, profile };
      }
      await new Promise(resolve => setTimeout(resolve, 500));
    }
    throw new Error('Search observer login did not provision its CEDAR profile');
  });
}
