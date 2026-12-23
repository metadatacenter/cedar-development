import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'terminology'))
import cedar_serving_paths as serving


class ServingPathsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.key = 'snapshots/FBbi/one.sqlite'
        self.file = self.root / self.key
        self.file.parent.mkdir(parents=True)
        self.file.write_bytes(b'fixture')
        self.sql("""CREATE TABLE snapshot(source_system,acronym,version_id,file_path);
                    INSERT INTO snapshot VALUES('bp','FBbi','one','snapshots/FBbi/one.sqlite');
                    CREATE TABLE version_tag(source_system,acronym,version_id,tag);
                    INSERT INTO version_tag VALUES('bp','FBbi','one','latest');""")
        self.sql("""CREATE TABLE indexed_snapshot(source_system,acronym,version_id);
                    INSERT INTO indexed_snapshot VALUES('bp','FBbi','one');""", 'search-index')

    def sql(self, script, db='catalog'):
        connection = sqlite3.connect(self.root / (db + '.sqlite'))
        try:
            connection.executescript(script)
        finally:
            connection.close()

    def test_exact(self):
        self.assertEqual(([self.key], 1, 0), serving.inspect(self.root))

    def test_alias_allowed_only_on_source(self):
        # Emulate directory enumeration on a volume that resolves both spellings.
        actual = os.listdir
        def listing(path):
            return ['FBBI'] if path == self.root / 'snapshots' else actual(path)
        with patch.object(serving.os, 'listdir', listing):
            self.assertEqual(([self.key], 1, 1), serving.inspect(self.root, source=True))
            with self.assertRaisesRegex(ValueError, 'spelled'):
                serving.inspect(self.root)

    def test_missing(self):
        self.file.unlink()
        with self.assertRaises(ValueError):
            serving.inspect(self.root, source=True)

    def test_no_path_escape(self):
        for key in ('/x.sqlite', 'snapshots/../catalog.sqlite', 'snapshots/bad\npath.sqlite'):
            self.sql(f"UPDATE snapshot SET file_path='{key}'")
            with self.assertRaises(ValueError):
                serving.inspect(self.root, source=True)

    def test_reused_file(self):
        self.sql('INSERT INTO snapshot SELECT * FROM snapshot')
        with self.assertRaisesRegex(ValueError, 'same file'):
            serving.inspect(self.root, source=True)

    def test_symlink(self):
        self.file.unlink()
        self.file.symlink_to(self.root / 'catalog.sqlite')
        with self.assertRaisesRegex(ValueError, 'Symlink'):
            serving.inspect(self.root)

    def test_journal(self):
        Path(str(self.file) + '-journal').touch()
        with self.assertRaisesRegex(ValueError, 'sidecar'):
            serving.inspect(self.root)

    def test_dangling_historical_tag(self):
        self.sql("INSERT INTO version_tag VALUES('bp','FBbi','absent','prior')")
        with self.assertRaisesRegex(ValueError, 'unknown'):
            serving.inspect(self.root)

    def test_wrong_index_authority(self):
        self.sql("UPDATE indexed_snapshot SET source_system='other'", 'search-index')
        with self.assertRaisesRegex(ValueError, 'index differ'):
            serving.inspect(self.root)
