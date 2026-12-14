"""Contract and disclosure checks for the offline Monitor report."""
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "terminology"))
import cedar_science_report as publisher
from cedar_usage_index import encoded


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fixture(root, outcomes, *, status="complete", scope="synthetic-only"):
    directory = root / "replay"
    directory.mkdir(exist_ok=True)
    inputs = dict(schema=1, scope=scope, kinds=["template"])
    source = dict(kind="template", input=inputs, corpus=digest(encoded(inputs).encode()),
                  inventory=dict(status=status), acronym="EXAMPLE", policy="DESCENDANTS",
                  before=dict(EXAMPLE="a" * 64), after=dict(EXAMPLE="b" * 64),
                  scenario="simulate unpinned and floating sources, preserve declared releases")
    fields, evaluations = [], []
    for i, outcome in enumerate(outcomes):
        fp = digest(str(i).encode())
        fields.append(dict(field=i, change=outcome, key=f"private/{i}", name="sensitive", fingerprint=fp))
        evaluations.append(dict(fingerprint=fp, before={}, after={}, difference=None))
    results = {}
    for name, rows in (("fields.jsonl", fields), ("evaluations.jsonl", evaluations)):
        data = "".join(encoded(row) + "\n" for row in rows).encode()
        (directory / name).write_bytes(data)
        results[name] = digest(data)
    summary = dict(fields=len(fields), definitions=len(evaluations), distinctArtifacts=len(fields),
                   byChange=dict(Counter(outcomes)), artifactsByChange=dict(Counter(outcomes)),
                   complete=status == "complete" and "unresolved" not in outcomes)
    report = dict(run=digest(encoded(source).encode()), manifest=source, results=results, summary=summary)
    data = encoded(report).encode()
    (directory / "manifest.json").write_bytes(data)
    return directory, digest(data), scope


class ScienceReportTest(unittest.TestCase):
    def setUp(self):
        env = tempfile.TemporaryDirectory()
        self.addCleanup(env.cleanup)
        self.root = Path(env.name).resolve()
        self.output = self.root / "result.json"

    def test_release_comparison_projects_only_approved_counts(self):
        run = fixture(self.root, list(publisher.OUTCOMES) * 5)
        with patch.object(publisher.time, "time", return_value=1800000000):
            result = publisher.publish(*run, self.output)
        self.assertEqual(result, digest(self.output.read_bytes()))
        self.assertEqual(0o600, self.output.stat().st_mode & 0o777)
        data = json.loads(self.output.read_bytes())
        self.assertEqual(data["counts"]["fields"], 25)
        self.assertEqual(data["counts"]["unresolved"], 5)
        self.assertEqual(set(data), {"schemaVersion", "generatedAt", "source", "before", "after", "policy",
                                     "counts", "inventoryComplete", "manifestSha256", "corpus",
                                     "fieldsSha256", "evaluationsSha256", "run"})
        for value in ("private/", "sensitive", run[2]):
            self.assertNotIn(value, self.output.read_text())
        with self.assertRaises(FileExistsError):
            publisher.publish(*run, self.output)
        self.assertEqual(result, digest(self.output.read_bytes()))

    def test_withhold_entire_breakdown_including_complements(self):
        for outcomes in (["pinned"] * 4, ["unchanged"] * 125 + ["membership"]):
            self.assertNotIn("counts", publisher.aggregate(*fixture(self.root, outcomes)))
        partial = publisher.aggregate(*fixture(self.root, ["membership"] * 5, status="partial"))
        self.assertFalse(partial["inventoryComplete"])
        self.assertEqual(0, partial["counts"]["unresolved"])

    def test_wrong_scope_approval_links_and_changed_results_fail(self):
        directory, approval, scope = fixture(self.root, ["membership"] * 5)
        for invalid in ((approval, ""), (approval, "other"), ("a" * 64, scope)):
            with self.assertRaises(ValueError):
                publisher.aggregate(directory, *invalid)
        link = self.root / "link"
        link.symlink_to(directory)
        with self.assertRaises(ValueError):
            publisher.aggregate(link, approval, scope)
        with self.assertRaises(ValueError):
            publisher.publish(directory, approval, scope, directory / "report")
        self.output.symlink_to(self.root / "missing")
        with self.assertRaises(FileExistsError):
            publisher.publish(directory, approval, scope, self.output)
        for filename in ("manifest.json", "fields.jsonl", "evaluations.jsonl"):
            path = directory / filename
            data = path.read_bytes()
            path.write_bytes(data + b" ")
            with self.assertRaises(ValueError):
                publisher.aggregate(directory, approval, scope)
            path.write_bytes(data)
            saved = path.rename(path.with_suffix(".original"))
            path.symlink_to(saved)
            with self.assertRaises(ValueError):
                publisher.aggregate(directory, approval, scope)
            path.unlink()
            saved.rename(path)

    def test_invalid_result_even_with_matching_approval(self):
        directory, _, scope = fixture(self.root, ["membership"] * 5)
        manifest = directory / "manifest.json"
        report = json.loads(manifest.read_bytes())
        report["summary"]["complete"] = False
        raw = encoded(report).encode()
        manifest.write_bytes(raw)
        with self.assertRaises(ValueError):
            publisher.aggregate(directory, digest(raw), scope)
