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

// ── a stack whose deployment leaves definition writes off ──────────────────

function defaultOffStack({ acceptCreates = false } = {}) {
  const requests = [];
  let stray;
  let strayDeleted = false;
  const fetchImpl = async (url, options) => {
    const { pathname } = new URL(url);
    const path = decodeURIComponent(pathname);
    const auth = options.headers?.Authorization;
    requests.push(`${options.method} ${path}`);
    if (pathname === '/value-constraints' || pathname.startsWith('/value-constraints/')) {
      if (!auth) return reply(401, { errorKey: 'notAuthorized' });
      if (stray && path === `/value-constraints/${stray}`) {
        if (strayDeleted) return reply(404, {});
        if (options.method === 'DELETE') { strayDeleted = true; return reply(204); }
        return reply(200, { '@id': stray }, { ETag: '"1"' });
      }
      if (options.method === 'GET') return reply(404, { errorKey: 'valueConstraintNotFound' });
      if (options.method === 'POST' && acceptCreates) {
        stray = 'https://repo.test/value-constraints/stray';
        return reply(201, { '@id': stray }, { ETag: '"1"' });
      }
      if (options.method === 'PATCH') return reply(404, {});
      if (options.method === 'DELETE') return reply(404, { errorKey: 'artifactNotFound' });
      return reply(403, { errorKey: options.method === 'POST' ? 'valueConstraintNotCreated' : 'valueConstraintNotUpdated',
        message: 'Value-constraint definition writes are disabled on this deployment; nothing was written' });
    }
    if (pathname === '/template-fields' && options.method === 'POST') return reply(400, { errorKey: 'invalidData' });
    if (/^\/folders\/[^/]+\/contents$/.test(pathname)) return reply(200, { resources: [] });
    throw new Error(`Unexpected request: ${options.method} ${path}`);
  };
  return { fetchImpl, requests };
}

const standardContext = { user1, user2, homeFolderId: HOME, folderId: 'https://repo.test/folders/suite' };

test('the default-off cases pass against a default deployment and execute exactly their inventory entries', async t => {
  const stack = defaultOffStack();
  const result = await exercise(t, stack.fetchImpl,
      STANDARD_ORDER.map(name => [name, () => valueConstraintCases(name, standardContext, {})]));
  assert.deepEqual(result.failures, []);
  assert.equal(result.failed, 0, JSON.stringify(result.checks.filter(c => c.status === 'failed')));
  assert.equal(result.skipped, 0);
  assert.deepEqual(result.teardownFailures, []);
  for (const name of STANDARD_ORDER) {
    const expected = expectedPairs('./expected-checks.json', name, SECTIONS.standard[name]);
    assert.ok(expected.length > 0, `${name} has value-constraint entries in the standard inventory`);
    assert.deepEqual(pairsOf(result.bySuite[name]), expected, name);
  }
  assert.ok(!stack.requests.some(r => /^(POST|PUT|PATCH|DELETE) /.test(r) && r.includes('/folders/')),
      'the default-off cases never change a folder');
});

test('a missing revision cannot pass deletion smoke by reporting the disabled write switch', async t => {
  const stack = defaultOffStack();
  const result = await exercise(t, (url, options) => {
    if (options.method === 'DELETE' && new Headers(options.headers).has('authorization')) {
      return reply(403, { errorKey: 'valueConstraintNotDeleted', errorReasonKey: 'definitionWritesDisabled' });
    }
    return stack.fetchImpl(url, options);
  }, [['deletion', () => valueConstraintCases('deletion', standardContext, {})]]);
  assert.deepEqual(result.failures, []);
  assert.deepEqual(result.checks.map(c => c.status), ['passed', 'failed', 'passed']);
});

