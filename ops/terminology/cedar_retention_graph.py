#!/usr/bin/env python3
"""Versioned SQLite dependency graph, atomic private publication, path explainer, and verifier.

Schema version 1 (``PRAGMA user_version = 1``). Never modifies inputs, never generates cleanup
commands, and keeps console/aggregate outputs free of sensitive identities and raw host paths.
"""
from __future__ import annotations

from collections import Counter, defaultdict, deque
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from cedar_retention_collect import (  # noqa: E402
    CollectionState,
    file_sha256,
    open_ro_sqlite,
    verify_inputs_unchanged,
)
from cedar_retention_policy import (  # noqa: E402
    CLASSIFICATIONS,
    SURVIVAL_RELATIONS,
    encoded,
    evaluate_policy_on_model,
    sha256_bytes,
)

GRAPH_SCHEMA_VERSION = 1
MANIFEST_SCHEMA_VERSION = 1
BATCH_SIZE = 4096

TOOL_MODULES = (
    "cedar_release_retention.py",
    "cedar_retention_policy.py",
    "cedar_retention_collect.py",
    "cedar_retention_graph.py",
)

GRAPH_SCHEMA_SQL = """
PRAGMA foreign_keys = ON;
PRAGMA user_version = 1;

CREATE TABLE meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
) WITHOUT ROWID;

CREATE TABLE input_root (
    root_id TEXT PRIMARY KEY,
    role TEXT NOT NULL,
    scope TEXT,
    label TEXT NOT NULL,
    status TEXT NOT NULL,
    digest TEXT,
    metadata_json TEXT NOT NULL
) WITHOUT ROWID;

CREATE TABLE physical_file (
    physical_id TEXT PRIMARY KEY,
    size_bytes INTEGER NOT NULL,
    file_sha256 TEXT,
    nlink_observed INTEGER NOT NULL,
    nlink_stat INTEGER NOT NULL,
    is_symlink INTEGER NOT NULL,
    is_missing INTEGER NOT NULL,
    status TEXT NOT NULL
) WITHOUT ROWID;

CREATE TABLE node (
    node_id TEXT PRIMARY KEY,
    node_kind TEXT NOT NULL,
    subtype TEXT NOT NULL,
    acronym TEXT,
    authority TEXT,
    release_id TEXT,
    candidate_id TEXT,
    canonical_iri TEXT,
    effective_time TEXT,
    physical_id TEXT REFERENCES physical_file(physical_id),
    subject_scope TEXT NOT NULL,
    is_artifact INTEGER NOT NULL DEFAULT 0,
    catalog_reachable INTEGER NOT NULL DEFAULT 0,
    approval_protected INTEGER NOT NULL DEFAULT 0,
    classification TEXT NOT NULL,
    metadata_json TEXT NOT NULL
) WITHOUT ROWID;

CREATE TABLE edge (
    src TEXT NOT NULL REFERENCES node(node_id),
    dst TEXT NOT NULL REFERENCES node(node_id),
    relation TEXT NOT NULL,
    detail_json TEXT NOT NULL,
    PRIMARY KEY (src, dst, relation)
) WITHOUT ROWID;

CREATE TABLE blocker (
    blocker_id TEXT PRIMARY KEY,
    code TEXT NOT NULL,
    severity TEXT NOT NULL,
    target_node_id TEXT REFERENCES node(node_id),
    acronym TEXT,
    scope TEXT,
    summary TEXT NOT NULL,
    detail_json TEXT NOT NULL
) WITHOUT ROWID;

CREATE TABLE usage_scope_summary (
    scope TEXT PRIMARY KEY,
    root_id TEXT REFERENCES input_root(root_id),
    status TEXT NOT NULL,
    corpus_id TEXT,
    captured_at TEXT,
    age_days REAL,
    artifact_count INTEGER NOT NULL DEFAULT 0,
    field_count INTEGER NOT NULL DEFAULT 0,
    exact_pin_refs INTEGER NOT NULL DEFAULT 0,
    floating_refs INTEGER NOT NULL DEFAULT 0,
    unpinned_refs INTEGER NOT NULL DEFAULT 0,
    unresolvable_refs INTEGER NOT NULL DEFAULT 0,
    invalid_refs INTEGER NOT NULL DEFAULT 0,
    diagnostic_count INTEGER NOT NULL DEFAULT 0,
    missing_body_count INTEGER NOT NULL DEFAULT 0
) WITHOUT ROWID;
"""

GRAPH_INDEXES_SQL = """
CREATE INDEX idx_node_kind ON node(node_kind, classification);
CREATE INDEX idx_node_acronym ON node(acronym, release_id, candidate_id);
CREATE INDEX idx_node_physical ON node(physical_id);
CREATE INDEX idx_edge_dst ON edge(dst, relation);
CREATE INDEX idx_blocker_target ON blocker(target_node_id, code);
CREATE INDEX idx_blocker_code ON blocker(code, severity);
"""

LOGICAL_TABLES = (
    ("input_root", "root_id"),
    ("physical_file", "physical_id"),
    ("node", "node_id"),
    ("edge", "src, dst, relation"),
    ("blocker", "blocker_id"),
    ("usage_scope_summary", "scope"),
)


def code_digests() -> dict[str, str]:
    digests: dict[str, str] = {}
    for name in TOOL_MODULES:
        p = HERE / name
        if p.is_file():
            digests[name] = file_sha256(p)
    return digests


def ensure_private_dir(directory: Path) -> Path:
    """Create/verify an owner-only (0o700) output directory, rejecting symlinks or shared modes."""
    if directory.is_symlink():
        raise ValueError("Output directory must not be a symbolic link")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    st = os.lstat(directory)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise ValueError("Output path must be a regular directory")
    if st.st_uid != os.getuid() or (st.st_mode & 0o077):
        raise ValueError("Use an owner-only output directory (mode 0700)")
    return directory.resolve(strict=True)


def verify_output_disjoint_from_inputs(
    output_dir: Path,
    input_dir_roots: list[Path],
    input_files: list[Path] | None = None,
) -> None:
    """Refuse to place outputs inside any input directory root or enclosing any input file."""
    out_res = Path(os.path.normpath(os.path.abspath(str(output_dir))))
    for inp in input_dir_roots:
        if inp is None:
            continue
        inp_res = Path(os.path.normpath(os.path.abspath(str(inp))))
        inp_root = inp_res.parent if inp_res.is_file() else inp_res
        if out_res == inp_root or out_res.is_relative_to(inp_root) or inp_root.is_relative_to(out_res):
            raise ValueError("Output directory must be separate from all read-only input roots")
    for fp in input_files or ():
        if fp is None:
            continue
        fp_res = Path(os.path.normpath(os.path.abspath(str(fp))))
        if fp_res == out_res or fp_res.is_relative_to(out_res):
            raise ValueError("Output directory must not enclose any input file")


def logical_graph_digest(db: sqlite3.Connection) -> str:
    """Compute a streaming SHA-256 over all logical rows, independent of SQLite page layout."""
    h = hashlib.sha256()
    for table, order in LOGICAL_TABLES:
        h.update(table.encode("utf-8"))
        h.update(b"\n")
        for row in db.execute(f"SELECT * FROM {table} ORDER BY {order}"):
            h.update(encoded(list(row)).encode("utf-8"))
            h.update(b"\n")
    return h.hexdigest()


