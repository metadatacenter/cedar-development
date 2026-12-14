"""Captured version labels and publication transitions never imply authorship."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "terminology"))
import cedar_pin_survey as pins
import cedar_usage_index as usage


class PinSurvey(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.catalog = self.root / "catalog.sqlite"
        with closing(sqlite3.connect(self.catalog)) as db:
            db.executescript("""
                CREATE TABLE snapshot(acronym, version_id);
                INSERT INTO snapshot VALUES ('EX','v1'), ('EX','v2'), ('OTHER','unrelated');
            """)

    def capture(self, name, status, entries, scope="private", aid="urn:sensitive"):
        folder = self.root / name
        folder.mkdir()
        props = {k: {"_valueConstraints": {"branches": [dict(acronym="EX", uri="urn:term", **e) for e in rows]}}
                 for k, rows in entries.items()}
        doc = {"@id": aid, "bibo:status": "bibo:" + status, "properties": props}
        (folder / "private.json").write_text(json.dumps(doc))
        store = self.root / ("index-" + name)
        usage.build(store, scope, folder=folder)
        return store / "active.sqlite"

    def test_classifies_exact_pair_and_counts_mixed_fields_once(self):
        now = self.capture("now", "draft", {
            "mix": [dict(version={"id": "v1"}), dict(version="latest")],
            "fixed": [dict(version="v2"), dict(version={"id": "v1"})],
            "bad": [dict(version="unrelated"), dict(version={})],
            "empty": [{}, dict(version=" ")]})
        result = pins.survey(now, self.catalog)
        self.assertEqual(dict(catalogId=3, unverifiedDeclaration=1, invalid=1, floating=1, unpinned=2),
                         result["bindings"])
        self.assertEqual(8, result["references"])
        self.assertIsNone(result["catalogIdTransitions"])
        group, = result["groups"]
        self.assertEqual((1, 4, 8), (group["artifacts"], group["fields"], group["references"]))
        self.assertEqual(dict(allCatalogIds=1, someCatalogIds=1, needsReview=1, mutableOnly=1),
                         group["fieldCoverage"])
        self.assertEqual("partial", result["current"]["inventory"]["status"])
        for raw in ("urn:sensitive", "private.json", "urn:term", "unrelated"):
            self.assertNotIn(raw, json.dumps(result))

    def test_published_pin_only_consistent_with_freeze_on_matching_entry(self):
        then = self.capture("then", "draft", {
            "stable": [dict(version="v2")], "latest": [dict(version="LATEST")],
            "unpinned": [{}], "blank": [dict(version="")], "object": [dict(version={"id":"latest"})],
            "edited": [dict(maxDepth=2)], "label": [{}], "newString": [{}]})
        props = {key: [dict(version={"id":"v1"})] for key in
                 ("latest", "unpinned", "blank", "edited", "object", "new")}
        props.update(stable=[dict(version="v2")], newString=[dict(version="v1")],
                     label=[dict(version={"id":"v1", "extra":"not a freezer stamp"})])
        now = self.capture("now", "published", props)
        result = pins.survey(now, self.catalog, then)
        self.assertEqual(dict(unchangedAtPublication=1, consistentWithFreeze=2, unmatched=2,
                              otherChangeAtPublication=4), result["catalogIdTransitions"])
        self.assertEqual(9, result["bindings"]["catalogId"])
        changed = self.capture("changed", "published", props, aid="urn:other")
        self.assertEqual({"unmatched": 9}, pins.survey(changed, self.catalog, then)["catalogIdTransitions"])

    def test_rejects_mixed_scope_and_altered_rows(self):
        a = self.capture("old", "draft", {"field": [{}]})
        b = self.capture("new", "published", {"field": [{}]}, scope="other")
        with self.assertRaisesRegex(ValueError, "scope"):
            pins.survey(b, self.catalog, a)
        with closing(sqlite3.connect(b)) as db:
            db.execute("UPDATE constraint_source SET binding='floating'")
            db.commit()
        with self.assertRaisesRegex(ValueError, "logical rows"):
            pins.survey(b, self.catalog)


if __name__ == "__main__":
    unittest.main()
