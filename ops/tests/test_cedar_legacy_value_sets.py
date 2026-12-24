"""The legacy value-set inventory counts every reference once and discloses none of them.

Every artifact here is synthetic. One test reads a real archive and needs the ``zstd`` command.
"""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

OPS = Path(__file__).resolve().parents[1]


def load(name, location):
    spec = importlib.util.spec_from_file_location(name, OPS / location)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


legacy = load("cedar_legacy_value_sets", "terminology/cedar_legacy_value_sets.py")

CORE = "https://schema.metadatacenter.org/core/"
CADSR = "https://cadsr.nci.nih.gov/metadata/CADSR-VS/"
PIN = {"id": "a" * 64, "effectiveDate": "2026-01-01"}


def value_set(collection="CADSR-VS", uri=CADSR + "VD1v1", **extra):
    return {"uri": uri, "name": "secret-name", "vsCollection": collection, **extra}


def field(rules=None, **extra):
    node = {"@type": CORE + "TemplateField", "type": "object", "_ui": {"inputType": "textfield"},
            "properties": {"@type": {"oneOf": []}, "@id": {"type": "string"}, "rdfs:label": {"type": "string"}},
            **extra}
    if rules is not None:
        node["_valueConstraints"] = {"requiredValue": False, "ontologies": [], "valueSets": [], "classes": [],
                                     "branches": [], "multipleChoice": False, **rules}
    return node


def bound(rules, **extra):
    return {**field(), "_valueConstraintRef": {"id": "urn:secret-definition", "version": "1.0.0"},
            "_valueConstraints": rules, **extra}


def container(kind="Template", **children):
    return {"@type": CORE + kind, "type": "object", "properties": {
        "@context": {"type": "object", "properties": {name: {"enum": ["urn:p"]} for name in children}},
        "@id": {"type": "string"}, **children}}


def many(node):
    return {"type": "array", "minItems": 1, "items": node}


def operand(kind, acronym, **extra):
    return {"type": kind, "sourceAcronym": acronym, **extra}


def inventory(*artifacts):
    result = legacy.Inventory()
    for kind, document in artifacts:
        result.add(kind, document if isinstance(document, (bytes, str)) else json.dumps(document))
    return result.report()


class FakeSnapshot:
    def __init__(self, artifacts, counts=None, enumeration=None):
        self.bodies = [({"type": kind, "id": "urn:secret-artifact"}, json.dumps(body).encode())
                       for kind, body in artifacts]
        served = {kind: sum(kind == k for k, _ in artifacts) for kind in legacy.KINDS}
        self.manifest = {
            "enumeration": {kind: {"limit": None} for kind in legacy.KINDS} if enumeration is None else enumeration,
            "counts": {"byType": counts or {k: {"served": n, "enumerated": n} for k, n in served.items()}}}

    def header(self):
        return self.manifest, []

    def artifacts(self, types=None):
        return ((entry, body) for entry, body in self.bodies if entry["type"] in types)


