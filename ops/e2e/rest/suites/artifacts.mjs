// CRUD for every artifact kind, through the resource server.
//
// This is the core write path of the product and had no coverage of any sort before these suites:
// a create proxies its content to the artifact server, so the per-service tests cannot follow it,
// and they only assert the rejections that fire before the proxy.
import { isDeepStrictEqual } from 'node:util';
import {
  suite, check, checkStatus, call, updateArtifact, cleanup, artifactBody, KINDS, enc, mintId, RUN, HOST, ARTIFACT_SERVER,
} from '../lib.mjs';
import { valueConstraintCases } from '../value-constraints.mjs';
import { booleanSearchCases } from '../boolean-search.mjs';

export const name = 'artifacts';

export async function run({ user1, user2, admin, folderId }) {
  suite('artifacts: create, read, update, delete per kind');
  const auth = user1.auth;
  const made = {};

  // A template first: an instance must be based on one, so the order matters.
  for (const { kind, path, versioned } of KINDS) {
    const label = `${kind} ${RUN}`;
    const extra = kind === 'instance' && made.template
        ? { 'schema:isBasedOn': made.template.id }
        : {};
    const post = await call(auth, 'POST', `${path}?folder_id=${enc(folderId)}`,
        artifactBody(kind, label, extra));
    if (!checkStatus(post, 201, `${kind}: created`)) continue;

    const id = post.body['@id'];
    const at = `${path}/${enc(id)}`;
    made[kind] = { id, at, label };
    cleanup(kind, at, label);

    // Read back, and check it is the same artifact rather than merely a 200.
    const get = await call(auth, 'GET', at);
    checkStatus(get, 200, `${kind}: read back`);
    check(get.body?.['schema:name'] === label, `${kind}: served content matches what was stored`,
        `expected "${label}", got "${get.body?.['schema:name']}"`);
    // A read naming the representation the caller holds is answered 304, as a value constraint's is.
    checkStatus(await call(auth, 'GET', at, undefined, { headers: { 'If-None-Match': get.headers.get('etag') ?? '"none"' } }),
        304, `${kind}: a conditional read of the current revision answers 304`);

    // Explicit browser-link formats must win over Accept on reads and attachments alike.
    for (const suffix of ['', '/download']) {
      const negotiated = await call(auth, 'GET', `${at}${suffix}`, undefined,
        {accept: 'application/n-quads, application/json;q=0.5'});
      checkStatus(negotiated, 200, `${kind}${suffix}: mixed Accept finds a supported representation`);
      check(negotiated.headers?.get('content-type')?.startsWith(
          kind === 'instance' ? 'application/n-quads' : 'application/json'),
        `${kind}${suffix}: mixed Accept preserves the supported preference`);
      for (const [format, media] of [['yaml', 'application/yaml'], ['jsonld', 'application/json'],
          ['json', 'application/json'], ['rdf-nquad', 'application/n-quads']]) {
        const selected = await call(auth, 'GET', `${at}${suffix}?format=${format}`, undefined,
          {accept: format === 'yaml' ? 'text/html' : 'application/yaml'});
        if (format === 'rdf-nquad' && kind !== 'instance') {
          checkStatus(selected, 406, `${kind}${suffix}: schemas without an RDF form are refused`);
          continue;
        }
        if (!checkStatus(selected, 200, `${kind}${suffix}: format=${format} overrides Accept`)) continue;
        check(selected.headers?.get('content-type')?.startsWith(media),
          `${kind}${suffix}: ${format} is labelled correctly`, selected.headers?.get('content-type'));
        if (format === 'yaml') check(selected.text.startsWith('type:'), `${kind}${suffix}: YAML is rendered`, selected.text);
        if (format === 'jsonld') check(selected.body?.['@id'] === id, `${kind}${suffix}: JSON-LD preserves identity`);
        if (format === 'json') check(!selected.body?.['@context'], `${kind}${suffix}: plain JSON omits the context`);
        if (suffix) check(!!selected.headers?.get('content-disposition')?.includes('attachment'),
          `${kind}: ${format} download is an attachment`);
      }
      checkStatus(await call(auth, 'GET', `${at}${suffix}?format=unknown`), 400,
        `${kind}${suffix}: unsupported format is refused`);
    }

    // Repo dereferences the permanent identifier through the same authorized resource read.
    const repo = { base: process.env.CEDAR_REPO_BASE ?? `https://repo.${HOST}` };
    const repoPath = `${path}/${enc(id.slice(id.lastIndexOf('/') + 1))}`;
    const resolved = await call(auth, 'GET', repoPath, undefined, repo);
    checkStatus(resolved, 200, `${kind}: repo dereferences the identifier`);
    check(JSON.stringify(resolved.body) === JSON.stringify(get.body),
        `${kind}: repo and resource return the same artifact`, 'dereferenced content differs');
    check(!!get.headers.get('etag') && resolved.headers.get('etag') === get.headers.get('etag'),
        `${kind}: repo preserves the resource ETag`, 'dereferenced ETag differs');
    checkStatus(await call(user2.auth, 'GET', repoPath, undefined, repo), 403,
        `${kind}: repo denies another user a private artifact`);
    checkStatus(await call(null, 'GET', repoPath, undefined, repo), 401,
        `${kind}: repo requires authentication`);
    checkStatus(await call(auth, 'GET', `${path}/00000000-0000-0000-0000-000000000000`, undefined, repo), 404,
        `${kind}: repo reports an unknown identifier as missing`);

    // An ordinary user key cannot bypass resource by reaching artifact's port directly.
    const direct = { base: ARTIFACT_SERVER, artifactService: false,
      headers: { 'If-Match': get.headers.get('etag') } };
    checkStatus(await call(auth, 'GET', at, undefined, direct), 401,
        `${kind}: artifact requires a service credential even from the owner`);
    checkStatus(await call(user2.auth, 'GET', at, undefined, direct), 401,
        `${kind}: artifact rejects another user's direct private read`);
    checkStatus(await call(user2.auth, 'GET', path, undefined, direct), 401,
        `${kind}: artifact rejects a direct collection listing`);
    checkStatus(await call(user2.auth, 'PUT', at, get.body, direct), 401,
        `${kind}: artifact rejects a direct private update`);
    checkStatus(await call(user2.auth, 'DELETE', at, undefined, direct), 401,
        `${kind}: artifact rejects a direct private deletion`);
    checkStatus(await call(user2.auth, 'POST', path, artifactBody(kind, label, extra), direct), 401,
        `${kind}: artifact rejects a direct create`);

    // The graph's view must agree with the artifact server's.
    const details = await call(auth, 'GET', `${at}/details`);
    checkStatus(details, 200, `${kind}: details`);
    check(details.body?.['schema:name'] === label,
        `${kind}: the graph and the artifact server agree on the name`,
        `details said "${details.body?.['schema:name']}"`);
    const current = details.body?.currentUserPermissions;
    const capabilities = new Set(current?.capabilities ?? []);
    const expectedCapabilities = new Set([
      'readResource', 'updateResource', 'deleteResource', 'manageGrants',
      'moveResource', 'manageOpenView', 'transferOwnership',
    ]);
    check(current?.role == null && current?.owner === true,
        `${kind}: ownership is represented separately from the role`,
        `authority was ${JSON.stringify({ role: current?.role, owner: current?.owner })}`);
    check(capabilities.size === expectedCapabilities.size
          && [...expectedCapabilities].every(value => capabilities.has(value)),
        `${kind}: artifact authority exposes exactly the artifact capability set`,
        `capabilities were ${JSON.stringify([...capabilities])}`);
    check(!capabilities.has('listFolderContents') && !capabilities.has('createInFolder')
          && !capabilities.has('copyIntoFolder'),
        `${kind}: artifact authority excludes folder-only capabilities`,
        `capabilities were ${JSON.stringify([...capabilities])}`);
    const actions = new Set(current?.availableActions ?? []);
    check(actions.has('copyFromResource'), `${kind}: a readable artifact is available as a copy source`,
        `available actions were ${JSON.stringify([...actions])}`);
    check(!actions.has('populate') || kind === 'template',
        `${kind}: populate is available only for templates`,
        `available actions were ${JSON.stringify([...actions])}`);

    const report = await call(auth, 'GET', `${at}/report`);
    checkStatus(report, 200, `${kind}: report`);

    // Only the schema kinds are versioned; asserting /versions on an instance would pin a 404
    // that says nothing.
    if (versioned) {
      checkStatus(await call(auth, 'GET', `${at}/versions`), 200, `${kind}: versions`);
    }

    checkStatus(await call(auth, 'GET', `${at}/permissions`), 200, `${kind}: permissions`);

    // Update. The mirror of the create rule: an update must carry the identifier a create must omit.
    const updated = artifactBody(kind, label, extra);
    updated['@id'] = id;
    updated['schema:description'] = 'Updated by the REST suites';
    const revision = get.headers.get('etag');
    check(!!revision, `${kind}: GET supplies an ETag for conditional updates`, 'ETag header was absent');

    if (kind === 'template') {
      checkStatus(await call(auth, 'PUT', at, updated), 428,
          'an update without If-Match is refused');
    }

    const put = await call(auth, 'PUT', at, updated,
        { headers: revision ? { 'If-Match': revision } : {} });
    if (checkStatus(put, 200, `${kind}: updated`)) {
      check(!!put.headers.get('etag'), `${kind}: update returns the new ETag`, 'ETag header was absent');
      const after = await call(auth, 'GET', at);
      check(after.body?.['schema:description'] === 'Updated by the REST suites',
          `${kind}: the update is visible on a fresh read`,
          `description was "${after.body?.['schema:description']}"`);

      if (kind === 'template' && revision) {
        checkStatus(await call(auth, 'PUT', at, updated, { headers: { 'If-Match': revision } }), 412,
            'a stale If-Match revision is refused');
      }
    }
  }

  suite('artifacts: verbatim repairs preserve document and displayed provenance');
  check(!!admin, 'an admin credential is available for the verbatim contract', 'missing local admin key');
  if (admin) {
    for (const { kind } of KINDS) {
      const fixture = made[kind];
      if (!fixture) continue;
      const before = await call(auth, 'GET', fixture.at);
      const candidate = structuredClone(before.body);
      candidate['pav:lastUpdatedOn'] = '2017-12-29T08:48:17.987-08:00';
      // Keep the original author: the repair runs as a different principal.
      const result = await call(admin.auth, 'PUT', `${fixture.at}?verbatim=true`, candidate,
          { headers: { 'If-Match': before.headers.get('etag') } });
      if (!checkStatus(result, 200, `${kind}: admin verbatim repair succeeds`)) continue;
      const after = await call(auth, 'GET', fixture.at);
      const details = await call(auth, 'GET', `${fixture.at}/details`);
      check(isDeepStrictEqual(after.body, candidate), `${kind}: verbatim JSON is preserved`, 'body changed');
      check(details.body?.['oslc:modifiedBy'] === candidate['oslc:modifiedBy'],
          `${kind}: displayed modifier remains the original author`, 'graph modifier was stamped');
      const second = Math.floor(Date.parse(candidate['pav:lastUpdatedOn']) / 1000);
      check(Math.floor(Date.parse(details.body?.['pav:lastUpdatedOn']) / 1000) === second
            && details.body?.lastUpdatedOnTS === second,
          `${kind}: displayed date and sort timestamp remain historical`, 'graph date was stamped');
      const listing = await call(auth, 'GET', `/search-deep?id=${enc(fixture.id)}`);
      const listed = listing.body?.resources?.find(row => row['@id'] === fixture.id);
      check(listed?.['oslc:modifiedBy'] === candidate['oslc:modifiedBy']
            && Math.floor(Date.parse(listed?.['pav:lastUpdatedOn']) / 1000) === second,
          `${kind}: listing preserves modification provenance`, 'listing differs from document');
    }
  }

  suite('artifacts: the rules a create and an update must follow');

  // A create carrying an identifier is refused, and an update without one is too. The pair is worth
  // asserting together: they are opposite requirements on the same field, which is the kind of
  // asymmetry a client gets wrong.
  const withId = artifactBody('template', `id-on-create ${RUN}`);
  withId['@id'] = 'https://repo.metadatacenter.orgx/templates/deadbeef-0000-0000-0000-000000000000';
  checkStatus(await call(auth, 'POST', `/templates?folder_id=${enc(folderId)}`, withId),
      400, 'a create carrying an identifier is refused');

  if (made.template) {
    const noId = artifactBody('template', made.template.label);
    checkStatus(await updateArtifact(auth, made.template.at, noId),
        400, 'an update without an identifier is refused');
  }

  // Nonsense in, error out — not a 500.
  const junk = await call(auth, 'POST', `/templates?folder_id=${enc(folderId)}`,
      { 'schema:name': 'not a template at all' });
  check(junk.status === 400, 'a body that is not an artifact is refused with 400',
      `expected 400, got ${junk.status} — a 500 here would mean an unhandled path`);

  // A versioned artifact created without pav:version is a client mistake — a 400, not a 500. Fields
  // are the case that regressed: the artifact server accepts a field with no version where it rejects
  // a template or element, so the field alone reached the resource server's own NonEmpty check, whose
  // 400 was then swallowed by a broad catch and reported as a 500. A field body works here precisely
  // because it is otherwise well-formed enough to be accepted that far.
  const noVersion = artifactBody('field', `no-version ${RUN}`);
  delete noVersion['pav:version'];
  const nv = await call(auth, 'POST', `/template-fields?folder_id=${enc(folderId)}`, noVersion);
  if (nv.status === 201) cleanup('field', `/template-fields/${enc(nv.body['@id'])}`, `no-version ${RUN}`);
  check(nv.status === 400, 'a versioned artifact with no pav:version is refused with 400',
      `expected 400, got ${nv.status} — a 500 here is the swallowed-status regression`);

  // An unknown identifier reads as absent rather than as an error.
  checkStatus(await call(auth, 'GET',
      `/templates/${enc('https://repo.metadatacenter.orgx/templates/00000000-0000-0000-0000-000000000000')}`),
      404, 'an unknown artifact answers 404');

  const deletedName = `Deleted Conditional PUT ${RUN}`;
  const doomed = await call(auth, 'POST', `/templates?folder_id=${enc(folderId)}`,
      artifactBody('template', deletedName));
  if (checkStatus(doomed, 201, 'a disposable template is created for delete-vs-update')) {
    const doomedId = doomed.body['@id'];
    const doomedAt = `/templates/${enc(doomedId)}`;
    const beforeDelete = await call(auth, 'GET', doomedAt);
    const deletedEtag = beforeDelete.headers?.get('etag');
    const deletedBody = beforeDelete.body;
    if (checkStatus(await call(auth, 'DELETE', doomedAt, undefined,
        { headers: deletedEtag ? { 'If-Match': deletedEtag } : {} }), 204,
    'the disposable template is deleted')) {
      for (const ifMatch of [deletedEtag, '*'].filter(Boolean)) {
        checkStatus(await call(auth, 'PUT', doomedAt, deletedBody,
            { headers: { 'If-Match': ifMatch } }), 412,
        `a conditional PUT cannot recreate the deleted template (${ifMatch})`);
      }
      checkStatus(await call(auth, 'GET', doomedAt), 404,
          'the refused stale PUTs leave the template absent');
    }
  }

  suite('artifacts: a DOI is set once, and only by someone with write access');

  // PATCH /templates/{id}/annotations sets an artifact's DOI. It needs write access, and a DOI is
  // write-once: setting the same value again is idempotent, changing it to a different value is
  // refused (doiCanNotBeAltered), and a user with no access to the artifact cannot set one at all.
  const doiName = `DOI Probe ${RUN}`;
  const forDoi = await call(auth, 'POST', `/templates?folder_id=${enc(folderId)}`, artifactBody('template', doiName));
  if (checkStatus(forDoi, 201, 'a template is created to give a DOI')) {
    const did = forDoi.body['@id'];
    cleanup('template', `/templates/${enc(did)}`, doiName);
    const doi = 'https://doi.org/10.1234/cedar-rest-suite';

    const withWildcard = { headers: { 'If-Match': '*' } };
    checkStatus(await call(auth, 'PATCH', `/templates/${enc(did)}/annotations`, { doi }, withWildcard),
        200, 'the owner sets the DOI');
    checkStatus(await call(auth, 'PATCH', `/templates/${enc(did)}/annotations`, { doi }, withWildcard),
        200, 'and setting the same DOI again is idempotent');

    const altered = await call(auth, 'PATCH', `/templates/${enc(did)}/annotations`, { doi: 'https://doi.org/10.9999/changed' }, withWildcard);
    if (checkStatus(altered, 400, 'but changing it to a different DOI is refused')) {
      check((altered.text ?? '').includes('doiCanNotBeAltered'),
          'and the body says the DOI cannot be altered',
          `body was ${(altered.text ?? '').slice(0, 200)}`);
    }

    checkStatus(await call(user2.auth, 'PATCH', `/templates/${enc(did)}/annotations`, { doi: 'https://doi.org/10.5555/outsider' }, withWildcard),
        403, 'and a user with no write access to the artifact cannot set a DOI');

    // The command was /command/annotations/doi until it took the flat name.
    checkStatus(await call(auth, 'POST', '/command/annotations/doi', { '@id': did, doi }),
        [404, 405], 'and the old /command/annotations/doi path is gone');
  }

  suite('artifacts: create under a supplied identity');

  // Workspace and Designer create by PUT, at an identity they mint and record before sending. When a
  // reply is lost, a read of that identity settles the outcome, and a repeat of the same request
  // cannot make a second artifact. The section works in a folder of its own so that its count of
  // what the folder holds is exact.
  const suppliedName = `Supplied Identities ${RUN}`;
  const supplied = await call(auth, 'POST', '/folders',
      { folderId, 'schema:name': suppliedName, 'schema:description': `Created by the REST suites (${RUN})` });
  if (checkStatus(supplied, 201, 'a folder is created for creates under a supplied identity')) {
    const suppliedId = supplied.body['@id'];
    const inFolder = `?folder_id=${enc(suppliedId)}`;
    cleanup('folder', `/folders/${enc(suppliedId)}`, suppliedName);
    const listed = async id => {
      const contents = await call(auth, 'GET', `/folders/${enc(suppliedId)}/contents?limit=50`);
      const resources = contents.body?.resources ?? [];
      return { total: resources.length, occurrences: resources.filter(r => r['@id'] === id).length };
    };
    let templateId;
    for (const { kind, path } of KINDS) {
      const collection = path.slice(1);
      const label = `supplied ${kind} ${RUN}`;
      const extra = kind === 'instance' ? { 'schema:isBasedOn': templateId } : {};
      const id = mintId(collection);
      const at = `${path}/${enc(id)}`;
      // Registered before the request: what to delete does not depend on the reply.
      cleanup(kind, at, label);
      const body = { ...artifactBody(kind, label, extra), '@id': id };
      const put = await call(auth, 'PUT', `${at}${inFolder}`, body);
      if (!checkStatus(put, 201, `${kind}: an unconditional PUT creates it under the supplied identity`)) continue;
      if (kind === 'template') templateId = id;
      check(put.body?.['@id'] === id && !!put.headers.get('etag'),
          `${kind}: the reply names that identity and carries an ETag`,
          `@id ${put.body?.['@id']}, ETag ${put.headers.get('etag')}`);
      const get = await call(auth, 'GET', at);
      checkStatus(get, 200, `${kind}: the supplied identity reads back`);
      check(get.body?.['schema:name'] === label && get.body?.['pav:createdBy'] === user1.profile['@id'],
          `${kind}: and holds what the caller stored`,
          `name "${get.body?.['schema:name']}", created by ${get.body?.['pav:createdBy']}`);

      // A repeat is what a client sends when it cannot tell whether its first attempt committed.
      checkStatus(await call(auth, 'PUT', `${at}${inFolder}`, body), [412, 428],
          `${kind}: an unconditional repeat is refused`);
      const after = await call(auth, 'GET', at);
      check(after.status === 200 && after.headers.get('etag') === get.headers.get('etag'),
          `${kind}: and the refused repeat changes nothing`,
          `${after.status}, ETag ${get.headers.get('etag')} then ${after.headers.get('etag')}`);
      const { occurrences } = await listed(id);
      check(occurrences === 1, `${kind}: the folder holds the artifact exactly once`,
          `the folder listed it ${occurrences} times`);

      checkStatus(await call(auth, 'GET', `${path}/${enc(mintId(collection))}`), 404,
          `${kind}: an identity nobody created answers 404`);

      const addressed = mintId(collection);
      const named = mintId(collection);
      cleanup(kind, `${path}/${enc(addressed)}`, `${label} (address)`);
      cleanup(kind, `${path}/${enc(named)}`, `${label} (body)`);
      checkStatus(await call(auth, 'PUT', `${path}/${enc(addressed)}${inFolder}`,
          { ...artifactBody(kind, `${label} mismatch`, extra), '@id': named }), 400,
          `${kind}: a body naming a different identity from its address is refused`);
      const stored = await Promise.all([addressed, named].map(other => call(auth, 'GET', `${path}/${enc(other)}`)));
      check(stored.every(r => r.status === 404), `${kind}: and nothing is stored under either identity`,
          `the reads answered ${stored.map(r => r.status).join(' and ')}`);
    }
    const { total } = await listed(undefined);
    check(total === KINDS.length, 'the folder holds exactly the artifacts created in it',
        `it holds ${total} resources, expected ${KINDS.length}`);
  }

  await booleanSearchCases({ user1, user2, folderId });

  // Standalone value constraints, which a default deployment refuses to write.
  await valueConstraintCases(name, { user1, user2, folderId });

  return made;
}
