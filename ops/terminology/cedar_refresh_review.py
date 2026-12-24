#!/usr/bin/env python3
"""Compare server-discovered changes with retained batch snapshots. Never issue approvals."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3

from cedar_refresh_batch import (archive_issues, archived_download_sha, latest_snapshot, other_systems,
                                 read_db, sha, snapshot_row, store_file, write_json)


def compare(before, after):
    with closing(read_db(after)) as db:
        db.execute("ATTACH DATABASE ? AS old", (before.resolve().as_uri() + '?mode=ro',))
        def count(query):
            return db.execute(query).fetchone()[0]
        return dict(
            previousClasses=count("SELECT count(*) FROM old.concept"),
            candidateClasses=count("SELECT count(*) FROM main.concept"),
            removed=count("SELECT count(*) FROM (SELECT iri FROM old.concept EXCEPT SELECT iri FROM main.concept)"),
            removedProperties=count("SELECT count(*) FROM (SELECT iri FROM old.ontology_property EXCEPT SELECT iri FROM main.ontology_property)"),
            changedLabels=count("""SELECT count(*) FROM old.concept o JOIN main.concept n USING(iri)
                                   WHERE o.pref_label IS NOT n.pref_label"""),
            lostDefinitions=count("""SELECT count(*) FROM old.concept o JOIN main.concept n USING(iri)
                WHERE EXISTS(SELECT 1 FROM old.definition WHERE concept_id=o.id)
                  AND NOT EXISTS(SELECT 1 FROM main.definition WHERE concept_id=n.id)"""),
            parserErrors=count("SELECT count(*) FROM main.concept WHERE iri GLOB 'http://org.semanticweb.owlapi/error#*'"))


def verify(entry, baseline, event, snapshot, evidence):
    source = entry['source']
    name, backend = source['acronym'], source['provider']
    if source.get('sourceSystem', 'bioportal') != 'bioportal':
        raise ValueError('Review requires a BioPortal-addressed source')
    target = entry['result']['upstream']
    observed = str(event['submission_id']) if backend == 'bioportal' else event['raw_file_hash']
    if not target or observed != target or event['status'] != 'succeeded' or event['kind'] != 'ingest':
        raise ValueError('No successful ingest of the discovered release')
    for row in (baseline, event, snapshot):
        if ('source_system' in row.keys() and row['source_system'] != 'bioportal') or (
                row['acronym'] != name or row['backend'] != backend):
            raise ValueError('Source identity mismatch')
    if baseline['version_id'] != source['version'] or evidence['oldVersion'] != source['version']:
        raise ValueError('Served version changed')
    if (evidence['acronym'] != name or event['id'] != evidence['eventId'] or
            event['version_id'] != snapshot['version_id'] or snapshot['version_id'] != evidence['version']):
        raise ValueError('Candidate evidence mismatch')


def review(entry, catalog, candidate, checks):
    name = entry['source']['acronym']
    if not re.fullmatch(r'[A-Za-z0-9_.-]+', name):
        raise ValueError('Invalid source filename')
    evidence = json.loads((checks / (name + '.json')).read_text())
    with closing(read_db(catalog)) as live, closing(read_db(candidate)) as stage:
        if other_systems(live, name) or other_systems(stage, name):
            raise ValueError('Ambiguous source system for ' + name)
        baseline = latest_snapshot(live, name)
        event = stage.execute('SELECT * FROM ingest_event WHERE id=?', (evidence['eventId'],)).fetchone()
        snapshot = snapshot_row(stage, name, evidence['version'])
    if any(row is None for row in (baseline, event, snapshot)):
        raise ValueError('Missing baseline, event or candidate')
    verify(entry, baseline, event, snapshot, evidence)
    before = store_file(catalog, baseline['file_path'])
    after = store_file(candidate, snapshot['file_path'])
    raw = store_file(candidate, event['raw_file_path'])
    if (sha(before) != evidence['baselineHash'] or sha(after) != evidence['snapshotHash'] or
            archived_download_sha(raw) != event['raw_file_hash']):
        raise ValueError('Snapshot or raw download hash mismatch')
    metrics = compare(before, after)
    reasons = list(evidence['issues']) + archive_issues(raw)
    for key in ('removed', 'removedProperties', 'lostDefinitions', 'parserErrors'):
        if metrics[key]:
            reasons.append(key)
    if metrics['changedLabels'] > max(20, metrics['previousClasses'] * .2):
        reasons.append('label churn')
    if baseline['license_tier'] != snapshot['license_tier']:
        reasons.append('license changed')
    return dict(acronym=name, provider=event['backend'], upstream=entry['result']['upstream'],
                previous=baseline['version_id'], candidate=snapshot['version_id'], rawHash=event['raw_file_hash'],
                status='hold' if reasons else 'manual review', reasons=sorted(set(reasons)), **metrics)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ('catalog', 'candidate', 'checks', 'output'):
        parser.add_argument('--' + field, type=Path, required=True)
    args = parser.parse_args()
    state = args.catalog.with_name(args.catalog.name + '.refresh') / 'state.sqlite'
    with closing(read_db(state)) as db:
        entries = [json.loads(row[0]) for row in db.execute('SELECT entry FROM checks ORDER BY acronym')]
    rows = []
    for entry in entries:
        if entry['result']['status'] != 'Changed':
            continue
        name = entry['source']['acronym']
        try:
            row = review(entry, args.catalog, args.candidate, args.checks)
        except (ValueError, KeyError, OSError, sqlite3.Error) as exc:
            row = dict(acronym=name, status='unverified', error=str(exc))
        rows.append(row)
        print(name, row['status'], row.get('error', ''), flush=True)
    write_json(args.output, rows)
    return int(any(row['status'] == 'unverified' for row in rows))


if __name__ == '__main__':
    raise SystemExit(main())