def _batched_insert(db: sqlite3.Connection, sql: str, rows_iter: list[tuple[Any, ...]]) -> None:
    for start in range(0, len(rows_iter), BATCH_SIZE):
        db.executemany(sql, rows_iter[start:start + BATCH_SIZE])


def write_graph_sqlite(
    dest_path: Path,
    *,
    input_roots: dict[str, dict[str, Any]],
    physical_files: dict[str, dict[str, Any]],
    nodes: dict[str, dict[str, Any]],
    edges: set[tuple[str, str, str]],
    edge_details: dict[tuple[str, str, str], dict[str, Any]],
    blockers: list[dict[str, Any]],
    usage_scopes: dict[str, dict[str, Any]],
    policy: dict[str, Any],
    policy_digest: str,
) -> str:
    """Write versioned graph.sqlite atomically inside staging dir and return its logicalDigest."""
    dest_path.touch(mode=0o600)
    with closing(sqlite3.connect(dest_path)) as db:
        db.execute("PRAGMA journal_mode = DELETE")
        db.execute("PRAGMA synchronous = FULL")
        db.executescript(GRAPH_SCHEMA_SQL)

        root_rows = [
            (
                r["root_id"],
                r["role"],
                r.get("scope"),
                r["label"],
                r["status"],
                r.get("digest"),
                encoded(r.get("metadata", {})),
            )
            for _, r in sorted(input_roots.items())
        ]
        _batched_insert(db, "INSERT INTO input_root VALUES (?,?,?,?,?,?,?)", root_rows)

        phys_rows = [
            (
                p["physical_id"],
                int(p["size_bytes"]),
                p.get("file_sha256"),
                int(p["nlink_observed"]),
                int(p["nlink_stat"]),
                int(p["is_symlink"]),
                int(p["is_missing"]),
                p["status"],
            )
            for _, p in sorted(physical_files.items())
        ]
        _batched_insert(db, "INSERT INTO physical_file VALUES (?,?,?,?,?,?,?,?)", phys_rows)

        node_rows = [
            (
                n["node_id"],
                n["node_kind"],
                n["subtype"],
                n.get("acronym"),
                n.get("authority"),
                n.get("release_id"),
                n.get("candidate_id"),
                n.get("canonical_iri"),
                n.get("effective_time"),
                n.get("physical_id"),
                n["subject_scope"],
                int(n.get("is_artifact", 0)),
                int(n.get("catalog_reachable", 0)),
                int(n.get("approval_protected", 0)),
                n["classification"],
                encoded(n.get("metadata", {})),
            )
            for _, n in sorted(nodes.items())
        ]
        _batched_insert(db, "INSERT INTO node VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", node_rows)

        edge_rows = [
            (src, dst, rel, encoded(edge_details.get((src, dst, rel), {})))
            for src, dst, rel in sorted(edges)
            if src in nodes and dst in nodes
        ]
        _batched_insert(db, "INSERT INTO edge VALUES (?,?,?,?)", edge_rows)

        blocker_rows = [
            (
                b["blocker_id"],
                b["code"],
                b["severity"],
                b.get("target_node_id") if b.get("target_node_id") in nodes else None,
                b.get("acronym"),
                b.get("scope"),
                b["summary"],
                encoded(b.get("detail", {})),
            )
            for b in sorted(blockers, key=lambda x: x["blocker_id"])
        ]
        _batched_insert(db, "INSERT INTO blocker VALUES (?,?,?,?,?,?,?,?)", blocker_rows)

        scope_rows = [
            (
                s["scope"],
                s.get("root_id") if s.get("root_id") in input_roots else None,
                s["status"],
                s.get("corpus_id"),
                s.get("captured_at"),
                s.get("age_days"),
                int(s.get("artifact_count", 0)),
                int(s.get("field_count", 0)),
                int(s.get("exact_pin_refs", 0)),
                int(s.get("floating_refs", 0)),
                int(s.get("unpinned_refs", 0)),
                int(s.get("unresolvable_refs", 0)),
                int(s.get("invalid_refs", 0)),
                int(s.get("diagnostic_count", 0)),
                int(s.get("missing_body_count", 0)),
            )
            for _, s in sorted(usage_scopes.items())
        ]
        _batched_insert(db, "INSERT INTO usage_scope_summary VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", scope_rows)

        db.executescript(GRAPH_INDEXES_SQL)

        lg_digest = logical_graph_digest(db)
        meta_rows = [
            ("schema_version", str(GRAPH_SCHEMA_VERSION)),
            ("as_of", policy["asOf"]),
            ("policy_name", policy["policyName"]),
            ("policy_digest", policy_digest),
            ("policy_json", encoded(policy)),
            ("logical_digest", lg_digest),
            ("advisory_only", "true"),
            ("authorizes_deletion", "false"),
        ]
        db.executemany("INSERT INTO meta VALUES (?,?)", meta_rows)

        if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ValueError("Graph SQLite foreign_key_check failed")
        if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise ValueError("Graph SQLite integrity_check failed")
        db.commit()
    return lg_digest


def load_graph_model(graph_path: Path) -> dict[str, Any]:
    """Load an existing versioned graph.sqlite read-only into an in-memory model for explain/simulate."""
    with closing(open_ro_sqlite(graph_path)) as db:
        user_ver = db.execute("PRAGMA user_version").fetchone()[0]
        if user_ver != GRAPH_SCHEMA_VERSION:
            raise ValueError(f"Unsupported graph schema version: {user_ver} (expected {GRAPH_SCHEMA_VERSION})")
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("Graph SQLite failed quick_check")
        if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ValueError("Graph SQLite failed foreign_key_check")

        meta = {row["key"]: row["value"] for row in db.execute("SELECT key, value FROM meta")}
        actual_lg = logical_graph_digest(db)
        if meta.get("logical_digest") != actual_lg:
            raise ValueError("Graph logical_digest mismatch (possible tampering)")

        input_roots = {
            row["root_id"]: {
                "root_id": row["root_id"],
                "role": row["role"],
                "scope": row["scope"],
                "label": row["label"],
                "status": row["status"],
                "digest": row["digest"],
                "metadata": json.loads(row["metadata_json"]),
            }
            for row in db.execute("SELECT * FROM input_root ORDER BY root_id")
        }
        physical_files = {
            row["physical_id"]: {
                "physical_id": row["physical_id"],
                "size_bytes": row["size_bytes"],
                "file_sha256": row["file_sha256"],
                "nlink_observed": row["nlink_observed"],
                "nlink_stat": row["nlink_stat"],
                "is_symlink": row["is_symlink"],
                "is_missing": row["is_missing"],
                "status": row["status"],
            }
            for row in db.execute("SELECT * FROM physical_file ORDER BY physical_id")
        }
        nodes = {
            row["node_id"]: {
                "node_id": row["node_id"],
                "node_kind": row["node_kind"],
                "subtype": row["subtype"],
                "acronym": row["acronym"],
                "authority": row["authority"],
                "release_id": row["release_id"],
                "candidate_id": row["candidate_id"],
                "canonical_iri": row["canonical_iri"],
                "effective_time": row["effective_time"],
                "physical_id": row["physical_id"],
                "subject_scope": row["subject_scope"],
                "is_artifact": row["is_artifact"],
                "catalog_reachable": row["catalog_reachable"],
                "approval_protected": row["approval_protected"],
                "classification": row["classification"],
                "metadata": json.loads(row["metadata_json"]),
            }
            for row in db.execute("SELECT * FROM node ORDER BY node_id")
        }
        edges: set[tuple[str, str, str]] = set()
        edge_details: dict[tuple[str, str, str], dict[str, Any]] = {}
        for row in db.execute("SELECT src, dst, relation, detail_json FROM edge ORDER BY src, dst, relation"):
            key = (row["src"], row["dst"], row["relation"])
            edges.add(key)
            edge_details[key] = json.loads(row["detail_json"])

        blockers = [
            {
                "blocker_id": row["blocker_id"],
                "code": row["code"],
                "severity": row["severity"],
                "target_node_id": row["target_node_id"],
                "acronym": row["acronym"],
                "scope": row["scope"],
                "summary": row["summary"],
                "detail": json.loads(row["detail_json"]),
            }
            for row in db.execute("SELECT * FROM blocker ORDER BY blocker_id")
        ]
        usage_scopes = {
            row["scope"]: dict(row)
            for row in db.execute("SELECT * FROM usage_scope_summary ORDER BY scope")
        }
        return {
            "meta": meta,
            "policy": json.loads(meta["policy_json"]),
            "logicalDigest": actual_lg,
            "inputRoots": input_roots,
            "physicalFiles": physical_files,
            "nodes": nodes,
            "edges": edges,
            "edgeDetails": edge_details,
            "blockers": blockers,
            "usageScopes": usage_scopes,
        }


