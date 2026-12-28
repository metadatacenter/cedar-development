import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { acquire, release, lockPath, holderOf, describeHolder } from '../../split-lock.mjs';
import { withAuthentication } from '../../auth-activity.mjs';
import { Fixtures } from './fixtures.mjs';
import { plan } from './matrix.mjs';
import { awaitCorpus, recorder, runRest, expectedChecks, completion } from './suite.mjs';
import { runValueConstraints, requireLocalStack, localStackAddresses, VALUE_CONSTRAINT_KIND } from './value-constraints.mjs';
import { checkpointWriter, timedPhase } from './execution.mjs';
import { deletedFixturesStayUnsearchable } from './assertions.mjs';
import { workerCount } from '../scheduler.mjs';
import { runTransitions } from './transitions.mjs';
import { observerIdentity } from './observer.mjs';
import { runMaintenance, requireEmptyDeployment, requireLocalMaintenance,
  requireNativeDevelopment, requirePrivateStack } from './maintenance.mjs';

export async function runLive({ isolated = false, maintenance = false, tier = 'rest', reportPath, workers = 4 }, privateStack) {
  assert.ok(reportPath, 'A live run must retain its fixture ledger and results');
  workerCount(workers);
  const valueConstraints = tier !== 'journey';
  // Import is deliberately below the runner's explicit --live boundary.
  const api = await import('../lib.mjs');
  // Refuse any non-local destination before authenticating or writing anything.
  if (valueConstraints) await requireLocalStack(localStackAddresses(api));
  const resourceDirect = `http://${process.env.CEDAR_RESOURCE_SERVER_HOST ?? 'localhost'}:${process.env.CEDAR_RESOURCE_HTTP_PORT ?? '9007'}`;
  // A programmatic, disposable stack owns its worker. Never stop the workstation worker for it.
  let control;
  if (privateStack) {
    requireNativeDevelopment(process.env.CEDAR_HOME);
    control = requirePrivateStack({ isolated, tier, resourceDirect, api, control: privateStack.control,
      prepareContext: privateStack.prepareContext });
  } else if (maintenance) requireLocalMaintenance(process.env.CEDAR_HOME, api.RESOURCE);
  if (maintenance) assert.ok(['localhost', '127.0.0.1', '[::1]'].includes(new URL(resourceDirect).hostname), 'Maintenance direct resource connection must be loopback');
  const runToken = 'SearchCorpus' + randomUUID().replaceAll('-', '');
  const scope = isolated ? '' : runToken;
  const report = { ...plan({ isolated, maintenance, tier, workers }), status: 'RUNNING', runToken, startedAt: new Date().toISOString(),
    fixtures: [], mutations: [], requests: [], readiness: [], checks: [], cleanupErrors: [],
    performance: { workers, phases: {}, requests: { count: 0, elapsedMs: 0, maxInFlight: 0 } },
    source: { developmentHead: execFileSync('git', ['rev-parse', 'HEAD'], { cwd: new URL('../../../', import.meta.url), encoding: 'utf8' }).trim() },
    runtime: { resource: api.RESOURCE, group: api.GROUP_SERVER, node: process.version,
      attribution: 'Observed running deployment; no build, redeploy or release-gate certification is performed.' } };
  const checkpoint = checkpointWriter(report, reportPath);
  checkpoint();
  let fixtures, browser, lock, interrupted = false;
  const onSignal = () => { interrupted = true; };
  process.on('SIGINT', onSignal);
  process.on('SIGTERM', onSignal);
  let cleaning = false;
  const recordedRequests = [];
  try {
    const path = lockPath(fileURLToPath(new URL('../../', import.meta.url))), holder = holderOf();
    const taken = acquire(path, holder);
    assert.ok(taken.acquired, `Another journey run holds the stack lock: ${taken.holder ? describeHolder(taken.holder) : path}`);
    lock = { path, holder };
    const { user1, user2, admin } = await timedPhase(report, 'authentication', () => api.actors());
    const observer = await timedPhase(report, 'observer-authentication', () => observerIdentity());
    assert.ok(![user1.profile['@id'], user2.profile['@id']].includes(observer.profile['@id']), 'Observer must be independent of both existing test users');
    assert.ok(admin?.auth, 'The administrator credential is required for search authority and category coverage');
    const credentials = { owner: user1.auth, reader: user2.auth, observer: observer.auth, admin: admin.auth, anonymous: null };
    report.actorIds = { owner: user1.profile['@id'], reader: user2.profile['@id'], observer: observer.profile['@id'] };
    let inFlight = 0;
    const request = async (actor, method, path, body, options = {}) => {
      if (interrupted && !cleaning) throw new Error('Run interrupted; cleaning up owned fixtures');
      const { server = 'resource', recordBody = true, conditional = false, current, ...rest } = options;
      assert.ok(Object.hasOwn(credentials, actor), `Unknown search actor: ${actor}`);
      const opts = { ...rest, ...(server === 'group' ? { base: api.GROUP_SERVER } : server === 'openview' ? { base: api.OPENVIEW } : server === 'resource-direct' ? { base: resourceDirect } : {}) };
      let response;
      const started = performance.now(), timings = report.performance.requests;
      timings.maxInFlight = Math.max(timings.maxInFlight, ++inFlight);
      timings.count++;
      try {
        if (conditional && current) {
          const etag = current.headers?.get('etag');
          assert.ok(etag, `Missing revision for ${method} ${path}`);
          response = await api.call(credentials[actor], method, path, body, { ...opts, headers: { ...opts.headers, 'If-Match': etag } });
        } else response = await (conditional ? api.mutate : api.call)(credentials[actor], method, path, body, opts);
        // Synthetic corpus only. Never persist request headers, credentials or the user directory.
        recordedRequests.push({ actor, method, path, server, status: response.status,
          ...(recordBody && path.startsWith('/search') ? { response: response.body } : {}) });
        return response;
      } finally { inFlight--; timings.elapsedMs += performance.now() - started; }
    };
    if (isolated) await timedPhase(report, 'isolated-empty-preflight', () => requireEmptyDeployment(request));
    fixtures = new Fixtures({ request, owner: user1.profile['@id'], reader: user2.profile['@id'], scope: runToken, report, checkpoint });
    await timedPhase(report, 'provision', () => fixtures.provision(user1.profile.homeFolderId));
    await timedPhase(report, 'readiness', () => awaitCorpus(fixtures, request, report, isolated));
    const check = recorder(report, checkpoint);
    if (tier !== 'rest') {
      await timedPhase(report, 'browser', async () => {
        // The browser uses a separate context and only this synthetic corpus. No UI is changed.
        const { chromium } = await import('playwright');
        const { searchJourney } = await import('./journey.mjs');
        const { keepingListingPreferences } = await import('../../journey-fixtures.mjs');
        browser = await chromium.launch({ headless: true });
        const errors = [];
        await Promise.all([['owner', user1, 1], ['reader', user2, 2]].map(async ([actor, user, number]) => {
          const context = await browser.newContext({ ignoreHTTPSErrors: true, viewport: { width: 1500, height: 1000 } });
          try {
            if (privateStack) await privateStack.prepareContext(context);
            const page = await context.newPage();
            page.setDefaultTimeout(25000);
            const base = process.env.CEDAR_BASE || 'https://workspace.metadatacenter.orgx';
            // The gate may still run the REST tier beside this one, so the sign-in holds the machine-wide
            // authentication lock that every tier's sign-ins take.
            await withAuthentication('search journey sign-in', async () => {
              await page.goto(base + '/dashboard');
              await page.locator('#username').waitFor();
              await page.locator('#username').fill(process.env[`CEDAR_FRONTEND_local_USER${number}_LOGIN`] || `test${number}@test.com`);
              await page.locator('#password').fill(process.env[`CEDAR_FRONTEND_local_USER${number}_PASSWORD`] || `test${number}`);
              await page.locator('#kc-login').click();
              await page.getByRole('button', { name: 'New', exact: true }).waitFor();
            });
            page.on('pageerror', error => errors.push(error.message));
            // Restore each actor's listing preferences after exercising the existing filter UI.
            await keepingListingPreferences(user, () => searchJourney({ page, base, fixtures, scope, actor,
              check: (id, action) => check(actor === 'owner' ? id.replace('journey/', 'journey/owner/') : id, action) }), { as: `user${number}` });
          } finally {
            await context.close();
          }
        }));
        report.browserErrors = errors;
        if (errors.length) throw new Error(`Browser errors: ${errors.join('; ')}`);
        await browser.close();
        browser = undefined;
      });
    }
    // Run the browser against the settled core corpus before REST lifecycle cases mutate membership.
    if (tier !== 'journey') {
      await runRest({ fixtures, request, report, scope, check, workers, interrupted: () => interrupted });
      await timedPhase(report, 'transitions', () => runTransitions({ fixtures, request, scope, check }));
      if (valueConstraints) await timedPhase(report, 'value-constraints', () => runValueConstraints({ fixtures, request, check }));
      if (maintenance) await timedPhase(report, 'maintenance', () => runMaintenance({ fixtures, request, scope, check, report, checkpoint,
        control, interrupted: () => interrupted }));
    }
  } catch (error) {
    report.fatal = { message: error.message, stack: error.stack };
  } finally {
    try { await browser?.close(); }
    catch (error) { report.fatal ??= { message: `Browser cleanup: ${error.message}` }; }
    cleaning = true;
    try { if (fixtures) report.cleanupErrors = await timedPhase(report, 'cleanup', () => fixtures.cleanup()); }
    catch (error) { report.cleanupErrors.push({ message: error.message }); }
    // Only a complete cleanup can be held to leaving nothing searchable behind.
    if (fixtures && !report.cleanupErrors.length) {
      const residue = valueConstraints ? { types: `folder,template,element,field,instance,${VALUE_CONSTRAINT_KIND}` } : undefined;
      try { report.cleanupErrors.push(...await timedPhase(report, 'residue', () => deletedFixturesStayUnsearchable(fixtures.request, runToken, residue))); }
      catch (error) { report.cleanupErrors.push({ message: `Residue check: ${error.message}` }); }
    }
    if (isolated && fixtures && !report.cleanupErrors.length) {
      try { await timedPhase(report, 'isolated-empty-after-cleanup', () => requireEmptyDeployment(fixtures.request)); }
      catch (error) { report.cleanupErrors.push({ message: error.message }); }
    }
    process.off('SIGINT', onSignal);
    process.off('SIGTERM', onSignal);
    const expected = expectedChecks({ tier, maintenance });
    report.completion = completion(report, expected);
    report.status = interrupted ? 'INTERRUPTED' : report.fatal || report.cleanupErrors.length || !report.completion.complete || report.completion.failed.length
      ? 'FAIL' : report.exclusions.length || report.openContracts.length ? 'IMPLEMENTED_CASES_PASS_WITH_DECLARED_GAPS' : 'PASS';
    report.finishedAt = new Date().toISOString();
    if (lock) release(lock.path, lock.holder);
    report.requests = recordedRequests;
    checkpoint();
  }
  return report;
}
