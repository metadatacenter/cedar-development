// Freeze-on-publish: publishing a template pins every served controlled-term constraint to its
// current vocabulary version, across all four constraint kinds (ontology, branch, class, value set).
//
// This is the one behavior that spans the whole versioning stack — the artifact-library freeze walk,
// the resource-server publish hook + terminology-backed resolver, and the terminology server's
// current release lookups by source, class and value set — and none of it was covered at the REST
// layer. It also guards a real cross-service failure mode: a stale validation-library in the artifact
// server silently dropped the injected `version` field on the publish PUT, which no test caught.
//
// A failed lookup must preserve the entire draft, even when earlier lookups succeeded.
import { isDeepStrictEqual } from 'node:util';
import { suite, check, checkStatus, skip, call, artifact, cleanup, enc, RUN, TERMINOLOGY } from '../lib.mjs';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

export const name = 'freeze';

const FIXTURE = path.join(path.dirname(fileURLToPath(import.meta.url)), '..', '..', 'fixtures', 'freeze-template.json');

/** The terminology triple for a resolve-current path, or null when it 404s / is not served locally. */
async function resolveCurrent(auth, query) {
  const res = await call(auth, 'GET', `/versions/current?${query}`, undefined, { base: TERMINOLOGY });
  if (res.status === 404) return null;
  if (res.status !== 200) throw new Error(`Cannot resolve ${query}: HTTP ${res.status}`);
  if (typeof res.body?.id !== 'string' || !res.body.id.trim()) {
    throw new Error(`Cannot resolve ${query}: no version id in the HTTP 200 response`);
  }
  return res.body;
}

/** Every controlled-term entry in a template, flattened: its kind, a key, and the pinned version id. */
function constraints(node, out = []) {
  if (node && typeof node === 'object') {
    const vc = node._valueConstraints;
    if (vc) {
      for (const kind of ['ontologies', 'branches', 'classes', 'valueSets']) {
        for (const e of vc[kind] || []) {
          out.push({ kind, key: e.acronym || e.vsCollection || e.uri, versionId: e.version?.id ?? null });
        }
      }
    }
    for (const k of Object.keys(node)) constraints(node[k], out);
  }
  return out;
}

