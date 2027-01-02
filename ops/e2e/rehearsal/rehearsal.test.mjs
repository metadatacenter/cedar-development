import assert from 'node:assert/strict';
import { createPublicKey, generateKeyPairSync, verify } from 'node:crypto';
import test from 'node:test';
import { compareInventories, differences, pageDifference } from './compare.mjs';
import { signed, wrongIssuers } from './issuers.mjs';
import { ABSENT, after, random, sortJobs, unexpectedStates } from './outcomes.mjs';
import { STAMP } from './stamp.mjs';
import { compareStores } from './stores.mjs';
import { stampOf } from '../rest/leftover-stamps.mjs';
import { compareImages } from '../../testing/review-visual-baselines.mjs';

const inventory = () => ({
  artifacts: { t1: { kind: 'template', document: { status: 200, body: { 'schema:name': 'A' } }, seenByUser2: 200 } },
  folders: { f1: { contents: ['t1'] } },
  homes: {
    user3: { folder: { status: 200, body: { '@id': 'h3', 'schema:name': 'Ann Lee' } },
      permissions: { status: 200, body: { owner: 'u3' } }, contents: { status: 200, ids: ['f3'] } },
    user4: { folder: { status: 200, body: { '@id': 'h4', 'schema:name': 'Ann Lee (2)' } },
      permissions: { status: 200, body: { owner: 'u4' } }, contents: { status: 200, ids: ['f4'] } },
  },
  recordedHomes: { u3: 'h3', u4: 'h4' },
  groups: { g1: { members: { users: ['u1'] } } },
  found: { user1: ['t1'] },
  open: 200,
  profiles: { user1: { id: 'u1', homeFolderId: 'h1', apiKeys: 1, roles: ['r1'], permissions: ['p1'] } },
  accounts: [{ id: 'u1', username: 'one', credentials: [{ id: 'c1' }], links: [] }],
  categories: { status: 200, body: { '@id': 'root', 'schema:name': 'Root', children: [
    { '@id': 'cadsr', 'schema:name': 'NCI caDSR', parentCategoryId: 'root', children: [{ '@id': 'c2', 'schema:name': 'Filed', parentCategoryId: 'cadsr' }] }] } },
  schema: { neo4j: { constraints: [{ name: 'k1' }], indexes: [{ name: 'i1', state: 'ONLINE' }] },
    mongo: { templates: { count: 1, indexes: [{ key: { '@id': 1 }, unique: true }] } },
    mysql: { columns: ['cedar_log\trequest\tid\tbigint\tNO'] } },
  stores: [], jobs: [], queues: { q: 0 },
});
const failuresAfter = change => { const next = inventory(); change(next); return compareInventories(inventory(), next).failures; };

test('the REST smoke does not take what a rehearsal leaves behind for its own leftovers', () => {
  assert.match(STAMP, /^\d{14}$/);
  for (const name of [`Rehearsal workspace ${STAMP}`, `Rehearsal ${STAMP}`, `Fault worker-kill ${STAMP} 1.2`]) {
    assert.equal(stampOf(name), null, name);
  }
});

test('an unchanged installation compares equal', () => {
  const { failures, changes, compared } = compareInventories(inventory(), inventory());
  assert.deepEqual([failures, changes], [[], []]);
  assert.ok(compared > 8);
});

