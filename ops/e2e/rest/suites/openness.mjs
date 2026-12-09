// Openness: OpenView preserves public URLs and resource's /open path owns the anonymous decision.
//
// This is not sharing with everybody. Sharing with everybody widens a grant to every account and still
// demands a credential; making an artifact open lets an anonymous caller read its JSON. The normal
// authenticated resource routes remain distinct from /open: an open artifact stays unreadable
// anonymously on those normal routes, and a
// shared-with-everybody artifact stays unreadable anonymously anywhere.
//
// Check both the access decision and the body, including compatibility through the extra HTTP hop.
import { suite, check, checkStatus, call, mutate, cleanup, artifactBody, enc, RUN, KINDS, OPENVIEW } from '../lib.mjs';

export const name = 'openness';

export async function run({ user1, user2, folderId }) {
  const auth = user1.auth;

  /** The OpenView server, with no credential of any kind. */
  const anonymously = (path) => call(null, 'GET', path, undefined, { base: OPENVIEW });
  // Visibility lives in the resource graph, not in the artifact document. Read the graph
  // representation immediately before the patch and condition the change on that revision.
  const setOpen = async (at, isOpen, etagPath) => {
    const current = await call(auth, 'GET', etagPath);
    const etag = current.headers?.get('etag');
    if (!etag) return current;
    return call(auth, 'PATCH', at, { isOpen }, {
      headers: { 'If-Match': etag },
    });
  };

  suite('openness: an open artifact is readable without logging in');

  // A folder of its own, so making things open here cannot widen anything the other suites rely on.
  const holderName = `Openness ${RUN}`;
  const holder = await call(auth, 'POST', '/folders',
      { folderId, 'schema:name': holderName, 'schema:description': 'Created by the REST suites' });
  if (!checkStatus(holder, 201, 'a folder is created to hold the open artifacts')) return {};
  const holderId = holder.body['@id'];
  cleanup('folder', `/folders/${enc(holderId)}`, holderName);

  // Every artifact kind, because each has its own OpenView route and they can drift apart. Templates
  // come first in KINDS, which matters: an instance has to be based on one that exists.
  let firstTemplateId;
  for (const { kind, path } of KINDS) {
    const label = `Open ${kind} ${RUN}`;
    const extra = kind === 'instance' && firstTemplateId ? { 'schema:isBasedOn': firstTemplateId } : {};
    const post = await call(auth, 'POST', `${path}?folder_id=${enc(holderId)}`, artifactBody(kind, label, extra));
    if (!checkStatus(post, 201, `${kind}: created`)) continue;
    const id = post.body['@id'];
    if (kind === 'template') firstTemplateId = id;
    const at = `${path}/${enc(id)}`;
    cleanup(kind, at, label);

    const before = await anonymously(at);
    check(before.status === 401, `${kind}: not open, so OpenView refuses an anonymous caller`,
        `expected 401, got ${before.status}: ${(before.text ?? '').slice(0, 160)}`);
    checkStatus(await call(auth, 'GET', at, undefined, { base: OPENVIEW }), 401,
        `${kind}: owner credentials cannot broaden OpenView access`);
    checkStatus(await call(auth, 'GET', `/open${at}`), 401,
        `${kind}: owner credentials cannot broaden resource anonymous access`);

    if (!checkStatus(await setOpen(at, true, `${at}/details`), 200,
        `${kind}: made open by its owner`)) continue;

    const after = await anonymously(at);
    check(after.status === 200, `${kind}: OpenView now serves it anonymously`,
        `expected 200, got ${after.status}: ${(after.text ?? '').slice(0, 160)}`);
    const canonical = await call(null, 'GET', `/open${at}`);
    check(canonical.status === 200 && canonical.body?.['@id'] === id &&
        JSON.stringify(canonical.body) === JSON.stringify(after.body) && !('_id' in after.body),
        `${kind}: OpenView preserves resource anonymous JSON without storage fields`);
    const bare = await anonymously(`${path}/${enc(id.slice(id.lastIndexOf('/') + 1))}`);
    check(bare.status === 200 && JSON.stringify(bare.body) === JSON.stringify(after.body),
        `${kind}: bare and full OpenView identifiers return the same JSON`);
    check(after.headers?.get('cache-control') === 'no-store',
        `${kind}: OpenView does not cache independently revocable openness`);

    // The established authenticated resource route must still require a user credential.
    const direct = await call(null, 'GET', at);
    check(direct.status === 401,
        `${kind}: and the resource server still refuses the same anonymous caller`,
        `expected 401 from the resource server, got ${direct.status}`);

    if (checkStatus(await setOpen(at, false, `${at}/details`), 200,
        `${kind}: made not open again`)) {
      const closed = await anonymously(at);
      check(closed.status === 401, `${kind}: and OpenView refuses it once more`,
          `expected 401, got ${closed.status}`);
    }
  }

  suite('openness: an open folder carries its contents');

  // Openness is inherited: the server treats an artifact as open when an ancestor folder is open,
  // without the artifact itself being marked. A folder made open by accident therefore exposes
  // everything beneath it, which is worth pinning deliberately.
  const nestedName = `Openness Inherited ${RUN}`;
  const nested = await call(auth, 'POST', '/folders',
      { folderId: holderId, 'schema:name': nestedName, 'schema:description': 'Created by the REST suites' });
  if (checkStatus(nested, 201, 'a folder is created to be made open')) {
    const nestedId = nested.body['@id'];
    cleanup('folder', `/folders/${enc(nestedId)}`, nestedName);

    const label = `Inherited template ${RUN}`;
    const post = await call(auth, 'POST', `/templates?folder_id=${enc(nestedId)}`, artifactBody('template', label));
    if (checkStatus(post, 201, 'holding a template that is not itself open')) {
      const at = `/templates/${enc(post.body['@id'])}`;
      cleanup('template', at, label);

      check((await anonymously(at)).status === 401, 'which is refused anonymously to begin with',
          'it was served before anything was made open');

      if (checkStatus(await setOpen(`/folders/${enc(nestedId)}`, true, `/folders/${enc(nestedId)}`), 200,
          'the folder is made open')) {
        const inherited = await anonymously(at);
        check(inherited.status === 200,
            'and the template inside becomes readable anonymously without being marked open itself',
            `expected 200, got ${inherited.status}`);
      }

      if (checkStatus(await setOpen(`/folders/${enc(nestedId)}`, false, `/folders/${enc(nestedId)}`), 200,
          'the folder is made not open')) {
        check((await anonymously(at)).status === 401, 'and the template is refused again',
            'it stayed readable after the folder was closed');
      }
    }
  }

  suite('openness: an open folder carries a whole subtree, and lists it anonymously');

  // Two things the suite above leaves open, and they are served by different code. An artifact one
  // level down reaches `isArtifactOpenImplicitly`; a folder listing walks the path itself looking for
  // an open ancestor, so depth is where the two implementations can disagree. And reading by
  // identifier is not the whole anonymous surface: `GET /folders/{id}` on the OpenView server
  // enumerates a folder's contents, which is how an accidentally opened folder becomes browsable
  // rather than merely readable by someone who already knows an identifier.
  const branch = [];
  let parentId = holderId;
  for (const level of ['Subtree top', 'Subtree middle', 'Subtree leaf']) {
    const label = `${level} ${RUN}`;
    const made = await call(auth, 'POST', '/folders',
        { folderId: parentId, 'schema:name': label, 'schema:description': 'Created by the REST suites' });
    if (!checkStatus(made, 201, `${level.toLowerCase()} folder created`)) break;
    parentId = made.body['@id'];
    branch.push({ label, id: parentId });
    cleanup('folder', `/folders/${enc(parentId)}`, label);
  }

  if (branch.length === 3) {
    const [top, , leaf] = branch;
    const buried = `Buried template ${RUN}`;
    const post = await call(auth, 'POST', `/templates?folder_id=${enc(leaf.id)}`, artifactBody('template', buried));
    if (checkStatus(post, 201, 'a template is created two folders below the one to be opened')) {
      const at = `/templates/${enc(post.body['@id'])}`;
      cleanup('template', at, buried);
      const listing = (id) => anonymously(`/folders/${enc(id)}`);
      const names = (res) => (res.body?.resources ?? []).map(r => r.schema_name ?? r['schema:name']);

      check((await anonymously(at)).status === 401, 'the buried template is refused anonymously to begin with',
          'it was served before anything was made open');
      check((await listing(leaf.id)).status === 401, 'and its folder cannot be listed anonymously either',
          'the listing was served before anything was made open');

      if (checkStatus(await setOpen(`/folders/${enc(top.id)}`, true, `/folders/${enc(top.id)}`), 200,
          'the top of the branch is made open')) {
        check((await anonymously(at)).status === 200,
            'the template two levels below becomes readable anonymously',
            'openness reached one level but not two');

        const leafListing = await listing(leaf.id);
        if (check(leafListing.status === 200, 'the folder holding it can be listed anonymously',
            `expected 200, got ${leafListing.status}`)) {
          check(names(leafListing).includes(buried), 'and the listing names the template it holds',
              `listed ${JSON.stringify(names(leafListing))}`);
          const links = Object.values(leafListing.body?.paging ?? {}).filter(value => typeof value === 'string');
          check(links.length > 0 && links.every(link => new URL(link).origin === new URL(OPENVIEW).origin),
              'OpenView folder paging retains the public HTTPS origin', links.join(', '));
        }

        const topListing = await listing(top.id);
        if (check(topListing.status === 200, 'so can the open folder itself',
            `expected 200, got ${topListing.status}`)) {
          check(names(topListing).includes(branch[1].label), 'and it names the folder nested inside it',
              `listed ${JSON.stringify(names(topListing))}`);
        }

        // Openness travels down a path, never up it. Without this the two checks above would pass
        // just as well if opening a folder had exposed everything around it.
        check((await listing(holderId)).status === 401,
            'the folder above the open one stays refused, so openness does not travel upwards',
            'the parent of the open folder was listed anonymously');
      }

      if (checkStatus(await setOpen(`/folders/${enc(top.id)}`, false, `/folders/${enc(top.id)}`), 200,
          'the top of the branch is closed again')) {
        check((await anonymously(at)).status === 401, 'the buried template is refused once more',
            'it stayed readable after the branch was closed');
        check((await listing(leaf.id)).status === 401, 'and the listing is refused with it',
            'the folder stayed listable after the branch was closed');
      }
    }
  }

  suite('openness: who may make something open, and what the patch refuses');

  const guardedName = `Openness Guarded ${RUN}`;
  const guarded = await call(auth, 'POST', `/templates?folder_id=${enc(holderId)}`,
      artifactBody('template', guardedName));
  if (checkStatus(guarded, 201, 'a template is created to guard')) {
    const gid = guarded.body['@id'];
    const guardedAt = `/templates/${enc(gid)}`;
    const guardedDetails = `${guardedAt}/details`;
    cleanup('template', guardedAt, guardedName);

    const initial = await call(auth, 'GET', guardedDetails);
    const initialEtag = initial.headers?.get('etag');
    check(!!initialEtag, 'the artifact details representation supplies its graph ETag',
        `GET ${guardedDetails} returned ${initial.status} without an ETag`);
    checkStatus(await call(auth, 'PATCH', guardedAt, { isOpen: true }), 428,
        'the owner cannot change artifact visibility without If-Match');

    const opened = await call(auth, 'PATCH', guardedAt, { isOpen: true }, {
      headers: initialEtag ? { 'If-Match': initialEtag } : {},
    });
    if (checkStatus(opened, 200, 'the owner can open it with the current graph ETag')) {
      const openedEtag = opened.headers?.get('etag');
      check(!!openedEtag && openedEtag !== initialEtag,
          'the visibility change returns a fresh graph ETag',
          `before ${initialEtag}; after ${openedEtag}`);
      checkStatus(await call(auth, 'PATCH', guardedAt, { isOpen: false }, {
        headers: initialEtag ? { 'If-Match': initialEtag } : {},
      }), 412, 'a stale graph ETag cannot close the artifact');
      check((await anonymously(guardedAt)).status === 200,
          'the rejected stale close leaves the artifact open',
          'the stale mutation changed visibility');
      if (openedEtag) {
        checkStatus(await call(auth, 'PATCH', guardedAt, { isOpen: false }, {
          headers: { 'If-Match': openedEtag },
        }), 200, 'the fresh graph ETag closes the artifact');
        check((await anonymously(guardedAt)).status === 401,
            'and the successful close removes anonymous access',
            'the artifact stayed open after the accepted close');
      }
    }

    // Making something open is a publication decision, so it takes write access, not mere reach.
    checkStatus(await call(user2.auth, 'PATCH', guardedAt, { isOpen: true }, { headers: { 'If-Match': '*' } }), [403, 404],
        'a user with no access to the artifact cannot make it open');
    check((await anonymously(`/templates/${enc(gid)}`)).status === 401,
        'and it stayed closed', 'the refused patch made it open anyway');

    checkStatus(await call(null, 'PATCH', guardedAt, { isOpen: true }, { headers: { 'If-Match': '*' } }), 401,
        'an anonymous caller cannot make it open');
  }

  // The patch body is closed: isOpen alone, as a JSON boolean. Anything else is a malformed request,
  // refused before the If-Match is weighed, so a wildcard precondition cannot hide it.
  const refusedBodies = [
    ['with no isOpen', { note: 'no isOpen here' }],
    ['whose isOpen is not a boolean', { isOpen: 'true' }],
    ['with a property beside isOpen', { isOpen: true, '@id': 'ignored' }],
  ];
  for (const [label, at] of [['a folder', `/folders/${enc(holderId)}`],
    ['an artifact', guarded.body?.['@id'] ? `/templates/${enc(guarded.body['@id'])}` : null]]) {
    if (!at) continue;
    for (const [shape, body] of refusedBodies) {
      const res = await call(auth, 'PATCH', at, body, { headers: { 'If-Match': '*' } });
      check(res.status === 400, `the patch on ${label} refuses a body ${shape} as a bad request`,
          `expected 400, got ${res.status}: ${(res.text ?? '').slice(0, 160)}`);
    }
  }

  // The commands the patch replaced are gone rather than kept as aliases.
  for (const command of ['make-artifact-open', 'make-artifact-not-open', 'make-folder-open', 'make-folder-not-open']) {
    const res = await call(auth, 'POST', `/command/${command}`, { '@id': holderId });
    check(res.status === 404, `POST /command/${command} is gone`,
        `expected 404, got ${res.status}: ${(res.text ?? '').slice(0, 160)}`);
  }

  checkStatus(await anonymously(`/templates/${enc('https://repo.metadatacenter.orgx/templates/does-not-exist')}`),
      404, 'OpenView answers 404 for an artifact that does not exist');

  suite('openness: an Editor may not open or close what they edit');

  // Opening is a Manager's capability. An Editor may change the content but not who can read it, so
  // each change an Editor sends is refused and the stored state stays as it was, whichever way the
  // change would turn it. The owner sets each starting state.
  const editorOf = async (at, label) => {
    checkStatus(await mutate(auth, 'PUT', `${at}/permissions`, {
      owner: { '@id': user1.profile['@id'] },
      userPermissions: [{ user: { '@id': user2.profile['@id'] }, role: 'editor' }],
      groupPermissions: [],
    }), 200, `${label}: the second user is made an Editor of it`);
  };
  const targets = [];
  const editedName = `Openness Edited ${RUN}`;
  const edited = await call(auth, 'POST', `/templates?folder_id=${enc(holderId)}`, artifactBody('template', editedName));
  if (checkStatus(edited, 201, 'artifact: a template is created for an Editor')) {
    const id = edited.body['@id'];
    const at = `/templates/${enc(id)}`;
    cleanup('template', at, editedName);
    await editorOf(at, 'artifact');
    targets.push({ label: 'artifact', at, etagPath: `${at}/details`,
      isOpen: async () => (await call(auth, 'GET', `${at}/details`)).body?.isOpen });
  }
  const editedFolderName = `Openness Edited Folder ${RUN}`;
  const editedFolder = await call(auth, 'POST', '/folders',
      { folderId: holderId, 'schema:name': editedFolderName, 'schema:description': 'Created by the REST suites' });
  if (checkStatus(editedFolder, 201, 'folder: a folder is created for an Editor')) {
    const id = editedFolder.body['@id'];
    const at = `/folders/${enc(id)}`;
    cleanup('folder', at, editedFolderName);
    await editorOf(at, 'folder');
    targets.push({ label: 'folder', at, etagPath: at,
      isOpen: async () => (await call(auth, 'GET', at)).body?.isOpen });
  }
  for (const { label, at, etagPath, isOpen } of targets) {
    for (const from of [false, true]) {
      if (from) {
        checkStatus(await setOpen(at, true, etagPath), 200, `${label}: the owner opens it`);
      }
      checkStatus(await mutate(user2.auth, 'PATCH', at, { isOpen: !from }, { etagPath }), 403,
          `${label}: an Editor is refused ${from ? 'closing' : 'opening'} it`);
      const stored = await isOpen();
      check(stored === from, `${label}: and it is ${from ? 'still' : 'still not'} open`, `isOpen is ${stored}`);
    }
    checkStatus(await setOpen(at, false, etagPath), 200, `${label}: the owner closes it again`);
  }

  return {};
}
