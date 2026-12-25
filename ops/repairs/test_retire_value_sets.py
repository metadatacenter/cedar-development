import copy
import json
import tempfile
import unittest
from pathlib import Path

import retire_value_sets as r

VS = "https://cadsr.nci.nih.gov/metadata/CADSR-VS/"
NEW = "https://repo.metadatacenter.org/cadsr/value-domains/10/codes/"
OLD_FIELD = "https://repo.metadatacenter.org/template-fields/legacy"
NEW_FIELD = "https://repo.metadatacenter.org/template-fields/new"


def published(codes, constraint="https://repo.metadatacenter.org/value-constraints/ten"):
    rules = {"datatype": "iri", "values": [
        {"type": "class", "sourceAcronym": "LOCAL", "termIri": NEW + code, "termType": "value", "termLabel": code}
        for code in codes]}
    return {"id": constraint, "version": "1.0.0", "name": "Status (10v1)", "rules": rules,
            "values": [{"iri": NEW + code, "label": code, "source": "LOCAL", "code": code, "legacyIds": []}
                       for code in codes]}


def member(identifier, code, iri=None):
    return {"id": identifier, "iri": iri or VS + identifier, "label": code.upper(), "code": code, "source": "CADSR-VS"}


def catalogue(codes=("yes", "no", "maybe"), listed=("yes", "no", "maybe")):
    new_field = field(NEW_FIELD)
    new_field.update({"_valueConstraints": {**r.snapshot(published(codes)["rules"]), "requiredValue": False},
                      "_valueConstraintRef": {"id": published(codes)["id"], "version": "1.0.0"},
                      "schema:schemaVersion": "1.7.0", "schema:identifier": "1", "schema:name": "NCI wording"})
    return {"legacyFields": {OLD_FIELD: {"identifier": "1", "version": "1"}},
            "cdes": {"1": {"1": {"field": new_field, "domainId": "10", "domainVersion": "1",
                                 "domainName": "Status (10v1)"}}},
            "domains": {"10": {"1": published(codes)}},
            "sets": {"VD10v1": {"empty": False, "values": [member(f"hash-{code}", code) for code in listed]},
                     "VD99v1": {"empty": False, "values": [member("hash-a", "a"), member("hash-b", "b")]},
                     "hollow": {"empty": True, "values": []}}}


def shared_code():
    """A legacy set in which one code stands for two answers, of which NCI publishes one."""
    known = catalogue()
    known["sets"]["VD10v1"]["values"].append({**member("hash-second", "no"), "label": "Second meaning"})
    return known


def field(iri="https://repo.metadatacenter.org/template-fields/own", sets=(), **stated):
    return {"@id": iri, "@type": r.FIELD, "title": "t", "description": "d", "_ui": {"inputType": "textfield"},
            "schema:name": "Status", "schema:description": "Author wording", "schema:schemaVersion": "1.6.0",
            "_valueConstraints": {"requiredValue": False, "ontologies": [], "classes": [], "branches": [],
                                  "valueSets": [{"uri": VS + name, "name": f"Set {name}", "vsCollection": "CADSR-VS"}
                                                for name in sets], **stated}}


def delete(identifier, source="VD10v1"):
    return {"action": "delete", "termUri": VS + identifier, "sourceUri": VS + source, "type": "Value"}


def epa(**stated):
    return {"uri": "https://metadatacenter.org/terminology/value-sets/epa-pfas/both", "name": "PFAS",
            "vsCollection": "EPA-PFAS", "sourceSystem": "epa", **stated}


def template(**children):
    return {"@id": "https://repo.metadatacenter.org/templates/t", "@type": r.CORE + "Template",
            "schema:schemaVersion": "1.6.0", "properties": {"@id": {"type": "string"}, **children}}


def element(**children):
    return {"@type": r.ELEMENT, "schema:schemaVersion": "1.6.0", "properties": children}


def modes(document, known):
    return {pointer: r.decide(node, known) for pointer, _, node in r.fields(document)}


