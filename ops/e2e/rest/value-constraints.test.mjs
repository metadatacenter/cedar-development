// Offline tests of the value-constraint cases, their guard and their inventories. Every request goes
// to an in-memory stand-in for the stack, and the runner tests fail if anything reaches fetch.
import test from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { withSuite, summary, teardown } from './lib.mjs';
import {
  JOURNEY_SWITCH, assertLocalHosts, hostnameOf, isLocalName, isLoopbackAddress, journeyEnabled, keycloakBase,
} from './value-constraint-guard.mjs';
import { ENABLED_ORDER, SECTIONS, YAML, enabledCases, valueConstraintCases, yamlScalar } from './value-constraints.mjs';

const OWNER = 'offline-owner';
const STRANGER = 'offline-stranger';
const OWNER_HEADER = `apiKey ${OWNER}`;
const STRANGER_HEADER = `apiKey ${STRANGER}`;
const OWNER_ID = 'https://repo.test/users/owner';
const STRANGER_ID = 'https://repo.test/users/stranger';
const HOME = 'https://repo.test/folders/home';
const user1 = { auth: OWNER, profile: { '@id': OWNER_ID, homeFolderId: HOME } };
const user2 = { auth: STRANGER, profile: { '@id': STRANGER_ID, homeFolderId: 'https://repo.test/folders/away' } };
const SEPARATOR = '\u001f';
const STANDARD_ORDER = ['artifacts', 'versioning', 'sharing', 'deletion'];

function reply(status, body, headers = {}) {
  const yaml = typeof body === 'string';
  const payload = status === 204 || status === 304 ? null : yaml ? body : JSON.stringify(body ?? {});
  return new Response(payload, { status, headers: { 'content-type': yaml ? YAML : 'application/json', ...headers } });
}

const inventory = file => JSON.parse(readFileSync(new URL(file, import.meta.url), 'utf8')).checks
  .map(identity => identity.split(SEPARATOR));

/** The [section, name] pairs an inventory holds for one suite's value-constraint sections, in order. */
function expectedPairs(file, suiteName, sections) {
  return inventory(file).filter(([suite, section]) => suite === suiteName && sections.includes(section))
    .map(([, section, name]) => [section, name]);
}

let sequence = 0;
/**
 * Runs cases in fresh suite contexts with fetch replaced, then tears them down with it still
 * replaced. The REST harness tests share one process, so only this call's own suites are counted,
 * and teardown failures, which the harness reports without a check entry, are read from its output.
 */
async function exercise(t, fetchImpl, runs, { tearDown = true } = {}) {
  const errors = [];
  t.mock.method(console, 'log', () => {});
  t.mock.method(console, 'error', (...args) => { errors.push(args.join(' ')); });
  t.mock.method(globalThis, 'fetch', fetchImpl);
  const names = [];
  const failures = [];
  for (const [label, run] of runs) {
    const name = `value-constraint-${label}-offline-${sequence++}`;
    names.push(name);
    try { await withSuite(name, run); } catch (error) { failures.push(error); }
  }
  if (tearDown) await teardown(OWNER, names, 1);
  const checks = summary(names).checks.filter(c => names.includes(c.suite));
  const count = status => checks.filter(c => c.status === status).length;
  return {
    checks, failures, passed: count('passed'), failed: count('failed'), skipped: count('skipped'),
    bySuite: Object.fromEntries(names.map((name, i) => [runs[i][0], checks.filter(c => c.suite === name)])),
    teardownFailures: errors.filter(message => message.includes('teardown')),
  };
}

const pairsOf = checks => checks.map(c => [c.section, c.name]);

// ── value-constraint standard & journey cases against a write-enabled stack ─

const standardContext = { user1, user2, homeFolderId: HOME, folderId: 'https://repo.test/folders/suite' };

test('a standard run with the journey switch on fails loudly and sends nothing', async t => {
  const result = await exercise(t, () => { throw new Error('no request may be made'); },
      [['sharing', () => valueConstraintCases('sharing', standardContext, { [JOURNEY_SWITCH]: '1' })]], { tearDown: false });
  assert.equal(result.failed, 1);
  assert.equal(result.passed, 0);
  assert.equal(result.checks[0].name, 'value constraint: the standard run leaves the journey switch off');
});

test('an unknown suite has no value-constraint cases', async () => {
  await assert.rejects(valueConstraintCases('folders', standardContext, {}), /no value-constraint cases/);
});

// ── a stack whose deployment enables definition writes ─────────────────────

/**
 * An in-memory stack. Each fault restores one defect the value-constraint audit found, so a test can show
 * that the cases catch it: `ignoresExactVersion` answers any exact read with the stored revision,
 * `refusesDraftId` refuses a caller-chosen successor identity, `validatesWithoutReferences` validates a
 * definition without resolving its references, and `parametersBeforeOpenness` reads expansion parameters
 * before it decides whether the definition is open.
 */
