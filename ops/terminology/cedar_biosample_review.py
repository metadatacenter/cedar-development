#!/usr/bin/env python3
"""Private review of lung cell-type IRIs missing from a pinned Cell Ontology snapshot."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path

from cedar_biosample_coverage import LUNG, ROOT
import cedar_context_replay as context
from cedar_research_replay import evaluator, snapshot
from cedar_usage_index import Snapshot, digest, encoded, file_digest, open_index


def concepts(catalog, name, version, codes):
    with closing(open_index(catalog)) as db:
        path, = db.execute("SELECT file_path FROM snapshot WHERE acronym=? AND version_id=?",
                           (name,version)).fetchone()
    found = {}
    with closing(open_index(catalog.parent / path)) as db:
        for code in codes:
            row = db.execute("SELECT id,pref_label,obsolete,replaced_by FROM concept WHERE iri=?", (code,)).fetchone()
            if row:
                labels = {label.casefold().strip() for label, in
                          db.execute("SELECT value FROM label WHERE concept_id=?", (row[0],))}
                if row[1]:
                    labels.add(row[1].casefold().strip())
                found[code] = dict(acronym=name, version=version, label=row[1], obsolete=bool(row[2]),
                                   replacedBy=row[3], labels=labels)
    return found


def label_status(item, matches):
    """Compare locally. Never record the instance's text in the review table."""
    label = item.get("rdfs:label") or item.get("skos:prefLabel")
    if not isinstance(label, str) or not label.strip():
        return "noRecordedLabel"
    if not matches:
        return "noSource"
    return "matchesLabel" if any(label.casefold().strip() in m["labels"] for m in matches) else "differentLabel"


def original_labels(archive, template, unknown, matches):
    counts = {iri: Counter() for iri in unknown}
    for entry, raw in Snapshot(archive).artifacts(["instance"]):
        if entry.get("template") != template:
            continue
        if digest(raw) != entry["sha256"]:
            raise ValueError("Corrupt archive member")
        data = json.loads(raw)
        tissue, cell = data.get("tissue"), data.get("cell_type")
        if isinstance(tissue, dict) and tissue.get("@id") == LUNG and isinstance(cell, dict):
            iri = cell.get("@id")
            if iri in counts:
                counts[iri][label_status(cell, matches[iri])] += 1
    if {k: sum(v.values()) for k,v in counts.items()} != unknown:
        raise ValueError("Archived labels and observation inventory differ")
    return counts


def approved(plan, selection, unknown, active):
    if plan["selection"] != selection:
        raise ValueError("Review belongs to a different cohort or release")
    if not isinstance(plan["decisions"], list):
        raise ValueError("Expected a reviewed decision list")
    links = {}
    for item in plan["decisions"]:
        source, target = item["original"], item["target"]
        if (source not in unknown or source in links or target not in active or active[target]["obsolete"]
                or item.get("decision") != "equivalent" or not isinstance(item.get("evidence"),str)
                or not item["evidence"].strip()):
            raise ValueError("Require a unique reviewed equivalence to a resolving, active CL member")
        links[source] = target
    return links


def coverage(counts, known, descendants, links):
    stats = {name: Counter(included=0, excluded=0, unresolved=0) for name in ("root", "descendants", "both")}
    for source, n in counts.items():
        code = links.get(source, source)
        for name, test in (("root", code == ROOT), ("descendants", code in descendants),
                           ("both", code in descendants or code == ROOT)):
            status = "unresolved" if code not in known else "included" if test else "excluded"
            stats[name][status] += n
    return stats


def review(database, observations, archive, catalog, jar, cl, fixed, decisions=None):
    observations = observations.resolve(strict=True)
    obs_digest = file_digest(observations)
    with closing(open_index(database)) as usage, closing(open_index(observations)) as obs:
        cohort, rows = context.demo_pairs(usage, obs)
        if file_digest(archive) != cohort["archive"]:
            raise ValueError("Use a matched inventory, observation index and archive")
        counts = Counter(cell for _,_,tissue,cell in rows if tissue == LUNG)
    if sum(counts.values()) != 1113:
        raise ValueError("Unexpected fixture cohort")
    versions = {"CL": cl, **dict(fixed)}
    if len(versions) != len(fixed) + 1:
        raise ValueError("Duplicate source release")
    releases = {k: snapshot(catalog,k,v) for k,v in sorted(versions.items())}
    jar_id = file_digest(jar)
    with evaluator(jar, catalog, ["CL"]) as request:
        expansion = request(constraints={"branches":[{"acronym":"CL","uri":ROOT}]},
                            before={"CL":cl},policy="DESCENDANTS")["before"]
        if decisions:
            cells = request(constraints={"branches":[{"acronym":"CL","uri":"http://purl.obolibrary.org/obo/CL_0000000"}]},
                            before={"CL":cl}, policy="INCLUSIVE")["before"]
            if cells["status"] != "complete":
                raise ValueError("Cannot verify target cell types")
    if expansion["status"] != "complete":
        raise ValueError("Cannot compare an incomplete branch")
    known = concepts(catalog, "CL", cl, counts)
    unknown = {k:v for k,v in counts.items() if k not in known}
    matches = {k:[] for k in unknown}
    for name,version in sorted(fixed):
        for iri,match in concepts(catalog,name,version,unknown).items():
            matches[iri].append(match)
    labels = original_labels(archive, cohort["template"], unknown, matches)
    selection = dict(corpus=cohort["corpus"], observations=cohort["observations"],
                     database=obs_digest, templateDigest=cohort["revisionDigest"], cl=cl,
                     snapshots={k:v["sqlite"] for k,v in releases.items()}, root=ROOT, tissue=LUNG)
    links, mapped, review_digest = {}, None, None
    if decisions:
        raw = decisions.read_bytes()
        review_digest = digest(raw)
        plan = json.loads(raw)
        target_ids = {d["target"] for d in plan["decisions"]}
        if not target_ids.issubset(cells["members"]):
            raise ValueError("Target outside the selected CL cell branch")
        targets = concepts(catalog,"CL",cl,target_ids)
        links = approved(plan,selection,unknown,targets)
        mapped = coverage(counts,known.keys() | targets.keys(),expansion["members"],links)
    if (file_digest(archive) != cohort["archive"] or file_digest(observations) != obs_digest or file_digest(jar) != jar_id
            or any(snapshot(catalog,k,v) != releases[k] for k,v in versions.items())):
        raise ValueError("Inputs changed during review")
    items = []
    for iri in sorted(unknown, key=lambda k: (-counts[k],k)):
        sources = [{k:v for k,v in item.items() if k != "labels"} for item in matches[iri]]
        items.append(dict(original=iri,records=counts[iri],sources=sources,recordedLabels=labels[iri],
                          reviewedTarget=links.get(iri)))
    return dict(selection=selection, releases=releases, evaluator=jar_id, reader=file_digest(Path(__file__)),
                cohortReader=file_digest(Path(context.__file__)),
                exact=coverage(counts,known,expansion["members"],{}), mapped=mapped, reviewDigest=review_digest,
                mappedRecords=sum(counts[k] for k in links), unresolvedIdentifiers=items)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("database","observations","archive","catalog","jar","decisions"):
        parser.add_argument("--"+name,type=Path,required=name != "decisions")
    parser.add_argument("--cl",required=True)
    parser.add_argument("--fixed",nargs=2,action="append",default=[],metavar=("ACRONYM","VERSION"))
    print(encoded(review(**vars(parser.parse_args()))))