class DecisionTest(unittest.TestCase):
    def test_copy_of_a_cde_becomes_the_new_cde(self):
        decision = r.decide(field(OLD_FIELD, ["VD10v1"]), catalogue())
        self.assertEqual((decision["mode"], decision["cde"]), ("cde", "1v1"))
        self.assertNotIn("own", decision)

    def test_plain_copy_of_a_cde_without_a_value_set_also_moves(self):
        self.assertEqual(r.decide(field(OLD_FIELD), catalogue())["mode"], "cde")

    def test_removed_answer_leaves_only_what_the_author_offers_today(self):
        known = catalogue(codes=("yes", "no", "maybe", "added since"))
        decision = r.decide(field(OLD_FIELD, ["VD10v1"], actions=[delete("hash-no")]), known)
        self.assertEqual([value["termLabel"] for value in decision["own"]["values"]], ["yes", "maybe"])
        self.assertEqual(decision["label"], "Status (10v1) (2 of 3 answers)")

    def test_reordering_alone_does_not_need_a_list(self):
        move = {**delete("hash-no"), "action": "move", "to": 0}
        self.assertNotIn("own", r.decide(field(OLD_FIELD, ["VD10v1"], actions=[move]), catalogue()))

    def test_other_field_binds_to_the_published_domain(self):
        self.assertEqual(r.decide(field(sets=["VD10v1"]), catalogue()), {"mode": "bound", "domain": "10v1"})

    def test_field_keeps_an_answer_the_published_domain_dropped(self):
        decision = r.decide(field(sets=["VD10v1"]), catalogue(codes=("yes", "no", "new")))
        self.assertEqual([value["termIri"] for value in decision["own"]["values"]],
                         [NEW + "yes", NEW + "no", VS + "hash-maybe"])

    def test_answers_that_share_a_code_are_all_kept(self):
        known = shared_code()
        self.assertEqual([value["termIri"] for value in r.decide(field(sets=["VD10v1"]), known)["own"]["values"]],
                         [NEW + "yes", NEW + "no", NEW + "maybe", VS + "hash-second"])

    def test_removing_one_of_two_answers_that_share_a_code_leaves_the_other(self):
        for gone, left in (("hash-second", NEW + "no"), ("hash-no", VS + "hash-second")):
            decision = r.decide(field(sets=["VD10v1"], actions=[delete(gone)]), shared_code())
            offered = {value["termIri"] for value in decision["own"]["values"]}
            self.assertEqual(offered, {NEW + "yes", NEW + "maybe", left})

    def test_a_renamed_answer_is_not_listed_twice(self):
        known = catalogue()
        known["sets"]["VD10v1"]["values"][1]["label"] = "Earlier wording"
        self.assertEqual(r.decide(field(sets=["VD10v1"]), known), {"mode": "bound", "domain": "10v1"})

    def test_cde_without_a_replacement_keeps_its_own_answers(self):
        known = catalogue()
        known["cdes"] = {}
        decision = r.decide(field(OLD_FIELD, ["VD99v1"]), known)
        self.assertEqual((decision["mode"], len(decision["own"]["values"])), ("new", 2))

    def test_cde_without_a_replacement_or_a_value_set_is_left_alone(self):
        known = catalogue()
        known["cdes"] = {}
        self.assertIsNone(r.decide(field(OLD_FIELD), known))

    def test_mixed_field_gets_the_answers_as_classes(self):
        branch = {"uri": "urn:b", "acronym": "X", "source": "X", "name": "b", "maxDepth": 0}
        decision = r.decide(field(sets=["VD99v1"], branches=[branch]), catalogue())
        self.assertEqual((decision["mode"], len(decision["values"])), ("inline", 2))

    def test_set_that_is_really_one_term_becomes_a_class(self):
        single = field(sets=["a" * 40])
        self.assertEqual([value["iri"] for value in r.decide(single, catalogue())["values"]], [VS + "a" * 40])

    def test_unlisted_and_empty_sets_are_held(self):
        for name, reason in (("VD5v1", "no source lists"), ("hollow", "holds no answers")):
            with self.assertRaisesRegex(r.Held, reason):
                r.decide(field(sets=[name]), catalogue())

    def test_a_set_another_authority_maintains_is_not_a_legacy_one(self):
        self.assertIsNone(r.decide(field(valueSets=[epa()], defaultValue={"termUri": "urn:x"}), catalogue()))
        with self.assertRaisesRegex(r.Held, "no source lists"):
            r.decide(field(valueSets=[epa(sourceSystem="bioportal")]), catalogue())

    def test_a_field_that_mixes_both_kinds_is_held(self):
        legacy = field(sets=["VD10v1"])["_valueConstraints"]["valueSets"]
        for mixed in (field(valueSets=[*legacy, epa()]), field(OLD_FIELD, valueSets=[epa()])):
            with self.assertRaisesRegex(r.Held, "also offers PFAS, which epa maintains"):
                r.decide(mixed, catalogue())

    def test_a_set_known_only_by_an_identifier_takes_the_fields_name(self):
        entry = {"uri": VS + "VD99v1", "name": "VD99v1"}
        self.assertEqual(r.set_name(entry, field()), "Status")

    def test_converted_field_needs_nothing_more(self):
        self.assertIsNone(r.decide({**field(sets=["VD10v1"]), "_valueConstraintRef": {}}, catalogue()))

    def test_versions(self):
        self.assertEqual(r.newest({"1": 0, "2.1": 0, "3": 0}, "2.1"), "2.1")
        self.assertEqual(r.newest({"1": 0, "2": 0, "10": 0}, "1.5"), "10")
        self.assertIsNone(r.newest({"1": 0}, "2"))


