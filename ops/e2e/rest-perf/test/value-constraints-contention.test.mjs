import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { orderCleanupResources, performanceResourceDescriptor } from '../lib.mjs';
import {
  advancesExactlyOneRevision, evaluateContentionBatch, evaluateContentionReadback,
  evaluateDeniedIdentity, isDraftDefinition, parseRevisionNumber, refusalDiscloses,
  valueConstraintContentionMarker, valueConstraintRules,
} from '../value-constraint-model.js';

const HERE = dirname(fileURLToPath(import.meta.url));
const REST_PERF = resolve(HERE, '..');

const draft = {
  id: 'https://repo.metadatacenter.orgx/value-constraints/0000-draft-1',
  name: 'CEDAR REST PERF Value constraint draft 1-1 2026-01-01T00-00-00-000Z-abcdef',
};
const otherDraft = {
  id: 'https://repo.metadatacenter.orgx/value-constraints/0000-draft-2',
  name: 'CEDAR REST PERF Value constraint draft 1-2 2026-01-01T00-00-00-000Z-abcdef',
};
const draftBody = description => ({
  '@id': draft.id,
  'schema:name': draft.name,
  'schema:description': description,
  'bibo:status': 'bibo:draft',
  'pav:version': '0.0.1',
});

test('contention markers are deterministic and distinct across rounds and competing writers', () => {
  const m1 = valueConstraintContentionMarker('CEDAR REST PERF', 'seed-a', 1, 1);
  const m2 = valueConstraintContentionMarker('CEDAR REST PERF', 'seed-a', 1, 2);
  const m3 = valueConstraintContentionMarker('CEDAR REST PERF', 'seed-a', 2, 1);
  assert.equal(m1, valueConstraintContentionMarker('CEDAR REST PERF', 'seed-a', 1, 1));
  assert.notEqual(m1, m2);
  assert.notEqual(m1, m3);
  assert.notEqual(m2, m3);
});

test('draft predicate accepts only the synthetic draft fixture and optional exact description', () => {
  const marker = valueConstraintContentionMarker('CEDAR REST PERF', 'seed-a', 1, 1);
  assert.equal(isDraftDefinition(draftBody(marker), draft), true);
  assert.equal(isDraftDefinition(draftBody(marker), draft, marker), true);
  assert.equal(isDraftDefinition(draftBody(marker), draft, `${marker}-other`), false);
  assert.equal(isDraftDefinition({ ...draftBody(marker), 'bibo:status': 'bibo:published' }, draft, marker), false);
  assert.equal(isDraftDefinition({ ...draftBody(marker), '@id': otherDraft.id }, draft, marker), false);
  assert.equal(isDraftDefinition({ ...draftBody(marker), 'schema:name': otherDraft.name }, draft, marker), false);
  assert.equal(isDraftDefinition(null, draft, marker), false);
});

test('revision parser and single-step check accept strong or weak ETags and reject non-unit jumps', () => {
  assert.equal(parseRevisionNumber('"1"'), 1);
  assert.equal(parseRevisionNumber('W/"42"'), 42);
  assert.equal(parseRevisionNumber('"7-meta"'), 7);
  assert.equal(parseRevisionNumber('"2-resource-record--gzip"'), 2);
  for (const invalid of ['"2', '"2oops"', '"2"garbage', '"9007199254740992"', '"2-"']) {
    assert.equal(parseRevisionNumber(invalid), null);
  }
  assert.equal(parseRevisionNumber(''), null);
  assert.equal(parseRevisionNumber(null), null);

  assert.equal(advancesExactlyOneRevision('"1"', '"2"'), true);
  assert.equal(advancesExactlyOneRevision('W/"9"', '"10"'), true);
  assert.equal(advancesExactlyOneRevision('"1"', '"1"'), false);
  assert.equal(advancesExactlyOneRevision('"1"', '"3"'), false);
  assert.equal(advancesExactlyOneRevision('"1"', null), false);
});