class ReferenceTest(unittest.TestCase):
    def test_every_artifact_kind_and_depth_is_counted(self):
        rules = {"valueSets": [value_set()]}
        inner = container("TemplateElement", Leaf=field(rules), Leaves=many(field(rules)))
        report = inventory(("template", container(Group=many(inner), Direct=field(rules))),
                           ("element", inner), ("field", field(rules)), ("field", field({})))
        row = report["valueSets"]["CADSR-VS"]
        self.assertEqual({"template": 3, "element": 2, "field": 1}, row["references"])
        self.assertEqual(6, row["total"])
        self.assertEqual({"read": 2, "withValueSets": 1}, report["artifacts"]["field"])
        self.assertEqual({"read": 1, "withValueSets": 1}, report["artifacts"]["template"])
        self.assertEqual(6, report["fieldsUsingLegacySources"]["total"])
        self.assertEqual({}, report["gaps"])

    def test_collections_are_told_apart_by_acronym_iri_and_display_name(self):
        base = "https://data.bioontology.org/ontologies/"
        report = inventory(("field", field({"valueSets": [
            value_set("CADSR-VS"), value_set("CEDARVS"), value_set(base + "CEDARVS"),
            value_set("Value sets (NLMVS)"), value_set("ZZVS"), value_set(base + "YYVS/"),
            value_set(None), value_set("cedarvs")]})))["valueSets"]
        self.assertEqual({"CADSR-VS": 1, "CEDARVS": 2, "NLMVS": 1, "other": 3, "unstated": 1},
                         {name: row["total"] for name, row in report.items()})
        self.assertEqual({"acronym": 1, "iri": 1}, report["CEDARVS"]["collectionStatedAs"])
        self.assertEqual({"displayName": 1}, report["NLMVS"]["collectionStatedAs"])
        self.assertEqual(3, report["other"]["distinctCollections"])

    def test_legacy_sources_in_other_constraints(self):
        report = inventory(("field", field({
            "classes": [{"uri": "urn:1", "source": "CADSR-VS", "type": "Value"},
                        {"uri": "urn:2", "source": "ZZVS", "type": "Value"},
                        {"uri": CADSR + "x", "source": "NCIT", "type": "OntologyClass"}],
            "branches": [{"uri": "urn:3", "acronym": "NLMVS", "source": "NLM value sets"},
                         {"uri": "urn:4/CEDARVS", "acronym": "DOID", "source": "Disease (DOID)"}],
            "ontologies": [{"acronym": "CEDARVS"}, {"acronym": "DOID"}]})))
        self.assertEqual({"CADSR-VS": {"classes": 1}, "CEDARVS": {"ontologies": 1}, "NLMVS": {"branches": 1},
                          "other": {"classes": 1}}, report["otherConstraints"])
        self.assertEqual({"read": 1, "withLegacySourceOnlyInOtherConstraints": 1}, report["artifacts"]["field"])
        self.assertEqual(1, report["fieldsUsingLegacySources"]["alsoUsingOtherSources"])
        self.assertEqual({}, inventory(("field", field({"ontologies": [{"acronym": "DOID"}]})))
                         ["fieldsUsingLegacySources"])

    def test_bound_caches_are_read_in_grouped_and_composed_form(self):
        nested = {"type": "reference", "id": "urn:leaf", "version": "1.0.0", "resolved": {
            "values": [operand("branch", "CEDARVS")], "exclude": [operand("class", "NLMVS", termType="value")]}}
        composed = {"values": [{"type": "intersection", "of": [operand("ontology", "DOID"), nested]},
                               operand("class", "CADSR-VS", termType="value")],
                    "exclude": [operand("branch", "CADSR-VS")]}
        report = inventory(("template", container(A=bound(composed), B=many(bound({"valueSets": [value_set()]})))))
        self.assertEqual({"CADSR-VS": {"excludedOperands.branch": 1, "permittedOperands.class": 1},
                          "CEDARVS": {"permittedOperands.branch": 1},
                          "NLMVS": {"excludedOperands.class": 1}}, report["otherConstraints"])
        self.assertEqual({"boundCache": 1}, report["valueSets"]["CADSR-VS"]["binding"])
        self.assertEqual({"total": 2, "bound": 2, "withValueSets": 1, "alsoUsingOtherSources": 1,
                          "withExcludedOperands": 1}, report["fieldsUsingLegacySources"])
        self.assertEqual({}, report["gaps"])

    def test_lookalikes_outside_a_schema_position_are_not_references(self):
        block = {"_valueConstraints": {"valueSets": [value_set()]}}
        report = inventory(("template", {
            **container(valueSets=field({}), _valueConstraints=field({}),
                        Defaulted=field({"defaultValue": {"valueSets": [value_set()]}}),
                        Shown=field({}, _ui={"inputType": "textfield", "valueSets": [value_set()]})),
            "valueSets": [value_set()], "_annotations": {"copied": block}}),
            ("template", container(_annotations={"type": "object", "properties": {"copied": block}})))
        self.assertEqual([0] * 5, [row["total"] for row in report["valueSets"].values()])
        self.assertEqual({}, report["fieldsUsingLegacySources"])
        self.assertEqual({}, report["gaps"])
        # Two whole blocks sit in annotations. They are pointed out for review, never counted as rules.
        self.assertEqual(2, report["valueSetsOutsideSchemaPositions"])
        self.assertEqual(0, report["otherLegacyReferencesOutsideSchemaPositions"])

    def test_every_kind_of_reference_outside_a_schema_position_is_pointed_out(self):
        copies = [{"_valueConstraints": rules} for rules in (
            {"classes": [{"source": "CADSR-VS"}]}, {"values": [operand("branch", "NLMVS")]},
            {"defaultValue": {"termUri": CADSR + "x"}}, {"ontologies": [{"acronym": "DOID"}]}, {"classes": [{}]})]
        report = inventory(("template", {**container(A=field({})), "_annotations": {"copies": copies}}))
        self.assertEqual(3, report["otherLegacyReferencesOutsideSchemaPositions"])
        self.assertEqual(0, report["valueSetsOutsideSchemaPositions"])
        self.assertEqual(({}, {}, {}), (report["otherConstraints"], report["residualReferences"], report["gaps"]))

    def test_residual_references_are_found_on_fields_with_no_legacy_source(self):
        ncit = {"ontologies": [{"acronym": "NCIT"}]}
        report = inventory(
            ("field", field({**ncit, "defaultValue": {"termUri": CADSR + "x", "rdfs:label": "secret"}})),
            ("field", field({**ncit, "actions": [
                {"action": "delete", "source": "CEDARVS", "termUri": "urn:x"},
                {"action": "delete", "sourceUri": "https://data.bioontology.org/ontologies/NLMVS", "termUri": "urn:x"},
                {"action": "delete", "source": "NCIT", "sourceUri": "template", "termUri": CADSR + "x"}]})),
            ("template", container(
                Grouped=field({"classes": [{"uri": CADSR + "x", "source": "NCIT", "type": "OntologyClass"}]}),
                Cached=bound({"values": [operand("class", "NCIT", termType="class", termIri=CADSR + "x")]}))),
            ("element", container("TemplateElement", Clean=field({**ncit, "defaultValue": {"termUri": "urn:n"}}))))
        self.assertEqual({"fields": 4, "defaults": 1, "actions": 3, "classes": 1, "permittedOperands.class": 1},
                         report["residualReferences"])
        self.assertEqual({"read": 2, "withOnlyResidualReferences": 2}, report["artifacts"]["field"])
        self.assertEqual({"read": 1, "withOnlyResidualReferences": 1}, report["artifacts"]["template"])
        self.assertEqual({"read": 1}, report["artifacts"]["element"])
        self.assertEqual({"CEDARVS": {"delete": 1}, "NLMVS": {"delete": 1}}, report["actions"])
        # They are named apart from the fields whose rules draw on a legacy source.
        self.assertEqual(({}, {}), (report["fieldsUsingLegacySources"], report["otherConstraints"]))

    def test_a_field_with_a_legacy_source_has_no_residual_references(self):
        report = inventory(("field", field({"valueSets": [value_set()], "defaultValue": {"termUri": CADSR + "x"},
                                            "actions": [{"action": "delete", "source": "CADSR-VS"}]})))
        self.assertEqual({}, report["residualReferences"])
        self.assertEqual({"read": 1, "withValueSets": 1}, report["artifacts"]["field"])

    def test_reserved_names_match_the_rest_audit(self):
        rest = load("legacy_value_sets_rest_audit", "artifacts/cedar_artifact_rest_audit.py")
        self.assertEqual(rest.RESERVED_CHILD_NAMES, legacy.RESERVED_CHILD_NAMES)


