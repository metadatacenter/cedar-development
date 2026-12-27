#!/usr/bin/env python3
"""Unit tests for the nest-annotations-context repair in cedar_artifact_repair.py.

    python3 -m pytest ops/repairs/test_nest_annotations_context.py
"""

import copy
import importlib.util
import json
import pathlib
import re
import sys
import unittest

MODULE_PATH = pathlib.Path(__file__).with_name("cedar_artifact_repair.py")
SPEC = importlib.util.spec_from_file_location("cedar_artifact_repair", MODULE_PATH)
REPAIR = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
sys.modules[SPEC.name] = REPAIR
SPEC.loader.exec_module(REPAIR)

transform = REPAIR.nest_annotations_context
invariant = REPAIR.only_nested_annotations_context

DOI = "https://datacite.com/doi"
COMMENT = "http://www.w3.org/2000/01/rdf-schema#comment"
ANNOTATIONS = {DOI: {"@id": "https://doi.org/10.82658/8vc1-abcd"}, COMMENT: {"@value": "checked"}}


def instance(annotations=None, notation=True):
    context = {"rdfs": "http://www.w3.org/2000/01/rdf-schema#", "schema": "http://schema.org/"}
    if notation:
        context["skos:notation"] = {"@type": "xsd:string"}
    context["Title"] = "https://example.org/title"
    document = {
        "@context": context,
        "Title": {"@value": "Heart"},
        "Study": {
            "@context": {"Acronym": "https://example.org/acronym"},
            "@id": "https://repo.metadatacenter.org/template-element-instances/1",
            "Acronym": {"@value": "HS"},
        },
        "schema:isBasedOn": "https://repo.metadatacenter.org/templates/1",
        "@id": "https://repo.metadatacenter.org/template-instances/1",
    }
    if annotations is not None:
        document["_annotations"] = annotations
    return document


def template(annotations=None):
    document = {
        "@id": "https://repo.metadatacenter.org/templates/1",
        "@type": "https://schema.metadatacenter.org/core/Template",
        "@context": {"xsd": "http://www.w3.org/2001/XMLSchema#", "schema": "http://schema.org/",
                     "schema:name": {"@type": "xsd:string"}},
        "type": "object",
        "properties": {
            "@context": {"type": "object", "properties": {"Title": {"enum": ["https://example.org/title"]}}},
            # The schema a template gives its instances' annotations: a declaration, not annotations.
            "_annotations": {"type": "object", "patternProperties": {".*": {"type": "object"}}},
            "Title": {
                "@id": "https://repo.metadatacenter.org/template-fields/1",
                "@type": "https://schema.metadatacenter.org/core/TemplateField",
                "@context": {"schema": "http://schema.org/"},
                "type": "object",
            },
        },
        "schema:name": "Study",
    }
    if annotations is not None:
        document["_annotations"] = annotations
    return document


def context_keys(node):
    return list(node["@context"])


class DeclarationTest(unittest.TestCase):

    def test_annotated_child_named_properties(self):
        for repeated in [False, True]:
            before = template()
            child = before["properties"].pop("Title")
            child["_annotations"] = ANNOTATIONS
            before["properties"]["properties"] = {"type": "array", "items": child} if repeated else child
            after, changes = transform(before)
            path = "/properties/properties" + ("/items" if repeated else "") + "/@context/_annotations"
            self.assertEqual([path], [change["path"] for change in changes])
            self.assertIsNone(invariant(before, after))
            self.assertEqual(path, invariant(before, before))
            self.assertEqual((after, []), transform(after))

    def test_instance_has_no_declaration_maps(self):
        before = instance()
        before["properties"] = before.pop("Study")
        before["properties"]["_annotations"] = ANNOTATIONS
        after, changes = transform(before)
        self.assertEqual(["/properties/@context/_annotations"], [change["path"] for change in changes])
        self.assertIsNone(invariant(before, after))


