import { existsSync } from 'node:fs';
import { join } from 'node:path';
import assert from 'node:assert/strict';
import { lookup as dnsLookup } from 'node:dns/promises';
import { exactResults, assertNoDisclosure, converge, searchPath, resultMetadata, resultAuthority } from './assertions.mjs';

// The REST and all tiers always exercise value constraints on the guarded local stack.
// The phase seeds one synthetic definition and one field bound to its published version in the run
// root. It checks type filtering, exact identities, the datatype a definition's result carries,
// private, shared and revoked access, refused deletion while bound, and that deleted fixtures leave no
// stale search result. A second definition lists coded answers, and a second field is bound to it, to check
// that both are found by an answer, each under its own permissions. One of its answers comes from a vocabulary that
// only this run cites, to check that the vocabulary list identifies it for whoever can read the definition. Importing this module makes no request and reads no credential.

export const VALUE_CONSTRAINT_KIND = 'value-constraint';
const YAML = 'application/yaml';
const VERSION = '1.0.0';
const MARKER = 'Vcwitness';
const RULES = Object.freeze({ datatype: 'xsd:string', minLength: 6, maxLength: 16, regex: '^SP-[A-Z0-9]+$' });
const ANSWER_MARKER = 'Vcanswer';
const ANSWERS = Object.freeze([
  { label: 'Former Smoker', iri: 'http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#C67148' },
  { label: 'Never Smoker', iri: 'http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#C65108' }]);
/** A vocabulary that only the run with this scope cites, so what the vocabulary list returns for it is exact. */
export const vocabularyOf = scope => `Vc-${scope}`;
const endpoints = ['search', 'search-deep'];
const actors = ['reader', 'observer'];
const LOCAL_NAMES = new Set(['localhost', '127.0.0.1', '::1']);

export const typeCases = {
  'definition-only': { types: [VALUE_CONSTRAINT_KIND], expect: ['definition'] },
  'field-only': { types: ['field'], expect: ['field'] },
  combined: { types: ['field', VALUE_CONSTRAINT_KIND], expect: ['definition', 'field'] },
  excluded: { types: ['template', 'element', 'instance'], expect: [] },
};

export const answerCases = {
  word: { query: '[pv]smoker', listed: true },
  phrase: { query: '[pv]"never smoker"', listed: true },
  wildcard: { query: '[pv]smok*', listed: true },
  whole: { query: '[pv]="former smoker"', listed: true },
  identifier: { query: `[pv]=${ANSWERS[0].iri}`, listed: true },
  both: { query: '[pv]="Former Smoker" AND [pv]="Never Smoker"', listed: true },
  'part-is-not-whole': { query: '[pv]=smoker', listed: false },
  'word-order': { query: '[pv]"smoker former"', listed: false },
  'ordinary-search-ignores-answers': { query: '"Former Smoker"', listed: false },
};

export const valueConstraintChecks = [
  ...Object.keys(answerCases).flatMap(name => endpoints.map(endpoint => `answers/${name}/${endpoint}`)),
  ...['private', 'shared', 'revoked'].flatMap(state => endpoints.map(endpoint => `answers/access/${state}/${endpoint}`)),
  ...['listed', 'private', 'shared', 'revoked'].map(state => `vocabularies/${state}`),
  'identity/stored', 'binding/pinned',
  ...endpoints.flatMap(endpoint => [`publication/published/${endpoint}`, `publication/draft-absent/${endpoint}`]),
  ...endpoints.map(endpoint => `projection/datatype/${endpoint}`),
  ...Object.keys(typeCases).flatMap(name => endpoints.map(endpoint => `types/${name}/${endpoint}`)),
  ...endpoints.map(endpoint => `identity/lookup/${endpoint}`),
  ...actors.flatMap(actor => endpoints.map(endpoint => `access/private/${actor}/${endpoint}`)),
  'access/private/read',
  ...endpoints.flatMap(endpoint => [`access/shared/reader/${endpoint}`, `access/shared/observer/${endpoint}`,
    `access/shared/field-private/${endpoint}`]),
  'access/shared/shared-with-me', 'access/shared/read',
  ...actors.flatMap(actor => endpoints.map(endpoint => `access/revoked/immediate/${actor}/${endpoint}`)),
  ...endpoints.map(endpoint => `access/revoked/settled/${endpoint}`),
  'access/revoked/read',
  'deletion/bound-refused', 'deletion/bound-retained', 'deletion/field-read-404', 'deletion/field-unsearchable',
  'deletion/definition-read-404', ...endpoints.map(endpoint => `deletion/definition-unsearchable/${endpoint}`),
  'deletion/stays-unsearchable',
].map(id => `value-constraint/${id}`);

