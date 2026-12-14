#!/usr/bin/env python3
"""Deterministic synthetic CEDAR store fixtures for release-retention testing and scale trials.

Constructs real CatalogStore, SearchIndexStore, RefreshState, RefreshCandidate, cedar_usage_index,
cedar_staged_impact, and cedar_research_replay SQLite/JSON structures purely offline using synthetic
data. Never accesses real CEDAR checkouts or live services.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from cedar_retention_collect import file_sha256  # noqa: E402
from cedar_retention_policy import encoded, sha256_bytes  # noqa: E402
import cedar_usage_index as usage_index  # noqa: E402

CATALOG_SCHEMA_SQL = """
PRAGMA foreign_keys = ON;
CREATE TABLE ontology (
    iri TEXT PRIMARY KEY,
    name TEXT NOT NULL
);
CREATE TABLE ontology_source (
    acronym TEXT PRIMARY KEY,
    iri TEXT REFERENCES ontology(iri),
    name TEXT NOT NULL,
    source_iri TEXT,
    default_format TEXT,
    raw_namespace TEXT,
    kind TEXT NOT NULL DEFAULT 'ontology'
);
CREATE TABLE snapshot (
    version_id TEXT NOT NULL,
    acronym TEXT NOT NULL REFERENCES ontology_source(acronym),
    declared_version TEXT,
    released_at TEXT,
    ingested_at TEXT NOT NULL,
    format TEXT NOT NULL,
    hierarchy_status TEXT NOT NULL,
    class_count INTEGER,
    edge_count INTEGER,
    file_path TEXT NOT NULL,
    file_hash TEXT NOT NULL,
    license_tier TEXT NOT NULL,
    backend TEXT DEFAULT 'bioportal',
    submission_id INTEGER,
    source_date TEXT,
    PRIMARY KEY (version_id, acronym)
);
CREATE TABLE version_tag (
    acronym TEXT NOT NULL REFERENCES ontology_source(acronym),
    tag TEXT NOT NULL,
    version_id TEXT NOT NULL,
    PRIMARY KEY (acronym, tag),
    FOREIGN KEY (version_id, acronym) REFERENCES snapshot(version_id, acronym)
);
CREATE TABLE ingest_event (
    id TEXT PRIMARY KEY NOT NULL,
    acronym TEXT NOT NULL,
    version_id TEXT,
    kind TEXT NOT NULL CHECK(kind IN ('ingest', 'reextract', 'legacy')),
    status TEXT NOT NULL CHECK(status IN ('succeeded', 'failed', 'unknown')),
    backend TEXT,
    submission_id INTEGER,
    declared_version TEXT,
    released_at TEXT,
    source_date TEXT,
    started_at TEXT,
    retrieved_at TEXT,
    completed_at TEXT,
    raw_file_path TEXT,
    raw_file_hash TEXT,
    error_type TEXT
);
CREATE TABLE snapshot_identity (
    acronym TEXT NOT NULL,
    version_id TEXT NOT NULL,
    name TEXT NOT NULL,
    iri TEXT,
    raw_namespace TEXT,
    PRIMARY KEY (acronym, version_id),
    FOREIGN KEY (version_id, acronym) REFERENCES snapshot(version_id, acronym)
);
CREATE TABLE snapshot_property_enrichment (
    acronym TEXT NOT NULL,
    old_version TEXT NOT NULL,
    new_version TEXT NOT NULL,
    PRIMARY KEY (acronym, old_version)
);
"""

SNAPSHOT_SCHEMA_SQL = """
CREATE TABLE concept (
    id INTEGER PRIMARY KEY,
    iri TEXT NOT NULL UNIQUE,
    pref_label TEXT,
    obsolete INTEGER NOT NULL DEFAULT 0,
    replaced_by TEXT
);
CREATE TABLE edge (
    child_id INTEGER NOT NULL,
    parent_id INTEGER NOT NULL,
    source_pred TEXT
);
CREATE TABLE meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

SEARCH_INDEX_SCHEMA_SQL = """
CREATE TABLE indexed_snapshot (
    acronym TEXT PRIMARY KEY,
    version_id TEXT NOT NULL,
    term_count INTEGER NOT NULL,
    indexed_at TEXT NOT NULL
);
"""


def det_hash(label: str) -> str:
    return sha256_bytes(label.encode("utf-8"))


def write_snapshot_sqlite(path: Path, concepts: list[tuple[str, str]], *, mtime_iso: str | None = None) -> str:
    """Create a deterministic valid terminology snapshot SQLite file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA journal_mode = DELETE")
        db.executescript(SNAPSHOT_SCHEMA_SQL)
        for idx, (iri, label) in enumerate(concepts, start=1):
            db.execute("INSERT INTO concept VALUES (?, ?, ?, 0, NULL)", (idx, iri, label))
        db.execute("INSERT INTO meta VALUES ('synthetic', '1')")
        db.commit()
    if mtime_iso:
        set_mtime_iso(path, mtime_iso)
    return file_sha256(path)


def write_gzip_raw(path: Path, payload: bytes, *, mtime_iso: str | None = None) -> str:
    """Write a deterministic gzip archive (mtime=0 in gzip header) and return uncompressed SHA-256."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as fh:
        with gzip.GzipFile(filename="", mode="wb", fileobj=fh, mtime=0) as gz:
            gz.write(payload)
    if mtime_iso:
        set_mtime_iso(path, mtime_iso)
    return sha256_bytes(payload)


def set_mtime_iso(path: Path, iso_utc: str) -> None:
    ts = datetime.fromisoformat(iso_utc.replace("Z", "+00:00")).timestamp()
    os.utime(path, (ts, ts))


def build_usage_inventory(
    dest_dir: Path,
    scope: str,
    templates: dict[str, dict[str, Any]],
    *,
    captured_at: str,
    inject_diagnostic: bool = False,
) -> Path:
    """Build a genuine cedar_usage_index.py SQLite inventory with deterministic capture time."""
    drafts = dest_dir / f"drafts-{scope}"
    drafts.mkdir(parents=True, exist_ok=True)
    for fname, body in sorted(templates.items()):
        (drafts / fname).write_text(encoded(body), encoding="utf-8")
    if inject_diagnostic:
        (drafts / "malformed.json").write_text("{broken-json", encoding="utf-8")
    out = dest_dir / f"usage-{scope}"
    usage_index.build(out, scope, folder=drafts)
    active = (out / "active.sqlite").resolve()
    # Set deterministic captured_at (corpus.created does not participate in corpus.id or logicalDigest).
    with closing(sqlite3.connect(active)) as db:
        db.execute("UPDATE corpus SET created = ?", (captured_at,))
        db.commit()
    set_mtime_iso(active, captured_at)
    return active


