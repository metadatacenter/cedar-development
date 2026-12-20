// The write-enabled value-constraint journey at the REST layer, run on its own.
//
//   CEDAR_VALUE_CONSTRAINT_JOURNEY=1 node rest/value-constraint-journey.mjs
//   CEDAR_VALUE_CONSTRAINT_JOURNEY=1 node rest/value-constraint-journey.mjs --update-inventory
//
// The standard REST run asserts that a default deployment refuses every value-constraint definition
// write. This runner needs a local stack whose deployment enables definition writes. It runs the
// enabled cases of the artifacts, versioning, sharing and deletion suites from
// rest/value-constraints.mjs: the standalone HTTP API, publication, binding, a denied write, a
// conditional stale write, access and its revocation, and deletion.
//
// It refuses to start, with exit status 2 and before any request, unless
// CEDAR_VALUE_CONSTRAINT_JOURNEY=1 and the resource server, the user server and Keycloak are
// loopback or local `.orgx` addresses that resolve only to loopback. Each case works in a folder of
// its own under one working folder, and teardown removes and verifies everything the run created.
// The run must execute exactly rest/value-constraint-checks.json. An update of that inventory
// follows the standard runner's rules: only a passing run may write it, and it may drop only the
// checks rest/retired-checks.json names. Any skip fails the run unless rest/allowed-skips.json
// allows it.
import { argv, env, exit } from 'node:process';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { JOURNEY_SWITCH, assertLocalHosts, journeyEnabled, keycloakBase } from './value-constraint-guard.mjs';
import { lost, readRetired, unretiredDrops, SEPARATOR } from './inventory.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const INVENTORY_PATH = resolve(HERE, 'value-constraint-checks.json');
const RETIRED_PATH = resolve(HERE, 'retired-checks.json');
const ALLOWED_SKIPS_PATH = resolve(HERE, 'allowed-skips.json');

if (!journeyEnabled(env)) {
  console.error(`value-constraint journey: not enabled; set ${JOURNEY_SWITCH}=1 to run it`);
  exit(2);
}
const unknown = argv.slice(2).filter(arg => arg !== '--update-inventory' && !arg.startsWith('--report='));
if (unknown.length) {
  console.error(`value-constraint journey: unknown argument(s) ${unknown.join(' ')}; it always runs every case`);
  exit(2);
}
const updateInventory = argv.includes('--update-inventory');
const reportArg = argv.find(arg => arg.startsWith('--report='));
const REPORT_PATH = resolve(process.cwd(), reportArg?.slice('--report='.length) ?? 'reports/rest-value-constraints.json');

// The harness relaxes TLS verification for the local CA as it loads, so it is imported only once the
// journey is enabled. Its addresses are checked before any request is made.
const lib = await import('./lib.mjs');
try {
  await assertLocalHosts([['resource server', lib.RESOURCE], ['user server', lib.USER_SERVER],
    ['Keycloak', keycloakBase(env)]]);
} catch (error) {
  console.error(`value-constraint journey: ${error.message}`);
  exit(2);
}
const { actors, call, cleanup, teardown, summary, check, suite, beginSuite, withSuite, enc, RUN } = lib;
const { booleanCases } = await import('./boolean.mjs');
const { durationCases } = await import('./duration.mjs');
const { enabledCases, ENABLED_ORDER } = await import('./value-constraints.mjs');

const identity = item => [item.suite, item.section, item.name].join(SEPARATOR);
const readable = id => id.replaceAll(SEPARATOR, ' / ');
const stamp = /\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}/;
const nameOf = node => node?.['schema:name'] ?? node?.schema_name ?? '';
// A stamp later than this run's belongs to work that began after it, as in rest-smoke.mjs.
const leftBehind = name => {
  const found = name.match(stamp)?.[0];
  return found !== undefined && found <= RUN;
};

async function stampedLeftovers(users) {
  const leftovers = [];
  for (const [where, user] of users) {
    const folder = user?.profile?.homeFolderId;
    if (!user?.auth || !folder) {
      leftovers.push(`${where}: not known, so not inventoried`);
      continue;
    }
    const home = await call(user.auth, 'GET', `/folders/${enc(folder)}/contents?limit=500`);
    if (home.status !== 200) {
      leftovers.push(`${where} listing: ${home.status}`);
      continue;
    }
    for (const node of home.body?.resources ?? []) if (leftBehind(nameOf(node))) leftovers.push(`${where}: ${nameOf(node)}`);
  }
  return leftovers;
}

// A first signal stops queued cases and still tears down. A second exits without cleaning up.
let interrupted = false;
for (const signal of ['SIGINT', 'SIGTERM']) {
  process.on(signal, () => {
    if (interrupted) {
      console.log(`\n${signal} again — exiting without cleaning up`);
      exit(130);
    }
    interrupted = true;
    console.log(`\n${signal} — finishing the active case, then tearing down`);
  });
}

