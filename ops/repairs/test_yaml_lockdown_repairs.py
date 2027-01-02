"""Tests for the YAML lockdown population repairs."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cedar_artifact_repair as repair  # noqa: E402


TEMPLATE_TYPE = "https://schema.metadatacenter.org/core/Template"
FIELD_TYPE = "https://schema.metadatacenter.org/core/TemplateField"
STATIC_TYPE = "https://schema.metadatacenter.org/core/StaticTemplateField"


class YamlLockdownRepairsTest(unittest.TestCase):
    def test_drop_constraint_actions_removes_empty_and_nonempty_nested_actions(self):
        doc = {
            "@type": TEMPLATE_TYPE,
            "properties": {
                "a": {
                    "@type": FIELD_TYPE,
                    "_valueConstraints": {
                        "requiredValue": False,
                        "actions": [{"action": "delete", "termUri": "http://example.org/t1"}],
                    },
                },
                "b": {
                    "type": "array",
                    "items": {
                        "@type": FIELD_TYPE,
                        "_valueConstraints": {"requiredValue": False, "actions": []},
                    },
                },
            },
        }
        after, changes = repair.drop_constraint_actions(doc)
        self.assertEqual(len(changes), 2)
        self.assertNotIn("actions", after["properties"]["a"]["_valueConstraints"])
        self.assertNotIn("actions", after["properties"]["b"]["items"]["_valueConstraints"])
        self.assertIsNone(repair.only_dropped_constraint_actions(doc, after))

    def test_drop_value_recommendation_removes_retired_ui_flag(self):
        doc = {
            "@type": TEMPLATE_TYPE,
            "properties": {
                "a": {"@type": FIELD_TYPE, "_ui": {"inputType": "textfield", "valueRecommendationEnabled": True}},
                "b": {"@type": FIELD_TYPE, "_ui": {"inputType": "textfield"}},
            },
        }
        after, changes = repair.drop_value_recommendation(doc)
        self.assertEqual(len(changes), 1)
        self.assertNotIn("valueRecommendationEnabled", after["properties"]["a"]["_ui"])
        self.assertIsNone(repair.only_dropped_value_recommendation(doc, after))

    def test_drop_empty_default_and_regex_leaves_nonempty_values_alone(self):
        doc = {
            "@type": TEMPLATE_TYPE,
            "properties": {
                "emptyField": {
                    "@type": FIELD_TYPE,
                    "_valueConstraints": {"requiredValue": False, "defaultValue": "", "regex": ""},
                },
                "keptField": {
                    "@type": FIELD_TYPE,
                    "_valueConstraints": {"requiredValue": False, "defaultValue": "abc", "regex": "^[a-z]+$"},
                },
            },
        }
        after, changes = repair.drop_empty_default_and_regex(doc)
        self.assertEqual(len(changes), 2)
        self.assertNotIn("defaultValue", after["properties"]["emptyField"]["_valueConstraints"])
        self.assertNotIn("regex", after["properties"]["emptyField"]["_valueConstraints"])
        self.assertEqual(after["properties"]["keptField"]["_valueConstraints"]["defaultValue"], "abc")
        self.assertEqual(after["properties"]["keptField"]["_valueConstraints"]["regex"], "^[a-z]+$")
        self.assertIsNone(repair.only_dropped_empty_default_and_regex(doc, after))

    def test_clear_invalid_static_image_content_only_clears_non_standalone(self):
        doc = {
            "@type": TEMPLATE_TYPE,
            "properties": {
                "bad": {"@type": STATIC_TYPE, "_ui": {"inputType": "image", "_content": "www.youtube.com"}},
                "good": {"@type": STATIC_TYPE, "_ui": {"inputType": "image", "_content": "https://example.org/a.png"}},
                "yt": {"@type": STATIC_TYPE, "_ui": {"inputType": "youtube", "_content": "mw816POGRrk"}},
            },
        }
        after, changes = repair.clear_invalid_static_image_content(doc)
        self.assertEqual(len(changes), 1)
        self.assertIsNone(after["properties"]["bad"]["_ui"]["_content"])
        self.assertEqual(after["properties"]["good"]["_ui"]["_content"], "https://example.org/a.png")
        self.assertEqual(after["properties"]["yt"]["_ui"]["_content"], "mw816POGRrk")
        self.assertIsNone(repair.only_cleared_invalid_static_image_content(doc, after))

    def test_expand_reviewed_curie_ids(self):
        inst = {
            "@id": "https://repo.metadatacenter.org/template-instances/1",
            "@context": {"@id": "EPSG:4326"},
            "datum": {"@id": "EPSG:4326"},
            "phenotype": [{"@id": "HP:123"}, {"@id": "https://example.org/ok"}],
        }
        after, changes = repair.expand_reviewed_curie_ids(inst)
        self.assertEqual(len(changes), 2)
        self.assertEqual(after["datum"]["@id"], "http://www.opengis.net/def/crs/EPSG/0/4326")
        self.assertEqual(after["phenotype"][0]["@id"], "http://purl.obolibrary.org/obo/HP_0000123")
        self.assertEqual(after["phenotype"][1]["@id"], "https://example.org/ok")
        self.assertEqual(after["@context"]["@id"], "EPSG:4326")
        self.assertIsNone(repair.only_expanded_reviewed_curie_ids(inst, after))


if __name__ == "__main__":
    unittest.main()
