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
import contextlib
import fcntl
import datetime as dt
import hashlib
import json
import os
import re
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
    return not re.fullmatch("[0-9a-f]{64}", value)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if path.is_file():
            os.chmod(tmp_path, path.stat().st_mode & 0o777)
        os.replace(tmp_path, path)
        parent_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(parent_fd)
        finally:
            os.close(parent_fd)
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
    catalog_path: Optional[Path] = None
    catalog_digest: Optional[str] = None
    inputs: dict[str, str] = field(default_factory=dict)

    def verify(self, *, apply: bool) -> None:
        """Independently check the source-scoped receipts written by ContentFormatCutover."""
        if not self.catalog_path or not self.inputs:
            if apply:
                raise ValueError("Apply requires a verified catalog and an applied cutover mapping")
            return
        cat = self.catalog_path
        if sha256_file(cat) != self.catalog_digest:
            raise ValueError("Catalog changed since mapping load")
        for name, digest in self.inputs.items():
            if sha256_file(Path(name)) != digest:
                raise ValueError(f"Mapping changed since inventory: {name}")
        with contextlib.closing(_read_catalog(cat)) as db:
            for (system, acr, old), entry in self.by_key.items():
                new = entry.new_version_id
                pair = db.execute("""
                    SELECT a.file_path, b.file_path, a.file_hash, a.declared_version, b.file_hash,
                           v.policy, v.original_sha256, v.destination_sha256, v.source_iri,
                           coalesce(i.iri,o.iri), coalesce(j.iri,o.iri)
                    FROM snapshot_content_cutover c
                    JOIN snapshot_cutover_verification v USING(source_system,acronym,old_version,new_version)
                    JOIN ontology_source o USING(source_system,acronym)
                    JOIN snapshot a ON (a.source_system,a.acronym,a.version_id)=(c.source_system,c.acronym,c.old_version)
                    JOIN snapshot b ON (b.source_system,b.acronym,b.version_id)=(c.source_system,c.acronym,c.new_version)
                    LEFT JOIN snapshot_identity i ON (i.source_system,i.acronym,i.version_id)=(a.source_system,a.acronym,a.version_id)
                    LEFT JOIN snapshot_identity j ON (j.source_system,j.acronym,j.version_id)=(b.source_system,b.acronym,b.version_id)
                    WHERE c.source_system=? AND c.acronym=? AND c.old_version=? AND c.new_version=?
                    """, (system, acr, old, new)).fetchone()
                if not pair or pair[2:4] != (entry.file_hash, entry.declared_version) or pair[5] != entry.rewrite_policy:
                    raise ValueError(f"Missing or inconsistent cutover receipt for {system}:{acr}@{old}")
                if entry.rewrite_policy == POLICY_FORMAT_EQUIVALENT and (
                        pair[2] != pair[4] or pair[8] != pair[9] or pair[9] != pair[10]):
                    raise ValueError(f"Source identity or provenance changed for {system}:{acr}@{old}")
                for filename, expected in zip(pair[:2], pair[6:8]):
                    if not filename or sha256_file(cat.parent / filename) != expected:
                        raise ValueError(f"Unverified snapshot for {system}:{acr}@{old}. Re-run cutover verification")


