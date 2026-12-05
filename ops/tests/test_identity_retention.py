"""Promotion retention must fail closed on history loss and collateral changes."""
import importlib.util
from contextlib import closing
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('retention', Path(__file__).parents[1] / 'terminology/cedar_identity_retention.py')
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
                update version_tag set version_id='v2' where acronym='RO' and tag='latest';
                insert into ontology values('new','New');
            ''')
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
