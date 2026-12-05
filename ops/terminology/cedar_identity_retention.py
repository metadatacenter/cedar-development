#!/usr/bin/env python3
"""Read-only gate: an identity promotion may change only its reviewed catalog rows.

Run after RepairSourceIdentity, before swapping a candidate into service. This
independent gate compares every table, including tables it does not yet know.
Snapshot file/evidence hashes are checked by RepairSourceIdentity itself.
"""
import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_catalog(path):
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        require(db.execute('pragma quick_check').fetchone()[0] == 'ok', 'Invalid catalog')
        result = {}
        for (name,) in db.execute("select name from sqlite_master where type='table'"):
            quoted = '"' + name.replace('"', '""') + '"'
            cursor = db.execute('select * from ' + quoted)
            result[name] = ([c[0] for c in cursor.description], [dict(r) for r in cursor])
        return result


def verify(baseline, candidate, plan):
    expected = read_catalog(baseline)
    actual = read_catalog(candidate)
    identity_columns = ['acronym', 'version_id', 'name', 'iri', 'raw_namespace']
    expected.setdefault('snapshot_identity', (identity_columns, []))
    sources = {r['acronym']: r for r in expected['ontology_source'][1]}
    tags = {(r['acronym'], r['tag']): r for r in expected['version_tag'][1]}
    identities = {(r['acronym'], r['version_id']): r for r in expected['snapshot_identity'][1]}
    ontologies = {r['iri']: r for r in expected['ontology'][1]}
    seen = set()
    for review in plan['sources']:
        acronym = review['acronym']
        require(acronym not in seen, 'Duplicate reviewed source')
        seen.add(acronym)
        held = {r['version_id'] for r in expected['snapshot'][1] if r['acronym'] == acronym}
        versions = {r['versionId']: r for r in review['versions']}
        require(len(versions) == len(review['versions']), 'Duplicate reviewed version')
        require(held == set(versions) and review['targetVersion'] in held,
                'Incomplete history review: ' + acronym)
        require(tags[(acronym, 'latest')]['version_id'] == review['expectedCurrent'],
                'Current version changed: ' + acronym)
        for version, row in versions.items():
            new = dict(acronym=acronym, version_id=version, name=row['name'],
                       iri=row['iri'], raw_namespace=row['rawNamespace'])
            key = (acronym, version)
            require(key not in identities or identities[key] == new,
                    'Historical identity would be overwritten: ' + acronym)
            identities[key] = new
        target = versions[review['targetVersion']]
        sources[acronym].update(name=target['name'], iri=target['iri'], raw_namespace=target['rawNamespace'])
        tags[(acronym, 'latest')]['version_id'] = review['targetVersion']
        ontologies.setdefault(target['iri'], dict(iri=target['iri'], name=target['name']))
    require(bool(seen), 'Empty review')
    expected['snapshot_identity'] = (identity_columns, list(identities.values()))
    expected['ontology'] = (expected['ontology'][0], list(ontologies.values()))
    require(set(expected) == set(actual), 'Catalog tables changed unexpectedly')
    counts = {}
    for name, (columns, rows) in expected.items():
        candidate_columns, candidate_rows = actual[name]
        require(columns == candidate_columns, 'Columns changed: ' + name)
        encode = lambda records: Counter(tuple(r[c] for c in columns) for r in records)
        require(encode(rows) == encode(candidate_rows), 'Unreviewed catalog change: ' + name)
        counts[name] = len(candidate_rows)
    return dict(result='passed', reviewedSources=sorted(seen), tableRows=counts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline')
    parser.add_argument('candidate')
    parser.add_argument('review')
    args = parser.parse_args()
    print(json.dumps(verify(args.baseline, args.candidate, json.loads(Path(args.review).read_text())), indent=2))


if __name__ == '__main__':
    main()