def _read_catalog(path: Path):
    if not path.is_file() or any(Path(str(path) + ext).exists() for ext in ("-wal", "-journal")):
        raise ValueError(f"Missing or non-quiescent catalog {path}")
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def _read_entries(path: Path, mapping: CutoverMapping) -> None:
    data = path.read_bytes()
    raw = json.loads(data)
    if (not isinstance(raw, dict) or raw.get("format") != MAPPING_FORMAT
            or raw.get("fromFormat") != "CEDAR-content-v1" or raw.get("toFormat") != "CEDAR-content-v2"
            or not isinstance(raw.get("entries"), list)):
        raise ValueError(f"Invalid {MAPPING_FORMAT} envelope in {path}")
    mapping.inputs[str(path.resolve())] = sha256_bytes(data)
    for index, item in enumerate(raw["entries"]):
        if not isinstance(item, dict):
            raise ValueError(f"Invalid mapping entry {index}")
        required = {"sourceSystem", "acronym", "oldVersionId", "newVersionId", "fileHash", "declaredVersion",
                    "rewritePolicy", "reviewReason", "workstationFileIris", "reingestedVersionId"}
        if not required.issubset(item):
            raise ValueError(f"Incomplete mapping entry {index}: {sorted(required.difference(item))}")
        system, acr = item["sourceSystem"], item["acronym"]
        old, new = item["oldVersionId"], item["newVersionId"]
        policy, count = item["rewritePolicy"], item["workstationFileIris"]
        if (not all(isinstance(v, str) and v and v == v.strip() for v in (system, acr))
                or system != normalize_system(system) or old == new
                or not all(isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v)
                           for v in (old, new, item["fileHash"]))
                or type(count) is not int or count < 0
                or (item["declaredVersion"] is not None and not isinstance(item["declaredVersion"], str))
                or (item["reingestedVersionId"] is not None and
                    (not isinstance(item["reingestedVersionId"], str)
                     or not re.fullmatch("[0-9a-f]{64}", item["reingestedVersionId"])))
                or policy not in (POLICY_FORMAT_EQUIVALENT, POLICY_REVIEW_REQUIRED)
                or (policy == POLICY_FORMAT_EQUIVALENT and
                    (count or item["reviewReason"] is not None or item["reingestedVersionId"] is not None))
                or (policy == POLICY_REVIEW_REQUIRED and
                    (not isinstance(item["reviewReason"], str) or not item["reviewReason"].strip()))):
            raise ValueError(f"Invalid or contradictory mapping entry {index}")
        entry = MappingEntry(system, acr, old, new, item["fileHash"], item["declaredVersion"], policy,
                             item["reviewReason"], count, item["reingestedVersionId"])
        if mapping.by_key.setdefault((system, acr, old), entry) != entry:
            raise ValueError(f"Conflicting mappings for {system}:{acr}@{old}")
        mapping.new_ids_by_source[(system, acr)].add(new)


def load_mapping(mapping_path: Path | list[Path], catalog_path: Optional[Path] = None) -> CutoverMapping:
    mapping = CutoverMapping()
    paths = mapping_path if isinstance(mapping_path, list) else [mapping_path]
    for path in paths:
        _read_entries(Path(path), mapping)
    for system, acr, old in mapping.by_key:
        if old in mapping.new_ids_by_source[(system, acr)]:
            raise ValueError(f"Chained mappings for {system}:{acr}")
    if catalog_path is not None:
        mapping.catalog_path = Path(catalog_path).resolve()
        with contextlib.closing(_read_catalog(mapping.catalog_path)) as con:
            mapping.catalog_digest = sha256_file(mapping.catalog_path)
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
    reference_id: Optional[str] = None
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
    collections: collections.Counter = field(default_factory=collections.Counter)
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
    version = node.get("version")
    return isinstance(version, dict) and ("id" in version or any(
        key in node for key in ("sourceAcronym", "sourceSystem", "sourceIri", "acronym", "vsCollection", "termIri")
    ))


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
        return stated_iri != frozen
    return stated_iri not in mapping.iris_by_source.get((source_system, acronym), set())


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
                    reference_id=ref.get("id"),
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
                segment = key.replace("~", "~0").replace("/", "~1")
                yield from walk(value, f"{path}/{segment}", child_bound, child_constraints)
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                yield from walk(item, f"{path}/{idx}", in_bound_cache, in_constraints)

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

        fields = ("sourceSystem", "sourceAcronym", "acronym", "vsCollection", "sourceIri")
        if (any(not isinstance(node[k], str) or not node[k] or node[k] != node[k].strip()
                for k in fields if k in node and node[k] is not None)
                or (node.get("acronym") and node.get("sourceAcronym")
                    and node["acronym"] != node["sourceAcronym"])):
            yield Finding("malformed_pin", artifact, pin_path, "Invalid or conflicting source identity",
                          old_version_id=ver_id, bound_cache=in_bound_cache)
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


class Tree:
    """A frozen artifact tree. Paths in the journal are relative to this exact root."""

    def __init__(self, root: Path, include_originals: bool = False):
        self.root = Path(root).resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError(f"No artifact directory {root}")
        self.include_originals = include_originals
        stat = self.root.stat()
        self.identity = {"mode": "tree", "root": str(self.root), "device": stat.st_dev, "inode": stat.st_ino}

    def documents(self):
        def fail(exc):
            raise exc
        for directory, children, names in os.walk(self.root, onerror=fail):
            children.sort()
            for name in children + names:
                if (Path(directory) / name).is_symlink():
                    raise ValueError(f"Refusing symlink in artifact tree: {name}")
            for name in sorted(names):
                if name.endswith(".json") and (self.include_originals or not name.endswith("-original.json")):
                    path = Path(directory) / name
                    raw = path.read_bytes()
                    yield path.relative_to(self.root).as_posix(), raw, json.loads(raw)

    def encode(self, document):
        return render_json_bytes(document)

    def path(self, rec):
        path = self.root / rec["source"]
        if path.is_symlink() or not path.resolve().is_relative_to(self.root) or not path.is_file():
            raise ValueError(f"Missing or invalid artifact {path}")
        return path

    def read(self, rec, pre):
        return self.path(rec).read_bytes()

    def replace(self, rec, before, after):
        # All migration writers use the advisory lock. Check the live bytes again under lock.
        path = self.path(rec)
        with path.open("rb") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            if not os.path.samestat(os.fstat(stream.fileno()), path.stat()) or stream.read() != before:
                return False
            atomic_write_bytes(path, after)
            return True


