from __future__ import annotations

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'artifacts'))


import contextlib
import importlib.util
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock


SCRIPT = Path(__file__).parents[1] / "artifacts/cedar_artifact_rest_audit.py"
SPEC = importlib.util.spec_from_file_location("cedar_artifact_rest_audit", SCRIPT)
audit = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
sys.modules[SPEC.name] = audit
SPEC.loader.exec_module(audit)


def schema_child(at_type, identifier, input_type="textfield", nested=None):
    child = {
        "$schema": audit.JSON_SCHEMA_DRAFT_04,
        "type": "object",
        "@type": at_type,
        "@id": identifier,
        "schema:schemaVersion": audit.CURRENT_MODEL_VERSION,
        "_ui": {"inputType": input_type},
        "properties": {"@context": {"type": "object", "properties": {}, "required": []}},
    }
    if nested:
        child["properties"].update(nested)
    return child


def schema_artifact(identifier, children=None, mappings=None, required=None):
    return {
        "$schema": audit.JSON_SCHEMA_DRAFT_04,
        "@id": identifier,
        "@type": "https://schema.metadatacenter.org/core/Template",
        "schema:name": "Schema",
        "schema:schemaVersion": audit.CURRENT_MODEL_VERSION,
        "properties": {
            "@context": {
                "type": "object",
                "properties": mappings or {},
                "required": required or [],
            },
            **(children or {}),
        },
    }


