#!/usr/bin/env python3
"""Read-only gate: an identity promotion may change only its reviewed catalog rows.

Run after RepairSourceIdentity, before swapping a candidate into service. This
independent gate compares every table, including tables it does not yet know.
Earlier tag history must be retained, with one event added for each reviewed move of latest.
Reviews address BioPortal sources. Rows of any other source system must be unchanged.
Snapshot file/evidence hashes are checked by RepairSourceIdentity itself.
"""
import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3

import cedar_tag_history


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


def verify_history(expected, actual, moves):
    """Take the tag history out of both catalogs and require the reviewed moves to be its only addition."""
    columns = list(cedar_tag_history.COLUMNS)
    histories = []
    for catalog in (expected, actual):
        held, rows = catalog.pop(cedar_tag_history.TABLE, (columns, []))
        require(held == columns, 'Columns changed: ' + cedar_tag_history.TABLE)
        histories.append(sorted(rows, key=lambda r: r['id']))
    added = [tuple(e[c] for c in columns[1:-1]) for e in cedar_tag_history.added_events(*histories)]
    require(Counter(added) == Counter(('bioportal', acronym, 'latest', previous, target, 'identity-review')
                                      for acronym, previous, target in moves),
            'Tag history does not match the reviewed moves')
    return len(histories[1])


def verify(baseline, candidate, plan):
    expected = read_catalog(baseline)
    actual = read_catalog(candidate)
    # Every row of a catalog without source_system is BioPortal's.
    scope = {'source_system': 'bioportal'} if 'source_system' in expected['version_tag'][0] else {}
    def bioportal(table):
        return [r for r in expected[table][1] if r.get('source_system', 'bioportal') == 'bioportal']
    identity_columns = [*scope, 'acronym', 'version_id', 'name', 'iri', 'raw_namespace']
    expected.setdefault('snapshot_identity', (identity_columns, []))
    sources = {r['acronym']: r for r in bioportal('ontology_source')}
    tags = {(r['acronym'], r['tag']): r for r in bioportal('version_tag')}
    identities = {(r['acronym'], r['version_id']): r for r in bioportal('snapshot_identity')}
    ontologies = {r['iri']: r for r in expected['ontology'][1]}
    seen = set()
    moves = []
    for review in plan['sources']:
        acronym = review['acronym']
        require(acronym not in seen, 'Duplicate reviewed source')
        seen.add(acronym)
        held = {r['version_id'] for r in bioportal('snapshot') if r['acronym'] == acronym}
        versions = {r['versionId']: r for r in review['versions']}
        require(len(versions) == len(review['versions']), 'Duplicate reviewed version')
        require(held == set(versions) and review['targetVersion'] in held,
                'Incomplete history review: ' + acronym)
        require(tags[(acronym, 'latest')]['version_id'] == review['expectedCurrent'],
                'Current version changed: ' + acronym)
        for version, row in versions.items():
            new = dict(scope, acronym=acronym, version_id=version, name=row['name'],
                       iri=row['iri'], raw_namespace=row['rawNamespace'])
            key = (acronym, version)
            require(key not in identities or identities[key] == new,
                    'Historical identity would be overwritten: ' + acronym)
            if key not in identities:
                identities[key] = new
                expected['snapshot_identity'][1].append(new)
        target = versions[review['targetVersion']]
        sources[acronym].update(name=target['name'], iri=target['iri'], raw_namespace=target['rawNamespace'])
        tags[(acronym, 'latest')]['version_id'] = review['targetVersion']
        if review['targetVersion'] != review['expectedCurrent']:
            moves.append((acronym, review['expectedCurrent'], review['targetVersion']))
        ontologies.setdefault(target['iri'], dict(iri=target['iri'], name=target['name']))
    require(bool(seen), 'Empty review')
    expected['ontology'] = (expected['ontology'][0], list(ontologies.values()))
    counts = {cedar_tag_history.TABLE: verify_history(expected, actual, moves)}
    require(set(expected) == set(actual), 'Catalog tables changed unexpectedly')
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
