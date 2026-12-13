#!/usr/bin/env python3
"""Build and query a private, offline CEDAR field-occurrence index. See RESEARCH-RUNBOOK.md."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "artifacts"))
from cedar_snapshot import Snapshot
from cedar_usage_matrix import acronym_of

SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE corpus(id TEXT PRIMARY KEY, manifest TEXT NOT NULL, created TEXT, summary TEXT);
CREATE TABLE artifact_revision(
 revision INTEGER PRIMARY KEY, kind TEXT, key TEXT, sha256 TEXT, artifact_id TEXT, name TEXT,
 version TEXT, status TEXT, previous TEXT, derived_from TEXT, UNIQUE(kind,key));
CREATE TABLE field_occurrence(
 field INTEGER PRIMARY KEY, revision INTEGER REFERENCES artifact_revision, pointer TEXT,
 field_id TEXT, name TEXT, property TEXT, cardinality TEXT, definition TEXT,
 constraints_json TEXT, default_json TEXT, fingerprint TEXT, UNIQUE(revision,pointer));
CREATE TABLE constraint_source(
 field INTEGER REFERENCES field_occurrence, kind TEXT, ordinal INTEGER, acronym TEXT,
 target TEXT, version TEXT, binding TEXT, depth INTEGER, entry TEXT,
 PRIMARY KEY(field,kind,ordinal)) WITHOUT ROWID;
CREATE TABLE diagnostic(revision INTEGER REFERENCES artifact_revision, pointer TEXT, reason TEXT);
CREATE VIEW usage AS SELECT r.revision,r.kind artifact_kind,r.key,r.status,r.version artifact_version,
 f.field,f.pointer,f.name,f.property,f.fingerprint,s.kind,s.ordinal,s.acronym,s.target,s.version,s.binding,s.depth
 FROM constraint_source s JOIN field_occurrence f USING(field) JOIN artifact_revision r USING(revision);
"""
INDEXES = """
CREATE INDEX reverse_lookup ON constraint_source(acronym,kind,target);
CREATE INDEX target_lookup ON constraint_source(target);
CREATE INDEX definitions ON field_occurrence(fingerprint);
CREATE INDEX field_property ON field_occurrence(property);
"""
SOURCES = {"branches": ("branch", "acronym"), "classes": ("class", "source"),
           "valueSets": ("valueSet", "vsCollection"), "ontologies": ("ontology", "acronym")}