function enabledStack(faults = {}) {
  let next = 0;
  const definitions = new Map();
  const fields = new Map();
  const requests = [];
  const who = { [OWNER_HEADER]: 'owner', [STRANGER_HEADER]: 'stranger' };
  const profile = { owner: OWNER_ID, stranger: STRANGER_ID };
  const byProfile = { [OWNER_ID]: 'owner', [STRANGER_ID]: 'stranger' };
  const tag = n => `"${n}"`;
  const yamlOf = doc => [
    'type: value-constraint', `id: ${doc['@id']}`, `name: ${doc['schema:name']}`,
    `status: ${doc['bibo:status'].replace('bibo:', '')}`, `version: ${doc['pav:version']}`, '',
  ].join('\n');
  const nested = (text, key) => new RegExp(`^\\s+${key}:\\s*(.+)$`, 'm').exec(text)?.[1]?.trim();
  // A reference resolves only to a published revision at exactly the stated version.
  const referenceRefusal = text => {
    for (const [, id, version] of String(text).matchAll(/-\s+type: reference\n\s+id:\s*(\S+)\n\s+version:\s*(\S+)/g)) {
      const d = definitions.get(id);
      if (!d || d.doc['bibo:status'] !== 'bibo:published' || d.doc['pav:version'] !== version) {
        return reply(403, { errorKey: 'valueConstraintNotCreated', errorReasonKey: 'valueConstraintReferenceUnavailable' });
      }
    }
    return null;
  };
  const integer = (value, minimum, maximum = Infinity) => /^\d+$/.test(value) && Number(value) >= minimum && Number(value) <= maximum;
  const malformedExpansion = params =>
    ['limit', 'count'].some(key => params.has(key) && !integer(params.get(key), 1, 200))
    || (params.has('offset') && !integer(params.get('offset'), 0))
    || (params.has('activeOnly') && !['true', 'false'].includes(params.get('activeOnly')));
  // Openness is decided first; only an open definition has its parameters read.
  const expansion = (d, params, headers = {}) => {
    if (faults.parametersBeforeOpenness && malformedExpansion(params)) return reply(400, { errorKey: 'invalidInput' }, headers);
    if (!d) return reply(404, { errorKey: 'notFound' }, headers);
    if (!d.isOpen) return reply(401, { errorKey: 'notAuthorized' }, headers);
    if (malformedExpansion(params)) return reply(400, { errorKey: 'invalidInput' }, headers);
    return reply(200, { status: 'complete', total: 0, totalCapped: false, offset: 0, limit: 50, members: [], diagnostics: [] },
      headers);
  };

  const fetchImpl = async (url, options) => {
    const { pathname, searchParams, origin } = new URL(url);
    const { method, body } = options;
    const header = name => options.headers?.[name];
    const caller = who[header('Authorization')];
    requests.push(`${method} ${decodeURIComponent(pathname)}`);
    let match;

    // Anonymous OpenView routes
    if (origin.includes('openview') || origin.includes('open.') || origin.endsWith(':9013')) {
      if ((match = /^\/value-constraints\/([^/]+)\/expand$/.exec(pathname))) {
        return expansion(definitions.get(decodeURIComponent(match[1])), searchParams);
      }
      if ((match = /^\/value-constraints\/([^/]+)(\/download)?$/.exec(pathname))) {
        const id = decodeURIComponent(match[1]);
        const d = definitions.get(id);
        if (!d || !d.isOpen) return reply(401, { errorKey: 'notAuthorized' });
        return reply(200, d.doc);
      }
    }

    // The resource server's anonymous route, whose answer no cache may keep.
    if ((match = /^\/open\/value-constraints\/([^/]+)\/expand$/.exec(pathname))) {
      return expansion(definitions.get(decodeURIComponent(match[1])), searchParams, { 'Cache-Control': 'no-store' });
    }

    if (!caller) return reply(401, { errorKey: 'notAuthorized' });

    if (pathname === '/artifact-validations/value-constraint' && method === 'POST') {
      const refusal = faults.validatesWithoutReferences ? null : referenceRefusal(body);
      return refusal ?? reply(200, { canSave: true, isValid: true, findings: [], errors: [], warnings: [] });
    }

    if ((match = /^\/folders\/([^/]+)\/contents$/.exec(pathname))) {
      if (caller !== 'owner') return reply(403, {});
      const folder = decodeURIComponent(match[1]);
      const rows = [
        ...[...definitions].filter(([, d]) => d.folder === folder)
          .map(([id, d]) => ({ '@id': id, resourceType: 'value-constraint', 'schema:name': d.doc['schema:name'] })),
        ...[...fields].filter(([, f]) => f.folder === folder)
          .map(([id, f]) => ({ '@id': id, resourceType: 'field', 'schema:name': f.doc['schema:name'] })),
      ];
      return reply(200, { resources: rows });
    }

    if (pathname === '/command/create-draft-artifact' && method === 'POST') {
      if (caller !== 'owner') return reply(403, {});
      const req = JSON.parse(body);
      const source = definitions.get(req['@id']);
      if (!source) return reply(404, {});
      let id = `https://repo.test/value-constraints/${++next}`;
      if (req.draftId !== undefined) {
        if (faults.refusesDraftId || !/^https:\/\/repo\.[^/]+\/value-constraints\/[0-9a-f-]{36}$/.test(String(req.draftId))) {
          return reply(400, { errorKey: 'invalidData' });
        }
        // An identity already taken is refused first, so a repeat reads as "check again".
        if (definitions.has(req.draftId)) return reply(409, { errorKey: 'nodeAlreadyPresent' });
        id = req.draftId;
      }
      if ([...definitions.values()].some(d => d.doc['pav:previousVersion'] === req['@id'])) {
        return reply(400, { errorKey: 'versioningOnlyOnLatest' });
      }
      const doc = {
        ...source.doc,
        '@id': id,
        'bibo:status': 'bibo:draft',
        'pav:version': req.newVersion,
        'pav:previousVersion': req['@id'],
      };
      definitions.set(id, { doc, revision: 1, folder: req.folderId, viewers: new Set(), aclRevision: 1, isOpen: false });
      return reply(201, doc, { ETag: tag(1) });
    }

    if (pathname === '/value-constraints' && method === 'POST') {
      const folder = searchParams.get('folder_id') ?? '';
      if (caller !== 'owner' || !folder.startsWith('https://repo.test/folders/')) return reply(403, {});
      if (yamlScalar(body, 'type') !== 'value-constraint' || /^name: \[/m.test(body)) {
        return reply(400, { errorReasonKey: 'unreadableYaml' });
      }
      const refusal = referenceRefusal(body);
      if (refusal) return refusal;
      const id = `https://repo.test/value-constraints/${++next}`;
      const doc = { '@id': id, '@type': 'https://schema.metadatacenter.org/core/ValueConstraint',
        _valueConstraints: { datatype: 'xsd:string', minLength: 6, maxLength: 16, regex: '^SP-[A-Z0-9]+$' },
        'schema:name': yamlScalar(body, 'name'), 'schema:description': yamlScalar(body, 'description'),
        'bibo:status': 'bibo:draft', 'pav:version': '0.0.1' };
      definitions.set(id, { doc, revision: 1, folder, viewers: new Set(), aclRevision: 1, isOpen: false });
      return reply(201, doc, { ETag: tag(1) });
    }

    if ((match = /^\/value-constraints\/([^/]+)(\/permissions|\/versions|\/publication|\/references|\/details)?$/.exec(pathname))) {
      const id = decodeURIComponent(match[1]);
      const sub = match[2] ?? '';
      const d = definitions.get(id);
      if (!d || !(caller === 'owner' || d.viewers.has(caller))) return reply(404, { errorKey: 'valueConstraintNotFound' });
      if (sub === '/permissions') {
        if (method === 'GET') {
          if (caller !== 'owner') return reply(403, {});
          return reply(200, { owner: { '@id': OWNER_ID }, groupPermissions: [],
            userPermissions: [...d.viewers].map(v => ({ user: { '@id': profile[v] }, role: 'viewer' })) },
          { ETag: tag(d.aclRevision) });
        }
        if (caller !== 'owner') return reply(403, {});
        if (header('If-Match') !== tag(d.aclRevision)) return reply(412, {});
        const grant = JSON.parse(body);
        d.viewers = new Set(grant.userPermissions.map(p => byProfile[p.user['@id']]));
        d.aclRevision++;
        return reply(200, grant, { ETag: tag(d.aclRevision) });
      }
      if (sub === '/versions') {
        if (caller !== 'owner') return reply(403, {});
        // The whole lineage, newest first: every successor ahead of this revision, then every predecessor.
        const lineage = [id];
        for (let back = d.doc['pav:previousVersion']; definitions.has(back); back = definitions.get(back).doc['pav:previousVersion']) {
          lineage.push(back);
        }
        for (let ahead = id; ;) {
          const following = [...definitions].find(([, other]) => other.doc['pav:previousVersion'] === ahead)?.[0];
          if (!following) break;
          lineage.unshift(following);
          ahead = following;
        }
        return reply(200, { resources: lineage.map(member => definitions.get(member).doc), totalCount: lineage.length });
      }
      if (sub === '/details') {
        const details = { ...d.doc, isOpen: d.isOpen };
        if (faults.boxesPredecessor && details['pav:previousVersion'])
          details['pav:previousVersion'] = { id: details['pav:previousVersion'] };
        return reply(200, details, { ETag: tag(d.revision) });
      }
      if (sub === '/references') {
        const referrers = [...fields.values()].filter(f => f.ref === id);
        if (caller === 'owner') {
          return reply(200, {
            totalCount: referrers.length,
            restrictedCount: 0,
            references: referrers.map(f => ({ '@id': f.doc['@id'], resourceType: 'field', 'schema:name': f.doc['schema:name'] })),
          });
        }
        return reply(200, { totalCount: referrers.length, restrictedCount: referrers.length, references: [] });
      }
      if (sub === '/publication') {
        if (caller !== 'owner') return reply(403, {});
        if (d.doc['bibo:status'] === 'bibo:published') return reply(400, { errorReasonKey: 'alreadyPublished' });
        if (!header('If-Match')) return reply(428, {});
        if (header('If-Match') !== tag(d.revision)) return reply(412, {});
        d.doc = { ...d.doc, 'bibo:status': 'bibo:published', 'pav:version': JSON.parse(body).newVersion };
        d.revision++;
        return reply(200, d.doc, { ETag: tag(d.revision) });
      }
      if (method === 'GET') {
        // An exact read names one published revision of this identity; anything else is not found.
        const selectors = searchParams.getAll('exact_version');
        if (selectors.length && !faults.ignoresExactVersion && (selectors.length !== 1
            || selectors[0] !== d.doc['pav:version'] || d.doc['bibo:status'] !== 'bibo:published')) {
          return reply(404, { errorKey: 'valueConstraintNotFound' });
        }
        if (searchParams.get('format') === 'json' && !(faults.exactIgnoresFormat && selectors.length)) {
          const etag = `"${d.revision}-json"`;
          if (header('If-None-Match') === etag) return reply(304, null, { ETag: etag });
          return reply(200, { 'schema:name': d.doc['schema:name'] }, { ETag: etag });
        }
        if (header('If-None-Match') === tag(d.revision)) return reply(304, null, { ETag: tag(d.revision) });
        if (header('Accept') === YAML) return reply(200, yamlOf(d.doc), { ETag: tag(d.revision) });
        return reply(200, d.doc, { ETag: tag(d.revision) });
      }
      if (caller !== 'owner') return reply(403, {});
      if (method === 'PATCH') {
        if (header('If-Match') !== tag(d.revision)) return reply(412, {});
        const patch = JSON.parse(body);
        if (typeof patch.isOpen === 'boolean') d.isOpen = patch.isOpen;
        d.revision++;
        return reply(200, { ...d.doc, isOpen: d.isOpen }, { ETag: tag(d.revision) });
      }
      if (method === 'PUT') {
        if (d.doc['bibo:status'] === 'bibo:published') return reply(400, {});
        if (!header('If-Match')) return reply(428, {});
        if (header('If-Match') !== tag(d.revision)) return reply(412, {});
        d.doc = { ...JSON.parse(body), '@id': id, 'bibo:status': d.doc['bibo:status'], 'pav:version': d.doc['pav:version'] };
        d.revision++;
        return reply(200, d.doc, { ETag: tag(d.revision) });
      }
      if (method === 'DELETE') {
        if (header('If-Match') !== tag(d.revision)) return reply(412, {});
        if ([...fields.values()].some(f => f.ref === id)) return reply(409, { message: 'The value constraint is still referenced' });
        definitions.delete(id);
        return reply(204);
      }
    }

    if (pathname === '/template-fields' && method === 'POST') {
      if (caller !== 'owner') return reply(403, {});
      const ref = { id: nested(body, 'id'), version: nested(body, 'version') };
      const d = definitions.get(ref.id);
      if (!d || d.doc['bibo:status'] !== 'bibo:published' || d.doc['pav:version'] !== ref.version) {
        const draft = d?.doc['bibo:status'] === 'bibo:draft';
        if (faults.writesOnRefusal) fields.set('unexpected', { doc: { '@id': 'unexpected' }, folder: searchParams.get('folder_id') });
        return reply(faults.wrongStatus ? 409 : 400, { errorKey: 'invalidData',
          errorReasonKey: faults.wrongReason ? 'unrelated' : draft ? 'not-published' : 'version-mismatch',
          parameters: { path: draft ? '/constraint/id' : '/constraint/version' } });
      }
      const id = `https://repo.test/template-fields/${++next}`;
      const { datatype, ...rules } = d.doc._valueConstraints;
      const doc = { '@id': id, 'schema:name': yamlScalar(body, 'name'), _valueConstraintRef: ref, _valueConstraints: rules };
      fields.set(id, { doc, folder: searchParams.get('folder_id'), ref: ref.id, revision: 1 });
      return reply(201, doc, { ETag: tag(1) });
    }
    if ((match = /^\/template-fields\/([^/]+)$/.exec(pathname))) {
      const id = decodeURIComponent(match[1]);
      if (!fields.has(id)) return reply(404, {});
      const f = fields.get(id);
      if (method === 'GET') return reply(200, f.doc, { ETag: tag(f.revision) });
      if (method === 'PUT') {
        if (header('If-Match') !== tag(f.revision)) return reply(412, {});
        const nextDoc = JSON.parse(body);
        const detach = searchParams.get('detach_bindings') === 'true';
        if (!nextDoc._valueConstraintRef && f.ref && !detach) return reply(409, {});
        if (faults.staleProjection && nextDoc._valueConstraintRef?.id !== f.ref) nextDoc._valueConstraints = f.doc._valueConstraints;
        if (faults.movesBoth && nextDoc._valueConstraintRef) {
          for (const other of fields.values()) if (other !== f && other.ref === f.ref) other.ref = nextDoc._valueConstraintRef.id;
        }
        f.doc = nextDoc;
        f.ref = nextDoc._valueConstraintRef?.id;
        f.revision++;
        return reply(200, f.doc, { ETag: tag(f.revision) });
      }
      if (method === 'DELETE') { fields.delete(id); return reply(204); }
    }
    throw new Error(`Unexpected request: ${method} ${decodeURIComponent(pathname)}`);
  };
  return { fetchImpl, requests, definitions, fields };
}

test('the standard value-constraint cases pass against a default write-enabled stack and match their inventory', async t => {
  const stack = enabledStack();
  const result = await exercise(t, stack.fetchImpl,
      STANDARD_ORDER.map(name => [name,
        () => valueConstraintCases(name, { ...standardContext, folderId: `https://repo.test/folders/${name}` }, {})]));
  assert.deepEqual(result.failures, []);
  assert.equal(result.failed, 0, JSON.stringify(result.checks.filter(c => c.status === 'failed')));
  assert.equal(result.skipped, 0);
  assert.deepEqual(result.teardownFailures, []);
  for (const name of STANDARD_ORDER) {
    const expected = expectedPairs('./expected-checks.json', name, SECTIONS.standard[name]);
    assert.ok(expected.length > 0, `${name} has value-constraint entries in the standard inventory`);
    assert.deepEqual(pairsOf(result.bySuite[name]), expected, name);
  }
  assert.equal(stack.definitions.size, 0, 'teardown removed every definition');
  assert.equal(stack.fields.size, 0, 'teardown removed every field');
});

test('the enabled cases pass against a write-enabled deployment, match their inventory and leave nothing behind', async t => {
  const stack = enabledStack();
  const result = await exercise(t, stack.fetchImpl, ENABLED_ORDER.map(name => [name,
    () => enabledCases[name]({ user1, user2, homeFolderId: HOME, folderId: `https://repo.test/folders/${name}` })]));
  assert.deepEqual(result.failures, []);
  assert.equal(result.failed, 0, JSON.stringify(result.checks.filter(c => c.status === 'failed')));
  assert.equal(result.skipped, 0);
  assert.deepEqual(result.teardownFailures, []);
  for (const name of ENABLED_ORDER) {
    assert.deepEqual(pairsOf(result.bySuite[name]),
        expectedPairs('./value-constraint-checks.json', name, SECTIONS.enabled[name]), name);
  }
  assert.equal(stack.definitions.size, 0, 'teardown removed every definition');
  assert.equal(stack.fields.size, 0, 'teardown removed every field');
});

test('a bound definition that a deployment deletes anyway fails the deletion case', async t => {
  const stack = enabledStack();
  const permissive = async (url, options) => {
    const { pathname } = new URL(url);
    if (options.method === 'DELETE' && pathname.startsWith('/value-constraints/')) {
      stack.fields.clear();
    }
    return stack.fetchImpl(url, options);
  };
  const result = await exercise(t, permissive, [['deletion',
    () => enabledCases.deletion({ user1, user2, homeFolderId: HOME, folderId: 'https://repo.test/folders/deletion' })]]);
  assert.ok(result.checks.some(c => c.name === 'value constraint: deleting a bound definition is refused' && c.status === 'failed'));
});

test('a stale write that a deployment accepts fails the conditional-write case', async t => {
  const stack = enabledStack();
  const lax = async (url, options) => {
    const { pathname } = new URL(url);
    const id = decodeURIComponent(pathname.split('/').at(-1));
    const d = stack.definitions.get(id);
    if (options.method === 'PUT' && d && options.headers?.['If-Match']) {
      options = { ...options, headers: { ...options.headers, 'If-Match': `"${d.revision}"` } };
    }
    return stack.fetchImpl(url, options);
  };
  const result = await exercise(t, lax, [['artifacts',
    () => enabledCases.artifacts({ user1, user2, homeFolderId: HOME, folderId: 'https://repo.test/folders/artifacts' })]]);
  assert.ok(result.checks.some(c => c.name === 'value constraint: a replace naming a stale revision is refused' && c.status === 'failed'));
});

test('a viewer who may write fails the denied-write case', async t => {
  const stack = enabledStack();
  const leaky = async (url, options) => {
    if (options.method === 'PUT' && !url.includes('/permissions') && options.headers?.Authorization === STRANGER_HEADER) {
      return reply(200, {});
    }
    return stack.fetchImpl(url, options);
  };
  const result = await exercise(t, leaky, [['sharing',
    () => enabledCases.sharing({ user1, user2, homeFolderId: HOME, folderId: 'https://repo.test/folders/sharing' })]]);
  const failed = result.checks.filter(c => c.status === 'failed').map(c => c.name);
  assert.ok(failed.includes('value constraint: the second user cannot replace it'));
  assert.ok(failed.includes('value constraint: the viewer cannot write it'));
});

// Each defect the value-constraint audit found, restored in the stand-in, fails the case written for it.
for (const [fault, suiteName, failing] of [
  ['staleProjection', 'versioning', ['value constraint: the bound field rebinds to the successor revision']],
  ['movesBoth', 'versioning', ['value constraint: the bound field rebinds to the successor revision']],
  ['wrongStatus', 'versioning', ['value constraint: a field bound to a draft is refused']],
  ['wrongReason', 'versioning', ['value constraint: a field bound to a version nobody published is refused']],
  ['writesOnRefusal', 'versioning', ['value constraint: a field bound to a version nobody published is refused']],
  ['ignoresExactVersion', 'versioning', ['value constraint: an exact read of an unpublished revision answers 404',
    'value constraint: an exact read of any other selector answers 404 without disclosing the definition']],
  ['exactIgnoresFormat', 'versioning', ['value constraint: a conditional exact read of the unchanged revision answers 304']],
  ['boxesPredecessor', 'versioning', ['value constraint: the draft reads back as the successor of its source']],
  ['refusesDraftId', 'versioning', ['value constraint: a successor draft is created under the supplied draftId']],
  ['validatesWithoutReferences', 'artifacts', ['value constraint: and validation refuses it as the create does']],
  ['parametersBeforeOpenness', 'sharing', [
    'value constraint: an anonymous expansion of a closed definition answers 401 whatever its parameters',
    'value constraint: OpenView refuses to expand a closed definition whatever its parameters']],
]) {
  test(`a deployment with the ${fault} defect fails the ${suiteName} case written for it`, async t => {
    const stack = enabledStack({ [fault]: true });
    const result = await exercise(t, stack.fetchImpl, [[suiteName,
      () => enabledCases[suiteName]({ user1, user2, homeFolderId: HOME, folderId: `https://repo.test/folders/${suiteName}` })]]);
    const failed = result.checks.filter(c => c.status === 'failed').map(c => c.name);
    for (const name of failing) assert.ok(failed.includes(name), `${fault} did not fail "${name}"`);
    assert.deepEqual(result.teardownFailures, []);
  });
}

test('a successor created under a supplied draftId is torn down before its source', async t => {
  const stack = enabledStack();
  const deletions = [];
  const recording = async (url, options) => {
    if (options.method === 'DELETE') deletions.push(stack.definitions.get(decodeURIComponent(new URL(url).pathname.split('/').at(-1)))?.doc);
    return stack.fetchImpl(url, options);
  };
  const result = await exercise(t, recording, [['versioning',
    () => enabledCases.versioning({ user1, user2, homeFolderId: HOME, folderId: 'https://repo.test/folders/versioning' })]]);
  assert.equal(result.failed, 0, JSON.stringify(result.checks.filter(c => c.status === 'failed')));
  // The stand-in numbers the identities it mints; only a supplied draftId ends in a UUID.
  const supplied = deletions.findIndex(doc => /\/value-constraints\/[0-9a-f-]{36}$/.test(doc?.['@id'] ?? ''));
  const source = deletions.findIndex(doc => doc && doc['@id'] === deletions[supplied]?.['pav:previousVersion']);
  assert.ok(supplied >= 0 && source > supplied, 'the successor is deleted before the definition it was drafted from');
  assert.equal(stack.definitions.size, 0);
});

// ── inventories ────────────────────────────────────────────────────────────

test('each standard suite ends with its value-constraint identities', () => {
  const ids = inventory('./expected-checks.json');
  for (const name of STANDARD_ORDER) {
    const block = ids.filter(([suite]) => suite === name);
    const sections = SECTIONS.standard[name];
    const count = block.filter(([, section]) => sections.includes(section)).length;
    assert.ok(count > 0, name);
    assert.ok(block.slice(-count).every(([, section]) => sections.includes(section)),
        `${name}: the value-constraint identities are the last of the suite`);
    assert.equal(new Set(block.slice(-count).map(id => id.join(SEPARATOR))).size, count, `${name}: no repeated identity`);
  }
});

test('the journey inventory runs the preflight, every enabled suite in order, then the postflight', () => {
  const ids = inventory('./value-constraint-checks.json');
  assert.deepEqual(ids[0], ['runner', 'runner: clean-stack preflight', 'the stack starts with no leftovers from an earlier REST run']);
  assert.deepEqual(ids.at(-1), ['runner', 'runner: clean-stack postflight', 'the run leaves no stamped folders or definitions behind']);
  const suites = ids.slice(1, -1).map(([suite]) => suite);
  assert.deepEqual([...new Set(suites)], ENABLED_ORDER);
  assert.deepEqual(suites, [...suites].sort((a, b) => ENABLED_ORDER.indexOf(a) - ENABLED_ORDER.indexOf(b)));
  const sections = { ...SECTIONS.enabled,
    artifacts: [...SECTIONS.enabled.artifacts, 'artifacts: Boolean answers', 'artifacts: duration and temporal profiles'] };
  for (const [suite, section] of ids.slice(1, -1)) assert.ok(sections[suite].includes(section), section);
});

test('each standard suite calls its value-constraint cases before it returns', () => {
  for (const name of STANDARD_ORDER) {
    const source = readFileSync(new URL(`./suites/${name}.mjs`, import.meta.url), 'utf8');
    assert.match(source, /import \{ valueConstraintCases \} from '\.\.\/value-constraints\.mjs';/, name);
    assert.match(source, /await valueConstraintCases\(name, \{[^}]*\}\);\s*\n\s*return [^;]+;\s*\n\}/, name);
  }
});

