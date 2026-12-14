"""End-to-end Python-to-Java acceptance tests for whole-ontology and mixed-source release impact.

Uses exclusively deterministic synthetic SQLite catalogs/snapshots (including a 200,000+ concept
release pair under -Xmx256m), synthetic template corpora, and synthetic observation fixtures.
Cross-checks against independent SQL oracles and unchanged cedar_ontology_delta.py /
cedar_delta_controls.py controls offline against the locally built shaded JAR.
"""
from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "terminology"))
import cedar_delta_controls as delta_controls
import cedar_large_branch_impact as large_impact
import cedar_observations as obs
import cedar_ontology_delta as ont_delta
import cedar_research_index as research_index
import cedar_research_inspect as research_inspect
import cedar_research_replay as replay
import cedar_staged_impact as staged
import cedar_usage_index as usage
from cedar_usage_index import digest, encoded, file_digest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_research_large_branch_impact import (
    CATALOG_SCHEMA,
    SNAPSHOT_SCHEMA,
    find_shaded_jar,
    register_snapshot,
    snapshot_tree_digests,
    write_snapshot,
)


def build_strict_observations_db(
    obs_path: Path,
    usage_db_path: Path,
    answers_by_field_name: dict[str, list[tuple[int, str, int, str | None, str]]],
) -> Path:
    """Create a scoped cedar_observations.py SQLite DB satisfying both replay and cedar_ontology_delta."""
    with closing(usage.open_index(usage_db_path)) as udb:
        corpus, info_raw, summary_raw = udb.execute("SELECT id, manifest, summary FROM corpus").fetchone()
        info = json.loads(info_raw)
        summary = json.loads(summary_raw)
        rows = udb.execute(
            "SELECT f.field, f.revision, f.pointer, f.name, f.fingerprint "
            "FROM field_occurrence f JOIN artifact_revision r USING(revision) "
            "WHERE r.kind='template' ORDER BY f.field"
        ).fetchall()

    with closing(sqlite3.connect(obs_path)) as odb:
        odb.executescript(obs.SCHEMA)
        obs_meta = dict(corpus=corpus, inventory=summary["logicalDigest"], scope=info["scope"], archive=info["archive"])
        oid = digest(encoded(obs_meta).encode())
        odb.execute(
            "INSERT INTO metadata VALUES(?, ?, ?, ?)",
            (oid, corpus, encoded(obs_meta), encoded(dict(unresolvedJoins=0))),
        )
        field_id_by_name: dict[str, int] = {}
        for field_id, revision, pointer, name, fp in rows:
            odb.execute("INSERT INTO coded_field VALUES(?, ?, ?, ?, ?)", (field_id, revision, pointer, "[]", fp))
            field_id_by_name[name] = field_id

        seen_records: set[int] = set()
        for fname, entries in answers_by_field_name.items():
            fid = field_id_by_name[fname]
            for rec_id, ctx, ordinal, iri, status in entries:
                if rec_id not in seen_records:
                    odb.execute("INSERT INTO record VALUES(?, ?, ?, ?)", (rec_id, f"sha-{rec_id}", 1, "joined"))
                    seen_records.add(rec_id)
                odb.execute(
                    "INSERT INTO answer VALUES(?, ?, ?, ?, ?, ?)",
                    (rec_id, fid, ctx, ordinal, iri, status),
                )
        odb.commit()
    obs_path.chmod(0o600)
    return obs_path