def encoded(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def file_digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def string(value):
    return value if isinstance(value, str) else None


def binding(entry):
    spec = entry.get("version")
    token = spec.get("id") if isinstance(spec, dict) else spec
    if spec is None or (isinstance(spec, str) and not spec.strip()):
        return None, "unpinned"
    if not string(token) or not token.strip():
        return None, "invalid"
    return token, "floating" if token.lower() == "latest" else "declared"


def documents(folder, archive, kinds):
    if folder:
        for path in sorted(folder.glob("*.json")):
            if path.is_symlink():
                raise ValueError("A draft symlink can leave the selected corpus")
            yield "template", path.name, path.read_bytes(), None
        return
    snapshot = Snapshot(archive)
    _, index = snapshot.header()
    for entry in index:
        if entry["type"] in kinds and not entry.get("member"):
            yield entry["type"], entry["id"], None, "missing body " + str(entry["status"])
    del index
    for entry, raw in snapshot.artifacts(kinds):
        if digest(raw) != entry["sha256"]:
            raise ValueError("Snapshot member digest mismatch")
        yield entry["type"], entry["id"], raw, None


def pointer_key(key):
    return key.replace("~", "~0").replace("/", "~1")


def index_fields(db, revision, root, artifact_kind):
    def issue(path, reason):
        db.execute("INSERT INTO diagnostic VALUES(?,?,?)", (revision, path, reason))

    def visit(node, path, prop=None, cardinality=None):
        if not isinstance(node, dict):
            issue(path, "malformed child")
            return
        if "items" in node and node.get("type") == "array":
            bounds = {k: node[k] for k in ("minItems", "maxItems") if k in node}
            visit(node["items"], path + "/items", prop, {"multiple": True, **bounds})
            return
        types = node.get("@type", [])
        if not isinstance(types, list):
            types = [types]
        if ("_valueConstraints" in node or (path == "" and artifact_kind == "field")
                or any(str(t).endswith(("/TemplateField", "/StaticTemplateField")) for t in types)):
            vc = node.get("_valueConstraints", {})
            if not isinstance(vc, dict):
                issue(path, "invalid constraints")
                vc = {}
            raw = encoded(vc)
            field = db.execute("INSERT INTO field_occurrence VALUES(NULL,?,?,?,?,?,?,?,?,?,?)", (
                revision, path, string(node.get("@id")), string(node.get("schema:name")), prop,
                encoded(cardinality or {"multiple": False}), encoded(node), raw,
                encoded(vc.get("defaultValue")), digest(raw.encode()))).lastrowid
            for key, (kind, source) in SOURCES.items():
                entries = vc.get(key)
                if entries is None:
                    continue
                if not isinstance(entries, list):
                    issue(path, "invalid " + key)
                    continue
                for i, entry in enumerate(entries):
                    if not isinstance(entry, dict):
                        issue(path, "invalid " + key + " entry")
                        continue
                    name = string(entry.get(source))
                    if not name and kind == "branch":
                        name = string(entry.get("source"))
                    target = string(entry.get("uri"))
                    if kind == "ontology":
                        name = name or target
                        target = ""
                    version, mode = binding(entry)
                    depth = entry.get("maxDepth")
                    if not name or (kind != "ontology" and not target) or mode == "invalid":
                        issue(path, "incomplete " + key + " entry")
                    if depth is not None and (type(depth) is not int or not 0 <= depth <= 2147483647):
                        issue(path, "invalid depth")
                        depth = None
                    db.execute("INSERT INTO constraint_source VALUES(?,?,?,?,?,?,?,?,?)",
                               (field, kind, i, acronym_of(name), target, version, mode, depth, encoded(entry)))
            return

        props = node.get("properties")
        if not isinstance(props, dict):
            issue(path, "missing properties")
            return
        context = props.get("@context", {})
        terms = context.get("properties", {}) if isinstance(context, dict) else {}
        ui = node.get("_ui")
        order = ui.get("order", []) if isinstance(ui, dict) else []
        if isinstance(order, list):
            for key in order:
                if isinstance(key, str) and key not in props:
                    issue(path + "/properties/" + pointer_key(key), "missing ordered child")
        for key, child in sorted(props.items()):
            if not isinstance(child, dict) or not any(k in child for k in ("_ui", "_valueConstraints", "@type", "items", "properties")):
                if isinstance(order, list) and key in order:
                    issue(path + "/properties/" + pointer_key(key), "unrecognized ordered child")
                continue
            if key == "@context":
                continue
            pointer = path + "/properties/" + pointer_key(key)
            mapping = terms.get(key) if isinstance(terms, dict) else None
            values = mapping.get("enum") if isinstance(mapping, dict) else None
            semantic = string(values[0]) if isinstance(values, list) and len(values) == 1 else None
            visit(child, pointer, semantic)

    visit(root, "")


def insert(db, kind, key, raw, problem):
    obj = {}
    if raw is not None:
        try:
            obj = json.loads(raw)
            if not isinstance(obj, dict):
                obj, problem = {}, "non-object body"
        except (ValueError, UnicodeError):
            problem = "unreadable JSON"
    attrs = ("@id", "schema:name", "pav:version", "bibo:status", "pav:previousVersion", "pav:derivedFrom")
    revision = db.execute("INSERT INTO artifact_revision VALUES(NULL,?,?,?,?,?,?,?,?,?)",
                          (kind, key, digest(raw) if raw is not None else None,
                           *(string(obj.get(k)) for k in attrs))).lastrowid
    if problem:
        db.execute("INSERT INTO diagnostic VALUES(?,?,?)", (revision, "", problem))
    else:
        index_fields(db, revision, obj, kind)


def summarize(db):
    counts = {name: db.execute("SELECT count(*) FROM " + name).fetchone()[0]
              for name in ("artifact_revision", "field_occurrence", "constraint_source", "diagnostic")}
    counts["bindings"] = dict(db.execute("SELECT binding,count(*) FROM constraint_source GROUP BY binding"))
    counts["status"] = "partial" if counts["diagnostic"] else "complete"
    return counts


def logical_digest(db):
    """Independent of SQLite page layout, file timestamps and the import clock."""
    hash_ = hashlib.sha256()
    for table, order in (("artifact_revision", "revision"), ("field_occurrence", "field"),
                         ("constraint_source", "field,kind,ordinal"), ("diagnostic", "rowid")):
        hash_.update(table.encode())
        for row in db.execute(f"SELECT * FROM {table} ORDER BY {order}"):
            hash_.update(encoded(row).encode())
            hash_.update(b"\n")
    return hash_.hexdigest()


def build(directory, scope, folder=None, archive=None, kinds=("template",)):
    if bool(folder) == bool(archive) or not scope.strip():
        raise ValueError("Supply one input and a scope")
    if folder and tuple(kinds) != ("template",):
        raise ValueError("Local drafts must be templates")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if directory.stat().st_mode & 0o077 or directory.stat().st_uid != os.getuid():
        raise ValueError("Use an owner-only output directory")
    source = file_digest(archive) if archive else None
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        stage = Path(tmp) / "index.sqlite"
        stage.touch(mode=0o600)
        with closing(sqlite3.connect(stage)) as db:
            db.executescript(SCHEMA)
            for row in documents(folder, archive, kinds):
                insert(db, *row)
            db.executescript(INDEXES)
            counts = summarize(db)
            if not counts["artifact_revision"]:
                raise ValueError("Empty corpus")
            if archive and file_digest(archive) != source:
                raise ValueError("Archive changed during import")
            if folder:
                expected = list(db.execute("SELECT key,sha256 FROM artifact_revision ORDER BY key"))
                if expected != [(p.name, file_digest(p)) for p in sorted(folder.glob("*.json"))]:
                    raise ValueError("Drafts changed during import")
            rows = db.execute("SELECT kind,key,sha256 FROM artifact_revision ORDER BY kind,key")
            manifest = dict(schema=1, scope=scope, kinds=sorted(kinds), archive=source,
                            input=digest(encoded(list(rows)).encode()),
                            importer={p.name: file_digest(p) for p in
                                      (Path(__file__), HERE / "cedar_usage_matrix.py", HERE.parent / "artifacts/cedar_snapshot.py")})
            corpus = digest(encoded(manifest).encode())
            counts["logicalDigest"] = logical_digest(db)
            db.execute("INSERT INTO corpus VALUES(?,?,?,?)", (
                corpus, encoded(manifest), datetime.now(timezone.utc).isoformat(), encoded(counts)))
            if db.execute("PRAGMA foreign_key_check").fetchone() or db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise ValueError("Usage index integrity check failed")
            db.commit()
        # Keep immutable generations. Replacing one small pointer also protects open readers.
        final = directory / (corpus + ".sqlite")
        if final.exists():
            with closing(open_index(final)) as previous:
                old_id, old_summary = previous.execute("SELECT id,summary FROM corpus").fetchone()
                if old_id != corpus or json.loads(old_summary) != counts or logical_digest(previous) != counts["logicalDigest"]:
                    raise ValueError("Different results for identical input")
        else:
            os.replace(stage, final)
        pointer = Path(tmp) / "active"
        pointer.symlink_to(final.name)
        os.replace(pointer, directory / "active.sqlite")
    return {"id": corpus, **counts}


def open_index(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("build")
    create.add_argument("directory", type=Path)
    create.add_argument("--scope", required=True)
    create.add_argument("--kinds", nargs="+", choices=["template", "element", "field"], default=["template"])
    inputs = create.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--folder", type=Path)
    inputs.add_argument("--archive", type=Path)
    query = commands.add_parser("query")
    query.add_argument("database", type=Path)
    for column in ("artifact_kind", "acronym", "kind", "target", "key", "status", "binding"):
        query.add_argument("--" + column.replace("_", "-"))
    query.add_argument("--definitions", action="store_true")
    query.add_argument("--summary", action="store_true")
    args = vars(parser.parse_args())
    if args.pop("command") == "build":
        print(encoded(build(**args)))
        return
    with closing(open_index(args.pop("database"))) as db:
        db.row_factory = sqlite3.Row
        cols = "u.*, f.definition" if args.pop("definitions") else "u.*"
        summary = args.pop("summary")
        filters = {k: v for k, v in args.items() if v is not None}
        sql = " FROM usage u JOIN field_occurrence f USING(field) WHERE 1"
        sql += "".join(" AND u." + k + "=?" for k in filters)
        if summary:
            cols = ("count(distinct u.revision) artifacts,count(distinct field) fields,count(*) refs,"
                    "count(distinct json_array(acronym,kind,target)) targets,"
                    "count(case when binding='declared' then 1 end) declared")
        else:
            sql += " ORDER BY u.key,u.pointer,u.kind,u.ordinal"
        for row in db.execute("SELECT " + cols + sql, tuple(filters.values())):
            data = dict(row)
            if "definition" in data:
                data["definition"] = json.loads(data["definition"])
            print(encoded(data))


if __name__ == "__main__":
    main()
