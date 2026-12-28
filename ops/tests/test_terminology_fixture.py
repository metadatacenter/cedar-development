"""The check that the fresh-stack terminology fixture is the archive its installer accepts.

A build train installs the fixture in its last job, and the train preflight runs `verify` first.
"""
from pathlib import Path
import io
import sys
import tarfile
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'terminology'))
import terminology_fixture as fixture  # noqa: E402


def archive(directory, members, mode=0o644):
    path = Path(directory) / 'cedar-term-fixture.tar.gz'
    with tarfile.open(path, 'w:gz') as tar:
        for name in members:
            info = tarfile.TarInfo(name)
            info.size = 1
            info.mode = mode
            tar.addfile(info, io.BytesIO(b'x'))
    return path


class VerifyArchiveTest(unittest.TestCase):
    def test_the_committed_archive_matches_its_recorded_digest(self):
        fixture.verify_archive()

    def test_an_archive_with_both_stores_and_its_digest_passes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = archive(directory, fixture.REQUIRED_MEMBERS)
            fixture.verify_archive(path, fixture.sha256(path))

    def test_a_changed_archive_is_refused_with_the_fix(self):
        with tempfile.TemporaryDirectory() as directory:
            path = archive(directory, fixture.REQUIRED_MEMBERS)
            with self.assertRaises(SystemExit) as refused:
                fixture.verify_archive(path, '0' * 64)
        self.assertIn('expected ' + '0' * 64, str(refused.exception))
        self.assertIn('record', str(refused.exception))

    def test_an_archive_without_a_store_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            path = archive(directory, ['catalog.sqlite'])
            with self.assertRaisesRegex(SystemExit, 'holds no search-index.sqlite'):
                fixture.verify_archive(path, fixture.sha256(path))

    def test_a_missing_archive_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(SystemExit, 'is missing'):
                fixture.verify_archive(Path(directory) / 'absent.tar.gz')

    def test_install_refuses_what_verify_refuses(self):
        with tempfile.TemporaryDirectory() as directory, \
                unittest.mock.patch.object(fixture, 'SHA256', '0' * 64):
            args = type('Args', (), {'store': str(Path(directory) / 'store')})()
            with self.assertRaisesRegex(SystemExit, 'expected ' + '0' * 64):
                fixture.install(args)
            self.assertFalse((Path(directory) / 'store').exists())


    def test_an_archive_with_a_private_file_mode_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            path = archive(directory, fixture.REQUIRED_MEMBERS, mode=0o600)
            with self.assertRaisesRegex(SystemExit, 'non-world-readable'):
                fixture.verify_archive(path, fixture.sha256(path))

if __name__ == '__main__':
    unittest.main()