def build_staged_candidate(
    candidates_dir: Path,
    *,
    acronym: str,
    base_version: str,
    candidate_version: str,
    backend: str,
    submission_id: int,
    raw_bytes: bytes,
    concepts: list[tuple[str, str]],
    ingested_at: str,
    canonical_iri: str,
) -> dict[str, Any]:
    """Create a real RefreshCandidate-shaped <64-hex> staging directory with verified fingerprint."""
    tmp = candidates_dir / f".build-{acronym}-{candidate_version[:8]}"
    tmp.mkdir(parents=True, exist_ok=True)
    raw_hash = sha256_bytes(raw_bytes)
    raw_rel = f"snapshots/{acronym}/raw/{raw_hash}.gz"
    snap_rel = f"snapshots/{acronym}/{candidate_version}.sqlite"
    write_gzip_raw(tmp / raw_rel, raw_bytes, mtime_iso=ingested_at)
    snap_sha = write_snapshot_sqlite(tmp / snap_rel, concepts, mtime_iso=ingested_at)
    raw_disk_sha = file_sha256(tmp / raw_rel)

    cat_path = tmp / "catalog.sqlite"
    with closing(sqlite3.connect(cat_path)) as db:
        db.execute("PRAGMA journal_mode = DELETE")
        db.executescript(CATALOG_SCHEMA_SQL)
        db.execute("INSERT INTO ontology VALUES (?, ?)", (canonical_iri, acronym))
        db.execute(
            "INSERT INTO ontology_source VALUES (?, ?, ?, NULL, 'OWL', ?, 'ontology')",
            (acronym, canonical_iri, acronym, f"http://example.org/{acronym.lower()}/"),
        )
        db.execute(
            """INSERT INTO snapshot VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                candidate_version, acronym, "2026-11-28", ingested_at, ingested_at,
                "OWL", "subsumption", len(concepts), 0, snap_rel, raw_hash,
                "public", backend, submission_id, "2026-11-28",
            ),
        )
        db.execute("INSERT INTO version_tag VALUES (?, 'latest', ?)", (acronym, candidate_version))
        db.execute(
            """INSERT INTO ingest_event VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                f"ev-stage-{acronym}-{candidate_version[:8]}", acronym, candidate_version,
                "ingest", "succeeded", backend, submission_id, "2026-11-28",
                ingested_at, "2026-11-28", ingested_at, ingested_at, ingested_at,
                raw_rel, raw_hash, None,
            ),
        )
        db.commit()
    set_mtime_iso(cat_path, ingested_at)
    cat_sha = file_sha256(cat_path)
    fp = sha256_bytes("\n".join([acronym, base_version, cat_sha, snap_sha, raw_disk_sha]).encode("utf-8"))
    final_dir = candidates_dir / fp
    tmp.rename(final_dir)
    set_mtime_iso(final_dir, ingested_at)
    return {
        "fingerprint": fp,
        "dir": final_dir,
        "acronym": acronym,
        "version": candidate_version,
        "baseVersion": base_version,
        "catalogSha": cat_sha,
        "sqliteSha": snap_sha,
        "rawSha": raw_disk_sha,
        "rawHash": raw_hash,
        "submission": submission_id,
    }


def write_comparison_run(
    runs_dir: Path,
    *,
    acronym: str,
    before: dict[str, str],
    after: dict[str, str],
    snapshots: list[dict[str, Any]],
    scope: str = "prod-templates",
    corpus: str = "a" * 64,
    policy: str = "DESCENDANTS",
    staged_candidate: dict[str, Any] | None = None,
) -> tuple[str, Path]:
    """Create a digest-verified cedar_research_replay.py run directory."""
    manifest: dict[str, Any] = {
        "corpus": corpus,
        "input": {"scope": scope},
        "inventory": {"status": "complete", "logicalDigest": "b" * 64},
        "acronym": acronym,
        "kind": "template",
        "before": before,
        "after": after,
        "policy": policy,
        "snapshots": snapshots,
        "evaluator": "c" * 64,
        "runner": "d" * 64,
        "scenario": "simulate unpinned and floating sources, preserve declared releases",
    }
    if staged_candidate is not None:
        manifest["stagedCandidate"] = staged_candidate
    run_id = sha256_bytes(encoded(manifest).encode("utf-8"))
    run_dir = runs_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    fields_file = run_dir / "fields.jsonl"
    evals_file = run_dir / "evaluations.jsonl"
    fields_file.write_text('{"field":1,"change":"unchanged"}\n', encoding="utf-8")
    evals_file.write_text('{"fingerprint":"fp1","difference":{"status":"complete"}}\n', encoding="utf-8")
    report = {
        "run": run_id,
        "manifest": manifest,
        "results": {
            "fields.jsonl": file_sha256(fields_file),
            "evaluations.jsonl": file_sha256(evals_file),
        },
        "summary": {"definitions": 1, "fields": 1, "byChange": {"unchanged": 1}, "complete": True},
    }
    manifest_file = run_dir / "manifest.json"
    manifest_file.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return run_id, manifest_file


def write_staged_receipt(
    queue_dir: Path,
    *,
    acronym: str,
    source_dict: dict[str, Any],
    baseline_snap: dict[str, Any],
    candidate_info: dict[str, Any],
    run_id: str,
    run_manifest_path: Path,
    status: str = "Review",
) -> tuple[str, Path]:
    """Create a digest-verified cedar_staged_impact.py <64hex>.json receipt."""
    binding = {
        "acronym": acronym,
        "status": status,
        "reason": "Removed identifiers",
        "source": source_dict,
        "baseline": baseline_snap,
        "candidate": {
            "fingerprint": candidate_info["fingerprint"],
            "catalog": candidate_info["catalogSha"],
            "sqlite": candidate_info["sqliteSha"],
            "raw": candidate_info["rawSha"],
            "version": candidate_info["version"],
            "upstream": str(candidate_info["submission"]),
        },
        "validationRevision": 1,
    }
    receipt = {
        "advisory": True,
        "analyzer": "e" * 64,
        "binding": binding,
        "reportDigest": file_sha256(run_manifest_path),
        "summary": {"run": run_id, "definitions": 1, "fields": 1, "observations": "not measured"},
    }
    receipt_id = sha256_bytes(encoded(receipt).encode("utf-8"))
    rcpt_path = queue_dir / f"{receipt_id}.json"
    rcpt_path.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return receipt_id, rcpt_path


