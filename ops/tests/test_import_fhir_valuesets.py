"""Unit tests for ops/terminology/import_fhir_valuesets.py."""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "terminology"))
import import_fhir_valuesets as imp  # noqa: E402

MANIFEST_PATH = Path(__file__).resolve().parents[3] / "cedar-test-artifacts/contracts/fhir/packages.json"


class ImportFhirValueSetsTest(unittest.TestCase):
    def test_dependency_ordering_covers_all_manifest_packages(self):
        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        ordered = imp.ordered_package_keys(manifest)
        self.assertEqual(set(ordered), set(manifest["packages"].keys()))
        # Shared base packages come before dependent IGs.
        self.assertLess(ordered.index("tho"), ordered.index("uscore"))
        self.assertLess(ordered.index("r4"), ordered.index("ips"))
        self.assertLess(ordered.index("r4"), ordered.index("mcode"))
        self.assertEqual(imp.ordered_package_keys(manifest, ["mcode", "tho"]), ["tho", "mcode"])
        with self.assertRaises(ValueError):
            imp.ordered_package_keys(manifest, ["nonexistent"])

    def test_folder_names_and_descriptions_document_source_and_exclusions(self):
        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        for key, spec in manifest["packages"].items():
            name = imp.folder_name_for(key, spec)
            desc = imp.folder_description_for(key, spec)
            self.assertTrue(name)
            self.assertIn(spec["name"], desc)
            self.assertIn(spec["version"], desc)
            self.assertIn(spec["url"], desc)
            self.assertIn("SNOMED CT", desc)

    def test_build_importer_command_includes_snomed_exclusions_and_refs_file(self):
        cmd = imp.build_importer_command(
            jar=Path("/tmp/lib.jar"),
            mode="apply",
            tgz_path=Path("/tmp/pkg.tgz"),
            work_dir=Path("/tmp/work"),
            fhir_ver="fhir-r5",
            terminology_url="https://terminology.example",
            resource_url="https://resource.example",
            folder_id="https://repo.example/folders/f1",
            category_ids=["https://repo.example/categories/c1", "https://repo.example/categories/c2"],
            refs_file=Path("/tmp/work/published-refs.json"),
            excluded_systems=list(imp.DEFAULT_EXCLUDED_SYSTEMS),
            publish=True,
            insecure=True,
        )
        self.assertIn("--apply", cmd)
        self.assertIn("--publish", cmd)
        self.assertIn("--insecure", cmd)
        self.assertIn("--strict-unheld-pins", cmd)
        self.assertIn("http://snomed.info/sct", cmd)
        self.assertIn("http://www.ama-assn.org/go/cpt", cmd)
        self.assertIn("--refs-file", cmd)
        self.assertEqual(cmd.count("--category-id"), 2)

    def test_default_jar_follows_the_built_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            target = home / "cedar-artifact-library/target"
            target.mkdir(parents=True)
            older = target / "cedar-artifact-library-3.0.15-SNAPSHOT-jar-with-dependencies.jar"
            newer = target / "cedar-artifact-library-3.0.16-SNAPSHOT-jar-with-dependencies.jar"
            older.write_bytes(b"")
            newer.write_bytes(b"")
            os.utime(older, (1_000, 1_000))
            os.utime(newer, (2_000, 2_000))
            self.assertEqual(imp.default_jar(home), newer)

    def test_default_jar_without_a_build_names_a_missing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(imp.default_jar(Path(tmp)).exists())


    def test_fhir_folder_goes_in_the_home_folder_unless_a_parent_is_given(self):
        home = "https://repo.example.org/folders/home"
        shared = "https://repo.example.org/folders/hl7"
        self.assertEqual(home, imp.fhir_parent_folder(imp.parse_args(["--work-dir", "w"]), home))
        self.assertEqual(
            shared,
            imp.fhir_parent_folder(imp.parse_args(["--work-dir", "w", "--parent-folder", shared]), home),
        )


if __name__ == "__main__":
    unittest.main()
