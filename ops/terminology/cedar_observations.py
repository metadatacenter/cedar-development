#!/usr/bin/env python3
"""Offline, scope-bound coded observations and impact attachments for research replays."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

from cedar_usage_index import Snapshot, digest, encoded, file_digest, open_index

SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE metadata(id TEXT PRIMARY KEY, corpus TEXT NOT NULL, manifest TEXT, counts TEXT);
CREATE TABLE record(record INTEGER PRIMARY KEY, revision INTEGER, status TEXT NOT NULL, accession_group TEXT);
CREATE TABLE coded_field(field INTEGER PRIMARY KEY, revision INTEGER, pointer TEXT, parent TEXT, fingerprint TEXT);
CREATE TABLE answer(record INTEGER REFERENCES record, field INTEGER REFERENCES coded_field,
  context TEXT NOT NULL, ordinal INTEGER NOT NULL, iri TEXT, status TEXT NOT NULL,
  PRIMARY KEY(record,field,context,ordinal)) WITHOUT ROWID;
CREATE INDEX field_records ON answer(field,record,context);
CREATE INDEX values_by_field ON answer(field,iri);
CREATE INDEX revision_records ON record(revision);
CREATE VIEW frequencies AS SELECT field,iri,count(*) occurrences,count(distinct record) records
  FROM answer WHERE status='coded' GROUP BY field,iri;
"""
DEMO = "NCBI BioSample - Human Package 1.0 (Demo)"


def private(directory):
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if directory.stat().st_uid != os.getuid() or directory.stat().st_mode & 0o077:
        raise ValueError("Use an owner-only directory")


def steps(pointer):
    """Translate schema pointers without interpreting user keys named properties or items."""
    tokens = pointer.split("/")[1:]
    parts = []
    i = 0
    while i < len(tokens):
        if tokens[i] != "properties" or i + 1 >= len(tokens):
            raise ValueError("Unsupported field pointer")
        name = tokens[i + 1].replace("~1", "/").replace("~0", "~")
        i += 2
        repeated = i < len(tokens) and tokens[i] == "items"
        i += int(repeated)
        parts.append((name, repeated))
    if not parts:
        raise ValueError("Empty template field pointer")
    return parts


def values(node, path, depth=0, context=()):
    name, repeated = path[depth]
    if not isinstance(node, dict):
        yield context, 0, None, "malformed"
        return
    raw = node.get(name)
    if raw is None or raw == []:
        yield context, 0, None, "missing"
        return
    if repeated != isinstance(raw, list):
        yield context, 0, None, "malformed"
        return
    for i, item in enumerate(raw if repeated else [raw]):
        if depth + 1 < len(path):
            yield from values(item, path, depth + 1, context + (i,) if repeated else context)
        elif not isinstance(item, dict):
            yield context, i, None, "malformed"
        else:
            iri = item.get("@id")
            if isinstance(iri, str) and iri.strip():
                yield context, i, iri, "coded"
            elif iri is not None and iri != "":
                yield context, i, None, "malformed"
            else:
                present = any(item.get(k) for k in ("@value", "rdfs:label", "skos:notation", "skos:prefLabel"))
                yield context, i, None, "uncoded" if present else "missing"


def accession_group(obj):
    """Accession neighborhoods are a leakage-reduction proxy, never a verified study ID."""
    access = obj.get("biosample_accession")
    value = access.get("@value") if isinstance(access, dict) else None
    match = re.fullmatch(r"([A-Za-z]+)([0-9]{1,20})", value.strip()) if isinstance(value, str) else None
    return digest(f"{match[1].upper()}:{int(match[2]) // 1000}".encode()) if match else None


