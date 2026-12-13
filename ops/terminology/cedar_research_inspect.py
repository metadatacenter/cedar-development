#!/usr/bin/env python3
"""Inspect a saved comparison without reopening the terminology catalog or contacting a deployment."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from cedar_usage_index import digest, encoded, file_digest


def inspect(run, change=None, key=None, field=None, term=None, offset=0, limit=25, side="after"):
    if not 1 <= limit <= 250 or offset < 0:
        raise ValueError("Use a non-negative offset and a limit from 1 through 250")
    report = json.loads((run / "manifest.json").read_text())
    if digest(encoded(report["manifest"]).encode()) != report["run"]:
        raise ValueError("Manifest digest mismatch")
    for name in ("fields.jsonl", "evaluations.jsonl"):
        if file_digest(run / name) != report["results"][name]:
            raise ValueError("Result digest mismatch")
    page = []
    with (run / "fields.jsonl").open() as lines:
        for item in map(json.loads, lines):
            if change and item["change"] != change or key and item["key"] != key:
                continue
            if field is not None and item["field"] != field:
                continue
            page.append(item)
    if field is None and term is None:
        return dict(run=report["run"], total=len(page), fields=page[offset:offset + limit])
    wanted = {row["fingerprint"] for row in page}
    evidence = {}
    with (run / "evaluations.jsonl").open() as lines:
        for result in map(json.loads, lines):
            fingerprint = result["fingerprint"]
            if fingerprint not in wanted:
                continue
            if term is not None:
                # A partial match is evidence for a source, not a complete verdict on its union.
                if not any(term in result[k]["members"] for k in ("before", "after")):
                    continue
                evidence[fingerprint] = {
                    k: dict(status=result[k]["status"], paths=result[k]["members"].get(term, []))
                    for k in ("before", "after")}
            else:
                expansion = result[side]
                members = expansion.pop("members")
                keys = sorted(members)[offset:offset + limit]
                diff = result["difference"]
                counts = {k: len(v) if v is not None else None for k, v in diff.items() if k != "status"}
                return dict(run=report["run"], field=page[0], side=side, **expansion, changes=counts,
                            total=len(members), members={iri: members[iri] for iri in keys})
    if term is None:
        raise ValueError("Field absent from this selection")
    matches = [row for row in page if row["fingerprint"] in evidence]
    return dict(run=report["run"], term=term, total=len(matches),
                fields=[dict(**row, evidence=evidence[row["fingerprint"]]) for row in matches[offset:offset + limit]])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--change", choices=["membership", "metadataOrPath", "pinned", "unchanged", "unresolved"])
    parser.add_argument("--key")
    parser.add_argument("--field", type=int)
    parser.add_argument("--term")
    parser.add_argument("--side", choices=["before", "after"], default="after")
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--limit", type=int, default=25)
    print(json.dumps(inspect(**vars(parser.parse_args())), indent=2))