class InstanceTest(unittest.TestCase):

    def test_adds_the_nesting_term_right_after_skos_notation(self):
        before = instance(copy.deepcopy(ANNOTATIONS))
        after, changes = transform(before)
        self.assertEqual(["rdfs", "schema", "skos:notation", "_annotations", "Title"], context_keys(after))
        self.assertEqual("@nest", after["@context"]["_annotations"])
        self.assertEqual([{"path": "/@context/_annotations", "replaced": None, "wrote": "@nest"}], changes)
        self.assertIsNone(invariant(before, after))
        self.assertNotIn("_annotations", before["@context"], "the stored artifact is not mutated")

    def test_appends_when_the_context_has_no_skos_notation(self):
        before = instance(copy.deepcopy(ANNOTATIONS), notation=False)
        after, _changes = transform(before)
        self.assertEqual(["rdfs", "schema", "Title", "_annotations"], context_keys(after))
        self.assertIsNone(invariant(before, after))

    def test_every_other_key_keeps_its_place_and_value(self):
        before = instance(copy.deepcopy(ANNOTATIONS))
        after, _changes = transform(before)
        self.assertEqual(list(before), list(after))
        stripped = copy.deepcopy(after)
        del stripped["@context"]["_annotations"]
        self.assertEqual(json.dumps(before), json.dumps(stripped))

    def test_a_nested_annotated_node_is_nested_in_its_own_context(self):
        before = instance()
        before["Study"]["_annotations"] = copy.deepcopy(ANNOTATIONS)
        after, changes = transform(before)
        self.assertEqual(["/Study/@context/_annotations"], [change["path"] for change in changes])
        self.assertEqual(["Acronym", "_annotations"], context_keys(after["Study"]))
        self.assertNotIn("_annotations", after["@context"])
        self.assertIsNone(invariant(before, after))

    def test_a_key_with_a_slash_is_escaped_in_the_reported_pointer(self):
        before = instance()
        before["@context"]["Date (month/year)"] = "https://example.org/date"
        before["Date (month/year)"] = {"@context": {}, "_annotations": copy.deepcopy(ANNOTATIONS)}
        after, changes = transform(before)
        self.assertEqual(["/Date (month~1year)/@context/_annotations"], [change["path"] for change in changes])
        self.assertIsNone(invariant(before, after))


class SchemaArtifactTest(unittest.TestCase):

    def test_appends_the_nesting_term_at_the_end_of_the_context(self):
        before = template(copy.deepcopy(ANNOTATIONS))
        after, changes = transform(before)
        self.assertEqual(["xsd", "schema", "schema:name", "_annotations"], context_keys(after))
        self.assertEqual(["/@context/_annotations"], [change["path"] for change in changes])
        self.assertIsNone(invariant(before, after))

    def test_a_nested_definition_is_repaired_and_the_declaration_is_untouched(self):
        before = template()
        before["properties"]["Title"]["_annotations"] = copy.deepcopy(ANNOTATIONS)
        after, changes = transform(before)
        self.assertEqual(["/properties/Title/@context/_annotations"], [change["path"] for change in changes])
        self.assertEqual(["schema", "_annotations"], context_keys(after["properties"]["Title"]))
        self.assertEqual(before["properties"]["_annotations"], after["properties"]["_annotations"])
        self.assertNotIn("_annotations", after["@context"])
        self.assertIsNone(invariant(before, after))

    def test_the_declaration_alone_needs_no_repair(self):
        before = template()
        after, changes = transform(before)
        self.assertEqual([], changes)
        self.assertEqual(json.dumps(before), json.dumps(after))

    def test_the_language_term_stays_before_the_nesting_term(self):
        before = template(copy.deepcopy(ANNOTATIONS))
        before["@context"]["@language"] = "en"
        after, _changes = transform(before)
        self.assertEqual(["xsd", "schema", "schema:name", "@language", "_annotations"], context_keys(after))
        self.assertIsNone(invariant(before, after))

    def test_a_value_constraint_is_nested_at_the_end(self):
        before = {"@id": "https://repo.metadatacenter.org/value-constraints/1",
                  "@type": "https://schema.metadatacenter.org/core/ValueConstraint",
                  "@context": {"schema": "http://schema.org/", "@language": "en"},
                  "_annotations": copy.deepcopy(ANNOTATIONS)}
        after, _changes = transform(before)
        self.assertEqual(["schema", "@language", "_annotations"], context_keys(after))
        self.assertIsNone(invariant(before, after))


class CleanAndEmptyTest(unittest.TestCase):

    def test_an_already_nested_artifact_is_left_alone_and_a_second_run_finds_nothing(self):
        once, first = transform(instance(copy.deepcopy(ANNOTATIONS)))
        twice, second = transform(once)
        self.assertEqual(1, len(first))
        self.assertEqual([], second)
        self.assertEqual(json.dumps(once), json.dumps(twice))
        self.assertIsNone(invariant(once, twice))

    def test_empty_or_absent_annotations_need_no_nesting(self):
        for document in (instance({}), instance(), template({}), template()):
            after, changes = transform(document)
            self.assertEqual([], changes)
            self.assertEqual(json.dumps(document), json.dumps(after))

    def test_an_annotations_value_is_not_searched_for_annotations(self):
        before = instance({DOI: {"@id": "https://doi.org/x", "_annotations": {COMMENT: {"@value": "x"}}}})
        _after, changes = transform(before)
        self.assertEqual(["/@context/_annotations"], [change["path"] for change in changes])


