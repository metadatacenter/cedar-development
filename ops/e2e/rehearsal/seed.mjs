#!/usr/bin/env node
// Populate a disposable stack with the state an upgrade has to carry across.
//
//   node rehearsal/seed.mjs --output state.json
//
// Every relationship the workspace holds is represented: users, groups, nested folders, each kind of
// artifact, instances, version chains, shares, categories, open artifacts and a transferred owner.
// Nothing is removed afterwards. The caller discards the stack.
import { writeFileSync } from 'node:fs';
import { parseArgs } from 'node:util';
import {
  actors, artifactBody, call, enc, everybodyGroup, group, mutate, mutateGroup, permissions, poll,
} from '../rest/lib.mjs';
import { boundFieldYaml, definitionYaml, YAML } from '../rest/value-constraints.mjs';
import { keycloakAdmin, signInAs } from './accounts.mjs';
import { STAMP } from './stamp.mjs';
import { pendingJobs, queueDepths } from './stores.mjs';

const { values: options } = parseArgs({ options: {
  output: { type: 'string' }, instances: { type: 'string', default: '40' },
} });
if (!options.output) throw new Error('--output is required');

const PATHS = {
  template: '/templates', element: '/template-elements', field: '/template-fields',
  instance: '/template-instances', 'value-constraint': '/value-constraints',
};
const label = what => `Rehearsal ${what} ${STAMP}`;

function expect(response, statuses, what) {
  if (![statuses].flat().includes(response.status)) {
    throw new Error(`${what}: expected ${statuses}, got ${response.status}: ${(response.text ?? '').slice(0, 300)}`);
  }
  return response;
}

const state = { run: STAMP, users: {}, folders: [], artifacts: [], groups: [], categories: [], chains: [] };

const { user1, user2, admin } = await actors();
if (!admin) throw new Error('CEDAR_ADMIN_USER_API_KEY is required to seed categories');
const auth = user1.auth;

// Two people of one name who joined through Keycloak, beside the two the realm seed ships. Home
// folders are named after their owners and share a parent, so the second one's name takes a number.
const keycloak = await keycloakAdmin();
const joining = who => ({ username: `${who}-${STAMP}@test.com`, password: `${who}-${STAMP}`,
  firstName: 'Rehearsal', lastName: `Namesake ${STAMP}` });
state.joined = joining('rehearsal');
state.namesake = joining('namesake');
await keycloak.createUser(state.joined);
await keycloak.createUser(state.namesake);
const user3 = await signInAs(state.joined);
const user4 = await signInAs(state.namesake);
const people = { user1, user2, user3, user4 };
for (const [name, user] of Object.entries(people)) {
  state.users[name] = { id: user.profile['@id'], homeFolderId: user.profile.homeFolderId };
}
const [home, secondHome] = await Promise.all([user3, user4].map(async person =>
  expect(await call(person.auth, 'GET', `/folders/${enc(person.profile.homeFolderId)}`), 200, 'home folder').body));
if (home['@id'] === secondHome['@id'] || secondHome['schema:name'] !== `${home['schema:name']} (2)`) {
  throw new Error(`Two people of one name need home folders of their own, not "${home['schema:name']}" and "${secondHome['schema:name']}"`);
}
// Something of their own in each, so the comparison can tell the two folders apart by what they hold.
const ownWork = {};
for (const [name, person] of Object.entries({ user3, user4 })) {
  ownWork[name] = expect(await call(person.auth, 'POST', '/folders', { folderId: person.profile.homeFolderId,
    'schema:name': label('own work'), 'schema:description': `Seeded before an upgrade (${STAMP})` }), 201, 'a folder in a home folder').body['@id'];
}

async function folder(name, parent) {
  const made = expect(await call(auth, 'POST', '/folders', {
    folderId: parent, 'schema:name': label(name), 'schema:description': `Seeded before an upgrade (${STAMP})`,
  }), 201, `folder ${name}`);
  state.folders.push({ id: made.body['@id'], name: label(name) });
  return made.body['@id'];
}

