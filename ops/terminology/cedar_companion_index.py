#!/usr/bin/env python3
"""Verified companion evidence importer for CEDAR Research SQLite indexes.

Verifies the complete provenance chain from a saved comparison run's ``manifest.json``,
``fields.jsonl``, and ``evaluations.jsonl`` through ``companionResults``, per-definition
``evidence/<fingerprint>/{manifest.json,summary.json,evidence.sqlite,added.jsonl,removed.jsonl}``,
releases, policy, mode, and checksums, and streams companion-backed definitions into the
version-1 SQLite staging index via a single persistent bounded-heap Java worker
(``org.metadatacenter.terms.research.ResearchReplay --companion-export``).
"""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import stat
import subprocess
import threading
from typing import Any, Callable, Iterator, NoReturn

EXPORTER_MAIN = "org.metadatacenter.terms.research.ResearchReplay"
EXPORTER_FLAG = "--companion-export"
IMPORTER_VERSION = "1.0.0"

DEFAULT_JAVA_MAX_HEAP = "256m"
DEFAULT_MAX_TEMP_BYTES = 2 * 1024 * 1024 * 1024
DEFAULT_SQLITE_CACHE_KIB = 16_384
DEFAULT_TIMEOUT_SECONDS = 600

SUPPORTED_SCHEMA_VERSIONS = frozenset({1})
SUPPORTED_ENGINE_VERSIONS = frozenset({"1.0.0", "1.1.0"})
SUPPORTED_MODES = frozenset({"large-branches", "large-branches+large-ontologies"})
ALLOWED_SIDE_STATUSES = frozenset({"complete", "partial", "unavailable"})
ALLOWED_COMPANION_FILES = frozenset(
    {"manifest.json", "summary.json", "evidence.sqlite", "added.jsonl", "removed.jsonl"}
)
SUMMARY_COUNT_KEYS = (
    "before",
    "after",
    "added",
    "removed",
    "shared",
    "labelsChanged",
    "pathsChanged",
    "metadataChanged",
)
SOURCE_SPEC_KEYS = ("kind", "ordinal", "acronym", "declared", "resolved", "target", "maxDepth")

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_HEAP_RE = re.compile(r"^[1-9][0-9]*[kKmMgG]$")

COMPANION_PROVENANCE_TABLES = (
    """
    CREATE TABLE companion_import (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        importer_version TEXT NOT NULL,
        run_id TEXT NOT NULL,
        manifest_sha256 TEXT NOT NULL,
        fields_sha256 TEXT NOT NULL,
        evaluations_sha256 TEXT NOT NULL,
        companion_jar_sha256 TEXT NOT NULL,
        exporter_class TEXT NOT NULL,
        exporter_version TEXT NOT NULL,
        java_max_heap TEXT NOT NULL,
        imported_definitions INTEGER NOT NULL,
        inline_definitions INTEGER NOT NULL,
        total_definitions INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE companion_import_definition (
        fingerprint TEXT PRIMARY KEY REFERENCES evaluations(fingerprint),
        source_mode TEXT NOT NULL CHECK (source_mode IN ('companion', 'inline')),
        comparison_status TEXT NOT NULL,
        before_status TEXT NOT NULL,
        after_status TEXT NOT NULL,
        engine_version TEXT NOT NULL,
        evidence_schema_version INTEGER NOT NULL,
        mode TEXT NOT NULL,
        manifest_sha256 TEXT NOT NULL,
        summary_sha256 TEXT NOT NULL,
        evidence_sha256 TEXT NOT NULL,
        added_sha256 TEXT,
        removed_sha256 TEXT,
        ordered_inputs_sha256 TEXT,
        before_member_count INTEGER NOT NULL,
        after_member_count INTEGER NOT NULL,
        before_witness_count INTEGER NOT NULL,
        after_witness_count INTEGER NOT NULL
    ) WITHOUT ROWID
    """,
)


class CompanionImportError(ValueError):
    """Raised when companion evidence verification or bounded export fails."""


def _is_exact_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_sha256_hex(value: Any) -> bool:
    return isinstance(value, str) and bool(_SHA256_HEX_RE.fullmatch(value))


def _reject_json_constant(value: str) -> NoReturn:
    raise ValueError(f"non-standard JSON constant not allowed: {value}")


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def _parse_strict_json_object(raw_bytes: bytes, label: str) -> dict[str, Any]:
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CompanionImportError(f"{label}: invalid UTF-8") from exc
    try:
        parsed = json.loads(text, parse_constant=_reject_json_constant, object_pairs_hook=_unique_keys)
    except (json.JSONDecodeError, ValueError) as exc:
        raise CompanionImportError(f"{label}: malformed JSON") from exc
    if not isinstance(parsed, dict):
        raise CompanionImportError(f"{label}: expected a JSON object")
    return parsed


