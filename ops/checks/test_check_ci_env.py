"""Which workflows check_ci_env.py treats as copies of the CI environment block, and what --apply rewrites.

The npm frontends set CEDAR_ variables of their own in a job-level env: at the indentation a copy
of the block uses. A check that took any such entry for a copy reported three frontends as drifted,
and its --apply replaced their browser jobs' settings with the Java repositories' block.
"""
import re
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import check_ci_env

CANONICAL = check_ci_env.CANONICAL.read_text(encoding="utf-8").rstrip("\n")

# How a suite reads a CEDAR variable straight from the process environment.
ENVIRONMENT_READ = re.compile(r'getenv\(\)\s*\.\s*getOrDefault\(\s*"(CEDAR_[A-Z0-9_]+)"'
                              r'|getenv\(\s*"(CEDAR_[A-Z0-9_]+)"')

JAVA = """name: CI
on: [push]
jobs:
  test:
    runs-on: ubuntu-latest
    env:
      BMIR_NEXUS_USERNAME: ${{ secrets.BMIR_NEXUS_USERNAME }}
{block}
    steps:
      - uses: actions/checkout@v7
"""

FRONTEND = """name: CI
on: [push]
jobs:
  browser:
    runs-on: ubuntu-latest
    env:
      # Local CI must not run this suite with the machine's default worker count.
      CEDAR_TEST_WORKERS: '2'
      CEDAR_REQUIRE_SHARED_EDITORS: '1'
    steps:
      - uses: actions/checkout@v7
      - run: npm run test:browser
        env:
          CEDAR_HOST: metadatacenter.orgx
"""


class WorkflowSelectionTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)

    def workflow(self, repository, text):
        path = self.home / repository / ".github" / "workflows" / "ci.yml"
        path.parent.mkdir(parents=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_only_a_copy_of_the_block_is_selected(self):
        java = self.workflow("cedar-example-server", JAVA.format(block=CANONICAL))
        self.workflow("cedar-example-frontend", FRONTEND)
        self.assertEqual([("cedar-example-server", java)], list(check_ci_env.workflows(self.home)))

    def test_the_region_is_the_block_and_nothing_after_it(self):
        text = JAVA.format(block=CANONICAL)
        first, last = check_ci_env.block_region(text)
        self.assertEqual(CANONICAL, "\n".join(text.splitlines()[first:last + 1]))
        self.assertIsNone(check_ci_env.block_region(FRONTEND))

    def test_apply_rewrites_a_drifted_copy_and_nothing_else(self):
        drifted = CANONICAL.replace("      CEDAR_OPENSEARCH_HOST: 127.0.0.1\n", "")
        self.assertNotEqual(drifted, CANONICAL)
        java = self.workflow("cedar-example-server", JAVA.format(block=drifted))
        frontend = self.workflow("cedar-example-frontend", FRONTEND)
        for name, path in check_ci_env.workflows(self.home):
            first, last = check_ci_env.block_region(path.read_text(encoding="utf-8"))
            check_ci_env.rewrite(path, first, last, CANONICAL)
        self.assertEqual(JAVA.format(block=CANONICAL), java.read_text(encoding="utf-8"))
        self.assertEqual(FRONTEND, frontend.read_text(encoding="utf-8"))


class BlockContentTest(unittest.TestCase):
    """The block holds what a CI step reads from the process environment, and nothing more.

    A test JVM configures CEDAR from cedar-test-support-library's baseline, which ignores the
    process environment, so an entry nothing outside the baseline reads only misleads a reader of
    the workflow.
    """

    def test_the_block_holds_the_variables_ci_reads_outside_the_baseline(self):
        self.assertEqual({"CEDAR_HOME", "CEDAR_OPENSEARCH_HOST", "CEDAR_OPENSEARCH_REST_PORT"},
                         check_ci_env.names_in(CANONICAL))

    def test_every_variable_an_opensearch_suite_reads_is_in_the_block(self):
        suites = [path for repository in sorted(check_ci_env.CEDAR_HOME.glob("cedar-*"))
                  for path in repository.glob("**/src/test/**/*IT.java") if "target" not in path.parts]
        if not suites:
            self.skipTest(f"no OpenSearch suite beside cedar-development under {check_ci_env.CEDAR_HOME}")
        read = set()
        for path in suites:
            for match in ENVIRONMENT_READ.finditer(path.read_text(encoding="utf-8")):
                read.add(match.group(1) or match.group(2))
        self.assertTrue(read, "the OpenSearch suites read no CEDAR variable, so this scan is stale")
        self.assertLessEqual(read, check_ci_env.names_in(CANONICAL))


class NewestJarTest(unittest.TestCase):
    def test_versions_compare_as_maven_compares_them(self):
        ordered = ["2.9.9-SNAPSHOT", "2.9.9", "2.9.37-SNAPSHOT", "2.9.37", "2.10.0-SNAPSHOT", "2.10.0"]
        self.assertEqual(ordered, sorted(reversed(ordered), key=check_ci_env.version_key))

    def test_the_newest_jar_in_a_maven_repository_is_chosen(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            for version in ("2.9.9", "2.9.37", "2.9.36"):
                jar = home / ".m2/repository/org/metadatacenter/cedar-config-library" / version \
                    / f"cedar-config-library-{version}.jar"
                jar.parent.mkdir(parents=True)
                jar.write_bytes(b"")
            with unittest.mock.patch.object(check_ci_env, "CEDAR_HOME", home / "CEDAR"), \
                    unittest.mock.patch.object(Path, "home", return_value=home):
                found = check_ci_env.find_jar("cedar-config-library-*.jar")
            self.assertEqual("cedar-config-library-2.9.37.jar", found.name)


if __name__ == "__main__":
    unittest.main()