class RuleTests(unittest.TestCase):
    def ref(self, artifact_type="template", identifier="https://repo.example/templates/t1"):
        return audit.ArtifactRef(artifact_type, identifier, "Example")

    def test_default_progress_interval_is_three_hundred(self):
        arguments = audit.build_parser().parse_args([])
        self.assertEqual(arguments.progress_every, 300)
        self.assertEqual(arguments.types, "template,element")
        self.assertEqual(audit.parse_types("all", audit.build_parser()), list(audit.TYPE_ORDER))

    def test_absolute_iri_rule_rejects_blank_relative_and_whitespace(self):
        self.assertTrue(audit.is_absolute_iri("https://repo.example/templates/t1"))
        self.assertTrue(audit.is_absolute_iri("urn:uuid:abc"))
        self.assertTrue(audit.is_well_formed_uri_reference("relative"))
        for value in (None, "", "   ", "tmp-123", "/relative", " https://repo.example/x", "https://a b"):
            self.assertFalse(audit.is_absolute_iri(value), value)
        self.assertTrue(audit.server_considers_child_id_usable(" https://repo.example/x "))

    def test_common_rules_find_legacy_provenance_and_meta_schema_defects(self):
        artifact = {
            "@id": self.ref().artifact_id,
            "pav:derivedFrom": "",
            "_ui": {"pages": []},
        }
        findings = list(audit.audit_common(self.ref(), artifact))
        self.assertEqual({item.rule for item in findings}, {"derived-from-empty", "ui-pages-forbidden"})
        self.assertEqual(
            {item.risk for item in findings},
            {"save-rejected"},
        )

    def test_common_rules_find_nonempty_unusable_provenance(self):
        artifact = {
            "@id": self.ref().artifact_id,
            "pav:derivedFrom": "relative-provenance",
        }
        findings = list(audit.audit_common(self.ref(), artifact))
        self.assertEqual([item.rule for item in findings], ["derived-from-unusable"])
        self.assertEqual(findings[0].risk, "save-rejected")

    def test_a_child_written_against_another_model_is_reported_for_review(self):
        child = schema_child(audit.TEMPLATE_FIELD, "https://repo.example/fields/f1")
        child["schema:schemaVersion"] = "1.5.0"
        artifact = schema_artifact(self.ref().artifact_id, children={"field": child})
        findings = [item for item in audit.audit_schema(self.ref(), artifact)
                    if item.rule.startswith("model-version")]
        self.assertEqual(["model-version-stale"], [item.rule for item in findings])
        self.assertEqual("manual-review", findings[0].risk)
        self.assertEqual("1.5.0", findings[0].value)
        self.assertEqual("/properties/field/schema:schemaVersion", findings[0].path)

    def test_a_static_field_missing_one_is_counted_apart_from_a_refused_absence(self):
        """The meta-schema does not ask a static field for it yet, so the risk differs from the rest."""
        static = schema_child(audit.STATIC_TEMPLATE_FIELD, "https://repo.example/fields/s1",
                              input_type="section-break")
        del static["schema:schemaVersion"]
        ordinary = schema_child(audit.TEMPLATE_FIELD, "https://repo.example/fields/f1")
        del ordinary["schema:schemaVersion"]
        artifact = schema_artifact(self.ref().artifact_id,
                                   children={"break": static, "field": ordinary})
        findings = {item.path: item for item in audit.audit_schema(self.ref(), artifact)
                    if item.rule.startswith("model-version")}
        self.assertEqual({"/properties/break/schema:schemaVersion",
                          "/properties/field/schema:schemaVersion"}, set(findings))
        self.assertEqual("manual-review", findings["/properties/break/schema:schemaVersion"].risk)
        self.assertEqual("save-rejected", findings["/properties/field/schema:schemaVersion"].risk)
        self.assertTrue(all(item.rule == "model-version-absent" for item in findings.values()))

    def test_controlled_term_is_reported_because_it_is_not_an_input_type(self):
        """A controlled term is a text field whose value is an IRI, not an input type of its own."""
        node = {"_ui": {"inputType": "controlled-term"},
                "_valueConstraints": {"classes": [{"uri": "http://x/1"}], "branches": []}}
        findings = list(audit.audit_input_type(self.ref(), node, "/properties/term"))
        self.assertEqual(["input-type-unknown"], [f.rule for f in findings])
        self.assertEqual("controlled-term", findings[0].value)
        self.assertIn("1 term constraint", findings[0].message)

    def test_every_input_type_the_model_has_is_accepted(self):
        for known in ("textfield", "temporal", "list", "attribute-value", "section-break",
                      "ext-doi", "link", "ext-orcid"):
            node = {"_ui": {"inputType": known}, "_valueConstraints": {}}
            self.assertEqual([], list(audit.audit_input_type(self.ref(), node, "")), known)

    def test_a_default_naming_an_unreachable_term_is_reported(self):
        node = {"_ui": {"inputType": "textfield"},
                "_valueConstraints": {"classes": [], "branches": [], "valueSets": [], "ontologies": [],
                                      "defaultValue": {"termUri": "http://x/1", "rdfs:label": "Mixed-use"}}}
        findings = list(audit.audit_default_value_kind(self.ref(), node, "/properties/land"))
        self.assertEqual(["default-value-kind-mismatch"], [f.rule for f in findings])
        self.assertEqual("Mixed-use", findings[0].value)

    def test_a_reachable_term_default_and_a_literal_one_are_not_reported(self):
        reachable = {"_ui": {"inputType": "textfield"},
                     "_valueConstraints": {"classes": [{"uri": "http://x/1"}],
                                           "defaultValue": {"termUri": "http://x/1", "rdfs:label": "A"}}}
        self.assertEqual([], list(audit.audit_default_value_kind(self.ref(), reachable, "")))
        literal = {"_ui": {"inputType": "textfield"},
                   "_valueConstraints": {"defaultValue": {"@value": "Mixed-use"}}}
        self.assertEqual([], list(audit.audit_default_value_kind(self.ref(), literal, "")))

    def test_an_artifact_saying_nothing_about_its_making_is_reported(self):
        node = {"pav:createdOn": None, "pav:createdBy": None,
                "pav:lastUpdatedOn": "2026-03-04T17:46:50-08:00",
                "oslc:modifiedBy": "https://repo.example/users/u1"}
        findings = list(audit.audit_provenance(self.ref(), node, ""))
        self.assertEqual(["provenance-absent"] * 2, [f.rule for f in findings])
        self.assertEqual(["/pav:createdOn", "/pav:createdBy"], [f.path for f in findings])
        self.assertEqual(["2026-03-04T17:46:50-08:00", "https://repo.example/users/u1"],
                         [f.value for f in findings])

    def test_provenance_that_is_simply_gone_is_not_reported(self):
        """Nothing to recover it from is a different thing from something to recover it from."""
        node = {"pav:createdOn": None, "pav:createdBy": None,
                "pav:lastUpdatedOn": None, "oslc:modifiedBy": None}
        self.assertEqual([], list(audit.audit_provenance(self.ref(), node, "")))

    def test_a_recorded_provenance_is_not_reported(self):
        node = {"pav:createdOn": "2020-01-01T00:00:00-08:00",
                "pav:createdBy": "https://repo.example/users/u1",
                "pav:lastUpdatedOn": "2026-03-04T17:46:50-08:00",
                "oslc:modifiedBy": "https://repo.example/users/u2"}
        self.assertEqual([], list(audit.audit_provenance(self.ref(), node, "")))

    def test_a_temporal_field_saying_no_precision_is_reported(self):
        node = {"_ui": {"inputType": "temporal"}, "_valueConstraints": {"requiredValue": False}}
        findings = list(audit.audit_temporal_precision(self.ref(), node, "/properties/date"))
        self.assertEqual(["temporal-precision-absent"], [f.rule for f in findings])
        self.assertIn("_ui/temporalGranularity", findings[0].message)
        self.assertIn("_valueConstraints/temporalType", findings[0].message)
        self.assertEqual("/properties/date/_ui", findings[0].path)

    def test_a_half_stated_precision_is_still_reported(self):
        for ui, vc in (({"inputType": "temporal", "temporalGranularity": "day"}, {}),
                       ({"inputType": "temporal"}, {"temporalType": "xsd:date"})):
            findings = list(audit.audit_temporal_precision(self.ref(), {"_ui": ui, "_valueConstraints": vc}, ""))
            self.assertEqual(["temporal-precision-absent"], [f.rule for f in findings])

    def test_a_fully_stated_temporal_field_and_other_types_are_not_reported(self):
        good = {"_ui": {"inputType": "temporal", "temporalGranularity": "day"},
                "_valueConstraints": {"temporalType": "xsd:date"}}
        self.assertEqual([], list(audit.audit_temporal_precision(self.ref(), good, "")))
        other = {"_ui": {"inputType": "textfield"}, "_valueConstraints": {}}
        self.assertEqual([], list(audit.audit_temporal_precision(self.ref(), other, "")))

    def test_a_field_listing_choices_it_cannot_present_is_reported(self):
        node = {"_ui": {"inputType": "textfield"},
                "_valueConstraints": {"literals": [{"label": "Homo sapiens"}, {"label": "Mus musculus"}]}}
        findings = list(audit.audit_field_offers_choices(self.ref(), node, "/properties/species"))
        self.assertEqual(["field-offers-choices-it-cannot-present"], [f.rule for f in findings])
        self.assertEqual("textfield", findings[0].value)
        self.assertEqual("/properties/species/_ui/inputType", findings[0].path)
        self.assertIn("2 permitted values", findings[0].message)

    def test_a_field_that_does_present_choices_is_not_reported(self):
        for input_type in ("radio", "checkbox", "list"):
            node = {"_ui": {"inputType": input_type},
                    "_valueConstraints": {"literals": [{"label": "Homo sapiens"}]}}
            self.assertEqual([], list(audit.audit_field_offers_choices(self.ref(), node, "")), input_type)

    def test_a_field_with_no_options_is_not_reported(self):
        for constraints in ({"literals": []}, {}, {"requiredValue": True}):
            node = {"_ui": {"inputType": "textfield"}, "_valueConstraints": constraints}
            self.assertEqual([], list(audit.audit_field_offers_choices(self.ref(), node, "")))

    def test_a_class_constraint_pointing_at_no_term_is_reported(self):
        node = {"_valueConstraints": {"classes": [
            {"uri": "http://x/C1", "prefLabel": "White"},
            {"uri": "", "prefLabel": "Mixed"},
            {"prefLabel": "ER and/or PgR positive"},
        ]}}
        findings = list(audit.audit_class_constraints(self.ref(), node, "/properties/race"))
        self.assertEqual(["class-constraint-unresolved"] * 2, [f.rule for f in findings])
        self.assertEqual(["Mixed", "ER and/or PgR positive"], [f.value for f in findings])
        self.assertEqual(["/properties/race/_valueConstraints/classes/1",
                          "/properties/race/_valueConstraints/classes/2"],
                         [f.path for f in findings])

    def test_resolved_constraints_and_other_kinds_are_not_reported(self):
        node = {"_valueConstraints": {
            "classes": [{"uri": "http://x/C1", "prefLabel": "White"}],
            "ontologies": [{"uri": "", "name": "n"}],
        }}
        self.assertEqual([], list(audit.audit_class_constraints(self.ref(), node, "")))

    def test_padding_reads_a_short_numeric_version_and_nothing_else(self):
        for stated, expected in (("0.9", "0.9.0"), ("1.0", "1.0.0"), ("1", "1.0.0"),
                                 ("01", "1.0.0"), ("1.2", "1.2.0"), ("123", "123.0.0"),
                                 ("0.1", "0.1.0"), ("01.0.0", "1.0.0")):
            self.assertEqual(expected, audit.padded_version(stated), stated)
        for stated in ("1.0.0-rc1", "requestJson", "asd", "", "1.", ".1", "1..0", "v1.0", None):
            self.assertIsNone(audit.padded_version(stated), stated)

    def test_a_version_is_reported_as_paddable_prerelease_or_unreadable(self):
        cases = {
            "0.9": "artifact-version-unpadded",
            "1": "artifact-version-unpadded",
            "1.0.0-rc1": "artifact-version-prerelease",
            "1.0.0+build.5": "artifact-version-prerelease",
            "requestJson": "artifact-version-unreadable",
            "asd": "artifact-version-unreadable",
        }
        for stated, rule in cases.items():
            with self.subTest(stated=stated):
                node = {"pav:version": stated}
                findings = list(audit.audit_artifact_version(self.ref(), node, ""))
                self.assertEqual([rule], [item.rule for item in findings])
                self.assertEqual(stated, findings[0].value)
                self.assertEqual("/pav:version", findings[0].path)

    def test_a_parseable_version_and_an_absent_one_are_not_reported(self):
        for node in ({"pav:version": "1.0.0"}, {"pav:version": "0.0.1"}, {}, {"pav:version": 7}):
            self.assertEqual([], list(audit.audit_artifact_version(self.ref(), node, "")))

    def test_a_nested_definition_answers_for_its_own_version(self):
        """A template whose own version parses can still hold children whose versions do not."""
        child = schema_child(audit.TEMPLATE_FIELD, "https://repo.example/fields/f1")
        child["pav:version"] = "0.1"
        artifact = schema_artifact(self.ref().artifact_id, children={"field": child})
        artifact["pav:version"] = "0.0.1"
        findings = [item for item in audit.audit_schema(self.ref(), artifact)
                    if item.rule.startswith("artifact-version")]
        self.assertEqual(["artifact-version-unpadded"], [item.rule for item in findings])
        self.assertEqual("/properties/field/pav:version", findings[0].path)

    def test_a_standalone_field_answers_for_its_own_model_version(self):
        """Only containers are walked through audit_schema, so the field root needs its own check."""
        field = {"$schema": audit.JSON_SCHEMA_DRAFT_04, "@type": audit.TEMPLATE_FIELD,
                 "@id": "https://repo.example/template-fields/f1", "schema:name": "Field"}
        ref = self.ref("field", field["@id"])
        absent = list(audit.audit_model_version(ref, field, "", field["@type"]))
        self.assertEqual(["model-version-absent"], [item.rule for item in absent])
        self.assertEqual("save-rejected", absent[0].risk)
        field["schema:schemaVersion"] = audit.CURRENT_MODEL_VERSION
        self.assertEqual([], list(audit.audit_model_version(ref, field, "", field["@type"])))

    def test_the_artifact_root_answers_for_its_own_model_version(self):
        artifact = schema_artifact(self.ref().artifact_id)
        artifact["schema:schemaVersion"] = "0.9"
        findings = [item for item in audit.audit_schema(self.ref(), artifact)
                    if item.rule.startswith("model-version")]
        self.assertEqual(["model-version-stale"], [item.rule for item in findings])
        self.assertEqual("/schema:schemaVersion", findings[0].path)

    def test_a_current_model_version_is_not_reported_anywhere(self):
        child = schema_child(audit.TEMPLATE_ELEMENT, "https://repo.example/elements/e1",
                             nested={"inner": schema_child(audit.TEMPLATE_FIELD,
                                                           "https://repo.example/fields/f1")})
        artifact = schema_artifact(self.ref().artifact_id, children={"element": child})
        self.assertEqual([], [item for item in audit.audit_schema(self.ref(), artifact)
                              if item.rule.startswith("model-version")])

    def test_schema_reports_unusable_child_id_mapping_and_required_entry(self):
        child = schema_child(audit.TEMPLATE_FIELD, "tmp-child")
        artifact = schema_artifact(
            self.ref().artifact_id,
            {"Study Name": child},
            {"Study Name": {"enum": [""]}},
            [],
        )
        # The decision family counts the same values for an open rule; DecisionClassTest covers it.
        rules = {item.rule for item in audit.audit_schema(self.ref(), artifact)
                 if not item.rule.startswith("decision-")}
        self.assertEqual(
            rules,
            {"child-id-unusable", "child-property-iri-unusable", "child-context-required-missing"},
        )

    def test_schema_reports_nested_prefix_mismatch(self):
        nested = schema_child(
            audit.TEMPLATE_FIELD,
            "https://repo.metadatacenter.org/template-elements/wrong-prefix",
        )
        element = schema_child(
            audit.TEMPLATE_ELEMENT,
            "https://repo.metadatacenter.org/template-elements/e1",
            "section",
            {"Nested": nested},
        )
        element["properties"]["@context"]["properties"]["Nested"] = {
            "enum": ["https://repo.metadatacenter.org/properties/p2"]
        }
        element["properties"]["@context"]["required"].append("Nested")
        artifact = schema_artifact(
            self.ref().artifact_id,
            {"Element": element},
            {"Element": {"enum": ["https://repo.metadatacenter.org/properties/p1"]}},
            ["Element"],
        )
        findings = list(audit.audit_schema(self.ref(), artifact))
        mismatch = [item for item in findings if item.rule == "child-id-prefix-mismatch"]
        self.assertEqual(len(mismatch), 1)
        self.assertIn("/properties/Element/properties/Nested/@id", mismatch[0].path)
        self.assertEqual(mismatch[0].risk, "manual-review")

    def test_schema_reports_child_id_whitespace_as_a_normalizer_gap(self):
        child = schema_child(audit.TEMPLATE_FIELD, " https://repo.metadatacenter.org/template-fields/f1 ")
        artifact = schema_artifact(
            self.ref().artifact_id,
            {"Field": child},
            {"Field": {"enum": ["https://repo.metadatacenter.org/properties/p1"]}},
            ["Field"],
        )

        findings = [
            item for item in audit.audit_schema(self.ref(), artifact)
            if item.rule == "child-id-surrounding-whitespace"
        ]

        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].risk, "save-rejected")

    def test_schema_reports_object_shaped_multi_select_deployments_at_every_depth(self):
        direct = schema_child(
            audit.TEMPLATE_FIELD,
            "https://repo.metadatacenter.org/template-fields/direct",
            "list",
        )
        direct["_valueConstraints"] = {"multipleChoice": True}
        nested = schema_child(
            audit.TEMPLATE_FIELD,
            "https://repo.metadatacenter.org/template-fields/nested",
            "checkbox",
        )
        element = schema_child(
            audit.TEMPLATE_ELEMENT,
            "https://repo.metadatacenter.org/template-elements/e1",
            "section",
            {"Nested": nested},
        )
        for container, name in ((element, "Nested"),):
            container["properties"]["@context"]["properties"][name] = {
                "enum": [f"https://repo.metadatacenter.org/properties/{name.lower()}"]
            }
            container["properties"]["@context"]["required"].append(name)
        artifact = schema_artifact(
            self.ref().artifact_id,
            {"Direct": direct, "Element": element},
            {
                "Direct": {"enum": ["https://repo.metadatacenter.org/properties/direct"]},
                "Element": {"enum": ["https://repo.metadatacenter.org/properties/element"]},
            },
            ["Direct", "Element"],
        )

        findings = [
            item for item in audit.audit_schema(self.ref(), artifact)
            if item.rule == "inherently-multiple-child-object"
        ]

        self.assertEqual(
            ["/properties/Direct", "/properties/Element/properties/Nested"],
            [item.path for item in findings],
        )
        self.assertTrue(all(item.risk == "instance-save-rejected" for item in findings))

    def test_schema_does_not_treat_a_standalone_multi_select_field_as_a_bad_deployment(self):
        field = schema_child(
            audit.TEMPLATE_FIELD,
            "https://repo.metadatacenter.org/template-fields/f1",
            "list",
        )
        field["_valueConstraints"] = {"multipleChoice": True}

        rules = {
            item.rule for item in audit.audit_schema(self.ref("field", field["@id"]), field)
        }

        self.assertNotIn("inherently-multiple-child-object", rules)

    def test_schema_reports_missing_child_declarations_as_repairable(self):
        child = schema_child(
            audit.TEMPLATE_FIELD,
            "https://repo.metadatacenter.org/template-fields/f1",
        )
        child.pop("$schema")
        artifact = schema_artifact(
            self.ref().artifact_id,
            {"Study Name": child},
            {"Study Name": {"enum": ["https://repo.metadatacenter.org/properties/p1"]}},
            ["Study Name"],
        )

        findings = list(audit.audit_schema(self.ref(), artifact))

        self.assertEqual([item.rule for item in findings], ["child-schema-missing"])
        self.assertEqual(findings[0].risk, "save-rejected")
        self.assertEqual(findings[0].path, "/properties/Study Name/$schema")

    def test_schema_reports_missing_root_and_explicit_bad_child_declarations_as_rejected(self):
        child = schema_child(
            audit.TEMPLATE_FIELD,
            "https://repo.metadatacenter.org/template-fields/f1",
        )
        child["$schema"] = "not-a-schema"
        artifact = schema_artifact(
            self.ref().artifact_id,
            {"Study Name": child},
            {"Study Name": {"enum": ["https://repo.metadatacenter.org/properties/p1"]}},
            ["Study Name"],
        )
        artifact.pop("$schema")

        findings = list(audit.audit_schema(self.ref(), artifact))

        self.assertEqual(
            [(item.rule, item.risk) for item in findings],
            [("root-schema-missing", "save-rejected"), ("child-schema-invalid", "save-rejected")],
        )

    def test_shape_uses_ui_to_avoid_treating_value_schema_as_a_child(self):
        artifact = schema_artifact(
            self.ref().artifact_id,
            {
                "Real": schema_child(
                    audit.TEMPLATE_FIELD,
                    "https://repo.metadatacenter.org/template-fields/f1",
                ),
                "rdfs:label": {"type": "object", "properties": {"@value": {"type": "string"}}},
            },
        )
        shape = audit.build_schema_shape(artifact)
        self.assertEqual(set(shape.children), {"Real"})

    def test_instance_rules_are_template_aware(self):
        attributes = schema_child(
            audit.TEMPLATE_FIELD,
            "https://repo.metadatacenter.org/template-fields/attrs",
            "attribute-value",
        )
        name = schema_child(
            audit.TEMPLATE_FIELD,
            "https://repo.metadatacenter.org/template-fields/name",
            "text",
        )
        participant = schema_child(
            audit.TEMPLATE_ELEMENT,
            "https://repo.metadatacenter.org/template-elements/participant",
            "section",
        )
        template_id = "https://repo.example/templates/t1"
        template = schema_artifact(template_id, {
            "Additional": attributes,
            "Name": name,
            "Participant": {"type": "array", "items": participant},
        })
        instance_id = "https://repo.example/template-instances/i1"
        instance = {
            "@id": instance_id,
            "schema:isBasedOn": template_id,
            "@context": {},
            "Additional": ["", "@context", "Name", "Duplicate", "Duplicate"],
            "Duplicate": {"@value": "kept"},
            "Participant": [{"@id": "", "@context": {}}],
            "Link": {"@id": "relative-term"},
        }
        ref = self.ref("instance", instance_id)
        findings = list(audit.audit_instance(ref, instance, audit.build_schema_shape(template)))
        rules = collections_counter(item.rule for item in findings)
        self.assertEqual(rules["attribute-name-blank"], 1)
        self.assertEqual(rules["attribute-name-reserved"], 1)
        self.assertEqual(rules["attribute-name-child-collision"], 1)
        self.assertEqual(rules["attribute-name-duplicate"], 1)
        self.assertEqual(rules["attribute-property-iri-missing"], 1)
        self.assertEqual(rules["occurrence-id-unusable"], 1)
        self.assertEqual(rules["value-id-relative"], 1)
        retired = {"attribute-name-reserved", "attribute-name-child-collision",
                   "attribute-name-duplicate", "occurrence-id-unusable"}
        self.assertTrue(all(item.risk == "save-rejected" for item in findings if item.rule in retired))
        self.assertTrue(all(item.risk == "repair-on-save" for item in findings
                            if item.rule in {"attribute-name-blank", "attribute-property-iri-missing"}))

    def test_value_ids_distinguish_reader_failures_relative_iris_and_validation_failures(self):
        ref = self.ref("instance", "https://repo.example/template-instances/i1")
        instance = {
            "@id": ref.artifact_id,
            "@context": {},
            "Blank": {"@id": ""},
            "Relative": {"@id": "0000-0002-1825-0097"},
            "Malformed": {"@id": "https://orcid.org/ 0000-0002-1825-0097"},
            "Null": {"@id": None},
            "Number": {"@id": 7},
            "Contextless element": {"@id": "", "Nested": {"@value": "kept"}},
        }

        findings = list(audit.audit_value_ids(ref, instance))

        self.assertEqual(
            [(item.rule, item.risk) for item in findings],
            [
                ("value-id-empty", "reader-blocking"),
                ("value-id-relative", "manual-review"),
                ("value-id-malformed", "reader-blocking"),
                ("value-id-null", "save-rejected"),
                ("value-id-not-string", "save-rejected"),
            ],
        )
        self.assertFalse(any("Contextless element" in item.path for item in findings))

    def test_a_value_typed_with_the_id_keyword_is_found_and_a_class_or_context_is_not(self):
        ref = self.ref("instance", "https://repo.example/template-instances/i1")
        instance = {
            "@id": ref.artifact_id,
            "@context": {"pav:createdBy": {"@type": "@id"}, "Term": {"@id": "urn:p", "@type": "@id"}},
            "Term": {"@id": "urn:t", "@type": "@id", "rdfs:label": "a term"},
            "Empty": {"@id": None, "@type": "@id"},
            "Classed": {"@id": "urn:t", "@type": "urn:class", "rdfs:label": "a term"},
            "Literal": {"@value": "1", "@type": "xsd:int"},
            "Element": {"@id": "urn:e", "@context": {},
                        "Terms": [{"@id": "urn:t", "@type": "@id"}, {"@id": "urn:u"}]},
        }

        findings = list(audit.audit_instance(ref, instance, None))

        self.assertEqual(
            sorted((item.path, item.risk) for item in findings if item.rule == "value-type-keyword"),
            [("/Element/Terms/0/@type", "manual-review"), ("/Empty/@type", "manual-review"),
             ("/Term/@type", "manual-review")],
        )

    def test_structural_occurrence_fallback_works_without_template(self):
        instance_id = "https://repo.example/template-instances/i1"
        template_id = "https://repo.example/templates/missing"
        instance = {
            "@id": instance_id,
            "schema:isBasedOn": template_id,
            "@context": {},
            "Element": {"@id": "", "@context": {}},
        }
        ref = self.ref("instance", instance_id)
        rules = collections_counter(item.rule for item in audit.audit_instance(ref, instance, None))
        self.assertEqual(rules["occurrence-id-unusable"], 1)
        self.assertEqual(rules["template-analysis-unavailable"], 1)

    def test_named_attribute_context_term_is_not_an_orphan_without_a_value_key(self):
        attributes = schema_child(
            audit.TEMPLATE_FIELD,
            "https://repo.metadatacenter.org/template-fields/attrs",
            "attribute-value",
        )
        template_id = "https://repo.example/templates/t1"
        template = schema_artifact(template_id, {"Additional": attributes})
        instance_id = "https://repo.example/template-instances/i1"
        instance = {
            "@id": instance_id,
            "schema:isBasedOn": template_id,
            "@context": {
                "Unfilled": audit.REPOSITORY_PROPERTY_IRI_PREFIX + "p1",
            },
            "Additional": ["Unfilled"],
        }
        ref = self.ref("instance", instance_id)
        rules = [
            item.rule for item in audit.audit_instance(ref, instance, audit.build_schema_shape(template))
        ]
        self.assertNotIn("orphan-property-iri", rules)
        self.assertNotIn("attribute-property-iri-missing", rules)


