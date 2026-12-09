#!/usr/bin/env python3
"""Read-only paired searches using the legacy CEDAR picker's actual request shapes.

Result-window comparisons are diagnostic, not full-ontology recall measurements.
API keys are read into headers only and never retained in the report.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HEART = 'http://purl.obolibrary.org/obo/UBERON_0000948'
CANCER = 'http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#C9305'
PROBES = [
    ('preferred label', 'UBERON', 'heart', HEART),
    ('case', 'UBERON', 'HEART', HEART),
    ('synonym', 'UBERON', 'cardium', HEART),
    ('CURIE', 'UBERON', 'UBERON:0000948', HEART),
    ('full IRI', 'UBERON', HEART, HEART),
    ('phrase', 'UBERON', 'cardiac muscle', None),
    ('reordered phrase', 'UBERON', 'muscle cardiac', None),
    ('synonym enrichment', 'NCIT', 'cancer', CANCER),
    ('preferred label', 'NCIT', 'melanoma', None),
    ('typed prefix', 'NCIT', 'melan', None),
    ('disease', 'DOID', 'diabetes', None),
    ('process', 'GO', 'biological process', None),
    ('broad anatomy', 'HP', 'heart', None),
    ('assay', 'OBI', 'assay', None),
    ('legacy identifier', 'NCBITAXON', 'Homo sapiens',
     'http://purl.bioontology.org/ontology/NCBITAXON/9606'),
    ('no match', 'UBERON', 'cedarzznomatch20261204', None),
    ('local empty-search fallback', 'LC-MEDIA', 'audio',
     'http://id.loc.gov/vocabulary/mediaTypes/s'),
    ('local empty-search fallback', 'LC-MEDIA', 'microscopic',
     'http://id.loc.gov/vocabulary/mediaTypes/p'),
    ('escaped label', 'CHEBI', '11\'-[2-amino-3-(4\\\"-O-methyl-alpha-ribopyranosyloxy)phenyl]undecanoic acid',
     'http://purl.obolibrary.org/obo/CHEBI_224836'),
]
FRESHNESS_PROBES = [
    ('NCIT', 'Mismatch Repair Cancer Syndrome 1',
     'http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#C229034'),
    ('NCIT', 'Mismatch Repair Cancer Syndrome 2',
     'http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#C229035'),
    ('NCIT', 'Mismatch Repair Cancer Syndrome 3',
     'http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#C229036'),
    ('NCIT', 'Melanoma-Associated Antigen D2',
     'http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#C228112'),
    ('DOID', 'microcephaly, epilepsy, and diabetes syndrome',
     'http://purl.obolibrary.org/obo/DOID_0070829'),
    ('DOID', 'microcephaly, epilepsy, and diabetes syndrome 1',
     'http://purl.obolibrary.org/obo/DOID_0070830'),
    ('DOID', 'microcephaly, epilepsy, and diabetes syndrome 2',
     'http://purl.obolibrary.org/obo/DOID_0070831'),
]


def identity(term):
    return (term.get('source', '').rstrip('/').split('/')[-1], term.get('@id'))


def compact(term):
    return {'source': identity(term)[0], 'iri': term.get('@id'),
            'label': term.get('prefLabel'), 'definition': term.get('definition'),
            'matchedSynonyms': term.get('matchedSynonyms')}


def request(base, key, path, params=None, body=None):
    url = base.rstrip('/') + path
    if params:
        url += '?' + urllib.parse.urlencode(params)
    started = time.monotonic()
    try:
        req = urllib.request.Request(url, headers={'Authorization': 'apiKey ' + key,
            'Accept': 'application/json', 'Content-Type': 'application/json',
            'User-Agent': 'curl/8.7.1'},
            data=None if body is None else json.dumps(body).encode())
        with urllib.request.urlopen(req, timeout=60) as response:
            result = {'status': response.status, 'response': json.load(response)}
    except urllib.error.HTTPError as error:
        result = {'status': error.code, 'error': error.read().decode(errors='replace')[:1000]}
    except (OSError, ValueError) as error:
        result = {'status': None, 'error': type(error).__name__ + ': ' + str(error)}
    return dict(result, url=url, seconds=round(time.monotonic() - started, 3))


def compare(case, old, new):
    a, b = [x.get('response', {}).get('collection', []) for x in (old, new)]
    ai, bi = list(map(identity, a)), list(map(identity, b))
    target = case['target']
    def rank(rows):
        return next((i + 1 for i, t in enumerate(rows) if t.get('@id') == target), None)
    ar, br = rank(a), rank(b)
    exact = [t for t in a if (t.get('prefLabel') or '').casefold() == case['query'].casefold()]
    lost_exact = [compact(t) for t in exact if identity(t) not in bi]
    demoted_exact = [compact(t) for t in exact if identity(t) in ai[:10]
                     and identity(t) in bi and identity(t) not in bi[:10]]
    definition_losses = [compact(t) for t in a[:10] if t.get('definition')
                         and identity(t) in bi and not b[bi.index(identity(t))].get('definition')]
    reasons = []
    if old['status'] != 200 or new['status'] != 200:
        reasons.append('HTTP failure; equivalence not established')
    if target and ar and (not br or (ar <= 10 and br > 10)):
        reasons.append('known target lost or moved outside first ten')
    if target and (case['mode'] != 'values' or case['category'] == 'local empty-search fallback') and (not br or br > 10):
        reasons.append('required target absent from first ten')
    if lost_exact:
        reasons.append('old exact preferred-label result absent from new first 500')
    if demoted_exact:
        reasons.append('old exact preferred-label result moved outside first ten')
    if definition_losses:
        reasons.append('definition lost for shared old top-ten result')
    if case['category'] == 'no match' and b:
        reasons.append('sentinel unexpectedly matched')
    # These two source-backed LC-MEDIA terms are deliberate additions when BioPortal has no hits.
    # Require the exact singleton result; this exception must not excuse losses, wrong IDs or extras.
    expected_local_fallback = (case['category'] == 'local empty-search fallback'
        and case['source'] == 'LC-MEDIA' and old['status'] == new['status'] == 200
        and old.get('response', {}).get('totalCount') == 0 and not a
        and not old.get('response', {}).get('countCapped')
        and new.get('response', {}).get('totalCount') == 1
        and len(b) == 1 and b[0].get('@id') == target
        and (b[0].get('prefLabel') or '').casefold() == case['query'].casefold())
    if (case['mode'] == 'values' or case['category'] == 'fallback control') and ai != bi and not expected_local_fallback:
        reasons.append('BioPortal fallback returned different ordered identifiers')
    return {'reviewReasons': reasons, 'expectedLocalFallback': expected_local_fallback, 'oldTotal': old.get('response', {}).get('totalCount'),
            'newTotal': new.get('response', {}).get('totalCount'),
            'oldReturned': len(a), 'newReturned': len(b),
            'targetRankOld': ar, 'targetRankNew': br,
            'sameOrderedIdentities': ai == bi,
            'topTenShared': len(set(ai[:10]) & set(bi[:10])),
            'oldTopTenRetainedInNewWindow': len(set(ai[:10]) & set(bi)),
            'oldTopTenSize': len(set(ai[:10])),
            'oldTopTen': list(map(compact, a[:10])), 'newTopTen': list(map(compact, b[:10])),
            'lostExactLabels': lost_exact, 'demotedExactLabels': demoted_exact,
            'lostDefinitions': definition_losses,
            'missingOldTopThree': [compact(t) for t in a[:3] if identity(t) not in bi]}



def expected_local_selection_addition(row):
    """LC-MEDIA's source-backed additions also have no class-detail response upstream."""
    labels = {'http://id.loc.gov/vocabulary/mediaTypes/s': 'audio',
              'http://id.loc.gov/vocabulary/mediaTypes/p': 'microscopic'}
    new = row['new'].get('response', {})
    return (row['source'] == 'LC-MEDIA' and row['iri'] in labels
        and row['old']['status'] == 404 and row['new']['status'] == 200
        and new.get('@id') == row['iri'] and new.get('prefLabel') == labels[row['iri']]
        and new.get('ontology') == 'LC-MEDIA' and new.get('type') == 'OntologyClass')