class ConversionTest(unittest.TestCase):
    def convert(self, document, known, created=None):
        return r.convert(document, {p: d for p, d in modes(document, known).items() if d}, known, created or {})

    def test_keeps_the_authors_wording_and_marks_what_contains_the_field(self):
        copied = field(OLD_FIELD, ["VD10v1"], requiredValue=True)
        copied["_ui"]["hidden"] = True
        source = template(outer={"type": "array", "items": element(**{"a/b": copied})}, other=element())
        before = copy.deepcopy(source)
        result = self.convert(source, catalogue())
        outer = result["properties"]["outer"]["items"]
        new = outer["properties"]["a/b"]
        self.assertEqual(source, before)
        self.assertEqual((new["@id"], new["schema:name"], new["_ui"]["hidden"]), (NEW_FIELD, "Status", True))
        self.assertTrue(new["_valueConstraints"]["requiredValue"])
        self.assertEqual((result["schema:schemaVersion"], outer["schema:schemaVersion"]), ("1.7.0", "1.7.0"))
        self.assertEqual(result["properties"]["other"]["schema:schemaVersion"], "1.6.0")
        self.assertFalse(any(d for d in modes(result, catalogue()).values()))

    def test_standalone_field_derived_from_a_cde_keeps_its_identity(self):
        own = {**field(sets=["VD10v1"]), "pav:derivedFrom": OLD_FIELD, "pav:version": "0.3.0",
               "bibo:status": "bibo:draft"}
        result = self.convert(own, catalogue())
        self.assertEqual((result["@id"], result["pav:version"], result["pav:derivedFrom"]),
                         (own["@id"], "0.3.0", NEW_FIELD))

    def test_default_moves_with_its_answer(self):
        default = {"termUri": VS + "hash-no", "rdfs:label": "NO"}
        result = self.convert(field(sets=["VD10v1"], defaultValue=default), catalogue())
        self.assertEqual(result["_valueConstraints"]["defaultValue"], {"termUri": NEW + "no", "rdfs:label": "NO"})

    def test_default_of_a_mixed_field_moves_only_when_a_value_set_gave_it(self):
        branch = {"uri": "urn:b", "acronym": "X", "source": "X", "name": "b", "maxDepth": 0}
        for stored, expected in ((VS + "hash-no", NEW + "no"), ("urn:from-branch", "urn:from-branch")):
            source = field(sets=["VD10v1"], branches=[branch], defaultValue={"termUri": stored, "rdfs:label": "NO"}
                           if stored.startswith(VS) else {"termUri": stored, "rdfs:label": "Other"})
            self.assertEqual(self.convert(source, catalogue())["_valueConstraints"]["defaultValue"]["termUri"], expected)

    def test_default_the_field_never_offered_is_removed_and_reported(self):
        branch = {"uri": "urn:b", "acronym": "X", "source": "X", "name": "b", "maxDepth": 0}
        default = {"termUri": VS + "unrelated", "rdfs:label": "Right arc"}
        for others in ({}, {"branches": [branch]}):
            source = {**template(a=field(sets=["VD10v1"], defaultValue=default, **others)), "schema:name": "T"}
            result = self.convert(source, catalogue())
            self.assertNotIn("defaultValue", result["properties"]["a"]["_valueConstraints"])
            plan = r.plan_documents([("template", source)], catalogue())
            self.assertEqual([entry["default"] for entry in plan["defaultsRemoved"]], [default])

    def test_a_default_of_another_kind_is_kept(self):
        source = field(OLD_FIELD, defaultValue="plain")
        self.assertEqual(self.convert(source, catalogue())["_valueConstraints"]["defaultValue"], "plain")

    def test_a_kept_answer_no_longer_depends_on_its_legacy_collection(self):
        known = catalogue()
        branch = {"uri": "urn:b", "acronym": "X", "source": "X", "name": "b", "maxDepth": 0}
        mixed = self.convert(field(sets=["VD99v1"], branches=[branch]), known)["_valueConstraints"]["classes"]
        own = r.decide(field(sets=["VD99v1"]), known)["own"]["values"]
        self.assertEqual({entry["source"] for entry in mixed} | {value["sourceAcronym"] for value in own}, {"LOCAL"})

    def test_own_list_is_bound_to_the_constraint_created_for_it(self):
        source = field(sets=["VD10v1"], actions=[delete("hash-no")])
        decision = r.decide(source, catalogue())
        target = {"id": "https://repo.metadatacenter.org/value-constraints/own", "version": "1.0.0"}
        result = self.convert(source, catalogue(), {r.digest(decision["own"]): {**target, "status": "published"}})
        self.assertEqual(result["_valueConstraintRef"], target)
        self.assertNotIn("actions", result["_valueConstraints"])
        self.assertEqual([entry["uri"] for entry in result["_valueConstraints"]["classes"]], [NEW + "yes", NEW + "maybe"])

    def test_mixed_field_keeps_its_other_sources_and_their_removals(self):
        branch = {"uri": "urn:b", "acronym": "X", "source": "X", "name": "b", "maxDepth": 0}
        other = {"action": "delete", "termUri": "urn:t", "sourceUri": "urn:b", "source": "X", "type": "OntologyClass"}
        source = field(sets=["VD99v1"], branches=[branch], actions=[delete("hash-a", "VD99v1"), other])
        rules = self.convert(source, catalogue())["_valueConstraints"]
        self.assertEqual((rules["valueSets"], rules["branches"], rules["actions"]), ([], [branch], [other]))
        self.assertEqual([entry["uri"] for entry in rules["classes"]], [VS + "hash-b"])

    def test_a_change_outside_the_decided_field_is_refused(self):
        source = template(a=field(sets=["VD10v1"]))
        decisions = {p: d for p, d in modes(source, catalogue()).items() if d}
        result = self.convert(source, catalogue())
        self.assertIsNone(r.unexpected_difference(source, result, decisions))
        for path, value in ((("schema:name",), "x"), (("properties", "a", "schema:name"), "x"),
                            (("properties", "a", "_valueConstraints", "requiredValue"), True)):
            changed = copy.deepcopy(result)
            holder = changed
            for step in path[:-1]:
                holder = holder[step]
            holder[path[-1]] = value
            self.assertIsNotNone(r.unexpected_difference(source, changed, decisions))


