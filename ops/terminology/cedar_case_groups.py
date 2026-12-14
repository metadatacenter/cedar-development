#!/usr/bin/env python3
"""Opaque keys, reviewed group maps and split predictions for cedar_context_cases.py.

Every exported identifier is an HMAC-SHA-256 value under a private key kept beside the private
observation data, scoped to the task's scope and cohort. Without the key no identifier can be
traced back to a local record number or an accession block. The keys depend on neither answers
nor context, so changing one answer moves no case between folds.
"""
from __future__ import annotations

import hashlib
import hmac
import os
from pathlib import Path
import secrets
import stat

from cedar_case_task import HEX64, TaskError, strict_json
from cedar_usage_index import digest, encoded

KEY_BYTES = 32
MAP_UNITS = {"study": "study", "project": "project", "duplicates": "duplicateCluster"}


def keygen(path):
    """Create a new owner-only key file. An existing file is never replaced."""
    path = Path(path)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as exc:
        raise TaskError("KEY_EXISTS", "A key file already exists there and is never replaced") from exc
    with os.fdopen(fd, "w", encoding="ascii") as handle:
        handle.write(secrets.token_hex(KEY_BYTES) + "\n")
    return commitment(load_key(path))


def load_key(path):
    """Read a key file that is a regular, owner-only file and not a symbolic link."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError as exc:
        raise TaskError("KEY_NOT_FOUND", "The key file does not exist") from exc
    except OSError as exc:
        raise TaskError("INSECURE_KEY", "Use an owner-only key file that is not a symbolic link") from exc
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise TaskError("INSECURE_KEY", "Use an owner-only key file")
        data = handle.read(256)
    try:
        text = data.decode("ascii").strip()
    except UnicodeDecodeError:
        text = ""
    if not HEX64.fullmatch(text):
        raise TaskError("INVALID_KEY", "A key file holds 64 lowercase hexadecimal characters")
    return bytes.fromhex(text)


def commitment(key):
    """Identifies the key in manifests without revealing it."""
    return hmac.new(key, b"cedar-context-cases key commitment v1", hashlib.sha256).hexdigest()


class Keys:
    """Scoped opaque identifiers: one purpose, one scope and cohort, one HMAC key."""

    def __init__(self, key, scope, cohort):
        self._key = key
        self._scope = [scope, cohort]

    def make(self, purpose, *parts):
        message = encoded([purpose, *self._scope, *parts]).encode()
        return hmac.new(self._key, message, hashlib.sha256).hexdigest()


def load_map(path, unit, *, expected_sha256, observations, database, corpus, known_records):
    """A reviewed record-to-group map, bound to the exact observation generation.

    Local record numbers have meaning only in that generation, so every binding is checked before
    any assignment is read. Unknown or duplicate records refuse the map rather than being skipped."""
    raw = Path(path).read_bytes()
    sha256 = digest(raw)
    if expected_sha256 is not None and not hmac.compare_digest(sha256, expected_sha256):
        raise TaskError("STALE_MAP", f"The reviewed {unit} map differs from the pinned file")
    obj = strict_json(raw, f"reviewed {unit} map")
    if not isinstance(obj, dict) or set(obj) - {"observations", "database", "corpus", "unit", "groups"}:
        raise TaskError("INVALID_MAP", f"The reviewed {unit} map has an unsupported shape")
    if (obj.get("observations") != observations or obj.get("database") != database
            or obj.get("corpus", corpus) != corpus):
        raise TaskError("MAP_GENERATION_MISMATCH",
                        f"The reviewed {unit} map belongs to another observation generation")
    if obj.get("unit") != MAP_UNITS[unit]:
        raise TaskError("MAP_UNIT_MISMATCH", f"The reviewed {unit} map must have unit {MAP_UNITS[unit]}")
    groups = obj.get("groups")
    if not isinstance(groups, list):
        raise TaskError("INVALID_MAP", f"The reviewed {unit} map must list [record, digest] pairs")
    mapping = {}
    for item in groups:
        if not isinstance(item, list) or len(item) != 2:
            raise TaskError("INVALID_MAP", f"The reviewed {unit} map must list [record, digest] pairs")
        record, group = item
        if type(record) is not int:
            raise TaskError("INVALID_MAP", f"The reviewed {unit} map must identify records by local number")
        if record not in known_records:
            raise TaskError("UNKNOWN_RECORD", f"The reviewed {unit} map names a record this generation lacks")
        if record in mapping:
            raise TaskError("DUPLICATE_RECORD", f"The reviewed {unit} map names a record twice")
        if not isinstance(group, str) or not HEX64.fullmatch(group):
            raise TaskError("INVALID_MAP", f"The reviewed {unit} map has an invalid group digest")
        mapping[record] = group
    return mapping, dict(unit=MAP_UNITS[unit], sha256=sha256, mappedRecords=len(mapping),
                         groups=len(set(mapping.values())))


def assignment(token, folds, seed):
    """The fold of a group token, as BaselineReplayEngine.assignFold and cedar_context_replay.assignment
    compute it."""
    return int(digest(f"{seed}:{token}".encode()), 16) % folds


class _UnionFind:
    def __init__(self, size):
        self.parent = list(range(size))

    def find(self, i):
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)


def predict_split(raw_keys, record_keys, duplicate_keys, *, strategy, folds, seed):
    """Predict GroupSplitter.split: union cases by split key, record and (except for the record
    diagnostic) duplicate cluster, name each component by its smallest key in code point order,
    and require every fold to be populated."""
    if any(k is None for k in raw_keys):
        return dict(status="UNAVAILABLE", reason=f"No reviewed group assignment available for strategy {strategy}")
    sets = _UnionFind(len(raw_keys))
    first = {}
    for i, keys in enumerate(zip(raw_keys, record_keys, duplicate_keys)):
        for kind, value in zip(("split", "record", "duplicate"), keys):
            if value is None or (kind == "duplicate" and strategy == "record"):
                continue
            j = first.setdefault((kind, value), i)
            if j != i:
                sets.union(i, j)
    token = {}
    for i, key in enumerate(raw_keys):
        root = sets.find(i)
        if root not in token or key < token[root]:
            token[root] = key
    tokens = [token[sets.find(i)] for i in range(len(raw_keys))]
    assignments = {t: assignment(t, folds, seed) for t in set(tokens)}
    if len(set(assignments.values())) != folds:
        return dict(status="UNAVAILABLE",
                    reason=f"Insufficient distinct groups ({len(assignments)}) to populate all {folds} folds")
    return dict(status="AVAILABLE", groups=len(assignments), splitDigest=digest(encoded(assignments).encode()),
                tokens=tokens, folds=[assignments[t] for t in tokens])
