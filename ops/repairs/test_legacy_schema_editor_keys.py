"""Legacy schema editor stray-key cleanup strips only known editor artifacts and keeps real data."""
import copy
import unittest

import cedar_artifact_repair as r


class LegacySchemaEditorKeysTest(unittest.TestCase):
    def test_strips_all_legacy_editor_stray_keys_and_is_idempotent(self):
        static_child = {
            "@type": r.STATIC_AT_TYPE,
            "type": "object",
            "schema:name": "Note",
            "_ui": {"inputType": "richtext", "_content": "Hello"},
            "required": ["_content"],
            "_valueConstraints": {"requiredValue": False},
            "_tmp": {"domId": "id012270315529096354"},
        }
        av_child = {
            "type": "array",
            "minItems": 0,
            "pav:derivedFrom": "https://repo.metadatacenter.org/template-fields/src-1",
            "pav:previousVersion": "https://repo.metadatacenter.org/template-fields/prev-1",
            "schema:identifier": "av_id",
            "schema:schemaVersion": "1.6.0",
            "skos:altLabel": ["Alt A"],
            "items": {
                "@type": r.FIELD_AT_TYPE,
                "type": "string",
                "schema:name": "Extra",
                "schema:schemaVersion": "1.6.0",
                "_ui": {"inputType": "attribute-value"},
                "_valueConstraints": {"requiredValue": False},
                "required": ["@value"],
                "properties": {
                    "@type": {"type": "string"},
                    "@value": {"type": ["string", "null"]},
                    "rdfs:label": {"type": ["string", "null"]},
                    "schema:isBasedOn": {"@type": "@id"},
                },
            },
        }
        element_child = {
            "@type": r.ELEMENT_AT_TYPE,
            "type": "object",
            "schema:name": "Group",
            "_valueConstraints": {"requiredValue": False},
            "minItems": 1,
            "maxItems": 0,
            "_tmp": {},
            "properties": {
                "Note": static_child,
                "Extra": av_child,
            },
        }
        before = {
            "@id": "urn:template:1",
            "@type": r.TEMPLATE_AT_TYPE,
            "type": "object",
            "schema:name": "Study",
            "properties": {"Group": element_child},
        }

        after, changes = r.drop_legacy_schema_editor_keys(before)
        self.assertEqual(len(changes), 15)
        self.assertIsNone(r.only_dropped_legacy_schema_editor_keys(before, after))
        self.assertEqual(r.drop_legacy_schema_editor_keys(after), (after, []))

        group = after["properties"]["Group"]
        for key in ("_valueConstraints", "minItems", "maxItems", "_tmp"):
            self.assertNotIn(key, group)
        note = group["properties"]["Note"]
        for key in ("required", "_valueConstraints", "_tmp"):
            self.assertNotIn(key, note)
        extra_wrap = group["properties"]["Extra"]
        self.assertEqual(set(extra_wrap.keys()), {"type", "minItems", "items"})
        extra_item = extra_wrap["items"]
        for key in ("_valueConstraints", "required", "properties"):
            self.assertNotIn(key, extra_item)
        self.assertEqual(extra_item["schema:name"], "Extra")

    def test_protects_openminds_conditionals_and_unexpected_values(self):
        before = {
            "@type": r.TEMPLATE_AT_TYPE,
            "type": "object",
            "schema:name": "HuBMAP",
            "if": {"properties": {"clonality": {"const": "Monoclonal"}}},
            "then": {"required": ["clone_id"]},
            "dependentRequired": {"a": ["b"]},
            "properties": {
                "Open": {
                    "@type": r.ELEMENT_AT_TYPE,
                    "type": "object",
                    "schema:name": "Open",
                    "openminds:schemaVersion": "3.0",
                    "_valueConstraints": {"requiredValue": True},
                    "_tmp": {"domId": "x", "extra": "keep"},
                    "properties": {},
                },
                "Static": {
                    "@type": r.STATIC_AT_TYPE,
                    "type": "object",
                    "schema:name": "S",
                    "required": ["something_else"],
                },
            },
        }
        after, changes = r.drop_legacy_schema_editor_keys(before)
        self.assertEqual(changes, [])
        self.assertEqual(after, before)

    def test_invariant_rejects_dropping_canonical_keys(self):
        before = {
            "@type": r.ELEMENT_AT_TYPE,
            "type": "object",
            "schema:name": "Group",
            "_valueConstraints": {"requiredValue": False},
            "properties": {},
        }
        after, _ = r.drop_legacy_schema_editor_keys(before)
        bad = copy.deepcopy(after)
        del bad["schema:name"]
        self.assertIsNotNone(r.only_dropped_legacy_schema_editor_keys(before, bad))


if __name__ == "__main__":
    unittest.main()
