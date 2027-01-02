// The filters of Workspace's More filters menu, each as the request Workspace builds for it.
//
// The search suite asks whether these parameters are taken. This one asks what they list. Every case
// names the artifacts it must list, and the fixtures hold others of every kind, so a filter the server
// ignored, or read too widely, lists one too many. Each case is asked of /search and /search-deep, by
// the owner inside one folder, and by a second user everywhere, who must find no more than the part
// shared with them.
import { suite, check, checkStatus, call, cleanup, enc, mutate, RUN } from '../lib.mjs';
import { CIGARS, found, FROZEN, indexed, makeFilterFixtures, QUOTED, SHARED, THAWED } from '../../filter-fixtures.mjs';

export const name = 'search-filters';

const KIND_OF = { 'template-fields': 'field', 'template-elements': 'element', templates: 'template',
  'template-instances': 'instance', 'value-constraints': 'value-constraint', folders: 'folder' };
const ALL = ['inner', 'shared', 'study', 'smoking', 'codes', 'weights', 'whole', 'branch', 'composed', 'note', 'first', 'third',
  'second', 'scores', 'survey', 'theirs', 'handed'];
const but = (...left) => ALL.filter(key => !left.includes(key));
const DRAFTS = ['smoking', 'codes', 'weights', 'whole', 'composed', 'note', 'survey', 'theirs', 'handed'];
/** A text as Workspace writes it in a query: one phrase, with its quotation marks and backslashes escaped. */
const phrase = text => `"${text.replace(/[\\"]/g, '\\$&')}"`;

