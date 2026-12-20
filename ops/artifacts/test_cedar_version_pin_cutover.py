#!/usr/bin/env python3
"""Regression and rehearsal tests for source-scoped ontology version-pin cutover and rollback."""

import hashlib
import importlib.util
import json
import pathlib
import shutil
import sqlite3
from contextlib import closing
import sys
import tempfile
import unittest
from unittest.mock import patch


MODULE_PATH = pathlib.Path(__file__).with_name("cedar_version_pin_cutover.py")


def load_module():
    spec = importlib.util.spec_from_file_location("cedar_version_pin_cutover", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def sha256_file(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_test_catalog(path: pathlib.Path) -> None:
    con = sqlite3.connect(str(path))
    con.executescript(
        """
        CREATE TABLE ontology_source (
            source_system TEXT NOT NULL,
            acronym TEXT NOT NULL,
            name TEXT,
            iri TEXT,
            format TEXT,
            PRIMARY KEY (source_system, acronym)
        );
        CREATE TABLE snapshot_identity (
            source_system TEXT NOT NULL,
            acronym TEXT NOT NULL,
            version_id TEXT NOT NULL,
            name TEXT,
            iri TEXT,
            raw_namespace TEXT,
            PRIMARY KEY (source_system, acronym, version_id)
        );
        INSERT INTO ontology_source VALUES
            ('bioportal', 'CL', 'Cell Ontology', 'http://purl.obolibrary.org/obo/cl.owl', 'OWL'),
            ('obofoundry', 'CL', 'Cell Ontology (OBO)', 'http://purl.obolibrary.org/obo/cl.owl', 'OWL'),
            ('bioportal', 'BFO', 'Basic Formal Ontology', 'http://purl.obolibrary.org/obo/bfo.owl', 'OWL'),
            ('bioportal', 'COGAT', 'Cognitive Atlas', 'http://www.cognitiveatlas.org/ontology/cogat.owl', 'OWL'),
            ('bioportal', 'DUP1', 'Duplicate 1', 'http://example.org/shared.owl', 'OWL'),
            ('bioportal', 'DUP2', 'Duplicate 2', 'http://example.org/shared.owl', 'OWL');
        INSERT INTO snapshot_identity VALUES
            ('bioportal', 'CL', '1111111111111111111111111111111111111111111111111111111111111111',
             'Cell Ontology Historical', 'http://purl.obolibrary.org/obo/cl-historical.owl', 'CL'),
            ('bioportal', 'BFO', '3333333333333333333333333333333333333333333333333333333333333333',
             'BFO', 'http://purl.obolibrary.org/obo/bfo.owl', 'BFO');
        """
    )
    con.commit()
    con.close()


V1_CL_BP = "1" * 64
V2_CL_BP = "2" * 64
V1_CL_OBO = "1" * 64  # Same content hash in another authority!
V2_CL_OBO = "9" * 64
V1_BFO = "3" * 64
V2_BFO = "4" * 64
V1_COGAT = "5" * 64
V2_COGAT = "6" * 64
V2_COGAT_REINGEST = "7" * 64
V1_DUP = "8" * 64
V2_DUP = "a" * 64
UNMAPPED_ID = "f" * 64


def write_mapping(path: pathlib.Path) -> None:
    payload = {
        "format": "CEDAR-content-cutover-v1",
        "fromFormat": "CEDAR-content-v1",
        "toFormat": "CEDAR-content-v2",
        "entries": [
            {
                "sourceSystem": "bioportal",
                "acronym": "CL",
                "oldVersionId": V1_CL_BP,
                "newVersionId": V2_CL_BP,
                "fileHash": "a" * 64,
                "declaredVersion": "2026-01-01",
                "rewritePolicy": "format_equivalent",
                "reviewReason": None,
                "workstationFileIris": 0,
                "reingestedVersionId": None,
            },
            {
                "sourceSystem": "obofoundry",
                "acronym": "CL",
                "oldVersionId": V1_CL_OBO,
                "newVersionId": V2_CL_OBO,
                "fileHash": "b" * 64,
                "declaredVersion": "2026-01-01",
                "rewritePolicy": "format_equivalent",
                "reviewReason": None,
                "workstationFileIris": 0,
                "reingestedVersionId": None,
            },
            {
                "sourceSystem": "bioportal",
                "acronym": "BFO",
                "oldVersionId": V1_BFO,
                "newVersionId": V2_BFO,
                "fileHash": "c" * 64,
                "declaredVersion": "2.0",
                "rewritePolicy": "format_equivalent",
                "reviewReason": None,
                "workstationFileIris": 0,
                "reingestedVersionId": None,
            },
            {
                "sourceSystem": "bioportal",
                "acronym": "COGAT",
                "oldVersionId": V1_COGAT,
                "newVersionId": V2_COGAT,
                "fileHash": "d" * 64,
                "declaredVersion": "8",
                "rewritePolicy": "review_required",
                "reviewReason": "workstation_file_iris_and_reingested_release",
                "workstationFileIris": 4051,
                "reingestedVersionId": V2_COGAT_REINGEST,
            },
            {
                "sourceSystem": "bioportal",
                "acronym": "DUP1",
                "oldVersionId": V1_DUP,
                "newVersionId": V2_DUP,
                "fileHash": "e" * 64,
                "declaredVersion": "1.0",
                "rewritePolicy": "format_equivalent",
                "reviewReason": None,
                "workstationFileIris": 0,
                "reingestedVersionId": None,
            },
            {
                "sourceSystem": "bioportal",
                "acronym": "DUP2",
                "oldVersionId": V1_DUP,
                "newVersionId": V2_DUP,
                "fileHash": "e" * 64,
                "declaredVersion": "1.0",
                "rewritePolicy": "format_equivalent",
                "reviewReason": None,
                "workstationFileIris": 0,
                "reingestedVersionId": None,
            },
        ],
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


class VersionPinCutoverTest(unittest.TestCase):

    def setUp(self) -> None:
        self.cutover = load_module()
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="cedar-pin-cutover-test-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.catalog_path = self.tmp / "catalog.sqlite"
        build_test_catalog(self.catalog_path)
        self.mapping_path = self.tmp / "mapping.json"
        write_mapping(self.mapping_path)
        self.register_verified_pairs()
        self.tree = self.tmp / "artifacts"
        self.tree.mkdir()

    def register_verified_pairs(self):
        with closing(sqlite3.connect(self.catalog_path)) as db, db:
            db.executescript("""
                CREATE TABLE snapshot(source_system,acronym,version_id,file_path,file_hash,declared_version);
                CREATE TABLE snapshot_content_cutover(source_system,acronym,old_version,new_version);
                CREATE TABLE snapshot_cutover_verification(source_system,acronym,old_version,new_version,
                    policy,original_sha256,destination_sha256,source_iri);
            """)
            for e in json.loads(self.mapping_path.read_text())["entries"]:
                sys, acr = e["sourceSystem"], e["acronym"]
                old, new = e["oldVersionId"], e["newVersionId"]
                key = (sys, acr, old, new)
                db.execute("INSERT INTO snapshot_content_cutover VALUES(?,?,?,?)", key)
                iri = db.execute("SELECT coalesce(i.iri,o.iri) FROM ontology_source o LEFT JOIN snapshot_identity i "
                                 "ON i.source_system=o.source_system AND i.acronym=o.acronym AND i.version_id=? "
                                 "WHERE o.source_system=? AND o.acronym=?", (old, sys, acr)).fetchone()[0]
                db.execute("INSERT INTO snapshot_identity VALUES(?,?,?,NULL,?,NULL)", (sys, acr, new, iri))
                files = []
                for version in (old, new):
                    file = self.tmp / f"{sys}-{acr}-{version}.sqlite"
                    file.write_bytes(version.encode())
                    files.append(sha256_file(file))
                    db.execute("INSERT INTO snapshot VALUES(?,?,?,?,?,?)",
                               (sys, acr, version, file.name, e["fileHash"], e["declaredVersion"]))
                db.execute("INSERT INTO snapshot_cutover_verification VALUES(?,?,?,?,?,?,?,?)",
                           (*key, e["rewritePolicy"], *files, iri))

    def test_rejects_missing_policy_and_missing_catalog(self):
        for key in ["rewritePolicy", "sourceSystem", "fileHash", "newVersionId"]:
            with self.subTest(key=key):
                raw = json.loads(self.mapping_path.read_text())
                del raw["entries"][0][key]
                bad = self.tmp / "bad.json"
                bad.write_text(json.dumps(raw))
                with self.assertRaises(ValueError):
                    self.cutover.load_mapping(bad, self.catalog_path)
        with self.assertRaises(ValueError):
            self.cutover.load_mapping(self.mapping_path, self.tmp / "absent")

    def test_unregistered_destination_and_stale_proof_never_apply(self):
        pin = {"acronym": "BFO", "version": {"id": V1_BFO}}
        file = self.write_artifact("t.json", pin)
        before = file.read_bytes()
        mapping = self.cutover.load_mapping(self.mapping_path, self.catalog_path)
        with closing(sqlite3.connect(self.catalog_path)) as db, db:
            db.execute("DELETE FROM snapshot WHERE version_id=?", (V2_BFO,))
        result = self.cutover.run_tree(self.tree, mapping, apply=True, backup_dir=self.tmp / "bad")
        self.assertTrue(result.errors)
        self.assertEqual(before, file.read_bytes())

    def test_conflicting_or_malformed_source_cannot_inherit_a_default_authority(self):
        mapping = self.cutover.load_mapping(self.mapping_path, self.catalog_path)
        for extra in ({"sourceSystem": 1}, {"sourceSystem": ""}, {"sourceIri": []},
                      {"sourceAcronym": "CL"}, {"sourceSystem": " bioportal "}):
            doc = {"acronym": "BFO", "version": {"id": V1_BFO}, **extra}
            hits = list(self.cutover.inspect_document(doc, "fixture", mapping))
            self.assertEqual(["malformed_pin"], [h.category for h in hits])

    def test_quarantines_bound_caches_in_other_documents_before_apply(self):
        identifier = "https://repo.example/value-constraints/vc-1"
        pin = {"acronym": "BFO", "version": {"id": V1_BFO}}
        cache = self.write_artifact("templates/cache.json", {
            "_valueConstraintRef": {"id": identifier, "version": "1.0.0"},
            "_valueConstraints": {"classes": [pin]}})
        self.write_artifact("value-constraints/blocked.json", {
            "@id": identifier, "defaultValue": {"termIri": "file:///tmp/unsafe#term"}})
        independent = self.write_artifact("template-fields/other.json", pin)
        original = cache.read_bytes()
        mapping = self.cutover.load_mapping(self.mapping_path, self.catalog_path)
        report = self.cutover.run_tree(self.tree, mapping, apply=True, backup_dir=self.tmp / "journal")
        self.assertFalse(report.errors)
        self.assertEqual(original, cache.read_bytes())
        self.assertEqual(1, report.modified_documents)
        self.assertEqual(V2_BFO, json.loads(independent.read_bytes())["version"]["id"])

    def test_literal_keys_and_recovery_after_second_write_interruption(self):
        pin = {"acronym": "BFO", "version": {"id": V1_BFO}}
        files = [self.write_artifact(f"{k}.json", {"A/B": {"dose[0]": pin}, "version": {"@value":"1"}})
                 for k in ["a", "b"]]
        before = [f.read_bytes() for f in files]
        mapping = self.cutover.load_mapping(self.mapping_path, self.catalog_path)
        self.assertFalse(any(x.category == "malformed_pin" for x in
                         self.cutover.inspect_document(json.loads(before[0]), "a", mapping)))
        backup = self.tmp / "recovery"
        real_write = self.cutover.atomic_write_bytes
        def fault(path, data):
            if path == files[1].resolve():
                raise InterruptedError("injected fault")
            real_write(path, data)
        with patch.object(self.cutover, "atomic_write_bytes", fault):
            result = self.cutover.run_tree(self.tree, mapping, apply=True, backup_dir=backup)
        self.assertTrue(result.errors)
        self.assertNotEqual(before[0], files[0].read_bytes())
        self.assertTrue((backup / "manifest.json").exists())
        self.assertTrue(self.cutover.rollback_tree(self.tmp, backup).errors)
        self.assertFalse(self.cutover.rollback_tree(self.tree, backup).errors)
        self.assertEqual(before, [f.read_bytes() for f in files])
        self.assertFalse(self.cutover.rollback_tree(self.tree, backup).errors)

    def write_artifact(self, rel: str, doc: dict) -> pathlib.Path:
        path = self.tree / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        return path

    def test_rewrites_format_equivalent_pins_respecting_source_system_and_refuses_unsafe_cases(self):
        # 1. Template with ontologies, branches, valueSets, classes, defaultValue, exclusions, actions,
        #    a bound cached _valueConstraints, AND a cross-authority CL pin (obofoundry vs bioportal).
        template_path = self.write_artifact(
            "templates/template-1.json",
            {
                "@id": "https://repo.example/templates/1",
                "@type": "https://schema.metadatacenter.org/core/Template",
                "properties": {
                    "cellField": {
                        "_valueConstraints": {
                            "ontologies": [
                                {
                                    "acronym": "CL",
                                    "iri": "http://purl.obolibrary.org/obo/cl-historical.owl",
                                    "version": {
                                        "id": V1_CL_BP,
                                        "effectiveDate": "2026-01-01",
                                        "declaredVersion": "2026-01-01",
                                    },
                                }
                            ],
                            "branches": [
                                {
                                    "sourceSystem": "obofoundry",
                                    "acronym": "CL",
                                    "uri": "http://purl.obolibrary.org/obo/CL_0000000",
                                    "version": {"id": V1_CL_OBO},
                                }
                            ],
                            "classes": [
                                {
                                    "source": "Basic Formal Ontology (BFO)",
                                    "uri": "http://purl.obolibrary.org/obo/BFO_0000001",
                                    "version": {"id": V1_BFO},
                                }
                            ],
                            "defaultValue": {
                                "termUri": "http://purl.obolibrary.org/obo/CL_0000066",
                                "sourceSystem": "bioportal",
                                "sourceAcronym": "CL",
                                "version": {"id": V1_CL_BP},
                            },
                            "exclusions": [
                                {
                                    "termUri": "http://purl.obolibrary.org/obo/CL_0000999",
                                    "sourceSystem": "bioportal",
                                    "sourceAcronym": "CL",
                                    "version": {"id": V1_CL_BP},
                                }
                            ],
                        }
                    },
                    "boundField": {
                        "_valueConstraintRef": {
                            "id": "https://repo.example/value-constraints/vc-1",
                            "version": "1.0.0",
                        },
                        "_valueConstraints": {
                            "values": [
                                {
                                    "type": "ontology",
                                    "sourceSystem": "bioportal",
                                    "sourceAcronym": "BFO",
                                    "version": {"id": V1_BFO},
                                }
                            ],
                            "exclude": [
                                {
                                    "type": "class",
                                    "sourceSystem": "bioportal",
                                    "sourceAcronym": "BFO",
                                    "termIri": "http://purl.obolibrary.org/obo/BFO_0000002",
                                    "version": {"id": V1_BFO},
                                }
                            ],
                        },
                    },
                },
            },
        )

        # 2. Reusable value-constraint with nested composed rules and resolved reference.
        vc_path = self.write_artifact(
            "value-constraints/vc-1.json",
            {
                "@id": "https://repo.example/value-constraints/vc-1",
                "@type": "https://schema.metadatacenter.org/core/ValueConstraint",
                "values": [
                    {
                        "type": "intersection",
                        "of": [
                            {
                                "type": "ontology",
                                "sourceSystem": "bioportal",
                                "sourceAcronym": "CL",
                                "version": {"id": V1_CL_BP},
                            },
                            {
                                "type": "reference",
                                "id": "https://repo.example/value-constraints/vc-leaf",
                                "version": "1.0.0",
                                "resolved": {
                                    "values": [
                                        {
                                            "type": "ontology",
                                            "sourceSystem": "bioportal",
                                            "sourceAcronym": "BFO",
                                            "version": {"id": V1_BFO},
                                        }
                                    ]
                                },
                            },
                        ],
                    }
                ],
            },
        )

        # 3. Review-required COGAT template (workstation IRIs + reingested release) — MUST STAY UNTOUCHED!
        cogat_path = self.write_artifact(
            "templates/template-cogat.json",
            {
                "@id": "https://repo.example/templates/cogat",
                "properties": {
                    "concept": {
                        "_valueConstraints": {
                            "ontologies": [
                                {
                                    "acronym": "COGAT",
                                    "version": {"id": V1_COGAT, "declaredVersion": "8"},
                                }
                            ],
                            "defaultValue": {
                                "termUri": "file:/Users/alice/tmp/cogat.owl#C1",
                                "sourceSystem": "bioportal",
                                "sourceAcronym": "COGAT",
                                "version": {"id": V1_COGAT},
                            },
                        }
                    }
                },
            },
        )

        # 4. Filled instances: one unambiguous BFO provenance (rewritable), one ambiguous shared-IRI (refused!),
        #    and one with conflicting sourceIri / malformed "latest" pin / unmapped pin (all refused!).
        inst_ok_path = self.write_artifact(
            "template-instances/inst-ok.json",
            {
                "@id": "https://repo.example/template-instances/ok",
                "bfoTerm": {
                    "@id": "http://purl.obolibrary.org/obo/BFO_0000001",
                    "rdfs:label": "entity",
                    "sourceSystem": "bioportal",
                    "sourceIri": "http://purl.obolibrary.org/obo/bfo.owl",
                    "version": {"id": V1_BFO, "declaredVersion": "2.0"},
                },
            },
        )
        inst_refused_path = self.write_artifact(
            "template-instances/inst-refused.json",
            {
                "@id": "https://repo.example/template-instances/refused",
                "ambiguousSharedIri": {
                    "@id": "http://example.org/shared#T1",
                    "sourceSystem": "bioportal",
                    "sourceIri": "http://example.org/shared.owl",
                    "version": {"id": V1_DUP},
                },
                "malformedLatest": {
                    "@id": "http://purl.obolibrary.org/obo/BFO_0000001",
                    "sourceSystem": "bioportal",
                    "sourceIri": "http://purl.obolibrary.org/obo/bfo.owl",
                    "version": {"id": "latest"},
                },
                "unmappedPin": {
                    "@id": "http://purl.obolibrary.org/obo/BFO_0000001",
                    "sourceSystem": "bioportal",
                    "sourceIri": "http://purl.obolibrary.org/obo/bfo.owl",
                    "version": {"id": UNMAPPED_ID},
                },
                "conflictingIri": {
                    "@id": "http://purl.obolibrary.org/obo/CL_0000066",
                    "sourceSystem": "bioportal",
                    "sourceAcronym": "CL",
                    "sourceIri": "http://wrong.example/not-cl.owl",
                    "version": {"id": V1_CL_BP},
                },
                "workstationAnswer": {
                    "@id": "file:/Users/alice/tmp/cogat.owl#C1",
                    "rdfs:label": "Memory",
                },
            },
        )

        # Capture exact pre-cutover hashes of ALL files.
        before_hashes = {
            p.relative_to(self.tree).as_posix(): sha256_file(p)
            for p in sorted(self.tree.rglob("*.json"))
        }

        mapping = self.cutover.load_mapping(self.mapping_path, self.catalog_path)

        # Dry run must mutate ZERO bytes.
        dry_report = self.cutover.run_tree(self.tree, mapping, apply=False)
        after_dry_hashes = {
            p.relative_to(self.tree).as_posix(): sha256_file(p)
            for p in sorted(self.tree.rglob("*.json"))
        }
        self.assertEqual(before_hashes, after_dry_hashes)
        self.assertEqual(dry_report.counts["rewritable"], 10)
        self.assertEqual(dry_report.counts["review_required"], 2)
        self.assertEqual(dry_report.counts["ambiguous_source_iri"], 1)
        self.assertEqual(dry_report.counts["malformed_pin"], 1)
        self.assertEqual(dry_report.counts["unmapped"], 1)
        self.assertEqual(dry_report.counts["source_iri_conflict"], 1)
        self.assertGreaterEqual(dry_report.counts["workstation_term_iri"], 2)
        self.assertEqual(dry_report.counts["bound_reference"], 1)

        # Apply with backup & read-back verification.
        backup_dir = self.tmp / "backup-1"
        catalog_backup = self.tmp / "catalog-preimage.sqlite"
        shutil.copy2(self.catalog_path, catalog_backup)
        with closing(sqlite3.connect(catalog_backup)) as db, db:
            db.execute("DELETE FROM snapshot_content_cutover")
        orig_catalog_hash = sha256_file(catalog_backup)
        apply_report = self.cutover.run_tree(self.tree, mapping, apply=True, backup_dir=backup_dir,
                                            catalog_backup=catalog_backup)
        self.assertEqual(apply_report.counts["rewritten"], 10)
        self.assertEqual(apply_report.verified_documents, 3)
        self.assertEqual(apply_report.errors, [])

        # Unsafe files MUST remain byte-identical!
        self.assertEqual(before_hashes["templates/template-cogat.json"], sha256_file(cogat_path))
        self.assertEqual(before_hashes["template-instances/inst-refused.json"], sha256_file(inst_refused_path))

        # Verify source-scoped rewrites in template-1, vc-1, inst-ok!
        tpl = json.loads(template_path.read_text(encoding="utf-8"))
        vc = tpl["properties"]["cellField"]["_valueConstraints"]
        self.assertEqual(vc["ontologies"][0]["version"]["id"], V2_CL_BP)
        self.assertEqual(vc["ontologies"][0]["version"]["effectiveDate"], "2026-01-01")
        self.assertEqual(vc["ontologies"][0]["version"]["declaredVersion"], "2026-01-01")
        self.assertEqual(vc["branches"][0]["version"]["id"], V2_CL_OBO)  # obofoundry, NOT bioportal!
        self.assertEqual(vc["classes"][0]["version"]["id"], V2_BFO)
        self.assertEqual(vc["defaultValue"]["version"]["id"], V2_CL_BP)
        self.assertEqual(vc["exclusions"][0]["version"]["id"], V2_CL_BP)
        bound = tpl["properties"]["boundField"]["_valueConstraints"]
        self.assertEqual(bound["values"][0]["version"]["id"], V2_BFO)
        self.assertEqual(bound["exclude"][0]["version"]["id"], V2_BFO)

        vc_doc = json.loads(vc_path.read_text(encoding="utf-8"))
        self.assertEqual(vc_doc["values"][0]["of"][0]["version"]["id"], V2_CL_BP)
        self.assertEqual(vc_doc["values"][0]["of"][1]["resolved"]["values"][0]["version"]["id"], V2_BFO)

        inst_ok = json.loads(inst_ok_path.read_text(encoding="utf-8"))
        self.assertEqual(inst_ok["bfoTerm"]["version"]["id"], V2_BFO)
        self.assertEqual(inst_ok["bfoTerm"]["version"]["declaredVersion"], "2.0")

        # Repeat apply MUST be 100% idempotent (0 rewritten, 10 already_current, zero file mutations).
        after_apply_hashes = {
            p.relative_to(self.tree).as_posix(): sha256_file(p)
            for p in sorted(self.tree.rglob("*.json"))
        }
        backup_dir_2 = self.tmp / "backup-2"
        repeat_report = self.cutover.run_tree(self.tree, mapping, apply=True, backup_dir=backup_dir_2)
        self.assertEqual(repeat_report.counts["rewritten"], 0)
        self.assertEqual(repeat_report.counts["already_current"], 10)
        self.assertEqual(
            after_apply_hashes,
            {p.relative_to(self.tree).as_posix(): sha256_file(p) for p in sorted(self.tree.rglob("*.json"))},
        )

        # A different backup must be rejected before any artifact is restored.
        wrong = self.cutover.rollback_tree(self.tree, backup_dir, catalog_path=self.catalog_path,
                                           catalog_backup=self.catalog_path)
        self.assertTrue(wrong.errors)
        self.assertEqual(after_apply_hashes["templates/template-1.json"], sha256_file(template_path))

        rb_report = self.cutover.rollback_tree(
            self.tree,
            backup_dir,
            catalog_path=self.catalog_path,
            catalog_backup=catalog_backup,
        )
        self.assertEqual(rb_report.errors, [])
        self.assertEqual(rb_report.restored_documents, 3)
        self.assertTrue(rb_report.catalog_restored)
        self.assertEqual(orig_catalog_hash, sha256_file(self.catalog_path))
        self.assertEqual(
            before_hashes,
            {p.relative_to(self.tree).as_posix(): sha256_file(p) for p in sorted(self.tree.rglob("*.json"))},
        )

    def test_refuses_conflicting_duplicate_mapping_entries(self):
        bad_mapping = self.tmp / "bad-mapping.json"
        bad_mapping.write_text(
            json.dumps(
                {
                    "format": "CEDAR-content-cutover-v1",
                    "entries": [
                        {
                            "sourceSystem": "bioportal",
                            "acronym": "CL",
                            "oldVersionId": V1_CL_BP,
                            "newVersionId": V2_CL_BP,
                            "rewritePolicy": "format_equivalent",
                        },
                        {
                            "sourceSystem": "bioportal",
                            "acronym": "CL",
                            "oldVersionId": V1_CL_BP,
                            "newVersionId": V2_CL_OBO,
                            "rewritePolicy": "format_equivalent",
                        },
                    ],
                }
            ),
            encoding="utf-8",
        )
        with self.assertRaises(ValueError):
            self.cutover.load_mapping(bad_mapping, self.catalog_path)

    def test_cli_strict_mode_and_rollback_drift_protection(self):
        doc_path = self.write_artifact(
            "templates/t.json",
            {
                "@id": "https://repo.example/templates/t",
                "properties": {
                    "ok": {"_valueConstraints": {"ontologies": [{"acronym": "BFO", "version": {"id": V1_BFO}}]}},
                    "cogat": {"_valueConstraints": {"ontologies": [{"acronym": "COGAT", "version": {"id": V1_COGAT}}]}},
                },
            },
        )
        before_sha = sha256_file(doc_path)
        json_out = self.tmp / "report.json"
        # --strict returns 2 because COGAT is review_required
        rc_strict = self.cutover.main(
            [
                "--tree", str(self.tree),
                "--mapping", str(self.mapping_path),
                "--catalog", str(self.catalog_path),
                "--strict",
                "--json", str(json_out),
            ]
        )
        self.assertEqual(rc_strict, 2)
        self.assertEqual(before_sha, sha256_file(doc_path))
        parsed = json.loads(json_out.read_text(encoding="utf-8"))
        self.assertEqual(parsed["counts"]["rewritable"], 1)
        self.assertEqual(parsed["counts"]["review_required"], 1)

        # Block the entire mixed document, and refuse a strict plan before writing a clean sibling.
        clean = self.write_artifact("templates/clean.json", {"acronym":"BFO", "version":{"id":V1_BFO}})
        clean_sha = sha256_file(clean)
        strict = self.cutover.main(["--tree", str(self.tree), "--mapping", str(self.mapping_path),
                                    "--catalog", str(self.catalog_path), "--strict", "--apply",
                                    "--backup-dir", str(self.tmp / "strict")])
        self.assertEqual(strict, 2)
        self.assertEqual(clean_sha, sha256_file(clean))
        backup_dir = self.tmp / "cli-backup"
        rc_apply = self.cutover.main(
            [
                "--tree", str(self.tree),
                "--mapping", str(self.mapping_path),
                "--catalog", str(self.catalog_path),
                "--apply",
                "--backup-dir", str(backup_dir),
            ]
        )
        self.assertEqual(rc_apply, 0)
        self.assertEqual(before_sha, sha256_file(doc_path))
        doc_path, before_sha = clean, clean_sha
        self.assertNotEqual(before_sha, sha256_file(doc_path))

        # Mutate the file after cutover -> rollback without --force MUST refuse (exit 2) and keep the file!
        drifted = json.loads(doc_path.read_text(encoding="utf-8"))
        drifted["schema:name"] = "Post-cutover edit"
        doc_path.write_text(json.dumps(drifted, indent=2) + "\n", encoding="utf-8")
        drifted_sha = sha256_file(doc_path)
        rc_rb_refused = self.cutover.main(
            ["--tree", str(self.tree), "--rollback", "--backup-dir", str(backup_dir)]
        )
        self.assertEqual(rc_rb_refused, 2)
        self.assertEqual(drifted_sha, sha256_file(doc_path))

        # An older operator script passing --force cannot silently destroy later edits.
        rc_rb_force = self.cutover.main(
            ["--tree", str(self.tree), "--rollback", "--backup-dir", str(backup_dir), "--force"]
        )
        self.assertEqual(rc_rb_force, 2)
        self.assertEqual(drifted_sha, sha256_file(doc_path))


if __name__ == "__main__":
    unittest.main()
