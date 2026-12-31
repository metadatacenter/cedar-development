import assert from 'node:assert/strict';
import { definitions } from './corpus.mjs';
import { hiddenFromReader, expectedAliases, journeyInventory as journeyScenarios } from './queries.mjs';
import { maintenanceChecks } from './maintenance.mjs';
import { valueConstraintChecks } from './value-constraints.mjs';
import { contentMatrix, accessMatrix, accessConfigurations, accessStates, pagingMatrix, protocolMatrix, lifecycleChecks } from './matrix.mjs';
import { exactResults, assertNoDisclosure, assertSearchLinks, converge, searchPath, walkSearch, resultMetadata, resultAuthority } from './assertions.mjs';
import { drainPool, workerCount } from '../scheduler.mjs';
import { timedPhase } from './execution.mjs';
import { transitionChecks } from './transitions.mjs';

export function recorder(report, checkpoint = () => {}) {
  const seen = new Set();
  return async (id, action) => {
    assert.ok(!seen.has(id), `Matrix cell executed twice: ${id}`);
    seen.add(id);
    const start = Date.now();
    let failed = false;
    try {
      const detail = await action();
      report.checks.push({ id, status: 'pass', elapsedMs: Date.now() - start, ...(detail ? { detail } : {}) });
    } catch (error) {
      failed = true;
      report.checks.push({ id, status: 'fail', elapsedMs: Date.now() - start, message: error.message });
    }
    checkpoint(failed);
  };
}
export function completion(report, expected) {
  const actual = report.checks.map(check => check.id);
  const missing = expected.filter(id => !actual.includes(id));
  const unexpected = actual.filter(id => !expected.includes(id));
  return { missing, unexpected, failed: report.checks.filter(check => check.status === 'fail').map(check => check.id),
    complete: missing.length === 0 && unexpected.length === 0 && new Set(actual).size === actual.length };
}

export async function awaitCorpus(fixtures, request, report, isolated = false) {
  for (const actor of ['owner', 'reader']) {
    const expected = definitions.filter(spec => actor === 'owner' || !hiddenFromReader.has(spec.alias)).map(spec => fixtures.id(spec.alias));
    const test = { query: isolated ? '*' : fixtures.scope, types: ['field', 'element', 'template', 'instance'] };
    for (const endpoint of isolated ? ['search', 'search-deep'] : ['search']) {
      report.readiness.push({ actor, endpoint, expectedCount: expected.length, ...await converge(async () => {
        exactResults(await request(actor, 'GET', searchPath(test, '', { endpoint })), expected);
      }, { describe: `${actor} ${endpoint} whole-corpus baseline` }) });
    }
  }
}

