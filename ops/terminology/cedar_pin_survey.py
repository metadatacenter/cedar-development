#!/usr/bin/env python3
"""Aggregate captured version bindings. No inference of who authored or froze a pin."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from cedar_usage_index import binding, digest, encoded, file_digest, logical_digest, open_index, summarize


def inventory(db):
    db.execute("BEGIN")
    corpus, raw, counts = db.execute("SELECT id,manifest,summary FROM corpus").fetchone()
    info = json.loads(raw)
    actual = dict(summarize(db), logicalDigest=logical_digest(db))
    if (digest(encoded(info).encode()) != corpus or actual != json.loads(counts)
            or db.execute("PRAGMA foreign_key_check").fetchone()):
        raise ValueError("Inventory manifest or logical rows differ")
    missing = dict(db.execute("""SELECT kind,count(*) FROM artifact_revision
                                WHERE sha256 IS NULL GROUP BY kind"""))
    return dict(corpus=corpus, scope=info["scope"], kinds=info["kinds"], archive=info["archive"],
                inventory=actual, missingBodies=missing)


def references(db):
    # Local field and revision numbers are never joined across captures.
    rows = db.execute("""
        SELECT r.kind,r.key,r.artifact_id,r.status,r.revision,f.field,f.pointer,f.field_id,
               s.kind,s.ordinal,s.acronym,s.version,s.binding,s.entry
        FROM constraint_source s JOIN field_occurrence f USING(field)
        JOIN artifact_revision r USING(revision) ORDER BY s.field,s.kind,s.ordinal""")
    for kind, key, aid, status, revision, field, path, fid, source, ordinal, name, version, mode, raw in rows:
        entry = json.loads(raw)
        if binding(entry) != (version, mode):
            raise ValueError("Binding differs from the stored entry")
        spec = entry.pop("version", None)
        # Exact entry identity apart from version. A rename, reorder or any
        # changed source attribute leaves the comparison unmatched.
        slot = (kind, key, aid, path, fid, source, ordinal, digest(encoded(entry).encode()))
        yield slot, status, revision, field, name, version, mode, spec


def transition(prior, status, spec):
    if prior is None:
        return "unmatched"
    old_status, old = prior
    if old_status != "bibo:draft" or status != "bibo:published":
        return "outsideDraftToPublished"
    if encoded(old) == encoded(spec):
        return "unchangedAtPublication"
    # TemplateVersionFreezer stamps an object only for missing, null or
    # textual latest. Two observations cannot establish what happened between.
    if ((old is None or isinstance(old, str) and old.lower() == "latest")
            and isinstance(spec, dict) and set(spec) <= {"id", "effectiveDate", "declaredVersion"}
            and all(isinstance(v, str) for v in spec.values())):
        return "consistentWithFreeze"
    return "otherChangeAtPublication"


def survey(database, catalog, prior=None):
    with closing(open_index(database)) as db, closing(open_index(catalog)) as registry:
        current = inventory(db)
        earlier, slots = None, {}
        if prior is not None:
            with closing(open_index(prior)) as previous:
                earlier = inventory(previous)
                if (current["scope"] != earlier["scope"] or current["kinds"] != earlier["kinds"]
                        or bool(current["archive"]) != bool(earlier["archive"])):
                    raise ValueError("Compare inventories from the same scope, input type and artifact kinds")
                for slot, status, _, _, _, _, _, spec in references(previous):
                    if slot[2]:
                        slots[slot] = (status, spec)
        releases = set(registry.execute("SELECT acronym,version_id FROM snapshot"))
        resolutions, groups, totals = {}, {}, Counter()
        publication = Counter()
        for slot, status, revision, field, name, version, mode, spec in references(db):
            lifecycle = status if status in ("bibo:draft", "bibo:published") else "unknown"
            key = (slot[0], lifecycle)
            if key not in groups:
                groups[key] = (set(), defaultdict(set), Counter(), Counter())
            revisions, fields, bindings, shapes = groups[key]
            revisions.add(revision)
            if mode == "declared":
                exact = (name, version) in releases
                resolutions[name, version] = exact
                mode = "catalogId" if exact else "unverifiedDeclaration"
                shapes["object" if isinstance(spec, dict) else "string"] += 1
                if exact and earlier:
                    publication[transition(slots.get(slot), lifecycle, spec)] += 1
            bindings[mode] += 1
            totals[mode] += 1
            fields[field].add(mode)

    rows = []
    for (kind, status), (revisions, fields, bindings, shapes) in sorted(groups.items()):
        coverage = Counter()
        for modes in fields.values():
            if modes == {"catalogId"}:
                coverage["allCatalogIds"] += 1
            elif "catalogId" in modes:
                coverage["someCatalogIds"] += 1
            elif modes <= {"unpinned", "floating"}:
                coverage["mutableOnly"] += 1
            else:
                coverage["needsReview"] += 1
        rows.append(dict(kind=kind, status=status, artifacts=len(revisions), fields=len(fields),
                         references=sum(bindings.values()), bindings=dict(bindings), declaredShapes=dict(shapes),
                         fieldCoverage=dict(coverage)))
    # Bind only the catalog lookups used. Exclude raw names, paths and tokens from the report.
    lookup = digest(encoded(sorted(resolutions.items(), key=encoded)).encode())
    return dict(current=current, prior=earlier, reader=file_digest(Path(__file__)), lookupDigest=lookup,
                references=sum(totals.values()), bindings=dict(totals), groups=rows,
                catalogIdTransitions=dict(publication) if earlier else None)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--database", required=True, type=Path)
    cli.add_argument("--catalog", required=True, type=Path)
    cli.add_argument("--prior", type=Path)
    try:
        print(encoded(survey(**vars(cli.parse_args()))))
    except (OSError, ValueError, sqlite3.Error) as error:
        cli.error(str(error))
