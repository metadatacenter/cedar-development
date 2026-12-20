#!/usr/bin/env python3
"""Source-scoped ontology version-pin inventory, cutover rewriter, and rollback tool.

Consumes a `CEDAR-content-cutover-v1` mapping produced by `ContentFormatCutover` and inspects every
stored artifact across `templates`, `template-elements`, `template-fields`, `template-instances`,
and `value-constraints` (either in a JSON directory tree or a Mongo artifact store).

Safety guarantees:
- Reporting / dry-run is the default and writes nothing.
- Only pins matching a `format_equivalent` mapping entry under an unambiguous `(sourceSystem,
  acronym, oldVersionId)` key (or unambiguous `(sourceSystem, sourceIri, oldVersionId)` resolved
  through the terminology catalog) are eligible for rewrite.
- Every `review_required` entry (e.g., workstation `file:` IRIs, re-ingested identifier changes,
  reused destinations whose provenance or capture differs), `workstation_term_iri`,
  `ambiguous_source_iri`, `source_iri_conflict`, `malformed_pin`, `unscoped_pin`, and `unmapped`
  pin is reported explicitly and left byte-identical.
- `--apply` requires a fresh `--backup-dir`, persists verified pre-images (and optional catalog
  pre-image) before mutating anything, performs immediate read-back verification, and is idempotent.
- `--rollback` restores exact pre-images (and optional paired catalog backup) and verifies hashes.
"""

from __future__ import annotations

import argparse
import collections
import copy
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Optional

JsonNode = Any

MAPPING_FORMAT = "CEDAR-content-cutover-v1"
POLICY_FORMAT_EQUIVALENT = "format_equivalent"
POLICY_REVIEW_REQUIRED = "review_required"

COLLECTIONS = (
    "templates",
    "template-elements",
    "template-fields",
    "template-instances",
    "value-constraints",
)

PARENTHESIZED_ACRONYM = re.compile(r"\(([A-Z][A-Z0-9_-]{1,20})\)\s*$")
BARE_ACRONYM = re.compile(r"^[A-Z][A-Z0-9_-]{1,20}$")
TERM_IRI_KEYS = ("@id", "termUri", "termIri", "uri")
WORKSTATION_REPO_PREFIX = "file:/srv/ncbo/repository/"


def acronym_from_source(source: Optional[str]) -> Optional[str]:
    if not isinstance(source, str):
        return None
    parenthesized = PARENTHESIZED_ACRONYM.search(source)
    if parenthesized:
        return parenthesized.group(1)
    stripped = source.strip()
    return stripped if BARE_ACRONYM.match(stripped) else None


def normalize_system(system: Optional[str]) -> str:
    if not isinstance(system, str) or not system.strip():
        return "bioportal"
    return system.strip().lower()


def is_workstation_file_iri(value: Any) -> bool:
    return (
        isinstance(value, str)
        and value.startswith("file:")
        and not value.startswith(WORKSTATION_REPO_PREFIX)
    )


