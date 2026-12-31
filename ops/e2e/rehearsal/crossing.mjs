#!/usr/bin/env node
// Work one release queues and the next release finishes.
//
//   node rehearsal/crossing.mjs --state state.json --leave     on N-1, just before it stops
//   node rehearsal/crossing.mjs --state state.json --finish    on N, once it is up
//
// The worker is stopped before a permission changes, so the event waits in Redis or in the graph
// outbox while the stack is replaced. The new worker has to read what the old producer wrote.
import { readFileSync, writeFileSync } from 'node:fs';
import { parseArgs } from 'node:util';
import { actors, artifactBody, call, enc, mutate, permissions, poll } from '../rest/lib.mjs';
import { signInAs } from './accounts.mjs';
import { docker, pendingJobs, queueDepths, storedHomes } from './stores.mjs';

const { values: options } = parseArgs({ options: {
  state: { type: 'string' }, leave: { type: 'boolean' }, finish: { type: 'boolean' },
} });
if (!options.state || options.leave === options.finish) throw new Error('use --state with --leave or --finish');
const state = JSON.parse(readFileSync(options.state, 'utf8'));
if (options.finish) {
  // Signing in repairs a home folder the new release recorded wrongly, so this precedes every sign-in.
  const recorded = await storedHomes(Object.values(state.users).map(user => user.id));
  for (const [name, { id, homeFolderId }] of Object.entries(state.users)) {
    if (recorded[id] !== homeFolderId) throw new Error(`the upgrade changed the home folder recorded for ${name}`);
  }
}
const { user1 } = await actors();
const auth = user1.auth;
const finds = async (as, id) => ((await call(as, 'GET', `/search?q=${enc(state.crossing.term)}&limit=50`)).body?.resources ?? [])
  .some(resource => resource['@id'] === id);

if (options.leave) {
  const term = `Crossing${state.run.replace(/\D/g, '')}`;
  state.crossing = { term };
  const made = await call(auth, 'POST', `/templates?folder_id=${enc(user1.profile.homeFolderId)}`, artifactBody('template', term));
  if (made.status !== 201) throw new Error(`template: ${made.status} ${made.text}`);
  const id = made.body['@id'];
  state.crossing.id = id;
  const indexed = await poll(async () => ({ done: await finds(auth, id) }), { tries: 20, delayMs: 1000 });
  if (!indexed.done) throw new Error('the template never reached search');
  docker('stop', 'server-worker');
  const shared = await mutate(auth, 'PUT', `/templates/${enc(id)}/permissions`,
    permissions(user1.profile['@id'], { users: [[state.users.user3.id, 'viewer']] }));
  if (shared.status !== 200) throw new Error(`share: ${shared.status} ${shared.text}`);
  await new Promise(resolve => setTimeout(resolve, 8000));
  const waiting = Object.values(queueDepths()).reduce((sum, depth) => sum + depth, 0)
    + (await pendingJobs()).filter(job => job.label === 'CedarSearchPermissionOutbox').length;
  if (!waiting) throw new Error('no event is waiting, so nothing would cross the upgrade');
  writeFileSync(options.state, `${JSON.stringify(state, null, 1)}\n`);
  console.log(`${waiting} permission event(s) wait for the next release.`);
} else {
  const { auth: reader } = await signInAs(state.joined);
  const { id } = state.crossing;
  const arrived = await poll(async () => ({ done: await finds(reader, id) }), { tries: 60, delayMs: 1000 });
  if (!arrived.done) throw new Error('the grant queued by the previous release never reached search');
  const removed = await mutate(auth, 'DELETE', `/templates/${enc(id)}`);
  if (![202, 204].includes(removed.status)) throw new Error(`delete: ${removed.status} ${removed.text}`);
  console.log(`The queued grant reached search after ${arrived.attempts} s.`);
}