class AnswerTest(unittest.TestCase):
    def setUp(self):
        self.template = template(outer={"type": "array", "items": element(a=field(sets=["VD10v1"]))})
        self.decisions = {p: d for p, d in modes(self.template, catalogue()).items() if d}

    def convert(self, *answers, known=None):
        instance = {"@id": "i", "outer": [{"a": answer} for answer in answers]}
        return r.convert_instance(instance, self.template, self.decisions, known or catalogue())

    def test_stored_answer_takes_the_new_address_and_keeps_its_label(self):
        result, replaced, unmatched = self.convert({"@id": VS + "hash-no", "rdfs:label": "NO"}, {})
        self.assertEqual(result["outer"], [{"a": {"@id": NEW + "no", "rdfs:label": "NO"}}, {"a": {}}])
        self.assertEqual((len(replaced), unmatched), (1, []))

    def test_answer_already_at_the_new_address_is_untouched(self):
        self.assertEqual(self.convert({"@id": NEW + "no", "rdfs:label": "no"})[1:], ([], []))

    def test_answers_that_share_an_address_are_told_apart_by_label(self):
        known = catalogue()
        known["sets"]["VD10v1"]["values"] = [member("h1", "yes", "urn:same"), member("h2", "no", "urn:same")]
        result = self.convert({"@id": "urn:same", "rdfs:label": "NO"}, known=known)[0]
        self.assertEqual(result["outer"][0]["a"]["@id"], NEW + "no")

    def test_answer_is_not_moved_to_another_one_that_shares_its_code(self):
        stored = {"@id": VS + "hash-second", "rdfs:label": "Second meaning"}
        result, replaced, unmatched = self.convert(stored, known=shared_code())
        self.assertEqual((result["outer"][0]["a"], replaced, len(unmatched)), (stored, [], 1))

    def test_answer_that_is_not_offered_is_left_and_reported(self):
        answer = {"@id": "urn:other", "rdfs:label": "Other"}
        result, replaced, unmatched = self.convert(answer)
        self.assertEqual((result["outer"][0]["a"], replaced, len(unmatched)), (answer, [], 1))


