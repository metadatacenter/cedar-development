// Value-constraint cases for the standard REST suites, and the write-enabled cases of the opt-in
// journey.
//
// A deployment stores no standalone value constraint by default. The artifact server refuses every
// definition write until the deployment turns its feature switch on. The artifacts, versioning,
// sharing and deletion suites each end by calling valueConstraintCases(), which asserts that
// default, so the default-off contract is part of rest/expected-checks.json.
//
// A stack with definition writes enabled runs the enabled cases through
// rest/value-constraint-journey.mjs, and only when CEDAR_VALUE_CONSTRAINT_JOURNEY=1. They run under
// the same suite names, against their own inventory in rest/value-constraint-checks.json. Every
// definition and field they create is registered for teardown before anything else can fail.
//
// Check names are fixed strings, so an inventory entry identifies exactly one assertion. Failure
// details carry statuses and counts, never response bodies, since a body can name people.
import { env } from 'node:process';
import { JOURNEY_SWITCH, journeyEnabled } from './value-constraint-guard.mjs';
import { suite, check, checkStatus, call, mutate, updateArtifact, cleanup, permissions, enc, mintId, RUN } from './lib.mjs';

export const YAML = 'application/yaml';
const JSON_TYPE = 'application/json';
export const VERSION = '1.0.0';
const DRAFT_VERSION = '0.0.1';

