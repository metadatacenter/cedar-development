#!/usr/bin/env python3
"""Read-only BioPortal searchable-release audit for locally served allowlists.

Run under the normal CEDAR profile; credentials stay in headers. Matching submission IDs
establish source freshness, not extraction correctness or arbitrary-provider equivalence.
A newer upload is not necessarily searchable.
"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request


def select_searchable(submissions):
    """Require the latest parsed graph and latest search index to name one release.

    Never fall back to max(submissionId) when processing status is absent.
    """
    if not isinstance(submissions, list):
        return {'error': 'Unexpected submission response shape'}
    rows = [s for s in submissions if isinstance(s, dict)
            and type(s.get('submissionId')) is int and s['submissionId'] > 0]
    if not rows:
        return {'error': 'No submission metadata'}
    def statuses(row):
        value = row.get('submissionStatus', [])
        return set(value) if isinstance(value, list) and all(isinstance(x, str) for x in value) else set()
    def newest(status):
        eligible = [r for r in rows if status in statuses(r) and 'ARCHIVED' not in statuses(r)]
        return max(eligible, key=lambda r: r['submissionId']) if eligible else None
    uploaded = max(rows, key=lambda r: r['submissionId'])
    parsed, indexed = newest('RDF'), newest('INDEXED')
    provenance = {'latestUploadedSubmissionId': uploaded['submissionId'],
                  'latestUploadedStatus': sorted(statuses(uploaded)),
                  'latestParsedSubmissionId': parsed['submissionId'] if parsed else None,
                  'latestIndexedSubmissionId': indexed['submissionId'] if indexed else None}
    if parsed is None or indexed is None:
        return dict(provenance, error='No verified parsed and indexed submission')
    if parsed['submissionId'] != indexed['submissionId']:
        return dict(provenance, error='Latest parsed and indexed submissions differ')
    errors = {s for s in statuses(parsed) if s.startswith('ERROR')}
    # Diff generation and annotator indexing are separate from class/search serving.
    # Keep these visible, but do not mistake them for a failed class-search release.
    provenance['nonblockingProcessingErrors'] = sorted(errors & {'ERROR_DIFF', 'ERROR_ANNOTATOR'})
    if errors - {'ERROR_DIFF', 'ERROR_ANNOTATOR'}:
        return dict(provenance, error='Selected submission reports a processing error')
    return dict(provenance, **{k: parsed.get(k) for k in
        ['submissionId', 'version', 'released', 'hasOntologyLanguage', 'submissionStatus']})


def latest(acronym, key):
    url = 'https://data.bioontology.org/ontologies/' + urllib.parse.quote(acronym, safe='') + '/submissions?display=submissionId,version,released,hasOntologyLanguage,submissionStatus'
    for attempt in range(3):
        try:
            request = urllib.request.Request(url, headers={'Authorization': 'apikey token=' + key,
                'Accept': 'application/json', 'User-Agent': 'CEDAR-catalog-freshness/1'})
            with urllib.request.urlopen(request, timeout=30) as response:
                submissions = json.load(response)
            return select_searchable(submissions)
        except urllib.error.HTTPError as error:
            if error.code in (429, 502, 503, 504) and attempt < 2:
                time.sleep(2 * (attempt + 1))
                continue
            return {'error': 'HTTP ' + str(error.code)}
        except (OSError, ValueError) as error:
            if attempt < 2:
                time.sleep(1)
                continue
            return {'error': type(error).__name__}


def inspect(row, key):
    upstream = latest(row['acronym'], key)
    if 'error' in upstream:
        status = 'upstream_unverified'
    elif row['backend'] != 'bioportal':
        status = 'different_provider_unverified'
    elif row['observedSubmission'] is None:
        status = 'local_provenance_unverified'
    elif row['observedSubmission'] == upstream['submissionId']:
        status = 'same_submission'
    elif row['observedSubmission'] < upstream['submissionId']:
        status = 'behind_upstream'
    else:
        status = 'upstream_older_than_local'
    return dict(row, upstream=upstream, status=status)


def has_source_system(con, table):
    return any(row[1] == 'source_system' for row in con.execute('PRAGMA main.table_info(' + table + ')'))


def bioportal_only(con, table, alias=None):
    """SQL prefix limiting a table to BioPortal. Every row of a table without source_system is BioPortal's."""
    return f"{alias or table}.source_system='bioportal' AND " if has_source_system(con, table) else ''


