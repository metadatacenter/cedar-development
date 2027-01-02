import test from 'node:test';
import assert from 'node:assert/strict';
import { closeSync, openSync, readFileSync, mkdtempSync, rmSync, statSync, mkdirSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { observerIdentity } from './observer.mjs';
import { controlNativeWorker, withStoppedWorker, requireEmptyDeployment, requireLocalMaintenance, requirePrivateStack, maintenanceChecks } from './maintenance.mjs';
import { corpus, definitions, materialize, byAlias } from './corpus.mjs';
import { queries, expectedAliases, hiddenFromReader, journeyScenarios } from './queries.mjs';
import { contentMatrix, accessMatrix, pagingMatrix, protocolMatrix, plan, validateInventory } from './matrix.mjs';
import { exactResults, assertNoDisclosure, assertSearchLinks, scopedQuery, searchPath, converge, walkSearch, resultMetadata, resultAuthority, deletedFixturesStayUnsearchable } from './assertions.mjs';
import { parseOptions, main, defaultReportPath } from './runner.mjs';
import { Fixtures } from './fixtures.mjs';
import { awaitCorpus, completion, recorder, runRest, restCheckIds, expectedChecks } from './suite.mjs';
import { checkpointWriter } from './execution.mjs';
import { journeyInventory } from './queries.mjs';
import { valueConstraintChecks, requireLocalStack, localStackAddresses,
  runValueConstraints } from './value-constraints.mjs';

const response = (ids, totalCount = ids.length) => ({ status: 200,
  body: { resources: ids.map(id => ({ '@id': id, 'schema:name': id })), totalCount } });

test('native maintenance forwards the same lock to stop and start, including after a failed stop', async () => {
  const home = mkdtempSync(join(tmpdir(), 'search-control-'));
  const fd = openSync(join(home, 'lock'), 'w+');
  try {
    mkdirSync(join(home, 'cedar-cli'));
    writeFileSync(join(home, 'cedar-cli/cli.sh'), [
      'set -eu',
      'if [ -n "${CEDAR_SEARCH_LOCK_FD:-}" ]; then',
      '  test "$CEDAR_SEARCH_LOCK_FD" = 3 && echo "$2" >&3 || exit 2',
      'fi',
      'echo "$* ${CEDAR_SEARCH_LOCK_FD:-standalone}" >> "$CEDAR_HOME/calls"',
      'if [ "$2" = stop ]; then exit 7; fi',
    ].join('\n'));
    const env = { CEDAR_HOME: home, CEDAR_SEARCH_LOCK_FD: String(fd) };
    await assert.rejects(withStoppedWorker(operation => controlNativeWorker(operation, env),
      () => assert.fail('Stop failed')), /stop the native worker \(7\)/);
    await controlNativeWorker('start', { CEDAR_HOME: home });
    assert.equal(readFileSync(join(home, 'lock'), 'utf8'), 'stop\nstart\n');
    assert.deepEqual(readFileSync(join(home, 'calls'), 'utf8').trim().split('\n'), [
      'native stop microservice worker 3', 'native start microservice worker 3', 'native start microservice worker standalone',
    ]);
  } finally { closeSync(fd); rmSync(home, { recursive: true, force: true }); }
});

test('maintenance restores the worker after a failed assertion or partial stop', async () => {
  for (const failure of ['stop', 'action']) {
    const calls = [];
    await assert.rejects(withStoppedWorker(async operation => {
      calls.push(operation);
      if (operation === failure) throw new Error(failure);
    }, async () => { calls.push('action'); if (failure === 'action') throw new Error(failure); }), new RegExp(failure));
    assert.deepEqual(calls, failure === 'stop' ? ['stop', 'start'] : ['stop', 'action', 'start']);
  }
});

test('isolated counts require an empty deployment and maintenance rejects server profiles', async () => {
  const paths = [];
  await requireEmptyDeployment(async (actor, method, path, body, options) => {
    assert.equal(actor, 'admin');
    assert.equal(method, 'GET');
    assert.equal(options.recordBody, false);
    paths.push(path.split('?')[0]);
    return response([]);
  });
  assert.deepEqual(paths, ['/search', '/search-deep']);
  await assert.rejects(requireEmptyDeployment(async () => response(['existing-user-artifact'])), /empty deployment/);
  await assert.rejects(requireEmptyDeployment(async (_, __, path) =>
    path.startsWith('/search-deep') ? response([], 1) : response([])), /search-deep requires an empty/);
  await assert.rejects(requireEmptyDeployment(async () => response(['unrelated'], 0)), /returned existing artifacts/);
  const home = mkdtempSync(join(tmpdir(), 'search-maintenance-'));
  try {
    mkdirSync(join(home, '.cedar'));
    const mode = join(home, '.cedar/mode.json');
    writeFileSync(mode, JSON.stringify({ mode: 'native', profile: 'server' }));
    assert.throws(() => requireLocalMaintenance(home, 'https://resource.metadatacenter.orgx'), /development profile/);
    writeFileSync(mode, JSON.stringify({ mode: 'native', profile: 'develop' }));
    assert.throws(() => requireLocalMaintenance(home, 'https://resource.production.example'), /local stack/);
    requireLocalMaintenance(home, 'https://resource.metadatacenter.orgx');
    assert.ok(maintenanceChecks.every(id => plan({ maintenance: true }).cells.lifecycle.includes(id)));
    assert.ok(maintenanceChecks.every(id => !plan().cells.lifecycle.includes(id)));
    assert.throws(() => parseOptions(['--maintenance', '--tier=journey']), /Maintenance/);
  } finally { rmSync(home, { recursive: true, force: true }); }
});

test('isolated readiness checks all visible artifacts on both routes without the run token', async () => {
  const fixtures = { scope: 'SearchCorpusabc', id: alias => alias };
  for (const isolated of [false, true]) {
    const report = { readiness: [] };
    await awaitCorpus(fixtures, async (actor, method, path) => {
      const url = new URL(path, 'http://localhost');
      assert.equal(url.searchParams.get('q'), isolated ? '*' : fixtures.scope);
      return response(definitions.map(item => item.alias).filter(id => actor === 'owner' || !hiddenFromReader.has(id)));
    }, report, isolated);
    assert.deepEqual(report.readiness.map(row => row.endpoint),
      isolated ? ['search', 'search-deep', 'search', 'search-deep'] : ['search', 'search']);
  }
});

test('private maintenance cannot mix shared targets or fall through to the native worker', () => {
  const api = { RESOURCE: 'http://127.0.0.1:23007', USER_SERVER: 'http://127.0.0.1:23005',
    GROUP_SERVER: 'http://127.0.0.1:23009', OPENVIEW: 'http://127.0.0.1:23013' };
  const config = { api, resourceDirect: api.RESOURCE, isolated: true, tier: 'rest', control: async () => {} };
  assert.equal(requirePrivateStack(config), config.control);
  for (const patch of [{ isolated: false }, { control: undefined }, { tier: 'all' }, { resourceDirect: api.USER_SERVER },
      { api: { ...api, OPENVIEW: 'http://127.0.0.1:9013' } },
      { api: { ...api, GROUP_SERVER: api.RESOURCE } }, { api: { ...api, USER_SERVER: 'https://user.metadatacenter.orgx' } }])
    assert.throws(() => requirePrivateStack({ ...config, ...patch }));
});

test('isolated maintenance has no declared exclusions and accepts an unqualified pass', async () => {
  assert.deepEqual(plan({ maintenance: true, isolated: true }).exclusions, []);
  assert.equal(plan().exclusions.length, 2);
  for (const [status, code] of [['PASS', 0], ['IMPLEMENTED_CASES_PASS_WITH_DECLARED_GAPS', 0], ['FAIL', 1], ['INTERRUPTED', 1]])
    assert.equal(await main(['--live', '--report=/unused'], { executeLive: async () => ({ status }) }), code);
});

test('observer provisioning is local, refuses unrelated accounts, and reuses protected credentials', async () => {
  const home = mkdtempSync(join(tmpdir(), 'search-observer-'));
  const env = { CEDAR_HOME: home, CEDAR_KEYCLOAK_ADMIN_USER: 'admin', CEDAR_KEYCLOAK_ADMIN_PASSWORD: 'test-only-password' };
  const authenticate = (_label, action) => action();
  const calls = [];
  const jwt = `header.${Buffer.from(JSON.stringify({ sub: 'observer-id' })).toString('base64url')}.signature`;
  const json = body => new Response(JSON.stringify(body), { status: 200 });
  let existing = true;
  const fetchImpl = async (url, options = {}) => {
    calls.push([url, options.method ?? 'GET']);
    if (url.includes('/protocol/openid-connect/token')) return json({ access_token: url.includes('/master/') ? 'admin-token' : jwt });
    if (url.includes('/users?')) return json(existing ? [{ username: 'cedar-search-observer@test.com', id: 'unrelated' }] : []);
    if (url.endsWith('/users') && options.method === 'POST') return new Response(null, { status: 201, headers: { location: '/users/observer-id' } });
    if (url.endsWith('/roles/normal')) return json({ id: 'normal', name: 'normal' });
    if (url.endsWith('/reset-password') || url.endsWith('/role-mappings/realm')) return new Response(null, { status: 204 });
    if (url === 'https://user.metadatacenter.orgx/users/observer-id') return json({ '@id': 'observer-id', homeFolderId: 'observer-home' });
    assert.fail(`Unexpected identity request ${url}`);
  };
  try {
    await assert.rejects(observerIdentity({ env: { ...env, CEDAR_KEYCLOAK_BASE: 'https://production.example' }, fetchImpl, authenticate }), /local-only/);
    assert.equal(calls.length, 0);
    await assert.rejects(observerIdentity({ env, fetchImpl, authenticate }), /not owned/);
    assert.ok(!calls.some(([, method]) => method === 'PUT'));
    existing = false;
    assert.equal((await observerIdentity({ env, fetchImpl, authenticate })).profile.homeFolderId, 'observer-home');
    assert.equal(statSync(join(home, '.cedar/test-identities/search-observer.json')).mode & 0o777, 0o600);
    calls.length = 0;
    await observerIdentity({ env, fetchImpl, authenticate });
    assert.ok(calls.every(([url]) => !url.includes('/admin/') && !url.includes('/master/')));
    // Docker deployments keep a separate receipt so switching modes never collides with native Keycloak.
    calls.length = 0;
    await observerIdentity({
      env: { ...env, CEDAR_DOCKER_MODE: 'full', CEDAR_KEYCLOAK_HOST: '192.168.17.206' },
      fetchImpl, authenticate,
    });
    assert.equal(statSync(join(home, '.cedar/test-identities/search-observer-docker.json')).mode & 0o777, 0o600);
    assert.ok(calls.some(([url]) => url.startsWith('http://127.0.0.1:8080/')));
  } finally { rmSync(home, { recursive: true, force: true }); }
});

test('administrator-owned category fixtures retain their cleanup identity', async () => {
  const calls = [];
  let deleted = false;
  const f = new Fixtures({ scope: 'SearchCorpusabc', report: { fixtures: [], mutations: [] }, request: async (actor, method) => {
    calls.push([actor, method]);
    if (method === 'DELETE') { deleted = true; return { status: 204 }; }
    return { status: method === 'POST' ? 201 : deleted ? 404 : 200, body: { '@id': 'category-id' } };
  } });
  await f.create('category', 'categories', {}, { actor: 'admin' });
  assert.deepEqual(await f.cleanup(), []);
  assert.ok(calls.every(([actor]) => actor === 'admin'));
});

test('worker bounds are checked before any live execution', async () => {
  assert.equal(parseOptions([]).workers, 4);
  for (const workers of [1, 2, 3, 4]) assert.equal(parseOptions([`--workers=${workers}`]).workers, workers);
  for (const workers of ['0', '5', '1.5', 'no']) {
    await assert.rejects(main(['--live', '--report=/unused', `--workers=${workers}`], {
      executeLive: () => assert.fail('Invalid workers must not reach the stack'),
    }), /integer from 1 to 4/);
  }
});

test('successful reads coalesce checkpoints but fixture intents, failures and completion remain durable', async () => {
  const report = { checks: [], fixtures: [], performance: {} }, written = [];
  let now = 0;
  const checkpoint = checkpointWriter(report, '/unused', { now: () => now,
    write: (_path, body) => { written.push(JSON.parse(body)); now += 2; } });
  checkpoint();
  const check = recorder(report, checkpoint);
  await check('pass/1', async () => {});
  await check('pass/2', async () => {});
  assert.equal(written.length, 1);
  report.fixtures.push({ state: 'intent' });
  checkpoint();
  assert.equal(written.at(-1).fixtures[0].state, 'intent');
  await check('fail', async () => { throw new Error('broken'); });
  assert.equal(written.at(-1).checks.at(-1).status, 'fail');
  now += 500;
  await check('pass/3', async () => {});
  assert.equal(written.length, 4);
  report.status = 'FAIL';
  checkpoint();
  assert.equal(written.at(-1).status, 'FAIL');
  assert.equal(report.performance.checkpoints.writes, 5);
  assert.equal(report.performance.checkpoints.elapsedMs, 10);
});

test('parallel matrices finish every read before the next permission mutation or lifecycle step', async () => {
  let active = 0, peak = 0;
  const activeByConfig = new Map(), grantedByConfig = new Map(), completed = [];
  const configOf = key => {
    const match = /^SearchAccess(\d+)$|^access-parent-(\d+)$/.exec(key);
    return match ? Number(match[1] ?? match[2]) : null;
  };
  const accessIndex = new Map(accessMatrix.map(row => [row.id, `${row.source}|${row.role}`]));
  const configKey = new Map();
  let nextConfig = 0;
  for (const row of accessMatrix) {
    const k = `${row.source}|${row.role}`;
    if (!configKey.has(k)) configKey.set(k, nextConfig++);
  }
  const fixtures = { id: key => key, path: key => `/artifacts/${key}`,
    folder: async () => {},
    mutable: async key => {
      if (key === 'SearchLifecycleRecord') {
        assert.equal(active, 0);
        throw new Error('lifecycle boundary');
      }
      const cfg = configOf(key);
      assert.equal(activeByConfig.get(cfg) ?? 0, 0);
      grantedByConfig.set(cfg, false);
    },
    permissions: async (key, grants) => {
      const cfg = configOf(key);
      assert.equal(activeByConfig.get(cfg) ?? 0, 0);
      grantedByConfig.set(cfg, Object.keys(grants).length > 0);
    },
  };
  const request = async (actor, _method, path) => {
    if (path.startsWith('/artifacts/')) {
      const cfg = configOf(path.slice('/artifacts/'.length));
      return { status: grantedByConfig.get(cfg) ? 200 : 403 };
    }
    const params = new URL(path, 'http://localhost').searchParams;
    const match = /SearchAccess(\d+)/.exec(params.get('q') ?? '');
    if (!match) return response([]);
    const cfg = Number(match[1]);
    return response((actor === 'owner' && !params.has('sharing')) || grantedByConfig.get(cfg) ? [`SearchAccess${cfg}`] : []);
  };
  // Test scheduling independently of the result oracle, whose corruption cases are covered below.
  const check = async id => {
    const cfg = accessIndex.has(id) ? configKey.get(accessIndex.get(id)) : null;
    peak = Math.max(peak, ++active);
    if (cfg !== null) activeByConfig.set(cfg, (activeByConfig.get(cfg) ?? 0) + 1);
    const state = cfg !== null ? grantedByConfig.get(cfg) : null;
    await new Promise(resolve => setTimeout(resolve, 1));
    if (cfg !== null) {
      assert.equal(grantedByConfig.get(cfg), state);
      activeByConfig.set(cfg, activeByConfig.get(cfg) - 1);
    }
    completed.push(id); active--;
  };
  await assert.rejects(runRest({ fixtures, request, report: { performance: { phases: {} } },
    scope: 'SearchCorpusabc', check, workers: 4 }), /lifecycle boundary/);
  assert.ok(peak >= 4);
  assert.equal(active, 0);
  assert.deepEqual(completed.sort(), [...contentMatrix, ...pagingMatrix, ...protocolMatrix, ...accessMatrix].map(row => row.id).sort());
});

test('matrix covers every declared query, identity and endpoint, with no absent oracle members', () => {
  assert.equal(validateInventory(), true);
  assert.equal(queries.length, 103);
  assert.equal(contentMatrix.length, 412);
  assert.equal(accessMatrix.length, 1296);
  assert.equal(pagingMatrix.length, 48);
  assert.equal(protocolMatrix.length, 16);
  for (const query of queries) for (const actor of ['owner', 'reader']) for (const endpoint of ['search', 'search-deep'])
    assert.equal(contentMatrix.filter(row => row.test.id === query.id && row.actor === actor && row.endpoint === endpoint).length, 1);
  for (const source of ['direct', 'group', 'inherited']) for (const role of ['viewer', 'editor', 'manager'])
    for (const state of ['private', 'granted', 'revoked'])
      assert.equal(accessMatrix.filter(row => row.source === source && row.role === role && row.state === state).length, 36);
});

test('sharing views have independent ownership, public and inherited-access expectations', () => {
  const test = queries.find(item => item.id === 'shared-view-with-term');
  assert.deepEqual(expectedAliases(test, 'owner'), []);
  assert.deepEqual(expectedAliases(test, 'reader'), ['ny-stats', 'boston-stats', 'phrase-gap', 'folder-stats']);
  for (const row of accessMatrix.filter(row => row.sharing === 'shared-with-me')) {
    if (row.actor !== 'reader' || row.source.startsWith('everybody') || row.state !== 'granted') assert.equal(row.visible, false);
    else assert.equal(row.visible, true);
  }
  const inheritedPublic = accessMatrix.filter(row => row.source === 'everybody-inherited' && row.sharing === 'shared-with-everybody');
  assert.equal(inheritedPublic.length, 36);
  assert.equal(inheritedPublic.filter(row => row.visible).length, 12);
  const both = accessMatrix.filter(row => row.source === 'direct-and-everybody' && row.state === 'granted' && row.visible);
  assert.deepEqual([...new Set(both.filter(row => row.sharing === 'shared-with-me').map(row => row.actor))], ['reader']);
  assert.deepEqual([...new Set(both.filter(row => row.sharing === 'shared-with-everybody').map(row => row.actor))], ['owner', 'reader', 'observer']);
});

test('field-value fixture contrasts and exact permissions are independently pinned', () => {
  const records = Object.fromEntries(corpus.instances.map(item => [item.alias, item]));
  assert.equal(records['ny-stats'].values.publisher, 'City of New York');
  assert.equal(records.swapped.values.publisher, 'Statistics');
  assert.equal(records.swapped.values.title, 'City of New York');
  assert.equal(records['private-twin'].name, records['ny-stats'].name);
  assert.equal(records['private-twin'].access, 'private');
  const query = queries.find(item => item.id === 'and-fields');
  assert.deepEqual(expectedAliases(query, 'owner'), ['ny-stats', 'private-twin']);
  assert.deepEqual(expectedAliases(query, 'reader'), ['ny-stats']);
  assert.deepEqual(expectedAliases(queries.find(item => item.id === 'schema-independent-permission'), 'reader'), ['shared-private-schema']);
});

test('full artifact graph is deterministic and preserves distinct names, values, URIs and repetitions', () => {
  const first = materialize(), second = materialize();
  assert.deepEqual(first, second);
  assert.equal(first.size, 55);
  const names = first.get('names-template');
  assert.equal(names.properties.publisherCode['schema:name'], 'Publisher Name');
  assert.equal(names.properties.publisherCode['skos:prefLabel'], 'Publishing organisation');
  assert.equal(names._ui.propertyLabels.publisherCode, 'Public facing label');
  const ny = first.get('ny-stats');
  const topics = first.get('catalog-template').properties.topic._valueConstraints.classes;
  assert.ok(topics.length && topics.every(term => term.type === 'Value'));
  for (const body of first.values()) {
    if (body.topic?.['@id']) assert.ok(topics.some(term => term.uri === body.topic['@id']));
  }
  assert.equal(ny['schema:isBasedOn'], first.get('catalog-template')['@id']);
  assert.equal(ny.topic['@id'], first.get('term-other-label').topic['@id']);
  assert.notEqual(ny.topic['@id'], first.get('term-other-uri').topic['@id']);
  assert.deepEqual(first.get('repeated-values').Tags.map(item => item['@value']), ['alpha', 'beta', 'alpha']);
  assert.equal(byAlias.get('absent').values.publisher, undefined);
  assert.deepEqual(first.get('absent').publisher, { '@value': null });
  assert.deepEqual(first.get('absent').topic, {});
  assert.deepEqual(first.get('absent').Tags, []);
  assert.deepEqual(first.get('absent').Age, { '@value': null, '@type': 'xsd:int' });
  for (const key of Object.keys(byAlias.get('catalog-template').children)) {
    assert.ok(first.get('absent')['@context'][key], `Optional value still requires its context binding: ${key}`);
    assert.ok(first.get('catalog-template').properties['@context'].required.includes(key));
    assert.ok(first.get('catalog-template').required.includes(key));
    assert.ok(Object.hasOwn(first.get('absent'), key));
  }
  assert.deepEqual(first.get('null-value').publisher, { '@value': null });
  assert.deepEqual(first.get('empty-value').publisher, { '@value': '' });
  assert.equal(first.get('nested-cross').Visits[0].Disease['@value'], 'CRC');
  assert.equal(first.get('nested-cross').Visits[1].Tissue['@value'], 'colon');
  for (const spec of definitions) assert.equal(first.get(spec.alias)['@type'],
    spec.kind === 'instance' ? undefined : `https://schema.metadatacenter.org/core/${{ field: 'TemplateField', element: 'TemplateElement', template: 'Template' }[spec.kind]}`);
});

for (const [name, broken] of [
  ['missing hit', response(['A'])], ['foreign hit', response(['A', 'B', 'foreign'])],
  ['forbidden hit', response(['A', 'B', 'private'])], ['duplicate hit', response(['A', 'B', 'A'])],
  ['wrong count', response(['A', 'B'], 3)], ['backend outage', { status: 503, body: { resources: [], totalCount: 0 } }],
  ['missing shape', { status: 200, body: {} }], ['missing identity', { status: 200, body: { resources: [{}], totalCount: 1 } }],
]) test(`exact result oracle rejects ${name}`, () => assert.throws(() => exactResults(broken, ['A', 'B'])));

test('order is checked only when promised, while duplicates never pass', () => {
  exactResults(response(['B', 'A']), ['A', 'B']);
  assert.throws(() => exactResults(response(['B', 'A']), ['A', 'B'], { ordered: true }));
  exactResults(response([]), []);
  assert.throws(() => assertNoDisclosure(response(['private']), ['private']));
  assert.throws(() => assertNoDisclosure({ status: 200, body: { resources: [], debug: 'private' } }, ['private']));
});

test('matching IDs cannot conceal wrong displayed names, kinds or inflated permissions', () => {
  const expected = new Map([['A', { name: 'Current name', kind: 'instance' }]]);
  const correct = { '@id': 'A', 'schema:name': 'Current name', resourceType: 'instance', activeUserCanRead: true,
    currentUserPermissions: { role: 'viewer', owner: false, capabilities: ['readResource'] } };
  resultMetadata({ body: { resources: [correct] } }, expected);
  resultAuthority(correct, 'viewer', false);
  for (const patch of [{ 'schema:name': 'Old name' }, { resourceType: 'template' }, { activeUserCanRead: false }])
    assert.throws(() => resultMetadata({ body: { resources: [{ ...correct, ...patch }] } }, expected));
  for (const patch of [{ role: 'manager' }, { owner: true }, { capabilities: ['readResource', 'updateResource'] }])
    assert.throws(() => resultAuthority({ ...correct, currentUserPermissions: { ...correct.currentUserPermissions, ...patch } }, 'viewer', false));
});

test('run scoping brackets the entire Boolean expression and URL encoding round trips', () => {
  const scope = 'SearchCorpusabc123', query = 'title:Statistics OR url:https://example.org/a?x=1&y=two#part';
  assert.equal(scopedQuery(query, scope), `${scope} AND (${query})`);
  assert.equal(scopedQuery(query, ''), query);
  assert.throws(() => scopedQuery(query, 'unsafe OR *'));
  const path = searchPath({ query, types: ['instance'] }, scope, { endpoint: 'search-deep', continuation: 'opaque+/=token' });
  const url = new URL(path, 'https://example.org');
  assert.equal(url.searchParams.get('q'), `${scope} AND (${query})`);
  assert.equal(url.searchParams.get('continuation'), 'opaque+/=token');
  assert.equal(url.searchParams.has('offset'), false);
});

test('convergence proves readiness or fails within a fixed budget; it does not silently skip', async () => {
  let now = 0, tries = 0;
  const config = { timeoutMs: 20, intervalMs: 5, now: () => now, sleep: async ms => { now += ms; } };
  const outcome = await converge(async () => { assert.ok(++tries >= 3); }, config);
  assert.equal(outcome.attempts, 3);
  assert.equal(outcome.elapsedMs, 10);
  await assert.rejects(converge(async () => { throw new Error('absent'); }, config), /did not converge.*absent/);
});

test('paging walks small pages to an exact union and rejects repeats, omissions and stuck tokens', async () => {
  const query = queries[0];
  let pages = [response(['A', 'B'], 3), response(['C'], 3)];
  await walkSearch(async () => pages.shift(), query, '', ['A', 'B', 'C'], { pageSize: 2 });
  pages = [response(['A', 'B'], 3), response(['B'], 3)];
  await assert.rejects(walkSearch(async () => pages.shift(), query, '', ['A', 'B', 'C'], { pageSize: 2 }), /Duplicate/);
  pages = [response(['A'], 3)];
  await assert.rejects(walkSearch(async () => pages.shift(), query, '', ['A', 'B', 'C'], { pageSize: 2 }), /short before the end/);
  pages = [response(['A', 'B'], 3), response([], 3)];
  await assert.rejects(walkSearch(async () => pages.shift(), query, '', ['A', 'B', 'C'], { pageSize: 2 }), /short before the end/);
  await assert.rejects(walkSearch(async () => ({ ...response([], 3), body: { ...response([], 3).body, continuation: 'same' } }),
    query, '', ['A', 'B', 'C'], { continuation: true }), /Continuation repeated/);
});

test('paging rejects percent decoding and negative offsets before following a link', () => {
  const test = { query: '"Rad%22"' };
  const page = link => ({ body: { paging: { first: link } } });
  assertSearchLinks(page('/search?q=%22Rad%2522%22&offset=0'), test, '');
  assert.throws(() => assertSearchLinks(page('/search?q=%22Rad%22%22&offset=0'), test, ''), /changed the expression/);
  assert.throws(() => assertSearchLinks(page('/search?q=%22Rad%2522%22&offset=-1'), test, ''), /offset is negative/);
});

test('missing, duplicated, failed or unplanned cells cannot certify an implementation', async () => {
  const report = { checks: [] }, check = recorder(report);
  await check('one', () => {});
  await check('two', () => { throw new Error('wrong artifact'); });
  assert.deepEqual(completion(report, ['one', 'two', 'three']).missing, ['three']);
  assert.deepEqual(completion(report, ['one', 'two']).failed, ['two']);
  await assert.rejects(check('one', () => {}), /executed twice/);
  assert.equal(completion({ checks: [{ id: 'one' }, { id: 'one' }] }, ['one']).complete, false);
  assert.equal(completion(report, ['one']).complete, false);
});

test('a live run keeps its ledger under the CEDAR home unless --report names another place', () => {
  const home = resolve(fileURLToPath(new URL('../../../../../', import.meta.url)));
  const ledger = /^\/.+\/\.cedar\/reports\/search\/[0-9a-f-]{36}\.json$/;
  assert.match(defaultReportPath(home), ledger);
  assert.ok(defaultReportPath(home).startsWith(join(home, '.cedar/reports/search') + '/'));
  assert.notEqual(defaultReportPath(home), defaultReportPath(home));
  assert.match(parseOptions(['--live']).reportPath, ledger);
  assert.equal(parseOptions(['--live', '--report=named.json']).reportPath, resolve('named.json'));
  assert.equal(parseOptions(['--plan']).reportPath, undefined);
});

test('offline modes cannot call live execution, even with mixed or misspelled flags', async t => {
  let live = 0;
  t.mock.method(console, 'log', () => {});
  assert.equal(await main([], { executeLive: async () => { live++; } }), 0);
  assert.equal(await main(['--plan', '--tier=all'], { executeLive: async () => { live++; } }), 0);
  for (const flags of [['--live', '--plan'], ['--live', '--check'], ['--live', '--validate'], ['--lve'], ['--tier=no']])
    assert.throws(() => parseOptions(flags));
  assert.equal(live, 0);
  assert.equal(plan().status, 'OFFLINE_PLAN_NOT_EXECUTED');
  assert.deepEqual(plan().openContracts, []);
  assert.deepEqual(plan().resolvedContracts.map(item => item.id), [
    'field-key-versus-name', 'display-override', 'same-repeat-correlation', 'literal-uri-value', 'post-revoke-count',
  ]);
  assert.ok(plan().exclusions.length);
});

test('offline guard rejects HTTP and raw TCP rather than trusting tests not to call the stack', async () => {
  assert.throws(() => fetch('http://127.0.0.1:9002'), /Network access is forbidden/);
  const net = await import('node:net');
  assert.throws(() => net.connect(9002, '127.0.0.1'), /Network access is forbidden/);
});

function fakeStore() {
  const store = new Map(), calls = [];
  let sequence = 0;
  const request = async (actor, method, path, body, options = {}) => {
    calls.push({ actor, method, path, body: structuredClone(body), options });
    if (method === 'POST') {
      const collection = path.split('?')[0].slice(1), id = `https://example.org/${collection}/${++sequence}`;
      const value = { ...body, '@id': id };
      store.set(`/${collection}/${encodeURIComponent(id)}`, value);
      return { status: 201, body: value };
    }
    if (method === 'DELETE') { store.delete(path); return { status: 204 }; }
    return store.has(path) ? { status: 200, body: structuredClone(store.get(path)), headers: new Headers({ etag: '"1"' }) }
      : { status: 404 };
  };
  return { request, store, calls };
}
test('fixture ledger survives a lost readback and cleanup targets only recorded identities', async () => {
  const fake = fakeStore(), report = { fixtures: [], mutations: [] };
  const f = new Fixtures({ request: fake.request, owner: 'o', reader: 'r', scope: 'SearchCorpusabc', report });
  await f.folder('root', 'home');
  await f.create('field', 'template-fields', { '@id': null, 'schema:name': 'Known' }, { folder: f.id('root') });
  const before = [...fake.store.keys()];
  fake.store.set('/templates/unrelated', { '@id': 'unrelated' });
  assert.deepEqual(await f.cleanup(), []);
  assert.deepEqual([...fake.store.keys()], ['/templates/unrelated']);
  assert.deepEqual(fake.calls.filter(call => call.method === 'DELETE').map(call => call.path), before.reverse());
  assert.ok(fake.calls.filter(call => call.method === 'DELETE').every(call => call.options.conditional));

  const failing = fakeStore(), brokenReport = { fixtures: [], mutations: [] };
  let rejectRead = true;
  const g = new Fixtures({ request: async (...args) => {
    if (args[1] === 'GET' && rejectRead) { rejectRead = false; throw new Error('lost readback'); }
    return failing.request(...args);
  }, owner: 'o', reader: 'r', scope: 'SearchCorpusdef', report: brokenReport });
  await assert.rejects(g.create('failed', 'templates', {}), /lost readback/);
  assert.equal(g.created.length, 1);
  assert.deepEqual(await g.cleanup(), []);
  assert.equal(failing.store.size, 0);
});

test('ambiguous create and failed cleanup remain explicit failures', async () => {
  const report = { fixtures: [], mutations: [] };
  const f = new Fixtures({ request: async () => { throw new Error('lost POST'); }, owner: 'o', reader: 'r', report });
  await assert.rejects(f.create('unknown', 'templates', {}), /lost POST/);
  assert.match((await f.cleanup())[0].message, /unresolved/);
  const fake = fakeStore(), report2 = { fixtures: [], mutations: [] };
  const g = new Fixtures({ request: fake.request, owner: 'o', reader: 'r', report: report2 });
  await g.create('known', 'templates', {});
  g.request = async () => ({ status: 503, text: 'down' });
  assert.equal((await g.cleanup()).length, 1);
});

test('a definite validation refusal is recorded as rejected rather than an unresolved create', async () => {
  const report = { fixtures: [], mutations: [] };
  const f = new Fixtures({ request: async () => ({ status: 400, text: 'invalidData' }), report });
  await assert.rejects(f.create('invalid', 'templates', {}), /invalidData/);
  assert.equal(report.fixtures[0].state, 'rejected');
  assert.deepEqual(await f.cleanup(), []);
});

test('browser scenarios have a fixed manifest and use actual returned/rendered identities', () => {
  const source = readFileSync(new URL('./journey.mjs', import.meta.url), 'utf8');
  const ids = [...source.matchAll(/check\('journey\/([^']+)'/g)].map(match => match[1]);
  assert.deepEqual(ids, journeyScenarios.map(item => item.id));
  assert.match(source, /data-resource-id/);
  assert.match(source, /exactResults/);
  assert.ok(journeyScenarios.filter(item => item.case).every(item => queries.some(query => query.id === item.case)));
});

test('deleted fixtures must stay unsearchable on both reads, for owner and reader', async () => {
  const scope = 'SearchCorpusabc123';
  const empty = { status: 200, body: { totalCount: 0, resources: [] } };
  const reads = [];
  const settled = await deletedFixturesStayUnsearchable(async (actor, method, path) => {
    reads.push([actor, method, path]); return empty;
  }, scope, { sleep: async () => {} });
  assert.deepEqual(settled, []);
  assert.equal(reads.length, 4);
  assert.ok(reads.every(([, method, path]) => method === 'GET' && new URLSearchParams(path.split('?')[1]).get('q') === scope));
  let call = 0;
  const resurrected = await deletedFixturesStayUnsearchable(async () => (++call > 2
    ? { status: 200, body: { totalCount: 1, resources: [{ '@id': 'https://repo.test/templates/back' }] } } : empty),
  scope, { sleep: async () => {} });
  assert.equal(resurrected.length, 2);
  assert.match(resurrected[0].message, /read 2/);
});

test('the residue read keeps its default types and adds value constraints only when asked', async () => {
  const types = [];
  const record = async (_actor, _method, path) => {
    types.push(new URLSearchParams(path.split('?')[1]).get('resource_types'));
    return { status: 200, body: { totalCount: 0, resources: [] } };
  };
  await deletedFixturesStayUnsearchable(record, 'SearchCorpusabc123', { sleep: async () => {} });
  assert.ok(types.every(value => value === 'folder,template,element,field,instance'));
  types.length = 0;
  await deletedFixturesStayUnsearchable(record, 'SearchCorpusabc123', { sleep: async () => {},
    types: 'folder,template,element,field,instance,value-constraint' });
  assert.ok(types.every(value => value.endsWith(',value-constraint')));
});

test('the REST inventory always includes value constraints, including the all-tier smoke command', async () => {
  assert.equal(new Set(valueConstraintChecks).size, 74);
  for (const tier of ['rest', 'journey', 'all']) for (const maintenance of [false, true]) {
    if (maintenance && tier === 'journey') continue;
    const expected = [...(tier !== 'journey' ? restCheckIds : []), ...(maintenance ? maintenanceChecks : []),
      ...(tier !== 'journey' ? valueConstraintChecks : []),
      ...(tier !== 'rest' ? journeyInventory.map(item => `journey/${item.id}`) : [])];
    assert.deepEqual(expectedChecks({ tier, maintenance }), expected);
    const inventory = plan({ tier, maintenance });
    if (tier === 'journey') {
      assert.equal('valueConstraint' in inventory.cells, false);
      assert.equal('valueConstraintArtifacts' in inventory.plannedWrites, false);
    } else {
      assert.deepEqual(inventory.cells.valueConstraint, valueConstraintChecks);
      assert.equal(inventory.matrixCells.valueConstraint, valueConstraintChecks.length);
      assert.deepEqual(inventory.plannedWrites.valueConstraintArtifacts, { definitions: 2, boundFields: 2 });
    }
  }
  const executeLive = async options => {
    assert.deepEqual(plan(options).cells.valueConstraint, valueConstraintChecks);
    return { status: 'PASS' };
  };
  assert.equal(await main(['--live', '--report=/unused'], { executeLive }), 0);
  assert.equal(await main(['--live', '--tier=all', '--report=/unused'], { executeLive }), 0);
});

test('the live runner requires local addresses before executing the REST phase', () => {
  const source = readFileSync(new URL('./live.mjs', import.meta.url), 'utf8');
  const guard = source.indexOf('if (valueConstraints) await requireLocalStack(localStackAddresses(api))');
  assert.ok(guard > 0, 'The REST phase must require a local stack');
  assert.ok(guard < source.indexOf('acquire(path, holder)') && guard < source.indexOf('api.actors()'),
    'The local-stack check must precede the lock, authentication and every write');
  assert.match(source, /if \(valueConstraints\) await timedPhase\(report, 'value-constraints', \(\) => runValueConstraints\(/);
  assert.match(source, /expectedChecks\(\{ tier, maintenance \}\)/);
});

test('value-constraint coverage accepts only loopback or local .orgx addresses that resolve to loopback', async () => {
  const looked = [];
  const lookup = answers => async host => { looked.push(host); return answers[host] ?? []; };
  const v4 = address => ({ family: 4, address });
  await requireLocalStack({ 'resource server': 'https://resource.metadatacenter.orgx', Keycloak: 'http://127.0.0.1:8080',
    'user server': 'http://[::1]:9005' }, { lookup: lookup({ 'resource.metadatacenter.orgx': [v4('127.0.0.1')],
    '127.0.0.1': [v4('127.0.0.1')], '::1': [{ family: 6, address: '::1' }] }) });
  looked.length = 0;
  await assert.rejects(requireLocalStack({ 'resource server': 'https://resource.example.org' }, { lookup: lookup({}) }), /local stack/);
  assert.deepEqual(looked, [], 'A remote name is refused before it is resolved');
  for (const answer of [[v4('10.0.0.5')], [v4('127.0.0.1'), v4('10.0.0.5')], []])
    await assert.rejects(requireLocalStack({ 'resource server': 'https://resource.metadatacenter.orgx' },
      { lookup: lookup({ 'resource.metadatacenter.orgx': answer }) }), /resolve only to loopback/);
  await assert.rejects(requireLocalStack({ 'group server': undefined }, { lookup: lookup({}) }), /requires the group server/);
  const addresses = localStackAddresses({ RESOURCE: 'r', USER_SERVER: 'u', GROUP_SERVER: 'g' }, {});
  assert.deepEqual(Object.keys(addresses), ['resource server', 'user server', 'group server', 'Keycloak']);
  assert.equal(addresses.Keycloak, 'http://127.0.0.1:8080');
});

// A small model of the resource server for value constraints: ownership, one reader grant, publication,
// a binding that refuses deletion, and search filtered by type, status, sharing, identity and access.
// A fault breaks one promise so the phase can be shown to catch it.
function fakeValueConstraintStack(fault) {
  const items = new Map(), stale = [], calls = [];
  let sequence = 0;
  const kinds = { 'value-constraints': 'value-constraint', 'template-fields': 'field' };
  const yamlValue = (text, key) => {
    const line = text.split('\n').find(entry => entry.trimStart().startsWith(`${key}:`));
    return line && JSON.parse(line.slice(line.indexOf(':') + 1).trim());
  };
  const view = item => ({ '@id': item.id, 'schema:name': item.name, 'bibo:status': item.status, 'pav:version': item.version,
    ...(item.ref ? { _valueConstraintRef: item.ref, _valueConstraints: { maxLength: 16, regex: '^SP-[A-Z0-9]+$' } } : {}) });
  const readerSees = item => item.reader || (fault === 'leaks-revoked' && item.everShared)
    || (fault === 'leaks-field' && item.ref && items.get(item.ref.id)?.reader);
  const search = (actor, url) => {
    const params = url.searchParams, id = params.get('id');
    const wanted = [], plain = (params.get('q') ?? '').replace(/\[pv\](=?)("[^"]*"|[^\s()]+)/g, (_, whole, text) => {
      wanted.push({ whole: whole === '=', text: text.replaceAll('"', '').toLowerCase() });
      return ' ';
    });
    const words = plain.replace(/\bAND\b|[()"*]/g, ' ').split(/\s+/).filter(Boolean);
    const lists = (item, { whole, text }) => fault !== 'ignores-answers' && item.answers.some(answer => whole ? answer === text
      : text.endsWith('*') ? answer.includes(text.slice(0, -1)) : ` ${answer} `.includes(` ${text} `));
    const types = params.get('resource_types')?.split(',');
    const status = params.get('publication_status'), sharing = params.get('sharing'), source = params.get('term_source');
    const resources = [...items.values(), ...stale].filter(item => (id ? item.id === id : words.every(word => item.name.includes(word)
        || fault === 'widens-ordinary-search' && item.answers.some(answer => answer.includes(word.toLowerCase())))
        && wanted.every(answer => lists(item, answer))))
      .filter(item => id || fault === 'ignores-types' || types.includes(item.kind))
      .filter(item => !status || status === 'all' || item.status === status)
      .filter(item => !source || item.vocabularies.includes(source))
      .filter(item => actor === 'owner' ? sharing !== 'shared-with-me' : actor === 'reader' && readerSees(item))
      .map(item => ({ '@id': item.id, 'schema:name': item.name, resourceType: item.kind, activeUserCanRead: true,
        ...((item.kind === 'value-constraint' || item.kind === 'field') && fault !== 'omits-datatype' ? { datatype: 'xsd:string' } : {}),
        currentUserPermissions: actor === 'owner'
          ? { role: 'owner', owner: true, capabilities: ['readResource', 'updateResource', 'manageGrants'] }
          : { role: 'viewer', owner: false, capabilities: ['readResource'] } }));
    if (id && items.has(id) && !resources.length) {
      resources.push({ '@id': id, resourceType: items.get(id).kind, activeUserCanRead: false,
        'schema:name': fault === 'leaks-metadata' ? items.get(id).name : null });
    }
    return { status: 200, body: { resources, totalCount: resources.length } };
  };
  const readable = (actor, item) => actor === 'owner' || actor === 'reader' && (fault === 'lists-unreadable-vocabularies' || readerSees(item));
  const vocabularies = (actor, text) => {
    const termSources = [...new Set([...items.values()].filter(item => readable(actor, item)).flatMap(item => item.vocabularies))]
      .filter(name => fault !== 'omits-vocabularies' && name.toLowerCase().includes(text.toLowerCase()));
    return { status: 200, body: { totalCount: termSources.length, termSources } };
  };
  const request = async (actor, method, path, body, options = {}) => {
    calls.push({ actor, method, path, options });
    const url = new URL(path, 'https://resource.test');
    if (url.pathname === '/search/term-sources') return vocabularies(actor, url.searchParams.get('q'));
    if (/^\/search(-deep)?$/.test(url.pathname)) return search(actor, url);
    if (method === 'POST') {
      const collection = url.pathname.slice(1), id = `https://repo.test/${collection}/${++sequence}`;
      const item = { id, collection, kind: kinds[collection], name: yamlValue(body, 'name'), status: 'bibo:draft', version: null, reader: false };
      if (item.kind === 'field') item.ref = { id: yamlValue(body, 'id'), version: yamlValue(body, 'version') };
      // A bound field holds a copy of the answers its definition lists.
      item.answers = item.ref ? items.get(item.ref.id).answers
        : [...body.matchAll(/term(?:Label|Iri): (.*)$/gm)].map(match => JSON.parse(match[1]).toLowerCase());
      item.vocabularies = item.ref ? items.get(item.ref.id).vocabularies
        : [...new Set([...body.matchAll(/acronym: "?([^",]+)/g)].map(match => match[1]))];
      items.set(id, item);
      return { status: 201, body: view(item) };
    }
    const [, , encoded, suffix = ''] = url.pathname.match(/^\/([^/]+)\/([^/]+)(\/.*)?$/);
    const item = items.get(decodeURIComponent(encoded));
    if (!item) return { status: 404, text: 'Not found' };
    const headers = new Headers({ etag: '"1"' });
    if (method === 'GET' && suffix === '') return actor === 'owner' || (actor === 'reader' && item.reader)
      ? { status: 200, body: view(item), text: JSON.stringify(view(item)), headers } : { status: 403, text: 'Forbidden' };
    if (method === 'PUT' && suffix === '/permissions') {
      item.reader = body.userPermissions.length > 0;
      item.everShared ||= item.reader;
      return { status: 200, body: {}, headers };
    }
    if (method === 'PATCH' && suffix === '/publication') {
      assert.ok(options.current?.headers?.get('etag'), 'Publication must carry the definition revision');
      Object.assign(item, { status: 'bibo:published', version: body.newVersion });
      return { status: 200, body: view(item) };
    }
    if (method === 'DELETE' && suffix === '') {
      if (fault !== 'unrefused-delete' && [...items.values()].some(other => other.ref?.id === item.id))
        return { status: 409, text: 'The definition is referenced' };
      items.delete(item.id);
      if (fault === 'stale-delete') stale.push(item);
      return { status: 204 };
    }
    assert.fail(`Unexpected fake request ${method} ${path}`);
  };
  return { request, items, calls };
}

async function runFakeValueConstraints(fault) {
  const fake = fakeValueConstraintStack(fault), report = { checks: [] };
  const fixtures = new Fixtures({ request: fake.request, owner: 'o', reader: 'r', scope: 'SearchCorpusabc123',
    report: { fixtures: [], mutations: [] } });
  fixtures.bodies.set('root', { '@id': 'https://repo.test/folders/root' });
  let error;
  try {
    await runValueConstraints({ fixtures, request: fake.request, check: recorder(report), timing: { timeoutMs: 0 },
      settleMs: 0, sleep: async () => {} });
  } catch (caught) { error = caught; }
  return { fake, fixtures, report, error, outcome: completion(report, valueConstraintChecks) };
}

test('the value-constraint phase records every planned check against a correct stack and leaves nothing behind', async () => {
  const { fake, fixtures, report, error, outcome } = await runFakeValueConstraints();
  assert.equal(error, undefined);
  assert.deepEqual(outcome.failed, [], JSON.stringify(report.checks.filter(item => item.status === 'fail')));
  assert.equal(outcome.complete, true);
  const creates = fake.calls.filter(call => call.method === 'POST');
  assert.deepEqual(creates.map(call => call.path.split('?')[0]), ['/value-constraints', '/template-fields', '/value-constraints', '/template-fields']);
  assert.ok(creates.every(call => call.options.contentType === 'application/yaml' && call.path.includes('folder_id=')));
  // Every search stays inside the run token, also in isolated mode, so no other artifact can match.
  assert.ok(fake.calls.filter(call => /^\/search(-deep)?\?/.test(call.path) && call.path.includes('q='))
    .every(call => new URL(call.path, 'https://x').searchParams.get('q').startsWith('SearchCorpusabc123 AND (')));
  assert.ok(fake.calls.filter(call => call.path.startsWith('/search/term-sources'))
    .every(call => new URL(call.path, 'https://x').searchParams.get('q') === 'vc-searchcorpusabc123'));
  assert.equal(fake.items.size, 0, 'The phase deletes its fixtures itself');
  assert.deepEqual(await fixtures.cleanup(), []);
});

for (const [fault, expected] of [
  ['ignores-types', { rejects: /indexed as published/ }],
  ['leaks-revoked', { failed: ['access/revoked/immediate/reader/search', 'access/revoked/settled/search-deep'] }],
  ['leaks-metadata', { failed: ['access/private/reader/search', 'access/shared/observer/search-deep',
    'access/revoked/immediate/reader/search'] }],
  ['leaks-field', { failed: ['access/shared/field-private/search', 'access/shared/field-private/search-deep'] }],
  ['stale-delete', { failed: ['deletion/definition-unsearchable/search', 'deletion/stays-unsearchable'] }],
  ['unrefused-delete', { failed: ['deletion/bound-refused', 'deletion/bound-retained'], rejects: /delete vc-definition/ }],
  ['ignores-answers', { rejects: /listed answers indexed/ }],
  ['widens-ordinary-search', { failed: ['answers/ordinary-search-ignores-answers/search'] }],
  ['lists-unreadable-vocabularies', { failed: ['vocabularies/private', 'vocabularies/revoked'] }],
  ['omits-vocabularies', { failed: ['vocabularies/listed', 'vocabularies/shared'] }],
  ['omits-datatype', { failed: ['projection/datatype/search', 'projection/datatype/search-deep'] }],
]) test(`the value-constraint phase cannot pass when the stack ${fault}`, async () => {
  const { error, outcome } = await runFakeValueConstraints(fault);
  if (expected.rejects) assert.match(error?.message ?? '', expected.rejects);
  else assert.equal(error, undefined);
  for (const id of expected.failed ?? []) assert.ok(outcome.failed.includes(`value-constraint/${id}`), `${fault} did not fail ${id}`);
  assert.equal(outcome.complete && !outcome.failed.length, false);
});

test('a required phase that stops early leaves its checks missing rather than passed', async () => {
  const report = { checks: [] };
  const fixtures = new Fixtures({ request: async () => ({ status: 503, text: 'unavailable' }), owner: 'o', reader: 'r',
    scope: 'SearchCorpusabc123', report: { fixtures: [], mutations: [] } });
  fixtures.bodies.set('root', { '@id': 'root' });
  await assert.rejects(runValueConstraints({ fixtures, request: fixtures.request, check: recorder(report) }), /create vc-definition/);
  const outcome = completion(report, expectedChecks({ tier: 'rest' }));
  assert.deepEqual(outcome.missing.filter(id => id.startsWith('value-constraint/')), valueConstraintChecks);
  assert.equal(outcome.complete, false);
});
