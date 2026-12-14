#!/usr/bin/env python3
"""Reviewed retention policy parsing, classification, byte accounting, and budget simulation.

All time-dependent decisions require an explicit reviewed UTC ``asOf`` timestamp from the policy.
This module never consults the local wall clock and never generates deletion commands.
"""
from __future__ import annotations

from collections import Counter, defaultdict, deque
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import Any

POLICY_SCHEMA_VERSION = 1
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
ACRONYM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")

CLASSIFICATIONS = (
    "protected",
    "policy_retained",
    "blocked_unknown",
    "reviewable_if_unreferenced",
)

PHYSICAL_PRECEDENCE = {
    "protected": 5,
    "blocked_unknown": 4,
    "policy_retained_blocked": 3,
    "policy_retained": 2,
    "reviewable_if_unreferenced": 1,
    "context": 0,
}

ALLOWED_POLICY_KEYS = frozenset({
    "schemaVersion",
    "policyName",
    "asOf",
    "retentionWindowDays",
    "historyDepth",
    "stagingRetentionDays",
    "abandonedPendingDays",
    "workingCopyGraceDays",
    "maxInventoryAgeDays",
    "diskBudgetBytes",
    "expectedScopes",
    "perSourceOverrides",
    "approvals",
    "selectedCandidates",
    "protectedSources",
    "protectedReleases",
    "scenarioMode",
    "allowZeroScopesForStagedOnly",
})

ALLOWED_OVERRIDE_KEYS = frozenset({"retentionWindowDays", "historyDepth"})
ALLOWED_SCENARIO_MODES = frozenset({"both", "staged_only", "projected_catalog_pruning"})

# Retention edges that propagate survival from a source node to a dependent node.
SURVIVAL_RELATIONS = frozenset({
    "points_to_release",
    "indexed_release",
    "pins_release",
    "rollback_ref",
    "approves_candidate",
    "active_staging_candidate",
    "selects_candidate",
    "active_pending_work",
    "receipt_candidate",
    "receipt_baseline",
    "receipt_run",
    "comparison_baseline",
    "comparison_candidate",
    "fixed_companion",
    "comparison_snapshot",
    "comparison_candidate_staged",
    "review_release",
    "review_run",
    "delta_baseline",
    "delta_candidate",
    "delta_fixed_companion",
    "policy_protects",
    "retains_by_window",
    "retains_by_depth",
    "retains_by_staging_window",
    "has_file",
    "raw_provenance",
    "ingest_produces",
})


