#!/usr/bin/env python3
"""Read-only collectors for CEDAR terminology catalogs, usage inventories, staging, and evidence.

Never modifies any input file, never acquires writer locks on input databases, never follows
symlinks out of scanned roots, and never stores raw template bodies or host paths in logical IDs.
"""
from __future__ import annotations

from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from cedar_retention_policy import (  # noqa: E402
    ACRONYM_RE,
    HEX64_RE,
    encoded,
    format_utc,
    sha256_bytes,
)

SQLITE_MAGIC = b"SQLite format 3\x00"
SIDECAR_SUFFIXES = ("-journal", "-wal", "-shm")
TEMP_MARKERS = (".sqlite.tmp", ".tmp")
RAW_HASH_RE = re.compile(r"^([0-9a-f]{64})\.(gz|raw)$")
WORKING_COPY_RE = re.compile(r"^([0-9a-f]{64}\.(?:gz|raw))\.(expanded|noimports|expanded\.noimports)$")
HASH_SQLITE_RE = re.compile(r"^([0-9a-fA-F]{64})\.sqlite$")
CATALOG_NAME_RE = re.compile(r".*\.(sqlite3?|db)([.-].*)?$", re.IGNORECASE)
LEGACY_ARCHIVE_MANIFEST = ".cedar-archive.json"


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def archived_download_sha256(path: Path) -> str:
    """Compute original download hash matching cedar_refresh_batch.archived_download_sha."""
    h = hashlib.sha256()
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def is_sqlite_header(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            return fh.read(16) == SQLITE_MAGIC
    except OSError:
        return False


def open_ro_sqlite(path: Path, *, immutable: bool = False) -> sqlite3.Connection:
    """Open an existing SQLite database strictly read-only without creating files or sidecars."""
    if path.is_symlink():
        raise ValueError("Refusing to open symlinked SQLite file directly")
    suffix = "?mode=ro&immutable=1" if immutable else "?mode=ro"
    conn = sqlite3.connect(path.resolve(strict=True).as_uri() + suffix, uri=True)
    conn.execute("PRAGMA query_only = ON")
    conn.row_factory = sqlite3.Row
    return conn


def _table_exists(db: sqlite3.Connection, table: str) -> bool:
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone() is not None


def _table_columns(db: sqlite3.Connection, table: str) -> set[str]:
    quoted = '"' + table.replace('"', '""') + '"'
    return {row[1] for row in db.execute(f"PRAGMA table_info({quoted})")}


def _mtime_utc(st: os.stat_result) -> str:
    return format_utc(datetime.fromtimestamp(st.st_mtime, tz=timezone.utc))


def _has_symlink_component(root: Path, target: Path) -> bool:
    """Check whether any path component from root down to target (inclusive) is a symlink."""
    cur = root
    try:
        rel = target.relative_to(root)
    except ValueError:
        return True
    if cur.is_symlink():
        return True
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            return True
    return False


def _binding_of_entry(entry: dict[str, Any]) -> tuple[str | None, str]:
    """Mirror cedar_usage_index.binding() without importing write-capable helpers."""
    spec = entry.get("version")
    token = spec.get("id") if isinstance(spec, dict) else spec
    if spec is None or (isinstance(spec, str) and not spec.strip()):
        return None, "unpinned"
    if not isinstance(token, str) or not token.strip():
        return None, "invalid"
    return token, "floating" if token.lower() == "latest" else "declared"


def _usage_logical_digest(db: sqlite3.Connection) -> str:
    """Streaming mirror of cedar_usage_index.logical_digest() (bounded memory)."""
    h = hashlib.sha256()
    for table, order in (
        ("artifact_revision", "revision"),
        ("field_occurrence", "field"),
        ("constraint_source", "field,kind,ordinal"),
        ("diagnostic", "rowid"),
    ):
        h.update(table.encode("utf-8"))
        for row in db.execute(f"SELECT * FROM {table} ORDER BY {order}"):
            h.update(encoded(list(row)).encode("utf-8"))
            h.update(b"\n")
    return h.hexdigest()


def _usage_summarize(db: sqlite3.Connection) -> dict[str, Any]:
    counts: dict[str, Any] = {
        name: db.execute("SELECT count(*) FROM " + name).fetchone()[0]
        for name in ("artifact_revision", "field_occurrence", "constraint_source", "diagnostic")
    }
    counts["bindings"] = dict(
        db.execute("SELECT binding,count(*) FROM constraint_source GROUP BY binding")
    )
    counts["status"] = "partial" if counts["diagnostic"] else "complete"
    return counts


class CollectionState:
    """Holds collected graph entities, physical-file dedup tables, blockers, and input manifest."""

    def __init__(self) -> None:
        self.input_roots: dict[str, dict[str, Any]] = {}
        self.nodes: dict[str, dict[str, Any]] = {}
        self.edges: set[tuple[str, str, str]] = set()
        self.edge_details: dict[tuple[str, str, str], dict[str, Any]] = {}
        self.blockers: list[dict[str, Any]] = []
        self._blocker_ids: set[str] = set()
        self.usage_scopes: dict[str, dict[str, Any]] = {}

        # Physical inode tracking: (st_dev, st_ino) -> dict with paths, size, sha256, nlink_stat
        self._inode_groups: dict[tuple[int, int], dict[str, Any]] = {}
        # Special (symlink / missing / unreadable) physical entries keyed by deterministic physical_id
        self._special_physical: dict[str, dict[str, Any]] = {}
        # Map node_id -> (st_dev, st_ino) for regular files so we can assign final physical_ids
        self._file_node_inode: dict[str, tuple[int, int]] = {}
        # Map real/canonical abs path string -> file node_id (prevents duplicate logical nodes for same path)
        self._abs_to_file_node: dict[str, str] = {}
        # Input snapshot records for immutability check & manifest.json: key -> record
        self.input_records: dict[str, dict[str, Any]] = {}
        # Actual filesystem paths corresponding to input_records keys (kept in memory only, never serialized!)
        self.input_paths_live: dict[str, Path] = {}
        # Catalog metadata index for cross-collector joins
        self.catalog_sources: dict[str, dict[str, Any]] = {}
        self.catalog_snapshots: dict[tuple[str, str], dict[str, Any]] = {}
        self.catalog_declared_index: dict[tuple[str, str], list[str]] = defaultdict(list)
        self.catalog_latest: dict[str, str] = {}
        self.catalog_live_baseline: dict[str, tuple[Any, ...]] = {}
        self.raw_hash_to_releases: dict[tuple[str, str], list[str]] = defaultdict(list)
        # Candidate metadata index for receipt cross-checking
        self.candidates: dict[str, dict[str, Any]] = {}
        self.snapshot_files_by_rel: dict[str, str] = {}
        self.primary_catalog_dir: Path | None = None
        self.primary_snapshots_dir: Path | None = None

    def register_root(
        self,
        root_id: str,
        role: str,
        label: str,
        *,
        scope: str | None = None,
        status: str = "verified",
        digest_val: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self.input_roots[root_id] = {
            "root_id": root_id,
            "role": role,
            "scope": scope,
            "label": label,
            "status": status,
            "digest": digest_val,
            "metadata": metadata or {},
        }

    def add_node(self, node: dict[str, Any]) -> None:
        nid = node["node_id"]
        if nid not in self.nodes:
            self.nodes[nid] = node
        else:
            # Merge metadata and stronger flags without losing earlier facts.
            existing = self.nodes[nid]
            existing["catalog_reachable"] = max(existing.get("catalog_reachable", 0), node.get("catalog_reachable", 0))
            existing["approval_protected"] = max(existing.get("approval_protected", 0), node.get("approval_protected", 0))
            if node.get("subject_scope") == "catalog" and existing.get("subject_scope") == "staged":
                existing["subject_scope"] = "shared"
            existing.setdefault("metadata", {}).update(node.get("metadata", {}))

    def add_edge(self, src: str, dst: str, relation: str, detail: dict[str, Any] | None = None) -> None:
        key = (src, dst, relation)
        self.edges.add(key)
        self.edge_details[key] = detail or {}

    def add_blocker(
        self,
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
        if blocker_id in self._blocker_ids:
            return
        self._blocker_ids.add(blocker_id)
        self.blockers.append({
            "blocker_id": blocker_id,
            "code": code,
            "severity": severity,
            "target_node_id": target_node_id,
            "acronym": acronym,
            "scope": scope,
            "summary": summary,
            "detail": detail or {},
        })

    def record_input_file(self, logical_key: str, path: Path) -> dict[str, Any]:
        """Record a scanned input file/symlink/missing state for immutability & verification."""
        if logical_key in self.input_records:
            return self.input_records[logical_key]
        self.input_paths_live[logical_key] = path
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            rec = {"key": logical_key, "kind": "missing", "sizeBytes": 0, "sha256": None}
            self.input_records[logical_key] = rec
            return rec
        except OSError as exc:
            rec = {"key": logical_key, "kind": "unreadable", "sizeBytes": 0, "sha256": None, "error": exc.__class__.__name__}
            self.input_records[logical_key] = rec
            return rec

        if stat.S_ISLNK(st.st_mode):
            try:
                target_digest = sha256_bytes(os.readlink(path).encode("utf-8", errors="surrogateescape"))
            except OSError:
                target_digest = None
            rec = {"key": logical_key, "kind": "symlink", "sizeBytes": 0, "sha256": target_digest}
        elif stat.S_ISDIR(st.st_mode):
            rec = {"key": logical_key, "kind": "directory", "sizeBytes": 0, "sha256": None}
        elif stat.S_ISREG(st.st_mode):
            inode_key = (st.st_dev, st.st_ino)
            if inode_key in self._inode_groups:
                digest_hex = self._inode_groups[inode_key]["file_sha256"]
            else:
                digest_hex = file_sha256(path)
            rec = {
                "key": logical_key,
                "kind": "file",
                "sizeBytes": int(st.st_size),
                "sha256": digest_hex,
                "mtimeNs": int(st.st_mtime_ns),
            }
        else:
            rec = {"key": logical_key, "kind": "special", "sizeBytes": 0, "sha256": None}
        self.input_records[logical_key] = rec
        return rec

    def register_file_node(
        self,
        root_id: str,
        rel_path: str,
        abs_path: Path,
        *,
        subtype: str,
        subject_scope: str,
        acronym: str | None = None,
        metadata: dict[str, Any] | None = None,
        check_symlink_ancestors_from: Path | None = None,
    ) -> tuple[str, dict[str, Any]]:
        """Register a file node and its physical storage identity (hardlink-aware, symlink-safe)."""
        norm_rel = rel_path.replace("\\", "/").lstrip("/")
        logical_key = f"{root_id}/{norm_rel}"
        abs_key = os.path.normpath(os.path.abspath(str(abs_path)))

        if abs_key in self._abs_to_file_node:
            existing_id = self._abs_to_file_node[abs_key]
            existing = self.nodes[existing_id]
            if subject_scope == "catalog" and existing["subject_scope"] == "staged":
                existing["subject_scope"] = "shared"
            if metadata:
                existing["metadata"].update(metadata)
            return existing_id, existing

        node_id = f"file:{logical_key}"
        self._abs_to_file_node[abs_key] = node_id
        rec = self.record_input_file(logical_key, abs_path)

        symlink_ancestor = (
            check_symlink_ancestors_from is not None
            and _has_symlink_component(check_symlink_ancestors_from, abs_path)
        )

        if rec["kind"] == "symlink" or symlink_ancestor:
            pid = "phys:symlink:" + sha256_bytes(logical_key.encode("utf-8"))[:20]
            self._special_physical[pid] = {
                "physical_id": pid,
                "size_bytes": 0,
                "file_sha256": rec.get("sha256"),
                "nlink_observed": 1,
                "nlink_stat": 1,
                "is_symlink": 1,
                "is_missing": 0,
                "status": "symlink",
            }
            node = {
                "node_id": node_id,
                "node_kind": "file",
                "subtype": subtype,
                "acronym": acronym,
                "authority": None,
                "release_id": None,
                "candidate_id": None,
                "canonical_iri": None,
                "effective_time": None,
                "physical_id": pid,
                "subject_scope": subject_scope,
                "is_artifact": 1,
                "catalog_reachable": 0,
                "approval_protected": 0,
                "classification": "blocked_unknown",
                "metadata": {"relPath": norm_rel, "rootId": root_id, "isSymlink": True, **(metadata or {})},
            }
            self.add_node(node)
            self.add_blocker(
                f"hard:symlink:{logical_key}",
                "symlink_path",
                "hard",
                f"Symbolic link encountered at {logical_key}; linked paths are blockers, never unreferenced",
                target_node_id=node_id,
                acronym=acronym,
            )
            return node_id, node

        if rec["kind"] == "missing":
            pid = "phys:missing:" + sha256_bytes(logical_key.encode("utf-8"))[:20]
            self._special_physical[pid] = {
                "physical_id": pid,
                "size_bytes": 0,
                "file_sha256": None,
                "nlink_observed": 0,
                "nlink_stat": 0,
                "is_symlink": 0,
                "is_missing": 1,
                "status": "missing",
            }
            node = {
                "node_id": node_id,
                "node_kind": "file",
                "subtype": subtype,
                "acronym": acronym,
                "authority": None,
                "release_id": None,
                "candidate_id": None,
                "canonical_iri": None,
                "effective_time": None,
                "physical_id": pid,
                "subject_scope": subject_scope,
                "is_artifact": 1,
                "catalog_reachable": 0,
                "approval_protected": 0,
                "classification": "blocked_unknown",
                "metadata": {"relPath": norm_rel, "rootId": root_id, "isMissing": True, **(metadata or {})},
            }
            self.add_node(node)
            self.add_blocker(
                f"hard:missing_bytes:{logical_key}",
                "missing_bytes",
                "hard",
                f"Referenced file bytes missing on disk at {logical_key}",
                target_node_id=node_id,
                acronym=acronym,
            )
            return node_id, node

        if rec["kind"] != "file":
            pid = "phys:unreadable:" + sha256_bytes(logical_key.encode("utf-8"))[:20]
            self._special_physical[pid] = {
                "physical_id": pid,
                "size_bytes": 0,
                "file_sha256": None,
                "nlink_observed": 1,
                "nlink_stat": 1,
                "is_symlink": 0,
                "is_missing": 0,
                "status": "unreadable",
            }
            node = {
                "node_id": node_id,
                "node_kind": "file",
                "subtype": subtype,
                "acronym": acronym,
                "authority": None,
                "release_id": None,
                "candidate_id": None,
                "canonical_iri": None,
                "effective_time": None,
                "physical_id": pid,
                "subject_scope": subject_scope,
                "is_artifact": 1,
                "catalog_reachable": 0,
                "approval_protected": 0,
                "classification": "blocked_unknown",
                "metadata": {"relPath": norm_rel, "rootId": root_id, "kind": rec["kind"], **(metadata or {})},
            }
            self.add_node(node)
            self.add_blocker(
                f"hard:unknown_format:{logical_key}",
                "unknown_format",
                "hard",
                f"Non-regular or unreadable filesystem entry at {logical_key}",
                target_node_id=node_id,
                acronym=acronym,
            )
            return node_id, node

        st = os.lstat(abs_path)
        inode_key = (st.st_dev, st.st_ino)
        group = self._inode_groups.get(inode_key)
        if group is None:
            group = {
                "size_bytes": int(st.st_size),
                "file_sha256": rec["sha256"],
                "nlink_stat": int(st.st_nlink),
                "logical_keys": set(),
                "node_ids": set(),
            }
            self._inode_groups[inode_key] = group
        group["logical_keys"].add(logical_key)
        group["node_ids"].add(node_id)
        self._file_node_inode[node_id] = inode_key

        node = {
            "node_id": node_id,
            "node_kind": "file",
            "subtype": subtype,
            "acronym": acronym,
            "authority": None,
            "release_id": None,
            "candidate_id": None,
            "canonical_iri": None,
            "effective_time": _mtime_utc(st),
            "physical_id": None,  # finalized after all roots scanned
            "subject_scope": subject_scope,
            "is_artifact": 1,
            "catalog_reachable": 0,
            "approval_protected": 0,
            "classification": "reviewable_if_unreferenced",
            "metadata": {
                "relPath": norm_rel,
                "rootId": root_id,
                "sizeBytes": int(st.st_size),
                "fileSha256": rec["sha256"],
                **(metadata or {}),
            },
        }
        self.add_node(node)
        return node_id, node

    def finalize_physical_files(self) -> dict[str, dict[str, Any]]:
        """Assign deterministic portable physical_ids and detect untracked external hard links."""
        physical_files: dict[str, dict[str, Any]] = dict(self._special_physical)
        for inode_key, group in self._inode_groups.items():
            canonical_rep = min(group["logical_keys"])
            pid = "phys:" + sha256_bytes(("phys:" + canonical_rep).encode("utf-8"))[:24]
            nlink_obs = len(group["logical_keys"])
            nlink_stat = group["nlink_stat"]
            external_link = nlink_stat > nlink_obs
            physical_files[pid] = {
                "physical_id": pid,
                "size_bytes": group["size_bytes"],
                "file_sha256": group["file_sha256"],
                "nlink_observed": nlink_obs,
                "nlink_stat": nlink_stat,
                "is_symlink": 0,
                "is_missing": 0,
                "status": "external_hard_link" if external_link else "ok",
            }
            for nid in sorted(group["node_ids"]):
                self.nodes[nid]["physical_id"] = pid
                self.nodes[nid]["metadata"]["hardLinkObserved"] = nlink_obs
                self.nodes[nid]["metadata"]["hardLinkStat"] = nlink_stat
                if external_link:
                    self.add_blocker(
                        f"hard:external_hard_link:{nid}",
                        "external_hard_link",
                        "hard",
                        f"File has untracked external hard link(s) outside scanned roots "
                        f"(st_nlink={nlink_stat}, observed={nlink_obs})",
                        target_node_id=nid,
                        acronym=self.nodes[nid].get("acronym"),
                        detail={"stNlink": nlink_stat, "observedLinks": nlink_obs},
                    )
        return physical_files

    def check_sqlite_sidecars(
        self,
        db_path: Path,
        root_id: str,
        rel_path: str,
        *,
        target_node_id: str | None = None,
        acronym: str | None = None,
    ) -> bool:
        """Detect hot SQLite rollback journals or WAL/SHM sidecars indicating interrupted publication."""
        found = False
        for suffix in SIDECAR_SUFFIXES:
            sidecar = Path(str(db_path) + suffix)
            try:
                st = os.lstat(sidecar)
            except FileNotFoundError:
                continue
            except OSError:
                continue
            # A present -journal (even 0-byte hot/truncated journal) or -wal/-shm signals in-flight/interrupted write.
            found = True
            sc_rel = rel_path + suffix
            sc_id, _ = self.register_file_node(
                root_id,
                sc_rel,
                sidecar,
                subtype="sqlite_sidecar",
                subject_scope="staged",
                acronym=acronym,
                metadata={"sidecarOf": rel_path, "suffix": suffix, "sizeBytes": int(st.st_size)},
            )
            self.add_blocker(
                f"hard:interrupted_publication:{root_id}/{sc_rel}",
                "interrupted_publication",
                "hard",
                f"SQLite sidecar {sc_rel} indicates active write or interrupted publication",
                target_node_id=sc_id,
                acronym=acronym,
                detail={"suffix": suffix},
            )
            if target_node_id and target_node_id in self.nodes:
                self.add_blocker(
                    f"hard:interrupted_publication_target:{target_node_id}:{suffix}",
                    "interrupted_publication",
                    "hard",
                    f"Database sidecar {sc_rel} indicates interrupted publication",
                    target_node_id=target_node_id,
                    acronym=acronym,
                    detail={"suffix": suffix},
                )
        return found


def _safe_catalog_relative(base_dir: Path, stored: str) -> tuple[Path | None, str | None, str | None]:
    """Resolve a catalog-stored path safely without allowing uncontrolled traversal."""
    if not stored or not isinstance(stored, str):
        return None, None, "Blank file path"
    p = Path(stored)
    if p.is_absolute():
        norm = Path(os.path.normpath(str(p)))
        try:
            rel = norm.relative_to(base_dir.resolve()).as_posix()
            return norm, rel, None
        except ValueError:
            return norm, None, "Absolute path outside catalog directory"
    if ".." in p.parts:
        return None, None, "Path traversal component in stored path"
    resolved = Path(os.path.normpath(str(base_dir / p)))
    return resolved, p.as_posix(), None


def _check_snapshot_sqlite(path: Path, *, has_sidecar: bool = False) -> tuple[bool, str | None]:
    """Verify read-only that a .sqlite file is a readable snapshot database with a concept table."""
    if not is_sqlite_header(path):
        return False, "Not a SQLite 3 database"
    try:
        with closing(open_ro_sqlite(path, immutable=has_sidecar)) as db:
            if not _table_exists(db, "concept"):
                return False, "SQLite file lacks concept table (not a terminology snapshot)"
            db.execute("SELECT 1 FROM concept LIMIT 1").fetchone()
        return True, None
    except (sqlite3.Error, ValueError, OSError) as exc:
        return False, exc.__class__.__name__


def collect_primary_catalog(
    state: CollectionState,
    catalog_path: Path,
    *,
    snapshots_root: Path | None = None,
    search_index_path: Path | None = None,
) -> None:
    """Collect primary catalog.sqlite, snapshots tree, ingest events, tags, identities, and optional search index."""
    if catalog_path.is_symlink():
        raise ValueError("Primary catalog path must not be a symbolic link")
    if not catalog_path.is_file():
        raise ValueError("Primary catalog file does not exist")

    base_dir = catalog_path.parent.resolve(strict=True)
    state.primary_catalog_dir = base_dir
    snap_dir = (snapshots_root if snapshots_root is not None else base_dir / "snapshots")
    state.primary_snapshots_dir = snap_dir

    cat_rec = state.record_input_file("catalog:primary/" + catalog_path.name, catalog_path)
    state.register_root(
        "catalog:primary",
        "catalog",
        catalog_path.name,
        digest_val=cat_rec["sha256"],
        metadata={"sizeBytes": cat_rec["sizeBytes"]},
    )
    cat_sidecar = state.check_sqlite_sidecars(catalog_path, "catalog:primary", catalog_path.name)

    with closing(open_ro_sqlite(catalog_path, immutable=cat_sidecar)) as db:
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("Primary catalog failed SQLite quick_check")
        for required_tbl in ("ontology_source", "snapshot", "version_tag"):
            if not _table_exists(db, required_tbl):
                raise ValueError(f"Primary catalog missing required table: {required_tbl}")

        # 1. Load ontology_source rows and check ambiguous raw_namespace & shared canonical IRIs.
        src_cols = _table_columns(db, "ontology_source")
        has_iri = "iri" in src_cols
        has_ns = "raw_namespace" in src_cols
        has_kind = "kind" in src_cols
        has_source_iri = "source_iri" in src_cols

        ns_owners: dict[str, list[str]] = defaultdict(list)
        iri_owners: dict[str, list[str]] = defaultdict(list)

        select_cols = ["acronym", "name"]
        select_cols.append("iri" if has_iri else "NULL AS iri")
        select_cols.append("raw_namespace" if has_ns else "NULL AS raw_namespace")
        select_cols.append("kind" if has_kind else "'ontology' AS kind")
        select_cols.append("source_iri" if has_source_iri else "NULL AS source_iri")

        for row in db.execute(f"SELECT {', '.join(select_cols)} FROM ontology_source ORDER BY acronym"):
            acr = row["acronym"]
            iri = row["iri"]
            raw_ns = row["raw_namespace"]
            kind = row["kind"] or "ontology"
            state.catalog_sources[acr] = {
                "acronym": acr,
                "name": row["name"],
                "iri": iri,
                "raw_namespace": raw_ns,
                "kind": kind,
                "source_iri": row["source_iri"],
            }
            src_node_id = f"source:{acr}"
            state.add_node({
                "node_id": src_node_id,
                "node_kind": "source",
                "subtype": kind,
                "acronym": acr,
                "authority": None,
                "release_id": None,
                "candidate_id": None,
                "canonical_iri": iri,
                "effective_time": None,
                "physical_id": None,
                "subject_scope": "catalog",
                "is_artifact": 0,
                "catalog_reachable": 0,
                "approval_protected": 0,
                "classification": "context",
                "metadata": {"kind": kind, "hasCanonicalIri": bool(iri)},
            })
            if raw_ns:
                ns_owners[raw_ns].append(acr)
            if iri:
                iri_owners[iri].append(acr)
                id_node = f"identity:{iri}"
                state.add_node({
                    "node_id": id_node,
                    "node_kind": "identity",
                    "subtype": "canonical_iri",
                    "acronym": None,
                    "authority": None,
                    "release_id": None,
                    "candidate_id": None,
                    "canonical_iri": iri,
                    "effective_time": None,
                    "physical_id": None,
                    "subject_scope": "catalog",
                    "is_artifact": 0,
                    "catalog_reachable": 0,
                    "approval_protected": 0,
                    "classification": "context",
                    "metadata": {},
                })
                state.add_edge(id_node, src_node_id, "member_of_identity", {"acronym": acr})

        for raw_ns, owners in sorted(ns_owners.items()):
            if len(owners) > 1:
                for acr in owners:
                    state.add_blocker(
                        f"hard:ambiguous_namespace:{acr}:{sha256_bytes(raw_ns.encode())[:12]}",
                        "ambiguous_alias",
                        "hard",
                        f"Source {acr} shares raw_namespace with {len(owners) - 1} other source(s)",
                        target_node_id=f"source:{acr}",
                        acronym=acr,
                        detail={"sharedWith": sorted(o for o in owners if o != acr)},
                    )

        for iri, owners in sorted(iri_owners.items()):
            if len(owners) > 1:
                for i, left in enumerate(owners):
                    for right in owners[i + 1:]:
                        state.add_edge(f"source:{left}", f"source:{right}", "shares_canonical_iri", {"iri": iri})
                        state.add_edge(f"source:{right}", f"source:{left}", "shares_canonical_iri", {"iri": iri})

        # 2. Load optional snapshot_identity table (per-version reviewed identities for reused acronyms).
        snap_identities: dict[tuple[str, str], dict[str, Any]] = {}
        identities_by_acronym: dict[str, set[str]] = defaultdict(set)
        if _table_exists(db, "snapshot_identity"):
            for row in db.execute(
                "SELECT acronym, version_id, name, iri, raw_namespace FROM snapshot_identity ORDER BY acronym, version_id"
            ):
                key = (row["acronym"], row["version_id"])
                snap_identities[key] = {
                    "name": row["name"],
                    "iri": row["iri"],
                    "raw_namespace": row["raw_namespace"],
                }
                identities_by_acronym[row["acronym"]].add(row["version_id"])

        # 3. Load version_tag rows.
        tags_by_release: dict[tuple[str, str], list[str]] = defaultdict(list)
        all_tags: list[tuple[str, str, str]] = []
        for row in db.execute("SELECT acronym, tag, version_id FROM version_tag ORDER BY acronym, tag"):
            acr, tag, ver = row["acronym"], row["tag"], row["version_id"]
            all_tags.append((acr, tag, ver))
            tags_by_release[(acr, ver)].append(tag)
            if tag == "latest":
                state.catalog_latest[acr] = ver

        # 4. Load snapshot rows.
        snap_cols = _table_columns(db, "snapshot")
        snaps_by_acronym: dict[str, list[dict[str, Any]]] = defaultdict(list)
        snaps_by_version_id: dict[str, list[tuple[str, str]]] = defaultdict(list)
        snaps_by_acr_filehash: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        backends_by_acronym: dict[str, set[str]] = defaultdict(set)

        sel_snap = [
            "version_id",
            "acronym",
            "declared_version" if "declared_version" in snap_cols else "NULL AS declared_version",
            "released_at" if "released_at" in snap_cols else "NULL AS released_at",
            "ingested_at" if "ingested_at" in snap_cols else "NULL AS ingested_at",
            "format" if "format" in snap_cols else "NULL AS format",
            "hierarchy_status" if "hierarchy_status" in snap_cols else "NULL AS hierarchy_status",
            "class_count" if "class_count" in snap_cols else "NULL AS class_count",
            "edge_count" if "edge_count" in snap_cols else "NULL AS edge_count",
            "file_path",
            "file_hash" if "file_hash" in snap_cols else "NULL AS file_hash",
            "license_tier" if "license_tier" in snap_cols else "'public' AS license_tier",
            "backend" if "backend" in snap_cols else "'bioportal' AS backend",
            "submission_id" if "submission_id" in snap_cols else "NULL AS submission_id",
            "source_date" if "source_date" in snap_cols else "NULL AS source_date",
        ]

        for row in db.execute(f"SELECT {', '.join(sel_snap)} FROM snapshot ORDER BY acronym, version_id"):
            acr = row["acronym"]
            ver = row["version_id"]
            backend = row["backend"] or "bioportal"
            backends_by_acronym[acr].add(backend)
            if acr not in state.catalog_sources:
                # Snapshot row whose acronym lacks ontology_source metadata!
                state.add_node({
                    "node_id": f"source:{acr}",
                    "node_kind": "source",
                    "subtype": "ontology",
                    "acronym": acr,
                    "authority": backend,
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
                    "metadata": {"missingOntologySourceRow": True},
                })
                state.add_blocker(
                    f"hard:missing_source_row:{acr}",
                    "conflicting_identity",
                    "hard",
                    f"Snapshot for {acr} has no ontology_source metadata row",
                    target_node_id=f"source:{acr}",
                    acronym=acr,
                )

            snap_id_row = snap_identities.get((acr, ver))
            src_info = state.catalog_sources.get(acr, {})
            canonical_iri = snap_id_row["iri"] if snap_id_row is not None else src_info.get("iri")
            effective_time = row["released_at"] or row["ingested_at"]
            is_latest = state.catalog_latest.get(acr) == ver

            rel_node_id = f"release:{acr}@{ver}"
            snap_info = {
                "node_id": rel_node_id,
                "acronym": acr,
                "version_id": ver,
                "declared_version": row["declared_version"],
                "released_at": row["released_at"],
                "ingested_at": row["ingested_at"],
                "effective_time": effective_time,
                "format": row["format"],
                "hierarchy_status": row["hierarchy_status"],
                "class_count": row["class_count"],
                "edge_count": row["edge_count"],
                "file_path": row["file_path"],
                "file_hash": row["file_hash"],
                "license_tier": row["license_tier"],
                "backend": backend,
                "submission_id": row["submission_id"],
                "source_date": row["source_date"],
                "canonical_iri": canonical_iri,
                "has_explicit_identity": snap_id_row is not None,
                "is_latest": is_latest,
                "tags": sorted(tags_by_release.get((acr, ver), ())),
            }
            state.catalog_snapshots[(acr, ver)] = snap_info
            snaps_by_acronym[acr].append(snap_info)
            snaps_by_version_id[ver].append((acr, ver))
            if row["file_hash"]:
                snaps_by_acr_filehash[(acr, row["file_hash"])].append(snap_info)
                state.raw_hash_to_releases[(acr, row["file_hash"])].append(rel_node_id)
            if row["declared_version"]:
                state.catalog_declared_index[(acr, row["declared_version"])].append(ver)

            state.add_node({
                "node_id": rel_node_id,
                "node_kind": "release",
                "subtype": src_info.get("kind", "ontology"),
                "acronym": acr,
                "authority": backend,
                "release_id": ver,
                "candidate_id": None,
                "canonical_iri": canonical_iri,
                "effective_time": effective_time,
                "physical_id": None,
                "subject_scope": "catalog",
                "is_artifact": 1,
                "catalog_reachable": 1 if tags_by_release.get((acr, ver)) else 0,
                "approval_protected": 0,
                "classification": "reviewable_if_unreferenced",
                "metadata": {
                    "declaredVersion": row["declared_version"],
                    "releasedAt": row["released_at"],
                    "ingestedAt": row["ingested_at"],
                    "submissionId": row["submission_id"],
                    "format": row["format"],
                    "fileHash": row["file_hash"],
                    "licenseTier": row["license_tier"],
                    "isLatest": is_latest,
                    "tags": snap_info["tags"],
                    "hasSnapshotIdentity": snap_id_row is not None,
                },
            })
            state.add_edge(f"source:{acr}", rel_node_id, "owns_source", {"authority": backend})
            if cat_sidecar:
                state.add_blocker(
                    f"hard:catalog_sidecar:{rel_node_id}",
                    "interrupted_publication",
                    "hard",
                    "Primary catalog has active SQLite journal/WAL sidecar",
                    target_node_id=rel_node_id,
                    acronym=acr,
                )

            # Resolve snapshot file path safely.
            abs_snap, rel_snap, path_err = _safe_catalog_relative(base_dir, row["file_path"])
            if abs_snap is None or rel_snap is None:
                state.add_blocker(
                    f"hard:unsafe_snapshot_path:{acr}@{ver}",
                    "unknown_format",
                    "hard",
                    f"Snapshot {acr}@{ver} has unsafe or out-of-store file_path: {path_err}",
                    target_node_id=rel_node_id,
                    acronym=acr,
                )
            else:
                fn_id, fn_node = state.register_file_node(
                    "catalog:primary",
                    rel_snap,
                    abs_snap,
                    subtype="snapshot_sqlite",
                    subject_scope="catalog",
                    acronym=acr,
                    metadata={"expectedVersionId": ver},
                    check_symlink_ancestors_from=base_dir,
                )
                state.add_edge(rel_node_id, fn_id, "has_file", {"role": "snapshot"})
                state.snapshot_files_by_rel[rel_snap] = fn_id
                snap_info["file_node_id"] = fn_id
                snap_info["file_abs_path"] = abs_snap
                if not fn_node["metadata"].get("isMissing") and not fn_node["metadata"].get("isSymlink"):
                    if fn_node["metadata"].get("fileSha256"):
                        _collect_label_index(state, base_dir, rel_node_id, acr, abs_snap,
                                             fn_node["metadata"]["fileSha256"])
                    snap_sc = state.check_sqlite_sidecars(
                        abs_snap, "catalog:primary", rel_snap, target_node_id=fn_id, acronym=acr
                    )
                    ok_sql, sql_err = _check_snapshot_sqlite(abs_snap, has_sidecar=snap_sc)
                    if not ok_sql:
                        state.add_blocker(
                            f"hard:invalid_snapshot_sqlite:{fn_id}",
                            "unknown_format",
                            "hard",
                            f"Snapshot file for {acr}@{ver} is not a valid snapshot SQLite ({sql_err})",
                            target_node_id=fn_id,
                            acronym=acr,
                        )

        # 5. Wire version_tag roots (latest and all custom tags).
        for acr, tag, ver in all_tags:
            tag_root = f"root:catalog_tag:{acr}:{tag}"
            state.add_node({
                "node_id": tag_root,
                "node_kind": "retention_root",
                "subtype": "catalog_tag",
                "acronym": acr,
                "authority": None,
                "release_id": ver,
                "candidate_id": None,
                "canonical_iri": None,
                "effective_time": None,
                "physical_id": None,
                "subject_scope": "catalog",
                "is_artifact": 0,
                "catalog_reachable": 1,
                "approval_protected": 0,
                "classification": "context",
                "metadata": {"hardRoot": True, "tag": tag},
            })
            rel_id = f"release:{acr}@{ver}"
            if (acr, ver) in state.catalog_snapshots:
                state.add_edge(tag_root, rel_id, "points_to_release", {"tag": tag})
            else:
                state.add_blocker(
                    f"hard:dangling_tag:{acr}:{tag}",
                    "missing_bytes",
                    "hard",
                    f"Catalog tag {acr}:{tag} points to missing snapshot version {ver}",
                    target_node_id=f"source:{acr}" if f"source:{acr}" in state.nodes else None,
                    acronym=acr,
                )

        # 6. Check per-acronym identity consistency (reused acronyms / partial snapshot_identity / cross-provider).
        for acr, s_list in sorted(snaps_by_acronym.items()):
            held_versions = {s["version_id"] for s in s_list}
            reviewed_versions = identities_by_acronym.get(acr, set())
            src_row = state.catalog_sources.get(acr, {})
            if reviewed_versions and reviewed_versions != held_versions:
                missing_v = sorted(held_versions - reviewed_versions)
                state.add_blocker(
                    f"hard:incomplete_snapshot_identity:{acr}",
                    "conflicting_identity",
                    "hard",
                    f"Source {acr} has snapshot_identity rows for {len(reviewed_versions)}/{len(held_versions)} "
                    f"held versions (incomplete identity review)",
                    target_node_id=f"source:{acr}",
                    acronym=acr,
                    detail={"missingVersions": missing_v},
                )
            if reviewed_versions:
                latest_v = state.catalog_latest.get(acr)
                if latest_v and (acr, latest_v) in snap_identities:
                    if snap_identities[(acr, latest_v)]["iri"] != src_row.get("iri"):
                        state.add_blocker(
                            f"hard:latest_identity_mismatch:{acr}",
                            "conflicting_identity",
                            "hard",
                            f"Source {acr} latest snapshot_identity IRI disagrees with ontology_source.iri",
                            target_node_id=f"source:{acr}",
                            acronym=acr,
                        )
            # Multiple backends on one acronym without complete snapshot_identity rows indicates possible reuse/conflict.
            if len(backends_by_acronym[acr]) > 1 and reviewed_versions != held_versions:
                state.add_blocker(
                    f"hard:multi_backend_unreviewed:{acr}",
                    "conflicting_identity",
                    "hard",
                    f"Source {acr} holds snapshots from multiple authorities "
                    f"({sorted(backends_by_acronym[acr])}) without complete per-version snapshot_identity coverage",
                    target_node_id=f"source:{acr}",
                    acronym=acr,
                    detail={"authorities": sorted(backends_by_acronym[acr])},
                )

        # 7. Link cross-acronym shared content hashes and within-acronym re-extraction supersession.
        for ver, pairs in sorted(snaps_by_version_id.items()):
            if len(pairs) > 1:
                for i, (a1, v1) in enumerate(pairs):
                    for a2, v2 in pairs[i + 1:]:
                        state.add_edge(f"release:{a1}@{v1}", f"release:{a2}@{v2}", "shares_content_hash", {"versionId": ver})
                        state.add_edge(f"release:{a2}@{v2}", f"release:{a1}@{v1}", "shares_content_hash", {"versionId": ver})

        for (acr, fhash), group in sorted(snaps_by_acr_filehash.items()):
            if len(group) > 1:
                ordered = sorted(group, key=lambda s: (str(s["ingested_at"] or ""), s["version_id"]))
                newest = ordered[-1]
                for older in ordered[:-1]:
                    state.add_edge(
                        older["node_id"],
                        newest["node_id"],
                        "superseded_by",
                        {"fileHash": fhash},
                    )

        # 8. Load optional snapshot_property_enrichment lineage.
        if _table_exists(db, "snapshot_property_enrichment"):
            for row in db.execute(
                "SELECT acronym, old_version, new_version FROM snapshot_property_enrichment ORDER BY acronym, old_version"
            ):
                old_id = f"release:{row['acronym']}@{row['old_version']}"
                new_id = f"release:{row['acronym']}@{row['new_version']}"
                if old_id in state.nodes and new_id in state.nodes:
                    state.add_edge(new_id, old_id, "property_enrichment", {"acronym": row["acronym"]})

        # 9. Load optional ingest_event audit history and link raw download archives.
        if _table_exists(db, "ingest_event"):
            ev_cols = _table_columns(db, "ingest_event")
            sel_ev = [
                "id" if "id" in ev_cols else "CAST(rowid AS TEXT) AS id",
                "acronym",
                "version_id" if "version_id" in ev_cols else "NULL AS version_id",
                "kind" if "kind" in ev_cols else "'ingest' AS kind",
                "status" if "status" in ev_cols else "'unknown' AS status",
                "backend" if "backend" in ev_cols else "NULL AS backend",
                "submission_id" if "submission_id" in ev_cols else "NULL AS submission_id",
                "declared_version" if "declared_version" in ev_cols else "NULL AS declared_version",
                "released_at" if "released_at" in ev_cols else "NULL AS released_at",
                "completed_at" if "completed_at" in ev_cols else "NULL AS completed_at",
                "raw_file_path" if "raw_file_path" in ev_cols else "NULL AS raw_file_path",
                "raw_file_hash" if "raw_file_hash" in ev_cols else "NULL AS raw_file_hash",
                "error_type" if "error_type" in ev_cols else "NULL AS error_type",
            ]
            for row in db.execute(f"SELECT {', '.join(sel_ev)} FROM ingest_event ORDER BY acronym, id"):
                ev_id = f"ingest_event:{row['id']}"
                acr = row["acronym"]
                ver = row["version_id"]
                state.add_node({
                    "node_id": ev_id,
                    "node_kind": "ingest_event",
                    "subtype": f"{row['kind']}:{row['status']}",
                    "acronym": acr,
                    "authority": row["backend"],
                    "release_id": ver,
                    "candidate_id": None,
                    "canonical_iri": None,
                    "effective_time": row["completed_at"] or row["released_at"],
                    "physical_id": None,
                    "subject_scope": "catalog",
                    "is_artifact": 0,
                    "catalog_reachable": 0,
                    "approval_protected": 0,
                    "classification": "context",
                    "metadata": {
                        "kind": row["kind"],
                        "status": row["status"],
                        "submissionId": row["submission_id"],
                        "rawFileHash": row["raw_file_hash"],
                        "errorType": row["error_type"],
                    },
                })
                rel_node = f"release:{acr}@{ver}" if ver else None
                if rel_node and rel_node in state.nodes:
                    state.add_edge(ev_id, rel_node, "ingest_produces", {"kind": row["kind"], "status": row["status"]})
                raw_path = row["raw_file_path"]
                if raw_path:
                    abs_raw, rel_raw, raw_err = _safe_catalog_relative(base_dir, raw_path)
                    if abs_raw is None or rel_raw is None:
                        state.add_blocker(
                            f"hard:unsafe_raw_path:{row['id']}",
                            "unknown_format",
                            "hard",
                            f"Ingest event {row['id']} has unsafe raw_file_path: {raw_err}",
                            target_node_id=rel_node if (rel_node and rel_node in state.nodes) else None,
                            acronym=acr,
                        )
                    else:
                        fn_id, fn_node = state.register_file_node(
                            "catalog:primary",
                            rel_raw,
                            abs_raw,
                            subtype="raw_archive",
                            subject_scope="shared" if (rel_node and rel_node in state.nodes) else "staged",
                            acronym=acr,
                            metadata={"rawFileHash": row["raw_file_hash"]},
                            check_symlink_ancestors_from=base_dir,
                        )
                        state.add_edge(ev_id, fn_id, "raw_provenance", {"eventId": row["id"]})
                        if rel_node and rel_node in state.nodes:
                            state.add_edge(rel_node, fn_id, "raw_provenance", {"eventId": row["id"]})
                        # Verify archived download hash when bytes exist and hash is recorded.
                        if (
                            row["raw_file_hash"]
                            and not fn_node["metadata"].get("isMissing")
                            and not fn_node["metadata"].get("isSymlink")
                        ):
                            try:
                                actual_raw_sha = archived_download_sha256(abs_raw)
                                if actual_raw_sha != row["raw_file_hash"]:
                                    state.add_blocker(
                                        f"hard:raw_hash_mismatch:{fn_id}",
                                        "hash_mismatch",
                                        "hard",
                                        f"Retained raw archive digest mismatch for {acr} (expected {row['raw_file_hash'][:12]})",
                                        target_node_id=fn_id,
                                        acronym=acr,
                                    )
                            except (OSError, EOFError, gzip.BadGzipFile):
                                state.add_blocker(
                                    f"hard:corrupt_raw_archive:{fn_id}",
                                    "unknown_format",
                                    "hard",
                                    f"Retained raw archive for {acr} cannot be decompressed or read",
                                    target_node_id=fn_id,
                                    acronym=acr,
                                )

        # 10. Compute RefreshState.inventory equivalent baseline per acronym for staging staleness checks.
        if _table_exists(db, "ingest_event"):
            ev_cols = _table_columns(db, "ingest_event")
            has_full_ev = {"raw_file_hash", "backend", "kind", "status", "completed_at", "submission_id"} <= ev_cols
        else:
            has_full_ev = False
        if has_full_ev and {"backend", "file_hash", "submission_id", "format"} <= snap_cols:
            for row in db.execute("""
                SELECT s.acronym, s.version_id, coalesce(s.backend,'unknown') backend,
                  coalesce((SELECT e.raw_file_hash FROM ingest_event e
                    WHERE e.acronym=s.acronym AND e.version_id=s.version_id AND e.backend=s.backend
                      AND e.kind='ingest' AND e.status='succeeded' AND e.raw_file_hash IS NOT NULL
                    ORDER BY rtrim(e.completed_at,'Z') DESC, e.rowid DESC LIMIT 1), s.file_hash) raw_hash,
                  max(coalesce(s.submission_id,0), coalesce((SELECT max(e.submission_id) FROM ingest_event e
                    WHERE e.acronym=s.acronym AND e.version_id=s.version_id AND e.backend=s.backend
                      AND e.kind='ingest' AND e.status='succeeded'),0)) submission,
                  coalesce(s.format,'OWL') fmt
                FROM snapshot s JOIN version_tag t USING(acronym,version_id) WHERE t.tag='latest'
            """):
                state.catalog_live_baseline[row["acronym"]] = (
                    row["version_id"], row["backend"], row["raw_hash"], row["submission"], row["fmt"]
                )
        else:
            for acr, ver in state.catalog_latest.items():
                s = state.catalog_snapshots.get((acr, ver))
                if s:
                    state.catalog_live_baseline[acr] = (
                        ver, s["backend"] or "unknown", s["file_hash"], s["submission_id"] or 0, s["format"] or "OWL"
                    )

    # 11. Collect optional search-index.sqlite.
    if search_index_path is not None:
        _collect_search_index(state, search_index_path)

    # 12. Scan snapshots/ directory tree iteratively without following symlinks.
    if snap_dir.is_symlink():
        state.register_file_node(
            "catalog:primary",
            snap_dir.name,
            snap_dir,
            subtype="snapshots_root",
            subject_scope="catalog",
        )
    elif snap_dir.is_dir():
        _scan_snapshots_tree(state, base_dir, snap_dir)


def _collect_search_index(state: CollectionState, index_path: Path) -> None:
    if index_path.is_symlink():
        state.add_blocker(
            "hard:symlink:search_index",
            "symlink_path",
            "hard",
            "Configured search-index path is a symbolic link",
        )
        return
    if not index_path.is_file():
        state.add_blocker(
            "hard:missing:search_index",
            "missing_bytes",
            "hard",
            "Configured search-index file is missing",
        )
        return
    rec = state.record_input_file("search_index/" + index_path.name, index_path)
    state.register_root(
        "search_index",
        "search_index",
        index_path.name,
        digest_val=rec["sha256"],
        metadata={"sizeBytes": rec["sizeBytes"]},
    )
    has_sc = state.check_sqlite_sidecars(index_path, "search_index", index_path.name)
    try:
        with closing(open_ro_sqlite(index_path, immutable=has_sc)) as db:
            if not _table_exists(db, "indexed_snapshot"):
                state.add_blocker(
                    "hard:unknown_format:search_index",
                    "unknown_format",
                    "hard",
                    "Search index database lacks indexed_snapshot table",
                )
                return
            for row in db.execute(
                "SELECT acronym, version_id, term_count, indexed_at FROM indexed_snapshot ORDER BY acronym"
            ):
                acr, ver = row["acronym"], row["version_id"]
                idx_root = f"root:search_index:{acr}"
                state.add_node({
                    "node_id": idx_root,
                    "node_kind": "retention_root",
                    "subtype": "search_index",
                    "acronym": acr,
                    "authority": None,
                    "release_id": ver,
                    "candidate_id": None,
                    "canonical_iri": None,
                    "effective_time": row["indexed_at"],
                    "physical_id": None,
                    "subject_scope": "catalog",
                    "is_artifact": 0,
                    "catalog_reachable": 1,
                    "approval_protected": 0,
                    "classification": "context",
                    "metadata": {"hardRoot": True, "termCount": row["term_count"], "indexedAt": row["indexed_at"]},
                })
                rel_id = f"release:{acr}@{ver}"
                if (acr, ver) in state.catalog_snapshots:
                    state.add_edge(idx_root, rel_id, "indexed_release", {"indexedAt": row["indexed_at"]})
                    if has_sc:
                        state.add_blocker(
                            f"hard:index_sidecar:{rel_id}",
                            "interrupted_publication",
                            "hard",
                            "Search index has active SQLite journal/WAL sidecar",
                            target_node_id=rel_id,
                            acronym=acr,
                        )
                else:
                    state.add_blocker(
                        f"hard:index_missing_release:{acr}@{ver}",
                        "unresolvable_version",
                        "hard",
                        f"Search index serves {acr}@{ver} which is absent from the primary catalog",
                        target_node_id=f"source:{acr}" if f"source:{acr}" in state.nodes else None,
                        acronym=acr,
                        detail={"indexedVersionId": ver},
                    )
    except (sqlite3.Error, ValueError, OSError) as exc:
        state.add_blocker(
            "hard:corrupt:search_index",
            "unknown_format",
            "hard",
            f"Search index could not be read: {exc.__class__.__name__}",
        )


def _collect_label_index(state: CollectionState, base: Path, owner: str, acronym: str,
                         snapshot: Path, source_hash: str) -> None:
    """Bind the optional SnapshotLabelIndex pair to its exact retained source."""
    parent = snapshot.parent / ".label-index"
    if parent.is_symlink() or not parent.is_dir():
        return
    index = parent / (snapshot.name + ".fts5")
    sums = index.with_name(index.name + ".sha256")
    if not any(os.path.lexists(path) for path in (index, sums)):
        return
    pair = []
    for path, role in ((index, "label_index"), (sums, "label_index_manifest")):
        node_id, node = state.register_file_node(
            "catalog:primary", path.relative_to(base).as_posix(), path,
            subtype=role, subject_scope="catalog", acronym=acronym,
            check_symlink_ancestors_from=base,
        )
        state.add_edge(owner, node_id, "has_file", {"role": role})
        pair.append(node["metadata"])
    index_hash = pair[0].get("fileSha256")
    # Match the Java reader's two lower-case hashes and final newline, without
    # reopening a potentially untrusted or oversize manifest.
    expected = sha256_bytes(f"{source_hash}\n{index_hash}\n".encode("ascii"))
    if not index_hash or pair[1].get("fileSha256") != expected:
        state.add_blocker(
            f"hard:invalid_label_index:{owner}", "invalid_label_index", "hard",
            "Label index or digest file is missing or does not match the snapshot",
            target_node_id=owner, acronym=acronym,
        )


def _scan_snapshots_tree(state: CollectionState, base_dir: Path, snap_dir: Path) -> None:
    """Iteratively scan snapshots/ without following symlinks, linking shared raw archives & orphans."""
    root_id = "catalog:primary"
    try:
        rel_prefix = snap_dir.resolve().relative_to(base_dir).as_posix()
    except ValueError:
        root_id = "snapshots:explicit"
        rel_prefix = "snapshots"
        state.register_root(root_id, "snapshots", snap_dir.name)

    stack: list[tuple[Path, str]] = [(snap_dir, rel_prefix)]
    visited_dirs: set[tuple[int, int]] = set()
    working_copies: list[tuple[str, Path, str, str | None]] = []

    while stack:
        cur_dir, cur_rel = stack.pop()
        try:
            dir_st = os.lstat(cur_dir)
        except OSError:
            continue
        dir_key = (dir_st.st_dev, dir_st.st_ino)
        if dir_key in visited_dirs:
            continue
        visited_dirs.add(dir_key)

        try:
            entries = sorted(os.scandir(cur_dir), key=lambda e: e.name)
        except OSError as exc:
            state.add_blocker(
                f"hard:unreadable_dir:{cur_rel}",
                "unknown_format",
                "hard",
                f"Directory {cur_rel} could not be listed ({exc.__class__.__name__})",
            )
            continue

        for entry in entries:
            entry_path = Path(entry.path)
            entry_rel = f"{cur_rel}/{entry.name}" if cur_rel else entry.name
            rel_parts = entry_rel.split("/")
            acronym_hint = rel_parts[1] if len(rel_parts) >= 3 and rel_parts[0] == "snapshots" else None
            in_raw = "raw" in rel_parts[2:]

            if entry.is_symlink():
                state.register_file_node(
                    root_id,
                    entry_rel,
                    entry_path,
                    subtype="symlink_entry",
                    subject_scope="staged",
                    acronym=acronym_hint,
                )
                continue

            if entry.is_dir(follow_symlinks=False):
                # Check OntologyArchive .unpacked directories
                if in_raw and entry.name.endswith(".unpacked"):
                    _scan_unpacked_archive(state, root_id, entry_path, entry_rel, acronym_hint)
                else:
                    stack.append((entry_path, entry_rel))
                continue

            abs_key = os.path.normpath(os.path.abspath(str(entry_path)))
            name = entry.name
            if abs_key in state._abs_to_file_node:
                # Even if already registered via ingest_event, ensure every release matching
                # this raw file_hash links to the shared archive node.
                if in_raw:
                    m_raw_existing = RAW_HASH_RE.fullmatch(name)
                    if m_raw_existing and acronym_hint:
                        fn_existing = state._abs_to_file_node[abs_key]
                        for rel_node in state.raw_hash_to_releases.get((acronym_hint, m_raw_existing.group(1)), ()):
                            state.add_edge(rel_node, fn_existing, "raw_provenance", {"matchedBy": "file_hash"})
                continue
            # SQLite sidecars / interrupted publication temp files
            if any(name.endswith(s) for s in SIDECAR_SUFFIXES) or name.endswith(".sqlite.tmp") or (
                name.startswith(".publish-") and name.endswith(".tmp")
            ):
                fn_id, _ = state.register_file_node(
                    root_id,
                    entry_rel,
                    entry_path,
                    subtype="interrupted_temp",
                    subject_scope="staged",
                    acronym=acronym_hint,
                )
                state.add_blocker(
                    f"hard:interrupted_publication:{root_id}/{entry_rel}",
                    "interrupted_publication",
                    "hard",
                    f"Interrupted publication artifact detected at {entry_rel}",
                    target_node_id=fn_id,
                    acronym=acronym_hint,
                )
                continue

            # Raw archives and working copies under snapshots/<ACRONYM>/raw/
            if in_raw:
                m_raw = RAW_HASH_RE.fullmatch(name)
                m_work = WORKING_COPY_RE.fullmatch(name)
                if m_raw:
                    raw_hash = m_raw.group(1)
                    owners = state.raw_hash_to_releases.get((acronym_hint or "", raw_hash), [])
                    fn_id, _ = state.register_file_node(
                        root_id,
                        entry_rel,
                        entry_path,
                        subtype="raw_archive" if owners else "unreferenced_raw",
                        subject_scope="shared" if owners else "staged",
                        acronym=acronym_hint,
                        metadata={"rawFileHash": raw_hash},
                    )
                    for rel_node in owners:
                        state.add_edge(rel_node, fn_id, "raw_provenance", {"matchedBy": "file_hash"})
                    continue
                if m_work:
                    orig_name = m_work.group(1)
                    fn_id, _ = state.register_file_node(
                        root_id,
                        entry_rel,
                        entry_path,
                        subtype="working_copy",
                        subject_scope="staged",
                        acronym=acronym_hint,
                        metadata={"expectedOriginal": orig_name},
                    )
                    working_copies.append((fn_id, entry_path.with_name(orig_name), entry_rel, acronym_hint))
                    continue

            # Unreferenced .sqlite file under snapshots/
            if name.endswith(".sqlite") and not in_raw:
                fn_id, _ = state.register_file_node(
                    root_id,
                    entry_rel,
                    entry_path,
                    subtype="orphan_sqlite",
                    subject_scope="staged",
                    acronym=acronym_hint,
                )
                orph_sc = state.check_sqlite_sidecars(entry_path, root_id, entry_rel, target_node_id=fn_id, acronym=acronym_hint)
                ok_sql, sql_err = _check_snapshot_sqlite(entry_path, has_sidecar=orph_sc)
                if not ok_sql:
                    state.add_blocker(
                        f"hard:unknown_sqlite:{fn_id}",
                        "unknown_format",
                        "hard",
                        f"Unreferenced SQLite file {entry_rel} is not a valid snapshot ({sql_err})",
                        target_node_id=fn_id,
                        acronym=acronym_hint,
                    )
                continue

            # Any other unrecognized file under snapshots/ -> unknown_format blocker!
            fn_id, _ = state.register_file_node(
                root_id,
                entry_rel,
                entry_path,
                subtype="unknown_file",
                subject_scope="staged",
                acronym=acronym_hint,
            )
            state.add_blocker(
                f"hard:unknown_format:{root_id}/{entry_rel}",
                "unknown_format",
                "hard",
                f"Unrecognized file format in snapshots tree at {entry_rel}",
                target_node_id=fn_id,
                acronym=acronym_hint,
            )

    # Link working copies to their original archives; block if original archive is missing!
    for wc_id, orig_path, wc_rel, acr in working_copies:
        orig_abs_key = os.path.normpath(os.path.abspath(str(orig_path)))
        if orig_abs_key in state._abs_to_file_node and not orig_path.is_symlink():
            state.add_edge(wc_id, state._abs_to_file_node[orig_abs_key], "working_copy_of", {})
        else:
            state.add_blocker(
                f"hard:working_copy_missing_original:{wc_id}",
                "missing_bytes",
                "hard",
                f"Working copy {wc_rel} has no original download archive beside it",
                target_node_id=wc_id,
                acronym=acr,
            )


def _scan_unpacked_archive(
    state: CollectionState,
    root_id: str,
    unpacked_dir: Path,
    unpacked_rel: str,
    acronym_hint: str | None,
) -> None:
    """Inspect an OntologyArchive.expand() .unpacked directory read-only."""
    manifest_path = unpacked_dir / LEGACY_ARCHIVE_MANIFEST
    manifest_valid = False
    if manifest_path.is_file() and not manifest_path.is_symlink():
        try:
            obj = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(obj, dict) and isinstance(obj.get("root"), str) and isinstance(obj.get("files"), list):
                manifest_valid = True
        except (OSError, ValueError):
            manifest_valid = False

    stack = [(unpacked_dir, unpacked_rel)]
    while stack:
        cur, rel = stack.pop()
        for entry in sorted(os.scandir(cur), key=lambda e: e.name):
            ep = Path(entry.path)
            erel = f"{rel}/{entry.name}"
            if entry.is_symlink():
                state.register_file_node(root_id, erel, ep, subtype="symlink_entry", subject_scope="staged", acronym=acronym_hint)
            elif entry.is_dir(follow_symlinks=False):
                stack.append((ep, erel))
            else:
                fn_id, _ = state.register_file_node(
                    root_id, erel, ep, subtype="working_copy", subject_scope="staged", acronym=acronym_hint
                )
                if not manifest_valid:
                    state.add_blocker(
                        f"hard:corrupt_unpacked:{fn_id}",
                        "unknown_format",
                        "hard",
                        f"Expanded ontology archive {unpacked_rel} lacks a valid {LEGACY_ARCHIVE_MANIFEST}",
                        target_node_id=fn_id,
                        acronym=acronym_hint,
                    )


def collect_additional_catalogs(
    state: CollectionState,
    additional_catalogs: list[Path],
    rollback_roots: list[Path],
    *,
    discover_backups_dir: bool = True,
) -> None:
    """Collect rollback and sibling catalogs referencing snapshots (mirrors SnapshotReferences.java)."""
    candidates: list[tuple[str, Path]] = []
    seen_real: set[str] = set()
    if state.primary_catalog_dir is not None:
        # Exclude primary catalog itself from rollback catalogs
        for p in additional_catalogs:
            candidates.append(("additional_catalog", p))
    else:
        for p in additional_catalogs:
            candidates.append(("additional_catalog", p))

    # Auto-discover backups/ beside primary catalog (matching SnapshotReferences.java line 53)
    if discover_backups_dir and state.primary_catalog_dir is not None:
        backups_dir = state.primary_catalog_dir / "backups"
        if backups_dir.is_dir() and not backups_dir.is_symlink():
            for entry in sorted(os.scandir(backups_dir), key=lambda e: e.name):
                ep = Path(entry.path)
                name_low = entry.name.lower()
                if any(name_low.endswith(s) for s in SIDECAR_SUFFIXES):
                    continue
                if entry.is_symlink():
                    state.register_file_node(
                        "catalog:primary",
                        f"backups/{entry.name}",
                        ep,
                        subtype="rollback_symlink",
                        subject_scope="catalog",
                    )
                    continue
                if entry.is_file(follow_symlinks=False) and (
                    CATALOG_NAME_RE.fullmatch(name_low) or (name_low.startswith("catalog") and name_low.endswith(".bak"))
                ):
                    candidates.append(("rollback_catalog", ep))

    # Walk explicit rollback_roots (non-recursive + 1 level, symlink-safe)
    for idx, rroot in enumerate(rollback_roots):
        root_id = f"rollback:{idx}"
        if rroot.is_symlink():
            state.add_blocker(
                f"hard:symlink:{root_id}",
                "symlink_path",
                "hard",
                f"Rollback root {root_id} is a symbolic link",
            )
            continue
        if not rroot.is_dir():
            state.add_blocker(
                f"hard:missing:{root_id}",
                "missing_bytes",
                "hard",
                f"Rollback root {root_id} does not exist or is not a directory",
            )
            continue
        state.register_root(root_id, "rollback_root", rroot.name)
        for entry in sorted(os.scandir(rroot), key=lambda e: e.name):
            ep = Path(entry.path)
            name_low = entry.name.lower()
            if entry.is_symlink():
                state.register_file_node(root_id, entry.name, ep, subtype="rollback_symlink", subject_scope="catalog")
                continue
            if not entry.is_file(follow_symlinks=False):
                continue
            if any(name_low.endswith(s) for s in SIDECAR_SUFFIXES):
                continue
            if CATALOG_NAME_RE.fullmatch(name_low) or (name_low.startswith("catalog") and name_low.endswith(".bak")):
                candidates.append(("rollback_catalog", ep))
            elif name_low.endswith(".json"):
                _collect_rollback_manifest(state, root_id, ep)

    for idx, (role, cat_path) in enumerate(candidates):
        if cat_path.is_symlink():
            state.add_blocker(
                f"hard:symlink:{role}:{idx}",
                "symlink_path",
                "hard",
                f"Additional/rollback catalog #{idx} is a symbolic link",
            )
            continue
        if not cat_path.is_file():
            state.add_blocker(
                f"hard:missing:{role}:{idx}",
                "missing_bytes",
                "hard",
                f"Additional/rollback catalog #{idx} does not exist",
            )
            continue
        real_key = os.path.normpath(os.path.abspath(str(cat_path)))
        if real_key in seen_real:
            continue
        seen_real.add(real_key)

        root_id = f"rollback_catalog:{idx}"
        rec = state.record_input_file(f"{root_id}/{cat_path.name}", cat_path)
        state.register_root(root_id, role, cat_path.name, digest_val=rec["sha256"])
        rb_sc = state.check_sqlite_sidecars(cat_path, root_id, cat_path.name)

        try:
            with closing(open_ro_sqlite(cat_path, immutable=rb_sc)) as db:
                if not _table_exists(db, "snapshot"):
                    if "catalog" in cat_path.name.lower() or role == "additional_catalog":
                        state.add_blocker(
                            f"hard:invalid_rollback_catalog:{root_id}",
                            "unknown_format",
                            "hard",
                            f"Rollback/additional catalog {cat_path.name} lacks snapshot table",
                        )
                    continue

                snap_cols = _table_columns(db, "snapshot")
                has_hash = "file_hash" in snap_cols
                has_backend = "backend" in snap_cols
                rb_identities: dict[tuple[str, str], str | None] = {}
                if _table_exists(db, "snapshot_identity"):
                    for row in db.execute("SELECT acronym, version_id, iri FROM snapshot_identity"):
                        rb_identities[(row["acronym"], row["version_id"])] = row["iri"]

                sel = [
                    "acronym",
                    "version_id",
                    "file_path",
                    "file_hash" if has_hash else "NULL AS file_hash",
                    "backend" if has_backend else "NULL AS backend",
                ]
                for row in db.execute(f"SELECT {', '.join(sel)} FROM snapshot ORDER BY acronym, version_id"):
                    acr, ver, fpath = row["acronym"], row["version_id"], row["file_path"]
                    rb_root = f"root:rollback_catalog:{root_id}:{acr}:{ver}"
                    state.add_node({
                        "node_id": rb_root,
                        "node_kind": "retention_root",
                        "subtype": "rollback_catalog",
                        "acronym": acr,
                        "authority": row["backend"],
                        "release_id": ver,
                        "candidate_id": None,
                        "canonical_iri": rb_identities.get((acr, ver)),
                        "effective_time": None,
                        "physical_id": None,
                        "subject_scope": "catalog",
                        "is_artifact": 0,
                        "catalog_reachable": 1,
                        "approval_protected": 0,
                        "classification": "context",
                        "metadata": {"hardRoot": True, "catalogLabel": cat_path.name, "role": role},
                    })
                    rel_id = f"release:{acr}@{ver}"
                    if (acr, ver) in state.catalog_snapshots:
                        primary_snap = state.catalog_snapshots[(acr, ver)]
                        state.add_edge(rb_root, rel_id, "rollback_ref", {"catalogLabel": cat_path.name})
                        # Detect identity / hash conflict between rollback catalog and primary catalog
                        if row["file_hash"] and primary_snap["file_hash"] and row["file_hash"] != primary_snap["file_hash"]:
                            state.add_blocker(
                                f"hard:rollback_hash_conflict:{root_id}:{acr}@{ver}",
                                "conflicting_identity",
                                "hard",
                                f"Rollback catalog {cat_path.name} records a different file_hash for {acr}@{ver}",
                                target_node_id=rel_id,
                                acronym=acr,
                            )
                        if (acr, ver) in rb_identities and primary_snap.get("has_explicit_identity"):
                            if rb_identities[(acr, ver)] != primary_snap.get("canonical_iri"):
                                state.add_blocker(
                                    f"hard:rollback_identity_conflict:{root_id}:{acr}@{ver}",
                                    "conflicting_identity",
                                    "hard",
                                    f"Rollback catalog {cat_path.name} conflicts on snapshot_identity IRI for {acr}@{ver}",
                                    target_node_id=rel_id,
                                    acronym=acr,
                                )
                    # Also resolve the snapshot file path against rollback dir AND primary store root
                    # (matches SnapshotReferences.java lines 107-109).
                    if fpath:
                        resolved_fn = None
                        for candidate_base in (cat_path.parent, state.primary_catalog_dir):
                            if candidate_base is None:
                                continue
                            abs_f, rel_f, err = _safe_catalog_relative(candidate_base, fpath)
                            if abs_f is None or rel_f is None:
                                continue
                            abs_key = os.path.normpath(os.path.abspath(str(abs_f)))
                            if abs_key in state._abs_to_file_node:
                                resolved_fn = state._abs_to_file_node[abs_key]
                                break
                            if abs_f.exists() or abs_f.is_symlink():
                                resolved_fn, _ = state.register_file_node(
                                    "catalog:primary" if candidate_base == state.primary_catalog_dir else root_id,
                                    rel_f,
                                    abs_f,
                                    subtype="rollback_snapshot",
                                    subject_scope="catalog",
                                    acronym=acr,
                                    check_symlink_ancestors_from=candidate_base,
                                )
                                break
                        if resolved_fn is not None:
                            state.add_edge(rb_root, resolved_fn, "rollback_ref", {"catalogLabel": cat_path.name})
                        elif (acr, ver) not in state.catalog_snapshots:
                            state.add_blocker(
                                f"hard:rollback_missing_file:{root_id}:{acr}@{ver}",
                                "missing_bytes",
                                "hard",
                                f"Rollback catalog {cat_path.name} references missing snapshot {acr}@{ver}",
                                acronym=acr,
                            )
        except (sqlite3.Error, ValueError, OSError) as exc:
            state.add_blocker(
                f"hard:unreadable_rollback_catalog:{root_id}",
                "unknown_format",
                "hard",
                f"Cannot read rollback catalog {cat_path.name}: {exc.__class__.__name__}",
            )


def _collect_rollback_manifest(state: CollectionState, root_id: str, manifest_path: Path) -> None:
    """Parse optional JSON rollback manifest declaring protected releases."""
    rec = state.record_input_file(f"{root_id}/{manifest_path.name}", manifest_path)
    try:
        obj = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state.add_blocker(
            f"hard:corrupt_rollback_manifest:{root_id}/{manifest_path.name}",
            "corrupt_evidence",
            "hard",
            f"Malformed JSON in rollback root: {manifest_path.name}",
        )
        return
    if not isinstance(obj, dict) or not isinstance(obj.get("releases"), list):
        state.add_blocker(
            f"hard:unknown_rollback_manifest:{root_id}/{manifest_path.name}",
            "unknown_format",
            "hard",
            f"Unrecognized rollback manifest format in {manifest_path.name}",
        )
        return
    for item in obj["releases"]:
        if not isinstance(item, dict) or not isinstance(item.get("acronym"), str) or not isinstance(item.get("versionId"), str):
            state.add_blocker(
                f"hard:invalid_rollback_entry:{root_id}/{manifest_path.name}",
                "corrupt_evidence",
                "hard",
                f"Invalid release entry in rollback manifest {manifest_path.name}",
            )
            continue
        acr, ver = item["acronym"], item["versionId"]
        rb_root = f"root:rollback_manifest:{rec['sha256'][:12]}:{acr}:{ver}"
        state.add_node({
            "node_id": rb_root,
            "node_kind": "retention_root",
            "subtype": "rollback_catalog",
            "acronym": acr,
            "authority": None,
            "release_id": ver,
            "candidate_id": None,
            "canonical_iri": None,
            "effective_time": None,
            "physical_id": None,
            "subject_scope": "catalog",
            "is_artifact": 0,
            "catalog_reachable": 1,
            "approval_protected": 0,
            "classification": "context",
            "metadata": {"hardRoot": True, "manifest": manifest_path.name},
        })
        rel_id = f"release:{acr}@{ver}"
        if (acr, ver) in state.catalog_snapshots:
            state.add_edge(rb_root, rel_id, "rollback_ref", {"manifest": manifest_path.name})
        else:
            state.add_blocker(
                f"hard:rollback_manifest_missing:{acr}@{ver}",
                "missing_bytes",
                "hard",
                f"Rollback manifest {manifest_path.name} references missing release {acr}@{ver}",
                acronym=acr,
            )


def collect_usage_inventories(
    state: CollectionState,
    usage_inputs: list[tuple[str, Path]],
) -> None:
    """Collect and cryptographically verify one or more scoped cedar_usage_index.py databases."""
    seen_scopes: set[str] = set()
    for scope, db_path in usage_inputs:
        scope = scope.strip()
        if not scope:
            raise ValueError("Usage inventory scope must be non-empty")
        if scope in seen_scopes:
            raise ValueError(f"Duplicate usage inventory scope supplied: {scope!r}")
        seen_scopes.add(scope)

        root_id = f"usage:{scope}"
        # Note: cedar_usage_index.py writes active.sqlite as a symlink to <corpus_id>.sqlite in the same directory.
        # Allow a single local sibling symlink ONLY when pointing inside the same directory to a regular .sqlite file;
        # reject any symlink escaping the directory!
        actual_path = db_path
        if db_path.is_symlink():
            resolved = db_path.resolve()
            if resolved.parent != db_path.parent.resolve() or not resolved.is_file():
                state.register_root(root_id, "usage_inventory", scope, scope=scope, status="error")
                state.usage_scopes[scope] = _empty_scope_summary(scope, root_id, "invalid")
                state.add_blocker(
                    f"hard:symlink_usage:{scope}",
                    "symlink_path",
                    "hard",
                    f"Usage inventory path for scope {scope!r} is an escaping symlink",
                    scope=scope,
                )
                continue
            actual_path = resolved

        if not actual_path.is_file():
            state.register_root(root_id, "usage_inventory", scope, scope=scope, status="error")
            state.usage_scopes[scope] = _empty_scope_summary(scope, root_id, "invalid")
            state.add_blocker(
                f"hard:missing_usage:{scope}",
                "missing_bytes",
                "hard",
                f"Usage inventory file for scope {scope!r} does not exist",
                scope=scope,
            )
            continue

        rec = state.record_input_file(f"{root_id}/{actual_path.name}", actual_path)
        u_sc = state.check_sqlite_sidecars(actual_path, root_id, actual_path.name)

        try:
            with closing(open_ro_sqlite(actual_path, immutable=u_sc)) as db:
                if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise ValueError("Usage inventory failed quick_check")
                if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise ValueError("Usage inventory failed foreign_key_check")
                row = db.execute("SELECT id, manifest, created, summary FROM corpus").fetchone()
                if row is None:
                    raise ValueError("Usage inventory missing corpus metadata row")
                corpus_id = row["id"]
                manifest = json.loads(row["manifest"])
                recorded_summary = json.loads(row["summary"])
                created_at = row["created"]

                if sha256_bytes(encoded(manifest).encode("utf-8")) != corpus_id:
                    raise ValueError("Usage inventory corpus digest mismatch")
                if manifest.get("scope") != scope:
                    raise ValueError(
                        f"Usage inventory declared scope {manifest.get('scope')!r} differs from selected scope {scope!r}"
                    )
                actual_summary = dict(_usage_summarize(db), logicalDigest=_usage_logical_digest(db))
                if actual_summary != recorded_summary:
                    raise ValueError("Usage inventory logical rows differ from recorded summary")

                missing_bodies = db.execute(
                    "SELECT count(*) FROM artifact_revision WHERE sha256 IS NULL"
                ).fetchone()[0]

                # Stream constraint_source rows to verify entry bindings and aggregate without storing
                # any sensitive artifact IDs, template keys, or field definitions!
                pin_agg: dict[tuple[str, str], dict[str, set[int] | int]] = {}
                floating_agg: dict[str, dict[str, set[int] | int]] = {}
                unresolvable_agg: dict[tuple[str, str], int] = defaultdict(int)
                invalid_acronyms: dict[str, int] = defaultdict(int)
                exact_pin_refs = 0
                floating_refs = 0
                unpinned_refs = 0
                unresolvable_refs = 0
                invalid_refs = 0

                cursor = db.execute("""
                    SELECT f.revision, s.field, s.acronym, s.version, s.binding, s.entry
                    FROM constraint_source s
                    JOIN field_occurrence f USING(field)
                    ORDER BY s.field, s.kind, s.ordinal
                """)
                for rev_id, field_id, acr, ver, mode, raw_entry in cursor:
                    entry = json.loads(raw_entry)
                    if _binding_of_entry(entry) != (ver, mode):
                        raise ValueError("Stored binding differs from constraint entry")
                    if not acr:
                        invalid_refs += 1
                        continue
                    # Check explicit sourceSystem / sourceIri conflicts if present in entry
                    src_sys = entry.get("sourceSystem")
                    src_iri = entry.get("sourceIri")
                    if acr in state.catalog_sources:
                        cat_src = state.catalog_sources[acr]
                        if isinstance(src_iri, str) and src_iri.strip() and cat_src.get("iri"):
                            if src_iri.strip() != cat_src["iri"]:
                                state.add_blocker(
                                    f"hard:usage_source_iri_conflict:{scope}:{acr}",
                                    "conflicting_identity",
                                    "hard",
                                    f"Usage inventory scope {scope!r} references {acr} with conflicting sourceIri",
                                    target_node_id=f"source:{acr}",
                                    acronym=acr,
                                    scope=scope,
                                )

                    if mode == "declared":
                        if (acr, ver) in state.catalog_snapshots:
                            exact_pin_refs += 1
                            snap = state.catalog_snapshots[(acr, ver)]
                            if isinstance(src_sys, str) and src_sys.strip() and snap.get("backend"):
                                if src_sys.strip().lower() != str(snap["backend"]).lower():
                                    state.add_blocker(
                                        f"hard:usage_authority_conflict:{scope}:{acr}@{ver}",
                                        "conflicting_identity",
                                        "hard",
                                        f"Usage pin in scope {scope!r} names authority {src_sys!r} for {acr}@{ver} "
                                        f"but catalog holds {snap['backend']!r}",
                                        target_node_id=f"release:{acr}@{ver}",
                                        acronym=acr,
                                        scope=scope,
                                    )
                            bucket = pin_agg.get((acr, ver))
                            if bucket is None:
                                bucket = {"refs": 0, "fields": set(), "revisions": set()}
                                pin_agg[(acr, ver)] = bucket
                            bucket["refs"] = int(bucket["refs"]) + 1
                            bucket["fields"].add(field_id)
                            bucket["revisions"].add(rev_id)
                        else:
                            unresolvable_refs += 1
                            unresolvable_agg[(acr, str(ver))] += 1
                    elif mode in ("floating", "unpinned"):
                        if mode == "floating":
                            floating_refs += 1
                        else:
                            unpinned_refs += 1
                        bucket = floating_agg.get(acr)
                        if bucket is None:
                            bucket = {"refs": 0, "fields": set(), "revisions": set(), "floating": 0, "unpinned": 0}
                            floating_agg[acr] = bucket
                        bucket["refs"] = int(bucket["refs"]) + 1
                        bucket[mode] = int(bucket[mode]) + 1
                        bucket["fields"].add(field_id)
                        bucket["revisions"].add(rev_id)
                    else:
                        invalid_refs += 1
                        invalid_acronyms[acr] += 1

                # Emit privacy-safe usage pin roots (aggregate counts only, zero artifact keys/IDs!).
                for (acr, ver), bucket in sorted(pin_agg.items()):
                    pin_root = f"root:usage_pin:{scope}:{corpus_id[:12]}:{acr}:{ver}"
                    state.add_node({
                        "node_id": pin_root,
                        "node_kind": "retention_root",
                        "subtype": "usage_pin",
                        "acronym": acr,
                        "authority": None,
                        "release_id": ver,
                        "candidate_id": None,
                        "canonical_iri": None,
                        "effective_time": created_at,
                        "physical_id": None,
                        "subject_scope": "catalog",
                        "is_artifact": 0,
                        "catalog_reachable": 0,
                        "approval_protected": 0,
                        "classification": "context",
                        "metadata": {
                            "hardRoot": True,
                            "scope": scope,
                            "corpusId": corpus_id,
                            "referenceCount": bucket["refs"],
                            "fieldCount": len(bucket["fields"]),
                            "artifactCount": len(bucket["revisions"]),
                        },
                    })
                    state.add_edge(
                        pin_root,
                        f"release:{acr}@{ver}",
                        "pins_release",
                        {"scope": scope, "referenceCount": bucket["refs"], "artifactCount": len(bucket["revisions"])},
                    )

                # Emit floating / unpinned reference roots linking to source and current latest tag.
                for acr, bucket in sorted(floating_agg.items()):
                    fl_root = f"root:usage_floating:{scope}:{corpus_id[:12]}:{acr}"
                    state.add_node({
                        "node_id": fl_root,
                        "node_kind": "retention_root",
                        "subtype": "usage_floating",
                        "acronym": acr,
                        "authority": None,
                        "release_id": None,
                        "candidate_id": None,
                        "canonical_iri": None,
                        "effective_time": created_at,
                        "physical_id": None,
                        "subject_scope": "catalog",
                        "is_artifact": 0,
                        "catalog_reachable": 0,
                        "approval_protected": 0,
                        "classification": "context",
                        "metadata": {
                            "hardRoot": False,  # tracks moving latest; protects current latest via catalog_tag
                            "floatingRoot": True,
                            "scope": scope,
                            "corpusId": corpus_id,
                            "floatingRefs": bucket["floating"],
                            "unpinnedRefs": bucket["unpinned"],
                            "fieldCount": len(bucket["fields"]),
                            "artifactCount": len(bucket["revisions"]),
                        },
                    })
                    src_id = f"source:{acr}"
                    if src_id in state.nodes:
                        state.add_edge(fl_root, src_id, "floating_source", {"scope": scope, "refs": bucket["refs"]})
                        latest_tag = f"root:catalog_tag:{acr}:latest"
                        if latest_tag in state.nodes:
                            state.add_edge(fl_root, latest_tag, "follows_latest", {"scope": scope})

                # Unresolvable declared versions -> hard blockers (never ignored!).
                for (acr, ver), cnt in sorted(unresolvable_agg.items()):
                    declared_matches = state.catalog_declared_index.get((acr, ver), [])
                    code = "ambiguous_alias" if len(declared_matches) > 1 else "unresolvable_version"
                    summary = (
                        f"Scope {scope!r} declared version for {acr} matches {len(declared_matches)} snapshots "
                        f"by declared_version label (ambiguous; not an exact content hash)"
                        if len(declared_matches) > 1
                        else f"Scope {scope!r} has {cnt} unresolvable declared version reference(s) for {acr}"
                    )
                    src_id = f"source:{acr}" if f"source:{acr}" in state.nodes else None
                    ver_tag = sha256_bytes(ver.encode("utf-8"))[:12]
                    state.add_blocker(
                        f"hard:{code}:{scope}:{acr}:{ver_tag}",
                        code,
                        "hard",
                        summary,
                        target_node_id=src_id,
                        acronym=acr,
                        scope=scope,
                        detail={"referenceCount": cnt, "declaredLabelMatchCount": len(declared_matches)},
                    )
                    for matched_ver in declared_matches:
                        state.add_blocker(
                            f"hard:{code}_snap:{scope}:{acr}:{matched_ver}:{ver_tag}",
                            code,
                            "hard",
                            summary,
                            target_node_id=f"release:{acr}@{matched_ver}",
                            acronym=acr,
                            scope=scope,
                            detail={"referenceCount": cnt},
                        )

                # Invalid version bindings -> hard blockers on source.
                for acr, cnt in sorted(invalid_acronyms.items()):
                    src_id = f"source:{acr}" if f"source:{acr}" in state.nodes else None
                    state.add_blocker(
                        f"hard:invalid_version_binding:{scope}:{acr}",
                        "invalid_version_binding",
                        "hard",
                        f"Scope {scope!r} has {cnt} malformed version binding(s) for {acr}",
                        target_node_id=src_id,
                        acronym=acr,
                        scope=scope,
                        detail={"referenceCount": cnt},
                    )

                scope_status = "partial" if (actual_summary["diagnostic"] or missing_bodies) else "complete"
                state.register_root(
                    root_id,
                    "usage_inventory",
                    scope,
                    scope=scope,
                    status=scope_status,
                    digest_val=rec["sha256"],
                    metadata={
                        "corpusId": corpus_id,
                        "logicalDigest": actual_summary["logicalDigest"],
                        "capturedAt": created_at,
                        "kinds": manifest.get("kinds"),
                    },
                )
                state.usage_scopes[scope] = {
                    "scope": scope,
                    "root_id": root_id,
                    "status": scope_status,
                    "corpus_id": corpus_id,
                    "captured_at": created_at,
                    "age_days": None,
                    "artifact_count": actual_summary["artifact_revision"],
                    "field_count": actual_summary["field_occurrence"],
                    "exact_pin_refs": exact_pin_refs,
                    "floating_refs": floating_refs,
                    "unpinned_refs": unpinned_refs,
                    "unresolvable_refs": unresolvable_refs,
                    "invalid_refs": invalid_refs,
                    "diagnostic_count": actual_summary["diagnostic"],
                    "missing_body_count": missing_bodies,
                }
        except (sqlite3.Error, ValueError, OSError, KeyError, TypeError) as exc:
            state.register_root(root_id, "usage_inventory", scope, scope=scope, status="error", digest_val=rec["sha256"])
            state.usage_scopes[scope] = _empty_scope_summary(scope, root_id, "invalid")
            state.add_blocker(
                f"hard:corrupt_usage:{scope}",
                "incomplete_usage_inventory",
                "coverage",
                f"Usage inventory for scope {scope!r} failed verification: {exc}",
                scope=scope,
            )


def _empty_scope_summary(scope: str, root_id: str, status: str) -> dict[str, Any]:
    return {
        "scope": scope,
        "root_id": root_id,
        "status": status,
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


def _candidate_fingerprint(acronym: str, base_version: str, cat_sha: str, snap_sha: str, raw_sha: str) -> str:
    return sha256_bytes("\n".join([acronym, base_version, cat_sha, snap_sha, raw_sha]).encode("utf-8"))


def collect_refresh_dirs(state: CollectionState, refresh_dirs: list[Path]) -> None:
    """Collect refresh state.sqlite, retained candidates/<64hex>, and .pending-* work directories."""
    for idx, rdir in enumerate(refresh_dirs):
        root_id = f"refresh:{idx}"
        if rdir.is_symlink():
            state.add_blocker(
                f"hard:symlink:{root_id}",
                "symlink_path",
                "hard",
                f"Refresh directory #{idx} is a symbolic link",
            )
            continue
        if not rdir.is_dir():
            state.add_blocker(
                f"hard:missing:{root_id}",
                "missing_bytes",
                "hard",
                f"Refresh directory #{idx} does not exist",
            )
            continue
        state.register_root(root_id, "refresh_dir", rdir.name)

        # 1. Read state.sqlite (without ever acquiring writer.lock!).
        checks: dict[str, dict[str, Any]] = {}
        state_db = rdir / "state.sqlite"
        if state_db.is_symlink():
            state.register_file_node(root_id, "state.sqlite", state_db, subtype="refresh_state", subject_scope="staged")
        elif state_db.is_file():
            state.record_input_file(f"{root_id}/state.sqlite", state_db)
            st_sc = state.check_sqlite_sidecars(state_db, root_id, "state.sqlite")
            try:
                with closing(open_ro_sqlite(state_db, immutable=st_sc)) as db:
                    if not _table_exists(db, "checks"):
                        state.add_blocker(
                            f"hard:invalid_refresh_state:{root_id}",
                            "unknown_format",
                            "hard",
                            f"Refresh state.sqlite in {root_id} lacks checks table",
                        )
                    else:
                        for row in db.execute("SELECT acronym, entry FROM checks ORDER BY acronym"):
                            acr = row["acronym"]
                            entry = json.loads(row["entry"])
                            checks[acr] = entry
                            res = entry.get("result") or {}
                            if res.get("status") == "Ready" and res.get("validationRevision") != 1:
                                state.add_blocker(
                                    f"hard:needs_revalidation:{root_id}:{acr}",
                                    "candidate_needs_revalidation",
                                    "hard",
                                    f"Refresh check for {acr} is Ready with legacy validationRevision "
                                    f"(demoted pending revalidation)",
                                    acronym=acr,
                                )
            except (sqlite3.Error, ValueError, OSError, KeyError) as exc:
                state.add_blocker(
                    f"hard:corrupt_refresh_state:{root_id}",
                    "unknown_format",
                    "hard",
                    f"Cannot read refresh state.sqlite in {root_id}: {exc.__class__.__name__}",
                )

        # 2. Scan candidates/ directory iteratively (symlink-safe).
        cand_root = rdir / "candidates"
        if cand_root.is_symlink():
            state.register_file_node(root_id, "candidates", cand_root, subtype="symlink_entry", subject_scope="staged")
            continue
        if not cand_root.is_dir():
            continue

        for entry in sorted(os.scandir(cand_root), key=lambda e: e.name):
            ep = Path(entry.path)
            erel = f"candidates/{entry.name}"
            if entry.is_symlink():
                state.register_file_node(root_id, erel, ep, subtype="symlink_entry", subject_scope="staged")
                continue

            # In-progress staging work directories (.pending-* or stage-*)
            if entry.is_dir(follow_symlinks=False) and (
                entry.name.startswith(".pending-") or entry.name.startswith("stage-")
            ):
                _collect_pending_workdir(state, root_id, ep, erel)
                continue

            # Completed candidate directory (<64-hex fingerprint>)
            if entry.is_dir(follow_symlinks=False) and HEX64_RE.fullmatch(entry.name):
                _collect_staged_candidate(state, root_id, ep, erel, entry.name, checks)
                continue

            # Unexpected directory or file under candidates/
            if entry.is_file(follow_symlinks=False):
                fn_id, _ = state.register_file_node(
                    root_id, erel, ep, subtype="unknown_staging_file", subject_scope="staged"
                )
                state.add_blocker(
                    f"hard:unknown_staging:{root_id}/{erel}",
                    "unknown_format",
                    "hard",
                    f"Unrecognized file under refresh candidates/: {erel}",
                    target_node_id=fn_id,
                )
            elif entry.is_dir(follow_symlinks=False):
                # Walk unexpected subdir so its bytes are accounted for as blocked_unknown!
                _register_unknown_dir(state, root_id, ep, erel)


def _collect_pending_workdir(state: CollectionState, root_id: str, pdir: Path, rel: str) -> None:
    """Collect a .pending-* or stage-* work directory matching StagingArea.java semantics."""
    pw_id = f"pending_work:{root_id}:{pdir.name}"
    owner_file = pdir / ".worker-pid"
    has_valid_pid = False
    owner_pid: int | None = None
    eff_time: str | None = None

    if owner_file.is_file() and not owner_file.is_symlink():
        try:
            st = os.lstat(owner_file)
            eff_time = _mtime_utc(st)
            pid_val = int(owner_file.read_text(encoding="utf-8").strip())
            if pid_val > 0:
                has_valid_pid = True
                owner_pid = pid_val
        except (OSError, ValueError):
            has_valid_pid = False
    else:
        try:
            eff_time = _mtime_utc(os.lstat(pdir))
        except OSError:
            eff_time = None

    state.add_node({
        "node_id": pw_id,
        "node_kind": "pending_work",
        "subtype": "pending_staging",
        "acronym": None,
        "authority": None,
        "release_id": None,
        "candidate_id": None,
        "canonical_iri": None,
        "effective_time": eff_time,
        "physical_id": None,
        "subject_scope": "staged",
        "is_artifact": 1,
        "catalog_reachable": 0,
        "approval_protected": 0,
        "classification": "blocked_unknown",
        "metadata": {
            "dirname": pdir.name,
            "hasValidOwnerPid": has_valid_pid,
            "ownerPid": owner_pid,
            "pidLive": False,  # deterministic offline evaluation uses policy asOf + abandonedPendingDays
        },
    })

    # Register every file inside the pending directory (symlink-safe).
    stack = [(pdir, rel)]
    while stack:
        cur, crel = stack.pop()
        for entry in sorted(os.scandir(cur), key=lambda e: e.name):
            ep = Path(entry.path)
            erel = f"{crel}/{entry.name}"
            if entry.is_symlink():
                fn_id, _ = state.register_file_node(
                    root_id, erel, ep, subtype="pending_file", subject_scope="staged"
                )
                state.add_edge(pw_id, fn_id, "has_file", {"role": "pending"})
            elif entry.is_dir(follow_symlinks=False):
                stack.append((ep, erel))
            else:
                fn_id, _ = state.register_file_node(
                    root_id, erel, ep, subtype="pending_file", subject_scope="staged"
                )
                state.add_edge(pw_id, fn_id, "has_file", {"role": "pending"})


def _register_unknown_dir(state: CollectionState, root_id: str, udir: Path, rel: str) -> None:
    stack = [(udir, rel)]
    while stack:
        cur, crel = stack.pop()
        for entry in sorted(os.scandir(cur), key=lambda e: e.name):
            ep = Path(entry.path)
            erel = f"{crel}/{entry.name}"
            if entry.is_symlink():
                state.register_file_node(root_id, erel, ep, subtype="symlink_entry", subject_scope="staged")
            elif entry.is_dir(follow_symlinks=False):
                stack.append((ep, erel))
            else:
                fn_id, _ = state.register_file_node(
                    root_id, erel, ep, subtype="unknown_staging_file", subject_scope="staged"
                )
                state.add_blocker(
                    f"hard:unknown_staging:{root_id}/{erel}",
                    "unknown_format",
                    "hard",
                    f"Unrecognized directory entry under refresh candidates/: {erel}",
                    target_node_id=fn_id,
                )


def _collect_staged_candidate(
    state: CollectionState,
    root_id: str,
    cdir: Path,
    rel: str,
    fingerprint: str,
    checks: dict[str, dict[str, Any]],
) -> None:
    """Collect a retained 64-hex staged candidate directory, preserving candidate_id distinct from release_id."""
    cand_id = f"candidate:{fingerprint}"
    try:
        dir_eff_time = _mtime_utc(os.lstat(cdir))
    except OSError:
        dir_eff_time = None

    state.add_node({
        "node_id": cand_id,
        "node_kind": "candidate",
        "subtype": "staged_candidate",
        "acronym": None,
        "authority": None,
        "release_id": None,
        "candidate_id": fingerprint,
        "canonical_iri": None,
        "effective_time": dir_eff_time,
        "physical_id": None,
        "subject_scope": "staged",
        "is_artifact": 1,
        "catalog_reachable": 0,
        "approval_protected": 0,
        "classification": "reviewable_if_unreferenced",
        "metadata": {"rootId": root_id, "relPath": rel},
    })

    # Walk and register every file in the candidate directory (symlink-safe).
    stack = [(cdir, rel)]
    while stack:
        cur, crel = stack.pop()
        for entry in sorted(os.scandir(cur), key=lambda e: e.name):
            ep = Path(entry.path)
            erel = f"{crel}/{entry.name}"
            if entry.is_symlink():
                fn_id, _ = state.register_file_node(
                    root_id, erel, ep, subtype="candidate_file", subject_scope="staged"
                )
                state.add_edge(cand_id, fn_id, "has_file", {"role": "candidate"})
            elif entry.is_dir(follow_symlinks=False):
                stack.append((ep, erel))
            else:
                fn_id, _ = state.register_file_node(
                    root_id, erel, ep, subtype="candidate_file", subject_scope="staged"
                )
                state.add_edge(cand_id, fn_id, "has_file", {"role": "candidate"})
                if any(entry.name.endswith(s) for s in SIDECAR_SUFFIXES) or entry.name.endswith(".tmp"):
                    state.add_blocker(
                        f"hard:interrupted_candidate:{cand_id}:{entry.name}",
                        "interrupted_publication",
                        "hard",
                        f"Candidate {fingerprint[:12]} contains journal/temp artifact {entry.name}",
                        target_node_id=cand_id,
                    )

    cat_file = cdir / "catalog.sqlite"
    if cat_file.is_symlink() or not cat_file.is_file():
        state.add_blocker(
            f"hard:corrupt_candidate_no_catalog:{cand_id}",
            "corrupt_staging_candidate",
            "hard",
            f"Staged candidate {fingerprint[:12]} lacks a regular catalog.sqlite",
            target_node_id=cand_id,
        )
        return

    try:
        with closing(open_ro_sqlite(cat_file)) as db:
            rows = db.execute("""
                SELECT s.acronym, s.version_id, s.file_path, s.file_hash, s.submission_id,
                       coalesce(s.backend, 'bioportal') backend, s.ingested_at, s.released_at,
                       e.raw_file_path
                FROM snapshot s
                JOIN version_tag v USING(acronym, version_id)
                JOIN ingest_event e USING(acronym, version_id)
                WHERE v.tag='latest' AND e.status='succeeded'
            """).fetchall()
            if len(rows) != 1:
                state.add_blocker(
                    f"hard:ambiguous_candidate_prov:{cand_id}",
                    "corrupt_staging_candidate",
                    "hard",
                    f"Staged candidate {fingerprint[:12]} expected 1 succeeded latest provenance row, found {len(rows)}",
                    target_node_id=cand_id,
                )
                return
            row = rows[0]
            acr = row["acronym"]
            ver = row["version_id"]
            backend = row["backend"]
            cand_iri = None
            if _table_exists(db, "ontology_source") and "iri" in _table_columns(db, "ontology_source"):
                ir_row = db.execute("SELECT iri FROM ontology_source WHERE acronym=?", (acr,)).fetchone()
                if ir_row:
                    cand_iri = ir_row["iri"]
    except (sqlite3.Error, ValueError, OSError) as exc:
        state.add_blocker(
            f"hard:unreadable_candidate_catalog:{cand_id}",
            "corrupt_staging_candidate",
            "hard",
            f"Staged candidate {fingerprint[:12]} catalog unreadable: {exc.__class__.__name__}",
            target_node_id=cand_id,
        )
        return

    # Update candidate node identity (keeping candidate_id != release_id explicitly!).
    cnode = state.nodes[cand_id]
    cnode["acronym"] = acr
    cnode["authority"] = backend
    cnode["release_id"] = ver
    cnode["canonical_iri"] = cand_iri
    if row["ingested_at"] or row["released_at"]:
        cnode["effective_time"] = row["ingested_at"] or row["released_at"]

    # Resolve snapshot and raw files strictly inside cdir.
    snap_abs, _, snap_err = _safe_catalog_relative(cdir, row["file_path"])
    raw_abs, _, raw_err = _safe_catalog_relative(cdir, row["raw_file_path"])
    if (
        snap_err or raw_err or snap_abs is None or raw_abs is None
        or _has_symlink_component(cdir, snap_abs) or _has_symlink_component(cdir, raw_abs)
        or not snap_abs.is_file() or not raw_abs.is_file()
    ):
        state.add_blocker(
            f"hard:corrupt_candidate_files:{cand_id}",
            "corrupt_staging_candidate",
            "hard",
            f"Staged candidate {fingerprint[:12]} for {acr} is missing or has unsafe snapshot/raw files",
            target_node_id=cand_id,
            acronym=acr,
        )
        return

    cat_sha = file_sha256(cat_file)
    snap_sha = file_sha256(snap_abs)
    raw_sha = file_sha256(raw_abs)

    cand_meta = {
        "fingerprint": fingerprint,
        "root_id": root_id,
        "acronym": acr,
        "version": ver,
        "backend": backend,
        "upstream_file_hash": row["file_hash"],
        "submission_id": row["submission_id"],
        "catalog_sha": cat_sha,
        "sqlite_sha": snap_sha,
        "raw_sha": raw_sha,
        "canonical_iri": cand_iri,
        "verified_against_any_base": False,
        "matched_active_check": False,
    }
    state.candidates[fingerprint] = cand_meta
    cnode["metadata"].update({
        "catalogSha256": cat_sha,
        "sqliteSha256": snap_sha,
        "rawSha256": raw_sha,
        "submissionId": row["submission_id"],
    })

    if f"source:{acr}" in state.nodes:
        state.add_edge(f"source:{acr}", cand_id, "stages_for_source", {"candidateVersionId": ver})

    # Check ontology identity conflict against live catalog (RefreshCandidate.java line 89).
    if acr in state.catalog_sources:
        live_iri = state.catalog_sources[acr].get("iri")
        if live_iri and cand_iri and live_iri != cand_iri:
            state.add_blocker(
                f"hard:candidate_identity_changed:{cand_id}",
                "conflicting_identity",
                "hard",
                f"Staged candidate {fingerprint[:12]} for {acr} changes canonical ontology IRI",
                target_node_id=cand_id,
                acronym=acr,
            )

    # Check collision with live baseline or historical catalog snapshot (cedar_staged_impact.py line 100).
    if (acr, ver) in state.catalog_snapshots:
        state.add_edge(cand_id, f"release:{acr}@{ver}", "collides_with_history", {"versionId": ver})
        cnode["metadata"]["historyCollision"] = True
        state.add_blocker(
            f"hard:candidate_history_collision:{cand_id}",
            "candidate_history_collision",
            "hard",
            f"Staged candidate {fingerprint[:12]} version {ver[:12]} collides with an existing catalog release of {acr}",
            target_node_id=cand_id,
            acronym=acr,
        )

    # Check against state.sqlite check entry for this acronym.
    check_entry = checks.get(acr)
    if check_entry:
        src = check_entry.get("source") or {}
        res = check_entry.get("result") or {}
        base_ver = src.get("version")
        if isinstance(base_ver, str) and _candidate_fingerprint(acr, base_ver, cat_sha, snap_sha, raw_sha) == fingerprint:
            cand_meta["verified_against_any_base"] = True
            live_base = state.catalog_live_baseline.get(acr)
            src_tuple = (src.get("version"), src.get("provider"), src.get("rawHash"), src.get("submission"), src.get("format"))
            baseline_current = live_base is not None and live_base == src_tuple
            upstream_match = (
                backend == "epa"
                or (backend == "bioportal" and str(row["submission_id"]) == str(res.get("upstream")))
                or (backend not in ("bioportal", "epa") and row["file_hash"] == res.get("upstream"))
            )
            status = res.get("status")
            if baseline_current and status in ("Ready", "Review") and res.get("candidate") == ver and upstream_match:
                cand_meta["matched_active_check"] = True
                if status == "Ready" and res.get("validationRevision") == 1 and res.get("approval") == fingerprint:
                    appr_root = f"root:staging_approval:{acr}:{fingerprint}"
                    state.add_node({
                        "node_id": appr_root,
                        "node_kind": "retention_root",
                        "subtype": "staging_approval",
                        "acronym": acr,
                        "authority": backend,
                        "release_id": ver,
                        "candidate_id": fingerprint,
                        "canonical_iri": cand_iri,
                        "effective_time": cnode["effective_time"],
                        "physical_id": None,
                        "subject_scope": "staged",
                        "is_artifact": 0,
                        "catalog_reachable": 0,
                        "approval_protected": 1,
                        "classification": "context",
                        "metadata": {"hardRoot": True, "source": "refresh_state_ready", "validationRevision": 1},
                    })
                    state.add_edge(appr_root, cand_id, "approves_candidate", {"status": "Ready"})
                    cnode["approval_protected"] = 1
                elif status == "Ready" and res.get("validationRevision") != 1:
                    # Legacy Ready entry needing revalidation -> keep blocked rather than reviewable!
                    state.add_blocker(
                        f"hard:candidate_needs_revalidation:{cand_id}",
                        "candidate_needs_revalidation",
                        "hard",
                        f"Staged candidate {fingerprint[:12]} for {acr} needs revalidation (legacy validationRevision)",
                        target_node_id=cand_id,
                        acronym=acr,
                    )
                else:
                    act_root = f"root:staging_active:{root_id}:{acr}"
                    state.add_node({
                        "node_id": act_root,
                        "node_kind": "retention_root",
                        "subtype": "staging_active",
                        "acronym": acr,
                        "authority": backend,
                        "release_id": ver,
                        "candidate_id": fingerprint,
                        "canonical_iri": cand_iri,
                        "effective_time": cnode["effective_time"],
                        "physical_id": None,
                        "subject_scope": "staged",
                        "is_artifact": 0,
                        "catalog_reachable": 0,
                        "approval_protected": 0,
                        "classification": "context",
                        "metadata": {"hardRoot": True, "status": status, "reason": res.get("reason")},
                    })
                    state.add_edge(act_root, cand_id, "active_staging_candidate", {"status": status})

    # Also check if fingerprint verifies against ANY historical catalog version of this acronym
    # (for superseded candidates whose live baseline moved forward).
    if not cand_meta["verified_against_any_base"]:
        for (s_acr, s_ver) in state.catalog_snapshots:
            if s_acr == acr and _candidate_fingerprint(acr, s_ver, cat_sha, snap_sha, raw_sha) == fingerprint:
                cand_meta["verified_against_any_base"] = True
                cand_meta["matched_historical_base"] = s_ver
                cnode["metadata"]["supersededFromBaseVersion"] = s_ver
                break


def collect_queue_and_evidence(
    state: CollectionState,
    queue_roots: list[Path],
    evidence_roots: list[Path],
) -> None:
    """Collect queue state, staged-impact receipts, historical comparisons, reviews, and deltas."""
    seen_runs: set[str] = set()
    for idx, qdir in enumerate(queue_roots):
        root_id = f"queue:{idx}"
        if qdir.is_symlink():
            state.add_blocker(f"hard:symlink:{root_id}", "symlink_path", "hard", f"Queue root #{idx} is a symlink")
            continue
        if not qdir.is_dir():
            state.add_blocker(f"hard:missing:{root_id}", "missing_bytes", "hard", f"Queue root #{idx} does not exist")
            continue
        state.register_root(root_id, "queue_root", qdir.name)
        _scan_queue_dir(state, root_id, qdir, seen_runs)

    for idx, edir in enumerate(evidence_roots):
        root_id = f"evidence:{idx}"
        if edir.is_symlink():
            state.add_blocker(f"hard:symlink:{root_id}", "symlink_path", "hard", f"Evidence root #{idx} is a symlink")
            continue
        if not edir.is_dir():
            state.add_blocker(f"hard:missing:{root_id}", "missing_bytes", "hard", f"Evidence root #{idx} does not exist")
            continue
        state.register_root(root_id, "evidence_root", edir.name)
        _scan_evidence_dir(state, root_id, edir, seen_runs)

    # Also wire receipt -> comparison_run edges once both queues and evidence roots are loaded.
    for nid, ndata in list(state.nodes.items()):
        if ndata["node_kind"] == "retention_root" and ndata["subtype"] == "queue_receipt":
            run_id = ndata["metadata"].get("runId")
            if isinstance(run_id, str) and f"root:comparison_run:{run_id}" in state.nodes:
                state.add_edge(nid, f"root:comparison_run:{run_id}", "receipt_run", {"runId": run_id})

    # After receipts have been read, any staged candidate whose fingerprint still fails verification
    # against active state, historical catalog versions, AND receipts is corrupt/tampered!
    for fp, cmeta in sorted(state.candidates.items()):
        if not cmeta["verified_against_any_base"]:
            state.add_blocker(
                f"hard:candidate_fingerprint_unverified:{fp}",
                "corrupt_staging_candidate",
                "hard",
                f"Staged candidate {fp[:12]} for {cmeta['acronym']} does not match RefreshCandidate.fingerprint "
                f"for any known baseline version",
                target_node_id=f"candidate:{fp}",
                acronym=cmeta["acronym"],
            )


def _scan_queue_dir(state: CollectionState, root_id: str, qdir: Path, seen_runs: set[str]) -> None:
    # 1. Read queue.json if present.
    qfile = qdir / "queue.json"
    active_receipts: set[str] = set()
    if qfile.is_symlink():
        state.register_file_node(root_id, "queue.json", qfile, subtype="evidence_symlink", subject_scope="evidence")
    elif qfile.is_file():
        state.record_input_file(f"{root_id}/queue.json", qfile)
        try:
            qdata = json.loads(qfile.read_text(encoding="utf-8"))
            if not isinstance(qdata, dict):
                raise ValueError("queue.json must be a JSON object")
            for acr, job in sorted(qdata.items()):
                if isinstance(job, dict) and isinstance(job.get("receipt"), str):
                    active_receipts.add(job["receipt"])
        except (OSError, ValueError) as exc:
            state.add_blocker(
                f"hard:corrupt_queue_json:{root_id}",
                "corrupt_evidence",
                "hard",
                f"Malformed queue.json in {root_id}: {exc}",
            )

    # 2. Scan top-level <64-hex>.json receipts.
    for entry in sorted(os.scandir(qdir), key=lambda e: e.name):
        ep = Path(entry.path)
        if entry.is_symlink():
            state.register_file_node(root_id, entry.name, ep, subtype="evidence_symlink", subject_scope="evidence")
            continue
        if entry.is_file(follow_symlinks=False):
            if entry.name in ("queue.json", "worker.lock"):
                continue
            if entry.name.endswith(".json") and HEX64_RE.fullmatch(ep.stem):
                _collect_receipt(state, root_id, ep, qdir, ep.stem in active_receipts)
            else:
                state.record_input_file(f"{root_id}/{entry.name}", ep)
                state.add_blocker(
                    f"hard:unknown_queue_file:{root_id}/{entry.name}",
                    "unknown_format",
                    "hard",
                    f"Unrecognized file in queue root {root_id}: {entry.name}",
                )
        elif entry.is_dir(follow_symlinks=False):
            if entry.name == "runs":
                _scan_runs_dir(state, root_id, ep, "runs", seen_runs)
            elif entry.name == "impacts":
                _scan_impacts_dir(state, root_id, ep, "impacts")
            elif entry.name == "reviews":
                _scan_reviews_dir(state, root_id, ep, "reviews")
            elif entry.name == "deltas":
                _scan_deltas_dir(state, root_id, ep, "deltas")


def _scan_evidence_dir(state: CollectionState, root_id: str, edir: Path, seen_runs: set[str]) -> None:
    """Scan an evidence root containing runs/, reviews/, deltas/, impacts/, or top-level receipts/runs."""
    for entry in sorted(os.scandir(edir), key=lambda e: e.name):
        ep = Path(entry.path)
        if entry.is_symlink():
            state.register_file_node(root_id, entry.name, ep, subtype="evidence_symlink", subject_scope="evidence")
            continue
        if entry.is_dir(follow_symlinks=False):
            if entry.name == "runs":
                _scan_runs_dir(state, root_id, ep, "runs", seen_runs)
            elif entry.name == "reviews":
                _scan_reviews_dir(state, root_id, ep, "reviews")
            elif entry.name == "deltas":
                _scan_deltas_dir(state, root_id, ep, "deltas")
            elif entry.name == "impacts":
                _scan_impacts_dir(state, root_id, ep, "impacts")
            elif HEX64_RE.fullmatch(entry.name) and (ep / "manifest.json").is_file():
                _collect_comparison_run(state, root_id, ep, entry.name, seen_runs)
            elif HEX64_RE.fullmatch(entry.name) and (ep / "summary.json").is_file():
                _collect_ontology_delta(state, root_id, ep, entry.name)
            else:
                state.add_blocker(
                    f"hard:unknown_evidence_dir:{root_id}/{entry.name}",
                    "unknown_format",
                    "hard",
                    f"Unrecognized directory in evidence root {root_id}: {entry.name}",
                )
        elif entry.is_file(follow_symlinks=False):
            if entry.name.endswith(".json") and HEX64_RE.fullmatch(ep.stem):
                _collect_receipt(state, root_id, ep, edir, False)
            else:
                state.record_input_file(f"{root_id}/{entry.name}", ep)
                state.add_blocker(
                    f"hard:unknown_evidence_file:{root_id}/{entry.name}",
                    "unknown_format",
                    "hard",
                    f"Unrecognized file in evidence root {root_id}: {entry.name}",
                )


def _collect_receipt(
    state: CollectionState,
    root_id: str,
    receipt_path: Path,
    base_dir: Path,
    is_active_job: bool,
) -> None:
    """Verify and wire a cedar_staged_impact.py <64hex>.json receipt (keeps superseded candidates alive)."""
    receipt_id = receipt_path.stem
    state.record_input_file(f"{root_id}/{receipt_path.name}", receipt_path)
    try:
        obj = json.loads(receipt_path.read_text(encoding="utf-8"))
        if not isinstance(obj, dict):
            raise ValueError("Receipt JSON must be an object")
        if sha256_bytes(encoded(obj).encode("utf-8")) != receipt_id:
            raise ValueError("Receipt self-digest mismatch")
        binding = obj["binding"]
        summary = obj["summary"]
        acr = binding["acronym"]
        baseline = binding["baseline"]
        cand = binding["candidate"]
        source = binding["source"]
        fp = cand["fingerprint"]
        if not HEX64_RE.fullmatch(fp):
            raise ValueError("Invalid candidate fingerprint in receipt")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        state.add_blocker(
            f"hard:corrupt_receipt:{root_id}:{receipt_id}",
            "corrupt_evidence",
            "hard",
            f"Receipt {receipt_id[:12]} failed integrity verification: {exc}",
        )
        return

    rcpt_root = f"root:queue_receipt:{receipt_id}"
    state.add_node({
        "node_id": rcpt_root,
        "node_kind": "retention_root",
        "subtype": "queue_receipt",
        "acronym": acr,
        "authority": source.get("provider"),
        "release_id": baseline.get("version"),
        "candidate_id": fp,
        "canonical_iri": None,
        "effective_time": None,
        "physical_id": None,
        "subject_scope": "evidence",
        "is_artifact": 0,
        "catalog_reachable": 0,
        "approval_protected": 0,
        "classification": "context",
        "metadata": {
            "hardRoot": True,
            "receiptId": receipt_id,
            "activeQueueJob": is_active_job,
            "runId": summary.get("run"),
            "candidateVersionId": cand.get("version"),
            "selectedFingerprint": binding.get("selectedFingerprint"),
        },
    })

    # 1. Link baseline catalog release.
    base_ver = baseline.get("version")
    if isinstance(base_ver, str):
        rel_id = f"release:{acr}@{base_ver}"
        if (acr, base_ver) in state.catalog_snapshots:
            state.add_edge(rcpt_root, rel_id, "receipt_baseline", {"receiptId": receipt_id})
            snap_info = state.catalog_snapshots[(acr, base_ver)]
            if baseline.get("sqlite") and snap_info.get("file_node_id"):
                fn_sha = state.nodes[snap_info["file_node_id"]]["metadata"].get("fileSha256")
                if fn_sha and fn_sha != baseline["sqlite"]:
                    state.add_blocker(
                        f"hard:receipt_baseline_hash_mismatch:{receipt_id}",
                        "hash_mismatch",
                        "hard",
                        f"Receipt {receipt_id[:12]} baseline SQLite digest differs from current catalog file",
                        target_node_id=rel_id,
                        acronym=acr,
                    )
        else:
            state.add_blocker(
                f"hard:receipt_missing_baseline:{receipt_id}",
                "missing_bytes",
                "hard",
                f"Receipt {receipt_id[:12]} references missing baseline release {acr}@{base_ver}",
                acronym=acr,
            )

    # 2. Link staged candidate (even when superseded in state.sqlite!).
    cand_node_id = f"candidate:{fp}"
    if cand_node_id in state.nodes:
        state.add_edge(rcpt_root, cand_node_id, "receipt_candidate", {"receiptId": receipt_id})
        cmeta = state.candidates.get(fp)
        if cmeta:
            # Verify candidate fingerprint using the receipt's recorded source.version!
            src_ver = source.get("version")
            if isinstance(src_ver, str):
                expected_fp = _candidate_fingerprint(
                    acr, src_ver, cmeta["catalog_sha"], cmeta["sqlite_sha"], cmeta["raw_sha"]
                )
                if expected_fp == fp:
                    cmeta["verified_against_any_base"] = True
            if (
                (cand.get("sqlite") and cmeta["sqlite_sha"] != cand["sqlite"])
                or (cand.get("raw") and cmeta["raw_sha"] != cand["raw"])
                or (cand.get("catalog") and cmeta["catalog_sha"] != cand["catalog"])
            ):
                state.add_blocker(
                    f"hard:receipt_candidate_hash_mismatch:{receipt_id}",
                    "hash_mismatch",
                    "hard",
                    f"Receipt {receipt_id[:12]} candidate digests disagree with retained staging bytes",
                    target_node_id=cand_node_id,
                    acronym=acr,
                )
    else:
        state.add_blocker(
            f"hard:receipt_missing_candidate:{receipt_id}",
            "missing_bytes",
            "hard",
            f"Receipt {receipt_id[:12]} references missing staged candidate {fp[:12]} for {acr}",
            acronym=acr,
        )

    # 3. Verify linked run manifest digest if present.
    run_id = summary.get("run")
    if isinstance(run_id, str) and HEX64_RE.fullmatch(run_id):
        run_manifest = base_dir / "runs" / run_id / "manifest.json"
        if run_manifest.is_file() and not run_manifest.is_symlink():
            if obj.get("reportDigest") and file_sha256(run_manifest) != obj["reportDigest"]:
                state.add_blocker(
                    f"hard:receipt_report_mismatch:{receipt_id}",
                    "corrupt_evidence",
                    "hard",
                    f"Receipt {receipt_id[:12]} reportDigest differs from runs/{run_id[:12]}/manifest.json",
                    acronym=acr,
                )
        else:
            state.add_blocker(
                f"hard:receipt_missing_run:{receipt_id}",
                "missing_bytes",
                "hard",
                f"Receipt {receipt_id[:12]} references missing run manifest {run_id[:12]}",
                acronym=acr,
            )


def _scan_runs_dir(state: CollectionState, root_id: str, runs_dir: Path, rel_prefix: str, seen_runs: set[str]) -> None:
    for entry in sorted(os.scandir(runs_dir), key=lambda e: e.name):
        ep = Path(entry.path)
        erel = f"{rel_prefix}/{entry.name}"
        if entry.is_symlink():
            state.register_file_node(root_id, erel, ep, subtype="evidence_symlink", subject_scope="evidence")
            continue
        if entry.is_dir(follow_symlinks=False) and HEX64_RE.fullmatch(entry.name):
            _collect_comparison_run(state, root_id, ep, erel, seen_runs)
        else:
            state.add_blocker(
                f"hard:unknown_run_entry:{root_id}/{erel}",
                "unknown_format",
                "hard",
                f"Unrecognized entry under {root_id}/{erel}",
            )


def _collect_comparison_run(
    state: CollectionState,
    root_id: str,
    run_dir: Path,
    rel_path: str,
    seen_runs: set[str],
) -> None:
    """Verify and wire a cedar_research_replay.py run manifest (baselines, candidates, fixed companions, pins)."""
    run_id = run_dir.name
    manifest_path = run_dir / "manifest.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        state.add_blocker(
            f"hard:missing_run_manifest:{root_id}:{run_id}",
            "corrupt_evidence",
            "hard",
            f"Comparison run {run_id[:12]} lacks a valid manifest.json",
        )
        return
    state.record_input_file(f"{root_id}/{rel_path}/manifest.json", manifest_path)
    try:
        report = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest = report["manifest"]
        if report.get("run") != run_id or sha256_bytes(encoded(manifest).encode("utf-8")) != run_id:
            raise ValueError("Run manifest ID digest mismatch")
        results = report.get("results", {})
        for fname, expected_sha in sorted(results.items()):
            fpath = run_dir / fname
            if fpath.is_symlink() or not fpath.is_file():
                raise ValueError(f"Missing run result file {fname}")
            frec = state.record_input_file(f"{root_id}/{rel_path}/{fname}", fpath)
            if frec["sha256"] != expected_sha:
                raise ValueError(f"Run result digest mismatch for {fname}")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        state.add_blocker(
            f"hard:corrupt_run:{root_id}:{run_id}",
            "corrupt_evidence",
            "hard",
            f"Comparison run {run_id[:12]} failed verification: {exc}",
        )
        return

    if run_id in seen_runs:
        return
    seen_runs.add(run_id)

    acr = manifest.get("acronym")
    before = manifest.get("before") or {}
    after = manifest.get("after") or {}
    run_root = f"root:comparison_run:{run_id}"
    state.add_node({
        "node_id": run_root,
        "node_kind": "retention_root",
        "subtype": "comparison_run",
        "acronym": acr,
        "authority": None,
        "release_id": None,
        "candidate_id": None,
        "canonical_iri": None,
        "effective_time": None,
        "physical_id": None,
        "subject_scope": "evidence",
        "is_artifact": 0,
        "catalog_reachable": 0,
        "approval_protected": 0,
        "classification": "context",
        "metadata": {
            "hardRoot": True,
            "runId": run_id,
            "policy": manifest.get("policy"),
            "scope": (manifest.get("input") or {}).get("scope"),
            "corpusId": manifest.get("corpus"),
            "fixedCompanionCount": len([k for k in before if k != acr]),
        },
    })

    # Link baseline, candidate, and fixed companions!
    for comp_acr, ver in sorted(before.items()):
        rel_id = f"release:{comp_acr}@{ver}"
        rel_kind = "comparison_baseline" if comp_acr == acr else "fixed_companion"
        if (comp_acr, ver) in state.catalog_snapshots:
            state.add_edge(run_root, rel_id, rel_kind, {"runId": run_id})
        else:
            state.add_blocker(
                f"hard:run_missing_{rel_kind}:{run_id}:{comp_acr}@{ver}",
                "missing_bytes",
                "hard",
                f"Comparison run {run_id[:12]} references missing {rel_kind} release {comp_acr}@{ver}",
                acronym=comp_acr,
            )

    for comp_acr, ver in sorted(after.items()):
        if comp_acr != acr and before.get(comp_acr) == ver:
            continue
        rel_id = f"release:{comp_acr}@{ver}"
        rel_kind = "comparison_candidate" if comp_acr == acr else "fixed_companion"
        if (comp_acr, ver) in state.catalog_snapshots:
            state.add_edge(run_root, rel_id, rel_kind, {"runId": run_id})
        else:
            # Might be a staged candidate rather than a catalog release!
            matched_cands = [
                fp for fp, cm in state.candidates.items()
                if cm["acronym"] == comp_acr and cm["version"] == ver
            ]
            if matched_cands:
                for fp in sorted(matched_cands):
                    state.add_edge(run_root, f"candidate:{fp}", "comparison_candidate_staged", {"runId": run_id})
            else:
                state.add_blocker(
                    f"hard:run_missing_after:{run_id}:{comp_acr}@{ver}",
                    "missing_bytes",
                    "hard",
                    f"Comparison run {run_id[:12]} after-release {comp_acr}@{ver} is absent from catalog and staging",
                    acronym=comp_acr,
                )

    # Link all participating pinned snapshots recorded in manifest.snapshots and verify SQLite hashes.
    for snap_entry in manifest.get("snapshots") or []:
        if not isinstance(snap_entry, dict):
            continue
        s_acr, s_ver = snap_entry.get("acronym"), snap_entry.get("version")
        if not isinstance(s_acr, str) or not isinstance(s_ver, str):
            continue
        if snap_entry.get("unavailable"):
            continue
        if (s_acr, s_ver) in state.catalog_snapshots:
            rel_id = f"release:{s_acr}@{s_ver}"
            state.add_edge(run_root, rel_id, "comparison_snapshot", {"runId": run_id})
            snap_info = state.catalog_snapshots[(s_acr, s_ver)]
            if snap_entry.get("sqlite") and snap_info.get("file_node_id"):
                fn_sha = state.nodes[snap_info["file_node_id"]]["metadata"].get("fileSha256")
                if fn_sha and fn_sha != snap_entry["sqlite"]:
                    state.add_blocker(
                        f"hard:run_snapshot_hash_mismatch:{run_id}:{s_acr}@{s_ver}",
                        "hash_mismatch",
                        "hard",
                        f"Comparison run {run_id[:12]} snapshot digest for {s_acr}@{s_ver} differs from disk",
                        target_node_id=rel_id,
                        acronym=s_acr,
                    )

    # Link explicit stagedCandidate if recorded in large-branch manifest.
    staged_info = manifest.get("stagedCandidate")
    if isinstance(staged_info, dict) and isinstance(staged_info.get("fingerprint"), str):
        fp = staged_info["fingerprint"]
        if f"candidate:{fp}" in state.nodes:
            state.add_edge(run_root, f"candidate:{fp}", "comparison_candidate_staged", {"runId": run_id})


def _scan_reviews_dir(state: CollectionState, root_id: str, reviews_dir: Path, rel_prefix: str) -> None:
    """Collect cedar_release_review.py outputs."""
    for entry in sorted(os.scandir(reviews_dir), key=lambda e: e.name):
        ep = Path(entry.path)
        erel = f"{rel_prefix}/{entry.name}"
        if entry.is_symlink():
            state.register_file_node(root_id, erel, ep, subtype="evidence_symlink", subject_scope="evidence")
            continue
        if not entry.is_file(follow_symlinks=False) or not entry.name.endswith(".json"):
            continue
        state.record_input_file(f"{root_id}/{erel}", ep)
        try:
            obj = json.loads(ep.read_text(encoding="utf-8"))
            inputs = obj["inputs"]
            review_id = ep.stem
            if HEX64_RE.fullmatch(review_id) and sha256_bytes(encoded(inputs).encode("utf-8")) != review_id:
                raise ValueError("Review input digest mismatch")
            rev_root = f"root:release_review:{review_id}"
            state.add_node({
                "node_id": rev_root,
                "node_kind": "retention_root",
                "subtype": "release_review",
                "acronym": inputs.get("acronym"),
                "authority": None,
                "release_id": None,
                "candidate_id": None,
                "canonical_iri": None,
                "effective_time": None,
                "physical_id": None,
                "subject_scope": "evidence",
                "is_artifact": 0,
                "catalog_reachable": 0,
                "approval_protected": 0,
                "classification": "context",
                "metadata": {"hardRoot": True, "reviewId": review_id, "runId": inputs.get("run")},
            })
            for rel in inputs.get("releases") or []:
                s_acr, s_ver = rel.get("acronym"), rel.get("version")
                if (s_acr, s_ver) in state.catalog_snapshots:
                    state.add_edge(rev_root, f"release:{s_acr}@{s_ver}", "review_release", {"reviewId": review_id})
        except (OSError, ValueError, KeyError, TypeError) as exc:
            state.add_blocker(
                f"hard:corrupt_review:{root_id}/{erel}",
                "corrupt_evidence",
                "hard",
                f"Release review {entry.name} failed verification: {exc}",
            )


def _scan_deltas_dir(state: CollectionState, root_id: str, deltas_dir: Path, rel_prefix: str) -> None:
    """Collect cedar_ontology_delta.py comparison directories."""
    for entry in sorted(os.scandir(deltas_dir), key=lambda e: e.name):
        ep = Path(entry.path)
        erel = f"{rel_prefix}/{entry.name}"
        if entry.is_symlink():
            state.register_file_node(root_id, erel, ep, subtype="evidence_symlink", subject_scope="evidence")
            continue
        if entry.is_dir(follow_symlinks=False):
            _collect_ontology_delta(state, root_id, ep, erel)


def _collect_ontology_delta(state: CollectionState, root_id: str, ddir: Path, rel_path: str) -> None:
    summary_path = ddir / "summary.json"
    if summary_path.is_symlink() or not summary_path.is_file():
        state.add_blocker(
            f"hard:missing_delta_summary:{root_id}/{rel_path}",
            "corrupt_evidence",
            "hard",
            f"Delta directory {rel_path} lacks summary.json",
        )
        return
    state.record_input_file(f"{root_id}/{rel_path}/summary.json", summary_path)
    try:
        obj = json.loads(summary_path.read_text(encoding="utf-8"))
        inputs = obj["inputs"]
        sources = inputs["sources"]
        delta_id = ddir.name
        d_root = f"root:ontology_delta:{delta_id}"
        acr = inputs.get("acronym")
        state.add_node({
            "node_id": d_root,
            "node_kind": "retention_root",
            "subtype": "ontology_delta",
            "acronym": acr,
            "authority": None,
            "release_id": None,
            "candidate_id": None,
            "canonical_iri": None,
            "effective_time": None,
            "physical_id": None,
            "subject_scope": "evidence",
            "is_artifact": 0,
            "catalog_reachable": 0,
            "approval_protected": 0,
            "classification": "context",
            "metadata": {"hardRoot": True, "deltaId": delta_id},
        })
        for role_key, edge_rel in (("baseline", "delta_baseline"), ("candidate", "delta_candidate")):
            spec = sources.get(role_key)
            if isinstance(spec, dict) and (spec.get("acronym"), spec.get("version")) in state.catalog_snapshots:
                state.add_edge(d_root, f"release:{spec['acronym']}@{spec['version']}", edge_rel, {"deltaId": delta_id})
        fixed = sources.get("fixed") or {}
        if isinstance(fixed, dict):
            for comp_acr, spec in sorted(fixed.items()):
                ver = spec.get("version") if isinstance(spec, dict) else spec
                if isinstance(ver, str) and (comp_acr, ver) in state.catalog_snapshots:
                    state.add_edge(d_root, f"release:{comp_acr}@{ver}", "delta_fixed_companion", {"deltaId": delta_id})
    except (OSError, ValueError, KeyError, TypeError) as exc:
        state.add_blocker(
            f"hard:corrupt_delta:{root_id}/{rel_path}",
            "corrupt_evidence",
            "hard",
            f"Ontology delta {rel_path} failed verification: {exc}",
        )


def _scan_impacts_dir(state: CollectionState, root_id: str, impacts_dir: Path, rel_prefix: str) -> None:
    """Record observation impact attachment files for input staleness & tamper verification."""
    for entry in sorted(os.scandir(impacts_dir), key=lambda e: e.name):
        ep = Path(entry.path)
        erel = f"{rel_prefix}/{entry.name}"
        if entry.is_symlink():
            state.register_file_node(root_id, erel, ep, subtype="evidence_symlink", subject_scope="evidence")
        elif entry.is_file(follow_symlinks=False):
            state.record_input_file(f"{root_id}/{erel}", ep)


def verify_inputs_unchanged(state: CollectionState) -> None:
    """Re-verify every scanned input file remained unchanged during collection (detects concurrent mutation)."""
    for logical_key, expected in sorted(state.input_records.items()):
        live_path = state.input_paths_live[logical_key]
        try:
            st = os.lstat(live_path)
        except FileNotFoundError:
            if expected["kind"] != "missing":
                raise ValueError(f"Input file disappeared during inventory: {logical_key}")
            continue
        if stat.S_ISLNK(st.st_mode):
            if expected["kind"] != "symlink":
                raise ValueError(f"Input file changed type during inventory: {logical_key}")
            cur_digest = sha256_bytes(os.readlink(live_path).encode("utf-8", errors="surrogateescape"))
            if cur_digest != expected["sha256"]:
                raise ValueError(f"Input symlink target changed during inventory: {logical_key}")
        elif stat.S_ISREG(st.st_mode):
            if expected["kind"] != "file" or int(st.st_size) != expected["sizeBytes"]:
                raise ValueError(f"Input file changed during inventory: {logical_key}")
            if file_sha256(live_path) != expected["sha256"]:
                raise ValueError(f"Input file digest changed during inventory: {logical_key}")