class DetailTest(unittest.TestCase):
    def test_term_count_states_are_separate_from_disagreement(self):
        entries = [value_set(numTerms=n) for n in (5, 5, 7, 0, None, "5", -1, True, 5.0)] + [value_set()]
        row = inventory(("field", field({"valueSets": entries})))["valueSets"]["CADSR-VS"]
        self.assertEqual({"positive": 3, "zero": 1, "invalid": 5, "absent": 1}, row["numTerms"])
        self.assertEqual({"distinct": 1, "withSeveralReferences": 1, "withDifferingNumTerms": 1,
                          "referencesToThose": 10, "differingWithoutCountingZero": 1,
                          "differingAmongStandaloneFields": 1, "notFullyCompared": 0,
                          "differingWithNoVersion": 1, "differingWithinOneExactPin": 0}, row["targets"])

    def test_absent_and_invalid_counts_never_make_a_disagreement(self):
        row = inventory(("field", field({"valueSets": [
            value_set(numTerms=5), value_set(), value_set(numTerms="9")]})))["valueSets"]["CADSR-VS"]
        self.assertEqual(0, row["targets"]["withDifferingNumTerms"])
        self.assertEqual(1, row["targets"]["notFullyCompared"])

    def test_agreement_and_single_references_are_fully_compared(self):
        row = inventory(("field", field({"valueSets": [
            value_set(numTerms=5), value_set(numTerms=5), value_set(uri=CADSR + "VD2v1")]})))["valueSets"]["CADSR-VS"]
        self.assertEqual(0, row["targets"]["notFullyCompared"])

    def test_disagreement_among_standalone_fields_is_told_from_embedded_copies(self):
        def rules(uri, count):
            return {"valueSets": [value_set(uri=uri, numTerms=count)]}
        targets = inventory(
            ("field", field(rules("urn:records", 3))), ("field", field(rules("urn:records", 4))),
            ("field", field(rules("urn:copies", 3))), ("template", container(A=field(rules("urn:copies", 4)))),
        )["valueSets"]["CADSR-VS"]["targets"]
        self.assertEqual((2, 1), (targets["withDifferingNumTerms"], targets["differingAmongStandaloneFields"]))

    def test_disagreement_is_scoped_to_provider_collection_and_uri(self):
        report = inventory(("field", field({"valueSets": [
            value_set(numTerms=1), value_set(numTerms=2, sourceSystem="elsewhere"),
            value_set("NLMVS", numTerms=3), value_set(numTerms=4, uri=CADSR + "VD2v1"),
            value_set(numTerms=1, sourceSystem=" BioPortal ")]})))["valueSets"]
        self.assertEqual(3, report["CADSR-VS"]["targets"]["distinct"])
        self.assertEqual(0, report["CADSR-VS"]["targets"]["withDifferingNumTerms"])

    def test_two_spellings_of_a_collection_are_one_provider(self):
        iri = "https://data.bioontology.org/ontologies/CEDARVS"
        targets = inventory(("field", field({"valueSets": [
            value_set("CEDARVS", numTerms=1), value_set(iri, numTerms=2)]})))["valueSets"]["CEDARVS"]["targets"]
        self.assertEqual((1, 1), (targets["distinct"], targets["withDifferingNumTerms"]))

    def test_zero_and_release_changes_are_distinguished_from_other_disagreement(self):
        targets = inventory(("field", field({"valueSets": [
            value_set(numTerms=0), value_set(numTerms=3),
            value_set(uri="urn:b", numTerms=3, version=PIN),
            value_set(uri="urn:b", numTerms=4, version={"id": "b" * 64})]})))["valueSets"]["CADSR-VS"]["targets"]
        self.assertEqual(2, targets["withDifferingNumTerms"])
        self.assertEqual(1, targets["differingWithoutCountingZero"])
        self.assertEqual(1, targets["differingWithNoVersion"])
        self.assertEqual(0, targets["differingWithinOneExactPin"])

    def test_only_an_exact_pin_establishes_the_same_release(self):
        entries = [value_set(uri=uri, numTerms=n, version=version)
                   for uri, version in [("urn:a", PIN), ("urn:b", "latest"), ("urn:c", {"asOf": "2021"})]
                   for n in (1, 2)]
        targets = inventory(("field", field({"valueSets": entries})))["valueSets"]["CADSR-VS"]["targets"]
        self.assertEqual(3, targets["withDifferingNumTerms"])
        self.assertEqual(0, targets["differingWithNoVersion"])
        self.assertEqual(1, targets["differingWithinOneExactPin"])

    def test_versions_and_missing_uris(self):
        versions = [None, "latest", "2024-01-01", PIN, {"id": "latest"}, {"declaredVersion": "1"}, 3]
        row = inventory(("field", field({"valueSets": [value_set(version=v) for v in versions]
                                         + [value_set(uri=" ")]})))["valueSets"]["CADSR-VS"]
        self.assertEqual({"absent": 2, "latest": 1, "selectorText": 1, "exactId": 1, "mappingWithoutExactId": 2,
                          "invalid": 1}, row["version"])
        self.assertEqual({"absentOrInvalid": 1}, row["uri"])

    def test_exclusions_actions_and_defaults(self):
        report = inventory(
            ("field", field({
                "valueSets": [value_set(exclusions=["urn:x", "urn:y"]), value_set("ZZVS", uri="urn:zz", exclusions=[])],
                "actions": [{"action": "delete", "source": "CADSR-VS", "termUri": "urn:x"},
                            {"action": "move", "to": 0, "source": "ZZVS", "termUri": "urn:y"},
                            {"action": "move", "to": 1, "sourceUri": CADSR + "VD1v1", "termUri": "urn:z"},
                            {"action": "secret-action", "source": "NCIT", "termUri": "urn:n"}],
                "defaultValue": {"termUri": "urn:x", "rdfs:label": "secret-label"}})),
            ("field", field({"valueSets": [value_set()], "defaultValue": "secret-default"})),
            ("field", field({"valueSets": [value_set()],
                             "defaultValue": {"termIri": "urn:x", "sourceAcronym": "CADSR-VS"}})),
            ("field", field({"valueSets": [value_set()]})),
            ("field", field({"ontologies": [{"acronym": "NCIT"}], "defaultValue": {"termUri": "urn:n"},
                             "actions": [{"action": "delete", "source": "NCIT", "termUri": "urn:n"}]})))
        self.assertEqual({"references": 1, "terms": 2}, report["valueSets"]["CADSR-VS"]["exclusions"])
        self.assertEqual({"CADSR-VS": {"delete": 1, "move": 1}, "other": {"move": 1},
                          "notAttributed": {"unrecognized": 1}}, report["actions"])
        self.assertEqual({"absent": 1, "otherShape": 1, "term": 2, "termNamingLegacySource": 1}, report["defaults"])
        self.assertEqual(1, report["fieldsUsingLegacySources"]["withActions"])

    def test_unreadable_shapes_are_gaps_rather_than_absences(self):
        report = inventory(
            ("field", b"{"), ("field", b"\xff"), ("field", []), ("field", {"properties": []}),
            ("template", container(A={"type": "array"}, B=bound(None), C={
                "type": "object", "_valueConstraintRef": {"id": "urn:v"}})),
            ("field", field({"valueSets": {}, "classes": ["urn:c"]})),
            ("field", field({"valueSets": [value_set(exclusions="urn:x", sourceSystem=4)]})),
            ("field", bound({"values": [{"type": "reference", "id": "urn:v", "version": "1.0.0"},
                                        {"type": "valueSet"}]})))
        self.assertEqual({
            "artifactsNotJson": 2, "artifactsNotObjects": 1, "propertiesNotObjects": 1, "childrenNotObjects": 1,
            "constraintsNotObjects": 1, "boundFieldsWithoutCachedRules": 1, "constraintListsNotArrays": 1,
            "constraintEntriesNotObjects": 1, "exclusionsNotArrays": 1, "sourceSystemsNotText": 1,
            "referencesWithoutResolvedRules": 1, "operandsOfUnknownType": 1}, report["gaps"])
        self.assertEqual({"read": 7, "withGaps": 7, "withValueSets": 1}, report["artifacts"]["field"])
        self.assertEqual({"read": 1, "withGaps": 1}, report["artifacts"]["template"])

    def test_an_unreadable_source_is_a_gap(self):
        report = inventory(("field", field({
            "valueSets": [value_set(["CADSR-VS"]), value_set(None)],
            "classes": [{"uri": "urn:c"}, {"uri": "urn:d", "source": 4}, {"uri": "urn:e", "source": "NCIT"}],
            "branches": [{"uri": "urn:b", "source": "NLM value sets (NLMVS)"}]})),
            ("field", bound({"values": [{"type": "branch", "termBaseIri": "urn:b"}]})))
        self.assertEqual({"sourcesNotStatedAsText": 4}, report["gaps"])
        self.assertEqual({"NLMVS": {"branches": 1}}, report["otherConstraints"])

    def test_an_empty_cache_is_a_gap_only_where_coded_rules_belong(self):
        literal = {"@type": {"oneOf": []}, "@value": {"type": ["string", "null"]}}
        reference = {"type": "reference", "id": "urn:v", "version": "1.0.0"}
        report = inventory(
            ("field", bound({"requiredValue": False, "classes": []})),
            ("field", bound({"requiredValue": False}, properties=literal)),
            ("field", bound({"values": [{**reference, "resolved": {"includeInactive": False}},
                                        {"type": "intersection"}]})))
        self.assertEqual({"boundFieldsWithoutCachedRules": 1, "referencesWithoutResolvedRules": 1,
                          "intersectionsWithoutOperands": 1}, report["gaps"])


