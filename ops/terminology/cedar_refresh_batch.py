#!/usr/bin/env python3
"""Plan and run isolated BioPortal compatibility refreshes; never deploy a catalog.

Source the normal CEDAR profile. Keys stay in request headers/child environment.
Successful extraction alone does not approve promotion: release, content-loss and
packaged-service checks must pass. Failed/review candidates retain the baseline latest tag.
"""
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib

from cedar_catalog_freshness import bioportal_only, has_source_system, latest
import cedar_tag_history

SHA256 = re.compile(r'[0-9a-f]{64}')
IMPORT_MANIFEST = re.compile(r'[0-9a-f]{64}-([0-9a-f]{64})\.json')


def sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def write_json(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, indent=2) + '\n')
    temporary.replace(path)


def archived_download_sha(path):
    """Ingester-created .gz files wrap original bytes; .raw retains compressed downloads."""
    h = hashlib.sha256()
    opener = gzip.open if Path(path).suffix == '.gz' else open
    with opener(path, 'rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def read_db(path):
    con = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)
    con.row_factory = sqlite3.Row
    return con


def other_systems(con, acronym):
    """Other source systems that use this acronym. Audits, plans and results record the acronym alone."""
    found = set()
    for table in ('ontology_source', 'snapshot', 'version_tag'):
        if has_source_system(con, table):
            found.update(str(row[0]) for row in con.execute(
                f"SELECT DISTINCT source_system FROM {table} WHERE acronym=? AND source_system IS NOT 'bioportal'",
                (acronym,)))
    return sorted(found)


def latest_snapshot(con, acronym):
    return con.execute('SELECT s.* FROM snapshot s JOIN version_tag t USING(acronym,version_id) WHERE '
                       + bioportal_only(con, 'snapshot', 's') + bioportal_only(con, 'version_tag', 't')
                       + "t.tag='latest' AND s.acronym=?", (acronym,)).fetchone()


def snapshot_row(con, acronym, version):
    return con.execute('SELECT * FROM snapshot WHERE ' + bioportal_only(con, 'snapshot')
                       + 'acronym=? AND version_id=?', (acronym, version)).fetchone()


def source_row(con, acronym):
    return con.execute('SELECT * FROM ontology_source WHERE ' + bioportal_only(con, 'ontology_source')
                       + 'acronym=?', (acronym,)).fetchone()


def latest_tags(con):
    """Latest version by source system and acronym, across every system in the catalog."""
    system = 'source_system' if has_source_system(con, 'version_tag') else "'bioportal'"
    return {(row[0], row[1]): row[2] for row in con.execute(
        f"SELECT {system},acronym,version_id FROM version_tag WHERE tag='latest'")}


def require_bioportal_targets(catalog, plan):
    """Refuse plans, including older ones, whose acronyms do not identify one BioPortal source."""
    with closing(read_db(catalog)) as con:
        for row in plan['targets']:
            acronym = row['acronym']
            if others := other_systems(con, acronym):
                raise ValueError(f"Ambiguous source system for {acronym}: {', '.join(others)}")
            baseline = latest_snapshot(con, acronym)
            if baseline is None or baseline['version_id'] != row['baseline']['version_id']:
                raise ValueError('Planned baseline is not the BioPortal latest: ' + acronym)


