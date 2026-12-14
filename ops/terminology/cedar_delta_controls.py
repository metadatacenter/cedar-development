#!/usr/bin/env python3
"""Cross-check a mixed comparison with its single-source control and synthetic fixed pins."""
import argparse
import json
from pathlib import Path

from cedar_ontology_delta import membership_blocks, projected_delta
from cedar_research_replay import evaluator, snapshot
from cedar_usage_index import digest, encoded, file_digest


def report(folder):
    data = json.loads((folder / "summary.json").read_bytes())
    if (digest(encoded(data["inputs"]).encode()) != data["comparison"]
            or file_digest(folder / "changes.jsonl") != data["changesDigest"]):
        raise ValueError("Invalid comparison or change stream")
    return data


def compare(reference, mixed):
    for key in ("changesDigest", "delta", "inventoryStatus", "unresolvedJoins"):
        if reference[key] != mixed[key]:
            raise ValueError("Different vocabulary delta or corpus status")
    for key in ("scope", "corpus", "observationId"):
        if reference["inputs"][key] != mixed["inputs"][key]:
            raise ValueError("Different cohort")
    for key in ("before", "after", "observations", "inventory"):
        if reference["inputs"]["sources"][key] != mixed["inputs"]["sources"][key]:
            raise ValueError("Different input generations")
    fields = {f["field"]: f for f in mixed["impact"]["fields"]}
    if len(fields) != len(mixed["impact"]["fields"]):
        raise ValueError("Duplicate field")
    for single in reference["impact"]["fields"]:
        row = fields.get(single["field"], {})
        if row != dict(single, status="complete"):
            raise ValueError("Field or observed effect differs from point lookups")
        counts = mixed["impact"]["definitions"][row["fingerprint"]]["changes"]
        if (counts is None or any(counts[k] != mixed["delta"][k] for k in ("added","removed"))
                or any(counts[k] for k in ("preserved", "alreadyIncluded", "excludedBoth"))):
            raise ValueError("Single-source field must inherit the entire vocabulary delta")
    return len(reference["impact"]["fields"])


def controls(engine, name, old, new, sample):
    """Cover masking and exclusion using real IRIs and fictitious combinations of constraints."""
    floating = dict(acronym=name)
    pinned = [dict(acronym=name, version=dict(id=release)) for release in (old, new)]
    deletes = [dict(action="delete", source=name, type="OntologyClass", termUri=iri) for iri in sample]
    def check(constraints):
        def request(keys):
            return engine(constraints=constraints, before={name: old}, after={name: new},
                          policy="DESCENDANTS", membershipOnly=keys)
        return projected_delta(request, [sample])["changes"]

    base = check(dict(ontologies=[floating]))
    union = check(dict(ontologies=[floating, *pinned]))
    excluded = check(dict(ontologies=[floating], actions=deletes))
    added = list(sample.values()).count("added")
    removed = list(sample.values()).count("removed")
    if (not sample or base is None or union is None or excluded is None
            or base["added"] != added or base["removed"] != removed
            or union["preserved"] != removed or union["alreadyIncluded"] != added
            or excluded["excludedBoth"] != len(sample)):
        raise ValueError("Synthetic controls failed or there are no membership changes to test")
    return dict(floating=base, pinsOnBothReleases=union, deleted=excluded)


def run(reference, mixed, catalog, jar):
    data = report(mixed)
    matches = compare(report(reference), data)
    sources = data["inputs"]["sources"]
    old, new = sources["before"], sources["after"]
    name = old["acronym"]

    def verify():
        if (file_digest(jar) != sources["evaluator"] or new["acronym"] != name
                or any(snapshot(catalog, name, side["version"]) != side for side in (old, new))):
            raise ValueError("Use the original comparison JAR and vocabulary releases")

    verify()
    examples = {}
    with (mixed / "changes.jsonl").open(encoding="utf-8") as stream:
        for page in membership_blocks(stream):
            for iri, direction in page.items():
                examples.setdefault(direction, iri)
            if len(examples) == 2:
                break
    with evaluator(jar, catalog, [name]) as engine:
        results = controls(engine, name, old["version"], new["version"],
                           {iri: direction for direction, iri in examples.items()})
    verify()
    return dict(comparison=data["comparison"], matchedFields=matches, synthetic=results, sample=examples,
                reader=file_digest(Path(__file__)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("reference","mixed","catalog","jar"):
        parser.add_argument("--" + flag, type=Path, required=True)
    print(encoded(run(**vars(parser.parse_args()))))
