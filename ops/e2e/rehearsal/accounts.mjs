// Keycloak administration and sign-in for the rehearsals. Disposable stacks only.
import { env } from 'node:process';
import { signIn } from '../keycloak-session.mjs';
import { call, enc, USER_SERVER } from '../rest/lib.mjs';

export const KEYCLOAK = env.CEDAR_KEYCLOAK_BASE ?? 'http://127.0.0.1:8080';
export const REALM = env.CEDAR_KEYCLOAK_REALM ?? 'CEDAR';

/** A client of Keycloak's Admin API, signed in as the installation's master administrator. */
export async function keycloakAdmin() {
  const username = env.CEDAR_KEYCLOAK_ADMIN_USER ?? 'administrator';
  const password = env.CEDAR_KEYCLOAK_ADMIN_PASSWORD;
  if (!password) throw new Error('CEDAR_KEYCLOAK_ADMIN_PASSWORD is required');
  const token = () => signIn({ keycloak: KEYCLOAK, realm: 'master', username, password, client: 'admin-cli' });
  let access = await token();
  let issued = Date.now();

  async function request(method, path, body) {
    // The master realm's tokens last one minute.
    if (Date.now() - issued > 30_000) { access = await token(); issued = Date.now(); }
    const response = await fetch(`${KEYCLOAK}/admin/realms${path}`, {
      method,
      headers: { Authorization: `Bearer ${access}`, ...(body === undefined ? {} : { 'Content-Type': 'application/json' }) },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(60_000),
    });
    const text = await response.text();
    if (!response.ok) throw new Error(`Keycloak refused ${method} ${path}: ${response.status} ${text.slice(0, 300)}`);
    return { location: response.headers.get('location'), body: text ? JSON.parse(text) : undefined };
  }

  return {
    request,
    /** A token's roles are fixed when it is issued, so a realm created since needs a new one. */
    async renew() { access = await token(); issued = Date.now(); },
    async createUser({ username: login, password: secret, firstName = 'Rehearsal', lastName = login, realm = REALM }) {
      const made = await request('POST', `/${realm}/users`, {
        username: login, email: login, emailVerified: true, enabled: true, firstName, lastName,
        credentials: [{ type: 'password', value: secret, temporary: false }],
      });
      return made.location.split('/').at(-1);
    },
    /** Each account with its credential records, without the secrets Keycloak never returns. */
    async accounts(realm = REALM) {
      const { body: users } = await request('GET', `/${realm}/users?max=10000`);
      return Promise.all(users.map(async ({ id, username, email, enabled }) => ({ id, username, email, enabled,
        credentials: (await request('GET', `/${realm}/users/${id}/credentials`)).body
          .map(c => ({ id: c.id, type: c.type, createdDate: c.createdDate })),
        links: (await request('GET', `/${realm}/users/${id}/federated-identity`)).body })))
        .then(all => all.sort((a, b) => a.id.localeCompare(b.id)));
    },
  };
}

/** Signs in with a password through the realm's test client and reads the CEDAR profile it created. */
export async function signInAs({ username, password }) {
  const auth = await signIn({ keycloak: KEYCLOAK, realm: REALM, username, password });
  const { sub } = JSON.parse(Buffer.from(auth.split('.')[1], 'base64url').toString());
  for (let attempt = 0; ; attempt++) {
    const read = await call(auth, 'GET', `/users/${enc(sub)}`, undefined, { base: USER_SERVER });
    if (read.status === 200 && read.body?.homeFolderId) return { auth, profile: read.body };
    if (attempt === 20) throw new Error(`no CEDAR profile for ${username}: ${read.status}`);
    await new Promise(resolve => setTimeout(resolve, 1000));
  }
}