async function artifact(kind, name, parent, extra = {}, body) {
  const made = expect(await call(auth, 'POST', `${PATHS[kind]}?folder_id=${enc(parent)}`,
    body ?? artifactBody(kind, label(name), extra), body ? { contentType: YAML } : {}), 201, `${kind} ${name}`);
  const entry = { kind, id: made.body['@id'], name: label(name), at: `${PATHS[kind]}/${enc(made.body['@id'])}` };
  state.artifacts.push(entry);
  return entry;
}

const publish = (entry, newVersion) => call(auth, 'PATCH', `${PATHS[entry.kind]}/${entry.id.split('/').at(-1)}/publication`, { newVersion },
  { headers: { 'If-Match': '*' } }).then(r => expect(r, [200, 201], `publish ${entry.name} ${newVersion}`));

async function draft(entry, parent, newVersion) {
  const made = expect(await call(auth, 'POST', '/command/create-draft-artifact',
    { '@id': entry.id, folderId: parent, newVersion, propagateSharing: true }), [200, 201], `draft ${entry.name} ${newVersion}`);
  const next = { ...entry, id: made.body['@id'], at: `${PATHS[entry.kind]}/${enc(made.body['@id'])}` };
  state.artifacts.push(next);
  return next;
}

const root = await folder('workspace', user1.profile.homeFolderId);
const shared = await folder('shared', root);
const nested = await folder('nested', shared);
const deep = await folder('deep', nested);
const open = await folder('open', root);

// ── version chains: published, published, draft ─────────────────────────────
for (const kind of ['template', 'element', 'field']) {
  const first = await artifact(kind, `chained ${kind}`, nested);
  await publish(first, '1.0.0');
  const second = await draft(first, nested, '1.1.0');
  await publish(second, '1.1.0');
  const third = await draft(second, nested, '2.0.0');
  state.chains.push({ kind, ids: [first.id, second.id, third.id] });
}

// ── instances of a published template, spread over two folders ──────────────
const basis = state.chains.find(chain => chain.kind === 'template').ids[1];
for (let i = 0; i < Number(options.instances); i++) {
  await artifact('instance', `instance ${String(i).padStart(3, '0')}`, i % 2 ? deep : nested, { 'schema:isBasedOn': basis });
}

// ── a standalone value constraint, and a field bound to its published version ─
const constraint = await artifact('value-constraint', 'constraint', shared, {}, definitionYaml(label('constraint')));
await publish(constraint, '1.0.0');
await artifact('field', 'bound field', shared, {}, boundFieldYaml(label('bound field'), constraint.id, '1.0.0'));

// ── a group and four kinds of grant ─────────────────────────────────────────
const everybody = await everybodyGroup(auth);
const team = expect(await group(auth, 'POST', '/groups',
  { 'schema:name': label('group'), 'schema:description': 'Seeded before an upgrade' }), 201, 'group').body['@id'];
state.groups.push(team);
const member = (user, administrator) => ({ user: { '@id': user.profile['@id'] }, administrator, member: true });
expect(await mutateGroup(auth, 'PUT', `/groups/${enc(team)}/users`,
  { users: [member(user1, true), member(user3, false)] }), 200, 'group members');

const owner = user1.profile['@id'];
const grant = async (at, grants, what) => expect(await mutate(auth, 'PUT', `${at}/permissions`, permissions(owner, grants)), 200, what);
await grant(`/folders/${enc(shared)}`, { users: [[user2.profile['@id'], 'editor']], groups: [[team, 'viewer']] }, 'share a folder');
const everyone = await artifact('template', 'everybody template', root);
await grant(everyone.at, { groups: [[everybody['@id'], 'viewer']] }, 'share with everybody');
const managed = await artifact('element', 'managed element', root);
await grant(managed.at, { users: [[user2.profile['@id'], 'manager']] }, 'grant manager');
const handedOver = await artifact('template', 'transferred template', root);
expect(await mutate(auth, 'PATCH', `${handedOver.at}/permissions`,
  { newOwnerId: user2.profile['@id'] }), 200, 'transfer an owner');

