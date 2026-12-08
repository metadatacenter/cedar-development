import { principalCollection } from './rest/lib.mjs';
// End-to-end suites at the REST layer: every service running, no browser.
//
//   npm run smoke:rest              all suites
//   npm run smoke:rest -- folders   one suite, by name
//
// This is the middle tier of the estate. The per-service suites run backend-free and stop at the
// proxy, so they cannot follow the artifact write path at all. The browser smoke sees everything but
// through AngularJS markup, which makes it brittle and ties it to a frontend that will not outlive
// the backend. Prefer adding here.
//
// What only this tier reaches: the artifact write path, publish and create-draft, whether the graph
// and the artifact server agree, sharing as two real users, search-index propagation and paging, and
// YAML negotiation over the wire.
//
// Deliberately not covered, so the absence is a decision rather than an oversight:
//   * regenerate-search-index and generate-empty-search-index — destructive admin operations that
//     would wipe the local index out from under the rest of the run. The administration suite
//     checks only that an ordinary user is refused them, and the job reset that frees them.
//   * load-valuesets-ontology and polling its job — long-running, and dependent on live BioPortal.
//   * auth-user-callback — Keycloak's own callback, not a user-facing route.
//   * a successful administrative write, such as the monitor's index rebuild or the worker's
//     inclusion-subgraph regeneration, for the same reason as the index operations above.
//   * paging through an external authority — it asks the live ROR registry, so it runs in
//     rest/live-authorities.mjs, which gates nothing. The bridge's refusals stay in pagination.
//
// Requires the stack up: cedar-services.sh health.
import { runSuites, workerCount, PARALLEL_SUITES } from './rest/scheduler.mjs';
import { argv, env } from 'node:process';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { actors, call, group, teardown, summary, enc, RUN, suite, beginSuite, check, cleanup, workerComplaints, withSuite } from './rest/lib.mjs';
import { lost, readRetired, unretiredDrops } from './rest/inventory.mjs';
import { signalPreflight } from './rest/preflight.mjs';

import * as folders from './rest/suites/folders.mjs';
import * as deletion from './rest/suites/deletion.mjs';
import * as artifacts from './rest/suites/artifacts.mjs';
import * as versioning from './rest/suites/versioning.mjs';
import * as pullVersions from './rest/suites/pull-versions.mjs';
import * as sharing from './rest/suites/sharing.mjs';
import * as search from './rest/suites/search.mjs';
import * as negotiation from './rest/suites/negotiation.mjs';
import * as download from './rest/suites/download.mjs';
import * as categories from './rest/suites/categories.mjs';
import * as validation from './rest/suites/validation.mjs';
import * as groups from './rest/suites/groups.mjs';
import * as groupSharing from './rest/suites/group-sharing.mjs';
import * as openness from './rest/suites/openness.mjs';
import * as finding from './rest/suites/finding.mjs';
import * as authentication from './rest/suites/authentication.mjs';
import * as pagination from './rest/suites/pagination.mjs';
import * as contract from './rest/suites/contract.mjs';
import * as inclusion from './rest/suites/inclusion.mjs';
import * as apidocs from './rest/suites/apidocs.mjs';
import * as freeze from './rest/suites/freeze.mjs';
import * as termSearch from './rest/suites/term-search.mjs';
import * as addressing from './rest/suites/addressing.mjs';
import * as bodies from './rest/suites/bodies.mjs';
import * as errors from './rest/suites/errors.mjs';
import * as errorReports from './rest/suites/error-reports.mjs';
import * as mcp from './rest/suites/mcp.mjs';
import * as administration from './rest/suites/administration.mjs';
import * as profiles from './rest/suites/profiles.mjs';
import * as messaging from './rest/suites/messaging.mjs';

const ALL = [folders, deletion, artifacts, versioning, pullVersions, groups, sharing, groupSharing, openness, categories, validation, search, finding, authentication, pagination, negotiation, download, contract, inclusion, apidocs, freeze, termSearch, addressing, bodies, errors, errorReports, mcp, administration, profiles, messaging];