test('every kind of loss is a failure', () => {
  const losses = {
    'a document field': next => { next.artifacts.t1.document.body['schema:name'] = 'B'; },
    'an artifact': next => { delete next.artifacts.t1; },
    'another reader\'s access': next => { next.artifacts.t1.seenByUser2 = 403; },
    'a folder entry': next => { next.folders.f1.contents = []; },
    'a member': next => { next.groups.g1.members.users = []; },
    'a search result': next => { next.found.user1 = []; },
    'a search result that should not be visible': next => { next.found.user1.push('t2'); },
    'a credential': next => { next.accounts[0].credentials = []; },
    'an account': next => { next.accounts = []; },
    'a role': next => { next.profiles.user1.roles = []; },
    'a home folder': next => { next.profiles.user1.homeFolderId = 'h2'; },
    'the number in a second person\'s home folder': next => { next.homes.user4.folder.body['schema:name'] = 'Ann Lee'; },
    'access to a second person\'s home folder': next => { next.homes.user4.folder = { status: 403, body: null }; },
    'what a second person\'s home folder holds': next => { next.homes.user4.contents.ids = []; },
    'the owner of a second person\'s home folder': next => { next.homes.user4.permissions.body.owner = 'u3'; },
    'the home folder recorded for a second person': next => { next.recordedHomes.u4 = 'h3'; },
    'a second person\'s home folder': next => { delete next.homes.user4; },
    'a category': next => { next.categories.body.children[0].children = []; },
    'a graph constraint': next => { next.schema.neo4j.constraints = []; },
    'an index still building': next => { next.schema.neo4j.indexes[0].state = 'POPULATING'; },
    'a stored document': next => { next.schema.mongo.templates.count = 0; },
    'a collection index': next => { next.schema.mongo.templates.indexes = []; },
    'a column': next => { next.schema.mysql.columns = []; },
    'agreement between stores': next => { next.stores.push({ problem: 'graph node without a document', id: 't1' }); },
    'a drained outbox': next => { next.jobs.push({ label: 'CedarVersionProjection', resourceId: 't1' }); },
    'a drained queue': next => { next.queues.q = 2; },
  };
  for (const [what, change] of Object.entries(losses)) assert.equal(failuresAfter(change).length, 1, what);
});

test('two people of one name keep their own home folders', () => {
  const failures = failuresAfter(next => { next.homes = { user3: next.homes.user4, user4: next.homes.user3 }; });
  assert.deepEqual(failures.map(line => line.split(' changed at ')[0]), ['homes user3', 'homes user4']);
});

test('a first inventory without both home folders fails, even when the second agrees with it', () => {
  for (const spoil of [homes => { delete homes.user4; }, homes => { homes.user4.folder = { status: 403, body: null }; }]) {
    const [before, next] = [inventory(), inventory()];
    spoil(before.homes);
    spoil(next.homes);
    assert.deepEqual(compareInventories(before, next).failures, ['the first inventory holds no home folder for user4']);
  }
});

test('an upgrade may add schema and categories and move the caDSR classifications', () => {
  const next = inventory();
  const [cadsr] = next.categories.body.children;
  cadsr.parentCategoryId = 'cde';
  next.categories.body.children = [{ '@id': 'cde', 'schema:name': 'CDE', children: [cadsr] }];
  next.schema.neo4j.indexes.push({ name: 'i2', state: 'ONLINE' });
  next.schema.mysql.columns.push('cedar_log\trequest\textra\tint\tYES');
  next.profiles.user1.permissions.push('p2');
  const { failures, changes } = compareInventories(inventory(), next);
  assert.deepEqual(failures, []);
  assert.equal(changes.length, 5);
});

test('a fuller category and an address reported as the username are changes, and a changed value is not', () => {
  const next = inventory();
  Object.assign(next.accounts[0], { username: 'one@example.org' });
  next.categories.body.children[0].currentUserPermissions = { role: 'viewer' };
  const before = inventory();
  before.accounts[0].email = next.accounts[0].email = 'one@example.org';
  const { failures, changes } = compareInventories(before, next);
  assert.deepEqual([failures, changes.length], [[], 2]);
  next.accounts[0].username = 'two';
  next.categories.body.children[0]['schema:name'] = 'Renamed';
  assert.equal(compareInventories(before, next).failures.length, 2);
});

test('moving any other category is a failure', () => {
  assert.match(failuresAfter(next => {
    const [cadsr] = next.categories.body.children;
    next.categories.body.children.push(cadsr.children.pop());
  })[0], /Filed moved under Root/);
});

test('a difference is reported by its path', () => {
  assert.deepEqual(differences({ a: { b: [1, 2] }, c: 1 }, { a: { b: [1, 3] }, c: 1 }), ['a.b.1']);
  assert.deepEqual(differences({ a: 1 }, null), ['(value)']);
});