export function localStackAddresses(api, env = process.env) {
  const dockerMode = Boolean(env.CEDAR_DOCKER_MODE)
    || Boolean(env.CEDAR_HOME && existsSync(join(env.CEDAR_HOME, '.cedar', 'docker-deployment.json')));
  const keycloakHost = dockerMode ? '127.0.0.1' : (env.CEDAR_KEYCLOAK_HOST ?? '127.0.0.1');
  return {
    'resource server': api.RESOURCE,
    'user server': api.USER_SERVER,
    'group server': api.GROUP_SERVER,
    Keycloak: env.CEDAR_KEYCLOAK_BASE
      ?? `http://${keycloakHost}:${env.CEDAR_KEYCLOAK_HTTP_PORT ?? '8080'}`,
  };
}

/** Refuses every address that is neither loopback nor a local `.orgx` name resolving only to loopback. */
export async function requireLocalStack(addresses, { lookup = dnsLookup } = {}) {
  for (const [label, address] of Object.entries(addresses)) {
    assert.ok(address, `Value-constraint search coverage requires the ${label} address`);
    const host = new URL(address).hostname.replace(/^\[|\]$/g, '');
    assert.ok(LOCAL_NAMES.has(host) || host.endsWith('.orgx'),
      `Value-constraint search coverage requires a local stack; the ${label} is not a loopback or local .orgx address`);
    const resolved = await lookup(host, { all: true });
    const loopback = entry => entry.family === 4 ? entry.address.startsWith('127.') : entry.address === '::1';
    assert.ok(resolved.length && resolved.every(loopback),
      `Value-constraint search coverage requires a local stack; the ${label} does not resolve only to loopback`);
  }
}

// A JSON string is a valid YAML double-quoted scalar, so names, identifiers and patterns need no escaping.
const scalar = value => JSON.stringify(String(value));
export function definitionYaml(name, description) {
  return ['type: value-constraint', `name: ${scalar(name)}`, `description: ${scalar(description)}`,
    `datatype: ${RULES.datatype}`, `minLength: ${RULES.minLength}`, `maxLength: ${RULES.maxLength}`,
    `regex: ${scalar(RULES.regex)}`, ''].join('\n');
}
export function codedDefinitionYaml(name, description, vocabulary) {
  return ['type: value-constraint', `name: ${scalar(name)}`, `description: ${scalar(description)}`, 'datatype: iri', 'values:',
    ...ANSWERS.flatMap(({ label, iri }) => ['  - type: term', '    vocabulary: {acronym: NCIT, system: bioportal}', `    termIri: ${scalar(iri)}`,
      `    termLabel: ${scalar(label)}`]),
    '  - type: term', `    vocabulary: {acronym: ${scalar(vocabulary)}, system: external}`,
    '    termIri: "https://example.org/value-constraint/passive-smoker"', '    termLabel: "Passive Smoker"', ''].join('\n');
}
export function boundFieldYaml(name, description, constraintId, version = VERSION, type = 'text-field') {
  return [`type: ${type}`, `name: ${scalar(name)}`, `description: ${scalar(description)}`,
    'constraint:', `  id: ${scalar(constraintId)}`, `  version: ${scalar(version)}`, ''].join('\n');
}

