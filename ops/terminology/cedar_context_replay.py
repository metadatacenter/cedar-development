#!/usr/bin/env python3
"""Paired, pre-typing frequency baselines over coded observations. Aggregate output only."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
import json
from pathlib import Path

from cedar_observations import DEMO, private
from cedar_research_replay import evaluator, snapshot
from cedar_usage_index import digest, encoded, file_digest, open_index


def pairs(db, context_field, answer_field):
    """Exactly one coded response on each side in the same instance and parent occurrence."""
    rows = db.execute("SELECT revision,parent FROM coded_field WHERE field IN (?,?)",
                      (context_field, answer_field)).fetchall()
    if len(rows) != 2 or rows[0] != rows[1]:
        raise ValueError("Pair fields must be distinct siblings in one template revision")
    yield from db.execute("""
        SELECT r.accession_group, a.iri, b.iri
        FROM answer a JOIN answer b ON a.record=b.record AND a.context=b.context
        JOIN record r ON a.record=r.record
        WHERE a.field=? AND b.field=? AND a.status='coded' AND b.status='coded'
        AND a.ordinal=0 AND b.ordinal=0
        AND NOT EXISTS (SELECT 1 FROM answer x WHERE x.record=a.record AND x.field IN (a.field,b.field)
                        AND x.context=a.context AND x.ordinal>0)
        ORDER BY a.record,a.context""", (context_field, answer_field))


def ranks(counts):
    return {term: i for i, term in enumerate(sorted(counts, key=lambda t: (-counts[t], t)), 1)}


def experiment(rows, support=5, folds=5, seed=50):
    if support < 1 or folds < 2:
        raise ValueError("Positive support and at least two folds required")
    assignments = {g: int(digest(f"{seed}:{g}".encode()), 16) % folds for g, _, _ in rows}
    if len(set(assignments.values())) != folds:
        raise ValueError("Insufficient independent groups for the requested folds")
    scores = {name: Counter() for name in ("global", "tissue")}
    metrics = []
    for fold in range(folds):
        train = Counter()
        conditional = defaultdict(Counter)
        held = []
        for group, tissue, answer in rows:
            if assignments[group] == fold:
                held.append((tissue, answer))
            else:
                train[answer] += 1
                conditional[tissue][answer] += 1
        global_ranks = ranks(train)
        supported = {t: ranks(terms) for t, terms in conditional.items() if sum(terms.values()) >= support}
        counts = Counter()
        for tissue, answer in held:
            if tissue not in supported:
                counts["fallback"] += 1
            if answer not in train:
                counts["unseen"] += 1
            for method, ranking in (("global", global_ranks), ("tissue", supported.get(tissue, global_ranks))):
                rank = ranking.get(answer)
                scores[method]["reciprocal"] += 1 / rank if rank else 0
                if rank and rank <= 3:
                    scores[method]["hits"] += 1
                    counts[method] += 1
        metrics.append(dict(fold=fold, test=len(held), train=sum(train.values()), **counts))
    return dict(n=len(rows), groups=len(assignments), splitDigest=digest(encoded(assignments).encode()),
                folds=metrics, fallback=sum(m.get("fallback", 0) for m in metrics),
                unseen=sum(m.get("unseen", 0) for m in metrics),
                scores={k: dict(top3=v["hits"]/len(rows), mrr=v["reciprocal"]/len(rows))
                        for k,v in scores.items()})


def run(database, observations, catalog, cl, uberon, jar, output):
    private(output)
    observations = observations.resolve(strict=True)
    with closing(open_index(database)) as usage, closing(open_index(observations)) as db:
        identity, corpus, info, _ = db.execute("SELECT * FROM metadata").fetchone()
        if usage.execute("SELECT id FROM corpus").fetchone()[0] != corpus:
            raise ValueError("Observations and field inventory must share the same corpus")
        candidates = [(rev, sha) for rev,sha in usage.execute(
            "SELECT revision,sha256 FROM artifact_revision WHERE kind='template' AND name=?", (DEMO,))
            if db.execute("SELECT count(*) FROM record WHERE revision=?", (rev,)).fetchone()[0] == 120012]
        if len(candidates) != 1:
            raise ValueError("Cannot establish demo revision")
        revision, sha = candidates[0]
        fields = dict(db.execute("SELECT pointer,field FROM coded_field WHERE revision=?", (revision,)))
        coded = list(pairs(db, fields["/properties/tissue"], fields["/properties/cell_type"]))
    inputs = dict(observations=identity, corpus=corpus, revisionDigest=sha, database=file_digest(observations),
                  source=file_digest(Path(__file__)), evaluator=file_digest(jar), folds=5, seed=50, support=5,
                  grouping="accession prefix and numeric block of 1000 (proxy, not a study)",
                  fallback="global frequency for tissues below training support", ties="exact IRI ascending",
                  eligibility="UBERON identifier present and CL cell descendants only (research subset)",
                  cl=snapshot(catalog, "CL", cl), uberon=snapshot(catalog, "UBERON", uberon))
    with evaluator(jar, catalog, ["CL"]) as request:
        cell = request(constraints={"branches":[{"acronym":"CL","uri":"http://purl.obolibrary.org/obo/CL_0000000"}]},
                       before={"CL": cl}, policy="DESCENDANTS")["before"]
        if cell["status"] != "complete":
            raise ValueError("Incomplete Cell Ontology expansion")
    with closing(open_index(catalog)) as cat:
        file = cat.execute("SELECT file_path FROM snapshot WHERE acronym='UBERON' AND version_id=?", (uberon,)).fetchone()[0]
    with closing(open_index(catalog.parent / file)) as tissue:
        tissue_ids = {row[0] for row in tissue.execute("SELECT iri FROM concept")}
    grouped = [row for row in coded if row[0]]
    eligible = [row for row in grouped if row[1] in tissue_ids and row[2] in cell["members"]]
    results = experiment(eligible, inputs["support"], inputs["folds"], inputs["seed"])
    if snapshot(catalog, "CL", cl) != inputs["cl"] or snapshot(catalog, "UBERON", uberon) != inputs["uberon"]:
        raise ValueError("Vocabulary changed during replay")
    report = dict(inputs=inputs, codedPairs=len(coded), grouped=len(grouped), ineligible=len(grouped)-len(eligible),
                  permittedChoices=len(cell["members"]), results=results)
    target = output / (digest(encoded(inputs).encode()) + ".json")
    if target.exists():
        if json.loads(target.read_text()) != report:
            raise ValueError("Non-reproducible result")
    else:
        with target.open("x") as stream:
            json.dump(report, stream, indent=2, sort_keys=True)
    return dict(report=target.name, coded=len(coded), grouped=len(grouped), **results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("database", "observations", "catalog", "jar", "output"):
        parser.add_argument("--" + key, required=True, type=Path)
    for key in ("cl", "uberon"):
        parser.add_argument("--" + key, required=True)
    print(encoded(run(**vars(parser.parse_args()))))
