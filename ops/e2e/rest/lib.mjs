import { withAuthentication } from "../auth-activity.mjs";
import { categoryRequest } from "../category-tree.mjs";
import { jsonContentType } from "../content-type.js";
import { liveToken, signIn } from "../keycloak-session.mjs";
// Shared harness for the REST-level end-to-end suites.
//
// The suites drive the real stack over HTTP with no browser. Everything they need is here:
// authentication, a request helper, assertions that collect rather than abort, and a teardown
// registry that verifies each deletion instead of trusting a status code.
import { AsyncLocalStorage } from 'node:async_hooks';
import { randomUUID } from 'node:crypto';
import { drainPool } from './scheduler.mjs';
import { env } from 'node:process';
import { existsSync, readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';
import { noteFixture } from '../split-steps.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));

export const HOST = env.CEDAR_HOST ?? 'metadatacenter.orgx';
export const RESOURCE = env.CEDAR_RESOURCE_BASE ?? `https://resource.${HOST}`;
export const USER_SERVER = env.CEDAR_USER_BASE ?? `https://user.${HOST}`;
export const GROUP_SERVER = env.CEDAR_GROUP_BASE ?? `https://group.${HOST}`;
export const MESSAGING = env.CEDAR_MESSAGING_BASE ?? `https://messaging.${HOST}`;
export const MONITOR = env.CEDAR_MONITOR_BASE ?? `https://monitor.${HOST}`;
export const BRIDGE = env.CEDAR_BRIDGE_BASE ?? `https://bridge.${HOST}`;
// The artifact server, addressed directly on its port rather than through `artifact.${HOST}`. The
// resource server proxies every artifact write and read to it, so the contract suite compares the two
// sides of that hop — but the vhost is closed. Artifact requires internal service authentication
// as well as user authentication. Production and this host answer 404 on the public vhost.
// Internal contract probes carry the installation service key; explicit
// boundary probes omit it to prove a user credential alone cannot access storage.
// Published Docker ports (OpenView, Worker, Keycloak) are reachable on host loopback even when
// cedar-profile-docker.sh exports container bridge IPs (unreachable from macOS Docker Desktop).
// server-artifact is intentionally NOT published to host loopback; on Linux (--network host) it
// is reached directly at CEDAR_ARTIFACT_SERVER_HOST on cedarnet, so keep its configured host.
const DOCKER_MODE = Boolean(env.CEDAR_DOCKER_MODE)
  || Boolean(env.CEDAR_HOME && existsSync(resolve(env.CEDAR_HOME, '.cedar', 'docker-deployment.json')));
const hostFor = (configured, fallback) => (DOCKER_MODE ? fallback : (configured ?? fallback));

export const ARTIFACT_SERVER = env.CEDAR_ARTIFACT_BASE
  ?? `http://${env.CEDAR_ARTIFACT_SERVER_HOST ?? 'localhost'}:${env.CEDAR_ARTIFACT_HTTP_PORT ?? '9001'}`;
export const TERMINOLOGY = env.CEDAR_TERMINOLOGY_BASE ?? `https://terminology.${HOST}`;
// The OpenView *server*, not the OpenView frontend. `openview.${HOST}` is the AngularJS app; the API
// has no vhost of its own, so it is addressed directly on its port.
export const OPENVIEW = env.CEDAR_OPENVIEW_BASE
  ?? `http://${hostFor(env.CEDAR_OPENVIEW_SERVER_HOST, 'localhost')}:${env.CEDAR_OPENVIEW_HTTP_PORT ?? '9013'}`;
export const WORKER = env.CEDAR_WORKER_BASE
  ?? `http://${hostFor(env.CEDAR_WORKER_SERVER_HOST, 'localhost')}:${env.CEDAR_WORKER_HTTP_PORT ?? '9011'}`;
const KEYCLOAK = env.CEDAR_KEYCLOAK_BASE
  ?? `http://${hostFor(env.CEDAR_KEYCLOAK_HOST, '127.0.0.1')}:${env.CEDAR_KEYCLOAK_HTTP_PORT ?? '8080'}`;
const REALM = env.CEDAR_KEYCLOAK_REALM ?? 'CEDAR';

// The local stack serves self-signed leaves from the CEDAR CA.
env.NODE_TLS_REJECT_UNAUTHORIZED = '0';

export const RUN = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19);

