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
                          "differingWithNoVersion": 1, "differingWithinOneExactPin": 0}, row["targets"])

    def test_absent_and_invalid_counts_never_make_a_disagreement(self):
        row = inventory(("field", field({"valueSets": [
            value_set(numTerms=5), value_set(), value_set(numTerms="9")]})))["valueSets"]["CADSR-VS"]
        self.assertEqual(0, row["targets"]["withDifferingNumTerms"])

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


class CommandTest(unittest.TestCase):
    def run_main(self, snapshot):
        out, err = io.StringIO(), io.StringIO()
        patched = mock.patch.object(legacy, "open_snapshot", side_effect=snapshot if isinstance(snapshot, Exception)
                                    else None, return_value=snapshot)
        with patched, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = legacy.main(["archive.tar.zst"])
        return code, out.getvalue(), err.getvalue()

    def test_a_complete_snapshot_succeeds(self):
        code, out, _ = self.run_main(FakeSnapshot([("field", field({"valueSets": [value_set()]}))]))
        self.assertEqual(0, code)
        self.assertTrue(json.loads(out)["complete"])

    def test_an_artifact_no_longer_stored_is_reported_without_a_gap(self):
        counts = {kind: {"enumerated": 0} for kind in legacy.KINDS}
        counts["field"] = {"enumerated": 2, "served": 1, "status404": 1}
        code, out, _ = self.run_main(FakeSnapshot([("field", field({}))], counts))
        self.assertEqual(0, code)
        self.assertEqual(1, json.loads(out)["coverage"]["field"]["noLongerStored"])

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
        _, out, err = self.run_main(FakeSnapshot([("template", container(**{"secret-child": secret}))]))
        for text in ("secret", "urn:", "://", "987654", "c" * 64):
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
