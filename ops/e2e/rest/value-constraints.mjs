// Value-constraint cases for the standard REST suites, and for the dedicated value-constraint
// journey runner.
//
// Definition writes, binding writes and composition are enabled by default. The artifacts,
// versioning, sharing and deletion suites each end by calling valueConstraintCases(), exercising
// standalone CRUD, validation that resolves references as a create does, publication, exact-version
// reads, successor drafts with and without a caller-chosen identity, binding, rebinding, detaching,
// reverse references (with privacy filtering), sharing/OpenView, the refusal of a closed expansion
// before its parameters are read, and 409 deletion protection as part of rest/expected-checks.json.
//
// Check names are fixed strings, so an inventory entry identifies exactly one assertion. Failure
// details carry statuses and counts, never response bodies, since a body can name people.
import { RULES, SUCCESSOR_RULES, carriesRules } from '../value-constraint-fixtures.mjs';
import { responseContractProblem } from './response-contract.mjs';
import { env } from 'node:process';
import { isDeepStrictEqual } from 'node:util';
import { JOURNEY_SWITCH, journeyEnabled } from './value-constraint-guard.mjs';
import {
  suite, check, checkStatus, call, mutate, updateArtifact, cleanup, permissions, enc, mintId, RUN, OPENVIEW,
} from './lib.mjs';

export const YAML = 'application/yaml';
const JSON_TYPE = 'application/json';
export const VERSION = '1.0.0';
const SUCCESSOR_VERSION = '1.0.1';
const DRAFT_VERSION = '0.0.1';
const DRAFT_COMMAND = '/command/create-draft-artifact';
const VALIDATE = '/artifact-validations/value-constraint';

/** The section names, by suite. The tests use them to find each suite's identities in an inventory. */
const ENABLED_SECTIONS = {
  artifacts: ['artifacts: value constraint standalone HTTP API'],
  versioning: ['versioning: value constraint publication', 'versioning: value constraint binding',
    'versioning: value constraint successor identity'],
  sharing: ['sharing: value constraint access and revocation'],
  deletion: ['deletion: value constraint deletion'],
};

export const SECTIONS = {
  standard: ENABLED_SECTIONS,
  enabled: ENABLED_SECTIONS,
};

/** The order in which the journey runs the enabled cases: the order of the standard suites. */
export const ENABLED_ORDER = ['artifacts', 'versioning', 'sharing', 'deletion'];

// ── fixtures and helpers ────────────────────────────────────────────────────

export const definitionPath = id => `/value-constraints/${enc(id)}`;
const createPath = folderId => `/value-constraints?folder_id=${enc(folderId)}`;
const fieldPath = id => `/template-fields/${enc(id)}`;

export function definitionYaml(name) {
  return [
    'type: value-constraint',
    `name: ${name}`,
    'description: Synthetic codes begin with SP- and contain uppercase letters or digits.',
    'datatype: xsd:string',
    'minLength: 6',
    'maxLength: 16',
    'regex: ^SP-[A-Z0-9]+$',
    '',
  ].join('\n');
}

export function boundFieldYaml(name, constraintId, version) {
  return [
    'type: text-field',
    `name: ${name}`,
    'description: Synthetic consumer of a REST suite value constraint.',
    'constraint:',
    `  id: ${constraintId}`,
    `  version: ${version}`,
    '',
  ].join('\n');
}

/** A coded definition whose only operand references `referencedId` at VERSION. */
export function referenceYaml(name, referencedId) {
  return [
    'type: value-constraint',
    `name: ${name}`,
    'description: Synthetic definition that references another revision.',
    'datatype: iri',
    'values:',
    '  - type: reference',
    `    id: ${referencedId}`,
    `    version: ${VERSION}`,
    '',
  ].join('\n');
}

