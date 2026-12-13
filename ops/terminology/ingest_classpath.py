#!/usr/bin/env python3
"""Refuse an ingest classpath file written for another version of the terminology server.

The ingest drivers and `terminology_fixture.py build` run the terminology server's ingest classes
from `cedar-terminology-server-ingest/target/classes`, and take every other jar from
`$CEDAR_HOME/cedar-term/ingest-cp.txt`. Maven writes that file once, with the paths of the jars
the project's version resolved to. The project then moves on, and the file keeps naming the older
store and common jars. A job run through it mixes current ingest classes with an older store, and
fails with nothing that points at the classpath, or writes a store in the older schema.

This check compares the version of every `cedar-terminology-server-*` jar the file names with the
version in `cedar-terminology-server/pom.xml`, and confirms each jar exists. It refuses rather than
regenerating the file, because the regenerated paths are right only once the modules are installed
at that version, and a driver should not start a Maven build of its own.

    ingest_classpath.py [CPFILE [SERVER_DIR]]    exit 0 when the file matches, 2 with the fix otherwise

CPFILE defaults to `$CEDAR_HOME/cedar-term/ingest-cp.txt` and SERVER_DIR to
`$CEDAR_HOME/cedar-terminology-server`.
"""
from __future__ import annotations

import os
import re
import sys
import xml.etree.ElementTree as ElementTree
from pathlib import Path

JAR = re.compile(r"cedar-terminology-server-[a-z-]+?-(\d[^/]*?)\.jar$")
POM = "{http://maven.apache.org/POM/4.0.0}"

REGENERATE = """\
cd $CEDAR_HOME/cedar-terminology-server
mvn -q -pl cedar-terminology-server-ingest -am install -DskipTests
mvn -pl cedar-terminology-server-ingest dependency:build-classpath \\
    -Dmdep.outputFile=$CEDAR_HOME/cedar-term/ingest-cp.txt -DincludeScope=runtime"""


def project_version(server: Path) -> str:
    """The terminology server's own version, not its parent's."""
    root = ElementTree.parse(server / "pom.xml").getroot()
    version = root.find(f"{POM}version")
    if version is None or not (version.text or "").strip():
        raise SystemExit(f"{server / 'pom.xml'} declares no project version")
    return version.text.strip()


def problems(classpath_file: Path, server: Path) -> list[str]:
    """Every way the classpath file disagrees with the checkout; empty when it matches."""
    if not classpath_file.is_file() or not classpath_file.read_text().strip():
        return [f"{classpath_file} is missing or empty"]
    expected = project_version(server)
    found = []
    for entry in classpath_file.read_text().strip().split(os.pathsep):
        match = JAR.search(entry)
        if match is None:
            continue
        if match.group(1) != expected:
            found.append(f"it names {Path(entry).name}, but the terminology server is at {expected}")
        elif not Path(entry).is_file():
            found.append(f"it names {entry}, which does not exist")
    return found


def check(classpath_file: Path, server: Path) -> None:
    """Exit with the regeneration command when the classpath file does not match the checkout."""
    found = problems(classpath_file, server)
    if found:
        detail = "\n".join(f"  {line}" for line in found)
        raise SystemExit(f"{classpath_file} does not match {server}:\n{detail}\n"
                         f"Regenerate it before running an ingest job:\n{REGENERATE}")


def main(argv: list[str]) -> None:
    home = os.environ.get("CEDAR_HOME", "")
    if len(argv) < 2 and not home:
        print("CEDAR_HOME is not set", file=sys.stderr)
        sys.exit(2)
    classpath_file = Path(argv[0]) if argv else Path(home) / "cedar-term" / "ingest-cp.txt"
    server = Path(argv[1]) if len(argv) > 1 else Path(home) / "cedar-terminology-server"
    try:
        check(classpath_file, server)
    except SystemExit as refusal:
        print(refusal, file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main(sys.argv[1:])
