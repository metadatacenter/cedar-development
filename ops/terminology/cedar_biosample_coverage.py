#!/usr/bin/env python3
"""Check the epithelial-cell fixture against one exact BioSample demo revision, offline."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path

from cedar_research_replay import evaluator, snapshot
from cedar_usage_index import Snapshot, digest, encoded, file_digest, open_index

LUNG = "http://purl.obolibrary.org/obo/UBERON_0002048"
ROOT = "http://purl.obolibrary.org/obo/CL_0000066"
DEMO = "NCBI BioSample - Human Package 1.0 (Demo)"


def cohort(archive, template):
    counts = Counter()
    records = []
    for entry, body in Snapshot(archive).artifacts(["instance"]):
        if entry.get("template") != template:
            continue
        if digest(body) != entry["sha256"]:
            raise ValueError("Corrupt instance")
        data = json.loads(body)
        counts["records"] += 1
        tissue = data.get("tissue", {}).get("@id")
        cell = data.get("cell_type", {}).get("@id")
        if tissue and cell:
            counts["codedPairs"] += 1
            if data.get("biosample_accession", {}).get("@value"):
                counts["withAccession"] += 1
            if tissue == LUNG:
                records.append([cell])
    counts["lung"] = len(records)
    return counts, records


def check(database, archive, jar, catalog, version):
    with closing(open_index(database)) as db:
        corpus, manifest = db.execute("SELECT id,manifest FROM corpus").fetchone()
        if json.loads(manifest)["archive"] != file_digest(archive):
            raise ValueError("Use the archive that produced the index")
        revisions = dict(db.execute("SELECT key,sha256 FROM artifact_revision WHERE name=? AND kind='template'", (DEMO,)))
    _, index = Snapshot(archive).header()
    frequencies = Counter(row.get("template") for row in index if row["type"] == "instance" and row.get("member"))
    del index
    matches = [key for key in revisions if frequencies[key] == 120012]
    if len(matches) != 1:
        raise ValueError("Cannot establish the original demo revision")
    template = matches[0]
    counts, records = cohort(archive, template)
    if counts["records"] != 120012 or counts["lung"] != 1113:
        raise ValueError("Unable to reconstruct the original cohort")
    release = snapshot(catalog, "CL", version)
    results = {}
    with evaluator(jar, catalog, ["CL"]) as request:
        for case in ("root", "descendants", "both"):
            constraints = ({"classes": [{"source": "CL", "uri": ROOT}]} if case == "root"
                           else {"branches": [{"acronym": "CL", "uri": ROOT}]})
            result = request(constraints=constraints, before={"CL": version}, observations=records,
                             probes=[ROOT], policy="INCLUSIVE" if case == "both" else "DESCENDANTS")["before"]
            if result["status"] != "complete":
                raise ValueError(result["diagnostics"])
            results[case] = dict(terms=len(result["members"]), coverage=result["coverage"],
                                 root=result["checks"][ROOT], diagnostics=result["diagnostics"])
    if snapshot(catalog, "CL", version) != release:
        raise ValueError("Cell Ontology changed during replay")
    return dict(corpus=corpus, templateDigest=revisions[template], release=release, evaluator=file_digest(jar),
                runner=file_digest(Path(__file__)), counts=counts, results=results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("database", "archive", "jar", "catalog"):
        parser.add_argument("--" + key, required=True, type=Path)
    parser.add_argument("--version", required=True)
    print(encoded(check(**vars(parser.parse_args()))))
