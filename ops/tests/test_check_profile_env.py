import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "checks"))
import check_profile_env as check

REGISTRY = """public enum CedarEnvironmentVariable {
  CEDAR_HOST("CEDAR_HOST"),
  CEDAR_VERSION("CEDAR_VERSION"),
}
"""


class ProfileEnvironmentTest(unittest.TestCase):

    def estate(self, profile, readers=None):
        """A minimal estate with every reader tree present, the given profile and reader files."""
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for tree, _ in check.READER_TREES:
            (home / tree).mkdir(parents=True, exist_ok=True)
        registry = home / check.REGISTRY
        registry.parent.mkdir(parents=True)
        registry.write_text(REGISTRY, encoding="utf-8")
        templates = home / "cedar-development/bin/templates"
        templates.mkdir(parents=True, exist_ok=True)
        (templates / "cedar-profile-native.sh").write_text(profile, encoding="utf-8")
        for relative, text in (readers or {}).items():
            path = home / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return home

    def unread(self, home):
        return set(check.find_unread(home)[0])

    def test_the_estate_exports_nothing_unread(self):
        home = check.DEFAULT_HOME
        missing = check.missing_readers(home)
        if missing and not os.environ.get("CI"):
            self.skipTest(f"reader checkouts are not beside cedar-development: {missing}")
        self.assertEqual([], missing, "CI must check out every reader beside cedar-development")
        unread, readers = check.find_unread(home)
        self.assertEqual({}, unread)
        self.assertGreater(len(readers), 100, "the profiles were not found")

    def test_a_registry_entry_is_read(self):
        self.assertEqual(set(), self.unread(self.estate('export CEDAR_HOST="x"\n')))

    def test_an_export_nothing_mentions_is_reported(self):
        home = self.estate('export CEDAR_HOST="x"\nexport CEDAR_RETIRED_SETTING="1"\n')
        self.assertEqual({"CEDAR_RETIRED_SETTING"}, self.unread(home))

    def test_a_commented_export_is_held_to_a_reader_as_well(self):
        home = self.estate('#export CEDAR_RETIRED_SETTING="1"\n')
        self.assertEqual({"CEDAR_RETIRED_SETTING"}, self.unread(home))

    def test_a_script_of_cedarcli_reads_a_variable(self):
        home = self.estate('export CEDAR_IMAGE_PREFIX="m"\n',
                           {"cedar-cli/org/images.py": 'prefix = env["CEDAR_IMAGE_PREFIX"]\n'})
        self.assertEqual(set(), self.unread(home))

    def test_a_test_or_a_document_that_mentions_a_variable_does_not_read_it(self):
        home = self.estate('export CEDAR_IMAGE_PREFIX="m"\n',
                           {"cedar-cli/tests/test_images.py": 'CEDAR_IMAGE_PREFIX\n',
                            "cedar-docker-build/README.md": 'CEDAR_IMAGE_PREFIX\n'})
        self.assertEqual({"CEDAR_IMAGE_PREFIX"}, self.unread(home))

    def test_a_longer_name_is_not_a_mention(self):
        home = self.estate('export CEDAR_IMAGE="m"\n',
                           {"cedar-cli/org/images.py": 'CEDAR_IMAGE_PREFIX\n'})
        self.assertEqual({"CEDAR_IMAGE"}, self.unread(home))

    def test_a_variable_another_setting_is_built_from_is_read(self):
        home = self.estate('export CEDAR_NET_GATEWAY="h"\nexport CEDAR_HOST="${CEDAR_NET_GATEWAY}"\n')
        self.assertEqual(set(), self.unread(home))

    def test_a_default_that_expands_its_own_name_is_not_a_read(self):
        home = self.estate('export CEDAR_RETIRED_SETTING="${CEDAR_RETIRED_SETTING:-1}"\n')
        self.assertEqual({"CEDAR_RETIRED_SETTING"}, self.unread(home))

    def test_a_composed_name_is_read_where_a_reader_composes_it(self):
        profile = 'export CEDAR_HOST="h"\nexport "CEDAR_FRONTEND_${CEDAR_HOST}_UI_HOST=${CEDAR_HOST}"\n'
        read = self.estate(profile, {"cedar-cli/org/mode.py":
                                     'f"CEDAR_FRONTEND_{target}_{suffix}" for suffix in ("UI_HOST",)\n'})
        self.assertEqual(set(), self.unread(read))
        self.assertEqual({"CEDAR_FRONTEND_${CEDAR_HOST}_UI_HOST"}, self.unread(self.estate(profile)))

    def test_a_missing_reader_fails_the_check(self):
        home = self.estate('export CEDAR_HOST="x"\n')
        (home / "cedar-docker-deploy").rmdir()
        self.assertEqual(["cedar-docker-deploy"], check.missing_readers(home))
        self.assertEqual(2, check.main(["--home", str(home)]))


if __name__ == "__main__":
    unittest.main()
