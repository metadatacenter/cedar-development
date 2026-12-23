#!/usr/bin/env python3
"""The resource reference must stay a projection of the shared value-constraint model.

The Java validation library owns the coded entry schemas, the TypeScript library compiles a copy, and
two frontends hold generated TypeScript types for the reference. These tests hold all of them to one
derived schema, and hold both libraries' YAML keys to its property names.
"""

import copy
import json
import tempfile
import importlib.util
import re
import unittest
from pathlib import Path

CEDAR_HOME = Path(__file__).resolve().parents[3]
VALIDATION = CEDAR_HOME / "cedar-model-validation-library"
ARTIFACT = CEDAR_HOME / "cedar-artifact-library"
TYPESCRIPT = CEDAR_HOME / "cedar-model-typescript-library"
EDITOR = CEDAR_HOME / "cedar-embeddable-editor"
DESIGNER = CEDAR_HOME / "cedar-embeddable-value-constraint-designer"

META_SCHEMA = "value-constraint-meta-schema.json"
JAVA_KEYS = ARTIFACT / "src/main/java/org/metadatacenter/artifacts/model/yaml/YamlConstants.java"
TYPESCRIPT_KEYS = TYPESCRIPT / "src/org/metadatacenter/model/cedar/constants/YamlKeys.ts"

spec = importlib.util.spec_from_file_location(
    "resource_reference_contract", Path(__file__).parents[1] / "terminology/resource_reference_contract.py")
contract = importlib.util.module_from_spec(spec)
spec.loader.exec_module(contract)

TEXT = {"type": "string", "minLength": 1}
IRI = {"type": "string", "format": "uri"}


def entry(kind, required, **properties):
    return {
        "type": "object",
        "properties": {
            "type": {"type": "string", "enum": [kind]}, "sourceAcronym": TEXT, "sourceIri": IRI,
            "sourceSystem": TEXT, "version": {"$ref": f"file:{contract.VERSION}.json"}, **properties,
        },
        "required": ["type", "sourceAcronym", *required],
        "additionalProperties": False,
    }


def model():
    """The parts of the shared model a reference is derived from, with a descriptive key in each entry."""
    return {
        "codedClassConstraintItem": entry("class", ["termIri", "termLabel"], termIri=IRI, termLabel=TEXT),
        "codedBranchConstraintItem": entry("branch", ["termBaseIri", "sourceName"], termBaseIri=IRI, sourceName=TEXT),
        "codedOntologyConstraintItem": entry("ontology", ["sourceName"], sourceName=TEXT),
        contract.VERSION: {"oneOf": [
            {"type": "string", "enum": ["latest"]},
            {"type": "object",
             "properties": {"id": TEXT, "effectiveDate": {"type": "string"}, "declaredVersion": {"type": "string"}},
             "required": ["id"], "additionalProperties": False},
        ]},
    }


