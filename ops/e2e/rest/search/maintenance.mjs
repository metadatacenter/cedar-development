import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { exactResults, assertNoDisclosure, converge, searchPath } from './assertions.mjs';

export const maintenanceChecks = ['revocation-during-outage', 'worker-recovery', 'rebuild-complete', 'rebuild-content', 'rebuild-permissions']
  .map(id => `maintenance/${id}`);

export async function requireEmptyDeployment(request) {
  const response = await request('admin', 'GET', '/search?q=*&resource_types=field,element,template,instance&version=all&publication_status=all&limit=1');
  exactResults(response, []);
}

export function requireLocalMaintenance(home, resource) {
  assert.ok(home, 'Maintenance requires CEDAR_HOME');
  const mode = JSON.parse(readFileSync(join(home, '.cedar/mode.json'), 'utf8'));
  assert.equal(mode.mode, 'native', 'Search maintenance only controls the native stack');
  assert.equal(mode.profile, 'develop', 'Search maintenance is restricted to the local development profile');
  assert.equal(new URL(resource).hostname, 'resource.metadatacenter.orgx', 'Maintenance must target the local stack controlled by cedarcli');
}

export async function withStoppedWorker(control, action) {
  // Even a partial stop or a failed assertion must attempt restoration.
  try { await control('stop'); await action(); }
  finally { await control('start'); }
}

export async function runMaintenance({ fixtures: f, request, scope, check, report, checkpoint, interrupted = () => false,
  control = async operation => {
    await promisify(execFile)('bash', [join(process.env.CEDAR_HOME, 'cedar-cli/cli.sh'), 'native', operation, 'microservice', 'worker'],
      { env: process.env, timeout: 180000, maxBuffer: 2 * 1024 * 1024 });
  }, now = Date.now, sleep = ms => new Promise(resolve => setTimeout(resolve, ms)) }) {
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
