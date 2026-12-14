#!/usr/bin/env python3
"""Replay a release change over a private usage index. No writes to the source catalog or artifacts."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile

from cedar_usage_index import digest, encoded, file_digest, open_index

MAIN = "org.metadatacenter.terms.research.ResearchReplay"


def snapshot(catalog, acronym, version):
    with closing(open_index(catalog)) as db:
        row = db.execute("""SELECT version_id,file_path,file_hash,submission_id,released_at
                            FROM snapshot WHERE acronym=? AND version_id=?""", (acronym, version)).fetchone()
    if not row:
        raise ValueError(f"Expected an exact version ID for {acronym}")
    return dict(acronym=acronym, version=row[0], sqlite=file_digest(catalog.parent / row[1]),
                source=row[2], submission=row[3], released=row[4])


@contextmanager
def evaluator(jar, catalog, allowed):
    with subprocess.Popen(["java", "-cp", str(jar), MAIN, str(catalog), *sorted(allowed)],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8") as worker:
        def request(**payload):
            worker.stdin.write(encoded(payload) + "\n")
            worker.stdin.flush()
            response = worker.stdout.readline()
            if not response:
                raise RuntimeError("Research evaluator stopped before returning a result")
            return json.loads(response)
        try:
            yield request
        finally:
            worker.stdin.close()
        if worker.wait():
            raise RuntimeError("Research evaluator failed")


def occurrences(db, acronym, kind):
    db.row_factory = sqlite3.Row
    return db.execute("""
        SELECT r.key,r.status,r.sha256,f.field,f.pointer,f.name,f.fingerprint,f.constraints_json,
            EXISTS (SELECT 1 FROM constraint_source p WHERE p.field=f.field AND p.acronym=?
                    AND p.binding!='declared') floating
        FROM field_occurrence f JOIN artifact_revision r USING(revision)
        WHERE r.kind=? AND f.field IN (SELECT field FROM constraint_source WHERE acronym=?)
        ORDER BY f.fingerprint,r.key,f.pointer
    """, (acronym, kind, acronym))


def classification(result, floating):
    diff = result["difference"]
    if diff["status"] != "complete":
        return "unresolved"
    if not floating:
        return "pinned"
    if diff["added"] or diff["removed"]:
        return "membership"
    if diff["labelsChanged"] or diff["pathsChanged"] or diff["metadataChanged"]:
        return "metadataOrPath"
    return "unchanged"


def replay(db, directory, manifest, engine):
    totals = Counter()
    artifacts = defaultdict(set)
    defaults = Counter()
    diagnostics = {side: Counter() for side in ("before", "after")}
    changed_terms = {key: Counter() for key in ("added", "removed")}
    definitions = 0
    upgrades = 0
    previous = None
    with (directory / "fields.jsonl").open("w") as fields, (directory / "evaluations.jsonl").open("w") as evaluations:
        for record in occurrences(db, manifest["acronym"], manifest["kind"]):
            row = dict(record)
            raw = row.pop("constraints_json")
            if previous != row["fingerprint"]:
                previous = row["fingerprint"]
                definition = json.loads(raw)
                default = definition.get("defaultValue")
                iri = default.get("termUri") if isinstance(default, dict) else None
                simulation = {}
                if manifest.get("upgradePinsFor"):
                    simulation["upgradePinsFor"] = manifest["upgradePinsFor"]
                result = engine(constraints=definition, before=manifest["before"], after=manifest["after"],
                                policy=manifest["policy"], probes=[iri] if isinstance(iri, str) and iri else [],
                                **simulation)
                upgraded = False
                if simulation:
                    name = manifest["acronym"]
                    upgraded = any(s["acronym"] == name and s["declared"] == manifest["before"][name]
                                   and s["resolved"] == manifest["after"][name] for s in result["after"]["sources"])
                evaluations.write(encoded(dict(fingerprint=previous, **result)) + "\n")
                definitions += 1
                outcome = "none" if default is None else "unresolved"
                if isinstance(iri, str) and iri:
                    outcome = " -> ".join(result[side]["checks"][iri]["decision"] for side in ("before", "after"))
            upgrades += int(upgraded)
            change = classification(result, row["floating"] or upgraded)
            for side, counts in diagnostics.items():
                counts.update({msg.split(":", 1)[0] for msg in result[side].get("diagnostics", [])})
            if change == "membership":
                for key, counts in changed_terms.items():
                    counts.update(result["difference"][key])
            totals[change] += 1
            defaults[outcome] += 1
            artifacts[change].add(row["key"])
            fields.write(encoded(dict(**row, change=change, default=outcome)) + "\n")
    if not definitions:
        raise ValueError("No matching fields in this corpus and artifact kind")
    return dict(definitions=definitions, fields=sum(totals.values()), byChange=dict(totals), simulatedPinFields=upgrades,
                distinctArtifacts=len(set.union(*artifacts.values())),
                artifactsByChange={k: len(v) for k, v in artifacts.items()}, defaults=dict(defaults),
                fieldDiagnostics={k: dict(v) for k, v in diagnostics.items()},
                distinctChangedTerms={k: len(v) for k, v in changed_terms.items()}, observations="not measured")


def run(database, catalog, jar, output, acronym, baseline, candidate, policy, kind, fixed, upgrade_baseline_pins=False):
    output.mkdir(parents=True, exist_ok=True, mode=0o700)
    if output.stat().st_mode & 0o077 or output.stat().st_uid != os.getuid():
        raise ValueError("Use an owner-only run directory")
    before = dict(fixed)
    if len(before) != len(fixed):
        raise ValueError("Duplicate fixed release")
    if acronym in before:
        raise ValueError("Changed vocabulary also specified as fixed")
    before[acronym] = baseline
    after = {**before, acronym: candidate}
    with closing(open_index(database)) as db, tempfile.TemporaryDirectory(dir=output) as tmp:
        corpus, info, summary = db.execute("SELECT id,manifest,summary FROM corpus").fetchone()
        # Retain provenance for declared pins, including any explicitly simulated upgrade.
        releases = set(before.items()) | set(after.items())
        # A pinned companion needs no floating assignment. Only include pins from
        # fields in this replay, never from unrelated revisions or artifact kinds.
        releases.update(db.execute("""SELECT DISTINCT acronym,version FROM usage
          WHERE artifact_kind=? AND binding='declared' AND acronym IS NOT NULL
          AND field IN (SELECT field FROM constraint_source WHERE acronym=?)""", (kind, acronym)))
        def identities():
            rows = []
            for name, version in sorted(releases):
                try:
                    rows.append(snapshot(catalog, name, version))
                except (ValueError, FileNotFoundError):
                    if (name, version) in before.items() or (name, version) in after.items():
                        raise
                    rows.append(dict(acronym=name, version=version, unavailable=True))
            return rows
        manifest = dict(corpus=corpus, input=json.loads(info), inventory=json.loads(summary),
                        acronym=acronym, kind=kind, before=before, after=after, policy=policy,
                        snapshots=identities(), evaluator=file_digest(jar), runner=file_digest(Path(__file__)),
                        scenario="simulate unpinned and floating sources, preserve declared releases")
        if upgrade_baseline_pins:
            if baseline == candidate:
                raise ValueError("Pin simulation requires distinct releases")
            manifest.update(upgradePinsFor=acronym,
                            scenario="simulate floating sources and upgrade exact baseline pins for the changed vocabulary")
        run_id = digest(encoded(manifest).encode())
        stage = Path(tmp)
        with evaluator(jar, catalog, {name for name, _ in releases}) as engine:
            stats = replay(db, stage, manifest, engine)
        stats["complete"] = (manifest["inventory"]["status"] == "complete"
                             and not stats["byChange"].get("unresolved"))
        if identities() != manifest["snapshots"] or file_digest(jar) != manifest["evaluator"]:
            raise ValueError("Inputs changed during replay")
        hashes = {p.name: file_digest(p) for p in stage.glob("*.jsonl")}
        report = dict(run=run_id, manifest=manifest, results=hashes, summary=stats)
        (stage / "manifest.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
        target = output / run_id
        if target.exists():
            if (json.loads((target / "manifest.json").read_text()) != report
                    or any(file_digest(target / k) != v for k, v in hashes.items())):
                raise ValueError("Inconsistent result for identical inputs")
        else:
            os.replace(stage, target)
    return dict(run=run_id, **stats)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("database", "catalog", "jar", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    for key in ("acronym", "baseline", "candidate"):
        parser.add_argument("--" + key, required=True)
    parser.add_argument("--policy", choices=["DESCENDANTS", "INCLUSIVE"], required=True)
    parser.add_argument("--kind", choices=["template", "element", "field"], default="template")
    parser.add_argument("--fixed", nargs=2, action="append", default=[], metavar=("ACRONYM", "VERSION"))
    parser.add_argument("--upgrade-baseline-pins", action="store_true",
                        help="Also simulate moving exact baseline pins of the selected vocabulary to the candidate")
    print(encoded(run(**vars(parser.parse_args()))))


if __name__ == "__main__":
    main()