// ── the guard ──────────────────────────────────────────────────────────────

test('only the exact value 1 enables the journey', () => {
  assert.equal(journeyEnabled({ [JOURNEY_SWITCH]: '1' }), true);
  for (const value of [undefined, '', '0', 'true', 'yes', ' 1', '1 ', 'on']) {
    assert.equal(journeyEnabled({ [JOURNEY_SWITCH]: value }), false, String(value));
  }
  assert.equal(journeyEnabled(undefined), false);
});

test('Keycloak is addressed as the harness addresses it', () => {
  assert.equal(keycloakBase({}), 'http://127.0.0.1:8080');
  assert.equal(keycloakBase({ CEDAR_KEYCLOAK_HOST: 'localhost', CEDAR_KEYCLOAK_HTTP_PORT: '9080' }), 'http://localhost:9080');
  assert.equal(keycloakBase({ CEDAR_KEYCLOAK_BASE: 'https://auth.metadatacenter.orgx' }), 'https://auth.metadatacenter.orgx');
});

test('only loopback names and local .orgx names count as local', () => {
  for (const host of ['localhost', '127.0.0.1', '::1', 'resource.metadatacenter.orgx', 'a.orgx']) {
    assert.equal(isLocalName(host), true, host);
  }
  for (const host of ['example.com', 'orgx', '.orgx', 'resource.orgx.example.com', '127.0.0.1.nip.io', '10.0.0.5',
    '127.0.0.2', '0.0.0.0', 'localhost.example.com']) {
    assert.equal(isLocalName(host), false, host);
  }
  assert.equal(hostnameOf('http://[::1]:8080'), '::1');
  assert.throws(() => hostnameOf('ftp://localhost'), /http or https/);
  assert.throws(() => hostnameOf('https://user:secret@localhost'), /credentials/);
  assert.equal(isLoopbackAddress({ family: 4, address: '127.0.0.1' }), true);
  assert.equal(isLoopbackAddress({ family: 'IPv4', address: '127.1.2.3' }), true);
  assert.equal(isLoopbackAddress({ family: 6, address: '::1' }), true);
  assert.equal(isLoopbackAddress({ family: 6, address: '::ffff:127.0.0.1' }), false);
  assert.equal(isLoopbackAddress({ family: 4, address: '10.0.0.5' }), false);
});