class PlanTest(unittest.TestCase):
    def test_plan_covers_schemas_then_their_instances(self):
        document = {**template(a=field(sets=["VD10v1"]), b=field(sets=["VD5v1"])), "schema:name": "T"}
        instance = {"@id": "i", "schema:isBasedOn": document["@id"], "a": {"@id": VS + "hash-no", "rdfs:label": "NO"}}
        plan = r.plan_documents([("instance", instance), ("template", document)], catalogue())
        self.assertEqual(list(plan["schemas"]), [document["@id"]])
        self.assertEqual([entry["path"] for entry in plan["held"]], ["/properties/b"])
        self.assertEqual(plan["instances"][0]["replaced"][0]["to"], NEW + "no")

    def test_a_field_left_on_an_authoritys_set_is_counted(self):
        document = {**template(a=field(valueSets=[epa()]), b=field()), "schema:name": "T"}
        plan = r.plan_documents([("template", document)], catalogue())
        self.assertEqual((plan["schemas"], plan["held"]), ({}, []))
        self.assertEqual([entry["path"] for entry in plan["kept"]], ["/properties/a"])
        self.assertIn("another authority maintains: 1", r.report(plan))

    def test_two_lists_with_one_name_are_told_apart(self):
        names = dict(r.enumerate_names({"x": {"name": "A"}, "y": {"name": "A"}, "z": {"name": "B"}}))
        self.assertEqual(names, {"x": "A, list 1", "y": "A, list 2", "z": "B"})

    def test_the_legacy_importers_own_fields_are_out_of_scope(self):
        documents = [("field", {"@id": OLD_FIELD}), ("field", {"@id": "other"}), ("template", {"@id": OLD_FIELD})]
        self.assertEqual(len(list(r.in_scope(documents, {OLD_FIELD: {}}))), 2)


class Server:
    """A value-constraint store that can stop part-way."""

    def __init__(self, fail_publication=False):
        self.stored, self.calls, self.fail_publication = {}, [], fail_publication

    def send(self, method, path, body, etag=None):
        self.calls.append(method)
        if method == "POST":
            iri = f"https://repo.metadatacenter.org/value-constraints/{len(self.stored)}"
            self.stored[r.escape(iri)] = {**body, "@id": iri, "bibo:status": "bibo:draft"}
            return self.stored[r.escape(iri)], "1"
        if self.fail_publication:
            raise r.rest.ResponseError("stopped")
        self.stored[path.split("/")[2]].update({"bibo:status": "bibo:published", "pav:version": body["newVersion"]})
        return None, None

    def get_with_etag(self, path):
        return copy.deepcopy(self.stored[path.split("/")[2]]), "1"


