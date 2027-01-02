#!/usr/bin/env node
// Record everything the seed created, as each person sees it, and what every store holds.
//
//   node rehearsal/inventory.mjs --state state.json --output before.json
//   node rehearsal/inventory.mjs --compare before.json after.json --output comparison.json
import { readFileSync, writeFileSync } from 'node:fs';
import { parseArgs } from 'node:util';
import { fileURLToPath } from 'node:url';
import { compareInventories } from './compare.mjs';

const { values: options, positionals } = parseArgs({ allowPositionals: true, options: {
  state: { type: 'string' }, output: { type: 'string' }, compare: { type: 'boolean' },
} });
const json = path => JSON.parse(readFileSync(path, 'utf8'));
const write = value => writeFileSync(options.output, `${JSON.stringify(value, null, 1)}\n`);

export async function takeInventory(state) {
  const { actors, call, enc, group, OPENVIEW } = await import('../rest/lib.mjs');
  const { keycloakAdmin, signInAs } = await import('./accounts.mjs');
  const { pendingJobs, queueDepths, schema, storedHomes, storeFindings } = await import('./stores.mjs');
  const recordedHomes = await storedHomes(Object.values(state.users).map(user => user.id));
  const people = await actors();
  people.user3 = await signInAs(state.joined);
  people.user4 = await signInAs(state.namesake);
  const { admin, ...readers } = people;
  const auth = readers.user1.auth;

  const read = async (as, path, opts) => {
    const response = await call(as, 'GET', path, undefined, opts);
    return { status: response.status, body: response.body ?? null };
  };

  const artifacts = {};
  // Bounded, so the reads do not compete with the services recovering from a restart.
  const queue = [...state.artifacts];
  await Promise.all(Array.from({ length: 6 }, async () => {
    for (let entry = queue.shift(); entry; entry = queue.shift()) {
      const versioned = entry.kind !== 'instance';
      const [document, permissions, versions, seenByUser2, seenByUser3] = await Promise.all([
        read(auth, entry.at), read(auth, `${entry.at}/permissions`),
        versioned ? read(auth, `${entry.at}/versions`) : null,
        read(readers.user2.auth, entry.at).then(r => r.status), read(readers.user3.auth, entry.at).then(r => r.status),
      ]);
      artifacts[entry.id] = { kind: entry.kind, document, permissions, versions, seenByUser2, seenByUser3 };
    }
  }));

  const folders = {};
  for (const { id } of state.folders) {
    const at = `/folders/${enc(id)}`;
    const contents = await read(auth, `${at}/contents?limit=500`);
    folders[id] = { folder: await read(auth, at), permissions: await read(auth, `${at}/permissions`),
      contents: (contents.body?.resources ?? []).map(resource => resource['@id']).sort() };
  }
  // The home folders of the two people who share a name, each read by its owner.
  const homes = {};
  for (const name of ['user3', 'user4']) {
    const { auth: own, profile: { homeFolderId } } = readers[name];
    const at = `/folders/${enc(homeFolderId)}`;
    const contents = await read(own, `${at}/contents?limit=500`);
    homes[name] = { folder: await read(own, at), permissions: await read(own, `${at}/permissions`),
      contents: { status: contents.status, ids: (contents.body?.resources ?? []).map(resource => resource['@id']).sort() } };
  }
  const groups = {};
  for (const id of state.groups) {
    groups[id] = { group: (await group(auth, 'GET', `/groups/${enc(id)}`)).body,
      members: (await group(auth, 'GET', `/groups/${enc(id)}/users`)).body };
  }
  const found = {};
  for (const [name, person] of Object.entries(readers)) {
    const response = await call(person.auth, 'GET', `/search?q=${enc(state.term)}&limit=500`);
    found[name] = (response.body?.resources ?? []).map(resource => resource['@id']).sort();
  }
  const profile = ({ profile: p }) => ({ id: p['@id'], homeFolderId: p.homeFolderId, roles: [...(p.roles ?? [])].sort(),
    permissions: [...(p.permissions ?? [])].sort(), apiKeys: (p.apiKeys ?? []).length });
  return {
    artifacts, folders, homes, recordedHomes, groups, found,
    categories: await read(admin.auth, '/categories/tree'),
    open: (await call(null, 'GET', state.open, undefined, { base: OPENVIEW })).status,
    profiles: Object.fromEntries(Object.entries(readers).map(([name, person]) => [name, profile(person)])),
    accounts: await (await keycloakAdmin()).accounts(),
    stores: await storeFindings(), jobs: await pendingJobs(), queues: queueDepths(), schema: await schema(),
  };
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  if (!options.output) throw new Error('--output is required');
  if (options.compare) {
    const [before, after] = positionals.map(json);
    const result = compareInventories(before, after);
    write(result);
    for (const line of result.changes) console.log(`  · ${line}`);
    for (const line of result.failures) console.error(`  ✗ ${line}`);
    console.log(`${result.failures.length ? 'FAIL' : 'PASS'}: ${result.compared} records compared, `
      + `${result.failures.length} failure(s), ${result.changes.length} permitted change(s)`);
    process.exitCode = result.failures.length ? 1 : 0;
  } else {
    const inventory = await takeInventory(json(options.state));
    write(inventory);
    console.log(`Recorded ${Object.keys(inventory.artifacts).length} artifacts; ${inventory.stores.length} store difference(s), `
      + `${inventory.jobs.length} pending job(s).`);
  }
}