test('the host check resolves only local names and requires loopback answers alone', async () => {
  const looked = [];
  const answers = {
    'resource.metadatacenter.orgx': [{ family: 4, address: '127.0.0.1' }],
    'user.metadatacenter.orgx': [{ family: 4, address: '127.0.0.1' }, { family: 6, address: '::1' }],
    localhost: [{ family: 4, address: '127.0.0.1' }],
    'mixed.orgx': [{ family: 4, address: '127.0.0.1' }, { family: 4, address: '192.168.1.4' }],
    'remote.orgx': [{ family: 4, address: '10.0.0.5' }],
    'empty.orgx': [],
  };
  const lookup = async host => {
    looked.push(host);
    if (!(host in answers)) throw new Error('ENOTFOUND');
    return answers[host];
  };
  await assertLocalHosts([['resource server', 'https://resource.metadatacenter.orgx'],
    ['user server', 'https://user.metadatacenter.orgx'], ['Keycloak', 'http://localhost:8080']], { lookup });
  for (const [address, message] of [
    ['https://mixed.orgx', /does not resolve only to loopback/],
    ['https://remote.orgx', /does not resolve only to loopback/],
    ['https://empty.orgx', /does not resolve only to loopback/],
    ['https://missing.orgx', /does not resolve;/],
    ['https://user:secret@localhost', /not a usable http or https address/],
    ['not a url', /not a usable http or https address/],
  ]) {
    await assert.rejects(assertLocalHosts([['resource server', address]], { lookup }), message, address);
  }
  looked.length = 0;
  await assert.rejects(assertLocalHosts([['resource server', 'https://resource.example.com']], { lookup }),
      /resource server is not a loopback or local \.orgx address/);
  assert.deepEqual(looked, [], 'a name outside the local domain is refused before it is resolved');
  await assert.rejects(assertLocalHosts([['resource server', 'https://resource.example.com']], { lookup }),
      error => !error.message.includes('example.com'), 'a refusal does not repeat the address');
});

