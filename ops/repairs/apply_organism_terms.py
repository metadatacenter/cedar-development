#!/usr/bin/env python3
"""Check, conditionally write or restore a reviewed organism migration on one destination.

Checks the entire scope before the first write, including unchanged controls. Defaults to a
read-only preflight. See the cutover and rollback procedure in TERMINOLOGY-RUNBOOK.md.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import urllib.parse
from collections import Counter
from pathlib import Path

import migrate_organism_terms as migration
import retire_value_sets as writes


def documents(work):
    """Recompute both directions from the verified original instead of trusting an edited patch."""
    manifest = json.loads((work / "plan.json").read_bytes())
    releases, decisions = migration.read_policy(manifest["policy"])
    templates, seen = {}, set()
    for item in manifest["documents"]:
        entry = item["entry"]
        kind, iri = entry["type"], entry["id"]
        name = migration.sha(iri.encode()) + ".json"
        if name != item["file"] or iri in seen or kind not in {"template", "element", "field", "instance"}:
            raise migration.Review(f"invalid plan entry for {iri}")
        seen.add(iri)
        raw = (work / "original" / name).read_bytes()
        if migration.sha(raw) != entry["sha256"] or item["before"] != entry["sha256"]:
            raise migration.Review(f"snapshot digest mismatch for {iri}")
        before = json.loads(raw)
        if before.get("@id") != iri:
            raise migration.Review(f"identifier mismatch for {iri}")
        after = copy.deepcopy(before)
        if kind == "instance":
            scopes = templates.get(before["schema:isBasedOn"])
            if not scopes:
                raise migration.Review(f"missing planned template for {iri}")
            paths = migration.convert_instance(after, scopes)
        else:
            paths, scopes = migration.convert_schema(after, releases, decisions)
            if kind == "template":
                templates[iri] = scopes
        expected = migration.encode(after) if paths else raw
        if (item["paths"] != [list(path) for path in paths] or migration.sha(expected) != item["after"]
                or (work / "candidate" / name).read_bytes() != expected):
            raise migration.Review(f"candidate differs from the reviewed transform for {iri}")
        yield writes.rest.ArtifactRef(kind, iri, ""), before, after


def execute(work, client, validate, *, apply=False, restore=False):
    """A retry may encounter either exact state. A third state requires a fresh review."""
    out = work / ("restore" if restore else "forward")
    origin = json.loads((work / "plan.json").read_bytes())["server"]
    if client.server.rstrip("/") != origin:
        raise migration.Review("this plan belongs to another resource server")
    jobs, counts = [], Counter()
    for ref, before, after in documents(work):
        stored, etag = client.get_with_etag(writes.rest.typed_artifact_path(ref))
        if not etag or etag.startswith("W/"):
            raise migration.Review(f"strong ETag required for {ref.artifact_id}")
        original, candidate = (after, before) if restore else (before, after)
        current = writes.digest(stored)
        if current == writes.digest(candidate):
            counts["unchanged" if before == after else "alreadyAtTarget"] += 1
            continue
        if current != writes.digest(original):
            raise migration.Review(f"concurrent change to {ref.artifact_id}")
        if restore:
            saved = writes.repair.preimage_path(work / "forward" / "preimages", ref)
            if not saved.exists() or writes.digest(json.loads(saved.read_bytes())["artifact"]) != writes.digest(before):
                raise migration.Review(f"missing matching preimage for {ref.artifact_id}")
        valid, reason = validate(ref, candidate)
        if not valid:
            raise migration.Review(f"invalid candidate for {ref.artifact_id}: {reason}")
        jobs.append((ref, current, candidate))
    if not apply:
        counts["wouldWrite"] = len(jobs)
        return counts

    out.mkdir(exist_ok=True, mode=0o700)
    if restore:
        jobs.reverse()
    with (out / "records.jsonl").open("a", encoding="utf-8") as records:
        for ref, digest, candidate in jobs:
            record = writes.write_document(client, validate, out, ref.artifact_type, ref.artifact_id,
                                           digest, lambda old: candidate, True)
            records.write(json.dumps(record) + "\n")
            records.flush()
            if record["outcome"] != "converted" or record.get("provenance"):
                raise migration.Review(f"stopped at {ref.artifact_id}, see {records.name}")
            counts["restored" if restore else "written"] += 1
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True, help="reviewed migration plan directory")
    parser.add_argument("--server", required=True, help="resource server origin for this plan")
    parser.add_argument("--api-key-file", required=True)
    parser.add_argument("--ca-file")
    parser.add_argument("--java")
    parser.add_argument("--classpath")
    parser.add_argument("--restore", action="store_true", help="target the original bodies in reverse order")
    parser.add_argument("--apply", action="store_true", help="perform writes after preflight")
    args = parser.parse_args()
    os.umask(0o077)
    args.allow_http = urllib.parse.urlsplit(args.server).hostname in ("127.0.0.1", "::1", "localhost")
    client = writes.connect(args)
    java, classpath = writes.audit.resolve_toolchain(args, parser)
    bridge = writes.audit.ValidationBridge(java, classpath, writes.audit.BRIDGE_SOURCE, 400, "3g",
                                           args.work / "java.log", 120)
    bridge.start()
    try:
        resolver = writes.audit.TemplateResolver(client, bridge, 400)

        def validate(ref, doc):
            return writes.repair.validate(bridge, resolver, ref, doc)

        print(json.dumps(execute(args.work, client, validate, apply=args.apply, restore=args.restore)))
    finally:
        bridge.close()


if __name__ == "__main__":
    main()