/** Creates a definition, publishes it and binds a field to the published version. */
async function createBoundPair({ f, request, definition, field, folder, definitionBody, fieldBody }) {
  const definitionId = await f.create(definition, 'value-constraints', definitionBody, { folder, contentType: YAML });
  // Publication is conditional on the definition's own revision, not on a read of the command route.
  const draft = await request('owner', 'GET', f.path(definition));
  assert.equal(draft.status, 200, `read draft value constraint: ${draft.status}`);
  const publication = await request('owner', 'PATCH', f.path(definition) + '/publication', { newVersion: VERSION },
    { conditional: true, current: draft });
  assert.equal(publication.status, 200, `publish value constraint: ${publication.status}`);
  const fieldId = await f.create(field, 'template-fields', fieldBody(definitionId), { folder, contentType: YAML });
  return [definitionId, fieldId];
}

/** Finds a definition, and the field that holds a copy of its answers, by an answer. */
async function runAnswerSearches({ fixtures: f, request, record, settle, pair }) {
  const scope = f.scope;
  const types = typeCases.combined.types;
  const search = (actor, query, endpoint = 'search') => request(actor, 'GET', searchPath({ query, types }, scope, { endpoint }));
  const { word } = answerCases;
  const vocabulary = vocabularyOf(scope);
  const listed = async (actor, expected) => {
    const response = await request(actor, 'GET', `/search/term-sources?${new URLSearchParams({ q: vocabulary.toLowerCase() })}`);
    assert.equal(response.status, 200, `Vocabulary list status ${response.status}`);
    assert.deepEqual(response.body, { totalCount: expected.length, termSources: expected });
  };
  await settle('listed answers indexed', async () => exactResults(await search('owner', word.query), pair));
  await record('vocabularies/listed', async () => {
    await listed('owner', [vocabulary]);
    exactResults(await request('owner', 'GET', searchPath({ query: '*', types, parameters: { term_source: vocabulary } }, scope)), pair);
  });
  await record('vocabularies/private', () => listed('reader', []));
  for (const endpoint of endpoints) {
    for (const [id, { query, listed: found }] of Object.entries(answerCases)) await record(`answers/${id}/${endpoint}`, async () =>
      exactResults(await search('owner', query, endpoint), found ? pair : []));
    await record(`answers/access/private/${endpoint}`, async () => {
      const response = await search('reader', word.query, endpoint);
      exactResults(response, []);
      assertNoDisclosure(response, pair);
    });
  }
  // A grant on the definition does not extend to the private field that holds the same answers.
  await f.permissions('vc-answers', { direct: 'viewer' });
  await settle('listed answers follow a grant', async () => assert.ok(
    (await search('reader', word.query)).body.resources.some(row => row['@id'] === pair[0]), 'The granted definition is absent'));
  for (const endpoint of endpoints) await record(`answers/access/shared/${endpoint}`, async () => {
    const response = await search('reader', word.query, endpoint);
    exactResults(response, [pair[0]]);
    assertNoDisclosure(response, [pair[1]]);
  });
  await record('vocabularies/shared', () => listed('reader', [vocabulary]));
  await f.permissions('vc-answers', {});
  for (const endpoint of endpoints) await record(`answers/access/revoked/${endpoint}`, async () => {
    assertNoDisclosure(await search('reader', word.query, endpoint), pair);
    await settle(`listed answers follow a revocation ${endpoint}`, async () => exactResults(await search('reader', word.query, endpoint), []));
  });
  // The list is read from the index alone, so it follows a revocation once the index does.
  await record('vocabularies/revoked', () => settle('the vocabulary list follows a revocation', () => listed('reader', [])));
  await f.remove('vc-answers-field');
  await f.remove('vc-answers');
}

