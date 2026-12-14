#!/usr/bin/env python3
"""Export one reviewed structural simulation for the administrator-only Monitor tab."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time

import cedar_companion_index as companion
import cedar_research_index as index
from cedar_usage_index import encoded

MIN_TEMPLATES = 5
OUTCOMES = ("membership", "metadataOrPath", "unchanged", "pinned", "unresolved")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(value):
    require(isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value), "Expected a SHA-256 digest")
    return value


def safe_dir(path):
    path = Path(path).absolute()
    require(".." not in path.parts and path.is_dir() and not any(
        p.is_symlink() for p in (path, *path.parents)), "Use a real directory without symbolic links")
    return path


def aggregate(run_dir, manifest_sha256, scope):
    """Recount the reviewed field rows. Only the projected schema below can leave the run."""
    directory = safe_dir(run_dir)
    for filename in ("manifest.json", "fields.jsonl", "evaluations.jsonl"):
        path = directory / filename
        require(not path.is_symlink() and path.is_file(), "Missing or linked input")
    run, digests, _, report, actual = index._load_and_verify_manifest(directory)
    require(actual == sha(manifest_sha256), "Unapproved manifest")
    source, summary = report["manifest"], report["summary"]
    inputs = source["input"]
    require(type(inputs["schema"]) is int and inputs["schema"] == 1 and
            inputs["scope"] == scope and isinstance(scope, str) and scope.strip(), "Incorrect scope or schema")
    require(hashlib.sha256(encoded(inputs).encode()).hexdigest() == sha(source["corpus"]), "Invalid corpus")
    require(source["kind"] == "template" and "template" in inputs["kinds"]
            and source.get("scenario") == "simulate unpinned and floating sources, preserve declared releases"
            and "upgradePinsFor" not in source, "Only ordinary template simulations are supported")
    name = source["acronym"]
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", name), "Invalid source")
    before, after = source["before"], source["after"]
    require({k for k in before.keys() | after.keys() if before.get(k) != after.get(k)} == {name},
            "Expected one changed vocabulary")
    require(source["policy"] in ("INCLUSIVE", "DESCENDANTS") and
            source["inventory"]["status"] in ("complete", "partial"), "Unknown policy or coverage")
    companion.verify_companion_results_inventory(directory, report)
    definitions, used, seen, templates = set(), set(), set(), set()
    counts, contributors = Counter(), defaultdict(set)
    for _, row in index._stream_jsonl(directory / "evaluations.jsonl", digests["evaluations.jsonl"], "evaluations"):
        fp = sha(row["fingerprint"])
        require(fp not in definitions and {"before", "after", "difference"} <= row.keys(), "Invalid evaluation")
        definitions.add(fp)
    for number, row in index._stream_jsonl(directory / "fields.jsonl", digests["fields.jsonl"], "fields"):
        field, key, outcome, fingerprint, _ = index._validate_field_record(row, number)
        require(field not in seen and key and outcome in OUTCOMES and fingerprint in definitions, "Invalid field")
        seen.add(field)
        used.add(fingerprint)
        templates.add(key)
        contributors[outcome].add(key)
        counts[outcome] += 1
    require(seen and used == definitions and summary["byChange"] == dict(counts)
            and summary["fields"] == len(seen) and summary["definitions"] == len(used)
            and summary["distinctArtifacts"] == len(templates)
            and summary["artifactsByChange"] == {k: len(v) for k, v in contributors.items()},
            "Inconsistent coverage")
    inventory_complete = source["inventory"]["status"] == "complete"
    require(summary["complete"] is (inventory_complete and not counts["unresolved"]), "Inconsistent completeness")
    # A single rare category must not be recoverable by subtracting the others from a total.
    suppressed = len(templates) < MIN_TEMPLATES or any(
        len(group) < MIN_TEMPLATES or 0 < len(templates) - len(group) < MIN_TEMPLATES
        for group in contributors.values())
    result = dict(schemaVersion=1, generatedAt=int(time.time()), source=name, policy=source["policy"],
                  before=sha(before[name]), after=sha(after[name]), run=run, corpus=source["corpus"],
                  manifestSha256=actual, fieldsSha256=digests["fields.jsonl"],
                  evaluationsSha256=digests["evaluations.jsonl"], inventoryComplete=inventory_complete)
    if not suppressed:
        result["counts"] = dict(templates=len(templates), fields=len(seen), **{k: counts[k] for k in OUTCOMES})
    return result


def publish(run_dir, manifest_sha256, scope, output):
    directory, parent = safe_dir(run_dir), safe_dir(output.parent)
    require(not parent.is_relative_to(directory) and stat.S_IMODE(parent.stat().st_mode) == 0o700
            and parent.stat().st_uid == os.getuid(), "Use a separate owner-only directory (0700)")
    data = (encoded(aggregate(directory, manifest_sha256, scope)) + "\n").encode()
    # Never replace a prior approval or follow a destination link.
    with tempfile.NamedTemporaryFile(dir=parent) as temp:
        temp.write(data)
        temp.flush()
        os.fsync(temp.fileno())
        os.link(temp.name, output)
    return hashlib.sha256(data).hexdigest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--approved-manifest-sha256", required=True)
    parser.add_argument("--scope", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(publish(args.run_dir, args.approved_manifest_sha256, args.scope, args.output))
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
        parser.exit(1, f"Report refused ({type(exc).__name__}). Check the reviewed run, scope and destination.\n")