def domain(key, state="MAPPED", codes=None, reason=None):
    """A domain as ImportPlan.DomainPlan.toJson writes it, without the keys the inventory ignores."""
    coded = codes is not None
    return {"key": key, "state": state, "kind": "CODED" if coded else None, "reasonCode": reason,
            "rules": {"datatype": "iri", "values": [{"type": "class", "termIri": f"urn:{n}"} for n in range(codes)]}
            if coded else None}


def cde(public_id, version="1", domain_key=None, reason=None, detail=None):
    """A CDE as ImportPlan.FieldPlan.toJson writes it, without the keys the inventory ignores."""
    return {"cdePublicId": public_id, "cdeVersion": version, "domainKey": domain_key, "reasonCode": reason,
            "reasonDetail": detail}


def refused_status(public_id, status, domain_key="100v1"):
    return cde(public_id, "1", domain_key, "unsupported-workflow-status",
               f"Workflow status {status} is not imported, as in the legacy importer.")


def import_plan(domains=(), cdes=()):
    return {"format": "cadsr-direct-plan/1", "domains": list(domains), "fields": list(cdes)}


def cde_field(identifier, domain_key="100v1", version="1.0.0", **extra):
    return field({"valueSets": [value_set(uri=f"{CADSR}VD{domain_key}", **extra)]},
                 **{"schema:identifier": identifier, "pav:version": version})


