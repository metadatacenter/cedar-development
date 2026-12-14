"""Regression cases for the private usage index and replay boundaries."""
from contextlib import closing, nullcontext
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "terminology"))
import cedar_usage_index as usage
import cedar_research_replay as replay
import cedar_research_inspect as reader


class IndexTest(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.folder = self.root / "drafts"
        self.folder.mkdir()
        self.out = self.root / "usage"
        self.active = self.out / "active.sqlite"
        self.constraints = {
            "branches": [{"acronym": "EX", "uri": "root", "version": {"id": "old"}, "maxDepth": 1},
                         {"acronym": "EX", "uri": "second", "version": "latest"}],
            "classes": [{"source": "Source (EX)", "uri": "child", "version": "v2"}],
            "valueSets": [{"vsCollection": "http://test/V", "uri": "set"}],
            "ontologies": [{"acronym": "ALL", "version": " "}],
            "actions": [{"termUri": "child", "action": "delete"}],
            "defaultValue": {"termUri": "child"}}
        field = {"schema:name": "Same", "_valueConstraints": self.constraints}
        self.template = {"@id": "draft", "properties": {
            "one": {"schema:name": "Same", "_valueConstraints": {"literals": [{"label": "other"}]}},
            "group": {"properties": {
                "@context": {"properties": {"a/b~c": {"enum": ["urn:property"]}}},
                "a/b~c": {"type": "array", "minItems": 1, "items": field}}}}}
        (self.folder / "a.json").write_text(json.dumps(self.template))

    def build(self):
        return usage.build(self.out, "local", folder=self.folder)

    def test_duplicates_paths_bindings_and_stable_reimport(self):
        (self.folder / "copy.json").write_text(json.dumps(self.template))
        report = self.build()
        self.assertEqual(report, self.build())
        self.assertEqual(4, report["field_occurrence"])
        self.assertEqual({"declared": 4, "floating": 2, "unpinned": 4}, report["bindings"])
        self.assertEqual(0o600, self.active.stat().st_mode & 0o777)
        with closing(usage.open_index(self.active)) as db:
            self.assertEqual((2, 2, 6), db.execute("""SELECT count(distinct revision),count(distinct field),
                count(*) FROM usage WHERE acronym='EX'""").fetchone())
            path, prop, bounds, raw, default = db.execute("""SELECT pointer,property,cardinality,constraints_json,
                default_json FROM field_occurrence WHERE property IS NOT NULL LIMIT 1""").fetchone()
            self.assertEqual("/properties/group/properties/a~1b~0c/items", path)
            self.assertEqual("urn:property", prop)
            self.assertEqual({"multiple": True, "minItems": 1}, json.loads(bounds))
            self.assertEqual(self.constraints, json.loads(raw))
            self.assertEqual({"termUri": "child"}, json.loads(default))
            self.assertEqual(2, len(list(replay.occurrences(db, "EX", "template"))))
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("delete from corpus")

    def test_interruption_leaves_active_and_open_reader_on_original(self):
        self.build()
        first = self.active.resolve()
        with patch.object(usage, "insert", side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                self.build()
        self.assertEqual(first, self.active.resolve())
        with closing(usage.open_index(self.active)) as reader:
            (self.folder / "bad.json").write_text("{bad")
            self.assertEqual("partial", self.build()["status"])
            self.assertEqual(1, reader.execute("SELECT count(*) FROM artifact_revision").fetchone()[0])
            self.assertNotEqual(first, self.active.resolve())
            self.assertTrue(first.exists())

    def test_missing_member_is_counted_separately_from_standalone_fields(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript(usage.SCHEMA)
            usage.insert(db, "element", "missing", None, "missing body 404")
            usage.insert(db, "field", "same", json.dumps({"_valueConstraints": self.constraints}).encode(), None)
            usage.insert(db, "template", "same", json.dumps(self.template).encode(), None)
            self.assertEqual(1, usage.summarize(db)["diagnostic"])
            self.assertEqual(1, len(list(replay.occurrences(db, "EX", "field"))))
            self.assertEqual(1, len(list(replay.occurrences(db, "EX", "template"))))

    def test_incomplete_and_malformed_definitions_are_not_silently_counted_as_complete(self):
        bad = {"properties": {"x": {"_valueConstraints": {"branches": [None, {"version": {}}]}}},
               "_ui": {"order": ["x", "missing"]}}
        (self.folder / "bad.json").write_text(json.dumps(bad))
        report = self.build()
        self.assertEqual(3, report["diagnostic"])
        self.assertEqual("partial", report["status"])

    def test_replay_evaluates_once_per_definition_and_reports_unavailable_separately(self):
        (self.folder / "copy.json").write_text(json.dumps(self.template))
        self.build()
        calls = []
        def engine(**args):
            calls.append(args)
            side = {"checks": {"child": {"decision": "unresolved"}}}
            return {"before": side, "after": side, "difference": {"status": "unavailable"}}
        with closing(usage.open_index(self.active)) as db:
            stats = replay.replay(db, self.root, dict(acronym="EX", kind="template", before={"EX":"old"},
                                                       after={"EX":"new"}, policy="INCLUSIVE"), engine)
        self.assertEqual(1, len(calls))
        self.assertEqual({"unresolved": 2}, stats["byChange"])
        self.assertEqual({"unresolved -> unresolved": 2}, stats["defaults"])
        self.assertEqual(self.constraints, calls[0]["constraints"])

    def test_untrusted_output_directory_is_rejected(self):
        self.out.mkdir()
        self.out.chmod(0o755)
        with self.assertRaises(ValueError):
            self.build()

    def test_companion_pins_resolve_independently_without_assigning_floating_sources(self):
        self.constraints["valueSets"][0]["version"] = {"id": "v-pin"}
        self.constraints["ontologies"][0]["version"] = "lost"
        self.template["properties"]["unrelated"] = {"_valueConstraints": {
            "classes": [{"source": "ZZ", "uri": "other", "version": "unused"}]}}
        (self.folder / "a.json").write_text(json.dumps(self.template))
        self.build()
        jar = self.root / "worker.jar"
        jar.write_bytes(b"worker")
        def snapshot(catalog, acronym, version):
            if acronym == "ALL":
                raise ValueError("Unavailable")
            return dict(acronym=acronym, version=version)
        def evaluate(**kw):
            self.assertEqual({"EX": "old"}, kw["before"])
            self.assertEqual({"EX": "new"}, kw["after"])
            side = dict(checks={"child": {"decision": "unresolved"}})
            return dict(before=side, after=side, difference=dict(status="unavailable"))
        with patch.object(replay, "snapshot", side_effect=snapshot), \
                patch.object(replay, "evaluator", return_value=nullcontext(evaluate)) as launch:
            result = replay.run(self.active, self.root, jar, self.root/"runs", "EX", "old", "new",
                                "INCLUSIVE", "template", [])
        launch.assert_called_once_with(jar, self.root, {"EX", "V", "ALL"})
        report = json.loads((self.root/"runs"/result["run"]/"manifest.json").read_text())
        self.assertEqual([dict(acronym="ALL", version="lost", unavailable=True),
                          dict(acronym="EX", version="new"), dict(acronym="EX", version="old"),
                          dict(acronym="EX", version="v2"), dict(acronym="V", version="v-pin")],
                         report["manifest"]["snapshots"])
        self.assertEqual({"unresolved": 1}, result["byChange"])

    def test_upgrade_uses_effective_resolution_without_changing_floating_flag(self):
        (self.folder/"pin.json").write_text(json.dumps({"properties":{"x":{"_valueConstraints":{
            "branches":[{"acronym":"EX","version":{"id":"old"},"uri":"parent"}]}}}}))
        self.build()
        def engine(**args):
            self.assertEqual("EX",args["upgradePinsFor"])
            side = dict(sources=[dict(acronym="EX",declared="old",resolved="next")],
                        checks={"child":{"decision":"included"}})
            return dict(before=side,after=side,difference=dict(status="complete",added=["a"],removed=[]))
        with closing(usage.open_index(self.active)) as db:
            stats=replay.replay(db,self.root,dict(acronym="EX",kind="template",before={"EX":"old"},
                after={"EX":"next"},policy="DESCENDANTS",upgradePinsFor="EX"),engine)
        fields = [json.loads(line) for line in (self.root/"fields.jsonl").read_text().splitlines()]
        self.assertEqual(2,stats["simulatedPinFields"])
        self.assertEqual([0,1],sorted(row["floating"] for row in fields))
        self.assertEqual({"membership":2},stats["byChange"])

    def test_saved_run_paging_reverse_lookup_and_tamper_detection(self):
        run = self.root / "run"
        run.mkdir()
        fields = [dict(field=i, fingerprint="def", key=str(i), change="membership") for i in range(3)]
        expansion = dict(status="complete", members={"x": [], "y": []})
        evaluation = dict(fingerprint="def", before=dict(status="complete", members={}), after=expansion,
                          difference=dict(status="complete", added=["x","y"]))
        (run / "fields.jsonl").write_text("".join(json.dumps(row) + "\n" for row in fields))
        (run / "evaluations.jsonl").write_text(json.dumps(evaluation) + "\n")
        manifest = dict(run=usage.digest(b"{}"), manifest={},
                        results={p.name: usage.file_digest(p) for p in run.glob("*.jsonl")})
        (run / "manifest.json").write_text(json.dumps(manifest))
        self.assertEqual(3, reader.inspect(run, term="x")["total"])
        self.assertEqual(0, reader.inspect(run, term="z")["total"])
        self.assertEqual({"y": []}, reader.inspect(run, field=1, offset=1)["members"])
        self.assertEqual(1, len(reader.inspect(run, limit=1)["fields"]))
        (run / "fields.jsonl").write_text("")
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            reader.inspect(run)


if __name__ == "__main__":
    unittest.main()