class PublicationTest(unittest.TestCase):
    def test_a_stopped_run_continues_without_a_second_draft(self):
        rules = r.own_rules([{"iri": "urn:a", "label": "a"}])
        wanted = {r.digest(rules): {"name": "A", "rules": rules}}
        with tempfile.TemporaryDirectory() as folder:
            ledger, server = Path(folder) / "constraints.json", Server(fail_publication=True)
            with self.assertRaises(r.rest.ResponseError):
                r.publish_constraints(server, wanted, "urn:folder", ledger)
            server.fail_publication = False
            created = r.publish_constraints(server, wanted, "urn:folder", ledger)
            self.assertEqual(server.calls.count("POST"), 1)
            self.assertEqual(created, json.loads(ledger.read_text()))
            self.assertEqual(created[r.digest(rules)]["version"], "1.0.0")
            calls = len(server.calls)
            r.publish_constraints(server, wanted, "urn:folder", ledger)
            self.assertEqual(len(server.calls), calls)


class WriteTest(unittest.TestCase):
    class Client:
        def __init__(self, stored, corrupt=False):
            self.stored, self.puts, self.corrupt = stored, [], corrupt

        def get_with_etag(self, path):
            return copy.deepcopy(self.stored), '"7"'

        def put_verbatim(self, path, body, etag):
            self.puts.append(etag)
            self.stored = {**body, "extra": 1} if self.corrupt else copy.deepcopy(body)

        def get_json(self, path):
            return copy.deepcopy(self.stored)

    def write(self, client, planned, apply=True, verdicts=((True, ""), (True, ""))):
        answers = iter(verdicts)
        with tempfile.TemporaryDirectory() as folder:
            record = r.write_document(client, lambda ref, body: next(answers), Path(folder), "template",
                                      "https://repo.metadatacenter.org/templates/t", planned,
                                      lambda stored: {**stored, "changed": True}, apply)
            return record, list(Path(folder).rglob("*.json"))

    def test_writes_under_the_etag_after_saving_the_stored_body(self):
        client = self.Client({"@id": "t"})
        record, saved = self.write(client, r.digest({"@id": "t"}))
        self.assertEqual((record["outcome"], client.puts, len(saved)), ("converted", ['"7"'], 1))

    def test_writes_nothing_without_apply_after_an_edit_or_when_invalid(self):
        planned = r.digest({"@id": "t"})
        for arguments, outcome in (((planned, False), "would-convert"), (("sha256:other",), "changed-since-plan"),
                                   ((planned, True, ((True, ""), (False, "bad"))), "invalid")):
            client = self.Client({"@id": "t"})
            record, saved = self.write(client, *arguments)
            self.assertEqual((record["outcome"], client.puts, saved), (outcome, [], []))

    def test_a_different_readback_stops_the_run(self):
        with self.assertRaises(r.repair.ReadbackFailed):
            self.write(self.Client({"@id": "t"}, corrupt=True), r.digest({"@id": "t"}))


class RestoreTest(unittest.TestCase):
    class Client(WriteTest.Client):
        def send(self, method, path, body, etag=None):
            self.puts.append((method, path.split("?")[1], etag))
            self.stored = copy.deepcopy(body)

    def restore(self, stored, converted, kind="template", apply=True):
        client = self.Client(stored)
        ref = r.rest.ArtifactRef(kind, "https://repo.metadatacenter.org/x/1", "")
        with tempfile.TemporaryDirectory() as folder:
            r.repair.save_preimage(Path(folder) / "preimages", ref, {"@id": "t"}, "1")
            return r.restore_document(client, kind, ref.artifact_id, r.digest(converted), Path(folder), apply), client

    def test_puts_the_saved_body_back_and_says_that_links_go(self):
        after = {"@id": "t", "new": 1}
        outcome, client = self.restore(after, after)
        self.assertEqual((outcome, client.stored), ("restored", {"@id": "t"}))
        self.assertEqual(client.puts, [("PUT", "verbatim=true&detach_bindings=true", '"7"')])
        self.assertEqual(self.restore(after, after, "instance")[1].puts, [("PUT", "verbatim=true", '"7"')])

    def test_leaves_a_document_that_changed_or_is_already_back(self):
        after = {"@id": "t", "new": 1}
        for stored, apply, expected in (({**after, "edit": 1}, True, "changed since conversion"),
                                        ({"@id": "t"}, True, "already restored"), (after, False, "would restore")):
            outcome, client = self.restore(stored, after, apply=apply)
            self.assertEqual((outcome, client.puts), (expected, []))


if __name__ == "__main__":
    unittest.main()