const HERE = dirname(fileURLToPath(import.meta.url));
const INVENTORY_PATH = resolve(HERE, 'rest', 'expected-checks.json');
// Every check an inventory update may drop, each with the reason it was retired.
const RETIRED_PATH = resolve(HERE, 'rest', 'retired-checks.json');
// The skips a run may report, each with its reason. Any other skip fails the run, because a check
// that skips proves nothing about the deployment, and the gate refuses it independently.
const ALLOWED_SKIPS_PATH = resolve(HERE, 'rest', 'allowed-skips.json');
const reportArg = argv.find(a => a.startsWith('--report='));
const REPORT_PATH = resolve(process.cwd(), reportArg?.slice('--report='.length) ?? 'reports/rest-smoke.json');
const workers = workerCount(argv.find(a => a.startsWith('--workers='))?.slice('--workers='.length));
const suiteTimings = new Map();
const phaseTimings = {};
const updateInventory = argv.includes('--update-inventory');

const requested = argv.slice(2).filter(a => !a.startsWith('-'));
// Suites to leave out of a run, for a runner that cannot host them: the in-network Docker gate runs
// in a Node container with no Java, so the MCP suite runs from the host instead.
const excluded = argv.filter(a => a.startsWith('--exclude='))
    .flatMap(a => a.slice('--exclude='.length).split(',')).filter(Boolean);
const selected = (requested.length ? ALL.filter(s => requested.includes(s.name)) : ALL)
    .filter(s => !excluded.includes(s.name));

const unknown = [...requested, ...excluded].filter(name => !ALL.some(s => s.name === name));
if (unknown.length) {
  const known = ALL.map(s => s.name).join(', ');
  console.error(`unknown suite: ${unknown.join(', ')}. known suites: ${known}`);
  process.exit(2);
}

// An update replaces the whole inventory. Refuse a partial run before authentication or fixtures,
// rather than silently dropping the checks belonging to every unselected suite.
if (updateInventory && selected.length !== ALL.length) {
  console.error('--update-inventory requires every REST suite; omit suite names to regenerate the complete inventory.');
  process.exit(2);
}

const started = Date.now();
let auth1;
let user1Profile;
let second;
let phaseStarted = Date.now();

const stamp = /\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}/;
const nameOf = node => node?.['schema:name'] ?? node?.schema_name ?? '';
// The gate runs this tier beside the browser tiers, whose smokes stamp the names they create the
// same way. A stamp later than this run's own belongs to work that began after this run did, so it
// is neither this run's leftover nor an earlier run's. The stamps have a fixed width, so they
// compare as strings.
const leftBehind = name => {
  const found = name.match(stamp)?.[0];
  return found !== undefined && found <= RUN;
};

// Both users' homes, the category tree and the groups. A suite that forgets to register what it
// made leaves it in one of these, and the second user's home and the groups are where a suite acting
// as the second user, or making a group, would leave it.
async function stampedLeftovers(auth, homeFolderId, second) {
  const leftovers = [];
  const homes = [['home', auth, homeFolderId], ['second user home', second?.auth, second?.profile?.homeFolderId]];
  for (const [where, as, folder] of homes) {
    if (!as || !folder) {
      leftovers.push({ where, detail: 'not known, so not inventoried' });
      continue;
    }
    const home = await call(as, 'GET', `/folders/${enc(folder)}/contents?limit=500`);
    if (home.status !== 200) {
      leftovers.push({ where: `${where} listing`, detail: `${home.status}: ${home.text}` });
      continue;
    }
    for (const node of home.body?.resources ?? []) {
      if (leftBehind(nameOf(node))) leftovers.push({ where, detail: nameOf(node) });
    }
  }
  const groups = await principalCollection(auth, 'groups');
  if (groups.status !== 200) {
    leftovers.push({ where: 'group listing', detail: `${groups.status}: ${groups.text}` });
  } else {
    for (const found of groups.body?.groups ?? []) {
      if (leftBehind(nameOf(found))) leftovers.push({ where: 'group', detail: nameOf(found) });
    }
  }
  const categories = await call(auth, 'GET', '/categories/tree');
  if (categories.status !== 200) {
    leftovers.push({ where: 'category tree', detail: `${categories.status}: ${categories.text}` });
  } else {
    const walk = node => {
      if (leftBehind(nameOf(node))) leftovers.push({ where: 'category', detail: nameOf(node) });
      for (const child of node?.children ?? []) walk(child);
    };
    walk(categories.body);
  }
  return leftovers;
}