class Mongo:
    """Use BSON for lossless backups, including field order, numeric widths and ObjectIds."""

    def __init__(self, client, database: str, limit=None):
        from bson import BSON
        self.bson = BSON
        self.store = client[database]
        self.limit = limit
        # UUIDs identify the collections across server restarts and detect a recreated database.
        info = {c["name"]: c for c in self.store.list_collections() if c["name"] in COLLECTIONS}
        missing = set(COLLECTIONS) - info.keys()
        if missing:
            raise ValueError(f"Missing collections in {database}: {sorted(missing)}")
        identities = {name: bytes(info[name]["info"]["uuid"]).hex() for name in COLLECTIONS}
        # A restored clone can preserve UUIDs. Also bind the observed deployment, without its URI or credentials.
        hello = client.admin.command("hello")
        hosts = hello.get("hosts") or [f"{host}:{port}" for host, port in client.nodes]
        if not hosts:
            raise ValueError("Could not identify the Mongo deployment")
        self.identity = {"mode": "mongo", "database": database, "collections": identities,
                         "hosts": sorted(hosts), "replicaSet": hello.get("setName")}

    def documents(self):
        for name in COLLECTIONS:
            with self.store[name].find({}).limit(self.limit or 0) as cursor:
                for doc in cursor:
                    raw = bytes(self.bson.encode(doc))
                    yield f"{name}/{doc.get('@id') or doc['_id']}", raw, doc

    def encode(self, document):
        from bson import Int64
        rev = document.get("_cedarRevision", 0)
        if isinstance(rev, bool) or not isinstance(rev, int) or rev < 0:
            raise ValueError("Invalid _cedarRevision")
        document["_cedarRevision"] = Int64(rev + 1)
        return bytes(self.bson.encode(document))

    def collection(self, rec):
        name = rec["source"].split("/", 1)[0]
        if name not in COLLECTIONS:
            raise ValueError("Unexpected artifact collection")
        return self.store[name]

    def read(self, rec, pre):
        key = self.bson(pre).decode()["_id"]
        current = self.collection(rec).find_one({"_id": key})
        if current is None:
            raise ValueError(f"Deleted artifact {rec['source']}")
        return bytes(self.bson.encode(current))

    def replace(self, rec, before, after):
        expected = self.bson(before).decode()
        # A document-as-filter misses added fields. Compare the complete root in the write itself.
        condition = {"_id": expected["_id"], "$expr": {"$eq": ["$$ROOT", {"$literal": expected}]}}
        result = self.collection(rec).replace_one(condition, self.bson(after).decode(), upsert=False)
        return result.matched_count == 1


JOURNAL_FORMAT = "CEDAR-pin-journal-v2"


def _catalog_binding(mapping, catalog_backup):
    if not mapping.catalog_path:
        raise ValueError("Apply requires --catalog")
    cat = mapping.catalog_path
    binding = {"path": str(cat), "post": mapping.catalog_digest}
    if catalog_backup is not None:
        backup = Path(catalog_backup).resolve()
        if backup == cat:
            raise ValueError("Use a separate catalog backup")
        with contextlib.closing(_read_catalog(backup)) as db:
            if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise ValueError("Damaged catalog backup")
            for key, entry in mapping.by_key.items():
                if entry.rewrite_policy == POLICY_FORMAT_EQUIVALENT and not db.execute(
                        "SELECT 1 FROM snapshot WHERE source_system=? AND acronym=? AND version_id=? AND file_hash=?",
                        (*key, entry.file_hash)).fetchone():
                    raise ValueError(f"Catalog backup missing original {key}")
        binding.update(backup=str(backup), pre=sha256_file(backup))
    return binding