def strip_policy_derived_entities(model: dict[str, Any]) -> tuple[
    dict[str, dict[str, Any]],
    set[tuple[str, str, str]],
    dict[tuple[str, str, str], dict[str, Any]],
    list[dict[str, Any]],
    dict[str, dict[str, Any]],
]:
    """Strip policy-derived roots/blockers so a new reviewed policy can be simulated cleanly."""
    policy_root_subtypes = {
        "policy_history_depth",
        "policy_retention_window",
        "policy_staging_window",
        "policy_protection",
        "staging_in_progress",
    }
    drop_nodes: set[str] = set()
    for nid, ndata in model["nodes"].items():
        if ndata["node_kind"] == "retention_root":
            if ndata["subtype"] in policy_root_subtypes:
                drop_nodes.add(nid)
            elif ndata["subtype"] == "staging_approval" and ndata["metadata"].get("source") == "policy_or_cli_approval":
                drop_nodes.add(nid)
            elif ndata["subtype"] == "staging_selected" and ndata["metadata"].get("source") == "selected_candidate":
                drop_nodes.add(nid)
        elif ndata["node_kind"] == "blocker_root":
            drop_nodes.add(nid)

    base_nodes = {
        nid: {
            **ndata,
            "metadata": {
                k: v for k, v in ndata["metadata"].items()
                if k not in ("historyRank", "ageDaysAtAsOf", "hardBlockerCodes", "coverageBlocked",
                             "protectedByHardRoot", "retainedByPolicyRoot")
            },
        }
        for nid, ndata in model["nodes"].items()
        if nid not in drop_nodes
    }
    # Reset approval_protected derived solely from configured policy approvals (keep state.sqlite Ready approvals!)
    state_approved_cands = {
        dst for src, dst, rel in model["edges"]
        if rel == "approves_candidate" and src not in drop_nodes
    }
    for nid, ndata in base_nodes.items():
        if ndata["node_kind"] == "candidate":
            ndata["approval_protected"] = 1 if nid in state_approved_cands else 0

    base_edges = {e for e in model["edges"] if e[0] not in drop_nodes and e[1] not in drop_nodes}
    base_edge_details = {e: model["edgeDetails"][e] for e in base_edges if e in model["edgeDetails"]}

    policy_derived_blocker_prefixes = (
        "coverage:",
        "hard:missing_approved_candidate:",
        "hard:missing_selected_candidate:",
        "hard:conflicting_approval:",
        "hard:unmarked_pending:",
        "hard:undated_pending:",
        "hard:invalid_timestamp:",
    )
    base_blockers = [
        b for b in model["blockers"]
        if not any(b["blocker_id"].startswith(p) for p in policy_derived_blocker_prefixes)
    ]

    # Restore observed usage scopes (drop synthetic "missing" placeholders added by prior policy).
    base_usage_scopes: dict[str, dict[str, Any]] = {}
    for scope, info in model["usageScopes"].items():
        if info["status"] == "missing":
            continue
        cleaned = dict(info)
        if cleaned["status"] == "stale":
            cleaned["status"] = "partial" if (cleaned["diagnostic_count"] or cleaned["missing_body_count"]) else "complete"
        cleaned["age_days"] = None
        base_usage_scopes[scope] = cleaned

    return base_nodes, base_edges, base_edge_details, base_blockers, base_usage_scopes


