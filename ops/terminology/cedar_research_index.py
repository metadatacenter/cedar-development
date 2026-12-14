#!/usr/bin/env python3
"""Offline SQLite index for a single saved CEDAR Research comparison run.

Builds a self-contained, read-only-queryable SQLite database from a verified
comparison run directory containing ``manifest.json``, ``fields.jsonl``, and
``evaluations.jsonl``, and exposes exact field, term-evidence, and member-page
queries via both Python functions and a JSON CLI.

SQLite schema (``PRAGMA user_version = 1``; standard SQLite for Python and Java
readers, using UTF-8 ``BINARY`` collation so ``ORDER BY iri`` matches Python's
``sorted()``):

- ``run_meta``: single row (``id = 1``) storing ``schema_version``, ``run_id``,
  imported ``field_count`` and ``evaluation_count``, and the opaque
  ``manifest_json`` report.
- ``evaluations`` (``WITHOUT ROWID``): one row per distinct ``fingerprint`` with
  ``difference_status`` and pre-summarized ``changes_json`` (difference arrays
  replaced by lengths, JSON nulls preserved, status omitted).
- ``evaluation_sides`` (``WITHOUT ROWID``): one row per ``(fingerprint, side)``
  storing ``status``, distinct ``member_count``, and verbatim per-side
  ``metadata_json`` (all expansion properties except ``members``).
- ``fields``: one row per field occurrence keyed by original file order
  (``row_order INTEGER PRIMARY KEY``), with unique ``field_id``,
  ``artifact_key``, ``change``, ``fingerprint``, and verbatim ``row_json``.
  Indexed by ``(fingerprint, row_order)``, ``(change, row_order)``,
  ``(artifact_key, row_order)``, and ``(artifact_key, change, row_order)``.
- ``member_evidence`` (``WITHOUT ROWID``): one row per
  ``(fingerprint, side, iri)`` storing verbatim ``evidence_json``, clustered by
  ``(fingerprint, side, iri)`` for ordered SQL paging and covered by the
  IRI-first reverse index ``idx_member_evidence_iri (iri, fingerprint, side)``.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import signal
import sqlite3
import sys
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any, NoReturn

try:
    import cedar_companion_index as _companion
except ModuleNotFoundError:  # pragma: no cover
    _script_dir = str(Path(__file__).resolve().parent)
    if _script_dir not in sys.path:
        sys.path.insert(0, _script_dir)
    import cedar_companion_index as _companion

SCHEMA_VERSION = 1

MANIFEST_FILENAME = "manifest.json"
FIELDS_FILENAME = "fields.jsonl"
EVALUATIONS_FILENAME = "evaluations.jsonl"

ALLOWED_CHANGES = frozenset(
    {"membership", "metadataOrPath", "unchanged", "pinned", "unresolved"}
)
ALLOWED_SIDES = frozenset({"before", "after"})
ALLOWED_SIDE_STATUSES = frozenset({"complete", "partial", "unavailable"})
DIFFERENCE_ARRAY_KEYS = (
    "added",
    "removed",
    "shared",
    "labelsChanged",
    "metadataChanged",
    "pathsChanged",
)
RESERVED_MEMBER_RESPONSE_KEYS = frozenset(
    {"run", "field", "side", "changes", "total", "members"}
)

DEFAULT_LIMIT = 25
MAX_LIMIT = 250

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")

_SCHEMA_TABLE_STATEMENTS = (
    """
    CREATE TABLE run_meta (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        schema_version INTEGER NOT NULL,
        run_id TEXT NOT NULL,
        field_count INTEGER NOT NULL,
        evaluation_count INTEGER NOT NULL,
        manifest_json TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE evaluations (
        fingerprint TEXT PRIMARY KEY,
        difference_status TEXT NOT NULL,
        changes_json TEXT NOT NULL
    ) WITHOUT ROWID
    """,
    """
    CREATE TABLE evaluation_sides (
        fingerprint TEXT NOT NULL REFERENCES evaluations(fingerprint),
        side TEXT NOT NULL CHECK (side IN ('before', 'after')),
        status TEXT NOT NULL CHECK (status IN ('complete', 'partial', 'unavailable')),
        member_count INTEGER NOT NULL,
        metadata_json TEXT NOT NULL,
        PRIMARY KEY (fingerprint, side)
    ) WITHOUT ROWID
    """,
    """
    CREATE TABLE fields (
        row_order INTEGER PRIMARY KEY,
        field_id INTEGER NOT NULL UNIQUE,
        artifact_key TEXT NOT NULL,
        change TEXT NOT NULL CHECK (
            change IN ('membership', 'metadataOrPath', 'unchanged', 'pinned', 'unresolved')
        ),
        fingerprint TEXT NOT NULL REFERENCES evaluations(fingerprint),
        row_json TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE member_evidence (
        fingerprint TEXT NOT NULL,
        side TEXT NOT NULL CHECK (side IN ('before', 'after')),
        iri TEXT NOT NULL,
        evidence_json TEXT NOT NULL,
        PRIMARY KEY (fingerprint, side, iri),
        FOREIGN KEY (fingerprint, side) REFERENCES evaluation_sides(fingerprint, side)
    ) WITHOUT ROWID
    """,
)

_SCHEMA_INDEX_STATEMENTS = (
    "CREATE INDEX idx_member_evidence_iri ON member_evidence (iri, fingerprint, side)",
    "CREATE INDEX idx_fields_fingerprint_order ON fields (fingerprint, row_order)",
    "CREATE INDEX idx_fields_change_order ON fields (change, row_order)",
    "CREATE INDEX idx_fields_key_order ON fields (artifact_key, row_order)",
    "CREATE INDEX idx_fields_key_change_order ON fields (artifact_key, change, row_order)",
)


class ResearchIndexError(ValueError):
    """Raised when building or querying a CEDAR Research SQLite index fails."""


def _reject_json_constant(value: str) -> NoReturn:
    raise ValueError(f"non-standard JSON constant not allowed: {value}")


def _is_exact_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_sha256_hex(value: Any) -> bool:
    return isinstance(value, str) and bool(_SHA256_HEX_RE.fullmatch(value))


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def _compact_json(value: Any) -> str:
    try:
        return json.dumps(
            value,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ResearchIndexError(f"failed to serialize JSON value: {exc}") from exc


def _parse_json_object(text: str, source_label: str) -> dict[str, Any]:
    try:
        parsed = json.loads(text, parse_constant=_reject_json_constant, object_pairs_hook=_unique_keys)
    except (json.JSONDecodeError, ValueError) as exc:
        raise ResearchIndexError(f"{source_label}: malformed JSON") from exc
    if not isinstance(parsed, dict):
        raise ResearchIndexError(f"{source_label}: expected a JSON object")
    return parsed


def _canonical_run_id(manifest_obj: Any) -> str:
    try:
        canonical = json.dumps(
            manifest_obj,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ResearchIndexError("manifest.json: manifest cannot be canonicalized") from exc
    return hashlib.sha256(canonical).hexdigest()


def _require_regular_file(path: Path, label: str) -> None:
    if not path.exists():
        raise ResearchIndexError(f"{label}: file not found")
    if not path.is_file():
        raise ResearchIndexError(f"{label}: expected a regular file")


def _load_and_verify_manifest(
    run_dir: Path,
) -> tuple[str, dict[str, str], str, dict[str, Any], str]:
    manifest_path = run_dir / MANIFEST_FILENAME
    _require_regular_file(manifest_path, MANIFEST_FILENAME)

    try:
        raw_bytes = manifest_path.read_bytes()
    except OSError as exc:
        raise ResearchIndexError(f"{MANIFEST_FILENAME}: could not read file") from exc

    manifest_sha256 = hashlib.sha256(raw_bytes).hexdigest()

    try:
        manifest_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ResearchIndexError(f"{MANIFEST_FILENAME}: invalid UTF-8") from exc

    report = _parse_json_object(manifest_text, MANIFEST_FILENAME)
    for required_key in ("run", "manifest", "results", "summary"):
        if required_key not in report:
            raise ResearchIndexError(
                f"{MANIFEST_FILENAME}: missing required key '{required_key}'"
            )

    if not isinstance(report["manifest"], dict):
        raise ResearchIndexError(f"{MANIFEST_FILENAME}: 'manifest' must be an object")
    if not isinstance(report["summary"], dict):
        raise ResearchIndexError(f"{MANIFEST_FILENAME}: 'summary' must be an object")

    run_id = report["run"]
    if not _is_sha256_hex(run_id):
        raise ResearchIndexError(
            f"{MANIFEST_FILENAME}: 'run' must be a lowercase 64-hex SHA-256 digest"
        )

    expected_run = _canonical_run_id(report["manifest"])
    if not hmac.compare_digest(run_id, expected_run):
        raise ResearchIndexError(f"{MANIFEST_FILENAME}: run ID does not match manifest digest")

    results = report["results"]
    if not isinstance(results, dict):
        raise ResearchIndexError(f"{MANIFEST_FILENAME}: 'results' must be an object")

    expected_digests: dict[str, str] = {}
    for filename in (FIELDS_FILENAME, EVALUATIONS_FILENAME):
        digest = results.get(filename)
        if not _is_sha256_hex(digest):
            raise ResearchIndexError(
                f"{MANIFEST_FILENAME}: results['{filename}'] must be a lowercase 64-hex SHA-256 digest"
            )
        expected_digests[filename] = digest

    return run_id, expected_digests, manifest_text, report, manifest_sha256


def _stream_jsonl(
    path: Path, expected_digest: str, label: str
) -> Iterator[tuple[int, dict[str, Any]]]:
    """Stream one JSON object per line while hashing the exact ingested bytes."""
    _require_regular_file(path, label)
    hasher = hashlib.sha256()

    try:
        fh = path.open("rb")
    except OSError as exc:
        raise ResearchIndexError(f"{label}: could not open file") from exc

    with fh:
        for line_no, raw_line in enumerate(fh, start=1):
            hasher.update(raw_line)
            try:
                text = raw_line.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ResearchIndexError(f"{label} line {line_no}: invalid UTF-8") from exc
            if not text.rstrip("\r\n"):
                raise ResearchIndexError(f"{label} line {line_no}: unexpected blank line")
            record = _parse_json_object(text, f"{label} line {line_no}")
            yield line_no, record

    actual_digest = hasher.hexdigest()
    if not hmac.compare_digest(actual_digest, expected_digest):
        raise ResearchIndexError(f"{label}: SHA-256 digest mismatch")


def _validate_side(
    side_obj: Any, side_name: str, line_no: int
) -> tuple[str, dict[str, list[Any]], str]:
    location = f"{EVALUATIONS_FILENAME} line {line_no} ({side_name})"
    if not isinstance(side_obj, dict):
        raise ResearchIndexError(f"{location}: expected a JSON object")

    status = side_obj.get("status")
    if not isinstance(status, str) or status not in ALLOWED_SIDE_STATUSES:
        raise ResearchIndexError(f"{location}: invalid side status")

    members = side_obj.get("members")
    if not isinstance(members, dict):
        raise ResearchIndexError(f"{location}: 'members' must be a JSON object")

    for iri, evidence_list in members.items():
        if not isinstance(iri, str):
            raise ResearchIndexError(f"{location}: member key must be a string")
        if not isinstance(evidence_list, list):
            raise ResearchIndexError(f"{location}: member evidence must be a JSON array")

    metadata = {k: v for k, v in side_obj.items() if k != "members"}
    return status, members, _compact_json(metadata)


def _summarize_difference(diff_obj: Any, line_no: int) -> tuple[str, str]:
    location = f"{EVALUATIONS_FILENAME} line {line_no} (difference)"
    if not isinstance(diff_obj, dict):
        raise ResearchIndexError(f"{location}: expected a JSON object")

    diff_status = diff_obj.get("status")
    if diff_status not in ("complete", "partial", "unavailable"):
        raise ResearchIndexError(f"{location}: missing or invalid 'status'")
    if not all(key in diff_obj for key in DIFFERENCE_ARRAY_KEYS):
        raise ResearchIndexError(f"{location}: missing difference category")

    changes: dict[str, Any] = {}
    for key, value in diff_obj.items():
        if key == "status":
            continue
        if key in DIFFERENCE_ARRAY_KEYS:
            if (diff_status == "unavailable" and value is not None) or (diff_status == "complete" and value is None):
                raise ResearchIndexError(f"{location}: inconsistent difference status")
            if value is None:
                changes[key] = None
            elif isinstance(value, list):
                changes[key] = len(value)
            else:
                raise ResearchIndexError(
                    f"{location}: '{key}' must be a JSON array or null"
                )
        elif value is None:
            changes[key] = None
        elif isinstance(value, list):
            changes[key] = len(value)
        else:
            changes[key] = value

    return diff_status, _compact_json(changes)


def _validate_field_record(
    record: dict[str, Any], line_no: int
) -> tuple[int, str, str, str, str]:
    location = f"{FIELDS_FILENAME} line {line_no}"

    field_id = record.get("field")
    if not _is_exact_int(field_id) or not -(2**63) <= field_id < 2**63:
        raise ResearchIndexError(f"{location}: 'field' must be an integer")

    artifact_key = record.get("key")
    if not isinstance(artifact_key, str):
        raise ResearchIndexError(f"{location}: 'key' must be a string")

    change = record.get("change")
    if not isinstance(change, str) or change not in ALLOWED_CHANGES:
        raise ResearchIndexError(f"{location}: invalid 'change' value")

    fingerprint = record.get("fingerprint")
    if not isinstance(fingerprint, str) or not fingerprint:
        raise ResearchIndexError(f"{location}: 'fingerprint' must be a non-empty string")

    return field_id, artifact_key, change, fingerprint, _compact_json(record)


def _check_output_target(
    run_dir: Path,
    output_path: Path,
    *,
    companion_jar: Path | None = None,
) -> None:
    run_dir_resolved = run_dir.resolve()
    protected = {
        run_dir_resolved,
        (run_dir / MANIFEST_FILENAME).resolve(),
        (run_dir / FIELDS_FILENAME).resolve(),
        (run_dir / EVALUATIONS_FILENAME).resolve(),
    }
    if companion_jar is not None:
        protected.add(companion_jar.resolve())
    if output_path.is_symlink():
        raise ResearchIndexError("output path must not be a symbolic link")
    output_resolved = output_path.resolve()
    if (
        output_resolved in protected
        or output_resolved.is_relative_to(run_dir_resolved)
        or (output_path.exists() and any(p.exists() and output_path.samefile(p) for p in protected))
    ):
        raise ResearchIndexError(
            "output path must not overwrite the run directory or source files"
        )
    if output_path.exists() and output_path.is_dir():
        raise ResearchIndexError("output path must not be a directory")


def _unlink_staging_files(tmp_path: Path) -> None:
    for suffix in ("", "-journal", "-wal", "-shm"):
        try:
            Path(f"{tmp_path}{suffix}").unlink(missing_ok=True)
        except OSError:
            pass


def _verify_reverse_lookup_plan(conn: sqlite3.Connection) -> None:
    plan_rows = conn.execute(
        "EXPLAIN QUERY PLAN "
        "WITH matched_fingerprints AS ("
        "  SELECT DISTINCT me.fingerprint FROM member_evidence AS me WHERE me.iri = ?"
        ") "
        "SELECT f.fingerprint, f.row_json "
        "FROM matched_fingerprints AS mf "
        "JOIN fields AS f ON f.fingerprint = mf.fingerprint "
        "ORDER BY f.row_order ASC LIMIT ?",
        ("https://example.org/probe", 25),
    ).fetchall()
    details = [str(row[-1]) for row in plan_rows]
    if not any("idx_member_evidence_iri" in line for line in details):
        raise ResearchIndexError("reverse lookup query plan does not use idx_member_evidence_iri")
    if any(
        "SCAN" in line.upper() and "member_evidence" in line and "INDEX" not in line.upper()
        for line in details
    ):
        raise ResearchIndexError("reverse lookup query plan unexpectedly scans member_evidence")


def _verify_member_counts(conn: sqlite3.Connection) -> None:
    mismatched = conn.execute(
        "SELECT COUNT(*) FROM evaluation_sides s "
        "WHERE s.member_count != ("
        "  SELECT COUNT(*) FROM member_evidence m "
        "  WHERE m.fingerprint = s.fingerprint AND m.side = s.side"
        ")"
    ).fetchone()[0]
    if mismatched != 0:
        raise ResearchIndexError("evaluation_sides.member_count does not match member_evidence row counts")


def _insert_inline_evaluation(
    conn: sqlite3.Connection,
    fingerprint: str,
    record: dict[str, Any],
    line_no: int,
) -> tuple[str, str, str, int, int, int, int]:
    diff_status, changes_json = _summarize_difference(record["difference"], line_no)
    before_status, before_members, before_meta_json = _validate_side(
        record["before"], "before", line_no
    )
    after_status, after_members, after_meta_json = _validate_side(
        record["after"], "after", line_no
    )
    if diff_status == "complete" and (before_status != "complete" or after_status != "complete"):
        raise ResearchIndexError(f"{EVALUATIONS_FILENAME} line {line_no}: incomplete side")

    conn.execute(
        "INSERT INTO evaluations (fingerprint, difference_status, changes_json) VALUES (?, ?, ?)",
        (fingerprint, diff_status, changes_json),
    )
    conn.executemany(
        "INSERT INTO evaluation_sides "
        "(fingerprint, side, status, member_count, metadata_json) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            (fingerprint, "before", before_status, len(before_members), before_meta_json),
            (fingerprint, "after", after_status, len(after_members), after_meta_json),
        ),
    )

    before_witnesses = 0
    if before_members:
        rows = []
        for iri, paths in before_members.items():
            before_witnesses += len(paths)
            rows.append((fingerprint, "before", iri, _compact_json(paths)))
        conn.executemany(
            "INSERT INTO member_evidence (fingerprint, side, iri, evidence_json) "
            "VALUES (?, ?, ?, ?)",
            rows,
        )
    after_witnesses = 0
    if after_members:
        rows = []
        for iri, paths in after_members.items():
            after_witnesses += len(paths)
            rows.append((fingerprint, "after", iri, _compact_json(paths)))
        conn.executemany(
            "INSERT INTO member_evidence (fingerprint, side, iri, evidence_json) "
            "VALUES (?, ?, ?, ?)",
            rows,
        )
    return (
        diff_status,
        before_status,
        after_status,
        len(before_members),
        len(after_members),
        before_witnesses,
        after_witnesses,
    )


def _create_private_temp_sibling(output_path: Path) -> Path:
    parent = output_path.parent
    try:
        parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{output_path.name}.",
            suffix=".tmp",
            dir=str(parent),
        )
    except OSError as exc:
        raise ResearchIndexError(f"could not create temporary database file: {exc}") from exc

    try:
        if os.name == "posix":
            os.fchmod(fd, 0o600)
    finally:
        os.close(fd)

    return Path(tmp_name)


def _build_with_companion(
    run_path: Path,
    output_path: Path,
    *,
    companion_jar: Path,
    java_max_heap: str | None,
    max_temp_bytes: int | None,
    sqlite_cache_kib: int | None,
    timeout_seconds: int | None,
    verify_jsonl: bool,
) -> dict[str, Any]:
    try:
        opts = _companion.resolve_companion_options(
            companion_jar=companion_jar,
            java_max_heap=java_max_heap,
            max_temp_bytes=max_temp_bytes,
            sqlite_cache_kib=sqlite_cache_kib,
            timeout_seconds=timeout_seconds,
        )
        _check_output_target(run_path, output_path, companion_jar=opts["jar_path"])
        _companion.verify_run_structure_no_symlinks(run_path)
        run_id, expected_digests, manifest_text, report, manifest_sha = _load_and_verify_manifest(run_path)
        companion_digests = _companion.verify_companion_results_inventory(run_path, report)
    except _companion.CompanionImportError as exc:
        raise ResearchIndexError(str(exc)) from exc

    tmp_path = _create_private_temp_sibling(output_path)
    conn: sqlite3.Connection | None = None
    prev_sigterm = None
    in_main_thread = threading.current_thread() is threading.main_thread()
    if in_main_thread and hasattr(signal, "SIGTERM"):
        def _handle_sigterm(signum: int, _frame: Any) -> NoReturn:
            raise KeyboardInterrupt(f"terminated by signal {signum}")

        prev_sigterm = signal.signal(signal.SIGTERM, _handle_sigterm)

    try:
        # Phase 1: stream & verify evaluations.jsonl, insert inline evaluations, queue companion stubs,
        # and pre-validate fields.jsonl before launching any Java exporter worker.
        conn = sqlite3.connect(str(tmp_path), isolation_level=None)
        conn.execute("PRAGMA journal_mode = DELETE;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA temp_store = FILE;")
        conn.execute(f"PRAGMA cache_size = -{opts['sqlite_cache_kib']};")
        conn.execute("BEGIN IMMEDIATE;")
        for stmt in _SCHEMA_TABLE_STATEMENTS:
            conn.execute(stmt)

        eval_fingerprints: set[str] = set()
        eval_kinds: dict[str, str] = {}
        companion_info_by_fp: dict[str, dict[str, Any]] = {}
        pending_companion_exports: list[dict[str, Any]] = []
        provenance_rows: list[tuple[Any, ...]] = []

        for line_no, record in _stream_jsonl(
            run_path / EVALUATIONS_FILENAME,
            expected_digests[EVALUATIONS_FILENAME],
            EVALUATIONS_FILENAME,
        ):
            fingerprint = record.get("fingerprint")
            if not isinstance(fingerprint, str) or not fingerprint:
                raise ResearchIndexError(
                    f"{EVALUATIONS_FILENAME} line {line_no}: 'fingerprint' must be a non-empty string"
                )
            if fingerprint in eval_fingerprints:
                raise ResearchIndexError(
                    f"{EVALUATIONS_FILENAME} line {line_no}: duplicate fingerprint"
                )
            eval_fingerprints.add(fingerprint)

            if "before" not in record or "after" not in record or "difference" not in record:
                raise ResearchIndexError(
                    f"{EVALUATIONS_FILENAME} line {line_no}: missing required evaluation keys"
                )

            kind = _companion.classify_evaluation_record(record, line_no)
            eval_kinds[fingerprint] = kind

            if kind in ("companion_stub", "inline_with_companion"):
                info = _companion.verify_and_prepare_companion_definition(
                    run_dir=run_path,
                    report=report,
                    companion_digests=companion_digests,
                    fingerprint=fingerprint,
                    eval_record=record,
                    eval_kind=kind,
                    verify_jsonl=verify_jsonl,
                    timeout_seconds=opts["timeout_seconds"],
                )
                companion_info_by_fp[fingerprint] = info
                if kind == "companion_stub":
                    pending_companion_exports.append(info)
                else:
                    (
                        _diff_s,
                        _b_s,
                        _a_s,
                        b_mem,
                        a_mem,
                        b_wit,
                        a_wit,
                    ) = _insert_inline_evaluation(conn, fingerprint, record, line_no)
                    provenance_rows.append(
                        (
                            fingerprint,
                            "inline",
                            info["overall_status"],
                            info["before_status"],
                            info["after_status"],
                            info["engine_version"],
                            info["schema_version"],
                            info["mode"],
                            info["manifest_sha256"],
                            info["summary_sha256"],
                            info["evidence_sha256"],
                            info["added_sha256"],
                            info["removed_sha256"],
                            info["ordered_inputs_sha256"],
                            b_mem,
                            a_mem,
                            b_wit,
                            a_wit,
                        )
                    )
            else:
                _insert_inline_evaluation(conn, fingerprint, record, line_no)

            _companion.check_staging_disk_limit(tmp_path, opts["max_temp_bytes"])

        # Reject stray/unreferenced companion directories or downgraded companion definitions.
        companion_fps = {
            Path(rel).parts[1]
            for rel in companion_digests
            if len(Path(rel).parts) == 3 and Path(rel).parts[0] == "evidence"
        }
        stray_companion_fps = companion_fps - eval_fingerprints
        if stray_companion_fps:
            raise ResearchIndexError(
                f"companionResults contains {len(stray_companion_fps)} unreferenced definition(s)"
            )
        if companion_fps != set(companion_info_by_fp.keys()):
            raise ResearchIndexError(
                "companionResults definitions do not match companion-backed evaluations in evaluations.jsonl"
            )
        run_lb = report["manifest"].get("largeBranch")
        if isinstance(run_lb, dict) and run_lb.get("companionEvidence"):
            if companion_fps != eval_fingerprints:
                raise ResearchIndexError(
                    "companion-enabled run is missing verified companion evidence for one or more definitions"
                )

        # Pre-validate fields.jsonl (digest, field IDs, fingerprint links, companion metadata)
        # before launching the Java exporter worker so invalid runs fail fast.
        seen_field_ids: set[int] = set()
        used_fingerprints: set[str] = set()
        for line_no, record in _stream_jsonl(
            run_path / FIELDS_FILENAME,
            expected_digests[FIELDS_FILENAME],
            FIELDS_FILENAME,
        ):
            field_id, _key, _change, fp, _row_json = _validate_field_record(record, line_no)
            if field_id in seen_field_ids:
                raise ResearchIndexError(
                    f"{FIELDS_FILENAME} line {line_no}: duplicate field ID {field_id}"
                )
            seen_field_ids.add(field_id)
            used_fingerprints.add(fp)
            if fp in eval_kinds:
                _companion.validate_field_companion_consistency(
                    record, line_no, companion_info_by_fp.get(fp), eval_kinds[fp]
                )

        missing_evals = used_fingerprints - eval_fingerprints
        if missing_evals:
            raise ResearchIndexError(
                f"{FIELDS_FILENAME}: {len(missing_evals)} field fingerprint(s) missing from {EVALUATIONS_FILENAME}"
            )
        unreferenced_evals = eval_fingerprints - used_fingerprints
        if unreferenced_evals:
            raise ResearchIndexError(
                f"{EVALUATIONS_FILENAME}: {len(unreferenced_evals)} evaluation fingerprint(s) not referenced by {FIELDS_FILENAME}"
            )

        conn.execute("COMMIT;")
        conn.close()
        conn = None

        # Phase 2: stream all companion_stub definitions into tmp_path via ONE persistent bounded-heap JVM.
        exporter_class = "none"
        exporter_version = "none"
        if pending_companion_exports:
            with _companion.companion_export_worker(
                jar_path=opts["jar_path"],
                target_db=tmp_path,
                java_max_heap=opts["java_max_heap"],
                max_temp_bytes=opts["max_temp_bytes"],
                sqlite_cache_kib=opts["sqlite_cache_kib"],
                timeout_seconds=opts["timeout_seconds"],
            ) as export_one:
                for item in pending_companion_exports:
                    res = export_one(item["export_request"])
                    if (
                        res.get("fingerprint") != item["fingerprint"]
                        or res.get("status") != item["overall_status"]
                        or res.get("beforeStatus") != item["before_status"]
                        or res.get("afterStatus") != item["after_status"]
                        or res.get("manifestSha256") != item["manifest_sha256"]
                        or res.get("summarySha256") != item["summary_sha256"]
                        or res.get("evidenceSha256") != item["evidence_sha256"]
                    ):
                        raise ResearchIndexError(
                            f"companion export result mismatch for {item['fingerprint']}"
                        )
                    exporter_class = str(res.get("exporterClass", _companion.EXPORTER_MAIN))
                    exporter_version = str(res.get("exporterVersion", _companion.IMPORTER_VERSION))
                    provenance_rows.append(
                        (
                            item["fingerprint"],
                            "companion",
                            item["overall_status"],
                            item["before_status"],
                            item["after_status"],
                            item["engine_version"],
                            item["schema_version"],
                            item["mode"],
                            item["manifest_sha256"],
                            item["summary_sha256"],
                            item["evidence_sha256"],
                            item["added_sha256"],
                            item["removed_sha256"],
                            item["ordered_inputs_sha256"],
                            int(res["beforeMemberCount"]),
                            int(res["afterMemberCount"]),
                            int(res["beforeWitnessCount"]),
                            int(res["afterWitnessCount"]),
                        )
                    )

        # Phase 3: re-open staging DB, insert fields, run_meta, provenance, build indexes,
        # verify SQLite invariants and input stability, then publish atomically.
        _companion.check_staging_disk_limit(tmp_path, opts["max_temp_bytes"])
        conn = sqlite3.connect(str(tmp_path), isolation_level=None)
        conn.execute("PRAGMA journal_mode = DELETE;")
        conn.execute("PRAGMA synchronous = FULL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA temp_store = FILE;")
        conn.execute(f"PRAGMA cache_size = -{opts['sqlite_cache_kib']};")
        conn.execute("BEGIN IMMEDIATE;")

        field_count = 0
        field_batch: list[tuple[int, int, str, str, str, str]] = []
        for line_no, record in _stream_jsonl(
            run_path / FIELDS_FILENAME,
            expected_digests[FIELDS_FILENAME],
            FIELDS_FILENAME,
        ):
            field_id, artifact_key, change, fingerprint, row_json = _validate_field_record(
                record, line_no
            )
            field_batch.append(
                (field_count, field_id, artifact_key, change, fingerprint, row_json)
            )
            field_count += 1
            if len(field_batch) >= 500:
                conn.executemany(
                    "INSERT INTO fields "
                    "(row_order, field_id, artifact_key, change, fingerprint, row_json) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    field_batch,
                )
                field_batch.clear()

        if field_batch:
            conn.executemany(
                "INSERT INTO fields "
                "(row_order, field_id, artifact_key, change, fingerprint, row_json) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                field_batch,
            )
            field_batch.clear()

        eval_count = len(eval_fingerprints)
        conn.execute(
            "INSERT INTO run_meta "
            "(id, schema_version, run_id, field_count, evaluation_count, manifest_json) "
            "VALUES (1, ?, ?, ?, ?, ?)",
            (SCHEMA_VERSION, run_id, field_count, eval_count, manifest_text),
        )

        _companion.write_companion_provenance(
            conn,
            run_id=run_id,
            manifest_sha256=manifest_sha,
            fields_sha256=expected_digests[FIELDS_FILENAME],
            evaluations_sha256=expected_digests[EVALUATIONS_FILENAME],
            companion_jar_sha256=opts["jar_sha256"],
            exporter_class=exporter_class,
            exporter_version=exporter_version,
            java_max_heap=opts["java_max_heap"],
            imported_definitions=len(pending_companion_exports),
            inline_definitions=eval_count - len(pending_companion_exports),
            total_definitions=eval_count,
            definition_rows=provenance_rows,
        )

        for stmt in _SCHEMA_INDEX_STATEMENTS:
            conn.execute(stmt)
            _companion.check_staging_disk_limit(tmp_path, opts["max_temp_bytes"])
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION};")

        fk_violations = conn.execute("PRAGMA foreign_key_check;").fetchall()
        if fk_violations:
            raise ResearchIndexError("referential integrity check failed")
        _verify_member_counts(conn)
        _verify_reverse_lookup_plan(conn)

        conn.execute("COMMIT;")
        conn.execute("PRAGMA optimize;")
        conn.close()
        conn = None

        _companion.check_staging_disk_limit(tmp_path, opts["max_temp_bytes"])
        _companion.verify_inputs_unchanged(
            run_dir=run_path,
            expected_manifest_sha=manifest_sha,
            expected_results_digests=expected_digests,
            expected_companion_digests=companion_digests,
            jar_path=opts["jar_path"],
            expected_jar_sha=opts["jar_sha256"],
        )

        if os.name == "posix":
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, output_path)
    except _companion.CompanionImportError as exc:
        if conn is not None:
            try:
                if conn.in_transaction:
                    conn.execute("ROLLBACK;")
            except sqlite3.Error:
                pass
            try:
                conn.close()
            except sqlite3.Error:
                pass
        _unlink_staging_files(tmp_path)
        raise ResearchIndexError(str(exc)) from exc
    except BaseException:
        if conn is not None:
            try:
                if conn.in_transaction:
                    conn.execute("ROLLBACK;")
            except sqlite3.Error:
                pass
            try:
                conn.close()
            except sqlite3.Error:
                pass
        _unlink_staging_files(tmp_path)
        raise
    finally:
        if prev_sigterm is not None:
            signal.signal(signal.SIGTERM, prev_sigterm)

    return {
        "run": run_id,
        "fields": field_count,
        "evaluations": eval_count,
        "companion": {
            "importedDefinitions": len(pending_companion_exports),
            "inlineDefinitions": eval_count - len(pending_companion_exports),
            "companionJarSha256": opts["jar_sha256"],
            "javaMaxHeap": opts["java_max_heap"],
        },
    }


def build(
    run_dir: Path,
    output: Path,
    *,
    companion_jar: Path | None = None,
    java_max_heap: str | None = None,
    max_temp_bytes: int | None = None,
    sqlite_cache_kib: int | None = None,
    timeout_seconds: int | None = None,
    verify_jsonl: bool = True,
) -> dict[str, Any]:
    """Verify a saved comparison run and build a standalone SQLite index.

    Returns ``{"run": run_id, "fields": field_count, "evaluations": eval_count}`` for
    ordinary builds, and includes a ``"companion"`` provenance summary when ``companion_jar``
    is supplied.
    """
    if not isinstance(run_dir, (Path, str)):
        raise ResearchIndexError("run_dir must be a Path")
    if not isinstance(output, (Path, str)):
        raise ResearchIndexError("output must be a Path")

    companion_only_set = any(
        val is not None
        for val in (java_max_heap, max_temp_bytes, sqlite_cache_kib, timeout_seconds)
    )
    if companion_jar is None and companion_only_set:
        raise ResearchIndexError("pass --companion-jar to use companion export options")

    run_path = Path(run_dir)
    output_path = Path(output)

    if not run_path.exists() or not run_path.is_dir():
        raise ResearchIndexError("run_dir does not exist or is not a directory")

    if companion_jar is not None:
        return _build_with_companion(
            run_path,
            output_path,
            companion_jar=Path(companion_jar),
            java_max_heap=java_max_heap,
            max_temp_bytes=max_temp_bytes,
            sqlite_cache_kib=sqlite_cache_kib,
            timeout_seconds=timeout_seconds,
            verify_jsonl=verify_jsonl,
        )

    _check_output_target(run_path, output_path)
    run_id, expected_digests, manifest_text, _report, _manifest_sha = _load_and_verify_manifest(run_path)

    tmp_path = _create_private_temp_sibling(output_path)
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(str(tmp_path), isolation_level=None)
        conn.execute("PRAGMA journal_mode = DELETE;")
        conn.execute("PRAGMA synchronous = FULL;")
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA defer_foreign_keys = ON;")

        conn.execute("BEGIN IMMEDIATE;")
        for stmt in _SCHEMA_TABLE_STATEMENTS:
            conn.execute(stmt)

        eval_fingerprints: set[str] = set()
        for line_no, record in _stream_jsonl(
            run_path / EVALUATIONS_FILENAME,
            expected_digests[EVALUATIONS_FILENAME],
            EVALUATIONS_FILENAME,
        ):
            fingerprint = record.get("fingerprint")
            if not isinstance(fingerprint, str) or not fingerprint:
                raise ResearchIndexError(
                    f"{EVALUATIONS_FILENAME} line {line_no}: 'fingerprint' must be a non-empty string"
                )
            if fingerprint in eval_fingerprints:
                raise ResearchIndexError(
                    f"{EVALUATIONS_FILENAME} line {line_no}: duplicate fingerprint"
                )
            eval_fingerprints.add(fingerprint)

            if "before" not in record or "after" not in record or "difference" not in record:
                raise ResearchIndexError(
                    f"{EVALUATIONS_FILENAME} line {line_no}: missing required evaluation keys"
                )

            diff_status, changes_json = _summarize_difference(record["difference"], line_no)
            before_status, before_members, before_meta_json = _validate_side(
                record["before"], "before", line_no
            )
            after_status, after_members, after_meta_json = _validate_side(
                record["after"], "after", line_no
            )
            if diff_status == "complete" and (before_status != "complete" or after_status != "complete"):
                raise ResearchIndexError(f"{EVALUATIONS_FILENAME} line {line_no}: incomplete side")

            conn.execute(
                "INSERT INTO evaluations (fingerprint, difference_status, changes_json) VALUES (?, ?, ?)",
                (fingerprint, diff_status, changes_json),
            )
            conn.executemany(
                "INSERT INTO evaluation_sides "
                "(fingerprint, side, status, member_count, metadata_json) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    (
                        fingerprint,
                        "before",
                        before_status,
                        len(before_members),
                        before_meta_json,
                    ),
                    (
                        fingerprint,
                        "after",
                        after_status,
                        len(after_members),
                        after_meta_json,
                    ),
                ),
            )

            if before_members:
                conn.executemany(
                    "INSERT INTO member_evidence (fingerprint, side, iri, evidence_json) "
                    "VALUES (?, ?, ?, ?)",
                    (
                        (fingerprint, "before", iri, _compact_json(paths))
                        for iri, paths in before_members.items()
                    ),
                )
            if after_members:
                conn.executemany(
                    "INSERT INTO member_evidence (fingerprint, side, iri, evidence_json) "
                    "VALUES (?, ?, ?, ?)",
                    (
                        (fingerprint, "after", iri, _compact_json(paths))
                        for iri, paths in after_members.items()
                    ),
                )

        seen_field_ids: set[int] = set()
        used_fingerprints: set[str] = set()
        field_count = 0
        field_batch: list[tuple[int, int, str, str, str, str]] = []

        for line_no, record in _stream_jsonl(
            run_path / FIELDS_FILENAME,
            expected_digests[FIELDS_FILENAME],
            FIELDS_FILENAME,
        ):
            field_id, artifact_key, change, fingerprint, row_json = _validate_field_record(
                record, line_no
            )
            if field_id in seen_field_ids:
                raise ResearchIndexError(
                    f"{FIELDS_FILENAME} line {line_no}: duplicate field ID {field_id}"
                )
            seen_field_ids.add(field_id)
            used_fingerprints.add(fingerprint)
            field_batch.append(
                (field_count, field_id, artifact_key, change, fingerprint, row_json)
            )
            field_count += 1
            if len(field_batch) >= 500:
                conn.executemany(
                    "INSERT INTO fields "
                    "(row_order, field_id, artifact_key, change, fingerprint, row_json) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    field_batch,
                )
                field_batch.clear()

        if field_batch:
            conn.executemany(
                "INSERT INTO fields "
                "(row_order, field_id, artifact_key, change, fingerprint, row_json) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                field_batch,
            )
            field_batch.clear()

        missing_evals = used_fingerprints - eval_fingerprints
        if missing_evals:
            raise ResearchIndexError(
                f"{FIELDS_FILENAME}: {len(missing_evals)} field fingerprint(s) missing from {EVALUATIONS_FILENAME}"
            )
        unreferenced_evals = eval_fingerprints - used_fingerprints
        if unreferenced_evals:
            raise ResearchIndexError(
                f"{EVALUATIONS_FILENAME}: {len(unreferenced_evals)} evaluation fingerprint(s) not referenced by {FIELDS_FILENAME}"
            )

        eval_count = len(eval_fingerprints)
        conn.execute(
            "INSERT INTO run_meta "
            "(id, schema_version, run_id, field_count, evaluation_count, manifest_json) "
            "VALUES (1, ?, ?, ?, ?, ?)",
            (SCHEMA_VERSION, run_id, field_count, eval_count, manifest_text),
        )

        for stmt in _SCHEMA_INDEX_STATEMENTS:
            conn.execute(stmt)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION};")

        fk_violations = conn.execute("PRAGMA foreign_key_check;").fetchall()
        if fk_violations:
            raise ResearchIndexError("referential integrity check failed")

        conn.execute("COMMIT;")
        conn.execute("PRAGMA optimize;")
        conn.close()
        conn = None

        if os.name == "posix":
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, output_path)
    except BaseException:
        if conn is not None:
            try:
                if conn.in_transaction:
                    conn.execute("ROLLBACK;")
            except sqlite3.Error:
                pass
            try:
                conn.close()
            except sqlite3.Error:
                pass
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    return {
        "run": run_id,
        "fields": field_count,
        "evaluations": eval_count,
    }


def _open_readonly(db: Path) -> tuple[sqlite3.Connection, str]:
    if not isinstance(db, (Path, str)):
        raise ResearchIndexError("db must be a Path")
    db_path = Path(db)
    if not db_path.exists():
        raise ResearchIndexError("database file not found")
    if not db_path.is_file():
        raise ResearchIndexError("database path is not a regular file")

    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn = None
    try:
        conn = sqlite3.connect(uri, uri=True)
        conn.execute("PRAGMA query_only = ON;")
        row = conn.execute("PRAGMA user_version;").fetchone()
        version = row[0] if row else None
        if version != SCHEMA_VERSION:
            conn.close()
            raise ResearchIndexError(
                f"unsupported index schema version: {version} (expected {SCHEMA_VERSION})"
            )
        meta_row = conn.execute(
            "SELECT run_id, schema_version FROM run_meta WHERE id = 1"
        ).fetchone()
        if meta_row is None or meta_row[1] != SCHEMA_VERSION or not isinstance(meta_row[0], str):
            conn.close()
            raise ResearchIndexError("invalid index metadata")
        return conn, meta_row[0]
    except ResearchIndexError:
        raise
    except sqlite3.Error as exc:
        if conn is not None:
            conn.close()
        raise ResearchIndexError(f"could not open index database: {exc}") from exc


def _validate_query_args(
    *,
    change: str | None,
    key: str | None,
    field: int | None,
    term: str | None,
    offset: int,
    limit: int,
    side: str,
) -> None:
    if not _is_exact_int(offset) or not 0 <= offset < 2**63:
        raise ResearchIndexError("offset must be a nonnegative integer")
    if not _is_exact_int(limit) or limit < 1 or limit > MAX_LIMIT:
        raise ResearchIndexError(f"limit must be an integer between 1 and {MAX_LIMIT}")
    if not isinstance(side, str) or side not in ALLOWED_SIDES:
        raise ResearchIndexError("side must be 'before' or 'after'")
    if field is not None and term is not None:
        raise ResearchIndexError("cannot select both field and term simultaneously")
    if field is not None and (not _is_exact_int(field) or not -(2**63) <= field < 2**63):
        raise ResearchIndexError("field must be an integer")
    if change is not None:
        if not isinstance(change, str) or change not in ALLOWED_CHANGES:
            raise ResearchIndexError("invalid change filter")
    if key is not None and not isinstance(key, str):
        raise ResearchIndexError("key must be a string")
    if term is not None and not isinstance(term, str):
        raise ResearchIndexError("term must be a string")


def _query_fields(
    conn: sqlite3.Connection,
    run_id: str,
    *,
    change: str | None,
    key: str | None,
    term: str | None,
    offset: int,
    limit: int,
) -> dict[str, Any]:
    where_clauses: list[str] = []
    filter_params: list[Any] = []

    if key is not None:
        where_clauses.append("f.artifact_key = ?")
        filter_params.append(key)
    if change is not None:
        where_clauses.append("f.change = ?")
        filter_params.append(change)

    where_sql = f" WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    if term is None:
        total = conn.execute(
            f"SELECT COUNT(*) FROM fields AS f{where_sql}",
            tuple(filter_params),
        ).fetchone()[0]
        rows = conn.execute(
            f"SELECT f.row_json FROM fields AS f{where_sql} "
            "ORDER BY f.row_order ASC LIMIT ? OFFSET ?",
            (*filter_params, limit, offset),
        ).fetchall()
        return {
            "run": run_id,
            "total": total,
            "fields": [json.loads(row_json) for (row_json,) in rows],
        }

    cte_sql = (
        "WITH matched_fingerprints AS ("
        "SELECT DISTINCT me.fingerprint "
        "FROM member_evidence AS me "
        "WHERE me.iri = ?"
        ") "
    )
    total = conn.execute(
        f"{cte_sql}"
        "SELECT COUNT(*) "
        "FROM matched_fingerprints AS mf "
        "JOIN fields AS f ON f.fingerprint = mf.fingerprint"
        f"{where_sql}",
        (term, *filter_params),
    ).fetchone()[0]

    page_rows = conn.execute(
        f"{cte_sql}"
        "SELECT f.fingerprint, f.row_json "
        "FROM matched_fingerprints AS mf "
        "JOIN fields AS f ON f.fingerprint = mf.fingerprint"
        f"{where_sql} "
        "ORDER BY f.row_order ASC LIMIT ? OFFSET ?",
        (term, *filter_params, limit, offset),
    ).fetchall()

    if not page_rows:
        return {
            "run": run_id,
            "term": term,
            "total": total,
            "fields": [],
        }

    page_fps = list(dict.fromkeys(fp for fp, _ in page_rows))
    placeholders = ",".join("?" for _ in page_fps)

    side_statuses: dict[tuple[str, str], str] = {}
    for fp, side_name, status in conn.execute(
        f"SELECT fingerprint, side, status "
        f"FROM evaluation_sides "
        f"WHERE fingerprint IN ({placeholders})",
        tuple(page_fps),
    ):
        side_statuses[(fp, side_name)] = status

    side_evidence_json: dict[tuple[str, str], str] = {}
    for fp, side_name, evidence_json in conn.execute(
        f"SELECT fingerprint, side, evidence_json "
        f"FROM member_evidence "
        f"WHERE iri = ? AND fingerprint IN ({placeholders})",
        (term, *page_fps),
    ):
        side_evidence_json[(fp, side_name)] = evidence_json

    out_fields: list[dict[str, Any]] = []
    for fp, row_json in page_rows:
        row_obj = json.loads(row_json)
        before_raw = side_evidence_json.get((fp, "before"))
        after_raw = side_evidence_json.get((fp, "after"))
        row_obj["evidence"] = {
            "before": {
                "status": side_statuses[(fp, "before")],
                "paths": json.loads(before_raw) if before_raw is not None else [],
            },
            "after": {
                "status": side_statuses[(fp, "after")],
                "paths": json.loads(after_raw) if after_raw is not None else [],
            },
        }
        out_fields.append(row_obj)

    return {
        "run": run_id,
        "term": term,
        "total": total,
        "fields": out_fields,
    }


def _query_members(
    conn: sqlite3.Connection,
    run_id: str,
    *,
    field: int,
    change: str | None,
    key: str | None,
    side: str,
    offset: int,
    limit: int,
) -> dict[str, Any]:
    field_row = conn.execute(
        "SELECT fingerprint, row_json FROM fields WHERE field_id = ? "
        "AND (? IS NULL OR change = ?) AND (? IS NULL OR artifact_key = ?)",
        (field, change, change, key, key),
    ).fetchone()
    if field_row is None:
        raise ResearchIndexError(f"unknown field: {field}")

    fingerprint, field_row_json = field_row
    eval_row = conn.execute(
        "SELECT e.changes_json, s.member_count, s.metadata_json "
        "FROM evaluations AS e "
        "JOIN evaluation_sides AS s "
        "  ON s.fingerprint = e.fingerprint AND s.side = ? "
        "WHERE e.fingerprint = ?",
        (side, fingerprint),
    ).fetchone()
    if eval_row is None:
        raise ResearchIndexError(f"missing evaluation data for field {field}")

    changes_json, member_count, metadata_json = eval_row
    member_rows = conn.execute(
        "SELECT iri, evidence_json "
        "FROM member_evidence "
        "WHERE fingerprint = ? AND side = ? "
        "ORDER BY iri COLLATE BINARY ASC "
        "LIMIT ? OFFSET ?",
        (fingerprint, side, limit, offset),
    ).fetchall()

    side_meta = json.loads(metadata_json)
    result: dict[str, Any] = {
        "run": run_id,
        "field": json.loads(field_row_json),
        "side": side,
    }
    for prop, value in side_meta.items():
        if prop not in RESERVED_MEMBER_RESPONSE_KEYS:
            result[prop] = value
    result["changes"] = json.loads(changes_json)
    result["total"] = member_count
    result["members"] = {iri: json.loads(ev_json) for iri, ev_json in member_rows}
    return result


def inspect(
    db: Path,
    change: str | None = None,
    key: str | None = None,
    field: int | None = None,
    term: str | None = None,
    offset: int = 0,
    limit: int = DEFAULT_LIMIT,
    side: str = "after",
) -> dict[str, Any]:
    """Query a built SQLite index for matching fields or paged field members."""
    _validate_query_args(
        change=change,
        key=key,
        field=field,
        term=term,
        offset=offset,
        limit=limit,
        side=side,
    )
    conn, run_id = _open_readonly(db)
    try:
        if field is not None:
            return _query_members(
                conn,
                run_id,
                field=field,
                change=change,
                key=key,
                side=side,
                offset=offset,
                limit=limit,
            )
        return _query_fields(
            conn,
            run_id,
            change=change,
            key=key,
            term=term,
            offset=offset,
            limit=limit,
        )
    except ResearchIndexError:
        raise
    except sqlite3.Error as exc:
        raise ResearchIndexError(f"query failed: {exc}") from exc
    finally:
        conn.close()


class _ConciseArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        print(f"error: {message}", file=sys.stderr)
        raise SystemExit(2)


def _build_parser() -> argparse.ArgumentParser:
    parser = _ConciseArgumentParser(
        prog="cedar_research_index.py",
        description="Build and query a SQLite index for a saved CEDAR Research comparison run.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    build_parser = subparsers.add_parser("build", help="Build a SQLite index from a run directory")
    build_parser.add_argument("--run-dir", required=True, type=Path, help="Saved comparison run directory")
    build_parser.add_argument("--output", required=True, type=Path, help="Output SQLite database path")
    build_parser.add_argument(
        "--companion-jar",
        default=None,
        type=Path,
        help="Shaded terminology-server JAR to verify and stream companion evidence into the v1 index",
    )
    build_parser.add_argument(
        "--java-max-heap",
        default=None,
        help="Bounded JVM heap size for companion export e.g. 256m (requires --companion-jar)",
    )
    build_parser.add_argument(
        "--max-temp-bytes",
        default=None,
        type=int,
        help="Maximum staging index disk bytes allowed during companion import (requires --companion-jar)",
    )
    build_parser.add_argument(
        "--sqlite-cache-kib",
        default=None,
        type=int,
        help="SQLite page cache size in KiB during companion import (requires --companion-jar)",
    )
    build_parser.add_argument(
        "--timeout-seconds",
        default=None,
        type=int,
        help="Per-definition companion export timeout in seconds (requires --companion-jar)",
    )

    fields_parser = subparsers.add_parser("fields", help="Query field occurrences")
    fields_parser.add_argument("--db", required=True, type=Path, help="SQLite index database path")
    fields_parser.add_argument("--change", default=None, help="Exact change filter")
    fields_parser.add_argument("--key", default=None, help="Exact artifact key filter")
    fields_parser.add_argument("--term", default=None, help="Exact member IRI filter")
    fields_parser.add_argument("--offset", type=int, default=0, help="Nonnegative result offset")
    fields_parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_LIMIT,
        help=f"Maximum rows to return (1-{MAX_LIMIT})",
    )

    members_parser = subparsers.add_parser("members", help="Inspect paged members for one field")
    members_parser.add_argument("--db", required=True, type=Path, help="SQLite index database path")
    members_parser.add_argument("--field", required=True, type=int, help="Exact integer field ID")
    members_parser.add_argument(
        "--side",
        default="after",
        help="Comparison side ('before' or 'after', default 'after')",
    )
    members_parser.add_argument("--offset", type=int, default=0, help="Nonnegative member offset")
    members_parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_LIMIT,
        help=f"Maximum members to return (1-{MAX_LIMIT})",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "build":
            result = build(
                args.run_dir,
                args.output,
                companion_jar=args.companion_jar,
                java_max_heap=args.java_max_heap,
                max_temp_bytes=args.max_temp_bytes,
                sqlite_cache_kib=args.sqlite_cache_kib,
                timeout_seconds=args.timeout_seconds,
            )
        elif args.command == "fields":
            result = inspect(
                args.db,
                change=args.change,
                key=args.key,
                term=args.term,
                offset=args.offset,
                limit=args.limit,
            )
        elif args.command == "members":
            result = inspect(
                args.db,
                field=args.field,
                side=args.side,
                offset=args.offset,
                limit=args.limit,
            )
        else:
            raise ResearchIndexError(f"unknown command: {args.command}")
    except (ResearchIndexError, sqlite3.Error, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    sys.stdout.write(json.dumps(result, ensure_ascii=False, allow_nan=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
