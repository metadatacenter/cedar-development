// Documents and predicates for the value-constraints profile. They are pure, and import nothing
// from Node or k6, so setup and the load script agree on exactly what was written and what a read
// must return.
//
// The profile seeds one synthetic value constraint, publishes it, and binds one text field to the
// published version. Every value here is synthetic. Names carry the run's stamp so the cleanup
// residue audit can find anything a failed teardown leaves.

export const valueConstraintVersion = '1.0.0';

// The rules the definition declares and the bound field must carry as its materialized projection.
export const valueConstraintRules = Object.freeze({
  datatype: 'xsd:string',
  minLength: 6,
  maxLength: 16,
  regex: '^SP-[A-Z0-9]+$',
});

// A JSON string is a valid YAML double-quoted scalar, so names, identifiers and patterns need no
// further escaping.
const scalar = value => JSON.stringify(String(value));

export function valueConstraintYaml(name, description) {
  return [
    'type: value-constraint',
    `name: ${scalar(name)}`,
    `description: ${scalar(description)}`,
    `datatype: ${valueConstraintRules.datatype}`,
    `minLength: ${valueConstraintRules.minLength}`,
    `maxLength: ${valueConstraintRules.maxLength}`,
    `regex: ${scalar(valueConstraintRules.regex)}`,
    '',
  ].join('\n');
}

export function boundFieldYaml(name, description, constraintId, version = valueConstraintVersion) {
  return [
    'type: text-field',
    `name: ${scalar(name)}`,
    `description: ${scalar(description)}`,
    'constraint:',
    `  id: ${scalar(constraintId)}`,
    `  version: ${scalar(version)}`,
    '',
  ].join('\n');
}

/** Whether a definition body is the published fixture: same identifier, name, status and version. */
export function isPublishedDefinition(body, fixture) {
  return body?.['@id'] === fixture.id
    && body['schema:name'] === fixture.name
    && body['bibo:status'] === 'bibo:published'
    && body['pav:version'] === fixture.version;
}

