// The terminology server's search, read the way the term picker reads it.
//
// The picker in cedar-embeddable-value-constraint-designer is tested against answers written by hand. The only
// journey that reaches the real server, the pinned-branch journey, searches for classes and
// branches. A change in the shape of the ontology, value-set or property answers would therefore
// pass every suite and reach an author as "invalid response". This suite asks one live search of
// each kind and holds the answer to the picker's own rule: `validSearchResponse` in
// src/app/search/response-validation.ts for `POST /search`, and the fields `searchProperties` in
// src/app/search/terminology-client.ts maps from `POST /properties/search`. A change to either of
// those belongs here too.
//
// Each search must also find something, since an empty collection satisfies any rule about the
// shape of its hits. The queries are ones ISSVA and EPA-PFAS answer, the two vocabularies the freeze
// suite relies on. Both are small enough for the fresh Docker stack's terminology fixture, so the
// suite runs there too. When the local store does not serve them, as in production by default, the
// suite skips.
import { suite, check, checkStatus, skip, call, TERMINOLOGY } from '../lib.mjs';
import { responseContractProblem } from '../response-contract.mjs';
import { envelopeProblems } from '../paging-envelope.mjs';

export const name = 'term-search';

const SEARCHES = [
  { what: 'ISSVA classes and branches for "malformation"', kinds: ['class', 'branch'],
    body: { query: 'malformation', types: ['class', 'branch'], sources: [{ sourceAcronym: 'ISSVA' }], limit: 5 } },
  { what: 'the ISSVA ontology for "vascular"', kinds: ['ontology'],
    body: { query: 'vascular', types: ['ontology'], sources: [{ sourceAcronym: 'ISSVA' }], limit: 5 } },
  { what: 'EPA-PFAS value sets for "method"', kinds: ['valueSet'],
    body: { query: 'method', types: ['valueSet'], sources: [{ sourceSystem: 'epa', sourceAcronym: 'EPA-PFAS' }], limit: 5 } },
];
const PROPERTY_SEARCH = { query: 'vessel', sources: [{ sourceAcronym: 'ISSVA' }], limit: 5 };

const searchChecks = what => [`the search for ${what} answers`,
  `the answer for ${what} is one the picker accepts`, `and it finds ${what}`];
const PROPERTY_CHECKS = ['the property search for ISSVA "vessel" answers',
  'its answer carries every field the picker maps', 'and it finds an ISSVA property'];
// The paging envelope, asked of a window past the first row so that the current offset cannot be the
// zero a default would give: the GET search CED and the metadata editor use, which links its pages,
// and the versioned POST search the picker uses, which states its window in each kind's results and
// has no links. The GET search also takes the largest limit and refuses one more. It names the class
// scope because the local store answers no other. Under the default scope, `all`, the search would
// go to BioPortal on the deployment's key, and release smoke reaches no live BioPortal.
const ENVELOPE_GET = '/bioportal/search?q=malformation&sources=ISSVA&scope=classes';
const ENVELOPE_POST = { query: 'malformation', types: ['class'], sources: [{ sourceAcronym: 'ISSVA' }], limit: 2, offset: 1 };
const MAX_LIMIT = 500;
const ENVELOPE_CHECKS = [
  'the GET search states its window, total, current offset and links at an offset past the first row',
  'the versioned search states its window, total and current offset in its class results',
  `the GET search accepts the largest limit, ${MAX_LIMIT}`,
  `the GET search refuses a limit of ${MAX_LIMIT + 1} with 400`,
];
// GET /search/hierarchy, the picker's second call, which it makes when an author opens a class hit.
// Asked of the first class the malformation search finds.
// Skipped with the rest when the store serves no ISSVA, so the run still accounts for it.
const CLASS_TO_ASK = 'the class search names a class whose hierarchy to ask';
const HIERARCHY_CHECKS = ['the hierarchy of an ISSVA class answers', 'its answer is one the picker accepts',
  'and it places the class below an ancestor'];

