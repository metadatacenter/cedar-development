"""The refresh gate must not promote missing terms or overwrite live catalog paths."""
import contextlib
import gzip
import hashlib
import importlib.util
from contextlib import closing
import io
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import json
import tarfile
import zipfile
from types import SimpleNamespace
import unittest
from unittest import mock

DIRECTORY = Path(__file__).resolve().parents[1] / 'terminology'
sys.path.insert(0, str(DIRECTORY))
import cedar_catalog_freshness as freshness
import cedar_refresh_batch as batch
import cedar_tag_history as tag_history

MAPPING_TABLE = 'CREATE TABLE ingest_event_mapping(event_id TEXT PRIMARY KEY NOT NULL, notation_map_digest TEXT NOT NULL)'


def map_digest(rows, captured='captured', case_sensitive=None):
    """The Java digest, framed here independently of the code under test. Rows are given in code-point order."""
    fields = ['CEDAR-notation-map-v1', captured, case_sensitive, str(len(rows))] + [value for row in rows for value in row]
    return hashlib.sha256(b''.join(
        b'\xff\xff\xff\xff' if f is None else len(f.encode()).to_bytes(4, 'big') + f.encode() for f in fields)).hexdigest()


UNCAPTURED = map_digest([], 'uncaptured')
CODES = [('urn:shared', 'skos:notation', 'C-100')]
RECODED = [('urn:shared', 'skos:notation', 'C-200')]


def set_notations(path, rows, recorded=None):
    """Give a snapshot fixture current codes, as an extraction that captured them does."""
    with closing(sqlite3.connect(path)) as con, con:
        con.executescript("""CREATE TABLE notation(concept_id INTEGER,property TEXT,value TEXT,PRIMARY KEY(concept_id,property,value));
            CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT);""")
        con.executemany('INSERT INTO notation SELECT id,?,? FROM concept WHERE iri=?', [(p, v, iri) for iri, p, v in rows])
        con.executemany('INSERT INTO meta VALUES(?,?)', [('notation_capture', 'extract:1'),
                                                         ('notation_map_digest', recorded or map_digest(rows))])


def archive_notations(path, rows):
    """Give a snapshot fixture an archived map, as an equal-content observation of other codes does."""
    digest = map_digest(rows)
    with closing(sqlite3.connect(path)) as con, con:
        con.executescript("""CREATE TABLE notation_map(digest TEXT PRIMARY KEY,captured INTEGER,case_sensitive TEXT,
                entries INTEGER,capture TEXT,recorded_at TEXT);
            CREATE TABLE notation_map_entry(digest TEXT,concept_iri TEXT,property TEXT,value TEXT);""")
        con.execute("INSERT INTO notation_map VALUES(?,1,NULL,?,'extract:1','2026-10-01T11:00:00Z')", (digest, len(rows)))
        con.executemany('INSERT INTO notation_map_entry VALUES(?,?,?,?)', [(digest, *row) for row in rows])
    return digest


def write_capture(directory, raw_hash, *bodies):
    """Archive fetched imports and their manifest as ImportArchive does. Returns the manifest's and documents' paths."""
    directory.mkdir(exist_ok=True)
    documents = []
    for body in bodies:
        documents.append(directory / (hashlib.sha256(body).hexdigest() + '.gz'))
        documents[-1].write_bytes(gzip.compress(body))
    content = json.dumps(dict(format='CEDAR-import-manifest-v1', rawFileHash=raw_hash, missing=[], bundled=[], fetched=[
        dict(requestedIri='urn:import', finalUrl='urn:import', sha256=d.stem, bytes=len(b), contentType=None,
             fetchedAt='2026-10-01T11:00:01Z') for d, b in zip(documents, bodies)])).encode()
    manifest = directory / f'{raw_hash}-{hashlib.sha256(content).hexdigest()}.json'
    manifest.write_bytes(content)
    return manifest, documents


