// What an ordinary signed-in user may not reach: the administrative reports, every server's insight
// routes, and the commands that rebuild or reset shared state.
//
// The errors suite asks every operation without credentials, which shows that a credential is
// demanded, not that an administrative permission is. These routes hand out configuration, the
// environment, logs and thread dumps, or start work over the whole repository, so each must refuse
// the first test user, who holds no administrative role, with 403.
//
// The commands are sent only because each must be refused before it starts. A server that accepted
// one would begin rebuilding or resetting what the rest of the run relies on, which is the defect
// these checks exist to show.
import { suite, check, call, MONITOR, RESOURCE, TERMINOLOGY, WORKER, USER_SERVER, MESSAGING } from '../lib.mjs';
import { responseContractProblem } from '../response-contract.mjs';
import { SERVERS, readSpec } from './errors.mjs';

export const name = 'administration';

// The monitor routes an ordinary user may read, each with the reason. Every other monitor
// operation is administrative.
const OPEN_MONITOR_ROUTES = new Map([
  ['GET /', 'the service banner, which every server answers to anyone'],
]);

/** A path parameter filled with something the route accepts, so the permission is all that refuses. */
const filled = path => path.replace('{server}', 'resource').replace('{column}', 'service')
  .replace(/\{[^}]+\}/g, '00000000-0000-0000-0000-000000000000');

/** Each request an ordinary user sends, and the answers that are not 403. */
async function refusals(auth, base, requests) {
  const wrong = [];
  for (const { method, path, body } of requests) {
    const res = await call(auth, method, path, body, { base });
    if (res.status !== 403) wrong.push(`${method} ${path}: ${res.status} ${(res.text ?? '').slice(0, 120)}`);
  }
  return wrong;
}