def layouts(index, db):
    by_key = defaultdict(set)
    demo = set()
    for rev, key, artifact, name in index.execute(
            "SELECT revision,key,artifact_id,name FROM artifact_revision WHERE kind='template' AND sha256 IS NOT NULL"):
        by_key[key].add(rev)
        if artifact:
            by_key[artifact].add(rev)
        if name == DEMO:
            demo.add(rev)
    fields = defaultdict(list)
    for rev, field, pointer, fingerprint in index.execute("""
            SELECT f.revision,f.field,f.pointer,f.fingerprint FROM field_occurrence f
            JOIN artifact_revision r USING(revision) WHERE r.kind='template'
            AND EXISTS(SELECT 1 FROM constraint_source s WHERE s.field=f.field) ORDER BY f.field"""):
        path = steps(pointer)
        db.execute("INSERT INTO coded_field VALUES(?,?,?,?,?)",
                   (field, rev, pointer, encoded(path[:-1]), fingerprint))
        fields[rev].append((field, path))
    return by_key, fields, demo


def index_instance(db, layout, number, entry, body):
    by_key, fields, demo = layout
    rev = group = None
    obj = None
    status = "missingBody"
    if body is not None:
        if digest(body) != entry["sha256"]:
            raise ValueError("Corrupt instance body")
        try:
            obj = json.loads(body)
        except (UnicodeError, ValueError):
            pass
        status = "malformed"
        if isinstance(obj, dict):
            key = obj.get("schema:isBasedOn")
            if isinstance(key, str) and key:
                candidates = by_key.get(key, set())
                if entry.get("template") and key != entry["template"]:
                    status = "conflictingTemplate"
                elif len(candidates) != 1:
                    status = "ambiguousTemplate" if candidates else "unknownTemplate"
                else:
                    rev = next(iter(candidates))
                    status = "joined" if fields[rev] else "noCodedFields"
                    if rev in demo:
                        group = accession_group(obj)
            else:
                status = "unknownTemplate"
    db.execute("INSERT INTO record VALUES(?,?,?,?)", (number, rev, status, group))
    if status == "joined":
        db.executemany("INSERT INTO answer VALUES(?,?,?,?,?,?)",
                       ((number, field, encoded(context), i, iri, state)
                        for field, path in fields[rev] for context, i, iri, state in values(obj, path)))


def summarize(db):
    records = dict(db.execute("SELECT status,count(*) FROM record GROUP BY status"))
    return dict(records=records, instances=sum(records.values()),
                values=dict(db.execute("SELECT status,count(*) FROM answer GROUP BY status")),
                observedFields=db.execute("SELECT count(distinct field) FROM answer WHERE status='coded'").fetchone()[0],
                unresolvedJoins=sum(n for k,n in records.items() if k not in ("joined","noCodedFields")))


def build(database, archive, output):
    private(output)
    with closing(open_index(database)) as index, tempfile.TemporaryDirectory(dir=output) as tmp:
        corpus, raw, summary = index.execute("SELECT id,manifest,summary FROM corpus").fetchone()
        source = json.loads(raw)
        if source["archive"] != file_digest(archive) or "template" not in source["kinds"]:
            raise ValueError("Use the same scoped archive and a template inventory")
        manifest = dict(scope=source["scope"], corpus=corpus, archive=source["archive"],
                        schema=1, importer=file_digest(Path(__file__)), inventory=json.loads(summary)["logicalDigest"])
        identity = digest(encoded(manifest).encode())
        stage = Path(tmp) / "observations.sqlite"
        stage.touch(mode=0o600)
        snapshot = Snapshot(archive)
        with closing(sqlite3.connect(stage)) as db:
            db.executescript(SCHEMA)
            layout = layouts(index, db)
            _, entries = snapshot.header()
            total = number = 0
            for entry in entries:
                if entry["type"] == "instance":
                    total += 1
                    if not entry.get("member"):
                        number += 1
                        index_instance(db, layout, number, entry, None)
            del entries
            for entry, body in snapshot.artifacts(["instance"]):
                number += 1
                index_instance(db, layout, number, entry, body)
            if not total or total != number or file_digest(archive) != source["archive"]:
                raise ValueError("Archive changed or incomplete instance stream")
            counts = summarize(db)
            db.execute("INSERT INTO metadata VALUES(?,?,?,?)", (identity, corpus, encoded(manifest), encoded(counts)))
            if db.execute("PRAGMA foreign_key_check").fetchone() or db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise ValueError("Observation integrity failure")
            db.commit()
        target = output / (identity + ".sqlite")
        if target.exists():
            if file_digest(target) != file_digest(stage):
                raise ValueError("Observation bytes differ on repeat import")
        else:
            os.replace(stage, target)
        link = Path(tmp) / "active"
        link.symlink_to(target.name)
        os.replace(link, output / "active.sqlite")
    return dict(id=identity, **counts)