def collections_counter(values):
    result = {}
    for value in values:
        result[value] = result.get(value, 0) + 1
    return result


class _FakeCedarHandler(BaseHTTPRequestHandler):
    artifacts = {}
    extra_search_rows = []
    unfetchable = set()
    requests = []
    # A server too old to know the parameter ignores it and answers by offset, which is what the
    # auditor has to notice for itself. Flip this off to be that server.
    serves_continuations = True

    def log_message(self, *_args):
        pass

    def do_GET(self):
        self.__class__.requests.append((self.command, self.path, self.headers.get("Authorization")))
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/search-deep":
            query = urllib.parse.parse_qs(parsed.query)
            artifact_type = query["resource_types"][0]
            limit = int(query.get("limit", ["100"])[0])
            continuation = query.get("continuation", [None])[0]
            rows = [
                {"@id": identifier, "schema:name": body.get("schema:name", ""),
                 "resourceType": kind}
                for (kind, identifier), body in self.__class__.artifacts.items()
                if kind == artifact_type
            ]
            rows.extend(
                row for row in self.__class__.extra_search_rows
                if row.get("resourceType") == artifact_type
            )
            if continuation is not None and self.__class__.serves_continuations:
                # The token says where the last page stopped. A real one carries a snapshot and a sort
                # position; here the row count is enough to resume at.
                start = 0 if continuation == "start" else int(continuation)
                page = rows[start:start + limit]
                answer = {"resources": page, "totalCount": len(rows)}
                if len(page) == limit and start + limit < len(rows):
                    answer["continuation"] = str(start + limit)
                self.send_json(answer)
                return
            offset = int(query.get("offset", ["0"])[0])
            self.send_json({"resources": rows[offset:offset + limit], "totalCount": len(rows)})
            return
        parts = parsed.path.strip("/").split("/", 1)
        reverse = {value: key for key, value in audit.ARTIFACT_PATHS.items()}
        if len(parts) == 2 and parts[0] in reverse:
            key = (reverse[parts[0]], urllib.parse.unquote(parts[1]))
            if key in self.__class__.unfetchable:
                self.send_response(404)
                self.end_headers()
                return
            if key in self.__class__.artifacts:
                self.send_json(self.__class__.artifacts[key])
                return
        self.send_response(404)
        self.end_headers()

    def send_json(self, value):
        payload = json.dumps(value).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class ConcurrentFetchTests(unittest.TestCase):
    """Reading ahead must not change what the pass reports or the order it resumes from."""

    def refs(self, count):
        return [audit.ArtifactRef("template", f"https://repo.example/templates/t{index}", f"T{index}")
                for index in range(count)]

    def test_answers_arrive_in_enumeration_order_however_they_complete(self):
        import random
        import time as clock
        refs = self.refs(25)

        def fetch(_client, ref):
            clock.sleep(random.uniform(0, 0.02))
            return {"@id": ref.artifact_id}, None

        seen = [ref.artifact_id for ref, _artifact, _error in
                audit.fetch_in_order(None, refs, workers=8, fetch=fetch)]
        self.assertEqual([ref.artifact_id for ref in refs], seen)

    def test_a_failure_is_handed_over_rather_than_raised(self):
        refs = self.refs(3)

        def fetch(_client, ref):
            if ref.artifact_id.endswith("t1"):
                return None, RuntimeError("404")
            return {"@id": ref.artifact_id}, None

        results = list(audit.fetch_in_order(None, refs, workers=4, fetch=fetch))
        self.assertEqual([None if r.artifact_id.endswith("t1") else {"@id": r.artifact_id}
                          for r in refs], [artifact for _ref, artifact, _error in results])
        self.assertIsInstance(results[1][2], RuntimeError)

    def test_a_worker_that_never_answers_is_recorded_unread_and_the_pass_goes_on(self):
        import threading
        refs = self.refs(3)
        released = threading.Event()
        self.addCleanup(released.set)

        def fetch(_client, ref):
            if ref.artifact_id.endswith("t0"):
                released.wait(timeout=30)
            return {"@id": ref.artifact_id}, None

        results = list(audit.fetch_in_order(None, refs, workers=2, fetch=fetch, worker_timeout=0.1))
        self.assertEqual(3, len(results))
        self.assertIsNone(results[0][1])
        self.assertIsInstance(results[0][2], TimeoutError)
        self.assertEqual({"@id": refs[2].artifact_id}, results[2][1])

    def test_every_ref_is_read_exactly_once(self):
        refs = self.refs(40)
        calls = []

        def fetch(_client, ref):
            calls.append(ref.artifact_id)
            return {"@id": ref.artifact_id}, None

        list(audit.fetch_in_order(None, refs, workers=6, fetch=fetch))
        self.assertEqual(sorted(ref.artifact_id for ref in refs), sorted(calls))

    def test_a_slow_answer_does_not_stop_the_pool_reading_ahead(self):
        """The window counts unfinished reads, so completions waiting their turn do not close it.

        One read holds the head of the queue while the rest complete. Counting every queued read,
        finished or not, let the window fill with answers nobody had collected yet and the pool ran
        dry behind the slow one. Reading ahead has to continue past it.
        """
        import threading
        refs = self.refs(200)
        released = threading.Event()
        self.addCleanup(released.set)
        started = threading.Semaphore(0)

        def fetch(_client, ref):
            if ref.artifact_id.endswith("/t0"):
                released.wait(timeout=30)
            started.release()
            return {"@id": ref.artifact_id}, None

        collected = []
        reader = audit.fetch_in_order(None, refs, workers=8, fetch=fetch)
        consumer = threading.Thread(target=lambda: collected.extend(reader), daemon=True)
        consumer.start()
        # The consumer blocks on the stuck head; every other read should still be picked up.
        for _ in range(100):
            self.assertTrue(started.acquire(timeout=15),
                            "the pool stopped reading ahead while one read was outstanding")
        released.set()
        consumer.join(timeout=60)
        self.assertEqual([ref.artifact_id for ref in refs],
                         [ref.artifact_id for ref, _artifact, _error in collected])

    def test_reading_ahead_stays_bounded_when_nothing_is_collected(self):
        """A slow head must not pull the whole enumeration into flight."""
        import threading
        import time as clock
        workers = 4
        refs = self.refs(5000)
        released = threading.Event()
        self.addCleanup(released.set)
        lock = threading.Lock()
        submitted = []

        def fetch(_client, ref):
            with lock:
                submitted.append(ref.artifact_id)
            if ref.artifact_id.endswith("/t0"):
                released.wait(timeout=30)
            return {"@id": ref.artifact_id}, None

        collected = []
        reader = audit.fetch_in_order(None, refs, workers=workers, fetch=fetch)
        consumer = threading.Thread(target=lambda: collected.extend(reader), daemon=True)
        consumer.start()

        ceiling = workers * 2 * 8
        deadline = clock.monotonic() + 15
        while clock.monotonic() < deadline:
            with lock:
                if len(submitted) >= ceiling:
                    break
            clock.sleep(0.05)
        clock.sleep(0.5)                      # give it a chance to overshoot if it is going to
        with lock:
            reached = len(submitted)
        released.set()
        consumer.join(timeout=60)
        self.assertLessEqual(reached, ceiling + workers,
                             f"reading ahead was not bounded: {reached} reads in flight")
        self.assertEqual(len(refs), len(collected))

    def test_workers_defaults_and_is_settable(self):
        self.assertEqual(audit.DEFAULT_WORKERS, audit.build_parser().parse_args([]).workers)
        self.assertEqual(3, audit.build_parser().parse_args(["--workers", "3"]).workers)


