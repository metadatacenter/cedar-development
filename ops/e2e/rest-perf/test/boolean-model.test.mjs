import test from 'node:test';
import assert from 'node:assert/strict';
import { exactNoMatch, matchesSpecimen, resolvedBoolean } from '../boolean-model.js';

test('a repeated No answer must return one distinct, visible specimen', () => {
  const row = { '@id': 'one' };
  assert.ok(exactNoMatch({ totalCount: 1, resources: [row] }, 'one'));
  for (const page of [
    { totalCount: 2, resources: [row] },
    { totalCount: 1, resources: [row, row] },
    { totalCount: 1, resources: [{ '@id': 'other' }] },
    { totalCount: 0, resources: [] },
  ]) assert.ok(!exactNoMatch(page, 'one'));
});

test('the load check rejects false-like defaults or a different binding', () => {
  const pin = { id: 'definition', version: '1.0.0' };
  const field = { '@id': 'https://example.org/template-fields/1', _ui: { inputType: 'boolean' },
    _valueConstraintRef: pin, _valueConstraints: { booleanType: 'xsd:boolean', defaultValue: false } };
  assert.ok(resolvedBoolean(field, pin));
  assert.ok(!resolvedBoolean(field, { ...pin, version: '2.0.0' }));
  for (const value of ['false', null, 0, true, undefined]) {
    field._valueConstraints.defaultValue = value;
    assert.ok(!resolvedBoolean(field, pin));
  }
});

test('the load check detects stale answers, lost siblings, wrong identity and scalar coercion', () => {
  const fixture = { id: 'one', template: 'study' };
  for (const middle of [true, false, null]) {
    const body = { '@id': 'one', 'schema:isBasedOn': 'study',
      Frozen: [false, middle, false].map(value => ({ '@type': 'xsd:boolean', '@value': value })) };
    assert.ok(matchesSpecimen(body, fixture, middle));
    assert.ok(!matchesSpecimen(body, fixture, !middle));
    assert.ok(!matchesSpecimen(body, { ...fixture, id: 'two' }, middle));
    body.Frozen[0]['@value'] = 'false';
    assert.ok(!matchesSpecimen(body, fixture, middle));
    body.Frozen.shift();
    assert.ok(!matchesSpecimen(body, fixture, middle));
  }
});