export async function runRest({ fixtures, request, report, scope, check, workers = 4, interrupted = () => false }) {
  workerCount(workers);
  const reads = (rows, action) => drainPool(rows, workers, row => check(row.id, () => action(row)), interrupted);
  const metadata = new Map(definitions.map(spec => [fixtures.id(spec.alias), { name: spec.name, kind: spec.kind }]));
  await timedPhase(report, 'content', () => reads(contentMatrix, async row => {
    const path = searchPath(row.test, scope, { endpoint: row.endpoint });
    const response = await request(row.actor, 'GET', path);
    exactResults(response, row.expected.map(alias => fixtures.id(alias)));
    resultMetadata(response, metadata);
    assertSearchLinks(response, row.test, scope);
  }));
  await timedPhase(report, 'paging', () => reads(pagingMatrix, row => walkSearch(
    path => request(row.actor, 'GET', path), row.test, scope,
    expectedAliases(row.test, row.actor).map(alias => fixtures.id(alias)), { continuation: row.mode === 'continuation' })));

  await timedPhase(report, 'protocol', () => reads(protocolMatrix, async row => {
    const params = new URLSearchParams({ limit: '1' });
    if (row.test === 'malformed-query') params.set('q', '"Rad');
    if (row.test === 'template-query-conflict') {
      params.set('resource_types', 'template');
      params.set('is_based_on', fixtures.id('catalog-template'));
    }
    if (row.test.startsWith('identifier-')) {
      params.set('id', fixtures.id('catalog-template'));
      params.set(row.test === 'identifier-offset' ? 'offset' : 'continuation', row.test === 'identifier-offset' ? '1' : 'garbage');
    }
    const reply = await request(row.actor, 'GET', `/${row.endpoint}?${params}`);
    if (row.test === 'identifier-offset') {
      exactResults(reply, [], { total: false });
      assert.equal(reply.body.totalCount, 1, 'Identifier total must remain independent of the page');
    } else assert.equal(reply.status, 400, 'Invalid search must be refused instead of ignoring a selector');
  }));

  // Each configuration owns its independent instance and folders. Permission changes never touch
  // existing user groups, home ACLs, or other configurations, so independent configurations can
  // overlap across workers while each configuration finishes every read before its next grant change.
  const configReadWorkers = Math.max(1, Math.min(2, workers));
  await timedPhase(report, 'access', () => drainPool([...accessConfigurations.entries()], workers, async ([number, config]) => {
    const alias = `SearchAccess${number}`, parent = `access-parent-${number}`, child = `access-child-${number}`;
    await fixtures.folder(parent, fixtures.id('root'));
    await fixtures.folder(child, fixtures.id(parent));
    await fixtures.mutable(alias, fixtures.id(child));
    const id = fixtures.id(alias);
    const testFor = query => ({ query: query === 'value' ? `Notes:${alias}` : alias, types: ['instance'] });
    await converge(async () => exactResults(await request('owner', 'GET', searchPath(testFor('name'), scope)), [id]),
      { describe: `${alias} owner indexed before absence checks` });
    for (const state of accessStates) {
      if (state !== 'private') {
        const grant = state === 'granted';
        const target = config.source.includes('inherited') ? parent : alias;
        const kind = config.source === 'inherited' ? 'direct' : config.source === 'everybody-inherited' ? 'everybody' : config.source;
        await fixtures.permissions(target, !grant ? {} : config.source === 'direct-and-everybody'
          ? { direct: config.role, everybody: 'viewer' } : { [kind]: config.role });
        if (!grant) {
          // Security assertion is immediate; eventual index cleanup must not hide a disclosure.
          for (const endpoint of ['search', 'search-deep']) for (const actor of ['reader', 'observer'])
            assertNoDisclosure(await request(actor, 'GET', searchPath(testFor('value'), scope, { endpoint })), [id]);
        }
        // A reader's access is checked live, so a refusal does not show that the index has caught up. The
        // owner keeps access, and only the index tells whether the artifact is still shared with everybody.
        const everybody = config.source.includes('everybody');
        await converge(async () => {
          exactResults(await request('reader', 'GET', searchPath(testFor('name'), scope)), grant ? [id] : []);
          if (everybody) exactResults(await request('owner', 'GET', searchPath({ ...testFor('name'),
            parameters: { sharing: 'shared-with-everybody' } }, scope)), grant ? [id] : []);
        }, { describe: `${config.source}/${config.role}/${state} projection` });
      }
      const read = await request('reader', 'GET', fixtures.path(alias));
      assert.equal(read.status, state === 'granted' ? 200 : 403, 'Graph read and declared permission state differ');
      // Finish every read in this state before changing this configuration's grant or moving on.
      await drainPool(accessMatrix.filter(row => row.source === config.source && row.role === config.role && row.state === state),
        configReadWorkers, row => check(row.id, async () => {
          const response = await request(row.actor, 'GET', searchPath({ ...testFor(row.query), parameters: { sharing: row.sharing } }, scope,
            { endpoint: row.endpoint }));
          exactResults(response, row.visible ? [id] : []);
          for (const hit of response.body.resources) resultAuthority(hit, config.role, row.actor === 'owner');
        }), interrupted);
    }
  }, interrupted));
  await timedPhase(report, 'lifecycle', () => lifecycle({ fixtures, request, scope, check }));
}