def build_production_shaped_fixture(root: Path) -> dict[str, Any]:
    """Build a complete production-shaped synthetic CEDAR terminology + research ecosystem.

    Includes:
      - Historical releases across multiple authorities (bioportal, obofoundry, epa) & kinds
      - Shared raw archive across re-extracted snapshots (DOID)
      - Hard-linked shared snapshot across two ontologies (INCENTIVE + INCENTIVE-VARS)
      - Separate identical-bytes copy (distinct inode) for double-count verification
      - Multiple usage scopes (prod-templates, prod-elements) with synthetic sensitive IDs
      - Rare explicit pin on an old historical release (DOID@v_rare_pin)
      - Moving latest / floating & unpinned references (UBERON)
      - Fixed companion in a historical comparison run (CL@v_companion)
      - Rollback catalog in backups/ protecting an old release (BTO@v_rollback) + orphan file
      - Pending approval candidate (OBI) in Ready state (validationRevision=1)
      - Superseded candidate still referenced by a queue receipt (HRAVS)
      - Unreferenced old superseded candidate (HRAVS) -> reviewable in stagedOnly
      - Working copy (.expanded) with original present -> reviewable in stagedOnly
      - Conflicting identity on reused acronym (RO: partial snapshot_identity + multi-backend)
      - Search index matching latest releases
    """
    store = root / "store"
    store.mkdir(parents=True, exist_ok=True)
    catalog_path = store / "catalog.sqlite"
    snaps_root = store / "snapshots"
    backups_dir = store / "backups"
    backups_dir.mkdir(parents=True, exist_ok=True)
    index_path = store / "search-index.sqlite"
    refresh_dir = store / "catalog.sqlite.refresh"
    cand_root = refresh_dir / "candidates"
    cand_root.mkdir(parents=True, exist_ok=True)
    queue_dir = root / "queue"
    (queue_dir / "runs").mkdir(parents=True, exist_ok=True)
    evidence_dir = root / "evidence"
    (evidence_dir / "runs").mkdir(parents=True, exist_ok=True)
    usage_root = root / "usage"
    usage_root.mkdir(parents=True, exist_ok=True)

    # Deterministic version IDs (64-hex)
    ids: dict[str, str] = {
        "doid_v1_rare": det_hash("DOID:v1:rare-pin"),
        "doid_v2_old_shared_raw": det_hash("DOID:v2:old-reextract"),
        "doid_v3_policy": det_hash("DOID:v3:policy-window"),
        "doid_v4_latest": det_hash("DOID:v4:latest"),
        "uberon_v1_reviewable": det_hash("UBERON:v1:old-unpinned"),
        "uberon_v2_policy": det_hash("UBERON:v2:depth2"),
        "uberon_v3_latest": det_hash("UBERON:v3:latest"),
        "cl_v1_companion": det_hash("CL:v1:fixed-companion"),
        "cl_v2_latest": det_hash("CL:v2:latest"),
        "bto_v1_rollback": det_hash("BTO:v1:rollback-target"),
        "bto_v2_latest": det_hash("BTO:v2:latest"),
        "obi_v1_latest": det_hash("OBI:v1:latest"),
        "obi_v2_cand": det_hash("OBI:v2:ready-candidate"),
        "hravs_v1_old": det_hash("HRAVS:v1:old-base"),
        "hravs_v2_latest": det_hash("HRAVS:v2:latest"),
        "hravs_cand_superseded_ver": det_hash("HRAVS:cand:superseded-receipt"),
        "hravs_cand_unreferenced_ver": det_hash("HRAVS:cand:unreferenced"),
        "incentive_shared_ver": det_hash("INCENTIVE:shared-content"),
        "incentive_vars_latest": det_hash("INCENTIVE-VARS:v2:latest"),
        "cedarvs_v1_protected_src": det_hash("CEDARVS:v1:old-protected-source"),
        "cedarvs_v2_latest": det_hash("CEDARVS:v2:latest"),
        "ro_v1_conflict": det_hash("RO:v1:old-provider"),
        "ro_v2_latest_conflict": det_hash("RO:v2:new-provider"),
    }

    with closing(sqlite3.connect(catalog_path)) as db:
        db.execute("PRAGMA journal_mode = DELETE")
        db.executescript(CATALOG_SCHEMA_SQL)

        sources = [
            ("DOID", "http://purl.obolibrary.org/obo/doid", "Disease Ontology", "http://purl.obolibrary.org/obo/DOID_", "ontology"),
            ("UBERON", "http://purl.obolibrary.org/obo/uberon", "Uberon", "http://purl.obolibrary.org/obo/UBERON_", "ontology"),
            ("CL", "http://purl.obolibrary.org/obo/cl", "Cell Ontology", "http://purl.obolibrary.org/obo/CL_", "ontology"),
            ("BTO", "http://purl.obolibrary.org/obo/bto", "BRENDA Tissue", "http://purl.obolibrary.org/obo/BTO_", "ontology"),
            ("OBI", "http://purl.obolibrary.org/obo/obi", "OBI", "http://purl.obolibrary.org/obo/OBI_", "ontology"),
            ("HRAVS", "https://purl.humanatlas.io/vocab/hravs", "HRAVS", "https://purl.humanatlas.io/vocab/hravs#", "ontology"),
            ("INCENTIVE", "http://example.org/incentive", "Incentive", "http://example.org/inc/", "ontology"),
            ("INCENTIVE-VARS", "http://example.org/incentive-vars", "Incentive Vars", "http://example.org/incv/", "ontology"),
            ("CEDARVS", "http://example.org/cedarvs", "CEDAR Value Sets", "http://example.org/cedarvs/", "value_set_collection"),
            ("RO", "http://example.org/radiomics", "Radiomics Ontology", "http://example.org/ro/", "ontology"),
        ]
        for acr, iri, name, ns, kind in sources:
            db.execute("INSERT OR IGNORE INTO ontology VALUES (?, ?)", (iri, name))
            db.execute(
                "INSERT INTO ontology_source VALUES (?, ?, ?, NULL, 'OWL', ?, ?)",
                (acr, iri, name, ns, kind),
            )

        snap_files: dict[tuple[str, str], dict[str, Any]] = {}

        def add_snap(
            acr: str,
            ver: str,
            *,
            declared: str,
            released: str,
            ingested: str,
            backend: str = "bioportal",
            sub_id: int = 1,
            raw_bytes: bytes | None = None,
            shared_raw_rel: str | None = None,
            shared_raw_hash: str | None = None,
            custom_filename: str | None = None,
            hardlink_from: Path | None = None,
            concepts: list[tuple[str, str]] | None = None,
            is_latest: bool = False,
            extra_tags: tuple[str, ...] = (),
        ) -> dict[str, Any]:
            fname = custom_filename or f"{ver}.sqlite"
            rel_path = f"snapshots/{acr}/{fname}"
            abs_path = store / rel_path
            abs_path.parent.mkdir(parents=True, exist_ok=True)
            if hardlink_from is not None:
                os.link(hardlink_from, abs_path)
                sqlite_sha = file_sha256(abs_path)
            else:
                clist = concepts or [(f"http://example.org/{acr}/{ver[:8]}_{i}", f"{acr} term {i}") for i in range(1, 5)]
                sqlite_sha = write_snapshot_sqlite(abs_path, clist, mtime_iso=ingested)

            if shared_raw_rel is not None and shared_raw_hash is not None:
                r_rel = shared_raw_rel
                r_hash = shared_raw_hash
            else:
                rbytes = raw_bytes if raw_bytes is not None else f"raw:{acr}:{ver}".encode("utf-8")
                r_hash = sha256_bytes(rbytes)
                r_rel = f"snapshots/{acr}/raw/{r_hash}.gz"
                if not (store / r_rel).exists():
                    write_gzip_raw(store / r_rel, rbytes, mtime_iso=ingested)

            db.execute(
                "INSERT INTO snapshot VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    ver, acr, declared, released, ingested, "OWL", "subsumption",
                    4, 0, rel_path, r_hash, "public", backend, sub_id, released[:10],
                ),
            )
            db.execute(
                "INSERT INTO ingest_event VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    f"ev-{acr}-{ver[:10]}-{sub_id}", acr, ver, "ingest", "succeeded",
                    backend, sub_id, declared, released, released[:10],
                    ingested, ingested, ingested, r_rel, r_hash, None,
                ),
            )
            if is_latest:
                db.execute("INSERT INTO version_tag VALUES (?, 'latest', ?)", (acr, ver))
            for tag in extra_tags:
                db.execute("INSERT INTO version_tag VALUES (?, ?, ?)", (acr, tag, ver))

            info = {
                "acronym": acr,
                "version": ver,
                "sqlite": sqlite_sha,
                "source": r_hash,
                "submission": sub_id,
                "released": released,
                "abs_path": abs_path,
                "rel_path": rel_path,
                "raw_rel": r_rel,
            }
            snap_files[(acr, ver)] = info
            return info

        # 1. DOID: rare pin (old) + re-extracted shared raw archive + policy-retained + latest (with legacy filename!)
        shared_doid_raw = b"shared-doid-ontology-release-bytes-2025" * 40
        shared_doid_hash = sha256_bytes(shared_doid_raw)
        shared_doid_rel = f"snapshots/DOID/raw/{shared_doid_hash}.gz"
        write_gzip_raw(store / shared_doid_rel, shared_doid_raw, mtime_iso="2025-10-01T00:00:00Z")
        # Also drop a working copy beside the shared DOID raw archive (older than grace -> reviewable in stagedOnly!)
        doid_wc = store / (shared_doid_rel + ".expanded")
        doid_wc.write_bytes(b"expanded-doid-working-copy" * 200)
        set_mtime_iso(doid_wc, "2026-10-01T00:00:00Z")

        add_snap("DOID", ids["doid_v1_rare"], declared="2025-01-15", released="2025-01-15T00:00:00Z",
                 ingested="2025-01-16T00:00:00Z", sub_id=10, custom_filename="legacy-doid-2025.sqlite")
        # v2_old_shared_raw (superseded extraction) and v3_policy (newer extraction) SHARE shared_doid_raw!
        add_snap("DOID", ids["doid_v2_old_shared_raw"], declared="2025-10-01", released="2025-10-01T00:00:00Z",
                 ingested="2025-10-02T00:00:00Z", sub_id=11,
                 shared_raw_rel=shared_doid_rel, shared_raw_hash=shared_doid_hash)
        add_snap("DOID", ids["doid_v3_policy"], declared="2025-10-01", released="2026-08-15T00:00:00Z",
                 ingested="2026-08-16T00:00:00Z", sub_id=12,
                 shared_raw_rel=shared_doid_rel, shared_raw_hash=shared_doid_hash)
        add_snap("DOID", ids["doid_v4_latest"], declared="2026-11-20", released="2026-11-20T00:00:00Z",
                 ingested="2026-11-21T00:00:00Z", sub_id=13, is_latest=True)
        # Property enrichment lineage DOID v3 -> v2
        db.execute("INSERT INTO snapshot_property_enrichment VALUES ('DOID', ?, ?)",
                   (ids["doid_v2_old_shared_raw"], ids["doid_v3_policy"]))

        # 2. UBERON: v1 old unpinned (reviewable!), v2 policy_retained (depth=2), v3 latest (floating refs)
        add_snap("UBERON", ids["uberon_v1_reviewable"], declared="2025-02-01", released="2025-02-01T00:00:00Z",
                 ingested="2025-02-02T00:00:00Z", sub_id=20)
        add_snap("UBERON", ids["uberon_v2_policy"], declared="2026-10-10", released="2026-10-10T00:00:00Z",
                 ingested="2026-10-11T00:00:00Z", sub_id=21)
        add_snap("UBERON", ids["uberon_v3_latest"], declared="2026-11-15", released="2026-11-15T00:00:00Z",
                 ingested="2026-11-16T00:00:00Z", sub_id=22, is_latest=True)

        # 3. CL: v1 old protected as fixed companion in saved comparison run + v2 latest
        cl_v1 = add_snap("CL", ids["cl_v1_companion"], declared="2025-03-01", released="2025-03-01T00:00:00Z",
                         ingested="2025-03-02T00:00:00Z", sub_id=30, backend="obofoundry")
        add_snap("CL", ids["cl_v2_latest"], declared="2026-11-10", released="2026-11-10T00:00:00Z",
                 ingested="2026-11-11T00:00:00Z", sub_id=31, backend="obofoundry", is_latest=True)

        # 4. BTO: v1 old protected ONLY by rollback catalog in backups/ + v2 latest
        bto_v1 = add_snap("BTO", ids["bto_v1_rollback"], declared="2025-04-01", released="2025-04-01T00:00:00Z",
                          ingested="2025-04-02T00:00:00Z", sub_id=40)
        add_snap("BTO", ids["bto_v2_latest"], declared="2026-11-05", released="2026-11-05T00:00:00Z",
                 ingested="2026-11-06T00:00:00Z", sub_id=41, is_latest=True)

        # 5. OBI: v1 latest + Ready pending approval candidate in refresh/candidates
        obi_v1 = add_snap("OBI", ids["obi_v1_latest"], declared="2026-11-01", released="2026-11-01T00:00:00Z",
                          ingested="2026-11-02T00:00:00Z", sub_id=50, is_latest=True)

        # 6. HRAVS: v1 old base (referenced by superseded candidate's receipt) + v2 latest
        hravs_v1 = add_snap("HRAVS", ids["hravs_v1_old"], declared="2025-05-01", released="2025-05-01T00:00:00Z",
                            ingested="2025-05-02T00:00:00Z", sub_id=60)
        add_snap("HRAVS", ids["hravs_v2_latest"], declared="2026-11-18", released="2026-11-18T00:00:00Z",
                 ingested="2026-11-19T00:00:00Z", sub_id=61, is_latest=True)

        # 7. INCENTIVE & INCENTIVE-VARS: share content hash AND hard-linked snapshot file!
        #    INCENTIVE@shared is latest (protected); INCENTIVE-VARS@shared is old unpinned (outside depth/window)
        #    -> physical file counted ONCE, INCENTIVE-VARS@shared marginal savings for snapshot = 0!
        inc_v1 = add_snap("INCENTIVE", ids["incentive_shared_ver"], declared="2025-06-01",
                          released="2025-06-01T00:00:00Z", ingested="2025-06-02T00:00:00Z",
                          sub_id=70, is_latest=True)
        add_snap("INCENTIVE-VARS", ids["incentive_shared_ver"], declared="2025-06-01",
                 released="2025-06-01T00:00:00Z", ingested="2025-06-02T00:00:00Z",
                 sub_id=70, hardlink_from=inc_v1["abs_path"])
        add_snap("INCENTIVE-VARS", ids["incentive_vars_latest"], declared="2026-11-22",
                 released="2026-11-22T00:00:00Z", ingested="2026-11-23T00:00:00Z",
                 sub_id=71, is_latest=True)

        # 8. CEDARVS (value_set_collection, epa authority): protectedSources in baseline policy!
        add_snap("CEDARVS", ids["cedarvs_v1_protected_src"], declared="2025-01-01",
                 released="2025-01-01T00:00:00Z", ingested="2025-01-02T00:00:00Z",
                 sub_id=80, backend="epa")
        add_snap("CEDARVS", ids["cedarvs_v2_latest"], declared="2026-11-25",
                 released="2026-11-25T00:00:00Z", ingested="2026-11-26T00:00:00Z",
                 sub_id=81, backend="epa", is_latest=True)

        # 9. RO: conflicting identities (reused acronym across two backends with INCOMPLETE snapshot_identity!)
        add_snap("RO", ids["ro_v1_conflict"], declared="2024-01-01", released="2024-01-01T00:00:00Z",
                 ingested="2024-01-02T00:00:00Z", sub_id=90, backend="obofoundry")
        add_snap("RO", ids["ro_v2_latest_conflict"], declared="2026-11-26", released="2026-11-26T00:00:00Z",
                 ingested="2026-11-27T00:00:00Z", sub_id=91, backend="bioportal", is_latest=True)
        # Only v2 has snapshot_identity -> v1 is unreviewed -> conflicting_identity blocker!
        db.execute(
            "INSERT INTO snapshot_identity VALUES ('RO', ?, 'Radiomics Ontology', 'http://example.org/radiomics', 'http://example.org/ro/')",
            (ids["ro_v2_latest_conflict"],),
        )
        db.commit()

    # Build search-index.sqlite serving latest for DOID and UBERON.
    with closing(sqlite3.connect(index_path)) as idb:
        idb.execute("PRAGMA journal_mode = DELETE")
        idb.executescript(SEARCH_INDEX_SCHEMA_SQL)
        idb.execute("INSERT INTO indexed_snapshot VALUES ('DOID', ?, 4, '2026-11-22T00:00:00Z')", (ids["doid_v4_latest"],))
        idb.execute("INSERT INTO indexed_snapshot VALUES ('UBERON', ?, 4, '2026-11-22T00:00:00Z')", (ids["uberon_v3_latest"],))
        idb.commit()

    # Build rollback catalog in backups/ protecting BTO@v1 AND an uncatalogued orphan snapshot.
    orphan_rb_ver = det_hash("BTO:v0:rollback-only-orphan")
    orphan_rb_rel = f"snapshots/BTO/{orphan_rb_ver}.sqlite"
    write_snapshot_sqlite(store / orphan_rb_rel, [("http://example.org/BTO/0", "BTO old")], mtime_iso="2024-06-01T00:00:00Z")
    rollback_cat = backups_dir / "catalog.sqlite.rollback-20261101"
    with closing(sqlite3.connect(rollback_cat)) as rdb:
        rdb.execute("PRAGMA journal_mode = DELETE")
        rdb.executescript(CATALOG_SCHEMA_SQL)
        rdb.execute("INSERT INTO ontology VALUES ('http://purl.obolibrary.org/obo/bto', 'BRENDA Tissue')")
        rdb.execute("INSERT INTO ontology_source VALUES ('BTO', 'http://purl.obolibrary.org/obo/bto', 'BRENDA Tissue', NULL, 'OWL', NULL, 'ontology')")
        rdb.execute(
            "INSERT INTO snapshot VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (ids["bto_v1_rollback"], "BTO", "2025-04-01", "2025-04-01T00:00:00Z", "2025-04-02T00:00:00Z",
             "OWL", "subsumption", 4, 0, bto_v1["rel_path"], bto_v1["source"], "public", "bioportal", 40, "2025-04-01"),
        )
        rdb.execute(
            "INSERT INTO snapshot VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (orphan_rb_ver, "BTO", "2024-06-01", "2024-06-01T00:00:00Z", "2024-06-02T00:00:00Z",
             "OWL", "subsumption", 1, 0, orphan_rb_rel, det_hash("raw:BTO:v0"), "public", "bioportal", 39, "2024-06-01"),
        )
        rdb.commit()

    # Build staged candidates:
    # (a) OBI pending approval (Ready, validationRevision=1)
    obi_cand = build_staged_candidate(
        cand_root,
        acronym="OBI",
        base_version=ids["obi_v1_latest"],
        candidate_version=ids["obi_v2_cand"],
        backend="bioportal",
        submission_id=51,
        raw_bytes=b"obi-candidate-release-bytes" * 30,
        concepts=[("http://purl.obolibrary.org/obo/OBI_1", "assay"), ("http://purl.obolibrary.org/obo/OBI_2", "protocol")],
        ingested_at="2026-11-28T00:00:00Z",
        canonical_iri="http://purl.obolibrary.org/obo/obi",
    )
    # (b) HRAVS superseded candidate (referenced by a queue receipt! Baseline was hravs_v1_old, now moved to hravs_v2_latest!)
    hravs_superseded_cand = build_staged_candidate(
        cand_root,
        acronym="HRAVS",
        base_version=ids["hravs_v1_old"],
        candidate_version=ids["hravs_cand_superseded_ver"],
        backend="bioportal",
        submission_id=61,
        raw_bytes=b"hravs-superseded-candidate-bytes" * 30,
        concepts=[("https://purl.humanatlas.io/vocab/hravs#HRAVS_1", "organ")],
        ingested_at="2026-09-01T00:00:00Z",
        canonical_iri="https://purl.humanatlas.io/vocab/hravs",
    )
    # (c) HRAVS old unreferenced superseded candidate (outside stagingRetentionDays -> reviewable in stagedOnly!)
    hravs_unreferenced_cand = build_staged_candidate(
        cand_root,
        acronym="HRAVS",
        base_version=ids["hravs_v1_old"],
        candidate_version=ids["hravs_cand_unreferenced_ver"],
        backend="bioportal",
        submission_id=60,
        raw_bytes=b"hravs-unreferenced-old-candidate-bytes" * 35,
        concepts=[("https://purl.humanatlas.io/vocab/hravs#HRAVS_2", "tissue")],
        ingested_at="2026-08-01T00:00:00Z",
        canonical_iri="https://purl.humanatlas.io/vocab/hravs",
    )

    # Write refresh state.sqlite (OBI Ready with approval; HRAVS Current -> hravs candidates are superseded!)
    with closing(sqlite3.connect(refresh_dir / "state.sqlite")) as sdb:
        sdb.execute("PRAGMA journal_mode = DELETE")
        sdb.execute("CREATE TABLE checks(acronym TEXT PRIMARY KEY, entry TEXT NOT NULL)")
        obi_entry = {
            "source": {
                "acronym": "OBI", "provider": "bioportal", "version": ids["obi_v1_latest"],
                "rawHash": obi_v1["source"], "submission": 50, "format": "OWL",
            },
            "checked": 1795824000000,
            "next": 1795910400000,
            "failures": 0,
            "result": {
                "status": "Ready", "upstream": "51", "reason": None,
                "candidate": ids["obi_v2_cand"], "approval": obi_cand["fingerprint"],
                "validationRevision": 1,
            },
        }
        hravs_entry = {
            "source": {
                "acronym": "HRAVS", "provider": "bioportal", "version": ids["hravs_v2_latest"],
                "rawHash": snap_files[("HRAVS", ids["hravs_v2_latest"])]["source"], "submission": 61, "format": "OWL",
            },
            "checked": 1795824000000,
            "next": 1795910400000,
            "failures": 0,
            "result": {
                "status": "Current", "upstream": None, "reason": None,
                "candidate": None, "approval": None, "validationRevision": 1,
            },
        }
        sdb.execute("INSERT INTO checks VALUES ('OBI', ?)", (encoded(obi_entry),))
        sdb.execute("INSERT INTO checks VALUES ('HRAVS', ?)", (encoded(hravs_entry),))
        sdb.commit()

    # Build queue receipt referencing the superseded HRAVS candidate + its replay run!
    q_run_id, q_run_manifest = write_comparison_run(
        queue_dir / "runs",
        acronym="HRAVS",
        before={"HRAVS": ids["hravs_v1_old"]},
        after={"HRAVS": ids["hravs_cand_superseded_ver"]},
        snapshots=[{
            "acronym": "HRAVS", "version": ids["hravs_v1_old"],
            "sqlite": hravs_v1["sqlite"], "source": hravs_v1["source"],
            "submission": 60, "released": hravs_v1["released"],
        }],
        staged_candidate={"fingerprint": hravs_superseded_cand["fingerprint"]},
    )
    receipt_id, _ = write_staged_receipt(
        queue_dir,
        acronym="HRAVS",
        source_dict={
            "acronym": "HRAVS", "provider": "bioportal", "version": ids["hravs_v1_old"],
            "rawHash": hravs_v1["source"], "submission": 60, "format": "OWL",
        },
        baseline_snap={
            "acronym": "HRAVS", "version": ids["hravs_v1_old"],
            "sqlite": hravs_v1["sqlite"], "source": hravs_v1["source"],
            "submission": 60, "released": hravs_v1["released"],
        },
        candidate_info=hravs_superseded_cand,
        run_id=q_run_id,
        run_manifest_path=q_run_manifest,
    )
    (queue_dir / "queue.json").write_text(
        encoded({"HRAVS": {"status": "inactive", "reason": "No pending candidate", "receipt": receipt_id}}),
        encoding="utf-8",
    )

    # Build historical comparison run in evidence/ with CL@v1 as a FIXED COMPANION!
    ev_run_id, _ = write_comparison_run(
        evidence_dir / "runs",
        acronym="UBERON",
        before={"UBERON": ids["uberon_v2_policy"], "CL": ids["cl_v1_companion"]},
        after={"UBERON": ids["uberon_v3_latest"], "CL": ids["cl_v1_companion"]},
        snapshots=[
            {
                "acronym": "CL", "version": ids["cl_v1_companion"],
                "sqlite": cl_v1["sqlite"], "source": cl_v1["source"],
                "submission": 30, "released": cl_v1["released"],
            },
            {
                "acronym": "UBERON", "version": ids["uberon_v2_policy"],
                "sqlite": snap_files[("UBERON", ids["uberon_v2_policy"])]["sqlite"],
                "source": snap_files[("UBERON", ids["uberon_v2_policy"])]["source"],
                "submission": 21, "released": snap_files[("UBERON", ids["uberon_v2_policy"])]["released"],
            },
            {
                "acronym": "UBERON", "version": ids["uberon_v3_latest"],
                "sqlite": snap_files[("UBERON", ids["uberon_v3_latest"])]["sqlite"],
                "source": snap_files[("UBERON", ids["uberon_v3_latest"])]["source"],
                "submission": 22, "released": snap_files[("UBERON", ids["uberon_v3_latest"])]["released"],
            },
        ],
    )

    # Build TWO fresh usage inventories (prod-templates and prod-elements), embedding sensitive test tokens
    # to verify they NEVER leak into reports, manifests, graph.sqlite, or console output!
    usage_templates = build_usage_inventory(
        usage_root,
        "prod-templates",
        {
            "secret_clinical_study.json": {
                "@id": "urn:sensitive-template-id-999",
                "bibo:status": "bibo:published",
                "properties": {
                    "anatomy": {
                        "schema:name": "Sensitive Patient Anatomy Field",
                        "_valueConstraints": {
                            "branches": [
                                {"acronym": "UBERON", "uri": "urn:sensitive-term-iri", "version": "latest"},
                                {"acronym": "UBERON", "uri": "urn:sensitive-term-iri-2"},
                            ]
                        },
                    }
                },
            }
        },
        captured_at="2026-11-30T12:00:00Z",
    )
    usage_elements = build_usage_inventory(
        usage_root,
        "prod-elements",
        {
            "rare_pin_element.json": {
                "@id": "urn:sensitive-element-id-777",
                "bibo:status": "bibo:published",
                "properties": {
                    "disease": {
                        "schema:name": "Rare Legacy Disease Pin",
                        "_valueConstraints": {
                            "branches": [
                                {
                                    "acronym": "DOID",
                                    "uri": "http://purl.obolibrary.org/obo/DOID_4",
                                    "version": {"id": ids["doid_v1_rare"], "effectiveDate": "2025-01-15"},
                                }
                            ]
                        },
                    }
                },
            }
        },
        captured_at="2026-11-30T12:00:00Z",
    )

    return {
        "root": root,
        "store": store,
        "catalog": catalog_path,
        "snapshotsRoot": snaps_root,
        "searchIndex": index_path,
        "refreshDir": refresh_dir,
        "queueRoot": queue_dir,
        "evidenceRoot": evidence_dir,
        "rollbackCatalog": rollback_cat,
        "usageInventories": [
            ("prod-templates", usage_templates),
            ("prod-elements", usage_elements),
        ],
        "ids": ids,
        "orphanRollbackVer": orphan_rb_ver,
        "obiCandidate": obi_cand,
        "hravsSupersededCandidate": hravs_superseded_cand,
        "hravsUnreferencedCandidate": hravs_unreferenced_cand,
        "queueReceiptId": receipt_id,
        "evidenceRunId": ev_run_id,
        "doidWorkingCopyRel": shared_doid_rel + ".expanded",
        "doidSharedRawRel": shared_doid_rel,
        "sensitiveTokens": (
            "urn:sensitive-template-id-999",
            "urn:sensitive-element-id-777",
            "secret_clinical_study.json",
            "rare_pin_element.json",
            "Sensitive Patient Anatomy Field",
            "urn:sensitive-term-iri",
        ),
    }