class RefusalTest(unittest.TestCase):

    def test_a_conflicting_mapping_is_refused_rather_than_overwritten(self):
        for conflicting in ("https://example.org/annotations", {"@id": "https://example.org/a"}, None, "@NEST"):
            before = instance(copy.deepcopy(ANNOTATIONS))
            before["@context"]["_annotations"] = conflicting
            with self.assertRaises(REPAIR.TransformRefused):
                transform(before)

    def test_a_node_with_no_context_object_is_refused(self):
        before = instance()
        before["Study"]["_annotations"] = copy.deepcopy(ANNOTATIONS)
        del before["Study"]["@context"]
        with self.assertRaises(REPAIR.TransformRefused):
            transform(before)
        before["Study"]["@context"] = ["https://example.org/context.jsonld"]
        with self.assertRaises(REPAIR.TransformRefused):
            transform(before)


class InvariantTest(unittest.TestCase):

    def setUp(self):
        self.before = instance(copy.deepcopy(ANNOTATIONS))
        self.after, _changes = transform(self.before)

    def test_an_unrelated_change_is_caught(self):
        tampered = copy.deepcopy(self.after)
        tampered["Title"]["@value"] = "Lung"
        self.assertEqual("/Title/@value", invariant(self.before, tampered))

    def test_a_nesting_term_where_none_was_needed_is_caught(self):
        tampered = copy.deepcopy(self.after)
        tampered["Study"]["@context"]["_annotations"] = "@nest"
        self.assertEqual("/Study/@context/_annotations", invariant(self.before, tampered))

    def test_a_value_other_than_nest_is_caught(self):
        tampered = copy.deepcopy(self.after)
        tampered["@context"]["_annotations"] = "https://example.org/annotations"
        self.assertEqual("/@context/_annotations", invariant(self.before, tampered))

    def test_a_reordered_context_is_caught(self):
        tampered = copy.deepcopy(self.after)
        context = tampered["@context"]
        tampered["@context"] = {"Title": context["Title"], **{k: v for k, v in context.items() if k != "Title"}}
        self.assertIsNotNone(invariant(self.before, tampered))

    def test_a_reordered_root_is_caught(self):
        tampered = dict(reversed(list(copy.deepcopy(self.after).items())))
        self.assertEqual("/", invariant(self.before, tampered))

    def test_a_misplaced_nesting_term_is_caught(self):
        tampered = copy.deepcopy(self.after)
        context = {k: v for k, v in tampered["@context"].items() if k != "_annotations"}
        context["_annotations"] = "@nest"
        tampered["@context"] = context
        self.assertEqual("/@context/_annotations", invariant(self.before, tampered))

    def test_a_removed_annotation_is_caught(self):
        tampered = copy.deepcopy(self.after)
        del tampered["_annotations"][COMMENT]
        self.assertIsNotNone(invariant(self.before, tampered))

    def test_a_boolean_for_a_number_is_caught(self):
        before = instance(copy.deepcopy(ANNOTATIONS))
        before["Title"] = {"@value": 1}
        after, _changes = transform(before)
        after["Title"]["@value"] = True
        self.assertEqual("/Title/@value", invariant(before, after))


class RegistryTest(unittest.TestCase):

    def test_the_repair_is_registered_and_selected_by_the_validator_message(self):
        repair = REPAIR.REPAIRS["nest-annotations-context"]
        self.assertEqual("nest-annotations-context", repair.name)
        self.assertIs(transform, repair.transform)
        self.assertIs(invariant, repair.invariant)
        self.assertFalse(repair.needs_template)
        self.assertTrue(re.fullmatch(repair.error_pattern,
                                     "@context must map _annotations to @nest when _annotations is present"))
        self.assertIsNone(re.fullmatch(repair.error_pattern, "An annotation key must be an absolute IRI"))

    def test_the_command_line_accepts_it_alone_and_composed_with_the_usual_options(self):
        for names in ("nest-annotations-context", "nest-annotations-context,empty-derived-from"):
            arguments = REPAIR.build_parser().parse_args(
                ["--repair", names, "--from-records", "records.jsonl", "--limit", "5", "--apply"])
            self.assertEqual(names, arguments.repair)
            self.assertTrue(arguments.apply)
            self.assertEqual(5, arguments.limit)
            # The check main applies before running anything.
            self.assertEqual([], [n for n in arguments.repair.split(",") if n.strip() not in REPAIR.REPAIRS])

    def test_an_unknown_name_is_still_refused(self):
        with self.assertRaises(SystemExit):
            REPAIR.main(["--repair", "nest-annotation-context", "--from-records", "records.jsonl"])


if __name__ == "__main__":
    unittest.main()