test('a deployment that stores a definition fails the default-off cases, and teardown removes it', async t => {
  const stack = defaultOffStack({ acceptCreates: true });
  const result = await exercise(t, stack.fetchImpl, [['artifacts', () => valueConstraintCases('artifacts', standardContext, {})]]);
  assert.ok(result.failed >= 2, 'the create and its refusal reason both fail');
  assert.deepEqual(result.teardownFailures, []);
  assert.ok(stack.requests.includes('DELETE /value-constraints/https://repo.test/value-constraints/stray'),
      'the stored definition was registered and deleted');
});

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

function enabledStack() {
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

  const fetchImpl = async (url, options) => {
    const { pathname, searchParams } = new URL(url);
    const { method, body } = options;
    const header = name => options.headers?.[name];
    const caller = who[header('Authorization')];
    requests.push(`${method} ${decodeURIComponent(pathname)}`);
    if (!caller) return reply(401, { errorKey: 'notAuthorized' });
    let match;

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

    if (pathname === '/value-constraints' && method === 'POST') {
      const folder = searchParams.get('folder_id') ?? '';
      if (caller !== 'owner' || !folder.startsWith('https://repo.test/folders/')) return reply(403, {});
      if (yamlScalar(body, 'type') !== 'value-constraint' || /^name: \[/m.test(body)) {
        return reply(400, { errorReasonKey: 'unreadableYaml' });
      }
      const id = `https://repo.test/value-constraints/${++next}`;
      const doc = { '@id': id, 'schema:name': yamlScalar(body, 'name'), 'schema:description': yamlScalar(body, 'description'),
        'bibo:status': 'bibo:draft', 'pav:version': '0.0.1' };
      definitions.set(id, { doc, revision: 1, folder, viewers: new Set(), aclRevision: 1 });
      return reply(201, doc, { ETag: tag(1) });
    }

    if ((match = /^\/value-constraints\/([^/]+)(\/permissions|\/versions|\/publication)?$/.exec(pathname))) {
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
      if (sub === '/versions') return caller === 'owner' ? reply(200, { resources: [d.doc], totalCount: 1 }) : reply(403, {});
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
        if (header('If-None-Match') === tag(d.revision)) return reply(304, null, { ETag: tag(d.revision) });
        if (header('Accept') === YAML) return reply(200, yamlOf(d.doc), { ETag: tag(d.revision) });
        return reply(200, d.doc, { ETag: tag(d.revision) });
      }
      if (caller !== 'owner') return reply(403, {});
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
        return reply(400, { errorKey: 'invalidData' });
      }
      const id = `https://repo.test/template-fields/${++next}`;
      const doc = { '@id': id, 'schema:name': yamlScalar(body, 'name'), _valueConstraintRef: ref, _valueConstraints: { maxLength: 16 } };
      fields.set(id, { doc, folder: searchParams.get('folder_id'), ref: ref.id });
      return reply(201, doc, { ETag: tag(1) });
    }
    if ((match = /^\/template-fields\/([^/]+)$/.exec(pathname))) {
      const id = decodeURIComponent(match[1]);
      if (!fields.has(id)) return reply(404, {});
      if (method === 'GET') return reply(200, fields.get(id).doc, { ETag: tag(1) });
      if (method === 'DELETE') { fields.delete(id); return reply(204); }
    }
    throw new Error(`Unexpected request: ${method} ${decodeURIComponent(pathname)}`);
  };
  return { fetchImpl, requests, definitions, fields };
}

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

// ── inventories ────────────────────────────────────────────────────────────

test('each standard suite ends with its default-off value-constraint identities', () => {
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
  for (const [suite, section] of ids) {
    if (section.includes('value constraint') && section.includes('definition writes are off')) {
      assert.ok(SECTIONS.standard[suite]?.includes(section), `${suite} / ${section} is a known section`);
    }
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
  const standard = new Set(inventory('./expected-checks.json').map(id => id.join(SEPARATOR)));
  assert.ok(ids.slice(1, -1).every(id => !standard.has(id.join(SEPARATOR))),
      'no journey identity is also a standard identity');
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
