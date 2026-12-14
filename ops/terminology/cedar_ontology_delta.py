#!/usr/bin/env python3
"""Stream a vocabulary comparison and measure the effect on single or mixed whole-ontology fields."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from itertools import chain, islice
import json
import os
from pathlib import Path
import tempfile

import cedar_observations as obs
from cedar_research_replay import evaluator, snapshot
from cedar_usage_index import binding, digest, encoded, file_digest, open_index


def merge(left, right, output):
    """Merge two IRI-ordered snapshot cursors. Keep at most one concept from each side."""
    counts = Counter(added=0, removed=0, shared=0, labelsChanged=0, metadataChanged=0)
    a, b = next(left, None), next(right, None)
    while a or b:
        if b is None or (a is not None and a[0] < b[0]):
            old, new, status = a, None, "removed"
            a = next(left, None)
        elif a is None or b[0] < a[0]:
            old, new, status = None, b, "added"
            b = next(right, None)
        else:
            old, new, status = a, b, "shared"
            a, b = next(left, None), next(right, None)
            counts["labelsChanged"] += int(old[1] != new[1])
            counts["metadataChanged"] += int(old[2:] != new[2:])
        counts[status] += 1
        if old != new:
            def state(row):
                return None if not row else dict(label=row[1], obsolete=bool(row[2]), replacedBy=row[3])
            output.write(encoded(dict(iri=(old or new)[0], membership=status,
                                      before=state(old), after=state(new))) + "\n")
    return dict(counts, before=counts["shared"]+counts["removed"], after=counts["shared"]+counts["added"])


def selected(definition, acronym):
    """A release-wide delta is insufficient for a union, an action or a pinned release."""
    sources = definition.get("ontologies")
    if not isinstance(sources, list) or len(sources) != 1 or not isinstance(sources[0],dict):
        return "multipleOrMalformed"
    if any(definition.get(k) not in (None, []) for k in ("classes","branches","valueSets","actions","literals")):
        return "unionOrActions"
    source = sources[0]
    if (source.get("acronym") != acronym or source.get("iri") is not None
            or str(source.get("sourceSystem") or "").lower() not in ("", "bioportal")):
        return "identityNeedsReview"
    _, mode = binding(source)
    return "eligible" if mode in ("unpinned","floating") else mode


class Identifiers:
    """Exact point checks against the catalogued release without a materialized member set."""
    def __init__(self, db):
        self.db = db

    def __contains__(self, iri):
        return self.db.execute("SELECT 1 FROM concept WHERE iri=?",(iri,)).fetchone() is not None


def impact(usage, observed, acronym, left, right):
    counts, values = Counter(), Counter()
    affected = set()
    fields = []
    evaluation = dict(before=dict(status="complete",members=Identifiers(left)),
                      after=dict(status="complete",members=Identifiers(right)))
    for field, fingerprint, raw in usage.execute("""
         SELECT f.field,f.fingerprint,f.constraints_json FROM field_occurrence f
         JOIN artifact_revision r USING(revision) WHERE r.kind='template' AND f.field IN
          (SELECT field FROM constraint_source WHERE kind='ontology' AND acronym=?)
         ORDER BY f.field""",(acronym,)):
        definition = json.loads(raw)
        status = selected(definition, acronym)
        counts[status] += 1
        if status != "eligible":
            continue
        if observed.execute("SELECT fingerprint FROM coded_field WHERE field=?", (field,)).fetchone() != (fingerprint,):
            raise ValueError("Observation field fingerprint mismatch")
        data, lost = obs.field_effects(observed, field, evaluation)
        default = definition.get("defaultValue")
        iri = default.get("termUri") if isinstance(default,dict) else None
        verdict = "none" if default is None else "unresolved"
        if isinstance(iri, str) and iri:
            verdict = " -> ".join("included" if iri in evaluation[side]["members"] else "excluded"
                                  for side in ("before","after"))
        fields.append(dict(field=field, fingerprint=fingerprint, default=verdict, **data))
        values.update(data["values"])
        affected.update(lost)
    return dict(dependencies=sum(counts.values()), selection=dict(counts), values=dict(values), fields=fields,
                fieldsWithRecords=sum(bool(f["observedRecords"]) for f in fields), losingRecords=len(affected))


def floating_whole(definition, acronym):
    """The changed release contributes every IRI, so only its additions/removals can change union membership."""
    if definition.get("literals") not in (None, []):
        return False
    entries = definition.get("ontologies")
    return isinstance(entries, list) and any(
        isinstance(s, dict) and s.get("acronym") == acronym and binding(s)[1] in ("floating", "unpinned")
        for s in entries)


def membership_blocks(stream, size=512):
    page = {}
    for change in map(json.loads, stream):
        if change["membership"] == "shared":
            continue
        page[change["iri"]] = change["membership"]
        if len(page) == size:
            yield page
            page = {}
    if page:
        yield page


def projected_delta(request, blocks):
    """Check the original field and its actions on both sides. Never infer absence from missing sources."""
    counts = Counter(added=0, removed=0, preserved=0, alreadyIncluded=0, excludedBoth=0)
    examples = {}
    diagnostics = set()
    # Check bindings and target existence even when the vocabulary has no membership changes.
    for block in chain([{}], blocks):
        page = request(list(block))
        for side in ("before", "after"):
            diagnostics.update(page[side]["diagnostics"])
        if any(page[side]["status"] != "complete" for side in ("before", "after")):
            return dict(status="unresolved", changes=None, diagnostics=sorted(diagnostics))
        before, after = (set(page[side]["included"]) for side in ("before", "after"))
        if (before | after) - block.keys():
            raise ValueError("Unexpected identifier in membership batch")
        for iri, direction in block.items():
            if iri in before and iri in after:
                effect = "preserved" if direction == "removed" else "alreadyIncluded"
            elif iri not in before and iri not in after:
                effect = "excludedBoth"
            else:
                effect = "added" if iri in after else "removed"
                if effect != direction:
                    raise ValueError("Membership transition contradicts source delta")
            counts[effect] += 1
            if effect != direction and len(examples.setdefault(effect, [])) < 8:
                examples[effect].append(iri)
    return dict(status="complete", changes=dict(counts), diagnostics=sorted(diagnostics), examples=examples)


def observed_projection(request, observed, field, definition, status):
    """Check observed keys and the default, including unchanged terms outside the release delta."""
    default = definition.get("defaultValue")
    iri = default.get("termUri") if isinstance(default, dict) else None
    verdict = "none" if default is None else "unresolved"
    sides = ("before", "after")
    evaluation = {side: dict(status=status, members=set()) for side in sides}
    if status == "complete":
        query = "SELECT DISTINCT iri FROM answer WHERE field=? AND status='coded' ORDER BY iri"
        keys = (row[0] for row in observed.execute(query, (field,)))
        if isinstance(iri, str) and iri.strip():
            keys = chain([iri], keys)
        while batch := list(islice(keys, 512)):
            result = request(batch)
            for side in sides:
                if result[side]["status"] != "complete" or not set(result[side]["included"]).issubset(batch):
                    raise ValueError("Inconsistent observation projection")
                evaluation[side]["members"].update(result[side]["included"])
        if isinstance(iri, str) and iri.strip():
            verdict = " -> ".join("included" if iri in evaluation[s]["members"] else "excluded" for s in sides)
    data, lost = obs.field_effects(observed, field, evaluation)
    if status != "complete":
        data.update(losingRecords=None, lostIdentifiers=None)
    return dict(default=verdict, **data), lost


def mixed_impact(usage, observed, acronym, changes, engine, before, after, policy):
    definitions, fields = {}, []
    counts, values, affected = Counter(), Counter(), set()
    for field, fingerprint, raw in usage.execute("""
         SELECT f.field,f.fingerprint,f.constraints_json FROM field_occurrence f
         JOIN artifact_revision r USING(revision) WHERE r.kind='template' AND f.field IN
          (SELECT field FROM constraint_source WHERE kind='ontology' AND acronym=?)
         ORDER BY f.fingerprint, f.field""", (acronym,)):
        definition = json.loads(raw)
        if not floating_whole(definition, acronym):
            counts["outsideScenario"] += 1
            continue
        if observed.execute("SELECT fingerprint FROM coded_field WHERE field=?", (field,)).fetchone() != (fingerprint,):
            raise ValueError("Observation field fingerprint mismatch")

        def request(keys):
            return engine(constraints=definition, before=before, after=after, policy=policy, membershipOnly=keys)

        if fingerprint not in definitions:
            with changes.open(encoding="utf-8") as stream:
                definitions[fingerprint] = projected_delta(request, membership_blocks(stream))
        status = definitions[fingerprint]["status"]
        data, lost = observed_projection(request, observed, field, definition, status)
        counts[status] += 1
        values.update(data["values"])
        affected.update(lost)
        fields.append(dict(field=field, fingerprint=fingerprint, status=status, **data))
    return dict(dependencies=sum(counts.values()), selection=dict(counts), definitions=definitions,
                values=dict(values), fields=fields, confirmedLosingRecords=len(affected),
                losingRecords=None if values["unresolved"] else len(affected),
                fieldsWithRecords=sum(bool(f["observedRecords"]) for f in fields))


def run(catalog, database, observations, output, acronym, baseline, candidate,
        mixed_jar=None, fixed=(), policy="DESCENDANTS"):
    obs.private(output)
    database, observations = database.resolve(strict=True), observations.resolve(strict=True)
    before = dict(fixed)
    if len(before) != len(fixed) or acronym in before or ((fixed or policy != "DESCENDANTS") and not mixed_jar):
        raise ValueError("Give each fixed companion once with --mixed-jar and omit the changing vocabulary")
    releases = set(before.items())
    before[acronym] = baseline
    after = {**before, acronym: candidate}
    if mixed_jar:
        with closing(open_index(database)) as db:
            releases.update(db.execute("""SELECT DISTINCT acronym,version FROM usage
                WHERE artifact_kind='template' AND binding='declared' AND acronym IS NOT NULL AND field IN
                (SELECT field FROM usage WHERE kind='ontology' AND acronym=?)""", (acronym,)))

    def identities():
        sources = dict(before=snapshot(catalog, acronym, baseline), after=snapshot(catalog, acronym, candidate),
                       observations=file_digest(observations), inventory=file_digest(database))
        if mixed_jar:
            snapshots = []
            for name, version in sorted(releases):
                try:
                    snapshots.append(snapshot(catalog, name, version))
                except (FileNotFoundError, ValueError):
                    if (name, version) in before.items() or (name, version) in after.items():
                        raise
                    snapshots.append(dict(acronym=name, version=version, unavailable=True))
            sources.update(evaluator=file_digest(mixed_jar), companions=snapshots, fixed=dict(fixed), policy=policy)
        return sources
    sources = identities()
    with closing(open_index(database)) as usage, closing(open_index(observations)) as observed, \
            closing(open_index(catalog)) as registry, tempfile.TemporaryDirectory(dir=output) as folder:
        corpus, raw, summary = usage.execute("SELECT id,manifest,summary FROM corpus").fetchone()
        oid, parent, info, stats = observed.execute("SELECT * FROM metadata").fetchone()
        inventory, meta = json.loads(raw), json.loads(info)
        if (corpus != parent or meta["corpus"] != corpus or meta["scope"] != inventory["scope"]
                or meta["inventory"] != json.loads(summary)["logicalDigest"]
                or oid != digest(encoded(meta).encode()) or corpus != digest(encoded(inventory).encode())):
            raise ValueError("Observation and inventory inputs differ")
        inputs = dict(sources=sources, scope=inventory["scope"], corpus=corpus, observationId=oid,
                      reader=file_digest(Path(__file__)), impactReader=file_digest(Path(obs.__file__)),
                      scenario="single unmodified floating whole ontology")
        if mixed_jar:
            inputs["scenario"] = "floating whole ontology within a field union, preserving pins and actions"
        key = digest(encoded(inputs).encode())
        def path(version):
            file, = registry.execute("SELECT file_path FROM snapshot WHERE acronym=? AND version_id=?",
                                     (acronym, version)).fetchone()
            return catalog.parent / file
        stage = Path(folder)
        changes = stage / "changes.jsonl"
        changes.touch(mode=0o600)
        with closing(open_index(path(baseline))) as left, closing(open_index(path(candidate))) as right:
            sql = "SELECT iri,pref_label,obsolete,replaced_by FROM concept ORDER BY iri COLLATE BINARY"
            with changes.open("w", encoding="utf-8") as stream:
                counts = merge(left.execute(sql), right.execute(sql), stream)
            if mixed_jar:
                allowed = set(before) | {name for name, _ in releases}
                with evaluator(mixed_jar, catalog, allowed) as engine:
                    results = mixed_impact(usage, observed, acronym, changes, engine, before, after, policy)
            else:
                results = impact(usage, observed, acronym, left, right)
        if identities() != sources:
            raise ValueError("Inputs changed during comparison")
        report = dict(inputs=inputs, comparison=key, delta=counts, changesDigest=file_digest(changes),
                      inventoryStatus=json.loads(summary)["status"], unresolvedJoins=json.loads(stats)["unresolvedJoins"],
                      impact=results)
        target = output / key
        if target.exists():
            if (report != json.loads((target / "summary.json").read_text())
                    or file_digest(target / "changes.jsonl") != report["changesDigest"]):
                raise ValueError("Inconsistent results for the same inputs")
        else:
            summary_path = stage / "summary.json"
            summary_path.touch(mode=0o600)
            summary_path.write_text(encoded(report) + "\n")
            os.replace(stage, target)
    return dict(comparison=key, delta=counts, **{k:v for k,v in results.items() if k not in ("fields","definitions")})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("catalog","database","observations","output"):
        parser.add_argument("--"+name, type=Path, required=True)
    for name in ("acronym","baseline","candidate"):
        parser.add_argument("--"+name, required=True)
    parser.add_argument("--mixed-jar", type=Path, help="Use Java membership batches for unions and actions")
    parser.add_argument("--fixed", nargs=2, action="append", default=[], metavar=("ACRONYM","VERSION"))
    parser.add_argument("--policy", choices=["DESCENDANTS","INCLUSIVE"], default="DESCENDANTS")
    print(encoded(run(**vars(parser.parse_args()))))
