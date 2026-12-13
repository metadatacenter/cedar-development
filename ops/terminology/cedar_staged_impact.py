#!/usr/bin/env python3
"""Advisory impact analysis of a retained refresh. Never invokes approval or activation."""
from __future__ import annotations

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

from cedar_usage_index import digest, encoded, file_digest, open_index
from cedar_observations import impact, private
from cedar_research_replay import run, snapshot

HASH = re.compile(r"[0-9a-f]{64}")


def inside(directory, relative):
    path = (directory / relative).resolve(strict=True)
    if not path.is_relative_to(directory) or not path.is_file():
        raise ValueError("Invalid candidate file")
    return path


def retained(directory, name, source, result):
    """Verify the worker's RefreshCandidate.fingerprint including the actual source archive."""
    catalog = inside(directory, "catalog.sqlite")
    with closing(open_index(catalog)) as db:
        row = db.execute("""SELECT s.version_id,s.file_path,s.file_hash,s.submission_id,s.backend,e.raw_file_path
          FROM snapshot s JOIN version_tag v USING(acronym,version_id)
          JOIN ingest_event e USING(acronym,version_id)
          WHERE s.acronym=? AND v.tag='latest' AND e.status='succeeded'""", (name,)).fetchall()
    if not row:
        return None
    if len(row) != 1:
        raise ValueError("Ambiguous staged provenance")
    version, file, upstream, submission, backend, raw = row[0]
    if version != result["candidate"] or source["provider"] != backend:
        return None
    if backend == "bioportal" and str(submission) != result["upstream"]:
        return None
    if backend not in ("bioportal", "epa") and upstream != result["upstream"]:
        return None
    values = [name, source["version"], file_digest(catalog), file_digest(inside(directory, file)),
              file_digest(inside(directory, raw))]
    if digest("\n".join(values).encode()) != directory.name:
        return None
    return dict(fingerprint=directory.name, catalog=values[2], sqlite=values[3], raw=values[4],
                version=version, upstream=upstream)


def resolve(catalog, name):
    catalog = catalog.resolve(strict=True)
    state = catalog.with_name(catalog.name + ".refresh")
    with closing(open_index(state / "state.sqlite")) as db:
        row = db.execute("SELECT entry FROM checks WHERE acronym=?", (name,)).fetchone()
        if not row:
            raise ValueError("No retained refresh check")
        entry = json.loads(row[0])
    source, result = entry["source"], entry["result"]
    if source["acronym"] != name or result["status"] not in ("Review", "Ready") or not result.get("candidate"):
        raise ValueError("No pending candidate")
    # RefreshState.Result demotes legacy ready entries pending a new validation.
    if result["status"] == "Ready" and result.get("validationRevision") != 1:
        raise ValueError("Candidate needs revalidation")
    with closing(open_index(catalog)) as db:
        # Match RefreshState.inventory even when a repackaging preserves the normalized version.
        base = db.execute("""SELECT s.version_id,coalesce(s.backend,'unknown'),
            coalesce((SELECT e.raw_file_hash FROM ingest_event e WHERE e.acronym=s.acronym
              AND e.version_id=s.version_id AND e.backend=s.backend AND e.kind='ingest'
              AND e.status='succeeded' AND e.raw_file_hash IS NOT NULL
              ORDER BY rtrim(e.completed_at,'Z') DESC, e.rowid DESC LIMIT 1),s.file_hash),
            max(coalesce(s.submission_id,0),coalesce((SELECT max(e.submission_id) FROM ingest_event e
              WHERE e.acronym=s.acronym AND e.version_id=s.version_id AND e.backend=s.backend
              AND e.kind='ingest' AND e.status='succeeded'),0)),coalesce(s.format,'OWL')
            FROM snapshot s JOIN version_tag USING(acronym,version_id)
            WHERE s.acronym=? AND tag='latest'""", (name,)).fetchone()
    if base != (source["version"], source["provider"], source["rawHash"], source["submission"], source["format"]):
        raise ValueError("Refresh baseline is stale")
    root = state / "candidates"
    matches = []
    for folder in sorted(root.iterdir()):
        if not HASH.fullmatch(folder.name) or folder.is_symlink() or not folder.is_dir():
            continue
        if result["status"] == "Ready" and folder.name != result.get("approval"):
            continue
        metadata = retained(folder, name, source, result)
        if metadata:
            matches.append(metadata)
    if len(matches) != 1:
        raise ValueError(f"Expected one verified retained candidate for {name}, found {len(matches)}")
    return dict(acronym=name, status=result["status"], reason=result.get("reason"), source=source,
                baseline=snapshot(catalog, name, base[0]), candidate=matches[0],
                validationRevision=result.get("validationRevision"))