class RetryBudgetTests(unittest.TestCase):
    """`retries` counts attempts, so the smallest usable value still sends one request."""

    def test_a_zero_retry_budget_still_makes_one_attempt(self):
        client = audit.GetOnlyClient("https://repo.example", "key", retries=0)
        self.assertEqual(1, client.retries)

    def test_an_explicit_budget_is_kept(self):
        self.assertEqual(4, audit.GetOnlyClient("https://repo.example", "key", retries=4).retries)

    def test_truncated_chunked_response_is_retried_without_losing_the_request(self):
        client = audit.GetOnlyClient("https://repo.example", "key", retries=2)
        response = mock.MagicMock()
        response.__enter__.return_value = io.BytesIO(b'{"resources": []}')
        with mock.patch.object(client.opener, 'open', side_effect=[
                audit.http.client.IncompleteRead(b'{"res'), response]) as opened, \
                mock.patch.object(audit.time, 'sleep'):
            self.assertEqual({'resources': []}, client.get_json('/search-deep'))
        self.assertEqual(2, opened.call_count)
        self.assertIs(opened.call_args_list[0].args[0], opened.call_args_list[1].args[0])

    def test_exhausted_truncated_read_is_an_audit_error(self):
        client = audit.GetOnlyClient("https://repo.example", "key", retries=1)
        with mock.patch.object(client.opener, 'open', side_effect=audit.http.client.IncompleteRead(b'partial')):
            with self.assertRaises(audit.ResponseError):
                client.get_json('/search-deep')


