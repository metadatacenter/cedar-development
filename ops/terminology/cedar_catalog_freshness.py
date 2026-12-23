#!/usr/bin/env python3
"""Read-only BioPortal searchable-release audit for locally served allowlists.

Run under the normal CEDAR profile; credentials stay in headers. Matching submission IDs
establish source freshness, not extraction correctness or arbitrary-provider equivalence.
A newer upload is not necessarily searchable.

With --due-at, report which sources are due for a check at that instant instead. This mode is
offline. It needs no profile, reads an offline copy of the catalog with its .refresh directory
beside it, and never replaces a file. The same inputs and arguments produce the same report:

  cedar_catalog_freshness.py --catalog copy/catalog.sqlite --output due.json \\
    --due-at 2026-12-22T00:00:00Z --version-list-interval 1d --single-file-interval 30d \\
    --publisher-files <cedar-terminology-server-core>/src/main/resources/refresh-sources.properties
"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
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


def instant(value):
    result = datetime.fromisoformat(re.sub('Z$', '+00:00', value))
    if result.tzinfo is None:
        raise ValueError('Expected an explicit offset')
    return result.astimezone(timezone.utc)


def interval(value):
    match = re.fullmatch(r'([1-9]\d*)([mhd])', value)
    if not match:
        raise ValueError('Expected a positive number of minutes, hours or days, such as 12h')
    return timedelta(**{{'m': 'minutes', 'h': 'hours', 'd': 'days'}[match[2]]: int(match[1])})


def from_millis(value):
    return datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=value)


def publisher_keys(text):
    """Keys of the server's reviewed publisher files, each written provider.ACRONYM=url."""
    keys = set()
    for line in map(str.strip, text.splitlines()):
        if not line or line[0] in '#!':
            continue
        key, _, url = line.partition('=')
        if not url.strip():
            raise ValueError('Publisher file entry has no URL: ' + key)
        keys.add(key.strip())
    return keys


def discovery(provider, acronym, reviewed):
    """How the server's ReleaseProbe finds a release, or None when it has no adapter."""
    if provider == 'bioportal':
        return 'version_list'
    if f'{provider}.{acronym}' in reviewed or (
            provider == 'obofoundry' and re.fullmatch(r'[a-zA-Z0-9_-]+', acronym)):
        return 'single_file'
    return None


def served_sources(con):
    """The latest snapshot of every source, including systems the BioPortal audit leaves out."""
    snapshot, tag = [table + '.source_system' if has_source_system(con, table) else "'bioportal'"
                     for table in ('snapshot', 'version_tag')]
    return [dict(row) for row in con.execute(
        f"""SELECT {snapshot} source_system,snapshot.acronym,snapshot.version_id,snapshot.backend,
                snapshot.license_tier,snapshot.declared_version,snapshot.released_at,snapshot.ingested_at
            FROM snapshot JOIN version_tag ON version_tag.acronym=snapshot.acronym
              AND version_tag.version_id=snapshot.version_id AND {tag}={snapshot}
            WHERE version_tag.tag='latest' ORDER BY 2,1""")]


def exclusion(source, method, shared):
    if source['source_system'] == 'bioportal-current':
        return 'unversioned'
    if (source['license_tier'] or '').lower() != 'public':
        return 'not_public'
    # Saved checks and refresh plans identify a source by acronym alone.
    if source['source_system'] != 'bioportal' or method is None:
        return 'unsupported'
    return 'ambiguous_source_system' if shared else None


def next_check(source, entry, every, at):
    """Apply the server's rule to a saved check. Publication and ingest dates never affect it."""
    polling = dict(lastPolledAt=None, lastResult=None, failures=0, nextPollAt=None)
    if entry is None:
        return 'never_polled', polling
    if (entry['source']['provider'], entry['source']['version']) != (source['backend'], source['version_id']):
        return 'served_release_changed', polling
    checked = from_millis(entry['checked'])
    if checked > at:
        raise ValueError('Saved check is later than --due-at: ' + source['acronym'])
    following = checked + every
    if entry['failures']:
        following = min(following, from_millis(entry['next']))
    polling.update(lastPolledAt=checked.isoformat(), lastResult=entry['result']['status'],
                   failures=entry['failures'], nextPollAt=following.isoformat())
    if following > at:
        return None, polling
    return 'retry_after_failure' if entry['failures'] else 'interval_elapsed', polling