export async function run({ user1, admin }) {
  const auth = user1.auth;

  suite('administration: every server refuses its insight routes to an ordinary user');

  // Thread dumps, memory and system details. Every server serves the same six routes, read here from
  // each committed document so that a server gaining one is held to the same rule. The artifact
  // server is asked with the installation's service key beside the user's credential, as the
  // resource server asks it, so the user's missing permission is all that refuses.
  for (const { server, base } of SERVERS) {
    const { spec, file, error } = readSpec(server);
    if (!check(!!spec, `${server}: the committed OpenAPI document is read`, `${file}: ${error}`)) continue;
    const routes = Object.keys(spec.paths ?? {}).filter(path => path.startsWith('/insight/') && spec.paths[path].get);
    const wrong = await refusals(auth, base, routes.map(path => ({ method: 'GET', path })));
    check(routes.length > 0 && wrong.length === 0, `${server}: every insight route refuses an ordinary user`,
        routes.length ? wrong.join('\n        ') : 'the document declares no insight route');
  }

  suite('administration: the monitor refuses its reports to an ordinary user');

  // Configuration, environment, build and host reports, logs, counts and job status. Read from the
  // monitor's document, so a new report is refused or named in OPEN_MONITOR_ROUTES.
  const { spec } = readSpec('monitor');
  const reports = [];
  for (const [path, operations] of Object.entries(spec?.paths ?? {})) {
    for (const method of ['get', 'post']) {
      // The index rebuild is a command, not a report; the commands section below sends it.
      if (!operations[method] || path === '/command/regenerate-search-index') continue;
      if (OPEN_MONITOR_ROUTES.has(`${method.toUpperCase()} ${path}`)) continue;
      reports.push({ method: method.toUpperCase(), path: filled(path), body: method === 'post' ? {} : undefined });
    }
  }
  const wrongReports = await refusals(auth, MONITOR, reports);
  check(reports.length > 0 && wrongReports.length === 0, 'every monitor report refuses an ordinary user',
      `${wrongReports.length} of ${reports.length}:\n        ${wrongReports.join('\n        ')}`);

  const direct = await refusals(auth, TERMINOLOGY, [
    { method: 'GET', path: '/terminology-report' },
    { method: 'GET', path: '/terminology-report/ISSVA' },
  ]);
  check(direct.length === 0, 'the terminology server also refuses direct report access', direct.join('\n'));

  suite('administration: commands over shared state refuse an ordinary user');

  const commands = [
    [RESOURCE, '/jobs/00000000-0000-0000-0000-000000000000/reset', 'the resource server refuses to reset a job'],
    [WORKER, '/command/regenerate-inclusion-subgraph', 'the worker refuses to regenerate the inclusion subgraph'],
    [MONITOR, '/command/regenerate-search-index', 'the monitor refuses to rebuild the search index'],
  ];
  for (const [base, path, what] of commands) {
    const body = path === '/command/regenerate-search-index' ? { force: true } : undefined;
    const res = await call(auth, 'POST', path, body, { base });
    check(res.status === 403, what, `expected 403, got ${res.status}: ${(res.text ?? '').slice(0, 160)}`);
  }
  suite('administration: successful responses match the committed Swagger contracts');
  for (const [contract, base, path] of [
    ['users', RESOURCE, '/users'], ['profile', USER_SERVER, '/users/me'],
    ['logBoards', MONITOR, '/logs/boards'], ['logRequests', MONITOR, '/logs/explorer/requests?limit=10'],
  ]) {
    const response = await call(admin?.auth, 'GET', path, undefined, { base });
    const problem = responseContractProblem(contract, response);
    check(problem === null, `${contract}: the served response satisfies its schema`, problem);
  }

  const inventory = await call(admin?.auth, 'GET', '/terminology-report', undefined, { base: MONITOR });
  const inventoryProblem = responseContractProblem('terminologyReport', inventory);
  const sources = inventory.body?.sources;
  const source = Array.isArray(sources) && sources.find(s => s?.acronym === 'ISSVA');
  check(!inventoryProblem && !!source?.currentId && source.releases > 0 && source.snapshots >= source.releases,
      'the terminology report includes the local ISSVA releases', inventoryProblem ?? 'missing or inconsistent ISSVA inventory');
  const history = await call(admin?.auth, 'GET', '/terminology-report/ISSVA', undefined, { base: MONITOR });
  const historyProblem = responseContractProblem('terminologyHistory', history);
  const versions = history.body?.snapshots;
  check(!historyProblem && history.body?.acronym === 'ISSVA' && Array.isArray(versions)
      && versions.length === source?.snapshots && versions.some(v => v?.current && v.versionId === source.currentId),
      'the terminology history agrees with the inventory', historyProblem ?? 'inconsistent ISSVA history');

  suite('administration: job pagination remains usable at the integer boundary');
  for (const [server, base] of [['resource', RESOURCE], ['monitor', MONITOR], ['worker', WORKER]]) {
    const response = await call(admin?.auth, 'GET', '/jobs?limit=1&offset=2147483647', undefined, { base });
    const links = Object.values(response.body?.paging ?? {}).filter(value => typeof value === 'string');
    const origin = new URL(base).origin;
    const linksOk = links.every(link => new URL(link).origin === origin);
    check(response.status === 200 && response.body?.jobs?.length === 0 && linksOk,
        `${server}: the largest offset returns an empty job page`,
        linksOk ? `HTTP ${response.status}` : `unexpected paging origin: ${links.join(', ')}`);
    if (server === 'monitor') {
      check(links.length > 0 && links.every(link => new URL(link).origin === new URL(MONITOR).origin
          && new URL(link).pathname === '/jobs' && new URL(link).searchParams.get('limit') === '1'),
          'monitor: job links use HTTPS ingress and retain the page size', links.join(', '));
    }
  }
  suite('administration: null bodies and unsupported message media types are client errors');
  for (const path of ['/inclusion-subgraphs/query', '/command/update-inclusion-subgraph']) {
    const response = await call(auth, 'POST', path, 'null');
    check(response.status === 400 && response.body?.statusCode === 400,
        `${path}: a literal null body is refused with the error envelope`, `HTTP ${response.status}`);
  }
  const nullMessage = await call(auth, 'POST', '/messages', 'null', { base: MESSAGING });
  check(nullMessage.status === 400 && nullMessage.body?.statusCode === 400,
      'messaging: a literal null body is refused with the error envelope', `HTTP ${nullMessage.status}`);
  const plainMessage = await call(auth, 'POST', '/messages', 'null', { base: MESSAGING, contentType: 'text/plain' });
  check(plainMessage.status === 415 && plainMessage.body?.statusCode === 415,
      'messaging: non-JSON POST is refused with 415', `HTTP ${plainMessage.status}`);
  return {};
}
