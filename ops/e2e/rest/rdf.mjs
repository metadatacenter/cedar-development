// The expected graph comes from the answers below. Only minted identifiers and audit stamps
// come back from storage. An export cannot supply its own expected predicates or values.
import { readFileSync } from 'node:fs';
import { isDeepStrictEqual } from 'node:util';
import { canonize } from 'rdf-canonize';
import { artifactBody, call, check, checkStatus, cleanup, enc, RUN, suite, updateArtifact } from './lib.mjs';

const ns = 'https://example.org/rdf/';
const xsd = 'http://www.w3.org/2001/XMLSchema#';
const media = 'application/n-quads';
const canonical = text => canonize(text, { algorithm: 'RDFC-1.0', inputFormat: media, format: media });

export async function graphDifference(actual, expected) {
  const [got, want] = await Promise.all([canonical(actual), canonical(expected)]);
  if (!want) throw new Error('empty RDF expectation');
  if (got === want) return '';
  const difference = (a, b) => [...new Set(a.split('\n').filter(Boolean)).difference(new Set(b.split('\n')))];
  const missing = difference(want, got);
  const extra = difference(got, want);
  return `missing ${missing.length}: ${missing[0] ?? '-'}; extra ${extra.length}: ${extra[0] ?? '-'}`;
}

function answers(template, name) {
  const body = artifactBody('instance', name, {
    'schema:isBasedOn': template,
    'schema:description': 'RDF round trip',
    Code: [{ '@value': 'Alpha' }, { '@value': 'Béta' }],
    Empty: { '@value': null },
    Radio: { '@value': 'Personal' },
    List: { '@value': 'Complete' },
    Reference: { '@id': 'https://example.org/record' },
    Visit: ['7', '19'].map(value => ({
      '@context': { Count: ns + 'count' },
      '@id': null,
      Count: { '@type': 'xsd:int', '@value': value },
    })),
    Extras: ['Batch'],
    Batch: { '@value': 'B42' },
    _annotations: {
      [ns + 'note']: { '@value': 'Reviewed' },
      [ns + 'source']: { '@id': 'https://example.org/catalog' },
    },
  });
  Object.assign(body['@context'], {
    Code: ns + 'code', Empty: ns + 'empty', Reference: ns + 'reference',
    Radio: ns + 'radio', List: ns + 'list',
    Visit: ns + 'visit', _annotations: '@nest', 'pav:derivedFrom': { '@type': '@id' },
  });
  return body;
}

export function expectedGraph(stored, template, name) {
  const root = stored['@id'];
  const [first, second] = stored.Visit.map(item => item['@id']);
  const batch = stored['@context'].Batch;
  const pav = 'http://purl.org/pav/';
  const lines = [
    ['http://schema.org/isBasedOn', `<${template}>`],
    ['http://schema.org/name', JSON.stringify(name)],
    ['http://schema.org/description', '"RDF round trip"'],
    [pav + 'createdBy', `<${stored['pav:createdBy']}>`],
    ['http://open-services.net/ns/core#modifiedBy', `<${stored['oslc:modifiedBy']}>`],
    [pav + 'createdOn', `"${stored['pav:createdOn']}"^^<${xsd}dateTime>`],
    [pav + 'lastUpdatedOn', `"${stored['pav:lastUpdatedOn']}"^^<${xsd}dateTime>`],
    [ns + 'code', '"Alpha"'],
    [ns + 'code', '"Béta"'],
    [ns + 'radio', '"Personal"'],
    [ns + 'list', '"Complete"'],
    [ns + 'reference', '<https://example.org/record>'],
    [ns + 'visit', `<${first}>`],
    [ns + 'visit', `<${second}>`],
    [ns + 'count', `"7"^^<${xsd}int>`, first],
    [ns + 'count', `"19"^^<${xsd}int>`, second],
    [batch, '"B42"'],
    [ns + 'note', '"Reviewed"'],
    [ns + 'source', '<https://example.org/catalog>'],
  ];
  return lines.map(([predicate, object, subject = root]) => `<${subject}> <${predicate}> ${object} .\n`).join('');
}

