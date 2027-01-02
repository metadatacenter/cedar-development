import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { exactResults, assertNoDisclosure, converge, searchPath } from './assertions.mjs';

export const maintenanceChecks = ['revocation-during-outage', 'worker-recovery', 'rebuild-complete', 'rebuild-content', 'rebuild-permissions']
  .map(id => `maintenance/${id}`);

// Never retain an unrelated artifact body or ID when an isolated preflight fails.
export async function requireEmptyDeployment(request) {
  for (const endpoint of ['search', 'search-deep']) {
    const response = await request('admin', 'GET',
      `/${endpoint}?q=*&resource_types=field,element,template,instance&version=all&publication_status=all&limit=1`,
      undefined, { recordBody: false });
    assert.equal(response.status, 200, `Empty deployment check failed on ${endpoint}`);
    assert.equal(response.body?.totalCount, 0, `Isolated ${endpoint} requires an empty deployment`);
    assert.ok(Array.isArray(response.body?.resources) && response.body.resources.length === 0,
      `Isolated ${endpoint} returned existing artifacts`);
  }
}

export function requirePrivateStack({ isolated, tier, resourceDirect, api, control, prepareContext }) {
  assert.equal(isolated, true, 'Private services require an isolated run');
  assert.equal(typeof control, 'function', 'Private services must control their own worker');
  if (tier !== 'rest') assert.equal(typeof prepareContext, 'function', 'Private browser routing required');
  assert.equal(api.RESOURCE, resourceDirect, 'Private maintenance must target the tested resource service');
  const origins = [api.RESOURCE, api.USER_SERVER, api.GROUP_SERVER, api.OPENVIEW];
  for (const origin of origins) {
    const url = new URL(origin);
    assert.ok(url.origin === origin && url.protocol === 'http:' && url.hostname === '127.0.0.1'
      && Number(url.port) >= 1024 && !['9007', '9005', '9009', '9013'].includes(url.port),
      'Private services require dedicated loopback ports');
  }
  assert.equal(new Set(origins).size, origins.length, 'Expected distinct service ports');
  return control;
}

export function requireNativeDevelopment(home) {
  assert.ok(home, 'Maintenance requires CEDAR_HOME');
  const mode = JSON.parse(readFileSync(join(home, '.cedar/mode.json'), 'utf8'));
  assert.equal(mode.mode, 'native', 'Search maintenance only controls the native stack');
  assert.equal(mode.profile, 'develop', 'Search maintenance is restricted to the local development profile');
}

export function requireLocalMaintenance(home, resource) {
  requireNativeDevelopment(home);
  assert.equal(new URL(resource).hostname, 'resource.metadatacenter.orgx',
    'Maintenance must target the local stack controlled by cedarcli');
}

export async function withStoppedWorker(control, action) {
  // Even a partial stop or a failed assertion must attempt restoration.
  try { await control('stop'); await action(); }
  finally { await control('start'); }
}

export async function controlNativeWorker(operation, env = process.env) {
  // Node closes extra descriptors on spawn. Map the enclosing CLI's lock to fd 3
  // for these two calls only. Standalone runs let each CLI acquire its own lock.
  const stdio = ['ignore', 'inherit', 'inherit'];
  if (env.CEDAR_SEARCH_LOCK_FD !== undefined) {
    const fd = Number(env.CEDAR_SEARCH_LOCK_FD);
    assert.ok(Number.isSafeInteger(fd) && fd >= 3, 'Invalid search lock descriptor');
    stdio.push(fd);
    env = { ...env, CEDAR_SEARCH_LOCK_FD: '3' };
  }
  const child = spawn('bash', [join(env.CEDAR_HOME, 'cedar-cli/cli.sh'), 'native', operation, 'microservice', 'worker'],
    { env, stdio, timeout: 180000 });
  const [code, signal] = await once(child, 'close');
  if (code !== 0) throw new Error(`Failed to ${operation} the native worker (${signal ?? code})`);
}