/** A top-level scalar of a YAML document, unquoted, or undefined when the document states none. */
export function yamlScalar(text, key) {
  return String(text ?? '').split(/\r?\n/).find(line => line.startsWith(`${key}:`))
    ?.slice(key.length + 1).trim().replace(/^(["'])(.*)\1$/, '$2');
}

const isDefinitionRow = row => row?.resourceType === 'value-constraint'
  || String(row?.['@id'] ?? '').includes('/value-constraints/');
const discloses = (res, ...secrets) => secrets.some(secret => secret && (res.text ?? '').includes(secret));
const isClientError = status => status >= 400 && status < 500;
const etagOf = res => res?.headers?.get?.('etag') ?? undefined;
const yamlType = res => res?.headers?.get?.('content-type') ?? '';
const readJson = (auth, at, opts = {}) => call(auth, 'GET', at, undefined, { accept: JSON_TYPE, ...opts });

/** Creates a definition from YAML and registers it for teardown as soon as it has an identity. */
async function createDefinition(auth, folderId, label) {
  const name = `${label} ${RUN}`;
  const res = await call(auth, 'POST', createPath(folderId), definitionYaml(name), { contentType: YAML });
  const id = res.status === 201 && typeof res.body?.['@id'] === 'string' ? res.body['@id'] : undefined;
  // Deleted as its creator, who may be the second user when a refusal fails to happen.
  if (id) cleanup('value-constraint', definitionPath(id), name, auth);
  return { res, id, name, at: id && definitionPath(id) };
}

/** Creates a field bound to a definition version, registered for teardown before its consumers. */
async function createBoundField(auth, folderId, label, constraintId, version) {
  const name = `${label} ${RUN}`;
  const res = await call(auth, 'POST', `/template-fields?folder_id=${enc(folderId)}`,
      boundFieldYaml(name, constraintId, version), { contentType: YAML });
  const id = res.status === 201 && typeof res.body?.['@id'] === 'string' ? res.body['@id'] : undefined;
  if (id) cleanup('field', fieldPath(id), name, auth);
  return { res, id, name };
}

function publish(auth, at, etag, version = VERSION) {
  return call(auth, 'PATCH', `${at}/publication`, { newVersion: version },
      etag ? { headers: { 'If-Match': etag } } : {});
}

async function contents(auth, folderId) {
  const res = await call(auth, 'GET', `/folders/${enc(folderId)}/contents?limit=500`);
  const resources = res.body?.resources ?? [];
  return { status: res.status, resources, definitions: resources.filter(isDefinitionRow) };
}

function referencesExactly(response, ids) {
  return !responseContractProblem('definitionReferences', response)
    && response.body.totalCount === ids.length && response.body.restrictedCount === 0
    && isDeepStrictEqual(response.body.references.map(row => row['@id']).sort(), [...ids].sort());
}

// A failed create has no identity to look up. Compare the folder and the source before and after.
async function refusedBinding(auth, folderId, label, definition, version, reason, path, title) {
  const before = await contents(auth, folderId);
  const source = await readJson(auth, definition.at);
  const { res } = await createBoundField(auth, folderId, label, definition.id, version);
  const after = await contents(auth, folderId);
  const current = await readJson(auth, definition.at);
  const ids = listing => listing.resources.map(item => item['@id']).sort();
  check(res.status === 400 && res.body?.errorKey === 'invalidData' && res.body?.errorReasonKey === reason
      && res.body?.parameters?.path === path && before.status === 200 && after.status === 200
      && isDeepStrictEqual(ids(before), ids(after)) && source.status === 200 && current.status === 200
      && !!etagOf(source) && etagOf(current) === etagOf(source) && isDeepStrictEqual(current.body, source.body),
      title, `create ${res.status}, reason ${res.body?.errorReasonKey}, path ${res.body?.parameters?.path}, entries ${before.resources.length} -> ${after.resources.length}`);
}

/**
 * Runs the value-constraint cases of one standard suite. A standard run still refuses
 * CEDAR_VALUE_CONSTRAINT_JOURNEY=1 so the isolated journey runner remains distinct.
 */
export async function valueConstraintCases(suiteName, context, environment = env) {
  const cases = enabledCases[suiteName];
  if (!cases) throw new Error(`the ${suiteName} suite has no value-constraint cases`);
  if (journeyEnabled(environment)) {
    suite(`${suiteName}: value constraints`);
    check(false, 'value constraint: the standard run leaves the journey switch off',
        `${JOURNEY_SWITCH}=1 selects the write-enabled journey, which runs only in rest/value-constraint-journey.mjs`);
    return;
  }
  await cases(context);
}

// ── value-constraint REST lifecycle cases ──────────────────────────────────

export const enabledCases = {
  async artifacts({ user1, folderId }) {
    suite(SECTIONS.enabled.artifacts[0]);
    const auth = user1.auth;
    const created = await createDefinition(auth, folderId, 'Value constraint standalone');
    if (!checkStatus(created.res, 201, 'value constraint: a YAML definition is created')) return;
    const createProblem = responseContractProblem('createDefinition', created.res);
    check(!createProblem && String(created.id).includes('/value-constraints/') && !!etagOf(created.res),
        'value constraint: the create answers a value-constraint identity and its revision',
        createProblem ?? `typed identity ${String(created.id).includes('/value-constraints/')}, ETag ${!!etagOf(created.res)}`);
    check(created.res.body?.['bibo:status'] === 'bibo:draft' && created.res.body?.['pav:version'] === DRAFT_VERSION,
        'value constraint: a new definition is a draft at 0.0.1',
        `status ${created.res.body?.['bibo:status']}, version ${created.res.body?.['pav:version']}`);

    const read = await readJson(auth, created.at);
    const readProblem = responseContractProblem('definition', read);
    check(!readProblem && read.body?.['schema:name'] === created.name && !!etagOf(read),
        'value constraint: it reads back as JSON with its revision', readProblem ?? `read ${read.status}, ETag ${!!etagOf(read)}`);
    const yaml = await call(auth, 'GET', created.at, undefined, { accept: YAML });
    check(yaml.status === 200 && yamlType(yaml).startsWith(YAML) && yamlScalar(yaml.text, 'type') === 'value-constraint'
        && yamlScalar(yaml.text, 'status') === 'draft' && yamlScalar(yaml.text, 'name') === created.name,
        'value constraint: it reads back as YAML naming the draft', `read ${yaml.status} as ${yamlType(yaml)}`);
    checkStatus(await readJson(auth, created.at, { headers: { 'If-None-Match': etagOf(read) } }), 304,
        'value constraint: a conditional read of the current revision answers 304');
    const history = await readJson(auth, `${created.at}/versions`);
    check(history.status === 200 && history.body?.totalCount === 1
        && history.body?.resources?.[0]?.['@id'] === created.id,
        'value constraint: version history identifies the draft', `draft history ${history.status}`);
    checkStatus(await call(null, 'GET', created.at), 401, 'value constraint: an anonymous read is refused');

    // Conditional writes: the current revision is replaced, a stale or missing one is refused.
    const description = `Replaced by the REST suites (${RUN})`;
    const replaced = await updateArtifact(auth, created.at, { ...read.body, 'schema:description': description },
        { current: read });
    checkStatus(replaced, 200, 'value constraint: a conditional replace of the draft succeeds');
    checkStatus(await call(auth, 'PUT', created.at, { ...read.body, 'schema:description': 'A stale replacement' },
        { headers: { 'If-Match': etagOf(read) } }), 412, 'value constraint: a replace naming a stale revision is refused');
    checkStatus(await call(auth, 'PUT', created.at, { ...read.body, 'schema:description': 'An unconditional replacement' }),
        428, 'value constraint: an unconditional replace is refused');
    const after = await readJson(auth, created.at);
    check(after.status === 200 && after.body?.['schema:description'] === description && etagOf(after) !== etagOf(read),
        'value constraint: and only the conditional replace is stored',
        `read ${after.status}, replaced description ${after.body?.['schema:description'] === description}`);

    const unreadable = await call(auth, 'POST', createPath(folderId), 'type: value-constraint\nname: [unterminated\n',
        { contentType: YAML });
    if (unreadable.status === 201 && typeof unreadable.body?.['@id'] === 'string') {
      cleanup('value-constraint', definitionPath(unreadable.body['@id']), 'Value constraint unreadable');
    }
    checkStatus(unreadable, 400, 'value constraint: a definition the reader cannot read is refused');

    // Standalone validation resolves references as a create does, so a definition it accepts is one a
    // create would store.
    const flat = await call(auth, 'POST', VALIDATE, definitionYaml(`Value constraint validated ${RUN}`), { contentType: YAML });
    check(flat.status === 200 && flat.body?.canSave === true, 'value constraint: validation accepts a flat definition',
        `validation ${flat.status}, canSave ${flat.body?.canSave}`);
    const dangling = referenceYaml(`Value constraint dangling reference ${RUN}`, mintId('value-constraints'));
    const validated = await call(auth, 'POST', VALIDATE, dangling, { contentType: YAML });
    const stored = await call(auth, 'POST', createPath(folderId), dangling, { contentType: YAML });
    if (stored.status === 201 && typeof stored.body?.['@id'] === 'string') {
      cleanup('value-constraint', definitionPath(stored.body['@id']), 'Value constraint dangling reference', auth);
    }
    check(isClientError(stored.status), 'value constraint: a definition referencing a revision nobody published is not stored',
        `the create answered ${stored.status}`);
    check(validated.status === stored.status, 'value constraint: and validation refuses it as the create does',
        `validation ${validated.status}, create ${stored.status}`);
    const listed = await contents(auth, folderId);
    check(listed.status === 200 && listed.definitions.length === 1 && listed.definitions[0]['@id'] === created.id,
        'value constraint: and the folder holds only the created definition',
        `listing ${listed.status}, ${listed.definitions.length} definition(s)`);
  },

  async versioning({ user1, folderId }) {
    suite(SECTIONS.enabled.versioning[0]);
    const auth = user1.auth;
    const created = await createDefinition(auth, folderId, 'Value constraint published');
    if (!checkStatus(created.res, 201, 'value constraint: a draft is created to publish')) return;
    const original = etagOf(created.res);
    const read = await readJson(auth, created.at);
    checkStatus(await updateArtifact(auth, created.at,
        { ...read.body, 'schema:description': `Revised before publication (${RUN})` }, { current: read }), 200,
        'value constraint: the draft is revised before publication');
    // An exact read resolves only a published revision.
    checkStatus(await readJson(auth, `${created.at}?exact_version=${DRAFT_VERSION}`), 404,
        'value constraint: an exact read of an unpublished revision answers 404');
    checkStatus(await publish(auth, created.at, original), 412, 'value constraint: publishing a stale revision is refused');
    checkStatus(await publish(auth, created.at, undefined), 428, 'value constraint: an unconditional publication is refused');

    const current = await readJson(auth, created.at);
    if (!checkStatus(await publish(auth, created.at, etagOf(current)), 200,
        'value constraint: the draft is published at 1.0.0')) return;
    const published = await readJson(auth, created.at);
    check(published.status === 200 && published.body?.['bibo:status'] === 'bibo:published'
        && published.body?.['pav:version'] === VERSION, 'value constraint: it reads back published at that version',
        `read ${published.status}, status ${published.body?.['bibo:status']}, version ${published.body?.['pav:version']}`);
    const exact = await readJson(auth, `${created.at}?exact_version=${VERSION}`);
    check(!responseContractProblem('definition', exact) && exact.body?.['@id'] === created.id && exact.body?.['pav:version'] === VERSION
        && exact.body?.['bibo:status'] === 'bibo:published',
        'value constraint: an exact read of the published version answers that revision',
        `exact read ${exact.status}, version ${exact.body?.['pav:version']}, status ${exact.body?.['bibo:status']}`);
    const plain = await readJson(auth, `${created.at}?format=json`);
    const exactPlain = `${created.at}?exact_version=${VERSION}&format=json`;
    const different = await readJson(auth, exactPlain, { headers: { 'If-None-Match': etagOf(exact) } });
    const unchangedPlain = await readJson(auth, exactPlain, { headers: { 'If-None-Match': etagOf(plain) } });
    const unchangedLd = await readJson(auth, `${created.at}?exact_version=${VERSION}`,
        { headers: { 'If-None-Match': etagOf(exact) } });
    check(plain.status === 200 && different.status === 200 && etagOf(plain) !== etagOf(exact)
        && etagOf(different) === etagOf(plain) && isDeepStrictEqual(plain.body, different.body)
        && unchangedPlain.status === 304 && unchangedLd.status === 304,
        'value constraint: a conditional exact read of the unchanged revision answers 304',
        `plain ${plain.status}, cross-format ${different.status}, unchanged JSON ${unchangedPlain.status}, JSON-LD ${unchangedLd.status}`);
    // Another version, a blank or malformed selector, and a repeated one name no revision of this identity.
    const misses = [];
    for (const query of ['exact_version=9.8.7', 'exact_version=', 'exact_version=1.0',
      `exact_version=${VERSION}&exact_version=${VERSION}`]) {
      misses.push(await readJson(auth, `${created.at}?${query}`));
    }
    check(misses.every(res => res.status === 404) && !misses.some(res => discloses(res, created.name)),
        'value constraint: an exact read of any other selector answers 404 without disclosing the definition',
        `the reads answered ${misses.map(res => res.status).join(', ')}`);
    const history = await readJson(auth, `${created.at}/versions`);
    const entry = history.body?.resources?.[0];
    check(history.status === 200 && history.body?.totalCount === 1 && entry?.['@id'] === created.id,
        'value constraint: version history identifies the publication', `history ${history.status}`);
    check(entry?.['pav:version'] === VERSION && entry?.['bibo:status'] === 'bibo:published',
        'value constraint: version history records the published version',
        `version ${entry?.['pav:version']}, status ${entry?.['bibo:status']}, fields ${Object.keys(entry ?? {})}`);
    checkStatus(await updateArtifact(auth, created.at,
        { ...published.body, 'schema:description': 'Changed after publication' }, { current: published }), 400,
        'value constraint: a published revision cannot be replaced');
    checkStatus(await publish(auth, created.at, etagOf(published), '2.0.0'), [400, 409],
        'value constraint: a published revision cannot be published again');
    const unchanged = await readJson(auth, created.at);
    check(unchanged.status === 200 && etagOf(unchanged) === etagOf(published) && unchanged.body?.['pav:version'] === VERSION,
        'value constraint: and the refused writes leave the publication unchanged',
        `read ${unchanged.status}, same revision ${etagOf(unchanged) === etagOf(published)}`);

    suite(SECTIONS.enabled.versioning[1]);
    const field = await createBoundField(auth, folderId, 'Value constraint bound field', created.id, VERSION);
    if (checkStatus(field.res, 201, 'value constraint: a field bound to the published version is created')) {
      const ref = field.res.body?._valueConstraintRef;
      check(ref?.id === created.id && ref?.version === VERSION,
          'value constraint: the field refers to the definition at that version',
          `same definition ${ref?.id === created.id}, version ${ref?.version}`);
      check(carriesRules(field.res.body), 'value constraint: the field carries the published rules',
          `maxLength ${field.res.body?._valueConstraints?.maxLength}`);
      const refs = await readJson(auth, `${created.at}/references`);
      check(refs.status === 200 && refs.body?.totalCount === 1 && refs.body?.restrictedCount === 0
          && refs.body?.references?.some(r => r?.['@id'] === field.id),
          'value constraint: references lists the bound field',
          `refs ${refs.status}, total ${refs.body?.totalCount}, restricted ${refs.body?.restrictedCount}`);

      const successorRes = await call(auth, 'POST', '/command/create-draft-artifact', {
        '@id': created.id, newVersion: SUCCESSOR_VERSION, folderId, propagateSharing: true, newFolderName: null,
      });
      const successorId = successorRes.status === 201 && typeof successorRes.body?.['@id'] === 'string'
        ? successorRes.body['@id'] : undefined;
      if (successorId) cleanup('value-constraint', definitionPath(successorId), `Value constraint successor ${RUN}`, auth);
      if (checkStatus(successorRes, 201, 'value constraint: a successor draft is created from the published version')) {
        const retained = await createBoundField(auth, folderId, 'Value constraint retained field', created.id, VERSION);
        const retainedBefore = retained.id && await readJson(auth, fieldPath(retained.id));
        const beforeRefs = await readJson(auth, `${created.at}/references`);
        const successorAt = definitionPath(successorId);
        const successorRead = await readJson(auth, successorAt);
        const changed = await updateArtifact(auth, successorAt, { ...successorRead.body,
          _valueConstraints: { ...successorRead.body._valueConstraints, ...SUCCESSOR_RULES },
        }, { current: successorRead });
        const publication = await publish(auth, successorAt, etagOf(changed), SUCCESSOR_VERSION);
        const successor = await readJson(auth, successorAt);
        if (check(changed.status === 200 && publication.status === 200 && successor.status === 200
            && carriesRules(successor.body, SUCCESSOR_RULES) && successor.body?.['pav:version'] === SUCCESSOR_VERSION,
            'value constraint: the successor draft is published at 1.0.1',
            `update ${changed.status}, publish ${publication.status}, read ${successor.status}`)) {
          const fieldBefore = await readJson(auth, fieldPath(field.id));
          const rebound = await updateArtifact(auth, fieldPath(field.id), {
            ...fieldBefore.body,
            _valueConstraintRef: { id: successorId, version: SUCCESSOR_VERSION },
            _valueConstraints: { ...fieldBefore.body._valueConstraints, ...SUCCESSOR_RULES },
          }, { current: fieldBefore });
          const afterRebind = await readJson(auth, fieldPath(field.id));
          const retainedAfter = retained.id && await readJson(auth, fieldPath(retained.id));
          const originalRefs = await readJson(auth, `${created.at}/references`);
          const movedRefs = await readJson(auth, `${successorAt}/references`);
          check(retained.res.status === 201 && retainedBefore.status === 200 && retainedAfter.status === 200
              && retainedAfter.body?._valueConstraintRef?.id === created.id
              && retainedAfter.body?._valueConstraintRef?.version === VERSION && carriesRules(retainedAfter.body, RULES)
              && isDeepStrictEqual(retainedBefore.body, retainedAfter.body) && etagOf(retainedBefore) === etagOf(retainedAfter)
              && referencesExactly(beforeRefs, [field.id, retained.id]) && referencesExactly(originalRefs, [retained.id])
              && referencesExactly(movedRefs, [field.id])
              && rebound.status === 200 && afterRebind.status === 200
              && isDeepStrictEqual(afterRebind.body?._valueConstraints, { ...fieldBefore.body._valueConstraints, ...SUCCESSOR_RULES })
              && afterRebind.body?._valueConstraintRef?.id === successorId
              && afterRebind.body?._valueConstraintRef?.version === SUCCESSOR_VERSION,
              'value constraint: the bound field rebinds to the successor revision',
              `rebind ${rebound.status}, read ${afterRebind.status}, version ${afterRebind.body?._valueConstraintRef?.version}`);
          const detachedBody = { ...afterRebind.body, 'schema:schemaVersion': '1.6.0' };
          delete detachedBody._valueConstraintRef;
          const detached = await call(auth, 'PUT', `${fieldPath(field.id)}?detach_bindings=true`, detachedBody,
              { headers: { 'If-Match': etagOf(afterRebind) ?? '"0"' } });
          const afterDetach = await readJson(auth, fieldPath(field.id));
          check(detached.status === 200 && afterDetach.status === 200
              && afterDetach.body?._valueConstraintRef === undefined
              && isDeepStrictEqual(afterDetach.body?._valueConstraints, afterRebind.body._valueConstraints),
              'value constraint: detaching removes the reference and keeps inline rules',
              `detach ${detached.status}, read ${afterDetach.status}, still bound ${afterDetach.body?._valueConstraintRef !== undefined}`);
          const successorRefs = await readJson(auth, `${successorAt}/references`);
          const retainedRefs = await readJson(auth, `${created.at}/references`);
          check(referencesExactly(successorRefs, []) && referencesExactly(retainedRefs, [retained.id]),
              'value constraint: references drops to zero after detaching',
              `refs ${successorRefs.status}, total ${successorRefs.body?.totalCount}`);
        }
      }
    }
    await refusedBinding(auth, folderId, 'Value constraint unpublished version field', created, '2.0.0',
        'version-mismatch', '/constraint/version', 'value constraint: a field bound to a version nobody published is refused');
    const draft = await createDefinition(auth, folderId, 'Value constraint unpublished draft');
    if (checkStatus(draft.res, 201, 'value constraint: an unpublished draft is created')) {
      await refusedBinding(auth, folderId, 'Value constraint draft-bound field', draft, DRAFT_VERSION,
          'not-published', '/constraint/id', 'value constraint: a field bound to a draft is refused');
    }

    // Workspace mints a successor's identity and sends it as draftId, so that a lost reply can be settled
    // by reading that identity and a repeat cannot create a second successor.
    suite(SECTIONS.enabled.versioning[2]);
    const source = await createDefinition(auth, folderId, 'Value constraint successor source');
    const sourcePublished = source.id ? await publish(auth, source.at, etagOf(source.res)) : undefined;
    if (!check(sourcePublished?.status === 200, 'value constraint: a published definition is created to draft under a chosen identity',
        `create ${source.res.status}, publish ${sourcePublished?.status ?? 'not attempted'}`)) return;
    const draftRequest = { '@id': source.id, newVersion: SUCCESSOR_VERSION, folderId, propagateSharing: true, newFolderName: null };
    checkStatus(await call(auth, 'POST', DRAFT_COMMAND, { ...draftRequest, draftId: mintId('template-fields') }), 400,
        'value constraint: a draftId outside the value-constraint collection is refused');
    const draftId = mintId('value-constraints');
    // Registered before the request, so what is deleted does not depend on the reply.
    cleanup('value-constraint', definitionPath(draftId), `${source.name} successor`, auth);
    const drafted = await call(auth, 'POST', DRAFT_COMMAND, { ...draftRequest, draftId });
    if (!checkStatus(drafted, 201, 'value constraint: a successor draft is created under the supplied draftId')) return;
    check(drafted.body?.['@id'] === draftId && !!etagOf(drafted), 'value constraint: and the reply names that identity and its revision',
        `same identity ${drafted.body?.['@id'] === draftId}, ETag ${!!etagOf(drafted)}`);
    const successor = await readJson(auth, definitionPath(draftId));
    const successorDetails = await readJson(auth, `${definitionPath(draftId)}/details`);
    check(successorDetails.status === 200 && successorDetails.body?.['pav:previousVersion'] === source.id
        && successor.status === 200 && successor.body?.['pav:previousVersion'] === source.id
        && successor.body?.['bibo:status'] === 'bibo:draft' && successor.body?.['pav:version'] === SUCCESSOR_VERSION,
        'value constraint: the draft reads back as the successor of its source',
        `read ${successor.status}, details predecessor ${typeof successorDetails.body?.['pav:previousVersion']}, previous ${successor.body?.['pav:previousVersion'] === source.id}, `
          + `status ${successor.body?.['bibo:status']}, version ${successor.body?.['pav:version']}`);
    const lineage = await readJson(auth, `${definitionPath(draftId)}/versions`);
    const revisions = (lineage.body?.resources ?? []).map(row => row?.['@id']);
    check(lineage.status === 200 && lineage.body?.totalCount === 2 && revisions[0] === draftId && revisions[1] === source.id,
        'value constraint: version history lists the successor, then its source',
        `history ${lineage.status}, ${revisions.length} revision(s), successor first ${revisions[0] === draftId}`);
    // The identity is taken now, and the server says so before it considers that the source already has
    // a successor. A client therefore reads the repeat as "check again", never as a failure.
    const repeated = await call(auth, 'POST', DRAFT_COMMAND, { ...draftRequest, draftId });
    if (checkStatus(repeated, 409, 'value constraint: a repeated request is refused')) {
      check((repeated.text ?? '').includes('nodeAlreadyPresent'),
          'value constraint: and the refusal of the repeat says the identity is already present', 'the refusal gave another reason');
    }
    const afterRepeat = await readJson(auth, definitionPath(draftId));
    const lineageAfter = await readJson(auth, `${definitionPath(draftId)}/versions`);
    check(etagOf(afterRepeat) === etagOf(successor) && lineageAfter.body?.totalCount === 2,
        'value constraint: and the repeat writes nothing',
        `same revision ${etagOf(afterRepeat) === etagOf(successor)}, ${lineageAfter.body?.totalCount} revision(s)`);
  },

  async sharing({ user1, user2, folderId }) {
    suite(SECTIONS.enabled.sharing[0]);
    const created = await createDefinition(user1.auth, folderId, 'Value constraint shared');
    if (!checkStatus(created.res, 201, 'value constraint: a definition is created to share')) return;
    const at = created.at;
    const acl = `${at}/permissions`;
    const grant = role => permissions(user1.profile['@id'], { users: role ? [[user2.profile['@id'], role]] : [] });

    const hidden = [];
    for (const suffix of ['', '/permissions', '/versions']) hidden.push(await call(user2.auth, 'GET', at + suffix));
    check(hidden.every(res => [403, 404].includes(res.status)),
        'value constraint: the second user cannot read it, its access or its versions before it is shared',
        `the reads answered ${hidden.map(res => res.status).join(', ')}`);
    check(!hidden.some(res => discloses(res, created.name)), 'value constraint: and no refusal discloses it',
        'a refusal carried the definition name');
    checkStatus(await call(user2.auth, 'GET', `/folders/${enc(folderId)}/contents`), [403, 404],
        'value constraint: nor list the folder that holds it');
    const owned = await readJson(user1.auth, at);
    checkStatus(await call(user2.auth, 'PUT', at, { ...owned.body, 'schema:description': 'Written by a stranger' },
        { headers: { 'If-Match': etagOf(owned) ?? '"0"' } }), [403, 404], 'value constraint: the second user cannot replace it');

    if (checkStatus(await mutate(user1.auth, 'PUT', acl, grant('viewer')), 200,
        'value constraint: the definition is shared with the second user as Viewer')) {
      const recorded = await call(user1.auth, 'GET', acl);
      const grants = recorded.body?.userPermissions ?? [];
      check(grants.length === 1 && grants[0]?.user?.['@id'] === user2.profile['@id'] && grants[0]?.role === 'viewer',
          'value constraint: and its ACL records exactly that grant', `the ACL held ${grants.length} user grant(s)`);
      const json = await readJson(user2.auth, at);
      check(json.status === 200 && json.body?.['schema:name'] === created.name, 'value constraint: the viewer reads it as JSON',
          `read ${json.status}`);
      const yaml = await call(user2.auth, 'GET', at, undefined, { accept: YAML });
      check(yaml.status === 200 && yamlType(yaml).startsWith(YAML) && yamlScalar(yaml.text, 'type') === 'value-constraint'
          && yamlScalar(yaml.text, 'name') === created.name, 'value constraint: the viewer reads it as YAML',
          `read ${yaml.status} as ${yamlType(yaml)}`);
      checkStatus(await mutate(user2.auth, 'PUT', acl, grant(null), { etagAuth: user1.auth }), 403,
          'value constraint: the viewer cannot change its access');
      checkStatus(await call(user2.auth, 'PUT', at, { ...json.body, 'schema:description': 'Written by a Viewer' },
          { headers: { 'If-Match': etagOf(json) ?? '"0"' } }), 403, 'value constraint: the viewer cannot write it');
      checkStatus(await mutate(user2.auth, 'DELETE', at), 403, 'value constraint: the viewer cannot delete it');
    }
    if (checkStatus(await mutate(user1.auth, 'PUT', acl, grant(null)), 200, 'value constraint: the grant is withdrawn')) {
      const revoked = [];
      for (const accept of [JSON_TYPE, YAML]) revoked.push(await call(user2.auth, 'GET', at, undefined, { accept }));
      check(revoked.every(res => [403, 404].includes(res.status) && !discloses(res, created.name)),
          'value constraint: the second user can no longer read it as JSON or YAML',
          `the reads answered ${revoked.map(res => res.status).join(' and ')}`);
    }
    const after = await readJson(user1.auth, at);
    check(after.status === 200 && after.body?.['schema:description'] === owned.body?.['schema:description'],
        'value constraint: the refused writes leave it unchanged', `read ${after.status}`);

    // Reverse references privacy and OpenView exposure.
    if (checkStatus(await publish(user1.auth, at, etagOf(after)), 200,
        'value constraint: the shared definition is published for reference and OpenView checks')) {
      const privateField = await createBoundField(user1.auth, folderId, 'Value constraint private referrer', created.id, VERSION);
      if (checkStatus(privateField.res, 201, 'value constraint: a private bound field is created')) {
        await mutate(user1.auth, 'PUT', acl, grant('viewer'));
        const viewerRefs = await readJson(user2.auth, `${at}/references`);
        check(viewerRefs.status === 200 && viewerRefs.body?.totalCount === 1
            && viewerRefs.body?.restrictedCount === 1 && viewerRefs.body?.references?.length === 0
            && !discloses(viewerRefs, privateField.name, privateField.id),
            'value constraint: references counts an unreadable dependent without disclosing it',
            `refs ${viewerRefs.status}, total ${viewerRefs.body?.totalCount}, restricted ${viewerRefs.body?.restrictedCount}`);
        await mutate(user1.auth, 'PUT', acl, grant(null));
      }
      const openBefore = await call(null, 'GET', at, undefined, { base: OPENVIEW });
      checkStatus(openBefore, 401, 'value constraint: OpenView refuses a closed definition');
      // Openness is decided before any parameter is read, so a closed definition is refused alike whatever
      // its expansion parameters say, and the refusal is never cached.
      const queries = ['', '?limit=abc', '?count=1.5', '?offset=x', '?activeOnly=maybe'];
      const closedOpen = [], closedOpenView = [];
      for (const query of queries) {
        closedOpen.push(await call(null, 'GET', `/open${at}/expand${query}`));
        closedOpenView.push(await call(null, 'GET', `${at}/expand${query}`, undefined, { base: OPENVIEW }));
      }
      check(closedOpen.every(res => res.status === 401 && /no-store/i.test(res.headers?.get?.('cache-control') ?? '')),
          'value constraint: an anonymous expansion of a closed definition answers 401 whatever its parameters',
          `the expansions answered ${closedOpen.map(res => res.status).join(', ')}`);
      check(closedOpenView.every(res => res.status === 401),
          'value constraint: OpenView refuses to expand a closed definition whatever its parameters',
          `the expansions answered ${closedOpenView.map(res => res.status).join(', ')}`);
      const details = await readJson(user1.auth, `${at}/details`);
      const opened = await call(user1.auth, 'PATCH', at, { isOpen: true },
          { headers: { 'If-Match': etagOf(details) ?? etagOf(await readJson(user1.auth, at)) ?? '"0"' } });
      if (checkStatus(opened, 200, 'value constraint: the definition is made open')) {
        const openRead = await call(null, 'GET', at, undefined, { base: OPENVIEW });
        check(openRead.status === 200 && openRead.body?.['schema:name'] === created.name,
            'value constraint: OpenView serves the open definition anonymously', `open read ${openRead.status}`);
        const openDownload = await call(null, 'GET', `${at}/download`, undefined, { base: OPENVIEW });
        checkStatus(openDownload, 200, 'value constraint: OpenView downloads the open definition anonymously');
        const detailsAfter = await readJson(user1.auth, `${at}/details`);
        await call(user1.auth, 'PATCH', at, { isOpen: false },
            { headers: { 'If-Match': etagOf(detailsAfter) ?? '"0"' } });
      }
    }
  },

  async deletion({ user1, folderId }) {
    suite(SECTIONS.enabled.deletion[0]);
    const auth = user1.auth;
    const created = await createDefinition(auth, folderId, 'Value constraint bound');
    const published = created.id ? await publish(auth, created.at, etagOf(created.res)) : undefined;
    const field = published?.status === 200
      ? await createBoundField(auth, folderId, 'Value constraint referring field', created.id, VERSION) : undefined;
    if (!check(field?.res.status === 201, 'value constraint: a published definition and a field bound to it are created',
        `create ${created.res.status}, publish ${published?.status ?? 'not attempted'}, field ${field?.res.status ?? 'not attempted'}`)) return;

    const blocked = await mutate(auth, 'DELETE', created.at);
    checkStatus(blocked, 409, 'value constraint: deleting a bound definition is refused');
    check(!discloses(blocked, field.name, '/template-fields/'),
        'value constraint: and the refusal does not identify the referring field', 'the refusal named the field');
    checkStatus(await call(auth, 'GET', created.at), 200, 'value constraint: and the definition survives');
    checkStatus(await mutate(auth, 'DELETE', fieldPath(field.id)), [200, 204], 'value constraint: the referring field is deleted');
    checkStatus(await mutate(auth, 'DELETE', created.at), [200, 204], 'value constraint: the definition, no longer bound, is deleted');
    checkStatus(await call(auth, 'GET', created.at), 404, 'value constraint: and it is gone');

    const draft = await createDefinition(auth, folderId, 'Value constraint deleted draft');
    if (checkStatus(draft.res, 201, 'value constraint: an unbound draft is created')) {
      checkStatus(await mutate(auth, 'DELETE', draft.at), [200, 204], 'value constraint: an unbound draft is deleted');
      checkStatus(await call(auth, 'DELETE', draft.at, undefined, { headers: { 'If-Match': etagOf(draft.res) ?? '"1"' } }),
          404, 'value constraint: deleting it again answers 404');
    }
    const listed = await contents(auth, folderId);
    check(listed.status === 200 && listed.definitions.length === 0, 'value constraint: the folder holds no definition afterwards',
        `listing ${listed.status}, ${listed.definitions.length} definition(s)`);
  },
};