def inventory_with(plan, *artifacts):
    result = legacy.Inventory(legacy.Plan(plan))
    for number, (kind, document) in enumerate(artifacts):
        result.add(kind, json.dumps(document), f"urn:artifact-{number}")
    return result


class PlanTest(unittest.TestCase):
    def outcomes(self, plan, *fields):
        report = inventory_with(plan, *(("field", node) for node in fields)).report()["cadsrPlan"]
        return report["referencesByCdeOutcomeAndDomainState"]

    def test_a_retired_cde_is_told_apart_from_a_failed_mapping_and_from_missing_evidence(self):
        plan = import_plan(
            [domain("100v1", codes=2), domain("200v1", "UNSUPPORTED", reason="external-enumeration-unresolved")],
            [cde("1", domain_key="100v1"), refused_status("2", "RETIRED ARCHIVED"),
             refused_status("3", "RETIRED PHASED OUT", "200v1"), refused_status("4", "DRAFT NEW"),
             refused_status("5", "null"),
             cde("6", "1", "200v1", "domain-not-published:external-enumeration-unresolved", "Value domain 200v1"),
             cde("7", "1", "100v1", "conflicting-cde-records", "Records of this CDE version differ.")])
        self.assertEqual({
            "planned": {"mapped": 1},
            # Retirement comes first in the plan, so the unsupported domain shows only in the domain state.
            "retired": {"mapped": 1, "unsupported": 1},
            "otherWorkflowStatus": {"mapped": 1},
            "workflowStatusNotStated": {"mapped": 1},
            "domainNotPublished": {"unsupported": 1},
            "otherException": {"mapped": 1},
            "notInPlan": {"mapped": 1, "notInPlan": 1},
            "notStatedByField": {"mapped": 1},
        }, self.outcomes(plan, cde_field("1"), cde_field("2"), cde_field("3", "200v1"), cde_field("4"),
                         cde_field("5"), cde_field("6", "200v1"), cde_field("7"), cde_field("8"),
                         cde_field("8", "900v1"), cde_field(None)))

    def test_an_unfamiliar_status_sentence_states_no_status(self):
        plan = import_plan([domain("100v1", codes=1)],
                           [cde("1", "1", "100v1", "unsupported-workflow-status", "The CDE is RETIRED.")])
        self.assertEqual({"workflowStatusNotStated": {"mapped": 1}}, self.outcomes(plan, cde_field("1")))

    def test_cde_versions_are_padded_as_the_importer_pads_them(self):
        plan = import_plan([domain("100v1", codes=1)], [
            cde("1", "3", "100v1"), cde("2", "2.31", "100v1"), cde("3", "1", "100v1"), cde("3", "1.0", "100v1")])
        self.assertEqual({"planned": {"mapped": 2}, "severalInPlan": {"mapped": 1}, "notInPlan": {"mapped": 1}},
                         self.outcomes(plan, cde_field("1", version="3.0.0"), cde_field("2", version="2.31.0"),
                                       cde_field("3"), cde_field("1", version="3.0.1")))

    def test_a_domain_is_found_by_its_exact_public_id_and_version(self):
        plan = import_plan([domain("100v1", codes=1), domain("100v2.1", "CONFLICT", codes=1, reason="r"),
                            domain("300v1", "BLOCKED", reason="r")])
        uris = [CADSR + "VD100v1", CADSR + "VD100v2.1", CADSR + "VD300v1", CADSR + "VD100v1.0", CADSR + "VD100",
                CADSR + "ad5886076616ec6c35558648aca5abf942d6147a", "https://example.org/VD100v1"]
        report = inventory_with(plan, ("field", field({"valueSets": [value_set(uri=uri) for uri in uris]}))).report()
        self.assertEqual({"mapped": 1, "conflict": 1, "blocked": 1, "notInPlan": 1, "notADomainIri": 3},
                         report["cadsrPlan"]["targetsByDomainState"])

    def test_stored_counts_are_compared_with_the_plan_and_none_is_chosen(self):
        plan = import_plan([domain("1v1", codes=3), domain("2v1", codes=3), domain("3v1", codes=3),
                            domain("4v1", codes=3), domain("5v1", codes=3), domain("6v1"),
                            domain("7v1", "CONFLICT", codes=3, reason="conflicting-domain-records")])
        stored = {"1v1": (3, 4), "2v1": (4, 5), "3v1": (3, 3), "4v1": (2,), "5v1": (None,), "6v1": (1, 2), "7v1": (3,)}
        result = inventory_with(plan, *(("field", cde_field(None, key, numTerms=count))
                                        for key, counts in stored.items() for count in counts))
        self.assertEqual({
            "differing": {"planCountStored": 1, "planCountNotStored": 1, "noPlanCount": 1},
            "notDiffering": {"planCountStored": 1, "planCountNotStored": 1, "noStoredCount": 1, "noPlanCount": 1},
        }, result.report()["cadsrPlan"]["targetsByNumTerms"])

    def test_a_cde_whose_domain_is_not_the_one_the_field_uses_is_reported(self):
        plan = import_plan([domain("100v1", codes=1), domain("100v2", codes=1)], [cde("1", "1", "100v2")])
        result = inventory_with(plan, ("field", cde_field("1")))
        self.assertEqual(1, result.report()["cadsrPlan"]["referencesWhereTheCdeUsesAnotherDomain"])
        [row] = result.review()["planExceptions"]
        self.assertEqual(("100v1", "100v2"), (row["domain"], row["cdePlan"]["domain"]))

    def test_other_collections_are_not_looked_up(self):
        node = field({"valueSets": [value_set("NLMVS", uri=CADSR + "VD100v1")]})
        report = inventory_with(import_plan([domain("100v1", codes=1)]), ("field", node)).report()["cadsrPlan"]
        self.assertEqual({}, report["targetsByDomainState"])
        self.assertEqual({}, report["referencesByCdeOutcomeAndDomainState"])

    def test_the_importer_still_writes_what_the_plan_reader_expects(self):
        source = OPS.parents[1] / "cedar-cadsr-tools/src/main/java/org/metadatacenter/cadsr/ingestor/direct/plan"
        if not source.is_dir():
            self.skipTest("needs cedar-cadsr-tools beside cedar-development")
        self.assertIn(f'FORMAT = "{legacy.PLAN_FORMAT}"', (source / "ImportPlan.java").read_text())
        planner = (source / "Planner.java").read_text()
        for text in ('"unsupported-workflow-status", "Workflow status " + cde.workflowStatus()',
                     '" is not imported, as in the legacy importer."', '"domain-not-published:" + reason'):
            self.assertIn(text, planner)