def build_aggregate_report(
    *,
    policy: dict[str, Any],
    policy_digest: str,
    input_roots: dict[str, dict[str, Any]],
    physical_files: dict[str, dict[str, Any]],
    evaluated: dict[str, Any],
) -> dict[str, Any]:
    """Build deterministic privacy-safe aggregate JSON report (no sensitive identities or host paths)."""
    nodes = evaluated["nodes"]
    edges = evaluated["edges"]
    blockers = evaluated["blockers"]
    usage_scopes = evaluated["usageScopes"]
    scenarios = evaluated["scenarios"]

    kind_counts = Counter(n["node_kind"] for n in nodes.values())
    blocker_by_code = Counter(b["code"] for b in blockers)
    blocker_by_severity = Counter(b["severity"] for b in blockers)

    # Per-source compact aggregate summary (no raw file paths or template IDs).
    proj = scenarios["projectedCatalogPruning"]
    acct_by_node = {item["nodeId"]: item for item in proj["subjectAccounting"]}

    sources_agg: dict[str, dict[str, Any]] = {}
    for nid, ndata in sorted(nodes.items()):
        acr = ndata.get("acronym")
        if not acr:
            continue
        if ndata["node_kind"] not in ("source", "release", "candidate"):
            continue
        entry = sources_agg.setdefault(acr, {
            "acronym": acr,
            "authorities": set(),
            "canonicalIris": set(),
            "releaseCount": 0,
            "stagedCandidateCount": 0,
            "latestVersionId": None,
            "byClassification": Counter(),
            "uniqueBytes": 0,
            "reviewableMarginalBytes": 0,
            "blockerCodes": set(),
        })
        if ndata.get("authority"):
            entry["authorities"].add(ndata["authority"])
        if ndata.get("canonical_iri"):
            entry["canonicalIris"].add(ndata["canonical_iri"])
        if ndata["node_kind"] == "release":
            entry["releaseCount"] += 1
            if ndata["metadata"].get("isLatest"):
                entry["latestVersionId"] = ndata["release_id"]
            entry["byClassification"][ndata["classification"]] += 1
            if nid in acct_by_node:
                entry["uniqueBytes"] += acct_by_node[nid]["uniqueBytes"]
                entry["reviewableMarginalBytes"] += acct_by_node[nid]["marginalReclaimableBytes"]
            for bc in ndata["metadata"].get("hardBlockerCodes", ()):
                entry["blockerCodes"].add(bc)
        elif ndata["node_kind"] == "candidate":
            entry["stagedCandidateCount"] += 1
            entry["byClassification"][ndata["classification"]] += 1
            if nid in acct_by_node:
                entry["uniqueBytes"] += acct_by_node[nid]["uniqueBytes"]
                entry["reviewableMarginalBytes"] += acct_by_node[nid]["marginalReclaimableBytes"]
            for bc in ndata["metadata"].get("hardBlockerCodes", ()):
                entry["blockerCodes"].add(bc)

    for b in blockers:
        if b.get("acronym") and b["acronym"] in sources_agg:
            sources_agg[b["acronym"]]["blockerCodes"].add(b["code"])

    source_rows = []
    for acr, entry in sorted(sources_agg.items()):
        source_rows.append({
            "acronym": acr,
            "authorities": sorted(entry["authorities"]),
            "canonicalIris": sorted(entry["canonicalIris"]),
            "releaseCount": entry["releaseCount"],
            "stagedCandidateCount": entry["stagedCandidateCount"],
            "latestVersionId": entry["latestVersionId"],
            "byClassification": {cls: entry["byClassification"].get(cls, 0) for cls in CLASSIFICATIONS},
            "uniqueBytesSumBySubject": entry["uniqueBytes"],
            "reviewableMarginalBytes": entry["reviewableMarginalBytes"],
            "blockerCodes": sorted(entry["blockerCodes"]),
        })

    # Compact scenario views for the aggregate report (keep detailed per-subject accounting in graph/simulate).
    def compact_scenario(sc: dict[str, Any]) -> dict[str, Any]:
        return {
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
            "reviewableSubjects": [
                {
                    "nodeId": item["nodeId"],
                    "nodeKind": item["nodeKind"],
                    "acronym": item["acronym"],
                    "releaseId": item["releaseId"],
                    "candidateId": item["candidateId"],
                    "marginalReclaimableBytes": item["marginalReclaimableBytes"],
                    "sharedHeldBytes": item["sharedHeldBytes"],
                }
                for item in sc["subjectAccounting"]
                if item["classification"] == "reviewable_if_unreferenced"
            ],
        }

    return {
        "schemaVersion": MANIFEST_SCHEMA_VERSION,
        "advisoryOnly": True,
        "authorizesDeletion": False,
        "asOf": policy["asOf"],
        "policyName": policy["policyName"],
        "policyDigest": policy_digest,
        "scenarioMode": policy["scenarioMode"],
        "counts": {
            "inputRoots": len(input_roots),
            "sources": kind_counts.get("source", 0),
            "identities": kind_counts.get("identity", 0),
            "releases": kind_counts.get("release", 0),
            "ingestEvents": kind_counts.get("ingest_event", 0),
            "stagedCandidates": kind_counts.get("candidate", 0),
            "pendingWorkDirs": kind_counts.get("pending_work", 0),
            "logicalFileNodes": kind_counts.get("file", 0),
            "physicalFiles": len(physical_files),
            "retentionRoots": kind_counts.get("retention_root", 0),
            "edges": len(edges),
            "blockers": len(blockers),
        },
        "usageScopes": [
            {
                "scope": info["scope"],
                "status": info["status"],
                "corpusId": info["corpus_id"],
                "capturedAt": info["captured_at"],
                "ageDays": info["age_days"],
                "artifactCount": info["artifact_count"],
                "fieldCount": info["field_count"],
                "exactPinRefs": info["exact_pin_refs"],
                "floatingRefs": info["floating_refs"],
                "unpinnedRefs": info["unpinned_refs"],
                "unresolvableRefs": info["unresolvable_refs"],
                "invalidRefs": info["invalid_refs"],
                "diagnosticCount": info["diagnostic_count"],
                "missingBodyCount": info["missing_body_count"],
            }
            for _, info in sorted(usage_scopes.items())
        ],
        "blockers": {
            "total": len(blockers),
            "bySeverity": dict(sorted(blocker_by_severity.items())),
            "byCode": dict(sorted(blocker_by_code.items())),
            "items": [
                {
                    "blockerId": b["blocker_id"],
                    "code": b["code"],
                    "severity": b["severity"],
                    "targetNodeId": b["target_node_id"],
                    "acronym": b["acronym"],
                    "scope": b["scope"],
                    "summary": b["summary"],
                }
                for b in sorted(blockers, key=lambda x: x["blocker_id"])
            ],
        },
        "scenarios": {
            "stagedOnly": compact_scenario(scenarios["stagedOnly"]),
            "projectedCatalogPruning": compact_scenario(scenarios["projectedCatalogPruning"]),
        },
        "sources": source_rows,
    }


