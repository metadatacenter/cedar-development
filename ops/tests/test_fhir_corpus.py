"""Use only the shared synthetic fixtures and tiny packages built in temporary directories."""
import io
import json
from pathlib import Path
import shutil
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "terminology"))
import fhir_corpus as corpus  # noqa: E402

CONTRACT = Path(__file__).resolve().parents[3] / "cedar-test-artifacts/contracts/fhir"


class CorpusTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.contract = Path(tmp.name) / "contract"
        self.cache = Path(tmp.name) / "cache"
        shutil.copytree(CONTRACT, self.contract)
        self.vs = self.contract / "value-sets"
        self.explicit = corpus.read(self.vs / "synthetic/explicit.json")
        self.composed = corpus.read(self.vs / "synthetic/composed.json")

    def package(self, extra=()):
        spec = dict(name="example", version="1", fhirVersion="5.0.0", count=2,
                    url="https://hl7.org/fhir/example.tgz")
        entries = [
            ("package/package.json", dict(name="example", version="1", fhirVersions=["5.0.0"])),
            ("package/ValueSet-explicit.json", self.explicit),
            ("package/ValueSet-composed.json", self.composed),
            ("package/example/ValueSet-ignored.json", self.explicit),
            ("../../outside", {}),
            *extra,
        ]
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for name, value in entries:
                member = tarfile.TarInfo(name)
                data = corpus.encode(value)
                member.size = len(data)
                tar.addfile(member, io.BytesIO(data))
        data = buf.getvalue()
        spec["sha256"] = corpus.sha(data)
        archive = self.cache / "packages" / (spec["sha256"] + ".tgz")
        archive.parent.mkdir(parents=True)
        archive.write_bytes(data)
        counts = dict(resources=2, canonicals=1, canonical_versions=2)
        (self.contract / "packages.json").write_bytes(corpus.encode(dict(packages={"demo": spec}, counts=counts)))
        (self.vs / "cases.json").write_bytes(corpus.encode([
            dict(package="demo", id="explicit", expect={"listed_codes": 2})]))
        return archive

    def test_shared_contract(self):
        self.assertEqual(corpus.run("fixtures", self.contract, self.cache)["synthetic"], 2)
        manifest = corpus.read(self.contract / "packages.json")
        cases = corpus.read(self.vs / "cases.json")
        self.assertEqual(sum(p["count"] for p in manifest["packages"].values()), manifest["counts"]["resources"])
        self.assertEqual(len({(c["package"], c["id"]) for c in cases}), len(cases))
        for case in cases:
            self.assertIn(case["package"], manifest["packages"])
            self.assertTrue(case["expect"]["canonical"])
            self.assertTrue(case["expect"]["version"])
        self.assertFalse(self.cache.exists())

    @patch("fhir_corpus.subprocess.run", side_effect=AssertionError("network in offline mode"))
    def test_offline_build_replay_and_byte_verification(self, _):
        self.package()
        result = corpus.run("build", self.contract, self.cache, offline=True)
        self.assertEqual(result, corpus.run("build", self.contract, self.cache))
        self.assertEqual(result, corpus.run("verify", self.contract, self.cache))
        root = Path(result["snapshot"])
        self.assertFalse((self.cache / "outside").exists())
        rows = [json.loads(line) for line in (root / "indexes/value-sets.jsonl").read_text().splitlines()]
        self.assertEqual([r["version"] for r in rows], ["2.0.0", "1.0.0"])
        self.assertEqual(corpus.read(root / rows[1]["expansion_path"]), self.explicit["expansion"])
        for path in [rows[0]["path"], rows[1]["expansion_path"], "indexes/value-sets.jsonl"]:
            file = root / path
            original = file.read_bytes()
            file.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "Missing or changed"):
                corpus.run("verify", self.contract, self.cache)
            file.write_bytes(original)
        (root / "extra.json").touch()
        with self.assertRaisesRegex(ValueError, "Unexpected file"):
            corpus.run("verify", self.contract, self.cache)

    def test_bad_archive_never_publishes_a_snapshot(self):
        self.package().write_bytes(b"corrupt")
        with self.assertRaisesRegex(ValueError, "expected"):
            corpus.run("build", self.contract, self.cache)
        self.assertFalse(list((self.cache / "snapshots").iterdir()))

    def test_missing_offline_and_changed_download(self):
        archive = self.package()
        archive.unlink()
        with patch("fhir_corpus.subprocess.run") as curl:
            with self.assertRaisesRegex(ValueError, "Missing"):
                corpus.run("build", self.contract, self.cache, offline=True)
            curl.assert_not_called()
            with self.assertRaisesRegex(ValueError, "expected"):
                corpus.run("build", self.contract, self.cache)
            curl.assert_called_once()
        self.assertFalse(archive.exists())

    def test_duplicate_identity(self):
        self.composed["version"] = self.explicit["version"]
        self.package()
        with self.assertRaisesRegex(ValueError, "Duplicate canonical"):
            corpus.run("build", self.contract, self.cache)

    def test_duplicate_member(self):
        self.package([("package/ValueSet-explicit.json", self.explicit)])
        with self.assertRaisesRegex(ValueError, "duplicate member"):
            corpus.run("build", self.contract, self.cache)

    def test_wrong_package_identity(self):
        self.package()
        path = self.contract / "packages.json"
        manifest = corpus.read(path)
        manifest["packages"]["demo"]["version"] = "2"
        path.write_bytes(corpus.encode(manifest))
        with self.assertRaisesRegex(ValueError, "version: expected 2"):
            corpus.run("build", self.contract, self.cache)

    def test_selected_case_mismatch(self):
        self.package()
        # Change the contract independently of the archived input.
        path = self.vs / "cases.json"
        cases = corpus.read(path)
        cases[0]["expect"]["listed_codes"] = 1
        path.write_bytes(corpus.encode(cases))
        with self.assertRaisesRegex(ValueError, "listed_codes"):
            corpus.run("build", self.contract, self.cache)
        self.assertFalse(list((self.cache / "snapshots").iterdir()))

    def test_terminology_hl7_url_allowed_and_untrusted_rejected(self):
        archive = self.package()
        archive.unlink()
        path = self.contract / "packages.json"
        manifest = corpus.read(path)
        manifest["packages"]["demo"]["url"] = "https://terminology.hl7.org/7.5.0/package.tgz"
        path.write_bytes(corpus.encode(manifest))
        with patch("fhir_corpus.subprocess.run") as curl:
            with self.assertRaisesRegex(ValueError, "expected"):
                corpus.run("build", self.contract, self.cache)
            curl.assert_called_once()

        manifest["packages"]["demo"]["url"] = "https://example.invalid/evil.tgz"
        path.write_bytes(corpus.encode(manifest))
        with patch("fhir_corpus.subprocess.run") as curl:
            with self.assertRaisesRegex(ValueError, "Unexpected HL7 package URL"):
                corpus.run("build", self.contract, self.cache)
            curl.assert_not_called()