/**
 * How long one request may go unanswered. A service that accepts a connection and never answers
 * would otherwise hold each request for Node's 300-second header timeout, one after another, and the
 * tier with it. Generous, since the gate runs this tier beside the browser tiers on a loaded machine.
 */
export const REQUEST_TIMEOUT_MS = Number(env.CEDAR_REST_REQUEST_TIMEOUT_MS ?? 120_000);
export const enc = iri => encodeURIComponent(iri);

/**
 * A new identity in a collection, on the base the deployment mints identities on. A client that
 * creates under an identity of its own can look the outcome up by it when a reply is lost. Register
 * it with cleanup() before the request that may create it, since the reply is not needed to know
 * what to delete.
 */
export const mintId = collection => `https://repo.${HOST}/${collection}/${randomUUID()}`;

// ── results ─────────────────────────────────────────────────────────────────

const contexts = new AsyncLocalStorage();
const makeState = name => ({ results: { passed: 0, failed: 0, skipped: 0, checks: [] },
  currentSuite: name, currentModule: name, registry: [], created: [], registeredIds: new Set() });
const rootState = makeState('runner');
const suiteStates = new Map();
const state = () => contexts.getStore() ?? rootState;

export function withSuite(name, run) {
  if (suiteStates.has(name)) throw new Error(`Duplicate suite context: ${name}`);
  const local = makeState(name);
  suiteStates.set(name, local);
  return contexts.run(local, run);
}

export function beginSuite(name) {
  state().currentModule = name;
  state().currentSuite = name;
}

export function suite(name) {
  state().currentSuite = name;
  console.log(`\n── ${name} ${'─'.repeat(Math.max(0, 60 - name.length))}`);
}

export function ok(what) {
  state().results.passed++;
  console.log(`  [${state().currentModule}] ✓ ${what}`);
}

/** A failure. Recorded and reported; the suite keeps going so one run shows everything. */
export function bad(what, detail) {
  state().results.failed++;
  console.error(`  [${state().currentModule}] ✗ ${what}\n      ${detail}`);
}

export function check(condition, what, detail) {
  state().results.checks.push({ suite: state().currentModule, section: state().currentSuite, name: what,
    status: condition ? 'passed' : 'failed' });
  if (condition) ok(what); else bad(what, detail);
  return !!condition;
}

export function skip(what, detail) {
  state().results.skipped++;
  state().results.checks.push({ suite: state().currentModule, section: state().currentSuite, name: what, status: 'skipped',
    reason: detail });
  console.log(`  [${state().currentModule}] - ${what} (skipped: ${detail})`);
}

/** Asserts a status, reporting the body when it differs — the body is where the reason is. */
export function checkStatus(res, expected, what) {
  const list = Array.isArray(expected) ? expected : [expected];
  return check(list.includes(res.status), what,
      `expected ${list.join(' or ')}, got ${res.status}: ${(res.text ?? '').slice(0, 300)}`);
}

export function summary(order = [...suiteStates.keys()]) {
  const locals = order.map(name => suiteStates.get(name)).filter(Boolean);
  const all = [rootState, ...locals];
  // Preserve within-suite order. Concurrency changes completion order, not coverage.
  const before = rootState.results.checks.filter(c => c.section === 'runner: clean-stack preflight');
  const after = rootState.results.checks.filter(c => c.section !== 'runner: clean-stack preflight');
  return {
    passed: all.reduce((sum, s) => sum + s.results.passed, 0),
    failed: all.reduce((sum, s) => sum + s.results.failed, 0),
    skipped: all.reduce((sum, s) => sum + s.results.skipped, 0),
    checks: [...before, ...locals.flatMap(s => s.results.checks), ...after].map(c => ({ ...c })),
  };
}

