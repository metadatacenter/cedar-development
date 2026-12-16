import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readdirSync, readFileSync } from 'node:fs';
import { definitions, byAlias, corpusDigest } from './corpus.mjs';
import { queries, expectedAliases, journeyInventory as journeyScenarios, openContracts, resolvedContracts } from './queries.mjs';
import { transitionChecks } from './transitions.mjs';
import { maintenanceChecks } from './maintenance.mjs';
import { valueConstraintChecks } from './value-constraints.mjs';

export const actors = ['owner', 'reader'];
export const endpoints = ['search', 'search-deep'];
export const contentMatrix = queries.flatMap(test => actors.flatMap(actor => endpoints.map(endpoint => ({
  id: `content/${test.id}/${actor}/${endpoint}`, test, actor, endpoint, expected: expectedAliases(test, actor),
}))));
export const accessConfigurations = [
  ...['direct', 'group', 'inherited'].flatMap(source => ['viewer', 'editor', 'manager'].map(role => ({ source, role }))),
  { source: 'everybody', role: 'viewer' },
  { source: 'everybody-inherited', role: 'viewer' },
];
export const accessActors = ['owner', 'reader', 'observer'];
export const accessStates = ['private', 'granted', 'revoked'];
export const accessQueries = ['name', 'value'];
export const sharingViews = ['', 'shared-with-me', 'shared-with-everybody'];
export const accessMatrix = accessConfigurations.flatMap(config => accessStates.flatMap(state =>
  accessActors.flatMap(actor => accessQueries.flatMap(query => endpoints.flatMap(endpoint => sharingViews.map(sharing => ({
    id: `access/${config.source}/${config.role}/${state}/${actor}/${query}/${endpoint}/${sharing || 'all'}`,
    ...config, state, actor, query, endpoint, sharing,
    visible: sharing === 'shared-with-everybody' ? state === 'granted' && config.source.startsWith('everybody')
      : sharing === 'shared-with-me' ? actor === 'reader' && state === 'granted' && !config.source.startsWith('everybody')
      : actor === 'owner' || (state === 'granted' && (actor === 'reader' || config.source.startsWith('everybody'))),
  })))))));
export const pagingMatrix = ['field-literal', 'field-phrase', 'repeated-alpha', 'metadata-or-content', 'roles-read-content', 'metadata-nonmatch',
  'public-view-with-term', 'shared-view-with-term', 'literal-percent-quote', 'literal-percent-plus', 'literal-percent-nested', 'literal-braces']
  .flatMap(id => actors.flatMap(actor => ['offset', 'continuation'].map(mode => ({
    id: `paging/${id}/${actor}/${mode}`, test: queries.find(test => test.id === id), actor, mode,
  }))));
export const protocolMatrix = ['malformed-query', 'template-query-conflict', 'identifier-offset', 'identifier-continuation']
  .flatMap(test => actors.flatMap(actor => endpoints.map(endpoint => ({
    id: `protocol/${test}/${actor}/${endpoint}`, test, actor, endpoint,
  }))));
export const lifecycleChecks = ['rename-new', 'rename-old-gone', 'value-new', 'value-old-gone',
  'term-uri-new', 'term-uri-old-gone', 'term-label-new', 'term-label-old-gone',
  'overlap-granted', 'overlap-group-removed', 'overlap-last-grant-removed',
  'membership-granted', 'membership-removed', 'membership-restored',
  'move-inherited-grant', 'move-private-revocation', 'delete-removes-content', 'delete-read-404',
  'continuation-revocation', 'continuation-cross-user-refused', 'continuation-sharing-change-refused'].map(id => `lifecycle/${id}`);
export const exclusions = [
  'Index rebuilds and worker outages run only with explicit --maintenance on the local native development stack.',
  'Run-scoped mode wraps each expression in a unique metadata term; unwrapped semantics and uncontaminated global totals require an isolated stack.',
];

