import copy
import json
import tempfile
import unittest
from pathlib import Path

import apply_organism_terms as live
import migrate_organism_terms as m

RELEASES = {m.TAX: "1" * 64, "NCIT": "2" * 64, "STY": "3" * 64}


def field(**parts):
    return {"_ui": {"inputType": "textfield"}, "_valueConstraints": parts}


def module(acronym):
    return {"acronym": acronym, "uri": "http://data.bioontology.org/ontologies/" + acronym, "numTerms": 100}


class OrganismConversion(unittest.TestCase):
    def test_mixed_aliases_and_repeated_answers(self):
        old = m.OLD + "9606"
        ncit = m.ORGANISM.replace("C14250", "C14225")
        pig = {"type": "OntologyClass", "uri": m.OBO + "9823", "source": "MHCRO"}
        f = field(ontologies=[module(m.GNA), module(m.ORG)], classes=[pig], requiredValue=True,
                  defaultValue={"termUri": old, "rdfs:label": "Human"})
        path = ("samples", "organism")
        template = {"@id": "template", "properties": {"samples": {"items": {
            "_ui": {}, "properties": {"organism": {"items": f}}}}}}
        changed, scopes = m.convert_schema(template, RELEASES, {})
        self.assertEqual([path], changed)
        rule = f["_valueConstraints"]
        self.assertEqual([m.OBO + "7776", m.ORGANISM], [b["uri"] for b in rule["branches"]])
        self.assertEqual([RELEASES[m.TAX], RELEASES["NCIT"]], [b["version"]["id"] for b in rule["branches"]])
        self.assertTrue(all(b["operator"] == "is-a" and b["maxDepth"] == 0 for b in rule["branches"]))
        self.assertTrue(rule["requiredValue"])
        self.assertEqual([pig], rule["classes"])
        self.assertEqual({"termUri": m.OBO + "9606", "rdfs:label": "Human"}, rule["defaultValue"])
        self.assertEqual([], m.convert_schema(template, RELEASES, {})[0])
        answer = {"@id": "record", "samples": [{"organism": [{"@id": ncit}, {"@id": None}]},
                  {"organism": [{"@id": old, "@type": old}, {"@id": old, "rdfs:label": "H. sapiens"}]}],
                  "link": {"@id": old}}
        self.assertEqual([("samples", 1, "organism", i, "@id") for i in (0, 1)], m.convert_instance(answer, scopes))
        self.assertEqual({"@id": old}, answer["link"])
        self.assertEqual(ncit, answer["samples"][0]["organism"][0]["@id"])
        self.assertEqual({"@id": m.OBO + "9606", "@type": old}, answer["samples"][1]["organism"][0])
        self.assertEqual([], m.convert_instance(answer, scopes))

    def test_narrower_branches_and_viroids(self):
        for code in ["40674", "9443"]:
            rule, _ = m.migrate_rule({"branches": [{"acronym": m.GNA, "name": "label", "uri": m.OLD+code}]}, RELEASES)
            self.assertEqual([m.tax_branch(code, "label", RELEASES)], rule["branches"])
        rule, _ = m.migrate_rule({"branches": [{"acronym": m.TAX, "uri": m.OLD+"12884"}]}, RELEASES)
        self.assertEqual([m.OBO+x for x in ["185751", "185752", "265963"]], [b["uri"] for b in rule["branches"]])
        with self.assertRaises(m.Review):
            m.taxon(m.OLD+"12884")

    def test_semantic_identity_requires_review_at_the_exact_path(self):
        original = {"@id": "T", "properties": {"x": field(branches=[{"uri": m.SEMANTIC, "acronym": m.TAX}])}}
        with self.assertRaises(m.Review):
            m.convert_schema(copy.deepcopy(original), RELEASES, {("other", ("x",)): "cellular"})
        for choice, uri in [("cellular", m.OBO+"131567"), ("organism-types", m.SEMANTIC)]:
            _, scopes = m.convert_schema(copy.deepcopy(original), RELEASES, {("T", ("x",)): choice})
            self.assertEqual(uri, scopes[("x",)][1]["branches"][0]["uri"])
        rule, target = m.migrate_rule({"classes": [{"uri": m.SEMANTIC, "source": m.TAX, "type": "OntologyClass"}]}, RELEASES)
        self.assertFalse(target)
        self.assertEqual("STY", rule["classes"][0]["source"])
        self.assertEqual(m.SEMANTIC, rule["classes"][0]["uri"])

    def test_numeric_operands_actions_and_other_authorities(self):
        choice = dict(type="OntologyClass", source=m.TAX, uri=m.OLD+"9606")
        independent = dict(choice, type="Value", uri=m.OLD+"42")
        action = dict(action="move", type="OntologyClass", source=m.TAX, sourceUri=m.OLD+"1",
                      termUri=m.OLD+"9606", to=3)
        branch = dict(acronym=m.TAX, sourceSystem="other", uri=m.OLD+"123")
        rule, _ = m.migrate_rule(dict(branches=[branch], classes=[choice, independent], actions=[action]), RELEASES)
        self.assertEqual([branch], rule["branches"])
        self.assertEqual([dict(choice, uri=m.OBO+"9606"), independent], rule["classes"])
        self.assertEqual([dict(action, termUri=m.OBO+"9606", sourceUri=m.OBO+"1")], rule["actions"])
        with self.assertRaises(m.Review):
            m.scoped_taxon(independent["uri"], rule)

    def test_refuse_unreviewed_or_bound_replacements(self):
        for b in [dict(acronym=m.ORG, uri=m.ORGANISM, maxDepth=1),
                  dict(acronym=m.GNA, uri=m.OLD+"9443", operator="descendant-of"),
                  dict(acronym=m.GNA, uri=m.OLD+"999"),
                  dict(acronym=m.TAX, uri=m.OLD+"1", version={"id": "old"}),
                  dict(acronym=m.TAX, uri=m.OLD+"01")]:
            with self.subTest(b=b), self.assertRaises(m.Review):
                m.migrate_rule({"branches": [b]}, RELEASES)
        bound = dict(field(ontologies=[module(m.GNA)]), **{"@id": "field", "_valueConstraintRef": {}})
        with self.assertRaises(m.Review):
            m.convert_schema(bound, RELEASES, {})

    def test_whole_ontology_still_scopes_records_and_rollback_is_guarded(self):
        class Archive:
            path = Path("archive.tar.zst")

            def header(self):
                return {"server": "http://127.0.0.1:9007"}, [{"status": 200}] * 2

            def artifacts(self):
                docs = [("template", {"@id": "t", "properties": {"x": field(ontologies=[module(m.TAX)])}}),
                        ("instance", {"@id": "i", "schema:isBasedOn": "t", "x": {"@id": m.OLD+"1"}})]
                for kind, doc in docs:
                    raw = json.dumps(doc, indent=2).encode()
                    yield dict(id=doc["@id"], type=kind, sha256=m.sha(raw)), raw

        with tempfile.TemporaryDirectory() as tmp:
            for case in ["clean", "changed"]:
                work = Path(tmp)/case
                counts = m.plan(Archive(), dict(releases=RELEASES, decisions=[]), work)
                self.assertEqual(1, counts["answers"])
                if case == "clean":
                    self.assertEqual({"applied": 1, "restored": 1, "compared": 2}, m.rehearse(work))
                else:
                    (work/"candidate"/(m.sha(b"i")+".json")).write_bytes(b"{}")
                    with self.assertRaises(m.Review):
                        m.rehearse(work)


