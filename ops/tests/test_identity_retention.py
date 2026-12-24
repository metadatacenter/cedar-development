"""Promotion retention must fail closed on history loss and collateral changes."""
import importlib.util
from contextlib import closing
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import unittest

DIRECTORY = Path(__file__).resolve().parents[1] / 'terminology'
sys.path.insert(0, str(DIRECTORY))
import cedar_tag_history

spec = importlib.util.spec_from_file_location('retention', DIRECTORY / 'cedar_identity_retention.py')
retention = importlib.util.module_from_spec(spec)
spec.loader.exec_module(retention)


class IdentityRetentionTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.before = Path(self.temp.name) / 'before.sqlite'
        self.after = Path(self.temp.name) / 'after.sqlite'
        with closing(sqlite3.connect(self.before)) as db, db:
            db.executescript('''
                create table ontology_source(acronym text, name text, iri text, raw_namespace text, source_iri text);
                insert into ontology_source values('RO','Old','old','old/','provider'),('OTHER','Other','other','other/','provider');
                create table snapshot(acronym text, version_id text, file_path text);
                insert into snapshot values('RO','v1','one.sqlite'),('RO','v2','two.sqlite');
                create table version_tag(acronym text, tag text, version_id text);
                insert into version_tag values('RO','latest','v1'),('RO','pinned','v1'),('OTHER','latest','held');
                create table ontology(iri text, name text);
                insert into ontology values('old','Old'),('other','Other');
                create table ingest_event(id text, backend text);
                insert into ingest_event values('e','provider');
                create table future_table(value text);
                insert into future_table values('preserve');
            ''')
        shutil.copyfile(self.before, self.after)
        with closing(sqlite3.connect(self.after)) as db, db:
            db.executescript('''
                create table snapshot_identity(acronym text, version_id text, name text, iri text, raw_namespace text);
                insert into snapshot_identity values('RO','v1','Old','old','old/'),('RO','v2','New','new','new/');
                update ontology_source set name='New',iri='new',raw_namespace='new/' where acronym='RO';
                insert into ontology values('new','New');
            ''')
            cedar_tag_history.move_latest(db, 'RO', 'v2', 'identity-review')
        self.plan = dict(sources=[dict(acronym='RO', expectedCurrent='v1', targetVersion='v2', versions=[
            dict(versionId='v1', name='Old', iri='old', rawNamespace='old/'),
            dict(versionId='v2', name='New', iri='new', rawNamespace='new/')])])

    def verify(self):
        return retention.verify(self.before, self.after, self.plan)

    def test_complete_promotion_preserves_history(self):
        self.assertEqual('passed', self.verify()['result'])

    def test_unreviewed_changes_fail(self):
        original = self.after.read_bytes()
        for sql in ["delete from snapshot where version_id='v1'",
                    "update version_tag set version_id='v2' where tag='pinned'",
                    "update version_tag set version_id='changed' where acronym='OTHER'",
                    "update ontology_source set name='changed' where acronym='OTHER'",
                    "update ontology_source set source_iri='changed' where acronym='RO'",
                    "update ingest_event set backend='changed'", "delete from ontology where iri='old'",
                    "update snapshot_identity set iri='wrong' where version_id='v1'",
                    "delete from future_table", "drop table future_table"]:
            with self.subTest(sql=sql):
                self.after.write_bytes(original)
                with closing(sqlite3.connect(self.after)) as db, db:
                    db.execute(sql)
                with self.assertRaises(ValueError):
                    self.verify()

    def test_history_must_record_exactly_the_reviewed_move(self):
        original = self.after.read_bytes()
        extra = ("insert into version_tag_event(source_system,acronym,tag,previous_version_id,version_id,reason,recorded_at) "
                 "values('bioportal','OTHER','latest','held','x','ingest','2026-12-22T00:00:00Z')")
        for sql, problem in [('drop table version_tag_event', 'reviewed moves'),
                             ("update version_tag_event set reason='ingest'", 'reviewed moves'),
                             ("update version_tag_event set previous_version_id=null", 'reviewed moves'),
                             ("update version_tag_event set recorded_at='2025-01-01'", 'timestamp'),
                             (extra, 'reviewed moves')]:
            with self.subTest(sql=sql):
                self.after.write_bytes(original)
                with closing(sqlite3.connect(self.after)) as db, db:
                    db.execute(sql)
                with self.assertRaisesRegex(ValueError, problem):
                    self.verify()

    def test_earlier_history_must_be_retained(self):
        for catalog in (self.before, self.after):
            with closing(sqlite3.connect(catalog)) as db, db:
                db.execute('drop table if exists version_tag_event')
                db.execute('begin immediate')
                cedar_tag_history.record(db, ('bioportal', 'RO', 'latest'), None, 'v1', 'ingest')
                db.execute("update version_tag_event set recorded_at='2026-01-01T00:00:00Z'")
        with closing(sqlite3.connect(self.after)) as db, db:
            db.execute('begin immediate')
            cedar_tag_history.record(db, ('bioportal', 'RO', 'latest'), 'v1', 'v2', 'identity-review')
        self.assertEqual(2, self.verify()['tableRows']['version_tag_event'])
        with closing(sqlite3.connect(self.after)) as db, db:
            db.execute("update version_tag_event set recorded_at='2020-01-01T00:00:00Z' where id=1")
        with self.assertRaisesRegex(ValueError, 'Recorded tag history changed'):
            self.verify()

    def test_scoped_catalog_allows_only_the_bioportal_source_to_change(self):
        for catalog in (self.before, self.after):
            with closing(sqlite3.connect(catalog)) as db, db:
                db.executescript('''
                    create table if not exists snapshot_identity(acronym text, version_id text, name text, iri text, raw_namespace text);
                ''')
                for table in ('ontology_source', 'snapshot', 'version_tag', 'snapshot_identity'):
                    columns = [row[1] for row in db.execute(f'pragma table_info({table})')]
                    db.executescript(f'''
                        create table scoped(source_system text, {','.join(c + ' text' for c in columns)});
                        insert into scoped select 'bioportal',* from {table};
                        drop table {table};
                        alter table scoped rename to {table};
                    ''')
                db.executescript('''
                    insert into ontology_source values('agroportal','RO','Agro','agro','agro/','provider');
                    insert into snapshot values('agroportal','RO','v1','agro.sqlite');
                    insert into version_tag values('agroportal','RO','latest','v1');
                    insert into snapshot_identity values('agroportal','RO','v1','Agro','agro','agro/');
                ''')
        self.assertEqual('passed', self.verify()['result'])
        with closing(sqlite3.connect(self.after)) as db, db:
            db.execute("update version_tag set version_id='v2' where source_system='agroportal'")
        with self.assertRaisesRegex(ValueError, 'Unreviewed catalog change: version_tag'):
            self.verify()

    def test_incomplete_and_duplicate_review_fail(self):
        versions = self.plan['sources'][0]['versions']
        for altered in [versions[:1], versions + versions[:1]]:
            self.plan['sources'][0]['versions'] = altered
            with self.assertRaises(ValueError):
                self.verify()

    def test_preexisting_identity_cannot_be_overwritten(self):
        with closing(sqlite3.connect(self.before)) as db, db:
            db.executescript("create table snapshot_identity(acronym text, version_id text, name text, iri text, raw_namespace text); insert into snapshot_identity values('RO','v1','Different','different','different/');")
        with self.assertRaisesRegex(ValueError, 'Historical identity'):
            self.verify()


if __name__ == '__main__':
    unittest.main()