class ReviewTest(unittest.TestCase):
    def test_every_gap_has_a_location_that_resolves_in_the_document(self):
        reference = {"type": "reference", "id": "urn:v", "version": "1.0.0"}
        document = container(**{
            "a/b~c": many(field({"valueSets": [value_set(), "x"], "classes": {}})),
            "Broken": many(None), "Bound": bound(None), "Uncached": {"_valueConstraintRef": {"id": "urn:v"}},
            "Nested": {"properties": []},
            "Composed": bound({"values": [{"type": "intersection", "of": [
                {**reference, "resolved": {"valueSets": [value_set(exclusions="x", sourceSystem=4)]}}, reference]},
                {"type": "valueSet"}]})})
        result = legacy.Inventory()
        result.add("template", json.dumps(document), "urn:t")
        result.add("field", b"{", "urn:f")
        rows = result.review()["unreadablePositions"]
        self.assertEqual({
            ("artifactsNotJson", ""),
            ("constraintEntriesNotObjects", "/properties/a~1b~0c/items/_valueConstraints/valueSets/1"),
            ("constraintListsNotArrays", "/properties/a~1b~0c/items/_valueConstraints/classes"),
            ("childrenNotObjects", "/properties/Broken/items"),
            ("constraintsNotObjects", "/properties/Bound/_valueConstraints"),
            ("boundFieldsWithoutCachedRules", "/properties/Uncached"),
            ("propertiesNotObjects", "/properties/Nested/properties"),
            ("exclusionsNotArrays",
             "/properties/Composed/_valueConstraints/values/0/of/0/resolved/valueSets/0/exclusions"),
            ("sourceSystemsNotText",
             "/properties/Composed/_valueConstraints/values/0/of/0/resolved/valueSets/0/sourceSystem"),
            ("referencesWithoutResolvedRules", "/properties/Composed/_valueConstraints/values/0/of/1"),
            ("operandsOfUnknownType", "/properties/Composed/_valueConstraints/values/1"),
        }, {(row["gap"], row["pointer"]) for row in rows})
        self.assertEqual(sum(result.report()["gaps"].values()), len(rows))
        for row in rows:
            if row["id"] == "urn:t":
                node = document
                for key in row["pointer"].split("/")[1:]:
                    key = key.replace("~1", "/").replace("~0", "~")
                    node = node[int(key) if isinstance(node, list) else key]

    def test_value_sets_outside_a_schema_position_are_located(self):
        block = {"_valueConstraints": {"valueSets": [value_set()]}}
        result = legacy.Inventory()
        result.add("template", json.dumps({**container(A=field({"valueSets": [value_set()]})),
                                           "_annotations": {"copied": [block]}}), "urn:t")
        self.assertEqual([{"type": "template", "id": "urn:t", "pointer": "/_annotations/copied/0/_valueConstraints"}],
                         result.review()["valueSetsOutsideSchemaPositions"])

    def test_differing_counts_list_every_reference_with_its_count_and_release(self):
        plan = import_plan([domain("100v1", codes=4)])
        result = inventory_with(plan, ("field", cde_field("1", numTerms=4)), ("field", cde_field("2", numTerms=3)),
                                ("field", cde_field("3", version="2.0.0")),
                                ("field", cde_field("4", "200v1", numTerms=1)))
        [row] = result.review()["differingNumTerms"]
        self.assertEqual(([3, 4], "100v1", 4), (row["numTerms"], row["domain"], row["domainPlan"]["numTerms"]))
        self.assertEqual([("urn:artifact-0", 4), ("urn:artifact-1", 3), ("urn:artifact-2", None)],
                         [(entry["id"], entry.get("numTerms")) for entry in row["references"]])
        self.assertEqual({"/_valueConstraints/valueSets/0"}, {entry["pointer"] for entry in row["references"]})

    def test_a_plan_exception_carries_the_words_of_the_plan(self):
        plan = import_plan([domain("100v1", codes=1)], [cde("1", domain_key="100v1"),
                                                        refused_status("2", "RETIRED ARCHIVED")])
        [row] = inventory_with(plan, ("field", cde_field("1")), ("field", cde_field("2"))).review()["planExceptions"]
        self.assertEqual("urn:artifact-1", row["id"])
        self.assertEqual({"outcome": "retired", "reasonCode": "unsupported-workflow-status", "domain": "100v1",
                          "workflowStatus": "RETIRED ARCHIVED"}, row["cdePlan"])

    def test_the_order_of_the_archive_changes_nothing(self):
        plan = import_plan([domain("100v1", codes=4), domain("200v1", "UNSUPPORTED", reason="r")],
                           [refused_status("1", "RETIRED ARCHIVED"), cde("2", domain_key="200v1")])
        artifacts = [("urn:a", cde_field("1", numTerms=4)), ("urn:b", cde_field("2", "200v1", numTerms=1)),
                     ("urn:c", cde_field("3", numTerms=3)), ("urn:d", cde_field("4", "200v1", numTerms=2)),
                     ("urn:e", field({"valueSets": ["x"]})), ("urn:f", field({"classes": {}}))]
        written = []
        for order in (artifacts, artifacts[::-1]):
            result = legacy.Inventory(legacy.Plan(plan))
            for identifier, document in order:
                result.add("field", json.dumps(document), identifier)
            written.append(json.dumps([result.report(), result.review()]))
        self.assertEqual(written[0], written[1])