def _check_catalog(binding, catalog_path=None, catalog_backup=None):
    cat = Path(binding["path"])
    if catalog_path is not None and cat != Path(catalog_path).resolve():
        raise ValueError("Wrong catalog for this journal")
    if binding.get("backup"):
        if catalog_path is None or not catalog_backup or Path(catalog_backup).resolve() != Path(binding["backup"]):
            raise ValueError("Joint rollback requires the catalog and backup bound at apply")
        with contextlib.closing(_read_catalog(Path(catalog_backup))):
            if sha256_file(Path(catalog_backup)) != binding["pre"]:
                raise ValueError("Catalog backup changed")
    elif catalog_backup:
        raise ValueError("Catalog backup was not bound at apply")
    with contextlib.closing(_read_catalog(cat)):
        digest = sha256_file(cat)
        if digest not in (binding["post"], binding.get("pre")):
            raise ValueError("Catalog changed after cutover")
    return digest


def _save_plan(directory, plan):
    # The immutable plan includes every pre-image and intended post-image before the first CAS.
    data = render_json_bytes(plan)
    atomic_write_bytes(directory / "manifest.json", data)
    atomic_write_bytes(directory / "manifest.sha256", sha256_bytes(data).encode("ascii"))
    if _plan(directory) != plan:
        raise ValueError("Journal read-back mismatch")


def _plan(directory):
    data = (directory / "manifest.json").read_bytes()
    if (directory / "manifest.sha256").read_text() != sha256_bytes(data):
        raise ValueError("Damaged journal")
    plan = json.loads(data)
    if plan.get("format") != JOURNAL_FORMAT:
        raise ValueError("Unknown rollback journal format")
    return plan


def _images(directory, n, rec):
    data = []
    for side in ("pre", "post"):
        raw = (directory / f"{n}.{side}").read_bytes()
        if sha256_bytes(raw) != rec[side]:
            raise ValueError(f"{rec['source']}: damaged {side}-image")
        data.append(raw)
    return data


def _state(directory, n, phase):
    atomic_write_bytes(directory / f"{n}.state", phase.encode("ascii"))


def _check_current(target, directory, records):
    for n, rec in enumerate(records):
        pre, _ = _images(directory, n, rec)
        if target.read(rec, pre) != pre:
            raise ValueError(f"{rec['source']}: concurrent modification before write")


def _apply(target, directory, records, report):
    _check_current(target, directory, records)
    for n, rec in enumerate(records):
        if rec.get("quarantined"):
            continue
        pre, post = _images(directory, n, rec)
        _state(directory, n, "intent")
        if not target.replace(rec, pre, post):
            _state(directory, n, "untouched")
            raise ValueError(f"{rec['source']}: conditional replace failed (concurrent modification)")
        report.modified_documents += 1
        if target.read(rec, pre) != post:
            raise ValueError(f"{rec['source']}: unexpected post-image")
        _state(directory, n, "applied")
        report.verified_documents += 1
        report.counts["rewritten"] += rec["pins"]