def write_fast_whole_snapshot(
    path: Path,
    count: int,
    *,
    candidate: bool,
    ns: str = "http://example.org/BIG/",
) -> tuple[int, int]:
    """Create a deterministic synthetic 200k+ concept SnapshotStore SQLite DB rapidly in SQL."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    # Deterministic concept layout across [0, count):
    #   c_000000: removed completely in candidate (lost_from_vocabulary; also defaultValue)
    #   c_000001: removed in candidate, retained via COMP_W / COMP_B / VS in mixed union
    #   c_000002: removed in candidate, retained via COMP_B scalar class in mixed union
    #   c_000003: label changed in candidate ("Concept 000003 Renamed")
    #   c_000004: becomes obsolete + replaced_by added_000000 in candidate
    #   c_000005: masked by delete action across BOTH BIG and COMP_W
    #   c_000006: shared IRI across BIG + COMP_W + COMP_B branch with different labels
    #   c_000007: branch root under BIG with 10 direct children (c_000008..c_000017)
    #   c_000008: child of c_000007 in v1; reparented under c_000009 in v2 (path change in branch!)
    #   c_000018..c_000027: 10 additional removed terms in candidate (lost_from_vocabulary)
    #   added_000000..added_000014: 15 newly added terms in candidate
    removed_ids = {0, 1, 2, *range(18, 28)} if candidate else set()
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA synchronous = OFF")
        db.execute("PRAGMA journal_mode = OFF")
        db.execute("PRAGMA temp_store = FILE")
        db.executescript(SNAPSHOT_SCHEMA)

        # Generate base concepts in batches to keep fixture builder fast and bounded
        batch: list[tuple[int, str, str, int, str | None]] = []
        concept_count = 0
        for i in range(count):
            if i in removed_ids:
                continue
            iri = f"{ns}c_{i:06d}"
            label = f"Concept {i:06d} Renamed" if (candidate and i == 3) else f"Concept {i:06d}"
            obsolete = 1 if (candidate and i == 4) else 0
            replaced_by = f"{ns}added_000000" if (candidate and i == 4) else None
            batch.append((i + 1, iri, label, obsolete, replaced_by))
            concept_count += 1
            if len(batch) >= 20_000:
                db.executemany(
                    "INSERT INTO concept(id, iri, pref_label, obsolete, replaced_by) VALUES(?,?,?,?,?)",
                    batch,
                )
                batch.clear()
        if candidate:
            for j in range(15):
                batch.append((count + 1 + j, f"{ns}added_{j:06d}", f"Added {j:06d}", 0, None))
                concept_count += 1
        if batch:
            db.executemany(
                "INSERT INTO concept(id, iri, pref_label, obsolete, replaced_by) VALUES(?,?,?,?,?)",
                batch,
            )

        # Small deterministic hierarchy around c_000007 (id=8) so mixed branch + whole tests work
        edges: list[tuple[int, int, str]] = []
        for child_idx in range(8, 18):
            parent_idx = 9 if (candidate and child_idx == 8) else 7
            edges.append((child_idx + 1, parent_idx + 1, "rdfs:subClassOf"))
        db.executemany("INSERT INTO edge(child_id, parent_id, source_pred) VALUES(?,?,?)", edges)
        db.execute(
            """
            WITH RECURSIVE anc(a, d) AS (
              SELECT parent_id, child_id FROM edge
              UNION
              SELECT e.parent_id, anc.d FROM edge e JOIN anc ON e.child_id = anc.a
            )
            INSERT OR IGNORE INTO closure(ancestor_id, descendant_id) SELECT a, d FROM anc
            """
        )
        db.execute("INSERT OR IGNORE INTO root(concept_id) SELECT id FROM concept WHERE id NOT IN (SELECT child_id FROM edge)")
        db.commit()
    return concept_count, len(edges)


def sql_oracle_whole_diff(before_snap: Path, after_snap: Path) -> dict[str, object]:
    """Independent SQLite oracle comparing two whole-ontology snapshots directly."""
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("ATTACH DATABASE ? AS b", (f"{before_snap.resolve().as_uri()}?mode=ro",))
        conn.execute("ATTACH DATABASE ? AS a", (f"{after_snap.resolve().as_uri()}?mode=ro",))
        before_cnt = conn.execute("SELECT COUNT(*) FROM b.concept").fetchone()[0]
        after_cnt = conn.execute("SELECT COUNT(*) FROM a.concept").fetchone()[0]
        added = [
            r[0]
            for r in conn.execute(
                "SELECT a.iri FROM a.concept a LEFT JOIN b.concept b ON b.iri = a.iri "
                "WHERE b.iri IS NULL ORDER BY a.iri COLLATE BINARY ASC"
            )
        ]
        removed = [
            r[0]
            for r in conn.execute(
                "SELECT b.iri FROM b.concept b LEFT JOIN a.concept a ON a.iri = b.iri "
                "WHERE a.iri IS NULL ORDER BY b.iri COLLATE BINARY ASC"
            )
        ]
        shared = conn.execute(
            "SELECT COUNT(*) FROM b.concept b JOIN a.concept a ON a.iri = b.iri"
        ).fetchone()[0]
        labels_changed = [
            r[0]
            for r in conn.execute(
                "SELECT b.iri FROM b.concept b JOIN a.concept a ON a.iri = b.iri "
                "WHERE b.pref_label IS NOT a.pref_label ORDER BY b.iri COLLATE BINARY ASC"
            )
        ]
        meta_changed = [
            r[0]
            for r in conn.execute(
                "SELECT b.iri FROM b.concept b JOIN a.concept a ON a.iri = b.iri "
                "WHERE b.obsolete <> a.obsolete OR b.replaced_by IS NOT a.replaced_by "
                "ORDER BY b.iri COLLATE BINARY ASC"
            )
        ]
    return dict(
        before=before_cnt,
        after=after_cnt,
        added=added,
        removed=removed,
        shared=shared,
        labelsChanged=labels_changed,
        metadataChanged=meta_changed,
    )


class WholeOntologyImpactAcceptanceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.jar = find_shaded_jar()
        if cls.jar is None:
            raise unittest.SkipTest("Shaded cedar-terminology-server-application JAR not built")
        cls.scripts_dir = Path(__file__).resolve().parents[1] / "terminology"

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def _run_py(self, script_name: str, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        cmd = [sys.executable, "-B", str(self.scripts_dir / script_name), *args]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", check=False)
        if check and proc.returncode != 0:
            self.fail(f"{script_name} failed ({proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        return proc

    def test_small_mixed_whole_ontology_parity_with_default_evaluator(self) -> None:
        """Small mixed whole-ontology unions match default evaluator 100% across policies, pins, and actions."""
        store = self.root / "small_store"
        store.mkdir()
        catalog = store / "catalog.sqlite"
        ns_a = "http://example.org/ONTA/"
        ns_b = "http://example.org/ONTB/"
        ns_vs = "http://example.org/VSC/"

        a_v1_c = [
            (ns_a + "lost", "Lost Term", 0, None),
            (ns_a + "retained_alt", "Retained In B", 0, None),
            (ns_a + "relabel", "Old Label", 0, None),
            (ns_a + "obsoleted", "Was Active", 0, None),
            (ns_a + "masked", "Masked Term", 0, None),
            (ns_a + "shared_multi", "Label From A", 0, None),
            (ns_a + "root", "A Root", 0, None),
            (ns_a + "child", "A Child", 0, None),
        ]
        a_v1_e = [(ns_a + "child", ns_a + "root", "rdfs:subClassOf")]
        a_v2_c = [
            (ns_a + "relabel", "New Label", 0, None),
            (ns_a + "obsoleted", "Now Obsolete", 1, ns_a + "added"),
            (ns_a + "masked", "Masked Term", 0, None),
            (ns_a + "shared_multi", "Label From A", 0, None),
            (ns_a + "root", "A Root", 0, None),
            (ns_a + "child", "A Child", 0, None),
            (ns_a + "added", "Added Term", 0, None),
        ]
        a_v2_e = [(ns_a + "child", ns_a + "root", "rdfs:subClassOf")]
        b_c = [
            (ns_a + "retained_alt", "Retained B Copy", 0, None),
            (ns_a + "masked", "Masked In B Too", 0, None),
            (ns_a + "shared_multi", "Label From B", 0, None),
            (ns_b + "root", "B Root", 0, None),
            (ns_b + "leaf", "B Leaf", 0, None),
            (ns_b + "scalar", "B Scalar", 0, None),
            (ns_b + "moved", "B Moved", 0, None),
        ]
        b_e = [(ns_b + "leaf", ns_b + "root", "rdfs:subClassOf")]
        vs_c = [
            (ns_vs + "set", "VS Set", 0, None),
            (ns_vs + "m1", "VS M1", 0, None),
        ]
        vs_e = [(ns_vs + "m1", ns_vs + "set", "skos:broader")]

        c1, e1 = write_snapshot(store / "ONTA-v1.sqlite", a_v1_c, a_v1_e)
        c2, e2 = write_snapshot(store / "ONTA-v2.sqlite", a_v2_c, a_v2_e)
        cb, eb = write_snapshot(store / "ONTB-b1.sqlite", b_c, b_e)
        cv, ev = write_snapshot(store / "VSC-v1.sqlite", vs_c, vs_e, flat_direct_closure=True)
        ce, ee = write_snapshot(store / "EMPTY-e1.sqlite", [], [])

        with closing(sqlite3.connect(catalog)) as db:
            db.executescript(CATALOG_SCHEMA)
            register_snapshot(db, "ONTA", "v1", "ONTA-v1.sqlite", class_count=c1, edge_count=e1, set_latest=True)
            register_snapshot(db, "ONTA", "v2", "ONTA-v2.sqlite", class_count=c2, edge_count=e2, submission_id=2)
            register_snapshot(db, "ONTB", "b1", "ONTB-b1.sqlite", class_count=cb, edge_count=eb, set_latest=True)
            register_snapshot(db, "VSC", "v1", "VSC-v1.sqlite", kind="value_set_collection", class_count=cv, edge_count=ev, set_latest=True)
            register_snapshot(db, "EMPTY", "e1", "EMPTY-e1.sqlite", class_count=ce, edge_count=ee, set_latest=True)
            db.commit()

        drafts = self.root / "small_drafts"
        drafts.mkdir()
        tpl = {
            "@id": "http://example.org/templates/small-whole",
            "properties": {
                "whole_single": {
                    "schema:name": "whole_single",
                    "_valueConstraints": {
                        "ontologies": [{"acronym": "ONTA"}],
                        "defaultValue": {"termUri": ns_a + "lost"},
                    },
                },
                "mixed_union": {
                    "schema:name": "mixed_union",
                    "_valueConstraints": {
                        "ontologies": [{"acronym": "ONTA"}, {"acronym": "ONTB"}],
                        "branches": [{"acronym": "ONTB", "uri": ns_b + "root"}, {"acronym": "ONTA", "uri": ns_a + "root"}],
                        "valueSets": [{"vsCollection": "VSC", "uri": ns_vs + "set"}],
                        "classes": [{"source": "ONTB", "uri": ns_b + "scalar"}],
                        "actions": [
                            {"action": "delete", "termUri": ns_a + "masked", "source": "ONTA"},
                            {"action": "move", "termUri": ns_b + "moved", "source": "ONTB", "to": 0},
                        ],
                        "defaultValue": {"termUri": ns_a + "retained_alt"},
                    },
                },
                "dup_and_pin": {
                    "schema:name": "dup_and_pin",
                    "_valueConstraints": {
                        "ontologies": [{"acronym": "ONTA"}, {"acronym": "ONTA", "version": {"id": "v1"}}],
                    },
                },
                "empty_plus_onta": {
                    "schema:name": "empty_plus_onta",
                    "_valueConstraints": {
                        "ontologies": [{"acronym": "EMPTY"}, {"acronym": "ONTA"}],
                    },
                },
            },
        }
        (drafts / "t.json").write_text(json.dumps(tpl), encoding="utf-8")
        usage_out = self.root / "small_usage"
        usage.build(usage_out, "synth-small-whole", folder=drafts)
        usage_db = usage_out / "active.sqlite"

        for policy in ("DESCENDANTS", "INCLUSIVE"):
            for upgrade in (False, True):
                out_def = self.root / f"def_{policy}_{upgrade}"
                out_wo = self.root / f"wo_{policy}_{upgrade}"
                common = [
                    "--database", str(usage_db),
                    "--catalog", str(catalog),
                    "--jar", str(self.jar),
                    "--acronym", "ONTA", "--baseline", "v1", "--candidate", "v2",
                    "--policy", policy,
                    "--fixed", "ONTB", "b1",
                    "--fixed", "VSC", "v1",
                    "--fixed", "EMPTY", "e1",
                ]
                if upgrade:
                    common.append("--upgrade-baseline-pins")
                r_def = json.loads(self._run_py("cedar_research_replay.py", *common, "--output", str(out_def)).stdout)
                r_wo = json.loads(
                    self._run_py(
                        "cedar_research_replay.py", *common, "--output", str(out_wo),
                        "--large-branches", "--large-ontologies", "--java-max-heap", "256m",
                    ).stdout
                )
                self.assertEqual("large-branches+large-ontologies", r_wo["mode"])
                self.assertTrue(r_wo["largeOntologies"])
                for k in (
                    "definitions", "fields", "byChange", "simulatedPinFields",
                    "distinctArtifacts", "artifactsByChange", "defaults",
                    "distinctChangedTerms", "complete",
                ):
                    self.assertEqual(r_def[k], r_wo[k], f"Mismatch on {k} ({policy}, upgrade={upgrade})")
                def_evals = {
                    r["fingerprint"]: r
                    for r in (json.loads(l) for l in (out_def / r_def["run"] / "evaluations.jsonl").read_text().splitlines())
                }
                wo_evals = {
                    r["fingerprint"]: r
                    for r in (json.loads(l) for l in (out_wo / r_wo["run"] / "evaluations.jsonl").read_text().splitlines())
                }
                self.assertEqual(def_evals, wo_evals)

    def _build_200k_staged_fixture(self, count: int = 200_000) -> dict[str, object]:
        store_dir = self.root / "store_200k"
        store_dir.mkdir()
        catalog = store_dir / "catalog.sqlite"
        refresh_dir = store_dir / "catalog.sqlite.refresh"
        work_cand = refresh_dir / "candidates" / "work"
        work_cand.mkdir(parents=True)

        big_ns = "http://example.org/BIG/"
        compw_ns = "http://example.org/COMPW/"
        compb_ns = "http://example.org/COMPB/"
        vs_ns = "http://example.org/VS/"

        c1, e1 = write_fast_whole_snapshot(store_dir / "BIG-v1.sqlite", count, candidate=False, ns=big_ns)
        c2, e2 = write_fast_whole_snapshot(work_cand / "BIG-v2.sqlite", count, candidate=True, ns=big_ns)

        # Companion whole ontology COMP_W sharing c_000001 (retains it!), c_000005 (masked by delete),
        # c_000006 (shared across 3 sources with distinct label), plus its own concepts.
        compw_concepts = [
            (big_ns + "c_000001", "COMP_W Retaining Label", 0, None),
            (big_ns + "c_000005", "COMP_W Masked Copy", 0, None),
            (big_ns + "c_000006", "COMP_W Distinct Label", 0, None),
            *[(f"{compw_ns}cw_{i:04d}", f"CompW {i:04d}", 0, None) for i in range(500)],
        ]
        ccw, ecw = write_snapshot(store_dir / "COMPW-w1.sqlite", compw_concepts, [])

        # Companion branch + scalar + move source COMP_B:
        #   branch root -> c_000006 (shared across 3 sources), compb_child
        #   scalar class -> c_000002 (retains c_000002 when BIG drops it!)
        #   move target -> compb_moved (added via move action)
        #   outside_compb -> exists in COMP_B snapshot but outside branch (outsideBoth test)
        compb_concepts = [
            (compb_ns + "root", "CompB Root", 0, None),
            (big_ns + "c_000006", "COMP_B Branch Label", 0, None),
            (compb_ns + "child", "CompB Child", 0, None),
            (big_ns + "c_000002", "COMP_B Scalar Retainer", 0, None),
            (compb_ns + "moved", "CompB Moved In", 0, None),
            (compb_ns + "outside_term", "CompB Outside Branch", 0, None),
        ]
        compb_edges = [
            (big_ns + "c_000006", compb_ns + "root", "rdfs:subClassOf"),
            (compb_ns + "child", compb_ns + "root", "rdfs:subClassOf"),
        ]
        ccb, ecb = write_snapshot(store_dir / "COMPB-b1.sqlite", compb_concepts, compb_edges)

        # Direct value set VS sharing c_000001 and own member
        vs_concepts = [
            (vs_ns + "set", "VS Set Root", 0, None),
            (big_ns + "c_000001", "VS Retaining Copy", 0, None),
            (vs_ns + "v_member", "VS Own Member", 0, None),
        ]
        vs_edges = [
            (big_ns + "c_000001", vs_ns + "set", "skos:broader"),
            (vs_ns + "v_member", vs_ns + "set", "skos:broader"),
        ]
        cvs, evs = write_snapshot(store_dir / "VS-v1.sqlite", vs_concepts, vs_edges, flat_direct_closure=True)

        with closing(sqlite3.connect(catalog)) as db:
            db.executescript(CATALOG_SCHEMA)
            register_snapshot(
                db, "BIG", "v1", "BIG-v1.sqlite",
                source_hash="big-raw-v1", submission_id=100,
                class_count=c1, edge_count=e1, set_latest=True, raw_file_hash="big-raw-v1",
            )
            register_snapshot(db, "COMPW", "w1", "COMPW-w1.sqlite", class_count=ccw, edge_count=ecw, set_latest=True)
            register_snapshot(db, "COMPB", "b1", "COMPB-b1.sqlite", class_count=ccb, edge_count=ecb, set_latest=True)
            register_snapshot(
                db, "VS", "v1", "VS-v1.sqlite", kind="value_set_collection",
                class_count=cvs, edge_count=evs, set_latest=True,
            )
            db.commit()

        # Isolated staged candidate BIG@v2 (never activated in live catalog)
        (work_cand / "raw.owl").write_bytes(b"synthetic-big-200k-v2-archive")
        raw_v2_hash = file_digest(work_cand / "raw.owl")
        with closing(sqlite3.connect(work_cand / "catalog.sqlite")) as sdb:
            sdb.executescript(CATALOG_SCHEMA)
            register_snapshot(
                sdb, "BIG", "v2", "BIG-v2.sqlite",
                source_hash=raw_v2_hash, submission_id=101,
                class_count=c2, edge_count=e2, set_latest=True,
                raw_file_path="raw.owl", raw_file_hash=raw_v2_hash,
            )
            sdb.commit()

        fp = digest(
            "\n".join([
                "BIG", "v1",
                file_digest(work_cand / "catalog.sqlite"),
                file_digest(work_cand / "BIG-v2.sqlite"),
                raw_v2_hash,
            ]).encode()
        )
        staged_cand_dir = work_cand.rename(work_cand.with_name(fp))
        entry = dict(
            source=dict(acronym="BIG", version="v1", provider="bioportal", rawHash="big-raw-v1", submission=100, format="OWL"),
            result=dict(status="Review", candidate="v2", upstream="101", approval=None),
        )
        with closing(sqlite3.connect(refresh_dir / "state.sqlite")) as rdb:
            rdb.execute("CREATE TABLE checks(acronym PRIMARY KEY, entry)")
            rdb.execute("INSERT INTO checks VALUES('BIG', ?)", (json.dumps(entry),))
            rdb.commit()

        # Template corpus with overlapping mixed whole-ontology fields
        drafts = self.root / "drafts_200k"
        drafts.mkdir()
        tpl = {
            "@id": "http://example.org/templates/whole-200k",
            "properties": {
                "whole_floating": {
                    "schema:name": "whole_floating",
                    "_valueConstraints": {
                        "ontologies": [{"acronym": "BIG"}],
                        "defaultValue": {"termUri": big_ns + "c_000000"},
                    },
                },
                "whole_pinned_control": {
                    "schema:name": "whole_pinned_control",
                    "_valueConstraints": {
                        "ontologies": [{"acronym": "BIG", "version": {"id": "v1"}}],
                    },
                },
                "mixed_multi_source": {
                    "schema:name": "mixed_multi_source",
                    "_valueConstraints": {
                        "ontologies": [{"acronym": "BIG"}, {"acronym": "COMPW"}],
                        "branches": [
                            {"acronym": "COMPB", "uri": compb_ns + "root"},
                            {"acronym": "BIG", "uri": big_ns + "c_000007"},
                        ],
                        "valueSets": [{"vsCollection": "VS", "uri": vs_ns + "set"}],
                        "classes": [{"source": "COMPB", "uri": big_ns + "c_000002"}],
                        "actions": [
                            {"action": "delete", "termUri": big_ns + "c_000005", "source": "BIG"},
                            {"action": "move", "termUri": compb_ns + "moved", "source": "COMPB", "to": 0},
                        ],
                        "defaultValue": {"termUri": big_ns + "c_000001"},
                    },
                },
                "dup_floating_and_pinned": {
                    "schema:name": "dup_floating_and_pinned",
                    "_valueConstraints": {
                        "ontologies": [
                            {"acronym": "BIG"},
                            {"acronym": "BIG", "version": {"id": "v1"}},
                        ],
                    },
                },
                "mixed_missing_companion": {
                    "schema:name": "mixed_missing_companion",
                    "_valueConstraints": {
                        "ontologies": [{"acronym": "BIG"}],
                        "branches": [{"acronym": "NO_SUCH_COMP", "uri": "http://example.org/NO_SUCH/root"}],
                    },
                },
            },
        }
        (drafts / "t200k.json").write_text(json.dumps(tpl), encoding="utf-8")
        usage_out = self.root / "usage_200k"
        usage.build(usage_out, "synthetic-200k", folder=drafts)
        usage_db = usage_out / "active.sqlite"

        # Scoped observation DB with multivalue records, retained-via-alt-source, outsideBoth, absentFromBothSources, etc.
        obs_db = build_strict_observations_db(
            self.root / "obs_200k.sqlite",
            usage_db,
            {
                "whole_floating": [
                    # Record 1: multivalue record with 2 lost occurrences + 1 retained occurrence -> 1 losing record
                    (1, "[0]", 0, big_ns + "c_000000", "coded"),
                    (1, "[0]", 1, big_ns + "c_000018", "coded"),
                    (1, "[1]", 0, big_ns + "c_100000", "coded"),
                    # Record 2: code lost in whole_floating (c_000001)
                    (2, "[]", 0, big_ns + "c_000001", "coded"),
                    # Record 3: code absent from both BIG snapshots -> absentFromBothSources
                    (3, "[]", 0, "http://example.org/UNKNOWN/999", "coded"),
                    # Record 4: uncoded + missing + malformed slots
                    (4, "[0]", 0, None, "uncoded"),
                    (4, "[1]", 0, None, "missing"),
                    (4, "[2]", 0, None, "malformed"),
                ],
                "mixed_multi_source": [
                    # Record 5: c_000001 is removed from BIG@v2, but RETAINED through COMPW and VS!
                    (5, "[]", 0, big_ns + "c_000001", "coded"),
                    # Record 5 also has c_000002 (retained through COMPB scalar class!)
                    (5, "[]", 1, big_ns + "c_000002", "coded"),
                    # Record 6: c_000005 is masked by delete (exists in BIG & COMPW snapshots -> outsideBoth!)
                    (6, "[]", 0, big_ns + "c_000005", "coded"),
                    # Record 7: compb_ns + outside_term exists in COMPB snapshot outside branch -> outsideBoth!
                    (7, "[]", 0, compb_ns + "outside_term", "coded"),
                    # Record 8: c_000018 is truly lost even in mixed_multi_source -> 1 losing record
                    (8, "[]", 0, big_ns + "c_000018", "coded"),
                ],
                "mixed_missing_companion": [
                    # Record 9 on unresolved field -> forces unresolved observation slot and null distinctLosingRecords!
                    (9, "[]", 0, big_ns + "c_100000", "coded"),
                ],
            },
        )

        return dict(
            store_dir=store_dir,
            catalog=catalog,
            staged_cand_dir=staged_cand_dir,
            usage_db=usage_db,
            obs_db=obs_db,
            big_ns=big_ns,
            compw_ns=compw_ns,
            compb_ns=compb_ns,
            vs_ns=vs_ns,
            count=count,
        )

    def test_200k_whole_ontology_mixed_fields_staged_replay_oracles_and_inspection(self) -> None:
        """200,000+ concept release pair with overlapping mixed fields under -Xmx256m and low inline limit."""
        fx = self._build_200k_staged_fixture(200_000)
        store_dir = Path(fx["store_dir"])
        catalog = Path(fx["catalog"])
        staged_cand_dir = Path(fx["staged_cand_dir"])
        usage_db = Path(fx["usage_db"])
        obs_db = Path(fx["obs_db"])
        big_ns = str(fx["big_ns"])
        compb_ns = str(fx["compb_ns"])

        store_before = snapshot_tree_digests(store_dir)
        usage_before = file_digest(usage_db)
        obs_before = file_digest(obs_db)

        # Independent SQL oracle on BIG v1 vs v2
        oracle = sql_oracle_whole_diff(store_dir / "BIG-v1.sqlite", staged_cand_dir / "BIG-v2.sqlite")
        self.assertEqual(200_000, oracle["before"])
        self.assertEqual(200_002, oracle["after"])  # -13 removed + 15 added
        self.assertEqual(15, len(oracle["added"]))
        self.assertEqual(13, len(oracle["removed"]))
        self.assertEqual(199_987, oracle["shared"])
        self.assertEqual([big_ns + "c_000003"], oracle["labelsChanged"])
        self.assertEqual([big_ns + "c_000004"], oracle["metadataChanged"])

        fixed_args = ["--fixed", "COMPW", "w1", "--fixed", "COMPB", "b1", "--fixed", "VS", "v1"]

        # 1. Without --large-ontologies, --large-branches refuses all 200k whole-ontology fields cleanly!
        out_no_opt = self.root / "out_no_opt"
        res_no_opt = json.loads(
            self._run_py(
                "cedar_research_replay.py",
                "--database", str(usage_db),
                "--catalog", str(catalog),
                "--jar", str(self.jar),
                "--output", str(out_no_opt),
                "--acronym", "BIG", "--baseline", "v1", "--candidate", "v2",
                "--policy", "DESCENDANTS",
                *fixed_args,
                "--large-branches", "--staged-candidate", str(staged_cand_dir),
                "--java-max-heap", "256m",
            ).stdout
        )
        self.assertEqual({"unresolved": 5}, res_no_opt["byChange"])
        self.assertEqual("large-branches", res_no_opt["mode"])
        self.assertFalse(res_no_opt["largeOntologies"])

        # 2. With --large-branches --large-ontologies --companion-evidence --inline-member-limit 500 under -Xmx256m
        out_wo = self.root / "out_wo_200k"
        replay_cmd = [
            "cedar_research_replay.py",
            "--database", str(usage_db),
            "--catalog", str(catalog),
            "--jar", str(self.jar),
            "--output", str(out_wo),
            "--acronym", "BIG", "--baseline", "v1", "--candidate", "v2",
            "--policy", "DESCENDANTS",
            *fixed_args,
            "--large-branches", "--large-ontologies", "--companion-evidence",
            "--staged-candidate", str(staged_cand_dir),
            "--observations", str(obs_db),
            "--inline-member-limit", "500",
            "--java-max-heap", "256m",
        ]
        res_wo = json.loads(self._run_py(*replay_cmd).stdout)
        self.assertEqual("large-branches+large-ontologies", res_wo["mode"])
        self.assertTrue(res_wo["largeOntologies"])
        # Expected changes:
        #   whole_floating: membership (15 added, 13 removed)
        #   whole_pinned_control: pinned
        #   mixed_multi_source: membership (15 added, 11 removed because c_000001 & c_000002 retained via COMPW/VS/COMPB!)
        #   dup_floating_and_pinned: membership (15 added, 0 removed because pinned BIG@v1 retains all 13!)
        #   mixed_missing_companion: unresolved
        self.assertEqual({"membership": 3, "pinned": 1, "unresolved": 1}, res_wo["byChange"])
        self.assertEqual({"added": 15, "removed": 13}, res_wo["distinctChangedTerms"])
        self.assertEqual({"companion": 5}, res_wo["inlineModes"])
        self.assertFalse(res_wo["complete"])  # mixed_missing_companion is unresolved

        # Check distinct run ID vs non-large-ontologies run, and check idempotent saved-run reuse!
        self.assertNotEqual(res_no_opt["run"], res_wo["run"])
        res_wo_retry = json.loads(self._run_py(*replay_cmd).stdout)
        self.assertEqual(res_wo["run"], res_wo_retry["run"])

        # Verify provenance in run manifest.json
        run_dir = out_wo / res_wo["run"]
        run_report = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
        lb_meta = run_report["manifest"]["largeBranch"]
        self.assertEqual("large-branches+large-ontologies", lb_meta["mode"])
        self.assertTrue(lb_meta["largeOntologies"])
        self.assertEqual(2_000_000, lb_meta["effectiveBudgets"]["effectiveWholeOntologyConceptLimit"])
        self.assertEqual("large-branches+large-ontologies", lb_meta["worker"]["mode"])
        self.assertIn("databaseSha256", lb_meta["orderedInputs"])
        self.assertEqual([["COMPB", "b1"], ["COMPW", "w1"], ["VS", "v1"]], lb_meta["orderedInputs"]["fixed"])

        # evaluations.jsonl stays tiny (< 64 KB) despite 5 overlapping 200,000+ concept fields!
        self.assertLess((run_dir / "evaluations.jsonl").stat().st_size, 64_000)

        # Unmodified cedar_research_index.py + cedar_research_inspect.py work cleanly without fabricating 0
        idx_db = self.root / "idx_200k.sqlite"
        research_index.build(run_dir, idx_db)
        rows = [json.loads(l) for l in (run_dir / "fields.jsonl").read_text(encoding="utf-8").splitlines()]
        by_name = {r["name"]: r for r in rows}

        # Verify whole_floating against independent SQL oracle
        wf = by_name["whole_floating"]
        self.assertEqual("membership", wf["change"])
        self.assertEqual("included -> excluded", wf["default"])
        self.assertEqual(oracle["before"], wf["counts"]["before"])
        self.assertEqual(oracle["after"], wf["counts"]["after"])
        self.assertEqual(len(oracle["added"]), wf["counts"]["added"])
        self.assertEqual(len(oracle["removed"]), wf["counts"]["removed"])
        self.assertEqual(oracle["shared"], wf["counts"]["shared"])
        self.assertEqual(len(oracle["labelsChanged"]), wf["counts"]["labelsChanged"])
        self.assertEqual(len(oracle["metadataChanged"]), wf["counts"]["metadataChanged"])
        self.assertEqual(0, wf["counts"]["pathsChanged"])

        wf_ev = run_dir / wf["companionEvidence"]
        actual_added = [json.loads(l) for l in (wf_ev / "added.jsonl").read_text(encoding="utf-8").splitlines()]
        actual_removed = [json.loads(l) for l in (wf_ev / "removed.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(oracle["added"], actual_added)
        self.assertEqual(oracle["removed"], actual_removed)

        # Verify companion stub honesty in cedar_research_index.py and unmodified cedar_observations.py
        wf_idx_view = research_index.inspect(idx_db, field=wf["field"], side="before")
        self.assertEqual("partial", wf_idx_view["status"])
        self.assertIsNone(wf_idx_view["changes"]["added"])
        self.assertEqual(200_000, wf_idx_view["companionEvidence"]["memberCount"])
        legacy_obs = obs.impact(obs_db, run_dir, self.root / "legacy_obs_out")
        self.assertGreater(legacy_obs["values"].get("unresolved", 0), 0)
        self.assertEqual(0, legacy_obs["values"].get("outsideBoth", 0))

        # Verify mixed_multi_source counts:
        # Before: BIG(200000) + COMPW_only(500) + COMPB_branch_only(1: child) + VS_only(1: v_member)
        #         + move(1: compb_moved) - delete(1: c_000005) = 200502!
        # After:  +15 added, -11 removed (c_000000 + c_000018..27; c_000001 & c_000002 retained!) => 200506!
        mx = by_name["mixed_multi_source"]
        self.assertEqual("membership", mx["change"])
        self.assertEqual("included -> included", mx["default"])  # c_000001 retained through COMPW & VS!
        self.assertEqual(200_502, mx["counts"]["before"])
        self.assertEqual(200_506, mx["counts"]["after"])
        self.assertEqual(15, mx["counts"]["added"])
        self.assertEqual(11, mx["counts"]["removed"])
        self.assertEqual(200_491, mx["counts"]["shared"])
        # labelsChanged: c_000003 (renamed in BIG), plus c_000001 & c_000002 whose BIG label dropped when retained via COMPW/VS/COMPB => 3!
        self.assertEqual(3, mx["counts"]["labelsChanged"])
        self.assertEqual(1, mx["counts"]["metadataChanged"]) # c_000004
        # pathsChanged: c_000001 (dropped BIG route, kept COMPW+VS), c_000002 (dropped BIG, kept COMPB scalar),
        #               c_000008 (reparented inside BIG:c_000007 branch) => 3!
        self.assertEqual(3, mx["counts"]["pathsChanged"])

        # Verify dup_floating_and_pinned: pinned BIG@v1 retains all 13 removals!
        dup = by_name["dup_floating_and_pinned"]
        self.assertEqual("membership", dup["change"])
        self.assertEqual(200_000, dup["counts"]["before"])
        self.assertEqual(200_015, dup["counts"]["after"])
        self.assertEqual(15, dup["counts"]["added"])
        self.assertEqual(0, dup["counts"]["removed"])

        # Verify whole_pinned_control and mixed_missing_companion
        self.assertEqual("pinned", by_name["whole_pinned_control"]["change"])
        self.assertEqual(0, by_name["whole_pinned_control"]["counts"]["added"])
        self.assertEqual(0, by_name["whole_pinned_control"]["counts"]["removed"])
        self.assertEqual("unresolved", by_name["mixed_missing_companion"]["change"])
        self.assertIsNone(by_name["mixed_missing_companion"]["counts"]["added"])

        # Verify multivalue observation scoring (with unresolved field present -> distinctLosingRecords is None!)
        obs_sum = res_wo["observations"]
        self.assertEqual("unresolved", obs_sum["status"])
        self.assertTrue(obs_sum["vocabularyPresenceChecked"])
        self.assertEqual(3, obs_sum["confirmedLosingRecords"])  # records 1, 2, 8 (NOT 5 — retained via alt source!)
        self.assertIsNone(obs_sum["distinctLosingRecords"])
        self.assertEqual(4, obs_sum["occurrenceCounts"]["lost"])      # rec1(2) + rec2(1) + rec8(1)
        self.assertEqual(3, obs_sum["occurrenceCounts"]["retained"])  # rec1(1) + rec5(2)
        self.assertEqual(2, obs_sum["occurrenceCounts"]["outsideBoth"])  # rec6(deleted c_000005) + rec7(outside_term)
        self.assertEqual(1, obs_sum["occurrenceCounts"]["absentFromBothSources"])  # rec3
        self.assertEqual(1, obs_sum["occurrenceCounts"]["uncoded"])
        self.assertEqual(1, obs_sum["occurrenceCounts"]["missing"])
        self.assertEqual(1, obs_sum["occurrenceCounts"]["malformed"])
        self.assertEqual(1, obs_sum["occurrenceCounts"]["unresolved"])  # rec9 on mixed_missing_companion

        # 3. Inspect real paged changes and explanations via cedar_large_branch_impact.py CLI!
        v_mx = json.loads(
            self._run_py(
                "cedar_large_branch_impact.py", "verify",
                "--jar", str(self.jar),
                "--run-dir", str(run_dir),
                "--field", str(mx["field"]),
                "--verify-jsonl",
            ).stdout
        )
        self.assertTrue(v_mx["valid"])

        s_mx = json.loads(
            self._run_py(
                "cedar_large_branch_impact.py", "summary",
                "--jar", str(self.jar),
                "--run-dir", str(run_dir),
                "--field", str(mx["field"]),
            ).stdout
        )
        self.assertEqual(2, s_mx["changeBreakdown"]["sharedRetainedAlternativeSource"])  # c_000001 + c_000002
        self.assertEqual(11, s_mx["changeBreakdown"]["removedLostFromVocabulary"])

        # Real cursor-paged changes across removed (page size 5 over 11 removed items)
        p1 = json.loads(
            self._run_py(
                "cedar_large_branch_impact.py", "changes",
                "--jar", str(self.jar),
                "--run-dir", str(run_dir),
                "--field", str(mx["field"]),
                "--category", "removed",
                "--limit", "5",
            ).stdout
        )
        self.assertEqual(11, p1["total"])
        self.assertTrue(p1["hasMore"])
        self.assertEqual(5, len(p1["items"]))
        p2 = json.loads(
            self._run_py(
                "cedar_large_branch_impact.py", "changes",
                "--jar", str(self.jar),
                "--run-dir", str(run_dir),
                "--field", str(mx["field"]),
                "--category", "removed",
                "--after-iri", p1["nextAfterIri"],
                "--limit", "10",
            ).stdout
        )
        self.assertFalse(p2["hasMore"])
        self.assertEqual(6, len(p2["items"]))
        paged_removed_iris = [it["iri"] for it in p1["items"] + p2["items"]]
        self.assertEqual([big_ns + "c_000000", *[f"{big_ns}c_{i:06d}" for i in range(18, 28)]], paged_removed_iris)

        # Verify exact labelsChanged page on mixed_multi_source
        lbl_page = json.loads(
            self._run_py(
                "cedar_large_branch_impact.py", "changes",
                "--jar", str(self.jar),
                "--run-dir", str(run_dir),
                "--field", str(mx["field"]),
                "--category", "labelsChanged",
                "--limit", "10",
            ).stdout
        )
        self.assertEqual(3, lbl_page["total"])
        self.assertEqual(
            [big_ns + "c_000001", big_ns + "c_000002", big_ns + "c_000003"],
            [it["iri"] for it in lbl_page["items"]],
        )

        # Real explanations: retained-through-another-source, same IRI across 3 sources, obsolete+replaced, deleted, unchanged shared
        ex_ret = json.loads(
            self._run_py(
                "cedar_large_branch_impact.py", "explain",
                "--jar", str(self.jar), "--run-dir", str(run_dir), "--field", str(mx["field"]),
                "--iri", big_ns + "c_000001",
            ).stdout
        )
        self.assertEqual("shared", ex_ret["membership"])
        self.assertEqual("retained_via_alternative_source", ex_ret["changeAnalysis"]["cause"])
        self.assertEqual(3, len(ex_ret["before"]["witnesses"]))  # BIG, COMPW, VS
        self.assertEqual(2, len(ex_ret["after"]["witnesses"]))   # COMPW, VS

        ex_multi = json.loads(
            self._run_py(
                "cedar_large_branch_impact.py", "explain",
                "--jar", str(self.jar), "--run-dir", str(run_dir), "--field", str(mx["field"]),
                "--iri", big_ns + "c_000006",
            ).stdout
        )
        self.assertEqual("shared", ex_multi["membership"])
        self.assertEqual(3, len(ex_multi["before"]["witnesses"]))  # BIG whole, COMPW whole, COMPB branch
        self.assertEqual(
            {"Concept 000006", "COMP_W Distinct Label", "COMP_B Branch Label"},
            {w["label"] for w in ex_multi["before"]["witnesses"]},
        )

        ex_obs = json.loads(
            self._run_py(
                "cedar_large_branch_impact.py", "explain",
                "--jar", str(self.jar), "--run-dir", str(run_dir), "--field", str(mx["field"]),
                "--iri", big_ns + "c_000004",
            ).stdout
        )
        self.assertTrue(ex_obs["changeAnalysis"]["metadataChanged"])
        self.assertTrue(ex_obs["after"]["witnesses"][0]["obsolete"])
        self.assertEqual(big_ns + "added_000000", ex_obs["after"]["witnesses"][0]["replacedBy"])

        ex_del = json.loads(
            self._run_py(
                "cedar_large_branch_impact.py", "explain",
                "--jar", str(self.jar), "--run-dir", str(run_dir), "--field", str(mx["field"]),
                "--iri", big_ns + "c_000005",
            ).stdout
        )
        self.assertEqual("excluded", ex_del["membership"])
        self.assertEqual("masked_by_action", ex_del["changeAnalysis"]["cause"])

        ex_unchanged = json.loads(
            self._run_py(
                "cedar_large_branch_impact.py", "explain",
                "--jar", str(self.jar), "--run-dir", str(run_dir), "--field", str(mx["field"]),
                "--iri", big_ns + "c_150000",
            ).stdout
        )
        self.assertEqual("shared", ex_unchanged["membership"])
        self.assertEqual("retained_unchanged", ex_unchanged["changeAnalysis"]["cause"])
        self.assertEqual([big_ns + "c_150000"], ex_unchanged["before"]["witnesses"][0]["path"])

        # 4. Cross-check against independent cedar_ontology_delta.py + cedar_delta_controls.py!
        delta_cat = self.root / "delta_overlay.sqlite"
        large_impact.staged_overlay(catalog, staged_cand_dir, "BIG", "v1", "v2", delta_cat)
        delta_out = self.root / "delta_out"
        ref_delta = ont_delta.run(delta_cat, usage_db, obs_db, delta_out, "BIG", "v1", "v2")
        mix_delta = ont_delta.run(
            delta_cat, usage_db, obs_db, delta_out, "BIG", "v1", "v2",
            mixed_jar=self.jar, fixed=[("COMPW", "w1"), ("COMPB", "b1"), ("VS", "v1")], policy="DESCENDANTS",
        )
        ctrl = delta_controls.run(
            delta_out / ref_delta["comparison"], delta_out / mix_delta["comparison"], delta_cat, self.jar
        )
        self.assertEqual(1, ctrl["matchedFields"])
        # Exact agreement with cedar_ontology_delta.py on whole_floating AND mixed_multi_source AND dup_floating_and_pinned!
        mix_summary = json.loads((delta_out / mix_delta["comparison"] / "summary.json").read_text(encoding="utf-8"))
        mix_defs = mix_summary["impact"]["definitions"]
        self.assertEqual(wf["counts"]["added"], mix_defs[wf["fingerprint"]]["changes"]["added"])
        self.assertEqual(wf["counts"]["removed"], mix_defs[wf["fingerprint"]]["changes"]["removed"])
        self.assertEqual(mx["counts"]["added"], mix_defs[mx["fingerprint"]]["changes"]["added"])
        self.assertEqual(mx["counts"]["removed"], mix_defs[mx["fingerprint"]]["changes"]["removed"])
        self.assertEqual(2, mix_defs[mx["fingerprint"]]["changes"]["preserved"])  # c_000001 + c_000002!
        self.assertEqual(dup["counts"]["added"], mix_defs[dup["fingerprint"]]["changes"]["added"])
        self.assertEqual(dup["counts"]["removed"], mix_defs[dup["fingerprint"]]["changes"]["removed"])
        self.assertEqual(13, mix_defs[dup["fingerprint"]]["changes"]["preserved"])
        self.assertEqual("unresolved", mix_defs[by_name["mixed_missing_companion"]["fingerprint"]]["status"])

        # 5. Simulated pin upgrade (--upgrade-baseline-pins) moves pinned controls to candidate!
        out_upg = self.root / "out_wo_upg"
        res_upg = json.loads(
            self._run_py(
                "cedar_research_replay.py",
                "--database", str(usage_db),
                "--catalog", str(catalog),
                "--jar", str(self.jar),
                "--output", str(out_upg),
                "--acronym", "BIG", "--baseline", "v1", "--candidate", "v2",
                "--policy", "DESCENDANTS",
                *fixed_args,
                "--large-branches", "--large-ontologies", "--companion-evidence",
                "--staged-candidate", str(staged_cand_dir),
                "--inline-member-limit", "500",
                "--java-max-heap", "256m",
                "--upgrade-baseline-pins",
            ).stdout
        )
        self.assertEqual(2, res_upg["simulatedPinFields"])  # whole_pinned_control + dup_floating_and_pinned
        upg_rows = {
            r["name"]: r
            for r in (json.loads(l) for l in (out_upg / res_upg["run"] / "fields.jsonl").read_text().splitlines())
        }
        self.assertEqual("membership", upg_rows["whole_pinned_control"]["change"])
        self.assertEqual(13, upg_rows["whole_pinned_control"]["counts"]["removed"])
        self.assertEqual(13, upg_rows["dup_floating_and_pinned"]["counts"]["removed"])

        # 6. End-to-end staged replay (cedar_staged_impact.py analyze + check + idempotent retry)!
        staged_out = self.root / "staged_200k"
        staged_cmd = [
            "cedar_staged_impact.py", "analyze",
            "--database", str(usage_db),
            "--catalog", str(catalog),
            "--jar", str(self.jar),
            "--output", str(staged_out),
            "--acronym", "BIG",
            "--policy", "DESCENDANTS",
            *fixed_args,
            "--observations", str(obs_db),
            "--large-branches", "--large-ontologies", "--companion-evidence",
            "--inline-member-limit", "500",
            "--java-max-heap", "256m",
        ]
        staged_res = json.loads(self._run_py(*staged_cmd).stdout)
        receipt_path = staged_out / f"{staged_res['receipt']}.json"
        self.assertTrue(receipt_path.is_file())
        self.assertEqual("large-branches+large-ontologies", staged_res["mode"])
        self.assertEqual(3, staged_res["observations"]["confirmedLosingRecords"])
        self.assertIsNone(staged_res["observations"]["distinctLosingRecords"])

        # Idempotent retry of staged analyze returns the exact same receipt and run ID!
        staged_retry = json.loads(self._run_py(*staged_cmd).stdout)
        self.assertEqual(staged_res["receipt"], staged_retry["receipt"])
        self.assertEqual(staged_res["run"], staged_retry["run"])

        # Actual receipt recheck passes
        checked = json.loads(
            self._run_py(
                "cedar_staged_impact.py", "check",
                "--catalog", str(catalog),
                "--receipt", str(receipt_path),
            ).stdout
        )
        self.assertEqual(staged_res["run"], checked["run"])

        # All original inputs (live catalog, snapshots, staged candidate, refresh state, usage DB, obs DB) untouched!
        self.assertEqual(store_before, snapshot_tree_digests(store_dir))
        self.assertEqual(usage_before, file_digest(usage_db))
        self.assertEqual(obs_before, file_digest(obs_db))

    def test_queue_binds_mode_and_rechecks_companion_observations(self) -> None:
        fx = self._build_200k_staged_fixture(26_000)
        out = self.root / "queue"
        args = [
            "--database", str(fx["usage_db"]), "--catalog", str(fx["catalog"]),
            "--jar", str(self.jar), "--observations", str(fx["obs_db"]),
            "--scope", "synthetic-200k", "--acronym", "BIG", "--output", str(out),
            "--policy", "DESCENDANTS", "--fixed", "COMPW", "w1",
            "--fixed", "COMPB", "b1", "--fixed", "VS", "v1",
        ]
        options = ["--large-branches", "--large-ontologies", "--companion-evidence"]

        def job(action, *flags):
            return json.loads(self._run_py("cedar_research_queue.py", action, *args, *flags).stdout)["BIG"]

        refused = self._run_py("cedar_research_queue.py", "work", *args, "--large-ontologies", check=False)
        self.assertNotEqual(0, refused.returncode)
        self.assertFalse((out / "queue.json").exists())
        ordinary = job("poll")
        report = job("work", *options)
        self.assertEqual("current", report["status"])
        self.assertNotEqual(ordinary["event"], report["event"])
        self.assertEqual(report, job("current", *options))
        self.assertEqual(report, job("work", *options))
        receipt = json.loads((out / (report["receipt"] + ".json")).read_text())
        self.assertEqual("large-branches+large-ontologies", receipt["summary"]["mode"])
        detail = out / "runs" / report["run"] / "observations_impact.json"
        detail.write_text("{}")
        self.assertEqual("pending", job("poll", *options)["status"])
        self.assertEqual("pending", job("poll")["status"])

    def test_opt_in_refusal_legacy_preservation_tampering_and_resource_exhaustion(self) -> None:
        """Enforces --large-ontologies opt-in, rejects tampering/incompatibility/resource exhaustion, preserves legacy 1.0.0."""
        fx = self._build_200k_staged_fixture(26_000)
        store_dir = Path(fx["store_dir"])
        catalog = Path(fx["catalog"])
        staged_cand_dir = Path(fx["staged_cand_dir"])
        usage_db = Path(fx["usage_db"])
        obs_db = Path(fx["obs_db"])
        fixed_args = ["--fixed", "COMPW", "w1", "--fixed", "COMPB", "b1", "--fixed", "VS", "v1"]

        # 1. --large-ontologies without --large-branches refused in BOTH Python CLIs AND Java worker CLI
        proc_rep = self._run_py(
            "cedar_research_replay.py",
            "--database", str(usage_db), "--catalog", str(catalog), "--jar", str(self.jar),
            "--output", str(self.root / "bad_opt"), "--acronym", "BIG", "--baseline", "v1", "--candidate", "v2",
            "--policy", "DESCENDANTS", "--large-ontologies",
            check=False,
        )
        self.assertNotEqual(0, proc_rep.returncode)
        self.assertIn("--large-branches", proc_rep.stderr)

        proc_stg = self._run_py(
            "cedar_staged_impact.py", "analyze",
            "--database", str(usage_db), "--catalog", str(catalog), "--jar", str(self.jar),
            "--output", str(self.root / "bad_stg"), "--acronym", "BIG",
            "--policy", "DESCENDANTS", "--large-ontologies",
            check=False,
        )
        self.assertNotEqual(0, proc_stg.returncode)
        self.assertIn("--large-branches", proc_stg.stderr)

        proc_jvm = subprocess.run(
            ["java", "-Xmx256m", "-cp", str(self.jar), large_impact.MAIN, "--large-ontologies", str(catalog), "BIG"],
            capture_output=True, text=True, encoding="utf-8", check=False,
        )
        self.assertEqual(2, proc_jvm.returncode)
        self.assertIn("--large-branches", proc_jvm.stderr)

        # Sending largeOntologies=true in JSON to a worker started without --large-ontologies must fail!
        with self.assertRaises(RuntimeError):
            with large_impact.large_branch_evaluator(self.jar, catalog, {"BIG"}, "256m", large_ontologies=False) as eng:
                eng(
                    constraints={"ontologies": [{"acronym": "BIG"}]},
                    before={"BIG": "v1"}, after={"BIG": "v1"},
                    policy="DESCENDANTS", probes=[],
                    largeBranch={"largeOntologies": True},
                )

        # 2. Resource exhaustion: max-members below ontology size -> explicit unresolved, no fake 0
        out_maxm = self.root / "out_maxm"
        res_maxm = json.loads(
            self._run_py(
                "cedar_research_replay.py",
                "--database", str(usage_db), "--catalog", str(catalog), "--jar", str(self.jar),
                "--output", str(out_maxm), "--acronym", "BIG", "--baseline", "v1", "--candidate", "v2",
                "--policy", "DESCENDANTS", *fixed_args,
                "--large-branches", "--large-ontologies", "--companion-evidence",
                "--staged-candidate", str(staged_cand_dir),
                "--max-members", "10000", "--java-max-heap", "256m",
            ).stdout
        )
        self.assertEqual({"unresolved": 5}, res_maxm["byChange"])
        self.assertFalse(res_maxm["complete"])

        # 3. Resource exhaustion: max-temp-bytes too low -> fails cleanly with zero published artifacts
        out_disk = self.root / "out_disk"
        proc_disk = self._run_py(
            "cedar_research_replay.py",
            "--database", str(usage_db), "--catalog", str(catalog), "--jar", str(self.jar),
            "--output", str(out_disk), "--acronym", "BIG", "--baseline", "v1", "--candidate", "v2",
            "--policy", "DESCENDANTS", *fixed_args,
            "--large-branches", "--large-ontologies", "--companion-evidence",
            "--staged-candidate", str(staged_cand_dir),
            "--max-temp-bytes", "200000", "--java-max-heap", "256m",
            check=False,
        )
        self.assertNotEqual(0, proc_disk.returncode)
        self.assertEqual([], list(out_disk.iterdir()))

        # 4. Low inline-member-limit WITHOUT --companion-evidence + --observations -> limit_exceeded & unresolved observations
        out_lim = self.root / "out_lim_obs"
        res_lim = json.loads(
            self._run_py(
                "cedar_research_replay.py",
                "--database", str(usage_db), "--catalog", str(catalog), "--jar", str(self.jar),
                "--output", str(out_lim), "--acronym", "BIG", "--baseline", "v1", "--candidate", "v2",
                "--policy", "DESCENDANTS", *fixed_args,
                "--large-branches", "--large-ontologies",
                "--staged-candidate", str(staged_cand_dir),
                "--observations", str(obs_db),
                "--inline-member-limit", "500", "--java-max-heap", "256m",
            ).stdout
        )
        self.assertEqual({"unresolved": 5}, res_lim["byChange"])
        self.assertEqual("unresolved", res_lim["observations"]["status"])
        self.assertIsNone(res_lim["observations"]["distinctLosingRecords"])
        self.assertEqual(0, res_lim["observations"]["confirmedLosingRecords"])

        # 5. Tampering, incompatible evidence, stale candidate, and preservation of prior evidence
        staged_out = self.root / "staged_tamper"
        s_res = json.loads(
            self._run_py(
                "cedar_staged_impact.py", "analyze",
                "--database", str(usage_db), "--catalog", str(catalog), "--jar", str(self.jar),
                "--output", str(staged_out), "--acronym", "BIG", "--policy", "DESCENDANTS",
                *fixed_args, "--observations", str(obs_db),
                "--large-branches", "--large-ontologies", "--companion-evidence",
                "--inline-member-limit", "500", "--java-max-heap", "256m",
            ).stdout
        )
        receipt = staged_out / f"{s_res['receipt']}.json"
        run_dir = staged_out / "runs" / s_res["run"]
        # Tamper companion evidence mode (recomputing companion digest only to test incompatible manifest check)
        tamper_copy = self.root / "incompatible_run"
        shutil.copytree(run_dir, tamper_copy)
        ev_man_path = next((tamper_copy / "evidence").glob("*/manifest.json"))
        ev_man = json.loads(ev_man_path.read_text(encoding="utf-8"))
        ev_man["schemaVersion"] = 99
        ev_man_path.write_text(json.dumps(ev_man, indent=2) + "\n", encoding="utf-8")
        run_rep = json.loads((tamper_copy / "manifest.json").read_text(encoding="utf-8"))
        run_rep["companionResults"][ev_man_path.relative_to(tamper_copy).as_posix()] = file_digest(ev_man_path)
        (tamper_copy / "manifest.json").write_text(json.dumps(run_rep, indent=2) + "\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Unsupported companion evidence schemaVersion"):
            large_impact.verify_companion_results(tamper_copy, run_rep)

        # Tampering an existing run causes retry to fail WITHOUT overwriting prior manifest!
        orig_manifest_bytes = (run_dir / "manifest.json").read_bytes()
        ev_added = next((run_dir / "evidence").glob("*/added.jsonl"))
        orig_added_bytes = ev_added.read_bytes()
        ev_added.write_text('"tampered"\n', encoding="utf-8")
        chk_tampered = self._run_py(
            "cedar_staged_impact.py", "check", "--catalog", str(catalog), "--receipt", str(receipt), check=False
        )
        self.assertNotEqual(0, chk_tampered.returncode)
        # Restore and verify stale staged candidate (changed raw.owl) also fails check
        ev_added.write_bytes(orig_added_bytes)
        self.assertEqual(orig_manifest_bytes, (run_dir / "manifest.json").read_bytes())
        (staged_cand_dir / "raw.owl").write_bytes(b"stale-modified-bytes")
        chk_stale = self._run_py(
            "cedar_staged_impact.py", "check", "--catalog", str(catalog), "--receipt", str(receipt), check=False
        )
        self.assertNotEqual(0, chk_stale.returncode)

        # 6. Preservation of unchanged legacy 1.0.0 saved run & companion evidence
        # Build a small 1.1.0 large-branches run, transform its saved files into exact 1.0.0 format,
        # then verify cedar_large_branch_impact.py reads and verifies it with zero hash changes!
        small_store = self.root / "legacy_store"
        small_store.mkdir()
        small_cat = small_store / "catalog.sqlite"
        c_old, e_old = write_snapshot(small_store / "S-v1.sqlite", [("urn:s:1", "One", 0, None), ("urn:s:2", "Two", 0, None)], [])
        c_new, e_new = write_snapshot(small_store / "S-v2.sqlite", [("urn:s:1", "One", 0, None), ("urn:s:3", "Three", 0, None)], [])
        with closing(sqlite3.connect(small_cat)) as db:
            db.executescript(CATALOG_SCHEMA)
            register_snapshot(db, "S", "v1", "S-v1.sqlite", class_count=c_old, edge_count=e_old, set_latest=True)
            register_snapshot(db, "S", "v2", "S-v2.sqlite", class_count=c_new, edge_count=e_new, submission_id=2)
            db.commit()
        leg_drafts = self.root / "leg_drafts"
        leg_drafts.mkdir()
        (leg_drafts / "leg.json").write_text(
            json.dumps({
                "@id": "http://example.org/templates/leg",
                "properties": {"f": {"schema:name": "f", "_valueConstraints": {"ontologies": [{"acronym": "S"}]}}},
            }),
            encoding="utf-8",
        )
        leg_usage = self.root / "leg_usage"
        usage.build(leg_usage, "leg-scope", folder=leg_drafts)
        leg_out = self.root / "leg_out"
        leg_res = json.loads(
            self._run_py(
                "cedar_research_replay.py",
                "--database", str(leg_usage / "active.sqlite"),
                "--catalog", str(small_cat),
                "--jar", str(self.jar),
                "--output", str(leg_out),
                "--acronym", "S", "--baseline", "v1", "--candidate", "v2",
                "--policy", "DESCENDANTS", "--large-branches", "--companion-evidence",
            ).stdout
        )
        leg_run_dir = leg_out / leg_res["run"]
        # Convert saved evidence & run manifest to authentic 1.0.0 schema
        fp_dir = next((leg_run_dir / "evidence").iterdir())
        with closing(sqlite3.connect(fp_dir / "evidence.sqlite")) as edb:
            edb.execute("UPDATE meta SET value='1.0.0' WHERE key='engine_version'")
            edb.execute("DELETE FROM meta WHERE key IN ('mode','allow_large_ontologies','worker_identity_json','effective_limits_json','ordered_inputs_sha256')")
            edb.commit()
        ev_sum = json.loads((fp_dir / "summary.json").read_text(encoding="utf-8"))
        ev_sum.pop("mode", None)
        ev_sum.pop("largeOntologies", None)
        (fp_dir / "summary.json").write_text(json.dumps(ev_sum, indent=2) + "\n", encoding="utf-8")
        ev_m = json.loads((fp_dir / "manifest.json").read_text(encoding="utf-8"))
        ev_m["engineVersion"] = "1.0.0"
        ev_m.pop("mode", None)
        ev_m.pop("worker", None)
        ev_m["request"].pop("largeOntologies", None)
        ev_m["request"].pop("probes", None)
        ev_m["inputs"].pop("orderedSources", None)
        ev_m["inputs"].pop("orderedInputsSha256", None)
        for k in ("allowLargeOntologies", "maxCycleWarnings", "effectiveWholeOntologyConceptLimit", "wholeOntologyPageSize"):
            ev_m["limits"].pop(k, None)
        ev_m["outputs"]["summary.json"] = file_digest(fp_dir / "summary.json")
        ev_m["outputs"]["evidence.sqlite"] = file_digest(fp_dir / "evidence.sqlite")
        (fp_dir / "manifest.json").write_text(json.dumps(ev_m, indent=2) + "\n", encoding="utf-8")

        run_m = json.loads((leg_run_dir / "manifest.json").read_text(encoding="utf-8"))
        for k in ("largeOntologies", "mode", "effectiveBudgets", "worker", "orderedInputs"):
            run_m["manifest"]["largeBranch"].pop(k, None)
        run_m["run"] = digest(encoded(run_m["manifest"]).encode())
        run_m["companionResults"] = large_impact.collect_companion_digests(leg_run_dir)
        (leg_run_dir / "manifest.json").write_text(json.dumps(run_m, indent=2, sort_keys=True) + "\n", encoding="utf-8")

        leg_digests_before = snapshot_tree_digests(leg_run_dir)
        v_leg = json.loads(
            self._run_py(
                "cedar_large_branch_impact.py", "verify",
                "--jar", str(self.jar),
                "--run-dir", str(leg_run_dir),
                "--fingerprint", fp_dir.name,
                "--catalog", str(small_cat),
                "--verify-jsonl",
            ).stdout
        )
        self.assertTrue(v_leg["valid"], f"Legacy 1.0.0 failed verify: {v_leg}")
        self.assertEqual("1.0.0", v_leg["engineVersion"])
        ex_leg = json.loads(
            self._run_py(
                "cedar_large_branch_impact.py", "explain",
                "--jar", str(self.jar),
                "--run-dir", str(leg_run_dir),
                "--fingerprint", fp_dir.name,
                "--iri", "urn:s:2",
            ).stdout
        )
        self.assertEqual("removed", ex_leg["membership"])
        self.assertEqual(leg_digests_before, snapshot_tree_digests(leg_run_dir))


if __name__ == "__main__":
    unittest.main()
