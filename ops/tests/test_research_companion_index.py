#!/usr/bin/env python3
"""Acceptance, parity, security, resilience, and 200k-concept scale tests for companion index import.

Tests ``cedar_research_index.py --companion-jar`` and ``cedar_companion_index.py`` offline with
synthetic catalogs, snapshots, template corpora, the shaded terminology-server JAR, and the
sibling ``cedar-research`` probe driver. Reuses fixture helpers from
``test_research_whole_ontology_impact.py`` without modifying it.
"""

from __future__ import annotations

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from typing import Any
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
TERMINOLOGY_DIR = TESTS_DIR.parent / "terminology"
for _p in (str(TERMINOLOGY_DIR), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import cedar_companion_index as cci  # noqa: E402
import cedar_research_index as cri  # noqa: E402
import cedar_usage_index as usage  # noqa: E402
from cedar_usage_index import digest, encoded, file_digest  # noqa: E402
from test_research_large_branch_impact import (  # noqa: E402
    CATALOG_SCHEMA,
    find_shaded_jar,
    register_snapshot,
    snapshot_tree_digests,
    write_snapshot,
)
from test_research_whole_ontology_impact import (  # noqa: E402
    sql_oracle_whole_diff,
    write_fast_whole_snapshot,
)


def _find_research_server_dir() -> Path | None:
    candidate = Path(__file__).resolve().parents[3] / "cedar-research" / "server"
    if (candidate / "evidence" / "probe.sh").is_file() and (
        candidate / "target" / "cedar-terminology-research.jar"
    ).is_file():
        return candidate
    return None


def _rehash_run_manifest(run_dir: Path, report: dict[str, Any]) -> dict[str, Any]:
    """Recompute run ID, results hashes, and companionResults for an edited synthetic run."""
    report["run"] = cri._canonical_run_id(report["manifest"])
    report["results"] = {
        "fields.jsonl": file_digest(run_dir / "fields.jsonl"),
        "evaluations.jsonl": file_digest(run_dir / "evaluations.jsonl"),
    }
    comp: dict[str, str] = {}
    ev_root = run_dir / "evidence"
    if ev_root.is_dir():
        for p in sorted(ev_root.rglob("*")):
            if p.is_file() and not p.is_symlink():
                comp[p.relative_to(run_dir).as_posix()] = file_digest(p)
    obs_file = run_dir / "observations_impact.json"
    if obs_file.is_file() and not obs_file.is_symlink():
        comp["observations_impact.json"] = file_digest(obs_file)
    if comp:
        report["companionResults"] = comp
    else:
        report.pop("companionResults", None)
    (run_dir / "manifest.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return report


def _normalize_field_row(row: dict[str, Any]) -> dict[str, Any]:
    """Strip companion-replay-only advisory keys when comparing logical rows to an ordinary run."""
    return {k: v for k, v in row.items() if k not in ("companionEvidence", "inlineMode", "counts")}


def _normalize_side_view(view: dict[str, Any]) -> dict[str, Any]:
    """Strip run ID and companionEvidence provenance when comparing forced-companion to ordinary."""
    out = {k: v for k, v in view.items() if k not in ("run", "companionEvidence")}
    if "field" in out and isinstance(out["field"], dict):
        out["field"] = _normalize_field_row(out["field"])
    return out


class CompanionWorkerTests(unittest.TestCase):
    def test_unresponsive_exporter_is_reaped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "stage.sqlite"
            target.touch()
            child = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(60)"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            with child, mock.patch.object(cci.subprocess, "Popen", return_value=child):
                with self.assertRaisesRegex(cci.CompanionImportError, "timed out"):
                    with cci.companion_export_worker(
                        jar_path=target, target_db=target, java_max_heap="256m",
                        max_temp_bytes=65536, sqlite_cache_kib=1024, timeout_seconds=1,
                    ) as export:
                        export({})
                self.assertIsNotNone(child.poll())


class CompanionIndexAcceptanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.jar = find_shaded_jar()
        if cls.jar is None:
            raise unittest.SkipTest("Shaded cedar-terminology-server-application JAR not built")
        cls.scripts_dir = TERMINOLOGY_DIR
        cls.research_server = _find_research_server_dir()

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def _run_py(self, script_name: str, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        cmd = [sys.executable, "-B", str(self.scripts_dir / script_name), *args]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", check=False)
        if check and proc.returncode != 0:
            self.fail(
                f"{script_name} failed ({proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
            )
        return proc

    def _build_small_mixed_corpus(self) -> dict[str, Any]:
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
            (ns_a + "grand", "A Grandchild", 0, None),
            (ns_a + "leaf_empty_before", "Leaf Empty Before", 0, None),
            (ns_a + "caf\u00e9", "Caf\u00e9 Term", 0, None),
            (ns_a + "A%20B", "Percent Space", 0, None),
        ]
        a_v1_e = [
            (ns_a + "child", ns_a + "root", "rdfs:subClassOf"),
            (ns_a + "grand", ns_a + "child", "rdfs:subClassOf"),
        ]
        a_v2_c = [
            (ns_a + "relabel", "New Label", 0, None),
            (ns_a + "obsoleted", "Now Obsolete", 1, ns_a + "added"),
            (ns_a + "masked", "Masked Term", 0, None),
            (ns_a + "shared_multi", "Label From A", 0, None),
            (ns_a + "root", "A Root", 0, None),
            (ns_a + "child", "A Child", 0, None),
            (ns_a + "grand", "A Grandchild", 0, None),
            (ns_a + "leaf_empty_before", "Leaf Empty Before", 0, None),
            (ns_a + "new_under_leaf", "New Under Leaf", 0, None),
            (ns_a + "caf\u00e9", "Caf\u00e9 Term", 0, None),
            (ns_a + "A%20B", "Percent Space", 0, None),
            (ns_a + "added", "Added Term", 0, None),
        ]
        a_v2_e = [
            (ns_a + "child", ns_a + "root", "rdfs:subClassOf"),
            (ns_a + "grand", ns_a + "root", "rdfs:subClassOf"),  # path changed
            (ns_a + "new_under_leaf", ns_a + "leaf_empty_before", "rdfs:subClassOf"),
        ]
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
            (ns_a + "retained_alt", "VS Retaining Copy", 0, None),
        ]
        vs_e = [
            (ns_vs + "m1", ns_vs + "set", "skos:broader"),
            (ns_a + "retained_alt", ns_vs + "set", "skos:broader"),
        ]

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
            register_snapshot(
                db, "VSC", "v1", "VSC-v1.sqlite", kind="value_set_collection", class_count=cv, edge_count=ev, set_latest=True
            )
            register_snapshot(db, "EMPTY", "e1", "EMPTY-e1.sqlite", class_count=ce, edge_count=ee, set_latest=True)
            db.commit()

        mixed_vc = {
            "ontologies": [{"acronym": "ONTA"}, {"acronym": "ONTB"}],
            "branches": [{"acronym": "ONTB", "uri": ns_b + "root"}, {"acronym": "ONTA", "uri": ns_a + "root"}],
            "valueSets": [{"vsCollection": "VSC", "uri": ns_vs + "set"}],
            "classes": [{"source": "ONTB", "uri": ns_b + "scalar"}],
            "actions": [
                {"action": "delete", "termUri": ns_a + "masked", "source": "ONTA"},
                {"action": "move", "termUri": ns_b + "moved", "source": "ONTB", "to": 0},
            ],
            "defaultValue": {"termUri": ns_a + "retained_alt"},
        }
        drafts = self.root / "small_drafts"
        drafts.mkdir()
        tpl = {
            "@id": "http://example.org/templates/small-companion",
            "properties": {
                "mixed_primary": {"schema:name": "mixed_primary", "_valueConstraints": mixed_vc},
                # Identical definition fingerprint repeated across a second field occurrence!
                "mixed_repeated": {"schema:name": "mixed_repeated", "_valueConstraints": mixed_vc},
                "fixed_pin_only": {
                    "schema:name": "fixed_pin_only",
                    "_valueConstraints": {
                        "ontologies": [{"acronym": "ONTA", "version": {"id": "v1"}}],
                        "defaultValue": {"termUri": ns_a + "lost"},
                    },
                },
                "empty_before_branch": {
                    "schema:name": "empty_before_branch",
                    "_valueConstraints": {
                        "branches": [{"acronym": "ONTA", "uri": ns_a + "leaf_empty_before"}],
                    },
                },
                "empty_both_sides": {
                    "schema:name": "empty_both_sides",
                    "_valueConstraints": {
                        "ontologies": [{"acronym": "EMPTY"}],
                        "branches": [{"acronym": "ONTA", "uri": ns_a + "leaf_empty_before", "version": {"id": "v1"}}],
                    },
                },
                "partial_missing_companion": {
                    "schema:name": "partial_missing_companion",
                    "_valueConstraints": {
                        "branches": [
                            {"acronym": "ONTA", "uri": ns_a + "root"},
                            {"acronym": "MISSING_ONT", "uri": "http://example.org/MISS/root"},
                        ],
                    },
                },
                "unavailable_missing_target": {
                    "schema:name": "unavailable_missing_target",
                    "_valueConstraints": {
                        "branches": [
                            {"acronym": "ONTA", "uri": ns_a + "no_such_root"},
                        ],
                    },
                },
            },
        }
        (drafts / "t_small.json").write_text(json.dumps(tpl), encoding="utf-8")
        usage_out = self.root / "small_usage"
        usage.build(usage_out, "synth-companion-small", folder=drafts)
        return dict(
            store=store,
            catalog=catalog,
            usage_db=usage_out / "active.sqlite",
            ns_a=ns_a,
            ns_b=ns_b,
            ns_vs=ns_vs,
        )

    def test_forced_companion_vs_ordinary_parity_both_policies_and_dedup(self) -> None:
        """Forced-companion index matches ordinary index on all fields, sides, counts, checks, and ordered members."""
        fx = self._build_small_mixed_corpus()
        ns_a = fx["ns_a"]
        ns_b = fx["ns_b"]

        for policy in ("DESCENDANTS", "INCLUSIVE"):
            for upgrade in (False, True):
                out_ord = self.root / f"ord_{policy}_{upgrade}"
                out_cmp = self.root / f"cmp_{policy}_{upgrade}"
                common = [
                    "--database", str(fx["usage_db"]),
                    "--catalog", str(fx["catalog"]),
                    "--jar", str(self.jar),
                    "--acronym", "ONTA", "--baseline", "v1", "--candidate", "v2",
                    "--policy", policy,
                    "--fixed", "ONTB", "b1",
                    "--fixed", "VSC", "v1",
                    "--fixed", "EMPTY", "e1",
                ]
                if upgrade:
                    common.append("--upgrade-baseline-pins")

                r_ord = json.loads(self._run_py("cedar_research_replay.py", *common, "--output", str(out_ord)).stdout)
                r_cmp = json.loads(
                    self._run_py(
                        "cedar_research_replay.py", *common, "--output", str(out_cmp),
                        "--large-branches", "--large-ontologies", "--companion-evidence",
                        "--inline-member-limit", "0", "--java-max-heap", "256m",
                    ).stdout
                )
                ord_run_dir = out_ord / r_ord["run"]
                cmp_run_dir = out_cmp / r_cmp["run"]
                cmp_before_tree = snapshot_tree_digests(cmp_run_dir)

                ord_db = self.root / f"idx_ord_{policy}_{upgrade}.sqlite"
                cmp_db = self.root / f"idx_cmp_{policy}_{upgrade}.sqlite"
                legacy_stub_db = self.root / f"idx_stub_{policy}_{upgrade}.sqlite"

                built_ord = cri.build(ord_run_dir, ord_db)
                # Without --companion-jar, ordinary build keeps legacy stub honesty!
                built_stub = cri.build(cmp_run_dir, legacy_stub_db)
                self.assertNotIn("companion", built_stub)

                # With --companion-jar, companion stubs are verified and materialized!
                built_cmp = cri.build(
                    cmp_run_dir,
                    cmp_db,
                    companion_jar=self.jar,
                    java_max_heap="256m",
                )
                self.assertEqual(built_cmp["run"], r_cmp["run"])
                self.assertEqual(built_cmp["fields"], built_ord["fields"])
                self.assertEqual(built_cmp["evaluations"], built_ord["evaluations"])
                self.assertGreaterEqual(built_cmp["companion"]["importedDefinitions"], 4)

                # Source companion run directory MUST remain 100% untouched!
                self.assertEqual(cmp_before_tree, snapshot_tree_digests(cmp_run_dir))

                if os.name == "posix":
                    self.assertEqual(stat.S_IMODE(cmp_db.stat().st_mode), 0o600)

                # Compare ALL fields (order, change, default, floating, pointer, name)
                ord_fields = cri.inspect(ord_db, limit=250)
                cmp_fields = cri.inspect(cmp_db, limit=250)
                self.assertEqual(ord_fields["total"], cmp_fields["total"])
                self.assertEqual(
                    [_normalize_field_row(f) for f in ord_fields["fields"]],
                    [_normalize_field_row(f) for f in cmp_fields["fields"]],
                )

                # Compare EVERY field's before & after sides (status, sources, diagnostics, checks, coverage, changes, ordered members!)
                by_name = {f["name"]: f for f in cmp_fields["fields"]}
                for f in cmp_fields["fields"]:
                    fid = f["field"]
                    for side in ("before", "after"):
                        m_ord = cri.inspect(ord_db, field=fid, side=side, limit=250)
                        m_cmp = cri.inspect(cmp_db, field=fid, side=side, limit=250)
                        self.assertEqual(
                            _normalize_side_view(m_ord),
                            _normalize_side_view(m_cmp),
                            f"Parity mismatch on {f['name']} side={side} policy={policy} upgrade={upgrade}",
                        )
                        self.assertEqual(list(m_ord["members"].keys()), list(m_cmp["members"].keys()))

                # Confirm legacy stub WITHOUT --companion-jar stayed partial/null on mixed_primary
                stub_mx = cri.inspect(legacy_stub_db, field=by_name["mixed_primary"]["field"], side="before")
                self.assertEqual("partial", stub_mx["status"])
                self.assertIsNone(stub_mx["changes"]["added"])
                self.assertEqual({}, stub_mx["members"])

                # Confirm verified empty side vs partial side vs unavailable side
                m_empty_before = cri.inspect(cmp_db, field=by_name["empty_before_branch"]["field"], side="before")
                if policy == "DESCENDANTS":
                    self.assertEqual("complete", m_empty_before["status"])
                    self.assertEqual(0, m_empty_before["total"])
                    self.assertEqual(1, m_empty_before["changes"]["added"])
                else:
                    self.assertEqual("complete", m_empty_before["status"])
                    self.assertEqual(1, m_empty_before["total"])

                m_partial = cri.inspect(cmp_db, field=by_name["partial_missing_companion"]["field"], side="before")
                self.assertEqual("partial", m_partial["status"])
                self.assertGreater(m_partial["total"], 0)
                for k in cri.DIFFERENCE_ARRAY_KEYS:
                    self.assertIsNone(m_partial["changes"][k])

                m_unavail = cri.inspect(cmp_db, field=by_name["unavailable_missing_target"]["field"], side="before")
                self.assertEqual("unavailable", m_unavail["status"])
                self.assertEqual(0, m_unavail["total"])
                for k in cri.DIFFERENCE_ARRAY_KEYS:
                    self.assertIsNone(m_unavail["changes"][k])

                # Confirm reverse lookup parity on rescued term, lost term, Unicode term, moved term, masked term
                for term in (
                    ns_a + "retained_alt",
                    ns_a + "lost",
                    ns_a + "caf\u00e9",
                    ns_a + "A%20B",
                    ns_b + "moved",
                    ns_a + "masked",
                ):
                    r_o = cri.inspect(ord_db, term=term, limit=250)
                    r_c = cri.inspect(cmp_db, term=term, limit=250)
                    self.assertEqual(r_o["total"], r_c["total"], f"term={term}")
                    self.assertEqual(
                        [_normalize_field_row(x) for x in r_o["fields"]],
                        [_normalize_field_row(x) for x in r_c["fields"]],
                    )

                # Confirm ONE copy per definition in member_evidence even for repeated mixed_primary/mixed_repeated,
                # verbatim manifest_json preservation, and auditable provenance without host paths!
                with closing(sqlite3.connect(f"{cmp_db.resolve().as_uri()}?mode=ro", uri=True)) as conn:
                    mx_fp = by_name["mixed_primary"]["fingerprint"]
                    self.assertEqual(mx_fp, by_name["mixed_repeated"]["fingerprint"])
                    fp_field_cnt = conn.execute(
                        "SELECT COUNT(*) FROM fields WHERE fingerprint = ?", (mx_fp,)
                    ).fetchone()[0]
                    self.assertEqual(2, fp_field_cnt)
                    stored_retained = conn.execute(
                        "SELECT COUNT(*) FROM member_evidence WHERE fingerprint = ? AND iri = ?",
                        (mx_fp, ns_a + "retained_alt"),
                    ).fetchone()[0]
                    self.assertEqual(2, stored_retained)  # once for before, once for after — NOT 4!

                    meta_row = conn.execute(
                        "SELECT run_id, manifest_json FROM run_meta WHERE id = 1"
                    ).fetchone()
                    self.assertEqual(r_cmp["run"], meta_row[0])
                    self.assertEqual((cmp_run_dir / "manifest.json").read_text(encoding="utf-8"), meta_row[1])

                    imp_row = conn.execute(
                        "SELECT importer_version, run_id, companion_jar_sha256, java_max_heap, "
                        "imported_definitions, total_definitions FROM companion_import WHERE id = 1"
                    ).fetchone()
                    self.assertEqual(cci.IMPORTER_VERSION, imp_row[0])
                    self.assertEqual(r_cmp["run"], imp_row[1])
                    self.assertEqual(file_digest(self.jar), imp_row[2])
                    self.assertEqual("256m", imp_row[3])
                    self.assertEqual(built_cmp["companion"]["importedDefinitions"], imp_row[4])
                    self.assertEqual(built_cmp["evaluations"], imp_row[5])

                    # Ensure no host paths leaked into companion_import or evaluation_sides.metadata_json
                    root_str = str(self.root)
                    for (mj,) in conn.execute("SELECT metadata_json FROM evaluation_sides"):
                        self.assertNotIn(root_str, mj)

        # Standalone operation after deleting source run directory + read-only chmod 0o400
        last_cmp_run = self.root / "cmp_INCLUSIVE_True" / r_cmp["run"]
        last_cmp_db = self.root / "idx_cmp_INCLUSIVE_True.sqlite"
        shutil.rmtree(last_cmp_run)
        self.assertFalse(last_cmp_run.exists())
        if os.name == "posix":
            os.chmod(last_cmp_db, 0o400)
        try:
            res = cri.inspect(last_cmp_db, term=ns_a + "retained_alt")
            self.assertEqual(3, res["total"])  # mixed_primary, mixed_repeated, fixed_pin_only
            mx_res = next(f for f in res["fields"] if f["name"] == "mixed_primary")
            self.assertEqual(3, len(mx_res["evidence"]["before"]["paths"]))
            self.assertEqual(2, len(mx_res["evidence"]["after"]["paths"]))
        finally:
            if os.name == "posix":
                os.chmod(last_cmp_db, 0o600)

    def test_security_tampering_swaps_missing_companion_limit_exceeded_mutation_and_interrupted_retry(self) -> None:
        """Rejects missing companion, stale checksums, swaps, bad paths, symlinks, mutation, and preserves existing DB on failure/interrupt."""
        fx = self._build_small_mixed_corpus()

        out_desc = self.root / "run_desc"
        out_incl = self.root / "run_incl"
        out_lim = self.root / "run_limit_exceeded"
        base_args = [
            "--database", str(fx["usage_db"]),
            "--catalog", str(fx["catalog"]),
            "--jar", str(self.jar),
            "--acronym", "ONTA", "--baseline", "v1", "--candidate", "v2",
            "--fixed", "ONTB", "b1", "--fixed", "VSC", "v1", "--fixed", "EMPTY", "e1",
            "--large-branches", "--large-ontologies", "--inline-member-limit", "0", "--java-max-heap", "256m",
        ]
        r_desc = json.loads(
            self._run_py("cedar_research_replay.py", *base_args, "--policy", "DESCENDANTS", "--companion-evidence", "--output", str(out_desc)).stdout
        )
        r_incl = json.loads(
            self._run_py("cedar_research_replay.py", *base_args, "--policy", "INCLUSIVE", "--companion-evidence", "--output", str(out_incl)).stdout
        )
        # Run WITHOUT --companion-evidence -> inlineMode == limit_exceeded (must NEVER be promoted!)
        r_lim = json.loads(
            self._run_py("cedar_research_replay.py", *base_args, "--policy", "DESCENDANTS", "--output", str(out_lim)).stdout
        )

        run_desc = out_desc / r_desc["run"]
        run_incl = out_incl / r_incl["run"]
        run_lim = out_lim / r_lim["run"]

        # 0. Companion-only option without --companion-jar rejected cleanly
        with self.assertRaises(cri.ResearchIndexError):
            cri.build(run_desc, self.root / "no_jar.sqlite", java_max_heap="256m")

        # 1. limit_exceeded run with --companion-jar MUST stay unavailable with 0 members and null diffs (NEVER promoted!)
        lim_db = self.root / "lim.sqlite"
        lim_built = cri.build(run_lim, lim_db, companion_jar=self.jar)
        self.assertEqual(0, lim_built["companion"]["importedDefinitions"])
        lim_fields = cri.inspect(lim_db, limit=50)["fields"]
        by_name_lim = {f["name"]: f for f in lim_fields}
        m_lim = cri.inspect(lim_db, field=by_name_lim["mixed_primary"]["field"], side="before")
        self.assertEqual("unavailable", m_lim["status"])
        self.assertEqual(0, m_lim["total"])
        self.assertIsNone(m_lim["changes"]["added"])

        # Pick two distinct companion fingerprints from run_desc
        desc_rows = [json.loads(l) for l in (run_desc / "fields.jsonl").read_text().splitlines()]
        fp_mixed = next(r["fingerprint"] for r in desc_rows if r["name"] == "mixed_primary")
        fp_pin = next(r["fingerprint"] for r in desc_rows if r["name"] == "fixed_pin_only")

        # 2. Missing companion file (evidence.sqlite removed)
        missing_run = self.root / "bad_missing"
        shutil.copytree(run_desc, missing_run)
        (missing_run / "evidence" / fp_mixed / "evidence.sqlite").unlink()
        with self.assertRaises(cri.ResearchIndexError):
            cri.build(missing_run, self.root / "bad_missing.sqlite", companion_jar=self.jar)

        # 3. Missing companionResults altogether (even with recomputed run ID)
        no_comp_run = self.root / "bad_no_comp_results"
        shutil.copytree(run_desc, no_comp_run)
        shutil.rmtree(no_comp_run / "evidence")
        rep = json.loads((no_comp_run / "manifest.json").read_text())
        rep.pop("companionResults", None)
        (no_comp_run / "manifest.json").write_text(json.dumps(rep, indent=2, sort_keys=True) + "\n")
        with self.assertRaises(cri.ResearchIndexError):
            cri.build(no_comp_run, self.root / "bad_no_comp.sqlite", companion_jar=self.jar)

        # 4. Stale checksum in companion evidence.sqlite
        stale_run = self.root / "bad_stale"
        shutil.copytree(run_desc, stale_run)
        with (stale_run / "evidence" / fp_mixed / "added.jsonl").open("ab") as fh:
            fh.write(b"\n")
        with self.assertRaises(cri.ResearchIndexError):
            cri.build(stale_run, self.root / "bad_stale.sqlite", companion_jar=self.jar)

        # 5. Swapped evidence between two definitions in the same run (even with recomputed companionResults!)
        swap_def_run = self.root / "bad_swap_def"
        shutil.copytree(run_desc, swap_def_run)
        shutil.rmtree(swap_def_run / "evidence" / fp_mixed)
        shutil.copytree(run_desc / "evidence" / fp_pin, swap_def_run / "evidence" / fp_mixed)
        _rehash_run_manifest(swap_def_run, json.loads((swap_def_run / "manifest.json").read_text()))
        with self.assertRaises(cri.ResearchIndexError):
            cri.build(swap_def_run, self.root / "bad_swap_def.sqlite", companion_jar=self.jar)

        # 6. Swapped evidence from ANOTHER run (INCLUSIVE evidence substituted into DESCENDANTS run, recomputed hashes!)
        swap_run = self.root / "bad_swap_run"
        shutil.copytree(run_desc, swap_run)
        shutil.rmtree(swap_run / "evidence" / fp_mixed)
        shutil.copytree(run_incl / "evidence" / fp_mixed, swap_run / "evidence" / fp_mixed)
        _rehash_run_manifest(swap_run, json.loads((swap_run / "manifest.json").read_text()))
        with self.assertRaises(cri.ResearchIndexError):
            cri.build(swap_run, self.root / "bad_swap_run.sqlite", companion_jar=self.jar)

        # 7. Invalid / traversal path in companionResults
        trav_run = self.root / "bad_traversal"
        shutil.copytree(run_desc, trav_run)
        rep_t = json.loads((trav_run / "manifest.json").read_text())
        rep_t["companionResults"]["evidence/../fields.jsonl"] = rep_t["results"]["fields.jsonl"]
        (trav_run / "manifest.json").write_text(json.dumps(rep_t, indent=2, sort_keys=True) + "\n")
        with self.assertRaises(cri.ResearchIndexError):
            cri.build(trav_run, self.root / "bad_trav.sqlite", companion_jar=self.jar)

        # 8. Symlinked companion file & symlinked evidence dir rejected
        if os.name == "posix":
            output_link = self.root / "dangling.sqlite"
            output_link.symlink_to(self.root / "missing.sqlite")
            with self.assertRaises(cri.ResearchIndexError):
                cri.build(run_desc, output_link, companion_jar=self.jar)
            self.assertTrue(output_link.is_symlink())
            sym_run = self.root / "bad_symlink"
            shutil.copytree(run_desc, sym_run)
            ev_file = sym_run / "evidence" / fp_mixed / "evidence.sqlite"
            moved_target = self.root / "external_ev.sqlite"
            ev_file.rename(moved_target)
            ev_file.symlink_to(moved_target)
            with self.assertRaises(cri.ResearchIndexError):
                cri.build(sym_run, self.root / "bad_sym.sqlite", companion_jar=self.jar)

        # 9. Output path inside run_dir or overwriting companion JAR rejected
        with self.assertRaises(cri.ResearchIndexError):
            cri.build(run_desc, run_desc / "evidence" / "leak.sqlite", companion_jar=self.jar)
        with self.assertRaises(cri.ResearchIndexError):
            cri.build(run_desc, self.jar, companion_jar=self.jar)

        # 10. Publish an existing valid index, then test:
        #     (a) mutation during build
        #     (b) disk limit exceeded
        #     (c) interrupted build (KeyboardInterrupt AND real subprocess SIGTERM)
        #     (d) deterministic retry!
        pub_db = self.root / "published" / "active.sqlite"
        cri.build(run_desc, pub_db, companion_jar=self.jar)
        original_bytes = pub_db.read_bytes()
        entries_before = set(pub_db.parent.iterdir())

        # 10a. Mutation during build: mutate a companion file immediately after Phase 2 export finishes!
        mut_run = self.root / "mut_during_build"
        shutil.copytree(run_desc, mut_run)
        orig_worker = cci.companion_export_worker

        from contextlib import contextmanager

        @contextmanager
        def mutating_worker(*args: Any, **kwargs: Any):
            with orig_worker(*args, **kwargs) as export_one:
                yield export_one
            # Mutate companion summary right before Phase 3 finalization & publication
            (mut_run / "evidence" / fp_mixed / "summary.json").write_text("{}\n", encoding="utf-8")

        with mock.patch.object(cci, "companion_export_worker", side_effect=mutating_worker):
            with self.assertRaisesRegex(cri.ResearchIndexError, "changed during build"):
                cri.build(mut_run, pub_db, companion_jar=self.jar)
        self.assertEqual(original_bytes, pub_db.read_bytes())
        self.assertEqual(entries_before, set(pub_db.parent.iterdir()))

        # 10b. Disk budget exceeded preserves existing published index and leaves zero temp files
        with self.assertRaises(cri.ResearchIndexError):
            cri.build(run_desc, pub_db, companion_jar=self.jar, max_temp_bytes=65_536)
        self.assertEqual(original_bytes, pub_db.read_bytes())
        self.assertEqual(entries_before, set(pub_db.parent.iterdir()))

        # 10c. Interrupted build (KeyboardInterrupt mid-export) cleans up temp DB, kills worker, preserves pub_db!
        @contextmanager
        def interrupting_worker(*args: Any, **kwargs: Any):
            with orig_worker(*args, **kwargs) as export_one:
                count = 0

                def _interrupting(req: dict[str, Any]) -> dict[str, Any]:
                    nonlocal count
                    count += 1
                    if count == 2:
                        raise KeyboardInterrupt("simulated operator interrupt")
                    return export_one(req)

                yield _interrupting

        with mock.patch.object(cci, "companion_export_worker", side_effect=interrupting_worker):
            with self.assertRaises(KeyboardInterrupt):
                cri.build(run_desc, pub_db, companion_jar=self.jar)
        self.assertEqual(original_bytes, pub_db.read_bytes())
        self.assertEqual(entries_before, set(pub_db.parent.iterdir()))

        # Real CLI subprocess interrupted with SIGTERM preserves pub_db and leaves zero temp files
        if os.name == "posix":
            proc = subprocess.Popen(
                [
                    sys.executable, "-B", str(self.scripts_dir / "cedar_research_index.py"),
                    "build", "--run-dir", str(run_desc), "--output", str(pub_db),
                    "--companion-jar", str(self.jar),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                time.sleep(0.05)
                if proc.poll() is None:
                    proc.send_signal(signal.SIGTERM)
                proc.wait(timeout=10)
            finally:
                if proc.stdout is not None:
                    proc.stdout.close()
                if proc.stderr is not None:
                    proc.stderr.close()
            self.assertEqual(entries_before, set(pub_db.parent.iterdir()))
            # Existing index must still be readable and intact (or validly replaced if build completed before SIGTERM)
            check_res = cri.inspect(pub_db, limit=25)
            self.assertEqual(7, check_res["total"])

        # 10d. Deterministic retry produces identical logical database rows
        retry_db = self.root / "published" / "retry.sqlite"
        res1 = cri.build(run_desc, pub_db, companion_jar=self.jar)
        res2 = cri.build(run_desc, retry_db, companion_jar=self.jar)
        self.assertEqual(res1, res2)
        with closing(sqlite3.connect(f"{pub_db.resolve().as_uri()}?mode=ro", uri=True)) as c1, \
             closing(sqlite3.connect(f"{retry_db.resolve().as_uri()}?mode=ro", uri=True)) as c2:
            for tbl in ("run_meta", "evaluations", "evaluation_sides", "fields", "member_evidence", "companion_import", "companion_import_definition"):
                self.assertEqual(
                    c1.execute(f"SELECT * FROM {tbl}").fetchall(),
                    c2.execute(f"SELECT * FROM {tbl}").fetchall(),
                    f"Non-deterministic retry on table {tbl}",
                )

    def test_200k_mixed_fields_oracle_dedup_and_research_probe_end_to_end(self) -> None:
        """200,000+ concept mixed-field companion index under -Xmx256m verified vs SQL oracle and real Java probe."""
        count = 200_000
        store_dir = self.root / "store_200k"
        store_dir.mkdir()
        catalog = store_dir / "catalog.sqlite"
        staged_dir = store_dir / "staged_big_v2"
        staged_dir.mkdir()

        big_ns = "http://example.org/BIG/"
        compw_ns = "http://example.org/COMPW/"
        compb_ns = "http://example.org/COMPB/"
        vs_ns = "http://example.org/VS/"

        c1, e1 = write_fast_whole_snapshot(store_dir / "BIG-v1.sqlite", count, candidate=False, ns=big_ns)
        c2, e2 = write_fast_whole_snapshot(staged_dir / "BIG-v2.sqlite", count, candidate=True, ns=big_ns)

        compw_concepts = [
            (big_ns + "c_000001", "COMP_W Retaining Label", 0, None),
            (big_ns + "c_000005", "COMP_W Masked Copy", 0, None),
            (big_ns + "c_000006", "COMP_W Distinct Label", 0, None),
            *[(f"{compw_ns}cw_{i:04d}", f"CompW {i:04d}", 0, None) for i in range(500)],
        ]
        ccw, ecw = write_snapshot(store_dir / "COMPW-w1.sqlite", compw_concepts, [])

        compb_concepts = [
            (compb_ns + "root", "CompB Root", 0, None),
            (big_ns + "c_000006", "COMP_B Branch Label", 0, None),
            (compb_ns + "child", "CompB Child", 0, None),
            (big_ns + "c_000002", "COMP_B Scalar Retainer", 0, None),
            (compb_ns + "moved", "CompB Moved In", 0, None),
        ]
        compb_edges = [
            (big_ns + "c_000006", compb_ns + "root", "rdfs:subClassOf"),
            (compb_ns + "child", compb_ns + "root", "rdfs:subClassOf"),
        ]
        ccb, ecb = write_snapshot(store_dir / "COMPB-b1.sqlite", compb_concepts, compb_edges)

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
            register_snapshot(db, "BIG", "v1", "BIG-v1.sqlite", source_hash="big-v1", submission_id=100, class_count=c1, edge_count=e1, set_latest=True)
            register_snapshot(db, "COMPW", "w1", "COMPW-w1.sqlite", class_count=ccw, edge_count=ecw, set_latest=True)
            register_snapshot(db, "COMPB", "b1", "COMPB-b1.sqlite", class_count=ccb, edge_count=ecb, set_latest=True)
            register_snapshot(db, "VS", "v1", "VS-v1.sqlite", kind="value_set_collection", class_count=cvs, edge_count=evs, set_latest=True)
            db.commit()

        with closing(sqlite3.connect(staged_dir / "catalog.sqlite")) as sdb:
            sdb.executescript(CATALOG_SCHEMA)
            register_snapshot(sdb, "BIG", "v2", "BIG-v2.sqlite", source_hash="big-v2", submission_id=101, class_count=c2, edge_count=e2, set_latest=True)
            sdb.commit()

        mixed_vc = {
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
        }
        drafts = self.root / "drafts_200k"
        drafts.mkdir()
        tpl = {
            "@id": "http://example.org/templates/companion-200k",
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
                "mixed_multi_source": {"schema:name": "mixed_multi_source", "_valueConstraints": mixed_vc},
                # Second occurrence sharing the EXACT same 200k mixed definition!
                "mixed_multi_source_repeat": {"schema:name": "mixed_multi_source_repeat", "_valueConstraints": mixed_vc},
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
        usage.build(usage_out, "synthetic-companion-200k", folder=drafts)
        usage_db = usage_out / "active.sqlite"

        # Independent SQL oracle on BIG v1 vs v2
        oracle = sql_oracle_whole_diff(store_dir / "BIG-v1.sqlite", staged_dir / "BIG-v2.sqlite")
        self.assertEqual(200_000, oracle["before"])
        self.assertEqual(200_002, oracle["after"])

        # Independent mixed set oracle for mixed_multi_source:
        # Before: BIG(200,000) U COMPW(500 + c_000001, c_000005, c_000006) U COMPB_branch(child, c_000006)
        #         U VS(v_member, c_000001) U COMPB_scalar(c_000002) U move(compb_moved) \ delete(c_000005) = 200,502
        # After:  BIG_v2(200,002) U COMPW U COMPB_branch U VS U COMPB_scalar U move \ delete = 200,506
        #         c_000001 rescued by COMPW & VS; c_000002 rescued by COMPB scalar!
        expected_mx_removed = [big_ns + "c_000000", *[f"{big_ns}c_{i:06d}" for i in range(18, 28)]]
        expected_mx_added = [f"{big_ns}added_{i:06d}" for i in range(15)]

        # 1. Run large-branch + large-ontologies + companion-evidence replay with low inline limit (500) under -Xmx256m
        replay_out = self.root / "replay_200k"
        replay_res = json.loads(
            self._run_py(
                "cedar_research_replay.py",
                "--database", str(usage_db),
                "--catalog", str(catalog),
                "--jar", str(self.jar),
                "--output", str(replay_out),
                "--acronym", "BIG", "--baseline", "v1", "--candidate", "v2",
                "--policy", "DESCENDANTS",
                "--fixed", "COMPW", "w1", "--fixed", "COMPB", "b1", "--fixed", "VS", "v1",
                "--large-branches", "--large-ontologies", "--companion-evidence",
                "--staged-candidate", str(staged_dir),
                "--inline-member-limit", "500",
                "--java-max-heap", "256m",
            ).stdout
        )
        run_id = replay_res["run"]
        run_dir = replay_out / run_id
        self.assertEqual({"companion": 4}, replay_res["inlineModes"])
        self.assertLess((run_dir / "evaluations.jsonl").stat().st_size, 64_000)

        # 2. Build the companion-materialized v1 SQLite index via CLI under -Xmx256m
        idx_root = self.root / "operator_root"
        idx_root.mkdir(mode=0o700)
        idx_db = idx_root / f"{run_id}.sqlite"
        t0 = time.perf_counter()
        build_proc = self._run_py(
            "cedar_research_index.py",
            "build",
            "--run-dir", str(run_dir),
            "--output", str(idx_db),
            "--companion-jar", str(self.jar),
            "--java-max-heap", "256m",
        )
        build_elapsed = time.perf_counter() - t0
        built = json.loads(build_proc.stdout)
        self.assertEqual(run_id, built["run"])
        self.assertEqual(5, built["fields"])
        self.assertEqual(4, built["evaluations"])
        self.assertEqual(4, built["companion"]["importedDefinitions"])

        # Remove source run directory to prove published index is 100% self-contained!
        shutil.rmtree(run_dir)
        self.assertFalse(run_dir.exists())

        # 3. Verify deduplication (1 copy per definition for repeated mixed_multi_source) & SQL oracle agreement!
        all_fields = cri.inspect(idx_db, limit=25)["fields"]
        by_name = {f["name"]: f for f in all_fields}
        self.assertEqual(by_name["mixed_multi_source"]["fingerprint"], by_name["mixed_multi_source_repeat"]["fingerprint"])

        with closing(sqlite3.connect(f"{idx_db.resolve().as_uri()}?mode=ro", uri=True)) as conn:
            mx_fp = by_name["mixed_multi_source"]["fingerprint"]
            wf_fp = by_name["whole_floating"]["fingerprint"]
            self.assertEqual(
                200_502,
                conn.execute("SELECT COUNT(*) FROM member_evidence WHERE fingerprint=? AND side='before'", (mx_fp,)).fetchone()[0],
            )
            self.assertEqual(
                200_506,
                conn.execute("SELECT COUNT(*) FROM member_evidence WHERE fingerprint=? AND side='after'", (mx_fp,)).fetchone()[0],
            )
            # Confirm exact binary IRI order across whole_floating before-side against SQL oracle
            wf_first_10 = [
                r[0]
                for r in conn.execute(
                    "SELECT iri FROM member_evidence WHERE fingerprint=? AND side='before' ORDER BY iri COLLATE BINARY ASC LIMIT 10",
                    (wf_fp,),
                )
            ]
            self.assertEqual([f"{big_ns}c_{i:06d}" for i in range(10)], wf_first_10)
            wf_last_5 = [
                r[0]
                for r in conn.execute(
                    "SELECT iri FROM member_evidence WHERE fingerprint=? AND side='before' ORDER BY iri COLLATE BINARY DESC LIMIT 5",
                    (wf_fp,),
                )
            ]
            self.assertEqual([f"{big_ns}c_{i:06d}" for i in range(199_999, 199_994, -1)], wf_last_5)

            # Confirm rescued terms c_000001 and c_000002 witnesses on mixed_multi_source!
            c1_before = json.loads(
                conn.execute("SELECT evidence_json FROM member_evidence WHERE fingerprint=? AND side='before' AND iri=?", (mx_fp, big_ns + "c_000001")).fetchone()[0]
            )
            c1_after = json.loads(
                conn.execute("SELECT evidence_json FROM member_evidence WHERE fingerprint=? AND side='after' AND iri=?", (mx_fp, big_ns + "c_000001")).fetchone()[0]
            )
            self.assertEqual(3, len(c1_before))  # BIG, COMPW, VS
            self.assertEqual(2, len(c1_after))   # COMPW, VS (rescued!)
            self.assertEqual({"COMPW", "VS"}, {w["source"]["acronym"] for w in c1_after})

            c2_after = json.loads(
                conn.execute("SELECT evidence_json FROM member_evidence WHERE fingerprint=? AND side='after' AND iri=?", (mx_fp, big_ns + "c_000002")).fetchone()[0]
            )
            self.assertEqual(1, len(c2_after))
            self.assertEqual("classes", c2_after[0]["source"]["kind"])
            self.assertEqual("COMPB", c2_after[0]["source"]["acronym"])

            # Deleted c_000005 absent from mixed_multi_source on BOTH sides
            self.assertIsNone(
                conn.execute("SELECT 1 FROM member_evidence WHERE fingerprint=? AND iri=?", (mx_fp, big_ns + "c_000005")).fetchone()
            )

        # 4. Exercise real cedar-research JsonlProbeDriver (ImmutableRunRegistry + SqliteEvidenceRepository + EvidenceService)!
        if self.research_server is not None:
            reg_path = self.root / "registration_200k.json"
            reg_payload = {
                "root": str(idx_root.resolve()),
                "runs": [
                    {
                        "title": "Synthetic 200k Companion Release Impact",
                        "database": idx_db.name,
                        "sha256": file_digest(idx_db),
                        "run": run_id,
                        "corpus": "synthetic-companion-200k",
                        "scope": "synthetic-companion-200k",
                    }
                ],
            }
            # Read exact corpus & scope from run_meta.manifest_json
            with closing(sqlite3.connect(f"{idx_db.resolve().as_uri()}?mode=ro", uri=True)) as conn:
                rep_obj = json.loads(conn.execute("SELECT manifest_json FROM run_meta WHERE id = 1").fetchone()[0])
            reg_payload["runs"][0]["corpus"] = rep_obj["manifest"]["corpus"]
            reg_payload["runs"][0]["scope"] = rep_obj["manifest"]["input"]["scope"]
            reg_path.write_text(json.dumps(reg_payload, indent=2) + "\n", encoding="utf-8")

            probe_sh = self.research_server / "evidence" / "probe.sh"
            env = dict(os.environ)
            env["RESEARCH_JAR"] = (
                f"{self.research_server / 'target' / 'test-classes'}:"
                f"{self.research_server / 'target' / 'cedar-terminology-research.jar'}"
            )
            probe = subprocess.Popen(
                ["bash", str(probe_sh), str(reg_path.resolve())],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                env=env,
            )

            def ask(path: str, query: dict[str, Any] | None = None) -> dict[str, Any]:
                assert probe.stdin is not None and probe.stdout is not None
                req: dict[str, Any] = {"path": path}
                if query is not None:
                    req["query"] = query
                probe.stdin.write(json.dumps(req) + "\n")
                probe.stdin.flush()
                line = probe.stdout.readline()
                self.assertTrue(line, "probe driver returned EOF")
                return json.loads(line)

            try:
                runs_resp = ask("/runs", {"limit": "10"})
                self.assertEqual(200, runs_resp["status"])
                self.assertEqual(1, runs_resp["body"]["total"])
                run_handle = runs_resp["body"]["items"][0]["run"]

                # Fields page
                fields_resp = ask(f"/runs/{run_handle}/fields", {"limit": "25"})
                self.assertEqual(200, fields_resp["status"])
                self.assertEqual(5, fields_resp["body"]["total"])
                handles_by_name = {it["name"]: it["field"] for it in fields_resp["body"]["items"]}

                # Field detail on mixed_multi_source: complete, exact counts, retained-through-overlap breakdown!
                mx_handle = handles_by_name["mixed_multi_source"]
                mx_detail = ask(f"/runs/{run_handle}/fields/{mx_handle}")
                self.assertEqual(200, mx_detail["status"])
                self.assertTrue(mx_detail["body"]["completeness"]["complete"])
                self.assertEqual(200_502, mx_detail["body"]["before"]["memberCount"])
                self.assertEqual(200_506, mx_detail["body"]["after"]["memberCount"])
                self.assertEqual(
                    {
                        "added": 15,
                        "removed": 11,
                        "shared": 200_491,
                        "labelsChanged": 3,
                        "metadataChanged": 1,
                        "pathsChanged": 3,
                    },
                    mx_detail["body"]["changes"],
                )
                self.assertEqual(
                    2,
                    mx_detail["body"]["before"]["additionalProperties"]["companionEvidence"]["changeBreakdown"]["sharedRetainedAlternativeSource"],
                )

                # Incomplete partial field stays incomplete!
                miss_handle = handles_by_name["mixed_missing_companion"]
                miss_detail = ask(f"/runs/{run_handle}/fields/{miss_handle}")
                self.assertEqual(200, miss_detail["status"])
                self.assertFalse(miss_detail["body"]["completeness"]["complete"])
                self.assertEqual("partial", miss_detail["body"]["before"]["status"])
                self.assertIsNone(miss_detail["body"]["changes"]["added"])
                miss_chg = ask(f"/runs/{run_handle}/fields/{miss_handle}/changes", {"kind": "removed", "limit": "25"})
                self.assertEqual(200, miss_chg["status"])
                self.assertEqual("unavailable", miss_chg["body"]["status"])
                self.assertIsNone(miss_chg["body"]["total"])

                # Changes on mixed_multi_source: removed == 11 (c_000001 & c_000002 rescued!), added == 15!
                rem_resp = ask(f"/runs/{run_handle}/fields/{mx_handle}/changes", {"kind": "removed", "limit": "50"})
                self.assertEqual(200, rem_resp["status"])
                self.assertEqual(11, rem_resp["body"]["total"])
                self.assertEqual(expected_mx_removed, [it["iri"] for it in rem_resp["body"]["items"]])

                add_resp = ask(f"/runs/{run_handle}/fields/{mx_handle}/changes", {"kind": "added", "limit": "50"})
                self.assertEqual(200, add_resp["status"])
                self.assertEqual(15, add_resp["body"]["total"])
                self.assertEqual(expected_mx_added, [it["iri"] for it in add_resp["body"]["items"]])

                # Deep keyset paging over members (10 consecutive pages of 250 = 2,500 members strictly ordered!)
                t_cold = time.perf_counter()
                p_cur = ask(f"/runs/{run_handle}/fields/{mx_handle}/members", {"side": "after", "limit": "250"})
                cold_member_ms = (time.perf_counter() - t_cold) * 1000.0
                self.assertEqual(200, p_cur["status"])
                self.assertEqual(200_506, p_cur["body"]["total"])
                seen_iris = [it["iri"] for it in p_cur["body"]["items"]]
                cursor = p_cur["body"]["nextCursor"]
                self.assertIsNotNone(cursor)
                for _ in range(9):
                    p_next = ask(
                        f"/runs/{run_handle}/fields/{mx_handle}/members",
                        {"side": "after", "limit": "250", "cursor": cursor},
                    )
                    self.assertEqual(200, p_next["status"])
                    batch = [it["iri"] for it in p_next["body"]["items"]]
                    self.assertEqual(250, len(batch))
                    self.assertLess(seen_iris[-1].encode("utf-8"), batch[0].encode("utf-8"))
                    seen_iris.extend(batch)
                    cursor = p_next["body"]["nextCursor"]
                self.assertEqual(2500, len(seen_iris))

                # Reverse lookup by rescued term c_000001 across all fields (shows both loss in whole_floating and rescue in mixed!)
                t_rev = time.perf_counter()
                rev_resp = ask(f"/runs/{run_handle}/fields", {"term": big_ns + "c_000001", "limit": "25"})
                cold_rev_ms = (time.perf_counter() - t_rev) * 1000.0
                self.assertEqual(200, rev_resp["status"])
                self.assertEqual(5, rev_resp["body"]["total"])
                rev_by_name = {it["name"]: it for it in rev_resp["body"]["items"]}
                # whole_floating lost c_000001
                self.assertEqual(1, len(rev_by_name["whole_floating"]["evidence"]["before"]["paths"]))
                self.assertEqual(0, len(rev_by_name["whole_floating"]["evidence"]["after"]["paths"]))
                # mixed_multi_source & its repeat rescued c_000001 via COMPW & VS!
                for nm in ("mixed_multi_source", "mixed_multi_source_repeat"):
                    self.assertEqual(3, len(rev_by_name[nm]["evidence"]["before"]["paths"]))
                    self.assertEqual(2, len(rev_by_name[nm]["evidence"]["after"]["paths"]))

                # Observations remain un-synthesized separate attachment!
                imp_resp = ask(f"/runs/{run_handle}/fields/{mx_handle}/impact")
                self.assertEqual(200, imp_resp["status"])
                self.assertEqual("no_attachment", imp_resp["body"]["observationStatus"])

                db_mb = idx_db.stat().st_size / (1024 * 1024)
                print(
                    f"\n[200k Companion Index] build={build_elapsed:.2f}s db={db_mb:.1f} MiB "
                    f"probe_cold_members_250={cold_member_ms:.2f}ms probe_cold_reverse={cold_rev_ms:.2f}ms",
                    file=sys.stderr,
                )
            finally:
                if probe.stdin is not None:
                    probe.stdin.close()
                rc = probe.wait(timeout=15)
                stderr_out = probe.stderr.read() if probe.stderr is not None else ""
                if probe.stdout is not None:
                    probe.stdout.close()
                if probe.stderr is not None:
                    probe.stderr.close()
                self.assertEqual(0, rc, f"probe.sh failed ({rc}): {stderr_out}")


if __name__ == "__main__":
    unittest.main()