def _run(target, mapping, report, apply, backup_dir, strict, catalog_backup):
    mapping.verify(apply=apply)
    directory = Path(backup_dir).resolve() if backup_dir else None
    if apply:
        if not directory or (isinstance(target, Tree) and directory.is_relative_to(target.root)):
            raise ValueError("Use a fresh backup directory outside the artifact tree")
        if getattr(target, "limit", None):
            raise ValueError("A limited inventory cannot be applied")
        catalog = _catalog_binding(mapping, catalog_backup)
        directory.mkdir(mode=0o700, parents=True, exist_ok=False)
        report.backup_directory = str(directory)
    records = []
    blocked, candidates = set(), set()
    dependents = collections.defaultdict(set)
    identities = collections.defaultdict(set)
    for source, pre, document in target.documents():
        report.documents += 1
        report.collections[source.split("/", 1)[0]] += 1
        findings = list(inspect_document(document, source, mapping))
        # A definition and every embedded cache referencing it must move together. Use
        # the full artifact IRI across collections, independent of the scan order.
        own_id = document.get("@id") if isinstance(document, dict) else None
        if isinstance(own_id, str) and own_id:
            identities[source].add(own_id)
            dependents[own_id].add(source)
        for finding in findings:
            report.add(finding)
            if finding.category in BLOCKING_CATEGORIES:
                blocked.add(source)
            if isinstance(finding.reference_id, str) and finding.reference_id:
                identities[source].add(finding.reference_id)
                dependents[finding.reference_id].add(source)
        pins = [f for f in findings if f.rewritable]
        if not pins:
            continue
        candidates.add(source)
        if source in blocked:
            continue
        if not apply:
            continue
        for pin in pins:
            pin.apply_rewrite()
        post = target.encode(document)
        n = len(records)
        rec = {"source": source, "pre": sha256_bytes(pre), "post": sha256_bytes(post), "pins": len(pins)}
        atomic_write_bytes(directory / f"{n}.pre", pre)
        atomic_write_bytes(directory / f"{n}.post", post)
        _state(directory, n, "prepared")
        records.append(rec)
    pending = list(blocked)
    while pending:
        source = pending.pop()
        for identity in identities.get(source, ()):
            for sibling in dependents.pop(identity, ()):
                if sibling not in blocked:
                    blocked.add(sibling)
                    pending.append(sibling)
                    report.add(Finding("blocked_dependency", sibling, "",
                                       f"Linked to quarantined artifact through {identity}"))
    if candidates & blocked:
        report.counts["quarantined_documents"] = len(candidates & blocked)
    for rec in records:
        if rec["source"] in blocked:
            rec["quarantined"] = True  # Remains prepared, so rollback will never write it.
    if not report.documents:
        raise ValueError("Empty inventory. Check the intended database or directory")
    if not apply:
        return
    if strict and any(report.counts[k] for k in BLOCKING_CATEGORIES):
        raise ValueError("Strict inventory contains blocked artifacts. Nothing applied")
    # A long inventory can outlive the evidence it started from.
    mapping.verify(apply=True)
    _check_catalog(catalog, mapping.catalog_path, catalog_backup)
    plan = {"format": JOURNAL_FORMAT, "target": target.identity, "catalog": catalog,
            "mapping": mapping.inputs, "createdAt": dt.datetime.now(dt.timezone.utc).isoformat(),
            "counts": dict(report.collections), "documents": records}
    _save_plan(directory, plan)
    _apply(target, directory, records, report)


def _rollback(target, backup_dir, report, catalog_path, catalog_backup, force):
    if force:
        raise ValueError("Forced rollback is disabled. Reconcile changed documents and rerun recovery")
    directory = Path(backup_dir).resolve(strict=True)
    plan = _plan(directory)
    if target.identity != plan["target"]:
        raise ValueError("Journal belongs to a different deployment, database or root")
    binding = plan["catalog"]
    _check_catalog(binding, catalog_path, catalog_backup)
    restore = []
    for n, rec in enumerate(plan["documents"]):
        pre, post = _images(directory, n, rec)
        phase = (directory / f"{n}.state").read_text()
        if phase in ("prepared", "untouched"):
            continue  # The process never issued a write, or its conditional replacement matched nothing.
        if phase not in ("intent", "applied"):
            raise ValueError("Corrupt journal progress")
        current = target.read(rec, pre)
        if current == pre:
            continue
        if current != post:
            raise ValueError(f"{rec['source']}: changed after cutover, refusing rollback")
        restore.append((n, rec, sha256_bytes(current)))

    # Recheck the preflight state at each replacement.
    for n, rec, digest in restore:
        pre, _ = _images(directory, n, rec)
        current = target.read(rec, pre)
        if sha256_bytes(current) != digest or not target.replace(rec, current, pre):
            raise ValueError(f"{rec['source']}: changed during rollback")
        if target.read(rec, pre) != pre:
            raise ValueError(f"{rec['source']}: restored bytes differ")
        report.restored_documents += 1

    if binding.get("backup"):
        cat = Path(binding["path"])
        with cat.open("rb") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            digest = _check_catalog(binding, catalog_path, catalog_backup)
            if digest != binding["pre"]:
                data = Path(catalog_backup).read_bytes()
                if sha256_bytes(data) != binding["pre"] or not os.path.samestat(os.fstat(stream.fileno()), cat.stat()):
                    raise ValueError("Catalog or backup changed during rollback")
                atomic_write_bytes(cat, data)
            if sha256_file(cat) != binding["pre"]:
                raise ValueError("Restored catalog digest mismatch")
            report.catalog_restored = True


def run_tree(root: Path, mapping: CutoverMapping, *, apply=False, backup_dir=None, include_originals=False,
             strict=False, catalog_backup=None) -> CutoverReport:
    report = CutoverReport()
    try:
        _run(Tree(root, include_originals), mapping, report, apply, backup_dir, strict, catalog_backup)
    except (OSError, ValueError, sqlite3.Error) as exc:
        report.errors.append(str(exc))
    return report


