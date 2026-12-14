#!/usr/bin/env python3
"""Trace malformed coded slots back to the first offending container, with aggregate output only."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
import json
from pathlib import Path

from cedar_observations import steps, values
from cedar_usage_index import Snapshot, digest, encoded, file_digest, open_index


def mismatch(instance, path, context):
    """Trace a stored parent occurrence. Several fields may fail at the very same parent."""
    node = instance
    positions = iter(context)
    prefix = []
    for depth, (key, array) in enumerate(path):
        prefix.append(key)
        if not isinstance(node, dict):
            break
        child = node.get(key)
        if child is None or child == []:
            break
        if array != isinstance(child, list):
            reason = ("arrayForSingleton" if not array else
                      "objectForArray" if isinstance(child, dict) else "scalarForArray")
            return tuple(prefix), depth, reason
        if array and depth + 1 < len(path):
            child = child[next(positions)]
        node = child
    return tuple(prefix), None, "other"


def previous_status(db, revision, pointer, depth):
    """Use explicit previousVersion only. Equal logical paths are evidence about shape, never a mapping."""
    previous, = db.execute("SELECT previous FROM artifact_revision WHERE revision=?", (revision,)).fetchone()
    if not previous:
        return "noPreviousVersion"
    matches = db.execute("""SELECT revision FROM artifact_revision WHERE kind='template'
                         AND (artifact_id=? OR key=?) AND sha256 IS NOT NULL""", (previous, previous)).fetchall()
    if len(matches) != 1 or matches[0][0] == revision:
        return "unknownPreviousVersion"
    current = steps(pointer)
    paths = [steps(s) for s, in db.execute("SELECT pointer FROM field_occurrence WHERE revision=?", matches[0])]
    same_path = [p for p in paths if [s[0] for s in p] == [s[0] for s in current]]
    if len(same_path) != 1 or depth is None:
        return "noComparablePath"
    return "sameCardinality" if current[depth][1] == same_path[0][depth][1] else "differentCardinality"


def prior_shape(template, path, depth):
    """Look through any array wrappers at the same logical keys in the earlier captured schema."""
    node = template
    for i, (name, multiple) in enumerate(path):
        if not isinstance(node, dict) or not isinstance(node.get("properties"), dict):
            return "noComparablePath"
        child = node["properties"].get(name)
        if not isinstance(child, dict):
            return "noComparablePath"
        array = child.get("type") == "array"
        if i == depth:
            return "sameCardinality" if array == multiple else "differentCardinality"
        node = child.get("items") if array else child
    return "noComparablePath"


def history(archive, keys, deployment, affected):
    snapshot = Snapshot(archive)
    source = file_digest(archive)
    header, index = snapshot.header()
    if header["deployment"] != deployment:
        raise ValueError("Cannot compare archives from different deployments")
    found = defaultdict(Counter)
    for item in index:
        kind_key = item["type"], item["id"]
        if kind_key not in keys:
            continue
        category, expected = keys[kind_key]
        if not item.get("member"):
            state = "noBody" + str(item["status"])
        elif expected is None:
            state = "bodyAvailable"
        elif expected == item["sha256"]:
            state = "sameDigest"
        else:
            state = "differentDigest"
        found[category][state] += 1
    del index
    shape = Counter()
    for item, body in snapshot.artifacts(["template"]):
        if item["id"] in affected:
            if digest(body) != item["sha256"]:
                raise ValueError("Historical template digest mismatch")
            template = json.loads(body)
            for path, depth in affected[item["id"]]:
                shape[prior_shape(template, path, depth)] += 1
    shape["missingTemplate"] = sum(map(len, affected.values())) - sum(shape.values())
    if source != file_digest(archive):
        raise ValueError("Comparison archive changed")
    for category, total in Counter(k for k, _ in keys.values()).items():
        found[category]["notListed"] = total - sum(found[category].values())
    return dict(capture=header["fetchedAt"], archive=source, comparisons=dict(found), shapeBySlot=dict(shape))


def trace(db, obs, archive, archive_hash):
    slots = defaultdict(list)
    for number, revision, pointer, context, ordinal in obs.execute("""
        SELECT a.record,f.revision,f.pointer,a.context,a.ordinal FROM answer a
        JOIN coded_field f USING(field) WHERE a.status='malformed' ORDER BY a.record,a.field"""):
        slots[number].append((revision, pointer, tuple(json.loads(context)), ordinal))
    snapshot = Snapshot(archive)
    header, entries = snapshot.header()
    keys = {(i["type"], i["id"]): ("missing", None) for i in entries if not i.get("member")}
    number = sum(1 for k, _ in keys if k == "instance")
    del entries
    seen = set()
    causes = set()
    fields = set()
    templates = set()
    directions, lineage, containers = Counter(), Counter(), Counter()
    affected = defaultdict(list)
    for entry, body in snapshot.artifacts(["instance"]):
        number += 1
        if number not in slots:
            continue
        if digest(body) != entry["sha256"]:
            raise ValueError("Instance digest differs from archive")
        data = json.loads(body)
        seen.add(number)
        keys[("instance",entry["id"])] = ("instances", entry["sha256"])
        for revision, pointer, context, ordinal in slots[number]:
            key, uri, sha = db.execute("SELECT key,artifact_id,sha256 FROM artifact_revision WHERE revision=?",
                                       (revision,)).fetchone()
            if not data.get("schema:isBasedOn") or data["schema:isBasedOn"] not in {key, uri}:
                raise ValueError("Record numbering or template identity changed")
            keys[("template",key)] = ("templates", sha)
            templates.add(revision)
            fields.add((revision,pointer))
            path = steps(pointer)
            if (context, ordinal, None, "malformed") not in values(data, path):
                raise ValueError("Cannot reproduce stored diagnostic")
            prefix, depth, reason = mismatch(data, path, context)
            affected[key].append((path, depth))
            directions[reason] += 1
            lineage[previous_status(db, revision, pointer, depth)] += 1
            cause = (number, prefix, context, ordinal if depth is None else None)
            if cause not in causes:
                containers["parent" if depth is not None and depth < len(path)-1 else "leafOrOther"] += 1
                causes.add(cause)
    if seen != slots.keys() or file_digest(archive) != archive_hash:
        raise ValueError("Archive changed or a record was unavailable")
    return (dict(slots=sum(directions.values()), records=len(seen), fields=len(fields), templates=len(templates),
                 containers=len(causes), locations=dict(containers), shape=dict(directions),
                 previousVersionBySlot=dict(lineage), missingBodies=dict(Counter(
                     kind for (kind, _), (category, _) in keys.items() if category == "missing"))),
            keys, header["deployment"], affected)


def audit(database, observations, archive, compare):
    observations = observations.resolve(strict=True)
    oid = file_digest(observations)
    with closing(open_index(database)) as db, closing(open_index(observations)) as obs:
        corpus, raw, summary = db.execute("SELECT id,manifest,summary FROM corpus").fetchone()
        identity, source, info = obs.execute("SELECT id,corpus,manifest FROM metadata").fetchone()
        meta = json.loads(info)
        manifest = json.loads(raw)
        if (identity != digest(encoded(meta).encode()) or source != corpus or meta["corpus"] != corpus
                or manifest["scope"] != meta["scope"] or meta["inventory"] != json.loads(summary)["logicalDigest"]
                or file_digest(archive) != meta["archive"] or manifest["archive"] != meta["archive"]):
            raise ValueError("Archive and index generations do not match")
        results, keys, deployment, affected = trace(db, obs, archive, meta["archive"])
    if file_digest(observations) != oid:
        raise ValueError("Observations changed during audit")
    return dict(corpus=corpus, observations=identity, database=oid, archive=meta["archive"],
                reader=file_digest(Path(__file__)), results=results,
                comparisons=[history(path, keys, deployment, affected) for path in compare])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("database", "observations", "archive"):
        parser.add_argument("--" + flag, type=Path, required=True)
    parser.add_argument("--compare", type=Path, action="append", default=[])
    print(encoded(audit(**vars(parser.parse_args()))))