def select_due(sources, checks, reviewed, at, intervals):
    """Split served sources into due, waiting and excluded."""
    if intervals['single_file'] <= intervals['version_list']:
        raise ValueError('Single-file sources need a longer interval than version lists')
    systems = Counter(source['acronym'] for source in sources)
    report = dict(due=[], waiting=[], excluded=[])
    for source in sources:
        acronym = source['acronym']
        method = discovery(source['backend'], acronym, reviewed)
        row = dict(sourceSystem=source['source_system'], acronym=acronym, provider=source['backend'])
        if reason := exclusion(source, method, systems[acronym] > 1):
            report['excluded'].append(dict(row, reason=reason))
            continue
        reason, polling = next_check(source, checks.get(acronym), intervals[method], at)
        row.update(discovery=method, polling=polling, content=dict(
            versionId=source['version_id'], declaredVersion=source['declared_version'],
            releasedAt=source['released_at'], ingestedAt=source['ingested_at']))
        if reason:
            report['due'].append(dict(row, reason=reason))
        else:
            report['waiting'].append(row)
    # Like the server, put the longest overdue checks first and sources without a check last.
    report['due'].sort(key=lambda row: (row['polling']['nextPollAt'] is None,
                                        instant(row['polling']['nextPollAt'] or at.isoformat()), row['acronym']))
    return report


def due_report(catalog, publisher_files, at, intervals):
    state = catalog.with_name(catalog.name + '.refresh') / 'state.sqlite'
    inputs = dict(catalog=catalog, state=state, publisherFiles=publisher_files)
    digests = {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in inputs.items()}
    with closing(sqlite3.connect(catalog.resolve().as_uri() + '?mode=ro', uri=True)) as con:
        con.row_factory = sqlite3.Row
        sources = served_sources(con)
    with closing(sqlite3.connect(state.resolve().as_uri() + '?mode=ro', uri=True)) as con:
        checks = {acronym: json.loads(entry) for acronym, entry in con.execute('SELECT acronym,entry FROM checks')}
    selected = select_due(sources, checks, publisher_keys(publisher_files.read_text()), at, intervals)
    return dict(format=1, dueAt=at.isoformat(), inputSha256=digests,
                intervalSeconds={name: int(value.total_seconds()) for name, value in intervals.items()},
                counts={name: len(rows) for name, rows in selected.items()}, **selected)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--catalog', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--workers', type=int, default=3, choices=range(1, 5))
    offline = parser.add_argument_group('offline due report', 'Supply all four options together')
    offline.add_argument('--due-at', type=instant, help='instant with an explicit offset')
    offline.add_argument('--version-list-interval', type=interval, help='BioPortal interval, such as 1d')
    offline.add_argument('--single-file-interval', type=interval, help='longer publisher-file interval, such as 30d')
    offline.add_argument('--publisher-files', type=Path, help="the server's refresh-sources.properties")
    args = parser.parse_args()
    due_options = [args.due_at, args.version_list_interval, args.single_file_interval, args.publisher_files]
    if any(value is not None for value in due_options):
        # A partial request must not fall through to the network audit.
        if None in due_options:
            parser.error('The due report needs --due-at, both intervals and --publisher-files')
        report = due_report(args.catalog, args.publisher_files, args.due_at, dict(
            version_list=args.version_list_interval, single_file=args.single_file_interval))
        with args.output.open('x') as stream:
            stream.write(json.dumps(report, indent=2) + '\n')
        print(json.dumps(report['counts']), flush=True)
        return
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
