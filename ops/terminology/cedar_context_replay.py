#!/usr/bin/env python3
"""Paired, pre-typing frequency baselines over coded observations. Aggregate output only."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
import json
import os
from pathlib import Path
import re
import tempfile

from cedar_observations import DEMO, private
from cedar_research_replay import evaluator, snapshot
from cedar_usage_index import digest, encoded, file_digest, open_index


def paired_records(db, context_field, answer_field):
    """Exactly one coded response on each side in the same instance and parent occurrence."""
    rows = db.execute("SELECT revision,parent FROM coded_field WHERE field IN (?,?)",
                      (context_field, answer_field)).fetchall()
    if len(rows) != 2 or rows[0] != rows[1]:
        raise ValueError("Pair fields must be distinct siblings in one template revision")
    yield from db.execute("""
        SELECT r.record, r.accession_group, a.iri, b.iri
        FROM answer a JOIN answer b ON a.record=b.record AND a.context=b.context
        JOIN record r ON a.record=r.record
        WHERE a.field=? AND b.field=? AND a.status='coded' AND b.status='coded'
        AND a.ordinal=0 AND b.ordinal=0
        AND NOT EXISTS (SELECT 1 FROM answer x WHERE x.record=a.record AND x.field IN (a.field,b.field)
                        AND x.context=a.context AND x.ordinal>0)
        ORDER BY a.record,a.context""", (context_field, answer_field))


def pairs(db, context_field, answer_field):
    for _, group, tissue, cell in paired_records(db, context_field, answer_field):
        yield group, tissue, cell


def demo_pairs(usage, obs):
    """Bind local record and field numbers to one captured BioSample revision."""
    identity, corpus, info, _ = obs.execute("SELECT * FROM metadata").fetchone()
    key, source, summary = usage.execute("SELECT id,manifest,summary FROM corpus").fetchone()
    meta, manifest = json.loads(info), json.loads(source)
    if (key != corpus or key != digest(encoded(manifest).encode()) or meta["corpus"] != corpus
            or meta["scope"] != manifest["scope"] or meta["archive"] != manifest["archive"]
            or meta["inventory"] != json.loads(summary)["logicalDigest"] or digest(encoded(meta).encode()) != identity):
        raise ValueError("Observation generation and inventory differ")
    candidates = [(rev, template, sha) for rev, template, sha in usage.execute(
        "SELECT revision,key,sha256 FROM artifact_revision WHERE kind='template' AND name=?", (DEMO,))
        if obs.execute("SELECT count(*) FROM record WHERE revision=?", (rev,)).fetchone()[0] == 120012]
    if len(candidates) != 1:
        raise ValueError("Cannot establish demo revision")
    revision, template, sha = candidates[0]
    fields = dict(obs.execute("SELECT pointer,field FROM coded_field WHERE revision=?", (revision,)))
    rows = paired_records(obs, fields["/properties/tissue"], fields["/properties/cell_type"])
    return dict(observations=identity, corpus=corpus, archive=meta["archive"], revision=revision,
                template=template, revisionDigest=sha), list(rows)


def ranks(counts):
    return {term: i for i, term in enumerate(sorted(counts, key=lambda t: (-counts[t], t)), 1)}


def assignment(group, folds, seed):
    return int(digest(f"{seed}:{group}".encode()), 16) % folds


def experiment(rows, support=5, folds=5, seed=50):
    if support < 1 or folds < 2:
        raise ValueError("Positive support and at least two folds required")
    assignments = {g: assignment(g, folds, seed) for g, _, _ in rows}
    if len(set(assignments.values())) != folds:
        raise ValueError("Insufficient independent groups for the requested folds")
    scores = {name: Counter() for name in ("global", "tissue", "abstain")}
    paired = Counter()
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
            hits = []
            for method, ranking in (("global", global_ranks), ("tissue", supported.get(tissue, global_ranks)),
                                    ("abstain", supported.get(tissue))):
                if ranking is None:
                    continue
                scores[method]["issued"] += 1
                rank = ranking.get(answer)
                scores[method]["reciprocal"] += 1 / rank if rank else 0
                hits.append(bool(rank and rank <= 3))
                if rank and rank <= 3:
                    scores[method]["hits"] += 1
                    counts[method] += 1
            paired[("both" if hits[1] else "globalOnly") if hits[0] else
                   ("tissueOnly" if hits[1] else "neither")] += 1
            if tissue not in supported and hits[0]:
                counts["fallbackHits"] += 1
        metrics.append(dict(fold=fold, test=len(held), train=sum(train.values()), **counts))
    return dict(n=len(rows), groups=len(assignments), splitDigest=digest(encoded(assignments).encode()),
                folds=metrics, fallback=sum(m.get("fallback", 0) for m in metrics),
                unseen=sum(m.get("unseen", 0) for m in metrics),
                pairedTop3={k: paired[k] for k in ("both", "tissueOnly", "globalOnly", "neither")},
                fallbackHits=sum(m.get("fallbackHits", 0) for m in metrics),
                scores={k: dict(top3=v["hits"]/len(rows), mrr=v["reciprocal"]/len(rows),
                                issued=v["issued"], coverage=v["issued"]/len(rows), hits=v["hits"],
                                top3WhenIssued=v["hits"]/v["issued"] if v["issued"] else None,
                                mrrWhenIssued=v["reciprocal"]/v["issued"] if v["issued"] else None)
                        for k,v in scores.items()})


def grouping(path, identity, database_digest, records):
    """Local record numbers only have meaning in the precise observation generation."""
    raw = path.read_bytes()
    mapping = json.loads(raw)
    if (mapping["observations"] != identity or mapping["database"] != database_digest
            or mapping["unit"] not in ("study", "project", "templateFamily")
            or not isinstance(mapping["groups"], list)):
        raise ValueError("Invalid grouping unit or observation generation")
    groups = {}
    for item in mapping["groups"]:
        if not isinstance(item, list) or len(item) != 2:
            raise ValueError("Expected record number and opaque group digest")
        record, group = item
        if (type(record) is not int or record not in records or record in groups
                or not isinstance(group, str) or not re.fullmatch("[a-f0-9]{64}", group)):
            raise ValueError("Unknown or duplicate record, or invalid group digest")
        groups[record] = group
    return groups, dict(unit=mapping["unit"], digest=digest(raw), mappedRecords=len(groups))


def overlap(rows, reference, folds, seed):
    """Count held cases with another example of the reference group in training."""
    locations = defaultdict(set)
    for row, group in zip(rows, reference, strict=True):
        locations[group].add(assignment(row[0], folds, seed))
    split = {g for g, partitions in locations.items() if len(partitions) > 1}
    return dict(groups=len(locations), splitGroups=len(split), exposedCases=sum(g in split for g in reference))


def compare_splits(eligible, groups, support, folds, seed):
    selected = [row for row in eligible if groups is None or row[0] in groups]
    proxy = [(g, t, a) for _, g, t, a in selected]
    individual = [(str(i), t, a) for i, _, t, a in selected]
    reference = [g if groups is None else groups[i] for i, g, _, _ in selected]
    splits = dict(accession=proxy, record=individual)
    if groups is not None:
        splits["reviewed"] = [(groups[i], t, a) for i, _, t, a in selected]
    results = {}
    for name, rows in splits.items():
        results[name] = dict(**experiment(rows, support, folds, seed),
                             overlap=overlap(rows, reference, folds, seed))
    return results, len(eligible) - len(selected)


def run(database, observations, catalog, cl, uberon, jar, output, group_map=None, support=5, folds=5, seed=50):
    private(output)
    observations = observations.resolve(strict=True)
    database_digest = file_digest(observations)
    groups = details = None
    with closing(open_index(database)) as usage, closing(open_index(observations)) as db:
        cohort, coded = demo_pairs(usage, db)
        if group_map:
            records = {n for n, in db.execute("SELECT record FROM record WHERE revision=?", (cohort["revision"],))}
            groups, details = grouping(group_map, cohort["observations"], database_digest, records)
    inputs = dict(observations=cohort["observations"], corpus=cohort["corpus"],
                  revisionDigest=cohort["revisionDigest"], database=database_digest,
                  source=file_digest(Path(__file__)), evaluator=file_digest(jar), folds=folds, seed=seed, support=support,
                  grouping="accession prefix and numeric block of 1000", reviewed=details,
                  overlapReference=details["unit"] if details else "accession block proxy",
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
    grouped = [row for row in coded if row[1]]
    eligible = [row for row in grouped if row[2] in tissue_ids and row[3] in cell["members"]]
    comparisons, unmapped = compare_splits(eligible, groups, support, folds, seed)
    results = comparisons.pop("reviewed" if groups is not None else "accession")
    if file_digest(observations) != database_digest or file_digest(jar) != inputs["evaluator"]:
        raise ValueError("Observation data or evaluator changed during replay")
    if snapshot(catalog, "CL", cl) != inputs["cl"] or snapshot(catalog, "UBERON", uberon) != inputs["uberon"]:
        raise ValueError("Vocabulary changed during replay")
    report = dict(inputs=inputs, codedPairs=len(coded), grouped=len(grouped), ineligible=len(grouped)-len(eligible),
                  unmappedEligible=unmapped, permittedChoices=len(cell["members"]), results=results,
                  alternativeSplits=comparisons)
    target = output / (digest(encoded(inputs).encode()) + ".json")
    if target.exists():
        if json.loads(target.read_text()) != report:
            raise ValueError("Non-reproducible result")
    else:
        with tempfile.TemporaryDirectory(dir=output) as tmp:
            stage = Path(tmp) / "report.json"
            stage.touch(mode=0o600)
            stage.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
            os.replace(stage, target)
    return dict(report=target.name, coded=len(coded), grouped=len(grouped), **results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("database", "observations", "catalog", "jar", "output"):
        parser.add_argument("--" + key, required=True, type=Path)
    for key in ("cl", "uberon"):
        parser.add_argument("--" + key, required=True)
    parser.add_argument("--group-map", type=Path)
    parser.add_argument("--support", type=int, default=5)
    parser.add_argument("--folds", type=int, default=5)
    parser.add_argument("--seed", type=int, default=50)
    print(encoded(run(**vars(parser.parse_args()))))
