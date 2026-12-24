"""A script's tag move and its history commit or roll back together."""
from contextlib import closing
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import unittest

DIRECTORY = Path(__file__).resolve().parents[1] / 'terminology'
sys.path.insert(0, str(DIRECTORY))
import cedar_tag_history as tag_history


class TagHistoryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.catalog = Path(self.temp.name) / 'catalog.sqlite'
        with closing(sqlite3.connect(self.catalog)) as con, con:
            con.executescript("""
                CREATE TABLE version_tag(source_system TEXT, acronym TEXT, tag TEXT, version_id TEXT);
                INSERT INTO version_tag VALUES('bioportal','X','latest','v1'),('obofoundry','X','latest','v1'),
                                              ('bioportal','X','release','v1');
            """)

    def move(self, *args):
        with closing(sqlite3.connect(self.catalog)) as con, con:
            tag_history.move_latest(con, *args)

    def state(self):
        with closing(sqlite3.connect(self.catalog)) as con:
            return tag_history.tags(con), tag_history.events(con)

    def test_a_move_changes_and_records_only_the_bioportal_latest_tag(self):
        self.move('X', 'v2', 'test')
        tags, (event,) = self.state()
        self.assertEqual({('bioportal', 'X', 'latest'): 'v2', ('obofoundry', 'X', 'latest'): 'v1',
                          ('bioportal', 'X', 'release'): 'v1'}, tags)
        self.assertEqual(('bioportal', 'X', 'latest', 'v1', 'v2', 'test'),
                         tuple(event[c] for c in tag_history.COLUMNS[1:-1]))
        self.assertRegex(event['recorded_at'], tag_history.INSTANT)

    def test_setting_the_held_version_records_nothing_and_creates_no_table(self):
        before = self.state()
        self.move('X', 'v1', 'test')
        self.assertEqual(before, self.state())
        with closing(sqlite3.connect(self.catalog)) as con:
            self.assertEqual([('version_tag',)], con.execute('SELECT name FROM sqlite_master').fetchall())

    def test_a_failure_after_the_move_rolls_both_back(self):
        before = self.state()
        with self.assertRaisesRegex(RuntimeError, 'later step'):
            with closing(sqlite3.connect(self.catalog)) as con, con:
                tag_history.move_latest(con, 'X', 'v2', 'test')
                raise RuntimeError('later step')
        self.assertEqual(before, self.state())

    def test_a_missing_tag_and_a_record_outside_a_transaction_are_refused(self):
        with self.assertRaisesRegex(ValueError, 'Missing BioPortal latest tag: Z'):
            self.move('Z', 'v2', 'test')
        with closing(sqlite3.connect(self.catalog)) as con:
            with self.assertRaisesRegex(ValueError, 'share a transaction'):
                tag_history.record(con, ('bioportal', 'X', 'latest'), 'v1', 'v2', 'test')
        self.assertEqual([], self.state()[1])

    def test_every_script_that_moves_a_tag_uses_the_recorder(self):
        """New catalogs are built with tags already set. Only a move of an existing tag needs a record."""
        write = re.compile(r'(?i)\b(update|replace\s+into|delete\s+from)\s+(\w+\.)?version_tag\b')
        writers = {path.name for path in DIRECTORY.rglob('*')
                   if path.suffix in ('.py', '.java', '.sh', '.sql') and write.search(path.read_text())}
        self.assertEqual({'cedar_tag_history.py'}, writers)


if __name__ == '__main__':
    unittest.main()