def build_growth_trial_fixture(
    root: Path,
    *,
    num_ontologies: int = 50,
    releases_per_ontology: int = 40,
    num_staged_candidates: int = 40,
) -> dict[str, Any]:
    """Build a 10x historical-growth synthetic store for bounded-memory and performance trials.

    Uses hard-linked base snapshot SQLite templates per ontology group where appropriate plus
    unique snapshots and shared raw archives so 2,000-5,000+ releases build in seconds offline.
    """
    store = root / "store"
    store.mkdir(parents=True, exist_ok=True)
    catalog_path = store / "catalog.sqlite"
    snaps_root = store / "snapshots"
    snaps_root.mkdir(parents=True, exist_ok=True)
    refresh_dir = store / "catalog.sqlite.refresh"
    cand_root = refresh_dir / "candidates"
    cand_root.mkdir(parents=True, exist_ok=True)
    queue_dir = root / "queue"
    (queue_dir / "runs").mkdir(parents=True, exist_ok=True)
    usage_root = root / "usage"
    usage_root.mkdir(parents=True, exist_ok=True)

    # Pre-create one small valid snapshot SQLite bytes template to copy quickly (distinct inodes!).
    template_snap = root / "_snap_template.sqlite"
    write_snapshot_sqlite(template_snap, [("http://example.org/T_1", "Term 1"), ("http://example.org/T_2", "Term 2")])
    snap_bytes = template_snap.read_bytes()
    template_snap.unlink()

    base_dt = datetime(2024, 1, 1, tzinfo=timezone.utc)
    pinned_pairs: list[tuple[str, str]] = []
    floating_acrs: list[str] = []

    with closing(sqlite3.connect(catalog_path)) as db:
        db.execute("PRAGMA journal_mode = DELETE")
        db.execute("PRAGMA synchronous = OFF")
        db.executescript(CATALOG_SCHEMA_SQL)

        ont_rows = []
        src_rows = []
        snap_rows = []
        tag_rows = []
        ev_rows = []

        for oi in range(num_ontologies):
            acr = f"ONT{oi:03d}"
            iri = f"http://example.org/ont/{acr.lower()}"
            ont_rows.append((iri, f"Ontology {acr}"))
            src_rows.append((acr, iri, f"Ontology {acr}", None, "OWL", f"http://example.org/{acr.lower()}/", "ontology"))
            onto_dir = snaps_root / acr
            raw_dir = onto_dir / "raw"
            raw_dir.mkdir(parents=True, exist_ok=True)

            # Create 4 shared raw archives per ontology (every 10 releases shares a raw archive).
            raw_entries: list[tuple[str, str]] = []
            for ri in range(4):
                rb = f"raw-growth-{acr}-{ri}".encode("utf-8") * 4
                rh = sha256_bytes(rb)
                rrel = f"snapshots/{acr}/raw/{rh}.gz"
                write_gzip_raw(store / rrel, rb, mtime_iso="2025-01-01T00:00:00Z")
                raw_entries.append((rrel, rh))

            latest_ver = ""
            for vi in range(releases_per_ontology):
                ver = det_hash(f"growth:{acr}:{vi}")
                rel_dt = base_dt + timedelta(days=vi * 25)
                rel_iso = rel_dt.isoformat().replace("+00:00", "Z")
                rel_path = f"snapshots/{acr}/{ver}.sqlite"
                (store / rel_path).write_bytes(snap_bytes)
                rrel, rh = raw_entries[vi % len(raw_entries)]
                snap_rows.append((
                    ver, acr, f"v{vi}", rel_iso, rel_iso, "OWL", "subsumption",
                    2, 0, rel_path, rh, "public", "bioportal", vi + 1, rel_iso[:10],
                ))
                ev_rows.append((
                    f"ev-{acr}-{vi}", acr, ver, "ingest", "succeeded", "bioportal",
                    vi + 1, f"v{vi}", rel_iso, rel_iso[:10], rel_iso, rel_iso, rel_iso,
                    rrel, rh, None,
                ))
                latest_ver = ver
                if vi == 0 and oi % 5 == 0:
                    pinned_pairs.append((acr, ver))
            tag_rows.append((acr, "latest", latest_ver))
            if oi % 3 == 0:
                floating_acrs.append(acr)

        db.executemany("INSERT INTO ontology VALUES (?,?)", ont_rows)
        db.executemany("INSERT INTO ontology_source VALUES (?,?,?,?,?,?,?)", src_rows)
        db.executemany("INSERT INTO snapshot VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", snap_rows)
        db.executemany("INSERT INTO version_tag VALUES (?,?,?)", tag_rows)
        db.executemany("INSERT INTO ingest_event VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", ev_rows)
        db.commit()

    # Build staged candidates (mix of active/approved and old unreferenced).
    with closing(sqlite3.connect(refresh_dir / "state.sqlite")) as sdb:
        sdb.execute("PRAGMA journal_mode = DELETE")
        sdb.execute("CREATE TABLE checks(acronym TEXT PRIMARY KEY, entry TEXT NOT NULL)")
        for ci in range(num_staged_candidates):
            acr = f"ONT{ci % num_ontologies:03d}"
            base_ver = det_hash(f"growth:{acr}:{releases_per_ontology - 1}")
            cand_ver = det_hash(f"growth-cand:{acr}:{ci}")
            build_staged_candidate(
                cand_root,
                acronym=acr,
                base_version=base_ver,
                candidate_version=cand_ver,
                backend="bioportal",
                submission_id=releases_per_ontology + ci + 1,
                raw_bytes=f"cand-raw-{ci}".encode("utf-8") * 8,
                concepts=[("http://example.org/T_1", "Term 1")],
                ingested_at="2026-06-01T00:00:00Z" if ci % 2 == 0 else "2026-11-25T00:00:00Z",
                canonical_iri=f"http://example.org/ont/{acr.lower()}",
            )
        sdb.commit()

    # Build two usage scopes covering all pinned pairs and floating refs.
    tmpl_props = {}
    for idx, (acr, ver) in enumerate(pinned_pairs):
        tmpl_props[f"pin_{idx}"] = {
            "_valueConstraints": {
                "branches": [{"acronym": acr, "uri": f"http://example.org/{acr}/root", "version": {"id": ver}}]
            }
        }
    for idx, acr in enumerate(floating_acrs):
        tmpl_props[f"float_{idx}"] = {
            "_valueConstraints": {
                "branches": [{"acronym": acr, "uri": f"http://example.org/{acr}/root", "version": "latest"}]
            }
        }
    u1 = build_usage_inventory(
        usage_root, "prod-templates", {"bulk_templates.json": {"@id": "urn:bulk:1", "properties": tmpl_props}},
        captured_at="2026-11-30T00:00:00Z",
    )
    u2 = build_usage_inventory(
        usage_root, "prod-elements",
        {"bulk_elements.json": {"@id": "urn:bulk:2", "properties": {
            "e0": {"_valueConstraints": {"branches": [{"acronym": "ONT000", "uri": "http://example.org/ONT000/root"}]}}
        }}},
        captured_at="2026-11-30T00:00:00Z",
    )

    policy_path = root / "policy_growth.json"
    policy_path.write_text(json.dumps({
        "schemaVersion": 1,
        "policyName": "growth-trial-policy",
        "asOf": "2026-12-01T00:00:00Z",
        "retentionWindowDays": 180,
        "historyDepth": 3,
        "stagingRetentionDays": 14,
        "abandonedPendingDays": 3,
        "workingCopyGraceDays": 1,
        "maxInventoryAgeDays": 7,
        "diskBudgetBytes": 10000000,
        "expectedScopes": ["prod-elements", "prod-templates"],
        "scenarioMode": "both",
    }, indent=2) + "\n", encoding="utf-8")

    return {
        "root": root,
        "catalog": catalog_path,
        "refreshDir": refresh_dir,
        "queueRoot": queue_dir,
        "usageInventories": [("prod-templates", u1), ("prod-elements", u2)],
        "policyPath": policy_path,
        "numReleases": num_ontologies * releases_per_ontology,
        "numCandidates": num_staged_candidates,
        "pinnedPairs": pinned_pairs,
    }