class RestIntegrationTests(unittest.TestCase):
    def setUp(self):
        template_id = "https://repo.example/templates/t1"
        _FakeCedarHandler.artifacts = {
            ("template", template_id): schema_artifact(template_id),
            ("element", "https://repo.example/template-elements/e1"): schema_artifact(
                "https://repo.example/template-elements/e1"
            ),
            ("field", "https://repo.example/template-fields/f1"): {
                "$schema": audit.JSON_SCHEMA_DRAFT_04,
                "@id": "https://repo.example/template-fields/f1", "schema:name": "Field",
                "@type": audit.TEMPLATE_FIELD,
                "schema:schemaVersion": audit.CURRENT_MODEL_VERSION,
            },
            ("instance", "https://repo.example/template-instances/i1"): {
                "@id": "https://repo.example/template-instances/i1",
                "schema:name": "Instance",
                "schema:isBasedOn": template_id,
                "@context": {},
            },
        }
        _FakeCedarHandler.unfetchable = set()
        _FakeCedarHandler.extra_search_rows = []
        _FakeCedarHandler.requests = []
        _FakeCedarHandler.serves_continuations = True
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeCedarHandler)
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def test_get_only_end_to_end_and_progress_checkpoint(self):
        identifier = "https://repo.example/value-constraints/v1"
        _FakeCedarHandler.artifacts[("field", "https://repo.example/template-fields/f1")].update({
            "_valueConstraintRef": {"id": identifier, "version": "1.0.0"},
            "schema:schemaVersion": "1.7.0",
        })
        _FakeCedarHandler.artifacts[("value-constraint", identifier)] = {
            "@id": identifier, "@type": audit.VALUE_CONSTRAINT_TYPE,
            "schema:schemaVersion": "1.7.0", "pav:version": "1.0.0",
        }
        origin = f"http://127.0.0.1:{self.server.server_port}"
        with tempfile.TemporaryDirectory() as directory:
            findings = Path(directory) / "findings.jsonl"
            summary = Path(directory) / "summary.json"
            previous = os.environ.get("CEDAR_API_KEY")
            os.environ["CEDAR_API_KEY"] = "test-secret"
            stdout, stderr = io.StringIO(), io.StringIO()
            try:
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    result = audit.main([
                        "--server", origin,
                        "--allow-http",
                        "--types", "all",
                        "--page-size", "1",
                        "--progress-every", "3",
                        "--out", str(findings),
                        "--summary", str(summary),
                    ])
            finally:
                if previous is None:
                    os.environ.pop("CEDAR_API_KEY", None)
                else:
                    os.environ["CEDAR_API_KEY"] = previous

            self.assertEqual(result, 0)
            report = json.loads(summary.read_text())
            self.assertEqual(report["status"], "COMPLETE_FOR_KEY")
            self.assertEqual(report["artifactsProcessed"], 5)
            self.assertEqual(report["fetchedByType"]["value-constraint"], 1)
            self.assertEqual(report["valueConstraintBindingsByType"], {"field": 1})
            self.assertEqual(report["artifactsFetched"], 5)
            self.assertEqual(report["completion"], {"percent": 100.0, "processed": 5, "target": 5})
            self.assertEqual(report["scope"]["selectedArtifactTotal"], 5)
            self.assertEqual(report["scope"]["httpMethods"], ["GET"])
            self.assertEqual(report["auditRuleset"]["version"], audit.AUDIT_RULESET_VERSION)
            self.assertEqual(len(report["auditRuleset"]["scriptSha256"]), 64)
            self.assertEqual(report["affectedArtifactsByRisk"], {})
            self.assertEqual(findings.read_text(), "")
            self.assertEqual(findings.stat().st_mode & 0o077, 0)
            self.assertEqual(summary.stat().st_mode & 0o077, 0)
            self.assertIn("[checkpoint 3/5 60.0%]", stdout.getvalue())
            self.assertIn("[final 5/5 100.0%]", stdout.getvalue())
            self.assertNotIn("test-secret", stdout.getvalue() + stderr.getvalue())
            self.assertTrue(_FakeCedarHandler.requests)
            self.assertTrue(all(method == "GET" for method, _, _ in _FakeCedarHandler.requests))
            self.assertTrue(all(auth == "apiKey test-secret" for _, _, auth in _FakeCedarHandler.requests))

    def test_fetch_errors_are_persisted_in_jsonl_and_summary(self):
        field_id = "https://repo.example/template-fields/f1"
        _FakeCedarHandler.unfetchable.add(("field", field_id))
        origin = f"http://127.0.0.1:{self.server.server_port}"
        with tempfile.TemporaryDirectory() as directory:
            findings = Path(directory) / "findings.jsonl"
            summary = Path(directory) / "summary.json"
            previous = os.environ.get("CEDAR_API_KEY")
            os.environ["CEDAR_API_KEY"] = "test-secret"
            try:
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    result = audit.main([
                        "--server", origin,
                        "--allow-http",
                        "--types", "field",
                        "--retries", "1",
                        "--out", str(findings),
                        "--summary", str(summary),
                    ])
            finally:
                if previous is None:
                    os.environ.pop("CEDAR_API_KEY", None)
                else:
                    os.environ["CEDAR_API_KEY"] = previous

            self.assertEqual(result, 2)
            records = [json.loads(line) for line in findings.read_text().splitlines()]
            self.assertEqual([record["rule"] for record in records], ["artifact-fetch-failed"])
            self.assertEqual(records[0]["artifact_id"], field_id)
            self.assertEqual(records[0]["risk"], "audit-incomplete")
            report = json.loads(summary.read_text())
            self.assertEqual(report["status"], "PARTIAL_ERRORS")
            self.assertEqual(report["findingsByRule"]["artifact-fetch-failed"], 1)
            self.assertEqual(report["fetchErrorDetails"][0]["artifactId"], field_id)

    def _enumerate_templates(self, page_size, extra_rows):
        """Run an audit over templates alone and hand back its refs manifest and the requests it made."""
        _FakeCedarHandler.extra_search_rows = extra_rows
        origin = f"http://127.0.0.1:{self.server.server_port}"
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        findings = Path(directory.name) / "findings.jsonl"
        summary = Path(directory.name) / "summary.json"
        refs = Path(directory.name) / "refs.jsonl"
        previous = os.environ.get("CEDAR_API_KEY")
        os.environ["CEDAR_API_KEY"] = "test-secret"
        _FakeCedarHandler.requests = []
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                audit.main([
                    "--server", origin,
                    "--allow-http",
                    "--types", "template",
                    "--page-size", str(page_size),
                    "--out", str(findings),
                    "--summary", str(summary),
                    "--refs", str(refs),
                ])
        finally:
            if previous is None:
                os.environ.pop("CEDAR_API_KEY", None)
            else:
                os.environ["CEDAR_API_KEY"] = previous
        manifest = json.loads(refs.read_text().splitlines()[0])
        enumerated = [json.loads(line)["artifactId"] for line in refs.read_text().splitlines()[1:]
                      if json.loads(line)["record"] == "artifact-ref"]
        searches = [path for _, path, _ in _FakeCedarHandler.requests if path.startswith("/search-deep")]
        return manifest, enumerated, searches

    def test_enumeration_follows_continuations_and_asks_for_no_offsets(self):
        extra = [{"@id": f"https://repo.example/templates/t{index}", "schema:name": f"T{index}",
                  "resourceType": "template"} for index in range(2, 6)]

        manifest, enumerated, searches = self._enumerate_templates(2, extra)

        self.assertEqual(len(enumerated), 5)
        self.assertEqual(len(set(enumerated)), 5)
        self.assertEqual(manifest["paginationByType"], {"template": "continuation"})
        # Every page of the walk was asked for by position. Only the preflight count, which asks for a
        # single row to read the total, goes by offset.
        walk = [path for path in searches if "limit=2" in path]
        self.assertTrue(walk)
        self.assertTrue(all("continuation=" in path and "offset=" not in path for path in walk), walk)

    def test_enumeration_falls_back_to_offsets_against_a_server_that_ignores_them(self):
        _FakeCedarHandler.serves_continuations = False
        extra = [{"@id": f"https://repo.example/templates/t{index}", "schema:name": f"T{index}",
                  "resourceType": "template"} for index in range(2, 6)]

        manifest, enumerated, searches = self._enumerate_templates(2, extra)

        # The same artifacts, read the old way, because the first answer reported more rows than it
        # returned while carrying no continuation.
        self.assertEqual(len(enumerated), 5)
        self.assertEqual(len(set(enumerated)), 5)
        self.assertEqual(manifest["paginationByType"], {"template": "offset"})
        self.assertTrue(any("offset=2" in path for path in searches), searches)

    def test_progress_total_uses_unique_enumerated_ids_when_search_has_duplicates(self):
        template_id = "https://repo.example/templates/t1"
        _FakeCedarHandler.extra_search_rows = [{
            "@id": template_id,
            "schema:name": "Duplicate search row",
            "resourceType": "template",
        }]
        origin = f"http://127.0.0.1:{self.server.server_port}"
        with tempfile.TemporaryDirectory() as directory:
            findings = Path(directory) / "findings.jsonl"
            summary = Path(directory) / "summary.json"
            previous = os.environ.get("CEDAR_API_KEY")
            os.environ["CEDAR_API_KEY"] = "test-secret"
            stdout, stderr = io.StringIO(), io.StringIO()
            try:
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    result = audit.main([
                        "--server", origin,
                        "--allow-http",
                        "--types", "template",
                        "--page-size", "10",
                        "--out", str(findings),
                        "--summary", str(summary),
                    ])
            finally:
                if previous is None:
                    os.environ.pop("CEDAR_API_KEY", None)
                else:
                    os.environ["CEDAR_API_KEY"] = previous

            self.assertEqual(result, 2)
            report = json.loads(summary.read_text())
            self.assertEqual(report["scope"]["searchReportedTotal"], 2)
            self.assertEqual(report["scope"]["selectedArtifactTotal"], 1)
            self.assertEqual(report["completion"], {"percent": 100.0, "processed": 1, "target": 1})
            self.assertEqual(report["duplicateSearchRowsSkipped"], 1)
            self.assertEqual(report["listingErrors"], 1)
            self.assertIn("[final 1/1 100.0%]", stdout.getvalue())

    def test_resume_reuses_refs_appends_findings_and_skips_completed_artifacts(self):
        template_id = "https://repo.example/templates/t1"
        _FakeCedarHandler.artifacts[("template", template_id)]["_ui"] = {"pages": []}
        origin = f"http://127.0.0.1:{self.server.server_port}"
        with tempfile.TemporaryDirectory() as directory:
            findings = Path(directory) / "findings.jsonl"
            summary = Path(directory) / "summary.json"
            refs = Path(directory) / "refs.jsonl"
            arguments = [
                "--server", origin,
                "--allow-http",
                "--types", "template,element",
                "--page-size", "1",
                "--progress-every", "1",
                "--out", str(findings),
                "--summary", str(summary),
                "--refs", str(refs),
            ]
            previous = os.environ.get("CEDAR_API_KEY")
            os.environ["CEDAR_API_KEY"] = "test-secret"
            original_audit_common = audit.audit_common
            calls = 0

            def interrupt_second_artifact(ref, artifact):
                nonlocal calls
                calls += 1
                if calls == 2:
                    raise KeyboardInterrupt
                return original_audit_common(ref, artifact)

            try:
                with mock.patch.object(audit, "audit_common", side_effect=interrupt_second_artifact), \
                        contextlib.redirect_stdout(io.StringIO()), \
                        contextlib.redirect_stderr(io.StringIO()):
                    first_result = audit.main(arguments)
                first_findings = findings.read_text()
                first_summary = json.loads(summary.read_text())
                self.assertEqual(first_result, 2)
                self.assertEqual(first_summary["status"], "PARTIAL_INTERRUPTED")
                self.assertEqual(first_summary["artifactsProcessed"], 1)
                self.assertEqual(len(refs.read_text().splitlines()), 4)  # manifest, two refs, completion

                _FakeCedarHandler.requests = []
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    resumed_result = audit.main([*arguments, "--resume"])
            finally:
                if previous is None:
                    os.environ.pop("CEDAR_API_KEY", None)
                else:
                    os.environ["CEDAR_API_KEY"] = previous

            self.assertEqual(resumed_result, 0)
            self.assertEqual(findings.read_text(), first_findings)
            report = json.loads(summary.read_text())
            self.assertEqual(report["status"], "COMPLETE_FOR_KEY")
            self.assertEqual(report["completion"], {"percent": 100.0, "processed": 2, "target": 2})
            self.assertEqual(report["findingsByRule"], {"ui-pages-forbidden": 1})
            self.assertEqual(report["refsFile"], str(refs))
            self.assertFalse(any("/search-deep" in path for _, path, _ in _FakeCedarHandler.requests))
            self.assertEqual(refs.stat().st_mode & 0o077, 0)


