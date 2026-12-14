"""Review exact identifiers without silently changing saved evaluation results."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "terminology"))
import cedar_release_review as review
from cedar_usage_index import digest, encoded, file_digest


class ReleaseReview(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = Path(work.name)
        self.output = root / "reports"
        self.run_dir = root / "run"
        self.run_dir.mkdir()
        self.catalog = root / "catalog.sqlite"
        with closing(sqlite3.connect(self.catalog)) as catalog:
            catalog.execute("CREATE TABLE snapshot(acronym,version_id,file_path,file_hash,submission_id,released_at)")
            for name, version, codes in (("EX", "a", []), ("EX", "b", ["urn:found"]),
                                         ("ALT", "a", ["urn:other", "urn:Case"])):
                path = root / (name + version)
                with closing(sqlite3.connect(path)) as db:
                    db.execute("CREATE TABLE concept(iri TEXT COLLATE NOCASE,pref_label,obsolete,replaced_by)")
                    db.executemany("INSERT INTO concept VALUES(?,'same',1,'urn:replacement')", ((k,) for k in codes))
                    db.commit()
                catalog.execute("INSERT INTO snapshot VALUES(?,?,?,'upstream',1,NULL)", (name, version, path.name))
            catalog.commit()
        self.manifest = dict(corpus="test", acronym="EX", policy="DESCENDANTS",
                             snapshots=[review.snapshot(self.catalog, "EX", "a")])
        self.side = dict(status="partial", members={}, sources=[
            dict(acronym="EX", target="urn:found"), dict(acronym="EX", target="urn:other"),
            dict(acronym="ALT", target="urn:other"), dict(acronym="EX", target="urn:case")],
            checks={"urn:other": dict(decision="unresolved")},
            diagnostics=["Missing target: urn:found", "Missing target: urn:other", "Missing target: urn:case",
                         "No explicit simulation release for UNKNOWN"])
        self.write_run()

    def write_run(self):
        fields = [dict(field=i, key="draft", fingerprint="f", change="unresolved") for i in (2, 3)]
        diff = dict(status="unavailable", **dict.fromkeys(review.index.DIFFERENCE_ARRAY_KEYS))
        evaluations = [dict(fingerprint="f", before=self.side, after=self.side, difference=diff)]
        results = {}
        for name, rows in (("fields.jsonl", fields), ("evaluations.jsonl", evaluations)):
            path = self.run_dir / name
            path.write_text("".join(encoded(row) + "\n" for row in rows))
            results[name] = file_digest(path)
        report = dict(run=digest(encoded(self.manifest).encode()), manifest=self.manifest, results=results, summary={})
        (self.run_dir/"manifest.json").write_text(encoded(report))

    def evaluate(self):
        return review.review(self.run_dir, self.catalog, self.output, [("ALT", "a")], True)

    def test_exact_hits_are_review_leads_and_never_resolve_the_field(self):
        stats = self.evaluate()
        self.assertEqual(stats, self.evaluate())
        self.assertEqual(2, stats["reviewFields"])
        self.assertEqual(2, stats["unresolvedFields"])
        self.assertEqual({"UNKNOWN": 0}, stats["unassignedReleases"])
        self.assertEqual({"inHistory": 1, "referenceOnly": 1, "noSelectedMatch": 1}, stats["missingMatches"])
        self.assertEqual({"some": 2}, stats["missingTargetFieldsByExactMatch"])
        self.assertEqual(2, stats["fieldsByReason"]["ambiguousTarget"])
        target = self.output / (stats["review"] + ".json")
        self.assertEqual(0o600, target.stat().st_mode & 0o777)
        obj = json.loads(target.read_text())
        self.assertEqual([], obj["exactMatches"]["urn:case"])
        found, = obj["exactMatches"]["urn:other"]
        self.assertTrue(found["obsolete"])
        self.assertEqual("ALT", obj["inputs"]["releases"][found["release"]]["acronym"])
        self.assertEqual("unresolved", obj["issues"][0]["after"]["checks"]["urn:other"]["decision"])
        target.write_text("tampered")
        with self.assertRaisesRegex(ValueError, "differs"):
            self.evaluate()

    def test_unclassified_diagnostic_stays_visible(self):
        self.side.update(checks={}, diagnostics=["Expansion limit reached"])
        self.write_run()
        stats = self.evaluate()
        self.assertEqual({"otherUnresolved": 2}, stats["fieldsByReason"])
        self.assertEqual(0, stats["missingIdentifiers"])

    def test_changed_inputs_and_unknown_version_cannot_publish(self):
        with self.assertRaisesRegex(ValueError, "exact version"):
            review.review(self.run_dir, self.catalog, self.output, [("ALT", "latest")])
        with patch.object(review, "versions", side_effect=[["a"], [], ["a","b"], []]):
            with self.assertRaisesRegex(ValueError, "selection changed"):
                self.evaluate()
        with closing(sqlite3.connect(self.catalog.parent/"EXa")) as db:
            db.execute("INSERT INTO concept VALUES('urn:new','test',0,NULL)")
            db.commit()
        with self.assertRaisesRegex(ValueError, "bytes differ"):
            self.evaluate()
        (self.run_dir/"fields.jsonl").write_text("")
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            self.evaluate()
        self.assertEqual([], list(self.output.iterdir()))


if __name__ == "__main__":
    unittest.main()
