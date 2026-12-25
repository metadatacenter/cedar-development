// Shows the request limits refusing callers, on private copies of two services.
//
// The deployed services count what the limits would refuse and refuse nothing. This script starts a
// second user server and a second terminology server from the built jars, on free ports, with the
// limits enforced at rates low enough to exhaust in a few requests. The running services and their
// allowances are not touched: each copy writes its own logs and keeps its counts under a Redis prefix
// of its own, which expires by itself.
//
// Run it with the native profile sourced and the local stack up: npm run check:rate-limits
import { spawn } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { cpSync, mkdtempSync, openSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { env, exit } from 'node:process';
import { setTimeout as sleep } from 'node:timers/promises';
import { actors, call, check, suite, summary } from './rest/lib.mjs';

// A configured prefix may be 64 characters long.
const PREFIX = `RATE-LIMIT-CHECK-${randomUUID().slice(0, 8)}`;
const work = mkdtempSync(join(tmpdir(), 'cedar-rate-limit-'));
const copies = [];

function freePort() {
  return new Promise((resolve, reject) => {
    const server = createServer().once('error', reject);
    server.listen(0, '127.0.0.1', () => {
      const { port } = server.address();
      server.close(() => resolve(port));
    });
  });
}

/** Starts a copy of one service with these settings, and waits until it answers. */
async function start(service, label, settings) {
  const app = `${env.CEDAR_HOME}/cedar-${service}-server/cedar-${service}-server-application`;
  const home = join(work, label);
  const jar = `${home}.jar`;
  cpSync(`${app}/target/cedar-${service}-server-application-${env.CEDAR_VERSION}.jar`, jar);
  writeFileSync(`${home}.yml`, readFileSync(`${app}/src/main/resources/config.yml`, 'utf8')
    .replaceAll('${CEDAR_HOME}/log/', `${home}/log/`));
  const [http, admin] = [await freePort(), await freePort()];
  const name = service.toUpperCase();
  const log = `${home}.out`;
  const out = openSync(log, 'w');
  const child = spawn(`${env.JAVA_HOME}/bin/java`, ['-jar', jar, 'server', `${home}.yml`], {
    env: { ...env, [`CEDAR_${name}_HTTP_PORT`]: String(http), [`CEDAR_${name}_ADMIN_PORT`]: String(admin),
      CEDAR_RATE_LIMIT_REDIS_PREFIX: `${PREFIX}-${label}`, ...settings },
    stdio: ['ignore', out, out],
  });
  const copy = { child, base: `http://127.0.0.1:${http}`, admin: `http://127.0.0.1:${admin}` };
  copies.push(copy);
  for (let waited = 0; waited < 120; waited++) {
    if (child.exitCode !== null) break;
    if (await fetch(`${copy.admin}/ping`).then(r => r.ok, () => false)) return copy;
    await sleep(1000);
  }
  throw new Error(`The ${label} copy did not start:\n${readFileSync(log, 'utf8').slice(-3000)}`);
}

async function stopAll() {
  await Promise.all(copies.map(({ child }) => child.exitCode !== null || child.signalCode !== null ? undefined
    : new Promise(resolve => { child.once('exit', resolve); child.kill('SIGTERM'); })));
  rmSync(work, { recursive: true, force: true });
}

async function meters(copy) {
  const { meters: all } = await fetch(`${copy.admin}/metrics`).then(r => r.json());
  return name => all[`cedar.rateLimits.${name}`]?.count ?? 0;
}

/** Sends `count` requests at once and returns their answers. */
const together = (count, send) => Promise.all(Array.from({ length: count }, send));
const statuses = answers => answers.map(a => a.status).sort().join(' ');

/** Checks one refusal: its status, the wait it states, its error body, and that nothing may cache it. */
function checkRefusal(answer, policy, what) {
  const wait = Number(answer?.headers.get('retry-after'));
  check(answer?.status === 429 && wait >= 1 && answer.body?.errorKey === 'rateLimitExceeded'
    && answer.body?.parameters?.policy === policy && answer.body?.parameters?.retryAfterSeconds === wait
    && answer.headers.get('cache-control') === 'no-store', what, `${answer?.status} ${answer?.text}`);
  return wait;
}

const read = (copy, user) => call(user.auth, 'GET', '/users/me/summary', undefined, { base: copy.base });
// Names a preference no profile has, so an admitted write is refused as invalid and changes nothing.
const write = (copy, user) => call(user.auth, 'PATCH', '/users/me', { 'uiPreferences.noSuchPreference': 1 },
  { base: copy.base });
const search = copy => call(null, 'GET', '/bioportal/search?q=melanoma&sources=DOID&limit=1', undefined,
  { base: copy.base });

async function userQuota(user1, user2) {
  suite('A user over quota');
  const copy = await start('user', 'user-enforced', {
    CEDAR_RATE_LIMIT_MODE: 'enforce',
    CEDAR_RATE_LIMIT_TOTAL_PER_MINUTE: '600', CEDAR_RATE_LIMIT_TOTAL_BURST: '50',
    CEDAR_RATE_LIMIT_READS_PER_MINUTE: '20', CEDAR_RATE_LIMIT_READS_BURST: '5',
    CEDAR_RATE_LIMIT_WRITES_PER_MINUTE: '20', CEDAR_RATE_LIMIT_WRITES_BURST: '2',
  });
  const reads = await together(8, () => read(copy, user1));
  check(statuses(reads) === '200 200 200 200 200 429 429 429', 'five reads are served and three are refused', statuses(reads));
  const wait = checkRefusal(reads.find(a => a.status === 429), 'reads', 'the refusal states its wait and the read quota');

  const writes = await together(4, () => write(copy, user1));
  check(statuses(writes) === '400 400 429 429', 'writes have a quota of their own: two reach the service and two are refused',
    statuses(writes));
  checkRefusal(writes.find(a => a.status === 429), 'writes', 'the refusal states its wait and the write quota');

  const other = await read(copy, user2);
  check(other.status === 200, "another user's quota is unaffected", `${other.status} ${other.text}`);
  await sleep(wait * 1000);
  const later = await read(copy, user1);
  check(later.status === 200, `the user is served again after the ${wait} s the refusal stated`, `${later.status} ${later.text}`);
  const count = await meters(copy);
  check(count('reads.rejected') === 3 && count('writes.rejected') === 2, 'the refusals are counted',
    `${count('reads.rejected')} reads, ${count('writes.rejected')} writes`);
}

async function redisDown(user1) {
  suite('Quotas while Redis is unreachable');
  const copy = await start('user', 'user-without-redis', {
    CEDAR_RATE_LIMIT_MODE: 'enforce', CEDAR_REDIS_PERSISTENT_PORT: String(await freePort()),
  });
  const served = await read(copy, user1);
  check(served.status === 200, 'a read is served', `${served.status} ${served.text}`);
  const refused = await write(copy, user1);
  check(refused.status === 503 && refused.body?.errorKey === 'rateLimitUnavailable' && refused.headers.has('retry-after'),
    'a write is refused with 503', `${refused.status} ${refused.text}`);
}

async function anonymousAllowance() {
  suite('Anonymous callers over their shared allowance');
  const copy = await start('terminology', 'terminology-enforced', {
    CEDAR_RATE_LIMIT_ANONYMOUS_MODE: 'enforce',
    CEDAR_RATE_LIMIT_ANONYMOUS_PER_MINUTE: '20', CEDAR_RATE_LIMIT_ANONYMOUS_BURST: '2',
  });
  // An admitted search is answered by BioPortal, whose availability is not what this checks.
  const answers = await together(5, () => search(copy));
  const refused = answers.filter(a => a.status === 429 && a.body?.parameters?.policy === 'anonymous');
  check(refused.length === 3, 'two searches are admitted and three are refused', statuses(answers));
  const wait = checkRefusal(refused[0], 'anonymous', 'the refusal states its wait and the shared allowance');
  await sleep(wait * 1000);
  const later = await search(copy);
  check(later.body?.parameters?.policy !== 'anonymous', `a search is admitted after the ${wait} s the refusal stated`,
    `${later.status} ${later.text?.slice(0, 200)}`);
  const count = await meters(copy);
  check(count('anonymous.bioportal.rejected') === 3 && count('anonymous.bioportal.allowed') === 3, 'both outcomes are counted',
    `${count('anonymous.bioportal.allowed')} allowed, ${count('anonymous.bioportal.rejected')} rejected`);
}

for (const signal of ['SIGINT', 'SIGTERM']) {
  process.once(signal, () => { stopAll().finally(() => exit(130)); });
}
try {
  const { user1, user2 } = await actors();
  await userQuota(user1, user2);
  await redisDown(user1);
  await anonymousAllowance();
} catch (failure) {
  check(false, 'the check ran to its end', failure.stack);
} finally {
  await stopAll();
}
const { passed, failed } = summary();
console.log(`\n${passed} passed, ${failed} failed`);
exit(failed ? 1 : 0);