export async function rdfJourney(auth, folderId) {
  suite('RDF: complete stored graph');
  const name = 'RDF answers ' + RUN;
  const query = '?folder_id=' + enc(folderId);
  const yaml = readFileSync(new URL('../fixtures/rdf-template.yml', import.meta.url), 'utf8')
    .replace('name: RDF graph', 'name: RDF graph ' + RUN);
  const template = await call(auth, 'POST', '/templates' + query, yaml, { contentType: 'application/yaml' });
  if (!checkStatus(template, 201, 'create the RDF template')) return;
  const id = template.body['@id'];
  cleanup('template', '/templates/' + enc(id), template.body['schema:name']);
  const saved = await call(auth, 'POST', '/template-instances' + query, answers(id, name));
  if (!checkStatus(saved, 201, 'store typed, repeated, nested and annotated answers')) return;
  const path = '/template-instances/' + enc(saved.body['@id']);
  cleanup('instance', path, name);
  const read = await call(auth, 'GET', path);
  if (!checkStatus(read, 200, 'read back the saved RDF source')) return;
  const stored = read.body;
  if (!check(stored['@id'] === saved.body['@id'] && stored.Visit?.length === 2 &&
      stored.Visit.every(v => /^https?:\/\//.test(v['@id'])) &&
      stored.Visit[0]['@id'] !== stored.Visit[1]['@id'] && /^https?:\/\//.test(stored['@context']?.Batch),
    'each visit has its own identity and the server assigned the attribute predicate',
    'missing or duplicate element identifier or missing Batch mapping')) return;

  const expected = expectedGraph(stored, id, name);
  const convert = body => call(auth, 'POST', '/artifact-conversions?format=rdf-nquad', body);
  for (const [route, request] of [
    ['conversion', () => convert(stored)],
    ['read', () => call(auth, 'GET', path, undefined, { accept: media })],
    ['download', () => call(auth, 'GET', path + '/download?format=rdf-nquad')],
  ]) {
    const response = await request();
    if (!checkStatus(response, 200, route + ' returns RDF')) continue;
    check(response.headers.get('content-type')?.startsWith(media), route + ' declares N-Quads', 'wrong media type');
    const difference = await graphDifference(response.text, expected);
    check(!difference, route + ' preserves the exact RDF graph', difference);
  }
  const unmapped = structuredClone(stored);
  delete unmapped.Visit[1]['@context'].Count;
  checkStatus(await convert(unmapped), 400, 'conversion refuses an unmapped nested answer');
  const unnested = structuredClone(stored);
  delete unnested['@context']._annotations;
  checkStatus(await convert(unnested), 400, 'conversion refuses annotations without a nesting context');
  for (const key of ['Radio', 'List']) {
    const invalid = { '@value': null, 'rdfs:label': stored[key]['@value'] };
    const title = name + ' invalid ' + key;
    const created = await call(auth, 'POST', '/template-instances' + query, { ...answers(id, title), [key]: invalid });
    if (created.status === 201) cleanup('instance', '/template-instances/' + enc(created.body['@id']), title);
    const updated = await updateArtifact(auth, path, { ...stored, [key]: invalid }, { current: read });
    for (const [operation, result] of [['create', created], ['update', updated]]) {
      check(result.status === 400 && result.text.includes('/' + key + '/rdfs:label'),
        operation + ' rejects a label on a blank ' + key + ' answer at its path',
        'expected HTTP 400 with the label path, got ' + result.status + ' ' + result.text.slice(0, 300));
    }
  }
  const after = await call(auth, 'GET', path);
  check(after.status === 200 && isDeepStrictEqual(after.body, stored) &&
    after.headers.get('etag') === read.headers.get('etag'), 'RDF exports and rejected writes leave the saved instance unchanged',
    'the document or its revision changed');
}