class RefreshGateTest(unittest.TestCase):
    def test_notation_digest_matches_the_java_framing_and_code_point_order(self):
        # U+10000 sorts after U+E000 by code point, and before it by UTF-16 unit.
        rows = [('urn:shared', 'skos:notation', '\ue000'), ('urn:shared', 'skos:notation', '\U00010000')]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'snapshot.sqlite'
            with closing(sqlite3.connect(path)) as con, con:
                con.execute('CREATE TABLE concept(id INTEGER PRIMARY KEY,iri TEXT)')
                con.execute("INSERT INTO concept VALUES(1,'urn:shared')")
            set_notations(path, rows[::-1], map_digest(rows))
            with closing(batch.read_db(path)) as db:
                meta = dict(tuple(row) for row in db.execute('SELECT key,value FROM meta'))
                batch.require_notation_map(db, meta, map_digest(rows), 'X')
                # The recorded digest covers the case setting, so changing that alone is damage.
                with self.assertRaisesRegex(ValueError, 'Damaged notation map'):
                    batch.require_notation_map(db, dict(meta, code_case_sensitive='true'), map_digest(rows), 'X')
                sensitive = map_digest(rows, case_sensitive='true')
                batch.require_notation_map(db, dict(meta, code_case_sensitive='true', notation_map_digest=sensitive),
                                           sensitive, 'X')

    def test_compare_java_instants_at_nanosecond_precision(self):
        at = batch.event_instant
        self.assertLess(at('2026-10-01T11:00:01.234567890Z'), at('2026-10-01T11:00:01.234567891Z'))
        self.assertEqual(at('2026-10-01T11:00:00.123Z'), at('2026-10-01T12:00:00.123000000+01:00'))
        for invalid in ['2026-10-01T11:00:00', '2026-10-01T11:00:01.1234567890Z']:
            with self.assertRaises(ValueError):
                at(invalid)

    def test_audit_ignores_foreign_allowlist_entries(self):
        self.assertEqual({'EX', 'A'}, freshness.bioportal_allowlist(
            ['EX', ' bioportal:A ', 'bioportal-current:GAZ', 'epa:EPA-PFAS', '']))

    def test_audit_binds_the_tag_and_event_to_the_source(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.row_factory = sqlite3.Row
            db.executescript("""
                CREATE TABLE snapshot(source_system, acronym, version_id, backend, submission_id, declared_version,
                                      released_at, ingested_at, class_count);
                CREATE TABLE version_tag(source_system, acronym, version_id, tag);
                CREATE TABLE ingest_event(source_system, acronym, version_id, submission_id, backend, status);
                INSERT INTO snapshot VALUES('bioportal','EX','same','bioportal',2,'v',null,null,1),
                                           ('other','EX','same','bioportal',9,'v',null,null,1),
                                           ('bioportal','GAZ','same','bioportal',2,'v',null,null,1);
                INSERT INTO version_tag VALUES('bioportal','EX','same','latest'),('other','EX','same','latest'),
                                              ('bioportal-current','GAZ','same','latest');
                INSERT INTO ingest_event VALUES('bioportal','EX','same',3,'bioportal','succeeded'),
                                               ('other','EX','same',12,'bioportal','succeeded');
            """)
            rows = freshness.local_releases(db, {'EX', 'GAZ'})
            self.assertEqual([('EX', 3)], [(r['acronym'], r['observedSubmission']) for r in rows])

    def test_protection_uses_exact_source_and_previously_resolving_targets(self):
        row = dict(acronym='FBbi', iri='urn:held', present=True)
        index = batch.protected_targets([row, row, dict(row, present=False, iri='urn:absent'),
                                         dict(row, acronym='FBBI', iri='urn:other')])
        self.assertEqual({'FBbi': {'urn:held'}, 'FBBI': {'urn:other'}}, index)
        check = dict(removed=[dict(iri='urn:held', bioportalStatus=404)])
        self.assertEqual(['urn:held'], batch.lost_targets({'protectedIris': index['FBbi']}, check))
        self.assertEqual([], batch.lost_targets({'protectedIris': index['FBBI']}, check))
        self.assertEqual([], batch.lost_targets({}, check))

    def test_malformed_target_checks_fail_closed(self):
        for value in [None, {}, [None], [{}], [dict(acronym='X', iri='urn:x', present='false')]]:
            with self.assertRaises(ValueError):
                batch.protected_targets(value)

    def clean(self):
        return dict(classCount=10, blankLabels=0, missingDefinitions=0, removed=[])

    def test_loss_still_served_by_bioportal_blocks_promotion(self):
        check = self.clean()
        check['removed'] = [dict(iri='urn:kept-upstream', bioportalStatus=200)]
        self.assertTrue(batch.content_issues(check, 20))

    def test_rate_limit_is_not_evidence_of_removed_term(self):
        for status in [429, 500, None]:
            check = self.clean()
            check['removed'] = [dict(iri='urn:unknown', bioportalStatus=status)]
            self.assertTrue(batch.content_issues(check, 20))

    def test_confirmed_upstream_removal_can_pass(self):
        check = self.clean()
        check['removed'] = [dict(iri='urn:removed', bioportalStatus=404)]
        self.assertEqual([], batch.content_issues(check, 20))

    def test_large_removal_cannot_pass_on_a_small_sample(self):
        check = self.clean()
        check['removed'] = [dict(iri='urn:' + str(i), bioportalStatus=404) for i in range(21)]
        self.assertTrue(batch.content_issues(check, 20))

    def test_definition_loss_and_empty_snapshots_are_held(self):
        check = self.clean()
        check['missingDefinitions'] = 1
        self.assertTrue(batch.content_issues(check, 20))
        check = self.clean()
        check['classCount'] = 0
        self.assertTrue(batch.content_issues(check, 20))

    def test_existing_blank_label_in_identical_bytes_is_not_a_refresh_regression(self):
        check = self.clean()
        check['blankLabels'] = 1
        self.assertTrue(batch.content_issues(check, 20))
        self.assertEqual([], batch.content_issues(check, 20, unchanged=True))

    def test_hierarchy_collapse_requires_review_even_with_retained_classes(self):
        self.assertIsNotNone(batch.hierarchy_issue({'edge_count': 100}, {'edge_count': 0}))
        self.assertIsNotNone(batch.hierarchy_issue({'edge_count': 100}, {'edge_count': 74}))
        self.assertIsNone(batch.hierarchy_issue({'edge_count': 100}, {'edge_count': 75}))
        self.assertIsNone(batch.hierarchy_issue({'edge_count': 0}, {'edge_count': 0}))

    def test_multi_file_zip_needs_import_review_even_if_content_is_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'download.raw'
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('catalog-v001.xml', '<catalog/>')
                archive.writestr('main.owl', '<ontology/>')
            self.assertEqual([], batch.archive_issues(path))
            with zipfile.ZipFile(path, 'a') as archive:
                archive.writestr('imports/module.owl', '<imported-ontology/>')
            self.assertTrue(batch.archive_issues(path))

    def test_review_requires_exact_identity_and_unchanged_passing_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            proof = root / 'proof.json'
            proof.write_text('{"verified": true}')
            review_file = root / 'review.json'
            result = dict(acronym='X', snapshot={'version_id': 'v'},
                          snapshotFileSha256='snapshot', event={'raw_file_hash': 'raw'})
            review = dict(status='approved', category='archive', acronym='X', versionId='v',
                          snapshotFileSha256='snapshot', rawFileHash='raw',
                          checks={'coverage': True, 'search': True},
                          evidence=[{'path': str(proof), 'sha256': batch.sha(proof)}])
            def write():
                review_file.write_text(json.dumps(review))
                result['reviews'] = {'archive': {'path': str(review_file), 'sha256': batch.sha(review_file)}}
            self.assertFalse(batch.verified_review(result, 'archive'))
            write()
            self.assertTrue(batch.verified_review(result, 'archive'))
            self.assertFalse(batch.verified_review(result, 'hierarchy'))
            review['checks']['search'] = False
            write()
            self.assertFalse(batch.verified_review(result, 'archive'))
            review['checks']['search'] = True
            review['versionId'] = 'different'
            write()
            self.assertFalse(batch.verified_review(result, 'archive'))
            review['versionId'] = 'v'
            write()
            proof.write_text('{"verified": false}')
            self.assertFalse(batch.verified_review(result, 'archive'))

    def test_store_paths_cannot_escape_snapshots(self):
        for relative in ['../catalog.sqlite', '/tmp/x', 'snapshots/../../x', 'catalog.sqlite']:
            with self.assertRaises(ValueError):
                batch.store_file(Path('/tmp/catalog-test.sqlite'), relative)

    def test_upload_only_audit_cannot_drive_refresh(self):
        with self.assertRaisesRegex(ValueError, 'searchable-release audit'):
            batch.make_plan({'rows': []}, Path('/unused'))

    def test_retention_detects_real_identifier_and_definition_loss(self):
        with tempfile.TemporaryDirectory() as directory:
            old, new = [Path(directory) / (name + '.sqlite') for name in ['old', 'new']]
            for path in [old, new]:
                with closing(sqlite3.connect(path)) as con, con:
                    con.executescript('CREATE TABLE concept(id INTEGER PRIMARY KEY,iri TEXT,pref_label TEXT,obsolete INTEGER); CREATE TABLE definition(concept_id INTEGER,value TEXT);')
                    con.execute('INSERT INTO concept VALUES(1,?,?,0)', ('urn:shared', 'shared'))
            with closing(sqlite3.connect(old)) as con, con:
                con.execute("INSERT INTO concept VALUES(2,'urn:gone','gone',0)")
                con.execute("INSERT INTO definition VALUES(1,'meaning')")
            result = batch.retention(old, new)
            self.assertEqual(['urn:gone'], [r['iri'] for r in result['removed']])
            self.assertEqual(1, result['missingDefinitions'])
            self.assertEqual([{'iri': 'urn:shared', 'pref_label': 'shared'}], result['probes'])


class RefreshBundleTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = self.root = Path(self.temp.name)
        self.baseline, self.candidate = root / 'baseline.sqlite', root / 'candidate.sqlite'
        targets, results = [], []
        for acronym, status in [('X', 'validated'), ('Y', 'review')]:
            folder = root / 'snapshots' / acronym
            folder.mkdir(parents=True)
            for version in ['old', 'new', 'raw']:
                path = folder / (version + '.sqlite')
                if version == 'raw':
                    path.write_bytes((acronym + version).encode())
                else:
                    with closing(sqlite3.connect(path)) as con, con:
                        con.executescript('CREATE TABLE concept(id INTEGER PRIMARY KEY,iri TEXT,pref_label TEXT,obsolete INTEGER); CREATE TABLE definition(concept_id INTEGER,value TEXT);')
                        con.execute("INSERT INTO concept VALUES(1,'urn:shared','shared',0)")
            old = {'acronym': acronym, 'version_id': 'old', 'file_path': f'snapshots/{acronym}/old.sqlite'}
            new = dict(old, version_id='new', file_path=f'snapshots/{acronym}/new.sqlite')
            targets.append({'acronym': acronym, 'baseline': old, 'target': {'submissionId': 17},
                            'baselineFileSha256': batch.sha(root / old['file_path'])})
            results.append({'acronym': acronym, 'status': status, 'issues': [] if status == 'validated' else ['held'],
                            'snapshot': new, 'snapshotFileSha256': batch.sha(root / new['file_path']),
                            'observation': {'notationMapDigest': UNCAPTURED, 'imports': {}},
                            'event': {'id': 'new-' + acronym, 'acronym': acronym, 'submission_id': 17,
                                      'backend': 'bioportal', 'kind': 'ingest', 'status': 'succeeded',
                                      'version_id': 'new', 'started_at': '2026-10-01T11:00:00Z',
                                      'retrieved_at': '2026-10-01T11:00:01.234567890Z',
                                      'completed_at': '2026-10-01T11:00:02.345678901Z',
                                      'raw_file_path': f'snapshots/{acronym}/raw.sqlite',
                                      'raw_file_hash': batch.sha(folder / 'raw.sqlite')}})
        for catalog in [self.baseline, self.candidate]:
            with closing(sqlite3.connect(catalog)) as con, con:
                con.executescript('CREATE TABLE snapshot(acronym TEXT,version_id TEXT,file_path TEXT); CREATE TABLE version_tag(acronym TEXT,tag TEXT,version_id TEXT); CREATE TABLE ontology_source(acronym TEXT,name TEXT);')
                con.execute("""CREATE TABLE ingest_event(id TEXT PRIMARY KEY, acronym TEXT, submission_id INTEGER,
                            backend TEXT, kind TEXT, status TEXT, version_id TEXT, started_at TEXT, retrieved_at TEXT,
                            completed_at TEXT, raw_file_path TEXT, raw_file_hash TEXT)""")
                con.execute('INSERT INTO ingest_event VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                            tuple(dict(results[0]['event'], id='earlier-X', version_id='old').values()))
                con.execute(MAPPING_TABLE)
                con.execute('INSERT INTO ingest_event_mapping VALUES(?,?)', ('earlier-X', UNCAPTURED))
                for target in targets:
                    row = target['baseline']
                    con.execute('INSERT INTO snapshot VALUES(?,?,?)', tuple(row.values()))
                    con.execute('INSERT INTO version_tag VALUES(?,?,?)', (row['acronym'], 'latest', 'old'))
                    con.execute('INSERT INTO ontology_source VALUES(?,?)', (row['acronym'], row['acronym']))
                con.execute("INSERT INTO version_tag VALUES('X','historical','old')")
        with closing(sqlite3.connect(self.candidate)) as con, con:
            for result in results:
                con.execute('INSERT INTO snapshot VALUES(?,?,?)', tuple(result['snapshot'].values()))
                con.execute('INSERT INTO ingest_event VALUES(?,?,?,?,?,?,?,?,?,?,?,?)', tuple(result['event'].values()))
                con.execute('INSERT INTO ingest_event_mapping VALUES(?,?)', (result['event']['id'], UNCAPTURED))
            tag_history.move_latest(con, 'X', 'new', 'batch-refresh')
        self.plan, self.state = root / 'plan.json', root / 'state.json'
        batch.write_json(self.plan, {'baselineCatalog': str(self.baseline),
            'baselineCatalogSha256': batch.sha(self.baseline), 'selectionPolicy': 'fixture', 'targets': targets})
        batch.write_json(self.state, {'planSha256': batch.sha(self.plan), 'candidate': str(self.candidate),
                                     'pending': 0, 'results': results})
        self.args = SimpleNamespace(plan=self.plan, state=self.state, output=root / 'bundle')

    def record_current_files(self):
        plan, state = [json.loads(p.read_text()) for p in [self.plan, self.state]]
        plan['targets'][0]['baselineFileSha256'] = batch.sha(self.root / 'snapshots/X/old.sqlite')
        batch.write_json(self.plan, plan)
        state['planSha256'] = batch.sha(self.plan)
        state['results'][0]['snapshotFileSha256'] = batch.sha(self.root / 'snapshots/X/new.sqlite')
        batch.write_json(self.state, state)

    def bundle_manifest(self):
        with contextlib.redirect_stdout(io.StringIO()):
            batch.bundle(self.args)
        return json.loads((self.args.output / 'bundle-manifest.json').read_text())

    def bind(self, digest):
        """Bind the new event to a map, in the catalog and in the evidence its run recorded."""
        with closing(sqlite3.connect(self.candidate)) as con, con:
            con.execute("UPDATE ingest_event_mapping SET notation_map_digest=? WHERE event_id='new-X'", (digest,))
        state = json.loads(self.state.read_text())
        state['results'][0]['observation']['notationMapDigest'] = digest
        batch.write_json(self.state, state)

    def observe_held_content(self):
        """The new download extracted to the content already served."""
        plan, state = [json.loads(p.read_text()) for p in [self.plan, self.state]]
        result = state['results'][0]
        result['snapshot'] = plan['targets'][0]['baseline']
        result['snapshotFileSha256'] = plan['targets'][0]['baselineFileSha256']
        result['event']['version_id'] = 'old'
        batch.write_json(self.state, state)
        with closing(sqlite3.connect(self.candidate)) as con, con:
            # Equal content keeps the original tag and never records a move.
            con.execute("DELETE FROM version_tag_event WHERE acronym='X'")
            con.execute("UPDATE version_tag SET version_id='old' WHERE acronym='X'")
            con.execute("UPDATE ingest_event SET version_id='old' WHERE id='new-X'")

    def capture_imports(self, *bodies):
        """Archive imports for the new download and record them as its run does."""
        state = json.loads(self.state.read_text())
        event = state['results'][0]['event']
        manifest, documents = write_capture(self.root / 'snapshots/X/imports', event['raw_file_hash'], *bodies)
        files = sorted(documents) + [manifest]
        state['results'][0]['observation']['imports'] = {str(p.relative_to(self.root)): batch.sha(p) for p in files}
        batch.write_json(self.state, state)
        return manifest, documents

    def test_bundle_carries_only_the_new_event_mapping(self):
        set_notations(self.root / 'snapshots/X/new.sqlite', CODES)
        self.record_current_files()
        self.bind(map_digest(CODES))
        manifest = self.bundle_manifest()
        self.assertEqual([{'event_id': 'new-X', 'notation_map_digest': map_digest(CODES)}], manifest['eventMappings'])
        self.assertEqual([e['id'] for e in manifest['events']], [m['event_id'] for m in manifest['eventMappings']])

    def test_new_event_without_a_mapping_cannot_be_packaged(self):
        with closing(sqlite3.connect(self.candidate)) as con, con:
            con.execute("DELETE FROM ingest_event_mapping WHERE event_id='new-X'")
        with self.assertRaisesRegex(ValueError, 'records no notation map for X'):
            batch.bundle(self.args)

    def test_historical_event_mappings_cannot_change(self):
        with closing(sqlite3.connect(self.candidate)) as con:
            for change in ["UPDATE ingest_event_mapping SET notation_map_digest='other' WHERE event_id='earlier-X'",
                           "DELETE FROM ingest_event_mapping WHERE event_id='earlier-X'", 'DROP TABLE ingest_event_mapping']:
                with self.subTest(change=change):
                    with con:
                        con.execute(change)
                    with self.assertRaisesRegex(ValueError, 'Historical event mappings changed'):
                        batch.bundle(self.args)
                    with con:
                        if change.startswith('DELETE'):
                            con.execute('INSERT INTO ingest_event_mapping VALUES(?,?)', ('earlier-X', UNCAPTURED))
                        elif change.startswith('UPDATE'):
                            con.execute("UPDATE ingest_event_mapping SET notation_map_digest=? WHERE event_id='earlier-X'",
                                        (UNCAPTURED,))

    def test_binding_added_to_an_unbound_historical_event_blocks_bundle(self):
        with closing(sqlite3.connect(self.baseline)) as con, con:
            con.execute('DROP TABLE ingest_event_mapping')
        plan, state = [json.loads(p.read_text()) for p in [self.plan, self.state]]
        batch.write_json(self.plan, dict(plan, baselineCatalogSha256=batch.sha(self.baseline)))
        batch.write_json(self.state, dict(state, planSha256=batch.sha(self.plan)))
        with self.assertRaisesRegex(ValueError, 'Historical event mappings changed'):
            batch.bundle(self.args)
        with closing(sqlite3.connect(self.candidate)) as con, con:
            con.execute("DELETE FROM ingest_event_mapping WHERE event_id='earlier-X'")
        self.assertEqual(['new-X'], [m['event_id'] for m in self.bundle_manifest()['eventMappings']])

    def test_new_content_must_hold_the_observed_map_intact(self):
        path = self.root / 'snapshots/X/new.sqlite'
        set_notations(path, CODES)
        self.record_current_files()
        self.bind(map_digest(RECODED))
        with self.assertRaisesRegex(ValueError, 'has no notation map ' + map_digest(RECODED)):
            batch.bundle(self.args)
        self.bind(map_digest(CODES))
        with closing(sqlite3.connect(path)) as con, con:
            con.execute("UPDATE notation SET value='C-999'")
        self.record_current_files()  # The recorded digest and file checksum both look current.
        with self.assertRaisesRegex(ValueError, 'Damaged notation map'):
            batch.bundle(self.args)

    def test_equal_content_is_bound_only_to_a_map_the_served_file_holds(self):
        path = self.root / 'snapshots/X/old.sqlite'
        set_notations(path, CODES)
        self.record_current_files()
        self.observe_held_content()
        self.bind(map_digest(RECODED))
        with self.assertRaisesRegex(ValueError, 'has no notation map ' + map_digest(RECODED)):
            batch.bundle(self.args)
        archive_notations(path, RECODED)
        self.record_current_files()
        self.observe_held_content()
        manifest = self.bundle_manifest()
        self.assertEqual(map_digest(RECODED), manifest['eventMappings'][0]['notation_map_digest'])
        self.assertEqual(batch.sha(path), manifest['files']['snapshots/X/old.sqlite'])
        for damage in ["UPDATE notation_map_entry SET value='C-999'", 'DELETE FROM notation_map_entry']:
            with self.subTest(damage=damage):
                with closing(sqlite3.connect(path)) as con, con:
                    con.execute(damage)
                self.record_current_files()
                self.observe_held_content()
                with self.assertRaisesRegex(ValueError, 'Damaged notation map'):
                    batch.bundle(self.args)

    def test_map_archived_in_the_served_file_after_planning_still_needs_a_new_baseline(self):
        self.observe_held_content()
        self.bind(archive_notations(self.root / 'snapshots/X/old.sqlite', RECODED))
        with self.assertRaisesRegex(ValueError, 'Historical snapshot bytes changed: X'):
            batch.bundle(self.args)

    def test_bundle_contains_verified_imports_before_their_manifest(self):
        manifest_file, documents = self.capture_imports(b'<first/>', b'<second/>')
        # The same directory serves other downloads. Theirs are neither checked nor exported.
        other, _ = write_capture(manifest_file.parent, 'f' * 64, b'<other/>')
        other.write_text('damaged')
        files = [str(p.relative_to(self.root)) for p in sorted(documents) + [manifest_file]]
        manifest = self.bundle_manifest()
        self.assertEqual(files, [name for name in manifest['files'] if '/imports/' in name])
        with tarfile.open(self.args.output / 'ontology-refresh.tar.gz') as archive:
            self.assertEqual(files, [name for name in archive.getnames() if '/imports/' in name])
            for name in files:
                self.assertEqual(manifest['files'][name], hashlib.sha256(archive.extractfile(name).read()).hexdigest())

    def test_missing_or_altered_imports_block_bundle(self):
        manifest_file, (document,) = self.capture_imports(b'<import/>' * 100)
        whole, listing = document.read_bytes(), manifest_file.read_bytes()
        for path, content, problem in [
                (document, None, 'Archived import .* of X is missing'), (document, b'not gzip', 'Archived import'),
                (document, whole[:-12], 'Archived import'), (document, gzip.compress(b'<other/>'), 'Archived import'),
                (manifest_file, listing + b' ', 'Import manifest .* holds other bytes'),
                (manifest_file, None, 'archived imports changed: X')]:
            with self.subTest(path=path.name[-8:], content=content and content[:12]):
                path.unlink() if content is None else path.write_bytes(content)
                with self.assertRaisesRegex(ValueError, problem):
                    batch.bundle(self.args)
                document.write_bytes(whole)
                manifest_file.write_bytes(listing)
        self.bundle_manifest()

    def test_import_lost_after_an_equal_content_run_blocks_bundle(self):
        self.observe_held_content()
        manifest_file, _ = self.capture_imports(b'<import/>')
        self.assertIn(str(manifest_file.relative_to(self.root)), self.bundle_manifest()['files'])
        manifest_file.unlink()
        with self.assertRaisesRegex(ValueError, 'archived imports changed: X'):
            batch.bundle(self.args)

    def test_manifest_named_by_the_snapshot_must_exist(self):
        path, raw = self.root / 'snapshots/X/new.sqlite', self.root / 'snapshots/X/raw.sqlite'
        name = f"{batch.sha(raw)}-{'a' * 64}.json"
        with closing(sqlite3.connect(path)) as con, con:
            con.execute('CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT)')
            con.execute("INSERT INTO meta VALUES('extraction_imports',?)",
                        (json.dumps(dict(rawFileHash=batch.sha(raw), manifest=name)),))
        self.record_current_files()
        with self.assertRaisesRegex(ValueError, f'Import manifest {name} of X is missing'):
            batch.bundle(self.args)

    def test_result_from_before_observation_evidence_requires_a_new_refresh(self):
        state = json.loads(self.state.read_text())
        del state['results'][0]['observation']
        batch.write_json(self.state, state)
        with self.assertRaisesRegex(ValueError, 'recorded no notation map and import evidence for X; refresh it again'):
            batch.bundle(self.args)
        self.assertFalse(self.args.output.exists())

    def test_bundle_rechecks_stored_targets_even_on_confirmed_upstream_removal(self):
        with closing(sqlite3.connect(self.root / 'snapshots/X/old.sqlite')) as con, con:
            con.execute("INSERT INTO concept VALUES(2,'urn:gone','gone',0)")
        plan = json.loads(self.plan.read_text())
        plan['targets'][0]['protectedIris'] = ['urn:gone']
        batch.write_json(self.plan, plan)
        self.record_current_files()
        state = json.loads(self.state.read_text())
        state['results'][0]['retention'] = {'removed': [{'iri': 'urn:gone', 'bioportalStatus': 404}]}
        batch.write_json(self.state, state)
        with self.assertRaisesRegex(ValueError, 'Stored constraint targets lost for X'):
            batch.bundle(self.args)

    def test_validated_status_and_stale_counts_cannot_hide_definition_loss(self):
        with closing(sqlite3.connect(self.root / 'snapshots/X/old.sqlite')) as con, con:
            con.execute("INSERT INTO definition VALUES(1,'meaning')")
        self.record_current_files()
        state = json.loads(self.state.read_text())
        state['results'][0]['retention'] = dict(classCount=1, removed=[], missingDefinitions=0, blankLabels=0)
        batch.write_json(self.state, state)
        with self.assertRaisesRegex(ValueError, 'Content review required.*definition'):
            batch.bundle(self.args)

    def test_refresh_requires_a_new_download_for_this_attempt(self):
        with closing(batch.read_db(self.baseline)) as before, closing(batch.read_db(self.candidate)) as after:
            old = batch.event_ids(before, 'X')
            self.assertEqual('new-X', batch.refresh_event(after, 'X', 17, old)['id'])
            for seen in (set(), batch.event_ids(after)):
                with self.assertRaisesRegex(ValueError, 'one new successful'):
                    batch.refresh_event(after, 'X', 17, seen)

    def test_unchanged_snapshot_preserves_new_download_and_completion_times(self):
        state = json.loads(self.state.read_text())
        result = state['results'][0]
        result['snapshot'] = json.loads(self.plan.read_text())['targets'][0]['baseline']
        result['snapshotFileSha256'] = batch.sha(self.root / 'snapshots/X/old.sqlite')
        result['event']['version_id'] = 'old'
        batch.write_json(self.state, state)
        with closing(sqlite3.connect(self.candidate)) as con, con:
            tag_history.move_latest(con, 'X', 'old', 'test')
            con.execute("UPDATE ingest_event SET version_id='old' WHERE id='new-X'")
        batch.bundle(self.args)
        manifest = json.loads((self.args.output / 'bundle-manifest.json').read_text())
        self.assertEqual([result['event']], manifest['events'])
        result['event']['id'] = 'earlier-X'
        batch.write_json(self.state, state)
        with self.assertRaisesRegex(ValueError, 'one new successful'):
            batch.bundle(self.args)

    def test_bundle_rejects_modified_timestamps_and_lost_history(self):
        with closing(sqlite3.connect(self.candidate)) as con:
            for field, value, problem in [('completed_at', '2026-11-01T11:00:00Z', 'event changed'),
                                          ('retrieved_at', None, 'Invalid ingest timestamps'),
                                          ('completed_at', '2025-01-01T00:00:00Z', 'Invalid ingest timestamps'),
                                          ('kind', 'reextract', 'one new successful'),
                                          ('status', 'failed', 'one new successful')]:
                with self.subTest(field=field, value=value), con:
                    con.execute(f"UPDATE ingest_event SET {field}=? WHERE id='new-X'", (value,))
                with self.assertRaisesRegex(ValueError, problem):
                    batch.bundle(self.args)
                with con:
                    original = json.loads(self.state.read_text())['results'][0]['event'][field]
                    con.execute(f"UPDATE ingest_event SET {field}=? WHERE id='new-X'", (original,))
            with con:
                con.execute("DELETE FROM ingest_event WHERE id='earlier-X'")
        with self.assertRaisesRegex(ValueError, 'Historical ingest events'):
            batch.bundle(self.args)

    def test_unrecorded_removed_identifier_cannot_be_packaged(self):
        with closing(sqlite3.connect(self.root / 'snapshots/X/old.sqlite')) as con, con:
            con.execute("INSERT INTO concept VALUES(2,'urn:removed','removed',0)")
        self.record_current_files()
        with self.assertRaisesRegex(ValueError, 'Content review required.*unverified'):
            batch.bundle(self.args)

    def test_content_review_requires_the_exact_baseline_and_retained_evidence(self):
        with closing(sqlite3.connect(self.root / 'snapshots/X/old.sqlite')) as con, con:
            con.execute("INSERT INTO concept VALUES(2,'urn:removed','removed',0)")
        self.record_current_files()
        plan, state = [json.loads(p.read_text()) for p in [self.plan, self.state]]
        target, result = plan['targets'][0], state['results'][0]
        evidence = self.root / 'source-review.json'
        evidence.write_text('{"removedFromReviewedSource": ["urn:removed"]}')
        path = self.root / 'content-review.json'
        review = dict(status='approved', category='content', acronym='X', versionId='new',
                      snapshotFileSha256=result['snapshotFileSha256'], rawFileHash=result['event']['raw_file_hash'],
                      baselineVersionId='old', baselineFileSha256=target['baselineFileSha256'],
                      checks={'sourceRetirementReviewed': True},
                      evidence=[{'path': str(evidence), 'sha256': batch.sha(evidence)}])
        def record():
            batch.write_json(path, review)
            result['reviews'] = {'content': {'path': str(path), 'sha256': batch.sha(path)}}
            batch.write_json(self.state, state)
        record()
        batch.bundle(self.args)
        review['baselineFileSha256'] = 'another baseline'
        record()
        with self.assertRaisesRegex(ValueError, 'Content review baseline differs'):
            batch.bundle(self.args)
        review['baselineFileSha256'] = target['baselineFileSha256']
        record()
        evidence.write_text('{"reviewWithdrawn": true}')
        with self.assertRaisesRegex(ValueError, 'Content review required'):
            batch.bundle(self.args)

    def test_quarantined_snapshot_never_enters_promotion_bundle(self):
        batch.bundle(self.args)
        with tarfile.open(self.args.output / 'ontology-refresh.tar.gz') as archive:
            names = archive.getnames()
            self.assertIn('snapshots/X/new.sqlite', names)
            self.assertFalse(any(n.startswith('snapshots/Y/') for n in names))
        manifest = json.loads((self.args.output / 'bundle-manifest.json').read_text())
        self.assertEqual(['Y'], [r['acronym'] for r in manifest['excluded']])

    def test_single_system_catalog_without_source_system_still_bundles(self):
        times = dict(retrieved_at='2026-10-01T11:00:01.234567Z', completed_at='2026-10-01T11:00:02.345678Z')
        state = json.loads(self.state.read_text())
        state['results'][0]['event'].update(times)
        batch.write_json(self.state, state)
        with closing(sqlite3.connect(self.candidate)) as con, con:
            con.execute("UPDATE ingest_event SET retrieved_at=?,completed_at=? WHERE id='new-X'", tuple(times.values()))
        batch.bundle(self.args)
        manifest = json.loads((self.args.output / 'bundle-manifest.json').read_text())
        self.assertEqual([[state['results'][0]['snapshot']], [{'acronym': 'X', 'name': 'X'}], [state['results'][0]['event']]],
                         [manifest[key] for key in ('snapshots', 'sources', 'events')])
        self.assertEqual(['Y'], [r['acronym'] for r in manifest['excluded']])

    def test_incomplete_batch_cannot_be_packaged(self):
        state = json.loads(self.state.read_text())
        state['pending'] = 1
        batch.write_json(self.state, state)
        with self.assertRaisesRegex(ValueError, 'finished'):
            batch.bundle(self.args)

    def test_quarantined_latest_tag_change_blocks_bundle(self):
        with closing(sqlite3.connect(self.candidate)) as con, con:
            con.execute("UPDATE version_tag SET version_id='new' WHERE acronym='Y'")
        with self.assertRaisesRegex(ValueError, 'Unexpected latest tag'):
            batch.bundle(self.args)

    def test_bundle_requires_history_that_explains_every_tag(self):
        original = self.candidate.read_bytes()
        for change, problem in [
                ('DROP TABLE version_tag_event', 'Tag moved without recorded history: bioportal:X:latest'),
                ("UPDATE version_tag_event SET previous_version_id='other'", 'does not continue'),
                ("UPDATE version_tag_event SET recorded_at='2026-10-01'", 'Invalid tag history timestamp'),
                ("INSERT INTO version_tag VALUES('Y','pinned','new')",
                 'Tag moved without recorded history: bioportal:Y:pinned')]:
            with self.subTest(change=change):
                self.candidate.write_bytes(original)
                with closing(sqlite3.connect(self.candidate)) as con, con:
                    con.execute(change)
                with self.assertRaisesRegex(ValueError, problem):
                    batch.bundle(self.args)

    def test_held_ingest_cannot_rename_the_baseline_source(self):
        for catalog in [self.baseline, self.candidate]:
            with closing(sqlite3.connect(catalog)) as con, con:
                con.execute('ALTER TABLE ontology_source ADD COLUMN iri TEXT')
                con.execute("UPDATE ontology_source SET iri='urn:original' WHERE acronym='Y'")
        plan = json.loads(self.plan.read_text())
        plan['baselineCatalogSha256'] = batch.sha(self.baseline)
        batch.write_json(self.plan, plan)
        state = json.loads(self.state.read_text())
        state['planSha256'] = batch.sha(self.plan)
        batch.write_json(self.state, state)
        with closing(sqlite3.connect(self.candidate)) as con, con:
            con.execute("UPDATE ontology_source SET name='Different ontology with same acronym',iri='urn:other' WHERE acronym='Y'")
        with self.assertRaisesRegex(ValueError, 'Held source metadata changed'):
            batch.bundle(self.args)
        batch.restore_held_source(self.baseline, self.candidate, 'Y')
        batch.bundle(self.args)
        with closing(sqlite3.connect(self.candidate)) as con, con:
            self.assertEqual(('Y', 'urn:original'), con.execute("SELECT name,iri FROM ontology_source WHERE acronym='Y'").fetchone())
            self.assertEqual(1, con.execute("SELECT count(*) FROM snapshot WHERE acronym='Y' AND version_id='new'").fetchone()[0],
                             'keep the rejected candidate for review without changing the served source')

    def test_history_rewrite_blocks_bundle(self):
        with closing(sqlite3.connect(self.candidate)) as con, con:
            con.execute("UPDATE snapshot SET file_path='changed' WHERE version_id='old'")
        with self.assertRaisesRegex(ValueError, 'Historical snapshot metadata'):
            batch.bundle(self.args)

    def test_changed_archived_download_blocks_bundle(self):
        (self.root / 'snapshots/X/raw.sqlite').write_bytes(b'changed source')
        with self.assertRaisesRegex(ValueError, 'Archived download differs'):
            batch.bundle(self.args)

    def test_bundle_rechecks_hierarchy_even_for_an_earlier_validated_result(self):
        plan = json.loads(self.plan.read_text())
        plan['targets'][0]['baseline']['edge_count'] = 100
        batch.write_json(self.plan, plan)
        state = json.loads(self.state.read_text())
        state['planSha256'] = batch.sha(self.plan)
        state['results'][0]['snapshot']['edge_count'] = 0
        batch.write_json(self.state, state)
        with self.assertRaisesRegex(ValueError, 'Hierarchy review required'):
            batch.bundle(self.args)

    def test_bundle_rechecks_multi_file_zip_for_an_earlier_validated_result(self):
        raw = self.root / 'snapshots/X/raw.sqlite'
        with zipfile.ZipFile(raw, 'w') as archive:
            archive.writestr('main.owl', '<ontology/>')
            archive.writestr('imports/module.owl', '<ontology/>')
        state = json.loads(self.state.read_text())
        state['results'][0]['event']['raw_file_hash'] = batch.sha(raw)
        batch.write_json(self.state, state)
        with self.assertRaisesRegex(ValueError, 'Archive review required'):
            batch.bundle(self.args)

    def test_bundle_rechecks_recorded_content_reviews(self):
        state = json.loads(self.state.read_text())
        state['results'][0]['reviews'] = {'content': {'path': str(self.root / 'missing'), 'sha256': 'stale'}}
        batch.write_json(self.state, state)
        with self.assertRaisesRegex(ValueError, 'Recorded review evidence changed'):
            batch.bundle(self.args)

    def test_bundle_accepts_exact_archive_review_and_rejects_changed_evidence(self):
        raw = self.root / 'snapshots/X/raw.sqlite'
        with zipfile.ZipFile(raw, 'w') as archive:
            archive.writestr('main.owl', '<ontology/>')
            archive.writestr('imports/module.owl', '<ontology/>')
        state = json.loads(self.state.read_text())
        result = state['results'][0]
        result['event']['raw_file_hash'] = batch.sha(raw)
        with closing(sqlite3.connect(self.candidate)) as con, con:
            con.execute("UPDATE ingest_event SET raw_file_hash=? WHERE id='new-X'", (batch.sha(raw),))
        evidence = self.root / 'coverage.json'
        evidence.write_text('{"missing": []}')
        review = self.root / 'archive-review.json'
        batch.write_json(review, dict(status='approved', category='archive', acronym='X',
            versionId=result['snapshot']['version_id'], snapshotFileSha256=result['snapshotFileSha256'],
            rawFileHash=batch.sha(raw), checks={'coverage': True},
            evidence=[{'path': str(evidence), 'sha256': batch.sha(evidence)}]))
        result['reviews'] = {'archive': {'path': str(review), 'sha256': batch.sha(review)}}
        batch.write_json(self.state, state)
        batch.bundle(self.args)
        manifest = json.loads((self.args.output / 'bundle-manifest.json').read_text())
        self.assertEqual(result['reviews'], manifest['validation']['X']['reviews'])
        evidence.write_text('{"missing": ["urn:lost"]}')
        with self.assertRaisesRegex(ValueError, 'Archive review required'):
            batch.bundle(self.args)


class RefreshSourceSystemTest(unittest.TestCase):
    """A refresh writes BioPortal sources only, even where another system uses the same acronym."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = self.root = Path(self.temp.name).resolve()
        self.baseline, self.candidate = root / 'baseline.sqlite', root / 'candidate.sqlite'
        self.plan, self.state = root / 'plan.json', root / 'run' / 'state.json'
        with closing(sqlite3.connect(self.baseline)) as con, con:
            con.executescript("""
                CREATE TABLE ontology_source(source_system TEXT NOT NULL DEFAULT 'bioportal', acronym TEXT NOT NULL,
                    name TEXT NOT NULL, PRIMARY KEY(source_system,acronym));
                CREATE TABLE snapshot(version_id TEXT NOT NULL, source_system TEXT NOT NULL DEFAULT 'bioportal',
                    acronym TEXT NOT NULL, class_count INTEGER, edge_count INTEGER, file_path TEXT NOT NULL,
                    PRIMARY KEY(version_id,source_system,acronym));
                CREATE TABLE version_tag(source_system TEXT NOT NULL DEFAULT 'bioportal', acronym TEXT NOT NULL,
                    tag TEXT NOT NULL, version_id TEXT NOT NULL, PRIMARY KEY(source_system,acronym,tag));
                CREATE TABLE ingest_event(id TEXT PRIMARY KEY, source_system TEXT NOT NULL DEFAULT 'bioportal',
                    acronym TEXT, version_id TEXT, kind TEXT, status TEXT, backend TEXT, submission_id INTEGER,
                    started_at TEXT, retrieved_at TEXT, completed_at TEXT, raw_file_path TEXT, raw_file_hash TEXT);
                """ + MAPPING_TABLE)
            self.add(con, 'bioportal', 'X', 'x1', latest=True)
            # The reviewed layout: the current distribution is served and the historic key has no latest tag.
            self.add(con, 'bioportal', 'GAZ', 'gaz-historic')
            self.add(con, 'bioportal-current', 'GAZ', 'gaz-current', latest=True)

    def add(self, con, system, acronym, version, latest=False):
        relative = Path('snapshots', *([] if system == 'bioportal' else [system]), acronym, version + '.sqlite')
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as snapshot, snapshot:
            snapshot.executescript("""CREATE TABLE concept(id INTEGER PRIMARY KEY,iri TEXT,pref_label TEXT,obsolete INTEGER);
                CREATE TABLE definition(concept_id INTEGER,value TEXT);
                INSERT INTO concept VALUES(1,'urn:shared','shared',0);""")
        con.execute('INSERT OR IGNORE INTO ontology_source VALUES(?,?,?)', (system, acronym, system + ' ' + acronym))
        con.execute('INSERT INTO snapshot VALUES(?,?,?,1,1,?)', (version, system, acronym, str(relative)))
        if latest:
            con.execute("INSERT INTO version_tag VALUES(?,?,'latest',?)", (system, acronym, version))

    def add_event(self, con, event_id, system, acronym, version):
        raw = self.root / 'snapshots' / acronym / (event_id + '.raw')
        raw.write_bytes(b'downloaded')
        con.execute("INSERT INTO ingest_event VALUES(?,?,?,?,'ingest','succeeded','bioportal',2,?,?,?,?,?)",
                    (event_id, system, acronym, version, '2026-12-01T10:00:00Z', '2026-12-01T10:00:01.000001Z',
                     '2026-12-01T10:00:02.000001Z', str(raw.relative_to(self.root)), batch.sha(raw)))
        con.execute('INSERT INTO ingest_event_mapping VALUES(?,?)', (event_id, UNCAPTURED))

    def rows(self, catalog, sql):
        with closing(batch.read_db(catalog)) as con:
            return [tuple(row) for row in con.execute(sql)]

    def tags(self, catalog):
        return {row[:2]: row[2] for row in self.rows(
            catalog, "SELECT source_system,acronym,version_id FROM version_tag WHERE tag='latest'")}

    def make_plan(self, *served, reviewed=()):
        upstream = dict(submissionId=2, latestParsedSubmissionId=2, latestIndexedSubmissionId=2)
        audit = {'catalog': str(self.baseline), 'rows': [
            dict(acronym=a, version_id=v, status='behind_upstream', upstream=upstream) for a, v in served],
            'selectionPolicy': 'latest RDF and INDEXED must identify the same submission; never highest upload alone'}
        return batch.make_plan(audit, self.baseline, reviewed)

    def write_older_plan(self):
        """An unscoped planner took the current distribution as the BioPortal baseline."""
        plan = self.make_plan(('X', 'x1'))
        with closing(batch.read_db(self.baseline)) as con:
            row = dict(con.execute("SELECT * FROM snapshot WHERE version_id='gaz-current'").fetchone())
        plan['targets'].append(dict(plan['targets'][0], acronym='GAZ', baseline=row,
                                    baselineFileSha256=batch.sha(self.root / row['file_path'])))
        batch.write_json(self.plan, plan)

    def run_batch(self, during_ingest=lambda con: None, gate=0):
        def process(command, **_):
            if 'RefreshSnapshotGate' in command:
                return SimpleNamespace(returncode=gate)
            with closing(sqlite3.connect(self.candidate)) as con, con:
                acronym = command[-1]
                self.add(con, 'bioportal', acronym, 'x2')
                self.add_event(con, 'new-' + acronym, 'bioportal', acronym, 'x2')
                con.execute("UPDATE ontology_source SET name='renamed' WHERE source_system='bioportal' AND acronym=?", (acronym,))
                during_ingest(con)
            return SimpleNamespace(returncode=0)
        classpath = self.root / 'classpath.txt'
        classpath.write_text('unused')
        args = SimpleNamespace(plan=self.plan, candidate=self.candidate, output=self.state.parent, classpath=classpath,
                               ingest_classes=self.root, gate_classes=self.root, server_jar=self.root / 'server.jar',
                               limit=0, heap='1g', timeout=5, max_removals=20)
        with mock.patch.object(batch.subprocess, 'run', process), \
                mock.patch.object(batch, 'latest', return_value={'submissionId': 2}), \
                mock.patch.dict(os.environ, JAVA_HOME='/unused', CEDAR_BIOPORTAL_API_KEY='unused'), \
                contextlib.redirect_stdout(io.StringIO()):
            batch.run(args)
        return json.loads(self.state.read_text())['results']

    def bundle(self):
        with contextlib.redirect_stdout(io.StringIO()):
            batch.bundle(SimpleNamespace(plan=self.plan, state=self.state, output=self.root / 'bundle'))
        return json.loads((self.root / 'bundle/bundle-manifest.json').read_text())

    def add_foreign_x(self, con):
        self.add(con, 'obofoundry', 'X', 'x1', latest=True)

    def test_plan_holds_shared_and_foreign_only_acronyms(self):
        with closing(sqlite3.connect(self.baseline)) as con, con:
            for system in ('bioportal', 'obofoundry'):
                self.add(con, system, 'BOTH', 'same-content', latest=True)
            self.add(con, 'agroportal', 'ONLY', 'f1', latest=True)
        plan = self.make_plan(('X', 'x1'), ('GAZ', 'gaz-current'), ('BOTH', 'same-content'), ('ONLY', 'f1'),
                              reviewed=['ONLY'])
        self.assertEqual([('X', 'bioportal')],
                         [(t['acronym'], t['baseline']['source_system']) for t in plan['targets']])
        self.assertEqual({'GAZ': 'ambiguous_source_system: bioportal-current',
                          'BOTH': 'ambiguous_source_system: obofoundry',
                          'ONLY': 'ambiguous_source_system: agroportal'},
                         {h['acronym']: h['reason'] for h in plan['held']})

    def test_older_plan_is_refused_before_a_candidate_exists(self):
        self.write_older_plan()
        with self.assertRaisesRegex(ValueError, 'GAZ.*bioportal-current'):
            self.run_batch()
        self.assertFalse(self.candidate.exists())
        self.assertFalse(self.state.exists())

    def test_resume_of_an_older_plan_leaves_candidate_and_state_unchanged(self):
        self.write_older_plan()
        shutil.copyfile(self.baseline, self.candidate)
        self.state.parent.mkdir()
        batch.write_json(self.state, {'planSha256': batch.sha(self.plan), 'candidate': str(self.candidate),
                                      'results': [{'acronym': 'X', 'status': 'validated'}]})
        before = [path.read_bytes() for path in (self.candidate, self.state)]
        with self.assertRaisesRegex(ValueError, 'GAZ.*bioportal-current'):
            self.run_batch()
        self.assertEqual(before, [path.read_bytes() for path in (self.candidate, self.state)])

    def test_finished_batch_from_an_older_plan_cannot_be_packaged(self):
        self.write_older_plan()
        shutil.copyfile(self.baseline, self.candidate)
        self.state.parent.mkdir()
        batch.write_json(self.state, {'planSha256': batch.sha(self.plan), 'candidate': str(self.candidate),
                                      'pending': 0, 'results': []})
        with self.assertRaisesRegex(ValueError, 'GAZ.*bioportal-current'):
            self.bundle()

    def test_plan_without_a_bioportal_latest_tag_is_refused(self):
        plan = self.make_plan(('X', 'x1'))
        with closing(sqlite3.connect(self.baseline)) as con, con:
            con.execute("DELETE FROM version_tag WHERE acronym='X'")
        batch.write_json(self.plan, dict(plan, baselineCatalogSha256=batch.sha(self.baseline)))
        with self.assertRaisesRegex(ValueError, 'Planned baseline is not the BioPortal latest: X'):
            self.run_batch()
        self.assertFalse(self.candidate.exists())

    def test_refresh_and_bundle_leave_both_gaz_sources_unchanged(self):
        batch.write_json(self.plan, self.make_plan(('X', 'x1')))
        self.assertEqual([('validated', [])], [(r['status'], r['issues']) for r in self.run_batch()])
        self.assertEqual({('bioportal', 'X'): 'x2', ('bioportal-current', 'GAZ'): 'gaz-current'}, self.tags(self.candidate))
        gaz = "SELECT * FROM {} WHERE acronym='GAZ' ORDER BY source_system"
        for table in ('ontology_source', 'snapshot', 'version_tag'):
            self.assertEqual(self.rows(self.baseline, gaz.format(table)), self.rows(self.candidate, gaz.format(table)))
        with closing(batch.read_db(self.candidate)) as con:
            event, = tag_history.events(con)
        self.assertEqual(('bioportal', 'X', 'latest', 'x1', 'x2', 'batch-refresh'),
                         tuple(event[c] for c in tag_history.COLUMNS[1:-1]))
        batch.event_instant(event['recorded_at'])
        self.assertEqual([], self.rows(self.baseline, "SELECT 1 FROM sqlite_master WHERE name='version_tag_event'"))
        manifest = self.bundle()
        for key in ('snapshots', 'sources', 'events'):
            self.assertEqual([('bioportal', 'X')], [(r['source_system'], r['acronym']) for r in manifest[key]])

    def test_run_records_imports_and_mapping_that_the_bundle_carries(self):
        batch.write_json(self.plan, self.make_plan(('X', 'x1')))
        captured = []
        def capture(con):
            captured.extend(write_capture(self.root / 'snapshots/X/imports',
                                          batch.sha(self.root / 'snapshots/X/new-X.raw'), b'<import/>'))
        result, = self.run_batch(capture)
        self.assertEqual(('validated', []), (result['status'], result['issues']))
        files = [str(p.relative_to(self.root)) for p in (captured[1][0], captured[0])]
        self.assertEqual({'notationMapDigest': UNCAPTURED, 'imports': {f: batch.sha(self.root / f) for f in files}},
                         result['observation'])
        manifest = self.bundle()
        self.assertEqual([{'event_id': 'new-X', 'notation_map_digest': UNCAPTURED}], manifest['eventMappings'])
        self.assertLessEqual(set(files), set(manifest['files']))

    def test_run_holds_a_download_whose_mapping_or_imports_were_lost(self):
        def unbind(con):
            con.execute("DELETE FROM ingest_event_mapping WHERE event_id='new-X'")
        def lose_import(con):
            _, (document,) = write_capture(self.root / 'snapshots/X/imports',
                                           batch.sha(self.root / 'snapshots/X/new-X.raw'), b'<import/>')
            document.unlink()
        for change, problem in [(unbind, 'records no notation map for X'), (lose_import, 'Archived import')]:
            with self.subTest(problem=problem):
                shutil.rmtree(self.state.parent, ignore_errors=True)
                for path in (self.candidate, self.root / 'snapshots/X/x2.sqlite'):
                    path.unlink(missing_ok=True)
                batch.write_json(self.plan, self.make_plan(('X', 'x1')))
                result, = self.run_batch(change)
                self.assertEqual('failed', result['status'])
                self.assertRegex(result['issues'][0], problem)
                self.assertEqual('x1', self.tags(self.candidate)['bioportal', 'X'])
                self.assertEqual([('bioportal X',)], self.rows(
                    self.candidate, "SELECT name FROM ontology_source WHERE acronym='X'"))

    def test_promotion_moves_only_the_bioportal_tag(self):
        batch.write_json(self.plan, self.make_plan(('X', 'x1')))
        self.assertEqual(['validated'], [r['status'] for r in self.run_batch(self.add_foreign_x)])
        tags = self.tags(self.candidate)
        self.assertEqual(('x2', 'x1'), (tags['bioportal', 'X'], tags['obofoundry', 'X']))
        with self.assertRaisesRegex(ValueError, 'Unexpected latest tag: obofoundry:X'):
            self.bundle()

    def test_held_refresh_restores_only_the_bioportal_source(self):
        batch.write_json(self.plan, self.make_plan(('X', 'x1')))
        self.assertEqual(['review'], [r['status'] for r in self.run_batch(self.add_foreign_x, gate=1)])
        self.assertEqual([('bioportal', 'bioportal X'), ('obofoundry', 'obofoundry X')], self.rows(
            self.candidate, "SELECT source_system,name FROM ontology_source WHERE acronym='X' ORDER BY source_system"))
        tags = self.tags(self.candidate)
        self.assertEqual(('x1', 'x1'), (tags['bioportal', 'X'], tags['obofoundry', 'X']))
        with closing(batch.read_db(self.candidate)) as con:
            self.assertEqual([], tag_history.events(con), 'a held refresh moves no tag')

    def test_restore_from_an_unmigrated_baseline_spares_the_other_system(self):
        legacy = self.root / 'legacy.sqlite'
        with closing(sqlite3.connect(legacy)) as con, con:
            con.execute('CREATE TABLE ontology_source(acronym TEXT PRIMARY KEY, name TEXT)')
            con.execute("INSERT INTO ontology_source VALUES('GAZ','original')")
        shutil.copyfile(self.baseline, self.candidate)
        batch.restore_held_source(legacy, self.candidate, 'GAZ')
        self.assertEqual([('bioportal', 'original'), ('bioportal-current', 'bioportal-current GAZ')], self.rows(
            self.candidate, "SELECT source_system,name FROM ontology_source WHERE acronym='GAZ' ORDER BY source_system"))

    def test_missing_candidate_tag_cannot_be_reported_as_validated(self):
        batch.write_json(self.plan, self.make_plan(('X', 'x1')))
        result, = self.run_batch(lambda con: con.execute("DELETE FROM version_tag WHERE acronym='X'"))
        self.assertEqual(('failed', ['Missing BioPortal latest tag: X']), (result['status'], result['issues']))

    def test_bundle_rejects_changed_or_added_gaz_latest_tags(self):
        batch.write_json(self.plan, self.make_plan(('X', 'x1')))
        self.run_batch()
        for change, undo, name in [
                ("UPDATE version_tag SET version_id='gaz-historic' WHERE source_system='bioportal-current'",
                 "UPDATE version_tag SET version_id='gaz-current' WHERE source_system='bioportal-current'",
                 'bioportal-current:GAZ'),
                ("INSERT INTO version_tag VALUES('bioportal','GAZ','latest','gaz-historic')",
                 "DELETE FROM version_tag WHERE source_system='bioportal' AND acronym='GAZ'", 'bioportal:GAZ')]:
            with self.subTest(name=name), closing(sqlite3.connect(self.candidate)) as con:
                with con:
                    con.execute(change)
                with self.assertRaisesRegex(ValueError, 'Unexpected latest tag: ' + name):
                    self.bundle()
                with con:
                    con.execute(undo)
        self.bundle()

    def test_events_of_another_system_are_neither_prior_nor_new_downloads(self):
        with closing(sqlite3.connect(self.baseline)) as con, con:
            self.add_event(con, 'foreign', 'bioportal-current', 'GAZ', 'gaz-current')
        with closing(batch.read_db(self.baseline)) as con:
            self.assertEqual(set(), batch.event_ids(con, 'GAZ'))
            with self.assertRaisesRegex(ValueError, 'one new successful'):
                batch.refresh_event(con, 'GAZ', 2, set())
        with closing(sqlite3.connect(self.baseline)) as con, con:
            self.add_event(con, 'own', 'bioportal', 'GAZ', 'gaz-historic')
        with closing(batch.read_db(self.baseline)) as con:
            self.assertEqual({'own'}, batch.event_ids(con, 'GAZ'))
            self.assertEqual('own', batch.refresh_event(con, 'GAZ', 2, set())['id'])


if __name__ == '__main__':
    unittest.main()
