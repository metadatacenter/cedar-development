#!/usr/bin/env python3
"""Plan and rehearse the organism vocabulary cutover using a CEDAR snapshot.

A plan contains private before/after documents and an inventory of edited paths.
Review semantic-type decisions by parent and field path. See TERMINOLOGY-RUNBOOK.md.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "artifacts"))
import cedar_snapshot as snapshots  # noqa: E402

TAX = "NCBITAXON"
GNA = "NCBITAXON-GNA"
ORG = "NCIT-ORG"
OLD = "http://purl.bioontology.org/ontology/NCBITAXON/"
OBO = "http://purl.obolibrary.org/obo/NCBITaxon_"
SEMANTIC = "http://purl.bioontology.org/ontology/STY/T001"
ORGANISM = "http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#C14250"
LABELS = {TAX: "NCBI organismal classification", "NCIT": "National Cancer Institute Thesaurus",
          "STY": "Semantic Types Ontology"}
VIROIDS = [(185751, "Pospiviroidae"), (185752, "Avsunviroidae"), (265963, "unclassified viroids")]


class Review(ValueError):
    """No approved migration for this field."""


def taxon(iri):
    if isinstance(iri, str) and iri.startswith(OLD):
        suffix = iri[len(OLD):]
        if not re.fullmatch(r"[1-9][0-9]*", suffix) or suffix == "12884":
            raise Review(f"unmapped TaxID {suffix}")
        return OBO + suffix
    return iri


def source(op, kind):
    if (op.get("sourceSystem") or "bioportal").lower() != "bioportal":
        return None
    if kind in ("classes", "actions") and op.get("type") == "Value":
        return None
    return op.get("source" if kind in ("classes", "actions") else "acronym")


def branch(acronym, iri, name, releases):
    return dict(uri=iri, source=LABELS[acronym], acronym=acronym, name=name,
                sourceSystem="bioportal", maxDepth=0, operator="is-a", version={"id": releases[acronym]})


def tax_branch(code, label, releases):
    return branch(TAX, OBO + str(code), label, releases)


def replaceable(op):
    if (op.get("maxDepth", 0) != 0 or op.get("operator", "is-a") != "is-a"
            or set(op) - {"name", "source", "sourceSystem", "acronym", "uri", "numTerms", "maxDepth", "operator"}):
        raise Review("replacing this operand would discard restrictions or metadata")


def migrate_rule(original, releases, decision=None):
    """Preserve order within the existing arrays, unrelated sources, actions and presentation."""
    rule = copy.deepcopy(original)
    targeted = False
    modules = []
    for kind in ("branches", "ontologies", "classes", "actions"):
        kept = []
        for op in rule.get(kind, []):
            acronym = source(op, kind)
            uri = op.get("uri", "")
            if acronym in (GNA, ORG):
                replaceable(op)
                if kind not in ("branches", "ontologies"):
                    raise Review("unexpected individual module class or action")
                if acronym == ORG:
                    if kind == "branches" and uri != ORGANISM:
                        raise Review("unreviewed NCIT module branch")
                    replacement = branch("NCIT", ORGANISM, "Organism", releases)
                else:
                    targeted = True
                    if kind == "ontologies":
                        replacement = tax_branch(7776, "Gnathostomata <vertebrates>", releases)
                    elif uri in (OLD+"40674", OLD+"9443"):
                        replacement = tax_branch(int(uri[len(OLD):]), op["name"], releases)
                    else:
                        raise Review("unreviewed GNA branch")
                (modules if kind == "ontologies" else kept).append(replacement)
                continue
            if acronym == TAX:
                if uri == SEMANTIC:
                    if kind == "classes":
                        if op.get("version") or op.get("iri"):
                            raise Review("semantic class has a separate vocabulary identity")
                        op.update(source="STY", sourceSystem="bioportal", version={"id": releases["STY"]})
                    elif kind == "branches":
                        replaceable(op)
                        if decision == "cellular":
                            kept.append(tax_branch(131567, "cellular organisms", releases))
                        elif decision == "organism-types":
                            kept.append(branch("STY", SEMANTIC, "Organism", releases))
                        else:
                            raise Review("select cellular or organism-types for the T001 branch")
                        continue
                    else:
                        raise Review("unexpected semantic type operand")
                else:
                    targeted = True
                    if kind == "branches" and uri == OLD + "12884":
                        replaceable(op)
                        kept.extend(tax_branch(code, label, releases) for code, label in VIROIDS)
                        continue
                    keys = ("termUri", "sourceUri") if kind == "actions" else ("uri",) if kind != "ontologies" else ()
                    for key in keys:
                        if key in op:
                            new = taxon(op[key])
                            if new != op[key] and op.get("version"):
                                raise Review("legacy identifier pinned to another taxonomy release")
                            op[key] = new
            kept.append(op)
        if kind in rule:
            rule[kind] = kept
    if modules:
        rule.setdefault("branches", []).extend(modules)
    default = rule.get("defaultValue")
    if targeted and isinstance(default, dict) and "termUri" in default:
        default["termUri"] = scoped_taxon(default["termUri"], rule)
    return rule, targeted


def scoped_taxon(iri, rule):
    new = taxon(iri)
    if new != iri and any(c.get("uri") == iri and source(c, "classes") != TAX for c in rule.get("classes", [])):
        raise Review("an independent listed choice also uses this identifier")
    return new


def fields(node, path=()):
    if "_valueConstraints" in node:
        yield path, node
    for key, child in node.get("properties", {}).items():
        if isinstance(child, dict):
            child = child.get("items", child)
            if isinstance(child, dict) and "_ui" in child:
                yield from fields(child, path+(key,))


def positions(value, path, actual=()):
    if isinstance(value, list):
        for i, item in enumerate(value):
            yield from positions(item, path, actual+(i,))
    elif isinstance(value, dict):
        if not path:
            yield actual, value
        elif path[0] in value:
            yield from positions(value[path[0]], path[1:], actual+(path[0],))


def convert_schema(doc, releases, decisions):
    changed, scopes = [], {}
    for path, node in fields(doc):
        rule = node["_valueConstraints"]
        if not isinstance(rule, dict):
            continue
        kinds = ("branches", "classes", "ontologies", "actions")
        if not any(source(op, k) in (TAX, GNA, ORG) for k in kinds for op in rule.get(k, [])):
            continue
        decision = decisions.get((doc["@id"], path))
        try:
            candidate, targeted = migrate_rule(rule, releases, decision)
        except Review as e:
            raise Review(f"{doc['@id']} {path}: {e}") from e
        if candidate != rule:
            if "_valueConstraintRef" in node:
                raise Review(f"{doc['@id']} {path}: review the bound definition first")
            changed.append(path)
            node["_valueConstraints"] = candidate
        scopes[path] = (targeted, candidate)
    return changed, scopes


def convert_instance(doc, scopes):
    changes = []
    for path, (targeted, rule) in scopes.items():
        if not targeted:
            continue
        for actual, answer in positions(doc, path):
            old = answer.get("@id")
            try:
                new = scoped_taxon(old, rule)
            except Review as e:
                raise Review(f"{doc['@id']} {actual}: {e}") from e
            if new != old:
                answer["@id"] = new
                changes.append(actual+("@id",))
    return changes


def read_policy(policy):
    releases = policy["releases"]
    for key in LABELS:
        if not re.fullmatch(r"[a-f0-9]{64}", releases[key]):
            raise Review(f"missing or invalid {key} release id")
    decisions = {}
    for item in policy["decisions"]:
        key = (item["parent"], tuple(item["path"]))
        if key in decisions or item["choice"] not in ("cellular", "organism-types"):
            raise Review(f"duplicate or invalid decision for {key}")
        decisions[key] = item["choice"]
    return releases, decisions


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def plan(archive, policy, work):
    """Keep all affected parents and their records including unchanged controls."""
    releases, decisions = read_policy(policy)
    header, index = archive.header()
    if not header.get("server") or any(row.get("status") != 200 for row in index):
        raise Review("use a complete snapshot from an identified resource server")
    expected = len(index)
    del index
    work.mkdir(mode=0o700, parents=True, exist_ok=False)
    for folder in ("original", "candidate"):
        (work / folder).mkdir()
    counts, cases = Counter(), Counter()
    seen = set()
    templates, documents = {}, []
    instances_started = False

    def check(group, rule, iri):
        if iri:
            cases[(group, json.dumps(rule, sort_keys=True), iri)] += 1

    for entry, raw in archive.artifacts():
        kind = entry["type"]
        counts["scanned"] += 1
        if kind == "instance":
            instances_started = True
            if entry.get("template") and entry["template"] not in templates:
                continue
            doc = json.loads(raw)
            scopes = templates.get(doc.get("schema:isBasedOn"))
            if not scopes:
                continue
            paths = convert_instance(doc, scopes)
            if convert_instance(doc, scopes):
                raise Review("answer transform is not idempotent")
            for path, (_, rule) in scopes.items():
                for _, answer in positions(doc, path):
                    check("answer", rule, answer.get("@id"))
        else:
            if kind == "template" and instances_started:
                raise Review("snapshot must list templates before instances")
            if not re.search(b"NCBITAXON|NCIT-ORG", raw, re.I):
                continue
            doc = json.loads(raw)
            if kind == "value-constraint":
                if any(v.get("sourceAcronym") in (TAX, GNA, ORG) for v in doc.get("values", [])):
                    raise Review(f"{entry['id']}: review the standalone value constraint")
                continue
            paths, scopes = convert_schema(doc, releases, decisions)
            if not scopes:
                continue
            if kind == "template":
                templates[doc["@id"]] = scopes
            if convert_schema(copy.deepcopy(doc), releases, decisions)[0]:
                raise Review("schema transform is not idempotent")
            for _, rule in scopes.values():
                default = rule.get("defaultValue")
                if isinstance(default, dict):
                    check("default", rule, default.get("termUri"))
        if sha(raw) != entry["sha256"] or entry["id"] in seen:
            raise Review(f"{entry['id']}: damaged or duplicate snapshot entry")
        seen.add(entry["id"])
        if entry["id"] != doc.get("@id"):
            raise Review(f"{entry['id']}: stored identifier mismatch")
        after = encode(doc) if paths else raw
        key = sha(entry["id"].encode()) + ".json"
        (work / "original" / key).write_bytes(raw)
        (work / "candidate" / key).write_bytes(after)
        documents.append(dict(entry=entry, file=key, before=sha(raw), after=sha(after), paths=paths))
        counts[kind + "InScope"] += 1
        if paths:
            counts[kind + "Changed"] += 1
            counts["answers" if kind == "instance" else "fieldPaths"] += len(paths)
    probes = [dict(group=g, rule=json.loads(r), iri=i, count=c) for (g, r, i), c in cases.items()]
    (work / "membership.json").write_bytes(encode(probes))
    if counts["scanned"] != expected:
        raise Review("snapshot body count differs from its index")
    manifest = dict(archive=archive.path.name, server=header["server"].rstrip("/"),
                    policy=policy, counts=counts, documents=documents)
    (work / "plan.json").write_bytes(encode(manifest))
    return counts


def rehearse(work):
    """Replay the guarded writes on an isolated copy. Compare every byte after rollback."""
    documents = json.loads((work / "plan.json").read_bytes())["documents"]
    stage = work / "rehearsal"
    shutil.copytree(work / "original", stage)
    changed = [d for d in documents if d["paths"]]
    for sequence, folder, old, new in ((changed, "candidate", "before", "after"),
                                       (reversed(changed), "original", "after", "before")):
        for item in sequence:
            dest = stage / item["file"]
            data = (work / folder / item["file"]).read_bytes()
            if sha(dest.read_bytes()) != item[old] or sha(data) != item[new]:
                raise Review(f"stale preimage or replacement for {item['entry']['id']}")
            dest.write_bytes(data)
        for item in documents:
            if sha((stage / item["file"]).read_bytes()) != item[new]:
                raise Review(f"read-back mismatch for {item['entry']['id']}")
    return {"applied": len(changed), "restored": len(changed), "compared": len(documents)}


def audit_archive(work, group):
    """Produce a reduced archive for the existing Java/TypeScript read and verdict audit."""
    manifest = json.loads((work / "plan.json").read_bytes())
    documents = manifest["documents"]
    digest = "after" if group == "candidate" else "before"
    entries = [dict(item["entry"], sha256=item[digest], size=(work / group / item["file"]).stat().st_size)
               for item in documents]
    counts = Counter(entry["type"] for entry in entries)
    header = {"deployment": "isolated", "source": manifest["archive"], "counts": snapshots.summarize(entries),
              "enumeration": {k: {"enumerated": counts[k], "total": counts[k]} for k in snapshots.TYPES}}
    path = work / (group + ".tar.zst")
    with path.open("xb") as output, subprocess.Popen(
            ["zstd", "-q", "-3", "-c"], stdin=subprocess.PIPE, stdout=output) as proc:
        with proc.stdin, tarfile.open(fileobj=proc.stdin, mode="w|") as tar:
            def add(name, data):
                tar.addfile(snapshots.tar_member(name, data, 0), io.BytesIO(data))

            add(snapshots.MANIFEST_MEMBER, encode(header))
            add(snapshots.INDEX_MEMBER, b"".join(encode(entry) + b"\n" for entry in entries))
            for item in documents:
                add(item["entry"]["member"], (work / group / item["file"]).read_bytes())
    if proc.returncode or not snapshots.verify(path)["ok"]:
        raise Review(f"failed to produce audit archive {path.name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", default="latest")
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True, help="new private directory outside Git")
    parser.add_argument("--audit-archives", action="store_true", help="also build before/after reader audit inputs")
    args = parser.parse_args()
    os.umask(0o077)
    archive = snapshots.Snapshot.latest() if args.snapshot == "latest" else snapshots.Snapshot(args.snapshot)
    result = plan(archive, json.loads(args.policy.read_bytes()), args.work)
    proof = rehearse(args.work)
    if args.audit_archives:
        for group in ("original", "candidate"):
            audit_archive(args.work, group)
    print(json.dumps(dict(counts=result, rehearsal=proof), indent=2))


if __name__ == "__main__":
    main()
