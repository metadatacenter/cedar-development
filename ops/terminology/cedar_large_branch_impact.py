#!/usr/bin/env python3
"""Offline adapter for bounded-memory large branch and direct-child value-set release impact.

Bridges ``cedar_research_replay.py`` and ``cedar_staged_impact.py`` to the Java engine in
``org.metadatacenter.terms.research.ResearchReplay`` (compiled into the shaded terminology
server JAR), manages isolated read-only staged-candidate overlays without activation,
verifies companion evidence artifacts, and computes snapshot-aware observation impact.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import subprocess
import sys
import tempfile
from typing import Any

from cedar_usage_index import digest, encoded, file_digest, open_index

MAIN = "org.metadatacenter.terms.research.ResearchReplay"
HEAP_RE = re.compile(r"^[1-9][0-9]*[kKmMgG]$")

DEFAULT_LIMITS = dict(
    max_members=2_000_000,
    max_path_depth=256,
    max_temp_bytes=2 * 1024 * 1024 * 1024,
    timeout_seconds=600,
    inline_member_limit=100_000,
    sqlite_cache_kib=16_384,
    java_max_heap="256m",
)


def validate_heap(heap: str) -> str:
    if not isinstance(heap, str) or not HEAP_RE.fullmatch(heap):
        raise ValueError(f"Invalid JVM heap size: {heap!r} (expected e.g. '256m' or '512m')")
    return heap


def resolve_limits(
    *,
    max_members: int | None = None,
    max_path_depth: int | None = None,
    max_temp_bytes: int | None = None,
    timeout_seconds: int | None = None,
    inline_member_limit: int | None = None,
    sqlite_cache_kib: int | None = None,
    java_max_heap: str | None = None,
) -> dict[str, Any]:
    limits = dict(DEFAULT_LIMITS)
    if max_members is not None:
        if max_members < 1:
            raise ValueError("max_members must be positive")
        limits["max_members"] = int(max_members)
    if max_path_depth is not None:
        if max_path_depth < 1:
            raise ValueError("max_path_depth must be positive")
        limits["max_path_depth"] = int(max_path_depth)
    if max_temp_bytes is not None:
        if max_temp_bytes < 65_536:
            raise ValueError("max_temp_bytes must be at least 65536")
        limits["max_temp_bytes"] = int(max_temp_bytes)
    if timeout_seconds is not None:
        if timeout_seconds < 1:
            raise ValueError("timeout_seconds must be positive")
        limits["timeout_seconds"] = int(timeout_seconds)
    if inline_member_limit is not None:
        if inline_member_limit < 0:
            raise ValueError("inline_member_limit must be non-negative")
        limits["inline_member_limit"] = int(inline_member_limit)
    if sqlite_cache_kib is not None:
        if sqlite_cache_kib < 256:
            raise ValueError("sqlite_cache_kib must be at least 256")
        limits["sqlite_cache_kib"] = int(sqlite_cache_kib)
    if java_max_heap is not None:
        limits["java_max_heap"] = validate_heap(java_max_heap)
    return limits


def _inside(directory: Path, relative: str) -> Path:
    root = directory.resolve(strict=True)
    path = (root / relative).resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError("Invalid staged candidate file path")
    return path


def staged_overlay(
    catalog: Path,
    staged_dir: Path,
    acronym: str,
    baseline: str,
    candidate: str,
    dest: Path,
) -> dict[str, Any]:
    """Build a private read-only overlay catalog combining baseline catalog with a staged candidate.

    Never activates the candidate and never mutates the baseline catalog, baseline snapshots,
    or staged candidate directory.
    """
    catalog = catalog.resolve(strict=True)
    staged_root = staged_dir.resolve(strict=True)
    if not staged_root.is_dir():
        raise ValueError("Staged candidate path must be a directory")
    if baseline == candidate:
        raise ValueError("Baseline and staged candidate version IDs must differ")

    staged_catalog = _inside(staged_root, "catalog.sqlite")
    with closing(open_index(staged_catalog)) as staged_db:
        staged_db.row_factory = sqlite3.Row
        row = staged_db.execute(
            "SELECT * FROM snapshot WHERE acronym=? AND version_id=?",
            (acronym, candidate),
        ).fetchone()
        if row is None:
            raise ValueError(f"Staged candidate does not contain exact release {acronym}@{candidate}")
        data = dict(row)
        staged_snapshot = _inside(staged_root, data["file_path"])
        identity = staged_db.execute(
            "SELECT name,iri,raw_namespace FROM ontology_source WHERE acronym=?",
            (acronym,),
        ).fetchone()

    dest.touch(mode=0o600)
    with closing(open_index(catalog)) as live, closing(sqlite3.connect(dest)) as db:
        live.backup(db)
        db.execute(
            "UPDATE snapshot SET file_path=? || '/' || file_path WHERE substr(file_path,1,1)<>'/'",
            (str(catalog.parent),),
        )
        if db.execute(
            "SELECT 1 FROM snapshot WHERE acronym=? AND version_id=?",
            (acronym, candidate),
        ).fetchone():
            raise ValueError(f"Staged candidate {acronym}@{candidate} conflicts with an existing catalog release")
        data["file_path"] = str(staged_snapshot)
        keys = [col[1] for col in db.execute("PRAGMA table_info(snapshot)") if col[1] in data]
        db.execute(
            f"INSERT INTO snapshot({','.join(keys)}) VALUES({','.join('?' for _ in keys)})",
            [data[k] for k in keys],
        )
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='snapshot_identity'").fetchone() and identity:
            db.execute(
                "INSERT INTO snapshot_identity(acronym,version_id,name,iri,raw_namespace) VALUES(?,?,?,?,?)",
                (acronym, candidate, *identity),
            )
        db.commit()

    return dict(
        acronym=acronym,
        candidate=candidate,
        stagedCatalogSha256=file_digest(staged_catalog),
        stagedSnapshotSha256=file_digest(staged_snapshot),
        sourceFileHash=data.get("file_hash"),
    )


def verify_staged_candidate_unchanged(staged_dir: Path, acronym: str, candidate: str, expected: dict[str, Any]) -> None:
    staged_root = staged_dir.resolve(strict=True)
    staged_catalog = _inside(staged_root, "catalog.sqlite")
    if file_digest(staged_catalog) != expected["stagedCatalogSha256"]:
        raise ValueError("Staged candidate catalog changed during replay")
    with closing(open_index(staged_catalog)) as db:
        row = db.execute(
            "SELECT file_path,file_hash FROM snapshot WHERE acronym=? AND version_id=?",
            (acronym, candidate),
        ).fetchone()
    if not row:
        raise ValueError("Staged candidate snapshot vanished during replay")
    snap = _inside(staged_root, row[0])
    if file_digest(snap) != expected["stagedSnapshotSha256"] or row[1] != expected["sourceFileHash"]:
        raise ValueError("Staged candidate snapshot changed during replay")


@contextmanager
def large_branch_evaluator(jar: Path, catalog: Path, allowed: set[str] | list[str], java_max_heap: str = "256m"):
    """Persistent bounded-heap Java worker invoking ResearchReplay in largeBranch mode."""
    heap = validate_heap(java_max_heap)
    cmd = ["java", f"-Xmx{heap}", "-cp", str(jar), MAIN, str(catalog), *sorted(set(allowed))]
    worker = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=None,
        text=True,
        encoding="utf-8",
    )

    def request(**payload: Any) -> dict[str, Any]:
        assert worker.stdin is not None and worker.stdout is not None
        worker.stdin.write(encoded(payload) + "\n")
        worker.stdin.flush()
        response = worker.stdout.readline()
        if not response:
            raise RuntimeError("Large-branch evaluator stopped before returning a result")
        return json.loads(response)

    interrupted = False
    try:
        yield request
    except BaseException:
        interrupted = True
        if worker.poll() is None:
            try:
                worker.send_signal(signal.SIGTERM)
                worker.wait(timeout=5)
            except Exception:
                worker.kill()
                worker.wait(timeout=5)
        raise
    finally:
        if worker.stdin and not worker.stdin.closed:
            try:
                worker.stdin.close()
            except OSError:
                pass
        if worker.stdout:
            worker.stdout.close()
        if not interrupted:
            rc = worker.wait()
            if rc != 0:
                raise RuntimeError(f"Large-branch evaluator exited with status {rc}")


def append_file_bytes(src: Path, dst_fh, chunk_size: int = 1024 * 1024) -> None:
    with src.open("rb") as in_fh:
        while chunk := in_fh.read(chunk_size):
            dst_fh.write(chunk)


def collect_companion_digests(run_dir: Path) -> dict[str, str]:
    """Deterministically hash all companion evidence artifacts inside a run directory."""
    digests: dict[str, str] = {}
    evidence_root = run_dir / "evidence"
    if evidence_root.is_symlink():
        raise ValueError("Linked companion directory")
    if evidence_root.is_dir():
        for path in sorted(evidence_root.rglob("*")):
            if path.is_symlink():
                raise ValueError("Linked companion artifact")
            if path.is_file():
                rel = path.relative_to(run_dir).as_posix()
                digests[rel] = file_digest(path)
    obs_file = run_dir / "observations_impact.json"
    if obs_file.is_symlink():
        raise ValueError("Linked observation artifact")
    if obs_file.is_file():
        digests["observations_impact.json"] = file_digest(obs_file)
    return digests


def verify_companion_results(run_dir: Path, report: dict[str, Any]) -> None:
    expected = report.get("companionResults")
    if not expected:
        if report.get("manifest", {}).get("largeBranch", {}).get("companionEvidence"):
            raise ValueError("Missing companion results")
        return
    if not isinstance(expected, dict):
        raise ValueError("Invalid companionResults section in manifest.json")
    actual = collect_companion_digests(run_dir)
    if actual.keys() != expected.keys():
        raise ValueError("Companion artifact inventory mismatch")
    for rel, expected_digest in sorted(expected.items()):
        if not isinstance(rel, str) or rel.startswith("/") or ".." in Path(rel).parts:
            raise ValueError(f"Unsafe companion artifact path: {rel!r}")
        if actual[rel] != expected_digest:
            raise ValueError(f"Companion artifact digest mismatch: {rel}")


def export_sqlite_observations_for_fields(
    observations_db: Path,
    manifest: dict[str, Any],
    field_fingerprints: dict[int, str],
    dest_jsonl: Path,
) -> dict[str, Any]:
    """Validate observation scope/corpus/inventory and stream relevant coded-field answers to NDJSON."""
    obs_path = observations_db.resolve(strict=True)
    with closing(open_index(obs_path)) as db:
        identity, corpus, info_raw, counts_raw = db.execute("SELECT * FROM metadata").fetchone()
        info = json.loads(info_raw)
        counts = json.loads(counts_raw)
        if (
            corpus != manifest["corpus"]
            or info["inventory"] != manifest["inventory"]["logicalDigest"]
            or info["scope"] != manifest["input"]["scope"]
        ):
            raise ValueError("Observation index belongs to another corpus or scope")

        dest_jsonl.touch(mode=0o600)
        exported_slots = 0
        with dest_jsonl.open("w", encoding="utf-8") as out:
            for field_id, expected_fp in sorted(field_fingerprints.items()):
                row = db.execute("SELECT fingerprint FROM coded_field WHERE field=?", (field_id,)).fetchone()
                if row != (expected_fp,):
                    raise ValueError(f"Field identity mismatch for field {field_id}")
                for record_id, ctx, ordinal, iri, status in db.execute(
                    "SELECT record,context,ordinal,iri,status FROM answer WHERE field=? ORDER BY record,context,ordinal",
                    (field_id,),
                ):
                    slot: dict[str, Any] = {
                        "recordKey": str(record_id),
                        "fieldKey": str(field_id),
                        "parentContext": ctx,
                        "ordinal": ordinal,
                        "status": status,
                    }
                    if status == "coded" and iri is not None:
                        slot["code"] = iri
                    out.write(encoded(slot) + "\n")
                    exported_slots += 1

    return dict(
        sourceKind="cedar_observations_sqlite",
        observations=identity,
        database=file_digest(obs_path),
        unresolvedJoins=counts.get("unresolvedJoins", 0),
        exportedSlots=exported_slots,
    )


def evaluate_batch_observations(
    jar: Path,
    field_to_evidence_dir: dict[str, Path],
    observations_jsonl: Path,
    catalog: Path | None,
    java_max_heap: str = "256m",
) -> dict[str, Any]:
    """Run Java ImpactEvidenceReader.evaluateBatchObservations across field evidence directories."""
    heap = validate_heap(java_max_heap)
    with tempfile.TemporaryDirectory() as tmp:
        map_path = Path(tmp) / "field_map.json"
        map_path.touch(mode=0o600)
        map_path.write_text(
            encoded({k: str(v.resolve(strict=True)) for k, v in sorted(field_to_evidence_dir.items())}) + "\n",
            encoding="utf-8",
        )
        cmd = [
            "java", f"-Xmx{heap}", "-cp", str(jar), MAIN,
            "--evidence-query", "batch-observations",
            "--field-map", str(map_path),
            "--observations", str(observations_jsonl.resolve(strict=True)),
        ]
        if catalog is not None:
            cmd.extend(["--catalog", str(catalog.resolve(strict=True))])
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", check=False)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or f"Batch observation evaluation failed ({proc.returncode})")
        return json.loads(proc.stdout)


def query_companion_evidence(
    jar: Path,
    subcommand: str,
    evidence_dir: Path,
    *,
    catalog: Path | None = None,
    verify_jsonl: bool = False,
    category: str | None = None,
    after_iri: str | None = None,
    iri: str | None = None,
    field_key: str | None = None,
    state: str | None = None,
    offset: int | None = None,
    limit: int | None = None,
    java_max_heap: str = "256m",
) -> dict[str, Any]:
    """Read-only query against a companion evidence directory via ResearchReplay --evidence-query."""
    heap = validate_heap(java_max_heap)
    cmd = [
        "java", f"-Xmx{heap}", "-cp", str(jar), MAIN,
        "--evidence-query", subcommand,
        "--evidence", str(evidence_dir.resolve(strict=True)),
    ]
    if catalog is not None:
        cmd.extend(["--catalog", str(catalog.resolve(strict=True))])
    if verify_jsonl:
        cmd.append("--verify-jsonl")
    if category is not None:
        cmd.extend(["--category", category])
    if after_iri is not None:
        cmd.extend(["--after-iri", after_iri])
    if iri is not None:
        cmd.extend(["--iri", iri])
    if field_key is not None:
        cmd.extend(["--field", field_key])
    if state is not None:
        cmd.extend(["--state", state])
    if offset is not None:
        cmd.extend(["--offset", str(offset)])
    if limit is not None:
        cmd.extend(["--limit", str(limit)])
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", check=False)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or f"Evidence query failed ({proc.returncode})")
    return json.loads(proc.stdout)


def resolve_evidence_dir(run_dir: Path, *, field_id: int | None = None, fingerprint: str | None = None) -> Path:
    """Verify run manifest + companion digests and resolve a field or fingerprint to its companion directory."""
    report = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    if digest(encoded(report["manifest"]).encode()) != report["run"]:
        raise ValueError("Manifest digest mismatch")
    for name in ("fields.jsonl", "evaluations.jsonl"):
        if file_digest(run_dir / name) != report["results"][name]:
            raise ValueError(f"Result digest mismatch for {name}")
    verify_companion_results(run_dir, report)

    if fingerprint is not None and field_id is not None:
        raise ValueError("Choose a field or a fingerprint")
    target_fp = fingerprint
    if field_id is not None:
        with (run_dir / "fields.jsonl").open(encoding="utf-8") as fh:
            for line in fh:
                row = json.loads(line)
                if row["field"] == field_id:
                    target_fp = row["fingerprint"]
                    break
        if target_fp is None:
            raise ValueError(f"Field {field_id} not found in run")
    if not target_fp:
        raise ValueError("Specify --field or --fingerprint")
    if not re.fullmatch(r"[0-9a-f]{64}", target_fp):
        raise ValueError("Invalid definition fingerprint")
    if f"evidence/{target_fp}/manifest.json" not in report.get("companionResults", {}):
        raise ValueError("Definition is not part of the verified companion evidence")
    ev_dir = run_dir / "evidence" / target_fp
    if not ev_dir.is_dir():
        raise ValueError(f"Companion evidence directory absent for fingerprint {target_fp}")
    manifest = json.loads((ev_dir / "manifest.json").read_text(encoding="utf-8"))
    definition = report["manifest"]
    if (manifest.get("fingerprint") != target_fp or manifest.get("corpus") != definition["corpus"]
            or manifest.get("scope") != definition["input"].get("scope")):
        raise ValueError("Companion evidence does not match this definition or corpus")
    return ev_dir


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Inspect and verify companion large-branch evidence in a saved replay run.")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("verify", "summary", "changes", "explain", "observations"):
        p = sub.add_parser(name)
        p.add_argument("--jar", type=Path, required=True)
        loc = p.add_mutually_exclusive_group(required=True)
        loc.add_argument("--evidence", type=Path, help="Direct path to a companion evidence directory")
        loc.add_argument("--run-dir", type=Path, help="Saved replay run directory containing evidence/<fingerprint>")
        p.add_argument("--field", type=int, help="Field ID inside --run-dir")
        p.add_argument("--fingerprint", help="Definition fingerprint inside --run-dir")
        p.add_argument("--java-max-heap", default="256m")
        if name == "verify":
            p.add_argument("--catalog", type=Path)
            p.add_argument("--verify-jsonl", action="store_true")
        elif name == "changes":
            p.add_argument("--category", default="all")
            p.add_argument("--after-iri")
            p.add_argument("--offset", type=int)
            p.add_argument("--limit", type=int, default=50)
        elif name == "explain":
            p.add_argument("--iri", required=True)
        elif name == "observations":
            p.add_argument("--field-key")
            p.add_argument("--state")
            p.add_argument("--offset", type=int, default=0)
            p.add_argument("--limit", type=int, default=50)

    args = parser.parse_args(argv)
    try:
        ev_dir = args.evidence or resolve_evidence_dir(args.run_dir, field_id=args.field, fingerprint=args.fingerprint)
        result = query_companion_evidence(
            args.jar,
            args.command,
            ev_dir,
            catalog=getattr(args, "catalog", None),
            verify_jsonl=getattr(args, "verify_jsonl", False),
            category=getattr(args, "category", None),
            after_iri=getattr(args, "after_iri", None),
            iri=getattr(args, "iri", None),
            field_key=getattr(args, "field_key", None),
            state=getattr(args, "state", None),
            offset=getattr(args, "offset", None),
            limit=getattr(args, "limit", None),
            java_max_heap=args.java_max_heap,
        )
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(encoded(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