def publish_inventory(
    output_dir: Path,
    state: CollectionState,
    physical_files: dict[str, dict[str, Any]],
    evaluated: dict[str, Any],
    policy: dict[str, Any],
    policy_digest: str,
    *,
    input_paths: list[Path],
    input_files: list[Path] | None = None,
    _pre_commit_hook: Any = None,
) -> dict[str, Any]:
    """Atomically stage, verify, and publish graph.sqlite + report.json + manifest.json."""
    out_root = ensure_private_dir(output_dir)
    verify_output_disjoint_from_inputs(out_root, input_paths, input_files)

    report = build_aggregate_report(
        policy=policy,
        policy_digest=policy_digest,
        input_roots=state.input_roots,
        physical_files=physical_files,
        evaluated=evaluated,
    )

    with tempfile.TemporaryDirectory(dir=out_root, prefix=".stage-") as tmp_name:
        stage_dir = Path(tmp_name)
        os.chmod(stage_dir, 0o700)

        graph_stage = stage_dir / "graph.sqlite"
        lg_digest = write_graph_sqlite(
            graph_stage,
            input_roots=state.input_roots,
            physical_files=physical_files,
            nodes=evaluated["nodes"],
            edges=evaluated["edges"],
            edge_details=evaluated["edgeDetails"],
            blockers=evaluated["blockers"],
            usage_scopes=evaluated["usageScopes"],
            policy=policy,
            policy_digest=policy_digest,
        )

        report_stage = stage_dir / "report.json"
        report_stage.touch(mode=0o600)
        report_bytes = (json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
        report_stage.write_bytes(report_bytes)

        graph_sha = file_sha256(graph_stage)
        report_sha = sha256_bytes(report_bytes)

        # Verify all inputs remained completely untouched during collection & build!
        verify_inputs_unchanged(state)

        # Portable deterministic input manifest (NO host absolute paths, NO mtimeNs in inventoryId!).
        canonical_inputs = [
            {
                "key": rec["key"],
                "kind": rec["kind"],
                "sizeBytes": rec["sizeBytes"],
                "sha256": rec["sha256"],
            }
            for _, rec in sorted(state.input_records.items())
        ]
        input_digest = sha256_bytes(encoded(canonical_inputs).encode("utf-8"))
        tools = code_digests()

        id_material = {
            "schemaVersion": MANIFEST_SCHEMA_VERSION,
            "graphSchemaVersion": GRAPH_SCHEMA_VERSION,
            "policyDigest": policy_digest,
            "inputDigest": input_digest,
            "codeDigests": tools,
            "graphLogicalDigest": lg_digest,
            "reportDigest": report_sha,
        }
        inventory_id = sha256_bytes(encoded(id_material).encode("utf-8"))

        manifest = {
            "schemaVersion": MANIFEST_SCHEMA_VERSION,
            "graphSchemaVersion": GRAPH_SCHEMA_VERSION,
            "inventoryId": inventory_id,
            "advisoryOnly": True,
            "authorizesDeletion": False,
            "asOf": policy["asOf"],
            "policyDigest": policy_digest,
            "policy": policy,
            "codeDigests": tools,
            "inputDigest": input_digest,
            "inputs": canonical_inputs,
            "artifacts": {
                "graph.sqlite": {
                    "sha256": graph_sha,
                    "logicalDigest": lg_digest,
                    "sizeBytes": graph_stage.stat().st_size,
                },
                "report.json": {
                    "sha256": report_sha,
                    "sizeBytes": len(report_bytes),
                },
            },
        }
        manifest_stage = stage_dir / "manifest.json"
        manifest_stage.touch(mode=0o600)
        manifest_bytes = (json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
        manifest_stage.write_bytes(manifest_bytes)

        # Optional test hook for simulating interrupted publication before atomic directory publish.
        if _pre_commit_hook is not None:
            _pre_commit_hook(stage_dir)

        target_dir = out_root / inventory_id
        if target_dir.exists():
            # Verify existing identical generation matches logically and structurally!
            old_manifest = json.loads((target_dir / "manifest.json").read_text(encoding="utf-8"))
            old_report = json.loads((target_dir / "report.json").read_text(encoding="utf-8"))
            with closing(open_ro_sqlite(target_dir / "graph.sqlite")) as old_db:
                old_lg = logical_graph_digest(old_db)
            if (
                old_manifest.get("inventoryId") != inventory_id
                or old_report != report
                or old_lg != lg_digest
                or old_manifest.get("inputDigest") != input_digest
                or old_manifest.get("policyDigest") != policy_digest
            ):
                raise ValueError("Existing published inventory disagrees with recomputed results for identical inputs")
        else:
            # Publish immutable generation directory atomically.
            gen_stage = stage_dir / "published"
            gen_stage.mkdir(mode=0o700)
            os.replace(graph_stage, gen_stage / "graph.sqlite")
            os.replace(report_stage, gen_stage / "report.json")
            os.replace(manifest_stage, gen_stage / "manifest.json")
            os.replace(gen_stage, target_dir)

        # Atomically swap the active pointer symlink so open readers keep seeing their generation.
        pointer_tmp = stage_dir / "active.link"
        pointer_tmp.symlink_to(inventory_id)
        os.replace(pointer_tmp, out_root / "active")

    return {
        "inventoryId": inventory_id,
        "advisoryOnly": True,
        "authorizesDeletion": False,
        "asOf": policy["asOf"],
        "policyName": policy["policyName"],
        "policyDigest": policy_digest,
        "graphLogicalDigest": lg_digest,
        "reportDigest": report_sha,
        "counts": report["counts"],
        "blockers": {
            "total": report["blockers"]["total"],
            "bySeverity": report["blockers"]["bySeverity"],
            "byCode": report["blockers"]["byCode"],
        },
        "stagedOnly": {
            "totalUniqueBytes": report["scenarios"]["stagedOnly"]["totalUniqueBytes"],
            "physicalPartitionBytes": report["scenarios"]["stagedOnly"]["physicalPartitionBytes"],
            "budget": report["scenarios"]["stagedOnly"]["budget"],
        },
        "projectedCatalogPruning": {
            "totalUniqueBytes": report["scenarios"]["projectedCatalogPruning"]["totalUniqueBytes"],
            "deduplicatedSharedBytes": report["scenarios"]["projectedCatalogPruning"]["deduplicatedSharedBytes"],
            "physicalPartitionBytes": report["scenarios"]["projectedCatalogPruning"]["physicalPartitionBytes"],
            "budget": report["scenarios"]["projectedCatalogPruning"]["budget"],
        },
    }


def resolve_inventory_dir(path: Path) -> Path:
    """Resolve an inventory directory (either <output>/<id>, <output>/active, or <output>)."""
    p = Path(path)
    if (p / "active").is_symlink() and not (p / "manifest.json").exists():
        p = p / "active"
    if p.is_symlink():
        resolved = p.resolve(strict=True)
        if resolved.parent != p.parent.resolve(strict=True):
            raise ValueError("Inventory active symlink escapes its output directory")
        p = resolved
    if not p.is_dir() or not (p / "manifest.json").is_file():
        raise ValueError("Selected path is not a valid retention inventory directory")
    return p


EXPLAIN_RELATIONS = SURVIVAL_RELATIONS | frozenset({
    "follows_latest",
    "floating_source",
    "blocks",
    "coverage_blocks",
    "owns_source",
    "property_enrichment",
    "working_copy_of",
})


def write_simulation_plan(output_dir: Path, payload: dict[str, Any]) -> tuple[str, Path]:
    """Atomically write a digest-bound advisory simulation plan JSON under a private output dir."""
    out_root = ensure_private_dir(output_dir)
    body = {k: v for k, v in payload.items() if k != "simulationId"}
    body["advisoryOnly"] = True
    body["authorizesDeletion"] = False
    sim_id = sha256_bytes(encoded(body).encode("utf-8"))
    full = {"simulationId": sim_id, **body}
    raw_bytes = (json.dumps(full, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    target = out_root / f"plan-{sim_id}.json"
    with tempfile.TemporaryDirectory(dir=out_root, prefix=".sim-") as tmp_name:
        stage = Path(tmp_name) / "plan.json"
        stage.touch(mode=0o600)
        stage.write_bytes(raw_bytes)
        if target.exists() and file_sha256(target) != sha256_bytes(raw_bytes):
            raise ValueError("Existing simulation plan disagrees for identical inputs")
        os.replace(stage, target)
    return sim_id, target


def verify_inventory_dir(
    inventory_path: Path,
    *,
    policy_path: Path | None = None,
    plan_path: Path | None = None,
    live_state: CollectionState | None = None,
    check_code_digests: bool = True,
) -> dict[str, Any]:
    """Verify integrity (tamper detection) and optional freshness against live inputs & policy."""
    tamper_findings: list[str] = []
    stale_findings: list[str] = []

    inv_dir = resolve_inventory_dir(inventory_path)
    dir_st = os.lstat(inv_dir)
    if dir_st.st_uid != os.getuid() or (dir_st.st_mode & 0o077):
        tamper_findings.append("Inventory directory is not owner-only (0700)")

    for fname in ("manifest.json", "report.json", "graph.sqlite"):
        fp = inv_dir / fname
        if fp.is_symlink() or not fp.is_file():
            tamper_findings.append(f"Missing or symlinked artifact: {fname}")
        else:
            fst = os.lstat(fp)
            if fst.st_uid != os.getuid() or (fst.st_mode & 0o077):
                tamper_findings.append(f"Artifact {fname} is not owner-only (0600)")

    if tamper_findings:
        return {
            "status": "tampered",
            "ok": False,
            "advisoryOnly": True,
            "authorizesDeletion": False,
            "tamperFindings": tamper_findings,
            "staleFindings": stale_findings,
        }

    manifest_path = inv_dir / "manifest.json"
    report_path = inv_dir / "report.json"
    graph_path = inv_dir / "graph.sqlite"

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {
            "status": "tampered",
            "ok": False,
            "advisoryOnly": True,
            "authorizesDeletion": False,
            "tamperFindings": [f"Unreadable manifest.json: {exc}"],
            "staleFindings": [],
        }

    if manifest.get("schemaVersion") != MANIFEST_SCHEMA_VERSION:
        tamper_findings.append(f"Unsupported manifest schemaVersion: {manifest.get('schemaVersion')!r}")

    rec_inv_id = manifest.get("inventoryId")
    if inv_dir.name != rec_inv_id:
        tamper_findings.append("Inventory directory name does not match manifest inventoryId")

    # Verify policy self-digest inside manifest.
    if isinstance(manifest.get("policy"), dict):
        recomputed_pol = sha256_bytes(encoded(manifest["policy"]).encode("utf-8"))
        if recomputed_pol != manifest.get("policyDigest"):
            tamper_findings.append("Manifest policyDigest does not match embedded policy")
    else:
        tamper_findings.append("Manifest missing policy object")

    # Verify input list digest inside manifest.
    if isinstance(manifest.get("inputs"), list):
        recomputed_inp = sha256_bytes(encoded(manifest["inputs"]).encode("utf-8"))
        if recomputed_inp != manifest.get("inputDigest"):
            tamper_findings.append("Manifest inputDigest does not match embedded inputs")
    else:
        tamper_findings.append("Manifest missing inputs list")

    # Verify report.json bytes & JSON consistency.
    report_sha = file_sha256(report_path)
    artifacts = manifest.get("artifacts") or {}
    if report_sha != (artifacts.get("report.json") or {}).get("sha256"):
        tamper_findings.append("report.json SHA-256 mismatch against manifest")
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
        if report.get("policyDigest") != manifest.get("policyDigest"):
            tamper_findings.append("report.json policyDigest disagrees with manifest")
    except (OSError, ValueError) as exc:
        tamper_findings.append(f"Unreadable report.json: {exc}")
        report = None

    # Verify graph.sqlite bytes, SQLite integrity, foreign keys, and logical digest.
    graph_sha = file_sha256(graph_path)
    if graph_sha != (artifacts.get("graph.sqlite") or {}).get("sha256"):
        tamper_findings.append("graph.sqlite SHA-256 mismatch against manifest")

    actual_lg = None
    try:
        model = load_graph_model(graph_path)
        actual_lg = model["logicalDigest"]
        if actual_lg != (artifacts.get("graph.sqlite") or {}).get("logicalDigest"):
            tamper_findings.append("graph.sqlite logicalDigest disagrees with manifest")
        if model["meta"].get("policy_digest") != manifest.get("policyDigest"):
            tamper_findings.append("graph.sqlite meta policy_digest disagrees with manifest")
        if report is not None:
            if report["counts"]["physicalFiles"] != len(model["physicalFiles"]) or (
                report["counts"]["edges"] != len(model["edges"])
            ) or report["counts"]["blockers"] != len(model["blockers"]):
                tamper_findings.append("report.json counts disagree with graph.sqlite rows")
    except (sqlite3.Error, ValueError, OSError, KeyError) as exc:
        tamper_findings.append(f"graph.sqlite verification failed: {exc}")

    # Recompute inventoryId from manifest components.
    id_material = {
        "schemaVersion": manifest.get("schemaVersion"),
        "graphSchemaVersion": manifest.get("graphSchemaVersion"),
        "policyDigest": manifest.get("policyDigest"),
        "inputDigest": manifest.get("inputDigest"),
        "codeDigests": manifest.get("codeDigests"),
        "graphLogicalDigest": actual_lg or (artifacts.get("graph.sqlite") or {}).get("logicalDigest"),
        "reportDigest": report_sha,
    }
    if sha256_bytes(encoded(id_material).encode("utf-8")) != rec_inv_id:
        tamper_findings.append("Recomputed inventoryId does not match manifest inventoryId")

    if check_code_digests:
        current_code = code_digests()
        if manifest.get("codeDigests") != current_code:
            stale_findings.append("Retention tool source code digests changed since inventory")

    # Optional staleness check against reviewed policy file (applies to plan if given, else inventory).
    live_policy_digest: str | None = None
    if policy_path is not None:
        from cedar_retention_policy import load_policy  # local import to avoid cycle

        _, live_policy_digest = load_policy(policy_path)
        if plan_path is None and live_policy_digest != manifest.get("policyDigest"):
            stale_findings.append("Reviewed policy differs from the policy bound in manifest.json")

    # Optional verification of a saved advisory simulation plan against inventory, policy, and self-digest.
    plan_id: str | None = None
    if plan_path is not None:
        pp = Path(plan_path)
        if pp.is_symlink() or not pp.is_file():
            tamper_findings.append("Simulation plan path is missing or a symbolic link")
        else:
            pst = os.lstat(pp)
            if pst.st_uid != os.getuid() or (pst.st_mode & 0o077):
                tamper_findings.append("Simulation plan file is not owner-only (0600)")
            try:
                plan_obj = json.loads(pp.read_text(encoding="utf-8"))
                plan_id = plan_obj.get("simulationId")
                check_body = {k: v for k, v in plan_obj.items() if k != "simulationId"}
                if not isinstance(plan_id, str) or sha256_bytes(encoded(check_body).encode("utf-8")) != plan_id:
                    tamper_findings.append("Simulation plan self-digest mismatch (possible tampering)")
                if plan_obj.get("authorizesDeletion") is not False:
                    tamper_findings.append("Simulation plan violates advisory-only authorizesDeletion=false invariant")
                if plan_obj.get("inventoryId") != rec_inv_id:
                    stale_findings.append("Simulation plan is bound to a different inventoryId")
                if plan_obj.get("inventoryManifestDigest") != file_sha256(manifest_path):
                    stale_findings.append("Simulation plan inventoryManifestDigest differs from manifest.json")
                if live_policy_digest is not None and plan_obj.get("policyDigest") != live_policy_digest:
                    stale_findings.append("Reviewed policy differs from the policy bound in simulation plan")
            except (OSError, ValueError, TypeError) as exc:
                tamper_findings.append(f"Unreadable simulation plan JSON: {exc}")

    # Optional staleness check against live input roots.
    if live_state is not None:
        recorded_map = {item["key"]: item for item in (manifest.get("inputs") or [])}
        live_map = {
            rec["key"]: {
                "key": rec["key"],
                "kind": rec["kind"],
                "sizeBytes": rec["sizeBytes"],
                "sha256": rec["sha256"],
            }
            for _, rec in sorted(live_state.input_records.items())
        }
        removed = sorted(set(recorded_map) - set(live_map))
        added = sorted(set(live_map) - set(recorded_map))
        changed = sorted(k for k in (set(recorded_map) & set(live_map)) if recorded_map[k] != live_map[k])
        for key in removed:
            stale_findings.append(f"Tracked input removed: {key}")
        for key in added:
            stale_findings.append(f"New untracked input appeared: {key}")
        for key in changed:
            stale_findings.append(f"Tracked input changed: {key}")

    if tamper_findings:
        status = "tampered"
    elif stale_findings:
        status = "stale"
    else:
        status = "valid"

    return {
        "status": status,
        "ok": status == "valid",
        "inventoryId": rec_inv_id,
        "planId": plan_id,
        "asOf": manifest.get("asOf"),
        "policyDigest": manifest.get("policyDigest"),
        "advisoryOnly": True,
        "authorizesDeletion": False,
        "tamperFindings": tamper_findings,
        "staleFindings": stale_findings,
    }


def explain_target(
    inventory_path: Path,
    *,
    node_id: str | None = None,
    release: tuple[str, str] | None = None,
    candidate_id: str | None = None,
    file_query: str | None = None,
    acronym: str | None = None,
    override_policy: dict[str, Any] | None = None,
    max_depth: int = 32,
    max_paths: int = 25,
) -> dict[str, Any]:
    """Explain what keeps a release, candidate, file, or acronym alive, with cycle-safe compact paths."""
    inv_dir = resolve_inventory_dir(inventory_path)
    verdict = verify_inventory_dir(inv_dir, check_code_digests=False)
    if verdict["status"] == "tampered":
        raise ValueError("Inventory failed integrity check: " + "; ".join(verdict["tamperFindings"]))

    model = load_graph_model(inv_dir / "graph.sqlite")
    if override_policy is not None:
        base_nodes, base_edges, base_edge_details, base_blockers, base_usage = strip_policy_derived_entities(model)
        evaluated = evaluate_policy_on_model(
            base_nodes,
            base_edges,
            base_edge_details,
            model["physicalFiles"],
            base_blockers,
            base_usage,
            override_policy,
        )
        nodes = evaluated["nodes"]
        edges = evaluated["edges"]
        edge_details = evaluated["edgeDetails"]
        blockers = evaluated["blockers"]
        scenarios = evaluated["scenarios"]
        active_policy = override_policy
    else:
        nodes = model["nodes"]
        edges = model["edges"]
        edge_details = model["edgeDetails"]
        blockers = model["blockers"]
        active_policy = model["policy"]
        # Recompute scenario accounting cleanly from stored graph without mutating it.
        base_nodes, base_edges, base_edge_details, base_blockers, base_usage = strip_policy_derived_entities(model)
        evaluated = evaluate_policy_on_model(
            base_nodes,
            base_edges,
            base_edge_details,
            model["physicalFiles"],
            base_blockers,
            base_usage,
            active_policy,
        )
        scenarios = evaluated["scenarios"]

    # Resolve target node IDs.
    targets: list[str] = []
    if node_id:
        if node_id not in nodes:
            raise ValueError(f"Unknown node ID: {node_id}")
        targets = [node_id]
    elif release:
        acr, ver = release
        tid = f"release:{acr}@{ver}"
        if tid not in nodes:
            raise ValueError(f"Unknown catalog release: {acr}@{ver}")
        targets = [tid]
    elif candidate_id:
        tid = f"candidate:{candidate_id}"
        if tid not in nodes:
            raise ValueError(f"Unknown staged candidate ID: {candidate_id}")
        targets = [tid]
    elif file_query:
        if file_query in nodes:
            targets = [file_query]
        elif f"file:{file_query}" in nodes:
            targets = [f"file:{file_query}"]
        else:
            matches = sorted(
                nid for nid, n in nodes.items()
                if n["node_kind"] == "file" and (
                    n["metadata"].get("relPath") == file_query
                    or nid.endswith("/" + file_query)
                )
            )
            if not matches:
                raise ValueError(f"No tracked file matches: {file_query}")
            targets = matches
    elif acronym:
        targets = sorted(
            nid for nid, n in nodes.items()
            if n.get("acronym") == acronym and n["node_kind"] in ("release", "candidate", "pending_work")
        )
        if not targets:
            raise ValueError(f"No releases or staged candidates found for acronym: {acronym}")
    else:
        raise ValueError("Specify one of --node, --release, --candidate, --file, or --acronym")

    # Build reverse adjacency list strictly over causal retention & blocker relations (cycle-safe).
    rev_adj: dict[str, list[tuple[str, str]]] = defaultdict(list)
    fwd_adj: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for src, dst, rel in sorted(edges):
        if rel in EXPLAIN_RELATIONS:
            rev_adj[dst].append((src, rel))
        fwd_adj[src].append((dst, rel))

    acct_proj = {item["nodeId"]: item for item in scenarios["projectedCatalogPruning"]["subjectAccounting"]}
    acct_staged = {item["nodeId"]: item for item in scenarios["stagedOnly"]["subjectAccounting"]}
    phys_files = model["physicalFiles"]

    # Map physical_id -> all file nodes sharing it.
    phys_sharers: dict[str, list[str]] = defaultdict(list)
    for nid, n in sorted(nodes.items()):
        if n["node_kind"] == "file" and n.get("physical_id"):
            phys_sharers[n["physical_id"]].append(nid)

    explanations = [
        _explain_single(
            tid,
            nodes,
            rev_adj,
            fwd_adj,
            phys_files,
            phys_sharers,
            blockers,
            acct_proj,
            acct_staged,
            max_depth=max_depth,
            max_paths=max_paths,
        )
        for tid in targets
    ]

    return {
        "inventoryId": verdict["inventoryId"],
        "asOf": active_policy["asOf"],
        "policyName": active_policy["policyName"],
        "advisoryOnly": True,
        "authorizesDeletion": False,
        "count": len(explanations),
        "explanations": explanations,
    }


def _explain_single(
    target_id: str,
    nodes: dict[str, dict[str, Any]],
    rev_adj: dict[str, list[tuple[str, str]]],
    fwd_adj: dict[str, list[tuple[str, str]]],
    phys_files: dict[str, dict[str, Any]],
    phys_sharers: dict[str, list[str]],
    blockers: list[dict[str, Any]],
    acct_proj: dict[str, dict[str, Any]],
    acct_staged: dict[str, dict[str, Any]],
    *,
    max_depth: int,
    max_paths: int,
) -> dict[str, Any]:
    t = nodes[target_id]
    # Bounded BFS backwards from target_id to find compact acyclic reason paths to retention_roots & blocker_roots.
    reason_paths: list[dict[str, Any]] = []
    cycles_detected = 0
    seen_roots: set[tuple[str, str]] = set()
    # Queue stores (current_node, path_steps_reversed, visited_in_path)
    q: deque[tuple[str, list[dict[str, str]], frozenset[str]]] = deque([
        (target_id, [], frozenset({target_id}))
    ])
    # Also cap total expansions so adversarial dense cyclic graphs stay strictly bounded-memory.
    expansions = 0
    max_expansions = 10_000

    while q and len(reason_paths) < max_paths and expansions < max_expansions:
        cur, rev_steps, path_seen = q.popleft()
        expansions += 1
        if len(rev_steps) >= max_depth:
            continue
        for parent, rel in rev_adj.get(cur, ()):
            if parent in path_seen:
                cycles_detected += 1
                continue
            step = {"from": parent, "relation": rel, "to": cur}
            next_steps = rev_steps + [step]
            pnode = nodes[parent]
            if pnode["node_kind"] in ("retention_root", "blocker_root"):
                root_key = (parent, rel)
                if root_key not in seen_roots:
                    seen_roots.add(root_key)
                    forward_steps = list(reversed(next_steps))
                    if pnode["node_kind"] == "blocker_root":
                        category = "blocker"
                    elif pnode["metadata"].get("hardRoot"):
                        category = "protected"
                    elif pnode["metadata"].get("policyRoot"):
                        category = "policy_retained"
                    else:
                        category = "context"
                    reason_paths.append({
                        "category": category,
                        "rootId": parent,
                        "rootSubtype": pnode["subtype"],
                        "hops": len(forward_steps),
                        "steps": forward_steps,
                    })
                    if len(reason_paths) >= max_paths:
                        break
                # Continue walking past a catalog_tag if a floating usage root points to it!
                if pnode["subtype"] == "catalog_tag":
                    q.append((parent, next_steps, path_seen | {parent}))
            else:
                q.append((parent, next_steps, path_seen | {parent}))

    # Gather applicable blockers (direct on node, on source, on owned files, and global coverage blockers).
    owned_file_ids = {dst for dst, rel in fwd_adj.get(target_id, ()) if rel in ("has_file", "raw_provenance")}
    if t["node_kind"] == "file":
        owned_file_ids.add(target_id)
    applicable_blockers = []
    seen_b: set[str] = set()
    for b in blockers:
        applies = (
            b["target_node_id"] == target_id
            or (b["target_node_id"] in owned_file_ids)
            or (t["node_kind"] == "release" and t.get("acronym") and b["target_node_id"] == f"source:{t['acronym']}")
            or (b["severity"] == "coverage" and t["subject_scope"] in ("catalog", "shared"))
        )
        if applies and b["blocker_id"] not in seen_b:
            seen_b.add(b["blocker_id"])
            applicable_blockers.append({
                "blockerId": b["blocker_id"],
                "code": b["code"],
                "severity": b["severity"],
                "summary": b["summary"],
            })
            # Ensure global coverage blockers & owned-file blockers also appear as compact reason paths.
            bnode_id = f"blocker:{b['blocker_id']}"
            if len(reason_paths) < max_paths and not any(rp["rootId"] == bnode_id for rp in reason_paths):
                if b["severity"] == "coverage" and b["target_node_id"] is None:
                    reason_paths.append({
                        "category": "blocker",
                        "rootId": bnode_id,
                        "rootSubtype": b["code"],
                        "hops": 1,
                        "steps": [{"from": bnode_id, "relation": "coverage_blocks", "to": target_id}],
                    })
                elif b["target_node_id"] in owned_file_ids and b["target_node_id"] != target_id:
                    reason_paths.append({
                        "category": "blocker",
                        "rootId": bnode_id,
                        "rootSubtype": b["code"],
                        "hops": 2,
                        "steps": [
                            {"from": bnode_id, "relation": "blocks", "to": b["target_node_id"]},
                            {"from": b["target_node_id"], "relation": "owned_by", "to": target_id},
                        ],
                    })

    # Gather storage & shared physical-file info.
    file_details = []
    seen_phys: dict[str, int] = {}
    for fid in sorted(owned_file_ids):
        fn = nodes.get(fid)
        if not fn or fn["node_kind"] != "file":
            continue
        pid = fn.get("physical_id")
        pinfo = phys_files.get(pid) if pid else None
        if pid and pinfo and not pinfo["is_missing"]:
            seen_phys[pid] = pinfo["size_bytes"]
        file_details.append({
            "fileNodeId": fid,
            "subtype": fn["subtype"],
            "physicalId": pid,
            "sizeBytes": pinfo["size_bytes"] if pinfo else 0,
            "status": pinfo["status"] if pinfo else "unknown",
            "hardLinkObserved": pinfo["nlink_observed"] if pinfo else 0,
            "hardLinkStat": pinfo["nlink_stat"] if pinfo else 0,
            "sharedLogicalPaths": sorted(phys_sharers.get(pid, ())) if pid else [],
        })

    # Gather evidence impact: what roots/comparisons/receipts/pins/rollback depend on this target!
    evidence_deps = []
    for parent, rel in rev_adj.get(target_id, ()):
        pnode = nodes[parent]
        if pnode["node_kind"] == "retention_root":
            evidence_deps.append({
                "rootId": parent,
                "rootSubtype": pnode["subtype"],
                "relation": rel,
                "hardRoot": bool(pnode["metadata"].get("hardRoot")),
                "policyRoot": bool(pnode["metadata"].get("policyRoot")),
            })

    proj_acct = acct_proj.get(target_id)
    staged_acct = acct_staged.get(target_id)
    return {
        "target": {
            "nodeId": target_id,
            "nodeKind": t["node_kind"],
            "subtype": t["subtype"],
            "acronym": t.get("acronym"),
            "authority": t.get("authority"),
            "releaseId": t.get("release_id"),
            "candidateId": t.get("candidate_id"),
            "canonicalIri": t.get("canonical_iri"),
            "effectiveTime": t.get("effective_time"),
            "subjectScope": t["subject_scope"],
        },
        "classification": t["classification"],
        "stagedOnlyClassification": staged_acct["classification"] if staged_acct else t["classification"],
        "catalogReachable": bool(t.get("catalog_reachable")),
        "approvalProtected": bool(t.get("approval_protected")),
        "overridableByBudget": False if t["classification"] in ("protected", "blocked_unknown") else (
            not bool(t["metadata"].get("coverageBlocked"))
        ),
        "storage": {
            "uniqueBytes": sum(seen_phys.values()),
            "marginalReclaimableBytes": proj_acct["marginalReclaimableBytes"] if proj_acct else 0,
            "stagedOnlyMarginalReclaimableBytes": staged_acct["marginalReclaimableBytes"] if staged_acct else 0,
            "sharedHeldBytes": proj_acct["sharedHeldBytes"] if proj_acct else 0,
            "files": file_details,
        },
        "reasonPaths": reason_paths,
        "blockers": applicable_blockers,
        "evidenceDependencies": evidence_deps,
        "cyclesDetected": cycles_detected,
    }


def format_explanation_text(payload: dict[str, Any]) -> str:
    """Render a concise human-readable explanation path (safe for console, no raw host paths)."""
    lines = [
        f"Inventory: {payload['inventoryId']} (asOf={payload['asOf']}, policy={payload['policyName']})",
        "Advisory only: does NOT authorize deletion.",
    ]
    for item in payload["explanations"]:
        tgt = item["target"]
        id_parts = [f"kind={tgt['nodeKind']}"]
        if tgt["acronym"]:
            id_parts.append(f"acronym={tgt['acronym']}")
        if tgt["authority"]:
            id_parts.append(f"authority={tgt['authority']}")
        if tgt["releaseId"]:
            id_parts.append(f"releaseId={tgt['releaseId']}")
        if tgt["candidateId"]:
            id_parts.append(f"candidateId={tgt['candidateId']}")
        lines.append("")
        lines.append(f"Target: {tgt['nodeId']} ({', '.join(id_parts)})")
        lines.append(
            f"  Classification: {item['classification']} "
            f"(stagedOnly={item['stagedOnlyClassification']}, "
            f"catalogReachable={str(item['catalogReachable']).lower()}, "
            f"approvalProtected={str(item['approvalProtected']).lower()}, "
            f"subjectScope={tgt['subjectScope']})"
        )
        st = item["storage"]
        lines.append(
            f"  Storage: {len(st['files'])} file(s), {st['uniqueBytes']:,} unique bytes "
            f"(marginalReclaimable={st['marginalReclaimableBytes']:,} B, "
            f"sharedHeld={st['sharedHeldBytes']:,} B)"
        )
        if item["reasonPaths"]:
            lines.append(f"  Reason paths ({len(item['reasonPaths'])}):")
            for idx, rp in enumerate(item["reasonPaths"], start=1):
                chain = rp["steps"][0]["from"]
                for step in rp["steps"]:
                    chain += f" --{step['relation']}--> {step['to']}"
                lines.append(f"    {idx}. [{rp['category']}] {chain}")
        else:
            lines.append("  Reason paths: none (no active retention or policy root)")
        if item["blockers"]:
            lines.append(f"  Blockers ({len(item['blockers'])}):")
            for b in item["blockers"]:
                lines.append(f"    - [{b['severity']}:{b['code']}] {b['summary']}")
        else:
            lines.append("  Blockers: none")
        if item["cyclesDetected"]:
            lines.append(f"  Cycles safely broken during traversal: {item['cyclesDetected']}")
    return "\n".join(lines)
