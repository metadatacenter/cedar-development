// Password sign-in for the test scripts.
//
// CEDAR's web client, cedar-angular-app, accepts only the browser's authorization-code flow with
// PKCE. The scripts therefore sign in through cedar-e2e, a client of the development realm that
// accepts a password grant and nothing else. A login there creates the CEDAR user, as a browser
// sign-in does, because the realm marks the client for the CEDAR event listener.
//
// Access tokens last five minutes, and a tier can run for longer. A session therefore renews its
// token shortly before it expires: with the refresh token while Keycloak still holds the session,
// and with the password once it no longer does. Callers keep the token signIn returned and pass it
// to liveToken whenever they send it.

export const TEST_CLIENT = process.env.CEDAR_KEYCLOAK_CLIENT ?? 'cedar-e2e';

/** How long before expiry a token is renewed, so a request never leaves with a token about to lapse. */
export const RENEW_BEFORE_MS = 30_000;

const sessions = new Map();

/** A grant Keycloak refused. The response body is kept, since it names the reason. */
export class KeycloakRefusal extends Error {
  constructor(message, status, body) {
    super(message);
    this.status = status;
    this.body = body;
  }
}

async function grant(session, form) {
  const response = await session.fetchImpl(
    `${session.keycloak}/realms/${session.realm}/protocol/openid-connect/token`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams({ client_id: session.client, ...form }),
      signal: AbortSignal.timeout(30_000),
    });
  const text = await response.text();
  if (!response.ok) {
    const missingClient = /"error"\s*:\s*"(?:invalid_client|unauthorized_client)"/.test(text);
    const hint = missingClient && session.client === 'cedar-e2e'
      ? ' This realm predates the test client: run `cedarcli dev keycloak-realm`.'
      : '';
    throw new KeycloakRefusal(
      `Keycloak refused ${session.username} through ${session.client}: ${response.status} ${text}${hint}`,
      response.status, text);
  }
  const body = JSON.parse(text);
  session.access = body.access_token;
  session.refresh = body.refresh_token;
  session.expiresAt = Number.isFinite(body.expires_in) ? session.now() + body.expires_in * 1000 : Infinity;
  return session.access;
}

function passwordGrant(session) {
  return grant(session, { grant_type: 'password', username: session.username, password: session.password });
}

async function renew(session) {
  if (session.refresh) {
    try {
      return await grant(session, { grant_type: 'refresh_token', refresh_token: session.refresh });
    } catch (error) {
      if (!(error instanceof KeycloakRefusal)) throw error;
    }
  }
  return passwordGrant(session);
}

/**
 * Sign in with a password and return the access token. The token also identifies the session, so
 * liveToken can renew it later.
 */
export async function signIn({ keycloak, realm, username, password, client = TEST_CLIENT,
  fetchImpl = fetch, now = Date.now }) {
  const session = { keycloak, realm, username, password, client, fetchImpl, now };
  const token = await passwordGrant(session);
  sessions.set(token, session);
  return token;
}

/**
 * The current access token for one that signIn returned, renewed when it is about to expire.
 * Any other credential, such as an API key or a deliberately forged token, comes back unchanged.
 */
export async function liveToken(token) {
  const session = sessions.get(token);
  if (!session) return token;
  if (session.now() < session.expiresAt - RENEW_BEFORE_MS) return session.access;
  session.renewal ??= renew(session).finally(() => { session.renewal = undefined; });
  return session.renewal;
}