def overlay(catalog, binding, dest):
    """Build a private catalog with absolute paths to read-only snapshots. No change to latest."""
    catalog = catalog.resolve(strict=True)
    name = binding["acronym"]
    candidate = binding["candidate"]
    if binding["baseline"]["version"] == candidate["version"]:
        raise ValueError("Equal version IDs cannot distinguish separately staged files in a single catalog")
    directory = catalog.with_name(catalog.name + ".refresh") / "candidates" / candidate["fingerprint"]
    with closing(open_index(catalog)) as live, closing(open_index(directory / "catalog.sqlite")) as staged, \
            closing(sqlite3.connect(dest)) as db:
        live.backup(db)
        db.execute("UPDATE snapshot SET file_path=? || '/' || file_path WHERE substr(file_path,1,1)<>'/'",
                   (str(catalog.parent),))
        staged.row_factory = sqlite3.Row
        data = dict(staged.execute("SELECT * FROM snapshot WHERE acronym=? AND version_id=?",
                                   (name, candidate["version"])).fetchone())
        data["file_path"] = str(inside(directory, data["file_path"]))
        # Reusing a catalogued ID with different bytes would also change pinned fields.
        if db.execute("SELECT 1 FROM snapshot WHERE acronym=? AND version_id=?", (name, candidate["version"])).fetchone():
            raise ValueError("Candidate conflicts with an existing historical release")
        keys = [column[1] for column in db.execute("PRAGMA table_info(snapshot)") if column[1] in data]
        db.execute(f"INSERT INTO snapshot({','.join(keys)}) VALUES({','.join('?' for _ in keys)})",
                   [data[k] for k in keys])
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='snapshot_identity'").fetchone():
            identity = staged.execute("SELECT name,iri,raw_namespace FROM ontology_source WHERE acronym=?", (name,)).fetchone()
            if identity:
                db.execute("INSERT INTO snapshot_identity(acronym,version_id,name,iri,raw_namespace) VALUES(?,?,?,?,?)",
                           (name, candidate["version"], *identity))
        db.commit()


def current(catalog, receipt):
    if receipt["binding"] != resolve(catalog, receipt["binding"]["acronym"]):
        raise ValueError("Candidate or baseline changed since analysis")
    return receipt["summary"]


def analyze(catalog, database, jar, output, acronym, policy, fixed, observations=None):
    private(output)
    binding = resolve(catalog, acronym)
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        copy = Path(tmp) / "comparison.sqlite"
        overlay(catalog, binding, copy)
        stats = run(database, copy, jar, output / "runs", acronym, binding["baseline"]["version"],
                    binding["candidate"]["version"], policy, "template", fixed)
        if observations:
            stats["observations"] = impact(observations, output / "runs" / stats["run"], output / "impacts")
        receipt = dict(binding=binding, summary=stats, analyzer=file_digest(Path(__file__)), advisory=True)
        receipt["reportDigest"] = file_digest(output / "runs" / stats["run"] / "manifest.json")
        if observations:
            receipt["observationDigest"] = file_digest(output / "impacts" / (stats["observations"]["attachment"] + ".json"))
        current(catalog, receipt)
        key = digest(encoded(receipt).encode())
        stage = Path(tmp) / "receipt.json"
        stage.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n")
        stage.chmod(0o600)
        os.replace(stage, output / (key + ".json"))
    return dict(receipt=key, **stats)


def check(catalog, receipt):
    obj = json.loads(receipt.read_text())
    if receipt.stem != digest(encoded(obj).encode()):
        raise ValueError("Receipt digest mismatch")
    stats = current(catalog, obj)
    directory = receipt.parent / "runs" / stats["run"]
    if file_digest(directory / "manifest.json") != obj.get("reportDigest"):
        raise ValueError("Report manifest changed or receipt predates integrity checks")
    if isinstance(stats["observations"], dict):
        attachment = receipt.parent / "impacts" / (stats["observations"]["attachment"] + ".json")
        if file_digest(attachment) != obj.get("observationDigest"):
            raise ValueError("Observation evidence changed")
    report = json.loads((directory / "manifest.json").read_text())
    if digest(encoded(report["manifest"]).encode()) != stats["run"]:
        raise ValueError("Run identity mismatch")
    for file in ("fields.jsonl", "evaluations.jsonl"):
        if file_digest(directory / file) != report["results"][file]:
            raise ValueError("Replay result changed")
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    cmds = parser.add_subparsers(dest="command", required=True)
    create = cmds.add_parser("analyze")
    for key in ("database", "catalog", "jar", "output", "observations"):
        create.add_argument("--" + key, type=Path, required=key != "observations")
    create.add_argument("--acronym", required=True)
    create.add_argument("--policy", choices=["DESCENDANTS", "INCLUSIVE"], required=True)
    create.add_argument("--fixed", nargs=2, action="append", default=[], metavar=("ACRONYM", "VERSION"))
    verify = cmds.add_parser("check")
    verify.add_argument("--catalog", type=Path, required=True)
    verify.add_argument("--receipt", type=Path, required=True)
    args = vars(parser.parse_args())
    cmd = args.pop("command")
    print(encoded((analyze if cmd == "analyze" else check)(**args)))
