import assert from 'node:assert/strict';
import { baseBody } from './corpus.mjs';
import { queries, expectedAliases } from './queries.mjs';
import { exactResults, converge, searchPath } from './assertions.mjs';

const endpoints = ['search', 'search-deep'];
const versions = ['all', 'latest', 'latest-by-status'];
const statuses = ['all', 'bibo:draft', 'bibo:published'];
export const transitionChecks = [
  ...['direct', 'inherited'].flatMap(source => ['editor', 'manager'].map(role => `public-authority/${source}/${role}-refused`)),
  ...endpoints.flatMap(endpoint => ['admin-corpus', 'anonymous-query', 'anonymous-id', 'anonymous-continuation']
    .map(test => `identity/${test}/${endpoint}`)),
  ...['draft', 'published'].flatMap(state => endpoints.map(endpoint => `publication/${state}/${endpoint}`)),
  ...versions.flatMap(version => statuses.flatMap(status => endpoints.map(endpoint => `publication/${version}/${status}/${endpoint}`))),
  ...['owner', 'reader'].flatMap(actor => endpoints.flatMap(endpoint => ['attached', 'other'].flatMap(category =>
    ['inside', 'before', 'after'].map(window => `filters/${actor}/${endpoint}/${category}/${window}`)))),
  ...['closed', 'open', 'closed-again'].flatMap(state => [
    `openview/${state}/anonymous-read`,
    ...endpoints.flatMap(endpoint => ['reader', 'anonymous'].map(actor => `openview/${state}/${actor}/${endpoint}`)),
  ]),
];

const ok = (response, codes = [200]) => {
  assert.ok(codes.includes(response.status), `Expected ${codes}, received ${response.status}: ${response.text ?? ''}`);
  return response;
};

