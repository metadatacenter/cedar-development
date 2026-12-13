import test from 'node:test';
import assert from 'node:assert/strict';
import { responseContractProblem, componentContractProblem } from './response-contract.mjs';

const answer = body => ({ status: 200, body, headers: new Headers({ 'content-type': 'application/json; charset=utf-8' }) });
const user = { '@id': 'https://example.org/users/reader' };

test('group contracts enforce required fields, closed properties and URI types while allowing null descriptions', () => {
  const group = { '@id': 'https://example.org/groups/test', resourceType: 'group', 'schema:name': 'Test',
    'schema:description': null, specialGroup: null };
  assert.equal(responseContractProblem('group', answer(group)), null);
  const { 'schema:name': omitted, ...missingName } = group;
  assert.match(responseContractProblem('group', answer(missingName)), /required property 'schema:name'/);
  assert.match(responseContractProblem('group', answer({ ...group, unexpected: true })), /additional properties/);
  assert.match(responseContractProblem('group', answer({ ...group, '@id': 'not a URI' })), /uri/);
});

test('permission contracts resolve nested references and reject an invalid role', () => {
  const permissions = { owner: user, userPermissions: [{ user, role: 'viewer' }], groupPermissions: [] };
  assert.equal(responseContractProblem('permissions', answer(permissions)), null);
  assert.match(responseContractProblem('permissions', answer({ ...permissions,
    userPermissions: [{ user, role: 'administrator' }] })), /allowed values/);
  assert.match(responseContractProblem('permissions', answer({ ...permissions, owner: {} })), /required property '@id'/);
});

test('listings allow documented extensions but refuse missing fields and type drift without coercion', () => {
  const listing = { '@context': {}, currentOffset: 0, nodeListQueryType: 'folder', totalCount: 1,
    resources: [{ '@id': 'https://example.org/templates/test', resourceType: 'template', extra: true }],
    extra: { future: true }, categoryName: null };
  assert.equal(responseContractProblem('listing', answer(listing)), null);
  const { totalCount: omitted, ...missingCount } = listing;
  assert.match(responseContractProblem('listing', answer(missingCount)), /required property 'totalCount'/);
  const wrongType = { ...listing, totalCount: '1' };
  assert.match(responseContractProblem('listing', answer(wrongType)), /integer/);
  assert.equal(wrongType.totalCount, '1');
  assert.match(responseContractProblem('listing', answer({ ...listing, resources: [{}] })), /required property/);
});

test('contract mistakes, failed HTTP calls and non-JSON responses cannot silently pass', () => {
  assert.match(responseContractProblem('missing-contract', answer({})), /Unknown response contract/);
  assert.match(responseContractProblem('group', { ...answer({}), status: 403 }), /expected HTTP 200/);
  assert.match(responseContractProblem('group', { ...answer({}), headers: new Headers() }), /expected JSON/);
});

// Non-empty, representative wire shapes keep nullability fixes from passing only on empty lists.
// Negative controls prove the schemas still reject the wrong types without coercion.
test('user summaries retain numeric timestamps and nullable reserved properties', () => {
  const summary = { lastUpdatedOnTS: 1796230000000, createdOnTS: 1796230000000,
    'schema:description': null, 'schema:identifier': null, sourceHash: null };
  assert.equal(responseContractProblem('users', answer({ users: [summary] })), null);
  assert.match(responseContractProblem('users', answer({ users: [{ ...summary, lastUpdatedOnTS: '1796230000000' }] })), /integer/);
});

test('profile preferences can have no selected folder or modified-date filter', () => {
  const uiPreferences = { folderView: { currentFolderId: null, sortBy: null, sortDirection: null, viewMode: null },
    workspace: { modified: null, modifiedAfter: null, modifiedBefore: null }, stylesheet: null };
  assert.equal(responseContractProblem('profile', answer({ uiPreferences })), null);
  assert.match(responseContractProblem('profile', answer({ uiPreferences: { workspace: { modified: 'never' } } })), /allowed values/);
  assert.match(responseContractProblem('profile', answer({ uiPreferences: { folderView: { currentFolderId: 12 } } })), /string/);
});