// ── an artifact anyone can read ─────────────────────────────────────────────
const published = await artifact('template', 'open template', open);
expect(await mutate(auth, 'PATCH', published.at, { isOpen: true }, { etagPath: `${published.at}/details` }), 200, 'open an artifact');
state.open = published.at;

// ── categories: a tree, a grant and two attachments ─────────────────────────
const categoryRoot = expect(await call(admin.auth, 'GET', '/categories/root'), 200, 'category root').body['@id'];
async function category(name, parent) {
  const made = expect(await call(admin.auth, 'POST', '/categories', {
    'schema:name': label(name), 'schema:description': 'Seeded before an upgrade', parentCategoryId: parent,
    'schema:identifier': `rehearsal-${name.replaceAll(' ', '-')}-${STAMP}`,
  }), 201, `category ${name}`);
  state.categories.push(made.body['@id']);
  return made.body['@id'];
}
const parentCategory = await category('category', categoryRoot);
const childCategory = await category('subcategory', parentCategory);
// The release under test may move the caDSR classifications, so something is filed beneath them.
const flatten = node => [node, ...(node?.children ?? []).flatMap(flatten)];
const tree = expect(await call(admin.auth, 'GET', '/categories/tree'), 200, 'category tree').body;
const cadsr = flatten(tree).find(node => node?.['schema:name'] === 'NCI caDSR');
const cadsrCategory = cadsr && await category('caDSR subcategory', cadsr['@id']);
state.cadsr = cadsr?.['@id'];
for (const id of [parentCategory, childCategory, cadsrCategory].filter(Boolean)) {
  expect(await mutate(admin.auth, 'PUT', `/categories/${enc(id)}/permissions`,
    { userPermissions: [{ user: { '@id': owner }, role: 'classifier' }], groupPermissions: [] }), 200, 'grant classifier');
}
for (const [entry, categoryId] of [[everyone, childCategory], [managed, parentCategory], [published, cadsrCategory]]) {
  if (!categoryId) continue;
  expect(await call(auth, 'POST', '/command/attach-categories', { artifactId: entry.id, categoryIds: [categoryId] }),
    [200, 201, 204], 'attach a category');
}

// ── what each person can find ───────────────────────────────────────────────
const term = `Rehearsal ${STAMP}`;
const last = new Map();
// A grant on a folder reaches what the folder holds through the worker, some time after it is made.
const spreading = async () => Object.values(queueDepths()).some(Boolean)
  || (await pendingJobs()).some(job => job.label === 'CedarSearchPermissionOutbox');
for (const [name, user] of Object.entries(people)) {
  const settled = await poll(async () => {
    const found = await call(user.auth, 'GET', `/search?q=${enc(term)}&limit=500`);
    const ids = (found.body?.resources ?? []).map(resource => resource['@id']).sort();
    const seen = ids.join(' ');
    // Two early searches can agree before everything is indexed, so what must be found is named.
    const steady = seen === last.get(name) && ids.includes(everyone.id)
      && (!ownWork[name] || ids.includes(ownWork[name])) && !await spreading();
    last.set(name, seen);
    return { done: steady, count: ids.length };
  }, { tries: 30, delayMs: 2000 });
  if (!settled.done) throw new Error(`search never settled for ${name} (${settled.count} results)`);
}
state.term = term;

writeFileSync(options.output, `${JSON.stringify(state, null, 1)}\n`);
console.log(`Seeded ${state.artifacts.length} artifacts, ${state.folders.length} folders, ${state.categories.length} categories and `
  + `${Object.keys(state.users).length} users.`);
