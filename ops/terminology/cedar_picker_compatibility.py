#!/usr/bin/env python3
"""Read-only legacy-picker cutover regressions against a deployed terminology server.

Keys are read into headers only. No artifacts, catalog entries or configuration are written.
The assertions describe compatibility contracts, not equality of BioPortal result counts.
"""
import argparse
import json
from pathlib import Path
import time
import urllib.error
import urllib.parse
import urllib.request

HEART = 'http://purl.obolibrary.org/obo/UBERON_0000948'
CANCER = 'http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#C9305'
OLD_NCIT = '097b60dce16b37d640ae780bd9fa7dc99312072bc2f0d673a473e01f5ca7729a'
UBERON_VERSION = '76b16427bc4e25aa2fa23b070df9f2f533d4012d9850c51c255a2a714d9848ce'


def run(base, key, output, obo_taxonomy=False):
    records = []

    def request(name, path, body=None, params=None, status=200):
        url = base.rstrip('/') + path
        if params:
            url += '?' + urllib.parse.urlencode(params)
        headers = {'Authorization': 'apiKey ' + key, 'Accept': 'application/json',
                   'Content-Type': 'application/json', 'User-Agent': 'curl/8.7.1'}
        started = time.monotonic()
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers,
                    data=None if body is None else json.dumps(body).encode()), timeout=90) as response:
                code, data = response.status, json.load(response)
        except urllib.error.HTTPError as error:
            code, data = error.code, error.read().decode(errors='replace')
        records.append({'name': name, 'url': url, 'body': body, 'status': code,
                        'seconds': round(time.monotonic() - started, 3), 'response': data})
        output.write_text(json.dumps(records, indent=2) + '\n')
        assert code == status, f'{name}: HTTP {code}, expected {status}'
        print(f'PASS HTTP {code}: {name}', flush=True)
        return data

    def search(ontology, query, offset=0, limit=10):
        return request(f'{ontology} search {query} offset {offset}', '/bioportal/search',
                       params=dict(q=query, sources=ontology, scope='classes', offset=offset, limit=limit))

    def constraints(**parts):
        return dict(ontologies=[], classes=[], branches=[], valueSets=[]) | parts

    def integrated(vc, query='', status=200):
        vc = constraints(**vc)
        return request('integrated ' + query, '/bioportal/integrated-search',
                       {'valueConstraints': vc, 'inputText': query, 'limit': 10, 'offset': 0}, status=status)

    def ontology(acronym, version=None):
        source = {'acronym': acronym, 'uri': 'http://data.bioontology.org/ontologies/' + acronym}
        if version:
            source['version'] = version
        return constraints(ontologies=[source])

    def branch(iri, operator=None):
        root = {'acronym': 'UBERON', 'source': 'UBERON', 'uri': iri, 'name': 'probe', 'maxDepth': 0}
        if operator is not None:
            root['operator'] = operator
        return constraints(branches=[root])

    for query in ['UBERON:0000948', 'UBERON_0000948', HEART, 'cardium']:
        hits = search('UBERON', query)['collection']
        assert hits and hits[0]['@id'] == HEART, f'Exact heart match did not rank first: {query}'
        assert hits[0].get('definition'), f'Missing search definition: {query}'
    data = integrated(ontology('UBERON'), 'UBERON:0000948')
    assert data['collection'][0]['@id'] == HEART
    for data in [search('NCIT', 'cancer'), integrated(ontology('NCIT'), 'cancer')]:
        assert CANCER in [term['@id'] for term in data['collection']], 'Cancer synonym absent from first ten'
    for acronym, iri in [('UBERON', HEART), ('NCIT', CANCER)]:
        data = request(acronym + ' class detail', '/bioportal/ontologies/' + acronym + '/classes/' + urllib.parse.quote(iri, safe=''))
        assert data.get('definitions'), 'Class detail lost definitions'
        if acronym == 'NCIT':
            assert 'Cancer' in data.get('synonyms', []), 'NCIT missing captured synonyms'
    a, b = search('UBERON', 'heart', 0, 5), search('UBERON', 'heart', 5, 5)
    whole = search('UBERON', 'heart', 0, 10)
    assert a['totalCount'] == b['totalCount'] == whole['totalCount']
    assert [x['@id'] for x in a['collection'] + b['collection']] == [x['@id'] for x in whole['collection']], 'Unstable pagination'
    for operator in [None, 'is-a']:
        data = integrated(branch(HEART, operator))
        assert data['totalCount'] == 1 and [term['@id'] for term in data['collection']] == [HEART], \
            'Inclusive branches must retain the root of a known leaf'
    for iri, expected in [(HEART, 200), ('http://purl.obolibrary.org/obo/UBERON_CEDAR_MISSING', 404)]:
        data = integrated(branch(iri, 'descendant-of'), status=expected)
        if expected == 200:
            assert data['totalCount'] == 0 and data['collection'] == [], 'Known leaf must remain empty'
        # Ordinary unpinned BioPortal retrieval uses BioPortal. Pins and other authorities require local data.
        pinned = branch(iri, 'descendant-of')
        pinned['branches'][0]['version'] = UBERON_VERSION
        data = request('retrieve pinned branch ' + iri, '/bioportal/integrated-retrieve',
                       {'valueConstraints': pinned, 'limit': 10, 'offset': 0}, status=expected)
        if expected == 200:
            assert data['totalCount'] == 0 and data['collection'] == []
    remote_leaf = request('retrieve unpinned known leaf', '/bioportal/integrated-retrieve',
                          {'valueConstraints': branch(HEART, 'descendant-of'), 'limit': 10, 'offset': 0})
    assert remote_leaf['totalCount'] == 0 and remote_leaf['collection'] == [], 'BioPortal empty descendants must remain a valid empty page'
    old = integrated(ontology('NCIT', OLD_NCIT), 'cancer')
    assert CANCER not in [x['@id'] for x in old['collection']], 'Old NCIT pin unexpectedly gained enriched names'
    prefix = ('http://purl.obolibrary.org/obo/NCBITaxon_' if obo_taxonomy
              else 'http://purl.bioontology.org/ontology/NCBITAXON/')
    classes = '/bioportal/ontologies/NCBITAXON/classes/'
    for suffix in ['561', '9606', '131567', '10239']:
        iri = prefix + suffix
        data = request('taxon ' + suffix, classes + urllib.parse.quote(iri, safe=''))
        assert data['@id'] == iri
        data = request('taxon membership ' + suffix, '/bioportal/validate-term',
                       {'termIri': iri, 'valueConstraints': ontology('NCBITAXON')})
        assert data['status'] == 'passed', 'Taxon membership failed'
    iri = prefix + '561'
    taxon = constraints(branches=[{'acronym': 'NCBITAXON', 'source': 'NCBITAXON',
                                  'uri': iri, 'name': 'Escherichia', 'maxDepth': 0}])
    assert integrated(taxon)['totalCount'] > 0, 'Taxon branch became empty'
    roots = request('taxon roots', classes + 'roots')
    assert prefix in json.dumps(roots), 'Taxon roots use an incompatible identifier namespace'
    tree = request('taxon tree', classes + urllib.parse.quote(iri, safe='') + '/tree')
    assert iri in json.dumps(tree), 'Taxon tree lost the selected identifier'
    assert search('NCBITAXON', 'Homo sapiens')['collection'][0]['@id'] == prefix + '9606'
    if obo_taxonomy:
        for name, rule in [('branch', taxon), ('ontology', ontology('NCBITAXON'))]:
            data = request('unpinned taxon ' + name, '/bioportal/integrated-retrieve',
                           {'valueConstraints': rule, 'limit': 10, 'offset': 0})
            assert data['collection'] and all(row['@id'].startswith(prefix) for row in data['collection'])
            assert integrated(rule)['totalCount'] == data['totalCount']
    print(f'PASS: {len(records)} live requests and all compatibility assertions', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', default='https://terminology.staging.metadatacenter.org')
    parser.add_argument('--key-file', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--obo-taxonomy', action='store_true', help='Verify the migrated NCBITAXON routes')
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    run(args.base_url, args.key_file.expanduser().read_text().strip(), args.output, args.obo_taxonomy)