test('contention batch passes only when exactly one writer wins and every other writer gets 412', () => {
  const m1 = valueConstraintContentionMarker('CEDAR REST PERF', 'seed-a', 1, 1);
  const m2 = valueConstraintContentionMarker('CEDAR REST PERF', 'seed-a', 1, 2);
  const m3 = valueConstraintContentionMarker('CEDAR REST PERF', 'seed-a', 1, 3);

  const passing = evaluateContentionBatch([
    { writerIndex: 0, marker: m1, status: 412, etag: null, body: null },
    { writerIndex: 1, marker: m2, status: 200, etag: '"2"', body: draftBody(m2) },
    { writerIndex: 2, marker: m3, status: 412, etag: null, body: null },
  ], '"1"', draft);
  assert.equal(passing.ok, true);
  assert.equal(passing.winnerCount, 1);
  assert.equal(passing.staleCount, 2);
  assert.equal(passing.winner?.marker, m2);
  assert.deepEqual(passing.losingMarkers, [m1, m3]);

  // Two winners (lost-update / broken CAS) must fail.
  const doubleWin = evaluateContentionBatch([
    { writerIndex: 0, marker: m1, status: 200, etag: '"2"', body: draftBody(m1) },
    { writerIndex: 1, marker: m2, status: 200, etag: '"3"', body: draftBody(m2) },
  ], '"1"', draft);
  assert.equal(doubleWin.ok, false);
  assert.equal(doubleWin.exactlyOneWinner, false);
  assert.equal(doubleWin.winner, null);

  // Zero winners must fail.
  const noWin = evaluateContentionBatch([
    { writerIndex: 0, marker: m1, status: 412, etag: null, body: null },
    { writerIndex: 1, marker: m2, status: 412, etag: null, body: null },
  ], '"1"', draft);
  assert.equal(noWin.ok, false);
  assert.equal(noWin.exactlyOneWinner, false);

  // Unexpected status among losers must fail.
  const serverError = evaluateContentionBatch([
    { writerIndex: 0, marker: m1, status: 200, etag: '"2"', body: draftBody(m1) },
    { writerIndex: 1, marker: m2, status: 500, etag: null, body: null },
  ], '"1"', draft);
  assert.equal(serverError.ok, false);
  assert.equal(serverError.allLosersStale, false);
  assert.equal(serverError.noUnexpectedStatuses, false);

  // Single-writer batch is not contention and must fail.
  const singleWriter = evaluateContentionBatch([
    { writerIndex: 0, marker: m1, status: 200, etag: '"2"', body: draftBody(m1) },
  ], '"1"', draft);
  assert.equal(singleWriter.ok, false);
  assert.equal(singleWriter.hasContention, false);

  // Winner with stale ETag or wrong submitted state must fail.
  const badRevision = evaluateContentionBatch([
    { writerIndex: 0, marker: m1, status: 200, etag: '"1"', body: draftBody(m1) },
    { writerIndex: 1, marker: m2, status: 412, etag: null, body: null },
  ], '"1"', draft);
  assert.equal(badRevision.ok, false);
  assert.equal(badRevision.winnerAdvancesOneRevision, false);

  const wrongBody = evaluateContentionBatch([
    { writerIndex: 0, marker: m1, status: 200, etag: '"2"', body: draftBody(m2) },
    { writerIndex: 1, marker: m2, status: 412, etag: null, body: null },
  ], '"1"', draft);
  assert.equal(wrongBody.ok, false);
  assert.equal(wrongBody.winnerMatchesSubmitted, false);
});

test('readback verification requires winner ETag, +1 revision, winning draft body and no loser bleed', () => {
  const m1 = valueConstraintContentionMarker('CEDAR REST PERF', 'seed-a', 1, 1);
  const m2 = valueConstraintContentionMarker('CEDAR REST PERF', 'seed-a', 1, 2);
  const winner = { writerIndex: 0, marker: m1, status: 200, etag: '"2"', body: draftBody(m1) };

  const ok = evaluateContentionReadback(
      { status: 200, etag: '"2"', body: draftBody(m1) }, '"1"', winner, draft, [m2]);
  assert.equal(ok.ok, true);

  // Loser state persisted instead of winner must fail.
  const loserBleed = evaluateContentionReadback(
      { status: 200, etag: '"2"', body: draftBody(m2) }, '"1"', winner, draft, [m2]);
  assert.equal(loserBleed.ok, false);
  assert.equal(loserBleed.matchesWinnerBody, false);
  assert.equal(loserBleed.noLoserState, false);

  const recordWinner = { ...winner, etag: '"2-resource-record"' };
  assert.equal(evaluateContentionReadback(
      { status: 200, etag: '"2"', body: draftBody(m1) }, '"1"', recordWinner, draft, [m2]).ok, true);
  assert.equal(evaluateContentionReadback(
      { status: 200, etag: '"3"', body: draftBody(m1) }, '"1"', recordWinner, draft, [m2]).ok, false);

  // Readback ETag drift from winner must fail.
  const wrongEtag = evaluateContentionReadback(
      { status: 200, etag: '"3"', body: draftBody(m1) }, '"1"', winner, draft, [m2]);
  assert.equal(wrongEtag.ok, false);
  assert.equal(wrongEtag.etagMatchesWinner, false);
  assert.equal(wrongEtag.advancesOneRevision, false);

  // Non-200 readback must fail.
  const failedRead = evaluateContentionReadback(
      { status: 404, etag: null, body: null }, '"1"', winner, draft, [m2]);
  assert.equal(failedRead.ok, false);
  assert.equal(failedRead.statusOk, false);
});