/** The section names, by suite. The tests use them to find each suite's identities in an inventory. */
export const SECTIONS = {
  standard: {
    artifacts: ['artifacts: value constraints while definition writes are off'],
    versioning: ['versioning: value constraint publication while definition writes are off',
      'versioning: value constraint binding while definition writes are off'],
    sharing: ['sharing: value constraint access while definition writes are off'],
    deletion: ['deletion: value constraint deletion while definition writes are off'],
  },
  enabled: {
    artifacts: ['artifacts: value constraint standalone HTTP API'],
    versioning: ['versioning: value constraint publication', 'versioning: value constraint binding'],
    sharing: ['sharing: value constraint access and revocation'],
    deletion: ['deletion: value constraint deletion'],
  },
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

/** A top-level scalar of a YAML document, unquoted, or undefined when the document states none. */
export function yamlScalar(text, key) {
  return String(text ?? '').split(/\r?\n/).find(line => line.startsWith(`${key}:`))
    ?.slice(key.length + 1).trim().replace(/^(["'])(.*)\1$/, '$2');
}

const isDefinitionRow = row => row?.resourceType === 'value-constraint'
  || String(row?.['@id'] ?? '').includes('/value-constraints/');
const definitionDisabled = res => /definition writes are disabled/i.test(res.body?.message ?? '')
    || res.body?.errorReasonKey === 'definitionWritesDisabled';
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

// ── definition writes off: the standard suites ─────────────────────────────

const STANDARD = {
  async artifacts({ user1, folderId }) {
    suite(SECTIONS.standard.artifacts[0]);
    const auth = user1.auth;
    const unknown = definitionPath(mintId('value-constraints'));
    checkStatus(await call(null, 'GET', unknown), 401, 'value constraint: an anonymous read is refused');
    checkStatus(await call(auth, 'GET', unknown), 404, 'value constraint: an identity nobody created answers 404');
    checkStatus(await call(null, 'POST', createPath(folderId), definitionYaml(`Value constraint anonymous ${RUN}`),
        { contentType: YAML }), 401, 'value constraint: an anonymous create is refused');

    const refused = await createDefinition(auth, folderId, 'Value constraint refused');
    checkStatus(refused.res, 403, 'value constraint: a create is refused while definition writes are off');
    check(refused.res.body?.errorKey === 'valueConstraintNotCreated' && definitionDisabled(refused.res),
        'value constraint: and the refusal names the disabled definition writes',
        `unexpected refusal key ${refused.res.body?.errorKey}`);
    const listed = await contents(auth, folderId);
    check(listed.status === 200 && listed.definitions.length === 0, 'value constraint: and the folder holds no definition',
        `listing ${listed.status}, ${listed.definitions.length} definition(s)`);
  },

  async versioning({ user1, folderId }) {
    suite(SECTIONS.standard.versioning[0]);
    const auth = user1.auth;
    const id = mintId('value-constraints');
    const at = definitionPath(id);
    // A safety net: should a refused write store anything, teardown removes it.
    cleanup('value-constraint', at, 'Value constraint nobody created');
    checkStatus(await publish(auth, at, '"1"'), [403, 404],
        'value constraint: publishing an identity nobody created is refused');
    const replace = await call(auth, 'PUT', at, { '@id': id, 'schema:name': `Value constraint replaced ${RUN}` },
        { headers: { 'If-Match': '"1"' } });
    check(replace.status === 403 && replace.body?.errorKey === 'valueConstraintNotUpdated' && definitionDisabled(replace),
        'value constraint: a conditional replace of an identity nobody created is refused',
        `replace returned ${replace.status} and ${replace.body?.errorKey}`);
    checkStatus(await call(auth, 'GET', at), 404, 'value constraint: and nothing is stored under it');
    checkStatus(await call(auth, 'GET', `${at}/versions`), 404, 'value constraint: and its version history is unavailable');

    suite(SECTIONS.standard.versioning[1]);
    const field = await createBoundField(auth, folderId, 'Value constraint unbound field', id, VERSION);
    check(isClientError(field.res.status), 'value constraint: a field bound to a definition nobody published is refused',
        `the create answered ${field.res.status}`);
    const listed = await contents(auth, folderId);
    check(listed.status === 200 && !listed.resources.some(row => row['schema:name'] === field.name),
        'value constraint: and no such field is stored', `listing ${listed.status}`);
  },

  async sharing({ user1, user2, folderId }) {
    suite(SECTIONS.standard.sharing[0]);
    const denied = await createDefinition(user2.auth, folderId, 'Value constraint by the second user');
    checkStatus(denied.res, 403, 'value constraint: the second user cannot create one in a folder they cannot write');
    // Definition creation is switched off before the server looks up a folder.
    // Both a real private folder and a nonexistent one must give the same refusal.
    const unknown = mintId('folders');
    const missing = await createDefinition(user2.auth, unknown, 'Value constraint in an absent folder');
    check(missing.res.status === 403 && denied.res.body?.errorKey === 'valueConstraintNotCreated'
        && missing.res.body?.errorKey === denied.res.body?.errorKey && definitionDisabled(denied.res)
        && denied.res.body?.message === missing.res.body?.message
        && ![denied.res, missing.res].some(r => discloses(r, folderId, unknown, user1.profile['@id'])),
        'value constraint: disabled writes disclose neither private folder existence nor its owner',
        'a disabled create must give the same generic refusal for private and unknown folders');
    const at = definitionPath(mintId('value-constraints'));
    checkStatus(await call(null, 'PUT', `${at}/permissions`,
        permissions(user1.profile['@id'], { users: [[user2.profile['@id'], 'viewer']] })), 401,
        'value constraint: an anonymous access change is refused');
    checkStatus(await call(user2.auth, 'GET', `${at}/permissions`), [403, 404],
        'value constraint: the access of an identity nobody created is not disclosed');
  },

  async deletion({ user1 }) {
    suite(SECTIONS.standard.deletion[0]);
    const at = definitionPath(mintId('value-constraints'));
    checkStatus(await call(null, 'DELETE', at), 401, 'value constraint: an anonymous deletion is refused');
    // DELETE checks access to the revision before reporting the write switch to an authorized owner.
    const missing = await call(user1.auth, 'DELETE', at, undefined, { headers: { 'If-Match': '"1"' } });
    check(missing.status === 404 && missing.body?.errorKey === 'artifactNotFound' && !definitionDisabled(missing),
        'value constraint: deleting an identity nobody created is refused',
        `expected 404 artifactNotFound, got ${missing.status} ${missing.body?.errorKey}`);
    checkStatus(await call(user1.auth, 'GET', at), 404, 'value constraint: and it is still unknown');
  },
};

/**
 * The default-off value-constraint cases of one standard suite, which calls this at its end. A
 * standard run with the journey switch on fails loudly instead of quietly certifying a deployment
 * whose definition writes are enabled: the enabled cases run only in the isolated journey.
 */
export async function valueConstraintCases(suiteName, context, environment = env) {
  const cases = STANDARD[suiteName];
  if (!cases) throw new Error(`the ${suiteName} suite has no value-constraint cases`);
  if (journeyEnabled(environment)) {
    suite(`${suiteName}: value constraints`);
    check(false, 'value constraint: the standard run leaves the journey switch off',
        `${JOURNEY_SWITCH}=1 selects the write-enabled journey, which runs only in rest/value-constraint-journey.mjs`);
    return;
  }
  await cases(context);
}

// ── definition writes on: the isolated journey ─────────────────────────────

export const enabledCases = {
  async artifacts({ user1, folderId }) {
    suite(SECTIONS.enabled.artifacts[0]);
    const auth = user1.auth;
    const created = await createDefinition(auth, folderId, 'Value constraint standalone');
    if (!checkStatus(created.res, 201, 'value constraint: a YAML definition is created')) return;
    check(String(created.id).includes('/value-constraints/') && !!etagOf(created.res),
        'value constraint: the create answers a value-constraint identity and its revision',
        `typed identity ${String(created.id).includes('/value-constraints/')}, ETag ${!!etagOf(created.res)}`);
    check(created.res.body?.['bibo:status'] === 'bibo:draft' && created.res.body?.['pav:version'] === DRAFT_VERSION,
        'value constraint: a new definition is a draft at 0.0.1',
        `status ${created.res.body?.['bibo:status']}, version ${created.res.body?.['pav:version']}`);

    const read = await readJson(auth, created.at);
    check(read.status === 200 && read.body?.['schema:name'] === created.name && !!etagOf(read),
        'value constraint: it reads back as JSON with its revision', `read ${read.status}, ETag ${!!etagOf(read)}`);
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
    checkStatus(await publish(auth, created.at, original), 412, 'value constraint: publishing a stale revision is refused');
    checkStatus(await publish(auth, created.at, undefined), 428, 'value constraint: an unconditional publication is refused');

    const current = await readJson(auth, created.at);
    if (!checkStatus(await publish(auth, created.at, etagOf(current)), 200,
        'value constraint: the draft is published at 1.0.0')) return;
    const published = await readJson(auth, created.at);
    check(published.status === 200 && published.body?.['bibo:status'] === 'bibo:published'
        && published.body?.['pav:version'] === VERSION, 'value constraint: it reads back published at that version',
        `read ${published.status}, status ${published.body?.['bibo:status']}, version ${published.body?.['pav:version']}`);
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
      check(field.res.body?._valueConstraints?.maxLength === 16, 'value constraint: the field carries the published rules',
          `maxLength ${field.res.body?._valueConstraints?.maxLength}`);
    }
    const unpublished = await createBoundField(auth, folderId, 'Value constraint unpublished version field', created.id, '2.0.0');
    check(isClientError(unpublished.res.status), 'value constraint: a field bound to a version nobody published is refused',
        `the create answered ${unpublished.res.status}`);
    const draft = await createDefinition(auth, folderId, 'Value constraint unpublished draft');
    if (checkStatus(draft.res, 201, 'value constraint: an unpublished draft is created')) {
      const toDraft = await createBoundField(auth, folderId, 'Value constraint draft-bound field', draft.id, DRAFT_VERSION);
      check(isClientError(toDraft.res.status), 'value constraint: a field bound to a draft is refused',
          `the create answered ${toDraft.res.status}`);
    }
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