export async function runTransitions({ fixtures: f, request, scope, check }) {
  const publicCases = ['direct', 'inherited'].flatMap(source => ['editor', 'manager'].map(role => [source, role]));
  await Promise.all(publicCases.map(async ([source, role]) => {
    const alias = `SearchPublic${source}${role}`, parent = `${alias}Parent`;
    await f.folder(parent, f.id('root'));
    await f.mutable(alias, f.id(parent));
    const target = source === 'direct' ? alias : parent;
    await f.permissions(target, { everybody: 'viewer' });
    const query = { query: `Notes:${alias}`, types: ['instance'] };
    await converge(async () => exactResults(await request('reader', 'GET', searchPath(query, scope)), [f.id(alias)]), { describe: 'public Viewer grant' });
    await check(`public-authority/${source}/${role}-refused`, async () => {
      const path = f.path(target) + '/permissions';
      const before = ok(await request('owner', 'GET', path));
      const response = await request('owner', 'PUT', path, { owner: { '@id': f.owner }, userPermissions: [],
        groupPermissions: [{ group: { '@id': f.everybody }, role }] }, { conditional: true });
      assert.equal(response.status, 400, 'Everyone accepts Viewer only');
      assert.deepEqual(ok(await request('owner', 'GET', path)).body, before.body, 'Rejected public authority changed the ACL');
      for (const endpoint of endpoints) for (const actor of ['reader', 'observer']) {
        const result = await request(actor, 'GET', searchPath(query, scope, { endpoint }));
        exactResults(result, [f.id(alias)]);
        assert.equal(result.body.resources[0].currentUserPermissions.role, 'viewer');
        assert.ok(!result.body.resources[0].currentUserPermissions.capabilities.includes('updateResource'));
        assert.ok(!result.body.resources[0].currentUserPermissions.capabilities.includes('manageGrants'));
      }
    });
  }));
  await Promise.all([
    (async () => {
  const corpus = queries.find(test => test.id === 'private-twin-phrase');
  for (const endpoint of endpoints) {
    await check(`identity/admin-corpus/${endpoint}`, () => converge(async () => {
      exactResults(await request('admin', 'GET', searchPath(corpus, scope, { endpoint })), expectedAliases(corpus, 'owner').map(alias => f.id(alias)));
    }, { describe: 'administrator corpus visibility' }));
    for (const kind of ['query', 'id', 'continuation']) await check(`identity/anonymous-${kind}/${endpoint}`, async () => {
      const path = kind === 'id' ? `/${endpoint}?id=${encodeURIComponent(f.id('private-template'))}`
        : searchPath(corpus, scope, { endpoint, ...(kind === 'continuation' ? { continuation: 'start' } : {}) });
      const response = await request('anonymous', 'GET', path);
      assert.equal(response.status, 401, 'Normal search requires authentication, even for public artifacts');
      assert.ok(!JSON.stringify(response.body).includes(f.id('private-template')), 'Anonymous refusal disclosed an artifact');
    });
  }

    })(),
    (async () => {
  const name = `${f.scope} VersionTransition`;
  const published = await f.create('version-original', 'templates', baseBody('template', name, f.scope), { folder: f.id('root') });
  const query = { query: 'VersionTransition', types: ['template'] };
  for (const state of ['draft', 'published']) {
    if (state === 'published') ok(await request('owner', 'PATCH', f.path('version-original') + '/publication', { newVersion: '1.0.0' }, { headers: { 'If-Match': '*' } }), [200, 201]);
    for (const endpoint of endpoints) await check(`publication/${state}/${endpoint}`, () => converge(async () => {
      exactResults(await request('owner', 'GET', searchPath({ ...query, parameters: { publication_status: `bibo:${state}` } }, scope, { endpoint })), [published]);
      exactResults(await request('owner', 'GET', searchPath({ ...query, parameters: { publication_status: state === 'draft' ? 'bibo:published' : 'bibo:draft' } }, scope, { endpoint })), []);
    }, { describe: `publication ${state}` }));
  }
  const draft = await f.create('version-successor', 'templates', { '@id': published, folderId: f.id('root'), newVersion: '1.0.1', propagateSharing: false },
    { createPath: '/command/create-draft-artifact', statuses: [200, 201] });
  await converge(async () => exactResults(await request('owner', 'GET', searchPath(query, scope)), [published, draft]), { describe: 'version successor indexed' });
  for (const version of versions) for (const status of statuses) for (const endpoint of endpoints)
    await check(`publication/${version}/${status}/${endpoint}`, async () => {
      const expected = [
        ...(version !== 'latest' && status !== 'bibo:draft' ? [published] : []),
        ...(status !== 'bibo:published' ? [draft] : []),
      ];
      exactResults(await request('owner', 'GET', searchPath({ ...query, parameters: { version, publication_status: status } }, scope, { endpoint })), expected);
    });

    })(),
    (async () => {
  const root = ok(await request('admin', 'GET', '/categories/root')).body['@id'];
  for (const alias of ['filter-category', 'other-category']) {
    await f.create(alias, 'categories', { 'schema:name': `${f.scope} ${alias}`, 'schema:description': f.scope,
      'schema:identifier': `${f.scope}-${alias}`, parentCategoryId: root }, { actor: 'admin' });
  }
  await f.mutable('SearchDateCategory');
  await f.permissions('SearchDateCategory', { direct: 'viewer' });
  ok(await request('admin', 'POST', '/command/attach-categories', { artifactId: f.id('SearchDateCategory'), categoryIds: [f.id('filter-category')] }), [200, 201, 204]);
  const details = ok(await request('owner', 'GET', f.path('SearchDateCategory') + '/details')).body;
  const modified = Date.parse(details['pav:lastUpdatedOn']);
  assert.ok(Number.isFinite(modified), 'Stored artifact must expose its modification instant');
  const filterQuery = { query: 'Notes:SearchDateCategory', types: ['instance'] };
  await converge(async () => exactResults(await request('reader', 'GET', searchPath({ ...filterQuery, parameters: { category_id: f.id('filter-category') } }, scope)), [f.id('SearchDateCategory')]), { describe: 'category projection' });
  for (const actor of ['owner', 'reader']) for (const endpoint of endpoints) for (const category of ['attached', 'other']) for (const window of ['inside', 'before', 'after'])
    await check(`filters/${actor}/${endpoint}/${category}/${window}`, async () => {
      const shift = window === 'before' ? -2 : window === 'after' ? 1 : 0;
      const parameters = { category_id: f.id(category === 'attached' ? 'filter-category' : 'other-category'),
        modified_after: new Date(modified + shift).toISOString(), modified_before: new Date(modified + shift + 1).toISOString() };
      exactResults(await request(actor, 'GET', searchPath({ ...filterQuery, parameters }, scope, { endpoint })), category === 'attached' && window === 'inside' ? [f.id('SearchDateCategory')] : []);
    });

    })(),
    (async () => {
  await f.mutable('SearchOpenView');
  const openQuery = { query: 'Notes:SearchOpenView', types: ['instance'] };
  await converge(async () => exactResults(await request('owner', 'GET', searchPath(openQuery, scope)), [f.id('SearchOpenView')]), { describe: 'OpenView fixture indexed' });
  for (const state of ['closed', 'open', 'closed-again']) {
    if (state !== 'closed') {
      const current = ok(await request('owner', 'GET', f.path('SearchOpenView') + '/details'));
      ok(await request('owner', 'PATCH', f.path('SearchOpenView'), { isOpen: state === 'open' }, { conditional: true, current }));
    }
    await check(`openview/${state}/anonymous-read`, async () => {
      const response = await request('anonymous', 'GET', f.path('SearchOpenView'), undefined, { server: 'openview' });
      assert.equal(response.status, state === 'open' ? 200 : 401);
      if (state === 'open') assert.equal(response.body['@id'], f.id('SearchOpenView'));
    });
    for (const endpoint of endpoints) for (const actor of ['reader', 'anonymous']) await check(`openview/${state}/${actor}/${endpoint}`, async () => {
      const response = await request(actor, 'GET', searchPath(openQuery, scope, { endpoint }));
      if (actor === 'anonymous') assert.equal(response.status, 401);
      else exactResults(response, []); // Anonymous openness does not grant authenticated search access.
    });
  }
    })(),
  ]);
}