const object = value => !!value && typeof value === 'object' && !Array.isArray(value);
const text = value => typeof value === 'string';
const count = value => Number.isSafeInteger(value) && value >= 0;
// The picker applies the model library's identifier policy, which this harness does not carry. This
// keeps the parts of it a change of shape would break: an absolute IRI, with something after its
// scheme other than an empty authority, no space, control or forbidden character, and at most one
// fragment. term-search.test.mjs holds it to the policy on the cases it lists.
const iri = value => text(value) && /^[A-Za-z][A-Za-z0-9+.-]*:[^\s<>"{}|\\^`\u007f-\u009f]+$/.test(value)
  && !['', '//'].includes(value.slice(value.indexOf(':') + 1).split('#', 1)[0])
  && value.indexOf('#') === value.lastIndexOf('#');
// The terms around another term need only text for an address. Vocabularies publish some that are no
// identifier, and the picker shows such a term and refuses to record it.
const refs = value => value === undefined || (Array.isArray(value) && value.every(ref =>
  object(ref) && text(ref.termIri) && (ref.termLabel === undefined || text(ref.termLabel))));
const labels = value => value === undefined
  || (Array.isArray(value) && value.every(label => object(label) && text(label.label)));
const KINDS = ['class', 'branch', 'ontology', 'valueSet', 'property'];
// The field that holds a hit's own address. An ontology hit has none.
const ADDRESS = { class: 'termIri', property: 'termIri', branch: 'termBaseIri', valueSet: 'termBaseIri' };

/**
 * What the picker's readSearchResponse refuses in an answer, one line per reason. The picker leaves
 * out a result kind it does not know, and a hit whose own address is text but no identifier, rather
 * than refusing the answer, so this does too.
 * term-search.test.mjs feeds the same answers to this and to the picker's own source.
 */
export function refusals(body) {
  if (!object(body) || !text(body.query) || !Array.isArray(body.sources) || !object(body.results)) {
    return ['the answer lacks its query, sources or results'];
  }
  const found = [];
  body.sources.forEach((source, i) => {
    if (!object(source) || !text(source.sourceAcronym) || !text(source.sourceSystem)
        || (source.versions !== undefined && !Array.isArray(source.versions))) {
      found.push(`source ${i} lacks its acronym or system, or its versions are not a list`);
    }
  });
  for (const [kind, result] of Object.entries(body.results)) {
    if (result === undefined || !KINDS.includes(kind)) continue;
    if (!object(result) || !count(result.totalCount) || !Array.isArray(result.collection)) {
      found.push(`the ${kind} results lack a count or a collection`);
      continue;
    }
    result.collection.forEach((hit, i) => {
      const where = `${kind} hit ${i}`;
      const address = object(hit) ? hit[ADDRESS[kind]] : undefined;
      if (text(address) && !iri(address)) return;
      if (!object(hit) || hit.type !== kind || !text(hit.sourceAcronym) || !text(hit.sourceSystem)) {
        found.push(`${where} lacks its type, acronym or system`);
        return;
      }
      if (!refs(hit.path) || !refs(hit.examples) || !refs(hit.matchedTerms)) found.push(`${where} has a malformed term reference`);
      if (!labels(hit.matchedLabels) || !labels(hit.names)) found.push(`${where} has a malformed label`);
      if ((kind === 'class' || kind === 'property') && !(iri(hit.termIri) && text(hit.termLabel))) {
        found.push(`${where} lacks its IRI or label`);
      }
      if (kind === 'property' && !(text(hit.versionId) && ['object', 'datatype', 'annotation'].includes(hit.propertyKind))) {
        found.push(`${where} lacks its version or property kind`);
      }
      if ((kind === 'branch' || kind === 'valueSet') && !iri(hit.termBaseIri)) found.push(`${where} lacks its base IRI`);
      if (kind === 'branch' && !text(hit.termBaseLabel)) found.push(`${where} lacks its base label`);
      if (kind === 'valueSet' && hit.termBaseLabel !== undefined && !text(hit.termBaseLabel)) {
        found.push(`${where} has a base label that is not text`);
      }
    });
  }
  return found;
}

/** What the picker's validHierarchy refuses in a hierarchy answer for a term, one line per reason. */
export function hierarchyRefusals(body, acronym, termIri) {
  if (!object(body)) return ['the answer is not an object'];
  const found = [];
  if (body.sourceAcronym !== acronym || body.termIri !== termIri) found.push('it names another source or term');
  if (!text(body.termLabel)) found.push('it lacks the term\'s label');
  if (!count(body.totalCount)) found.push('it lacks a child count');
  if (!refs(body.path) || !refs(body.children)) found.push('its path or children hold a malformed term reference');
  return found;
}

/**
 * What makes searchProperties refuse an answer, one line per reason. It leaves out a property whose
 * address is no identifier.
 */
export function propertyRefusals(body) {
  if (!object(body) || !count(body.totalCount) || !object(body.request) || !count(body.request.limit)
      || !count(body.request.offset) || !count(body.currentOffset) || !Array.isArray(body.items)) {
    return ['the answer lacks its total count, request, current offset or items'];
  }
  const found = [];
  body.items.forEach((item, i) => {
    const property = item?.property;
    if (!object(item) || !text(item.sourceAcronym) || !(item.sourceName == null || text(item.sourceName))
        || !text(item.versionId) || !object(property)
        || !text(property.iri) || !text(property.label) || !['object', 'datatype', 'annotation'].includes(property.kind)
        || typeof property.obsolete !== 'boolean' || typeof property.hasChildren !== 'boolean') {
      found.push(`property item ${i} lacks a field the picker maps`);
    }
  });
  return found;
}

/**
 * Whether the local store serves a vocabulary, asked the way the freeze suite asks. Only a 404 means
 * it does not; any other failure is the server's and fails the suite.
 */
async function served(auth, query) {
  const res = await call(auth, 'GET', `/versions/current?${query}`, undefined, { base: TERMINOLOGY });
  if (res.status === 404) return false;
  if (res.status !== 200 || !text(res.body?.id) || !res.body.id.trim()) {
    throw new Error(`Cannot tell whether the local store serves ${query}: HTTP ${res.status}`);
  }
  return true;
}

export async function run({ user1 }) {
  suite('term-search: retired query parameters are refused');
  for (const path of ['/search/hierarchy', '/properties', '/properties/hierarchy', '/properties/roots', '/properties/versions']) {
    for (const name of ['sourceAcronym', 'versionId', 'termIri', 'propertyIri']) {
      checkStatus(await call(null, 'GET', `${path}?${name}=retired`, undefined, { base: TERMINOLOGY }),
        400, `${path} refuses ${name}`);
    }
  }
  suite('term-search: the terminology server answers each kind of search in the shape the picker reads');

  const issva = await served(user1.auth, 'source_acronym=ISSVA');
  const epa = await served(user1.auth, 'collection=EPA-PFAS&source_system=epa');
  if (!issva || !epa) {
    const reason = `the local terminology store does not serve ISSVA/EPA-PFAS (ISSVA: ${issva}, EPA-PFAS: ${epa})`;
    for (const what of [...SEARCHES.flatMap(search => searchChecks(search.what)), ...PROPERTY_CHECKS,
      ...ENVELOPE_CHECKS, CLASS_TO_ASK, ...HIERARCHY_CHECKS]) skip(what, reason);
    return {};
  }

  let classHit;
  for (const search of SEARCHES) {
    const [answers, accepted, finds] = searchChecks(search.what);
    const res = await call(null, 'POST', '/search', search.body, { base: TERMINOLOGY });
    classHit ??= res.body?.results?.class?.collection?.[0];
    if (!checkStatus(res, 200, answers)) {
      skip(accepted, 'the search did not answer');
      skip(finds, 'the search did not answer');
      continue;
    }
    const refused = [responseContractProblem('termSearch', res), ...refusals(res.body)].filter(Boolean);
    check(refused.length === 0, accepted, refused.slice(0, 5).join('; '));
    const empty = search.kinds.filter(kind => !(res.body?.results?.[kind]?.collection?.length > 0));
    check(empty.length === 0, finds, `no ${empty.join(' or ')} hit`);
  }

  const [answers, accepted, finds] = PROPERTY_CHECKS;
  const res = await call(null, 'POST', '/properties/search', PROPERTY_SEARCH, { base: TERMINOLOGY });
  if (checkStatus(res, 200, answers)) {
    const refused = [responseContractProblem('propertySearch', res), ...propertyRefusals(res.body)].filter(Boolean);
    check(refused.length === 0, accepted, refused.slice(0, 5).join('; '));
    check(res.body?.items?.length > 0, finds, 'no property was found');
  } else {
    skip(accepted, 'the search did not answer');
    skip(finds, 'the search did not answer');
  }

  const [getEnvelope, postEnvelope, acceptsMax, refusesOver] = ENVELOPE_CHECKS;
  const envelope = (res, window) => (res.status === 200 ? envelopeProblems(res.body, window)
    : [`it answered ${res.status}: ${(res.text ?? '').slice(0, 120)}`]);
  const got = await call(null, 'GET', `${ENVELOPE_GET}&limit=2&offset=1`, undefined, { base: TERMINOLOGY });
  const gotProblems = envelope(got, { limit: 2, offset: 1, links: true, origin: new URL(TERMINOLOGY).origin });
  check(gotProblems.length === 0, getEnvelope, gotProblems.slice(0, 4).join('; '));
  const posted = await call(null, 'POST', '/search', ENVELOPE_POST, { base: TERMINOLOGY });
  const postedProblems = posted.status === 200
    ? envelopeProblems(posted.body?.results?.class, { limit: 2, offset: 1, links: false })
    : envelope(posted, {});
  check(postedProblems.length === 0, postEnvelope, postedProblems.slice(0, 4).join('; '));
  checkStatus(await call(null, 'GET', `${ENVELOPE_GET}&limit=${MAX_LIMIT}`, undefined, { base: TERMINOLOGY }),
      200, acceptsMax);
  checkStatus(await call(null, 'GET', `${ENVELOPE_GET}&limit=${MAX_LIMIT + 1}`, undefined, { base: TERMINOLOGY }),
      400, refusesOver);

  const [hierarchyAnswers, hierarchyAccepted, placed] = HIERARCHY_CHECKS;
  if (!check(iri(classHit?.termIri), CLASS_TO_ASK,
      'the class search found no class to ask about')) {
    skip(hierarchyAccepted, 'no class was found to ask about');
    skip(placed, 'no class was found to ask about');
    return {};
  }
  const query = new URLSearchParams({ source_acronym: classHit.sourceAcronym, term_iri: classHit.termIri });
  const tree = await call(null, 'GET', `/search/hierarchy?${query}`, undefined, { base: TERMINOLOGY });
  if (!check(tree.status === 200, hierarchyAnswers, `expected 200, got ${tree.status}: ${(tree.text ?? '').slice(0, 200)}`)) {
    skip(hierarchyAccepted, 'the hierarchy did not answer');
    skip(placed, 'the hierarchy did not answer');
    return {};
  }
  const refused = [responseContractProblem('termHierarchy', tree), ...hierarchyRefusals(tree.body, classHit.sourceAcronym, classHit.termIri)].filter(Boolean);
  check(refused.length === 0, hierarchyAccepted, refused.join('; '));
  check(tree.body?.path?.length > 0, placed, `the path was ${JSON.stringify(tree.body?.path)}`);
  return {};
}