def field_effects(db, field, evaluation):
    """Measure observed membership transitions. Never report a loss for an incomplete union."""
    counts = Counter()
    affected = set()
    records = set()
    by_term = Counter()
    before, after = evaluation["before"], evaluation["after"]
    complete = before["status"] == after["status"] == "complete"
    for record, iri, status in db.execute("SELECT record,iri,status FROM answer WHERE field=?", (field,)):
        records.add(record)
        if status != "coded":
            counts[status] += 1
        elif not complete:
            counts["unresolved"] += 1
        else:
            old, new = iri in before["members"], iri in after["members"]
            effect = ("retained" if new else "lost") if old else ("gained" if new else "outsideBoth")
            counts[effect] += 1
            if effect == "lost":
                affected.add(record)
                by_term[iri] += 1
    return dict(values=dict(counts), observedRecords=len(records), losingRecords=len(affected),
                lostIdentifiers=dict(by_term)), affected


def impact(observations, run, output):
    private(output)
    report = json.loads((run / "manifest.json").read_text())
    for name in ("fields.jsonl", "evaluations.jsonl"):
        if file_digest(run / name) != report["results"][name]:
            raise ValueError("Replay evidence changed")
    manifest = report["manifest"]
    if digest(encoded(manifest).encode()) != report["run"] or manifest["kind"] != "template":
        raise ValueError("Use a verified template replay")
    observations = observations.resolve(strict=True)
    with closing(open_index(observations)) as db:
        identity, corpus, info, counts = db.execute("SELECT * FROM metadata").fetchone()
        if (corpus != manifest["corpus"] or json.loads(info)["inventory"] != manifest["inventory"]["logicalDigest"]
                or json.loads(info)["scope"] != manifest["input"]["scope"]):
            raise ValueError("Observation index belongs to another corpus or scope")
        pending = defaultdict(list)
        with (run / "fields.jsonl").open() as lines:
            for row in map(json.loads, lines):
                pending[row["fingerprint"]].append(row["field"])
        results, losses, totals = {}, set(), Counter()
        with (run / "evaluations.jsonl").open() as lines:
            for evaluation in map(json.loads, lines):
                fingerprint = evaluation["fingerprint"]
                for field in pending.pop(fingerprint):
                    if db.execute("SELECT fingerprint FROM coded_field WHERE field=?", (field,)).fetchone() != (fingerprint,):
                        raise ValueError("Field identity mismatch")
                    result, affected = field_effects(db, field, evaluation)
                    results[field] = result
                    losses.update(affected)
                    totals.update(result["values"])
        if pending:
            raise ValueError("Missing evaluations")
        summary = dict(fields=len(results), fieldsWithRecords=sum(bool(v["observedRecords"]) for v in results.values()),
                       recordsLosingChoices=len(losses), values=dict(totals), unresolvedJoins=json.loads(counts)["unresolvedJoins"])
        inputs = dict(run=report["run"], results=report["results"], observations=identity,
                      database=file_digest(observations), reader=file_digest(Path(__file__)))
        attachment = digest(encoded(inputs).encode())
        target = output / (attachment + ".json")
        with tempfile.TemporaryDirectory(dir=output) as tmp:
            stage = Path(tmp) / "impact.json"
            stage.write_text(encoded(dict(inputs=inputs, summary=summary, fields=results)) + "\n")
            stage.chmod(0o600)
            if target.exists() and file_digest(stage) != file_digest(target):
                raise ValueError("Impact changed on repeat")
            os.replace(stage, target)
    return dict(attachment=attachment, **summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, params in [("build", ["database", "archive"]), ("impact", ["observations", "run"])]:
        sub = commands.add_parser(name)
        for param in params + ["output"]:
            sub.add_argument("--" + param, required=True, type=Path)
    args = vars(parser.parse_args())
    command = args.pop("command")
    print(encoded((build if command == "build" else impact)(**args)))