// ── authentication ──────────────────────────────────────────────────────────

/**
 * A test user's access token, from a password grant through the development realm's test client.
 * Suites keep this token for the whole run; `call` sends its renewed form once it nears expiry.
 */
function token(login, password) {
  return signIn({ keycloak: KEYCLOAK, realm: REALM, username: login, password });
}

/**
 * The caller's own profile, which is where homeFolderId lives. It is read by the id in the token's
 * `sub` claim. The authentication suite checks that /users/me answers the same profile.
 */
async function profile(auth) {
  const claims = JSON.parse(Buffer.from(auth.split('.')[1], 'base64url').toString());
  const res = await fetch(`${USER_SERVER}/users/${claims.sub}`, {
    headers: { Authorization: `Bearer ${auth}` },
  });
  if (!res.ok) throw new Error(`could not read the profile for ${claims.sub}: ${res.status}`);
  return res.json();
}

/** Both test users, authenticated, with their profiles. */
export async function actors() {
  return withAuthentication("REST test actor authentication", async () => {
    const u1 = await token(env.CEDAR_FRONTEND_local_USER1_LOGIN ?? 'test1@test.com',
        env.CEDAR_FRONTEND_local_USER1_PASSWORD ?? 'test1');
    const u2 = await token(env.CEDAR_FRONTEND_local_USER2_LOGIN ?? 'test2@test.com',
        env.CEDAR_FRONTEND_local_USER2_PASSWORD ?? 'test2');
    const out = {
      user1: { auth: u1, profile: await profile(u1) },
      user2: { auth: u2, profile: await profile(u2) },
    };
    // The administrator, by API key rather than password: the CEDAR admin user is not a Keycloak login
    // with a password in the profile, but its key is. Some surfaces are admin-only — the category tree
    // is writable only by someone with write on the root — so without this they cannot be exercised
    // at all. The suites that need it fail when it is absent, so a run without it cannot pass with
    // those surfaces unverified.
    const adminKey = env.CEDAR_ADMIN_USER_API_KEY;
    if (adminKey) out.admin = { auth: adminKey };
    return out;
  });
}

// ── requests ────────────────────────────────────────────────────────────────

/**
 * One request against the resource server. Returns the status, the parsed body when it is JSON,
 * and always the raw text, because an error body is often the only useful thing in a failure.
 */
/**
 * The Authorization header for a credential. A JWT from the password grant is a Bearer token; an
 * administrator's API key is not, and CEDAR's own scheme is `apiKey <key>`. Detected by shape so a
 * suite can pass either without caring which it has.
 */
export function authHeader(auth) {
  return auth.split('.').length === 3 ? `Bearer ${auth}` : `apiKey ${auth}`;
}

/**
 * One request. `auth` may be null for an anonymous call — which the OpenView server expects and
 * every other service must refuse.
 *
 * opts.base sends it somewhere other than the resource server; opts.headers replaces the
 * Authorization header outright, which is how the authentication audit sends malformed credentials.
 */
export async function call(auth, method, path, body, opts = {}) {
  // Includes search fixtures and DELETEs during cleanup, outside the journey itself.
  return categoryRequest(method, path, () => sendRequest(auth, method, path, body, opts));
}