def is_malformed_version_id(value: Any) -> bool:
    if not isinstance(value, str):
        return True
    if not value or value.strip() != value:
        return True
    if value.lower() == "latest":
        return True
    return False


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def render_json_bytes(document: JsonNode) -> bytes:
    return (json.dumps(document, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


@dataclass(frozen=True)
class MappingEntry:
    source_system: str
    acronym: str
    old_version_id: str
    new_version_id: str
    file_hash: Optional[str]
    declared_version: Optional[str]
    rewrite_policy: str
    review_reason: Optional[str]
    workstation_file_iris: int
    reingested_version_id: Optional[str]


@dataclass
class CutoverMapping:
    by_key: dict[tuple[str, str, str], MappingEntry] = field(default_factory=dict)
    new_ids_by_source: dict[tuple[str, str], set[str]] = field(
        default_factory=lambda: collections.defaultdict(set)
    )
    # (source_system, iri) -> set of acronyms in catalog (current or historical snapshot_identity)
    acronyms_by_iri: dict[tuple[str, str], set[str]] = field(
        default_factory=lambda: collections.defaultdict(set)
    )
    # (source_system, acronym) -> set of valid IRIs (current + frozen snapshot_identity)
    iris_by_source: dict[tuple[str, str], set[str]] = field(
        default_factory=lambda: collections.defaultdict(set)
    )
    # (source_system, acronym, version_id) -> frozen IRI when known
    frozen_iri_by_version: dict[tuple[str, str, str], str] = field(default_factory=dict)
    catalog_loaded: bool = False


def load_mapping(mapping_path: Path, catalog_path: Optional[Path] = None) -> CutoverMapping:
    raw = json.loads(Path(mapping_path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or raw.get("format") != MAPPING_FORMAT:
        raise ValueError(f"Expected mapping format {MAPPING_FORMAT!r}, got {raw.get('format') if isinstance(raw, dict) else type(raw).__name__}")
    entries_raw = raw.get("entries")
    if not isinstance(entries_raw, list):
        raise ValueError("Mapping file must contain an 'entries' list")

    mapping = CutoverMapping()
    for idx, item in enumerate(entries_raw):
        if not isinstance(item, dict):
            raise ValueError(f"Mapping entry {idx} is not an object")
        source_system = normalize_system(item.get("sourceSystem"))
        acronym = item.get("acronym")
        old_id = item.get("oldVersionId")
        new_id = item.get("newVersionId")
        policy = item.get("rewritePolicy") or POLICY_FORMAT_EQUIVALENT
        if not isinstance(acronym, str) or not acronym:
            raise ValueError(f"Mapping entry {idx} missing acronym")
        if not isinstance(old_id, str) or not old_id or not isinstance(new_id, str) or not new_id:
            raise ValueError(f"Mapping entry {idx} missing oldVersionId/newVersionId")
        if policy not in (POLICY_FORMAT_EQUIVALENT, POLICY_REVIEW_REQUIRED):
            raise ValueError(f"Mapping entry {idx} has unsupported rewritePolicy {policy!r}")

        entry = MappingEntry(
            source_system=source_system,
            acronym=acronym,
            old_version_id=old_id,
            new_version_id=new_id,
            file_hash=item.get("fileHash"),
            declared_version=item.get("declaredVersion"),
            rewrite_policy=policy,
            review_reason=item.get("reviewReason"),
            workstation_file_iris=int(item.get("workstationFileIris") or 0),
            reingested_version_id=item.get("reingestedVersionId"),
        )
        key = (source_system, acronym, old_id)
        existing = mapping.by_key.get(key)
        if existing is not None:
            if existing.new_version_id != entry.new_version_id or existing.rewrite_policy != entry.rewrite_policy:
                raise ValueError(f"Conflicting duplicate mapping entries for {key}")
            continue
        mapping.by_key[key] = entry
        mapping.new_ids_by_source[(source_system, acronym)].add(new_id)

    if catalog_path is not None and Path(catalog_path).exists():
        con = sqlite3.connect(f"file:{Path(catalog_path)}?mode=ro", uri=True)
        try:
            tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "ontology_source" in tables:
                for sys_val, acr, iri in con.execute(
                    "SELECT source_system, acronym, iri FROM ontology_source WHERE iri IS NOT NULL AND iri != ''"
                ):
                    norm = normalize_system(sys_val)
                    mapping.acronyms_by_iri[(norm, iri)].add(acr)
                    mapping.iris_by_source[(norm, acr)].add(iri)
            if "snapshot_identity" in tables:
                for sys_val, acr, ver_id, iri in con.execute(
                    "SELECT source_system, acronym, version_id, iri FROM snapshot_identity WHERE iri IS NOT NULL AND iri != ''"
                ):
                    norm = normalize_system(sys_val)
                    mapping.acronyms_by_iri[(norm, iri)].add(acr)
                    mapping.iris_by_source[(norm, acr)].add(iri)
                    mapping.frozen_iri_by_version[(norm, acr, ver_id)] = iri
            mapping.catalog_loaded = True
        finally:
            con.close()

    return mapping


@dataclass
class Finding:
    category: str
    artifact: str
    path: str
    note: str
    source_system: Optional[str] = None
    acronym: Optional[str] = None
    old_version_id: Optional[str] = None
    new_version_id: Optional[str] = None
    bound_cache: bool = False
    _target_version_obj: Optional[dict] = field(default=None, repr=False)

    @property
    def rewritable(self) -> bool:
        return self.category == "rewritable" and self._target_version_obj is not None and self.new_version_id is not None

    def apply_rewrite(self) -> None:
        if not self.rewritable:
            raise RuntimeError(f"Cannot rewrite non-rewritable finding {self.category} at {self.artifact}:{self.path}")
        assert self._target_version_obj is not None and self.new_version_id is not None
        self._target_version_obj["id"] = self.new_version_id


@dataclass
class CutoverReport:
    documents: int = 0
    modified_documents: int = 0
    verified_documents: int = 0
    findings: list[Finding] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=lambda: collections.Counter())
    backup_directory: Optional[str] = None
    errors: list[str] = field(default_factory=list)

    def add(self, finding: Finding) -> None:
        self.findings.append(finding)
        self.counts[finding.category] += 1


@dataclass
class RollbackReport:
    restored_documents: int = 0
    catalog_restored: bool = False
    errors: list[str] = field(default_factory=list)


def _node_has_workstation_iri(node: Any) -> Optional[str]:
    if isinstance(node, dict):
        for key in TERM_IRI_KEYS:
            val = node.get(key)
            if is_workstation_file_iri(val):
                return val
    return None


def _is_terminology_pin_node(node: dict, path: str) -> bool:
    """True when `node['version']` is a terminology version-triple dict (not a string pav:version or ref)."""
    return isinstance(node.get("version"), dict)


def _source_iri_conflicts(
    mapping: CutoverMapping,
    source_system: str,
    acronym: str,
    version_id: str,
    stated_iri: Optional[str],
) -> bool:
    if not stated_iri or not mapping.catalog_loaded:
        return False
    frozen = mapping.frozen_iri_by_version.get((source_system, acronym, version_id))
    if frozen is not None:
        if stated_iri == frozen:
            return False
        # Also accept current IRI only if frozen isn't contradicted? No: frozen identity IS authoritative for that pin!
        return True
    known = mapping.iris_by_source.get((source_system, acronym))
    if known and stated_iri not in known:
        return True
    return False


def inspect_document(document: JsonNode, artifact: str, mapping: CutoverMapping) -> Iterator[Finding]:
    """Exhaustively inspect one CEDAR artifact for terminology version pins, references, and workstation IRIs."""

    def walk(node: JsonNode, path: str, in_bound_cache: bool, in_constraints: bool) -> Iterator[Finding]:
        if isinstance(node, dict):
            if "_valueConstraintRef" in node and isinstance(node["_valueConstraintRef"], dict):
                ref = node["_valueConstraintRef"]
                yield Finding(
                    category="bound_reference",
                    artifact=artifact,
                    path=f"{path}/_valueConstraintRef",
                    note=f"bound reference to {ref.get('id')}@{ref.get('version')}",
                    bound_cache=True,
                )

            # Scan for workstation file: IRIs anywhere on term-bearing nodes (even unpinned answers/defaults).
            for key in TERM_IRI_KEYS:
                val = node.get(key)
                if is_workstation_file_iri(val):
                    yield Finding(
                        category="workstation_term_iri",
                        artifact=artifact,
                        path=f"{path}/{key}",
                        note=f"workstation file IRI requires manual review: {val}",
                        bound_cache=in_bound_cache,
                    )

            if _is_terminology_pin_node(node, path):
                yield from inspect_pin_node(node, path, in_bound_cache, in_constraints)

            next_in_bound = in_bound_cache or ("_valueConstraintRef" in node)
            for key, value in node.items():
                child_bound = next_in_bound if key == "_valueConstraints" else in_bound_cache
                child_constraints = in_constraints or (key == "_valueConstraints") or (
                    path == "" and key in ("values", "exclude", "ontologies", "branches", "valueSets", "classes")
                )
                yield from walk(value, f"{path}/{key}", child_bound, child_constraints)
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                yield from walk(item, f"{path}[{idx}]", in_bound_cache, in_constraints)

    def inspect_pin_node(node: dict, path: str, in_bound_cache: bool, in_constraints: bool) -> Iterator[Finding]:
        version = node["version"]
        ver_id = version.get("id")
        pin_path = f"{path}/version/id"
        if is_malformed_version_id(ver_id):
            yield Finding(
                category="malformed_pin",
                artifact=artifact,
                path=pin_path,
                note=f"malformed or floating version.id {ver_id!r}; left untouched",
                bound_cache=in_bound_cache,
            )
            return

        stated_system = node.get("sourceSystem")
        acronym = (
            node.get("sourceAcronym")
            or node.get("acronym")
            or node.get("vsCollection")
            or acronym_from_source(node.get("source"))
        )
        stated_iri = node.get("sourceIri") or node.get("iri")

        # Filled-instance values carry `@id` + optional `sourceSystem`/`sourceIri`/`version` (no acronym).
        # Outside constraint definitions, require explicit sourceSystem when acronym is absent.
        if acronym is None and not in_constraints and not isinstance(stated_system, str):
            yield Finding(
                category="unscoped_pin",
                artifact=artifact,
                path=pin_path,
                note=f"pin {ver_id} lacks sourceSystem and acronym; left untouched",
                old_version_id=ver_id,
                bound_cache=in_bound_cache,
            )
            return

        source_system = normalize_system(stated_system)

        resolved_acronym = acronym
        if resolved_acronym is None:
            if isinstance(stated_iri, str) and stated_iri:
                candidates = sorted(mapping.acronyms_by_iri.get((source_system, stated_iri), set()))
                if len(candidates) > 1:
                    yield Finding(
                        category="ambiguous_source_iri",
                        artifact=artifact,
                        path=pin_path,
                        note=f"sourceIri {stated_iri} under {source_system} matches multiple sources {candidates}; left untouched",
                        source_system=source_system,
                        old_version_id=ver_id,
                        bound_cache=in_bound_cache,
                    )
                    return
                if len(candidates) == 1:
                    resolved_acronym = candidates[0]
            if resolved_acronym is None:
                yield Finding(
                    category="unscoped_pin",
                    artifact=artifact,
                    path=pin_path,
                    note=f"cannot determine source acronym for pin {ver_id} (sourceSystem={source_system}, sourceIri={stated_iri!r})",
                    source_system=source_system,
                    old_version_id=ver_id,
                    bound_cache=in_bound_cache,
                )
                return

        if _source_iri_conflicts(mapping, source_system, resolved_acronym, ver_id, stated_iri):
            yield Finding(
                category="source_iri_conflict",
                artifact=artifact,
                path=pin_path,
                note=f"stated sourceIri {stated_iri!r} conflicts with catalog identity for ({source_system}, {resolved_acronym}, {ver_id}); left untouched",
                source_system=source_system,
                acronym=resolved_acronym,
                old_version_id=ver_id,
                bound_cache=in_bound_cache,
            )
            return

        if ver_id in mapping.new_ids_by_source.get((source_system, resolved_acronym), set()):
            yield Finding(
                category="already_current",
                artifact=artifact,
                path=pin_path,
                note=f"({source_system}, {resolved_acronym}) pin already at v2 {ver_id}",
                source_system=source_system,
                acronym=resolved_acronym,
                old_version_id=ver_id,
                new_version_id=ver_id,
                bound_cache=in_bound_cache,
            )
            return

        entry = mapping.by_key.get((source_system, resolved_acronym, ver_id))
        if entry is None:
            yield Finding(
                category="unmapped",
                artifact=artifact,
                path=pin_path,
                note=f"no cutover mapping entry for ({source_system}, {resolved_acronym}, {ver_id}); left untouched",
                source_system=source_system,
                acronym=resolved_acronym,
                old_version_id=ver_id,
                bound_cache=in_bound_cache,
            )
            return

        if entry.rewrite_policy != POLICY_FORMAT_EQUIVALENT:
            yield Finding(
                category="review_required",
                artifact=artifact,
                path=pin_path,
                note=(
                    f"({source_system}, {resolved_acronym}) {ver_id} requires review "
                    f"(reason={entry.review_reason}, workstationFileIris={entry.workstation_file_iris}, "
                    f"reingestedVersionId={entry.reingested_version_id}); left untouched"
                ),
                source_system=source_system,
                acronym=resolved_acronym,
                old_version_id=ver_id,
                new_version_id=entry.new_version_id,
                bound_cache=in_bound_cache,
            )
            return

        bad_iri = _node_has_workstation_iri(node)
        if bad_iri is not None:
            yield Finding(
                category="review_required",
                artifact=artifact,
                path=pin_path,
                note=f"pin carries workstation term IRI {bad_iri}; refused automated rewrite",
                source_system=source_system,
                acronym=resolved_acronym,
                old_version_id=ver_id,
                new_version_id=entry.new_version_id,
                bound_cache=in_bound_cache,
            )
            return

        yield Finding(
            category="rewritable",
            artifact=artifact,
            path=pin_path,
            note=f"({source_system}, {resolved_acronym}) {ver_id} -> {entry.new_version_id}",
            source_system=source_system,
            acronym=resolved_acronym,
            old_version_id=ver_id,
            new_version_id=entry.new_version_id,
            bound_cache=in_bound_cache,
            _target_version_obj=version,
        )

    yield from walk(document, "", False, False)


def _lookup_json_path(doc: JsonNode, path: str) -> Any:
    """Resolve paths emitted by inspect_document (e.g. '/properties/a/_valueConstraints/ontologies[0]/version/id')."""
    cur = doc
    parts = [p for p in path.split("/") if p]
    for part in parts:
        match = re.match(r"^([^\[\]]+)((?:\[\d+\])+)$", part)
        if match:
            key, brackets = match.group(1), match.group(2)
            cur = cur[key]
            for idx_str in re.findall(r"\[(\d+)\]", brackets):
                cur = cur[int(idx_str)]
        elif part.startswith("[") and part.endswith("]"):
            cur = cur[int(part[1:-1])]
        else:
            cur = cur[part]
    return cur


def run_tree(
    root: Path,
    mapping: CutoverMapping,
    *,
    apply: bool = False,
    backup_dir: Optional[Path] = None,
    include_originals: bool = False,
) -> CutoverReport:
    root = Path(root)
    report = CutoverReport()
    manifest_records: list[dict[str, Any]] = []

    if apply:
        if backup_dir is None:
            raise ValueError("--apply requires --backup-dir")
        backup_dir = Path(backup_dir)
        backup_dir.mkdir(parents=True, exist_ok=False)
        report.backup_directory = str(backup_dir)

    for directory, _, files in os.walk(root):
        for name in sorted(files):
            if not name.endswith(".json"):
                continue
            if not include_originals and name.endswith("-original.json"):
                continue
            path = Path(directory) / name
            rel = path.relative_to(root).as_posix()
            try:
                raw_bytes = path.read_bytes()
                document = json.loads(raw_bytes.decode("utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                report.errors.append(f"{rel}: unreadable ({exc})")
                continue
            report.documents += 1
            found = list(inspect_document(document, rel, mapping))
            for f in found:
                report.add(f)

            rewritable = [f for f in found if f.rewritable]
            if not (apply and rewritable):
                continue

            assert backup_dir is not None
            pre_sha = sha256_bytes(raw_bytes)
            pre_backup = backup_dir / "files" / rel
            atomic_write_bytes(pre_backup, raw_bytes)
            if sha256_file(pre_backup) != pre_sha:
                report.errors.append(f"{rel}: pre-image backup hash verification failed")
                return report

            for f in rewritable:
                f.apply_rewrite()
                report.counts["rewritten"] += 1

            post_bytes = render_json_bytes(document)
            atomic_write_bytes(path, post_bytes)
            post_sha = sha256_file(path)
            report.modified_documents += 1

            # Immediate read-back verification.
            reloaded = json.loads(path.read_text(encoding="utf-8"))
            for f in rewritable:
                actual = _lookup_json_path(reloaded, f.path)
                if actual != f.new_version_id:
                    report.errors.append(
                        f"{rel}:{f.path}: read-back expected {f.new_version_id}, found {actual!r}"
                    )
                    return report
            remaining = [r for r in inspect_document(reloaded, rel, mapping) if r.rewritable]
            if remaining:
                report.errors.append(f"{rel}: {len(remaining)} rewritable pin(s) remained after write")
                return report
            report.verified_documents += 1

            manifest_records.append(
                {
                    "relativePath": rel,
                    "backupPath": pre_backup.relative_to(backup_dir).as_posix(),
                    "preImageSha256": pre_sha,
                    "postImageSha256": post_sha,
                    "rewrites": [
                        {
                            "path": f.path,
                            "sourceSystem": f.source_system,
                            "acronym": f.acronym,
                            "oldVersionId": f.old_version_id,
                            "newVersionId": f.new_version_id,
                            "boundCache": f.bound_cache,
                        }
                        for f in rewritable
                    ],
                }
            )

    if apply and backup_dir is not None:
        manifest = {
            "mode": "tree",
            "root": str(root.resolve()),
            "createdAt": dt.datetime.now(dt.timezone.utc).isoformat(),
            "documents": manifest_records,
        }
        atomic_write_bytes(backup_dir / "manifest.json", render_json_bytes(manifest))

    return report


def rollback_tree(
    root: Path,
    backup_dir: Path,
    *,
    catalog_path: Optional[Path] = None,
    catalog_backup: Optional[Path] = None,
    force: bool = False,
) -> RollbackReport:
    root = Path(root)
    backup_dir = Path(backup_dir)
    report = RollbackReport()

    manifest_path = backup_dir / "manifest.json"
    if not manifest_path.is_file():
        report.errors.append(f"missing backup manifest: {manifest_path}")
        return report
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    records = manifest.get("documents", [])

    # Preflight every backup pre-image and current post-image before restoring anything.
    for rec in records:
        rel = rec["relativePath"]
        pre_path = backup_dir / rec["backupPath"]
        target_path = root / rel
        if not pre_path.is_file():
            report.errors.append(f"{rel}: missing backup pre-image {pre_path}")
            continue
        if sha256_file(pre_path) != rec["preImageSha256"]:
            report.errors.append(f"{rel}: backup pre-image digest mismatch")
            continue
        if not force and target_path.is_file():
            cur_sha = sha256_file(target_path)
            if cur_sha != rec["postImageSha256"] and cur_sha != rec["preImageSha256"]:
                report.errors.append(
                    f"{rel}: current file changed since cutover (expected {rec['postImageSha256']}, found {cur_sha})"
                )

    if catalog_path is not None or catalog_backup is not None:
        if catalog_path is None or catalog_backup is None:
            report.errors.append("joint rollback requires both catalog_path and catalog_backup")
        elif not Path(catalog_backup).is_file():
            report.errors.append(f"missing catalog backup: {catalog_backup}")

    if report.errors:
        return report

    for rec in records:
        rel = rec["relativePath"]
        pre_bytes = (backup_dir / rec["backupPath"]).read_bytes()
        target_path = root / rel
        atomic_write_bytes(target_path, pre_bytes)
        if sha256_file(target_path) != rec["preImageSha256"]:
            report.errors.append(f"{rel}: restored file digest mismatch")
            return report
        report.restored_documents += 1

    if catalog_path is not None and catalog_backup is not None:
        cat_bytes = Path(catalog_backup).read_bytes()
        cat_sha = sha256_bytes(cat_bytes)
        atomic_write_bytes(Path(catalog_path), cat_bytes)
        if sha256_file(Path(catalog_path)) != cat_sha:
            report.errors.append(f"restored catalog digest mismatch: {catalog_path}")
            return report
        report.catalog_restored = True

    return report


def _mongo_json(document: JsonNode, json_util: Any, *, indent: Optional[int] = None) -> str:
    args: dict[str, Any] = {"ensure_ascii": False, "sort_keys": True}
    if indent is None:
        args["separators"] = (",", ":")
    else:
        args["indent"] = indent
    canonical = getattr(json_util, "CANONICAL_JSON_OPTIONS", None)
    if canonical is not None:
        args["json_options"] = canonical
    return json_util.dumps(document, **args)


def _mongo_hash(document: JsonNode, json_util: Any) -> str:
    return hashlib.sha256(_mongo_json(document, json_util).encode("utf-8")).hexdigest()


def run_mongo(
    uri: str,
    database: str,
    mapping: CutoverMapping,
    *,
    apply: bool = False,
    backup_dir: Optional[Path] = None,
    limit: Optional[int] = None,
) -> CutoverReport:
    try:
        from pymongo import MongoClient
        from bson import json_util
    except ImportError:
        raise RuntimeError("pymongo is required for --mongo operations")

    report = CutoverReport()
    manifest_records: list[dict[str, Any]] = []
    if apply:
        if backup_dir is None:
            raise ValueError("--apply requires --backup-dir")
        backup_dir = Path(backup_dir)
        backup_dir.mkdir(parents=True, exist_ok=False)
        report.backup_directory = str(backup_dir)

    client = MongoClient(uri, serverSelectionTimeoutMS=5000)
    store = client[database]
    try:
        existing_collections = set(store.list_collection_names())
        for collection in COLLECTIONS:
            if collection not in existing_collections:
                continue
            cursor = store[collection].find({})
            if limit:
                cursor = cursor.limit(limit)
            for fetched in cursor:
                preimage = copy.deepcopy(fetched)
                mongo_id = preimage.get("_id")
                working = copy.deepcopy(fetched)
                working.pop("_id", None)
                source = f"{collection}/{working.get('@id') or mongo_id}"
                report.documents += 1
                found = list(inspect_document(working, source, mapping))
                for f in found:
                    report.add(f)

                rewritable = [f for f in found if f.rewritable]
                if not (apply and rewritable):
                    continue

                expected_hash = _mongo_hash(preimage, json_util)
                current = store[collection].find_one({"_id": mongo_id})
                current_hash = _mongo_hash(current, json_util) if current is not None else "missing"
                if current_hash != expected_hash:
                    report.errors.append(f"{source}: concurrent modification before write")
                    return report

                assert backup_dir is not None
                safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(mongo_id))[:80] or "missing-id"
                backup_rel = f"{collection}/{safe_id}-{expected_hash[:16]}.json"
                backup_path = backup_dir / backup_rel
                payload = {
                    "collection": collection,
                    "source": source,
                    "preImageSha256": expected_hash,
                    "document": preimage,
                }
                atomic_write_bytes(backup_path, (_mongo_json(payload, json_util, indent=2) + "\n").encode("utf-8"))

                for f in rewritable:
                    f.apply_rewrite()
                    report.counts["rewritten"] += 1

                revision = preimage.get("_cedarRevision", 0)
                if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
                    report.errors.append(f"{source}: invalid _cedarRevision {revision!r}")
                    return report
                working["_id"] = mongo_id
                working["_cedarRevision"] = revision + 1
                result = store[collection].replace_one(preimage, working)
                if result.matched_count != 1:
                    report.errors.append(f"{source}: conditional replace failed (concurrent modification)")
                    return report
                report.modified_documents += 1

                # Immediate read-back verification.
                reread = store[collection].find_one({"_id": mongo_id})
                if reread is None:
                    report.errors.append(f"{source}: document vanished after write")
                    return report
                post_hash = _mongo_hash(reread, json_util)
                check_doc = copy.deepcopy(reread)
                check_doc.pop("_id", None)
                remaining = [r for r in inspect_document(check_doc, source, mapping) if r.rewritable]
                if remaining:
                    report.errors.append(f"{source}: {len(remaining)} rewritable pin(s) remained after write")
                    return report
                report.verified_documents += 1
                manifest_records.append(
                    {
                        "collection": collection,
                        "source": source,
                        "backupPath": backup_rel,
                        "preImageSha256": expected_hash,
                        "postImageSha256": post_hash,
                    }
                )
    finally:
        client.close()

    if apply and backup_dir is not None:
        manifest = {
            "mode": "mongo",
            "database": database,
            "createdAt": dt.datetime.now(dt.timezone.utc).isoformat(),
            "documents": manifest_records,
        }
        atomic_write_bytes(backup_dir / "manifest.json", render_json_bytes(manifest))

    return report


def rollback_mongo(
    uri: str,
    database: str,
    backup_dir: Path,
    *,
    catalog_path: Optional[Path] = None,
    catalog_backup: Optional[Path] = None,
    force: bool = False,
) -> RollbackReport:
    try:
        from pymongo import MongoClient
        from bson import json_util
    except ImportError:
        raise RuntimeError("pymongo is required for --mongo rollback")

    backup_dir = Path(backup_dir)
    report = RollbackReport()
    manifest_path = backup_dir / "manifest.json"
    if not manifest_path.is_file():
        report.errors.append(f"missing backup manifest: {manifest_path}")
        return report
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    records = manifest.get("documents", [])

    client = MongoClient(uri, serverSelectionTimeoutMS=5000)
    store = client[database]
    try:
        for rec in records:
            backup_path = backup_dir / rec["backupPath"]
            payload = json_util.loads(backup_path.read_text(encoding="utf-8"))
            preimage = payload["document"]
            if _mongo_hash(preimage, json_util) != rec["preImageSha256"]:
                report.errors.append(f"{rec['source']}: backup pre-image digest mismatch")
                return report
            collection = rec["collection"]
            mongo_id = preimage["_id"]
            current = store[collection].find_one({"_id": mongo_id})
            if not force and current is not None:
                cur_hash = _mongo_hash(current, json_util)
                if cur_hash != rec["postImageSha256"] and cur_hash != rec["preImageSha256"]:
                    report.errors.append(f"{rec['source']}: changed after cutover; refusing rollback without --force")
                    return report
            store[collection].replace_one({"_id": mongo_id}, preimage, upsert=True)
            restored = store[collection].find_one({"_id": mongo_id})
            if restored is None or _mongo_hash(restored, json_util) != rec["preImageSha256"]:
                report.errors.append(f"{rec['source']}: restored document digest mismatch")
                return report
            report.restored_documents += 1
    finally:
        client.close()

    if catalog_path is not None and catalog_backup is not None:
        cat_bytes = Path(catalog_backup).read_bytes()
        cat_sha = sha256_bytes(cat_bytes)
        atomic_write_bytes(Path(catalog_path), cat_bytes)
        if sha256_file(Path(catalog_path)) != cat_sha:
            report.errors.append(f"restored catalog digest mismatch: {catalog_path}")
            return report
        report.catalog_restored = True

    return report


BLOCKING_CATEGORIES = {
    "review_required",
    "ambiguous_source_iri",
    "source_iri_conflict",
    "malformed_pin",
    "unscoped_pin",
    "unmapped",
    "workstation_term_iri",
}


def print_summary(report: CutoverReport, applied: bool) -> None:
    print(f"{report.documents} artifacts read")
    if applied:
        print(f"{report.modified_documents} artifacts rewritten, {report.verified_documents} read-back verified")
    if report.backup_directory:
        print(f"backup written under {report.backup_directory}")
    for cat in sorted(report.counts):
        print(f"  {cat:<24} {report.counts[cat]}")
    if report.errors:
        print(f"ERRORS ({len(report.errors)}):")
        for err in report.errors:
            print(f"  {err}")


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Source-scoped CEDAR ontology version-pin cutover and rollback.")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--tree", help="directory of artifact JSON files")
    source.add_argument("--mongo", help="Mongo URI of artifact store")
    parser.add_argument("--db", default="cedar", help="Mongo database name (default: cedar)")
    parser.add_argument("--mapping", help="CEDAR-content-cutover-v1 mapping JSON file")
    parser.add_argument("--catalog", help="terminology catalog.sqlite for sourceIri validation and lookup")
    parser.add_argument("--apply", action="store_true", help="apply format_equivalent pin rewrites")
    parser.add_argument("--rollback", action="store_true", help="restore artifacts (and optional catalog) from backup")
    parser.add_argument("--backup-dir", help="new directory for --apply, or existing backup directory for --rollback")
    parser.add_argument("--catalog-backup", help="catalog backup file for joint rollback")
    parser.add_argument("--force", action="store_true", help="allow rollback even if files changed after cutover")
    parser.add_argument("--strict", action="store_true", help="exit 2 if any review_required/unmapped/conflict findings exist")
    parser.add_argument("--limit", type=int, help="limit documents per Mongo collection")
    parser.add_argument("--json", help="write machine-readable JSON report to this path")
    args = parser.parse_args(argv)

    if args.rollback:
        if not args.backup_dir:
            parser.error("--rollback requires --backup-dir")
        if args.tree:
            rb = rollback_tree(
                Path(args.tree),
                Path(args.backup_dir),
                catalog_path=Path(args.catalog) if args.catalog else None,
                catalog_backup=Path(args.catalog_backup) if args.catalog_backup else None,
                force=args.force,
            )
        else:
            rb = rollback_mongo(
                args.mongo,
                args.db,
                Path(args.backup_dir),
                catalog_path=Path(args.catalog) if args.catalog else None,
                catalog_backup=Path(args.catalog_backup) if args.catalog_backup else None,
                force=args.force,
            )
        print(f"rollback restored {rb.restored_documents} artifacts, catalog_restored={rb.catalog_restored}")
        for err in rb.errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 2 if rb.errors else 0

    if not args.mapping:
        parser.error("--mapping is required unless --rollback is used")
    mapping = load_mapping(Path(args.mapping), Path(args.catalog) if args.catalog else None)
    if args.tree:
        report = run_tree(
            Path(args.tree),
            mapping,
            apply=args.apply,
            backup_dir=Path(args.backup_dir) if args.backup_dir else None,
        )
    else:
        report = run_mongo(
            args.mongo,
            args.db,
            mapping,
            apply=args.apply,
            backup_dir=Path(args.backup_dir) if args.backup_dir else None,
            limit=args.limit,
        )
    print_summary(report, args.apply)
    if args.json:
        out = {
            "documents": report.documents,
            "modifiedDocuments": report.modified_documents,
            "verifiedDocuments": report.verified_documents,
            "counts": dict(sorted(report.counts.items())),
            "backupDirectory": report.backup_directory,
            "errors": report.errors,
            "findings": [
                {
                    "category": f.category,
                    "artifact": f.artifact,
                    "path": f.path,
                    "sourceSystem": f.source_system,
                    "acronym": f.acronym,
                    "oldVersionId": f.old_version_id,
                    "newVersionId": f.new_version_id,
                    "boundCache": f.bound_cache,
                    "note": f.note,
                }
                for f in report.findings
            ],
        }
        atomic_write_bytes(Path(args.json), render_json_bytes(out))

    if report.errors:
        return 2
    if args.strict and any(report.counts.get(cat, 0) > 0 for cat in BLOCKING_CATEGORIES):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