test('still-denied second identity requires 403 or 404 and zero disclosure of names, rules or markers', () => {
  const marker = valueConstraintContentionMarker('CEDAR REST PERF', 'seed-a', 1, 1);
  const fixtures = [draft, otherDraft];

  assert.equal(evaluateDeniedIdentity({ status: 403, text: '{"errorKey":"notAuthorized"}' },
      draft, fixtures, [marker]).ok, true);
  assert.equal(evaluateDeniedIdentity({ status: 404, text: `missing ${draft.id}` },
      draft, fixtures, [marker]).ok, true);

  // 200 or 412 for an unrelated identity must fail.
  assert.equal(evaluateDeniedIdentity({ status: 200, text: '{}' }, draft, fixtures, [marker]).ok, false);
  assert.equal(evaluateDeniedIdentity({ status: 412, text: '{}' }, draft, fixtures, [marker]).ok, false);

  // Disclosing fixture name, regex rule, another draft id, or winning marker must fail.
  assert.equal(refusalDiscloses(`denied ${draft.name}`, draft, fixtures, [marker]), true);
  assert.equal(refusalDiscloses(`rule ${valueConstraintRules.regex}`, draft, fixtures, [marker]), true);
  assert.equal(refusalDiscloses(`other ${otherDraft.id}`, draft, fixtures, [marker]), true);
  assert.equal(refusalDiscloses(`marker ${marker}`, draft, fixtures, [marker]), true);
  assert.equal(evaluateDeniedIdentity({ status: 403, text: `leaked ${marker}` },
      draft, fixtures, [marker]).ok, false);
});

test('residual cleanup orders fields before value constraints and all artifacts before folders', () => {
  const make = (resourceType, id, name) => performanceResourceDescriptor({
    '@id': id, 'schema:name': name, resourceType,
  });
  const subA = make('folder', 'https://repo.example/folders/sub-a', 'Sub A');
  const subB = make('folder', 'https://repo.example/folders/sub-b', 'Sub B');
  const vc = make('value-constraint', draft.id, draft.name);
  const field = make('field', 'https://repo.example/template-fields/f1', 'Bound field');
  const instance = make('instance', 'https://repo.example/template-instances/i1', 'Instance');

  // Post-order traversal where a value constraint and its subfolder appear before a sibling field.
  const ordered = orderCleanupResources([vc, subA, field, instance, subB]);
  assert.deepEqual(ordered.map(resource => resource.kind), [
    'field', 'instance', 'value-constraint', 'folder', 'folder',
  ]);
  assert.deepEqual(ordered.filter(r => r.kind === 'folder').map(r => r.id), [subA.id, subB.id]);
});

test('harness preserves existing read profile and wires opt-in bounded strict contention profile', () => {
  const runRest = readFileSync(resolve(REST_PERF, 'run-rest.mjs'), 'utf8');
  const prepareRun = readFileSync(resolve(REST_PERF, 'prepare-run.mjs'), 'utf8');
  const k6Script = readFileSync(resolve(REST_PERF, 'cedar-rest.k6.js'), 'utf8');

  // Existing read profile preserved alongside separately opt-in contention profile.
  assert.match(runRest, /'value-constraints': 2/);
  assert.match(runRest, /'value-constraints-contention': 2/);
  assert.match(runRest, /intArg\('contention-writers', 4, \{ min: 2, max: 16 \}\)/);

  assert.match(prepareRun, /if \(profile === 'value-constraints'\)/);
  assert.match(prepareRun, /if \(profile === 'value-constraints-contention'\)/);

  // Strict zero-tolerance thresholds and bounded finite execution in k6.
  assert.match(k6Script, /'value-constraints': \{/);
  assert.match(k6Script, /'value-constraints-contention': \{/);
  assert.match(k6Script, /exec: 'valueConstraintsContention'/);
  assert.match(k6Script, /checks: \['rate==1'\]/);
  assert.match(k6Script, /cedar_unexpected_responses: \['rate==0'\]/);
  assert.match(k6Script, /http_req_failed: \['rate==0'\]/);
  assert.match(k6Script, /cedar_value_constraint_contention_rounds_completed: \[`count==\$\{matrixRounds\}`\]/);
  assert.match(k6Script, /cedar_value_constraint_contention_stale_refusals: \[`count==\$\{matrixRounds \* \(valueConstraintWriters - 1\)\}`\]/);

  // No wildcard If-Match writes inside valueConstraintsContention.
  const contentionFnStart = k6Script.indexOf('export function valueConstraintsContention(data)');
  const summaryFnStart = k6Script.indexOf('export function handleSummary(data)');
  assert.ok(contentionFnStart > 0 && summaryFnStart > contentionFnStart);
  const contentionFnBody = k6Script.slice(contentionFnStart, summaryFnStart);
  assert.equal(contentionFnBody.includes("'If-Match': '*'"), false);
  assert.equal(contentionFnBody.includes('"If-Match": "*"'), false);
});