// The MCP servers live outside the train, so the gate's record names none of their commits. The mcp
// suite runs cedar-artifact-rest-mcp's jar from its working tree, and the record has to say which
// commit that was, whether the tree held changes no commit does, and the digest of the jar that ran.
// The other three are recorded beside it, since a change to any of them is otherwise invisible to
// every gate.
const MCP_REPOSITORIES = ['cedar-artifact-rest-mcp', 'cedar-artifact-mcp', 'cedar-cee-mcp', 'bioportal-term-mcp'];

function mcpSources() {
  const home = env.CEDAR_HOME ?? resolve(HERE, '..', '..', '..');
  return Object.fromEntries(MCP_REPOSITORIES.map(repository => {
    const cwd = resolve(home, 'mcp', repository);
    const git = args => execFileSync('git', args, { cwd, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).trim();
    try {
      const source = { head: git(['rev-parse', 'HEAD']), dirty: git(['status', '--porcelain']).length > 0 };
      if (repository === 'cedar-artifact-rest-mcp') {
        try {
          source.jarSha256 = createHash('sha256')
            .update(readFileSync(resolve(cwd, 'target', 'cedar-artifact-rest-mcp.jar'))).digest('hex');
        } catch {
          source.jarSha256 = null;
        }
      }
      return [repository, source];
    } catch {
      return [repository, { head: null, dirty: null }];
    }
  }));
}
// Read before any suite runs, so the record names what the mcp suite will start.
const MCP_SOURCES = mcpSources();

function checkIdentity(check) {
  return `${check.suite}\u001f${check.section}\u001f${check.name}`;
}

function expectedFor(suiteNames) {
  const inventory = JSON.parse(readFileSync(INVENTORY_PATH, 'utf8'));
  return inventory.checks.filter(identity => {
    const suiteName = identity.slice(0, identity.indexOf('\u001f'));
    return suiteName === 'runner' || suiteNames.includes(suiteName);
  });
}

// Interrupting the run must still clean up after it. Node runs no `finally` on a signal, so a run
// killed part-way through leaves its whole working subtree in the first user's home and nothing
// reports it afterwards — thirty-two artifacts from one such run sat there for thirteen hours,
// through several later runs that each cleaned up after themselves and passed.
//
// The handler records the interruption and returns rather than tearing down itself. Installing a
// handler at all suppresses the default exit, so the run carries on: a teardown started from here
// deletes artifacts out from under suites that are still using them, which turns one interruption
// into a screenful of unrelated failures. The scheduler reads the flag before starting work, and the
// existing `finally` does the cleanup. A second signal is the way out of a suite that will not
// return, at the cost of the cleanup this exists to perform.
let interrupted = false;
// The run's own deadline, after which it stops as it does on a first signal: active suites drain,
// queued ones do not start, and teardown runs. Each request has a timeout of its own (lib.mjs), so a
// suite cannot hang past it for long. The gate gives the whole tier a longer budget as a backstop.
const DEADLINE_SECONDS = Number(argv.find(a => a.startsWith('--deadline='))?.slice('--deadline='.length) ?? 1200);
if (!Number.isFinite(DEADLINE_SECONDS) || DEADLINE_SECONDS <= 0) {
  console.error('--deadline must be a positive number of seconds');
  process.exit(2);
}
const deadline = setTimeout(() => {
  interrupted = true;
  console.log(`\ndeadline of ${DEADLINE_SECONDS} s reached — draining active suites, then tearing down`);
}, DEADLINE_SECONDS * 1000);
deadline.unref();
for (const signal of ['SIGINT', 'SIGTERM']) {
  process.on(signal, () => {
    if (interrupted) {
      console.log(`\n${signal} again — exiting without cleaning up`);
      process.exit(130);
    }
    interrupted = true;
    console.log(`\n${signal} — draining active suites, then tearing down`);
  });
}

try {
  const { user1, user2, admin } = await actors();
  auth1 = user1.auth;
  user1Profile = user1.profile;
  second = user2;
  const homeFolderId = user1.profile.homeFolderId;
  if (!homeFolderId) throw new Error('the first user has no homeFolderId');
  console.log(`authenticated both test users; ${selected.length} suite(s) to run`);

  beginSuite('runner');
  suite('runner: clean-stack preflight');
  const before = await stampedLeftovers(auth1, homeFolderId, second);
  check(before.length === 0, 'the stack starts with no leftovers from an earlier REST run',
      before.map(item => `${item.where}: ${item.detail}`).join('; '));

  // Asked at both ends for the same reason the leftovers are: a dead letter inherited from an
  // earlier run would otherwise be read as this run's doing.
  const complaintsBefore = await workerComplaints();
  check(complaintsBefore.length === 0, 'the worker starts with every consumer live and no dead letters',
      complaintsBefore.map(c => `${c.name}: ${c.message}`).join('; '));

  await signalPreflight(env.CEDAR_REST_PREFLIGHT_REPORT, RUN);

  // One parent for the per-suite working folders, so a failed teardown leaves a
  // single identifiable working subtree.
  const workName = `REST Suites ${RUN}`;
  const work = await call(auth1, 'POST', '/folders',
      { folderId: homeFolderId, 'schema:name': workName, 'schema:description': 'Working folder for the REST suites' });
  if (work.status !== 201) throw new Error(`could not create the working folder: ${work.status} ${work.text}`);
  const folderId = work.body['@id'];
  // Registered now rather than at the end: cleanup() pushes onto the front of the queue, so
  // whatever is registered first is deleted last — and this folder can only go once its contents
  // have, since a non-empty folder cannot be deleted.
  cleanup('folder', `/folders/${enc(folderId)}`, workName);

  phaseTimings.setup = (Date.now() - phaseStarted) / 1000;
  phaseStarted = Date.now();
  await runSuites(selected, workers, s => withSuite(s.name, async () => {
    const suiteStarted = Date.now();
    try {
      // Each suite owns its folder. The real home remains available for home guards.
      const name = `REST ${s.name} ${RUN}`;
      const own = await call(auth1, 'POST', '/folders',
          { folderId, 'schema:name': name, 'schema:description': 'Isolated REST suite working folder' });
      if (own.status !== 201) throw new Error(`suite folder creation returned ${own.status}: ${own.text}`);
      const ownId = own.body['@id'];
      cleanup('folder', `/folders/${enc(ownId)}`, name);
      await s.run({ user1, user2, admin, homeFolderId, folderId: ownId });
    } catch (e) {
      suite(s.name);
      check(false, `suite "${s.name}" threw`, e.stack ?? e.message);
    } finally {
      const seconds = (Date.now() - suiteStarted) / 1000;
      suiteTimings.set(s.name, { suite: s.name, seconds,
        scheduling: workers > 1 && PARALLEL_SUITES.has(s.name) ? 'parallel' : 'exclusive' });
      console.log(`[rest timing] ${s.name}: ${seconds.toFixed(2)}s`);
    }
  }), () => interrupted);
  phaseTimings.suites = (Date.now() - phaseStarted) / 1000;

} catch (e) {
  suite('runner');
  check(false, 'the run could not start', e.stack ?? e.message);
} finally {
  phaseStarted = Date.now();
  if (auth1) await teardown(auth1, selected.map(s => s.name), workers);
  phaseTimings.teardown = (Date.now() - phaseStarted) / 1000;
  phaseStarted = Date.now();
  if (auth1 && user1Profile?.homeFolderId) {
    beginSuite('runner');
    suite('runner: clean-stack postflight');
    const after = await stampedLeftovers(auth1, user1Profile.homeFolderId, second);
    check(after.length === 0, 'the run leaves no stamped folders, artifacts, categories or groups behind',
        after.map(item => `${item.where}: ${item.detail}`).join('; '));

    // The net under every deferred effect. A suite asserts the effects it knows to look for; this
    // catches the ones nobody wrote a case for, because work that failed on a queue lands in a dead
    // letter whatever queued it. The clone-instances defect this check was written for showed up
    // here as one dead letter and nowhere else in a passing run.
    const complaintsAfter = await workerComplaints();
    check(complaintsAfter.length === 0, 'and the worker drained everything the run queued',
        complaintsAfter.map(c => `${c.name}: ${c.message}`).join('; '));
  }
}

phaseTimings.postflight = (Date.now() - phaseStarted) / 1000;
let result = summary(selected.map(s => s.name));
const observedChecks = result.checks.map(checkIdentity);
let inventoryMatched = true;
if (updateInventory) {
  if (result.failed || interrupted) {
    beginSuite('runner');
    suite('runner: expected-check inventory');
    check(false, 'a failing or interrupted run cannot replace the committed check inventory',
        `${result.failed} failure(s), interrupted=${interrupted}`);
    result = summary(selected.map(s => s.name));
  } else {
    // A check leaves the inventory only with a recorded reason. Without this, a failing check deleted
    // from its suite would leave the inventory on the next update and every later run would pass.
    let dropped;
    try {
      const previous = JSON.parse(readFileSync(INVENTORY_PATH, 'utf8')).checks;
      dropped = unretiredDrops(previous, observedChecks, readRetired(RETIRED_PATH));
    } catch (error) {
      dropped = [`the committed inventory or retired list cannot be read: ${error.message}`];
    }
    if (dropped.length) {
      beginSuite('runner');
      suite('runner: expected-check inventory');
      check(false, 'an inventory update drops only the checks rest/retired-checks.json names',
          `${dropped.length} dropped without a reason: ${dropped.slice(0, 8).map(id => id.replaceAll('\u001f', ' / ')).join(' | ')}`);
      result = summary(selected.map(s => s.name));
    } else {
      writeFileSync(INVENTORY_PATH, `${JSON.stringify({ version: 1, checks: observedChecks }, null, 2)}\n`);
      console.log(`\nupdated check inventory: ${INVENTORY_PATH}`);
    }
  }
} else {
  const expectedChecks = expectedFor(selected.map(s => s.name));
  inventoryMatched = JSON.stringify(observedChecks) === JSON.stringify(expectedChecks);
  if (!inventoryMatched) {
    // Counted as often as each identity occurs, so a lost repetition of a repeated check is named.
    const readable = id => id.replaceAll('\u001f', ' / ');
    const missing = lost(expectedChecks, observedChecks).map(readable);
    const unexpected = lost(observedChecks, expectedChecks).map(readable);
    beginSuite('runner');
    suite('runner: expected-check inventory');
    check(false, 'the run executes the committed check inventory',
        missing.length || unexpected.length
          ? `missing ${missing.length}: ${missing.slice(0, 8).join(' | ')}; `
            + `unexpected ${unexpected.length}: ${unexpected.slice(0, 8).join(' | ')}`
          : 'the run executed the same identities in another order');
    result = summary(selected.map(s => s.name));
  }
}

const allowedSkips = new Set(JSON.parse(readFileSync(ALLOWED_SKIPS_PATH, 'utf8')).skips
    .map(entry => [entry.suite, entry.section, entry.name, entry.reason].join('\u001f')));
const unallowedSkips = result.checks.filter(item => item.status === 'skipped'
    && !allowedSkips.has([item.suite, item.section, item.name, item.reason].join('\u001f')));
if (unallowedSkips.length) {
  beginSuite('runner');
  suite('runner: allowed skips');
  check(false, 'every skipped check is allowed, with its reason, by rest/allowed-skips.json',
      unallowedSkips.slice(0, 8).map(item => `${checkIdentity(item)} (${item.reason})`).join(' | '));
  result = summary(selected.map(s => s.name));
}

const { passed, failed, skipped } = result;
const seconds = ((Date.now() - started) / 1000).toFixed(1);
// An interrupted run is neither pass nor fail: it cleaned up after itself, but it never reached the
// suites it did not run, so reporting PASS on what it managed would read as a verdict on the estate.
const verdict = interrupted ? 'INTERRUPTED' : failed ? 'FAIL' : 'PASS';
const report = {
  schemaVersion: 1,
  runId: RUN,
  startedAt: new Date(started).toISOString(),
  finishedAt: new Date().toISOString(),
  durationSeconds: Number(seconds),
  verdict,
  interrupted,
  selectedSuites: selected.map(s => s.name),
  workers,
  suiteTimings: selected.map(s => suiteTimings.get(s.name)).filter(Boolean),
  phaseTimings,
  counts: { passed, failed, skipped, total: passed + failed + skipped },
  inventoryMatched,
  mcpSources: MCP_SOURCES,
  checks: result.checks,
};
mkdirSync(dirname(REPORT_PATH), { recursive: true });
writeFileSync(REPORT_PATH, `${JSON.stringify(report, null, 2)}\n`);
console.log(`\n${verdict}: ${passed} passed, ${failed} failed, ${skipped} skipped, ${seconds}s`);
console.log(`report: ${REPORT_PATH}`);
process.exit(interrupted ? 130 : failed ? 1 : 0);
