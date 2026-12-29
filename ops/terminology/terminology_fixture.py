#!/usr/bin/env python3
"""Build and install the small versioned terminology store a fresh Docker stack serves.

A fresh stack starts with an empty `cedar-term`, so the terminology server has no release to pin and
no ontology to search locally. The split tier's pinned-branch journey then fails with
`pinnedVersionUnavailable`, and the REST tier's terminology checks skip or reach BioPortal. This
store holds what those checks read and nothing else. OBOREL's releases 2025-03-05 and 2025-12-17 are
the pair the journey compares, and the pagination checks search OBOREL. The newest releases of
ISSVA and of the EPA-PFAS value sets are what the term-search, freeze and validation checks search
and pin. Each is copied from the workstation's store, with a catalog that records only them and a
search index built from that catalog. A version identifier is the hash of its snapshot's content,
so a pin recorded against the workstation resolves here too. All three are small, so the archive is
kept in this repository.

The terminology server serves an ontology locally only when the catalog holds a snapshot of it. Every
other ontology on the allowlist still routes to BioPortal, as it does on an empty store.

    terminology_fixture.py build                 rebuild the archive from $CEDAR_HOME/cedar-term
    terminology_fixture.py install --store DIR   verify the archive and unpack it into an empty store
    terminology_fixture.py verify                verify the archive without installing it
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ingest_classpath  # noqa: E402

# Each source's releases, the newest last; the newest is tagged latest.
SOURCES = {
    # The release the pinned-branch journey pins, and the newest when the archive was built.
    "OBOREL": ("70643302a340661a214747cf5745f2e58c7f3d20ad866984b19442e183c84842",
               "6fa9e972f2b8464e24c4a1f166b1588437a88f2dd25199cdd487678fef793bdc"),
    # The ontology the REST tier's term-search, freeze and validation checks search and pin.
    "ISSVA": ("4fce441b2fe05e94c16699446f0847a1c45fa205db21793f39c97eee68595328",),
    # The value sets the term-search and freeze checks search and pin.
    "EPA-PFAS": ("a380f660d35658860e2e1d10ec7292f345fc3841ee72a75f0f961e177921b5bf",),
}
ARCHIVE = Path(__file__).resolve().parents[1] / "e2e" / "fixtures" / "cedar-term-fixture.tar.gz"
# The archive's SHA-256, so an archive changed by anything but a rebuild is refused.
SHA256 = "074b959c42968d4448208bea143761d84a0b6133e50791c0ce594a32cae0fc48"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def build_catalog(source: Path, target: Path) -> list[str]:
    """Write a catalog holding the chosen releases and nothing else; return their snapshot paths."""
    files = []
    with sqlite3.connect(f"file:{source}?mode=ro", uri=True) as origin, sqlite3.connect(target) as catalog:
        for (statement,) in origin.execute(
                "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' "
                "ORDER BY CASE type WHEN 'table' THEN 0 ELSE 1 END").fetchall():
            catalog.execute(statement)
        source_columns = [column[1] for column in origin.execute("PRAGMA table_info(ontology_source)")]
        snapshot_columns = [column[1] for column in origin.execute("PRAGMA table_info(snapshot)")]
        source_scope = "source_system = 'bioportal' AND " if "source_system" in source_columns else ""
        snapshot_scope = "source_system = 'bioportal' AND " if "source_system" in snapshot_columns else ""
        for acronym, versions in SOURCES.items():
            source_row = origin.execute(f"SELECT * FROM ontology_source WHERE {source_scope}acronym = ?", (acronym,)).fetchone()
            marks = ",".join("?" * len(versions))
            snapshots = origin.execute(f"SELECT * FROM snapshot WHERE {snapshot_scope}acronym = ? AND version_id IN ({marks})",
                                       (acronym, *versions)).fetchall()
            if source_row is None or len(snapshots) != len(versions):
                raise SystemExit(f"{source} does not hold every {acronym} release this fixture names")
            catalog.execute(f"INSERT INTO ontology_source ({','.join(source_columns)}) "
                            f"VALUES ({','.join('?' * len(source_columns))})", source_row)
            if "iri" in source_columns and source_row[source_columns.index("iri")]:
                ontology = origin.execute("SELECT * FROM ontology WHERE iri = ?",
                                          (source_row[source_columns.index("iri")],)).fetchone()
                if ontology is not None:
                    catalog.execute("INSERT OR IGNORE INTO ontology VALUES (?, ?)", ontology)
            catalog.executemany(f"INSERT INTO snapshot ({','.join(snapshot_columns)}) "
                                f"VALUES ({','.join('?' * len(snapshot_columns))})", snapshots)
            catalog.execute("INSERT INTO version_tag (acronym, tag, version_id) VALUES (?, 'latest', ?)",
                            (acronym, versions[-1]))
            files += [row[snapshot_columns.index("file_path")] for row in snapshots]
    return files


def build(args: argparse.Namespace) -> None:
    home = Path(os.environ["CEDAR_HOME"])
    store = home / "cedar-term"
    classpath_file = store / "ingest-cp.txt"
    # An ingest-cp.txt kept from an earlier version runs the index job against an older store library.
    ingest_classpath.check(classpath_file, home / "cedar-terminology-server")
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
        cp = f"{classes}:{classpath_file.read_text().strip()}"
        # Ensure the staged catalog matches the current serving schema before indexing and archiving.
        subprocess.run([str(java), "-cp", cp, "org.metadatacenter.terms.ingest.IngestJob",
                        str(staged / "catalog.sqlite"), str(staged / "snapshots"), "--backfill-source-systems"],
                       check=True)
        subprocess.run([str(java), "-Xmx4g", "-cp", cp,
                        "org.metadatacenter.terms.ingest.SearchIndexJob",
                        str(staged / "catalog.sqlite"), str(staged / "search-index.sqlite"), "--acronyms", ",".join(SOURCES)],
                       check=True)
        # Fixed ownership and times, so a rebuild from the same store writes the same bytes.
        with tarfile.open(ARCHIVE, "w:gz") as tar:
            for path in sorted(staged.rglob("*")):
                if path.is_file():
                    info = tar.gettarinfo(path, arcname=str(path.relative_to(staged)))
                    info.mode = 0o644
                    info.uid = info.gid = 0
                    info.uname = info.gname = ""
                    info.mtime = 0
                    with path.open("rb") as stream:
                        tar.addfile(info, stream)
    print(f"{ARCHIVE}\n{sha256(ARCHIVE)}  {ARCHIVE.stat().st_size} bytes; record the digest as SHA256")


# The stores the terminology server opens; an archive without either serves nothing.
REQUIRED_MEMBERS = ("catalog.sqlite", "search-index.sqlite")


def verify_archive(archive: Path | None = None, expected: str | None = None) -> None:
    """Refuse an archive that install would refuse, or that holds no store to serve.

    A build train runs install in its last job, so the train preflight asks the same question here
    first, in a second rather than an hour.
    """
    archive = ARCHIVE if archive is None else archive
    expected = SHA256 if expected is None else expected
    if not archive.is_file():
        raise SystemExit(f"{archive} is missing; rebuild it with terminology_fixture.py build")
    actual = sha256(archive)
    if actual != expected:
        raise SystemExit(f"{archive} has SHA-256 {actual}, expected {expected}; a rebuilt archive needs "
                         "its new digest recorded as SHA256 in terminology_fixture.py")
    try:
        with tarfile.open(archive) as tar:
            members = tar.getmembers()
            names = {member.name for member in members}
    except (OSError, tarfile.TarError) as error:
        raise SystemExit(f"{archive} is not a readable archive: {error}") from error
    missing = [name for name in REQUIRED_MEMBERS if name not in names]
    if missing:
        raise SystemExit(f"{archive} holds no {', '.join(missing)}; rebuild it with terminology_fixture.py build")
    unreadable = [member.name for member in members if member.isfile() and (member.mode & 0o444) != 0o444]
    if unreadable:
        raise SystemExit(f"{archive} holds non-world-readable files ({', '.join(unreadable)}); "
                         "rebuild it with terminology_fixture.py build so non-root containers can read them")


def verify(args: argparse.Namespace) -> None:
    verify_archive()
    print(f"OK terminology fixture {ARCHIVE.name} matches its recorded SHA-256")


def install(args: argparse.Namespace) -> None:
    store = Path(args.store)
    if store.exists() and any(store.iterdir()):
        raise SystemExit(f"{store} is not empty; the fixture is installed only into an empty store")
    verify_archive()
    store.mkdir(parents=True, exist_ok=True)
    with tarfile.open(ARCHIVE) as tar:
        tar.extractall(store, filter="data")
    # Ensure non-root container UIDs can traverse and read every unpacked fixture store.
    store.chmod(0o755)
    for path in store.rglob("*"):
        if path.is_dir():
            path.chmod(0o755)
        elif path.is_file():
            path.chmod(0o644)
    print(f"Installed the {', '.join(SOURCES)} releases into {store}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(required=True)
    building = commands.add_parser("build", help="rebuild the archive from the workstation's store")
    building.set_defaults(handler=build)
    installing = commands.add_parser("install", help="verify the archive and unpack it into an empty store")
    installing.add_argument("--store", required=True)
    installing.set_defaults(handler=install)
    verifying = commands.add_parser("verify", help="verify the archive without installing it")
    verifying.set_defaults(handler=verify)
    args = parser.parse_args()
    args.handler(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
