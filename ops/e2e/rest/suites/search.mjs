// Search and its variants, including the paging parameters that thirty-one endpoints declare and
// almost nothing exercises.
import { suite, check, checkStatus, call, cleanup, artifactBody, enc, specialFolder, RUN } from '../lib.mjs';

export const name = 'search';

export async function run({ user1, folderId }) {
  const auth = user1.auth;
  suite('search: propagation and variants');

  // Three artifacts sharing a distinctive term, so paging has something to page over.
  const tag = `SearchProbe${RUN.replace(/[^0-9]/g, '')}`;
  const ids = [];
  for (let i = 1; i <= 3; i++) {
    const label = `${tag} ${i}`;
    const post = await call(auth, 'POST', `/templates?folder_id=${enc(folderId)}`,
        artifactBody('template', label));
    if (post.status === 201) {
      ids.push(post.body['@id']);
      cleanup('template', `/templates/${enc(post.body['@id'])}`, label);
    }
  }
  if (!check(ids.length === 3, 'three templates created to search for', `only ${ids.length} were created`)) return {};

  // Indexing is asynchronous, so poll rather than assume.
  let found = 0;
  for (let attempt = 1; attempt <= 12; attempt++) {
    const res = await call(auth, 'GET', `/search?q=${encodeURIComponent(tag)}&limit=10`);
    found = res.body?.totalCount ?? 0;
    if (found >= 3) break;
    await new Promise(r => setTimeout(r, 1500));
  }
  check(found >= 3, 'all three reach the search index', `only ${found} were indexed after ~18s`);

  // Paging. An off-by-one here would silently drop or duplicate a row in every listing.
  const page1 = await call(auth, 'GET', `/search?q=${encodeURIComponent(tag)}&limit=2&offset=0`);
  const page2 = await call(auth, 'GET', `/search?q=${encodeURIComponent(tag)}&limit=2&offset=2`);
  checkStatus(page1, 200, 'first page returns');
  checkStatus(page2, 200, 'second page returns');
  const first = (page1.body?.resources ?? []).map(r => r['@id']);
  const second = (page2.body?.resources ?? []).map(r => r['@id']);
  check(first.length === 2, 'a limit of 2 returns 2 rows', `got ${first.length}`);
  check(!first.some(id => second.includes(id)),
      'the pages do not overlap', `both pages held ${first.filter(id => second.includes(id)).join(', ')}`);
  check(page1.body?.totalCount === page2.body?.totalCount,
      'totalCount is stable across pages',
      `${page1.body?.totalCount} then ${page2.body?.totalCount}`);

  // A page past the end is empty, not an error.
  const beyond = await call(auth, 'GET', `/search?q=${encodeURIComponent(tag)}&limit=10&offset=1000`);
  checkStatus(beyond, 200, 'a page past the end still answers 200');
  check((beyond.body?.resources ?? []).length === 0, 'and returns no rows',
      `it returned ${(beyond.body?.resources ?? []).length}`);

  // Filtering by type must actually filter.
  const onlyFolders = await call(auth, 'GET', `/search?q=${encodeURIComponent(tag)}&resource_types=folder&limit=10`);
  if (checkStatus(onlyFolders, 200, 'filtering by resource_types returns')) {
    const kinds = new Set((onlyFolders.body?.resources ?? []).map(r => r.resourceType));
    check(!kinds.has('template'), 'a folder-only search returns no templates',
        `it returned ${[...kinds].join(', ')}`);
  }

  // An excessive limit is refused with 400 rather than answering an unbounded page size (a
  // denial-of-service vector) or a server fault. The paging validator caps at the configured maximum.
  const huge = await call(auth, 'GET', `/search?q=${encodeURIComponent(tag)}&limit=100000`);
  check(huge.status === 400,
      'an excessive limit is refused with 400',
      `expected 400, got ${huge.status}: ${(huge.text ?? '').slice(0, 120)}`);

  suite('search: the query modes beyond a term');

  // Search by exact id. This mode is answered from the graph, not the index, so it is immediate.
  const byId = await call(auth, 'GET', `/search?id=${enc(ids[0])}&limit=10`);
  if (checkStatus(byId, 200, 'a search by id returns')) {
    const got = (byId.body?.resources ?? []).map(r => r['@id']);
    check(got.includes(ids[0]) && !got.includes(ids[1]),
        'it returns the named resource and not the others',
        `got ${JSON.stringify(got).slice(0, 160)}`);
  }

  // mode=special-folders — the special-folders view. No CEDAR operation marks a folder special, so the
  // run marks a folder of its own in the graph; the view must then list it, and every row it returns
  // must be a folder.
  const marked = await specialFolder(auth, folderId, `Special search folder ${RUN}`);
  check(Boolean(marked.id), 'a folder of the run is marked special in the graph', marked.failed ?? marked.unconfigured);
  const special = await call(auth, 'GET', '/search?mode=special-folders&limit=100');
  if (checkStatus(special, 200, 'mode=special-folders returns')) {
    const rows = special.body?.resources ?? [];
    const kinds = new Set(rows.map(r => r.resourceType));
    check(rows.length > 0 && ![...kinds].some(k => k !== 'folder'), 'and every row it returns is a folder',
        rows.length ? `it returned ${[...kinds].join(', ')}` : 'it returned no row');
  }

  // Sorting a term search by name. The three probes sort ascending as "<tag> 1..3"; asserted by
  // comparing the returned order to its own sorted copy, so any extra matching rows do not matter.
  const sorted = await call(auth, 'GET', `/search?q=${encodeURIComponent(tag)}&sort=name&limit=20`);
  if (checkStatus(sorted, 200, 'a name-sorted term search returns')) {
    const names = (sorted.body?.resources ?? []).map(r => r['schema:name']).filter(Boolean);
    const asc = [...names].sort((a, b) => a.localeCompare(b));
    check(JSON.stringify(names) === JSON.stringify(asc), 'the results come back in ascending name order',
        `order was ${JSON.stringify(names).slice(0, 200)}`);
  }

  // is_based_on — find instances built on a given template (OpenSearch-backed, so poll until indexed).
  // Keep this fixture out of the three-template paging corpus: its asynchronous indexing must not
  // change the total halfway through the following search-deep checks.
  const instLabel = `BasedOnProbe${RUN.replace(/[^0-9]/g, '')} instance`;
  const inst = await call(auth, 'POST', `/template-instances?folder_id=${enc(folderId)}`,
      artifactBody('instance', instLabel, { 'schema:isBasedOn': ids[0] }));
  if (checkStatus(inst, 201, 'an instance on the first template is created')) {
    cleanup('instance', `/template-instances/${enc(inst.body['@id'])}`, instLabel);
    let based = null;
    for (let attempt = 1; attempt <= 12; attempt++) {
      based = await call(auth, 'GET', `/search?is_based_on=${enc(ids[0])}&limit=20`);
      const got = (based.body?.resources ?? []).map(r => r['@id']);
      if (based.status === 200 && got.includes(inst.body['@id'])) break;
      await new Promise(r => setTimeout(r, 1500));
    }
    if (checkStatus(based, 200, 'a search by is_based_on returns')) {
      const got = (based.body?.resources ?? []).map(r => r['@id']);
      check(got.includes(inst.body['@id']), 'it finds the instance built on that template',
          `got ${got.length} row(s), not including the instance`);
    }

    // Composable is_based_on + q and strict publication_status excluding instances.
    const composed = await call(auth, 'GET',
        `/search?is_based_on=${enc(ids[0])}&q=${enc(instLabel)}&folder_id=${enc(folderId)}&limit=20`);
    if (checkStatus(composed, 200, 'is_based_on composes with q and folder_id')) {
      const got = (composed.body?.resources ?? []).map(r => r['@id']);
      check(got.includes(inst.body['@id']), 'composed is_based_on finds the matching instance',
          `got ${got.length} row(s)`);
    }
    const strictDraft = await call(auth, 'GET',
        `/search?q=${enc(instLabel)}&publication_status=bibo:draft&limit=20`);
    if (checkStatus(strictDraft, 200, 'publication_status=bibo:draft returns')) {
      const got = (strictDraft.body?.resources ?? []).map(r => r['@id']);
      check(!got.includes(inst.body['@id']), 'publication_status=bibo:draft excludes unversioned instances',
          `unexpectedly returned ${inst.body['@id']}`);
    }
  }

  suite('search: V1 search filter parameters');

  // Targeted q_fields, Option A min_version/max_version, sort=version, owned_by/created_by,
  // sharing=owned-by-me, created_after, folder_id, is_open, and 400 validation refusals.
  const qf = await call(auth, 'GET', `/search?q=${enc(tag)}&q_fields=name&limit=20`);
  if (checkStatus(qf, 200, 'q_fields=name returns')) {
    check((qf.body?.totalCount ?? 0) >= 3, 'q_fields=name matches the three tagged templates',
        `totalCount was ${qf.body?.totalCount}`);
  }
  const verBound = await call(auth, 'GET',
      `/search?q=${enc(tag)}&version=all&min_version=0&max_version=0&sort=version&limit=20`);
  if (checkStatus(verBound, 200, 'Option A min_version/max_version with sort=version returns')) {
    check((verBound.body?.totalCount ?? 0) >= 3, 'min_version=0&max_version=0 matches 0.0.1 drafts',
        `totalCount was ${verBound.body?.totalCount}`);
  }
  const ownedMe = await call(auth, 'GET',
      `/search?q=${enc(tag)}&sharing=owned-by-me&owned_by=me&created_by=me&folder_id=${enc(folderId)}&is_open=false&limit=20`);
  if (checkStatus(ownedMe, 200, 'sharing=owned-by-me, owned_by, created_by, folder_id and is_open return')) {
    check((ownedMe.body?.totalCount ?? 0) >= 3, 'combined V1 ownership/folder/openness filters find the three templates',
        `totalCount was ${ownedMe.body?.totalCount}`);
  }
  const createdWin = await call(auth, 'GET',
      `/search?q=${enc(tag)}&created_after=2020-01-01T00:00:00Z&created_before=2099-01-01T00:00:00Z&limit=20`);
  if (checkStatus(createdWin, 200, 'created_after and created_before return')) {
    check((createdWin.body?.totalCount ?? 0) >= 3, 'created date window includes the three templates',
        `totalCount was ${createdWin.body?.totalCount}`);
  }
  for (const [label, qs] of [
    ['unknown q_fields', 'q_fields=bogus'],
    ['reversed version bounds', 'min_version=2&max_version=1'],
    ['non-boolean is_open', 'is_open=yes'],
    ['unknown rule_kind', 'rule_kind=bogus'],
    ['unknown category_match', 'category_match=xor'],
  ]) {
    const res = await call(auth, 'GET', `/search?${qs}`);
    check(res.status === 400, `search refuses ${label} with 400`,
        `expected 400, got ${res.status}: ${(res.text ?? '').slice(0, 120)}`);
  }

  suite('search-deep: the deep variant answers and pages like search');

  // search-deep serves the same index as search — its point is paging past the 10,000-row window — so
  // the three tagged templates are already there. Assert the same shape, that it finds them, that a
  // page reassembles without overlap, and that it shares the paging validator.
  const deep = await call(auth, 'GET', `/search-deep?q=${enc(tag)}&limit=10`);
  if (checkStatus(deep, 200, 'search-deep returns')) {
    check(Array.isArray(deep.body?.resources) && deep.body?.totalCount !== undefined && !!deep.body?.paging,
        'it answers the same resources/totalCount/paging shape as search',
        `body keys were ${Object.keys(deep.body ?? {}).join(', ')}`);
    check((deep.body?.totalCount ?? 0) >= 3, 'it finds the three tagged templates',
        `totalCount was ${deep.body?.totalCount}`);
  }

  const deep1 = await call(auth, 'GET', `/search-deep?q=${enc(tag)}&limit=2&offset=0`);
  const deep2 = await call(auth, 'GET', `/search-deep?q=${enc(tag)}&limit=2&offset=2`);
  if (checkStatus(deep1, 200, 'search-deep first page returns') && checkStatus(deep2, 200, 'search-deep second page returns')) {
    const first = (deep1.body?.resources ?? []).map(r => r['@id']);
    const second = (deep2.body?.resources ?? []).map(r => r['@id']);
    check(first.length === 2, 'a limit of 2 returns 2 rows', `got ${first.length}`);
    check(!first.some(id => second.includes(id)), 'the pages do not overlap',
        `both held ${first.filter(id => second.includes(id)).join(', ')}`);
    check(deep1.body?.totalCount === deep2.body?.totalCount, 'totalCount is stable across pages',
        `${deep1.body?.totalCount} then ${deep2.body?.totalCount}`);
  }

  // The offset is walked one page at a time behind the endpoint, so a page holds what the walk landed
  // on: read the tagged set a row at a time and it must reassemble in order, with nothing repeated.
  const oneByOne = [];
  let walked = 0;
  for (let offset = 0; offset < 3; offset++) {
    const page = await call(auth, 'GET', `/search-deep?q=${enc(tag)}&limit=1&offset=${offset}&sort=name`);
    if (page.status !== 200) break;
    walked++;
    oneByOne.push(...(page.body?.resources ?? []).map(r => r['@id']));
  }
  check(walked === 3 && new Set(oneByOne).size === oneByOne.length && oneByOne.length === 3,
      'walking the set one row at a time repeats nothing', `walked ${walked} page(s), got ${oneByOne.join(', ')}`);

  // An offset past the last row is the end of the walk, not an error: an empty page, same total.
  const past = await call(auth, 'GET', `/search-deep?q=${enc(tag)}&limit=5&offset=10000`);
  if (checkStatus(past, 200, 'search-deep answers an offset past the last row')) {
    check((past.body?.resources ?? []).length === 0, 'it returns no rows there',
        `got ${(past.body?.resources ?? []).length} row(s)`);
    check(past.body?.totalCount === deep.body?.totalCount, 'and still reports the same total',
        `${past.body?.totalCount} against ${deep.body?.totalCount}`);
  }

  check((await call(auth, 'GET', `/search-deep?q=${enc(tag)}&limit=100000`)).status === 400,
      'search-deep refuses an excessive limit with 400', 'it did not');
  check((await call(auth, 'GET', `/search-deep?q=${enc(tag)}&limit=0`)).status === 400,
      'and refuses a non-positive limit with 400', 'it did not');

  // An address of nearly 8 KB is the longest nginx passes on. The service once answered it with an HTML 431.
  checkStatus(await call(auth, 'GET', `/search?q=${enc(`"${'ab '.repeat(1300)}"`)}&limit=1`), 200,
      'a search for a phrase of 6,500 bytes is answered');
  const word = await call(auth, 'GET', `/search?q=${'w'.repeat(7000)}&limit=1`);
  if (checkStatus(word, 400, 'a word too long to search for is refused')) {
    check(word.body?.statusCode === 400 && !!word.body?.message, 'in a CedarError that says why',
        (word.text ?? '').slice(0, 200));
  }

  return { tag };
}