def _compact_json(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def file_sha256(path: Path) -> str:
    hasher = hashlib.sha256()
    try:
        with path.open("rb") as fh:
            while chunk := fh.read(65_536):
                hasher.update(chunk)
    except OSError as exc:
        raise CompanionImportError(f"could not read file '{path.name}': {exc}") from exc
    return hasher.hexdigest()


def _require_regular_non_symlink(path: Path, label: str) -> None:
    try:
        st = os.lstat(path)
    except OSError as exc:
        raise CompanionImportError(f"{label}: file not found") from exc
    if stat.S_ISLNK(st.st_mode):
        raise CompanionImportError(f"{label}: symbolic links are not allowed")
    if not stat.S_ISREG(st.st_mode):
        raise CompanionImportError(f"{label}: expected a regular file")


def _require_dir_non_symlink(path: Path, label: str) -> None:
    try:
        st = os.lstat(path)
    except OSError as exc:
        raise CompanionImportError(f"{label}: directory not found") from exc
    if stat.S_ISLNK(st.st_mode):
        raise CompanionImportError(f"{label}: symbolic links are not allowed")
    if not stat.S_ISDIR(st.st_mode):
        raise CompanionImportError(f"{label}: expected a directory")


def resolve_companion_options(
    *,
    companion_jar: Path | str,
    java_max_heap: str | None = None,
    max_temp_bytes: int | None = None,
    sqlite_cache_kib: int | None = None,
    timeout_seconds: int | None = None,
) -> dict[str, Any]:
    if not isinstance(companion_jar, (Path, str)):
        raise CompanionImportError("companion_jar must be a Path")
    jar_path = Path(companion_jar)
    try:
        jar_resolved = jar_path.resolve(strict=True)
    except OSError as exc:
        raise CompanionImportError("companion JAR not found") from exc
    if not jar_resolved.is_file():
        raise CompanionImportError("companion JAR must be a regular file")

    heap = DEFAULT_JAVA_MAX_HEAP if java_max_heap is None else java_max_heap
    if not isinstance(heap, str) or not _HEAP_RE.fullmatch(heap):
        raise CompanionImportError(f"invalid java_max_heap: {heap!r} (expected e.g. '256m')")

    disk_limit = DEFAULT_MAX_TEMP_BYTES if max_temp_bytes is None else max_temp_bytes
    if not _is_exact_int(disk_limit) or disk_limit < 65_536:
        raise CompanionImportError("max_temp_bytes must be an integer >= 65536")

    cache_kib = DEFAULT_SQLITE_CACHE_KIB if sqlite_cache_kib is None else sqlite_cache_kib
    if not _is_exact_int(cache_kib) or cache_kib < 256:
        raise CompanionImportError("sqlite_cache_kib must be an integer >= 256")

    timeout_s = DEFAULT_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
    if not _is_exact_int(timeout_s) or timeout_s < 1:
        raise CompanionImportError("timeout_seconds must be a positive integer")

    return {
        "jar_path": jar_resolved,
        "jar_sha256": file_sha256(jar_resolved),
        "java_max_heap": heap,
        "max_temp_bytes": int(disk_limit),
        "sqlite_cache_kib": int(cache_kib),
        "timeout_seconds": int(timeout_s),
    }


def verify_run_structure_no_symlinks(run_dir: Path) -> None:
    _require_dir_non_symlink(run_dir, "run_dir")
    for name in ("manifest.json", "fields.jsonl", "evaluations.jsonl"):
        _require_regular_non_symlink(run_dir / name, name)


def _scan_actual_companion_files(run_dir: Path) -> set[str]:
    found: set[str] = set()
    root_resolved = run_dir.resolve(strict=True)

    obs_path = run_dir / "observations_impact.json"
    if obs_path.exists() or obs_path.is_symlink():
        _require_regular_non_symlink(obs_path, "observations_impact.json")
        found.add("observations_impact.json")

    evidence_dir = run_dir / "evidence"
    if evidence_dir.exists() or evidence_dir.is_symlink():
        _require_dir_non_symlink(evidence_dir, "evidence")
        try:
            fp_entries = sorted(os.scandir(evidence_dir), key=lambda e: e.name)
        except OSError as exc:
            raise CompanionImportError(f"could not scan evidence directory: {exc}") from exc
        for fp_entry in fp_entries:
            fp_path = Path(fp_entry.path)
            if fp_entry.is_symlink():
                raise CompanionImportError(f"evidence/{fp_entry.name}: symbolic links are not allowed")
            if not fp_entry.is_dir(follow_symlinks=False):
                raise CompanionImportError(f"evidence/{fp_entry.name}: unexpected non-directory entry")
            if not _is_sha256_hex(fp_entry.name):
                raise CompanionImportError(f"evidence/{fp_entry.name}: invalid companion definition directory name")
            try:
                child_entries = sorted(os.scandir(fp_path), key=lambda e: e.name)
            except OSError as exc:
                raise CompanionImportError(f"evidence/{fp_entry.name}: could not scan directory") from exc
            for child in child_entries:
                rel = f"evidence/{fp_entry.name}/{child.name}"
                if child.is_symlink():
                    raise CompanionImportError(f"{rel}: symbolic links are not allowed")
                if not child.is_file(follow_symlinks=False):
                    raise CompanionImportError(f"{rel}: expected a regular file")
                resolved_child = Path(child.path).resolve(strict=True)
                if not resolved_child.is_relative_to(root_resolved):
                    raise CompanionImportError(f"{rel}: escapes run directory")
                found.add(rel)

    return found


def _validate_companion_rel_path(rel: Any) -> str:
    if not isinstance(rel, str) or not rel or "\0" in rel or "\\" in rel or rel.startswith("/") or rel.endswith("/"):
        raise CompanionImportError(f"unsafe companion artifact path: {rel!r}")
    parts = Path(rel).parts
    if any(part in ("", ".", "..") for part in parts):
        raise CompanionImportError(f"unsafe companion artifact path: {rel!r}")
    if Path(rel).as_posix() != rel:
        raise CompanionImportError(f"non-canonical companion artifact path: {rel!r}")
    if rel == "observations_impact.json":
        return rel
    if (
        len(parts) == 3
        and parts[0] == "evidence"
        and _is_sha256_hex(parts[1])
        and parts[2] in ALLOWED_COMPANION_FILES
    ):
        return rel
    raise CompanionImportError(f"unsupported companion artifact path: {rel!r}")


def verify_companion_results_inventory(run_dir: Path, report: dict[str, Any]) -> dict[str, str]:
    """Verify companionResults keys, path safety, symlink absence, inventory equality, and SHA-256 digests."""
    manifest = report.get("manifest", {})
    large_branch = manifest.get("largeBranch") if isinstance(manifest, dict) else None
    expects_companion = isinstance(large_branch, dict) and bool(large_branch.get("companionEvidence"))

    declared = report.get("companionResults")
    actual_files = _scan_actual_companion_files(run_dir)

    if declared is None:
        if expects_companion:
            raise CompanionImportError("manifest.json declares companionEvidence but is missing companionResults")
        if any(rel.startswith("evidence/") for rel in actual_files):
            raise CompanionImportError("unexpected undeclared companion evidence directory in run_dir")
        return {}

    if not isinstance(declared, dict):
        raise CompanionImportError("manifest.json: 'companionResults' must be a JSON object")
    if expects_companion and not declared:
        raise CompanionImportError("manifest.json: empty companionResults for companion-enabled run")

    validated_expected: dict[str, str] = {}
    for raw_rel, expected_sha in declared.items():
        rel = _validate_companion_rel_path(raw_rel)
        if not _is_sha256_hex(expected_sha):
            raise CompanionImportError(f"companionResults['{rel}']: expected lowercase 64-hex SHA-256")
        validated_expected[rel] = expected_sha

    if actual_files != set(validated_expected.keys()):
        missing = sorted(set(validated_expected.keys()) - actual_files)
        extra = sorted(actual_files - set(validated_expected.keys()))
        if missing:
            raise CompanionImportError(f"missing companion artifact(s): {', '.join(missing[:3])}")
        raise CompanionImportError(f"unexpected undeclared companion artifact(s): {', '.join(extra[:3])}")

    root_resolved = run_dir.resolve(strict=True)
    for rel, expected_sha in sorted(validated_expected.items()):
        target = run_dir / rel
        _require_regular_non_symlink(target, rel)
        resolved = target.resolve(strict=True)
        if not resolved.is_relative_to(root_resolved):
            raise CompanionImportError(f"{rel}: escapes run directory")
        actual_sha = file_sha256(target)
        if not hmac.compare_digest(actual_sha, expected_sha):
            raise CompanionImportError(f"companion artifact SHA-256 mismatch: {rel}")

    return validated_expected


def classify_evaluation_record(record: dict[str, Any], line_no: int) -> str:
    """Classify an evaluations.jsonl record as companion_stub, inline_with_companion, limit_exceeded, or ordinary_inline."""
    loc = f"evaluations.jsonl line {line_no}"
    before = record.get("before")
    after = record.get("after")
    diff = record.get("difference")
    if not isinstance(before, dict) or not isinstance(after, dict) or not isinstance(diff, dict):
        raise CompanionImportError(f"{loc}: before, after, and difference must be JSON objects")

    has_b_ce = "companionEvidence" in before and before["companionEvidence"] is not None
    has_a_ce = "companionEvidence" in after and after["companionEvidence"] is not None
    if has_b_ce != has_a_ce:
        raise CompanionImportError(f"{loc}: asymmetric companionEvidence metadata between before and after")

    if has_b_ce:
        b_ce = before["companionEvidence"]
        a_ce = after["companionEvidence"]
        if not isinstance(b_ce, dict) or not isinstance(a_ce, dict):
            raise CompanionImportError(f"{loc}: companionEvidence must be a JSON object")

        b_is_stub = "sideStatus" in b_ce
        a_is_stub = "sideStatus" in a_ce
        if b_is_stub != a_is_stub:
            raise CompanionImportError(f"{loc}: asymmetric companion stub shape between before and after")

        fp = record.get("fingerprint")
        if b_ce.get("fingerprint") != fp or a_ce.get("fingerprint") != fp:
            raise CompanionImportError(f"{loc}: companionEvidence fingerprint mismatch")

        b_man = b_ce.get("manifestSha256")
        a_man = a_ce.get("manifestSha256")
        b_ev = b_ce.get("evidenceSha256")
        a_ev = a_ce.get("evidenceSha256")
        if not _is_sha256_hex(b_man) or b_man != a_man:
            raise CompanionImportError(f"{loc}: invalid or mismatched companion manifestSha256")
        if not _is_sha256_hex(b_ev) or b_ev != a_ev:
            raise CompanionImportError(f"{loc}: invalid or mismatched companion evidenceSha256")

        if b_is_stub:
            if before.get("members") != {} or after.get("members") != {}:
                raise CompanionImportError(f"{loc}: companion stub must have empty inline members")
            if diff.get("status") not in ("partial", "unavailable"):
                raise CompanionImportError(f"{loc}: invalid companion stub difference status")
            for k in ("added", "removed", "shared", "labelsChanged", "metadataChanged", "pathsChanged"):
                if diff.get(k) is not None:
                    raise CompanionImportError(f"{loc}: companion stub difference['{k}'] must be null")
            if b_ce.get("sideStatus") not in ALLOWED_SIDE_STATUSES or a_ce.get("sideStatus") not in ALLOWED_SIDE_STATUSES:
                raise CompanionImportError(f"{loc}: invalid companion stub sideStatus")
            if b_ce.get("comparisonStatus") != a_ce.get("comparisonStatus") or b_ce.get("comparisonStatus") not in ("complete", "unavailable"):
                raise CompanionImportError(f"{loc}: invalid or mismatched companion comparisonStatus")
            if not isinstance(b_ce.get("counts"), dict) or b_ce.get("counts") != a_ce.get("counts"):
                raise CompanionImportError(f"{loc}: invalid or mismatched companion counts")
            return "companion_stub"

        return "inline_with_companion"

    # No companionEvidence block: check if limit_exceeded
    b_diags = before.get("diagnostics") if isinstance(before.get("diagnostics"), list) else []
    a_diags = after.get("diagnostics") if isinstance(after.get("diagnostics"), list) else []
    is_limit_exceeded = any(
        isinstance(d, str) and d.startswith("Inline evaluation member limit exceeded")
        for d in (*b_diags, *a_diags)
    )
    if is_limit_exceeded:
        if (
            before.get("status") != "unavailable"
            or after.get("status") != "unavailable"
            or diff.get("status") != "unavailable"
            or before.get("members") != {}
            or after.get("members") != {}
        ):
            raise CompanionImportError(f"{loc}: inconsistent limit_exceeded record")
        return "limit_exceeded"

    return "ordinary_inline"


def _comparison_mode(large_ontologies: bool) -> str:
    return "large-branches+large-ontologies" if large_ontologies else "large-branches"


def _project_sources(raw_sources: Any, label: str) -> list[dict[str, Any]]:
    if not isinstance(raw_sources, list):
        raise CompanionImportError(f"{label}: expected sources list")
    out: list[dict[str, Any]] = []
    for idx, entry in enumerate(raw_sources):
        if not isinstance(entry, dict):
            raise CompanionImportError(f"{label}[{idx}]: expected source object")
        out.append({k: entry.get(k) for k in SOURCE_SPEC_KEYS})
    return out


def verify_and_prepare_companion_definition(
    *,
    run_dir: Path,
    report: dict[str, Any],
    companion_digests: dict[str, str],
    fingerprint: str,
    eval_record: dict[str, Any],
    eval_kind: str,
    verify_jsonl: bool = True,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Verify full chain for one companion-backed definition and build its export request."""
    if not _is_sha256_hex(fingerprint):
        raise CompanionImportError(f"companion definition fingerprint must be lowercase 64-hex: {fingerprint!r}")

    rel_man = f"evidence/{fingerprint}/manifest.json"
    rel_sum = f"evidence/{fingerprint}/summary.json"
    rel_db = f"evidence/{fingerprint}/evidence.sqlite"
    rel_add = f"evidence/{fingerprint}/added.jsonl"
    rel_rem = f"evidence/{fingerprint}/removed.jsonl"

    for req_rel in (rel_man, rel_sum, rel_db):
        if req_rel not in companion_digests:
            raise CompanionImportError(f"missing verified companion artifact: {req_rel}")

    ev_dir = run_dir / "evidence" / fingerprint
    _require_dir_non_symlink(ev_dir, f"evidence/{fingerprint}")
    ev_manifest = _parse_strict_json_object((run_dir / rel_man).read_bytes(), rel_man)
    ev_summary = _parse_strict_json_object((run_dir / rel_sum).read_bytes(), rel_sum)

    schema_version = ev_manifest.get("schemaVersion")
    if not _is_exact_int(schema_version) or schema_version not in SUPPORTED_SCHEMA_VERSIONS:
        raise CompanionImportError(f"{rel_man}: unsupported schemaVersion {schema_version!r}")
    engine_version = ev_manifest.get("engineVersion")
    if not isinstance(engine_version, str) or engine_version not in SUPPORTED_ENGINE_VERSIONS:
        raise CompanionImportError(f"{rel_man}: unsupported engineVersion {engine_version!r}")

    if ev_manifest.get("fingerprint") != fingerprint or ev_summary.get("fingerprint") != fingerprint:
        raise CompanionImportError(f"evidence/{fingerprint}: fingerprint mismatch")

    overall_status = ev_manifest.get("status")
    if overall_status not in ("complete", "unavailable") or ev_summary.get("status") != overall_status:
        raise CompanionImportError(f"evidence/{fingerprint}: invalid or mismatched status")

    run_manifest = report["manifest"]
    expected_corpus = run_manifest.get("corpus")
    expected_scope = run_manifest.get("input", {}).get("scope") if isinstance(run_manifest.get("input"), dict) else None
    expected_policy = run_manifest.get("policy")
    expected_before = run_manifest.get("before")
    expected_after = run_manifest.get("after")
    expected_upgrade = run_manifest.get("upgradePinsFor")
    expected_catalog_sha = run_manifest.get("catalogSha256")
    run_large_branch = run_manifest.get("largeBranch")

    if not isinstance(run_large_branch, dict) or not run_large_branch.get("enabled") or not run_large_branch.get("companionEvidence"):
        raise CompanionImportError("run manifest does not authorize companionEvidence import")

    if expected_corpus is not None:
        if ev_manifest.get("corpus") != expected_corpus or ev_summary.get("corpus") != expected_corpus:
            raise CompanionImportError(f"evidence/{fingerprint}: corpus mismatch with run manifest")
    if expected_scope is not None:
        if ev_manifest.get("scope") != expected_scope or ev_summary.get("scope") != expected_scope:
            raise CompanionImportError(f"evidence/{fingerprint}: scope mismatch with run manifest")

    ev_request = ev_manifest.get("request")
    if not isinstance(ev_request, dict):
        raise CompanionImportError(f"{rel_man}: missing 'request' object")

    if not isinstance(expected_policy, str) or ev_request.get("policy") != expected_policy or ev_summary.get("policy") != expected_policy:
        raise CompanionImportError(f"evidence/{fingerprint}: policy mismatch with run manifest")
    if not isinstance(expected_before, dict) or ev_request.get("before") != expected_before:
        raise CompanionImportError(f"evidence/{fingerprint}: before release map mismatch")
    if not isinstance(expected_after, dict) or ev_request.get("after") != expected_after:
        raise CompanionImportError(f"evidence/{fingerprint}: after release map mismatch")
    if ev_request.get("upgradePinsFor") != expected_upgrade or ev_summary.get("upgradePinsFor") != expected_upgrade:
        raise CompanionImportError(f"evidence/{fingerprint}: upgradePinsFor mismatch")

    run_large_ont = bool(run_large_branch.get("largeOntologies", False))
    run_mode = run_large_branch.get("mode", _comparison_mode(run_large_ont))
    if run_mode not in SUPPORTED_MODES:
        raise CompanionImportError(f"unsupported run mode: {run_mode!r}")

    if engine_version == "1.0.0":
        ev_mode = ev_manifest.get("mode", "large-branches")
        if ev_mode != "large-branches":
            raise CompanionImportError(f"{rel_man}: invalid mode for legacy 1.0.0 evidence")
        if ev_manifest.get("limits", {}).get("allowLargeOntologies") or ev_request.get("largeOntologies"):
            raise CompanionImportError(f"{rel_man}: legacy 1.0.0 evidence cannot enable largeOntologies")
        ev_large_ont = False
    else:
        ev_mode = ev_manifest.get("mode")
        if ev_mode not in SUPPORTED_MODES:
            raise CompanionImportError(f"{rel_man}: unsupported mode {ev_mode!r}")
        ev_large_ont = ev_mode == "large-branches+large-ontologies"
        if (
            ev_request.get("largeOntologies") is not ev_large_ont
            or ev_manifest.get("limits", {}).get("allowLargeOntologies") is not ev_large_ont
            or ev_summary.get("mode") != ev_mode
            or ev_summary.get("largeOntologies") is not ev_large_ont
        ):
            raise CompanionImportError(f"evidence/{fingerprint}: inconsistent largeOntologies/mode metadata")
        worker = ev_manifest.get("worker")
        if (
            not isinstance(worker, dict)
            or worker.get("engineVersion") != engine_version
            or worker.get("schemaVersion") != schema_version
            or not isinstance(worker.get("mainClass"), str)
            or not worker["mainClass"]
        ):
            raise CompanionImportError(f"{rel_man}: missing or inconsistent worker identity")

    if ev_mode != run_mode or ev_large_ont != run_large_ont:
        raise CompanionImportError(f"evidence/{fingerprint}: mode mismatch (expected {run_mode}, got {ev_mode})")

    # Verify catalog and snapshot release chain
    ev_inputs = ev_manifest.get("inputs")
    if not isinstance(ev_inputs, dict):
        raise CompanionImportError(f"{rel_man}: missing 'inputs' object")
    if expected_catalog_sha is not None and ev_inputs.get("catalogSha256") != expected_catalog_sha:
        raise CompanionImportError(f"evidence/{fingerprint}: catalogSha256 mismatch with run manifest")

    expected_snapshots_list: list[dict[str, Any]] = []
    run_snaps_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    run_snaps = run_manifest.get("snapshots")
    if isinstance(run_snaps, list):
        for s in run_snaps:
            if not isinstance(s, dict):
                continue
            if s.get("unavailable"):
                continue
            ac = s.get("acronym")
            ver = s.get("version")
            sq = s.get("sqlite")
            src = s.get("source")
            if isinstance(ac, str) and isinstance(ver, str) and _is_sha256_hex(sq):
                run_snaps_by_key[(ac, ver)] = s
                expected_snapshots_list.append(
                    {"acronym": ac, "version": ver, "sqlite": sq, "source": src}
                )

    ev_snaps = ev_inputs.get("snapshots")
    if not isinstance(ev_snaps, list):
        raise CompanionImportError(f"{rel_man}: inputs.snapshots must be a list")
    for s in ev_snaps:
        if not isinstance(s, dict):
            raise CompanionImportError(f"{rel_man}: snapshot entry must be an object")
        key = (s.get("acronym"), s.get("versionId"))
        run_snap = run_snaps_by_key.get(key)  # type: ignore[arg-type]
        if run_snap is None:
            raise CompanionImportError(f"evidence/{fingerprint}: snapshot {key[0]}@{key[1]} absent from run manifest")
        if run_snap.get("sqlite") != s.get("sqliteSha256"):
            raise CompanionImportError(f"evidence/{fingerprint}: snapshot sqlite digest mismatch for {key[0]}@{key[1]}")
        if run_snap.get("source") != s.get("sourceFileHash"):
            raise CompanionImportError(f"evidence/{fingerprint}: snapshot source hash mismatch for {key[0]}@{key[1]}")

    # Verify companion outputs map matches companionResults
    ev_outputs = ev_manifest.get("outputs")
    if not isinstance(ev_outputs, dict):
        raise CompanionImportError(f"{rel_man}: missing 'outputs' object")

    if ev_outputs.get("summary.json") != companion_digests[rel_sum]:
        raise CompanionImportError(f"{rel_man}: outputs['summary.json'] mismatch with companionResults")
    if ev_outputs.get("evidence.sqlite") != companion_digests[rel_db]:
        raise CompanionImportError(f"{rel_man}: outputs['evidence.sqlite'] mismatch with companionResults")

    expected_added_sha: str | None = None
    expected_removed_sha: str | None = None
    if overall_status == "complete":
        if rel_add not in companion_digests or rel_rem not in companion_digests:
            raise CompanionImportError(f"evidence/{fingerprint}: complete companion missing added.jsonl or removed.jsonl")
        if ev_outputs.get("added.jsonl") != companion_digests[rel_add]:
            raise CompanionImportError(f"{rel_man}: outputs['added.jsonl'] mismatch with companionResults")
        if ev_outputs.get("removed.jsonl") != companion_digests[rel_rem]:
            raise CompanionImportError(f"{rel_man}: outputs['removed.jsonl'] mismatch with companionResults")
        expected_added_sha = companion_digests[rel_add]
        expected_removed_sha = companion_digests[rel_rem]
    else:
        if rel_add in companion_digests or rel_rem in companion_digests:
            raise CompanionImportError(f"evidence/{fingerprint}: unavailable companion must not include delta files")
        if "added.jsonl" in ev_outputs or "removed.jsonl" in ev_outputs:
            raise CompanionImportError(f"{rel_man}: unavailable companion outputs must not list delta files")

    # Check summary sides and count invariants
    sides = ev_summary.get("sides")
    if not isinstance(sides, dict) or not isinstance(sides.get("before"), dict) or not isinstance(sides.get("after"), dict):
        raise CompanionImportError(f"{rel_sum}: missing before/after side summaries")
    before_sum = sides["before"]
    after_sum = sides["after"]
    before_status = before_sum.get("status")
    after_status = after_sum.get("status")
    if before_status not in ALLOWED_SIDE_STATUSES or after_status not in ALLOWED_SIDE_STATUSES:
        raise CompanionImportError(f"{rel_sum}: invalid side status")
    if overall_status == "complete" and (before_status != "complete" or after_status != "complete"):
        raise CompanionImportError(f"{rel_sum}: complete comparison requires complete before and after sides")
    if overall_status == "unavailable" and before_status == "complete" and after_status == "complete":
        raise CompanionImportError(f"{rel_sum}: unavailable comparison cannot have two complete sides")

    expected_counts = {k: ev_summary.get(k) for k in SUMMARY_COUNT_KEYS}
    if overall_status == "complete":
        for k in SUMMARY_COUNT_KEYS:
            if not _is_exact_int(expected_counts[k]) or expected_counts[k] < 0:
                raise CompanionImportError(f"{rel_sum}: invalid count for '{k}'")
        if expected_counts["before"] != expected_counts["removed"] + expected_counts["shared"]:
            raise CompanionImportError(f"{rel_sum}: before != removed + shared")
        if expected_counts["after"] != expected_counts["added"] + expected_counts["shared"]:
            raise CompanionImportError(f"{rel_sum}: after != added + shared")
    else:
        for k in ("added", "removed", "shared", "labelsChanged", "pathsChanged", "metadataChanged"):
            if expected_counts[k] is not None:
                raise CompanionImportError(f"{rel_sum}: unavailable comparison must report null for '{k}'")

    # Cross-check evaluations.jsonl record against verified companion manifest & summary
    b_ce = eval_record["before"]["companionEvidence"]
    a_ce = eval_record["after"]["companionEvidence"]
    if not hmac.compare_digest(b_ce["manifestSha256"], companion_digests[rel_man]):
        raise CompanionImportError(f"evidence/{fingerprint}: evaluations.jsonl manifestSha256 mismatch")
    if not hmac.compare_digest(b_ce["evidenceSha256"], companion_digests[rel_db]):
        raise CompanionImportError(f"evidence/{fingerprint}: evaluations.jsonl evidenceSha256 mismatch")

    if eval_kind == "companion_stub":
        if ev_summary.get("inlineMode") != "companion":
            raise CompanionImportError(f"{rel_sum}: companion stub does not match summary inlineMode")
        if b_ce["comparisonStatus"] != overall_status or a_ce["comparisonStatus"] != overall_status:
            raise CompanionImportError(f"evidence/{fingerprint}: stub comparisonStatus mismatch")
        if b_ce["sideStatus"] != before_status or a_ce["sideStatus"] != after_status:
            raise CompanionImportError(f"evidence/{fingerprint}: stub sideStatus mismatch")
        if b_ce.get("memberCount") != before_sum.get("memberCount") or a_ce.get("memberCount") != after_sum.get("memberCount"):
            raise CompanionImportError(f"evidence/{fingerprint}: stub memberCount mismatch")
        if b_ce["counts"] != expected_counts:
            raise CompanionImportError(f"evidence/{fingerprint}: stub counts mismatch with summary.json")

        for side_name, side_sum in (("before", before_sum), ("after", after_sum)):
            stub_side = eval_record[side_name]
            expected_sources = _project_sources(side_sum.get("sources"), f"{rel_sum}.sides.{side_name}.sources")
            if stub_side.get("sources") != expected_sources:
                raise CompanionImportError(f"evidence/{fingerprint}: stub {side_name}.sources mismatch")
            expected_diags = list(side_sum.get("diagnostics", []))
            expected_stub_diags = expected_diags + [
                f"Detailed members stored in companion evidence artifact ({side_sum['status']})"
            ]
            if stub_side.get("diagnostics") != expected_stub_diags:
                raise CompanionImportError(f"evidence/{fingerprint}: stub {side_name}.diagnostics mismatch")
            expected_checks = ev_summary.get("probes", {}).get(side_name, {}) if isinstance(ev_summary.get("probes"), dict) else {}
            if stub_side.get("checks") != expected_checks:
                raise CompanionImportError(f"evidence/{fingerprint}: stub {side_name}.checks mismatch")
            expected_cov = ev_summary.get("inlineCoverage", {}).get(side_name) if isinstance(ev_summary.get("inlineCoverage"), dict) else None
            if stub_side.get("coverage") != expected_cov:
                raise CompanionImportError(f"evidence/{fingerprint}: stub {side_name}.coverage mismatch")
        expected_inline_mode = "companion"
    else:
        # inline_with_companion: members already inline; cross-check statuses & counts against companion summary
        if ev_summary.get("inlineMode") != "inline":
            raise CompanionImportError(f"{rel_sum}: inline record does not match summary inlineMode")
        if eval_record["before"].get("status") != before_status or eval_record["after"].get("status") != after_status:
            raise CompanionImportError(f"evidence/{fingerprint}: inline side status disagrees with companion summary")
        if eval_record["difference"].get("status") != overall_status:
            raise CompanionImportError(f"evidence/{fingerprint}: inline difference status disagrees with companion summary")
        if before_status == "complete" and len(eval_record["before"]["members"]) != before_sum.get("memberCount"):
            raise CompanionImportError(f"evidence/{fingerprint}: inline before member count disagrees with companion summary")
        if after_status == "complete" and len(eval_record["after"]["members"]) != after_sum.get("memberCount"):
            raise CompanionImportError(f"evidence/{fingerprint}: inline after member count disagrees with companion summary")
        expected_inline_mode = "inline"

    export_request = {
        "evidenceDir": str(ev_dir.resolve(strict=True)),
        "fingerprint": fingerprint,
        "expectedManifestSha256": companion_digests[rel_man],
        "expectedSummarySha256": companion_digests[rel_sum],
        "expectedEvidenceSha256": companion_digests[rel_db],
        "expectedAddedSha256": expected_added_sha,
        "expectedRemovedSha256": expected_removed_sha,
        "expectedCorpus": expected_corpus,
        "expectedScope": expected_scope,
        "expectedPolicy": expected_policy,
        "expectedMode": run_mode,
        "expectedLargeOntologies": run_large_ont,
        "expectedBefore": expected_before,
        "expectedAfter": expected_after,
        "expectedUpgradePinsFor": expected_upgrade,
        "expectedCatalogSha256": expected_catalog_sha,
        "expectedSnapshots": expected_snapshots_list,
        "verifyJsonl": bool(verify_jsonl),
        "timeoutMillis": int(timeout_seconds) * 1000,
    }

    return {
        "fingerprint": fingerprint,
        "eval_kind": eval_kind,
        "expected_inline_mode": expected_inline_mode,
        "expected_counts": expected_counts,
        "overall_status": overall_status,
        "before_status": before_status,
        "after_status": after_status,
        "engine_version": engine_version,
        "schema_version": schema_version,
        "mode": ev_mode,
        "manifest_sha256": companion_digests[rel_man],
        "summary_sha256": companion_digests[rel_sum],
        "evidence_sha256": companion_digests[rel_db],
        "added_sha256": expected_added_sha,
        "removed_sha256": expected_removed_sha,
        "ordered_inputs_sha256": None if engine_version == "1.0.0" else ev_inputs.get("orderedInputsSha256"),
        "export_request": export_request,
    }


def validate_field_companion_consistency(
    field_row: dict[str, Any],
    line_no: int,
    fp_info: dict[str, Any] | None,
    eval_kind: str,
) -> None:
    """Cross-check a fields.jsonl row's optional companion metadata against the verified definition."""
    loc = f"fields.jsonl line {line_no}"
    fp = field_row["fingerprint"]

    if "companionEvidence" in field_row and field_row["companionEvidence"] is not None:
        if fp_info is None:
            raise CompanionImportError(f"{loc}: field declares companionEvidence but definition has no companion evidence")
        if field_row["companionEvidence"] != f"evidence/{fp}":
            raise CompanionImportError(f"{loc}: field companionEvidence path does not match its fingerprint")

    if "inlineMode" in field_row and field_row["inlineMode"] is not None:
        if fp_info is not None:
            if field_row["inlineMode"] != fp_info["expected_inline_mode"]:
                raise CompanionImportError(f"{loc}: field inlineMode disagrees with evaluation record")
        elif eval_kind == "limit_exceeded":
            if field_row["inlineMode"] != "limit_exceeded":
                raise CompanionImportError(f"{loc}: field inlineMode disagrees with limit_exceeded evaluation")

    if "counts" in field_row and field_row["counts"] is not None and fp_info is not None:
        if field_row["counts"] != fp_info["expected_counts"]:
            raise CompanionImportError(f"{loc}: field counts disagree with verified companion summary")

    if fp_info is not None and fp_info["overall_status"] != "complete":
        if field_row["change"] != "unresolved":
            raise CompanionImportError(f"{loc}: incomplete companion definition cannot claim change={field_row['change']!r}")


def check_staging_disk_limit(db_path: Path, max_temp_bytes: int) -> None:
    total = 0
    for suffix in ("", "-journal", "-wal", "-shm"):
        p = Path(f"{db_path}{suffix}")
        try:
            st = os.lstat(p)
        except OSError:
            continue
        if stat.S_ISREG(st.st_mode):
            total += st.st_size
    if total > max_temp_bytes:
        raise CompanionImportError(
            f"staging index disk usage ({total} bytes) exceeded max_temp_bytes ({max_temp_bytes} bytes)"
        )


def verify_inputs_unchanged(
    *,
    run_dir: Path,
    expected_manifest_sha: str,
    expected_results_digests: dict[str, str],
    expected_companion_digests: dict[str, str],
    jar_path: Path,
    expected_jar_sha: str,
) -> None:
    """Re-verify every input file and directory inventory to catch mutation during build."""
    verify_run_structure_no_symlinks(run_dir)
    if not hmac.compare_digest(file_sha256(run_dir / "manifest.json"), expected_manifest_sha):
        raise CompanionImportError("manifest.json changed during build")
    for name, expected_sha in expected_results_digests.items():
        if not hmac.compare_digest(file_sha256(run_dir / name), expected_sha):
            raise CompanionImportError(f"{name} changed during build")
    actual_files = _scan_actual_companion_files(run_dir)
    if actual_files != set(expected_companion_digests.keys()):
        raise CompanionImportError("companion artifact inventory changed during build")
    for rel, expected_sha in sorted(expected_companion_digests.items()):
        if not hmac.compare_digest(file_sha256(run_dir / rel), expected_sha):
            raise CompanionImportError(f"companion artifact changed during build: {rel}")
    if not hmac.compare_digest(file_sha256(jar_path), expected_jar_sha):
        raise CompanionImportError("companion JAR changed during build")


@contextmanager
def companion_export_worker(
    *,
    jar_path: Path,
    target_db: Path,
    java_max_heap: str,
    max_temp_bytes: int,
    sqlite_cache_kib: int,
    timeout_seconds: int,
) -> Iterator[Callable[[dict[str, Any]], dict[str, Any]]]:
    """Launch ONE persistent bounded-heap Java worker to stream companion definitions into target_db."""
    cmd = [
        "java",
        f"-Xmx{java_max_heap}",
        "-cp",
        str(jar_path),
        EXPORTER_MAIN,
        EXPORTER_FLAG,
        "--target-db",
        str(target_db.resolve(strict=True)),
        "--max-temp-bytes",
        str(max_temp_bytes),
        "--sqlite-cache-kib",
        str(sqlite_cache_kib),
        "--timeout-millis",
        str(timeout_seconds * 1000),
    ]
    worker = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )

    def _terminate_worker() -> None:
        if worker.poll() is None:
            try:
                worker.send_signal(signal.SIGTERM)
                worker.wait(timeout=5)
            except Exception:
                try:
                    worker.kill()
                    worker.wait(timeout=5)
                except Exception:
                    pass

    def _read_concise_stderr() -> str:
        if worker.stderr is None:
            return ""
        try:
            raw = worker.stderr.read().strip()
        except Exception:
            return ""
        if not raw:
            return ""
        first_line = raw.splitlines()[-1].strip()
        return first_line[:300]

    def exchange(request_payload: dict[str, Any]) -> dict[str, Any]:
        assert worker.stdin is not None and worker.stdout is not None
        try:
            worker.stdin.write(_compact_json(request_payload) + "\n")
            worker.stdin.flush()
        except OSError as exc:
            _terminate_worker()
            err = _read_concise_stderr()
            raise CompanionImportError(err or f"companion export worker write failed: {exc}") from exc
        line = worker.stdout.readline()
        if not line:
            worker.wait(timeout=5)
            err = _read_concise_stderr()
            raise CompanionImportError(err or "companion export worker terminated unexpectedly")
        try:
            parsed = json.loads(line, parse_constant=_reject_json_constant, object_pairs_hook=_unique_keys)
        except (json.JSONDecodeError, ValueError) as exc:
            raise CompanionImportError("companion export worker returned malformed JSON") from exc
        if not isinstance(parsed, dict):
            raise CompanionImportError("companion export worker returned non-object response")
        return parsed

    def export_one(request_payload: dict[str, Any]) -> dict[str, Any]:
        # Java checks the deadline between batches. Bound a hung JVM or pipe too.
        expired = threading.Event()

        def expire() -> None:
            expired.set()
            worker.kill()

        timer = threading.Timer(timeout_seconds, expire)
        timer.start()
        try:
            result = exchange(request_payload)
        except (OSError, CompanionImportError, subprocess.TimeoutExpired) as exc:
            if expired.is_set():
                raise CompanionImportError("companion export timed out") from exc
            raise
        finally:
            timer.cancel()
            timer.join()
        if expired.is_set():
            raise CompanionImportError("companion export timed out")
        return result

    interrupted = False
    try:
        yield export_one
    except BaseException:
        interrupted = True
        _terminate_worker()
        raise
    finally:
        if worker.stdin is not None and not worker.stdin.closed:
            try:
                worker.stdin.close()
            except OSError:
                pass
        if worker.stdout is not None:
            try:
                worker.stdout.close()
            except OSError:
                pass
        if not interrupted:
            try:
                rc = worker.wait(timeout=10)
            except subprocess.TimeoutExpired as exc:
                _terminate_worker()
                if worker.stderr is not None:
                    worker.stderr.close()
                raise CompanionImportError("companion worker did not shut down") from exc
            stderr_msg = _read_concise_stderr()
            if worker.stderr is not None:
                try:
                    worker.stderr.close()
                except OSError:
                    pass
            if rc != 0:
                raise CompanionImportError(
                    stderr_msg or f"companion export worker exited with status {rc}"
                )
        else:
            if worker.stderr is not None:
                try:
                    worker.stderr.close()
                except OSError:
                    pass


def write_companion_provenance(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    manifest_sha256: str,
    fields_sha256: str,
    evaluations_sha256: str,
    companion_jar_sha256: str,
    exporter_class: str,
    exporter_version: str,
    java_max_heap: str,
    imported_definitions: int,
    inline_definitions: int,
    total_definitions: int,
    definition_rows: list[tuple[Any, ...]],
) -> None:
    """Create and populate auditable companion import provenance tables."""
    for stmt in COMPANION_PROVENANCE_TABLES:
        conn.execute(stmt)
    conn.execute(
        "INSERT INTO companion_import ("
        "id, importer_version, run_id, manifest_sha256, fields_sha256, evaluations_sha256, "
        "companion_jar_sha256, exporter_class, exporter_version, java_max_heap, "
        "imported_definitions, inline_definitions, total_definitions"
        ") VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            IMPORTER_VERSION,
            run_id,
            manifest_sha256,
            fields_sha256,
            evaluations_sha256,
            companion_jar_sha256,
            exporter_class,
            exporter_version,
            java_max_heap,
            imported_definitions,
            inline_definitions,
            total_definitions,
        ),
    )
    if definition_rows:
        conn.executemany(
            "INSERT INTO companion_import_definition ("
            "fingerprint, source_mode, comparison_status, before_status, after_status, "
            "engine_version, evidence_schema_version, mode, manifest_sha256, summary_sha256, "
            "evidence_sha256, added_sha256, removed_sha256, ordered_inputs_sha256, "
            "before_member_count, after_member_count, before_witness_count, after_witness_count"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            definition_rows,
        )