test('the stores are compared by identifier, in both directions', () => {
  const agree = { graph: { Template: ['t1'] }, stored: { Template: ['t1'] }, indexed: ['t1', 'f1'], folders: ['f1'] };
  assert.deepEqual(compareStores(agree), []);
  const problems = change => compareStores({ ...agree, ...change }).map(finding => finding.problem);
  assert.deepEqual(problems({ stored: { Template: [] } }), ['graph node without a document']);
  assert.deepEqual(problems({ stored: { Template: ['t1', 't2'] } }), ['document without a graph node']);
  assert.deepEqual(problems({ stored: { Template: ['t1', 't1'] } }), ['identifier stored twice']);
  assert.deepEqual(problems({ indexed: ['f1'] }), ['graph node missing from search']);
  assert.deepEqual(problems({ indexed: ['t1', 'f1', 't9'] }), ['search result without a graph node']);
});

test('only an unanswered or failed write may have either outcome', () => {
  const was = new Set(['v1']);
  assert.deepEqual([...after(was, { intended: 'v2', status: 200 })], ['v2']);
  assert.deepEqual([...after(was, { intended: 'v2', status: 412 })], ['v1']);
  assert.deepEqual([...after(was, { intended: 'v2', status: 503 })], ['v1', 'v2']);
  assert.deepEqual([...after(was, { intended: ABSENT, status: 0 })], ['v1', ABSENT]);
});

test('a lost acknowledged write and a split between stores are both found', () => {
  const expected = new Map([['a', new Set(['v2'])], ['b', new Set([ABSENT, 'v1'])], ['c', new Set(['v1'])]]);
  const all = value => ({ document: value, graph: value, search: value });
  const seen = new Map([['a', all('v1')], ['b', all(ABSENT)], ['c', { ...all('v1'), search: ABSENT }]]);
  assert.deepEqual(unexpectedStates(expected, seen).map(({ id, problem }) => [id, problem]),
    [['a', 'an acknowledged write did not hold'], ['c', 'the stores disagree']]);
  // A share the worker never carried to the index leaves the graph and the index apart.
  assert.deepEqual(unexpectedStates(new Map([['d', new Set(['editor'])]]), new Map([['d', { graph: 'editor', search: 'viewer' }]]), { of: 'share' })
    .map(({ of, problem }) => [of, problem]), [['share', 'the stores disagree']]);
});

test('a recovery record is stuck unless its design keeps it', () => {
  const create = 'CedarArtifactCreateCleanup';
  const sorted = sortJobs([
    { label: create, resourceId: 'a', rechecking: true, parked: false },
    { label: create, resourceId: null, parked: true },
    { label: create, resourceId: 'b', parked: true },
    { label: 'CedarVersionProjection', resourceId: 'c', parked: false },
  ]);
  assert.deepEqual([sorted.rechecking.length, sorted.unidentified.length, sorted.stuck.map(job => job.resourceId)], [1, 1, ['b', 'c']]);
});

test('a seed repeats its sequence', () => {
  const draw = seed => { const next = random(seed); return Array.from({ length: 5 }, next); };
  assert.deepEqual(draw(7), draw(7));
  assert.notDeepEqual(draw(7), draw(8));
  assert.ok(draw(7).every(value => value >= 0 && value < 1));
});

test('a signed token verifies, and each wrong issuer differs from the right one', () => {
  const { privateKey } = generateKeyPairSync('rsa', { modulusLength: 2048 });
  const [head, claims, signature] = signed({ sub: 'u1' }, { kid: 'k1', privateKey }).split('.');
  assert.ok(verify('RSA-SHA256', Buffer.from(`${head}.${claims}`), createPublicKey(privateKey), Buffer.from(signature, 'base64url')));
  assert.equal(JSON.parse(Buffer.from(head, 'base64url')).kid, 'k1');
  const right = 'https://auth.example.com/realms/CEDAR';
  const wrong = Object.values(wrongIssuers(right));
  assert.equal(new Set(wrong).size, wrong.length);
  assert.ok(!wrong.includes(right));
});

test('a page agrees with its approved image unless its size or more than a trace of its pixels changed', () => {
  const page = (width, height, changed = 0) => {
    const data = new Uint8Array(width * height * 4).fill(255);
    for (let pixel = 0; pixel < changed; pixel++) data[pixel * 4] = 0;
    return { width, height, data };
  };
  const against = after => pageDifference(compareImages(page(100, 100), after));
  assert.equal(against(page(100, 100)), null);
  assert.equal(against(page(100, 100, 5)), null);
  assert.match(against(page(100, 100, 6)), /^6 pixels differ \(0\.06%\) in 1 region/);
  assert.equal(against(page(100, 101)), '100×100 became 100×101');
});