/** Whether a YAML definition text names the published fixture and its version. */
export function isPublishedDefinitionYaml(text, fixture) {
  const lines = String(text ?? '').split(/\r?\n/);
  const scalarOf = key => lines.find(line => line.startsWith(`${key}:`))
      ?.slice(key.length + 1).trim().replace(/^(["'])(.*)\1$/, '$2');
  return scalarOf('type') === 'value-constraint'
    && scalarOf('status') === 'published'
    && scalarOf('version') === fixture.version
    && scalarOf('name') === fixture.name;
}

/** Whether a reverse-references payload lists the bound field with zero restricted entries. */
export function isReferencesListing(body, field) {
  return body?.totalCount === 1
    && body?.restrictedCount === 0
    && Array.isArray(body?.references)
    && body.references.some(entry => entry?.['@id'] === field.id);
}

/** Whether a definition body is the synthetic draft fixture, optionally with an exact description. */
export function isDraftDefinition(body, fixture, expectedDescription) {
  return body?.['@id'] === fixture.id
    && body['schema:name'] === fixture.name
    && body['bibo:status'] === 'bibo:draft'
    && (expectedDescription === undefined || body['schema:description'] === expectedDescription);
}

/** Deterministic synthetic description marker unique to one seed, round and competing writer. */
export function valueConstraintContentionMarker(prefix, seed, round, writer) {
  return `${prefix} value-constraints contention ${seed} round ${round} writer ${writer}`;
}

/** Parse the numeric CEDAR revision from a strong or weak ETag header, or null if absent. */
export function parseRevisionNumber(etagValue) {
  if (typeof etagValue !== 'string') return null;
  const match = etagValue.match(/^(?:W\/)?"(\d+)(?:-[A-Za-z0-9._-]+)?"$/);
  return match && Number.isSafeInteger(Number(match[1])) ? Number(match[1]) : null;
}

/** Whether `afterEtag` advances `beforeEtag` by exactly one numeric revision. */
export function advancesExactlyOneRevision(beforeEtag, afterEtag) {
  const before = parseRevisionNumber(beforeEtag);
  const after = parseRevisionNumber(afterEtag);
  return before !== null && after !== null && after === before + 1;
}

/**
 * Deterministic check of one concurrent conditional-write batch against a disposable draft.
 * Exactly one writer must win with 200 (advancing one revision and returning its own draft state),
 * and every competing writer must be refused as stale with 412.
 */
export function evaluateContentionBatch(attempts, beforeEtag, fixture) {
  const list = Array.isArray(attempts) ? attempts : [];
  const winners = list.filter(attempt => attempt?.status === 200);
  const stale = list.filter(attempt => attempt?.status === 412);
  const unexpected = list.filter(attempt => attempt?.status !== 200 && attempt?.status !== 412);
  const winner = winners.length === 1 ? winners[0] : null;
  const hasContention = list.length >= 2;
  const exactlyOneWinner = hasContention && winners.length === 1;
  const allLosersStale = hasContention && stale.length === list.length - 1;
  const noUnexpectedStatuses = unexpected.length === 0;
  const winnerAdvancesOneRevision = Boolean(winner) && advancesExactlyOneRevision(beforeEtag, winner.etag);
  const winnerMatchesSubmitted = Boolean(winner) && isDraftDefinition(winner.body, fixture, winner.marker);
  const losingMarkers = list
      .filter(attempt => attempt !== winner && typeof attempt?.marker === 'string')
      .map(attempt => attempt.marker);
  return {
    ok: hasContention && exactlyOneWinner && allLosersStale && noUnexpectedStatuses
        && winnerAdvancesOneRevision && winnerMatchesSubmitted,
    hasContention,
    exactlyOneWinner,
    allLosersStale,
    noUnexpectedStatuses,
    winnerAdvancesOneRevision,
    winnerMatchesSubmitted,
    winnerCount: winners.length,
    staleCount: stale.length,
    unexpectedCount: unexpected.length,
    winner,
    losingMarkers,
  };
}

/**
 * Deterministic check of the owner's readback after a contention batch: status 200, revision matching
 * the winning write and advancing by exactly one revision, body matching the winning draft state,
 * and never carrying any losing writer's marker.
 */
export function evaluateContentionReadback(readback, beforeEtag, winner, fixture, losingMarkers = []) {
  const statusOk = readback?.status === 200;
  // The PUT response can be "2-resource-record" while the document GET is "2".
  // Compare the CEDAR revision here. Requests still submit the original If-Match verbatim.
  const winningRevision = parseRevisionNumber(winner?.etag);
  const etagMatchesWinner = winningRevision !== null && parseRevisionNumber(readback?.etag) === winningRevision;
  const advancesOneRevision = advancesExactlyOneRevision(beforeEtag, readback?.etag);
  const matchesWinnerBody = Boolean(winner) && isDraftDefinition(readback?.body, fixture, winner.marker);
  const storedDescription = readback?.body?.['schema:description'];
  const noLoserState = !losingMarkers.includes(storedDescription);
  return {
    ok: statusOk && etagMatchesWinner && advancesOneRevision && matchesWinnerBody && noLoserState,
    statusOk,
    etagMatchesWinner,
    advancesOneRevision,
    matchesWinnerBody,
    noLoserState,
  };
}

/** Whether a field body pins the fixture's exact version and carries its rules materialized. */
export function isBoundField(body, field, constraint) {
  const reference = body?._valueConstraintRef;
  const rules = body?._valueConstraints;
  return body?.['@id'] === field.id
    && reference?.id === constraint.id
    && reference?.version === constraint.version
    && rules?.minLength === valueConstraintRules.minLength
    && rules?.maxLength === valueConstraintRules.maxLength
    && rules?.regex === valueConstraintRules.regex;
}

/**
 * Whether a refusal of `target` discloses anything the caller did not already supply: any fixture's
 * name, the definition's rule, any extra synthetic secret (such as a winning write marker), or the
 * identifier of a fixture other than the one requested. A refusal may echo the requested
 * identifier, since the caller sent it.
 */
export function refusalDiscloses(text, target, fixtures, extraSecrets = []) {
  const body = String(text ?? '');
  return fixtures.some(fixture => (fixture.name && body.includes(fixture.name))
      || (fixture.id && fixture.id !== target.id && body.includes(fixture.id)))
    || body.includes(valueConstraintRules.regex)
    || extraSecrets.some(secret => Boolean(secret) && body.includes(secret));
}

/** Deterministic check that an unrelated identity is refused (403/404) without disclosing state. */
export function evaluateDeniedIdentity(response, target, fixtures, extraSecrets = []) {
  const refused = response?.status === 403 || response?.status === 404;
  const noDisclosure = !refusalDiscloses(response?.text, target, fixtures, extraSecrets);
  return {
    ok: refused && noDisclosure,
    refused,
    noDisclosure,
  };
}
