import test from 'node:test';
import assert from 'node:assert/strict';
import { performanceResourceDescriptor } from '../lib.mjs';
import {
  boundFieldYaml, isBoundField, isPublishedDefinition, isPublishedDefinitionYaml,
  isReferencesListing, refusalDiscloses, valueConstraintRules, valueConstraintVersion,
  valueConstraintYaml,
} from '../value-constraint-model.js';

const constraint = {
  id: 'https://repo.metadatacenter.orgx/value-constraints/0000-synthetic',
  name: 'CEDAR REST PERF Value constraint 1 2026-01-01T00-00-00-000Z-abcdef',
  version: valueConstraintVersion,
};
const field = {
  id: 'https://repo.metadatacenter.orgx/template-fields/0000-synthetic',
  name: 'CEDAR REST PERF Value constraint field 1 2026-01-01T00-00-00-000Z-abcdef',
};
const publishedBody = {
  '@id': constraint.id, 'schema:name': constraint.name,
  'bibo:status': 'bibo:published', 'pav:version': valueConstraintVersion,
};
const boundBody = {
  '@id': field.id,
  _valueConstraintRef: { id: constraint.id, version: valueConstraintVersion },
  _valueConstraints: { minLength: 6, maxLength: 16, regex: '^SP-[A-Z0-9]+$', requiredValue: false },
};

test('the definition and binding documents carry the synthetic rules and quote every value', () => {
  const definition = valueConstraintYaml('Name: with "quotes"', 'A description');
  assert.match(definition, /^type: value-constraint\n/);
  assert.ok(definition.includes('name: "Name: with \\"quotes\\""\n'));
  assert.ok(definition.includes(`maxLength: ${valueConstraintRules.maxLength}\n`));
  assert.ok(definition.includes('regex: "^SP-[A-Z0-9]+$"\n'));

  const binding = boundFieldYaml('Field', 'A description', constraint.id);
  assert.match(binding, /^type: text-field\n/);
  assert.ok(binding.includes(`constraint:\n  id: "${constraint.id}"\n  version: "1.0.0"\n`));
});

test('a definition read passes only as the published fixture at its exact version', () => {
  assert.equal(isPublishedDefinition(publishedBody, constraint), true);
  assert.equal(isPublishedDefinition({ ...publishedBody, 'bibo:status': 'bibo:draft' }, constraint), false);
  assert.equal(isPublishedDefinition({ ...publishedBody, 'pav:version': '1.0.1' }, constraint), false);
  assert.equal(isPublishedDefinition({ ...publishedBody, '@id': `${constraint.id}x` }, constraint), false);
  assert.equal(isPublishedDefinition(undefined, constraint), false);
});

test('a field read passes only when it pins the exact version and carries the rules materialized', () => {
  assert.equal(isBoundField(boundBody, field, constraint), true);
  assert.equal(isBoundField({ ...boundBody, _valueConstraintRef: { id: constraint.id, version: '2.0.0' } },
      field, constraint), false);
  assert.equal(isBoundField({ ...boundBody, _valueConstraints: { ...boundBody._valueConstraints, maxLength: 17 } },
      field, constraint), false);
  assert.equal(isBoundField({ ...boundBody, _valueConstraints: undefined }, field, constraint), false);
  assert.equal(isBoundField({ ...boundBody, '@id': constraint.id }, field, constraint), false);
});

test('a refusal fails when it names a fixture, repeats its rule or identifies another fixture', () => {
  const fixtures = [constraint, field];
  assert.equal(refusalDiscloses('{"errorKey":"notAuthorized"}', constraint, fixtures), false);
  assert.equal(refusalDiscloses(undefined, field, fixtures), false);
  // The caller sent the requested identifier, so echoing it discloses nothing.
  assert.equal(refusalDiscloses(`not found: ${constraint.id}`, constraint, fixtures), false);
  assert.equal(refusalDiscloses(`field refers to ${constraint.id}`, field, fixtures), true);
  assert.equal(refusalDiscloses(`{"name":"${field.name}"}`, constraint, fixtures), true);
  assert.equal(refusalDiscloses('pattern ^SP-[A-Z0-9]+$', field, fixtures), true);
});

test('a YAML definition read and reverse-references listing pass only on exact fixture matches', () => {
  const yaml = [
    'type: value-constraint',
    `name: "${constraint.name}"`,
    'status: published',
    `version: "${valueConstraintVersion}"`,
    '',
  ].join('\n');
  assert.equal(isPublishedDefinitionYaml(yaml, constraint), true);
  assert.equal(isPublishedDefinitionYaml(yaml.replace('published', 'draft'), constraint), false);
  assert.equal(isPublishedDefinitionYaml(yaml.replace('1.0.0', '1.0.1'), constraint), false);

  const refs = { totalCount: 1, restrictedCount: 0, references: [{ '@id': field.id }] };
  assert.equal(isReferencesListing(refs, field), true);
  assert.equal(isReferencesListing({ ...refs, totalCount: 0 }, field), false);
  assert.equal(isReferencesListing({ ...refs, restrictedCount: 1 }, field), false);
  assert.equal(isReferencesListing({ ...refs, references: [] }, field), false);
});

test('cleanup recognizes a value constraint inside a performance root', () => {
  assert.deepEqual(performanceResourceDescriptor({
    '@id': constraint.id, 'schema:name': constraint.name, resourceType: 'value-constraint',
  }), {
    kind: 'value-constraint',
    id: constraint.id,
    name: constraint.name,
    path: `/value-constraints/${encodeURIComponent(constraint.id)}`,
  });
});