def rollback_tree(root: Path, backup_dir: Path, *, catalog_path=None, catalog_backup=None, force=False) -> RollbackReport:
    report = RollbackReport()
    try:
        _rollback(Tree(root), backup_dir, report, catalog_path, catalog_backup, force)
    except (OSError, ValueError, KeyError, sqlite3.Error) as exc:
        report.errors.append(str(exc))
    return report


def run_mongo(uri: str, database: str, mapping: CutoverMapping, *, apply=False, backup_dir=None,
              limit=None, strict=False, catalog_backup=None) -> CutoverReport:
    from pymongo import MongoClient
    from pymongo.errors import PyMongoError
    report = CutoverReport()
    try:
        with MongoClient(uri, serverSelectionTimeoutMS=5000) as client:
            _run(Mongo(client, database, limit), mapping, report, apply, backup_dir, strict, catalog_backup)
    except (OSError, ValueError, KeyError, sqlite3.Error, PyMongoError) as exc:
        report.errors.append(str(exc))
    return report


def rollback_mongo(uri: str, database: str, backup_dir: Path, *, catalog_path=None, catalog_backup=None,
                   force=False) -> RollbackReport:
    from pymongo import MongoClient
    from pymongo.errors import PyMongoError
    report = RollbackReport()
    try:
        with MongoClient(uri, serverSelectionTimeoutMS=5000) as client:
            _rollback(Mongo(client, database), backup_dir, report, catalog_path, catalog_backup, force)
    except (OSError, ValueError, KeyError, sqlite3.Error, PyMongoError) as exc:
        report.errors.append(str(exc))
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
    parser.add_argument("--db", help="required Mongo database name")
    parser.add_argument("--inventory-only", action="store_true", help="count and scope pins before conversion")
    parser.add_argument("--mapping", action="append", type=Path, help="CEDAR-content-cutover-v1 mapping JSON file")
    parser.add_argument("--catalog", help="terminology catalog.sqlite for sourceIri validation and lookup")
    parser.add_argument("--apply", action="store_true", help="apply format_equivalent pin rewrites")
    parser.add_argument("--rollback", action="store_true", help="restore artifacts (and optional catalog) from backup")
    parser.add_argument("--backup-dir", help="new directory for --apply, or existing backup directory for --rollback")
    parser.add_argument("--catalog-backup", help="catalog backup file for joint rollback")
    parser.add_argument("--force", action="store_true", help="obsolete, forced rollback is refused")
    parser.add_argument("--strict", action="store_true", help="exit 2 if any review_required/unmapped/conflict findings exist")
    parser.add_argument("--limit", type=int, help="limit documents per Mongo collection")
    parser.add_argument("--json", help="write machine-readable JSON report to this path")
    args = parser.parse_args(argv)

    if args.mongo and (not args.db or not args.db.strip()):
        parser.error("--mongo requires an explicit --db")
    if args.json:
        output = Path(args.json).resolve()
        inputs = [Path(x).resolve() for x in [args.catalog, args.catalog_backup, *(args.mapping or [])] if x]
        if output in inputs or any(root and output.is_relative_to(Path(root).resolve())
                                   for root in [args.tree, args.backup_dir]):
            parser.error("Use a separate report path outside the tree and recovery journal")
    if (args.rollback and args.apply) or (args.inventory_only and (args.mapping or args.apply or args.rollback)):
        parser.error("Choose exactly one operation")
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

    if not args.mapping and not args.inventory_only:
        parser.error("Supply --mapping or use --inventory-only")
    try:
        mapping = load_mapping(args.mapping or [], Path(args.catalog) if args.catalog else None)
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if args.tree:
        report = run_tree(
            Path(args.tree),
            mapping,
            apply=args.apply,
            strict=args.strict,
            catalog_backup=Path(args.catalog_backup) if args.catalog_backup else None,
            backup_dir=Path(args.backup_dir) if args.backup_dir else None,
        )
    else:
        report = run_mongo(
            args.mongo,
            args.db,
            mapping,
            apply=args.apply,
            strict=args.strict,
            catalog_backup=Path(args.catalog_backup) if args.catalog_backup else None,
            backup_dir=Path(args.backup_dir) if args.backup_dir else None,
            limit=args.limit,
        )
    print_summary(report, args.apply)
    if args.json:
        out = {
            "documents": report.documents,
            "collections": dict(report.collections),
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