async function lifecycle({ fixtures: f, request, scope, check }) {
  const test = query => ({ query, types: ['instance'] });
  const search = (actor, query) => request(actor, 'GET', searchPath(test(query), scope));
  const expect = (actor, query, ids) => exactResultsSearch(actor, query, ids);
  async function exactResultsSearch(actor, query, ids) { exactResults(await search(actor, query), ids); }
  const settled = (actor, query, ids) => converge(() => expect(actor, query, ids), { describe: `${actor}: ${query}` });
  const record = (key, action) => check(`lifecycle/${key}`, action);
  const runRecord = async () => {
    const alias = 'SearchLifecycleRecord';
    await f.mutable(alias);
    const id = f.id(alias);
  await settled('owner', alias, [id]);
  await settled('owner', `Notes:${alias}`, [id]);
  await f.update(alias, body => { body['schema:name'] = `${f.scope} Renamedlifecycle`; body.Notes = { '@value': 'Changedlifecycle' }; });
  await record('rename-new', () => settled('owner', 'Renamedlifecycle', [id]));
  await record('rename-old-gone', () => settled('owner', alias, []));
  await record('value-new', () => settled('owner', 'Notes:Changedlifecycle', [id]));
  await record('value-old-gone', () => settled('owner', `Notes:${alias}`, []));

  await f.update(alias, body => {
    body['@context'].topic = 'https://example.org/search-corpus/properties/topic';
    body.topic = { '@id': 'https://example.org/terms/lifecycle-old', 'rdfs:label': 'Oldlifeterm' };
  });
  await settled('owner', 'topic:https://example.org/terms/lifecycle-old', [id]);
  await settled('owner', 'topic:Oldlifeterm', [id]);
  await f.update(alias, body => { body.topic = { '@id': 'https://example.org/terms/lifecycle-new', 'rdfs:label': 'Newlifeterm' }; });
  await record('term-uri-new', () => settled('owner', 'topic:https://example.org/terms/lifecycle-new', [id]));
  await record('term-uri-old-gone', () => settled('owner', 'topic:https://example.org/terms/lifecycle-old', []));
  await record('term-label-new', () => settled('owner', 'topic:Newlifeterm', [id]));
  await record('term-label-old-gone', () => settled('owner', 'topic:Oldlifeterm', []));

  await f.permissions(alias, { direct: 'viewer', group: 'viewer' });
  await record('overlap-granted', () => settled('reader', 'Notes:Changedlifecycle', [id]));
  await f.permissions(alias, { direct: 'viewer' });
  await record('overlap-group-removed', () => settled('reader', 'Notes:Changedlifecycle', [id]));
  await f.permissions(alias, {});
  await record('overlap-last-grant-removed', async () => {
    assertNoDisclosure(await search('reader', 'Notes:Changedlifecycle'), [id]);
    await settled('reader', 'Notes:Changedlifecycle', []);
  });
  await f.permissions(alias, { group: 'viewer' });
  await record('membership-granted', () => settled('reader', 'Notes:Changedlifecycle', [id]));
  await f.membership(false);
  await record('membership-removed', async () => {
    assert.equal((await request('reader', 'GET', f.path(alias))).status, 403);
    assertNoDisclosure(await search('reader', 'Notes:Changedlifecycle'), [id]);
    await settled('reader', 'Notes:Changedlifecycle', []);
  });
  await f.membership(true);
  await record('membership-restored', () => settled('reader', 'Notes:Changedlifecycle', [id]));
  await f.permissions(alias, {});
  await settled('reader', 'Notes:Changedlifecycle', []);
  await f.move(alias, 'inherited-child');
  await record('move-inherited-grant', () => settled('reader', 'Notes:Changedlifecycle', [id]));
  await f.move(alias, 'root');
  await record('move-private-revocation', async () => {
    assertNoDisclosure(await search('reader', 'Notes:Changedlifecycle'), [id]);
    await settled('reader', 'Notes:Changedlifecycle', []);
  });
  await f.remove(alias);
  await record('delete-removes-content', () => settled('owner', 'Notes:Changedlifecycle', []));
  await record('delete-read-404', async () => assert.equal((await request('owner', 'GET', f.path(alias))).status, 404));
  };
  const runContinuation = async () => {
    const pitIds = await Promise.all([0, 1, 2].map(async i => {
      const key = `SearchContinuation${i}`;
      const pitId = await f.mutable(key);
      await f.update(key, body => { body.Notes = { '@value': 'Continuationwitness' }; });
      await f.permissions(key, { direct: 'viewer' });
      return pitId;
    }));
  await settled('reader', 'Notes:Continuationwitness', pitIds);
  const pitTest = test('Notes:Continuationwitness');
  const first = await request('reader', 'GET', searchPath(pitTest, scope, { endpoint: 'search-deep', limit: 1, continuation: 'start' }));
  assert.equal(first.status, 200);
  assert.equal(first.body.resources.length, 1);
  assert.equal(first.body.totalCount, pitIds.length, 'Continuation starts with the complete permitted snapshot count');
  assert.ok(first.body.continuation, 'Three hits at limit one must produce a continuation');
  await record('continuation-cross-user-refused', async () => {
    const reply = await request('owner', 'GET', searchPath(pitTest, scope,
      { endpoint: 'search-deep', limit: 1, continuation: first.body.continuation }));
    assert.equal(reply.status, 400, 'Continuation must be bound to its caller');
  });
  await record('continuation-sharing-change-refused', async () => {
    const reply = await request('reader', 'GET', searchPath({ ...pitTest, parameters: { sharing: 'shared-with-everybody' } }, scope,
      { endpoint: 'search-deep', limit: 1, continuation: first.body.continuation }));
    assert.equal(reply.status, 400, 'Continuation must be bound to its sharing view');
  });
  await Promise.all([0, 1, 2].map(i => f.permissions(`SearchContinuation${i}`, {})));
  await record('continuation-revocation', async () => {
    let token = first.body.continuation;
    const seen = new Set();
    for (let page = 0; token && page < 5; page++) {
      assert.ok(!seen.has(token), 'Revoked continuation must advance through denied rows');
      seen.add(token);
      const response = await request('reader', 'GET', searchPath(pitTest, scope, { endpoint: 'search-deep', limit: 1, continuation: token }));
      assertNoDisclosure(response, pitIds);
      assert.equal(response.body.resources.length, 0);
      assert.equal(response.body.totalCount, first.body.totalCount, 'Revocation must not rewrite the continuation snapshot count');
      token = response.body.continuation;
    }
    assert.ok(!token, 'Revoked continuation did not terminate');
  });
  };
  await Promise.all([runRecord(), runContinuation()]);
}

export const restCheckIds = [...contentMatrix, ...pagingMatrix, ...protocolMatrix, ...accessMatrix].map(row => row.id).concat(lifecycleChecks, transitionChecks);

// The checks a live run must record before it can pass. A required phase that did not run leaves its
// checks missing, and a missing check fails the run.
export function expectedChecks({ tier = 'rest', maintenance = false } = {}) {
  return [...(tier !== 'journey' ? restCheckIds : []), ...(maintenance ? maintenanceChecks : []),
    ...(tier !== 'journey' ? valueConstraintChecks : []),
    ...(tier !== 'rest' ? journeyScenarios.map(item => `journey/${item.id}`) : [])];
}