async function sendRequest(auth, method, path, body, opts) {
  const live = auth ? await liveToken(auth) : auth;
  const headers = live ? { Authorization: authHeader(live) } : {};
  const internalArtifact = opts.base === ARTIFACT_SERVER && opts.artifactService !== false;
  if (internalArtifact) {
    const key = env.CEDAR_ARTIFACT_SERVICE_API_KEY;
    if (!key) throw new Error('Artifact contract probes require CEDAR_ARTIFACT_SERVICE_API_KEY');
    headers['X-CEDAR-Artifact-Service-Key'] = key;
  }
  if (body !== undefined) {
    headers['Content-Type'] = opts.contentType ?? jsonContentType(method, path);
  }
  if (opts.accept) headers['Accept'] = opts.accept;
  Object.assign(headers, opts.headers ?? {});
  for (const [k, v] of Object.entries(headers)) if (v === undefined) delete headers[k];
  const res = await fetch(`${opts.base ?? RESOURCE}${path}`, {
    method,
    redirect: opts.base === ARTIFACT_SERVER ? 'manual' : 'follow',
    signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
    headers,
    body: body === undefined ? undefined
        : (typeof body === 'string' ? body : JSON.stringify(body)),
  });
  const text = await res.text();
  let json;
  try { json = text ? JSON.parse(text) : undefined; } catch { /* not JSON — keep the text */ }
  // A create under a supplied identity is a PUT answered 201, and it can leak as a POST can.
  if ((method === 'POST' || method === 'PUT') && res.status === 201) {
    noteCreated(json, opts.base, auth);
    noteSplitFixture(json, opts.base);
  }
  return { status: res.status, body: json, text, headers: res.headers };
}

/**
 * Update an artifact using the revision from a fresh GET. Artifact PUTs are conditional: callers
 * must send the ETag they read in If-Match so a concurrent save cannot silently overwrite them.
 * Keep that protocol in the harness rather than repeating a preflight GET in every suite.
 *
 * A caller that already has the current response may pass opts.current. All other options are
 * forwarded to the PUT, including YAML content types and alternate base URLs.
 */
export async function updateArtifact(auth, path, body, opts = {}) {
  const { current, ...requestOpts } = opts;
  const read = current ?? await call(auth, 'GET', path, undefined,
      requestOpts.base ? { base: requestOpts.base } : {});
  const revision = read.headers?.get('etag');
  return call(auth, 'PUT', path, body, {
    ...requestOpts,
    headers: {
      ...(requestOpts.headers ?? {}),
      ...(revision ? { 'If-Match': revision } : {}),
    },
  });
}

/**
 * Mutate a revisioned REST resource using the validator from a fresh GET of the representation
 * being replaced. This is the general form of updateArtifact: folders, groups, memberships and
 * permission documents all have their own revision and therefore their own ETag-bearing GET.
 *
 * opts.etagPath may name a different representation when a command mutates an aggregate through a
 * subordinate route. opts.etagAuth lets an authorization test read as the owner and attempt the
 * mutation as somebody else. The remaining options are forwarded to call().
 */
export async function mutate(auth, method, path, body, opts = {}) {
  const { etagPath = path, etagAuth = auth, ...requestOpts } = opts;
  const readOpts = requestOpts.base ? { base: requestOpts.base } : {};
  const read = await call(etagAuth, 'GET', etagPath, undefined, readOpts);
  const revision = read.headers?.get('etag');
  if (!revision) {
    return {
      status: read.status,
      body: read.body,
      text: `ETag preflight GET ${etagPath} returned ${read.status} without an ETag: ${read.text ?? ''}`,
      headers: read.headers,
    };
  }
  return call(auth, method, path, body, {
    ...requestOpts,
    headers: {
      ...(requestOpts.headers ?? {}),
      'If-Match': revision,
    },
  });
}

/** The group-server form of mutate(). */
export function mutateGroup(auth, method, path, body, opts = {}) {
  return mutate(auth, method, path, body, { ...opts, base: GROUP_SERVER });
}

/** A request against the group server, which owns groups and their membership. */
export function group(auth, method, path, body, opts = {}) {
  return call(auth, method, path, body, { ...opts, base: GROUP_SERVER });
}