test('the YAML scalar reader finds top-level keys only and unquotes them', () => {
  const text = 'type: value-constraint\nname: "Quoted name"\nconstraint:\n  id: nested\nstatus: draft\n';
  assert.equal(yamlScalar(text, 'type'), 'value-constraint');
  assert.equal(yamlScalar(text, 'name'), 'Quoted name');
  assert.equal(yamlScalar(text, 'status'), 'draft');
  assert.equal(yamlScalar(text, 'id'), undefined);
  assert.equal(yamlScalar(undefined, 'type'), undefined);
});

// ── the isolated runner ────────────────────────────────────────────────────

const RUNNER = fileURLToPath(new URL('./value-constraint-journey.mjs', import.meta.url));
// Any request ends the child with 98, so a refusal that comes too late fails the test.
const GUARD = 'data:text/javascript,' + encodeURIComponent('globalThis.fetch = () => process.exit(98);');

function runJourney(environment, args = []) {
  const directory = mkdtempSync(join(tmpdir(), 'cedar-value-constraint-journey-'));
  const report = join(directory, 'report.json');
  const before = readFileSync(new URL('./value-constraint-checks.json', import.meta.url), 'utf8');
  const childEnv = { ...process.env, ...environment };
  for (const [key, value] of Object.entries(childEnv)) if (value === undefined) delete childEnv[key];
  try {
    const result = spawnSync(process.execPath, ['--import', GUARD, RUNNER, ...args, `--report=${report}`],
        { cwd: directory, env: childEnv, encoding: 'utf8', timeout: 10000 });
    return { ...result, reported: existsSync(report),
      inventoryUnchanged: readFileSync(new URL('./value-constraint-checks.json', import.meta.url), 'utf8') === before };
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
}

test('the journey refuses to run unless the switch is exactly 1, before any request', () => {
  for (const value of [undefined, '0', 'true']) {
    const result = runJourney({ [JOURNEY_SWITCH]: value }, ['--update-inventory']);
    assert.ifError(result.error);
    assert.equal(result.status, 2, result.stderr);
    assert.match(result.stderr, /not enabled; set CEDAR_VALUE_CONSTRAINT_JOURNEY=1/);
    assert.equal(result.reported, false);
    assert.equal(result.inventoryUnchanged, true);
  }
});

test('the journey refuses a non-local stack before any request or lookup', () => {
  for (const [variable, label] of [['CEDAR_RESOURCE_BASE', 'resource server'], ['CEDAR_USER_BASE', 'user server'],
    ['CEDAR_KEYCLOAK_BASE', 'Keycloak']]) {
    // Literal loopback addresses, so the local entries resolve without consulting any resolver.
    const environment = {
      [JOURNEY_SWITCH]: '1',
      CEDAR_RESOURCE_BASE: 'http://127.0.0.1:9007',
      CEDAR_USER_BASE: 'http://127.0.0.1:9005',
      CEDAR_KEYCLOAK_BASE: 'http://127.0.0.1:8080',
      [variable]: 'https://cedar.example.com',
    };
    const result = runJourney(environment);
    assert.ifError(result.error);
    assert.equal(result.status, 2, result.stderr);
    assert.match(result.stderr, new RegExp(`${label} is not a loopback or local \\.orgx address; refusing to run`));
    assert.doesNotMatch(result.stderr, /example\.com/);
    assert.equal(result.reported, false);
  }
});

test('the journey takes no suite names, so it cannot run part of its inventory', () => {
  const result = runJourney({ [JOURNEY_SWITCH]: '1' }, ['sharing']);
  assert.equal(result.status, 2, result.stderr);
  assert.match(result.stderr, /unknown argument\(s\) sharing/);
  assert.equal(result.reported, false);
});
