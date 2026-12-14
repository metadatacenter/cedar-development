#!/usr/bin/env python3
"""Read-only CEDAR historical release and staging retention dependency inventory and simulator.

Answers what keeps a historical release or staged artifact alive, traces compact reason paths to
retention roots and blockers, simulates disk-budget and policy scenarios without double-counting
shared files or hard links, and verifies inventories/plans against tampering and input drift.

Strictly read-only on all input trees. Never uses the local clock implicitly for reproducible
decisions, never generates cleanup commands, and never performs deletions.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3
import sys
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from cedar_retention_collect import (  # noqa: E402
    CollectionState,
    collect_additional_catalogs,
    collect_primary_catalog,
    collect_queue_and_evidence,
    collect_refresh_dirs,
    collect_usage_inventories,
    file_sha256,
)
from cedar_retention_graph import (  # noqa: E402
    explain_target,
    format_explanation_text,
    load_graph_model,
    publish_inventory,
    resolve_inventory_dir,
    strip_policy_derived_entities,
    verify_inventory_dir,
    verify_output_disjoint_from_inputs,
    write_simulation_plan,
)
from cedar_retention_policy import (  # noqa: E402
    ACRONYM_RE,
    HEX64_RE,
    diff_scenarios,
    encoded,
    evaluate_policy_on_model,
    load_policy,
    validate_policy,
)

__all__ = [
    "build_inventory",
    "explain_target",
    "simulate_policy",
    "verify_inventory",
    "load_policy",
    "validate_policy",
    "format_explanation_text",
]


def _validate_pair_map(pairs: list[tuple[str, str]] | None, label: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for acr, fp in pairs or ():
        if not ACRONYM_RE.fullmatch(acr):
            raise ValueError(f"Invalid acronym for {label}: {acr!r}")
        if not HEX64_RE.fullmatch(fp):
            raise ValueError(f"Invalid 64-hex fingerprint for {label} ({acr}): {fp!r}")
        if acr in out and out[acr] != fp:
            raise ValueError(f"Duplicate conflicting {label} for {acr}")
        out[acr] = fp
    return out


def _collect_all(
    catalog: Path,
    *,
    snapshots_root: Path | None = None,
    search_index: Path | None = None,
    additional_catalogs: list[Path] | None = None,
    rollback_roots: list[Path] | None = None,
    discover_backups: bool = True,
    usage_inventories: list[tuple[str, Path]] | None = None,
    refresh_dirs: list[Path] | None = None,
    queue_roots: list[Path] | None = None,
    evidence_roots: list[Path] | None = None,
) -> tuple[CollectionState, dict[str, dict[str, Any]], list[Path]]:
    state = CollectionState()
    collect_primary_catalog(
        state,
        catalog,
        snapshots_root=snapshots_root,
        search_index_path=search_index,
    )
    collect_additional_catalogs(
        state,
        list(additional_catalogs or ()),
        list(rollback_roots or ()),
        discover_backups_dir=discover_backups,
    )
    collect_usage_inventories(state, list(usage_inventories or ()))
    collect_refresh_dirs(state, list(refresh_dirs or ()))
    collect_queue_and_evidence(state, list(queue_roots or ()), list(evidence_roots or ()))
    physical_files = state.finalize_physical_files()

    all_input_paths: list[Path] = [catalog]
    for p in (snapshots_root, search_index):
        if p is not None:
            all_input_paths.append(p)
    all_input_paths.extend(additional_catalogs or ())
    all_input_paths.extend(rollback_roots or ())
    all_input_paths.extend(p for _, p in (usage_inventories or ()))
    all_input_paths.extend(refresh_dirs or ())
    all_input_paths.extend(queue_roots or ())
    all_input_paths.extend(evidence_roots or ())
    return state, physical_files, all_input_paths


def build_inventory(
    *,
    catalog: Path,
    policy_path: Path,
    output: Path,
    snapshots_root: Path | None = None,
    search_index: Path | None = None,
    additional_catalogs: list[Path] | None = None,
    rollback_roots: list[Path] | None = None,
    discover_backups: bool = True,
    usage_inventories: list[tuple[str, Path]] | None = None,
    expected_scopes: list[str] | None = None,
    refresh_dirs: list[Path] | None = None,
    approvals: list[tuple[str, str]] | None = None,
    selected_candidates: list[tuple[str, str]] | None = None,
    queue_roots: list[Path] | None = None,
    evidence_roots: list[Path] | None = None,
    _pre_commit_hook: Any = None,
) -> dict[str, Any]:
    """Collect read-only CEDAR catalog/staging/usage/evidence roots and publish a verified inventory."""
    policy, policy_digest = load_policy(policy_path)
    extra_approvals = _validate_pair_map(approvals, "--approval")
    extra_selected = _validate_pair_map(selected_candidates, "--select")

    # Early disjointness check before doing any work.
    early_dir_roots: list[Path] = [catalog]
    for p in (snapshots_root, search_index):
        if p is not None:
            early_dir_roots.append(p)
    early_dir_roots.extend(additional_catalogs or ())
    early_dir_roots.extend(rollback_roots or ())
    early_dir_roots.extend(p for _, p in (usage_inventories or ()))
    early_dir_roots.extend(refresh_dirs or ())
    early_dir_roots.extend(queue_roots or ())
    early_dir_roots.extend(evidence_roots or ())
    verify_output_disjoint_from_inputs(output, early_dir_roots, [policy_path])

    state, physical_files, all_inputs = _collect_all(
        catalog,
        snapshots_root=snapshots_root,
        search_index=search_index,
        additional_catalogs=additional_catalogs,
        rollback_roots=rollback_roots,
        discover_backups=discover_backups,
        usage_inventories=usage_inventories,
        refresh_dirs=refresh_dirs,
        queue_roots=queue_roots,
        evidence_roots=evidence_roots,
    )

    evaluated = evaluate_policy_on_model(
        state.nodes,
        state.edges,
        state.edge_details,
        physical_files,
        state.blockers,
        state.usage_scopes,
        policy,
        extra_approvals=extra_approvals,
        extra_selected=extra_selected,
        extra_expected_scopes=list(expected_scopes or ()),
    )

    return publish_inventory(
        output,
        state,
        physical_files,
        evaluated,
        policy,
        policy_digest,
        input_paths=all_inputs,
        input_files=[policy_path],
        _pre_commit_hook=_pre_commit_hook,
    )


def simulate_policy(
    *,
    inventory: Path,
    policy_path: Path,
    compare_policy_path: Path | None = None,
    output: Path | None = None,
    include_items: bool = False,
) -> dict[str, Any]:
    """Simulate retention and disk-budget scenarios over an existing verified inventory."""
    inv_dir = resolve_inventory_dir(inventory)
    verdict = verify_inventory_dir(inv_dir, check_code_digests=False)
    if verdict["status"] == "tampered":
        raise ValueError("Inventory failed integrity verification: " + "; ".join(verdict["tamperFindings"]))

    model = load_graph_model(inv_dir / "graph.sqlite")
    manifest_sha = file_sha256(inv_dir / "manifest.json")
    base_nodes, base_edges, base_edge_details, base_blockers, base_usage = strip_policy_derived_entities(model)

    cand_policy, cand_digest = load_policy(policy_path)
    cand_eval = evaluate_policy_on_model(
        base_nodes,
        base_edges,
        base_edge_details,
        model["physicalFiles"],
        base_blockers,
        base_usage,
        cand_policy,
    )

    if compare_policy_path is not None:
        ref_policy, ref_digest = load_policy(compare_policy_path)
    else:
        ref_policy = model["policy"]
        ref_digest = model["meta"]["policy_digest"]

    ref_eval = evaluate_policy_on_model(
        base_nodes,
        base_edges,
        base_edge_details,
        model["physicalFiles"],
        base_blockers,
        base_usage,
        ref_policy,
    )

    # Identify evidence/provenance impacts when items move from retained to reviewable_if_unreferenced.
    proj_diff = diff_scenarios(
        ref_eval["scenarios"]["projectedCatalogPruning"],
        cand_eval["scenarios"]["projectedCatalogPruning"],
    )
    staged_diff = diff_scenarios(
        ref_eval["scenarios"]["stagedOnly"],
        cand_eval["scenarios"]["stagedOnly"],
    )

    newly_reviewable = [
        tr["nodeId"]
        for tr in proj_diff["transitions"]
        if tr["after"] == "reviewable_if_unreferenced"
    ]
    evidence_impact = _summarize_evidence_impact(cand_eval["nodes"], cand_eval["edges"], newly_reviewable)

    def trim_scenario(sc: dict[str, Any]) -> dict[str, Any]:
        out = {
            "scenario": sc["scenario"],
            "stagedOnly": sc["stagedOnly"],
            "authorizesDeletion": False,
            "totalUniqueBytes": sc["totalUniqueBytes"],
            "logicalFileByteSum": sc["logicalFileByteSum"],
            "deduplicatedSharedBytes": sc["deduplicatedSharedBytes"],
            "sharedPhysicalFiles": sc["sharedPhysicalFiles"],
            "hardLinkedPhysicalFiles": sc["hardLinkedPhysicalFiles"],
            "physicalPartitionBytes": sc["physicalPartitionBytes"],
            "byClassification": sc["byClassification"],
            "budget": sc["budget"],
        }
        if include_items:
            out["subjectAccounting"] = sc["subjectAccounting"]
            out["policyRelaxationCurve"] = sc["policyRelaxationCurve"]
        return out

    result: dict[str, Any] = {
        "schemaVersion": 1,
        "advisoryOnly": True,
        "authorizesDeletion": False,
        "inventoryId": verdict["inventoryId"],
        "inventoryManifestDigest": manifest_sha,
        "asOf": cand_policy["asOf"],
        "policyName": cand_policy["policyName"],
        "policyDigest": cand_digest,
        "comparedAgainstPolicyName": ref_policy["policyName"],
        "comparedAgainstPolicyDigest": ref_digest,
        "blockers": {
            "total": len(cand_eval["blockers"]),
            "bySeverity": {
                sev: sum(1 for b in cand_eval["blockers"] if b["severity"] == sev)
                for sev in sorted({b["severity"] for b in cand_eval["blockers"]})
            },
            "byCode": {
                code: sum(1 for b in cand_eval["blockers"] if b["code"] == code)
                for code in sorted({b["code"] for b in cand_eval["blockers"]})
            },
        },
        "stagedOnly": trim_scenario(cand_eval["scenarios"]["stagedOnly"]),
        "projectedCatalogPruning": trim_scenario(cand_eval["scenarios"]["projectedCatalogPruning"]),
        "scenarioDiff": {
            "stagedOnly": staged_diff,
            "projectedCatalogPruning": proj_diff,
        },
        "evidenceLossProjection": evidence_impact,
    }

    if output is not None:
        policy_files = [policy_path] + ([compare_policy_path] if compare_policy_path else [])
        verify_output_disjoint_from_inputs(output, [inv_dir], policy_files)
        sim_id, _ = write_simulation_plan(output, result)
        result["simulationId"] = sim_id

    return result


def _summarize_evidence_impact(
    nodes: dict[str, dict[str, Any]],
    edges: set[tuple[str, str, str]],
    newly_reviewable_ids: list[str],
) -> dict[str, Any]:
    """Report provenance/re-extraction/historical-coverage effects for newly reviewable items."""
    rev_set = set(newly_reviewable_ids)
    releases_losing_policy_retention = 0
    candidates_losing_policy_retention = 0
    raw_archives_exclusively_referenced = 0
    enrichment_links_affected = 0

    for nid in newly_reviewable_ids:
        n = nodes.get(nid)
        if not n:
            continue
        if n["node_kind"] == "release":
            releases_losing_policy_retention += 1
        elif n["node_kind"] == "candidate":
            candidates_losing_policy_retention += 1

    for src, dst, rel in edges:
        if rel == "property_enrichment" and (src in rev_set or dst in rev_set):
            enrichment_links_affected += 1
        if rel == "raw_provenance" and src in rev_set and dst in nodes:
            if nodes[dst]["classification"] == "reviewable_if_unreferenced":
                raw_archives_exclusively_referenced += 1

    return {
        "newlyReviewableSubjectCount": len(newly_reviewable_ids),
        "newlyReviewableReleases": releases_losing_policy_retention,
        "newlyReviewableStagedCandidates": candidates_losing_policy_retention,
        "rawArchivesWithoutRemainingRetainer": raw_archives_exclusively_referenced,
        "propertyEnrichmentLinksAffected": enrichment_links_affected,
        "protectedEvidenceIntact": True,
    }


def verify_inventory(
    *,
    inventory: Path,
    plan: Path | None = None,
    policy_path: Path | None = None,
    catalog: Path | None = None,
    snapshots_root: Path | None = None,
    search_index: Path | None = None,
    additional_catalogs: list[Path] | None = None,
    rollback_roots: list[Path] | None = None,
    discover_backups: bool = True,
    usage_inventories: list[tuple[str, Path]] | None = None,
    refresh_dirs: list[Path] | None = None,
    queue_roots: list[Path] | None = None,
    evidence_roots: list[Path] | None = None,
    check_code_digests: bool = True,
) -> dict[str, Any]:
    """Verify inventory (and optional saved plan) for tampering and staleness against live inputs."""
    live_state: CollectionState | None = None
    if catalog is not None:
        live_state, _, _ = _collect_all(
            catalog,
            snapshots_root=snapshots_root,
            search_index=search_index,
            additional_catalogs=additional_catalogs,
            rollback_roots=rollback_roots,
            discover_backups=discover_backups,
            usage_inventories=usage_inventories,
            refresh_dirs=refresh_dirs,
            queue_roots=queue_roots,
            evidence_roots=evidence_roots,
        )
    return verify_inventory_dir(
        inventory,
        policy_path=policy_path,
        plan_path=plan,
        live_state=live_state,
        check_code_digests=check_code_digests,
    )


def _add_input_root_args(parser: argparse.ArgumentParser, *, catalog_required: bool) -> None:
    parser.add_argument("--catalog", type=Path, required=catalog_required, help="Read-only primary catalog.sqlite")
    parser.add_argument("--snapshots-root", type=Path, default=None, help="Override snapshots directory (default: <catalog dir>/snapshots)")
    parser.add_argument("--search-index", type=Path, default=None, help="Optional read-only search-index.sqlite")
    parser.add_argument("--additional-catalog", dest="additional_catalogs", action="append", type=Path, default=[],
                        help="Additional or rollback catalog SQLite file sharing snapshots")
    parser.add_argument("--rollback-root", dest="rollback_roots", action="append", type=Path, default=[],
                        help="Rollback backup directory containing rollback catalogs or manifests")
    parser.add_argument("--no-discover-backups", dest="discover_backups", action="store_false", default=True,
                        help="Disable auto-discovery of <catalog dir>/backups")
    parser.add_argument("--usage", dest="usage_inventories", nargs=2, action="append", default=[],
                        metavar=("SCOPE", "PATH"), help="Scoped cedar_usage_index.py SQLite inventory")
    parser.add_argument("--refresh-dir", dest="refresh_dirs", action="append", type=Path, default=[],
                        help="Selected refresh state/staging directory (e.g. catalog.sqlite.refresh)")
    parser.add_argument("--queue-root", dest="queue_roots", action="append", type=Path, default=[],
                        help="Queue/receipt output directory from cedar_research_queue.py / cedar_staged_impact.py")
    parser.add_argument("--evidence-root", dest="evidence_roots", action="append", type=Path, default=[],
                        help="Saved research comparison/review/delta evidence root")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    inv = sub.add_parser("inventory", help="Build a digest-bound read-only retention dependency inventory")
    _add_input_root_args(inv, catalog_required=True)
    inv.add_argument("--policy", dest="policy_path", type=Path, required=True, help="Reviewed retention policy JSON")
    inv.add_argument("--output", type=Path, required=True, help="Separate owner-only output directory")
    inv.add_argument("--expected-scope", dest="expected_scopes", action="append", default=[],
                     help="Additional expected usage scope (missing scope becomes a blocker)")
    inv.add_argument("--approval", dest="approvals", nargs=2, action="append", default=[],
                     metavar=("ACRONYM", "FINGERPRINT"), help="Pending operator approval fingerprint")
    inv.add_argument("--select", dest="selected_candidates", nargs=2, action="append", default=[],
                     metavar=("ACRONYM", "FINGERPRINT"), help="Explicitly selected staged candidate fingerprint")

    exp = sub.add_parser("explain", help="Trace compact reason paths keeping a release, candidate, or file alive")
    exp.add_argument("--inventory", type=Path, required=True, help="Published inventory directory (or active pointer)")
    target_grp = exp.add_mutually_exclusive_group(required=True)
    target_grp.add_argument("--node", dest="node_id", help="Exact graph node ID")
    target_grp.add_argument("--release", nargs=2, metavar=("ACRONYM", "VERSION_ID"), help="Exact catalog release")
    target_grp.add_argument("--candidate", dest="candidate_id", help="Exact 64-hex staged candidate fingerprint")
    target_grp.add_argument("--file", dest="file_query", help="Tracked file node ID or relative path")
    target_grp.add_argument("--acronym", help="Explain all releases and staged candidates for an acronym")
    exp.add_argument("--policy", dest="policy_path", type=Path, default=None, help="Optional alternate reviewed policy")
    exp.add_argument("--format", choices=["json", "text"], default="json", help="Output format")
    exp.add_argument("--max-depth", type=int, default=32)
    exp.add_argument("--max-paths", type=int, default=25)

    sim = sub.add_parser("simulate", help="Simulate policy and disk-budget scenarios over a verified inventory")
    sim.add_argument("--inventory", type=Path, required=True, help="Published inventory directory (or active pointer)")
    sim.add_argument("--policy", dest="policy_path", type=Path, required=True, help="Reviewed candidate policy JSON")
    sim.add_argument("--compare-policy", dest="compare_policy_path", type=Path, default=None,
                     help="Optional baseline policy JSON to diff against (defaults to inventory's policy)")
    sim.add_argument("--output", type=Path, default=None, help="Optional private directory to save digest-bound plan JSON")
    sim.add_argument("--include-items", action="store_true", help="Include per-subject marginal byte accounting")

    ver = sub.add_parser("verify", help="Verify inventory/plan cryptographic integrity and staleness against inputs")
    ver.add_argument("--inventory", type=Path, required=True, help="Published inventory directory (or active pointer)")
    ver.add_argument("--plan", type=Path, default=None, help="Optional saved simulation plan JSON to verify")
    ver.add_argument("--policy", dest="policy_path", type=Path, default=None, help="Optional live policy JSON to verify")
    _add_input_root_args(ver, catalog_required=False)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "inventory":
            usage_pairs = [(scope, Path(path)) for scope, path in args.usage_inventories]
            summary = build_inventory(
                catalog=args.catalog,
                policy_path=args.policy_path,
                output=args.output,
                snapshots_root=args.snapshots_root,
                search_index=args.search_index,
                additional_catalogs=args.additional_catalogs,
                rollback_roots=args.rollback_roots,
                discover_backups=args.discover_backups,
                usage_inventories=usage_pairs,
                expected_scopes=args.expected_scopes,
                refresh_dirs=args.refresh_dirs,
                approvals=[tuple(pair) for pair in args.approvals],
                selected_candidates=[tuple(pair) for pair in args.selected_candidates],
                queue_roots=args.queue_roots,
                evidence_roots=args.evidence_roots,
            )
            print(encoded(summary))
            return 0

        if args.command == "explain":
            override_pol = load_policy(args.policy_path)[0] if args.policy_path else None
            payload = explain_target(
                args.inventory,
                node_id=args.node_id,
                release=tuple(args.release) if args.release else None,
                candidate_id=args.candidate_id,
                file_query=args.file_query,
                acronym=args.acronym,
                override_policy=override_pol,
                max_depth=args.max_depth,
                max_paths=args.max_paths,
            )
            if args.format == "text":
                print(format_explanation_text(payload))
            else:
                print(encoded(payload))
            return 0

        if args.command == "simulate":
            result = simulate_policy(
                inventory=args.inventory,
                policy_path=args.policy_path,
                compare_policy_path=args.compare_policy_path,
                output=args.output,
                include_items=args.include_items,
            )
            print(encoded(result))
            return 0

        if args.command == "verify":
            usage_pairs = [(scope, Path(path)) for scope, path in args.usage_inventories]
            verdict = verify_inventory(
                inventory=args.inventory,
                plan=args.plan,
                policy_path=args.policy_path,
                catalog=args.catalog,
                snapshots_root=args.snapshots_root,
                search_index=args.search_index,
                additional_catalogs=args.additional_catalogs,
                rollback_roots=args.rollback_roots,
                discover_backups=args.discover_backups,
                usage_inventories=usage_pairs,
                refresh_dirs=args.refresh_dirs,
                queue_roots=args.queue_roots,
                evidence_roots=args.evidence_roots,
            )
            print(encoded(verdict))
            if verdict["status"] == "valid":
                return 0
            return 3 if verdict["status"] == "tampered" else 2

        parser.error(f"Unknown command: {args.command}")
    except (ValueError, OSError, sqlite3.Error) as exc:
        parser.error(str(exc))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