class DecisionClassTest(unittest.TestCase):
    """The open rule decisions are counted at the positions each one governs, and nowhere else."""

    TEMPLATE = "https://schema.metadatacenter.org/core/Template"

    def rules(self, findings):
        return sorted(f.rule for f in findings if f.rule.startswith("decision-"))

    def test_a_schema_carrying_each_class_reports_each_once(self):
        ref = audit.ArtifactRef("template", "https://repo.example/templates/t")
        child = {"@id": "fields/relative", "@type": audit.TEMPLATE_FIELD, "type": "object",
                 "_ui": {"inputType": "link"}, "pav:version": "01.0.0",
                 "_valueConstraints": {"defaultValue": "https://example.org/a b"}, "bogus": True}
        template = {
            "@id": "", "@type": self.TEMPLATE, "pav:version": "0.0.0", "pav:derivedFrom": "relative/source",
            "properties": {
                "@context": {"properties": {"f": {"enum": ["no-scheme"]}}},
                "f": child, " ": {"type": "string"},
            },
        }
        self.assertEqual(sorted([
            "decision-child-key-whitespace", "decision-iri-empty", "decision-iri-relative",
            "decision-iri-relative", "decision-iri-relative", "decision-iri-space",
            "decision-property-undeclared", "decision-version-leading-zero", "decision-version-zero",
        ]), self.rules(audit.audit_schema_decisions(ref, template, "", "template")))

    def test_annotations_are_declared_but_other_unknown_properties_still_report(self):
        for kind in ("template", "element", "field", "static"):
            with self.subTest(kind=kind):
                ref = audit.ArtifactRef(kind, "https://repo.example/artifact")
                node = {"_annotations": {"note": {"@value": "history"}}, "_other": {}}
                findings = list(audit.audit_schema_decisions(ref, node, "", kind))
                self.assertEqual([("decision-property-undeclared", "/_other")],
                                 [(item.rule, item.path) for item in findings])

    def test_a_clean_schema_reports_none(self):
        ref = audit.ArtifactRef("template", "https://repo.example/templates/t")
        template = {"@id": "https://repo.example/templates/t", "@type": self.TEMPLATE, "pav:version": "1.0.0",
                    "schema:schemaVersion": "1.6.0", "properties": {
                        "@context": {"properties": {"f": {"enum": ["https://schema.example/p"]},
                                                    "_annotations": {"enum": ["@nest"]}}}}}
        self.assertEqual([], self.rules(audit.audit_schema_decisions(ref, template, "", "template")))

    def test_an_instance_is_judged_at_its_non_value_positions_only(self):
        ref = audit.ArtifactRef("instance", "https://repo.example/template-instances/i")
        instance = {
            "@id": "https://repo.example/template-instances/i", "@context": {}, "schema:isBasedOn": "templates/t",
            "element": {"@context": {}, "@id": "occurrence one"},
            "link": {"@id": "a value position with spaces"},
        }
        self.assertEqual(["decision-iri-relative", "decision-iri-space"],
                         self.rules(audit.audit_instance_decisions(ref, instance)))

if __name__ == "__main__":
    unittest.main()