def bioportal_allowlist(tokens):
    """Bare acronyms use BioPortal. Explicitly named other systems have a different refresh path."""
    result = set()
    for token in tokens:
        system, sep, acronym = token.strip().partition(':')
        if sep and system.strip().lower() != 'bioportal':
            continue
        name = (acronym if sep else system).strip()
        if name:
            result.add(name)
    return result


def local_releases(con, allowed):
    """A tag and an observation must belong to the same authority as their snapshot."""
    records = []
    query = f"""SELECT s.acronym,s.version_id,s.backend,s.submission_id,s.declared_version,
            s.released_at,s.ingested_at,s.class_count,
            (SELECT MAX(e.submission_id) FROM ingest_event e WHERE {bioportal_only(con, 'ingest_event', 'e')}
             e.acronym=s.acronym AND e.version_id=s.version_id AND e.backend='bioportal'
             AND e.status='succeeded') observed
            FROM snapshot s JOIN version_tag t USING(acronym,version_id)
            WHERE {bioportal_only(con, 'snapshot', 's')} {bioportal_only(con, 'version_tag', 't')} t.tag='latest'"""
    for r in con.execute(query):
        row = dict(r)
        if row['acronym'] not in allowed:
            continue
        candidates = [x for x in [row.pop('observed'), row['submission_id']] if x is not None]
        row['observedSubmission'] = max(candidates) if candidates else None
        records.append(row)
    return records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--catalog', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--workers', type=int, default=3, choices=range(1, 5))
    args = parser.parse_args()
    key = os.environ.get('CEDAR_BIOPORTAL_API_KEY') or os.environ.get('BIOPORTAL_API_KEY')
    if not key:
        parser.error('Source the normal CEDAR profile to supply CEDAR_BIOPORTAL_API_KEY')
    allowed = set()
    for name in ['CEDAR_TERMINOLOGY_LOCAL_ONTOLOGIES', 'CEDAR_TERMINOLOGY_LOCAL_ROOTS_ONTOLOGIES']:
        allowed.update(bioportal_allowlist(os.environ.get(name, '').split(',')))
    if not allowed:
        parser.error('No local allowlist found in the normal CEDAR environment')
    con = sqlite3.connect(args.catalog.resolve().as_uri() + '?mode=ro', uri=True)
    con.row_factory = sqlite3.Row
    try:
        records = local_releases(con, allowed)
    finally:
        con.close()
    report = {'startedUtc': datetime.now(timezone.utc).isoformat(), 'catalog': str(args.catalog.resolve()),
              'selectionPolicy': 'latest RDF and INDEXED must identify the same submission; never highest upload alone',
              'allowlistedSources': len(allowed), 'missingCatalogSources': sorted(allowed - {r['acronym'] for r in records}),
              'rows': []}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    def save():
        report['counts'] = dict(Counter(r['status'] for r in report['rows']))
        args.output.write_text(json.dumps(report, indent=2) + '\n')
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(inspect, row, key) for row in records]
        for future in as_completed(futures):
            report['rows'].append(future.result())
            if len(report['rows']) % 50 == 0:
                save()
                print(f"Checked {len(report['rows'])}/{len(records)}: {report['counts']}", flush=True)
    report['rows'].sort(key=lambda r: r['acronym'].casefold())
    report['finishedUtc'] = datetime.now(timezone.utc).isoformat()
    save()
    print(json.dumps({'checked': len(records), 'counts': report['counts'],
                      'missingCatalogSources': report['missingCatalogSources']}), flush=True)


if __name__ == '__main__':
    main()