/** Read every principal page for selectors, fixture discovery and cleanup. */
export async function principalCollection(auth, kind) {
  if (!['users', 'groups'].includes(kind)) throw new Error('unknown principal collection');
  const base = kind === 'groups' ? GROUP_SERVER : RESOURCE;
  let next = `/${kind}`;
  let first;
  const rows = [];
  const visited = new Set();
  while (next) {
    if (visited.has(next)) throw new Error('cyclic principal paging link');
    visited.add(next);
    const response = await call(auth, 'GET', next, undefined, {base});
    if (response.status !== 200) return response;
    if (!Array.isArray(response.body?.[kind])) throw new Error('invalid principal page');
    first ??= response;
    rows.push(...response.body[kind]);
    const expectedOrigin = new URL(base).origin;
    for (const link of Object.values(response.body.paging ?? {})) {
      if (typeof link !== 'string') continue;
      if (new URL(link, base).origin !== expectedOrigin) throw new Error('untrusted principal paging link');
    }
    const link = response.body.paging?.next;
    if (link) {
      const url = new URL(link, base);
      next = url.pathname + url.search;
    } else next = undefined;
  }
  return {...first, body: {...first.body, [kind]: rows}};
}

/** A request straight to the artifact server, bypassing the resource server's graph and proxy. */
export function artifact(auth, method, path, body, opts = {}) {
  return call(auth, method, path, body, { ...opts, base: ARTIFACT_SERVER });
}

/**
 * The group every user belongs to, which is how "share with everybody" is expressed: a grant to this
 * group, denormalized onto the node as its everybody permission. Found by its special marker rather
 * than by name, since the name is configurable.
 */
/** A permissions request that explicitly preserves the owner. Each grant is an [id, role] pair. */
export function permissions(ownerId, { users = [], groups = [] } = {}) {
  return {
    owner: { '@id': ownerId },
    userPermissions: users.map(([id, role]) => ({ user: { '@id': id }, role })),
    groupPermissions: groups.map(([id, role]) => ({ group: { '@id': id }, role })),
  };
}

export async function everybodyGroup(auth) {
  const response = await principalCollection(auth, 'groups');
  if (response.status !== 200) throw new Error(`could not list groups: ${response.status}`);
  const found = response.body.groups.find(g => g.specialGroup === 'EVERYBODY');
  if (!found) throw new Error('no group carries the EVERYBODY marker');
  return found;
}

/**
 * A folder of the caller's, created under `parentId` and marked special in the workspace graph.
 *
 * No CEDAR operation marks a folder special: a deployment's special folders are marked in the graph by
 * hand, and the resource server's SearchByIdPermissionTest marks its fixture the same way. The mark is
 * set through Neo4j's HTTP endpoint with the credentials the CEDAR profile exports, which `cedarcli test
 * e2e` passes to the suites. Answers `{ id }` once the folder is marked, `{ unconfigured }` when the
 * environment names no graph credentials, and `{ failed }` with the reason otherwise.
 */
