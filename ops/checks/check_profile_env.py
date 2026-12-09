#!/usr/bin/env python3
"""Check that every variable the CEDAR profiles export is read by something.

A shell profile exports whatever it is given, and a process ignores a variable it does not read, so a
retired or misspelt setting in a profile configures nothing and nothing reports it. An operator who
finds it in the profile believes it takes effect. This check holds every variable the versioned
profiles export to a reader.

The profiles are the files under bin/templates and bin/util/set-env-generic.sh. An export that is
commented out counts as well, because it documents a setting an operator may switch on. A variable
counts as read when one of these mentions it:

  - the CedarEnvironmentVariable registry in cedar-config-library, through which every CEDAR server
    and tool receives its environment;
  - cedarcli, outside its tests;
  - the Docker image sources and compose files in cedar-docker-build and cedar-docker-deploy;
  - the scripts of cedar-development itself, outside its tests and documentation;
  - another line of a profile that expands it, as `${NAME}` or `$NAME`.

A profile can compose a name from another variable, as cedar-profile-native.sh composes
`CEDAR_FRONTEND_${CEDAR_FRONTEND_TARGET}_UI_HOST`. Such a name counts as read when a reader
contains both its literal prefix and its literal suffix, because every reader composes it the same
way.

Every reader must be present. A check that scanned a missing checkout would find no reader for
anything and report every variable, or, worse, be weakened until it passed.

    ops/checks/check_profile_env.py           # checks the estate under $CEDAR_HOME
    ops/checks/check_profile_env.py --verbose # also names a reader of each variable

Exits non-zero if a profile exports a variable nothing reads, or a reader is missing.
"""

import argparse
import os
import re
import sys
from pathlib import Path

DEFAULT_HOME = Path(__file__).resolve().parents[3]

PROFILES = ("cedar-development/bin/templates/*.sh", "cedar-development/bin/util/set-env-generic.sh")

REGISTRY = ("cedar-config-library/src/main/java/org/metadatacenter/config/environment/"
            "CedarEnvironmentVariable.java")

# Each reader tree, with the parts of it that are not readers. A test or a document that mentions a
# variable does not read it.
READER_TREES = (
    ("cedar-cli", ("tests",)),
    ("cedar-docker-build", ()),
    ("cedar-docker-deploy", ()),
    ("cedar-development/bin", ("templates",)),
    ("cedar-development/ops", ("tests", "testing")),
)

SKIPPED_DIRECTORIES = {".git", "node_modules", "target", "dist", ".venv", "__pycache__", ".pytest_cache"}
SKIPPED_SUFFIXES = {".md", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".jar", ".zip", ".gz",
                    ".zst", ".tar", ".sqlite", ".pdf", ".woff", ".woff2", ".ttf", ".pyc"}
SKIPPED_NAMES = {"set-env-generic.sh"}

EXPORT = re.compile(r'^\s*#?\s*export\s+"?([A-Za-z_][A-Za-z0-9_]*(?:\$\{[A-Za-z0-9_]+\}[A-Za-z0-9_]*)*)=',
                    re.MULTILINE)
COMPOSED = re.compile(r'^([A-Za-z0-9_]*)\$\{[A-Za-z0-9_]+\}(.*)$')
REGISTRY_ENTRY = re.compile(r'^\s*[A-Z][A-Z0-9_]*\("([A-Z][A-Z0-9_]*)"', re.MULTILINE)


def exports(home):
    """Each exported name, with the profile that exports it."""
    found = {}
    for pattern in PROFILES:
        for path in sorted(home.glob(pattern)):
            for name in EXPORT.findall(path.read_text(encoding="utf-8")):
                found.setdefault(name, path.relative_to(home).as_posix())
    return found


def profile_expansions(home):
    """The names a profile expands, so that a variable another setting is built from counts as read."""
    expanded = set()
    for pattern in PROFILES:
        for path in home.glob(pattern):
            for line in path.read_text(encoding="utf-8").splitlines():
                names = set(re.findall(r'\$\{?([A-Za-z_][A-Za-z0-9_]*)', line))
                # A default such as export X="${X:-1}" expands the name it sets, which is not a read.
                names.difference_update(EXPORT.findall(line))
                expanded.update(names)
    return expanded


def reader_files(home):
    for tree, excluded in READER_TREES:
        root = home / tree
        for directory, subdirectories, files in os.walk(root):
            relative = Path(directory).relative_to(root)
            subdirectories[:] = [name for name in subdirectories if name not in SKIPPED_DIRECTORIES
                                 and not (relative == Path(".") and name in excluded)]
            for name in files:
                path = Path(directory) / name
                if path.suffix.lower() in SKIPPED_SUFFIXES or name in SKIPPED_NAMES:
                    continue
                try:
                    yield path, path.read_text(encoding="utf-8")
                except (UnicodeDecodeError, OSError):
                    continue


def missing_readers(home):
    required = [REGISTRY] + [tree for tree, _ in READER_TREES]
    return [path for path in required if not (home / path).exists()]


def find_unread(home, verbose=False):
    """The exported names nothing reads, and for each name read, one file that reads it."""
    declared = exports(home)
    registry = set(REGISTRY_ENTRY.findall((home / REGISTRY).read_text(encoding="utf-8")))
    expanded = profile_expansions(home)
    readers = {}
    plain = {name for name in declared if "$" not in name}
    composed = {name: COMPOSED.match(name).groups() for name in declared if "$" in name}
    for name in plain:
        if name in registry:
            readers[name] = REGISTRY
        elif name in expanded:
            readers[name] = "a profile expansion"
    pending = {name for name in plain if name not in readers}
    for path, text in reader_files(home):
        if not pending and not composed:
            break
        relative = path.relative_to(home).as_posix()
        for name in list(pending):
            if re.search(r'(?<![A-Za-z0-9_])' + name + r'(?![A-Za-z0-9_])', text):
                readers[name] = relative
                pending.discard(name)
        for name, (prefix, suffix) in list(composed.items()):
            if prefix in text and suffix.lstrip("_") in text:
                readers[name] = relative
                del composed[name]
    unread = sorted(pending | set(composed))
    return {name: declared[name] for name in unread}, readers


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--home", type=Path, default=Path(os.environ.get("CEDAR_HOME", DEFAULT_HOME)))
    parser.add_argument("--verbose", action="store_true")
    arguments = parser.parse_args(argv)
    home = arguments.home.resolve()

    missing = missing_readers(home)
    if missing:
        for path in missing:
            print(f"missing reader: {path} is not under {home}", file=sys.stderr)
        return 2

    unread, readers = find_unread(home)
    if arguments.verbose:
        for name in sorted(readers):
            print(f"{name}: read by {readers[name]}")
    for name, profile in unread.items():
        print(f"{profile} exports {name}, which nothing reads", file=sys.stderr)
    if unread:
        return 1
    print(f"Every one of the {len(readers)} variables the profiles export has a reader.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
