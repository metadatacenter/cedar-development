import test from 'node:test';
import assert from 'node:assert/strict';
import {artifactBody} from './lib.mjs';
import {emptyRecord, insert} from '../pull-version-fixtures.mjs';

test('version comparisons use complete templates and records at every placement', () => {
  const template = artifactBody('template', 'Study');
  const element = artifactBody('element', 'Group');
  const fields = [...template.required];
  const terms = [...template.properties['@context'].required];
  insert(element, 'Value', artifactBody('field', 'Value'));
  insert(template, 'Group', element);
  insert(template, 'Reused', artifactBody('field', 'Reused'), true);
  insert(template, 'Sibling', artifactBody('field', 'Sibling'));
  const children = ['Group', 'Reused', 'Sibling'];
  assert.deepEqual(template.required, [...fields, ...children]);
  assert.deepEqual(template.properties['@context'].required, [...terms, ...children]);
  assert.deepEqual(template._ui.order, children);
  assert.deepEqual(element.required, ['@context', '@id', 'Value']);
  assert.deepEqual(element.properties['@context'].required, ['Value']);
  const record = emptyRecord(template, 'urn:test:study', 'Record');
  assert.equal(record['schema:isBasedOn'], 'urn:test:study');
  for (const key of children) assert.equal(record['@context'][key], `https://example.org/pull/${key}`);
  assert.deepEqual(record.Group, {
    '@context': {Value: 'https://example.org/pull/Value'}, '@id': null, Value: {'@value': null},
  });
  assert.deepEqual(record.Reused, []);
  assert.deepEqual(record.Sibling, {'@value': null});
});
