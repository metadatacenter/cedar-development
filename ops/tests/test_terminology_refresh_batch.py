"""The refresh gate must not promote missing terms or overwrite live catalog paths."""
import importlib.util
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import json
import tarfile
import zipfile
from types import SimpleNamespace
import unittest

DIRECTORY = Path(__file__).resolve().parents[1] / 'terminology'
sys.path.insert(0, str(DIRECTORY))
import cedar_refresh_batch as batch


class RefreshGateTest(unittest.TestCase):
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
            con.execute("UPDATE version_tag SET version_id='new' WHERE acronym='X' AND tag='latest'")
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
            con.execute("UPDATE version_tag SET version_id='old' WHERE acronym='X'")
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


if __name__ == '__main__':
    unittest.main()