def encoded(obj: Any) -> str:
    """Canonical deterministic JSON encoding (matches cedar_usage_index.encoded)."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def parse_utc_timestamp(value: str, *, field_name: str = "timestamp") -> datetime:
    """Parse an explicit ISO-8601 timestamp or calendar date to an aware UTC datetime.

    Naive date-times (with a time component but no timezone offset) are rejected so decisions
    never depend on host timezone settings. Bare ISO dates ``YYYY-MM-DD`` are interpreted as
    ``00:00:00Z`` (matching CatalogStore's day-granular release dates).
    """
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Missing or invalid {field_name}")
    raw = value.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        try:
            dt = datetime.fromisoformat(raw + "T00:00:00+00:00")
        except ValueError as exc:
            raise ValueError(f"Invalid calendar date for {field_name}: {raw!r}") from exc
        return dt.astimezone(timezone.utc)
    normalized = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError(f"Invalid ISO-8601 timestamp for {field_name}: {raw!r}") from exc
    if dt.tzinfo is None:
        raise ValueError(f"{field_name} must include an explicit UTC offset or 'Z': {raw!r}")
    return dt.astimezone(timezone.utc)


def format_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _require_non_neg_int(data: dict[str, Any], key: str, default: int | None = None) -> int:
    if key not in data:
        if default is not None:
            return default
        raise ValueError(f"Policy missing required integer field: {key}")
    val = data[key]
    if type(val) is not int or val < 0:
        raise ValueError(f"Policy field {key} must be a non-negative integer")
    return val


def validate_policy(raw: dict[str, Any]) -> dict[str, Any]:
    """Validate and canonicalize a reviewed retention policy dictionary."""
    if not isinstance(raw, dict):
        raise ValueError("Policy must be a JSON object")
    unknown = set(raw) - ALLOWED_POLICY_KEYS
    if unknown:
        raise ValueError(f"Unknown policy fields: {sorted(unknown)}")
    schema = raw.get("schemaVersion")
    if type(schema) is not int or schema != POLICY_SCHEMA_VERSION:
        raise ValueError(f"Unsupported policy schemaVersion: {schema!r} (expected {POLICY_SCHEMA_VERSION})")
    policy_name = raw.get("policyName", "reviewed-policy")
    if not isinstance(policy_name, str) or not policy_name.strip():
        raise ValueError("Policy policyName must be a non-empty string")
    if "asOf" not in raw:
        raise ValueError("Policy must specify an explicit fixed UTC asOf timestamp")
    as_of_dt = parse_utc_timestamp(raw["asOf"], field_name="policy.asOf")
    # Require explicit time+zone on policy.asOf (not a bare date without zone).
    if "T" not in str(raw["asOf"]) and "t" not in str(raw["asOf"]) and " " not in str(raw["asOf"]):
        raise ValueError("policy.asOf must be a full UTC timestamp (e.g. '2026-12-01T00:00:00Z')")

    retention_window_days = _require_non_neg_int(raw, "retentionWindowDays")
    history_depth = _require_non_neg_int(raw, "historyDepth")
    staging_retention_days = _require_non_neg_int(raw, "stagingRetentionDays", 14)
    abandoned_pending_days = _require_non_neg_int(raw, "abandonedPendingDays", 3)
    working_copy_grace_days = _require_non_neg_int(raw, "workingCopyGraceDays", 1)
    max_inventory_age_days = _require_non_neg_int(raw, "maxInventoryAgeDays", 7)

    budget = raw.get("diskBudgetBytes")
    if budget is not None and (type(budget) is not int or budget < 0):
        raise ValueError("Policy diskBudgetBytes must be null or a non-negative integer")

    scopes_raw = raw.get("expectedScopes", [])
    if not isinstance(scopes_raw, list) or any(not isinstance(s, str) or not s.strip() for s in scopes_raw):
        raise ValueError("Policy expectedScopes must be a list of non-empty strings")
    expected_scopes = sorted({s.strip() for s in scopes_raw})

    overrides_raw = raw.get("perSourceOverrides", {})
    if not isinstance(overrides_raw, dict):
        raise ValueError("Policy perSourceOverrides must be an object")
    per_source_overrides: dict[str, dict[str, int]] = {}
    for acronym, cfg in sorted(overrides_raw.items()):
        if not isinstance(acronym, str) or not ACRONYM_RE.fullmatch(acronym):
            raise ValueError(f"Invalid acronym in perSourceOverrides: {acronym!r}")
        if not isinstance(cfg, dict) or not cfg:
            raise ValueError(f"perSourceOverrides[{acronym!r}] must be a non-empty object")
        bad_keys = set(cfg) - ALLOWED_OVERRIDE_KEYS
        if bad_keys:
            raise ValueError(f"Unknown keys in perSourceOverrides[{acronym!r}]: {sorted(bad_keys)}")
        norm_cfg: dict[str, int] = {}
        for k in ("retentionWindowDays", "historyDepth"):
            if k in cfg:
                norm_cfg[k] = _require_non_neg_int(cfg, k)
        per_source_overrides[acronym] = norm_cfg

    approvals_raw = raw.get("approvals", {})
    if not isinstance(approvals_raw, dict):
        raise ValueError("Policy approvals must be an object mapping acronym to 64-hex fingerprint")
    approvals: dict[str, str] = {}
    for acronym, fp in sorted(approvals_raw.items()):
        if not isinstance(acronym, str) or not ACRONYM_RE.fullmatch(acronym):
            raise ValueError(f"Invalid acronym in approvals: {acronym!r}")
        if not isinstance(fp, str) or not HEX64_RE.fullmatch(fp):
            raise ValueError(f"Invalid approval fingerprint for {acronym}: expected 64 lowercase hex chars")
        approvals[acronym] = fp

    selected_raw = raw.get("selectedCandidates", {})
    if not isinstance(selected_raw, dict):
        raise ValueError("Policy selectedCandidates must be an object mapping acronym to 64-hex fingerprint")
    selected_candidates: dict[str, str] = {}
    for acronym, fp in sorted(selected_raw.items()):
        if not isinstance(acronym, str) or not ACRONYM_RE.fullmatch(acronym):
            raise ValueError(f"Invalid acronym in selectedCandidates: {acronym!r}")
        if not isinstance(fp, str) or not HEX64_RE.fullmatch(fp):
            raise ValueError(f"Invalid selected candidate fingerprint for {acronym}: expected 64 lowercase hex chars")
        selected_candidates[acronym] = fp

    protected_sources_raw = raw.get("protectedSources", [])
    if not isinstance(protected_sources_raw, list) or any(
        not isinstance(a, str) or not ACRONYM_RE.fullmatch(a) for a in protected_sources_raw
    ):
        raise ValueError("Policy protectedSources must be a list of valid acronyms")
    protected_sources = sorted(set(protected_sources_raw))

    protected_releases_raw = raw.get("protectedReleases", [])
    if not isinstance(protected_releases_raw, list):
        raise ValueError("Policy protectedReleases must be a list of {acronym, versionId} objects")
    protected_releases_set: set[tuple[str, str]] = set()
    for item in protected_releases_raw:
        if not isinstance(item, dict) or set(item) != {"acronym", "versionId"}:
            raise ValueError("Each protectedReleases entry must have exactly 'acronym' and 'versionId'")
        acr, ver = item["acronym"], item["versionId"]
        if not isinstance(acr, str) or not ACRONYM_RE.fullmatch(acr) or not isinstance(ver, str) or not ver.strip():
            raise ValueError(f"Invalid protectedReleases entry: {item!r}")
        protected_releases_set.add((acr, ver.strip()))
    protected_releases = [{"acronym": a, "versionId": v} for a, v in sorted(protected_releases_set)]

    scenario_mode = raw.get("scenarioMode", "both")
    if scenario_mode not in ALLOWED_SCENARIO_MODES:
        raise ValueError(f"Unsupported scenarioMode: {scenario_mode!r}")

    allow_zero = raw.get("allowZeroScopesForStagedOnly", False)
    if type(allow_zero) is not bool:
        raise ValueError("Policy allowZeroScopesForStagedOnly must be a boolean")

    return {
        "schemaVersion": POLICY_SCHEMA_VERSION,
        "policyName": policy_name.strip(),
        "asOf": format_utc(as_of_dt),
        "retentionWindowDays": retention_window_days,
        "historyDepth": history_depth,
        "stagingRetentionDays": staging_retention_days,
        "abandonedPendingDays": abandoned_pending_days,
        "workingCopyGraceDays": working_copy_grace_days,
        "maxInventoryAgeDays": max_inventory_age_days,
        "diskBudgetBytes": budget,
        "expectedScopes": expected_scopes,
        "perSourceOverrides": per_source_overrides,
        "approvals": approvals,
        "selectedCandidates": selected_candidates,
        "protectedSources": protected_sources,
        "protectedReleases": protected_releases,
        "scenarioMode": scenario_mode,
        "allowZeroScopesForStagedOnly": allow_zero,
    }


def load_policy(path: Path) -> tuple[dict[str, Any], str]:
    """Load, validate, and digest a reviewed policy JSON file."""
    path = Path(path)
    if path.is_symlink():
        raise ValueError("Policy path must not be a symbolic link")
    raw_bytes = path.read_bytes()
    try:
        obj = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f"Unreadable policy JSON: {exc}") from exc
    policy = validate_policy(obj)
    return policy, sha256_bytes(encoded(policy).encode("utf-8"))


def source_window_days(policy: dict[str, Any], acronym: str | None) -> int:
    if acronym and acronym in policy["perSourceOverrides"]:
        override = policy["perSourceOverrides"][acronym]
        if "retentionWindowDays" in override:
            return override["retentionWindowDays"]
    return policy["retentionWindowDays"]


def source_history_depth(policy: dict[str, Any], acronym: str | None) -> int:
    if acronym and acronym in policy["perSourceOverrides"]:
        override = policy["perSourceOverrides"][acronym]
        if "historyDepth" in override:
            return override["historyDepth"]
    return policy["historyDepth"]


def evaluate_policy_on_model(
    nodes: dict[str, dict[str, Any]],
    edges: set[tuple[str, str, str]],
    edge_details: dict[tuple[str, str, str], dict[str, Any]],
    physical_files: dict[str, dict[str, Any]],
    base_blockers: list[dict[str, Any]],
    usage_scopes: dict[str, dict[str, Any]],
    policy: dict[str, Any],
    *,
    extra_approvals: dict[str, str] | None = None,
    extra_selected: dict[str, str] | None = None,
    extra_expected_scopes: list[str] | None = None,
) -> dict[str, Any]:
    """Evaluate a reviewed policy over a collected dependency graph.

    Produces:
      - enriched nodes/edges/blockers (without mutating caller inputs)
      - exact classification per node
      - both ``stagedOnly`` and ``projectedCatalogPruning`` scenario evaluations
      - exact physical-inode unique byte totals, marginal savings, and budget feasibility
    """
    as_of_dt = parse_utc_timestamp(policy["asOf"], field_name="policy.asOf")

    # Work on shallow copies of node dicts and edge sets so repeated simulations never mutate state.
    sim_nodes: dict[str, dict[str, Any]] = {
        nid: {**ndata, "metadata": dict(ndata.get("metadata", {}))}
        for nid, ndata in nodes.items()
    }
    sim_edges: set[tuple[str, str, str]] = set(edges)
    sim_edge_details: dict[tuple[str, str, str], dict[str, Any]] = {
        k: dict(v) for k, v in edge_details.items()
    }
    blockers: list[dict[str, Any]] = [dict(b) for b in base_blockers]
    seen_blocker_ids: set[str] = {b["blocker_id"] for b in blockers}

    def add_node(node_dict: dict[str, Any]) -> None:
        nid = node_dict["node_id"]
        if nid not in sim_nodes:
            sim_nodes[nid] = node_dict

    def add_edge(src: str, dst: str, relation: str, detail: dict[str, Any] | None = None) -> None:
        key = (src, dst, relation)
        sim_edges.add(key)
        sim_edge_details[key] = detail or {}

    def add_blocker(
        blocker_id: str,
        code: str,
        severity: str,
        summary: str,
        *,
        target_node_id: str | None = None,
        acronym: str | None = None,
        scope: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        if blocker_id in seen_blocker_ids:
            return
        seen_blocker_ids.add(blocker_id)
        blockers.append({
            "blocker_id": blocker_id,
            "code": code,
            "severity": severity,
            "target_node_id": target_node_id,
            "acronym": acronym,
            "scope": scope,
            "summary": summary,
            "detail": detail or {},
        })
        # Also represent every blocker as a blocker_root node in the graph for explainability.
        bnode_id = f"blocker:{blocker_id}"
        add_node({
            "node_id": bnode_id,
            "node_kind": "blocker_root",
            "subtype": code,
            "acronym": acronym,
            "authority": None,
            "release_id": None,
            "candidate_id": None,
            "canonical_iri": None,
            "effective_time": None,
            "physical_id": None,
            "subject_scope": "meta",
            "is_artifact": 0,
            "catalog_reachable": 0,
            "approval_protected": 0,
            "classification": "context",
            "metadata": {"severity": severity, "scope": scope, "summary": summary, **(detail or {})},
        })
        if target_node_id and target_node_id in sim_nodes:
            add_edge(bnode_id, target_node_id, "blocks" if severity == "hard" else "coverage_blocks",
                     {"code": code})

    # Ensure pre-existing base blockers also have blocker_root nodes and edges.
    for b in list(blockers):
        bnode_id = f"blocker:{b['blocker_id']}"
        add_node({
            "node_id": bnode_id,
            "node_kind": "blocker_root",
            "subtype": b["code"],
            "acronym": b.get("acronym"),
            "authority": None,
            "release_id": None,
            "candidate_id": None,
            "canonical_iri": None,
            "effective_time": None,
            "physical_id": None,
            "subject_scope": "meta",
            "is_artifact": 0,
            "catalog_reachable": 0,
            "approval_protected": 0,
            "classification": "context",
            "metadata": {"severity": b["severity"], "scope": b.get("scope"), "summary": b["summary"],
                         **b.get("detail", {})},
        })
        tid = b.get("target_node_id")
        if tid and tid in sim_nodes:
            add_edge(bnode_id, tid, "blocks" if b["severity"] == "hard" else "coverage_blocks",
                     {"code": b["code"]})

    # 1. Evaluate usage scope coverage, completeness, and freshness against policy.asOf.
    expected_scopes = sorted(set(policy["expectedScopes"]) | set(extra_expected_scopes or ()))
    sim_usage_scopes: dict[str, dict[str, Any]] = {s: dict(v) for s, v in usage_scopes.items()}
    if not sim_usage_scopes:
        add_blocker(
            "coverage:missing_usage_inventory",
            "missing_usage_inventory",
            "coverage",
            "No usage inventory provided; absence of historical template pins cannot be established",
            detail={"expectedScopes": expected_scopes},
        )
    for scope in expected_scopes:
        if scope not in sim_usage_scopes:
            sim_usage_scopes[scope] = {
                "scope": scope,
                "root_id": None,
                "status": "missing",
                "corpus_id": None,
                "captured_at": None,
                "age_days": None,
                "artifact_count": 0,
                "field_count": 0,
                "exact_pin_refs": 0,
                "floating_refs": 0,
                "unpinned_refs": 0,
                "unresolvable_refs": 0,
                "invalid_refs": 0,
                "diagnostic_count": 0,
                "missing_body_count": 0,
            }
            add_blocker(
                f"coverage:missing_scope:{scope}",
                "missing_scope",
                "coverage",
                f"Expected usage inventory scope {scope!r} was not supplied",
                scope=scope,
            )

    max_inv_age = policy["maxInventoryAgeDays"]
    for scope, info in sorted(sim_usage_scopes.items()):
        if info["status"] == "missing":
            continue
        if info["status"] == "invalid":
            add_blocker(
                f"coverage:invalid_usage_inventory:{scope}",
                "incomplete_usage_inventory",
                "coverage",
                f"Usage inventory for scope {scope!r} failed integrity checks",
                scope=scope,
            )
            continue
        if info["diagnostic_count"] > 0 or info["missing_body_count"] > 0 or info["status"] == "partial":
            add_blocker(
                f"coverage:incomplete_usage_inventory:{scope}",
                "incomplete_usage_inventory",
                "coverage",
                f"Usage inventory for scope {scope!r} is partial "
                f"({info['diagnostic_count']} diagnostics, {info['missing_body_count']} missing bodies)",
                scope=scope,
                detail={
                    "diagnostics": info["diagnostic_count"],
                    "missingBodies": info["missing_body_count"],
                },
            )
        captured = info.get("captured_at")
        if not captured:
            add_blocker(
                f"coverage:undated_usage_inventory:{scope}",
                "stale_usage_inventory",
                "coverage",
                f"Usage inventory for scope {scope!r} lacks a valid UTC capture timestamp",
                scope=scope,
            )
            info["status"] = "stale"
        else:
            try:
                cap_dt = parse_utc_timestamp(captured, field_name=f"usage[{scope}].capturedAt")
                age_days = (as_of_dt - cap_dt).total_seconds() / 86400.0
                info["age_days"] = round(age_days, 6)
                if age_days < 0:
                    add_blocker(
                        f"coverage:future_usage_inventory:{scope}",
                        "future_usage_inventory",
                        "coverage",
                        f"Usage inventory for scope {scope!r} postdates policy asOf ({captured} > {policy['asOf']})",
                        scope=scope,
                        detail={"capturedAt": captured, "asOf": policy["asOf"]},
                    )
                    if info["status"] == "complete":
                        info["status"] = "stale"
                elif age_days > max_inv_age:
                    add_blocker(
                        f"coverage:stale_usage_inventory:{scope}",
                        "stale_usage_inventory",
                        "coverage",
                        f"Usage inventory for scope {scope!r} is {age_days:.2f} days old at asOf "
                        f"(exceeds maxInventoryAgeDays={max_inv_age})",
                        scope=scope,
                        detail={"ageDays": round(age_days, 4), "maxInventoryAgeDays": max_inv_age},
                    )
                    if info["status"] == "complete":
                        info["status"] = "stale"
            except ValueError:
                add_blocker(
                    f"coverage:invalid_usage_time:{scope}",
                    "stale_usage_inventory",
                    "coverage",
                    f"Usage inventory for scope {scope!r} has an unparseable capture timestamp",
                    scope=scope,
                )
                info["status"] = "stale"

    # 2. Merge policy-level approvals, selections, protected sources, and protected releases.
    merged_approvals = dict(policy["approvals"])
    for acr, fp in (extra_approvals or {}).items():
        if acr in merged_approvals and merged_approvals[acr] != fp:
            add_blocker(
                f"hard:conflicting_approval:{acr}",
                "conflicting_identity",
                "hard",
                f"Conflicting approval fingerprints supplied for {acr}",
                acronym=acr,
            )
        merged_approvals[acr] = fp

    merged_selected = dict(policy["selectedCandidates"])
    for acr, fp in (extra_selected or {}).items():
        merged_selected[acr] = fp

    for acr, fp in sorted(merged_approvals.items()):
        cand_id = f"candidate:{fp}"
        root_id = f"root:staging_approval:{acr}:{fp}"
        add_node({
            "node_id": root_id,
            "node_kind": "retention_root",
            "subtype": "staging_approval",
            "acronym": acr,
            "authority": None,
            "release_id": None,
            "candidate_id": fp,
            "canonical_iri": None,
            "effective_time": None,
            "physical_id": None,
            "subject_scope": "staged",
            "is_artifact": 0,
            "catalog_reachable": 0,
            "approval_protected": 1,
            "classification": "context",
            "metadata": {"hardRoot": True, "source": "policy_or_cli_approval"},
        })
        if cand_id in sim_nodes:
            add_edge(root_id, cand_id, "approves_candidate", {"source": "configured_approval"})
            sim_nodes[cand_id]["approval_protected"] = 1
        else:
            add_blocker(
                f"hard:missing_approved_candidate:{acr}:{fp}",
                "missing_bytes",
                "hard",
                f"Approved candidate {fp[:12]} for {acr} is absent from scanned refresh staging",
                acronym=acr,
                detail={"candidateId": fp},
            )

    for acr, fp in sorted(merged_selected.items()):
        cand_id = f"candidate:{fp}"
        root_id = f"root:staging_selected:{acr}:{fp}"
        add_node({
            "node_id": root_id,
            "node_kind": "retention_root",
            "subtype": "staging_selected",
            "acronym": acr,
            "authority": None,
            "release_id": None,
            "candidate_id": fp,
            "canonical_iri": None,
            "effective_time": None,
            "physical_id": None,
            "subject_scope": "staged",
            "is_artifact": 0,
            "catalog_reachable": 0,
            "approval_protected": 0,
            "classification": "context",
            "metadata": {"hardRoot": True, "source": "selected_candidate"},
        })
        if cand_id in sim_nodes:
            add_edge(root_id, cand_id, "selects_candidate", {"source": "selected_candidate"})
        else:
            add_blocker(
                f"hard:missing_selected_candidate:{acr}:{fp}",
                "missing_bytes",
                "hard",
                f"Selected candidate {fp[:12]} for {acr} is absent from scanned refresh staging",
                acronym=acr,
                detail={"candidateId": fp},
            )

    # Policy explicit protectedSources and protectedReleases.
    protected_sources = set(policy["protectedSources"])
    protected_release_pairs = {(r["acronym"], r["versionId"]) for r in policy["protectedReleases"]}
    for nid, ndata in list(sim_nodes.items()):
        if ndata["node_kind"] != "release":
            continue
        acr, ver = ndata["acronym"], ndata["release_id"]
        if acr in protected_sources:
            rid = f"root:policy_protection:source:{acr}"
            add_node({
                "node_id": rid,
                "node_kind": "retention_root",
                "subtype": "policy_protection",
                "acronym": acr,
                "authority": None,
                "release_id": None,
                "candidate_id": None,
                "canonical_iri": None,
                "effective_time": None,
                "physical_id": None,
                "subject_scope": "catalog",
                "is_artifact": 0,
                "catalog_reachable": 0,
                "approval_protected": 0,
                "classification": "context",
                "metadata": {"hardRoot": True, "reason": "protectedSources"},
            })
            add_edge(rid, nid, "policy_protects", {"reason": "protectedSources"})
        if (acr, ver) in protected_release_pairs:
            rid = f"root:policy_protection:release:{acr}@{ver}"
            add_node({
                "node_id": rid,
                "node_kind": "retention_root",
                "subtype": "policy_protection",
                "acronym": acr,
                "authority": None,
                "release_id": ver,
                "candidate_id": None,
                "canonical_iri": None,
                "effective_time": None,
                "physical_id": None,
                "subject_scope": "catalog",
                "is_artifact": 0,
                "catalog_reachable": 0,
                "approval_protected": 0,
                "classification": "context",
                "metadata": {"hardRoot": True, "reason": "protectedReleases"},
            })
            add_edge(rid, nid, "policy_protects", {"reason": "protectedReleases"})

    # 3. Evaluate in-progress pending staging workdirs against policy.abandonedPendingDays & asOf.
    abandoned_days = policy["abandonedPendingDays"]
    for nid, ndata in list(sim_nodes.items()):
        if ndata["node_kind"] != "pending_work":
            continue
        meta = ndata["metadata"]
        if not meta.get("hasValidOwnerPid"):
            # Unmarked .pending-* directory -> hard blocker (never abandoned!)
            add_blocker(
                f"hard:unmarked_pending:{nid}",
                "unmarked_pending_staging",
                "hard",
                "Pending staging directory lacks valid numeric .worker-pid ownership evidence",
                target_node_id=nid,
                acronym=ndata.get("acronym"),
            )
            continue
        ts_str = ndata.get("effective_time")
        if not ts_str:
            add_blocker(
                f"hard:undated_pending:{nid}",
                "invalid_timestamp",
                "hard",
                "Pending staging directory has no valid owner timestamp",
                target_node_id=nid,
            )
            continue
        owner_dt = parse_utc_timestamp(ts_str, field_name="pending.effective_time")
        age_days = (as_of_dt - owner_dt).total_seconds() / 86400.0
        # Within abandoned window, or postdating asOf, or live worker -> protected active in-progress staging.
        if age_days <= abandoned_days or meta.get("pidLive"):
            rid = f"root:staging_in_progress:{nid}"
            add_node({
                "node_id": rid,
                "node_kind": "retention_root",
                "subtype": "staging_in_progress",
                "acronym": ndata.get("acronym"),
                "authority": None,
                "release_id": None,
                "candidate_id": None,
                "canonical_iri": None,
                "effective_time": ts_str,
                "physical_id": None,
                "subject_scope": "staged",
                "is_artifact": 0,
                "catalog_reachable": 0,
                "approval_protected": 0,
                "classification": "context",
                "metadata": {"hardRoot": True, "ageDays": round(age_days, 4), "abandonedPendingDays": abandoned_days},
            })
            add_edge(rid, nid, "active_pending_work", {"ageDays": round(age_days, 4)})

    # 4. Evaluate policy retention roots (window, per-source history depth, staging/working-copy grace).
    releases_by_acronym: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for nid, ndata in sim_nodes.items():
        if ndata["node_kind"] == "release" and ndata.get("acronym"):
            releases_by_acronym[ndata["acronym"]].append(ndata)

    for acronym, rel_list in sorted(releases_by_acronym.items()):
        # Match CatalogStore.snapshotInventory ordering (newest first, deterministic tie-breakers).
        def release_sort_key(r: dict[str, Any]) -> tuple[Any, ...]:
            m = r["metadata"]
            return (
                int(bool(m.get("isLatest"))),
                str(m.get("releasedAt") or ""),
                int(m.get("submissionId") if m.get("submissionId") is not None else -1),
                str(m.get("ingestedAt") or ""),
                str(r.get("release_id") or ""),
            )

        ordered = sorted(rel_list, key=release_sort_key, reverse=True)
        depth_limit = source_history_depth(policy, acronym)
        window_days = source_window_days(policy, acronym)

        for rank_idx, r in enumerate(ordered, start=1):
            nid = r["node_id"]
            r["metadata"]["historyRank"] = rank_idx
            # Policy history depth
            if rank_idx <= depth_limit:
                rid = f"root:policy_retention:depth:{acronym}:{r['release_id']}"
                add_node({
                    "node_id": rid,
                    "node_kind": "retention_root",
                    "subtype": "policy_history_depth",
                    "acronym": acronym,
                    "authority": r.get("authority"),
                    "release_id": r["release_id"],
                    "candidate_id": None,
                    "canonical_iri": r.get("canonical_iri"),
                    "effective_time": r.get("effective_time"),
                    "physical_id": None,
                    "subject_scope": "catalog",
                    "is_artifact": 0,
                    "catalog_reachable": 0,
                    "approval_protected": 0,
                    "classification": "context",
                    "metadata": {"policyRoot": True, "rank": rank_idx, "historyDepth": depth_limit},
                })
                add_edge(rid, nid, "retains_by_depth", {"rank": rank_idx, "historyDepth": depth_limit})

            # Policy retention window
            eff_time = r.get("effective_time")
            if not eff_time:
                add_blocker(
                    f"hard:invalid_timestamp:{nid}",
                    "invalid_timestamp",
                    "hard",
                    f"Catalog release {acronym}@{r['release_id']} lacks a valid release or ingest timestamp",
                    target_node_id=nid,
                    acronym=acronym,
                )
            else:
                try:
                    eff_dt = parse_utc_timestamp(eff_time, field_name=f"release[{nid}].effective_time")
                    age_days = (as_of_dt - eff_dt).total_seconds() / 86400.0
                    r["metadata"]["ageDaysAtAsOf"] = round(age_days, 6)
                    if age_days <= window_days:
                        rid = f"root:policy_retention:window:{acronym}:{r['release_id']}"
                        add_node({
                            "node_id": rid,
                            "node_kind": "retention_root",
                            "subtype": "policy_retention_window",
                            "acronym": acronym,
                            "authority": r.get("authority"),
                            "release_id": r["release_id"],
                            "candidate_id": None,
                            "canonical_iri": r.get("canonical_iri"),
                            "effective_time": eff_time,
                            "physical_id": None,
                            "subject_scope": "catalog",
                            "is_artifact": 0,
                            "catalog_reachable": 0,
                            "approval_protected": 0,
                            "classification": "context",
                            "metadata": {
                                "policyRoot": True,
                                "ageDays": round(age_days, 4),
                                "retentionWindowDays": window_days,
                            },
                        })
                        add_edge(rid, nid, "retains_by_window",
                                 {"ageDays": round(age_days, 4), "retentionWindowDays": window_days})
                except ValueError:
                    add_blocker(
                        f"hard:invalid_timestamp:{nid}",
                        "invalid_timestamp",
                        "hard",
                        f"Catalog release {acronym}@{r['release_id']} has an unparseable timestamp",
                        target_node_id=nid,
                        acronym=acronym,
                    )

    # Policy staging/orphan/working-copy retention windows
    staging_days = policy["stagingRetentionDays"]
    working_days = policy["workingCopyGraceDays"]
    for nid, ndata in list(sim_nodes.items()):
        if ndata["node_kind"] == "candidate":
            eff = ndata.get("effective_time")
            if eff:
                try:
                    age_days = (as_of_dt - parse_utc_timestamp(eff)).total_seconds() / 86400.0
                    ndata["metadata"]["ageDaysAtAsOf"] = round(age_days, 6)
                    if age_days <= staging_days:
                        rid = f"root:policy_retention:staging:{ndata['candidate_id']}"
                        add_node({
                            "node_id": rid,
                            "node_kind": "retention_root",
                            "subtype": "policy_staging_window",
                            "acronym": ndata.get("acronym"),
                            "authority": ndata.get("authority"),
                            "release_id": ndata.get("release_id"),
                            "candidate_id": ndata["candidate_id"],
                            "canonical_iri": None,
                            "effective_time": eff,
                            "physical_id": None,
                            "subject_scope": "staged",
                            "is_artifact": 0,
                            "catalog_reachable": 0,
                            "approval_protected": 0,
                            "classification": "context",
                            "metadata": {"policyRoot": True, "ageDays": round(age_days, 4),
                                         "stagingRetentionDays": staging_days},
                        })
                        add_edge(rid, nid, "retains_by_staging_window",
                                 {"ageDays": round(age_days, 4), "stagingRetentionDays": staging_days})
                except ValueError:
                    add_blocker(
                        f"hard:invalid_timestamp:{nid}",
                        "invalid_timestamp",
                        "hard",
                        f"Staged candidate {ndata['candidate_id'][:12]} has an unparseable timestamp",
                        target_node_id=nid,
                        acronym=ndata.get("acronym"),
                    )
        elif ndata["node_kind"] == "file" and ndata["subtype"] in ("working_copy", "orphan_sqlite", "unreferenced_raw"):
            eff = ndata.get("effective_time")
            grace = working_days if ndata["subtype"] == "working_copy" else staging_days
            if eff:
                try:
                    age_days = (as_of_dt - parse_utc_timestamp(eff)).total_seconds() / 86400.0
                    ndata["metadata"]["ageDaysAtAsOf"] = round(age_days, 6)
                    if age_days <= grace:
                        rid = f"root:policy_retention:file_grace:{sha256_bytes(nid.encode())[:16]}"
                        add_node({
                            "node_id": rid,
                            "node_kind": "retention_root",
                            "subtype": "policy_staging_window",
                            "acronym": ndata.get("acronym"),
                            "authority": None,
                            "release_id": None,
                            "candidate_id": None,
                            "canonical_iri": None,
                            "effective_time": eff,
                            "physical_id": None,
                            "subject_scope": "staged",
                            "is_artifact": 0,
                            "catalog_reachable": 0,
                            "approval_protected": 0,
                            "classification": "context",
                            "metadata": {"policyRoot": True, "ageDays": round(age_days, 4), "graceDays": grace},
                        })
                        add_edge(rid, nid, "retains_by_staging_window",
                                 {"ageDays": round(age_days, 4), "graceDays": grace})
                except ValueError:
                    pass

    # 5. Propagate survival reachability from hard roots and policy roots (cycle-safe BFS).
    adj_survival: dict[str, list[str]] = defaultdict(list)
    rev_file_owners: dict[str, list[str]] = defaultdict(list)
    for src, dst, rel in sim_edges:
        if rel in SURVIVAL_RELATIONS:
            adj_survival[src].append(dst)
        if rel in ("has_file", "raw_provenance"):
            rev_file_owners[dst].append(src)

    def bfs_reachable(seeds: list[str]) -> set[str]:
        visited: set[str] = set()
        q: deque[str] = deque()
        for s in seeds:
            if s not in visited and s in sim_nodes:
                visited.add(s)
                q.append(s)
        while q:
            cur = q.popleft()
            for nxt in adj_survival.get(cur, ()):
                if nxt not in visited:
                    visited.add(nxt)
                    q.append(nxt)
        return visited

    hard_root_ids = [
        nid for nid, n in sim_nodes.items()
        if n["node_kind"] == "retention_root" and n["metadata"].get("hardRoot")
    ]
    catalog_root_ids = [
        nid for nid, n in sim_nodes.items()
        if n["node_kind"] == "retention_root" and n["subtype"] in ("catalog_tag", "search_index")
    ]
    approval_root_ids = [
        nid for nid, n in sim_nodes.items()
        if n["node_kind"] == "retention_root" and n["subtype"] == "staging_approval"
    ]
    policy_root_ids = [
        nid for nid, n in sim_nodes.items()
        if n["node_kind"] == "retention_root" and n["metadata"].get("policyRoot")
    ]

    hard_reached = bfs_reachable(hard_root_ids)
    catalog_reached = bfs_reachable(catalog_root_ids)
    approval_reached = bfs_reachable(approval_root_ids)
    policy_reached = bfs_reachable(policy_root_ids)

    # 6. Collect hard blockers & coverage blockers per node.
    direct_blockers_by_node: dict[str, list[dict[str, Any]]] = defaultdict(list)
    source_blockers_by_acronym: dict[str, list[dict[str, Any]]] = defaultdict(list)
    global_coverage_blockers: list[dict[str, Any]] = []

    for b in blockers:
        if b["severity"] == "coverage":
            global_coverage_blockers.append(b)
        else:
            tid = b.get("target_node_id")
            if tid:
                direct_blockers_by_node[tid].append(b)
            if tid and tid.startswith("source:") and b.get("acronym"):
                source_blockers_by_acronym[b["acronym"]].append(b)

    # Bubble file-level hard blockers up to owning releases/candidates/pending_work,
    # and propagate source-level hard blockers down to catalog releases of that acronym.
    node_hard_blockers: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for nid, blist in direct_blockers_by_node.items():
        node_hard_blockers[nid].extend(blist)
        if nid in rev_file_owners:
            for owner in rev_file_owners[nid]:
                # Only propagate file-level blockers up to owning subjects, not across shared raw archives
                # unless the raw archive itself is corrupt/symlinked/missing.
                node_hard_blockers[owner].extend(blist)

    for nid, ndata in sim_nodes.items():
        acr = ndata.get("acronym")
        if ndata["node_kind"] == "release" and acr and acr in source_blockers_by_acronym:
            node_hard_blockers[nid].extend(source_blockers_by_acronym[acr])
        # Propagate release/candidate/pending_work hard blockers to their owned files.
    for src, dst, rel in sim_edges:
        if rel == "has_file" and src in node_hard_blockers:
            node_hard_blockers[dst].extend(node_hard_blockers[src])

    # Deduplicate blocker lists per node deterministically.
    def dedup_blockers(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        seen: set[str] = set()
        out = []
        for item in sorted(items, key=lambda x: x["blocker_id"]):
            if item["blocker_id"] not in seen:
                seen.add(item["blocker_id"])
                out.append(item)
        return out

    # 7. Assign final classification to every node.
    node_coverage_blocked: set[str] = set()
    for nid, ndata in sim_nodes.items():
        is_cat_reach = nid in catalog_reached or bool(ndata.get("catalog_reachable"))
        is_appr = nid in approval_reached or bool(ndata.get("approval_protected"))
        ndata["catalog_reachable"] = 1 if is_cat_reach else 0
        ndata["approval_protected"] = 1 if is_appr else 0

        if not ndata.get("is_artifact"):
            ndata["classification"] = "context"
            continue

        hard_b = dedup_blockers(node_hard_blockers.get(nid, ()))
        # Coverage blockers apply to catalog-scoped subjects and catalog-only files.
        applies_coverage = bool(global_coverage_blockers) and ndata["subject_scope"] in ("catalog", "shared")
        if applies_coverage:
            node_coverage_blocked.add(nid)

        if hard_b:
            # Integrity/identity/symlink/missing-bytes/unknown-format/unresolvable-version blockers:
            # Always blocked_unknown (never reviewable, never overridable by budget), while preserving
            # catalog_reachable / approval_protected flags on the node!
            cls = "blocked_unknown"
        elif nid in hard_reached:
            cls = "protected"
        elif nid in policy_reached:
            cls = "policy_retained"
        elif applies_coverage:
            cls = "blocked_unknown"
        else:
            cls = "reviewable_if_unreferenced"

        ndata["classification"] = cls
        ndata["metadata"]["hardBlockerCodes"] = sorted({b["code"] for b in hard_b})
        ndata["metadata"]["coverageBlocked"] = applies_coverage
        ndata["metadata"]["protectedByHardRoot"] = nid in hard_reached
        ndata["metadata"]["retainedByPolicyRoot"] = nid in policy_reached

    # 8. Build scenario evaluations:
    #    (A) projectedCatalogPruning: full policy evaluation across catalog + staged subjects
    #    (B) stagedOnly: ALL catalog-scoped nodes held fixed/protected; only staged subjects evaluated
    projected_scenario = _evaluate_scenario(
        "projected_catalog_pruning",
        sim_nodes,
        sim_edges,
        physical_files,
        node_coverage_blocked,
        policy,
        staged_only=False,
    )
    staged_scenario = _evaluate_scenario(
        "staged_only",
        sim_nodes,
        sim_edges,
        physical_files,
        node_coverage_blocked,
        policy,
        staged_only=True,
    )

    return {
        "nodes": sim_nodes,
        "edges": sim_edges,
        "edgeDetails": sim_edge_details,
        "blockers": sorted(blockers, key=lambda b: b["blocker_id"]),
        "usageScopes": sim_usage_scopes,
        "scenarios": {
            "stagedOnly": staged_scenario,
            "projectedCatalogPruning": projected_scenario,
        },
    }


def _evaluate_scenario(
    scenario_name: str,
    nodes: dict[str, dict[str, Any]],
    edges: set[tuple[str, str, str]],
    physical_files: dict[str, dict[str, Any]],
    node_coverage_blocked: set[str],
    policy: dict[str, Any],
    *,
    staged_only: bool,
) -> dict[str, Any]:
    """Compute exact physical-inode byte accounting, marginal savings, and budget simulation."""
    # Determine effective node classification for this scenario.
    eff_class: dict[str, str] = {}
    eff_policy_blocked: set[str] = set()
    for nid, ndata in nodes.items():
        if not ndata.get("is_artifact"):
            eff_class[nid] = "context"
            continue
        cls = ndata["classification"]
        if staged_only and ndata["subject_scope"] == "catalog":
            # In staged-only archive mode, catalogued historical releases are NEVER projected for pruning.
            eff_class[nid] = "blocked_unknown" if cls == "blocked_unknown" else "protected"
        else:
            eff_class[nid] = cls
            if cls == "policy_retained" and nid in node_coverage_blocked:
                eff_policy_blocked.add(nid)

    # Map each physical file to all logical file nodes that point to it.
    phys_to_file_nodes: dict[str, list[str]] = defaultdict(list)
    for nid, ndata in nodes.items():
        pid = ndata.get("physical_id")
        if ndata["node_kind"] == "file" and pid and pid in physical_files:
            phys_to_file_nodes[pid].append(nid)

    # Map each subject (release, candidate, pending_work, or standalone unowned file) to its physical files.
    owned_file_nodes: set[str] = set()
    subject_files: dict[str, set[str]] = defaultdict(set)
    file_to_subjects: dict[str, set[str]] = defaultdict(set)
    for src, dst, rel in edges:
        if rel in ("has_file", "raw_provenance") and dst in nodes and nodes[dst]["node_kind"] == "file":
            if nodes[src]["node_kind"] in ("release", "candidate", "pending_work"):
                owned_file_nodes.add(dst)
                file_to_subjects[dst].add(src)
                pid = nodes[dst].get("physical_id")
                if pid and pid in physical_files:
                    subject_files[src].add(pid)

    # In staged-only mode, any file referenced by a non-blocked catalog release is kept fixed (protected).
    if staged_only:
        for fn, owners in file_to_subjects.items():
            if eff_class.get(fn) == "blocked_unknown":
                continue
            cat_owners = [o for o in owners if nodes[o]["subject_scope"] == "catalog"]
            if cat_owners:
                if any(eff_class.get(o) != "blocked_unknown" for o in cat_owners):
                    eff_class[fn] = "protected"
                else:
                    eff_class[fn] = "blocked_unknown"
                eff_policy_blocked.discard(fn)

    subjects: list[str] = []
    for nid, ndata in sorted(nodes.items()):
        if not ndata.get("is_artifact"):
            continue
        if ndata["node_kind"] in ("release", "candidate", "pending_work"):
            subjects.append(nid)
        elif ndata["node_kind"] == "file" and nid not in owned_file_nodes:
            subjects.append(nid)
            pid = ndata.get("physical_id")
            if pid and pid in physical_files:
                subject_files[nid].add(pid)

    # Reverse map physical_id -> referencing subjects (O(|E|) instead of O(|P| * |S|)).
    phys_all_subjects: dict[str, set[str]] = defaultdict(set)
    for s in subjects:
        for pid in subject_files.get(s, ()):
            if pid in physical_files and not physical_files[pid]["is_missing"]:
                phys_all_subjects[pid].add(s)

    # Compute effective physical-file status (disjoint partition by highest precedence).
    phys_status: dict[str, str] = {}
    phys_catalog_reachable: set[str] = set()
    phys_approval_protected: set[str] = set()
    logical_byte_sum = 0
    for pid, pinfo in sorted(physical_files.items()):
        if pinfo["is_missing"]:
            continue
        f_nodes = phys_to_file_nodes.get(pid, [])
        logical_byte_sum += pinfo["size_bytes"] * max(len(f_nodes), 1)
        best = "reviewable_if_unreferenced"
        best_rank = 0
        for fn in f_nodes:
            if nodes[fn].get("catalog_reachable"):
                phys_catalog_reachable.add(pid)
            if nodes[fn].get("approval_protected"):
                phys_approval_protected.add(pid)
            cls = eff_class.get(fn, "reviewable_if_unreferenced")
            key = "policy_retained_blocked" if (cls == "policy_retained" and fn in eff_policy_blocked) else cls
            rank = PHYSICAL_PRECEDENCE.get(key, 0)
            if rank > best_rank:
                best_rank = rank
                best = key
        for subj in phys_all_subjects.get(pid, ()):
            if nodes[subj].get("catalog_reachable"):
                phys_catalog_reachable.add(pid)
            if nodes[subj].get("approval_protected"):
                phys_approval_protected.add(pid)
            cls = eff_class.get(subj, "reviewable_if_unreferenced")
            key = "policy_retained_blocked" if (cls == "policy_retained" and subj in eff_policy_blocked) else cls
            rank = PHYSICAL_PRECEDENCE.get(key, 0)
            if rank > best_rank:
                best_rank = rank
                best = key
        phys_status[pid] = best

    total_unique_bytes = sum(
        physical_files[pid]["size_bytes"]
        for pid in phys_status
    )

    partition_bytes: dict[str, int] = {
        "protected": 0,
        "blocked_unknown": 0,
        "policy_retained_blocked": 0,
        "policy_retained_releasable": 0,
        "reviewable_if_unreferenced": 0,
    }
    for pid, st in phys_status.items():
        sz = physical_files[pid]["size_bytes"]
        if st == "policy_retained":
            partition_bytes["policy_retained_releasable"] += sz
        elif st in partition_bytes:
            partition_bytes[st] += sz
        else:
            partition_bytes["blocked_unknown"] += sz

    # Per-classification counts and reference-union unique bytes.
    by_class: dict[str, dict[str, Any]] = {}
    for cls in CLASSIFICATIONS:
        cls_subjects = [s for s in subjects if eff_class[s] == cls]
        cls_files = [
            nid for nid, n in nodes.items()
            if n["node_kind"] == "file" and eff_class.get(nid) == cls
        ]
        ref_pids: set[str] = set()
        for s in cls_subjects:
            ref_pids |= (subject_files.get(s, set()) & set(phys_status))
        for fn in cls_files:
            pid = nodes[fn].get("physical_id")
            if pid in phys_status:
                ref_pids.add(pid)
        ref_bytes = sum(physical_files[pid]["size_bytes"] for pid in ref_pids)
        if cls == "policy_retained":
            excl_bytes = partition_bytes["policy_retained_blocked"] + partition_bytes["policy_retained_releasable"]
        else:
            excl_bytes = partition_bytes[cls]
        by_class[cls] = {
            "subjectCount": len(cls_subjects),
            "fileNodeCount": len(cls_files),
            "referencedUniqueBytes": ref_bytes,
            "partitionUniqueBytes": excl_bytes,
        }

    # Track physical files directly held by a non-subject file node (e.g. a direct rollback_ref
    # pointing to a file node independently of any subject owning it).
    phys_non_subject_held: set[str] = set()
    for pid, f_nodes in phys_to_file_nodes.items():
        if pid not in phys_status:
            continue
        for fn in f_nodes:
            if fn not in subjects and eff_class.get(fn) == "protected":
                if nodes[fn]["metadata"].get("protectedByHardRoot") and not any(
                    eff_class[s] == "protected" for s in phys_all_subjects.get(pid, ())
                ):
                    phys_non_subject_held.add(pid)

    subject_marginal: dict[str, dict[str, Any]] = {}
    for s in subjects:
        s_pids = subject_files.get(s, set()) & set(phys_status)
        s_total = sum(physical_files[pid]["size_bytes"] for pid in s_pids)
        cls = eff_class[s]
        exclusive_bytes = 0
        shared_held_bytes = 0
        for pid in s_pids:
            sz = physical_files[pid]["size_bytes"]
            other_subjects = phys_all_subjects[pid] - {s}
            held_elsewhere = (
                pid in phys_non_subject_held
                or any(eff_class[o] in ("protected", "blocked_unknown", "policy_retained") for o in other_subjects)
            )
            if held_elsewhere:
                shared_held_bytes += sz
            elif not other_subjects:
                exclusive_bytes += sz
            else:
                # Shared only with other reviewable subjects (neither holds it alone).
                shared_held_bytes += sz
        subject_marginal[s] = {
            "nodeId": s,
            "nodeKind": nodes[s]["node_kind"],
            "acronym": nodes[s].get("acronym"),
            "releaseId": nodes[s].get("release_id"),
            "candidateId": nodes[s].get("candidate_id"),
            "subjectScope": nodes[s]["subject_scope"],
            "classification": cls,
            "uniqueBytes": s_total,
            "marginalReclaimableBytes": exclusive_bytes if cls == "reviewable_if_unreferenced" else 0,
            "exclusiveBytes": exclusive_bytes,
            "sharedHeldBytes": shared_held_bytes,
            "blockedIfPolicyRelaxed": s in eff_policy_blocked,
        }

    # Budget simulation (NEVER overrides catalog reachability, approval, hard protection, or blockers!).
    budget_bytes = policy["diskBudgetBytes"]
    non_negotiable_floor = (
        partition_bytes["protected"]
        + partition_bytes["blocked_unknown"]
        + partition_bytes["policy_retained_blocked"]
    )
    projected_retained_bytes = total_unique_bytes - partition_bytes["reviewable_if_unreferenced"]
    catalog_reachable_bytes = sum(
        physical_files[pid]["size_bytes"] for pid in phys_catalog_reachable if pid in phys_status
    )
    approval_protected_bytes = sum(
        physical_files[pid]["size_bytes"] for pid in phys_approval_protected if pid in phys_status
    )

    # Simulate shedding policy-retained (non-blocked) subjects oldest-first to measure exact marginal curve
    # if policy windows/depths were relaxed.
    policy_shed_candidates = [
        s for s in subjects
        if eff_class[s] == "policy_retained" and s not in eff_policy_blocked
    ]

    def shed_order_key(nid: str) -> tuple[Any, ...]:
        m = nodes[nid]["metadata"]
        age = m.get("ageDaysAtAsOf")
        # Oldest first (largest ageDaysAtAsOf first), then deterministic node_id.
        return (-(age if isinstance(age, (int, float)) else -1.0), nid)

    policy_shed_candidates.sort(key=shed_order_key)
    # Track remaining non-shed owners per physical file in the policy_retained_releasable pool.
    releasable_pids = {pid for pid, st in phys_status.items() if st == "policy_retained"}
    pid_owners_remaining: dict[str, set[str]] = {
        pid: {s for s in phys_all_subjects[pid] if eff_class[s] == "policy_retained" and s not in eff_policy_blocked}
        for pid in releasable_pids
    }

    policy_relaxation_plan: list[dict[str, Any]] = []
    running_retained = projected_retained_bytes
    for s in policy_shed_candidates:
        freed_here = 0
        for pid in (subject_files.get(s, set()) & releasable_pids):
            owners = pid_owners_remaining[pid]
            if s in owners:
                owners.remove(s)
                if not owners:
                    freed_here += physical_files[pid]["size_bytes"]
        running_retained -= freed_here
        policy_relaxation_plan.append({
            "nodeId": s,
            "acronym": nodes[s].get("acronym"),
            "releaseId": nodes[s].get("release_id"),
            "candidateId": nodes[s].get("candidate_id"),
            "marginalBytesFreedIfPolicyRelaxed": freed_here,
            "projectedRetainedBytesAfter": running_retained,
        })

    if budget_bytes is None:
        budget_status = "unbounded"
        satisfiable = True
        shortfall = 0
        policy_trim_needed = 0
        min_policy_items_to_relax = 0
    elif total_unique_bytes <= budget_bytes:
        budget_status = "already_within_budget"
        satisfiable = True
        shortfall = 0
        policy_trim_needed = 0
        min_policy_items_to_relax = 0
    elif projected_retained_bytes <= budget_bytes:
        budget_status = "satisfiable_within_reviewable"
        satisfiable = True
        shortfall = 0
        policy_trim_needed = 0
        min_policy_items_to_relax = 0
    elif non_negotiable_floor <= budget_bytes:
        budget_status = "satisfiable_only_by_relaxing_policy"
        satisfiable = False
        shortfall = projected_retained_bytes - budget_bytes
        policy_trim_needed = shortfall
        min_policy_items_to_relax = 0
        for idx, step in enumerate(policy_relaxation_plan, start=1):
            if step["projectedRetainedBytesAfter"] <= budget_bytes:
                min_policy_items_to_relax = idx
                break
    else:
        budget_status = "unsatisfiable"
        satisfiable = False
        shortfall = non_negotiable_floor - budget_bytes
        policy_trim_needed = max(0, projected_retained_bytes - non_negotiable_floor)
        min_policy_items_to_relax = len(policy_relaxation_plan)

    shared_phys_count = sum(
        1 for pid in phys_status
        if len(phys_to_file_nodes.get(pid, ())) > 1 or len(phys_all_subjects.get(pid, ())) > 1
    )
    hardlink_phys_count = sum(
        1 for pid in phys_status if physical_files[pid]["nlink_observed"] > 1
    )

    return {
        "scenario": scenario_name,
        "stagedOnly": staged_only,
        "authorizesDeletion": False,
        "totalUniqueBytes": total_unique_bytes,
        "logicalFileByteSum": logical_byte_sum,
        "deduplicatedSharedBytes": max(0, logical_byte_sum - total_unique_bytes),
        "sharedPhysicalFiles": shared_phys_count,
        "hardLinkedPhysicalFiles": hardlink_phys_count,
        "physicalPartitionBytes": {
            "protected": partition_bytes["protected"],
            "policy_retained": partition_bytes["policy_retained_blocked"] + partition_bytes["policy_retained_releasable"],
            "policy_retained_blocked": partition_bytes["policy_retained_blocked"],
            "policy_retained_releasable": partition_bytes["policy_retained_releasable"],
            "blocked_unknown": partition_bytes["blocked_unknown"],
            "reviewable_if_unreferenced": partition_bytes["reviewable_if_unreferenced"],
        },
        "byClassification": by_class,
        "budget": {
            "diskBudgetBytes": budget_bytes,
            "status": budget_status,
            "satisfiableUnderCurrentPolicy": satisfiable,
            "currentTotalUniqueBytes": total_unique_bytes,
            "projectedRetainedUniqueBytes": projected_retained_bytes,
            "reviewableReclaimableUniqueBytes": partition_bytes["reviewable_if_unreferenced"],
            "nonNegotiableFloorBytes": non_negotiable_floor,
            "catalogReachableUniqueBytes": catalog_reachable_bytes,
            "approvalProtectedUniqueBytes": approval_protected_bytes,
            "blockedUnknownUniqueBytes": partition_bytes["blocked_unknown"],
            "shortfallBytes": shortfall,
            "policyTrimNeededBytes": policy_trim_needed,
            "minPolicyRetainedItemsToRelax": min_policy_items_to_relax,
            "catalogAndApprovalOverridable": False,
        },
        "subjectClassifications": {s: eff_class[s] for s in subjects},
        "subjectAccounting": [subject_marginal[s] for s in subjects],
        "policyRelaxationCurve": policy_relaxation_plan,
    }


def diff_scenarios(baseline_sim: dict[str, Any], candidate_sim: dict[str, Any]) -> dict[str, Any]:
    """Compare two policy simulation scenarios (same underlying inventory)."""
    base_cls = baseline_sim["subjectClassifications"]
    cand_cls = candidate_sim["subjectClassifications"]
    all_ids = sorted(set(base_cls) | set(cand_cls))
    transitions: list[dict[str, str]] = []
    transition_counts: Counter[str] = Counter()
    for nid in all_ids:
        before = base_cls.get(nid, "absent")
        after = cand_cls.get(nid, "absent")
        if before != after:
            key = f"{before} -> {after}"
            transition_counts[key] += 1
            transitions.append({"nodeId": nid, "before": before, "after": after})

    base_part = baseline_sim["physicalPartitionBytes"]
    cand_part = candidate_sim["physicalPartitionBytes"]
    byte_deltas = {
        k: cand_part[k] - base_part[k]
        for k in ("protected", "policy_retained", "blocked_unknown", "reviewable_if_unreferenced")
    }
    return {
        "scenario": candidate_sim["scenario"],
        "authorizesDeletion": False,
        "changedSubjectCount": len(transitions),
        "transitionCounts": dict(sorted(transition_counts.items())),
        "transitions": transitions,
        "physicalByteDeltas": byte_deltas,
        "projectedRetainedBytesDelta": (
            candidate_sim["budget"]["projectedRetainedUniqueBytes"]
            - baseline_sim["budget"]["projectedRetainedUniqueBytes"]
        ),
        "budgetStatusTransition": {
            "before": baseline_sim["budget"]["status"],
            "after": candidate_sim["budget"]["status"],
        },
    }
