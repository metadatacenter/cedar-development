"""Comprehensive offline verification for CEDAR read-only release retention dependency inventory.

Tests production-shaped fixtures, independent small-graph oracle parity, exact physical-inode byte
accounting, policy monotonicity, cycles, stale inputs/plans, tampering, symlinks, external hard
links, interrupted publication, read-only input immutability, console privacy, and 10x growth.
"""
from __future__ import annotations

from collections import defaultdict, deque
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import tracemalloc
import unittest

OPS_DIR = Path(__file__).resolve().parents[1]
TERM_DIR = OPS_DIR / "terminology"
FIXTURE_POLICIES = Path(__file__).resolve().parent / "fixtures" / "release_retention"
sys.path.insert(0, str(TERM_DIR))

import cedar_release_retention as retention  # noqa: E402
from cedar_retention_collect import file_sha256  # noqa: E402
import cedar_retention_fixtures as fixtures  # noqa: E402
from cedar_retention_graph import load_graph_model  # noqa: E402
from cedar_retention_policy import (  # noqa: E402
    PHYSICAL_PRECEDENCE,
    SURVIVAL_RELATIONS,
    encoded,
    load_policy,
    sha256_bytes,
)

CLI = TERM_DIR / "cedar_release_retention.py"


def snapshot_tree(root: Path) -> list[tuple[str, str, int, int, str | None]]:
    """Capture a complete byte-level cryptographic inventory of a directory tree without modifying it."""
    entries: list[tuple[str, str, int, int, str | None]] = []
    stack = [root]
    while stack:
        cur = stack.pop()
        for entry in sorted(os.scandir(cur), key=lambda e: e.name):
            ep = Path(entry.path)
            rel = ep.relative_to(root).as_posix()
            st = os.lstat(ep)
            mode = stat.S_IMODE(st.st_mode)
            if stat.S_ISLNK(st.st_mode):
                entries.append((rel, "symlink", mode, 0, os.readlink(ep)))
            elif stat.S_ISDIR(st.st_mode):
                entries.append((rel, "dir", mode, 0, None))
                stack.append(ep)
            elif stat.S_ISREG(st.st_mode):
                entries.append((rel, "file", mode, int(st.st_size), file_sha256(ep)))
            else:
                entries.append((rel, "other", mode, 0, None))
    entries.sort()
    return entries


def chmod_tree_readonly(root: Path) -> list[tuple[Path, int]]:
    """Make an entire directory tree read-only (0555 dirs / 0444 files) and return saved modes."""
    saved: list[tuple[Path, int]] = []
    dirs: list[Path] = []
    files: list[Path] = []
    for dirpath, _, filenames in os.walk(root, followlinks=False):
        dp = Path(dirpath)
        dirs.append(dp)
        saved.append((dp, stat.S_IMODE(os.lstat(dp).st_mode)))
        for fn in filenames:
            fp = dp / fn
            if not fp.is_symlink():
                files.append(fp)
                saved.append((fp, stat.S_IMODE(os.lstat(fp).st_mode)))
    for f in files:
        os.chmod(f, 0o444)
    for d in reversed(dirs):
        os.chmod(d, 0o555)
    return saved


def restore_modes(saved: list[tuple[Path, int]]) -> None:
    """Restore exact original directory and file permissions."""
    for p, mode in saved:
        if p.is_dir() and not p.is_symlink():
            os.chmod(p, mode | 0o700)
    for p, mode in saved:
        if not p.is_symlink():
            os.chmod(p, mode)