test('log boards retain nullable query fields and endpoint-backed boards have no spec', () => {
  const spec = { table: 'request', from: null, to: null, filters: [{ col: 'userId', op: 'isnull', val: null, vals: null }],
    groupBy: null, metrics: null, orderBy: null, limit: null, cursor: null, having: null, source: null };
  assert.equal(responseContractProblem('logBoards', answer([{ spec, note: null, endpoint: null },
    { spec: null, note: null, endpoint: '/logs/explorer/requests' }])), null);
  assert.match(responseContractProblem('logBoards', answer([{ spec: { ...spec, groupBy: 'component' } }])), /array/);
  assert.match(responseContractProblem('logBoards', answer([{ spec: 'query' }])), /object/);
});

test('log requests allow absent identity and error metadata without accepting wrong scalar types', () => {
  const row = { globalRequestId: null, handler: null, userId: null, authSource: null, apiKeyHash: null,
    status: null, durationNanos: 1000, errorPack: null };
  assert.equal(responseContractProblem('logRequests', answer({ requests: [row] })), null);
  assert.match(responseContractProblem('logRequests', answer({ requests: [{ ...row, status: '200' }] })), /integer/);
});

test('the terminology report and its history retain numeric counts and boolean current flags', () => {
  assert.match(responseContractProblem('terminologyReport', answer({ sources: [{ releases: '2' }] })), /integer/);
  assert.match(responseContractProblem('terminologyHistory', answer({ snapshots: [{ current: 'true' }] })), /boolean/);
});

test('terminology catalogs describe omitted details and optional value-set metadata', () => {
  const details = { categories: null, creationDate: null, description: null, documentation: null,
    hasOntologyLanguage: null, homepage: null, publication: null, released: null, version: null };
  assert.equal(responseContractProblem('ontologies', answer([{ details }, { details: null }])), null);
  assert.match(responseContractProblem('ontologies', answer([{ details: { ...details, categories: 'category' } }])), /array/);
  const valueSet = { created: null, creator: null, definitions: null, relations: null, synonyms: null };
  assert.equal(responseContractProblem('valueSets', answer([valueSet])), null);
  assert.match(responseContractProblem('valueSets', answer([{ ...valueSet, synonyms: 123 }])), /array/);
  assert.equal(responseContractProblem('valueSetCollections', answer([{ details: null }])), null);
  assert.match(responseContractProblem('valueSetCollections', answer([{ details: 'details' }])), /object/);
});

test('all service error schemas admit null enums and scalar, array and structured diagnostic values', () => {
  const error = { status: 'BAD_REQUEST', statusCode: 400, errorKey: null, errorReasonKey: null, errorType: null,
    suggestedAction: null, message: null, parameters: { limit: -1, type: 'string', accepted: ['name'], value: null },
    objects: { report: { valid: false }, outcomes: [] }, entities: null, operation: null, errorId: null };
  for (const server of ['artifact', 'bridge', 'group', 'messaging', 'monitor', 'openview', 'repo',
    'resource', 'terminology', 'user', 'worker']) {
    assert.equal(componentContractProblem(server, 'CedarError', error), null, server);
    assert.match(componentContractProblem(server, 'CedarError', { ...error, errorKey: 'madeUpError' }), /allowed values/);
    assert.match(componentContractProblem(server, 'CedarError', { ...error, parameters: [] }), /object/);
  }
});

test('nullable sender and resource enums retain their allowed-value restrictions', () => {
  assert.equal(componentContractProblem('messaging', 'MessageSender', { id: 'https://example.org/users/test', senderType: 'user', processId: null }), null);
  assert.match(componentContractProblem('messaging', 'MessageSender', { processId: 'unknown-process' }), /allowed values/);
  const resource = { '@id': 'https://example.org/templates/test', resourceType: 'template', everybodyPermission: null };
  assert.equal(componentContractProblem('resource', 'FilesystemResourceRecord', resource), null);
  assert.match(componentContractProblem('resource', 'FilesystemResourceRecord', { ...resource, everybodyPermission: 'admin' }), /allowed values/);
});
