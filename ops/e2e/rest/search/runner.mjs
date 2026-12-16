import assert from 'node:assert/strict';
import { pathToFileURL, fileURLToPath } from 'node:url';
import { resolve } from 'node:path';
import { spawnSync } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { plan } from './matrix.mjs';
import { workerCount } from '../scheduler.mjs';
import { valueConstraintsRequested } from './value-constraints.mjs';

// A live run with no --report keeps its ledger where `cedarcli test search --live` keeps one, so
// `npm run smoke:search` needs no arguments and the smoke gate's own --report still takes precedence.
export function defaultReportPath(home = process.env.CEDAR_HOME ?? fileURLToPath(new URL('../../../../../', import.meta.url))) {
  return resolve(home, '.cedar/reports/search', `${randomUUID()}.json`);
}

export function parseOptions(args, env = process.env) {
  const options = { live: false, check: false, validate: false, isolated: false, maintenance: false, tier: 'rest', workers: 4 };
  for (const arg of args) {
    if (arg === '--live') options.live = true;
    else if (arg === '--plan') options.explicitPlan = true;
    else if (arg === '--check') options.check = true;
    else if (arg === '--validate') options.validate = true;
    else if (arg === '--isolated') options.isolated = true;
    else if (arg === '--maintenance') options.maintenance = true;
    else if (arg.startsWith('--tier=')) options.tier = arg.slice(7);
    else if (arg.startsWith('--report=')) options.reportPath = resolve(arg.slice(9));
    else if (arg.startsWith('--workers=')) options.workers = workerCount(arg.slice(10));
    else throw new Error(`Unknown search harness option: ${arg}`);
  }
  assert.ok(['rest', 'journey', 'all'].includes(options.tier), 'tier must be rest, journey or all');
  assert.ok(!options.maintenance || (!options.check && !options.validate && options.tier !== 'journey'), 'Maintenance requires a REST/all live run or plan');
  assert.ok([options.live, options.explicitPlan, options.check, options.validate].filter(Boolean).length <= 1, 'Choose exactly one execution mode');
  assert.ok(!(options.live && (options.explicitPlan || options.check || options.validate)), 'Offline and live modes cannot be combined');
  // Opt-in value-constraint coverage. Without the flag the options, and so the plan, keep their default shape.
  if (valueConstraintsRequested(env)) {
    assert.ok(options.tier !== 'journey', 'Value-constraint search coverage runs in the REST tier; use --tier=rest or --tier=all');
    options.valueConstraints = true;
  }
  if (options.live && !options.reportPath) options.reportPath = defaultReportPath();
  return options;
}

export async function main(args, { executeLive, env = process.env } = {}) {
  const options = parseOptions(args, env);
  if (options.live) {
    const run = executeLive ?? (await import('./live.mjs')).runLive;
    const report = await run(options);
    console.log(`${report.status}: ${options.reportPath}`);
    return ['IMPLEMENTED_CASES_PASS_WITH_DECLARED_GAPS', 'PASS'].includes(report.status) ? 0 : 1;
  }
  if (options.check) {
    const test = spawnSync(process.execPath, ['--test', '--import', fileURLToPath(new URL('./offline-guard.mjs', import.meta.url)),
      fileURLToPath(new URL('./harness.test.mjs', import.meta.url))], { stdio: 'inherit' });
    return test.status ?? 1;
  }
  if (options.validate) {
    console.log(JSON.stringify((await import('./validate.mjs')).validateArtifacts(), null, 2));
    return 0;
  }
  console.log(JSON.stringify(plan(options), null, 2));
  return 0;
}
if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href)
  main(process.argv.slice(2)).then(code => { process.exitCode = code; }).catch(error => { console.error(error.message); process.exitCode = 1; });