export function validateInventory() {
  const aliases = definitions.map(item => item.alias);
  assert.equal(new Set(aliases).size, aliases.length, 'Duplicate artifact alias');
  assert.equal(new Set(queries.map(test => test.id)).size, queries.length, 'Duplicate query case');
  const ids = [...contentMatrix, ...accessMatrix, ...pagingMatrix, ...protocolMatrix].map(row => row.id)
    .concat(lifecycleChecks, transitionChecks, maintenanceChecks, valueConstraintChecks);
  assert.equal(new Set(ids).size, ids.length, 'Duplicate matrix cell');
  for (const test of queries) {
    assert.ok(test.query && test.family && test.matches && test.types.length, test.id);
    for (const matches of [test.matches, ...Object.values(test.matchesByActor ?? {})]) {
      assert.equal(new Set(matches).size, matches.length, `Duplicate oracle member in ${test.id}`);
      for (const alias of matches) {
        assert.ok(byAlias.has(alias), `Missing expected fixture ${alias}`);
        assert.ok(test.types.includes(byAlias.get(alias).kind), `Wrong expected kind in ${test.id}: ${alias}`);
      }
    }
  }
  return true;
}
export function plan({ isolated = false, maintenance = false, tier = 'rest', workers = 4, valueConstraints = false } = {}) {
  validateInventory();
  assert.ok(!valueConstraints || tier !== 'journey', 'Value-constraint search coverage runs in the REST tier; use --tier=rest or --tier=all');
  const inputHashes = Object.fromEntries(readdirSync(new URL('./', import.meta.url)).filter(name => /\.(mjs|json)$/.test(name)).sort()
    .map(name => [name, createHash('sha256').update(readFileSync(new URL(name, import.meta.url))).digest('hex')]));
  for (const name of ['minimal-template.json', 'minimal-element.json', 'minimal-field.json', 'minimal-instance.json'])
    inputHashes[`../../fixtures/${name}`] = createHash('sha256').update(readFileSync(new URL(`../../fixtures/${name}`, import.meta.url))).digest('hex');
  const harnessDigest = createHash('sha256').update(JSON.stringify(inputHashes)).digest('hex');
  const lifecycle = [...lifecycleChecks, ...transitionChecks, ...(maintenance ? maintenanceChecks : [])];
  const limitations = exclusions.filter(item => !(maintenance && item.startsWith('Index rebuilds')) && !(isolated && item.startsWith('Run-scoped mode')));
  const result = { status: 'OFFLINE_PLAN_NOT_EXECUTED', corpusDigest, harnessDigest, inputHashes, scope: isolated ? 'isolated-unwrapped' : 'unique-run-token', tier, workers, maintenance,
    artifacts: Object.fromEntries(['field', 'element', 'template', 'instance'].map(kind => [kind, definitions.filter(item => item.kind === kind).length])),
    queries: queries.length, matrixCells: { content: contentMatrix.length, access: accessMatrix.length,
      paging: pagingMatrix.length, protocol: protocolMatrix.length, lifecycle: lifecycle.length, journey: journeyScenarios.length },
    plannedWrites: { coreArtifacts: definitions.length, transitionInstances: tier === 'journey' ? 0 : accessConfigurations.length + 10 + (maintenance ? 1 : 0),
      browserPermissionInstances: tier === 'rest' ? 0 : 2,
      transitionTemplates: tier === 'journey' ? 0 : 2, categories: tier === 'journey' ? 0 : 2,
      folders: tier === 'journey' ? 3 : accessConfigurations.length * 2 + 7, groups: 1, newUsers: 'One reusable local observer is provisioned on first use; its protected credentials and empty home persist.',
      cleanup: 'Delete only identities recorded by this run; preserve a ledger of unresolved creates and failed cleanup.' },
    dimensions: { actors, accessActors, endpoints, accessConfigurations, accessStates, accessQueries, sharingViews },
    families: Object.fromEntries([...new Set(queries.map(test => test.family))].map(family =>
      [family, queries.filter(test => test.family === family).length])),
    openContracts, resolvedContracts, exclusions: limitations,
    cells: { content: contentMatrix.map(({ test, ...row }) => ({ ...row, query: test.query, family: test.family, types: test.types, parameters: test.parameters ?? {} })),
      access: accessMatrix, paging: pagingMatrix.map(({ test, ...row }) => ({ ...row, query: test.query })),
      protocol: protocolMatrix, lifecycle, journey: journeyScenarios } };
  // The opt-in phase only adds to the plan. Without it the plan keeps its exact default shape.
  if (valueConstraints) {
    result.valueConstraints = true;
    result.matrixCells.valueConstraint = valueConstraintChecks.length;
    result.plannedWrites.valueConstraintArtifacts = { definitions: 1, boundFields: 1 };
    result.cells.valueConstraint = valueConstraintChecks;
  }
  return result;
}
