import assert from 'node:assert/strict';
import test from 'node:test';
import { expectedGraph, graphDifference } from './rdf.mjs';

const source = {
  '@id': 'https://example.org/instance',
  '@context': { Batch: 'https://example.org/batch' },
  'pav:createdBy': 'https://example.org/creator',
  'oslc:modifiedBy': 'https://example.org/editor',
  'pav:createdOn': '2026-01-01T00:00:00Z',
  'pav:lastUpdatedOn': '2026-01-02T00:00:00Z',
  Visit: [{ '@id': 'https://example.org/first' }, { '@id': 'https://example.org/second' }],
};
const expected = expectedGraph(source, 'https://example.org/template', 'Answer');

test('RDF compares statements independently of order and blank node spelling', async () => {
  const lines = expected.trim().split('\n');
  assert.equal(lines.length, 17);
  assert.equal(await graphDifference(lines.reverse().join('\n'), expected), '');
  const blank = '_:a <https://example.org/visit> _:b .\n_:b <https://example.org/count> "7" .';
  assert.equal(await graphDifference(blank.replaceAll('_:b', '_:other'), blank), '');
});

test('the complete graph detects lost annotations, wrong links, types, graph names and extra data', async () => {
  const lines = expected.trim().split('\n');
  for (const line of lines) {
    assert.match(await graphDifference(expected.replace(line, ''), expected), /missing 1:/);
  }
  for (const damage of [
    expected.replace('#int>', '#string>'),
    expected.replace('"Béta"', '"Béta"@fr'),
    expected.replace('"Reviewed"', '"Reviewed" <https://example.org/graph>'),
    expected.replace('first> <https://example.org/rdf/count', 'second> <https://example.org/rdf/count'),
    expected + '<https://example.org/instance> <https://example.org/Extras> "Batch" .\n',
  ]) {
    assert.match(await graphDifference(damage, expected), /extra 1:/);
  }
  await assert.rejects(graphDifference('<truncated', expected));
  await assert.rejects(graphDifference('', ''), /empty RDF expectation/);
});
