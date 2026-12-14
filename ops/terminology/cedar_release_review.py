#!/usr/bin/env python3
"""Trace unresolved field comparisons and coded defaults through selected local release history."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile

import cedar_research_index as index
from cedar_observations import private
from cedar_research_replay import snapshot
from cedar_usage_index import digest, encoded, file_digest, open_index


def findings(db):
    """Keep field occurrences distinct from definitions and individual failing targets."""
    issues, missing, defaults, unassigned = [], set(), set(), set()
    totals, by_reason = Counter(), Counter()
    for fp, status in db.execute("SELECT fingerprint,difference_status FROM evaluations ORDER BY fingerprint"):
        sides = {side: json.loads(raw) for side, raw in db.execute(
            "SELECT side,metadata_json FROM evaluation_sides WHERE fingerprint=?", (fp,))}
        # Only saved coded defaults were submitted as probes by the bulk replay.
        rejected = {iri for side in sides.values() for iri, check in side["checks"].items()
                    if check["decision"] != "included"}
        if status == "complete" and not rejected:
            continue
        fields = [dict(field=field, status=json.loads(raw).get("status")) for field, raw in db.execute(
            "SELECT field_id,row_json FROM fields WHERE fingerprint=? ORDER BY field_id", (fp,))]
        totals["reviewFields"] += len(fields)
        totals["unresolvedFields"] += len(fields) if status != "complete" else 0
        totals["defaultReviewFields"] += len(fields) if rejected else 0
        defaults.update(rejected)
        reasons = set()
        for side in sides.values():
            targets = {}
            for message in side["diagnostics"]:
                if message.startswith("Missing target: "):
                    iri = message.removeprefix("Missing target: ")
                    missing.add(iri)
                    # The evaluator's diagnostic has no source ordinal. Never attribute a
                    # missing term to *each* route when several routes share the target.
                    routes = [s for s in side["sources"] if s["target"] == iri]
                    targets[iri] = routes
                    reasons.add("missingTarget" if len(routes) == 1 else "ambiguousTarget")
                elif message.startswith("No explicit simulation release for "):
                    unassigned.add(message.removeprefix("No explicit simulation release for "))
                    reasons.add("unassignedRelease")
            side["missingTargetRoutes"] = targets
        if status != "complete" and not reasons:
            reasons.add("otherUnresolved")
        if rejected:
            reasons.add("defaultReview")
        for reason in reasons:
            by_reason[reason] += len(fields)
        issues.append(dict(fingerprint=fp, fields=fields, reasons=sorted(reasons), **sides))
    summary = {k: totals[k] for k in ("reviewFields", "unresolvedFields", "defaultReviewFields")}
    summary.update(definitions=len(issues), fieldsByReason=dict(by_reason),
                   missingIdentifiers=len(missing), defaultIdentifiers=len(defaults))
    return issues, missing, defaults, unassigned, summary


def versions(db, name):
    return [row[0] for row in db.execute("SELECT version_id FROM snapshot WHERE acronym=? ORDER BY version_id",
                                        (name,))]


def probe(catalog, name, version, codes, expected):
    with closing(open_index(catalog)) as db:
        row = db.execute("SELECT file_path FROM snapshot WHERE acronym=? AND version_id=?",
                         (name, version)).fetchone()
    if not row:
        raise ValueError(f"Expected an exact version ID for {name}")
    matches = {}
    path = catalog.parent / row[0]
    before = file_digest(path)
    if expected and not expected.get("unavailable") and expected["sqlite"] != before:
        raise ValueError("Historical release bytes differ from the saved comparison")
    with closing(open_index(path)) as db:
        for iri in sorted(codes):
            row = db.execute("SELECT pref_label,obsolete,replaced_by FROM concept WHERE iri=? COLLATE BINARY",
                             (iri,)).fetchone()
            if row:
                matches[iri] = dict(label=row[0], obsolete=bool(row[1]), replacedBy=row[2])
    release = snapshot(catalog, name, version)
    if before != release["sqlite"]:
        raise ValueError("Release changed during review")
    return release, matches


def review(run, catalog, output, reference=(), history=False):
    private(output)
    catalog = catalog.resolve(strict=True)
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        derived = Path(tmp) / "run.sqlite"
        counts = index.build(run, derived)
        with closing(open_index(derived)) as db:
            report = json.loads(db.execute("SELECT manifest_json FROM run_meta").fetchone()[0])
            issues, missing, defaults, unassigned, summary = findings(db)
        manifest = report["manifest"]
        name = manifest["acronym"]
        recorded = {(s["acronym"], s["version"]): s for s in manifest["snapshots"]}
        references = {tuple(item) for item in reference}
        if len(reference) != len(references):
            raise ValueError("Duplicate reference")
        def selection():
            with closing(open_index(catalog)) as db:
                historical = {(name, v) for v in versions(db, name)} if history else set()
                companions = {k: versions(db, k) for k in sorted(unassigned)}
            if history and not historical:
                raise ValueError("No catalogued history for the selected vocabulary")
            return historical, companions

        historical, companions = selection()
        if not historical and not references:
            raise ValueError("Select --history or at least one --reference")
        codes = missing | defaults
        hits = {iri: [] for iri in sorted(codes)}
        sources = []
        for key in sorted(historical | references):
            release, matches = probe(catalog, *key, codes, recorded.get(key))
            for iri, match in matches.items():
                hits[iri].append(dict(release=len(sources), **match))
            sources.append(dict(**release, history=key in historical, reference=key in references))
        if selection() != (historical, companions):
            raise ValueError("Catalog selection changed during review")
        # A hit in an alternative source is a lead for review only. The original verdict stands.
        def buckets(identifiers):
            values = Counter()
            for iri in identifiers:
                keys = [sources[item["release"]] for item in hits[iri]]
                if any(r["history"] for r in keys):
                    values["inHistory"] += 1
                elif keys:
                    values["referenceOnly"] += 1
                else:
                    values["noSelectedMatch"] += 1
            return dict(values)
        coverage = Counter()
        for issue in issues:
            targets = {iri for side in ("before", "after") for iri in issue[side]["missingTargetRoutes"]}
            if targets:
                matched = sum(bool(hits[iri]) for iri in targets)
                coverage["all" if matched == len(targets) else "some" if matched else "none"] += len(issue["fields"])
        summary.update(fields=counts["fields"], missingMatches=buckets(missing), defaultMatches=buckets(defaults),
                       missingTargetFieldsByExactMatch=dict(coverage),
                       historyReleases=len(historical), unassignedReleases={k: len(v) for k, v in companions.items()})
        inputs = dict(run=counts["run"], results=report["results"], corpus=manifest["corpus"],
                      policy=manifest["policy"], acronym=name, releases=sources, catalogOptions=companions,
                      reader=file_digest(Path(__file__)), indexer=file_digest(Path(index.__file__)))
        key = digest(encoded(inputs).encode())
        stage = Path(tmp) / "review.json"
        stage.touch(mode=0o600)
        stage.write_text(encoded(dict(inputs=inputs, summary=summary, issues=issues, exactMatches=hits)) + "\n",
                         encoding="utf-8")
        target = output / (key + ".json")
        if target.exists() and file_digest(stage) != file_digest(target):
            raise ValueError("Review differs for the same inputs")
        os.replace(stage, target)
    return dict(review=key, **summary)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for key in ("run", "catalog", "output"):
        cli.add_argument("--" + key, required=True, type=Path)
    cli.add_argument("--history", action="store_true", help="Scan catalogued releases of the changed vocabulary")
    cli.add_argument("--reference", action="append", nargs=2, default=[], metavar=("ACRONYM", "VERSION"))
    try:
        print(encoded(review(**vars(cli.parse_args()))))
    except (ValueError, OSError, sqlite3.Error) as error:
        cli.error(str(error))