export async function runMaintenance({ fixtures: f, request, scope, check, report, checkpoint, interrupted = () => false,
  control = controlNativeWorker, now = Date.now, sleep = ms => new Promise(resolve => setTimeout(resolve, ms)) }) {
  const alias = 'SearchMaintenance';
  await f.mutable(alias);
  await f.permissions(alias, { direct: 'viewer' });
  const test = value => ({ query: `Notes:${value}`, types: ['instance'] });
  await converge(async () => exactResults(await request('reader', 'GET', searchPath(test(alias), scope)), [f.id(alias)]), { describe: 'maintenance fixture ready' });
  report.maintenance = { worker: 'running', startedAt: new Date().toISOString() }; checkpoint();
  await withStoppedWorker(async operation => {
    report.maintenance.worker = operation === 'stop' ? 'stopping' : 'restoring'; checkpoint();
    await control(operation);
    report.maintenance.worker = operation === 'stop' ? 'stopped' : 'running'; checkpoint();
  }, async () => {
    await f.permissions(alias, {});
    await check('maintenance/revocation-during-outage', async () => {
      for (const endpoint of ['search', 'search-deep'])
        assertNoDisclosure(await request('reader', 'GET', searchPath(test(alias), scope, { endpoint })), [f.id(alias)]);
    });
    await f.update(alias, body => { body.Notes = { '@value': 'WorkerRecovery' }; });
    await f.permissions(alias, { direct: 'viewer' });
  });
  if (interrupted()) throw new Error('Maintenance interrupted after restoring the worker');
  await check('maintenance/worker-recovery', () => converge(async () => {
    exactResults(await request('reader', 'GET', searchPath(test('WorkerRecovery'), scope)), [f.id(alias)]);
    exactResults(await request('reader', 'GET', searchPath(test(alias), scope)), []);
  }, { describe: 'worker drains queued projection changes', timeoutMs: 60000 }));

  await f.permissions(alias, {});
  const start = await request('admin', 'POST', '/command/regenerate-search-index', { force: true }, { server: 'resource-direct' });
  assert.equal(start.status, 202, 'The rebuild must accept a distinct asynchronous job');
  const jobId = start.body?.jobId;
  assert.ok(typeof jobId === 'string' && jobId, 'Rebuild omitted its job identity');
  report.maintenance.rebuildJobId = jobId; checkpoint();
  await f.update(alias, body => { body.Notes = { '@value': 'DuringRebuild' }; });
  const deadline = now() + 15 * 60 * 1000;
  let job;
  do {
    const response = await request('admin', 'GET', `/jobs/${encodeURIComponent(jobId)}`, undefined, { server: 'resource-direct' });
    assert.equal(response.status, 200);
    job = response.body;
    assert.equal(job.jobId, jobId, 'Polled a different rebuild');
    report.maintenance.rebuild = job; checkpoint();
    if (!['QUEUED', 'RUNNING'].includes(job.state)) break;
    assert.ok(now() < deadline, `Rebuild ${jobId} did not finish within 15 minutes`);
    await sleep(1000);
  } while (true);
  await check('maintenance/rebuild-complete', async () => assert.equal(job.state, 'COMPLETE', job.failure ?? job.state));
  await check('maintenance/rebuild-content', () => converge(async () => {
    exactResults(await request('owner', 'GET', searchPath(test('DuringRebuild'), scope)), [f.id(alias)]);
    exactResults(await request('owner', 'GET', searchPath(test('WorkerRecovery'), scope)), []);
  }, { describe: 'rebuild preserves the latest write' }));
  await check('maintenance/rebuild-permissions', async () => {
    for (const actor of ['reader', 'observer']) for (const endpoint of ['search', 'search-deep'])
      assertNoDisclosure(await request(actor, 'GET', searchPath(test('DuringRebuild'), scope, { endpoint })), [f.id(alias)]);
  });
}