export async function run({ user1, folderId }) {
  const auth = user1.auth;
  suite('freeze: publishing pins every served controlled-term constraint to its current version');

  // The positive publication needs both fixture releases to be available locally.
  const issva = await resolveCurrent(auth, 'source_acronym=ISSVA');
  const epa = await resolveCurrent(auth, 'collection=EPA-PFAS&source_system=epa');
  if (!issva || !epa) {
    const reason = `the local terminology store does not serve ISSVA/EPA-PFAS (ISSVA: ${!!issva}, EPA-PFAS: ${!!epa})`;
    for (const what of [
      'a template constrained to ISSVA (ontology/branch/class) and EPA-PFAS is created',
      'it publishes (the injected version fields pass validation)',
      'the ISSVA ontology constraint is pinned to ISSVA\'s current version',
      'the ISSVA branch constraint is pinned (resolved by acronym)',
      'the ISSVA class constraints are pinned to the selected source after exact IRI lookup',
      'the EPA-PFAS value-set constraint is pinned to the collection\'s current version',
      'an unserved value-set constraint is left unpinned',
      'an unavailable collection blocks publication and preserves the complete draft',
      'a known ISSVA class cannot be pinned under an unavailable source and publication preserves the draft',
      'a class absent from the selected ISSVA release blocks publication and preserves the draft',
    ]) skip(what, reason);
    return;
  }

  const unavailable = JSON.parse(fs.readFileSync(FIXTURE, 'utf8'));
  const template = structuredClone(unavailable);
  const field = template.properties['Ontology Value Field']._valueConstraints;
  field.valueSets = field.valueSets.filter(entry => entry.vsCollection !== 'ZZVS');
  template['schema:name'] = `Freeze ${RUN}`;
  const created = await call(auth, 'POST', `/templates?folder_id=${enc(folderId)}`, template);
  if (!checkStatus(created, 201, 'a template constrained to ISSVA (ontology/branch/class) and EPA-PFAS is created')) {
    return;
  }
  const pid = created.body['@id'];
  cleanup('template', `/templates/${enc(pid)}`, template['schema:name']);

  const published = await call(auth, 'PATCH', publicationPath(pid), { newVersion: '1.0.0' }, { headers: { 'If-Match': '*' } });
  if (!checkStatus(published, [200, 201], 'it publishes (the injected version fields pass validation)')) {
    return;
  }

  // Read the stored content from the artifact server — the source of truth for what was frozen in.
  const stored = await artifact(auth, 'GET', `/templates/${enc(pid)}`);
  const entries = constraints(stored.body);
  const of = kind => entries.filter(e => e.kind === kind);

  // Every served entry is pinned to the correct current triple, one per constraint kind.
  check(of('ontologies').some(e => e.key === 'ISSVA' && e.versionId === issva.id),
      'the ISSVA ontology constraint is pinned to ISSVA\'s current version', JSON.stringify(of('ontologies')));
  check(of('branches').length > 0 && of('branches').every(e => e.versionId === issva.id),
      'the ISSVA branch constraint is pinned (resolved by acronym)', JSON.stringify(of('branches')));
  const selected = template.properties['Classes Value Field']._valueConstraints.classes;
  check(selected.length > 0 && of('classes').length === selected.length
      && selected.every(c => of('classes').some(e => e.key === c.uri && e.versionId === issva.id)),
      'the ISSVA class constraints are pinned to the selected source after exact IRI lookup', JSON.stringify(of('classes')));
  check(of('valueSets').some(e => e.key === 'EPA-PFAS' && e.versionId === epa.id),
      'the EPA-PFAS value-set constraint is pinned to the collection\'s current version', JSON.stringify(of('valueSets')));

  await checkRefused(auth, folderId, unavailable, 'collection',
      'an unavailable collection blocks publication and preserves the complete draft');

  // Keep a real class IRI whose namespace resolves to ISSVA, but select another source.
  // A term-only resolver would silently pin ISSVA here.
  const foreign = structuredClone(template);
  foreign.properties['Classes Value Field']._valueConstraints.classes[0].source = 'ZZNOCLASS';
  await checkRefused(auth, folderId, foreign, 'source',
      'a known ISSVA class cannot be pinned under an unavailable source and publication preserves the draft');

  // An acronym-only resolver would issue a valid ISSVA release ID for this missing class.
  const missing = structuredClone(template);
  missing.properties['Classes Value Field']._valueConstraints.classes[0].uri =
      'http://purl.bioontology.org/ontology/ISSVA/ISSVA_CEDAR_MISSING';
  await checkRefused(auth, folderId, missing, 'class',
      'a class absent from the selected ISSVA release blocks publication and preserves the draft');
}

async function checkRefused(auth, folderId, unavailable, reason, name) {
  unavailable['schema:name'] = `Freeze refused ${reason} ${RUN}`;
  const draft = await call(auth, 'POST', `/templates?folder_id=${enc(folderId)}`, unavailable);
  if (draft.status !== 201 || !draft.body?.['@id']) throw new Error(`Cannot create refusal fixture: HTTP ${draft.status}`);
  const id = draft.body['@id'];
  const at = `/templates/${enc(id)}`;
  cleanup('template', at, unavailable['schema:name']);
  const before = await artifact(auth, 'GET', at);
  const refusal = await call(auth, 'PATCH', publicationPath(id), { newVersion: '1.0.0' }, { headers: { 'If-Match': '*' } });
  const after = await artifact(auth, 'GET', at);
  if (reason === 'collection') {
    const unserved = constraints(after.body).find(e => e.kind === 'valueSets' && e.key === 'ZZVS');
    check(!!unserved && unserved.versionId === null,
        'an unserved value-set constraint is left unpinned', JSON.stringify(unserved));
  }
  check(refusal.status === 503 && refusal.body?.errorKey === 'pinnedVersionUnavailable'
      && before.status === 200 && after.status === 200 && before.body?.['bibo:status'] === 'bibo:draft'
      && isDeepStrictEqual(before.body, after.body), name,
      `publish HTTP ${refusal.status}, error ${refusal.body?.errorKey}, reads ${before.status}/${after.status}`);
}

function publicationPath(id) {
  const parts = String(id).split('/');
  return '/' + parts.at(-2) + '/' + encodeURIComponent(parts.at(-1)) + '/publication';
}
