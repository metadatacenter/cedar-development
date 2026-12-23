"""The offline due report must select by polling time and leave its inputs unchanged."""
import contextlib
from contextlib import closing
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'terminology'))
import cedar_catalog_freshness as freshness

AT = '2026-12-22T00:00:00Z'
HOUR = 3600 * 1000
NOW = int(freshness.instant(AT).timestamp()) * 1000


class DueReportTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.catalog = self.root / 'catalog.sqlite'
        self.state = self.root / 'catalog.sqlite.refresh' / 'state.sqlite'
        self.publishers = self.root / 'refresh-sources.properties'
        self.state.parent.mkdir()
        self.publishers.write_text('# Reviewed files\n\nols.HGNC.GENEGROUP=https://example.org/a?file=b&ext=ttl\n')
        with closing(sqlite3.connect(self.catalog)) as db:
            db.executescript("""
                CREATE TABLE snapshot(source_system, acronym, version_id, backend, license_tier,
                                      declared_version, released_at, ingested_at);
                CREATE TABLE version_tag(source_system, acronym, version_id, tag);
            """)
        with closing(sqlite3.connect(self.state)) as db:
            db.execute('CREATE TABLE checks(acronym TEXT PRIMARY KEY, entry TEXT NOT NULL)')

    def serve(self, acronym, backend='bioportal', system='bioportal', tier='public', released='2020-01-01',
              version='v1', tag='latest'):
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.execute('INSERT INTO snapshot VALUES(?,?,?,?,?,?,?,?)',
                       (system, acronym, version, backend, tier, 'declared', released, '2026-01-01T00:00:00Z'))
            db.execute('INSERT INTO version_tag VALUES(?,?,?,?)', (system, acronym, version, tag))

    def poll(self, acronym, hours_ago, provider='bioportal', version='v1', status='Current', failures=0, retry=24):
        checked = NOW - hours_ago * HOUR
        entry = dict(source=dict(acronym=acronym, provider=provider, version=version), checked=checked,
                     next=checked + retry * HOUR, failures=failures, result=dict(status=status))
        with closing(sqlite3.connect(self.state)) as db, db:
            db.execute('INSERT INTO checks VALUES(?,?)', (acronym, json.dumps(entry)))

    def run_main(self, output='due.json', at=AT, version_list='1d', single_file='30d'):
        argv = ['freshness', '--catalog', str(self.catalog), '--output', str(self.root / output),
                '--due-at', at, '--version-list-interval', version_list, '--single-file-interval', single_file,
                '--publisher-files', str(self.publishers)]
        with patch.object(sys, 'argv', argv), patch.dict('os.environ', {}, clear=True), \
                patch.object(freshness.urllib.request, 'urlopen', side_effect=AssertionError('network')), \
                contextlib.redirect_stdout(io.StringIO()):
            freshness.main()
        return json.loads((self.root / output).read_text())

    def reasons(self, report):
        return {row['acronym']: row['reason'] for row in report['due']}

    def test_single_files_wait_for_the_longer_interval(self):
        self.serve('LIST')
        self.serve('GO', backend='obofoundry')
        self.serve('HGNC.GENEGROUP', backend='ols')
        self.poll('LIST', 48)
        self.poll('GO', 48, provider='obofoundry')
        self.poll('HGNC.GENEGROUP', 24 * 30, provider='ols')
        report = self.run_main()
        self.assertEqual({'LIST': 'interval_elapsed', 'HGNC.GENEGROUP': 'interval_elapsed'}, self.reasons(report))
        self.assertEqual(['GO'], [row['acronym'] for row in report['waiting']])
        self.assertEqual({'LIST': 'version_list', 'HGNC.GENEGROUP': 'single_file', 'GO': 'single_file'},
                         {row['acronym']: row['discovery'] for row in report['due'] + report['waiting']})

    def test_a_source_becomes_due_exactly_at_the_interval(self):
        self.serve('A')
        self.poll('A', 24)
        self.assertEqual({'A': 'interval_elapsed'}, self.reasons(self.run_main()))
        early = self.run_main('early.json', at='2026-12-21T23:59:59Z')
        self.assertEqual({}, self.reasons(early))
        self.assertEqual('2026-12-22T00:00:00+00:00', early['waiting'][0]['polling']['nextPollAt'])

    def test_publication_dates_are_reported_without_affecting_selection(self):
        for name, released in [('OLD', '1999-01-01'), ('NEW', '2026-12-21'), ('UNDATED', None)]:
            self.serve(name, released=released)
            self.poll(name, 1)
        report = self.run_main()
        self.assertEqual([], report['due'])
        self.assertEqual({'OLD': '1999-01-01', 'NEW': '2026-12-21', 'UNDATED': None},
                         {row['acronym']: row['content']['releasedAt'] for row in report['waiting']})
        self.assertEqual({'2026-12-21T23:00:00+00:00'},
                         {row['polling']['lastPolledAt'] for row in report['waiting']})

    def test_ineligible_sources_are_excluded_with_a_reason_even_when_overdue(self):
        self.serve('GAZ', system='bioportal-current')
        self.serve('SECRET', tier='private')
        self.serve('LICENSED', tier='licensed')
        self.serve('UNKNOWN', tier=None)
        self.serve('EPA-PFAS', backend='epa')
        self.serve('UNREVIEWED', backend='ols')
        self.serve('NO-PROVIDER', backend=None)
        self.serve('FOREIGN', backend='agroportal', system='agroportal')
        self.serve('SHARED')
        self.serve('SHARED', backend='agroportal', system='agroportal')
        for name in ('GAZ', 'SECRET', 'SHARED'):
            self.poll(name, 24 * 365)
        report = self.run_main()
        self.assertEqual([], report['due'] + report['waiting'])
        self.assertEqual({
            ('GAZ', 'bioportal-current'): 'unversioned', ('SECRET', 'bioportal'): 'not_public',
            ('LICENSED', 'bioportal'): 'not_public', ('UNKNOWN', 'bioportal'): 'not_public',
            ('EPA-PFAS', 'bioportal'): 'unsupported', ('UNREVIEWED', 'bioportal'): 'unsupported',
            ('NO-PROVIDER', 'bioportal'): 'unsupported', ('FOREIGN', 'agroportal'): 'unsupported',
            ('SHARED', 'agroportal'): 'unsupported', ('SHARED', 'bioportal'): 'ambiguous_source_system',
        }, {(row['acronym'], row['sourceSystem']): row['reason'] for row in report['excluded']})

    def test_failed_checks_keep_their_earlier_retry_time(self):
        for name, hours, retry in [('RETRY', 3, 2), ('BACKOFF', 1, 2), ('LATE', 25, 48)]:
            self.serve(name)
            self.poll(name, hours, status='Failed', failures=2, retry=retry)
        report = self.run_main()
        self.assertEqual({'RETRY': 'retry_after_failure', 'LATE': 'retry_after_failure'}, self.reasons(report))
        self.assertEqual(['BACKOFF'], [row['acronym'] for row in report['waiting']])

    def test_a_check_of_another_release_or_provider_does_not_count(self):
        self.serve('MOVED', version='v2')
        self.serve('SWITCHED', backend='obofoundry')
        self.poll('MOVED', 1)
        self.poll('SWITCHED', 1)
        report = self.run_main()
        self.assertEqual({'MOVED': 'served_release_changed', 'SWITCHED': 'served_release_changed'},
                         self.reasons(report))
        self.assertEqual({None}, {row['polling']['lastPolledAt'] for row in report['due']})

    def test_only_the_latest_release_is_scheduled_and_overdue_checks_come_first(self):
        self.serve('A-NEVER')
        self.serve('RECENT')
        self.serve('OLDEST')
        self.serve('OLDEST', version='v0', tag='archive')
        self.poll('RECENT', 25)
        self.poll('OLDEST', 99)
        report = self.run_main()
        self.assertEqual(['OLDEST', 'RECENT', 'A-NEVER'], [row['acronym'] for row in report['due']])
        self.assertEqual('never_polled', report['due'][-1]['reason'])

    def test_catalog_without_source_systems_uses_bioportal(self):
        with closing(sqlite3.connect(self.catalog)) as db:
            db.executescript("""
                DROP TABLE snapshot;
                DROP TABLE version_tag;
                CREATE TABLE snapshot(acronym, version_id, backend, license_tier, declared_version,
                                      released_at, ingested_at);
                CREATE TABLE version_tag(acronym, version_id, tag);
                INSERT INTO snapshot VALUES('OLD','v1','bioportal','public',null,null,'2026-01-01');
                INSERT INTO version_tag VALUES('OLD','v1','latest');
            """)
        report = self.run_main()
        self.assertEqual([('bioportal', 'OLD')], [(row['sourceSystem'], row['acronym']) for row in report['due']])

    def test_report_is_reproducible_and_leaves_inputs_unchanged(self):
        self.serve('A')
        self.poll('A', 48)
        inputs = [self.catalog, self.state, self.publishers]
        before = [path.read_bytes() for path in inputs]
        self.run_main('one.json')
        self.run_main('two.json', at='2026-12-22T01:00:00+01:00', version_list='24h')
        self.assertEqual((self.root / 'one.json').read_bytes(), (self.root / 'two.json').read_bytes())
        for path in inputs:
            with self.assertRaises(FileExistsError):
                self.run_main(str(path.relative_to(self.root)))
        self.assertEqual(before, [path.read_bytes() for path in inputs])
        self.assertEqual(['state.sqlite'], [path.name for path in self.state.parent.iterdir()])

    def test_invalid_requests_write_no_report(self):
        self.serve('A')
        self.poll('A', 1)
        for change in [dict(at='2026-12-21T00:00:00Z'), dict(single_file='1d'), dict(single_file='1h')]:
            with self.subTest(change), self.assertRaises(ValueError):
                self.run_main(**change)
        for change in [dict(at='2026-12-22T00:00:00'), dict(version_list='0d'), dict(version_list='1w')]:
            with self.subTest(change), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                self.run_main(**change)
        self.state.unlink()
        with self.assertRaises(FileNotFoundError):
            self.run_main()
        self.assertFalse((self.root / 'due.json').exists())

    def test_partial_due_request_never_starts_the_network_audit(self):
        argv = ['freshness', '--catalog', str(self.catalog), '--output', str(self.root / 'due.json'),
                '--single-file-interval', '30d']
        with patch.object(sys, 'argv', argv), \
                patch.dict('os.environ', {'BIOPORTAL_API_KEY': 'fixture-only',
                                          'CEDAR_TERMINOLOGY_LOCAL_ONTOLOGIES': 'A'}), \
                patch.object(freshness, 'latest', side_effect=AssertionError('network')), \
                contextlib.redirect_stderr(io.StringIO()) as error, self.assertRaises(SystemExit):
            freshness.main()
        self.assertIn('The due report needs', error.getvalue())
        self.assertFalse((self.root / 'due.json').exists())


if __name__ == '__main__':
    unittest.main()
