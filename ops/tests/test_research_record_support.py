"""Regression tests for distinct-record support in cedar_observations.py.

Covers per-state deduplication across repeated slots, nested containers, multiple terms,
multiple fields, overlapping states, union-vs-sum run support, separation of missing,
malformed, uncoded, unjoined and unresolved states, large-branch stubs and summary-only
batch rejection, bounded batching with private temporary SQLite, read-only input safety,
output identity and legacy observation DB compatibility, and independent SQL verification.
"""
from __future__ import annotations

from contextlib import closing
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "terminology"))
import cedar_observations as obs
import cedar_usage_index as usage
from cedar_usage_index import digest, encoded, file_digest, open_index

OBS_SCRIPT = Path(__file__).resolve().parents[1] / "terminology" / "cedar_observations.py"


def _independent_sql_impact(obs_db_path: Path, evaluations_by_field: dict[int, dict]) -> dict:
    """Independently cross-check per-field and run-wide distinct record counts using pure SQL."""
    with closing(open_index(obs_db_path)) as db:
        per_field = {}
        run_record_ids: set[int] = set()
        run_state_records: dict[str, set[int]] = {s: set() for s in obs.KNOWN_STATES}
        run_value_totals: dict[str, int] = {s: 0 for s in obs.KNOWN_STATES}

        for field_id, ev in sorted(evaluations_by_field.items()):
            complete = obs._is_complete_inline_evaluation(ev)
            before_set = set(ev["before"]["members"].keys()) if complete else set()
            after_set = set(ev["after"]["members"].keys()) if complete else set()

            # Build an in-memory SQL copy of this field's answers plus membership lookup tables
            # so every count is computed via pure SQL COUNT(*) and COUNT(DISTINCT record).
            with closing(sqlite3.connect(":memory:")) as mem:
                mem.execute("CREATE TABLE ans(record INTEGER, iri TEXT, status TEXT)")
                mem.execute("CREATE TABLE before_m(iri TEXT PRIMARY KEY)")
                mem.execute("CREATE TABLE after_m(iri TEXT PRIMARY KEY)")
                mem.executemany(
                    "INSERT INTO ans VALUES(?,?,?)",
                    db.execute("SELECT record, iri, status FROM answer WHERE field=?", (field_id,)),
                )
                mem.executemany("INSERT INTO before_m VALUES(?)", ((iri,) for iri in before_set))
                mem.executemany("INSERT INTO after_m VALUES(?)", ((iri,) for iri in after_set))

                classified_cte = f"""
                WITH classified AS (
                    SELECT
                        a.record,
                        a.iri,
                        CASE
                            WHEN a.status != 'coded' THEN a.status
                            WHEN {1 if not complete else 0} = 1 THEN 'unresolved'
                            WHEN b.iri IS NOT NULL AND af.iri IS NOT NULL THEN 'retained'
                            WHEN b.iri IS NOT NULL AND af.iri IS NULL THEN 'lost'
                            WHEN b.iri IS NULL AND af.iri IS NOT NULL THEN 'gained'
                            ELSE 'outsideBoth'
                        END AS state
                    FROM ans a
                    LEFT JOIN before_m b ON a.iri = b.iri
                    LEFT JOIN after_m af ON a.iri = af.iri
                )
                """
                obs_count = mem.execute(classified_cte + "SELECT COUNT(DISTINCT record) FROM classified").fetchone()[0]
                state_rows = mem.execute(
                    classified_cte
                    + "SELECT state, COUNT(*), COUNT(DISTINCT record) FROM classified GROUP BY state"
                ).fetchall()
                lost_rows = mem.execute(
                    classified_cte
                    + "SELECT iri, COUNT(*) FROM classified WHERE state='lost' GROUP BY iri ORDER BY iri"
                ).fetchall()

                values_map = {}
                distinct_map = {}
                for state, occ, dist in state_rows:
                    values_map[state] = occ
                    distinct_map[state] = dist
                    run_value_totals[state] += occ

                for (rec_id,) in mem.execute(classified_cte + "SELECT DISTINCT record FROM classified"):
                    run_record_ids.add(rec_id)
                for rec_id, state in mem.execute(classified_cte + "SELECT DISTINCT record, state FROM classified"):
                    run_state_records[state].add(rec_id)

                per_field[field_id] = dict(
                    observedRecords=obs_count,
                    losingRecords=distinct_map.get("lost", 0),
                    values=values_map,
                    distinctRecords=distinct_map,
                    lostIdentifiers=dict(lost_rows),
                )

        unresolved_joins = json.loads(db.execute("SELECT counts FROM metadata").fetchone()[0])["unresolvedJoins"]
        return dict(
            summary=dict(
                fields=len(per_field),
                fieldsWithRecords=sum(bool(v["observedRecords"]) for v in per_field.values()),
                observedRecords=len(run_record_ids),
                recordsLosingChoices=len(run_state_records["lost"]),
                values={s: n for s, n in run_value_totals.items() if n > 0},
                distinctRecords={s: len(recs) for s, recs in run_state_records.items() if recs},
                unresolvedJoins=unresolved_joins,
            ),
            fields=per_field,
        )