class DerivationTest(unittest.TestCase):
    def setUp(self):
        self.schema = contract.derive(model())


    def test_a_reference_keeps_the_identifying_keys_and_their_requiredness(self):
        definitions = contract.derive(model())["definitions"]
        source = {"type", "sourceSystem", "sourceAcronym", "sourceIri", "version"}
        for kind, term in (("class", {"termIri"}), ("branch", {"termBaseIri"}), ("ontology", set())):
            with self.subTest(kind=kind):
                self.assertEqual(source | term, set(definitions[kind]["properties"]))
                self.assertEqual({"type", "sourceAcronym"} | term, set(definitions[kind]["required"]))
                self.assertIs(False, definitions[kind]["additionalProperties"])

    def test_both_reference_forms_derive_the_same_schema(self):
        merged = model()
        for name in contract.ITEMS.values():
            merged[name]["properties"]["version"] = {"$ref": f"#/definitions/{contract.VERSION}"}
        self.assertEqual(contract.derive(model()), contract.derive(merged))

    def test_a_model_change_that_needs_a_decision_is_refused(self):
        def added_key(item): item["properties"]["sourceEdition"] = TEXT
        def opened(item): item["additionalProperties"] = True
        def renamed_kind(item): item["properties"]["type"]["enum"] = ["term"]
        def other_version(item): item["properties"]["version"] = {"type": "string"}
        for change in (added_key, opened, renamed_kind, other_version):
            with self.subTest(change=change.__name__):
                changed = copy.deepcopy(model())
                change(changed["codedClassConstraintItem"])
                with self.assertRaisesRegex(ValueError, "codedClassConstraintItem"):
                    contract.derive(changed)


    def test_endpoint_preserves_iri_format_kinds_and_detects_version_drift(self):
        projected = contract.endpoint_definitions(self.schema)
        cls, branch, ontology = projected["ConstraintReference"]["oneOf"]
        self.assertEqual(["class", "property"], cls["properties"]["type"]["enum"])
        self.assertEqual(["branch", "valueSet"], branch["properties"]["type"]["enum"])
        self.assertEqual("iri", ontology["properties"]["sourceIri"]["format"])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "contract.json"
            path.write_text(json.dumps({"$defs": projected}))
            contract.check_endpoint(projected, path)
            projected["ConstraintVersion"]["required"].append("declaredVersion")
            with self.assertRaisesRegex(ValueError, "ConstraintVersion"):
                contract.check_endpoint(projected, path)

    def test_new_version_forms_require_review(self):
        self.schema["definitions"]["constraintVersion"]["oneOf"].append({"type": "number"})
        with self.assertRaisesRegex(ValueError, "version selector"):
            contract.endpoint_definitions(self.schema)


class CheckoutTest(unittest.TestCase):
    """The sources in the checkouts beside cedar-development."""

    def require(self, *repositories):
        absent = [repository.name for repository in repositories if not repository.is_dir()]
        if absent:
            # Passing without the sources would report a comparison that never happened.
            self.skipTest(f"not beside cedar-development: {', '.join(absent)}")

    def test_both_libraries_hold_the_same_reference(self):
        self.require(VALIDATION, TYPESCRIPT)
        fragments = contract.derive(contract.load_definitions(VALIDATION / "schema"))
        for merged in (VALIDATION / "src/main/resources" / META_SCHEMA,
                       TYPESCRIPT / "itest/resources/meta-schemas" / META_SCHEMA):
            with self.subTest(str(merged.relative_to(CEDAR_HOME))):
                self.assertEqual(fragments, contract.derive(contract.load_definitions(merged)))

    def test_generated_frontend_types_match_the_shared_model(self):
        self.require(VALIDATION, EDITOR, DESIGNER, contract.SERVER)
        contract.main(["--check"])

    def test_both_libraries_spell_the_reference_keys_alike_in_yaml(self):
        self.require(VALIDATION, ARTIFACT, TYPESCRIPT)
        schema = contract.derive(contract.load_definitions(VALIDATION / "schema"))
        kinds = {kind: schema["definitions"][kind]["properties"] for kind in contract.ITEMS}
        version = contract.endpoint_definitions(schema)["ConstraintVersion"]["properties"]
        # Each constant's name in the TypeScript library, with the key it holds. The Java constant has
        # the same name in upper case.
        keys = {key: key for shape in kinds.values() for key in shape}
        keys["type"] = "type"
        keys.update({f"version{key[0].upper()}{key[1:]}": key for key in version})
        java = JAVA_KEYS.read_text(encoding="utf-8")
        typescript = TYPESCRIPT_KEYS.read_text(encoding="utf-8")
        for name, key in sorted(keys.items()):
            constant = re.sub(r"([A-Z])", r"_\1", name).upper()
            with self.subTest(key=name):
                self.assertEqual([key], re.findall(rf'String {constant} = "([^"]*)"', java))
                self.assertEqual([key], re.findall(rf"static {name}: string = '([^']*)'", typescript))


if __name__ == "__main__":
    unittest.main()