class CommandTest(unittest.TestCase):
    def run_main(self, snapshot, *options):
        out, err = io.StringIO(), io.StringIO()
        patched = mock.patch.object(legacy, "open_snapshot", side_effect=snapshot if isinstance(snapshot, Exception)
                                    else None, return_value=snapshot)
        with patched, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = legacy.main(["archive.tar.zst", *map(str, options)])
        return code, out.getvalue(), err.getvalue()

    def test_the_report_changes_only_when_a_plan_is_given(self):
        snapshot = FakeSnapshot([("field", cde_field("2"))])
        with tempfile.TemporaryDirectory() as directory:
            plan = Path(directory, "plan.json")
            plan.write_text(json.dumps(import_plan([domain("100v1", codes=1)],
                                                   [refused_status("2", "RETIRED ARCHIVED")])))
            code, alone, _ = self.run_main(snapshot)
            planned_code, planned, _ = self.run_main(snapshot, "--plan", plan)
        # A finding from the plan is no gap in the snapshot.
        self.assertEqual((0, 0), (code, planned_code))
        added = json.loads(planned)
        self.assertEqual({"retired": {"mapped": 1}}, added.pop("cadsrPlan")["referencesByCdeOutcomeAndDomainState"])
        self.assertEqual(json.loads(alone), added)
        self.assertNotIn("RETIRED", planned)

    def test_an_unusable_plan_fails_and_discloses_only_the_error_type(self):
        good = import_plan([domain("100v1", codes=1)])
        cases = {"not json": "{secret", "another format": json.dumps({**good, "format": "secret/2"}),
                 "unknown state": json.dumps(import_plan([domain("100v1", "secret")])),
                 "repeated domain": json.dumps(import_plan([domain("100v1"), domain("100v1")])),
                 "no fields": json.dumps({"format": good["format"], "domains": []}), "a list": "[]"}
        for name, text in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as directory:
                plan = Path(directory, "plan.json")
                plan.write_text(text)
                code, out, err = self.run_main(FakeSnapshot([]), "--plan", plan)
                self.assertEqual((2, ""), (code, out))
                self.assertIn("The plan could not be read", err)
                self.assertNotIn("secret", err)

    def test_the_review_is_private_complete_and_never_overwrites(self):
        snapshot = FakeSnapshot([("field", field({"valueSets": "x"}))])
        read = {"type": "field", "id": "urn:secret-artifact", "status": 200}
        refused = {"type": "field", "id": "urn:refused", "status": 403, "error": "refused"}
        never = {"type": "template", "id": "urn:never", "status": None}
        lost = {"type": "element", "id": "urn:lost", "status": 200, "member": "element/a.json"}
        index = [read, refused, never, lost, {"type": "field", "id": "urn:gone", "status": 404},
                 {"type": "instance", "id": "urn:instance", "status": 403}]
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(snapshot, "header", return_value=(snapshot.manifest, index)):
            path = Path(directory, "review.json")
            code, out, _ = self.run_main(snapshot, "--review", path)
            review = json.loads(path.read_text())
            self.assertEqual(1, code)
            self.assertNotIn("urn:", out)
            self.assertEqual(0o600, path.stat().st_mode & 0o777)
            self.assertEqual({("urn:refused", 403), ("urn:never", None), ("urn:lost", 200)},
                             {(row["id"], row["status"]) for row in review["unreadArtifacts"]})
            self.assertEqual("/_valueConstraints/valueSets", review["unreadablePositions"][0]["pointer"])
            self.assertNotIn("planExceptions", review)
            before = path.read_bytes()
            with self.assertRaises(SystemExit) as stopped:
                self.run_main(snapshot, "--review", path)
            self.assertEqual(2, stopped.exception.code)
            self.assertEqual(before, path.read_bytes())
            missing = Path(directory, "secret-directory", "review.json")
            code, out, err = self.run_main(snapshot, "--review", missing)
            self.assertEqual(2, code)
            self.assertIn('"complete"', out)
            self.assertNotIn("secret", err)

    def test_a_complete_snapshot_succeeds(self):
        code, out, _ = self.run_main(FakeSnapshot([("field", field({"valueSets": [value_set()]}))]))
        self.assertEqual(0, code)
        self.assertTrue(json.loads(out)["complete"])

    def test_an_artifact_no_longer_stored_is_reported_without_a_gap(self):
        counts = {kind: {"enumerated": 0} for kind in legacy.KINDS}
        counts["field"] = {"enumerated": 4, "served": 1, "status404": 2, "status410": 1}
        code, out, _ = self.run_main(FakeSnapshot([("field", field({}))], counts))
        self.assertEqual(0, code)
        row = json.loads(out)["coverage"]["field"]
        self.assertEqual((3, 2, 1), (row["noLongerStored"], row["answered404"], row["answered410"]))

    def test_missing_evidence_fails(self):
        artifact = [("field", field({}))]
        empty = {"template": {}, "element": {}}
        cases = {
            "refused": FakeSnapshot(artifact, {**empty, "field": {"enumerated": 2, "served": 1, "status403": 1}}),
            "unread": FakeSnapshot(artifact, {**empty, "field": {"enumerated": 2, "served": 1, "unread": 1}}),
            "body missing": FakeSnapshot(artifact, {**empty, "field": {"enumerated": 2, "served": 2}}),
            "sample": FakeSnapshot(artifact, enumeration={k: {"limit": 1} for k in legacy.KINDS}),
            "kind not listed": FakeSnapshot(artifact, enumeration={"field": {"limit": None}}),
            "unreadable shape": FakeSnapshot([("field", field({"valueSets": "x"}))]),
        }
        for name, snapshot in cases.items():
            with self.subTest(name):
                code, out, _ = self.run_main(snapshot)
                self.assertEqual(1, code)
                self.assertFalse(json.loads(out)["complete"])

    def test_nothing_from_the_data_is_printed(self):
        secret = field({
            "valueSets": [value_set("secret-collection", uri="urn:secret-uri", numTerms=987654,
                                    version={"id": "c" * 64}, sourceSystem="secret-system"),
                          value_set(uri=CADSR + "secret-domain", version="secret-version")],
            "classes": [{"uri": "urn:secret-class", "source": "secret-source", "type": "Value",
                         "prefLabel": "secret-label"}],
            "actions": [{"action": "secret-action", "source": "secret-source", "termUri": "urn:secret-term"}],
            "defaultValue": {"termUri": "urn:secret-default"}}, **{"schema:name": "secret-field"})
        plan = import_plan([domain("100v1", "UNSUPPORTED", reason="secret-reason")],
                           [cde("1", "1", "100v1", "secret-reason", "secret-detail")])
        snapshot = FakeSnapshot([("template", container(**{"secret-child": secret, "Cde": cde_field("1")}))])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "plan.json")
            path.write_text(json.dumps(plan))
            for options in ((), ("--plan", path)):
                _, out, err = self.run_main(snapshot, *options)
                for text in ("secret", "urn:", "://", "987654", "c" * 64, "100v1"):
                    self.assertNotIn(text, out + err)

    def test_an_error_discloses_only_its_type(self):
        code, out, err = self.run_main(ValueError("template-fields/secret-id is not in the index"))
        self.assertEqual((2, ""), (code, out))
        self.assertIn("ValueError", err)
        self.assertNotIn("secret", err)

    @unittest.skipUnless(shutil.which("zstd"), "needs the zstd command")
    def test_the_command_reads_an_archive_and_writes_nothing(self):
        body = json.dumps(field({"valueSets": [value_set(numTerms=2)]})).encode()
        entry = {"type": "field", "id": "urn:secret-artifact", "status": 200, "member": "field/a.json"}
        manifest = FakeSnapshot([("field", {})]).manifest
        with tempfile.TemporaryDirectory() as directory:
            plain, archive = Path(directory, "a.tar"), Path(directory, "a.tar.zst")
            with tarfile.open(plain, "w") as tar:
                for name, data in (("manifest.json", json.dumps(manifest).encode()),
                                   ("index.jsonl", json.dumps(entry).encode() + b"\n"), ("field/a.json", body)):
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
            subprocess.run(["zstd", "-q", str(plain), "-o", str(archive)], check=True)
            before = {path.name: path.read_bytes() for path in Path(directory).iterdir()}
            result = subprocess.run([sys.executable, str(OPS / "terminology/cedar_legacy_value_sets.py"), str(archive)],
                                    capture_output=True, text=True)
            after = {path.name: path.read_bytes() for path in Path(directory).iterdir()}
        self.assertEqual((0, ""), (result.returncode, result.stderr))
        self.assertEqual(1, json.loads(result.stdout)["valueSets"]["CADSR-VS"]["total"])
        self.assertNotIn("secret", result.stdout)
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