const started = Date.now();
let user1;
let user2;
try {
  ({ user1, user2 } = await actors());
  const homeFolderId = user1.profile.homeFolderId;
  if (!homeFolderId) throw new Error('the first user has no homeFolderId');

  beginSuite('runner');
  suite('runner: clean-stack preflight');
  const before = await stampedLeftovers([['home', user1], ['second user home', user2]]);
  check(before.length === 0, 'the stack starts with no leftovers from an earlier REST run', before.join('; '));

  const workName = `REST Value Constraints ${RUN}`;
  const work = await call(user1.auth, 'POST', '/folders',
      { folderId: homeFolderId, 'schema:name': workName, 'schema:description': 'Working folder for the value-constraint journey' });
  if (work.status !== 201) throw new Error(`could not create the working folder: ${work.status}`);
  const workId = work.body['@id'];
  // Registered first, so it is deleted last, once its contents have gone.
  cleanup('folder', `/folders/${enc(workId)}`, workName);

  for (const name of ENABLED_ORDER) {
    if (interrupted) break;
    await withSuite(name, async () => {
      try {
        const folderName = `REST ${name} value constraints ${RUN}`;
        const own = await call(user1.auth, 'POST', '/folders',
            { folderId: workId, 'schema:name': folderName, 'schema:description': 'Isolated value-constraint working folder' });
        if (own.status !== 201) throw new Error(`case folder creation returned ${own.status}`);
        cleanup('folder', `/folders/${enc(own.body['@id'])}`, folderName);
        const context = { user1, user2, homeFolderId, folderId: own.body['@id'] };
        await enabledCases[name](context);
        if (name === 'artifacts') await booleanCases(context);
        if (name === 'artifacts') await durationCases(context);
      } catch (error) {
        suite(name);
        check(false, `suite "${name}" threw`, error.stack ?? error.message);
      }
    });
  }
} catch (error) {
  suite('runner');
  check(false, 'the run could not start', error.stack ?? error.message);
} finally {
  if (user1) await teardown(user1.auth, ENABLED_ORDER, 1);
  if (user1?.profile?.homeFolderId) {
    beginSuite('runner');
    suite('runner: clean-stack postflight');
    const after = await stampedLeftovers([['home', user1], ['second user home', user2]]);
    check(after.length === 0, 'the run leaves no stamped folders or definitions behind', after.join('; '));
  }
}

let result = summary(ENABLED_ORDER);
const observed = result.checks.map(identity);
let inventoryMatched = true;
if (updateInventory) {
  if (result.failed || interrupted) {
    beginSuite('runner');
    suite('runner: expected-check inventory');
    check(false, 'a failing or interrupted run cannot replace the committed check inventory',
        `${result.failed} failure(s), interrupted=${interrupted}`);
    result = summary(ENABLED_ORDER);
  } else {
    let dropped;
    try {
      const previous = JSON.parse(readFileSync(INVENTORY_PATH, 'utf8')).checks;
      dropped = unretiredDrops(previous, observed, readRetired(RETIRED_PATH));
    } catch (error) {
      dropped = [`the committed inventory or retired list cannot be read: ${error.message}`];
    }
    if (dropped.length) {
      beginSuite('runner');
      suite('runner: expected-check inventory');
      check(false, 'an inventory update drops only the checks rest/retired-checks.json names',
          `${dropped.length} dropped without a reason: ${dropped.slice(0, 8).map(readable).join(' | ')}`);
      result = summary(ENABLED_ORDER);
    } else {
      writeFileSync(INVENTORY_PATH, `${JSON.stringify({ version: 1, checks: observed }, null, 2)}\n`);
      console.log(`\nupdated check inventory: ${INVENTORY_PATH}`);
    }
  }
} else {
  const expected = JSON.parse(readFileSync(INVENTORY_PATH, 'utf8')).checks;
  inventoryMatched = JSON.stringify(observed) === JSON.stringify(expected);
  if (!inventoryMatched) {
    const missing = lost(expected, observed).map(readable);
    const unexpected = lost(observed, expected).map(readable);
    beginSuite('runner');
    suite('runner: expected-check inventory');
    check(false, 'the run executes the committed check inventory',
        missing.length || unexpected.length
          ? `missing ${missing.length}: ${missing.slice(0, 8).join(' | ')}; `
            + `unexpected ${unexpected.length}: ${unexpected.slice(0, 8).join(' | ')}`
          : 'the run executed the same identities in another order');
    result = summary(ENABLED_ORDER);
  }
}

const allowedSkips = new Set(JSON.parse(readFileSync(ALLOWED_SKIPS_PATH, 'utf8')).skips
    .map(entry => [entry.suite, entry.section, entry.name, entry.reason].join(SEPARATOR)));
const unallowedSkips = result.checks.filter(item => item.status === 'skipped'
    && !allowedSkips.has([item.suite, item.section, item.name, item.reason].join(SEPARATOR)));
if (unallowedSkips.length) {
  beginSuite('runner');
  suite('runner: allowed skips');
  check(false, 'every skipped check is allowed, with its reason, by rest/allowed-skips.json',
      unallowedSkips.slice(0, 8).map(item => `${readable(identity(item))} (${item.reason})`).join(' | '));
  result = summary(ENABLED_ORDER);
}

const { passed, failed, skipped } = result;
const seconds = ((Date.now() - started) / 1000).toFixed(1);
const verdict = interrupted ? 'INTERRUPTED' : failed ? 'FAIL' : 'PASS';
const report = {
  schemaVersion: 1,
  runId: RUN,
  journey: 'value-constraints',
  startedAt: new Date(started).toISOString(),
  finishedAt: new Date().toISOString(),
  durationSeconds: Number(seconds),
  verdict,
  interrupted,
  selectedSuites: ENABLED_ORDER,
  counts: { passed, failed, skipped, total: passed + failed + skipped },
  inventoryMatched,
  checks: result.checks,
};
mkdirSync(dirname(REPORT_PATH), { recursive: true });
writeFileSync(REPORT_PATH, `${JSON.stringify(report, null, 2)}\n`);
console.log(`\nvalue-constraint journey ${verdict}: ${passed} passed, ${failed} failed, ${skipped} skipped, ${seconds}s`);
console.log(`report: ${REPORT_PATH}`);
exit(interrupted ? 130 : failed ? 1 : 0);