export async function runValueConstraints({ fixtures: f, request, check, timing = {}, settleMs = 3000,
  sleep = ms => new Promise(resolve => setTimeout(resolve, ms)) }) {
  // Always scope by the run token, also in isolated mode, so no other definition can enter a result.
  const scope = f.scope;
  const names = { definition: `${scope} ${MARKER} definition`, field: `${scope} ${MARKER} field` };
  const folder = f.id('root');
  const [definitionId, fieldId] = await createBoundPair({ f, request, definition: 'vc-definition', field: 'vc-field', folder,
    definitionBody: definitionYaml(names.definition, scope), fieldBody: id => boundFieldYaml(names.field, scope, id) });
  const answerName = kind => `${scope} ${ANSWER_MARKER} ${kind}`;
  const answerPair = await createBoundPair({ f, request, definition: 'vc-answers', field: 'vc-answers-field', folder,
    definitionBody: codedDefinitionYaml(answerName('definition'), scope, vocabularyOf(scope)),
    fieldBody: id => boundFieldYaml(answerName('field'), scope, id, VERSION, 'controlled-term-field') });

  const idOf = { definition: definitionId, field: fieldId };
  const both = [definitionId, fieldId];
  const metadata = new Map([[definitionId, { name: names.definition, kind: VALUE_CONSTRAINT_KIND }],
    [fieldId, { name: names.field, kind: 'field' }]]);
  const search = (actor, types, { endpoint = 'search', parameters } = {}) => request(actor, 'GET',
    searchPath({ query: MARKER, types, ...(parameters ? { parameters } : {}) }, scope, { endpoint }));
  const lookupId = (actor, id, endpoint = 'search') => request(actor, 'GET', `/${endpoint}?${new URLSearchParams({ id })}`);
  const settle = (describe, probe) => converge(probe, { ...timing, describe });
  const record = (id, action) => check(`value-constraint/${id}`, action);
  const published = { publication_status: 'bibo:published' };
  const withheld = response => { exactResults(response, []); assertNoDisclosure(response, both); };
  // AbstractSearchResource.readableOrRedacted preserves the requested identity for a
  // known-id lookup. Every other search must omit unreadable resources entirely.
  const redacted = response => {
    exactResults(response, [definitionId]);
    const row = response.body.resources[0];
    const visible = Object.fromEntries(Object.entries(row).filter(([, value]) => value !== null));
    assert.deepEqual(visible, { '@id': definitionId, resourceType: VALUE_CONSTRAINT_KIND, activeUserCanRead: false },
      'An unreadable definition must only identify its type and id and deny access');
    assertNoDisclosure(response, [fieldId, names.definition, names.field]);
  };
  const refusedRead = response => {
    assert.ok([403, 404].includes(response.status), `A refused definition read answered ${response.status}`);
    assert.ok(!String(response.text ?? '').includes(names.definition), 'A refused read disclosed the definition');
  };
  const read = alias => request('owner', 'GET', f.path(alias));

  await Promise.all([
    (async () => {
  // ── stored identities ──────────────────────────────────────────────────────
  await record('identity/stored', async () => {
    assert.ok(definitionId.includes('/value-constraints/'), 'The created definition is not a value constraint');
    const stored = await read('vc-definition');
    assert.equal(stored.status, 200);
    assert.equal(stored.body?.['@id'], definitionId, 'The definition read returned another identity');
    assert.equal(stored.body?.['schema:name'], names.definition);
    assert.equal(stored.body?.['bibo:status'], 'bibo:published', 'The definition is not published');
    assert.equal(stored.body?.['pav:version'], VERSION, 'The definition lacks its published version');
  });
  await record('binding/pinned', async () => {
    const stored = await read('vc-field');
    assert.equal(stored.status, 200);
    assert.equal(stored.body?.['@id'], fieldId);
    assert.equal(stored.body?._valueConstraintRef?.id, definitionId, 'The field refers to another definition');
    assert.equal(stored.body?._valueConstraintRef?.version, VERSION, 'The field does not pin the published version');
    assert.equal(stored.body?._valueConstraints?.maxLength, RULES.maxLength, 'The field lacks the published rules');
    assert.equal(stored.body?._valueConstraints?.regex, RULES.regex, 'The field lacks the published pattern');
  });

  // Asynchronous indexing settles once. Every check below is a single static read.
  await settle('value-constraint fixtures indexed as published', async () => {
    exactResults(await search('owner', typeCases.combined.types), both);
    exactResults(await search('owner', [VALUE_CONSTRAINT_KIND], { parameters: published }), [definitionId]);
    exactResults(await search('owner', [VALUE_CONSTRAINT_KIND], { parameters: { publication_status: 'bibo:draft' } }), []);
  });
  for (const endpoint of endpoints) {
    await record(`publication/published/${endpoint}`, async () => {
      const response = await search('owner', [VALUE_CONSTRAINT_KIND], { endpoint, parameters: published });
      exactResults(response, [definitionId]);
      resultMetadata(response, metadata);
    });
    await record(`publication/draft-absent/${endpoint}`, async () => exactResults(await search('owner', [VALUE_CONSTRAINT_KIND],
      { endpoint, parameters: { publication_status: 'bibo:draft' } }), []));
    // Both value-constraint and field results carry their datatype so search can filter and display
    // compatible definitions and fields without reading each artifact.
    await record(`projection/datatype/${endpoint}`, async () => {
      const response = await search('owner', typeCases.combined.types, { endpoint });
      exactResults(response, both);
      const row = id => response.body.resources.find(item => item?.['@id'] === id);
      assert.equal(row(definitionId)?.datatype, RULES.datatype, 'A value-constraint result does not carry its datatype');
      assert.equal(row(fieldId)?.datatype, RULES.datatype, 'A field result does not carry its datatype');
    });
    for (const [name, { types, expect }] of Object.entries(typeCases)) await record(`types/${name}/${endpoint}`, async () => {
      const response = await search('owner', types, { endpoint });
      exactResults(response, expect.map(key => idOf[key]));
      resultMetadata(response, metadata);
    });
    await record(`identity/lookup/${endpoint}`, async () => {
      const response = await lookupId('owner', definitionId, endpoint);
      exactResults(response, [definitionId]);
      resultMetadata(response, metadata);
    });
  }

  // ── private ────────────────────────────────────────────────────────────────
  for (const actor of actors) for (const endpoint of endpoints) await record(`access/private/${actor}/${endpoint}`, async () => {
    withheld(await search(actor, typeCases.combined.types, { endpoint }));
    redacted(await lookupId(actor, definitionId, endpoint));
  });
  await record('access/private/read', async () => refusedRead(await request('reader', 'GET', f.path('vc-definition'))));

  // ── shared with the reader ─────────────────────────────────────────────────
  await f.permissions('vc-definition', { direct: 'viewer' });
  await settle('value-constraint reader grant', async () =>
    exactResults(await search('reader', [VALUE_CONSTRAINT_KIND]), [definitionId]));
  for (const endpoint of endpoints) {
    await record(`access/shared/reader/${endpoint}`, async () => {
      const response = await search('reader', [VALUE_CONSTRAINT_KIND], { endpoint });
      exactResults(response, [definitionId]);
      resultMetadata(response, metadata);
      resultAuthority(response.body.resources[0], 'viewer', false);
      exactResults(await lookupId('reader', definitionId, endpoint), [definitionId]);
    });
    await record(`access/shared/observer/${endpoint}`, async () => {
      withheld(await search('observer', typeCases.combined.types, { endpoint }));
      redacted(await lookupId('observer', definitionId, endpoint));
    });
    // A grant on the definition does not extend to the private field bound to it.
    await record(`access/shared/field-private/${endpoint}`, async () => {
      const response = await search('reader', typeCases.combined.types, { endpoint });
      exactResults(response, [definitionId]);
      assertNoDisclosure(response, [fieldId]);
    });
  }
  await record('access/shared/shared-with-me', async () => exactResults(await search('reader', [VALUE_CONSTRAINT_KIND],
    { parameters: { sharing: 'shared-with-me' } }), [definitionId]));
  await record('access/shared/read', async () => {
    const granted = await request('reader', 'GET', f.path('vc-definition'));
    assert.equal(granted.status, 200, 'A viewer cannot read the granted definition');
    assert.equal(granted.body?.['@id'], definitionId);
    assert.equal(granted.body?.['schema:name'], names.definition);
  });

  // ── revoked ────────────────────────────────────────────────────────────────
  await f.permissions('vc-definition', {});
  // Security assertion is immediate; eventual index cleanup must not hide a disclosure.
  for (const actor of actors) for (const endpoint of endpoints) await record(`access/revoked/immediate/${actor}/${endpoint}`, async () => {
    assertNoDisclosure(await search(actor, typeCases.combined.types, { endpoint }), both);
    redacted(await lookupId(actor, definitionId, endpoint));
  });
  for (const endpoint of endpoints) await record(`access/revoked/settled/${endpoint}`, () => settle(`value-constraint revocation ${endpoint}`,
    async () => {
      exactResults(await search('reader', typeCases.combined.types, { endpoint }), []);
      redacted(await lookupId('reader', definitionId, endpoint));
    }));
  await record('access/revoked/read', async () => refusedRead(await request('reader', 'GET', f.path('vc-definition'))));

  // ── deletion ───────────────────────────────────────────────────────────────
  await record('deletion/bound-refused', async () => {
    const refused = await request('owner', 'DELETE', f.path('vc-definition'), undefined, { conditional: true });
    assert.equal(refused.status, 409, 'Deleting a bound definition must be refused');
    const text = String(refused.text ?? '');
    assert.ok(!text.includes(fieldId) && !text.includes(names.field), 'The refusal identifies the referring field');
  });
  await record('deletion/bound-retained', async () => {
    assert.equal((await read('vc-definition')).status, 200, 'A refused deletion removed the definition');
    for (const endpoint of endpoints) exactResults(await search('owner', [VALUE_CONSTRAINT_KIND], { endpoint }), [definitionId]);
  });
  await f.remove('vc-field');
  await record('deletion/field-read-404', async () => assert.equal((await read('vc-field')).status, 404));
  await record('deletion/field-unsearchable', () => settle('deleted bound field leaves search', async () => {
    for (const endpoint of endpoints) {
      exactResults(await search('owner', ['field'], { endpoint }), []);
      exactResults(await search('owner', [VALUE_CONSTRAINT_KIND], { endpoint }), [definitionId]);
    }
  }));
  await f.remove('vc-definition');
  await record('deletion/definition-read-404', async () => assert.equal((await read('vc-definition')).status, 404));
  for (const endpoint of endpoints) await record(`deletion/definition-unsearchable/${endpoint}`, () => settle(
    `deleted definition leaves ${endpoint}`, async () => {
      exactResults(await search('owner', typeCases.combined.types, { endpoint }), []);
      exactResults(await lookupId('owner', definitionId, endpoint), []);
    }));
  // A projection rebuilt after deletion once resurrected a document: read twice, apart, as both users.
  await record('deletion/stays-unsearchable', async () => {
    for (const pass of [1, 2]) {
      await sleep(settleMs);
      for (const actor of ['owner', 'reader']) for (const endpoint of endpoints) {
        const response = await search(actor, typeCases.combined.types, { endpoint });
        assert.equal(response.body?.totalCount, 0, `Deleted value-constraint fixtures returned for the ${actor} on read ${pass}`);
        exactResults(response, []);
        exactResults(await lookupId(actor, definitionId, endpoint), []);
      }
    }
  });
    })(),
    runAnswerSearches({ fixtures: f, request, record, settle, pair: answerPair }),
  ]);
}