export async function specialFolder(auth, parentId, name) {
  const user = env.CEDAR_NEO4J_USER_NAME;
  const password = env.CEDAR_NEO4J_USER_PASSWORD;
  if (!env.CEDAR_NEO4J_HOST || !user || !password) {
    return { unconfigured: 'the environment names no Neo4j host and credentials' };
  }
  const made = await call(auth, 'POST', '/folders', { folderId: parentId, 'schema:name': name, 'schema:description': 'Created by the REST suites' });
  if (made.status !== 201) return { failed: `the folder could not be created: ${made.status}` };
  const id = made.body['@id'];
  cleanup('folder', `/folders/${enc(id)}`, name);
  const graph = `http://${env.CEDAR_NEO4J_HOST}:${env.CEDAR_NEO4J_REST_PORT ?? 7474}/db/neo4j/tx/commit`;
  try {
    const answer = await fetch(graph, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Basic ${Buffer.from(`${user}:${password}`).toString('base64')}`,
      },
      body: JSON.stringify({ statements: [{
        statement: 'MATCH (folder:Folder {_id: $id}) SET folder.specialFolder = $kind RETURN count(folder)',
        parameters: { id, kind: 'community' },
      }] }),
      signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
    });
    const body = await answer.json().catch(() => ({}));
    // Report the database's error codes only: the request carries the graph's credentials.
    if (!answer.ok || body.errors?.length) {
      return { failed: `Neo4j answered ${answer.status} ${(body.errors ?? []).map(e => e.code).join(', ')}`.trim() };
    }
    const marked = body.results?.[0]?.data?.[0]?.row?.[0];
    return marked === 1 ? { id } : { failed: `Neo4j marked ${marked} nodes rather than one` };
  } catch (error) {
    return { failed: `Neo4j could not be reached: ${error.message}` };
  }
}

/**
 * Waits for something the stack does asynchronously. Search indexing is queued through the worker,
 * so a permission change is not visible the instant the API returns; polling is the only sound way
 * to assert on it. Returns the last value whether or not it ever satisfied the predicate, so the
 * caller reports the real outcome rather than a timeout.
 */
/**
 * What the worker says about itself, as a list of the checks that are failing.
 *
 * The worker is where every deferred effect happens — cloning a template's instances, propagating a
 * permission, draining the application log. None of them reports to the caller: the command that
 * queues the work has already answered by the time the work runs, so a consumer that has stopped, or
 * an event that dead-lettered, is invisible to any test that reads a response. The worker's own
 * health check counts the dead letters on all three queues and watches each consumer's liveness,
 * which makes it the one place to ask whether the stack is quiet.
 *
 * Unreachable is not unhealthy: a run against a stack with no worker should say so plainly rather
 * than report every queue as broken.
 */
export async function workerComplaints() {
  // The application connector serves the same report as the admin connector, which binds loopback
  // and so answers no runner outside the worker's own host, such as one in another container. The
  // route requires the administrator's credential.
  const key = env.CEDAR_ADMIN_USER_API_KEY;
  if (!key) return [{ name: 'worker', message: 'CEDAR_ADMIN_USER_API_KEY is not set, so its health cannot be read' }];
  let res;
  try {
    res = await fetch(`${WORKER}/healthcheck`, {
      headers: { Authorization: `apiKey ${key}` }, signal: AbortSignal.timeout(15000),
    });
  } catch (e) {
    return [{ name: 'worker', message: `unreachable at ${WORKER}: ${e.message}` }];
  }
  let body;
  try {
    body = await res.json();
  } catch {
    return [{ name: 'worker', message: `${WORKER}/healthcheck answered ${res.status}, not JSON` }];
  }
  if (res.status !== 200 && res.status !== 500) {
    return [{ name: 'worker', message: `${WORKER}/healthcheck answered ${res.status}: ${body.message ?? ''}` }];
  }
  return Object.entries(body)
      .filter(([, check]) => !check.healthy)
      .map(([name, check]) => ({ name, message: check.message ?? check.error ?? 'no message' }));
}

export async function poll(probe, { tries = 12, delayMs = 1500 } = {}) {
  let last;
  for (let attempt = 1; attempt <= tries; attempt++) {
    last = await probe(attempt);
    if (last?.done) return { ...last, attempts: attempt };
    if (attempt < tries) await new Promise(r => setTimeout(r, delayMs));
  }
  return { ...last, attempts: tries, timedOut: true };
}

// ── fixtures ────────────────────────────────────────────────────────────────

function fixture(name) {
  return JSON.parse(readFileSync(resolve(HERE, '..', 'fixtures', name), 'utf8'));
}

/**
 * A valid artifact of the given kind, named for the run.
 *
 * Loaded from fixtures rather than written inline: the meta-schema requires a `properties` block
 * naming `@context`, `@id`, `oslc:modifiedBy` and more, which is knowledge that belongs with the
 * schema. See fixtures/README.md.
 *
 * The identifier is nulled rather than dropped, which is what a client says when it wants one
 * assigned: a create carrying a real IRI is refused, and so is one leaving the key out, because an
 * absent key cannot be told from a forgotten one. An update needs the real identifier restored.
 */
export function artifactBody(kind, name, extra = {}) {
  const files = {
    template: 'minimal-template.json',
    element: 'minimal-element.json',
    field: 'minimal-field.json',
    instance: 'minimal-instance.json',
  };
  const body = fixture(files[kind]);
  body['@id'] = null;
  body['schema:name'] = name;
  body['schema:description'] = `Created by the REST suites (${RUN})`;
  return Object.assign(body, extra);
}

/** Where each artifact kind lives, and whether it carries a version chain. */
export const KINDS = [
  { kind: 'template', path: '/templates', versioned: true },
  { kind: 'element', path: '/template-elements', versioned: true },
  { kind: 'field', path: '/template-fields', versioned: true },
  { kind: 'instance', path: '/template-instances', versioned: false },
];

// ── teardown ────────────────────────────────────────────────────────────────


/** Where each kind is addressed, for a path built from an identifier alone. */
const COLLECTION_PATH = {
  instance: '/template-instances',
  template: '/templates',
  element: '/template-elements',
  field: '/template-fields',
  'value-constraint': '/value-constraints',
  folder: '/folders',
  group: '/groups',
};

// Every folder and artifact a POST or a create-by-PUT made, in creation order, each attributed to
// the suite that was running when it appeared, alongside the identifiers teardown was told about.
// Comparing the two is what catches a suite that creates without registering: teardown reports only
// the deletions it was asked for, so such a suite leaves a subtree behind inside a run that passes.
// One run left thirty-two artifacts in the first user's home exactly that way.


/**
 * The kind a resource is, read off the identifier it was assigned rather than the endpoint that
 * assigned it: publish, create-draft and copy each mint a new artifact from a path naming the old
 * one, so the request path is not what says which collection the result landed in.
 */
function kindOfId(id) {
  return Object.entries(COLLECTION_PATH).find(([, path]) => id.includes(`${path}/`))?.[0];
}

function noteCreated(json, base, auth) {
  const id = json?.['@id'];
  if (typeof id !== 'string') return;
  // A group lives on the group server, and only its creator may be sure of deleting it, so the
  // credential that created it is kept for the sweep.
  const kind = base === GROUP_SERVER ? (id.includes('/groups/') ? 'group' : undefined)
    : !base || base === RESOURCE ? kindOfId(id) : undefined;
  if (!kind || state().created.some(c => c.id === id)) return;
  state().created.push({ kind, id, auth, name: json['schema:name'] ?? json.schema_name ?? '(unnamed)', suite: state().currentSuite });
}

/**
 * Notes a created folder, artifact or group in the split tier's fixture ledger, which is written only
 * when the split tier's runner names one. The runner reads it to remove what a process it had to kill
 * created.
 */
function noteSplitFixture(json, base) {
  const id = json?.['@id'];
  if (typeof id !== 'string') return;
  const group = base === GROUP_SERVER;
  if (base && base !== RESOURCE && !group) return;
  let collection;
  try {
    collection = /^\/(folders|templates|template-elements|template-fields|template-instances|groups)\/[^/]+$/
      .exec(new URL(id).pathname)?.[1];
  } catch {
    return;
  }
  if (collection && (collection === 'groups') === group) noteFixture({ collection, id, ...(group ? { base: 'group' } : {}) });
}

/**
 * Registers something for deletion. Newest first, so teardown unwinds in dependency order. An
 * optional credential covers the things the first user cannot delete — a category belongs to the
 * administrator who created it — and an optional base covers what lives on another service, such as
 * a group.
 */
export function cleanup(kind, path, name, auth, base, identity) {
  state().registry.unshift({ kind, path, name, auth, base });
  // Short paths carry a UUID; callers may supply the full stored identity for leak accounting.
  state().registeredIds.add(identity ?? decodeURIComponent(path.slice(path.lastIndexOf('/') + 1)));
}

/**
 * Deletes what the run created and never registered, and names the suite that created each one.
 * Deleting keeps the stack clean for the next run; reporting is what stops a leak from riding along
 * inside a passing run, which is how a whole working subtree survived unnoticed.
 */
async function sweepUnregistered(auth) {
  const suspects = state().created.filter(c => !state().registeredIds.has(c.id));
  let swept = 0;
  // A definition goes after the fields that may be bound to it, and before the folder holding it.
  for (const kind of ['instance', 'template', 'element', 'field', 'value-constraint', 'folder', 'group']) {
    // Newest first within a kind: a nested folder is created after the folder holding it, and a
    // folder still holding anything cannot be deleted.
    for (const item of suspects.filter(s => s.kind === kind).reverse()) {
      try {
        const path = `${COLLECTION_PATH[kind]}/${enc(item.id)}`;
        const where = kind === 'group' ? { base: GROUP_SERVER } : {};
        const as = kind === 'group' ? item.auth ?? auth : auth;
        const probe = await call(as, 'GET', path, undefined, where);
        if (probe.status === 404) continue;   // the suite deleted it itself, so nothing leaked
        if (probe.status !== 200) {
          bad(`teardown: cannot verify unregistered ${kind} "${item.name}"`, `GET returned ${probe.status}`);
          continue;
        }
        bad(`teardown: ${kind} "${item.name}" is left behind by the "${item.suite}" suite`,
            `created but never registered with cleanup(); ${item.id}`);
        const del = await mutate(as, 'DELETE', path, undefined, where);
        if (del.status !== 204 && del.status !== 200) {
          bad(`teardown: ${kind} "${item.name}" could not be swept`, `${del.status}: ${(del.text ?? '').slice(0, 200)}`);
          continue;
        }
        const after = await call(as, 'GET', path, undefined, where);
        if (after.status !== 404) {
          bad(`teardown: swept ${kind} "${item.name}" is not confirmed absent`, `GET returned ${after.status}`);
          continue;
        }
        swept++;
      } catch (error) {
        bad(`teardown: unregistered ${kind} "${item.name}" could not be verified`, error.message);
      }
    }
  }
  return swept;
}

/**
 * Deletes everything registered and verifies each one is gone by reading it back. An earlier UI
 * smoke left four scratch folders behind because it believed a status code.
 */
async function teardownCurrent(auth) {
  let removed = 0;
  for (const item of state().registry) {
    try {
      const as = item.auth ?? auth;
      const where = { base: item.base };
      const del = await mutate(as, 'DELETE', item.path, undefined, where);
      // 404 means it is already gone, which is exactly the end state teardown is verifying — a suite
      // that deletes what it created (the contract suite deletes an artifact to prove the delete reaches
      // both stores) registered cleanup as a safety net that is simply not needed this run.
      if (del.status === 404) { removed++; continue; }
      if (del.status !== 204 && del.status !== 200) {
        bad(`teardown: ${item.kind} "${item.name}" not deleted`, `${del.status}: ${(del.text ?? '').slice(0, 200)}`);
        continue;
      }
      const after = await call(as, 'GET', item.path, undefined, where);
      if (after.status !== 404) {
        bad(`teardown: ${item.kind} "${item.name}" is not confirmed absent after deletion`, `GET returned ${after.status}`);
        continue;
      }
      removed++;
    } catch (error) {
      bad(`teardown: ${item.kind} "${item.name}" could not be verified`, error.message);
    }
  }
  const swept = await sweepUnregistered(auth);
  if (removed) console.log(`\n  cleaned up ${removed} resource(s)`);
  if (swept) console.log(`  swept ${swept} unregistered resource(s) — see the failures above`);
  state().registry.length = 0;
  state().created.length = 0;
  state().registeredIds.clear();
}

// All suite work drains before teardown. Each registry unwinds serially, and the
// runner's parent folder is removed last. Never delete fixtures under a live suite.
export async function teardown(auth, order = [...suiteStates.keys()], workers = 1) {
  await drainPool([...order].reverse(), workers, async name => {
    const local = suiteStates.get(name);
    if (local) await contexts.run(local, async () => {
      try { await teardownCurrent(auth); }
      catch (error) { bad(`teardown: ${name} threw`, error.stack ?? error.message); }
    });
  });
  await contexts.run(rootState, async () => {
    try { await teardownCurrent(auth); }
    catch (error) { bad('teardown: runner threw', error.stack ?? error.message); }
  });
}
