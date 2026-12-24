#!/usr/bin/env node
// Ordinary work on seeded data after an upgrade: edit, publish, draft, share and delete.
//
//   node rehearsal/continue.mjs --state state.json
import { readFileSync } from 'node:fs';
import { parseArgs } from 'node:util';
import { actors, artifactBody, call, check, checkStatus, enc, mutate, permissions, poll, suite, summary, updateArtifact } from '../rest/lib.mjs';
import { storeFindings } from './stores.mjs';

const { values: options } = parseArgs({ options: { state: { type: 'string' } } });
const state = JSON.parse(readFileSync(options.state, 'utf8'));
const { user1, user2 } = await actors();
const auth = user1.auth;
const nested = state.folders.find(folder => folder.name.includes('nested')).id;

suite('after the upgrade: seeded artifacts stay editable');
for (const kind of ['template', 'element', 'field', 'instance']) {
  const chain = state.chains.find(entry => entry.kind === kind);
  const entry = chain ? state.artifacts.find(a => a.id === chain.ids[2]) : state.artifacts.find(a => a.kind === kind);
  const read = await call(auth, 'GET', entry.at);
  const name = `${read.body?.['schema:name']} edited`;
  checkStatus(await updateArtifact(auth, entry.at, { ...read.body, 'schema:name': name }, { current: read }), 200, `${kind}: a seeded draft saves`);
  check((await call(auth, 'GET', entry.at)).body?.['schema:name'] === name, `${kind}: the edit reads back`, 'the name did not change');
  if (!chain) continue;
  const path = entry.at.split('/')[1];
  checkStatus(await call(auth, 'PATCH', `/${path}/${entry.id.split('/').at(-1)}/publication`, { newVersion: '2.0.0' },
    { headers: { 'If-Match': '*' } }), [200, 201], `${kind}: a seeded draft publishes`);
  const next = await call(auth, 'POST', '/command/create-draft-artifact',
    { '@id': entry.id, folderId: nested, newVersion: '2.1.0', propagateSharing: true });
  if (checkStatus(next, [200, 201], `${kind}: its series takes another draft`)) {
    const versions = JSON.stringify((await call(auth, 'GET', `${entry.at}/versions`)).body ?? {});
    check([...chain.ids, next.body['@id']].every(id => versions.includes(id)), `${kind}: the chain holds all four versions`, versions.slice(0, 200));
    checkStatus(await mutate(auth, 'DELETE', `/${path}/${enc(next.body['@id'])}`), [202, 204], `${kind}: the new draft deletes`);
  }
}

suite('after the upgrade: new work beside seeded data');
const basis = state.chains.find(entry => entry.kind === 'template').ids[1];
checkStatus(await call(auth, 'POST', `/template-instances?folder_id=${enc(nested)}`,
  artifactBody('instance', `Rehearsal later instance ${state.run}`, { 'schema:isBasedOn': basis })), 201, 'an instance of a seeded template is created');
const team = `/folders/${enc(nested)}`;
checkStatus(await mutate(auth, 'PUT', `${team}/permissions`,
  permissions(user1.profile['@id'], { users: [[user2.profile['@id'], 'viewer']] })), 200, 'a seeded folder is shared');

const settled = await poll(async () => { const findings = await storeFindings(); return { done: !findings.length, findings }; }, { tries: 30, delayMs: 2000 });
check(settled.done, 'the stores agree once the work settles', JSON.stringify(settled.findings?.slice(0, 3)));
const { passed, failed } = summary();
console.log(`\n${failed ? 'FAIL' : 'PASS'}: ${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
