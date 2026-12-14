#!/usr/bin/env python3
"""Offline, scope-bound coded observations and impact attachments for research replays."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

from cedar_usage_index import Snapshot, digest, encoded, file_digest, open_index

KNOWN_STATES = (
    "retained",
    "lost",
    "gained",
    "outsideBoth",
    "unresolved",
    "uncoded",
    "malformed",
    "missing",
)
NON_CODED_STATES = frozenset({"uncoded", "malformed", "missing"})
ALLOWED_SIDE_STATUSES = frozenset({"complete", "partial", "unavailable"})
STATE_BITS = {state: 1 << idx for idx, state in enumerate(KNOWN_STATES)}
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
BATCH_SIZE = 8192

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


def _reject_json_constant(value):
    raise ValueError(f"Unsupported JSON constant: {value}")


def _unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return result


def _parse_json_object(text, label):
    try:
        parsed = json.loads(text, parse_constant=_reject_json_constant, object_pairs_hook=_unique_keys)
    except (ValueError, UnicodeError) as exc:
        raise ValueError(f"Malformed JSON in {label}") from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"Expected JSON object in {label}")
    return parsed


def _is_exact_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _is_sha256_hex(value):
    return isinstance(value, str) and bool(_SHA256_HEX_RE.fullmatch(value))


def _stream_jsonl(path, expected_digest, label):
    if not path.is_file():
        raise ValueError(f"Missing regular file: {label}")
    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        for line_no, raw_line in enumerate(fh, start=1):
            hasher.update(raw_line)
            try:
                text = raw_line.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ValueError(f"Invalid UTF-8 in {label} line {line_no}") from exc
            if not text.rstrip("\r\n"):
                raise ValueError(f"Unexpected blank line in {label} line {line_no}")
            yield _parse_json_object(text, f"{label} line {line_no}")
    if not hmac.compare_digest(hasher.hexdigest(), expected_digest):
        raise ValueError("Replay evidence changed")


def _is_membership_container(members):
    return (
        members is not None
        and not isinstance(members, (str, bytes, bytearray, list, tuple, int, float, bool))
        and hasattr(members, "__contains__")
    )


def _is_complete_inline_evaluation(evaluation):
    """Return True only when an evaluation carries independently sufficient complete before/after member sets."""
    if not isinstance(evaluation, dict):
        return False
    inline_mode = evaluation.get("inlineMode")
    if inline_mode is not None and inline_mode != "inline":
        return False
    diff = evaluation.get("difference")
    if diff is not None:
        if not isinstance(diff, dict):
            return False
        diff_status = diff.get("status")
        if diff_status is not None and diff_status != "complete":
            return False
    for side_name in ("before", "after"):
        side = evaluation.get(side_name)
        if not isinstance(side, dict) or side.get("status") != "complete":
            return False
        if side.get("companionEvidence") is not None:
            return False
        members = side.get("members")
        if not _is_membership_container(members):
            return False
        if isinstance(members, dict):
            declared_count = side.get("memberCount")
            if _is_exact_int(declared_count) and declared_count != len(members):
                return False
    return True


def _validate_evaluation_for_impact(evaluation):
    """Reject summary-only batch formats or malformed evaluations; preserve uncertainty on stubs."""
    if not isinstance(evaluation, dict):
        raise ValueError("Unsupported evaluation format")
    if "before" not in evaluation or "after" not in evaluation:
        raise ValueError("Unsupported evaluation format: missing before/after sides")
    for side_name in ("before", "after"):
        side = evaluation.get(side_name)
        if not isinstance(side, dict):
            raise ValueError(f"Unsupported evaluation format: '{side_name}' must be an object")
        if side.get("status") not in ALLOWED_SIDE_STATUSES:
            raise ValueError(f"Unsupported evaluation format: invalid '{side_name}' status")
        if "members" in side and side["members"] is not None and not isinstance(side["members"], dict):
            raise ValueError(f"Unsupported evaluation format: '{side_name}.members' must be an object")
    diff = evaluation.get("difference")
    if diff is not None:
        if not isinstance(diff, dict):
            raise ValueError("Unsupported evaluation format: 'difference' must be an object")
        if diff.get("status") not in ALLOWED_SIDE_STATUSES:
            raise ValueError("Unsupported evaluation format: invalid 'difference' status")


def field_effects(db, field, evaluation, *, batch_size=BATCH_SIZE, record_sink=None):
    """Measure observed membership transitions and exact per-state distinct-record support.
    Never report a loss for an incomplete union."""
    if not _is_exact_int(batch_size) or batch_size < 1:
        raise ValueError("batch_size must be a positive integer")
    counts = Counter()
    distinct_counts = Counter()
    affected = set()
    by_term = Counter()
    complete = _is_complete_inline_evaluation(evaluation)
    before_members = evaluation["before"]["members"] if complete else None
    after_members = evaluation["after"]["members"] if complete else None

    observed_records = 0
    current_record = None
    record_mask = 0
    sink_batch = []

    def flush_record():
        nonlocal observed_records
        if current_record is None:
            return
        observed_records += 1
        for state, bit in STATE_BITS.items():
            if record_mask & bit:
                distinct_counts[state] += 1
        if record_sink is not None:
            sink_batch.append((current_record, record_mask))
            if len(sink_batch) >= batch_size:
                record_sink(sink_batch)
                sink_batch.clear()
        elif record_mask & STATE_BITS["lost"]:
            affected.add(current_record)

    cursor = db.execute("SELECT record,iri,status FROM answer WHERE field=? ORDER BY record", (field,))
    try:
        while True:
            rows = cursor.fetchmany(batch_size)
            if not rows:
                break
            for record, iri, status in rows:
                if not _is_exact_int(record):
                    raise ValueError("Observation index contains non-integer record identifier")
                if record != current_record:
                    flush_record()
                    current_record = record
                    record_mask = 0
                if status != "coded":
                    if status not in NON_CODED_STATES:
                        raise ValueError(f"Unsupported answer status in observation index: {status!r}")
                    state = status
                elif not isinstance(iri, str) or not iri.strip():
                    raise ValueError("Coded answer in observation index is missing a valid IRI")
                elif not complete:
                    state = "unresolved"
                else:
                    old, new = iri in before_members, iri in after_members
                    state = ("retained" if new else "lost") if old else ("gained" if new else "outsideBoth")
                counts[state] += 1
                record_mask |= STATE_BITS[state]
                if state == "lost":
                    by_term[iri] += 1
    finally:
        cursor.close()
    flush_record()
    if record_sink is not None and sink_batch:
        record_sink(sink_batch)
        sink_batch.clear()

    values_map = {state: counts[state] for state in KNOWN_STATES if counts[state] > 0}
    distinct_map = {state: distinct_counts[state] for state in KNOWN_STATES if distinct_counts[state] > 0}
    losing_records = distinct_map.get("lost", 0)
    return dict(
        values=values_map,
        observedRecords=observed_records,
        losingRecords=losing_records,
        distinctRecords=distinct_map,
        lostIdentifiers=dict(sorted(by_term.items())),
    ), affected


def impact(observations, run, output, *, batch_size=BATCH_SIZE):
    if not _is_exact_int(batch_size) or batch_size < 1:
        raise ValueError("batch_size must be a positive integer")
    private(output)
    manifest_path = run / "manifest.json"
    if not manifest_path.is_file():
        raise ValueError("Missing run manifest.json")
    try:
        manifest_text = manifest_path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError("Unreadable run manifest.json") from exc
    report = _parse_json_object(manifest_text, "manifest.json")
    results_meta = report.get("results")
    if not isinstance(results_meta, dict):
        raise ValueError("Use a verified template replay")
    verified_results = {}
    for name in ("fields.jsonl", "evaluations.jsonl"):
        expected = results_meta.get(name)
        target_file = run / name
        if (
            not _is_sha256_hex(expected)
            or not target_file.is_file()
            or not hmac.compare_digest(file_digest(target_file), expected)
        ):
            raise ValueError("Replay evidence changed")
        verified_results[name] = expected
    manifest = report.get("manifest")
    run_id = report.get("run")
    if (
        not isinstance(manifest, dict)
        or not _is_sha256_hex(run_id)
        or not hmac.compare_digest(digest(encoded(manifest).encode()), run_id)
        or manifest.get("kind") != "template"
        or not isinstance(manifest.get("corpus"), str)
        or not isinstance(manifest.get("input"), dict)
        or not isinstance(manifest["input"].get("scope"), str)
        or not isinstance(manifest.get("inventory"), dict)
        or not isinstance(manifest["inventory"].get("logicalDigest"), str)
    ):
        raise ValueError("Use a verified template replay")

    observations = observations.resolve(strict=True)
    if not observations.is_file():
        raise ValueError("Observation index must be a regular file")
    obs_digest = file_digest(observations)

    with closing(open_index(observations)) as db:
        meta_rows = db.execute("SELECT id,corpus,manifest,counts FROM metadata").fetchall()
        if len(meta_rows) != 1:
            raise ValueError("Observation index metadata must contain exactly one row")
        identity, corpus, info_raw, counts_raw = meta_rows[0]
        if not isinstance(identity, str) or not identity:
            raise ValueError("Observation index metadata has invalid id")
        info = _parse_json_object(info_raw, "observation metadata.manifest")
        counts_meta = _parse_json_object(counts_raw, "observation metadata.counts")
        if (
            corpus != manifest["corpus"]
            or (info.get("corpus") is not None and info.get("corpus") != corpus)
            or (info.get("schema") is not None and info.get("schema") != 1)
            or info.get("inventory") != manifest["inventory"]["logicalDigest"]
            or info.get("scope") != manifest["input"]["scope"]
        ):
            raise ValueError("Observation index belongs to another corpus or scope")
        unresolved_joins = counts_meta.get("unresolvedJoins")
        if not _is_exact_int(unresolved_joins) or unresolved_joins < 0:
            raise ValueError("Observation index metadata has invalid unresolvedJoins")

        pending = defaultdict(list)
        seen_fields = set()
        for row in _stream_jsonl(run / "fields.jsonl", verified_results["fields.jsonl"], "fields.jsonl"):
            field_id = row.get("field")
            fp = row.get("fingerprint")
            if not _is_exact_int(field_id) or field_id < 0 or not isinstance(fp, str) or not fp:
                raise ValueError("Malformed field entry in fields.jsonl")
            if field_id in seen_fields:
                raise ValueError("Duplicate field ID in fields.jsonl")
            seen_fields.add(field_id)
            pending[fp].append(field_id)

        results, totals = {}, Counter()
        with tempfile.TemporaryDirectory(dir=output) as tmp:
            scratch_path = Path(tmp) / "run_states.sqlite"
            scratch_path.touch(mode=0o600)
            scratch_path.chmod(0o600)
            with closing(sqlite3.connect(scratch_path)) as scratch:
                scratch.execute("PRAGMA journal_mode=OFF")
                scratch.execute("PRAGMA synchronous=OFF")
                scratch.execute("CREATE TABLE run_record_states(record INTEGER PRIMARY KEY, mask INTEGER NOT NULL)")

                def upsert_batch(batch):
                    scratch.executemany(
                        "INSERT INTO run_record_states(record, mask) VALUES(?, ?) "
                        "ON CONFLICT(record) DO UPDATE SET mask = mask | excluded.mask",
                        batch,
                    )

                seen_evals = set()
                for evaluation in _stream_jsonl(
                    run / "evaluations.jsonl", verified_results["evaluations.jsonl"], "evaluations.jsonl"
                ):
                    fingerprint = evaluation.get("fingerprint")
                    if not isinstance(fingerprint, str) or not fingerprint:
                        raise ValueError("Malformed evaluation entry in evaluations.jsonl")
                    if fingerprint in seen_evals:
                        raise ValueError("Duplicate evaluation fingerprint in evaluations.jsonl")
                    seen_evals.add(fingerprint)
                    _validate_evaluation_for_impact(evaluation)
                    if fingerprint not in pending:
                        raise ValueError("Unexpected evaluation fingerprint")
                    for field in sorted(pending.pop(fingerprint)):
                        if db.execute("SELECT fingerprint FROM coded_field WHERE field=?", (field,)).fetchone() != (fingerprint,):
                            raise ValueError("Field identity mismatch")
                        result, _ = field_effects(db, field, evaluation, batch_size=batch_size, record_sink=upsert_batch)
                        results[field] = result
                        totals.update(result["values"])

                if pending:
                    raise ValueError("Missing evaluations")
                if not hmac.compare_digest(file_digest(observations), obs_digest):
                    raise ValueError("Observation index changed during impact computation")

                bit_cols = ", ".join(f"coalesce(sum((mask & {STATE_BITS[s]}) != 0), 0)" for s in KNOWN_STATES)
                agg = scratch.execute(f"SELECT count(*), {bit_cols} FROM run_record_states").fetchone()
                run_observed = agg[0]
                run_distinct = {state: count for state, count in zip(KNOWN_STATES, agg[1:]) if count > 0}
                run_losing = run_distinct.get("lost", 0)

            summary = dict(
                fields=len(results),
                fieldsWithRecords=sum(bool(v["observedRecords"]) for v in results.values()),
                observedRecords=run_observed,
                recordsLosingChoices=run_losing,
                values={state: totals[state] for state in KNOWN_STATES if totals[state] > 0},
                distinctRecords=run_distinct,
                unresolvedJoins=unresolved_joins,
            )
            inputs = dict(
                run=run_id,
                corpus=corpus,
                scope=info["scope"],
                results=verified_results,
                observations=identity,
                database=obs_digest,
                reader=file_digest(Path(__file__)),
            )
            attachment = digest(encoded(inputs).encode())
            target = output / (attachment + ".json")
            stage = Path(tmp) / "impact.json"
            stage.touch(mode=0o600)
            stage.chmod(0o600)
            stage.write_text(encoded(dict(inputs=inputs, summary=summary, fields=results)) + "\n", encoding="utf-8")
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