def independent_graph_oracle(
    graph_path: Path,
    *,
    disk_budget: int | None,
    staged_only: bool,
) -> dict[str, object]:
    """Completely independent brute-force reference oracle over graph.sqlite tables.

    Reads the raw SQLite tables directly and computes reachability, classifications, physical-inode
    disjoint byte partitions, individual marginal savings, and budget satisfiability from scratch
    using naive sets — zero shared logic with cedar_retention_policy._evaluate_scenario().
    """
    with closing(sqlite3.connect(graph_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        phys = {r["physical_id"]: dict(r) for r in db.execute("SELECT * FROM physical_file")}
        nodes = {r["node_id"]: dict(r) for r in db.execute("SELECT * FROM node")}
        edges = [(r["src"], r["dst"], r["relation"]) for r in db.execute("SELECT src, dst, relation FROM edge")]
        blockers = [dict(r) for r in db.execute("SELECT * FROM blocker")]

    # Naive fixed-point reachability over survival edges.
    hard_roots = {
        nid for nid, n in nodes.items()
        if n["node_kind"] == "retention_root" and json.loads(n["metadata_json"]).get("hardRoot")
    }
    policy_roots = {
        nid for nid, n in nodes.items()
        if n["node_kind"] == "retention_root" and json.loads(n["metadata_json"]).get("policyRoot")
    }
    surv_edges = [(s, d) for s, d, rel in edges if rel in SURVIVAL_RELATIONS]

    def reach(seeds: set[str]) -> set[str]:
        reached = set(seeds)
        changed = True
        while changed:
            changed = False
            for s, d in surv_edges:
                if s in reached and d not in reached:
                    reached.add(d)
                    changed = True
        return reached

    hard_reached = reach(hard_roots)
    policy_reached = reach(policy_roots)

    has_global_cov = any(b["severity"] == "coverage" for b in blockers)
    hard_blocked_nodes: set[str] = set()
    hard_blocked_acronyms: set[str] = set()
    for b in blockers:
        if b["severity"] != "hard":
            continue
        if b["target_node_id"]:
            hard_blocked_nodes.add(b["target_node_id"])
            if b["target_node_id"].startswith("source:") and b["acronym"]:
                hard_blocked_acronyms.add(b["acronym"])

    # Bubble file blockers up to owners and source blockers down to releases, then down to has_file.
    expanded_hard = set(hard_blocked_nodes)
    for s, d, rel in edges:
        if rel in ("has_file", "raw_provenance") and d in hard_blocked_nodes:
            expanded_hard.add(s)
    for nid, n in nodes.items():
        if n["node_kind"] == "release" and n["acronym"] in hard_blocked_acronyms:
            expanded_hard.add(nid)
    for s, d, rel in edges:
        if rel == "has_file" and s in expanded_hard:
            expanded_hard.add(d)

    # Identify subjects and subject -> physical_ids.
    owned_files: set[str] = set()
    subj_pids: dict[str, set[str]] = defaultdict(set)
    file_owners: dict[str, set[str]] = defaultdict(set)
    for s, d, rel in edges:
        if rel in ("has_file", "raw_provenance") and d in nodes and nodes[d]["node_kind"] == "file":
            if nodes[s]["node_kind"] in ("release", "candidate", "pending_work"):
                owned_files.add(d)
                file_owners[d].add(s)
                pid = nodes[d]["physical_id"]
                if pid and pid in phys and not phys[pid]["is_missing"]:
                    subj_pids[s].add(pid)

    subjects = sorted(
        nid for nid, n in nodes.items()
        if n["is_artifact"] and (
            n["node_kind"] in ("release", "candidate", "pending_work")
            or (n["node_kind"] == "file" and nid not in owned_files)
        )
    )
    for s in subjects:
        if nodes[s]["node_kind"] == "file":
            pid = nodes[s]["physical_id"]
            if pid and pid in phys and not phys[pid]["is_missing"]:
                subj_pids[s].add(pid)

    # Effective classification per node.
    eff: dict[str, str] = {}
    pol_blocked: set[str] = set()
    for nid, n in nodes.items():
        if not n["is_artifact"]:
            eff[nid] = "context"
            continue
        cov = has_global_cov and n["subject_scope"] in ("catalog", "shared")
        if nid in expanded_hard:
            cls = "blocked_unknown"
        elif nid in hard_reached:
            cls = "protected"
        elif nid in policy_reached:
            cls = "policy_retained"
        elif cov:
            cls = "blocked_unknown"
        else:
            cls = "reviewable_if_unreferenced"

        if staged_only and n["subject_scope"] == "catalog":
            eff[nid] = "blocked_unknown" if cls == "blocked_unknown" else "protected"
        else:
            eff[nid] = cls
            if cls == "policy_retained" and cov:
                pol_blocked.add(nid)

    if staged_only:
        for fn, owners in file_owners.items():
            if eff.get(fn) == "blocked_unknown":
                continue
            cat_owners = [o for o in owners if nodes[o]["subject_scope"] == "catalog"]
            if cat_owners:
                if any(eff.get(o) != "blocked_unknown" for o in cat_owners):
                    eff[fn] = "protected"
                else:
                    eff[fn] = "blocked_unknown"
                pol_blocked.discard(fn)

    # Brute-force physical partition over existing physical_files.
    existing_pids = sorted(pid for pid, p in phys.items() if not p["is_missing"])
    total_unique = sum(phys[pid]["size_bytes"] for pid in existing_pids)
    part = {
        "protected": 0,
        "policy_retained": 0,
        "policy_retained_blocked": 0,
        "policy_retained_releasable": 0,
        "blocked_unknown": 0,
        "reviewable_if_unreferenced": 0,
    }
    for pid in existing_pids:
        best_key = "reviewable_if_unreferenced"
        best_rank = 0
        for nid, n in nodes.items():
            if n["node_kind"] == "file" and n["physical_id"] == pid:
                c = eff[nid]
                k = "policy_retained_blocked" if (c == "policy_retained" and nid in pol_blocked) else c
                if PHYSICAL_PRECEDENCE[k] > best_rank:
                    best_rank = PHYSICAL_PRECEDENCE[k]
                    best_key = k
        for s in subjects:
            if pid in subj_pids[s]:
                c = eff[s]
                k = "policy_retained_blocked" if (c == "policy_retained" and s in pol_blocked) else c
                if PHYSICAL_PRECEDENCE[k] > best_rank:
                    best_rank = PHYSICAL_PRECEDENCE[k]
                    best_key = k
        sz = phys[pid]["size_bytes"]
        if best_key == "policy_retained":
            part["policy_retained_releasable"] += sz
            part["policy_retained"] += sz
        elif best_key == "policy_retained_blocked":
            part["policy_retained_blocked"] += sz
            part["policy_retained"] += sz
        else:
            part[best_key] += sz

    # Brute-force individual marginal reclaimable bytes for every reviewable subject:
    # bytes(all_non_absent_subjects) - bytes(all_non_absent_subjects \ {s}) where "retained" = not reviewable,
    # Wait: match exact definition: bytes of physical files exclusively referenced by {s} and NOT held by any
    # other subject (protected/blocked/policy/other reviewable) or direct file hard root/blocker.
    marginal: dict[str, int] = {}
    for s in subjects:
        if eff[s] != "reviewable_if_unreferenced":
            marginal[s] = 0
            continue
        m_bytes = 0
        for pid in subj_pids[s]:
            other_subjs = [o for o in subjects if o != s and pid in subj_pids[o]]
            if other_subjs:
                continue
            direct_held = any(
                n["node_kind"] == "file" and n["physical_id"] == pid and fn not in subjects
                and eff[fn] in ("protected", "blocked_unknown")
                and (fn in expanded_hard or fn in hard_reached)
                for fn, n in nodes.items()
            )
            if not direct_held:
                m_bytes += phys[pid]["size_bytes"]
        marginal[s] = m_bytes

    non_neg = part["protected"] + part["blocked_unknown"] + part["policy_retained_blocked"]
    proj_ret = total_unique - part["reviewable_if_unreferenced"]
    if disk_budget is None:
        b_status, shortfall = "unbounded", 0
    elif total_unique <= disk_budget:
        b_status, shortfall = "already_within_budget", 0
    elif proj_ret <= disk_budget:
        b_status, shortfall = "satisfiable_within_reviewable", 0
    elif non_neg <= disk_budget:
        b_status, shortfall = "satisfiable_only_by_relaxing_policy", proj_ret - disk_budget
    else:
        b_status, shortfall = "unsatisfiable", non_neg - disk_budget

    return {
        "subjectClassifications": {s: eff[s] for s in subjects},
        "totalUniqueBytes": total_unique,
        "physicalPartitionBytes": part,
        "marginal": marginal,
        "nonNegotiableFloorBytes": non_neg,
        "budgetStatus": b_status,
        "shortfallBytes": shortfall,
    }


class ReleaseRetentionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def _run_inventory_on_fixture(self, fx: dict[str, object], policy_path: Path, out_dir: Path, **extra):
        return retention.build_inventory(
            catalog=fx["catalog"],
            policy_path=policy_path,
            output=out_dir,
            search_index=fx.get("searchIndex"),
            usage_inventories=fx.get("usageInventories"),
            refresh_dirs=[fx["refreshDir"]] if fx.get("refreshDir") else [],
            queue_roots=[fx["queueRoot"]] if fx.get("queueRoot") else [],
            evidence_roots=[fx["evidenceRoot"]] if fx.get("evidenceRoot") else [],
            **extra,
        )

    def test_label_indexes_follow_their_release_and_must_match_both_hashes(self) -> None:
        fx = fixtures.build_production_shaped_fixture(self.root / "env")
        snapshot = fx["snapshotsRoot"] / "UBERON" / (fx["ids"]["uberon_v3_latest"] + ".sqlite")
        index = snapshot.parent / ".label-index" / (snapshot.name + ".fts5")
        index.parent.mkdir()
        index.write_bytes(b"index bytes")
        checksums = index.with_name(index.name + ".sha256")
        checksums.write_text(f"{file_sha256(snapshot)}\n{file_sha256(index)}\n")
        policy = FIXTURE_POLICIES / "policy_baseline.json"
        out = self.root / "paired"
        report = self._run_inventory_on_fixture(fx, policy, out)
        nodes = load_graph_model(out / report["inventoryId"] / "graph.sqlite")["nodes"]
        for path in (index, checksums):
            node = nodes[f"file:catalog:primary/snapshots/UBERON/.label-index/{path.name}"]
            self.assertEqual("protected", node["classification"])
        self.assertNotIn("invalid_label_index", report["blockers"]["byCode"])
        index.write_bytes(b"modified")
        bad = self._run_inventory_on_fixture(fx, policy, self.root / "changed")
        self.assertEqual(1, bad["blockers"]["byCode"]["invalid_label_index"])
        checksums.unlink()
        missing = self._run_inventory_on_fixture(fx, policy, self.root / "missing")
        self.assertEqual(1, missing["blockers"]["byCode"]["invalid_label_index"])

    def test_production_shaped_fixture_classifications_explanations_and_privacy(self) -> None:
        fx = fixtures.build_production_shaped_fixture(self.root / "env")
        out = self.root / "private-out"
        summary = self._run_inventory_on_fixture(fx, FIXTURE_POLICIES / "policy_baseline.json", out)

        self.assertTrue(summary["advisoryOnly"])
        self.assertFalse(summary["authorizesDeletion"])
        self.assertEqual("2026-12-01T00:00:00Z", summary["asOf"])

        inv_dir = out / summary["inventoryId"]
        self.assertEqual(inv_dir.resolve(), (out / "active").resolve())
        self.assertEqual(0o700, stat.S_IMODE(os.lstat(out).st_mode))
        self.assertEqual(0o600, stat.S_IMODE(os.lstat(inv_dir / "graph.sqlite").st_mode))
        self.assertEqual(0o600, stat.S_IMODE(os.lstat(inv_dir / "report.json").st_mode))
        self.assertEqual(0o600, stat.S_IMODE(os.lstat(inv_dir / "manifest.json").st_mode))

        model = load_graph_model(inv_dir / "graph.sqlite")
        nodes = model["nodes"]
        ids = fx["ids"]

        # 1. Rare explicit pin (400+ days old) -> protected!
        rare_id = f"release:DOID@{ids['doid_v1_rare']}"
        self.assertEqual("protected", nodes[rare_id]["classification"])
        # 2. Moving latest + floating refs -> protected & catalog_reachable!
        ub_latest = f"release:UBERON@{ids['uberon_v3_latest']}"
        self.assertEqual("protected", nodes[ub_latest]["classification"])
        self.assertEqual(1, nodes[ub_latest]["catalog_reachable"])
        # 3. Old unpinned UBERON@v1 (outside 90d & depth=2) -> reviewable_if_unreferenced in projected, protected in stagedOnly!
        ub_old = f"release:UBERON@{ids['uberon_v1_reviewable']}"
        self.assertEqual("reviewable_if_unreferenced", nodes[ub_old]["classification"])
        # 4. UBERON@v2 is baseline of saved comparison run -> protected!
        #    DOID@v3 (within DOID's 180d override & depth=3, no hard root) -> policy_retained!
        ub_comp_base = f"release:UBERON@{ids['uberon_v2_policy']}"
        self.assertEqual("protected", nodes[ub_comp_base]["classification"])
        doid_pol = f"release:DOID@{ids['doid_v3_policy']}"
        self.assertEqual("policy_retained", nodes[doid_pol]["classification"])
        # 5. Fixed companion CL@v1 -> protected via comparison_run!
        cl_comp = f"release:CL@{ids['cl_v1_companion']}"
        self.assertEqual("protected", nodes[cl_comp]["classification"])
        # 6. Rollback-protected BTO@v1 AND rollback-protected uncatalogued orphan snapshot -> protected!
        bto_rb = f"release:BTO@{ids['bto_v1_rollback']}"
        self.assertEqual("protected", nodes[bto_rb]["classification"])
        orphan_rb_file = f"file:catalog:primary/snapshots/BTO/{fx['orphanRollbackVer']}.sqlite"
        self.assertEqual("protected", nodes[orphan_rb_file]["classification"])
        # 7. Pending approval OBI candidate -> protected AND approval_protected=1!
        obi_cand_id = f"candidate:{fx['obiCandidate']['fingerprint']}"
        self.assertEqual("protected", nodes[obi_cand_id]["classification"])
        self.assertEqual(1, nodes[obi_cand_id]["approval_protected"])
        # Candidate ID is preserved distinct from release ID!
        self.assertEqual(fx["obiCandidate"]["fingerprint"], nodes[obi_cand_id]["candidate_id"])
        self.assertEqual(ids["obi_v2_cand"], nodes[obi_cand_id]["release_id"])
        self.assertNotEqual(nodes[obi_cand_id]["candidate_id"], nodes[obi_cand_id]["release_id"])
        # 8. Superseded HRAVS candidate still referenced by queue receipt -> protected!
        sup_cand_id = f"candidate:{fx['hravsSupersededCandidate']['fingerprint']}"
        self.assertEqual("protected", nodes[sup_cand_id]["classification"])
        # 9. Unreferenced old HRAVS candidate -> reviewable_if_unreferenced in BOTH stagedOnly & projected!
        unref_cand_id = f"candidate:{fx['hravsUnreferencedCandidate']['fingerprint']}"
        self.assertEqual("reviewable_if_unreferenced", nodes[unref_cand_id]["classification"])
        # 10. Working copy beside valid DOID raw archive -> reviewable_if_unreferenced in stagedOnly!
        wc_node_id = f"file:catalog:primary/{fx['doidWorkingCopyRel']}"
        self.assertEqual("reviewable_if_unreferenced", nodes[wc_node_id]["classification"])
        # 11. Conflicting identity on RO -> blocked_unknown!
        ro_old = f"release:RO@{ids['ro_v1_conflict']}"
        self.assertEqual("blocked_unknown", nodes[ro_old]["classification"])
        self.assertIn("conflicting_identity", nodes[ro_old]["metadata"]["hardBlockerCodes"])
        # 12. Policy protectedSources (CEDARVS) -> protected even for old v1!
        cedarvs_old = f"release:CEDARVS@{ids['cedarvs_v1_protected_src']}"
        self.assertEqual("protected", nodes[cedarvs_old]["classification"])
        # 13. Shared raw archive for DOID (v2 old + v3 policy_retained) -> raw archive stays policy_retained (not reviewable)!
        shared_raw_node = f"file:catalog:primary/{fx['doidSharedRawRel']}"
        self.assertEqual("policy_retained", nodes[shared_raw_node]["classification"])

        # Verify stagedOnly vs projectedCatalogPruning stay strictly distinct!
        self.assertLess(
            summary["stagedOnly"]["physicalPartitionBytes"]["reviewable_if_unreferenced"],
            summary["projectedCatalogPruning"]["physicalPartitionBytes"]["reviewable_if_unreferenced"],
        )

        # Verify explain (both JSON and human-readable text) on rare pin, superseded candidate, hard-linked release, and RO!
        exp_rare = retention.explain_target(inv_dir, release=("DOID", ids["doid_v1_rare"]))
        self.assertEqual("protected", exp_rare["explanations"][0]["classification"])
        self.assertTrue(any(rp["rootSubtype"] == "usage_pin" for rp in exp_rare["explanations"][0]["reasonPaths"]))
        text_out = retention.format_explanation_text(exp_rare)
        self.assertIn("root:usage_pin:prod-elements", text_out)
        self.assertIn("does NOT authorize deletion", text_out)

        exp_sup = retention.explain_target(inv_dir, candidate_id=fx["hravsSupersededCandidate"]["fingerprint"])
        self.assertEqual("protected", exp_sup["explanations"][0]["classification"])
        self.assertTrue(any(rp["rootSubtype"] == "queue_receipt" for rp in exp_sup["explanations"][0]["reasonPaths"]))
        self.assertEqual(fx["hravsSupersededCandidate"]["fingerprint"], exp_sup["explanations"][0]["target"]["candidateId"])
        self.assertEqual(ids["hravs_cand_superseded_ver"], exp_sup["explanations"][0]["target"]["releaseId"])

        # Verify hard-linked INCENTIVE-VARS@shared has sharedHeldBytes > 0 and snapshot bytes excluded from marginal!
        exp_inc = retention.explain_target(inv_dir, release=("INCENTIVE-VARS", ids["incentive_shared_ver"]))
        self.assertGreater(exp_inc["explanations"][0]["storage"]["sharedHeldBytes"], 0)
        self.assertTrue(
            any(f["hardLinkObserved"] == 2 for f in exp_inc["explanations"][0]["storage"]["files"])
        )

        # Verify ZERO sensitive tokens and ZERO host temp paths leak into stdout summary, report, manifest, or graph!
        report_text = (inv_dir / "report.json").read_text(encoding="utf-8")
        manifest_text = (inv_dir / "manifest.json").read_text(encoding="utf-8")
        summary_text = encoded(summary)
        with closing(sqlite3.connect(inv_dir / "graph.sqlite")) as gdb:
            graph_dump = "\n".join(gdb.iterdump())
        for blob in (summary_text, report_text, manifest_text, graph_dump, text_out):
            for secret in fx["sensitiveTokens"]:
                self.assertNotIn(secret, blob)
            self.assertNotIn(str(self.root), blob)
            for forbidden in ("rm -rf", "rm --", "DELETE FROM", "--prune-orphans --apply"):
                self.assertNotIn(forbidden, blob)

    def test_missing_partial_stale_and_unresolvable_usage_inventories_are_blockers(self) -> None:
        fx = fixtures.build_production_shaped_fixture(self.root / "env")
        ub_old = f"release:UBERON@{fx['ids']['uberon_v1_reviewable']}"

        # 1. Missing expected scope -> UBERON@v1 MUST be blocked_unknown, NEVER reviewable_if_unreferenced!
        out_missing = self.root / "out-missing"
        sum_missing = self._run_inventory_on_fixture(fx, FIXTURE_POLICIES / "policy_missing_scope.json", out_missing)
        self.assertIn("missing_scope", sum_missing["blockers"]["byCode"])
        self.assertEqual(
            "blocked_unknown",
            load_graph_model(out_missing / sum_missing["inventoryId"] / "graph.sqlite")["nodes"][ub_old]["classification"],
        )
        # No catalog release may be reviewable when an expected scope is missing!
        sim_missing = retention.simulate_policy(
            inventory=out_missing / "active",
            policy_path=FIXTURE_POLICIES / "policy_missing_scope.json",
            include_items=True,
        )
        for item in sim_missing["projectedCatalogPruning"]["subjectAccounting"]:
            if item["subjectScope"] == "catalog":
                self.assertNotEqual("reviewable_if_unreferenced", item["classification"])

        # 2. Zero usage inventories -> missing_usage_inventory blocker!
        out_zero = self.root / "out-zero"
        sum_zero = retention.build_inventory(
            catalog=fx["catalog"],
            policy_path=FIXTURE_POLICIES / "policy_relaxed.json",
            output=out_zero,
            usage_inventories=[],
        )
        self.assertIn("missing_usage_inventory", sum_zero["blockers"]["byCode"])
        self.assertEqual(
            "blocked_unknown",
            load_graph_model(out_zero / sum_zero["inventoryId"] / "graph.sqlite")["nodes"][ub_old]["classification"],
        )

        # 3. Stale last-week inventory (10 days before asOf > maxInventoryAgeDays=7) -> stale_usage_inventory!
        stale_u = fixtures.build_usage_inventory(
            self.root / "stale-usage",
            "prod-templates",
            {"t.json": {"@id": "urn:t", "properties": {"x": {"_valueConstraints": {"branches": [{"acronym": "UBERON", "uri": "urn:u"}]}}}}},
            captured_at="2026-11-20T00:00:00Z",  # 11 days old at asOf=2026-12-01
        )
        out_stale = self.root / "out-stale"
        sum_stale = retention.build_inventory(
            catalog=fx["catalog"],
            policy_path=FIXTURE_POLICIES / "policy_relaxed.json",
            output=out_stale,
            usage_inventories=[("prod-templates", stale_u), fx["usageInventories"][1]],
        )
        self.assertIn("stale_usage_inventory", sum_stale["blockers"]["byCode"])
        self.assertEqual(
            "blocked_unknown",
            load_graph_model(out_stale / sum_stale["inventoryId"] / "graph.sqlite")["nodes"][ub_old]["classification"],
        )

        # 4. Partial inventory (diagnostics > 0) + unresolvable declared version + invalid version binding!
        partial_u = fixtures.build_usage_inventory(
            self.root / "partial-usage",
            "prod-templates",
            {
                "t.json": {
                    "@id": "urn:t2",
                    "properties": {
                        "f1": {"_valueConstraints": {"branches": [
                            {"acronym": "UBERON", "uri": "urn:u", "version": "nonexistent-version-id"},
                            {"acronym": "DOID", "uri": "urn:d", "version": "2025-10-01"},  # matches 2 declared_version rows -> ambiguous_alias!
                            {"acronym": "CL", "uri": "urn:c", "version": {}},  # invalid version binding!
                        ]}}
                    },
                }
            },
            captured_at="2026-11-30T12:00:00Z",
            inject_diagnostic=True,
        )
        out_partial = self.root / "out-partial"
        sum_partial = retention.build_inventory(
            catalog=fx["catalog"],
            policy_path=FIXTURE_POLICIES / "policy_relaxed.json",
            output=out_partial,
            usage_inventories=[("prod-templates", partial_u), fx["usageInventories"][1]],
        )
        codes = sum_partial["blockers"]["byCode"]
        self.assertIn("incomplete_usage_inventory", codes)
        self.assertIn("unresolvable_version", codes)
        self.assertIn("ambiguous_alias", codes)
        self.assertIn("invalid_version_binding", codes)
        self.assertEqual(
            "blocked_unknown",
            load_graph_model(out_partial / sum_partial["inventoryId"] / "graph.sqlite")["nodes"][ub_old]["classification"],
        )

    def test_cycles_in_lineage_and_symlink_directories_terminate_safely(self) -> None:
        fx = fixtures.build_production_shaped_fixture(self.root / "env")
        ids = fx["ids"]
        # Inject directed 3-cycle + self-loop in snapshot_property_enrichment on UBERON!
        with closing(sqlite3.connect(fx["catalog"])) as db:
            db.execute("INSERT INTO snapshot_property_enrichment VALUES ('UBERON', ?, ?)", (ids["uberon_v1_reviewable"], ids["uberon_v2_policy"]))
            db.execute("INSERT INTO snapshot_property_enrichment VALUES ('UBERON', ?, ?)", (ids["uberon_v2_policy"], ids["uberon_v3_latest"]))
            db.execute("INSERT INTO snapshot_property_enrichment VALUES ('UBERON', ?, ?)", (ids["uberon_v3_latest"], ids["uberon_v1_reviewable"]))
            db.commit()
        # Inject a directory symlink cycle inside snapshots/UBERON!
        loop_link = fx["snapshotsRoot"] / "UBERON" / "dir-cycle"
        os.symlink(fx["snapshotsRoot"] / "UBERON", loop_link)

        out = self.root / "out-cycles"
        summary = self._run_inventory_on_fixture(fx, FIXTURE_POLICIES / "policy_baseline.json", out)
        self.assertIn("symlink_path", summary["blockers"]["byCode"])

        exp = retention.explain_target(out / "active", release=("UBERON", ids["uberon_v1_reviewable"]))
        self.assertGreater(exp["explanations"][0]["cyclesDetected"], 0)
        # All returned reason paths must be strictly acyclic!
        for rp in exp["explanations"][0]["reasonPaths"]:
            visited = [rp["steps"][0]["from"]] + [s["to"] for s in rp["steps"]]
            self.assertEqual(len(visited), len(set(visited)))

    def test_symlinks_external_hardlinks_missing_bytes_and_unknown_formats_are_blockers(self) -> None:
        fx = fixtures.build_production_shaped_fixture(self.root / "env")
        ids = fx["ids"]
        # 1. Missing bytes: delete UBERON@v1 snapshot file on disk.
        ub_v1_path = fx["snapshotsRoot"] / "UBERON" / f"{ids['uberon_v1_reviewable']}.sqlite"
        ub_v1_path.unlink()
        # 2. Symlink snapshot file: replace UBERON@v2 with a symlink to outside target.
        outside = self.root / "outside"
        outside.mkdir()
        ext_target = outside / "external.sqlite"
        fixtures.write_snapshot_sqlite(ext_target, [("http://example.org/X", "X")])
        ub_v2_path = fx["snapshotsRoot"] / "UBERON" / f"{ids['uberon_v2_policy']}.sqlite"
        ub_v2_path.unlink()
        os.symlink(ext_target, ub_v2_path)
        # 3. External hard link: link CEDARVS@v1 to an unscanned path outside store -> st_nlink=2, observed=1!
        cedarvs_v1_path = fx["snapshotsRoot"] / "CEDARVS" / f"{ids['cedarvs_v1_protected_src']}.sqlite"
        os.link(cedarvs_v1_path, outside / "external-hardlink.sqlite")
        # 4. Unknown format file in snapshots/ and non-snapshot SQLite orphan in snapshots/!
        (fx["snapshotsRoot"] / "UBERON" / "mystery.bin").write_bytes(b"not-a-known-format")
        fake_orphan = fx["snapshotsRoot"] / "UBERON" / (fixtures.det_hash("fake-orphan") + ".sqlite")
        with closing(sqlite3.connect(fake_orphan)) as db:
            db.execute("CREATE TABLE unrelated(x TEXT)")
            db.commit()
        # 5. Working copy whose original archive is missing!
        orphan_wc = fx["snapshotsRoot"] / "UBERON" / "raw" / (fixtures.det_hash("missing-orig") + ".gz.expanded")
        orphan_wc.parent.mkdir(parents=True, exist_ok=True)
        orphan_wc.write_bytes(b"expanded-without-original")

        out = self.root / "out-blockers"
        summary = self._run_inventory_on_fixture(fx, FIXTURE_POLICIES / "policy_relaxed.json", out)
        codes = summary["blockers"]["byCode"]
        for expected_code in ("missing_bytes", "symlink_path", "external_hard_link", "unknown_format"):
            self.assertIn(expected_code, codes)

        nodes = load_graph_model(out / summary["inventoryId"] / "graph.sqlite")["nodes"]
        self.assertEqual("blocked_unknown", nodes[f"release:UBERON@{ids['uberon_v1_reviewable']}"]["classification"])
        self.assertEqual("blocked_unknown", nodes[f"release:UBERON@{ids['uberon_v2_policy']}"]["classification"])
        self.assertEqual("blocked_unknown", nodes[f"release:CEDARVS@{ids['cedarvs_v1_protected_src']}"]["classification"])
        self.assertEqual("blocked_unknown", nodes["file:catalog:primary/snapshots/UBERON/mystery.bin"]["classification"])
        self.assertEqual("blocked_unknown", nodes[f"file:catalog:primary/snapshots/UBERON/{fake_orphan.name}"]["classification"])
        self.assertEqual("blocked_unknown", nodes[f"file:catalog:primary/snapshots/UBERON/raw/{orphan_wc.name}"]["classification"])

    def test_interrupted_publication_input_blockers_and_atomic_output_recovery(self) -> None:
        fx = fixtures.build_production_shaped_fixture(self.root / "env")
        out = self.root / "out-atomic"

        # 1. First publish a clean inventory so active -> first_id.
        first = self._run_inventory_on_fixture(fx, FIXTURE_POLICIES / "policy_baseline.json", out)
        first_dir = (out / "active").resolve()
        self.assertEqual(first["inventoryId"], first_dir.name)

        # 2. Simulate an interrupted publication during a second inventory run (different policy).
        def crash_before_publish(_stage_dir: Path) -> None:
            raise RuntimeError("simulated mid-publication crash")

        with self.assertRaisesRegex(RuntimeError, "simulated mid-publication crash"):
            self._run_inventory_on_fixture(
                fx, FIXTURE_POLICIES / "policy_relaxed.json", out, _pre_commit_hook=crash_before_publish
            )

        # Active pointer must still point to the intact first generation, with no partial leftovers!
        self.assertEqual(first_dir, (out / "active").resolve())
        self.assertEqual(sorted([first["inventoryId"], "active"]), sorted(p.name for p in out.iterdir()))
        verdict = retention.verify_inventory(inventory=out / "active")
        self.assertEqual("valid", verdict["status"])

        # 3. Input-side interrupted publication artifacts: hot -journal, .publish-*.tmp, unmarked .pending-*!
        (fx["store"] / "catalog.sqlite-journal").write_bytes(b"hot-rollback-journal-bytes")
        (fx["snapshotsRoot"] / "UBERON" / ".publish-12345.tmp").write_bytes(b"partial-copy")
        unmarked_pending = fx["refreshDir"] / "candidates" / ".pending-crash"
        unmarked_pending.mkdir()
        (unmarked_pending / "partial.sqlite").write_bytes(b"half-extracted")

        out_interrupted = self.root / "out-interrupted"
        sum_int = self._run_inventory_on_fixture(fx, FIXTURE_POLICIES / "policy_relaxed.json", out_interrupted)
        self.assertIn("interrupted_publication", sum_int["blockers"]["byCode"])
        self.assertIn("unmarked_pending_staging", sum_int["blockers"]["byCode"])
        nodes = load_graph_model(out_interrupted / sum_int["inventoryId"] / "graph.sqlite")["nodes"]
        self.assertEqual("blocked_unknown", nodes["pending_work:refresh:0:.pending-crash"]["classification"])
        self.assertEqual("blocked_unknown", nodes["file:catalog:primary/snapshots/UBERON/.publish-12345.tmp"]["classification"])

    def test_verify_detects_stale_inputs_catalog_policy_and_tampering(self) -> None:
        fx = fixtures.build_production_shaped_fixture(self.root / "env")
        out = self.root / "out"
        plans = self.root / "plans"
        policy_copy = self.root / "policy.json"
        shutil.copyfile(FIXTURE_POLICIES / "policy_baseline.json", policy_copy)

        summary = self._run_inventory_on_fixture(fx, policy_copy, out)
        inv_dir = out / summary["inventoryId"]
        sim = retention.simulate_policy(inventory=inv_dir, policy_path=policy_copy, output=plans)
        plan_file = plans / f"plan-{sim['simulationId']}.json"
        self.assertTrue(plan_file.is_file())

        def verify_all(pol=policy_copy, plan=plan_file):
            return retention.verify_inventory(
                inventory=inv_dir,
                plan=plan,
                policy_path=pol,
                catalog=fx["catalog"],
                search_index=fx["searchIndex"],
                usage_inventories=fx["usageInventories"],
                refresh_dirs=[fx["refreshDir"]],
                queue_roots=[fx["queueRoot"]],
                evidence_roots=[fx["evidenceRoot"]],
            )

        self.assertEqual("valid", verify_all()["status"])

        # (a) Policy change -> stale plan & stale inventory!
        alt_policy = self.root / "policy-changed.json"
        pol_obj = json.loads(policy_copy.read_text(encoding="utf-8"))
        pol_obj["retentionWindowDays"] = 45
        alt_policy.write_text(json.dumps(pol_obj), encoding="utf-8")
        v_pol = verify_all(pol=alt_policy)
        self.assertEqual("stale", v_pol["status"])
        self.assertTrue(any("policy" in msg.lower() for msg in v_pol["staleFindings"]))
        v_inv_pol = verify_all(pol=alt_policy, plan=None)
        self.assertEqual("stale", v_inv_pol["status"])

        # (b) Snapshot file byte change -> stale!
        wc = fx["store"] / fx["doidWorkingCopyRel"]
        orig_wc = wc.read_bytes()
        wc.write_bytes(orig_wc + b"!")
        v_file = verify_all()
        self.assertEqual("stale", v_file["status"])
        self.assertTrue(any("changed" in msg.lower() for msg in v_file["staleFindings"]))
        wc.write_bytes(orig_wc)
        self.assertEqual("valid", verify_all()["status"])

        # (c) Catalog tag change (moving latest) -> stale!
        cat_backup = fx["catalog"].read_bytes()
        with closing(sqlite3.connect(fx["catalog"])) as db:
            db.execute("UPDATE version_tag SET version_id=? WHERE acronym='UBERON' AND tag='latest'",
                       (fx["ids"]["uberon_v2_policy"],))
            db.commit()
        v_cat = verify_all()
        self.assertEqual("stale", v_cat["status"])
        self.assertTrue(any("catalog.sqlite" in msg for msg in v_cat["staleFindings"]))
        fx["catalog"].write_bytes(cat_backup)
        self.assertEqual("valid", verify_all()["status"])

        # (d) Tampering with graph.sqlite, report.json, manifest.json, and plan JSON -> tampered!
        # Tamper graph.sqlite
        g_orig = (inv_dir / "graph.sqlite").read_bytes()
        with closing(sqlite3.connect(inv_dir / "graph.sqlite")) as gdb:
            gdb.execute("UPDATE node SET classification='reviewable_if_unreferenced' WHERE classification='protected'")
            gdb.commit()
        v_gt = retention.verify_inventory(inventory=inv_dir)
        self.assertEqual("tampered", v_gt["status"])
        with self.assertRaisesRegex(ValueError, "integrity"):
            retention.explain_target(inv_dir, acronym="DOID")
        (inv_dir / "graph.sqlite").write_bytes(g_orig)

        # Tamper report.json
        r_orig = (inv_dir / "report.json").read_bytes()
        (inv_dir / "report.json").write_bytes(r_orig.replace(b'"authorizesDeletion": false', b'"authorizesDeletion": true'))
        self.assertEqual("tampered", retention.verify_inventory(inventory=inv_dir)["status"])
        (inv_dir / "report.json").write_bytes(r_orig)

        # Tamper saved plan JSON
        p_orig = plan_file.read_bytes()
        plan_file.write_bytes(p_orig.replace(b'"authorizesDeletion": false', b'"authorizesDeletion": true'))
        self.assertEqual("tampered", retention.verify_inventory(inventory=inv_dir, plan=plan_file)["status"])
        plan_file.write_bytes(p_orig)
        self.assertEqual("valid", verify_all()["status"])

    def test_exact_byte_accounting_unsatisfiable_budget_and_policy_monotonicity(self) -> None:
        fx = fixtures.build_production_shaped_fixture(self.root / "env")
        out = self.root / "out"
        self._run_inventory_on_fixture(fx, FIXTURE_POLICIES / "policy_baseline.json", out)
        inv_dir = out / "active"

        # 1. Exact partition sum invariant + deduplicated shared bytes > 0!
        sim_base = retention.simulate_policy(
            inventory=inv_dir, policy_path=FIXTURE_POLICIES / "policy_baseline.json", include_items=True
        )
        proj = sim_base["projectedCatalogPruning"]
        part = proj["physicalPartitionBytes"]
        self.assertEqual(
            proj["totalUniqueBytes"],
            part["protected"] + part["policy_retained"] + part["blocked_unknown"] + part["reviewable_if_unreferenced"],
        )
        self.assertGreater(proj["deduplicatedSharedBytes"], 0)
        self.assertGreaterEqual(proj["hardLinkedPhysicalFiles"], 1)
        self.assertGreaterEqual(proj["sharedPhysicalFiles"], 2)

        # 2. Unsatisfiable disk budget CANNOT override catalog reachability, approval, pins, rollback, or blockers!
        sim_tight = retention.simulate_policy(
            inventory=inv_dir,
            policy_path=FIXTURE_POLICIES / "policy_tight_budget.json",
            compare_policy_path=FIXTURE_POLICIES / "policy_baseline.json",
            include_items=True,
        )
        tb = sim_tight["projectedCatalogPruning"]["budget"]
        self.assertEqual("unsatisfiable", tb["status"])
        self.assertFalse(tb["satisfiableUnderCurrentPolicy"])
        self.assertFalse(tb["catalogAndApprovalOverridable"])
        self.assertEqual(tb["nonNegotiableFloorBytes"] - 1024, tb["shortfallBytes"])
        self.assertGreater(tb["catalogReachableUniqueBytes"], 0)
        self.assertGreater(tb["approvalProtectedUniqueBytes"], 0)
        # Verify scenarioDiff captured transitions from baseline -> tight/relaxed!
        diff = sim_tight["scenarioDiff"]["projectedCatalogPruning"]
        self.assertGreater(diff["changedSubjectCount"], 0)
        self.assertFalse(diff["authorizesDeletion"])

        # 3. Budget between nonNegotiableFloorBytes and projectedRetainedUniqueBytes -> satisfiable_only_by_relaxing_policy!
        base_budget = sim_base["projectedCatalogPruning"]["budget"]
        mid_budget = (base_budget["nonNegotiableFloorBytes"] + base_budget["projectedRetainedUniqueBytes"]) // 2
        if base_budget["nonNegotiableFloorBytes"] < mid_budget < base_budget["projectedRetainedUniqueBytes"]:
            pol_mid = json.loads((FIXTURE_POLICIES / "policy_baseline.json").read_text(encoding="utf-8"))
            pol_mid["diskBudgetBytes"] = mid_budget
            pol_mid_path = self.root / "pol_mid.json"
            pol_mid_path.write_text(json.dumps(pol_mid), encoding="utf-8")
            sim_mid = retention.simulate_policy(inventory=inv_dir, policy_path=pol_mid_path)
            mb = sim_mid["projectedCatalogPruning"]["budget"]
            self.assertEqual("satisfiable_only_by_relaxing_policy", mb["status"])
            self.assertGreater(mb["minPolicyRetainedItemsToRelax"], 0)

        # 4. Systematic policy monotonicity sweep over windows, depths, and budgets!
        base_pol = json.loads((FIXTURE_POLICIES / "policy_relaxed.json").read_text(encoding="utf-8"))

        def run_pol(**overrides):
            p = {**base_pol, **overrides}
            pp = self.root / f"pol_{sha256_bytes(encoded(p).encode())[:12]}.json"
            pp.write_text(json.dumps(p), encoding="utf-8")
            return retention.simulate_policy(inventory=inv_dir, policy_path=pp, include_items=True)

        # Monotonicity in retentionWindowDays (with depth=1)
        prev_rev: set[str] | None = None
        prev_bytes: int | None = None
        for win in (0, 30, 90, 180, 500):
            res = run_pol(retentionWindowDays=win, historyDepth=1)
            cur_rev = {
                item["nodeId"]
                for item in res["projectedCatalogPruning"]["subjectAccounting"]
                if item["classification"] == "reviewable_if_unreferenced"
            }
            cur_bytes = res["projectedCatalogPruning"]["physicalPartitionBytes"]["reviewable_if_unreferenced"]
            if prev_rev is not None:
                self.assertTrue(cur_rev <= prev_rev, f"Window monotonicity violated at {win}")
                self.assertLessEqual(cur_bytes, prev_bytes)
            prev_rev, prev_bytes = cur_rev, cur_bytes

        # Monotonicity in historyDepth (with window=0)
        prev_rev = None
        prev_bytes = None
        for depth in (0, 1, 2, 3, 5):
            res = run_pol(retentionWindowDays=0, historyDepth=depth)
            cur_rev = {
                item["nodeId"]
                for item in res["projectedCatalogPruning"]["subjectAccounting"]
                if item["classification"] == "reviewable_if_unreferenced"
            }
            cur_bytes = res["projectedCatalogPruning"]["physicalPartitionBytes"]["reviewable_if_unreferenced"]
            if prev_rev is not None:
                self.assertTrue(cur_rev <= prev_rev, f"Depth monotonicity violated at {depth}")
                self.assertLessEqual(cur_bytes, prev_bytes)
            prev_rev, prev_bytes = cur_rev, cur_bytes

        # Monotonicity in diskBudgetBytes
        prev_shortfall: int | None = None
        for b in (0, 1024, 50_000, 150_000, 500_000, 10_000_000):
            res = run_pol(diskBudgetBytes=b)
            sf = res["projectedCatalogPruning"]["budget"]["shortfallBytes"]
            if prev_shortfall is not None:
                self.assertLessEqual(sf, prev_shortfall)
            prev_shortfall = sf

    def test_independent_small_graph_oracle_exact_parity(self) -> None:
        fx = fixtures.build_production_shaped_fixture(self.root / "env")
        for pol_name in (
            "policy_baseline.json",
            "policy_relaxed.json",
            "policy_tight_budget.json",
            "policy_missing_scope.json",
        ):
            with self.subTest(policy=pol_name):
                out = self.root / f"oracle-{pol_name}"
                pol_path = FIXTURE_POLICIES / pol_name
                policy_obj, _ = load_policy(pol_path)
                summary = self._run_inventory_on_fixture(fx, pol_path, out)
                inv_dir = out / summary["inventoryId"]
                sim = retention.simulate_policy(inventory=inv_dir, policy_path=pol_path, include_items=True)

                for key, staged_only in (("stagedOnly", True), ("projectedCatalogPruning", False)):
                    oracle = independent_graph_oracle(
                        inv_dir / "graph.sqlite",
                        disk_budget=policy_obj["diskBudgetBytes"],
                        staged_only=staged_only,
                    )
                    actual = sim[key]
                    actual_cls = {item["nodeId"]: item["classification"] for item in actual["subjectAccounting"]}
                    actual_marg = {item["nodeId"]: item["marginalReclaimableBytes"] for item in actual["subjectAccounting"]}

                    self.assertEqual(oracle["subjectClassifications"], actual_cls)
                    self.assertEqual(oracle["totalUniqueBytes"], actual["totalUniqueBytes"])
                    self.assertEqual(oracle["physicalPartitionBytes"], actual["physicalPartitionBytes"])
                    self.assertEqual(oracle["marginal"], actual_marg)
                    self.assertEqual(oracle["nonNegotiableFloorBytes"], actual["budget"]["nonNegotiableFloorBytes"])
                    self.assertEqual(oracle["budgetStatus"], actual["budget"]["status"])
                    self.assertEqual(oracle["shortfallBytes"], actual["budget"]["shortfallBytes"])

    def test_deterministic_output_across_separate_directories_and_rejects_missing_as_of(self) -> None:
        fx_a = fixtures.build_production_shaped_fixture(self.root / "copy-alpha")
        fx_b = fixtures.build_production_shaped_fixture(self.root / "copy-beta")
        out_a = self.root / "out-alpha"
        out_b = self.root / "out-beta"

        sum_a = self._run_inventory_on_fixture(fx_a, FIXTURE_POLICIES / "policy_baseline.json", out_a)
        sum_b = self._run_inventory_on_fixture(fx_b, FIXTURE_POLICIES / "policy_baseline.json", out_b)

        self.assertEqual(sum_a, sum_b)
        dir_a = out_a / sum_a["inventoryId"]
        dir_b = out_b / sum_b["inventoryId"]
        self.assertEqual((dir_a / "report.json").read_bytes(), (dir_b / "report.json").read_bytes())
        self.assertEqual(
            load_graph_model(dir_a / "graph.sqlite")["logicalDigest"],
            load_graph_model(dir_b / "graph.sqlite")["logicalDigest"],
        )

        # Reject missing or naive asOf so local clock can never be used implicitly.
        for bad_policy in (
            {"schemaVersion": 1, "retentionWindowDays": 30, "historyDepth": 1},
            {"schemaVersion": 1, "asOf": "2026-12-01T00:00:00", "retentionWindowDays": 30, "historyDepth": 1},
            {"schemaVersion": 1, "asOf": "2026-12-01", "retentionWindowDays": 30, "historyDepth": 1},
        ):
            bp = self.root / "bad_policy.json"
            bp.write_text(json.dumps(bad_policy), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_policy(bp)

    def test_input_tree_byte_unchanged_after_success_failure_and_readonly_mount(self) -> None:
        env_dir = self.root / "immutable-env"
        fx = fixtures.build_production_shaped_fixture(env_dir)
        before = snapshot_tree(env_dir)

        # 1. Success path: inventory + explain + simulate + verify
        out = self.root / "out-imm"
        summary = self._run_inventory_on_fixture(fx, FIXTURE_POLICIES / "policy_baseline.json", out)
        retention.explain_target(out / "active", acronym="DOID")
        retention.simulate_policy(inventory=out / "active", policy_path=FIXTURE_POLICIES / "policy_relaxed.json")
        v = retention.verify_inventory(
            inventory=out / "active",
            policy_path=FIXTURE_POLICIES / "policy_baseline.json",
            catalog=fx["catalog"],
            search_index=fx["searchIndex"],
            usage_inventories=fx["usageInventories"],
            refresh_dirs=[fx["refreshDir"]],
            queue_roots=[fx["queueRoot"]],
            evidence_roots=[fx["evidenceRoot"]],
        )
        self.assertEqual("valid", v["status"])
        self.assertEqual(before, snapshot_tree(env_dir))

        # 2. Forced failure paths: bad policy, output overlapping input, mid-commit crash, untrusted output dir
        bad_pol = self.root / "bad.json"
        bad_pol.write_text("{not-json", encoding="utf-8")
        with self.assertRaises(ValueError):
            self._run_inventory_on_fixture(fx, bad_pol, self.root / "out-fail1")
        with self.assertRaises(ValueError):
            self._run_inventory_on_fixture(fx, FIXTURE_POLICIES / "policy_baseline.json", fx["store"] / "nested-out")
        with self.assertRaises(ValueError):
            self._run_inventory_on_fixture(fx, FIXTURE_POLICIES / "policy_baseline.json", fx["queueRoot"] / "nested-out")
        untrusted = self.root / "world-readable"
        untrusted.mkdir(mode=0o755)
        untrusted.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "owner-only"):
            self._run_inventory_on_fixture(fx, FIXTURE_POLICIES / "policy_baseline.json", untrusted)
        self.assertEqual(before, snapshot_tree(env_dir))

        # 3. OS-enforced read-only input tree (0555 dirs / 0444 files): all operations MUST succeed!
        saved_modes = chmod_tree_readonly(env_dir)
        try:
            ro_before = snapshot_tree(env_dir)
            out_ro = self.root / "out-ro"
            sum_ro = self._run_inventory_on_fixture(fx, FIXTURE_POLICIES / "policy_baseline.json", out_ro)
            self.assertEqual(summary["inventoryId"], sum_ro["inventoryId"])
            v_ro = retention.verify_inventory(
                inventory=out_ro / "active",
                policy_path=FIXTURE_POLICIES / "policy_baseline.json",
                catalog=fx["catalog"],
                search_index=fx["searchIndex"],
                usage_inventories=fx["usageInventories"],
                refresh_dirs=[fx["refreshDir"]],
                queue_roots=[fx["queueRoot"]],
                evidence_roots=[fx["evidenceRoot"]],
            )
            self.assertEqual("valid", v_ro["status"])
            self.assertEqual(ro_before, snapshot_tree(env_dir))
        finally:
            restore_modes(saved_modes)
        self.assertEqual(before, snapshot_tree(env_dir))

    def test_shared_reviewable_hardlink_vs_distinct_copy_and_staging_edge_cases(self) -> None:
        """Verify hardlink-vs-copy byte accounting, shared reviewables, pending workdirs,
        validationRevision=0, history collisions, and review/delta evidence roots."""
        env = self.root / "edge-env"
        store = env / "store"
        store.mkdir(parents=True)
        cat = store / "catalog.sqlite"
        refresh = store / "catalog.sqlite.refresh"
        cand_root = refresh / "candidates"
        cand_root.mkdir(parents=True)
        ev_root = env / "evidence"
        (ev_root / "reviews").mkdir(parents=True)
        (ev_root / "deltas").mkdir(parents=True)
        usage_root = env / "usage"
        usage_root.mkdir(parents=True)

        v_latest = fixtures.det_hash("E:latest")
        v_rev_a = fixtures.det_hash("E:revA")
        v_rev_b = fixtures.det_hash("E:revB")
        v_copy_c = fixtures.det_hash("E:copyC")
        v_delta_comp = fixtures.det_hash("COMP:delta-fixed")
        v_comp_latest = fixtures.det_hash("COMP:latest")
        v_rev_review = fixtures.det_hash("COMP:review-ref")

        # Create snapshot bytes: revA and revB are HARD-LINKED (1 physical inode), copyC is a COPY (separate inode)!
        p_latest = store / f"snapshots/E/{v_latest}.sqlite"
        p_rev_a = store / f"snapshots/E/{v_rev_a}.sqlite"
        p_rev_b = store / f"snapshots/E/{v_rev_b}.sqlite"
        p_copy_c = store / f"snapshots/E/{v_copy_c}.sqlite"
        fixtures.write_snapshot_sqlite(p_latest, [("urn:e:latest", "Latest")], mtime_iso="2026-11-25T00:00:00Z")
        fixtures.write_snapshot_sqlite(p_rev_a, [("urn:e:shared", "SharedOld")], mtime_iso="2025-01-01T00:00:00Z")
        os.link(p_rev_a, p_rev_b)  # Hard-linked to revA!
        shutil.copyfile(p_rev_a, p_copy_c)  # Byte-identical COPY (distinct inode)!

        p_comp_latest = store / f"snapshots/COMP/{v_comp_latest}.sqlite"
        p_delta_comp = store / f"snapshots/COMP/{v_delta_comp}.sqlite"
        p_rev_review = store / f"snapshots/COMP/{v_rev_review}.sqlite"
        fixtures.write_snapshot_sqlite(p_comp_latest, [("urn:c:latest", "CLatest")], mtime_iso="2026-11-25T00:00:00Z")
        fixtures.write_snapshot_sqlite(p_delta_comp, [("urn:c:delta", "CDelta")], mtime_iso="2025-01-01T00:00:00Z")
        fixtures.write_snapshot_sqlite(p_rev_review, [("urn:c:rev", "CRev")], mtime_iso="2025-01-01T00:00:00Z")

        snap_size = p_rev_a.stat().st_size

        with closing(sqlite3.connect(cat)) as db:
            db.executescript(fixtures.CATALOG_SCHEMA_SQL)
            for acr, iri in (("E", "http://example.org/e"), ("COMP", "http://example.org/comp")):
                db.execute("INSERT INTO ontology VALUES (?, ?)", (iri, acr))
                db.execute("INSERT INTO ontology_source VALUES (?, ?, ?, NULL, 'OWL', NULL, 'ontology')", (acr, iri, acr))
            for acr, ver, rel_p, dt, sub in (
                ("E", v_latest, f"snapshots/E/{v_latest}.sqlite", "2026-11-25T00:00:00Z", 4),
                ("E", v_rev_a, f"snapshots/E/{v_rev_a}.sqlite", "2025-01-01T00:00:00Z", 1),
                ("E", v_rev_b, f"snapshots/E/{v_rev_b}.sqlite", "2025-01-02T00:00:00Z", 2),
                ("E", v_copy_c, f"snapshots/E/{v_copy_c}.sqlite", "2025-01-03T00:00:00Z", 3),
                ("COMP", v_comp_latest, f"snapshots/COMP/{v_comp_latest}.sqlite", "2026-11-25T00:00:00Z", 3),
                ("COMP", v_delta_comp, f"snapshots/COMP/{v_delta_comp}.sqlite", "2025-01-01T00:00:00Z", 1),
                ("COMP", v_rev_review, f"snapshots/COMP/{v_rev_review}.sqlite", "2025-01-02T00:00:00Z", 2),
            ):
                db.execute(
                    "INSERT INTO snapshot VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (ver, acr, dt[:10], dt, dt, "OWL", "subsumption", 1, 0, rel_p,
                     fixtures.det_hash(f"raw:{ver}"), "public", "bioportal", sub, dt[:10]),
                )
            db.execute("INSERT INTO version_tag VALUES ('E', 'latest', ?)", (v_latest,))
            db.execute("INSERT INTO version_tag VALUES ('COMP', 'latest', ?)", (v_comp_latest,))
            db.commit()

        # Active in-progress .pending-active (within abandonedPendingDays=3) vs expired .pending-old (10 days old)
        p_active = cand_root / ".pending-active"
        p_active.mkdir()
        (p_active / ".worker-pid").write_text("999991", encoding="utf-8")
        (p_active / "work.tmp").write_bytes(b"active-staging-work" * 20)
        fixtures.set_mtime_iso(p_active / ".worker-pid", "2026-11-30T12:00:00Z")

        p_old = cand_root / ".pending-expired"
        p_old.mkdir()
        (p_old / ".worker-pid").write_text("999992", encoding="utf-8")
        (p_old / "work.tmp").write_bytes(b"expired-staging-work" * 20)
        fixtures.set_mtime_iso(p_old / ".worker-pid", "2026-11-10T00:00:00Z")

        # Legacy validationRevision=0 Ready candidate AND history-colliding candidate
        legacy_cand = fixtures.build_staged_candidate(
            cand_root,
            acronym="E",
            base_version=v_latest,
            candidate_version=fixtures.det_hash("E:legacy-ready"),
            backend="bioportal",
            submission_id=5,
            raw_bytes=b"legacy-ready-bytes",
            concepts=[("urn:e:leg", "Leg")],
            ingested_at="2026-11-28T00:00:00Z",
            canonical_iri="http://example.org/e",
        )
        collision_cand = fixtures.build_staged_candidate(
            cand_root,
            acronym="COMP",
            base_version=v_comp_latest,
            candidate_version=v_delta_comp,  # collides with historical catalog release!
            backend="bioportal",
            submission_id=4,
            raw_bytes=b"collision-bytes",
            concepts=[("urn:c:delta", "CDelta")],
            ingested_at="2026-11-28T00:00:00Z",
            canonical_iri="http://example.org/comp",
        )
        with closing(sqlite3.connect(refresh / "state.sqlite")) as sdb:
            sdb.execute("CREATE TABLE checks(acronym TEXT PRIMARY KEY, entry TEXT NOT NULL)")
            sdb.execute("INSERT INTO checks VALUES ('E', ?)", (encoded({
                "source": {"acronym": "E", "provider": "bioportal", "version": v_latest,
                           "rawHash": fixtures.det_hash(f"raw:{v_latest}"), "submission": 4, "format": "OWL"},
                "checked": 1795824000000, "next": 1795910400000, "failures": 0,
                "result": {"status": "Ready", "upstream": "5", "reason": None,
                           "candidate": legacy_cand["version"], "approval": legacy_cand["fingerprint"],
                           "validationRevision": 0},  # legacy revision -> blocked!
            }),))
            sdb.commit()

        # Evidence: ontology_delta protecting COMP@v_delta_comp as fixed companion, and release_review protecting COMP@v_rev_review!
        delta_dir = ev_root / "deltas" / fixtures.det_hash("delta-1")
        delta_dir.mkdir(parents=True)
        (delta_dir / "summary.json").write_text(encoded({
            "inputs": {
                "acronym": "E",
                "sources": {
                    "baseline": {"acronym": "E", "version": v_latest},
                    "candidate": {"acronym": "E", "version": v_latest},
                    "fixed": {"COMP": {"version": v_delta_comp}},
                },
            }
        }), encoding="utf-8")

        rev_inputs = {
            "acronym": "COMP",
            "run": fixtures.det_hash("run-placeholder"),
            "releases": [{"acronym": "COMP", "version": v_rev_review}],
        }
        rev_id = sha256_bytes(encoded(rev_inputs).encode("utf-8"))
        (ev_root / "reviews" / f"{rev_id}.json").write_text(encoded({"inputs": rev_inputs}), encoding="utf-8")

        u_scope = fixtures.build_usage_inventory(
            usage_root, "single-scope",
            {"t.json": {"@id": "urn:t", "properties": {"a": {"_valueConstraints": {"branches": [{"acronym": "E", "uri": "urn:e:latest"}]}}}}},
            captured_at="2026-11-30T00:00:00Z",
        )
        pol_path = self.root / "edge-policy.json"
        pol_path.write_text(json.dumps({
            "schemaVersion": 1,
            "policyName": "edge-policy",
            "asOf": "2026-12-01T00:00:00Z",
            "retentionWindowDays": 30,
            "historyDepth": 1,
            "stagingRetentionDays": 7,
            "abandonedPendingDays": 3,
            "workingCopyGraceDays": 1,
            "maxInventoryAgeDays": 7,
            "diskBudgetBytes": None,
            "expectedScopes": ["single-scope"],
            "scenarioMode": "both",
        }), encoding="utf-8")

        out = self.root / "edge-out"
        summary = retention.build_inventory(
            catalog=cat,
            policy_path=pol_path,
            output=out,
            usage_inventories=[("single-scope", u_scope)],
            refresh_dirs=[refresh],
            evidence_roots=[ev_root],
        )
        inv_dir = out / summary["inventoryId"]
        sim = retention.simulate_policy(inventory=inv_dir, policy_path=pol_path, include_items=True)
        acct = {item["nodeId"]: item for item in sim["projectedCatalogPruning"]["subjectAccounting"]}

        # Shared reviewable hard link (revA & revB): each has marginalReclaimableBytes == 0,
        # while copyC (separate inode!) has marginalReclaimableBytes == snap_size,
        # and group reviewable unique bytes counts revA/revB ONCE + copyC ONCE + expired pending dir!
        self.assertEqual("reviewable_if_unreferenced", acct[f"release:E@{v_rev_a}"]["classification"])
        self.assertEqual("reviewable_if_unreferenced", acct[f"release:E@{v_rev_b}"]["classification"])
        self.assertEqual("reviewable_if_unreferenced", acct[f"release:E@{v_copy_c}"]["classification"])
        self.assertEqual(0, acct[f"release:E@{v_rev_a}"]["marginalReclaimableBytes"])
        self.assertEqual(0, acct[f"release:E@{v_rev_b}"]["marginalReclaimableBytes"])
        self.assertEqual(snap_size, acct[f"release:E@{v_copy_c}"]["marginalReclaimableBytes"])

        # Pending active vs expired
        self.assertEqual("protected", acct["pending_work:refresh:0:.pending-active"]["classification"])
        self.assertEqual("reviewable_if_unreferenced", acct["pending_work:refresh:0:.pending-expired"]["classification"])

        # Legacy validationRevision=0 Ready candidate & history-colliding candidate -> blocked_unknown!
        self.assertEqual("blocked_unknown", acct[f"candidate:{legacy_cand['fingerprint']}"]["classification"])
        self.assertEqual("blocked_unknown", acct[f"candidate:{collision_cand['fingerprint']}"]["classification"])

        # Delta fixed companion and release_review reference -> protected!
        self.assertEqual("protected", acct[f"release:COMP@{v_delta_comp}"]["classification"])
        self.assertEqual("protected", acct[f"release:COMP@{v_rev_review}"]["classification"])

        # Independent oracle MUST match 100% on this tricky edge-case graph too!
        oracle = independent_graph_oracle(inv_dir / "graph.sqlite", disk_budget=None, staged_only=False)
        self.assertEqual(oracle["totalUniqueBytes"], sim["projectedCatalogPruning"]["totalUniqueBytes"])
        self.assertEqual(oracle["physicalPartitionBytes"], sim["projectedCatalogPruning"]["physicalPartitionBytes"])
        self.assertEqual(oracle["marginal"], {k: v["marginalReclaimableBytes"] for k, v in acct.items()})

    def test_ten_x_historical_growth_scale_and_bounded_memory(self) -> None:
        # 50 ontologies x 40 historical releases = 2,000 releases + 200 shared raw archives + 40 staged candidates.
        fx = fixtures.build_growth_trial_fixture(
            self.root / "growth", num_ontologies=50, releases_per_ontology=40, num_staged_candidates=40
        )
        out = self.root / "growth-out"

        tracemalloc.start()
        t0 = time.perf_counter()
        summary = retention.build_inventory(
            catalog=fx["catalog"],
            policy_path=fx["policyPath"],
            output=out,
            usage_inventories=fx["usageInventories"],
            refresh_dirs=[fx["refreshDir"]],
            queue_roots=[fx["queueRoot"]],
        )
        inv_sec = time.perf_counter() - t0
        _, peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        self.assertEqual(2000, summary["counts"]["releases"])
        self.assertEqual(40, summary["counts"]["stagedCandidates"])
        self.assertEqual(0, summary["blockers"]["total"])
        part = summary["projectedCatalogPruning"]["physicalPartitionBytes"]
        self.assertEqual(
            summary["projectedCatalogPruning"]["totalUniqueBytes"],
            part["protected"] + part["policy_retained"] + part["blocked_unknown"] + part["reviewable_if_unreferenced"],
        )
        # Bounded Python heap: well below 128 MiB for 2,000 releases!
        self.assertLess(peak_bytes, 128 * 1024 * 1024)
        self.assertLess(inv_sec, 60.0)

        # Spot-check explain & simulate performance on the 10x graph.
        pinned_acr, pinned_ver = fx["pinnedPairs"][0]
        exp = retention.explain_target(out / "active", release=(pinned_acr, pinned_ver))
        self.assertEqual("protected", exp["explanations"][0]["classification"])
        verdict = retention.verify_inventory(inventory=out / "active", policy_path=fx["policyPath"])
        self.assertEqual("valid", verdict["status"])

    def test_cli_subcommands_end_to_end_and_exit_codes(self) -> None:
        fx = fixtures.build_production_shaped_fixture(self.root / "cli-env")
        out = self.root / "cli-out"
        plans = self.root / "cli-plans"

        def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [sys.executable, "-B", str(CLI), *args],
                capture_output=True,
                text=True,
                check=False,
            )

        # 1. inventory
        p_inv = run_cli(
            "inventory",
            "--catalog", str(fx["catalog"]),
            "--search-index", str(fx["searchIndex"]),
            "--usage", "prod-templates", str(fx["usageInventories"][0][1]),
            "--usage", "prod-elements", str(fx["usageInventories"][1][1]),
            "--refresh-dir", str(fx["refreshDir"]),
            "--queue-root", str(fx["queueRoot"]),
            "--evidence-root", str(fx["evidenceRoot"]),
            "--policy", str(FIXTURE_POLICIES / "policy_baseline.json"),
            "--output", str(out),
        )
        self.assertEqual(0, p_inv.returncode, p_inv.stderr)
        inv_json = json.loads(p_inv.stdout)
        self.assertFalse(inv_json["authorizesDeletion"])

        # 2. explain (text + json)
        p_exp_txt = run_cli(
            "explain",
            "--inventory", str(out / "active"),
            "--candidate", fx["hravsSupersededCandidate"]["fingerprint"],
            "--format", "text",
        )
        self.assertEqual(0, p_exp_txt.returncode, p_exp_txt.stderr)
        self.assertIn("queue_receipt", p_exp_txt.stdout)
        self.assertIn("does NOT authorize deletion", p_exp_txt.stdout)

        # 3. simulate + save plan
        p_sim = run_cli(
            "simulate",
            "--inventory", str(out / "active"),
            "--policy", str(FIXTURE_POLICIES / "policy_relaxed.json"),
            "--compare-policy", str(FIXTURE_POLICIES / "policy_baseline.json"),
            "--output", str(plans),
        )
        self.assertEqual(0, p_sim.returncode, p_sim.stderr)
        sim_json = json.loads(p_sim.stdout)
        plan_path = plans / f"plan-{sim_json['simulationId']}.json"

        # 4. verify valid -> exit 0
        p_ver_ok = run_cli(
            "verify",
            "--inventory", str(out / "active"),
            "--plan", str(plan_path),
            "--policy", str(FIXTURE_POLICIES / "policy_relaxed.json"),
            "--catalog", str(fx["catalog"]),
            "--search-index", str(fx["searchIndex"]),
            "--usage", "prod-templates", str(fx["usageInventories"][0][1]),
            "--usage", "prod-elements", str(fx["usageInventories"][1][1]),
            "--refresh-dir", str(fx["refreshDir"]),
            "--queue-root", str(fx["queueRoot"]),
            "--evidence-root", str(fx["evidenceRoot"]),
        )
        self.assertEqual(0, p_ver_ok.returncode, p_ver_ok.stderr)
        self.assertEqual("valid", json.loads(p_ver_ok.stdout)["status"])

        # 5. verify stale policy -> exit 2
        p_ver_stale = run_cli(
            "verify",
            "--inventory", str(out / "active"),
            "--plan", str(plan_path),
            "--policy", str(FIXTURE_POLICIES / "policy_baseline.json"),
        )
        self.assertEqual(2, p_ver_stale.returncode)
        self.assertEqual("stale", json.loads(p_ver_stale.stdout)["status"])

        # 6. verify tampered -> exit 3
        inv_dir = (out / "active").resolve()
        (inv_dir / "report.json").write_text("{}\n", encoding="utf-8")
        p_ver_tamper = run_cli("verify", "--inventory", str(out / "active"))
        self.assertEqual(3, p_ver_tamper.returncode)
        self.assertEqual("tampered", json.loads(p_ver_tamper.stdout)["status"])


if __name__ == "__main__":
    unittest.main()