def has_table(con, name):
    return con.execute("SELECT 1 FROM main.sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def event_mappings(con):
    """Notation map digest by event ID. The ingester creates this table with its first binding."""
    if not has_table(con, 'ingest_event_mapping'):
        return {}
    return {row[0]: row[1] for row in con.execute('SELECT event_id,notation_map_digest FROM ingest_event_mapping')}


def event_ids(con, acronym=None):
    # Older baselines acquire their audit table when the Java ingester opens the candidate.
    if not has_table(con, 'ingest_event'):
        return set()
    if acronym is None:
        return {r[0] for r in con.execute('SELECT id FROM ingest_event')}
    return {r[0] for r in con.execute('SELECT id FROM ingest_event WHERE ' + bioportal_only(con, 'ingest_event')
                                      + 'acronym=?', (acronym,))}


def event_instant(value):
    """Compare Java Instant timestamps without rounding two different nanoseconds to one microsecond."""
    match = re.fullmatch(r'(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?(Z|[+-]\d\d:\d\d)', value)
    if not match:
        raise ValueError('Expected a timestamp with an explicit offset')
    seconds, fraction, offset = match.groups()
    return datetime.fromisoformat(seconds + offset.replace('Z', '+00:00')), int((fraction or '').ljust(9, '0'))


def refresh_event(con, acronym, submission, previous_ids, recorded_id=None):
    """Require one new download for this invocation, even if its content hash already exists."""
    rows = con.execute('SELECT * FROM ingest_event WHERE ' + bioportal_only(con, 'ingest_event')
                       + "acronym=? AND submission_id=? AND backend='bioportal' AND kind='ingest'",
                       (acronym, submission))
    fresh = [dict(row) for row in rows if row['id'] not in previous_ids
             and (recorded_id is None or row['id'] == recorded_id)]
    if len(fresh) != 1 or fresh[0]['status'] != 'succeeded' or not fresh[0]['version_id']:
        raise ValueError('Expected one new successful ingest for ' + acronym)
    event = fresh[0]
    try:
        times = [event_instant(event[key])
                 for key in ('started_at', 'retrieved_at', 'completed_at')]
        if not times[0] <= times[1] <= times[2]:
            raise ValueError('Missing timezone or out-of-order timestamps')
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError('Invalid ingest timestamps for ' + acronym) from exc
    # Keep the exact timestamp strings, including all fractional digits emitted by Instant.
    return event


def store_file(catalog, relative):
    p = Path(relative)
    if p.is_absolute() or '..' in p.parts or not p.parts or p.parts[0] != 'snapshots':
        raise ValueError('Unsafe store-relative path')
    root = catalog.parent.resolve()
    result = (root / p).resolve()
    if not result.is_relative_to(root / 'snapshots'):
        raise ValueError('Snapshot escaped store root')
    return result


def notation_map_digest(captured, case_sensitive, count, rows):
    """SnapshotStore.digestNotationMap over rows already in code-point order. None if count is not the row count."""
    h = hashlib.sha256()
    def field(value):
        data = b'' if value is None else value.encode()
        h.update((0xffffffff if value is None else len(data)).to_bytes(4, 'big') + data)
    for value in ('CEDAR-notation-map-v1', 'captured' if captured else 'uncaptured', case_sensitive, str(count)):
        field(value)
    seen = 0
    for row in rows:
        seen += 1
        for value in row:
            field(value)
    return h.hexdigest() if seen == count else None


def require_notation_map(db, meta, digest, acronym):
    """Refuse a held snapshot without an intact current or archived map, as RefreshCandidate.requireNotationMap does."""
    def flag(value):
        return None if value is None else 'true' if value == 'true' else 'false'
    count, rows = 0, ()
    if has_table(db, 'notation'):
        count = db.execute('SELECT COUNT(*) FROM notation').fetchone()[0]
        # SQLite's default BINARY order over UTF-8 is the code-point order of the digest.
        rows = db.execute('''SELECT c.iri,n.property,n.value FROM notation n JOIN concept c ON c.id=n.concept_id
                             ORDER BY c.iri,n.property,n.value''')
        captured = count > 0 or any(meta.get(key) is not None for key in ('notation_capture', 'notationsBackfilled'))
    else:
        captured = False
    actual = notation_map_digest(captured, flag(meta.get('code_case_sensitive')), count, rows)
    recorded = meta.get('notation_map_digest') if captured else None
    if digest != (actual if recorded is None else recorded):
        archived = db.execute('SELECT captured,case_sensitive,entries FROM notation_map WHERE digest=?',
                              (digest,)).fetchone() if has_table(db, 'notation_map') else None
        if archived is None:
            raise ValueError(f'Held snapshot of {acronym} has no notation map {digest}, which its new event observed')
        rows = db.execute('''SELECT concept_iri,property,value FROM notation_map_entry WHERE digest=?
                             ORDER BY concept_iri,property,value''', (digest,))
        actual = notation_map_digest(archived[0], flag(archived[1]), archived[2], rows)
    if actual != digest:
        raise ValueError(f'Damaged notation map {digest} in the held snapshot of {acronym}')


def archived_imports(catalog, event, meta):
    """Checksums of every import file kept for this download, each document before the manifests that name it.

    The checks are those of ImportArchive.verifiedCapture. A store's import directory also serves other downloads,
    so only the manifests of this one are followed.
    """
    acronym, raw_hash = event['acronym'], event['raw_file_hash']
    if not SHA256.fullmatch(raw_hash or ''):
        raise ValueError('Invalid download hash for ' + acronym)
    relative = Path(event['raw_file_path']).parent / 'imports'
    names = sorted(path.name for path in store_file(catalog, relative).glob(raw_hash + '-*'))
    # The snapshot names the manifest of the capture it was extracted with, which can be another download's.
    record = json.loads(meta.get('extraction_imports') or '{}')
    if record.get('rawFileHash') == raw_hash and record.get('manifest') and record['manifest'] not in names:
        raise ValueError(f"Import manifest {record['manifest']} of {acronym} is missing")
    documents, manifests = {}, {}
    for name in names:
        path, match = store_file(catalog, relative / name), IMPORT_MANIFEST.fullmatch(name)
        if not match or sha(path) != match[1]:
            raise ValueError(f'Import manifest {name} of {acronym} holds other bytes')
        content = json.loads(path.read_text())
        fetched = content.get('fetched')
        if (content.get('format') != 'CEDAR-import-manifest-v1' or content.get('rawFileHash') != raw_hash or
                not isinstance(fetched, list) or
                any(not SHA256.fullmatch(str(item.get('sha256'))) for item in fetched)):
            raise ValueError(f'Import manifest {name} of {acronym} is malformed')
        for item in fetched:
            document = relative / (item['sha256'] + '.gz')
            try:
                intact = archived_download_sha(store_file(catalog, document)) == item['sha256']
            except (OSError, EOFError, zlib.error):
                intact = False
            if not intact:
                raise ValueError(f'Archived import {document.name} of {acronym} is missing or holds other bytes')
            documents[str(document)] = sha(store_file(catalog, document))
        manifests[str(relative / name)] = match[1]
    return dict(sorted(documents.items()) + sorted(manifests.items()))


def verify_observation(catalog, event, digest, snapshot_file):
    """Prove the code map and imports of a new download from held files. Equal content can still observe new ones."""
    if not digest:
        raise ValueError('New ingest event records no notation map for ' + event['acronym']
                         + '; refresh it again with the current ingester')
    with closing(read_db(snapshot_file)) as db:
        meta = {row[0]: row[1] for row in db.execute('SELECT key,value FROM meta')} if has_table(db, 'meta') else {}
        require_notation_map(db, meta, digest, event['acronym'])
    return {'notationMapDigest': digest, 'imports': archived_imports(catalog, event, meta)}


def protected_targets(records):
    """Group previously resolving IRIs from the stored-target check by exact source name."""
    if not isinstance(records, list):
        raise ValueError('Expected an array of stored target checks')
    protected = {}
    for row in records:
        if (not isinstance(row, dict) or type(row.get('present')) is not bool or
                any(not isinstance(row.get(key), str) or not row[key].strip() for key in ('acronym', 'iri'))):
            raise ValueError('Invalid stored target check')
        if row['present']:
            protected.setdefault(row['acronym'], set()).add(row['iri'])
    return protected


def lost_targets(target, check):
    removed = {item['iri'] for item in check['removed']}
    return sorted(removed.intersection(target.get('protectedIris', ())))


def make_plan(audit, catalog, reviewed=(), stored_targets=None):
    if audit.get('selectionPolicy') != 'latest RDF and INDEXED must identify the same submission; never highest upload alone':
        raise ValueError('A searchable-release audit is required; upload-only audits cannot drive promotion')
    if Path(audit['catalog']).resolve() != catalog.resolve():
        raise ValueError('Audit and baseline catalog differ')
    protected = protected_targets(stored_targets) if stored_targets is not None else {}
    selected, held = [], []
    with closing(read_db(catalog)) as con:
        for item in audit['rows']:
            acronym = item['acronym']
            if not isinstance(acronym, str) or Path(acronym).name != acronym or acronym.startswith('-') or acronym in ('.', '..'):
                raise ValueError('Unsafe ontology acronym')
            eligible = item['status'] == 'behind_upstream' or item['acronym'] in reviewed
            target = item['upstream']
            if not eligible or 'error' in target:
                if item['status'] != 'same_submission':
                    held.append({'acronym': item['acronym'], 'reason': item['status'], 'upstream': target})
                continue
            if others := other_systems(con, acronym):
                held.append({'acronym': acronym, 'reason': 'ambiguous_source_system: ' + ', '.join(others),
                             'upstream': target})
                continue
            if target.get('submissionId') != target.get('latestParsedSubmissionId') or target.get('submissionId') != target.get('latestIndexedSubmissionId'):
                raise ValueError('Unverified target submission')
            baseline = latest_snapshot(con, acronym)
            if baseline is None or baseline['version_id'] != item['version_id']:
                raise ValueError('Audit baseline changed: ' + item['acronym'])
            file = store_file(catalog, baseline['file_path'])
            selected.append({'acronym': item['acronym'], 'baseline': dict(baseline),
                             'protectedIris': sorted(protected.get(acronym, ())),
                             'baselineFileSha256': sha(file), 'target': target})
    selected.sort(key=lambda r: (r['acronym'] not in reviewed, r['baseline']['class_count'] or 0, r['acronym']))
    return {'format': 1, 'createdUtc': datetime.now(timezone.utc).isoformat(),
            'baselineCatalog': str(catalog.resolve()), 'baselineCatalogSha256': sha(catalog),
            'selectionPolicy': audit['selectionPolicy'], 'targets': selected, 'held': held,
            'constraints': 'Local candidate only; historical snapshots retained; no deployment authorization implied'}


def retention(old_file, new_file):
    with closing(read_db(new_file)) as db:
        if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
            raise ValueError('Snapshot quick_check failed')
        db.execute('ATTACH DATABASE ? AS previous', (str(old_file),))
        removed = [dict(r) for r in db.execute('SELECT iri,pref_label,obsolete FROM previous.concept WHERE iri NOT IN (SELECT iri FROM main.concept) ORDER BY iri')]
        missing_definitions = db.execute('''SELECT COUNT(*) FROM previous.concept o JOIN main.concept n USING(iri)
            WHERE EXISTS(SELECT 1 FROM previous.definition d WHERE d.concept_id=o.id)
            AND NOT EXISTS(SELECT 1 FROM main.definition d WHERE d.concept_id=n.id)''').fetchone()[0]
        blank_labels = db.execute("SELECT COUNT(*) FROM concept WHERE pref_label IS NULL OR trim(pref_label)='' ").fetchone()[0]
        count = db.execute('SELECT COUNT(*) FROM concept').fetchone()[0]
        # Existing and added labels, deterministically spread across the source. A bounded smoke,
        # not exhaustive recall: duplicate labels may legitimately exceed the first-ten window.
        candidates = db.execute("SELECT iri,pref_label FROM concept WHERE obsolete=0 AND pref_label IS NOT NULL AND trim(pref_label)<>'' ORDER BY iri").fetchall()
        positions = sorted({round(i * (len(candidates)-1) / 4) for i in range(5)}) if candidates else []
        probes = [dict(candidates[i]) for i in positions]
        return {'classCount': count, 'removed': removed, 'missingDefinitions': missing_definitions,
                'blankLabels': blank_labels, 'probes': probes}


def removal_lookup(acronym, iri, key):
    url = 'https://data.bioontology.org/ontologies/' + urllib.parse.quote(acronym, safe='') + '/classes/' + urllib.parse.quote(iri, safe='') + '?display=prefLabel'
    for attempt in range(3):
        try:
            request = urllib.request.Request(url, headers={'Authorization': 'apikey token=' + key,
                                                          'Accept': 'application/json'})
            with urllib.request.urlopen(request, timeout=45) as response:
                return response.status
        except urllib.error.HTTPError as error:
            if error.code in (429, 502, 503, 504) and attempt < 2:
                time.sleep(3 * (attempt + 1))
                continue
            return error.code
        except OSError:
            if attempt < 2:
                time.sleep(2)
    return None


def content_issues(check, max_removals, unchanged=False):
    issues = []
    if check['classCount'] <= 0:
        issues.append('empty snapshot')
    if check['blankLabels'] and not unchanged:
        issues.append('blank preferred labels')
    if check['missingDefinitions']:
        issues.append('previously defined terms lost every definition')
    if len(check['removed']) > max_removals:
        issues.append('identifier removals exceed automatic verification limit')
    if any(r.get('bioportalStatus') != 404 for r in check['removed']):
        issues.append('removed identifiers remain served or are unverified')
    return issues


def hierarchy_issue(before, after):
    """A large hierarchy loss needs review even when every class identifier survives."""
    old_count, new_count = before.get('edge_count'), after.get('edge_count')
    if old_count and new_count is not None and new_count < old_count * 0.75:
        return 'hierarchy lost more than 25 percent of its edges'
    return None


def archive_issues(path):
    """Bundled modules require root-selection and import-closure review before promotion."""
    with Path(path).open('rb') as stream:
        if stream.read(4) != b'PK\x03\x04':
            return []
    try:
        with zipfile.ZipFile(path) as archive:
            ontologies = [m for m in archive.infolist() if not m.is_dir() and
                Path(m.filename).suffix.lower() in {'.owl', '.rdf', '.obo', '.ttl', '.nt', '.n3', '.jsonld'}]
            if len(ontologies) > 1:
                return ['multi-file ontology ZIP requires import-resolution review']
    except zipfile.BadZipFile:
        return ['ontology ZIP cannot be inspected']
    return []


def verified_review(result, category):
    """Accept only a retained review tied to these exact snapshot and download bytes."""
    reference = result.get('reviews', {}).get(category)
    if not reference:
        return False
    try:
        path = Path(reference['path'])
        if sha(path) != reference['sha256']:
            return False
        review = json.loads(path.read_text())
        if (review.get('status') != 'approved' or review.get('category') != category or
                review.get('acronym') != result['acronym'] or
                review.get('versionId') != result['snapshot']['version_id'] or
                review.get('snapshotFileSha256') != result['snapshotFileSha256'] or
                review.get('rawFileHash') != result['event']['raw_file_hash']):
            return False
        checks, evidence = review.get('checks', {}), review.get('evidence', [])
        return (bool(checks) and all(value is True for value in checks.values()) and bool(evidence)
                and all(sha(Path(item['path'])) == item['sha256'] for item in evidence))
    except (OSError, ValueError, KeyError, TypeError):
        return False


def verify_bundle_content(target, result, baseline, candidate):
    """Recompute loss from exact files; a status string cannot waive content gates.

    Large, source-backed retirements can be reviewed explicitly, but that review
    must identify the baseline as well as the candidate and retain its evidence.
    Never let an archive/hierarchy review waive a different kind of loss.
    """
    old_file = store_file(baseline, target['baseline']['file_path'])
    new_file = store_file(candidate, result['snapshot']['file_path'])
    actual = retention(old_file, new_file)
    # A publisher retirement can be legitimate and still break a CEDAR field.
    if lost := lost_targets(target, actual):
        raise ValueError(f"Stored constraint targets lost for {result['acronym']}: {len(lost)}")
    recorded = result.get('retention', {})
    observed = {r['iri']: r for r in recorded.get('removed', [])}
    # Recorded HTTP outcomes apply only to the same removed identifiers. The
    # authoritative counts and removed terms always come from the snapshot files.
    for row in actual['removed']:
        row['bioportalStatus'] = observed.get(row['iri'], {}).get('bioportalStatus')
    unchanged = (result['snapshot']['version_id'] == target['baseline']['version_id']
                 and result['snapshotFileSha256'] == target['baselineFileSha256'])
    issues = content_issues(actual, 20, unchanged)
    if issues:
        if not verified_review(result, 'content'):
            raise ValueError('Content review required: ' + result['acronym'] + ': ' + '; '.join(issues))
        review = json.loads(Path(result['reviews']['content']['path']).read_text())
        if (review.get('baselineVersionId') != target['baseline']['version_id'] or
                review.get('baselineFileSha256') != target['baselineFileSha256']):
            raise ValueError('Content review baseline differs: ' + result['acronym'])
    return actual


def restore_held_source(baseline, candidate, acronym):
    """A rejected ingest must not rename or reidentify the still-served baseline source."""
    with closing(read_db(baseline)) as before, closing(sqlite3.connect(candidate)) as after, after:
        row = source_row(before, acronym)
        if row is None:
            raise ValueError('Missing baseline source: ' + acronym)
        columns = [name for name in row.keys() if name not in ('source_system', 'acronym')]
        if not columns:
            return
        after.execute('UPDATE ontology_source SET ' + ','.join('"' + name + '"=?' for name in columns)
                      + ' WHERE ' + bioportal_only(after, 'ontology_source') + 'acronym=?',
                      [row[name] for name in columns] + [acronym])


def run(args):
    plan = json.loads(args.plan.read_text())
    baseline = Path(plan['baselineCatalog'])
    candidate = args.candidate.resolve()
    if candidate == baseline.resolve() or candidate.name == 'catalog.sqlite' or candidate.parent != baseline.resolve().parent:
        raise ValueError('Candidate must be a separately named catalog beside the baseline, never catalog.sqlite')
    task = args.output.resolve()
    task.mkdir(parents=True, exist_ok=True)
    with (task / 'run.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return run_locked(args, plan, baseline, candidate, task)


def run_locked(args, plan, baseline, candidate, task):
    if sha(baseline) != plan['baselineCatalogSha256']:
        raise ValueError('Baseline catalog changed since planning')
    require_bioportal_targets(baseline, plan)
    state_file = task / 'state.json'
    identity = {'planSha256': sha(args.plan), 'candidate': str(candidate)}
    if state_file.exists():
        state = json.loads(state_file.read_text())
        if any(state[k] != v for k, v in identity.items()) or not candidate.exists():
            raise ValueError('Resume identity mismatch')
    else:
        if candidate.exists():
            raise ValueError('Unowned candidate already exists')
        with closing(read_db(baseline)) as src, closing(sqlite3.connect(candidate)) as dst:
            src.backup(dst)
        state = dict(identity, results=[], startedUtc=datetime.now(timezone.utc).isoformat())
        write_json(state_file, state)
    key = os.environ.get('CEDAR_BIOPORTAL_API_KEY') or os.environ.get('BIOPORTAL_API_KEY')
    if not key:
        raise ValueError('Source the normal profile to supply the BioPortal key')
    env = dict(os.environ, BIOPORTAL_API_KEY=key)
    java = str(Path(os.environ['JAVA_HOME']) / 'bin/java')
    classpath = str(args.ingest_classes.resolve()) + os.pathsep + args.classpath.read_text().strip()
    completed = {r['acronym'] for r in state['results']}
    pending = [r for r in plan['targets'] if r['acronym'] not in completed]
    if args.limit:
        pending = pending[:args.limit]
    for row in pending:
        acronym, target = row['acronym'], row['target']['submissionId']
        started = time.monotonic()
        result = {'acronym': acronym, 'submissionId': target, 'status': 'review', 'issues': []}
        old_file = store_file(baseline, row['baseline']['file_path'])
        try:
            if sha(old_file) != row['baselineFileSha256']:
                raise ValueError('Historical snapshot changed')
            current = latest(acronym, key)
            if current.get('submissionId') != target:
                raise ValueError('Searchable upstream release changed or cannot be verified')
            with closing(read_db(candidate)) as con:
                previous_ids = event_ids(con, acronym)
            with (task / (acronym + '.ingest.log')).open('w') as log:
                completed_ingest = subprocess.run([java, '-Xmx' + args.heap, '-cp', classpath,
                    'org.metadatacenter.terms.ingest.IngestJob', str(candidate), str(candidate.parent / 'snapshots'),
                    '--submission', str(target), acronym], stdout=log, stderr=subprocess.STDOUT,
                    env=env, timeout=args.timeout)
            if completed_ingest.returncode:
                raise ValueError('Ingest failed; see per-source log')
            with closing(read_db(candidate)) as con:
                event = refresh_event(con, acronym, target, previous_ids)
                recorded = snapshot_row(con, acronym, event['version_id'])
                if recorded is None:
                    raise ValueError('Missing BioPortal snapshot: ' + acronym)
                snapshot = dict(recorded)
                result['event'] = event
                observed_map = event_mappings(con).get(event['id'])
            new_file = store_file(candidate, snapshot['file_path'])
            check = retention(old_file, new_file)
            if len(check['removed']) <= args.max_removals:
                for removed in check['removed']:
                    removed['bioportalStatus'] = removal_lookup(acronym, removed['iri'], key)
                    time.sleep(0.2)
            result.update(snapshot=snapshot, snapshotFileSha256=sha(new_file), retention=check)
            result['observation'] = verify_observation(candidate, event, observed_map, new_file)
            unchanged = (snapshot['version_id'] == row['baseline']['version_id'] and
                         result['snapshotFileSha256'] == row['baselineFileSha256'])
            result['unchangedSnapshot'] = unchanged
            result['warnings'] = ['Unchanged snapshot retains pre-existing blank labels'] if unchanged and check['blankLabels'] else []
            result['issues'] = content_issues(check, args.max_removals, unchanged)
            if lost := lost_targets(row, check):
                result['lostConstraintTargets'] = lost
                result['issues'].append(f'Stored constraint targets lost: {len(lost)}')
            result['issues'].extend(archive_issues(store_file(candidate, result['event']['raw_file_path'])))
            if issue := hierarchy_issue(row['baseline'], snapshot):
                result['issues'].append(issue)
            probes = task / (acronym + '.probes.json')
            write_json(probes, check['probes'])
            with (task / (acronym + '.service-check.log')).open('w') as log:
                gate = subprocess.run([java, '-Xmx' + args.heap, '-cp', str(args.gate_classes.resolve()) + os.pathsep + str(args.server_jar.resolve()),
                    'RefreshSnapshotGate', str(new_file), snapshot['version_id'], acronym, str(probes)],
                    stdout=log, stderr=subprocess.STDOUT, timeout=args.timeout)
            if gate.returncode:
                result['issues'].append('Packaged service check failed; inspect per-source log')
            if latest(acronym, key).get('submissionId') != target:
                result['issues'].append('Upstream searchable release changed during validation')
            if not result['issues']:
                with closing(sqlite3.connect(candidate)) as con, con:
                    cedar_tag_history.move_latest(con, acronym, snapshot['version_id'], 'batch-refresh')
                result['status'] = 'validated'
        except (OSError, ValueError, sqlite3.Error, subprocess.TimeoutExpired) as error:
            result['status'] = 'failed'
            result['issues'].append(str(error))
        if result['status'] != 'validated':
            restore_held_source(baseline, candidate, acronym)
        # Historical and baseline guards are fatal; do not continue if an invariant is violated.
        if sha(old_file) != row['baselineFileSha256'] or sha(baseline) != plan['baselineCatalogSha256']:
            raise ValueError('Immutable baseline changed during refresh')
        result['seconds'] = round(time.monotonic() - started, 1)
        state['results'].append(result)
        state['counts'] = dict(Counter(r['status'] for r in state['results']))
        state['updatedUtc'] = datetime.now(timezone.utc).isoformat()
        write_json(state_file, state)
        print(f"{len(state['results'])}/{len(plan['targets'])} {acronym} submission {target}: {result['status']} ({result['seconds']}s) {result['issues']}", flush=True)
    state['pending'] = len(plan['targets']) - len(state['results'])
    write_json(state_file, state)
    print(json.dumps({'counts': state.get('counts', {}), 'pending': state['pending'], 'candidate': str(candidate)}))


def bundle(args):
    """Export only validated rows/files, with historical and latest-tag invariants."""
    task = args.state.parent
    with (task / 'run.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = json.loads(args.state.read_text())
        plan = json.loads(args.plan.read_text())
        if state['planSha256'] != sha(args.plan) or state.get('pending') != 0:
            raise ValueError('Batch must be finished with matching plan before packaging')
        baseline = Path(plan['baselineCatalog'])
        candidate = Path(state['candidate'])
        if sha(baseline) != plan['baselineCatalogSha256']:
            raise ValueError('Baseline catalog changed')
        require_bioportal_targets(baseline, plan)
        results = {r['acronym']: r for r in state['results']}
        if len(results) != len(plan['targets']) or len(results) != len(state['results']):
            raise ValueError('Missing or duplicate results')
        manifest = {'format': 1, 'selectionPolicy': plan['selectionPolicy'],
                    'snapshots': [], 'sources': [], 'events': [], 'eventMappings': [], 'files': {},
                    'baselineVersions': {}, 'readiness': {}, 'validation': {}, 'excluded': [], 'provenance': {
                        'planSha256': sha(args.plan), 'stateSha256': sha(args.state)}}
        with closing(read_db(baseline)) as before, closing(read_db(candidate)) as after:
            after.execute('ATTACH DATABASE ? AS previous', (str(baseline),))
            # Exact row comparison includes first-observed provenance and paths, not just IDs.
            if after.execute('SELECT * FROM previous.snapshot EXCEPT SELECT * FROM main.snapshot').fetchone():
                raise ValueError('Historical snapshot metadata changed')
            baseline_events = event_ids(before)
            if baseline_events and after.execute(
                    'SELECT * FROM previous.ingest_event EXCEPT SELECT * FROM main.ingest_event').fetchone():
                raise ValueError('Historical ingest events changed')
            # An added binding also fails: it changes the codes an earlier observation resolves under.
            earlier, mappings = event_mappings(before), event_mappings(after)
            if earlier != {e: d for e, d in mappings.items() if e in earlier or e in baseline_events}:
                raise ValueError('Historical event mappings changed')
            if after.execute("SELECT * FROM previous.version_tag WHERE tag<>'latest' EXCEPT SELECT * FROM main.version_tag WHERE tag<>'latest'").fetchone():
                raise ValueError('Historical tags changed')
            validated = {a for a, r in results.items() if r['status'] == 'validated'}
            for acronym in results.keys() - validated:
                old_source, new_source = source_row(before, acronym), source_row(after, acronym)
                if old_source is None or new_source is None or dict(old_source) != dict(new_source):
                    raise ValueError('Held source metadata changed: ' + acronym)
            # Compare every system. An added tag also fails: it could redirect a source left without one.
            expected, current = latest_tags(before), latest_tags(after)
            expected.update({('bioportal', a): results[a]['snapshot']['version_id'] for a in validated})
            for key in sorted(expected.keys() | current.keys()):
                if expected.get(key) != current.get(key):
                    raise ValueError('Unexpected latest tag: ' + ':'.join(key))
            cedar_tag_history.require_explained(before, after)
            for target in plan['targets']:
                acronym = target['acronym']
                if sha(store_file(baseline, target['baseline']['file_path'])) != target['baselineFileSha256']:
                    raise ValueError('Historical snapshot bytes changed: ' + acronym)
                result = results[acronym]
                if acronym not in validated:
                    manifest['excluded'].append({'acronym': acronym, 'issues': result['issues']})
                    continue
                row = result['snapshot']
                if (issue := hierarchy_issue(target['baseline'], row)) and not verified_review(result, 'hierarchy'):
                    raise ValueError('Hierarchy review required: ' + acronym + ': ' + issue)
                recorded = snapshot_row(after, acronym, row['version_id'])
                if recorded is None or dict(recorded) != row:
                    raise ValueError('Validated snapshot metadata changed: ' + acronym)
                if sha(store_file(candidate, row['file_path'])) != result['snapshotFileSha256']:
                    raise ValueError('Validated snapshot changed: ' + acronym)
                checked_content = verify_bundle_content(target, result, baseline, candidate)
                raw = store_file(candidate, result['event']['raw_file_path'])
                if (issues := archive_issues(raw)) and not verified_review(result, 'archive'):
                    raise ValueError('Archive review required: ' + acronym + ': ' + '; '.join(issues))
                for category in result.get('reviews', {}):
                    if not verified_review(result, category):
                        raise ValueError('Recorded review evidence changed: ' + acronym + ': ' + category)
                if archived_download_sha(raw) != result['event']['raw_file_hash']:
                    raise ValueError('Archived download differs from ingest provenance: ' + acronym)
                # A resumed batch can contain earlier attempts. Only package the verified attempt.
                event = refresh_event(after, acronym, target['target']['submissionId'], baseline_events,
                                      result['event']['id'])
                if event != result['event'] or event['version_id'] != row['version_id']:
                    raise ValueError('Validated ingest event changed: ' + acronym)
                observation = verify_observation(candidate, event, mappings.get(event['id']),
                                                 store_file(candidate, row['file_path']))
                # Equal content cannot show that an import was lost since the ingest. Only the run's record can.
                if 'observation' not in result:
                    raise ValueError('Run recorded no notation map and import evidence for ' + acronym
                                     + '; refresh it again before packaging')
                if observation != result['observation']:
                    raise ValueError('Validated notation map or archived imports changed: ' + acronym)
                manifest['snapshots'].append(row)
                manifest['events'].append(event)
                manifest['eventMappings'].append({'event_id': event['id'],
                                                  'notation_map_digest': observation['notationMapDigest']})
                manifest['sources'].append(dict(source_row(after, acronym)))
                manifest['baselineVersions'][acronym] = target['baseline']['version_id']
                manifest['readiness'][acronym] = target.get('target', {})
                manifest['validation'][acronym] = {
                    'probes': result.get('retention', {}).get('probes', []),
                    'removedIdentifiers': len(checked_content['removed']),
                    'warnings': result.get('warnings', []),
                    'reviews': result.get('reviews', {})}
                for relative in [row['file_path'], result['event']['raw_file_path']]:
                    manifest['files'][relative] = sha(store_file(candidate, relative))
                manifest['files'].update(observation['imports'])
        if not manifest['snapshots']:
            raise ValueError('No validated snapshots to package')
        args.output.mkdir(parents=True, exist_ok=True)
        write_json(args.output / 'bundle-manifest.json', manifest)
        archive_path = args.output / 'ontology-refresh.tar.gz'
        with tarfile.open(archive_path, 'w:gz') as archive:
            archive.add(args.output / 'bundle-manifest.json', arcname='bundle-manifest.json')
            for relative in manifest['files']:
                archive.add(store_file(candidate, relative), arcname=relative)
        (args.output / 'bundle.sha256').write_text(sha(archive_path) + '\n')
        print(json.dumps({'validatedSources': len(manifest['snapshots']), 'excluded': len(manifest['excluded']),
                          'bundleSha256': sha(archive_path), 'bytes': archive_path.stat().st_size}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('plan')
    p.add_argument('--audit', type=Path, required=True)
    p.add_argument('--catalog', type=Path, required=True)
    p.add_argument('--stored-targets', type=Path,
                   help='JSON array of acronym, iri and present from stored-target checks')
    p.add_argument('--include-reviewed', nargs='*', default=[])
    p.add_argument('--output', type=Path, required=True)
    r = sub.add_parser('run')
    for name in ['plan', 'candidate', 'output', 'classpath', 'ingest-classes', 'server-jar', 'gate-classes']:
        r.add_argument('--' + name, type=Path, required=True)
    r.add_argument('--limit', type=int, default=0)
    r.add_argument('--heap', default='6g')
    r.add_argument('--timeout', type=int, default=600)
    r.add_argument('--max-removals', type=int, default=20)
    r.add_argument('--apply', action='store_true')
    b = sub.add_parser('bundle')
    for name in ['plan', 'state', 'output']:
        b.add_argument('--' + name, type=Path, required=True)
    args = parser.parse_args()
    if args.command == 'plan':
        records = json.loads(args.stored_targets.read_text()) if args.stored_targets else []
        if not isinstance(records, list):
            parser.error('--stored-targets must contain a JSON array')
        plan = make_plan(json.loads(args.audit.read_text()), args.catalog, args.include_reviewed, records)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        write_json(args.output, plan)
        print(json.dumps({'targets': len(plan['targets']), 'held': len(plan['held'])}))
    elif args.command == 'bundle':
        bundle(args)
    elif not args.apply:
        parser.error('run requires --apply; plan is read-only')
    else:
        run(args)


if __name__ == '__main__':
    main()
