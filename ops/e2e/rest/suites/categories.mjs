// Categories: the classification tree, and attaching artifacts to it. Twelve routes, none of which
// had REST coverage.
import { suite, check, checkStatus, call, mutate, cleanup, artifactBody, enc, RUN, permissions, everybodyGroup, poll } from '../lib.mjs';

export const name = 'categories';

export async function run({ user1, user2, admin, folderId }) {
  const auth = user1.auth;
  suite('categories: the tree');

  const root = await call(auth, 'GET', '/categories/root');
  if (!checkStatus(root, 200, 'the root category is readable')) return {};
  const rootId = root.body?.['@id'];
  check(!!rootId, 'the root category has an identifier', `body was ${(root.text ?? '').slice(0, 150)}`);

  checkStatus(await call(auth, 'GET', '/categories'), 200, 'the category list is readable');
  checkStatus(await call(auth, 'GET', '/categories/tree'), 200, 'the category tree is readable');

  // Any authenticated user may read a category: it is a shared vocabulary, not private data. Pinned
  // because it is the opposite of every other resource kind, and asserted through a second user so it
  // is a claim about the endpoint rather than about ownership.
  checkStatus(await call(user2.auth, 'GET', '/categories/root'), 200,
      'a second user may also read the root — categories are a shared vocabulary');

  suite('categories: who may extend the vocabulary');

  // A normal user may read the tree but not add to it: creating under the root needs write access to
  // the root, which only an administrator has. That is consistent with a category being shared
  // vocabulary rather than personal data, and it is the reason the rest of this suite runs as the
  // administrator.
  const asUser = await call(auth, 'POST', '/categories', {
    'schema:name': `Should not be created ${RUN}`,
    'schema:description': 'attempt by a normal user',
    parentCategoryId: rootId,
    'schema:identifier': `rest-suites-denied-${RUN}`,
  });
  if (asUser.status === 201) {
    cleanup('category', `/categories/${enc(asUser.body['@id'])}`, 'unexpectedly created');
    check(false, 'a normal user cannot create a category under the root',
        'the category was created instead of refused');
  } else {
    check(asUser.status === 403, 'a normal user cannot create a category under the root',
        `expected 403, got ${asUser.status}`);
  }

  // The category tree is writable only by an administrator, so the rest of this suite needs the admin
  // key. Its absence is a setup failure, not a silent skip: without it the write surface goes unverified.
  if (!check(!!admin, 'the administrator key is configured, so the category write surface can be exercised',
      'CEDAR_ADMIN_USER_API_KEY is unset; the admin-gated category tests cannot run')) {
    return { rootId };
  }
  const adm = admin.auth;

  suite('categories: create, read, update, delete (as administrator)');

  const label = `Category ${RUN}`;
  const made = await call(adm, 'POST', '/categories', {
    'schema:name': label,
    'schema:description': 'Created by the REST suites',
    parentCategoryId: rootId,
    'schema:identifier': `rest-suites-${RUN}`,
  });
  if (!checkStatus(made, 201, 'category created')) return { rootId };
  const id = made.body['@id'];
  const at = `/categories/${enc(id)}`;
  cleanup('category', at, label, adm);

  const duplicate = await call(adm, 'POST', '/categories', {
    'schema:name': label,
    'schema:description': 'Duplicate create must be rejected',
    parentCategoryId: rootId,
    'schema:identifier': `rest-suites-duplicate-${RUN}`,
  });
  checkStatus(duplicate, 409, 'creating a duplicate sibling category is a conflict');
  check(!duplicate.headers?.get('etag'), 'the duplicate conflict does not claim a newly-created ETag',
      `conflict returned ETag ${duplicate.headers?.get('etag')}`);

  const got = await call(adm, 'GET', at);
  checkStatus(got, 200, 'category read back');
  check(got.body?.['schema:name'] === label, 'the category carries the name it was given',
      `name was "${got.body?.['schema:name']}"`);

  // Any Viewer may read the access report. Only a Manager or the owner may change direct grants.
  checkStatus(await call(adm, 'GET', `${at}/permissions`), 200,
      'the owner can read the category ACL');
  checkStatus(await call(auth, 'GET', `${at}/permissions`), 200,
      'a Viewer can read the category ACL');

  const renamed = `${label} renamed`;
  const put = await mutate(adm, 'PUT', at,
      { 'schema:name': renamed, 'schema:description': 'renamed by the REST suites' });
  if (checkStatus(put, 200, 'category renamed')) {
    const after = await call(adm, 'GET', at);
    check(after.body?.['schema:name'] === renamed, 'the rename is visible on a fresh read',
        `name was "${after.body?.['schema:name']}"`);
  }

  // A child, so the tree has depth and the parent cannot be deleted out from under it.
  const childLabel = `${label} child`;
  const child = await call(adm, 'POST', '/categories', {
    'schema:name': childLabel,
    'schema:description': 'Created by the REST suites',
    parentCategoryId: id,
    'schema:identifier': `rest-suites-child-${RUN}`,
  });
  let childId;
  if (checkStatus(child, 201, 'nested category created')) {
    childId = child.body['@id'];
    cleanup('category', `/categories/${enc(childId)}`, childLabel, adm);
    const tree = await call(adm, 'GET', '/categories/tree');
    check(JSON.stringify(tree.body ?? {}).includes(childLabel),
        'the child appears in the tree', 'the tree did not mention it');
  }

  suite('categories: attaching artifacts, and the grant it needs');

  const artLabel = `Categorised Template ${RUN}`;
  const art = await call(auth, 'POST', `/templates?folder_id=${enc(folderId)}`,
      artifactBody('template', artLabel));
  if (checkStatus(art, 201, 'template created to categorise')) {
    const artId = art.body['@id'];
    cleanup('template', `/templates/${enc(artId)}`, artLabel);

    // Classifying your own artifact under a category needs a grant on the category, not merely on
    // the artifact. With an administrator-owned vocabulary, the user needs the Classifier role on
    // the category before the category picker can apply it.
    const before = await call(auth, 'POST', '/command/attach-categories',
        { artifactId: artId, categoryIds: [id] });
    check(before.status === 403,
        'a user cannot attach a category they have no grant on, even to their own artifact',
        `expected 403, got ${before.status}`);

    // Classifier supplies attachCategory and detachCategory without category editing authority.
    const grant = await mutate(adm, 'PUT', `${at}/permissions`, {
      userPermissions: [{ user: { '@id': user1.profile['@id'] }, role: 'classifier' }],
      groupPermissions: [],
    });
    checkStatus(grant, 200, 'the administrator grants Classifier on the category');

    const attach = await call(auth, 'POST', '/command/attach-categories',
        { artifactId: artId, categoryIds: [id] });
    let attachedReport;
    if (checkStatus(attach, [200, 201, 204], 'with Classifier granted, the user can categorise their artifact')) {
      const report = await call(auth, 'GET', `/templates/${enc(artId)}/report`);
      attachedReport = JSON.stringify(report.body ?? {});
      check(attachedReport.includes(id),
          'the artifact report names the attached category',
          'the report did not mention it');
    }

    // Attaching an already-attached category is refused with 409 Conflict.
    const again = await call(auth, 'POST', '/command/attach-categories',
        { artifactId: artId, categoryIds: [id] });
    checkStatus(again, 409, 'attaching the same category twice is refused with 409');
    check(again.body?.errorKey === 'categoryHierarchyConflict',
        'the duplicate refusal reports categoryHierarchyConflict',
        `errorKey was ${again.body?.errorKey}`);

    // Attaching a more specific descendant replaces its already-attached ancestor automatically,
    // and then attempting to re-attach the ancestor is refused with 409 Conflict.
    if (childId) {
      const replace = await call(auth, 'POST', '/command/attach-categories',
          { artifactId: artId, categoryIds: [childId] });
      if (checkStatus(replace, [200, 201, 204], 'attaching a subcategory replaces its attached ancestor')) {
        const report = await call(auth, 'GET', `/templates/${enc(artId)}/report`);
        const attachedLeaves = (report.body?.categories ?? []).map(p => p.at(-1)?.['@id']);
        check(attachedLeaves.includes(childId) && !attachedLeaves.includes(id),
            'the report carries only the subcategory after auto-replacement',
            `attached leaves were ${JSON.stringify(attachedLeaves)}`);
      }
      const ancestorAttempt = await call(auth, 'POST', '/command/attach-categories',
          { artifactId: artId, categoryIds: [id] });
      checkStatus(ancestorAttempt, 409, 'attaching an ancestor of an already-attached category is refused with 409');
      check(ancestorAttempt.body?.errorKey === 'categoryHierarchyConflict',
          'the ancestor conflict reports categoryHierarchyConflict',
          `errorKey was ${ancestorAttempt.body?.errorKey}`);
    }

    const detachTarget = childId ?? id;
    const detach = await call(auth, 'POST', '/command/detach-categories',
        { artifactId: artId, categoryIds: [detachTarget] });
    if (checkStatus(detach, [200, 201, 204], 'and can detach it again')) {
      const report = await call(auth, 'GET', `/templates/${enc(artId)}/report`);
      check(report.status === 200 && !JSON.stringify(report.body ?? {}).includes(detachTarget),
          'the report no longer names it',
          report.status === 200 ? 'the report still mentions the category' : `the report answered ${report.status}`);
    }

    // A batch containing both a category and its child is refused with 400 Bad Request.
    if (childId) {
      const overlapBatch = await call(auth, 'POST', '/command/attach-categories',
          { artifactId: artId, categoryIds: [id, childId] });
      checkStatus(overlapBatch, 400, 'a batch containing both a category and its subcategory is refused with 400');
      check(overlapBatch.body?.errorKey === 'categoryHierarchyConflict',
          'the overlapping batch reports categoryHierarchyConflict',
          `errorKey was ${overlapBatch.body?.errorKey}`);
    }

    // Two independent categories (a sibling and the child) can be attached in a single batch.
    const siblingLabel = `${label} sibling`;
    const sibling = await call(adm, 'POST', '/categories', {
      'schema:name': siblingLabel,
      'schema:description': 'Independent sibling for multi-category test',
      parentCategoryId: rootId,
      'schema:identifier': `rest-suites-sibling-${RUN}`,
    });
    let siblingId;
    if (checkStatus(sibling, 201, 'independent sibling category created')) {
      siblingId = sibling.body['@id'];
      cleanup('category', `/categories/${enc(siblingId)}`, siblingLabel, adm);
      checkStatus(await mutate(adm, 'PUT', `/categories/${enc(siblingId)}/permissions`, {
        userPermissions: [{ user: { '@id': user1.profile['@id'] }, role: 'classifier' }],
        groupPermissions: [],
      }), 200, 'Classifier granted on sibling category');
    }
    const several = [childId ?? id, siblingId].filter(Boolean);
    if (checkStatus(await call(auth, 'POST', '/command/attach-categories',
        { artifactId: artId, categoryIds: several }), [200, 201, 204],
    'several independent categories can be attached at once')) {
      const report = await call(auth, 'GET', `/templates/${enc(artId)}/report`);
      const attachedLeaves = (report.body?.categories ?? []).map(p => p.at(-1)?.['@id']);
      check(report.status === 200 && several.length === 2 && several.every(c => attachedLeaves.includes(c)),
          'and the report names each of them',
          `attached leaves were ${JSON.stringify(attachedLeaves)}`);
    }

    // Grouping-only categories (attachable: false) refuse attachment, and retiring an in-use category
    // blocks new attachments while leaving existing attachments intact and detachable.
    const groupingLabel = `${label} grouping`;
    const grouping = await call(adm, 'POST', '/categories', {
      'schema:name': groupingLabel,
      'schema:description': 'Non-attachable container',
      parentCategoryId: rootId,
      attachable: false,
      'schema:identifier': `rest-suites-grouping-${RUN}`,
    });
    if (checkStatus(grouping, 201, 'grouping-only category created with attachable: false')) {
      const groupingId = grouping.body['@id'];
      cleanup('category', `/categories/${enc(groupingId)}`, groupingLabel, adm);
      check(grouping.body?.attachable === false, 'the grouping category reports attachable: false',
          `attachable was ${grouping.body?.attachable}`);
      const refuseGroup = await call(adm, 'POST', '/command/attach-categories',
          { artifactId: artId, categoryIds: [groupingId] });
      checkStatus(refuseGroup, 400, 'a grouping-only category cannot be attached even by an administrator');
      check(refuseGroup.body?.errorKey === 'categoryNotAttachable',
          'the refusal reports categoryNotAttachable',
          `errorKey was ${refuseGroup.body?.errorKey}`);
    }
    if (siblingId) {
      const retired = await mutate(adm, 'PATCH', `/categories/${enc(siblingId)}`, { attachable: false }, { contentType: 'application/merge-patch+json' });
      checkStatus(retired, 200, 'an in-use category can be retired via PATCH attachable: false');
      check(retired.body?.attachable === false, 'the retired category reports attachable: false',
          `attachable was ${retired.body?.attachable}`);
      const secondArt = await call(auth, 'POST', `/templates?folder_id=${enc(folderId)}`,
          artifactBody('template', `Retired Target ${RUN}`));
      if (checkStatus(secondArt, 201, 'second template created to verify retired refusal')) {
        const secondId = secondArt.body['@id'];
        cleanup('template', `/templates/${enc(secondId)}`, `Retired Target ${RUN}`);
        const refuseRetired = await call(auth, 'POST', '/command/attach-categories',
            { artifactId: secondId, categoryIds: [siblingId] });
        checkStatus(refuseRetired, 400, 'a retired category cannot be attached to new artifacts');
        check(refuseRetired.body?.errorKey === 'categoryNotAttachable',
            'the retired refusal reports categoryNotAttachable',
            `errorKey was ${refuseRetired.body?.errorKey}`);
      }
      checkStatus(await call(auth, 'POST', '/command/detach-categories',
          { artifactId: artId, categoryIds: [siblingId] }), 200,
          'an already-attached retired category can still be detached');
    }
  }

  suite('categories: open categories, and what the tree says a reader may do');

  // Classifier for Everyone opens one category, and what is beneath it, to every user. The root
  // cannot be opened, since that would open every category at once.
  const inTree = (node, wanted) => node?.['@id'] === wanted ? node
    : (node?.children ?? []).map(child => inTree(child, wanted)).find(Boolean);
  const mayAttach = async (as, wanted) => {
    const tree = await call(as, 'GET', '/categories/tree');
    return inTree(tree.body, wanted)?.currentUserPermissions?.capabilities?.includes('attachCategory');
  };
  const everyone = await everybodyGroup(auth);
  const forEveryone = role => ({ userPermissions: [], groupPermissions: [{ group: { '@id': everyone['@id'] }, role }] });
  checkStatus(await mutate(adm, 'PUT', `/categories/${enc(rootId)}/permissions`, forEveryone('classifier')), 400,
      'the root category cannot be opened to everyone');
  const theirs = await call(user2.auth, 'POST', `/templates?folder_id=${enc(user2.profile.homeFolderId)}`,
      artifactBody('template', `Openly Categorised ${RUN}`));
  if (childId && checkStatus(theirs, 201, 'a second user creates a template to categorise')) {
    const theirId = theirs.body['@id'];
    cleanup('template', `/templates/${enc(theirId)}`, `Openly Categorised ${RUN}`, user2.auth);
    const tag = target => call(user2.auth, 'POST', '/command/attach-categories',
        { artifactId: target, categoryIds: [childId] });
    check(await mayAttach(user2.auth, childId) === false, 'the tree says a second user may not attach the category',
        'the tree offered it, or omitted the rights');
    checkStatus(await tag(theirId), 403, 'and attaching it is refused');
    if (checkStatus(await mutate(adm, 'PUT', `${at}/permissions`, {
      userPermissions: [{ user: { '@id': user1.profile['@id'] }, role: 'classifier' }],
      groupPermissions: forEveryone('classifier').groupPermissions,
    }), 200, 'the administrator opens the category to everyone')) {
      check(await mayAttach(user2.auth, childId) === true, 'the tree now says they may attach the category beneath it',
          'the tree did not offer it');
      checkStatus(await tag(theirId), 200, 'and they can attach it to their own template');
      if (art.status === 201)
        checkStatus(await tag(art.body['@id']), 403, 'but not to a template they may not edit');

      // A copy is a new artifact that its owner classifies afresh. A draft continues the one published.
      const copyLabel = `Openly Categorised ${RUN} copy`;
      const copied = await call(user2.auth, 'POST', '/command/copy-artifact-to-folder',
          { '@id': theirId, targetFolderId: user2.profile.homeFolderId, nameTemplate: copyLabel });
      if (checkStatus(copied, [200, 201], 'the categorised template is copied')) {
        const copyId = copied.body['@id'];
        cleanup('template', `/templates/${enc(copyId)}`, copyLabel, user2.auth);
        const report = await call(user2.auth, 'GET', `/templates/${enc(copyId)}/report`);
        check(report.status === 200 && (report.body?.categories ?? []).length === 0, 'the copy has no category',
            `the report answered ${report.status} with ${JSON.stringify(report.body?.categories)}`);
      }

      const published = await call(user2.auth, 'PATCH', publicationPath(theirId), { newVersion: '1.0.0' },
          { headers: { 'If-Match': '*' } });
      if (checkStatus(published, [200, 201], 'the categorised template is published')) {
        const drafted = await call(user2.auth, 'POST', '/command/create-draft-artifact',
            { '@id': theirId, folderId: user2.profile.homeFolderId, newVersion: '1.0.1', propagateSharing: false });
        if (checkStatus(drafted, [200, 201], 'and a draft of its next version is created')) {
          const draftId = drafted.body['@id'];
          cleanup('template', `/templates/${enc(draftId)}`, `Openly Categorised ${RUN} draft`, user2.auth);
          const report = await call(user2.auth, 'GET', `/templates/${enc(draftId)}/report`);
          check((report.body?.categories ?? []).some(path => path.at(-1)?.['@id'] === childId),
              'the draft keeps the category of the published version', `its categories were ${JSON.stringify(report.body?.categories)}`);
        }
      }
    }
  }

  suite('categories: sharing and category filters intersect');
  if (art.status === 201) {
    const artId = art.body['@id'];
    const everybody = await everybodyGroup(auth);
    for (const sharing of ['shared-with-me', 'shared-with-everybody']) {
      const grants = sharing === 'shared-with-me' ? {users: [[user2.profile['@id'], 'viewer']]}
        : {groups: [[everybody['@id'], 'viewer']]};
      checkStatus(await mutate(auth, 'PUT', `/templates/${enc(artId)}/permissions`, permissions(user1.profile['@id'], grants)),
          200, `${sharing}: share the categorized artifact`);
      const query = `category_id=${enc(id)}&sharing=${sharing}&resource_types=template&limit=1`;
      const indexed = await poll(async () => {
        const result = await call(user2.auth, 'GET', `/search?${query}&q=*`);
        return {done: result.status === 200 && result.body?.totalCount === 1 && result.body?.resources?.[0]?.['@id'] === artId};
      });
      check(indexed.done, `${sharing}: the category and sharing projection converges`, 'the isolated artifact was not indexed');
      for (const endpoint of ['/search', '/search-deep']) {
        for (const q of ['', '&q=*']) {
          const result = await call(user2.auth, 'GET', `${endpoint}?${query}${q}`);
          check(result.status === 200 && result.body?.totalCount === 1 && result.body?.resources?.length === 1
              && result.body.resources[0]['@id'] === artId,
              `${endpoint} ${sharing} ${q || 'without q'} returns only the requested category`,
              `status ${result.status}, count ${result.body?.totalCount}`);
          const missing = await call(user2.auth, 'GET', `${endpoint}?${query.replace(enc(id), enc(id + '-missing'))}${q}`);
          check(missing.status === 200 && missing.body?.totalCount === 0 && missing.body?.resources?.length === 0,
              `${endpoint} ${sharing} ${q || 'without q'} returns zero for a missing category`,
              `status ${missing.status}, count ${missing.body?.totalCount}`);
        }
      }
    }
  }

  suite('categories: the contents of a folder narrow to a category');

  // The listing answers from the graph, so it needs no wait for the index. The folder is this suite's
  // own, and holds one artifact in the category, one in the category beneath it, one in neither, and
  // a folder, which no category can hold.
  const listed = await call(auth, 'POST', '/folders', {
    folderId, 'schema:name': `Categorised contents ${RUN}`, 'schema:description': 'Created by the REST suites',
  });
  if (childId && checkStatus(listed, 201, 'a folder is created to list')) {
    const listedId = listed.body['@id'];
    cleanup('folder', `/folders/${enc(listedId)}`, `Categorised contents ${RUN}`);
    const make = async (kind, collection, suffix, category) => {
      const title = `${suffix} ${RUN}`;
      const made = kind === 'folder'
        ? await call(auth, 'POST', '/folders', { folderId: listedId, 'schema:name': title, 'schema:description': 'inner' })
        : await call(auth, 'POST', `/${collection}?folder_id=${enc(listedId)}`, artifactBody(kind, title));
      checkStatus(made, 201, `${suffix} is created in it`);
      const madeId = made.body?.['@id'];
      if (madeId) cleanup(kind, `/${collection}/${enc(madeId)}`, title);
      if (category) checkStatus(await call(auth, 'POST', '/command/attach-categories',
          { artifactId: madeId, categoryIds: [category] }), 200, `${suffix} is categorised`);
      return madeId;
    };
    const inside = await make('template', 'templates', 'In the category', id);
    const beneath = await make('field', 'template-fields', 'Beneath the category', childId);
    const outside = await make('template', 'templates', 'In no category');
    const inner = await make('folder', 'folders', 'Inner folder');
    const same = (page, ids, total = ids.length) => page.status === 200 && page.body?.totalCount === total
        && JSON.stringify((page.body.resources ?? []).map(r => r['@id']).sort()) === JSON.stringify([...ids].sort());
    const seen = page => `status ${page.status}, count ${page.body?.totalCount}, ${page.body?.resources?.length} listed`;
    for (const endpoint of ['contents', 'contents-extract']) {
      const list = query => call(auth, 'GET', `/folders/${enc(listedId)}/${endpoint}${query}`);
      const expect = async (query, ids, what) => {
        const page = await list(query);
        check(same(page, ids), `${endpoint}: ${what}`, seen(page));
      };
      await expect('', [inside, beneath, outside, inner], 'without a category it lists everything');
      await expect(`?category_id=${enc(id)}`, [inside, beneath], 'a category lists what is in it and beneath it, and no folder');
      await expect(`?category_id=${enc(childId)}`, [beneath], 'the category beneath lists only its own');
      await expect(`?category_id=${enc(id)}&resource_types=template`, [inside], 'a category and a type narrow it together');
      await expect(`?category_id=${enc(id)}&resource_types=folder`, [], 'a category lists no folder, even when folders are asked for');
      await expect(`?category_id=${enc(id + '-missing')}`, [], 'an unknown category lists nothing');
      checkStatus(await list('?category_id=%20'), 400, `${endpoint}: a blank category is refused`);
      const first = await list(`?category_id=${enc(id)}&limit=1`);
      const next = first.body?.paging?.next ? new URL(first.body.paging.next) : undefined;
      check(next?.searchParams.get('category_id') === id, `${endpoint}: the link to the next page keeps the category`,
          `it was ${next}`);
      const second = next && await list(next.search);
      check(!!second && first.body.totalCount === 2 && second.body?.totalCount === 2
          && same({ status: second.status, body: { totalCount: 2, resources: [...first.body.resources, ...(second.body.resources ?? [])] } },
              [inside, beneath]), `${endpoint}: and the two pages hold both artifacts`, second ? seen(second) : 'no second page');
    }
    const special = await call(auth, 'GET', `/search?mode=special-folders&category_id=${enc(id)}`);
    check(same(special, []), 'the special folders of a category are none', seen(special));
  }

  suite('categories: the rules');

  checkStatus(await call(auth, 'GET',
      `/categories/${enc('https://repo.metadatacenter.orgx/categories/00000000-0000-0000-0000-000000000000')}`),
      404, 'an unknown category answers 404');

  // A second user may read the vocabulary but must not extend or alter someone else's branch. The
  // capability check runs before the precondition, so the refusal is 403 with or without If-Match.
  const intrude = await mutate(auth, 'PUT', at,
      { 'schema:name': 'Renamed by an intruder', 'schema:description': 'nope' });
  checkStatus(intrude, 403, 'a normal user cannot rename an administrator\'s category');
  const stillNamed = await call(adm, 'GET', at);
  check(stillNamed.body?.['schema:name'] === renamed, 'and the refusal changed nothing',
      `name is now "${stillNamed.body?.['schema:name']}"`);

  suite('categories: ownership moves only at its owner\'s word');

  // Only the current owner may give a category away. The first user holds Classifier on it, which
  // lets them attach it and nothing more. The administrator then hands it to the first user, who
  // hands it back, so the category ends owned as it began and teardown deletes it as before.
  const ownerOf = async () => (await call(adm, 'GET', `${at}/permissions`)).body?.owner?.['@id'];
  const administrator = await ownerOf();
  const transfer = (as, newOwnerId) => mutate(as, 'PATCH', `${at}/permissions`,
      { newOwnerId }, { etagPath: `${at}/permissions`, etagAuth: adm });
  if (check(typeof administrator === 'string', 'the category\'s owner is read', 'its permissions name no owner')) {
    checkStatus(await transfer(auth, user1.profile['@id']), 403, 'a classifier cannot take ownership of it');
    check(await ownerOf() === administrator, 'and the refusal left the owner as it was',
        `the owner is now ${await ownerOf()}`);
    if (checkStatus(await transfer(adm, user1.profile['@id']), 200, 'the owner transfers it to the first user')) {
      check(await ownerOf() === user1.profile['@id'], 'and the first user now owns it',
          `the owner is ${await ownerOf()}`);
      checkStatus(await transfer(user2.auth, user2.profile['@id']), 403,
          'a user with no role on it cannot take it either');
      checkStatus(await transfer(auth, administrator), 200, 'the new owner transfers it back');
      check(await ownerOf() === administrator, 'and the administrator owns it again',
          `the owner is ${await ownerOf()}`);
    }
  }

  return { rootId, categoryId: id };
}

function publicationPath(id) {
  const parts = String(id).split('/');
  return '/' + parts.at(-2) + '/' + encodeURIComponent(parts.at(-1)) + '/publication';
}