/** What each filter sends, and the fixtures it lists. `conditions` are what it adds to `q`. */
function cases({ ids, marker, vocabularies: [A, B, C], categories: [top, other], madeLast }, me, second) {
  const study = { is_based_on: ids.study };
  const yesNo = (...pairs) => ({ ...study, boolean_path: pairs.map(([path]) => '/' + path), boolean_answer: pairs.map(([, answer]) => answer) });
  return {
    'Owner': [
      ['one person', { owned_by: second }, ['theirs', 'handed']],
      ['either of two people', { owned_by: `${me},${second}` }, ALL],
    ],
    'Created by': [
      ['one person, whoever owns it now', { created_by: second }, ['theirs']],
      ['the person who handed one over', { created_by: me }, but('theirs')],
    ],
    'Created': [
      ['from an instant on, which is included', { created_after: madeLast }, ['third']],
      ['up to an instant, which is not', { created_before: madeLast }, but('third')],
    ],
    'Category': [
      ['one category', { category_id: top }, ['survey', 'first']],
      ['any of two', { category_id: `${top},${other}`, category_match: 'any' }, ['survey', 'first', 'third']],
      ['all of two', { category_id: `${top},${other}`, category_match: 'all' }, ['first']],
    ],
    'Status': [
      ['drafts, without folders and records', { publication_status: 'bibo:draft' }, DRAFTS],
      ['what is published', { publication_status: 'bibo:published' }, ['study', 'branch', 'scores']],
    ],
    'Folder': [
      ['what a folder inside holds', { folder_id: ids.inner }, ['first', 'third']],
      ['what a shared folder holds', { folder_id: ids.shared }, SHARED.filter(key => key !== 'shared')],
    ],
    'Version range': [
      ['from a version on', { min_version: '1' }, ['study', 'branch', 'scores']],
      ['up to a version, whose patches are included', { max_version: '0' }, DRAFTS],
      ['between two', { min_version: '1.0', max_version: '2.0' }, ['study', 'branch']],
      ['exactly one', { min_version: '2.1.0', max_version: '2.1.0' }, ['scores']],
    ],
    'OpenView': [
      ['enabled, on a resource or its folder', { is_open: 'true' }, ['inner', 'first', 'third', 'survey']],
      ['not enabled', { is_open: 'false' }, but('inner', 'first', 'third', 'survey')],
    ],
    'Search in': [
      ['nothing chosen looks in all three', {}, ['survey', 'study', 'note'], [marker]],
      ['names', { q_fields: 'name' }, ['survey'], [marker]],
      ['descriptions', { q_fields: 'description' }, ['study'], [marker]],
      ['identifiers', { q_fields: 'identifier' }, ['note'], [marker]],
      ['names and descriptions', { q_fields: 'name,description' }, ['survey', 'study'], [marker]],
      // The Template and Folder filters find a name by every word typed in them.
      ['every word of a name, in any order', { q_fields: 'name' }, ['study'], ['study', 'coastal']],
      ['a word of a name and a part of another', { q_fields: 'name' }, ['survey'], ['coastal', 'surv']],
    ],
    'Answer': [
      ['part of an answer', {}, ['smoking', 'scores'], ['[pv]"smoker"']],
      ['a whole answer', {}, ['smoking'], ['[pv]="Never smoker"']],
      ['a part where a whole answer is asked for', {}, [], ['[pv]="smoker"']],
      ['all of two', {}, ['smoking'], ['[pv]"Former smoker"', '[pv]"Never smoker"']],
      ['all of two that no list holds together', {}, [], ['[pv]"Former smoker"', '[pv]"Smoker score"']],
      ['any of two', {}, ['smoking', 'scores'], ['([pv]"Former smoker" OR [pv]"Smoker score")']],
      ['one with quotation marks and a backslash', {}, ['smoking'], [`[pv]=${phrase(CIGARS)}`]],
      ['a term address', {}, ['scores'], [`[pv]="https://example.org/filters/${B}/1"`]],
    ],
    // The terminology server counts what a branch, a reference and an intersection admit. It cannot
    // count the made-up vocabulary that `whole` admits, so no number finds that one.
    'Number of answers': [
      ['exactly', { value_count: 3 }, ['smoking']],
      ['at least, rules the server expands among them', { min_values: 2 }, ['smoking', 'branch', 'composed']],
      ['at most', { max_values: 3 }, ['smoking', 'scores']],
      ['between', { min_values: 2, max_values: 3 }, ['smoking']],
    ],
    'Vocabulary': [
      ['one', { term_source: A }, ['smoking']],
      ['either of two, in any case', { term_source: `${B.toLowerCase()},${C}` }, ['scores', 'whole']],
    ],
    'Datatype': [
      ['controlled terms', { datatype: 'iri' }, ['smoking', 'scores', 'whole', 'branch', 'composed']],
      ['every number type', { datatype: 'xsd:decimal,xsd:integer,xsd:long,xsd:int,xsd:short,xsd:byte,xsd:double,xsd:float' }, ['weights']],
      ['text, in fields too', { datatype: 'xsd:string' }, ['codes', 'note']],
    ],
    'Source': [
      ['BioPortal', { source_system: 'bioportal' }, ['smoking', 'branch', 'composed']],
      ['FHIR or CompTox', { source_system: 'fhir,comptox' }, ['scores', 'whole']],
    ],
    'Rule kind': [
      ['listed terms', { rule_kind: 'enumerated' }, ['smoking', 'scores']],
      ['a whole ontology', { rule_kind: 'ontology' }, ['whole']],
      ['a branch, one reached through a reference among them', { rule_kind: 'branch' }, ['branch', 'composed']],
      ['a reference to another definition', { rule_kind: 'reference' }, ['composed']],
      ['an intersection', { rule_kind: 'intersection' }, ['composed']],
      ['either of two', { rule_kind: 'ontology,intersection' }, ['whole', 'composed']],
    ],
    'Template': [
      ['the records of one version', study, ['first', 'second', 'third']],
    ],
    'Field value': [
      ['a field and its value', study, ['second', 'third'], ['"Disease":"CRC"']],
      ['any field with a value', study, ['second', 'third'], ['*:"CRC"']],
      ['a field with any value', study, ['first', 'second', 'third'], ['"Disease":*']],
      ['a field no record has', study, [], ['"Diagnosis":*']],
      ['a value of query syntax, as it is', {}, ['first'], [`"Disease":${phrase(QUOTED)}`]],
    ],
    'Yes/No answer': [
      ['yes', yesNo([FROZEN, 'true']), ['first', 'second']],
      ['no', yesNo([FROZEN, 'false']), ['third']],
      ['not answered', yesNo([THAWED, 'unanswered']), ['second', 'third']],
      ['two fields, both as asked', yesNo([FROZEN, 'true'], [THAWED, 'answered']), ['first']],
    ],
    'Several filters': [
      ['typed words, an owner, a status and a folder', { owned_by: me, publication_status: 'bibo:draft', folder_id: ids.shared }, ['survey'], ['(coastal OR first)']],
      ['an answer, its vocabulary, its number and its version', { term_source: B, max_values: 1, min_version: '2' }, ['scores'], ['[pv]"smoker"']],
      ['a template, a category, a value and a Yes/No answer', { ...yesNo([FROZEN, 'false']), category_id: other }, ['third'], ['"Disease":"CRC"']],
      ['two that nothing has together', { publication_status: 'bibo:published', is_open: 'true' }, []],
    ],
  };
}

