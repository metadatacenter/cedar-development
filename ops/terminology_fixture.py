#!/usr/bin/env python3
"""Build and install the small versioned terminology store a fresh Docker stack serves.

A fresh stack starts with an empty `cedar-term`, so the terminology server has no release to pin, and
the split tier's pinned-branch journey fails with `pinnedVersionUnavailable`. That journey pins
OBOREL's "independent continuant" branch to release 2025-03-05 and compares it with the newest
release, 2025-12-17. This store holds exactly those two OBOREL releases, copied from the
workstation's store, with a catalog that records only them and a search index built from that
catalog. A version identifier is the hash of its snapshot's content, so the pin the journey records
resolves here as it does on the workstation. OBOREL has under sixty classes, so the archive is small
enough to keep in this repository.

The terminology server serves an ontology locally only when the catalog holds a snapshot of it. Every
other ontology on the allowlist still routes to BioPortal, as it does on an empty store.

    terminology_fixture.py build                 rebuild the archive from $CEDAR_HOME/cedar-term
    terminology_fixture.py install --store DIR   verify the archive and unpack it into an empty store
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ACRONYM = "OBOREL"
# The release the pinned-branch journey pins, and the newest release when the archive was built.
PINNED = "70643302a340661a214747cf5745f2e58c7f3d20ad866984b19442e183c84842"
NEWEST = "6fa9e972f2b8464e24c4a1f166b1588437a88f2dd25199cdd487678fef793bdc"
ARCHIVE = Path(__file__).resolve().parent / "e2e" / "fixtures" / f"cedar-term-oborel-{PINNED[:12]}-{NEWEST[:12]}.tar.gz"
# The archive's SHA-256, so an archive changed by anything but a rebuild is refused.
SHA256 = "882cb5bfc5109e7380e9fb0e1b8063448a4959580121ff595aabc99505acfb5f"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def build_catalog(source: Path, target: Path) -> list[str]:
    """Write a catalog holding the two releases and nothing else; return their snapshot paths."""
    with sqlite3.connect(f"file:{source}?mode=ro", uri=True) as origin:
        schema = [row[0] for row in origin.execute(
            "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' "
            "ORDER BY CASE type WHEN 'table' THEN 0 ELSE 1 END")]
        source_row = origin.execute("SELECT * FROM ontology_source WHERE acronym = ?", (ACRONYM,)).fetchone()
        source_columns = [column[1] for column in origin.execute("PRAGMA table_info(ontology_source)")]
        snapshot_columns = [column[1] for column in origin.execute("PRAGMA table_info(snapshot)")]
        snapshots = origin.execute(
            "SELECT * FROM snapshot WHERE acronym = ? AND version_id IN (?, ?)", (ACRONYM, PINNED, NEWEST)).fetchall()
        ontology = origin.execute("SELECT * FROM ontology WHERE iri = ?", (source_row[source_columns.index("iri")],)).fetchone() \
            if "iri" in source_columns else None
    if source_row is None or len(snapshots) != 2:
        raise SystemExit(f"{source} does not hold both {ACRONYM} releases {PINNED[:12]} and {NEWEST[:12]}")
    with sqlite3.connect(target) as catalog:
        for statement in schema:
            catalog.execute(statement)
        catalog.execute(f"INSERT INTO ontology_source ({','.join(source_columns)}) VALUES ({','.join('?' * len(source_columns))})",
                        source_row)
        if ontology is not None:
            catalog.execute("INSERT INTO ontology VALUES (?, ?)", ontology)
        catalog.executemany(f"INSERT INTO snapshot ({','.join(snapshot_columns)}) VALUES ({','.join('?' * len(snapshot_columns))})",
                            snapshots)
        catalog.execute("INSERT INTO version_tag (acronym, tag, version_id) VALUES (?, 'latest', ?)", (ACRONYM, NEWEST))
    return [row[snapshot_columns.index("file_path")] for row in snapshots]


def build(args: argparse.Namespace) -> None:
    home = Path(os.environ["CEDAR_HOME"])
    store = home / "cedar-term"
    classpath_file = store / "ingest-cp.txt"
    if not classpath_file.is_file():
        raise SystemExit(f"{classpath_file} is missing; VERSIONING-RUNBOOK.md, Ingesting, says how to write it")
    classes = home / "cedar-terminology-server" / "cedar-terminology-server-ingest" / "target" / "classes"
    ARCHIVE.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as directory:
        staged = Path(directory) / "cedar-term"
        staged.mkdir()
        files = build_catalog(store / "catalog.sqlite", staged / "catalog.sqlite")
        for relative in files:
            (staged / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(store / relative, staged / relative)
        java = Path(os.environ.get("JAVA_HOME", "")) / "bin" / "java" if os.environ.get("JAVA_HOME") else "java"
        subprocess.run([str(java), "-Xmx4g", "-cp", f"{classes}:{classpath_file.read_text().strip()}",
                        "org.metadatacenter.terms.ingest.SearchIndexJob",
                        str(staged / "catalog.sqlite"), str(staged / "search-index.sqlite"), "--acronyms", ACRONYM],
                       check=True)
        # Fixed ownership and times, so a rebuild from the same store writes the same bytes.
        with tarfile.open(ARCHIVE, "w:gz") as tar:
            for path in sorted(staged.rglob("*")):
                if path.is_file():
                    info = tar.gettarinfo(path, arcname=str(path.relative_to(staged)))
                    info.uid = info.gid = 0
                    info.uname = info.gname = ""
                    info.mtime = 0
                    with path.open("rb") as stream:
                        tar.addfile(info, stream)
    print(f"{ARCHIVE}\n{sha256(ARCHIVE)}  {ARCHIVE.stat().st_size} bytes; record the digest as SHA256")


def install(args: argparse.Namespace) -> None:
    store = Path(args.store)
    if store.exists() and any(store.iterdir()):
        raise SystemExit(f"{store} is not empty; the fixture is installed only into an empty store")
    actual = sha256(ARCHIVE)
    if actual != SHA256:
        raise SystemExit(f"{ARCHIVE} has SHA-256 {actual}, expected {SHA256}")
    store.mkdir(parents=True, exist_ok=True)
    with tarfile.open(ARCHIVE) as tar:
        tar.extractall(store, filter="data")
    print(f"Installed {ACRONYM} releases {PINNED[:12]} and {NEWEST[:12]} into {store}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(required=True)
    building = commands.add_parser("build", help="rebuild the archive from the workstation's store")
    building.set_defaults(handler=build)
    installing = commands.add_parser("install", help="verify the archive and unpack it into an empty store")
    installing.add_argument("--store", required=True)
    installing.set_defaults(handler=install)
    args = parser.parse_args()
    args.handler(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