def _write_verified_run(
    run_dir: Path,
    *,
    corpus: str,
    scope: str,
    logical_digest: str,
    fields: list[dict],
    evaluations: list[dict],
    kind: str = "template",
) -> dict:
    run_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    fields_path = run_dir / "fields.jsonl"
    evals_path = run_dir / "evaluations.jsonl"
    fields_path.write_text("".join(encoded(r) + "\n" for r in fields), encoding="utf-8")
    evals_path.write_text("".join(encoded(e) + "\n" for e in evaluations), encoding="utf-8")
    manifest = dict(
        corpus=corpus,
        input=dict(scope=scope),
        inventory=dict(logicalDigest=logical_digest, status="complete"),
        kind=kind,
        acronym="EX",
        policy="DESCENDANTS",
        before=dict(EX="v1"),
        after=dict(EX="v2"),
        snapshots=[],
    )
    run_id = digest(encoded(manifest).encode())
    report = dict(
        run=run_id,
        manifest=manifest,
        results={
            "fields.jsonl": file_digest(fields_path),
            "evaluations.jsonl": file_digest(evals_path),
        },
        summary=dict(fields=len(fields), definitions=len(evaluations)),
    )
    (run_dir / "manifest.json").write_text(encoded(report) + "\n", encoding="utf-8")
    return report


def _side(status: str, members: dict[str, list] | None, **extra) -> dict:
    obj = dict(status=status, sources=[], diagnostics=[], checks={}, coverage=None)
    if members is not None:
        obj["members"] = members
    obj.update(extra)
    return obj


def _complete_eval(fp: str, before_iris: list[str], after_iris: list[str]) -> dict:
    b = set(before_iris)
    a = set(after_iris)
    return dict(
        fingerprint=fp,
        before=_side("complete", {iri: [] for iri in sorted(b)}),
        after=_side("complete", {iri: [] for iri in sorted(a)}),
        difference=dict(
            status="complete",
            added=sorted(a - b),
            removed=sorted(b - a),
            shared=sorted(a & b),
            labelsChanged=[],
            metadataChanged=[],
            pathsChanged=[],
        ),
    )


def _make_template_schema(template_id: str, properties: dict) -> dict:
    return {
        "@id": template_id,
        "schema:name": f"Template {template_id}",
        "properties": properties,
    }


def _field_schema(acronym: str, root_uri: str, multiple: bool = False) -> dict:
    leaf = {
        "@type": "https://schema.metadatacenter.org/core/TemplateField",
        "_valueConstraints": {
            "branches": [{"acronym": acronym, "uri": root_uri}],
        },
    }
    return {"type": "array", "items": leaf} if multiple else leaf


def _build_synthetic_obs_db(
    obs_path: Path,
    *,
    corpus: str,
    scope: str,
    logical_digest: str,
    templates: list[tuple[int, str, list[tuple[int, str, str]]]],
    instances: list[tuple[int, dict, str | None]],
    importer: str | None = None,
) -> dict:
    """Create a real schema-v1 observations SQLite DB using cedar_observations.index_instance."""
    with closing(sqlite3.connect(obs_path)) as db:
        db.executescript(obs.SCHEMA)
        by_key: dict[str, set[int]] = {}
        fields_by_rev: dict[int, list[tuple[int, list[tuple[str, bool]]]]] = {}
        for rev, tmpl_id, field_specs in templates:
            by_key.setdefault(tmpl_id, set()).add(rev)
            fields_by_rev[rev] = []
            for fid, pointer, fp in field_specs:
                path = obs.steps(pointer)
                db.execute(
                    "INSERT INTO coded_field VALUES(?,?,?,?,?)",
                    (fid, rev, pointer, encoded(path[:-1]), fp),
                )
                fields_by_rev[rev].append((fid, path))
        layout = (by_key, fields_by_rev, set())
        for rec_num, body_obj, template_hint in instances:
            if body_obj is None:
                obs.index_instance(db, layout, rec_num, {}, None)
            elif isinstance(body_obj, bytes):
                obs.index_instance(
                    db,
                    layout,
                    rec_num,
                    {"sha256": digest(body_obj), "template": template_hint},
                    body_obj,
                )
            else:
                raw = encoded(body_obj).encode("utf-8")
                obs.index_instance(
                    db,
                    layout,
                    rec_num,
                    {"sha256": digest(raw), "template": template_hint},
                    raw,
                )
        counts = obs.summarize(db)
        manifest = dict(
            scope=scope,
            corpus=corpus,
            archive="a" * 64,
            schema=1,
            importer=importer or ("b" * 64),
            inventory=logical_digest,
        )
        identity = digest(encoded(manifest).encode())
        db.execute(
            "INSERT INTO metadata VALUES(?,?,?,?)",
            (identity, corpus, encoded(manifest), encoded(counts)),
        )
        if db.execute("PRAGMA foreign_key_check").fetchone() or db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise AssertionError("Synthetic observation DB failed integrity check")
        db.commit()
    obs_path.chmod(0o600)
    return dict(id=identity, counts=counts)


class DistinctRecordSupportTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.root.chmod(0o700)

    def test_deduplication_across_slots_containers_terms_fields_and_states_with_sql_crosscheck(self):
        fp1 = "1" * 64
        fp2 = "2" * 64
        fp3 = "3" * 64
        fp4 = "4" * 64
        corpus = "c" * 64
        scope = "synthetic-scope"
        inv_digest = "d" * 64

        t1 = "https://example.org/templates/T1"
        t2 = "https://example.org/templates/T2"
        # Template 1 has two fields:
        #   field 10: nested repeated container /properties/grp~1a/items/properties/multi/items
        #   field 20: singleton /properties/single
        # Template 2 has one field:
        #   field 30: /properties/other
        #   field 40: /properties/empty (no instances for T3 / never observed)
        templates = [
            (
                1,
                t1,
                [
                    (10, "/properties/grp~1a/items/properties/multi/items", fp1),
                    (20, "/properties/single", fp2),
                ],
            ),
            (
                2,
                t2,
                [
                    (30, "/properties/other", fp3),
                ],
            ),
            (
                3,
                "https://example.org/templates/T3",
                [
                    (40, "/properties/unused", fp4),
                ],
            ),
        ]

        instances = [
            # Record 1 (T1): 20 repeated lost occurrences across 2 nested containers & 2 lost terms,
            # PLUS retained, gained, outsideBoth, uncoded, malformed, missing ALL on record 1!
            (
                1,
                {
                    "schema:isBasedOn": t1,
                    "grp/a": [
                        {
                            "multi": [{"@id": "urn:lost1"}] * 12
                            + [{"@id": "urn:lost2"}] * 8
                            + [{"@id": "urn:ret"}, {"@id": "urn:gain"}, {"@id": "urn:outside"}],
                        },
                        {
                            "multi": [
                                {"@value": "PRIVATE_FREE_TEXT_DO_NOT_LEAK"},
                                {"@id": 12345},  # malformed
                                {},  # missing
                            ],
                        },
                    ],
                    "single": {"@id": "urn:lost1"},  # ALSO lost on field 20 -> run union must stay 1, NOT 2!
                },
                t1,
            ),
            # Record 2 (T1): retained in field 10, retained in field 20
            (
                2,
                {
                    "schema:isBasedOn": t1,
                    "grp/a": [{"multi": [{"@id": "urn:ret"}, {"@id": "urn:ret"}]}],
                    "single": {"@id": "urn:ret"},
                },
                t1,
            ),
            # Record 3 (T1): cardinality mismatch (malformed) in field 10, missing in field 20
            (
                3,
                {
                    "schema:isBasedOn": t1,
                    "grp/a": {"multi": [{"@id": "urn:ret"}]},  # object instead of array -> malformed
                    "single": None,
                },
                t1,
            ),
            # Record 4 (T2): outsideBoth (NOT a loss!) on field 30
            (
                4,
                {
                    "schema:isBasedOn": t2,
                    "other": {"@id": "urn:unknown-code"},
                },
                t2,
            ),
            # Record 5 (T2): lost on field 30 (disjoint record from T1)
            (
                5,
                {
                    "schema:isBasedOn": t2,
                    "other": {"@id": "urn:lost3"},
                },
                t2,
            ),
            # Unjoined records (must count ONLY in unresolvedJoins, never in observedRecords or states!)
            (6, {"schema:isBasedOn": "https://example.org/templates/MISSING"}, None),
            (7, {"schema:isBasedOn": t1}, t2),  # conflictingTemplate
            (8, None, t1),  # missingBody
            (9, b"{not valid json", t1),  # malformed instance JSON
        ]

        obs_db = self.root / "observations.sqlite"
        _build_synthetic_obs_db(
            obs_db,
            corpus=corpus,
            scope=scope,
            logical_digest=inv_digest,
            templates=templates,
            instances=instances,
        )

        ev1 = _complete_eval(fp1, ["urn:ret", "urn:lost1", "urn:lost2"], ["urn:ret", "urn:gain"])
        ev2 = _complete_eval(fp2, ["urn:ret", "urn:lost1"], ["urn:ret"])
        ev3 = _complete_eval(fp3, ["urn:ret", "urn:lost3"], ["urn:ret"])
        ev4 = _complete_eval(fp4, ["urn:ret"], ["urn:ret"])

        run_dir = self.root / "run"
        _write_verified_run(
            run_dir,
            corpus=corpus,
            scope=scope,
            logical_digest=inv_digest,
            fields=[
                dict(field=10, fingerprint=fp1, key=t1, change="membership"),
                dict(field=20, fingerprint=fp2, key=t1, change="membership"),
                dict(field=30, fingerprint=fp3, key=t2, change="membership"),
                dict(field=40, fingerprint=fp4, key="https://example.org/templates/T3", change="unchanged"),
            ],
            evaluations=[ev1, ev2, ev3, ev4],
        )

        out_dir = self.root / "impacts"
        summary = obs.impact(obs_db, run_dir, out_dir, batch_size=2)
        att_path = out_dir / (summary["attachment"] + ".json")
        self.assertEqual(0o600, att_path.stat().st_mode & 0o777)
        raw_text = att_path.read_text(encoding="utf-8")
        self.assertNotIn("PRIVATE_FREE_TEXT_DO_NOT_LEAK", raw_text)
        payload = json.loads(raw_text)

        # Verify field 10: 20 lost occurrences from 1 record!
        f10 = payload["fields"]["10"]
        self.assertEqual(3, f10["observedRecords"])
        self.assertEqual(1, f10["losingRecords"])
        self.assertEqual(
            {"retained": 3, "lost": 20, "gained": 1, "outsideBoth": 1, "uncoded": 1, "malformed": 2, "missing": 1},
            f10["values"],
        )
        self.assertEqual(
            {"retained": 2, "lost": 1, "gained": 1, "outsideBoth": 1, "uncoded": 1, "malformed": 2, "missing": 1},
            f10["distinctRecords"],
        )
        self.assertEqual({"urn:lost1": 12, "urn:lost2": 8}, f10["lostIdentifiers"])

        # Verify field 20 & run-wide union (record 1 lost in BOTH field 10 & 20 -> union is 2: {1, 5}, NOT sum 3!)
        s = payload["summary"]
        self.assertEqual(4, s["fields"])
        self.assertEqual(3, s["fieldsWithRecords"])
        self.assertEqual(5, s["observedRecords"])  # records {1,2,3,4,5}, NOT sum(3+3+2=8)!
        self.assertEqual(2, s["recordsLosingChoices"])  # records {1,5}, NOT sum(1+1+1=3)!
        self.assertEqual(4, s["unresolvedJoins"])  # records 6,7,8,9
        self.assertEqual(
            {"retained": 2, "lost": 2, "gained": 1, "outsideBoth": 2, "uncoded": 1, "malformed": 2, "missing": 2},
            s["distinctRecords"],
        )

        # Field 40 has actual zero linked records
        f40 = payload["fields"]["40"]
        self.assertEqual(
            {"values": {}, "observedRecords": 0, "losingRecords": 0, "distinctRecords": {}, "lostIdentifiers": {}},
            f40,
        )

        # Independent SQL cross-check
        expected = _independent_sql_impact(obs_db, {10: ev1, 20: ev2, 30: ev3, 40: ev4})
        self.assertEqual(expected["summary"], s)
        for fid, exp_field in expected["fields"].items():
            self.assertEqual(exp_field, payload["fields"][str(fid)])

    def test_partial_companion_stubs_and_summary_only_batch_formats(self):
        fp_partial = "a" * 64
        fp_stub = "b" * 64
        fp_summary_side = "c" * 64
        corpus = "1" * 64
        scope = "stub-scope"
        inv_digest = "2" * 64
        t1 = "https://example.org/templates/TStub"

        obs_db = self.root / "obs_stub.sqlite"
        _build_synthetic_obs_db(
            obs_db,
            corpus=corpus,
            scope=scope,
            logical_digest=inv_digest,
            templates=[
                (
                    1,
                    t1,
                    [
                        (1, "/properties/a", fp_partial),
                        (2, "/properties/b", fp_stub),
                        (3, "/properties/c", fp_summary_side),
                    ],
                )
            ],
            instances=[
                (
                    i,
                    {
                        "schema:isBasedOn": t1,
                        "a": {"@id": "urn:x"} if i <= 3 else None,
                        "b": {"@id": "urn:y"},
                        "c": {"@id": "urn:z"} if i <= 2 else {"@value": "text"},
                    },
                    t1,
                )
                for i in range(1, 6)
            ],
        )

        # 1. Partial evaluation
        ev_partial = dict(
            fingerprint=fp_partial,
            before=_side("complete", {"urn:x": []}),
            after=_side("partial", {}),
            difference=dict(status="partial", added=None, removed=None, shared=None,
                            labelsChanged=None, metadataChanged=None, pathsChanged=None),
        )
        # 2. Large-branch companion stub (even if status erroneously claims complete with companionEvidence/inlineMode)
        ev_stub = dict(
            fingerprint=fp_stub,
            inlineMode="companion",
            before=_side("complete", {}, companionEvidence={"memberCount": 5000}),
            after=_side("complete", {}, companionEvidence={"memberCount": 4900}),
            difference=dict(status="complete", added=[], removed=[], shared=[],
                            labelsChanged=[], metadataChanged=[], pathsChanged=[]),
        )
        # 3. Summary-only side (missing 'members' mapping)
        ev_summary_side = dict(
            fingerprint=fp_summary_side,
            before=_side("complete", None, memberCount=100),
            after=_side("complete", None, memberCount=90),
            difference=dict(status="complete", added=[], removed=[], shared=[],
                            labelsChanged=[], metadataChanged=[], pathsChanged=[]),
        )

        run_dir = self.root / "stub_run"
        _write_verified_run(
            run_dir,
            corpus=corpus,
            scope=scope,
            logical_digest=inv_digest,
            fields=[
                dict(field=1, fingerprint=fp_partial, key=t1, change="unresolved"),
                dict(field=2, fingerprint=fp_stub, key=t1, change="membership"),
                dict(field=3, fingerprint=fp_summary_side, key=t1, change="membership"),
            ],
            evaluations=[ev_partial, ev_stub, ev_summary_side],
        )

        out_dir = self.root / "stub_out"
        res = obs.impact(obs_db, run_dir, out_dir)
        payload = json.loads((out_dir / (res["attachment"] + ".json")).read_text(encoding="utf-8"))

        # None of these may fabricate losses or outsideBoth!
        self.assertEqual(0, payload["summary"]["recordsLosingChoices"])
        self.assertNotIn("lost", payload["summary"]["values"])
        self.assertNotIn("outsideBoth", payload["summary"]["values"])
        self.assertEqual({"unresolved": 3, "missing": 2}, payload["fields"]["1"]["values"])
        self.assertEqual({"unresolved": 3, "missing": 2}, payload["fields"]["1"]["distinctRecords"])
        self.assertEqual({"unresolved": 5}, payload["fields"]["2"]["values"])
        self.assertEqual({"unresolved": 5}, payload["fields"]["2"]["distinctRecords"])
        self.assertEqual({"unresolved": 2, "uncoded": 3}, payload["fields"]["3"]["values"])
        self.assertEqual({"unresolved": 2, "uncoded": 3}, payload["fields"]["3"]["distinctRecords"])
        self.assertEqual(5, payload["summary"]["observedRecords"])
        self.assertEqual({"unresolved": 5, "missing": 2, "uncoded": 3}, payload["summary"]["distinctRecords"])

        # 4. Summary-only batch evaluation lacking before/after sides MUST be rejected as unsupported
        bad_run = self.root / "summary_only_batch"
        _write_verified_run(
            bad_run,
            corpus=corpus,
            scope=scope,
            logical_digest=inv_digest,
            fields=[dict(field=1, fingerprint=fp_partial, key=t1, change="membership")],
            evaluations=[dict(fingerprint=fp_partial, summary=dict(status="complete", before=100, after=90))],
        )
        with self.assertRaisesRegex(ValueError, "Unsupported evaluation format"):
            obs.impact(obs_db, bad_run, self.root / "bad_out")

    def test_bounded_batching_scale_readonly_inputs_and_cleanup(self):
        fp1 = "5" * 64
        fp2 = "6" * 64
        corpus = "7" * 64
        scope = "scale-scope"
        inv_digest = "8" * 64
        t1 = "https://example.org/templates/TScale"

        obs_db = self.root / "scale_obs.sqlite"
        with closing(sqlite3.connect(obs_db)) as db:
            db.executescript(obs.SCHEMA)
            db.execute("INSERT INTO coded_field VALUES(1, 1, '/properties/a/items', '[]', ?)", (fp1,))
            db.execute("INSERT INTO coded_field VALUES(2, 1, '/properties/b', '[]', ?)", (fp2,))
            n_records = 2500
            db.executemany("INSERT INTO record VALUES(?, 1, 'joined', NULL)", ((i,) for i in range(1, n_records + 1)))
            ans_rows = []
            for i in range(1, n_records + 1):
                # Field 1: 3 repeated slots per record across diverse overlapping states
                if i % 5 == 0:
                    ans_rows.append((i, 1, "[]", 0, "urn:lost", "coded"))
                    ans_rows.append((i, 1, "[]", 1, "urn:lost", "coded"))
                    ans_rows.append((i, 1, "[]", 2, "urn:ret", "coded"))
                elif i % 7 == 0:
                    ans_rows.append((i, 1, "[]", 0, "urn:outside", "coded"))
                    ans_rows.append((i, 1, "[]", 1, None, "missing"))
                else:
                    ans_rows.append((i, 1, "[]", 0, "urn:ret", "coded"))
                # Field 2: singleton with overlapping losses on multiples of 10 and new losses on multiples of 11
                if i % 10 == 0 or i % 11 == 0:
                    ans_rows.append((i, 2, "[]", 0, "urn:lost", "coded"))
                else:
                    ans_rows.append((i, 2, "[]", 0, "urn:ret", "coded"))
            db.executemany("INSERT INTO answer VALUES(?,?,?,?,?,?)", ans_rows)
            counts = obs.summarize(db)
            manifest = dict(scope=scope, corpus=corpus, archive="a" * 64, schema=1, importer="old", inventory=inv_digest)
            db.execute("INSERT INTO metadata VALUES(?,?,?,?)", (digest(encoded(manifest).encode()), corpus, encoded(manifest), encoded(counts)))
            db.commit()

        run_dir = self.root / "scale_run"
        ev1 = _complete_eval(fp1, ["urn:ret", "urn:lost"], ["urn:ret"])
        ev2 = _complete_eval(fp2, ["urn:ret", "urn:lost"], ["urn:ret"])
        _write_verified_run(
            run_dir,
            corpus=corpus,
            scope=scope,
            logical_digest=inv_digest,
            fields=[
                dict(field=1, fingerprint=fp1, key=t1, change="membership"),
                dict(field=2, fingerprint=fp2, key=t1, change="membership"),
            ],
            evaluations=[ev1, ev2],
        )

        # Mark ALL inputs read-only (0o400) to verify zero writes or WAL/SHM sidecars!
        ro_files = [obs_db, run_dir / "manifest.json", run_dir / "fields.jsonl", run_dir / "evaluations.jsonl"]
        before_digests = {p: file_digest(p) for p in ro_files}
        for p in ro_files:
            p.chmod(0o400)
        self.addCleanup(lambda: [p.chmod(0o600) for p in ro_files if p.exists()])

        out_small = self.root / "out_small_batch"
        out_large = self.root / "out_large_batch"
        res_small = obs.impact(obs_db, run_dir, out_small, batch_size=17)
        res_large = obs.impact(obs_db, run_dir, out_large, batch_size=4096)

        self.assertEqual(res_small, res_large)
        small_bytes = (out_small / (res_small["attachment"] + ".json")).read_bytes()
        large_bytes = (out_large / (res_large["attachment"] + ".json")).read_bytes()
        self.assertEqual(small_bytes, large_bytes)
        # No leftover temporary directories or scratch SQLite files
        self.assertEqual([res_small["attachment"] + ".json"], [p.name for p in out_small.iterdir()])
        # Input files untouched and zero sidecar files beside obs_db
        self.assertEqual(before_digests, {p: file_digest(p) for p in ro_files})
        self.assertFalse(Path(str(obs_db) + "-wal").exists())
        self.assertFalse(Path(str(obs_db) + "-shm").exists())

        # Independent SQL cross-check on all 2,500 records
        expected = _independent_sql_impact(obs_db, {1: ev1, 2: ev2})
        payload = json.loads(small_bytes.decode("utf-8"))
        self.assertEqual(expected["summary"], payload["summary"])
        for fid, exp_field in expected["fields"].items():
            self.assertEqual(exp_field, payload["fields"][str(fid)])

    def test_output_identity_repeat_tampering_rejections_and_cli_entry(self):
        fp = "9" * 64
        corpus = "a" * 64
        scope = "cli-scope"
        inv_digest = "b" * 64
        t1 = "https://example.org/templates/TCli"

        obs_db = self.root / "legacy_importer_obs.sqlite"
        _build_synthetic_obs_db(
            obs_db,
            corpus=corpus,
            scope=scope,
            logical_digest=inv_digest,
            templates=[(1, t1, [(1, "/properties/x", fp)])],
            instances=[(i, {"schema:isBasedOn": t1, "x": {"@id": "urn:lost" if i <= 5 else "urn:ret"}}, t1)
                       for i in range(1, 13)],
            importer="0" * 64,  # legacy importer digest must remain readable!
        )

        run_dir = self.root / "cli_run"
        ev = _complete_eval(fp, ["urn:ret", "urn:lost"], ["urn:ret"])
        _write_verified_run(
            run_dir,
            corpus=corpus,
            scope=scope,
            logical_digest=inv_digest,
            fields=[dict(field=1, fingerprint=fp, key=t1, change="membership")],
            evaluations=[ev],
        )

        # Invoke actual production CLI entry point
        out_dir = self.root / "cli_out"
        proc = subprocess.run(
            [
                sys.executable, "-B", str(OBS_SCRIPT), "impact",
                "--observations", str(obs_db),
                "--run", str(run_dir),
                "--output", str(out_dir),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(0, proc.returncode, proc.stderr)
        cli_summary = json.loads(proc.stdout)
        att_id = cli_summary["attachment"]
        att_file = out_dir / (att_id + ".json")
        self.assertTrue(att_file.is_file())
        self.assertEqual(0o600, att_file.stat().st_mode & 0o777)
        self.assertEqual(12, cli_summary["observedRecords"])
        self.assertEqual(5, cli_summary["recordsLosingChoices"])
        self.assertEqual({"retained": 7, "lost": 5}, cli_summary["distinctRecords"])

        # Deterministic repeat succeeds with identical attachment ID & bytes
        original_digest = file_digest(att_file)
        repeat = obs.impact(obs_db, run_dir, out_dir)
        self.assertEqual(cli_summary, repeat)
        self.assertEqual(original_digest, file_digest(att_file))

        # Reader digest binds output identity (a different reader digest yields a different attachment ID)
        payload = json.loads(att_file.read_text(encoding="utf-8"))
        manifest = json.loads((run_dir / "manifest.json").read_text())["manifest"]
        self.assertEqual(manifest["input"]["scope"], payload["inputs"]["scope"])
        self.assertEqual(manifest["corpus"], payload["inputs"]["corpus"])
        self.assertEqual(file_digest(OBS_SCRIPT), payload["inputs"]["reader"])
        legacy_inputs = dict(payload["inputs"], reader="0" * 64)
        self.assertNotEqual(att_id, digest(encoded(legacy_inputs).encode()))

        # Tampering existing attachment at same ID raises "Impact changed on repeat"
        att_file.write_text('{"tampered":true}\n', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Impact changed on repeat"):
            obs.impact(obs_db, run_dir, out_dir)

        # Non-private output directory rejected
        public_out = self.root / "public_out"
        public_out.mkdir(mode=0o755)
        public_out.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "owner-only"):
            obs.impact(obs_db, run_dir, public_out)

        # Duplicate JSON key in manifest.json rejected
        dup_run = self.root / "dup_run"
        shutil.copytree(run_dir, dup_run)
        (dup_run / "manifest.json").write_text('{"run":"' + "0" * 64 + '","run":"' + "0" * 64 + '"}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Malformed JSON"):
            obs.impact(obs_db, dup_run, self.root / "dup_out")

        # Duplicate field ID in fields.jsonl rejected
        dup_field_run = self.root / "dup_field_run"
        _write_verified_run(
            dup_field_run,
            corpus=corpus,
            scope=scope,
            logical_digest=inv_digest,
            fields=[
                dict(field=1, fingerprint=fp, key=t1, change="membership"),
                dict(field=1, fingerprint=fp, key=t1, change="membership"),
            ],
            evaluations=[ev],
        )
        with self.assertRaisesRegex(ValueError, "Duplicate field ID"):
            obs.impact(obs_db, dup_field_run, self.root / "dup_field_out")

        # Unexpected/missing evaluations rejected
        missing_eval_run = self.root / "missing_eval_run"
        _write_verified_run(
            missing_eval_run,
            corpus=corpus,
            scope=scope,
            logical_digest=inv_digest,
            fields=[dict(field=1, fingerprint=fp, key=t1, change="membership")],
            evaluations=[],
        )
        with self.assertRaisesRegex(ValueError, "Missing evaluations"):
            obs.impact(obs_db, missing_eval_run, self.root / "missing_eval_out")

        # Field identity fingerprint mismatch rejected
        wrong_fp = "f" * 64
        mismatch_run = self.root / "mismatch_run"
        _write_verified_run(
            mismatch_run,
            corpus=corpus,
            scope=scope,
            logical_digest=inv_digest,
            fields=[dict(field=1, fingerprint=wrong_fp, key=t1, change="membership")],
            evaluations=[_complete_eval(wrong_fp, ["urn:ret"], ["urn:ret"])],
        )
        with self.assertRaisesRegex(ValueError, "Field identity mismatch"):
            obs.impact(obs_db, mismatch_run, self.root / "mismatch_out")

    def test_snapshot_archive_through_usage_observations_build_and_impact(self):
        if shutil.which("zstd") is None:
            self.skipTest("zstd CLI not installed")

        t1 = "https://example.org/templates/TArchive"
        template_doc = _make_template_schema(
            t1,
            {
                "items": {
                    "type": "array",
                    "items": {
                        "properties": {
                            "assay": _field_schema("EX", "urn:root", multiple=True),
                        }
                    },
                }
            },
        )
        template_bytes = encoded(template_doc).encode("utf-8")

        entries = [
            dict(
                type="template",
                id=t1,
                status=200,
                sha256=digest(template_bytes),
                member="templates/t1.json",
            )
        ]
        members = [("templates/t1.json", template_bytes)]

        # 12 joined instances (6 losing, 6 retained; record 1 repeats lost 20x!) + 2 unjoined
        for i in range(1, 13):
            inst_id = f"https://example.org/instances/{i}"
            if i == 1:
                body = encoded({
                    "@id": inst_id,
                    "schema:isBasedOn": t1,
                    "items": [{"assay": [{"@id": "urn:lost"}] * 20}],
                }).encode("utf-8")
            elif i <= 6:
                body = encoded({
                    "@id": inst_id,
                    "schema:isBasedOn": t1,
                    "items": [{"assay": [{"@id": "urn:lost"}, {"@id": "urn:ret"}]}],
                }).encode("utf-8")
            else:
                body = encoded({
                    "@id": inst_id,
                    "schema:isBasedOn": t1,
                    "items": [{"assay": [{"@id": "urn:ret"}]}],
                }).encode("utf-8")
            member_name = f"instances/i{i}.json"
            entries.append(dict(type="instance", id=inst_id, template=t1, status=200, sha256=digest(body), member=member_name))
            members.append((member_name, body))

        # 1 missing-body instance and 1 unknown-template instance
        entries.append(dict(type="instance", id="https://example.org/instances/99", template=t1, status=404))
        unk_body = encoded({"@id": "https://example.org/instances/100", "schema:isBasedOn": "https://example.org/templates/NOPE"}).encode("utf-8")
        entries.append(dict(type="instance", id="https://example.org/instances/100", status=200, sha256=digest(unk_body), member="instances/i100.json"))
        members.append(("instances/i100.json", unk_body))

        archive_path = self.root / "synthetic.tar.zst"
        tar_buf = io.BytesIO()
        with tarfile.open(fileobj=tar_buf, mode="w") as tf:
            for name, data in [
                ("manifest.json", encoded({"formatVersion": 1}).encode("utf-8")),
                ("index.jsonl", "".join(encoded(e) + "\n" for e in entries).encode("utf-8")),
                *members,
            ]:
                info = tarfile.TarInfo(name=name)
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
        subprocess.run(
            ["zstd", "-q", "-o", str(archive_path)],
            input=tar_buf.getvalue(),
            check=True,
        )

        usage_dir = self.root / "usage"
        obs_dir = self.root / "observations"
        usage_summary = usage.build(usage_dir, "archive-scope", archive=archive_path, kinds=("template",))
        obs_summary = obs.build(usage_dir / "active.sqlite", archive_path, obs_dir)
        self.assertEqual(2, obs_summary["unresolvedJoins"])

        with closing(open_index(usage_dir / "active.sqlite")) as udb:
            field_id, fp = udb.execute("SELECT field, fingerprint FROM field_occurrence").fetchone()

        ev = _complete_eval(fp, ["urn:ret", "urn:lost"], ["urn:ret"])
        run_dir = self.root / "archive_run"
        _write_verified_run(
            run_dir,
            corpus=usage_summary["id"],
            scope="archive-scope",
            logical_digest=usage_summary["logicalDigest"],
            fields=[dict(field=field_id, fingerprint=fp, key=t1, change="membership")],
            evaluations=[ev],
        )

        impact_dir = self.root / "archive_impacts"
        res = obs.impact(obs_dir / "active.sqlite", run_dir, impact_dir)
        payload = json.loads((impact_dir / (res["attachment"] + ".json")).read_text(encoding="utf-8"))

        self.assertEqual(12, payload["summary"]["observedRecords"])
        self.assertEqual(6, payload["summary"]["recordsLosingChoices"])
        self.assertEqual(2, payload["summary"]["unresolvedJoins"])
        self.assertEqual({"retained": 11, "lost": 25}, payload["summary"]["values"])
        self.assertEqual({"retained": 11, "lost": 6}, payload["summary"]["distinctRecords"])

        expected = _independent_sql_impact(obs_dir / "active.sqlite", {field_id: ev})
        self.assertEqual(expected["summary"], payload["summary"])
        self.assertEqual(expected["fields"][field_id], payload["fields"][str(field_id)])

    def test_zero_observations_corrupt_answers_cross_corpus_and_direct_field_effects(self):
        fp = "e" * 64
        corpus = "c" * 64
        scope = "zero-scope"
        inv_digest = "i" * 64
        t1 = "https://example.org/templates/TZero"

        obs_db = self.root / "zero_obs.sqlite"
        _build_synthetic_obs_db(
            obs_db,
            corpus=corpus,
            scope=scope,
            logical_digest=inv_digest,
            templates=[(1, t1, [(1, "/properties/x", fp)])],
            instances=[],
        )
        ev = _complete_eval(fp, ["urn:a"], ["urn:a"])
        run_dir = self.root / "zero_run"
        _write_verified_run(
            run_dir,
            corpus=corpus,
            scope=scope,
            logical_digest=inv_digest,
            fields=[dict(field=1, fingerprint=fp, key=t1, change="unchanged")],
            evaluations=[ev],
        )

        out_dir = self.root / "zero_out"
        res = obs.impact(obs_db, run_dir, out_dir)
        payload = json.loads((out_dir / (res["attachment"] + ".json")).read_text(encoding="utf-8"))
        self.assertEqual(0, payload["summary"]["observedRecords"])
        self.assertEqual(0, payload["summary"]["fieldsWithRecords"])
        self.assertEqual(0, payload["summary"]["recordsLosingChoices"])
        self.assertEqual({}, payload["summary"]["values"])
        self.assertEqual({}, payload["summary"]["distinctRecords"])
        self.assertEqual(
            {"values": {}, "observedRecords": 0, "losingRecords": 0, "distinctRecords": {}, "lostIdentifiers": {}},
            payload["fields"]["1"],
        )

        # Cross-corpus and non-template runs must be rejected
        other_corpus_run = self.root / "other_corpus_run"
        _write_verified_run(
            other_corpus_run,
            corpus="f" * 64,
            scope=scope,
            logical_digest=inv_digest,
            fields=[dict(field=1, fingerprint=fp, key=t1, change="unchanged")],
            evaluations=[ev],
        )
        with self.assertRaisesRegex(ValueError, "corpus"):
            obs.impact(obs_db, other_corpus_run, self.root / "other_corpus_out")

        elem_run = self.root / "elem_run"
        _write_verified_run(
            elem_run,
            corpus=corpus,
            scope=scope,
            logical_digest=inv_digest,
            fields=[dict(field=1, fingerprint=fp, key=t1, change="unchanged")],
            evaluations=[ev],
            kind="element",
        )
        with self.assertRaisesRegex(ValueError, "template replay"):
            obs.impact(obs_db, elem_run, self.root / "elem_out")

        # Corrupt answer statuses and coded rows without IRI must fail closed
        with closing(sqlite3.connect(":memory:")) as mem:
            mem.executescript(obs.SCHEMA)
            mem.execute("INSERT INTO record VALUES(1, 1, 'joined', NULL)")
            mem.execute("INSERT INTO coded_field VALUES(1, 1, '/properties/x', '[]', ?)", (fp,))
            mem.execute("INSERT INTO answer VALUES(1, 1, '[]', 0, NULL, 'futureBadStatus')")
            with self.assertRaisesRegex(ValueError, "Unsupported answer status"):
                obs.field_effects(mem, 1, ev)

        with closing(sqlite3.connect(":memory:")) as mem:
            mem.executescript(obs.SCHEMA)
            mem.execute("INSERT INTO record VALUES(1, 1, 'joined', NULL)")
            mem.execute("INSERT INTO coded_field VALUES(1, 1, '/properties/x', '[]', ?)", (fp,))
            mem.execute("INSERT INTO answer VALUES(1, 1, '[]', 0, '', 'coded')")
            with self.assertRaisesRegex(ValueError, "missing a valid IRI"):
                obs.field_effects(mem, 1, ev)

        # Direct field_effects caller using a custom __contains__ membership container (like cedar_ontology_delta.Identifiers)
        class CustomContains:
            def __init__(self, items):
                self._items = set(items)

            def __contains__(self, item):
                return item in self._items

        with closing(sqlite3.connect(":memory:")) as mem:
            mem.executescript(obs.SCHEMA)
            mem.execute("INSERT INTO record VALUES(1, 1, 'joined', NULL)")
            mem.execute("INSERT INTO coded_field VALUES(1, 1, '/properties/x', '[]', ?)", (fp,))
            mem.executemany(
                "INSERT INTO answer VALUES(1, 1, '[]', ?, ?, 'coded')",
                [(0, "urn:lost"), (1, "urn:lost"), (2, "urn:ret")],
            )
            custom_eval = dict(
                before=dict(status="complete", members=CustomContains(["urn:lost", "urn:ret"])),
                after=dict(status="complete", members=CustomContains(["urn:ret"])),
            )
            data, lost = obs.field_effects(mem, 1, custom_eval)
            self.assertEqual({1}, lost)
            self.assertEqual({"lost": 2, "retained": 1}, data["values"])
            self.assertEqual({"lost": 1, "retained": 1}, data["distinctRecords"])
            self.assertEqual(1, data["observedRecords"])
            self.assertEqual(1, data["losingRecords"])


if __name__ == "__main__":
    unittest.main()