def selection_requires_review(row):
    return ((row['old']['status'] != 200 or row['new']['status'] != 200)
            and not expected_local_selection_addition(row))

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--old-url', default='https://terminology.metadatacenter.org')
    parser.add_argument('--new-url', default='https://terminology.staging.metadatacenter.org')
    parser.add_argument('--old-key', type=Path, default=Path.home() / '.cedar-prod-martin-key')
    parser.add_argument('--new-key', type=Path, default=Path.home() / '.cedar-staging-martin-key')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--section', choices=['authoring', 'autocomplete', 'freshness', 'all'], default='all')
    parser.add_argument('--fail-on-regression', action='store_true',
                        help='Exit nonzero for compatibility flags or failed selection lookups; ranking/count differences alone remain informational')
    args = parser.parse_args()
    keys = [p.expanduser().read_text().strip() for p in (args.old_key, args.new_key)]
    cases = []
    if args.section in ['authoring', 'all']:
        for category, source, query, target in PROBES:
            for mode, scope in [('type', 'classes'), ('values', 'classes,values')]:
                cases.append(dict(category=category, source=source, query=query, target=target,
                                  mode=mode, scope=scope))
        for source in ['', 'NCIT,DOID']:
            cases.append(dict(category='fallback control', source=source, query='melanoma',
                              target=None, mode='type', scope='classes'))
        # The picker's default search names no source. BioPortal omits matchType from some
        # hits for this CURIE, which once made both servers answer HTTP 500.
        for mode, scope in [('type', 'classes'), ('values', 'classes,values')]:
            cases.append(dict(category='unscoped CURIE', source='', query='UBERON:0000948',
                              target=None, mode=mode, scope=scope))
    if args.section in ['autocomplete', 'all']:
        for category, source, query, target in PROBES:
            if (source, query) in [('UBERON', 'heart'), ('UBERON', 'cardium'),
                    ('UBERON', 'UBERON:0000948'), ('NCIT', 'cancer'),
                    ('NCIT', 'melan'), ('NCBITAXON', 'Homo sapiens')]:
                cases.append(dict(category=category, source=source, query=query, target=target,
                                  mode='autocomplete', scope='classes', suggest=True))
    if args.section in ['freshness', 'all']:
        for source, query, target in FRESHNESS_PROBES:
            for mode, scope in [('type', 'classes'), ('values', 'classes,values')]:
                cases.append(dict(category='catalog freshness', source=source, query=query,
                                  target=target, mode=mode, scope=scope))
    report = {'startedUtc': datetime.now(timezone.utc).isoformat(),
              'oldUrl': args.old_url, 'newUrl': args.new_url,
              'scope': 'Legacy picker and ontology autocomplete: first 500, top-ten visibility; GET and read-only POST /validate-term; not full recall',
              'cases': [], 'selectionDetails': [], 'membershipDetails': []}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    def save():
        args.output.write_text(json.dumps(report, indent=2) + '\n')
    with ThreadPoolExecutor(max_workers=2) as pool:
        for case in cases:
            params = dict(q=case['query'], sources=case['source'], scope=case['scope'], limit=500, offset=0)
            if case.get('suggest'):
                params['suggest'] = 'true'
            futures = [pool.submit(request, base, key, '/bioportal/search', params)
                       for base, key in zip([args.old_url, args.new_url], keys)]
            old, new = [f.result() for f in futures]
            comparison = compare(case, old, new)
            report['cases'].append(dict(case, old=old, new=new, comparison=comparison))
            save()
            print(f"{case['mode']:6} {case['source'] or 'ALL':10} {case['query']}: "
                  f"{comparison['oldTotal']} -> {comparison['newTotal']}; "
                  f"top10 shared {comparison['topTenShared']}; "
                  f"review={comparison['reviewReasons']}", flush=True)
        # Can a selected term still be resolved? Also distinguish missing content from search matching.
        selections = {('UBERON', HEART), ('NCIT', CANCER),
                      ('NCBITAXON', 'http://purl.bioontology.org/ontology/NCBITAXON/9606')}
        for row in report['cases']:
            selections.update((t['source'], t['iri']) for t in row['comparison']['missingOldTopThree'])
            if row['target'] and row['source'] and ',' not in row['source']:
                selections.add((row['source'], row['target']))
        for source, iri in sorted(selections):
            if not source or not iri:
                continue
            path = '/bioportal/ontologies/' + urllib.parse.quote(source, safe='') + '/classes/' + urllib.parse.quote(iri, safe='')
            futures = [pool.submit(request, base, key, path)
                       for base, key in zip([args.old_url, args.new_url], keys)]
            old, new = [f.result() for f in futures]
            report['selectionDetails'].append(dict(source=source, iri=iri, old=old, new=new))
            save()
        if args.section in ['freshness', 'all']:
            for source, label, iri in FRESHNESS_PROBES:
                body = {'termIri': iri, 'valueConstraints': {'ontologies': [
                    {'acronym': source, 'uri': 'http://data.bioontology.org/ontologies/' + source}],
                    'classes': [], 'branches': [], 'valueSets': []}}
                futures = [pool.submit(request, base, key, '/bioportal/validate-term', body=body)
                           for base, key in zip([args.old_url, args.new_url], keys)]
                old, new = [f.result() for f in futures]
                report['membershipDetails'].append(dict(source=source, iri=iri, old=old, new=new))
                save()
    report['finishedUtc'] = datetime.now(timezone.utc).isoformat()
    report['reviewCount'] = sum(bool(c['comparison']['reviewReasons']) for c in report['cases'])
    report['expectedSelectionAdditions'] = sum(expected_local_selection_addition(x) for x in report['selectionDetails'])
    report['selectionReviewCount'] = sum(selection_requires_review(x) for x in report['selectionDetails'])
    report['membershipReviewCount'] = sum(any(r['status'] != 200 or
        r.get('response', {}).get('status') != 'passed' for r in [x['old'], x['new']])
        for x in report['membershipDetails'])
    save()
    print(f"Completed {len(cases)} paired searches; {report['reviewCount']} require review; "
          f"{len(report['selectionDetails'])} paired class lookups; "
          f"{report['membershipReviewCount']} membership checks require review", flush=True)
    if args.fail_on_regression and (report['reviewCount'] or report['selectionReviewCount']
                                    or report['membershipReviewCount']):
        sys.exit(1)


if __name__ == '__main__':
    main()
