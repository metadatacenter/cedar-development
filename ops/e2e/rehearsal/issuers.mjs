// Tokens from another issuer, against every service that accepts a CEDAR sign-in.
//
// A forged token usually fails for its signature. These carry a key the CEDAR realm publishes, so
// the signature is good and only the issuer is wrong. The same token under the right issuer is sent
// first: a service that refused it would make every later refusal meaningless.
import { generateKeyPairSync, randomUUID, sign } from 'node:crypto';
import {
  ARTIFACT_SERVER, BRIDGE, call, check, enc, GROUP_SERVER, HOST, MESSAGING, MONITOR, RESOURCE, suite, TERMINOLOGY, USER_SERVER, WORKER,
} from '../rest/lib.mjs';
import { signIn } from '../keycloak-session.mjs';
import { KEYCLOAK, REALM } from './accounts.mjs';

/** One authenticated read of each service. Its answer to a valid caller may be a refusal, but never 401. */
const READS = [
  ['resource', RESOURCE, '/search?q=a&limit=1'],
  ['user', USER_SERVER, '/users/me'],
  ['group', GROUP_SERVER, '/groups'],
  ['messaging', MESSAGING, '/messages/summary'],
  ['terminology', TERMINOLOGY, '/terminology-report'],
  ['bridge', BRIDGE, `/datacite/doi-form?source_artifact_id=${enc(`https://repo.${HOST}/templates/${randomUUID()}`)}`],
  ['artifact', ARTIFACT_SERVER, `/templates/${enc(`https://repo.${HOST}/templates/${randomUUID()}`)}`],
  ['monitor', MONITOR, '/terminology-report'],
  ['worker', WORKER, '/jobs'],
];

const part = value => Buffer.from(JSON.stringify(value)).toString('base64url');

/** Signs claims as Keycloak does. */
export function signed(claims, { kid, privateKey }) {
  const body = `${part({ alg: 'RS256', typ: 'JWT', kid })}.${part(claims)}`;
  return `${body}.${sign('RSA-SHA256', Buffer.from(body), privateKey).toString('base64url')}`;
}

/** The issuers that must be refused, given the one that is right. Undefined drops the claim. */
export function wrongIssuers(right) {
  const url = new URL(right);
  return {
    'another realm of the same Keycloak': right.replace(/[^/]+$/, 'master'),
    'another host': `https://auth.example.org${url.pathname}`,
    'the same host over HTTP': right.replace(/^https:/, 'http:'),
    'a trailing slash': `${right}/`,
    'a longer realm name': `${right}-other`,
    'no issuer': undefined,
  };
}

export async function issuerChecks({ keycloak, auth, foreign }) {
  suite('identity: tokens from another issuer');
  const keySet = async () => (await (await fetch(`${KEYCLOAK}/realms/${REALM}/protocol/openid-connect/certs`)).json()).keys;
  const known = new Set((await keySet()).map(key => key.kid));
  const { privateKey } = generateKeyPairSync('rsa', { modulusLength: 2048 });
  const { body: realm } = await keycloak.request('GET', `/${REALM}`);
  // Passive, so the realm publishes the key and keeps signing its own tokens with the key it had.
  const component = await keycloak.request('POST', `/${REALM}/components`, {
    name: `rehearsal-${randomUUID()}`, providerId: 'rsa', providerType: 'org.keycloak.keys.KeyProvider', parentId: realm.id,
    config: { privateKey: [privateKey.export({ type: 'pkcs8', format: 'pem' })], enabled: ['true'], active: ['false'],
      priority: ['-100'], algorithm: ['RS256'] },
  });
  try {
    const kid = (await keySet()).map(key => key.kid).find(id => !known.has(id));
    if (!check(kid, 'the realm publishes the extra signing key', 'no new key in the realm key set')) return;
    const claims = JSON.parse(Buffer.from(auth.split('.')[1], 'base64url'));
    const issue = iss => {
      const now = Math.floor(Date.now() / 1000);
      const { iss: _, ...rest } = claims;
      return signed({ ...rest, ...(iss === undefined ? {} : { iss }), iat: now, exp: now + 300, jti: randomUUID() }, { kid, privateKey });
    };
    const read = (token, [, base, path]) => call(token, 'GET', path, undefined, { base });
    // A verifier refetches an unknown key at most once in ten seconds, so the first answer may be stale.
    const accepted = new Set();
    for (let attempt = 0; attempt < 4 && accepted.size < READS.length; attempt++) {
      if (attempt) await new Promise(resolve => setTimeout(resolve, 5000));
      await Promise.all(READS.filter(entry => !accepted.has(entry[0])).map(async entry => {
        const { status } = await read(issue(claims.iss), entry);
        if (status !== 401 && status < 500) accepted.add(entry[0]);
      }));
    }
    for (const entry of READS) {
      if (!check(accepted.has(entry[0]), `${entry[0]}: accepts the realm's issuer under the extra key`, 'the control token was refused')) continue;
      for (const [what, iss] of Object.entries(wrongIssuers(claims.iss))) {
        const answer = await read(issue(iss), entry);
        check(answer.status === 401, `${entry[0]}: refuses ${what}`, `expected 401, got ${answer.status}`);
      }
      const answer = await read(foreign, entry);
      check(answer.status === 401, `${entry[0]}: refuses a genuine token of the external provider`, `expected 401, got ${answer.status}`);
    }
  } finally {
    await keycloak.request('DELETE', `/${REALM}/components/${component.location.split('/').at(-1)}`);
  }
}

/** A real access token issued by a realm other than CEDAR's. */
export const foreignToken = ({ realm, client, username, password }) =>
  signIn({ keycloak: KEYCLOAK, realm, username, password, client });
