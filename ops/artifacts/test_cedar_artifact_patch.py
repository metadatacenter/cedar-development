#!/usr/bin/env python3

import copy
import importlib.util
import pathlib
import sqlite3
import sys
import tempfile
import unittest


MODULE_PATH = pathlib.Path(__file__).with_name("cedar_artifact_patch.py")
SPEC = importlib.util.spec_from_file_location("cedar_artifact_patch", MODULE_PATH)
PATCHER = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
sys.modules[SPEC.name] = PATCHER
SPEC.loader.exec_module(PATCHER)


def broken_multi_select(required: bool = False) -> dict:
    return {
        "type": "object",
        "@type": "https://schema.metadatacenter.org/core/TemplateField",
        "schema:identifier": "stable-identifier",
        "_annotations": {"note": {"@value": "preserve me"}},
        "_ui": {"inputType": "list"},
        "_valueConstraints": {"multipleChoice": True, "requiredValue": required},
        "properties": {"@value": {"type": ["string", "null"]}},
    }


class BoundFieldTest(unittest.TestCase):

    def test_missing_rules_are_reported_without_guessing_a_pinned_source(self):
        ref = {"id": "urn:constraint", "version": "1.2.2"}
        document = {"properties": {
            "When": {"type": "array", "items": {
                "_valueConstraintRef": ref, "_valueConstraints": {},
                "_ui": {"inputType": "temporal", "temporalGranularity": "day"}}},
            "Where": {"_valueConstraintRef": ref,
                      "_valueConstraints": {"branches": [{"acronym": "CL", "@id": ""}]}},
        }}
        catalog = PATCHER.Catalog("/path/that/does/not/exist")
        found = list(PATCHER.inspect_document(document, "fixture.json", {25, 27, 31}, catalog))
        self.assertEqual([finding.item for finding in found], [25, 31])
        self.assertTrue(all(not finding.fixable for finding in found))


class InherentlyMultipleShapeTest(unittest.TestCase):

    def findings(self, document: dict):
        catalog = PATCHER.Catalog("/path/that/does/not/exist")
        return list(PATCHER.inspect_document(document, "fixture.json", {32}, catalog))

    def test_repairs_direct_and_nested_deployments_losslessly(self):
        template = {
            "@type": "https://schema.metadatacenter.org/core/Template",
            "type": "object",
            "_ui": {"order": ["direct", "element"]},
            "properties": {
                "direct": broken_multi_select(False),
                "element": {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "@type": "https://schema.metadatacenter.org/core/TemplateElement",
                        "type": "object",
                        "_ui": {"order": ["nested"]},
                        "properties": {"nested": broken_multi_select(True)},
                    },
                },
            },
        }

        findings = self.findings(template)
        self.assertEqual(2, len(findings))
        self.assertTrue(all(finding.fixable for finding in findings))
        for finding in findings:
            finding.repair()

        direct = template["properties"]["direct"]
        nested = template["properties"]["element"]["items"]["properties"]["nested"]
        # A required child takes the same bound as an optional one: requiredValue does not set it.
        self.assertEqual(("array", 0), (direct["type"], direct["minItems"]))
        self.assertEqual(("array", 0), (nested["type"], nested["minItems"]))
        self.assertEqual("stable-identifier", direct["items"]["schema:identifier"])
        self.assertEqual("preserve me", direct["items"]["_annotations"]["note"]["@value"])
        self.assertEqual([], self.findings(template))

    def test_does_not_treat_a_standalone_field_as_a_bad_deployment(self):
        field = broken_multi_select(False)

        self.assertEqual([], self.findings(field))
        self.assertEqual("object", field["type"])

    def test_preserves_settled_bounds_and_reports_contradictory_bounds(self):
        bounded = broken_multi_select(False)
        bounded["minItems"] = 2
        bounded["maxItems"] = 4
        contradictory = copy.deepcopy(bounded)
        contradictory["maxItems"] = 1
        template = {
            "type": "object",
            "_ui": {"order": ["bounded", "contradictory"]},
            "properties": {"bounded": bounded, "contradictory": contradictory},
        }

        findings = self.findings(template)
        self.assertEqual([True, False], [finding.fixable for finding in findings])
        findings[0].repair()
        self.assertEqual(2, bounded["minItems"])
        self.assertEqual(4, bounded["maxItems"])
        self.assertNotIn("minItems", bounded["items"])
        self.assertNotIn("maxItems", bounded["items"])


class ConstraintSourceSystemTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = pathlib.Path(tmp.name) / "catalog.sqlite"
        db = sqlite3.connect(self.path)
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE ontology_source(source_system, acronym, iri);
            INSERT INTO ontology_source VALUES ('bioportal', 'HRAVS', 'https://purl.humanatlas.io/vocab/hravs');
            INSERT INTO ontology_source VALUES ('bioportal', 'GAZ', 'http://purl.obolibrary.org/obo/gaz.owl');
            INSERT INTO ontology_source VALUES ('bioportal', 'DOID', 'http://purl.obolibrary.org/obo/doid.owl');
            INSERT INTO ontology_source VALUES ('bioportal', 'FDC-GDMT', 'http://vocab.fairdatacollective.org/gdmt');
            INSERT INTO ontology_source VALUES ('bioportal', 'SHARED', 'https://example.org/shared');
            INSERT INTO ontology_source VALUES ('other', 'SHARED', 'https://example.org/shared');
            INSERT INTO ontology_source VALUES ('bioportal-current', 'CURONLY', 'https://example.org/cur');
        """)
        db.commit()
        self.catalog = PATCHER.Catalog(str(self.path))

    def test_backfills_bioportal_for_ontologies_branches_and_classes_and_is_idempotent(self):
        doc = {
            "_valueConstraints": {
                "ontologies": [
                    {"acronym": "DOID", "name": "Human Disease Ontology"},
                    {"acronym": "DOID", "sourceSystem": "bioportal"},
                ],
                "branches": [
                    {
                        "acronym": "HRAVS",
                        "source": "undefined (HRAVS)",
                        "uri": "https://purl.humanatlas.io/vocab/hravs#HRAVS_0000001",
                    },
                    {
                        "acronym": "GAZ",
                        "source": "Gazetteer",
                        "uri": "http://purl.obolibrary.org/obo/GAZ_00000448",
                    },
                    {
                        "acronym": "FDC-GDMT",
                        "source": "https://bioportal.bioontology.org/ontologies/FDC-GDMT",
                        "uri": "http://vocab.fairdatacollective.org/gdmt/IdentifierType",
                    },
                ],
                "classes": [
                    {"source": "Human Disease Ontology (DOID)", "uri": "http://purl.obolibrary.org/obo/DOID_4"},
                    {"source": "DOID", "uri": "http://purl.obolibrary.org/obo/DOID_7"},
                    {"source": "https://data.bioontology.org/ontologies/DOID", "uri": "http://purl.obolibrary.org/obo/DOID_9"},
                    {"source": "LOCAL", "type": "Value", "uri": "https://example.org/local/1"},
                    {"source": "DOID", "sourceSystem": "agroportal", "uri": "http://example.org/term/1"},
                ],
            }
        }
        findings = list(PATCHER.inspect_document(doc, "fixture.json", {35}, self.catalog))
        self.assertEqual(7, len(findings))
        self.assertTrue(all(f.fixable for f in findings))
        for f in findings:
            f.repair()

        self.assertEqual("bioportal", doc["_valueConstraints"]["ontologies"][0]["sourceSystem"])
        self.assertEqual("bioportal", doc["_valueConstraints"]["branches"][0]["sourceSystem"])
        self.assertEqual("bioportal", doc["_valueConstraints"]["branches"][1]["sourceSystem"])
        self.assertEqual("bioportal", doc["_valueConstraints"]["branches"][2]["sourceSystem"])
        self.assertEqual("bioportal", doc["_valueConstraints"]["classes"][0]["sourceSystem"])
        self.assertEqual("bioportal", doc["_valueConstraints"]["classes"][1]["sourceSystem"])
        self.assertEqual("bioportal", doc["_valueConstraints"]["classes"][2]["sourceSystem"])
        self.assertNotIn("sourceSystem", doc["_valueConstraints"]["classes"][3])
        self.assertEqual("agroportal", doc["_valueConstraints"]["classes"][4]["sourceSystem"])
        # Idempotent on rerun
        self.assertEqual([], list(PATCHER.inspect_document(doc, "fixture.json", {35}, self.catalog)))

    def test_refuses_unknown_ambiguous_conflicting_pinned_or_iri_only_entries(self):
        cases = [
            {"branches": [{"acronym": "SNOMEDCT", "uri": "http://purl.bioontology.org/ontology/SNOMEDCT/1"}]},
            {"branches": [{"acronym": "SHARED", "uri": "https://example.org/shared/1"}]},
            {"branches": [{"acronym": "CURONLY", "uri": "https://example.org/cur/1"}]},
            {"branches": [{"acronym": "HRAVS", "source": "Human Disease Ontology (DOID)"}]},
            {"branches": [{"acronym": "HRAVS", "sourceAcronym": "DOID"}]},
            {"classes": [{"source": "Unknown Ontology", "uri": "http://purl.obolibrary.org/obo/DOID_4"}]},
            {"classes": [{"source": "DOID", "sourceSystem": " "}]},
        ]
        for vc in cases:
            findings = list(PATCHER.inspect_document({"_valueConstraints": vc}, "fixture.json", {35}, self.catalog))
            self.assertEqual(1, len(findings), vc)
            self.assertFalse(findings[0].fixable, vc)

        pinned = {
            "_valueConstraintRef": {"id": "urn:vc", "version": "1.0.0"},
            "_valueConstraints": {"branches": [{"acronym": "HRAVS"}]},
        }
        findings = list(PATCHER.inspect_document(pinned, "fixture.json", {35}, self.catalog))
        self.assertEqual(1, len(findings))
        self.assertFalse(findings[0].fixable)

        absent_catalog = PATCHER.Catalog("/path/that/does/not/exist")
        findings = list(PATCHER.inspect_document(
            {"_valueConstraints": {"branches": [{"acronym": "HRAVS"}]}}, "fixture.json", {35}, absent_catalog
        ))
        self.assertEqual(1, len(findings))
        self.assertFalse(findings[0].fixable)


if __name__ == "__main__":
    unittest.main()
