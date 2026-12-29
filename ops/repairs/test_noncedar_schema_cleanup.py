"""Non-CEDAR extension removal and server-rejected controlled-term default cleanup."""
import copy
import unittest
from unittest.mock import patch

import cedar_artifact_repair as r


class NonCedarSchemaCleanupTest(unittest.TestCase):
    def test_drops_openminds_conditionals_and_unused_template_skos_context(self):
        before = {
            "@id": "urn:template:1",
            "@type": r.TEMPLATE_AT_TYPE,
            "type": "object",
            "schema:name": "Study",
            "@context": {
                "schema": "http://schema.org/",
                "skos": "http://www.w3.org/2004/02/skos/core#",
                "skos:prefLabel": "http://www.w3.org/2004/02/skos/core#prefLabel",
                "skos:altLabel": "http://www.w3.org/2004/02/skos/core#altLabel",
            },
            "if": {"properties": {"a": {"const": "x"}}},
            "then": {"required": ["b"]},
            "dependentRequired": {"a": ["b"]},
            "properties": {
                "Sub": {
                    "@type": r.ELEMENT_AT_TYPE,
                    "type": "object",
                    "schema:name": "Sub",
                    "@context": {
                        "schema": "http://schema.org/",
                        "openminds": "https://openminds.om-i.org/vocab/",
                    },
                    "openminds:generatedAt": "2026-01-01T00:00:00Z",
                    "openminds:schemaVersion": "3.0",
                    "openminds:sourceType": "Dataset",
                    "properties": {
                        "Term": {
                            "@type": r.FIELD_AT_TYPE,
                            "type": "object",
                            "schema:name": "Term",
                            "@context": {
                                "schema": "http://schema.org/",
                                "openminds": "https://openminds.om-i.org/vocab/",
                            },
                            "openminds:termMappings": {"a": "b"},
                        }
                    },
                }
            },
        }
        after, changes = r.drop_noncedar_schema_extensions(before)
        self.assertEqual(len(changes), 12)
        self.assertIsNone(r.only_dropped_noncedar_schema_extensions(before, after))
        self.assertEqual(r.drop_noncedar_schema_extensions(after), (after, []))

        self.assertEqual(after["@context"], {"schema": "http://schema.org/"})
        for key in ("if", "then", "dependentRequired"):
            self.assertNotIn(key, after)
        sub = after["properties"]["Sub"]
        self.assertEqual(sub["@context"], {"schema": "http://schema.org/"})
        self.assertNotIn("openminds:schemaVersion", sub)
        term = sub["properties"]["Term"]
        self.assertEqual(term["@context"], {"schema": "http://schema.org/"})
        self.assertNotIn("openminds:termMappings", term)

    def test_drops_only_listed_rejected_term_defaults(self):
        before = {
            "@id": "urn:template:10",
            "@type": r.TEMPLATE_AT_TYPE,
            "type": "object",
            "schema:name": "Sample",
            "properties": {
                "Sampler": {
                    "@type": r.FIELD_AT_TYPE,
                    "type": "object",
                    "_valueConstraints": {
                        "requiredValue": False,
                        "defaultValue": {
                            "termUri": "http://data.bioontology.org/provisional_classes/123",
                            "rdfs:label": "Manipulator",
                        },
                    },
                },
                "Other": {
                    "@type": r.FIELD_AT_TYPE,
                    "type": "object",
                    "_valueConstraints": {
                        "requiredValue": False,
                        "defaultValue": {"termUri": "http://example.org/keep", "rdfs:label": "Keep"},
                    },
                },
            },
        }
        plan = {"urn:template:10": ["/properties/Sampler/_valueConstraints/defaultValue"]}
        with patch.dict(r.REJECTED_TERM_DEFAULTS, plan, clear=True):
            after, changes = r.drop_rejected_term_defaults(before)
            self.assertEqual(len(changes), 1)
            self.assertIsNone(r.only_dropped_rejected_term_defaults(before, after))
            self.assertNotIn("defaultValue", after["properties"]["Sampler"]["_valueConstraints"])
            self.assertIn("defaultValue", after["properties"]["Other"]["_valueConstraints"])
            self.assertEqual(r.drop_rejected_term_defaults(after), (after, []))

            bad = copy.deepcopy(after)
            del bad["properties"]["Other"]["_valueConstraints"]["defaultValue"]
            self.assertIsNotNone(r.only_dropped_rejected_term_defaults(before, bad))


if __name__ == "__main__":
    unittest.main()
