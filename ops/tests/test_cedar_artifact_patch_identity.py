"""Rule 31 needs an independent claim, the same authority and the exact release."""
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "artifacts"))
import cedar_artifact_patch as patch

CURRENT = "a" * 64
OLD = "b" * 64
IRI = "https://example.org/current.owl"
PREVIOUS = "https://example.org/old.owl"


class SourceIdentityTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "catalog.sqlite"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE ontology_source(source_system, acronym, iri);
            CREATE TABLE snapshot(source_system, acronym, version_id, file_hash);
            CREATE TABLE version_tag(source_system, acronym, version_id, tag);
            CREATE TABLE snapshot_identity(source_system, acronym, version_id, iri);
        """)
        self.claims = []
        self.add("bioportal", "FBbi", CURRENT, IRI)
        self.add("bioportal", "FBbi", OLD, PREVIOUS, False)
        self.add("another", "FBbi", CURRENT, "https://other.org/file.owl")

    def add(self, system, name, release, iri, current=True):
        self.claims.append(dict(claim=dict(key=dict(sourceSystem=system, acronym=name),
                                          version=release, fileHash="f" * 64, declaration=iri),
                                reason="declaration", peers=[], iri=iri))
        if current:
            self.db.execute("insert into ontology_source values (?,?,?)", (system, name, iri))
            self.db.execute("insert into version_tag values (?,?,?,'latest')", (system, name, release))
        self.db.execute("insert into snapshot values (?,?,?,?)", (system, name, release, "f" * 64))
        self.db.execute("insert into snapshot_identity values (?,?,?,?)", (system, name, release, iri))
        self.db.commit()

    def catalog(self, allowed=None):
        review = self.root / "claims.json"
        review.write_text(json.dumps(self.claims))
        return patch.Catalog(str(self.path), str(review), allowed)

    def test_source_release_and_legacy_spelling(self):
        c = self.catalog()
        self.assertEqual(IRI, c.iri_for("FBbi"))
        self.assertIsNone(c.iri_for("FBBI"))
        self.assertEqual(PREVIOUS, c.iri_for("FBbi", "bioportal", OLD))
        self.assertEqual("https://other.org/file.owl", c.iri_for("FBbi", "another", CURRENT))
        for source in ("FBbi", "Name (FBbi)", "https://data.bioontology.org/ontologies/FBbi"):
            entry = dict(source=source, version=dict(id=OLD))
            findings = list(patch.detect_constraint_iri(
                {"_valueConstraints": {"classes": [entry]}}, "field", "/", c))
            findings[0].repair()
            self.assertEqual(PREVIOUS, entry["iri"])

    def test_changed_raw_peer_or_missing_review_cannot_supply_a_binding(self):
        self.assertIsNone(patch.Catalog(str(self.path)).iri_for("FBbi"))
        self.claims[0]["claim"]["fileHash"] = "e" * 64
        self.assertIsNone(self.catalog().iri_for("FBbi"))
        self.claims[0]["claim"]["fileHash"] = "f" * 64
        self.add("bioportal", "OTHER", CURRENT, IRI + "/")
        self.assertIsNone(self.catalog().iri_for("FBbi"))
        self.assertIsNone(self.catalog().iri_for("OTHER"))

    def test_no_substitution_or_cache_mutation(self):
        c = self.catalog()
        for extra in ({"version": {"id": "c" * 64}}, {"version": "latest"}, {"version": None},
                      {"sourceSystem": "unknown"}, {"sourceIri": PREVIOUS}, {"source": "OTHER"},
                      {"acronym": "OTHER"}, {"versionId": OLD}, {"sourceAcronym": 1}):
            entry = {"sourceAcronym": "FBbi", **extra}
            node = {"_valueConstraints": {"branches": [entry]}}
            self.assertTrue(all(f.repair is None for f in patch.detect_constraint_iri(node, "field", "/", c)))
        for key in ("classes", "valueSets"):
            node = {"_valueConstraints": {key: [{"acronym": "FBbi"}]}}
            if key == "classes":
                node["_valueConstraintRef"] = {}
            self.assertFalse(any(f.repair for f in patch.detect_constraint_iri(node, "field", "/", c)))

    def test_local_paths_and_unverified_declarations(self):
        for value in ("file:///tmp/a.owl", "/var/tmp/a.owl", "http://localhost/test",
                      "http://10.0.0.1/a", "https://a.local/x", "http://foo.example/bad%ZZ"):
            self.assertFalse(patch.public_ontology_iri(value))
        self.claims[0]["claim"]["declaration"] = "https://example.org/conflict"
        self.assertIsNone(self.catalog().iri_for("FBbi"))
        self.assertTrue(patch.public_ontology_iri(IRI))

    def test_frozen_claim_overrides_an_unpinned_source_on_conflict(self):
        self.db.execute("update snapshot_identity set iri=? where version_id=?", (PREVIOUS, CURRENT))
        self.db.commit()
        self.assertIsNone(self.catalog().iri_for("FBbi"))
        self.assertIsNone(self.catalog().iri_for("FBbi", "bioportal", CURRENT))

    def test_target_service_must_serve_the_authority(self):
        self.assertIsNone(self.catalog("another:FBbi").iri_for("FBbi"))
        self.assertEqual(IRI, self.catalog("FBbi").iri_for("FBbi"))
        self.assertEqual(IRI, self.catalog("bioportal:*").iri_for("FBbi"))
        self.assertIsNone(self.catalog("bioportal:*").iri_for("FBbi", "another"))
        self.assertIsNone(self.catalog("").iri_for("FBbi"))

    def test_unversioned_distribution_can_never_receive_a_canonical_iri(self):
        self.add("bioportal-current", "GAZ", CURRENT, "https://example.org/gaz")
        self.assertIsNone(self.catalog("bioportal-current:GAZ").iri_for("GAZ", "bioportal-current"))
