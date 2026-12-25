#!/usr/bin/env node
// Interrupt one dependency of a disposable Docker stack while clients write, then prove recovery.
//
//   node rehearsal/faults.mjs --output reports/faults [--scenario artifact-pause] [--outage-seconds 8]
//
// Each scenario writes and deletes continuously, pauses or kills one container part-way through,
// restores it, and waits for the relays. It passes when every acknowledged write held, the graph, the
// document store and the search index agree, and no recovery record is stuck.
import { mkdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { parseArgs } from 'node:util';
import {
  actors, artifactBody, call, enc, mintId, mutate, permissions, updateArtifact,
} from '../rest/lib.mjs';
import { ABSENT, after, random, sortJobs, unexpectedStates } from './outcomes.mjs';
import { STAMP } from './stamp.mjs';
import { COLLECTIONS, cypher, docker, mongo, pendingJobs, queueDepths, search, storeFindings } from './stores.mjs';

const SCENARIOS = {
  'artifact-pause': ['server-artifact', 'pause'],
  'artifact-kill': ['server-artifact', 'kill'],
  'opensearch-pause': ['infra-opensearch', 'pause'],
  'opensearch-kill': ['infra-opensearch', 'kill'],
  'mongo-pause': ['infra-mongo', 'pause'],
  'mongo-kill': ['infra-mongo', 'kill'],
  'redis-kill': ['infra-redis-persistent', 'kill'],
  'worker-kill': ['server-worker', 'kill'],
};
const { values: options } = parseArgs({ options: {
  output: { type: 'string' }, scenario: { type: 'string', multiple: true },
  'outage-seconds': { type: 'string', default: '8' }, 'recovery-seconds': { type: 'string', default: '240' },
  clients: { type: 'string', default: '6' }, seed: { type: 'string', default: String(Date.now() % 1e9) },
} });
if (!options.output) throw new Error('--output is required');
const chosen = options.scenario ?? Object.keys(SCENARIOS);
for (const name of chosen) if (!SCENARIOS[name]) throw new Error(`unknown scenario ${name}`);
mkdirSync(options.output, { recursive: true });

const sleep = seconds => new Promise(resolve => setTimeout(resolve, seconds * 1000));
const outage = Number(options['outage-seconds']);
const GRANTS = { VIEWER_ROLE: 'viewer', EDITOR_ROLE: 'editor' };
const kinds = { templates: 'template', 'template-elements': 'element', 'template-fields': 'field' };

const containerState = name => JSON.parse(docker('inspect', '--format', '{{json .State}}', name));
const interrupt = { pause: name => docker('pause', name), kill: name => docker('kill', name) };
function restore(name) {
  const state = containerState(name);
  if (state.Paused) docker('unpause', name);
  else if (!state.Running) docker('start', name);
}
async function healthy(name, seconds) {
  for (let waited = 0; waited < seconds; waited += 2) {
    const state = containerState(name);
    if (state.Running && !state.Paused && (!state.Health || state.Health.Status === 'healthy')) return waited;
    await sleep(2);
  }
  throw new Error(`${name} did not become healthy within ${seconds} s`);
}

const { user1, user2 } = await actors();
const auth = user1.auth;

/** One client. It owns its artifacts, so the order of its own requests decides what may be there. */
async function client(number, run) {
  const next = random(Number(options.seed) + number);
  const pick = list => list[Math.floor(next() * list.length)];
  let step = 0;
  while (!run.stopping) {
    const live = [...run.expected].filter(([id, states]) => run.owner.get(id) === number && !states.has(ABSENT)).map(([id]) => id);
    const roll = next();
    const action = live.length < 2 || roll < 0.35 ? 'create' : roll < 0.7 ? 'update' : roll < 0.9 ? 'delete' : 'share';
    const started = Date.now();
    let id = action === 'create' ? undefined : pick(live);
    let intended;
    let level;
    let response;
    try {
      if (action === 'create') {
        const collection = pick(Object.keys(kinds));
        id = mintId(collection);
        intended = `${run.label} ${number}.${++step}`;
        run.owner.set(id, number);
        run.expected.set(id, new Set([ABSENT]));
        run.shares.set(id, new Set([ABSENT]));
        response = await call(auth, 'PUT', `/${collection}/${enc(id)}?folder_id=${enc(run.folder)}`,
          { ...artifactBody(kinds[collection], intended), '@id': id });
      } else {
        const at = `/${new URL(id).pathname.split('/')[1]}/${enc(id)}`;
        if (action === 'update') {
          const current = await call(auth, 'GET', at);
          if (current.status !== 200) { run.journal.push({ action: 'read', id, status: current.status, ms: Date.now() - started }); continue; }
          intended = `${run.label} ${number}.${++step}`;
          response = await updateArtifact(auth, at, { ...current.body, 'schema:name': intended }, { current });
        } else if (action === 'delete') {
          intended = ABSENT;
          response = await mutate(auth, 'DELETE', at, undefined, { etagPath: at });
        } else {
          level = pick(Object.values(GRANTS));
          response = await mutate(auth, 'PUT', `${at}/permissions`,
            permissions(user1.profile['@id'], { users: [[user2.profile['@id'], level]] }));
        }
      }
    } catch (error) {
      response = { status: 0, text: error.message };
    }
    if (intended) run.expected.set(id, after(run.expected.get(id), { intended, status: response.status }));
    if (level) run.shares.set(id, after(run.shares.get(id), { intended: level, status: response.status }));
    run.journal.push({ action, id, intended: intended ?? level, status: response.status, ms: Date.now() - started, at: started,
      ...(response.status >= 200 && response.status < 300 ? {} : { detail: (response.text ?? '').slice(0, 200) }) });
    // Paced, since a disposable stack gives each service little memory and the outage is the only fault wanted.
    await sleep(response.status === 0 || response.status >= 500 ? 0.5 : 0.05 + next() * 0.1);
  }
}

/** The strongest role an index document gives a person. It lists every role that person's grant includes. */
const indexedRole = (users, person) => ['editor', 'viewer'].find(role => users?.includes(`${person}|${role}`)) ?? ABSENT;

/** The name each store gives every artifact the run touched, and the role it gives the second user. */
async function observe(ids) {
  const list = [...ids];
  const names = JSON.stringify(COLLECTIONS);
  // Every name, since a list of identifiers can outgrow the length of a command.
  const documents = mongo(`const out = {}; for (const name of Object.values(${names})) `
    + `db.getCollection(name).find({}, {'@id': 1, 'schema:name': 1}).toArray().forEach(d => { out[d['@id']] = d['schema:name']; }); return out;`);
  const graph = Object.fromEntries((await cypher('MATCH (a:Artifact) WHERE a._id IN $ids RETURN a._id AS id, properties(a) AS p',
    { ids: list })).map(({ id, p }) => [id, p.schema_name ?? p['schema:name']]));
  await search('/cedar-search/_refresh', {});
  const hits = list.length ? (await search('/cedar-search/_search', { size: list.length, query: { ids: { values: list } } })).hits.hits : [];
  const indexed = Object.fromEntries(hits.map(hit => [hit._id, hit._source.info?.['schema:name'] ?? hit._source.info?.schema_name]));
  const second = user2.profile['@id'];
  const granted = Object.fromEntries((await cypher('MATCH (:User {_id: $second})-[r:VIEWER_ROLE|EDITOR_ROLE]->(a:Artifact) WHERE a._id IN $ids '
    + 'RETURN a._id AS id, type(r) AS grant', { ids: list, second })).map(({ id, grant }) => [id, GRANTS[grant]]));
  const roles = Object.fromEntries(hits.map(hit => [hit._id, indexedRole(hit._source.users, second)]));
  const artifacts = new Map(list.map(id => [id, { document: documents[id] ?? ABSENT, graph: graph[id] ?? ABSENT, search: indexed[id] ?? ABSENT }]));
  // A deleted artifact has no share left to compare, and a missing search document is already a finding.
  const shares = new Map(list.filter(id => graph[id] && roles[id]).map(id => [id, { graph: granted[id] ?? ABSENT, search: roles[id] }]));
  return { artifacts, shares };
}

/** Every artifact and every share whose stores disagree, or that lost an acknowledged write. */
async function unexpected(run) {
  const seen = await observe(run.expected.keys());
  const shares = new Map([...run.shares].filter(([id]) => seen.shares.has(id)));
  return [...unexpectedStates(run.expected, seen.artifacts), ...unexpectedStates(shares, seen.shares, { of: 'share' })];
}

/** How often Docker restarted each container by itself. A restart this script asks for is not counted. */
const restarts = () => Object.fromEntries(docker('ps', '-a', '--format', '{{.Names}}').split('\n').filter(name => /^(infra|server|frontend)-/.test(name))
  .map(name => [name, Number(docker('inspect', '--format', '{{.RestartCount}}', name))]));

/** What is wrong with the whole stack, one line for each fault. */
async function stackFindings() {
  const jobs = sortJobs(await pendingJobs());
  return { jobs, findings: [
    ...jobs.stuck.map(job => ({ problem: 'stuck recovery record', ...job })),
    ...Object.entries(queueDepths()).filter(([, depth]) => depth).map(([queue, depth]) => ({ problem: 'queue not drained', queue, depth })),
    ...await storeFindings(),
  ] };
}

async function scenario(name, report) {
  const [container, action] = SCENARIOS[name];
  // An earlier scenario may have left something behind, which is its finding and not this one's.
  const before = new Set((await stackFindings()).findings.map(finding => JSON.stringify(finding)));
  if (before.size) report.leftBefore = before.size;
  const restartsBefore = restarts();
  const run = { label: `Fault ${name} ${STAMP}`, journal: [], expected: new Map(), shares: new Map(), owner: new Map(), stopping: false };
  Object.assign(report, { container, action, outageSeconds: outage, seed: Number(options.seed), journal: run.journal });
  const made = await call(auth, 'POST', '/folders', { folderId: user1.profile.homeFolderId, 'schema:name': run.label,
    'schema:description': 'Fixtures of a fault rehearsal' });
  if (made.status !== 201) throw new Error(`fixture folder: ${made.status} ${made.text}`);
  run.folder = made.body['@id'];

  const clients = Array.from({ length: Number(options.clients) }, (_, i) => client(i, run));
  try {
    await sleep(6);
    report.writesBefore = run.journal.filter(entry => entry.status >= 200 && entry.status < 300).length;
    if (!report.writesBefore) throw new Error('no client completed a write before the outage');
    report.interruptedAt = Date.now();
    interrupt[action](container);
    await sleep(outage);
  } finally {
    restore(container);
    report.restoredAt = Date.now();
  }
  report.healthyAfterSeconds = await healthy(container, 300);
  await sleep(6);
  run.stopping = true;
  await Promise.all(clients);

  const during = run.journal.filter(entry => entry.at + entry.ms >= report.interruptedAt && entry.at <= report.restoredAt);
  report.requests = run.journal.length;
  report.requestsDuringOutage = during.length;
  report.failedDuringOutage = during.filter(entry => entry.status === 0 || entry.status >= 500).length;
  report.slowestMs = Math.max(...run.journal.map(entry => entry.ms));
  report.statuses = run.journal.reduce((out, { action: a, status }) => ({ ...out, [`${a} ${status}`]: (out[`${a} ${status}`] ?? 0) + 1 }), {});

  // The relays wait 30 s before a first retry, so the first quiet reading may only mean they have not started.
  const started = Date.now();
  let stack; let findings;
  do {
    await sleep(5);
    stack = await stackFindings();
    const own = await unexpected(run);
    const reported = new Set(own.map(({ id }) => id));
    findings = [...own, ...stack.findings.filter(finding => !before.has(JSON.stringify(finding)) && !reported.has(finding.id))];
  } while (findings.length && Date.now() - started < Number(options['recovery-seconds']) * 1000);
  report.convergedAfterSeconds = Math.round((Date.now() - started) / 1000);
  report.jobs = { rechecking: stack.jobs.rechecking.length, unidentified: stack.jobs.unidentified.length };
  report.findings.push(...findings);
  for (const [name, count] of Object.entries(restarts())) {
    if (count > (restartsBefore[name] ?? 0)) report.findings.push({ problem: 'a container failed that this scenario did not interrupt', container: name });
  }
}

const reports = [];
for (const name of chosen) {
  const report = { scenario: name, findings: [] };
  try { await scenario(name, report); } catch (error) { report.findings.push({ problem: error.message.slice(0, 400), detail: String(error.stderr ?? '').slice(0, 400) }); }
  writeFileSync(join(options.output, `${name}.json`), `${JSON.stringify(report, null, 1)}\n`);
  delete report.journal;
  reports.push(report);
  console.log(`${report.findings.length ? '✗' : '✓'} ${name}: ${report.requests ?? 0} requests, ${report.failedDuringOutage ?? 0} failed in the outage, `
    + `healthy after ${report.healthyAfterSeconds} s, converged after ${report.convergedAfterSeconds} s, `
    + `${report.jobs?.rechecking ?? 0} still rechecking, ${report.findings.length} finding(s)`);
  for (const finding of report.findings.slice(0, 10)) console.log(`    ${JSON.stringify(finding)}`);
}
const failed = reports.filter(report => report.findings.length);
writeFileSync(join(options.output, 'summary.json'), `${JSON.stringify(reports, null, 1)}\n`);
console.log(`${failed.length ? 'FAIL' : 'PASS'}: ${reports.length - failed.length} of ${reports.length} fault scenarios converged`);
process.exit(failed.length ? 1 : 0);
