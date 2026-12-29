import assert from 'node:assert/strict';
import test from 'node:test';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import {
  burstRecoveryAssessment, defaultTerminologyLog, durationSeconds, isDockerDeployment, performanceResourceDescriptor, resolveHostPath,
  PERF_PREFIX, parallelLimit, request, runId, runTimestampFromRootName, servedStore, storeMismatch, tokenSubject,
} from '../lib.mjs';

test('run ids are unique stamped identifiers that the cleanup parser accepts', () => {
  const first = runId();
  const second = runId();
  assert.notEqual(first, second);
  const parsed = runTimestampFromRootName(`${PERF_PREFIX} User 17 ${first}`);
  assert.equal(typeof parsed, 'number');
  assert.ok(Math.abs(Date.now() - parsed) < 5_000);
});

test('cleanup parser refuses names outside the exact performance root convention', () => {
  assert.equal(runTimestampFromRootName('REST Suites 2026-08-29T12-00-00'), null);
  assert.equal(runTimestampFromRootName(`${PERF_PREFIX} User 1 not-a-date`), null);
  assert.equal(runTimestampFromRootName(`${PERF_PREFIX} User 1 2026-99-99T99-99-99-999Z-abcdef`), null);
  assert.equal(runTimestampFromRootName(`${PERF_PREFIX} User 1 2026-08-29T12-00-00-000Z-abcdef extra`), null);
});

test('tokenSubject reads the Keycloak subject without needing signing material', () => {
  const header = Buffer.from(JSON.stringify({ alg: 'none' })).toString('base64url');
  const payload = Buffer.from(JSON.stringify({ sub: 'user-123' })).toString('base64url');
  assert.equal(tokenSubject(`${header}.${payload}.signature`), 'user-123');
});

test('a request body carries the media type its method and path take', async t => {
  const sent = [];
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    sent.push([options.method, new URL(url).pathname, options.headers['Content-Type'], options.body]);
    return new Response('{}');
  });
  const base = 'https://resource.example.org';
  const merge = 'application/merge-patch+json';
  const json = 'application/json';
  const cases = [
    ['PATCH', '/templates/t', merge],
    ['PATCH', '/folders/f?x=/permissions', merge],
    ['PATCH', '/groups/g', merge],
    ['PATCH', '/users/u', json],
    ['PATCH', '/folders/f/permissions', json],
    ['PATCH', '/value-constraints/v/publication', json],
    ['PATCH', '/template-fields/t/annotations', json],
    ['PUT', '/templates/t', json],
    ['POST', '/templates', json],
  ];
  for (const [method, path] of cases) await request(null, method, path, { isOpen: true }, { base });
  assert.deepEqual(sent.map(([method, , type]) => [method, type]), cases.map(([method, , type]) => [method, type]));
  assert.ok(sent.every(([, , , body]) => body === '{"isOpen":true}'));

  await request(null, 'PATCH', '/templates/t', 'name: x', { base, contentType: 'application/yaml' });
  await request(null, 'GET', '/templates/t', undefined, { base });
  assert.deepEqual(sent.slice(-2).map(([, , type]) => type), ['application/yaml', undefined]);
});

test('duration parser accepts the bounded profile syntax', () => {
  assert.equal(durationSeconds('90s'), 90);
  assert.equal(durationSeconds('2m'), 120);
  assert.equal(durationSeconds('1m30s'), 90);
  assert.equal(durationSeconds('0s'), null);
  assert.equal(durationSeconds('1h'), null);
});

test('folder entries map to cleanup paths and unknown kinds are refused', () => {
  assert.deepEqual(performanceResourceDescriptor({
    '@id': 'https://repo.example/templates/a b',
    'schema:name': 'fixture',
    resourceType: 'template',
  }), {
    id: 'https://repo.example/templates/a b',
    kind: 'template',
    name: 'fixture',
    path: '/templates/https%3A%2F%2Frepo.example%2Ftemplates%2Fa%20b',
  });
  assert.throws(() => performanceResourceDescriptor({ '@id': 'x', resourceType: 'user' }),
      /refusing unexpected user/);
});

test('burst recovery must return near its measured baseline', () => {
  const summary = recovery => ({ metrics: {
    cedar_burst_baseline_duration: { values: { 'p(95)': 200 } },
    cedar_burst_recovery_duration: { values: { 'p(95)': recovery } },
  } });
  assert.deepEqual(burstRecoveryAssessment(summary(299)), {
    pass: true, baseline: 200, recovery: 299, limit: 300, reason: null,
  });
  assert.equal(burstRecoveryAssessment(summary(301)).pass, false);
  assert.match(burstRecoveryAssessment({}).reason, /missing/);
});

test('parallelLimit preserves result order and observes the concurrency ceiling', async () => {
  let active = 0;
  let maximum = 0;
  const values = await parallelLimit([1, 2, 3, 4, 5], 2, async value => {
    active++;
    maximum = Math.max(maximum, active);
    await new Promise(resolveDelay => setTimeout(resolveDelay, 5));
    active--;
    return value * 2;
  });
  assert.deepEqual(values, [2, 4, 6, 8, 10]);
  assert.equal(maximum, 2);
});

test('the served store is the native one until the large-store state says otherwise', () => {
  const home = mkdtempSync(join(tmpdir(), 'cedar-home-'));
  assert.deepEqual(servedStore(home), { store: 'native' });
  mkdirSync(join(home, '.cedar', 'large-store'), { recursive: true });
  const statePath = join(home, '.cedar', 'large-store', 'state.json');
  writeFileSync(statePath, JSON.stringify({ serving: false, loaded: 'a.tar.zst' }));
  assert.deepEqual(servedStore(home), { store: 'native' });
  writeFileSync(statePath, JSON.stringify({ serving: true, loaded: 'a.tar.zst', artifacts: { field: 2 } }));
  assert.deepEqual(servedStore(home), { store: 'large', snapshot: 'a.tar.zst', artifacts: { field: 2 } });
});

test('a run refuses a store other than the one being served, and an unknown store', () => {
  assert.equal(storeMismatch('native', { store: 'native' }), null);
  assert.equal(storeMismatch('large', { store: 'large' }), null);
  assert.match(storeMismatch('large', { store: 'native' }), /serve/);
  assert.match(storeMismatch('native', { store: 'large' }), /--store=large/);
  assert.match(storeMismatch('big', { store: 'native' }), /native or large/);
});

test('Docker deployment detection maps container paths and terminology log', () => {
  const home = mkdtempSync(join(tmpdir(), 'cedar-docker-perf-'));
  try {
    assert.equal(isDockerDeployment({ CEDAR_HOME: home }), false);
    assert.equal(defaultTerminologyLog({ CEDAR_HOME: home }), join(home, 'log', 'cedar-terminology-server.log'));
    mkdirSync(join(home, '.cedar'), { recursive: true });
    writeFileSync(join(home, '.cedar', 'docker-deployment.json'), '{"mode":"full"}\n');
    assert.equal(isDockerDeployment({ CEDAR_HOME: home }), true);
    assert.equal(defaultTerminologyLog({ CEDAR_HOME: home }), 'docker:server-terminology');
    mkdirSync(join(home, 'cedar-term'), { recursive: true });
    const hostIndex = join(home, 'cedar-term', 'search-index.sqlite');
    writeFileSync(hostIndex, '');
    assert.equal(resolveHostPath('/cedar/term/search-index.sqlite', { CEDAR_HOME: home }), hostIndex);
  } finally {
    rmSync(home, { recursive: true, force: true });
  }
});
