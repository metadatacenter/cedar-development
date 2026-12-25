import test from 'node:test';
import assert from 'node:assert/strict';
import { withSuite, summary } from './lib.mjs';
import { run } from './suites/freeze.mjs';

let sequence = 0;
const answer = (status, body = {}) => new Response(status === 204 ? null : JSON.stringify(body), { status });

async function exercise(t, fetch) {
  t.mock.method(console, 'log', () => {});
  t.mock.method(console, 'error', () => {});
  t.mock.method(globalThis, 'fetch', fetch);
  const name = `freeze-regression-${sequence++}`;
  let failure;
  try {
    await withSuite(name, () => run({ user1: { auth: 'offline' }, folderId: 'offline-folder' }));
  } catch (error) { failure = error; }
  return { ...summary([name]), failure };
}

test('only a 404 capability response permits the ten freeze skips', async t => {
  let requests = 0;
  const result = await exercise(t, (_url, options) => {
    assert.equal(options.method, 'GET');
    requests++;
    return answer(404);
  });
  assert.equal(requests, 2);
  assert.equal(result.failure, undefined);
  assert.equal(result.failed, 0);
  assert.equal(result.skipped, 10);
});

for (const status of [204, 401, 403, 500, 502, 503]) {
  test(`HTTP ${status} discovery fails even when the other vocabulary is absent`, async t => {
    let requests = 0;
    const result = await exercise(t, () => answer(++requests === 1 ? 404 : status));
    assert.match(result.failure?.message ?? '', new RegExp(`HTTP ${status}`));
    assert.equal(result.skipped, 0);
  });
}

test('malformed successful discovery and transport errors cannot become skips', async t => {
  const malformed = await exercise(t, () => answer(200, {}));
  assert.match(malformed.failure?.message ?? '', /no version id/);
  assert.equal(malformed.skipped, 0);
  const unavailable = await exercise(t, () => { throw new Error('connection refused'); });
  assert.match(unavailable.failure?.message ?? '', /connection refused/);
  assert.equal(unavailable.skipped, 0);
});

test('available vocabularies exercise both publication and refusal', async t => {
  const previous = process.env.CEDAR_ARTIFACT_SERVICE_API_KEY;
  process.env.CEDAR_ARTIFACT_SERVICE_API_KEY = 'offline-service-key';
  t.after(() => {
    if (previous === undefined) delete process.env.CEDAR_ARTIFACT_SERVICE_API_KEY;
    else process.env.CEDAR_ARTIFACT_SERVICE_API_KEY = previous;
  });
  const id = 'https://repo.example/templates/offline';
  const refusals = new Map();
  let pinnedClasses;
  const result = await exercise(t, (url, options) => {
    if (url.includes('/versions/current?source_acronym=')) return answer(200, { id: 'issva-version' });
    if (url.includes('/versions/current?collection=')) return answer(200, { id: 'vs-version' });
    if (options.method === 'POST' && url.includes('/templates?')) {
      const template = JSON.parse(options.body);
      const sets = template.properties['Ontology Value Field']._valueConstraints.valueSets;
      const classes = template.properties['Classes Value Field']._valueConstraints.classes;
      const cause = sets.some(entry => entry.vsCollection === 'ZZVS') ? 'collection'
          : classes.some(entry => entry.source === 'ZZNOCLASS') ? 'source'
          : classes.some(entry => entry.uri.endsWith('ISSVA_CEDAR_MISSING')) ? 'class' : null;
      if (cause) {
        refusals.set(cause, template);
        return answer(201, { '@id': id + '-' + cause });
      }
      pinnedClasses = classes.map(entry => ({ ...entry, version: { id: 'issva-version' } }));
      return answer(201, { '@id': id });
    }
    for (const [cause, draft] of refusals) {
      if (options.method === 'PATCH' && url.endsWith(`-${cause}/publication`))
        return answer(503, { errorKey: 'pinnedVersionUnavailable' });
      if (options.method === 'GET' && url.endsWith(`-${cause}`)) return answer(200, draft);
    }
    if (options.method === 'PATCH' && url.endsWith('/publication')) return answer(200);
    if (options.method === 'GET' && url.includes('/templates/')) return answer(200, {
      _valueConstraints: {
        ontologies: [{ acronym: 'ISSVA', version: { id: 'issva-version' } }],
        branches: [{ version: { id: 'issva-version' } }],
        classes: pinnedClasses,
        valueSets: [{ vsCollection: 'EPA-PFAS', version: { id: 'vs-version' } }],
      },
    });
    throw new Error(`Unexpected request: ${options.method} ${url}`);
  });
  assert.equal(result.failure, undefined);
  assert.deepEqual([...refusals.keys()], ['collection', 'source', 'class']);
  assert.equal(result.passed, 10);
  assert.equal(result.failed, 0);
  assert.equal(result.skipped, 0);
});
