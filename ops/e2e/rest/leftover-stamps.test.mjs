import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { ageMinutes, stampOf } from './leftover-stamps.mjs';

const NOW = Date.parse('2026-08-29T14:33:00Z');

test('each form of a run stamp is found and dated', () => {
  for (const [name, stamp] of [
    ['Category 2026-08-29T13-33-00', '2026-08-29T13-33-00'],
    ['Paging20260829133300 cat 01', '20260829133300'],
    ['VersionChainelement20260829133300', '20260829133300'],
    [`Focused journey ${Date.parse('2026-08-29T13:33:00Z')} chromium`, String(Date.parse('2026-08-29T13:33:00Z'))],
  ]) {
    assert.equal(stampOf(name), stamp, name);
    assert.equal(ageMinutes(stamp, NOW), 60, name);
  }
});

test('a name a person chose carries no stamp', () => {
  for (const name of ['Root Category', 'NCI caDSR', 'Paging guidelines', 'Assay 20260829133300', 'Paging202608291333001',
    'My Paging20260829133300']) {
    assert.equal(stampOf(name), null, name);
  }
  assert.equal(ageMinutes(null), null);
  assert.equal(ageMinutes('20261399999999', NOW), null);
});

test('every name the harness builds from the digits of its stamp is one the cleaner finds', () => {
  const files = [...readdirSync(new URL('./suites/', import.meta.url)).map(name => `./suites/${name}`),
    '../permission-outbox-smoke.mjs'].filter(name => name.endsWith('.mjs'));
  const built = files.flatMap(file => {
    const source = readFileSync(new URL(file, import.meta.url), 'utf8');
    return [...source.matchAll(/`(\w+)(?:\$\{kind\})?\$\{(?:RUN\.replace\(\/\[\^0-9\]\/g, ''\)|STAMP|stamp)\}/g)]
      .map(([, prefix]) => ({ file, prefix }));
  });
  assert.ok(built.length >= 8, `only ${built.length} names were found in the harness`);
  for (const { file, prefix } of built) {
    assert.equal(stampOf(`${prefix}20260829133300`), '20260829133300', `${file} builds ${prefix}<digits>`);
  }
});