export async function run({ user1, user2, admin, folderId }) {
  suite('search filters: the fixtures');
  const second = user2.profile['@id'], me = user1.profile['@id'];
  // Categories are the administrator's to add, so the owner is given the role that attaches them.
  if (!check(!!admin, 'the administrator key is configured, so categories can be made', 'CEDAR_ADMIN_USER_API_KEY is unset')) return;
  const categories = [];
  const root = await call(admin.auth, 'GET', '/categories/root');
  for (const label of ['Filter category', 'Other filter category']) {
    const made = await call(admin.auth, 'POST', '/categories', { 'schema:name': `${label} ${RUN}`,
      'schema:description': 'Created by the REST suites', parentCategoryId: root.body?.['@id'] });
    if (!checkStatus(made, 201, `${label} created`)) return;
    const id = made.body['@id'];
    cleanup('category', `/categories/${enc(id)}`, `${label} ${RUN}`, admin.auth);
    checkStatus(await mutate(admin.auth, 'PUT', `/categories/${enc(id)}/permissions`, {
      userPermissions: [{ user: { '@id': me }, role: 'classifier' }], groupPermissions: [] }), 200, `${label} can be attached by the owner`);
    categories.push(id);
  }
  const people = { user: user1, second: user2 };
  const fixtures = await makeFilterFixtures({ ...people, folderId, categories, word: `FilterProbe${RUN.replace(/[^0-9]/g, '')}`,
    register: (collection, id) => cleanup(KIND_OF[collection], `/${collection}/${enc(id)}`, `filter fixture ${id.split('/').at(-1)} ${RUN}`, user1.auth) });
  await indexed(fixtures, people);
  check(true, 'the index holds an artifact on each side of every filter');

  /** Asks both routes, and reports each listing that is not exactly the one expected. */
  async function lists(auth, query, expected) {
    const wanted = JSON.stringify([...expected].sort()), wrong = [];
    for (const endpoint of ['/search', '/search-deep']) {
      try {
        const { keys, total } = await found(auth, fixtures, query, endpoint);
        if (JSON.stringify(keys) !== wanted || total !== expected.length) wrong.push(`${endpoint} listed ${JSON.stringify(keys)} of ${total}, not ${wanted}`);
      } catch (error) { wrong.push(error.message); }
    }
    return wrong;
  }
  const joined = conditions => conditions.length ? { q: conditions.join(' AND ') } : {};
  for (const [filter, rows] of Object.entries(cases(fixtures, me, second))) {
    suite(`search filters: ${filter}`);
    for (const [what, query, expected, conditions = []] of rows) {
      const own = await lists(user1.auth, { folder_id: fixtures.root, ...query, ...joined(conditions) }, expected);
      check(!own.length, `${what}: both routes list exactly what matches`, own.join('; '));
      // Everywhere, so only permission keeps the rest out. The word keeps other work's artifacts out.
      const theirs = await lists(user2.auth, { ...query, ...joined([fixtures.word, ...conditions]) },
          expected.filter(key => SHARED.includes(key)));
      check(!theirs.length, `${what}: the second user finds only what they may read`, theirs.join('; '));
    }
  }

  suite('search filters: who and where');
  for (const [who, person, mine] of [['the first user', user1, but('theirs', 'handed')], ['the second user', user2, ['theirs', 'handed']]]) {
    const wrong = await lists(person.auth, { q: fixtures.word, owned_by: 'me' }, person === user1 ? [...mine, 'root'] : mine);
    check(!wrong.length, `me is whoever asks: ${who}`, wrong.join('; '));
  }
  const closed = await lists(user2.auth, { folder_id: fixtures.root }, []);
  check(!closed.length, 'a folder the asker cannot read lists nothing, though it holds things they can', closed.join('; '));

  suite('search filters: pages');
  const filtered = { folder_id: fixtures.root, publication_status: 'bibo:draft', created_by: 'me', max_version: '0', is_open: 'false', sort: 'name', limit: '2' };
  const expected = DRAFTS.filter(key => !['survey', 'theirs'].includes(key)).sort();
  for (const endpoint of ['/search', '/search-deep']) {
    const walked = [];
    let next = `${endpoint}?${new URLSearchParams(filtered)}`, pages = 0, totals = new Set();
    while (next && pages < 10) {
      const page = await call(user1.auth, 'GET', next);
      if (!checkStatus(page, 200, `${endpoint}: page ${pages + 1} of a filtered search is answered`)) break;
      pages++;
      totals.add(page.body.totalCount);
      walked.push(...page.body.resources.map(resource => resource['@id']));
      const link = page.body.paging?.next;
      next = link ? new URL(link).pathname + new URL(link).search : null;
    }
    check(JSON.stringify(fixtures.keys(walked)) === JSON.stringify(expected) && totals.size === 1 && totals.has(expected.length),
        `${endpoint}: the links from page to page keep every filter`, `${pages} pages listed ${JSON.stringify(fixtures.keys(walked))}, totals ${[...totals]}`);
  }

  // Workspace shows such a filter as unavailable beside the one it does not go with. These are the
  // refusals behind that, and each must say what was wrong rather than list something else.
  suite('search filters: combinations the server refuses');
  const study = { is_based_on: fixtures.ids.study };
  for (const [what, query, says] of [
    ['a template with a status', { ...study, publication_status: 'bibo:draft' }, /publication_status/],
    ['a template with a version', { ...study, min_version: '1' }, /min_version/],
    ['a template with the latest version', { ...study, version: 'latest' }, /version/],
    ['a template with a datatype', { ...study, datatype: 'iri' }, /datatype/],
    ['a template with an exact number of answers', { ...study, value_count: '1' }, /value_count/],
    ['a template with a least number of answers', { ...study, min_values: '1' }, /min_values/],
    ['a template with a greatest number of answers', { ...study, max_values: '1' }, /max_values/],
    ['a template with a vocabulary', { ...study, term_source: 'NCIT' }, /term_source/],
    ['a template with a source', { ...study, source_system: 'fhir' }, /source_system/],
    ['a template with a rule kind', { ...study, rule_kind: 'branch' }, /rule_kind/],
    ['a template with a type other than instance', { ...study, resource_types: 'template' }, /resource_types|instance/],
    ['a Yes/No answer without its template', { boolean_path: '/' + FROZEN, boolean_answer: 'true' }, /is_based_on/],
    ['two Yes/No fields and one answer', { ...study, boolean_path: ['/' + FROZEN, '/' + THAWED], boolean_answer: 'true' }, /boolean_path/],
    ['more people than twenty', { owned_by: Array.from({ length: 21 }, (_, i) => `00000000-0000-4000-8000-${String(i).padStart(12, '0')}`).join(',') }, /20/],
    ['a number of answers below one', { min_values: '0' }, /min_values/],
    ['more answers at least than at most', { min_values: '3', max_values: '2' }, /min_values/],
    ['a version with four parts', { min_version: '1.0.0.0' }, /min_version|version/],
    ['a creation window that ends before it starts', { created_after: '2026-02-01T00:00:00Z', created_before: '2026-01-01T00:00:00Z' }, /created_before/],
    ['a category by its bare identifier', { category_id: 'bare' }, /category_id/],
  ]) for (const endpoint of ['/search', '/search-deep']) {
    const query$ = new URLSearchParams(Object.entries(query).flatMap(([key, value]) => [value].flat().map(each => [key, each])));
    const refused = await call(user1.auth, 'GET', `${endpoint}?${query$}`);
    check(refused.status === 400 && says.test(refused.body?.message ?? '') && !refused.body?.resources, `${endpoint} refuses ${what}, and says so`,
        `it answered ${refused.status}: ${(refused.text ?? '').slice(0, 200)}`);
  }
}
