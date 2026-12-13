"""The guard that refuses an ingest classpath file written for another terminology-server version."""
from pathlib import Path
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'terminology'))
import ingest_classpath  # noqa: E402

POM = """<?xml version="1.0" encoding="UTF-8"?>
<project xmlns="http://maven.apache.org/POM/4.0.0">
  <parent><groupId>org.metadatacenter</groupId><artifactId>cedar-parent</artifactId><version>9.9.9</version></parent>
  <artifactId>cedar-terminology-server</artifactId>
  <version>3.0.8-SNAPSHOT</version>
</project>
"""


class IngestClasspathTest(unittest.TestCase):

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        self.server = root / 'cedar-terminology-server'
        self.server.mkdir()
        (self.server / 'pom.xml').write_text(POM)
        self.repository = root / 'm2'
        self.classpath = root / 'ingest-cp.txt'

    def tearDown(self):
        self.directory.cleanup()

    def jar(self, module, version):
        path = self.repository / module / version / f'{module}-{version}.jar'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'')
        return str(path)

    def write(self, *entries):
        self.classpath.write_text(os.pathsep.join(entries) + '\n')

    def test_a_classpath_at_the_project_version_passes(self):
        self.write(self.jar('cedar-terminology-server-store', '3.0.8-SNAPSHOT'),
                   self.jar('cedar-terminology-server-common', '3.0.8-SNAPSHOT'),
                   self.jar('sqlite-jdbc', '3.50.1.0'))
        self.assertEqual([], ingest_classpath.problems(self.classpath, self.server))

    def test_an_older_store_jar_is_refused_with_the_regeneration_command(self):
        self.write(self.jar('cedar-terminology-server-store', '2.9.31-SNAPSHOT'),
                   self.jar('cedar-terminology-server-common', '3.0.8-SNAPSHOT'))
        with self.assertRaises(SystemExit) as refusal:
            ingest_classpath.check(self.classpath, self.server)
        message = str(refusal.exception)
        self.assertIn('cedar-terminology-server-store-2.9.31-SNAPSHOT.jar', message)
        self.assertIn('3.0.8-SNAPSHOT', message)
        self.assertIn('dependency:build-classpath', message)
        self.assertNotIn('common', message)

    def test_the_parent_version_is_not_taken_for_the_project_version(self):
        self.write(self.jar('cedar-terminology-server-store', '9.9.9'))
        self.assertEqual(1, len(ingest_classpath.problems(self.classpath, self.server)))

    def test_a_jar_at_the_right_version_that_is_not_installed_is_refused(self):
        self.write(str(self.repository / 'cedar-terminology-server-store-3.0.8-SNAPSHOT.jar'))
        self.assertIn('does not exist', ingest_classpath.problems(self.classpath, self.server)[0])

    def test_a_missing_file_is_refused(self):
        self.assertIn('missing', ingest_classpath.problems(self.classpath, self.server)[0])

    def test_the_command_line_exits_2_on_a_mismatch(self):
        self.write(self.jar('cedar-terminology-server-store', '3.0.7-SNAPSHOT'))
        with redirect_stderr(io.StringIO()) as stderr, self.assertRaises(SystemExit) as exit_:
            ingest_classpath.main([str(self.classpath), str(self.server)])
        self.assertEqual(2, exit_.exception.code)
        self.assertIn('3.0.7-SNAPSHOT', stderr.getvalue())

    def test_the_command_line_needs_cedar_home_only_for_its_defaults(self):
        self.write(self.jar('cedar-terminology-server-store', '3.0.8-SNAPSHOT'))
        with mock.patch.dict(os.environ, {}, clear=True):
            ingest_classpath.main([str(self.classpath), str(self.server)])
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                ingest_classpath.main([])


if __name__ == '__main__':
    unittest.main()
