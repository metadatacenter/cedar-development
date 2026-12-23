"""Unit tests for the Jazzer coverage-guided Java parser fuzzing harness."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cedar_java_fuzz as jfuzz


class CedarJavaFuzzTest(unittest.TestCase):
    def test_read_pom_version_falls_back_to_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            pom = Path(tmp) / "pom.xml"
            pom.write_text(
                """<project xmlns="http://maven.apache.org/POM/4.0.0">
  <parent><version>3.0.2-SNAPSHOT</version></parent>
</project>""",
                encoding="utf-8",
            )
            self.assertEqual("3.0.2-SNAPSHOT", jfuzz.read_pom_version(pom))

    def test_write_scratch_project_renders_pom_and_fuzz_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            scratch = Path(tmp)
            target = jfuzz.TARGETS["yaml-reader"]
            test_file = jfuzz.write_scratch_project(scratch, target, "3.0.2-SNAPSHOT", "30s")

            pom_text = (scratch / "pom.xml").read_text(encoding="utf-8")
            self.assertIn("<artifactId>cedar-artifact-library</artifactId>", pom_text)
            self.assertIn("<version>3.0.2-SNAPSHOT</version>", pom_text)
            self.assertIn(f"<version>{jfuzz.JAZZER_VERSION}</version>", pom_text)

            src_text = test_file.read_text(encoding="utf-8")
            self.assertIn('@FuzzTest(maxDuration = "30s")', src_text)
            self.assertIn("YamlArtifactReader", src_text)

    def test_plan_mode_outputs_valid_json_for_real_repo(self):
        cedar_home = Path("/Users/martin/CEDAR")
        if not (cedar_home / "cedar-artifact-library" / "pom.xml").is_file():
            self.skipTest("Full CEDAR checkout not present")
        chunks = []
        with patch("sys.stdout") as fake_out:
            fake_out.write.side_effect = chunks.append
            rc = jfuzz.main(["yaml-reader", "--cedar-home", str(cedar_home), "--duration", "15s", "--plan"])
        self.assertEqual(0, rc)
        doc = json.loads("".join(chunks))
        self.assertEqual("yaml-reader", doc["target"])
        self.assertEqual("15s", doc["duration"])
        self.assertIn("cedar-artifact-library:", doc["artifact"])

    def test_new_targets_render_valid_scratch_projects_and_custom_seeds(self):
        for name in (
            "jsonld-rdf",
            "terminology-constraints",
            "terminology-search",
            "log-query",
            "yaml-excel-roundtrip",
            "rest-parsers",
            "search-parsers",
        ):
            with self.subTest(target=name), tempfile.TemporaryDirectory() as tmp:
                scratch = Path(tmp) / "scratch"
                corpus = Path(tmp) / "corpus"
                target = jfuzz.TARGETS[name]
                test_file = jfuzz.write_scratch_project(scratch, target, "3.0.12-SNAPSHOT", "20s")
                self.assertIn(f"<artifactId>{target.artifact_id}</artifactId>", (scratch / "pom.xml").read_text())
                self.assertIn('@FuzzTest(maxDuration = "20s")', test_file.read_text())
                seeded = jfuzz.seed_corpus(Path(tmp), target, corpus)
                self.assertGreaterEqual(seeded, 1)


if __name__ == "__main__":
    unittest.main()