class ConditionalWrites(unittest.TestCase):
    class Client:
        server = "http://127.0.0.1:9007"

        def __init__(self, stored):
            self.stored = stored
            self.calls = []

        def get_with_etag(self, path):
            return copy.deepcopy(self.stored[path]), '"etag"'

        def put_verbatim(self, path, value, etag):
            if etag != '"etag"':
                raise AssertionError("missing If-Match")
            self.calls.append(path)
            self.stored[path] = copy.deepcopy(value)

        def get_json(self, path):
            return {}

    class Archive:
        path = Path("archive.tar.zst")

        def header(self):
            return {"server": ConditionalWrites.Client.server}, [{"status": 200}] * 2

        def artifacts(self):
            t = {"@id": "t", "properties": {"x": field(ontologies=[module(m.GNA)])}}
            i = {"@id": "i", "schema:isBasedOn": "t", "x": {"@id": m.OLD+"9606"}}
            for kind, doc in [("template", t), ("instance", i)]:
                raw = json.dumps(doc, indent=2).encode()
                yield dict(id=doc["@id"], type=kind, sha256=m.sha(raw)), raw

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)/"plan"
        m.plan(self.Archive(), dict(releases=RELEASES, decisions=[]), self.work)
        self.before = {live.writes.rest.typed_artifact_path(ref): doc for ref, doc, _ in live.documents(self.work)}
        self.client = self.Client(copy.deepcopy(self.before))

    def execute(self, **kwargs):
        return live.execute(self.work, self.client, lambda ref, doc: (True, ""), **kwargs)

    def test_report_apply_retry_reverse_and_retry(self):
        self.assertEqual(2, self.execute()["wouldWrite"])
        self.assertFalse(self.client.calls)
        self.assertEqual(2, self.execute(apply=True)["written"])
        self.assertEqual(2, self.execute(apply=True)["alreadyAtTarget"])
        self.assertEqual(2, self.execute(restore=True, apply=True)["restored"])
        self.assertEqual(2, self.execute(restore=True, apply=True)["alreadyAtTarget"])
        self.assertEqual(self.client.calls, list(self.before) + list(reversed(self.before)))
        self.assertEqual(self.client.stored, self.before)

    def test_wrong_server_or_stale_instance_stops_before_template_write(self):
        self.client.server = "https://resource.example.org"
        with self.assertRaises(m.Review):
            self.execute(apply=True)
        self.client.server = self.Client.server
        self.client.stored["/template-instances/i"]["changed"] = True
        with self.assertRaises(m.Review):
            self.execute(apply=True)
        self.assertFalse(self.client.calls)

    def test_untracked_conversion_cannot_be_rolled_back(self):
        self.client.stored = {live.writes.rest.typed_artifact_path(ref): doc
                              for ref, _, doc in live.documents(self.work)}
        with self.assertRaises(m.Review):
            self.execute(apply=True, restore=True)
        self.assertFalse(self.client.calls)

    def test_tampered_candidate_and_failed_validation_stop_before_writes(self):
        with self.assertRaises(m.Review):
            live.execute(self.work, self.client, lambda ref, doc: (False, "invalid"), apply=True)
        (self.work/"candidate"/(m.sha(b"i")+".json")).write_bytes(b"{}")
        with self.assertRaises(m.Review):
            self.execute(apply=True)
        self.assertFalse(self.client.calls)


if __name__ == "__main__":
    unittest.main()
