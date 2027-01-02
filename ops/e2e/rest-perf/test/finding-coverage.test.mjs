import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import test from 'node:test';

const k6Source = readFileSync(fileURLToPath(new URL('../cedar-rest.k6.js', import.meta.url)), 'utf8');

function extractArray(name) {
  const match = k6Source.match(new RegExp(`const ${name} = \\[([\\s\\S]*?)\\];`));
  assert.ok(match, `${name} array must exist in cedar-rest.k6.js`);
  return [...match[1].matchAll(/'([^']+)'/g)].map(m => m[1]);
}

test('finding profile covers V1 search filters, deep past-end exit, and term-sources', () => {
  const findingOps = new Set(extractArray('findingOperations'));
  for (const required of [
    'search-q-fields',
    'search-version-sort',
    'search-folders-first',
    'search-owned-by-me',
    'search-shared',
    'search-shared-descendants',
    'search-open-folder',
    'search-datatype',
    'deep-walk',
    'deep-past-end',
    'term-sources',
  ]) {
    assert.ok(findingOps.has(required), `findingOperations must include ${required}`);
  }
  const findingBody = k6Source.slice(k6Source.indexOf('export function finding(data)'));
  for (const op of findingOps) {
    assert.ok(findingBody.includes(`case '${op}':`), `finding(data) must handle case '${op}'`);
  }
});

test('every finding route in measuredOperations carries explicit p(95) and p(99) thresholds', () => {
  const measured = extractArray('measuredOperations').filter(op => op.startsWith('finding '));
  for (const required of [
    'finding search by name and description',
    'finding version-ranged search',
    'finding folders-first sorted search',
    'finding owned-by-me filtered search',
    'finding shared-with-me descendant search',
    'finding open-in-folder search',
    'finding datatype filtered search',
    'finding deep search past end',
    'finding term-sources GET',
  ]) {
    assert.ok(measured.includes(required), `measuredOperations must include "${required}"`);
  }
  assert.match(k6Source, /'finding deep search past end'\)\]: \['p\(95\)<250', 'p\(99\)<500'\]/);
  assert.match(k6Source, /'finding term-sources GET'\)\]: \['p\(95\)<250', 'p\(99\)<500'\]/);
  assert.match(k6Source, /'finding shared-with-me descendant search'\)\]: \['p\(95\)<500', 'p\(99\)<1000'\]/);
  assert.match(k6Source, /'finding folders-first sorted search'\)\]: \['p\(95\)<500', 'p\(99\)<1000'\]/);
});
