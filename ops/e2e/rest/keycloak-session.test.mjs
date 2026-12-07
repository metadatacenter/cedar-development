import assert from 'node:assert/strict';
import test from 'node:test';
import { KeycloakRefusal, RENEW_BEFORE_MS, liveToken, signIn } from '../keycloak-session.mjs';

/** A stand-in Keycloak token endpoint that records each grant and answers from a script of replies. */
function keycloak(replies) {
  const grants = [];
  const fetchImpl = async (url, options) => {
    const form = Object.fromEntries(new URLSearchParams(options.body));
    grants.push({ url, ...form });
    const [status, body] = replies.shift();
    return { ok: status === 200, status, text: async () => JSON.stringify(body) };
  };
  return { grants, fetchImpl };
}

function clock(start = 1_000_000) {
  let time = start;
  return { now: () => time, advance: ms => { time += ms; } };
}

const where = { keycloak: 'http://keycloak.test', realm: 'CEDAR', username: 'test1@test.com', password: 'secret' };

test('signs in through the test client with a password grant', async () => {
  const { grants, fetchImpl } = keycloak([[200, { access_token: 'a1', refresh_token: 'r1', expires_in: 300 }]]);
  const token = await signIn({ ...where, fetchImpl });
  assert.equal(token, 'a1');
  assert.deepEqual(grants, [{ url: 'http://keycloak.test/realms/CEDAR/protocol/openid-connect/token',
    client_id: 'cedar-e2e', grant_type: 'password', username: 'test1@test.com', password: 'secret' }]);
});

test('keeps the token while it has time left, then renews it with the refresh token', async () => {
  const time = clock();
  const { grants, fetchImpl } = keycloak([
    [200, { access_token: 'a1', refresh_token: 'r1', expires_in: 300 }],
    [200, { access_token: 'a2', refresh_token: 'r2', expires_in: 300 }],
  ]);
  const token = await signIn({ ...where, fetchImpl, now: time.now });
  time.advance(300_000 - RENEW_BEFORE_MS - 1);
  assert.equal(await liveToken(token), 'a1');
  time.advance(1);
  assert.equal(await liveToken(token), 'a2');
  assert.deepEqual(grants.map(grant => [grant.grant_type, grant.refresh_token]),
      [['password', undefined], ['refresh_token', 'r1']]);
});

test('signs in again with the password once Keycloak no longer holds the session', async () => {
  const time = clock();
  const { grants, fetchImpl } = keycloak([
    [200, { access_token: 'a1', refresh_token: 'r1', expires_in: 300 }],
    [400, { error: 'invalid_grant', error_description: 'Session not active' }],
    [200, { access_token: 'a3', refresh_token: 'r3', expires_in: 300 }],
  ]);
  const token = await signIn({ ...where, fetchImpl, now: time.now });
  time.advance(300_000);
  assert.equal(await liveToken(token), 'a3');
  assert.deepEqual(grants.map(grant => grant.grant_type), ['password', 'refresh_token', 'password']);
});

test('concurrent requests share one renewal', async () => {
  const time = clock();
  const { grants, fetchImpl } = keycloak([
    [200, { access_token: 'a1', refresh_token: 'r1', expires_in: 300 }],
    [200, { access_token: 'a2', refresh_token: 'r2', expires_in: 300 }],
  ]);
  const token = await signIn({ ...where, fetchImpl, now: time.now });
  time.advance(300_000);
  assert.deepEqual(await Promise.all([liveToken(token), liveToken(token), liveToken(token)]), ['a2', 'a2', 'a2']);
  assert.equal(grants.length, 2);
});

test('a credential it did not issue passes through unchanged', async () => {
  assert.equal(await liveToken('0'.repeat(64)), '0'.repeat(64));
  assert.equal(await liveToken('forged.header.signature'), 'forged.header.signature');
});

test('a token without a lifetime is never renewed', async () => {
  const time = clock();
  const { grants, fetchImpl } = keycloak([[200, { access_token: 'stub-token' }]]);
  const token = await signIn({ ...where, fetchImpl, now: time.now });
  time.advance(10 * 24 * 3600 * 1000);
  assert.equal(await liveToken(token), 'stub-token');
  assert.equal(grants.length, 1);
});

test('a realm without the test client says how to add it', async () => {
  const { fetchImpl } = keycloak([[401, { error: 'invalid_client', error_description: 'Invalid client credentials' }]]);
  await assert.rejects(signIn({ ...where, fetchImpl }), error =>
    error instanceof KeycloakRefusal && error.status === 401 && /cedarcli dev keycloak-realm/.test(error.message));
});

test('a wrong password is reported without the hint', async () => {
  const { fetchImpl } = keycloak([[401, { error: 'invalid_grant', error_description: 'Invalid user credentials' }]]);
  await assert.rejects(signIn({ ...where, fetchImpl }), error =>
    error instanceof KeycloakRefusal && !/cedarcli/.test(error.message) && !error.message.includes('secret'));
});
