#!/usr/bin/env python3
"""Replay a release change over a private usage index. No writes to the source catalog or artifacts."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile

import cedar_large_branch_impact as large_impact
from cedar_usage_index import digest, encoded, file_digest, logical_digest, open_index

MAIN = "org.metadatacenter.terms.research.ResearchReplay"


def snapshot(catalog, acronym, version):
    with closing(open_index(catalog)) as db:
        row = db.execute("""SELECT version_id,file_path,file_hash,submission_id,released_at
                            FROM snapshot WHERE acronym=? AND version_id=?""", (acronym, version)).fetchone()
    if not row:
        raise ValueError(f"Expected an exact version ID for {acronym}")
    return dict(acronym=acronym, version=row[0], sqlite=file_digest(catalog.parent / row[1]),
                source=row[2], submission=row[3], released=row[4])


@contextmanager
def evaluator(jar, catalog, allowed):
    with subprocess.Popen(["java", "-cp", str(jar), MAIN, str(catalog), *sorted(allowed)],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8") as worker:
        def request(**payload):
            worker.stdin.write(encoded(payload) + "\n")
            worker.stdin.flush()
            response = worker.stdout.readline()
            if not response:
                raise RuntimeError("Research evaluator stopped before returning a result")
            return json.loads(response)
        try:
            yield request
        finally:
            worker.stdin.close()
        if worker.wait():
            raise RuntimeError("Research evaluator failed")


def occurrences(db, acronym, kind):
    db.row_factory = sqlite3.Row
    return db.execute("""
        SELECT r.key,r.status,r.sha256,f.field,f.pointer,f.name,f.fingerprint,f.constraints_json,
            EXISTS (SELECT 1 FROM constraint_source p WHERE p.field=f.field AND p.acronym=?
                    AND p.binding!='declared') floating
        FROM field_occurrence f JOIN artifact_revision r USING(revision)
        WHERE r.kind=? AND f.field IN (SELECT field FROM constraint_source WHERE acronym=?)
        ORDER BY f.fingerprint,r.key,f.pointer
    """, (acronym, kind, acronym))


def classification(result, floating):
    diff = result["difference"]
    if diff["status"] != "complete":
        return "unresolved"
    if not floating:
        return "pinned"
    if diff["added"] or diff["removed"]:
        return "membership"
    if diff["labelsChanged"] or diff["pathsChanged"] or diff["metadataChanged"]:
        return "metadataOrPath"
    return "unchanged"


def _large_classification(response, floating):
    summary = response["summary"]
    if summary["status"] != "complete" or response.get("inlineMode") == "limit_exceeded":
        return "unresolved"
    if not floating:
        return "pinned"
    if summary.get("added") or summary.get("removed"):
        return "membership"
    if summary.get("labelsChanged") or summary.get("pathsChanged") or summary.get("metadataChanged"):
        return "metadataOrPath"
    return "unchanged"


def replay(db, directory, manifest, engine):
    totals = Counter()
    artifacts = defaultdict(set)
    defaults = Counter()
    diagnostics = {side: Counter() for side in ("before", "after")}
    changed_terms = {key: Counter() for key in ("added", "removed")}
    definitions = 0
    upgrades = 0
    previous = None
    with (directory / "fields.jsonl").open("w") as fields, (directory / "evaluations.jsonl").open("w") as evaluations:
        for record in occurrences(db, manifest["acronym"], manifest["kind"]):
            row = dict(record)
            raw = row.pop("constraints_json")
            if previous != row["fingerprint"]:
                previous = row["fingerprint"]
                definition = json.loads(raw)
                default = definition.get("defaultValue")
                iri = default.get("termUri") if isinstance(default, dict) else None
                simulation = {}
                if manifest.get("upgradePinsFor"):
                    simulation["upgradePinsFor"] = manifest["upgradePinsFor"]
                result = engine(constraints=definition, before=manifest["before"], after=manifest["after"],
                                policy=manifest["policy"], probes=[iri] if isinstance(iri, str) and iri else [],
                                **simulation)
                upgraded = False
                if simulation:
                    name = manifest["acronym"]
                    upgraded = any(s["acronym"] == name and s["declared"] == manifest["before"][name]
                                   and s["resolved"] == manifest["after"][name] for s in result["after"]["sources"])
                evaluations.write(encoded(dict(fingerprint=previous, **result)) + "\n")
                definitions += 1
                outcome = "none" if default is None else "unresolved"
                if isinstance(iri, str) and iri:
                    outcome = " -> ".join(result[side]["checks"][iri]["decision"] for side in ("before", "after"))
            upgrades += int(upgraded)
            change = classification(result, row["floating"] or upgraded)
            for side, counts in diagnostics.items():
                counts.update({msg.split(":", 1)[0] for msg in result[side].get("diagnostics", [])})
            if change == "membership":
                for key, counts in changed_terms.items():
                    counts.update(result["difference"][key])
            totals[change] += 1
            defaults[outcome] += 1
            artifacts[change].add(row["key"])
            fields.write(encoded(dict(**row, change=change, default=outcome)) + "\n")
    if not definitions:
        raise ValueError("No matching fields in this corpus and artifact kind")
    return dict(definitions=definitions, fields=sum(totals.values()), byChange=dict(totals), simulatedPinFields=upgrades,
                distinctArtifacts=len(set.union(*artifacts.values())),
                artifactsByChange={k: len(v) for k, v in artifacts.items()}, defaults=dict(defaults),
                fieldDiagnostics={k: dict(v) for k, v in diagnostics.items()},
                distinctChangedTerms={k: len(v) for k, v in changed_terms.items()}, observations="not measured")


def _update_delta_terms(evidence_dir: Path, terms: sqlite3.Connection) -> None:
    """Deduplicate across definitions on disk in bounded batches. A repeated field does not repeat the scan."""
    batch: list[tuple[str, str]] = []
    for key in ("added", "removed"):
        with (evidence_dir / f"{key}.jsonl").open(encoding="utf-8") as stream:
            for line in stream:
                batch.append((key, json.loads(line)))
                if len(batch) >= 8192:
                    terms.executemany("INSERT OR IGNORE INTO delta VALUES (?,?)", batch)
                    terms.commit()
                    batch.clear()
    if batch:
        terms.executemany("INSERT OR IGNORE INTO delta VALUES (?,?)", batch)
        terms.commit()


def _replay_large(
    db,
    stage: Path,
    scratch: Path,
    manifest: dict,
    engine,
    limits: dict,
    companion_evidence: bool,
    keep_evidence_for_observations: bool,
    large_ontologies: bool,
):
    totals = Counter()
    artifacts = defaultdict(set)
    defaults = Counter()
    diagnostics = {side: Counter() for side in ("before", "after")}
    counted_definition = None
    inline_modes = Counter()
    definitions = 0
    upgrades = 0
    previous = None
    response = None
    upgraded = False
    outcome = "none"
    current_evidence_dir: Path | None = None
    field_to_evidence: dict[str, Path] = {}
    field_fingerprints: dict[int, str] = {}

    evidence_base = (stage / "evidence") if companion_evidence else (scratch / "evidence")
    evidence_base.mkdir(parents=True, exist_ok=True, mode=0o700)
    export_tmp = scratch / "export.jsonl"

    fields_path = stage / "fields.jsonl"
    evals_path = stage / "evaluations.jsonl"
    fields_path.touch(mode=0o600)
    evals_path.touch(mode=0o600)

    with (fields_path.open("w", encoding="utf-8") as fields_fh, evals_path.open("wb") as evals_fh,
          closing(sqlite3.connect(scratch / "delta.sqlite")) as terms):
        terms.execute("CREATE TABLE delta (kind TEXT, iri TEXT, PRIMARY KEY(kind,iri)) WITHOUT ROWID")
        for record in occurrences(db, manifest["acronym"], manifest["kind"]):
            row = dict(record)
            raw = row.pop("constraints_json")
            if not isinstance(raw, str) or digest(raw.encode()) != row["fingerprint"]:
                raise ValueError("Constraint fingerprint mismatch")
            if previous != row["fingerprint"]:
                # Clean up previous definition's scratch evidence if neither companion nor observations need it.
                if current_evidence_dir is not None and not companion_evidence and not keep_evidence_for_observations:
                    shutil.rmtree(current_evidence_dir, ignore_errors=True)
                previous = row["fingerprint"]
                definition = json.loads(raw)
                default = definition.get("defaultValue")
                iri = default.get("termUri") if isinstance(default, dict) else None
                simulation = {}
                if manifest.get("upgradePinsFor"):
                    simulation["upgradePinsFor"] = manifest["upgradePinsFor"]
                current_evidence_dir = evidence_base / previous
                if export_tmp.exists():
                    export_tmp.unlink()
                large_opts = dict(
                    exportPath=str(export_tmp),
                    evidenceDir=str(current_evidence_dir),
                    fingerprint=previous,
                    scope=manifest["input"].get("scope"),
                    corpus=manifest["corpus"],
                    maxMembers=limits["max_members"],
                    maxPathDepth=limits["max_path_depth"],
                    maxTempBytes=limits["max_temp_bytes"],
                    timeoutMillis=limits["timeout_seconds"] * 1000,
                    sqliteCacheKib=limits["sqlite_cache_kib"],
                    inlineMemberLimit=limits["inline_member_limit"],
                    publishCompanion=bool(companion_evidence),
                    largeOntologies=bool(large_ontologies),
                )
                response = engine(
                    constraints=definition,
                    before=manifest["before"],
                    after=manifest["after"],
                    policy=manifest["policy"],
                    probes=[iri] if isinstance(iri, str) and iri else [],
                    largeBranch=large_opts,
                    **simulation,
                )
                if response.get("fingerprint") != previous:
                    raise ValueError("Evaluator returned a different constraint fingerprint")
                expected_mode = large_impact.comparison_mode(bool(large_ontologies))
                if "mode" in response and response.get("mode") != expected_mode:
                    raise ValueError(
                        f"Evaluator returned mismatched mode {response.get('mode')!r} (expected {expected_mode!r})"
                    )
                large_impact.append_file_bytes(export_tmp, evals_fh)
                export_tmp.unlink(missing_ok=True)
                summary = response["summary"]
                inline_modes[response["inlineMode"]] += 1
                upgraded = False
                if simulation:
                    name = manifest["acronym"]
                    upgraded = any(
                        s["acronym"] == name and s["declared"] == manifest["before"][name]
                        and s["resolved"] == manifest["after"][name]
                        for s in summary["sides"]["after"]["sources"]
                    )
                definitions += 1
                if default is None:
                    outcome = "none"
                elif not (isinstance(iri, str) and iri) or response["inlineMode"] == "limit_exceeded":
                    outcome = "unresolved"
                else:
                    outcome = summary["defaultCheck"]["status"]

            assert response is not None and current_evidence_dir is not None
            summary = response["summary"]
            upgrades += int(upgraded)
            change = _large_classification(response, row["floating"] or upgraded)
            for side, counts in diagnostics.items():
                side_diags = list(summary["sides"][side].get("diagnostics", []))
                if response["inlineMode"] == "limit_exceeded":
                    side_diags.append("Inline evaluation member limit exceeded")
                counts.update({msg.split(":", 1)[0] for msg in side_diags})
            if change == "membership" and counted_definition != previous:
                _update_delta_terms(current_evidence_dir, terms)
                counted_definition = previous
            totals[change] += 1
            defaults[outcome] += 1
            artifacts[change].add(row["key"])
            field_to_evidence[str(row["field"])] = current_evidence_dir
            field_fingerprints[row["field"]] = previous
            field_row = dict(**row, change=change, default=outcome)
            if companion_evidence:
                field_row["companionEvidence"] = f"evidence/{previous}"
                field_row["inlineMode"] = response["inlineMode"]
                field_row["counts"] = {
                    k: summary.get(k)
                    for k in ("before", "after", "added", "removed", "shared", "labelsChanged", "pathsChanged", "metadataChanged")
                }
            fields_fh.write(encoded(field_row) + "\n")

        distinct_terms = {"added": 0, "removed": 0}
        distinct_terms.update(terms.execute("SELECT kind,count(*) FROM delta GROUP BY kind"))

    if current_evidence_dir is not None and not companion_evidence and not keep_evidence_for_observations:
        shutil.rmtree(current_evidence_dir, ignore_errors=True)
    if not definitions:
        raise ValueError("No matching fields in this corpus and artifact kind")

    stats = dict(
        definitions=definitions,
        fields=sum(totals.values()),
        byChange=dict(totals),
        simulatedPinFields=upgrades,
        distinctArtifacts=len(set.union(*artifacts.values())),
        artifactsByChange={k: len(v) for k, v in artifacts.items()},
        defaults=dict(defaults),
        fieldDiagnostics={k: dict(v) for k, v in diagnostics.items()},
        distinctChangedTerms=distinct_terms,
        inlineModes=dict(inline_modes),
        mode=large_impact.comparison_mode(bool(large_ontologies)),
        largeOntologies=bool(large_ontologies),
        observations="not measured",
    )
    return stats, field_to_evidence, field_fingerprints


def _is_sqlite_file(path: Path) -> bool:
    with path.open("rb") as fh:
        return fh.read(16) == b"SQLite format 3\x00"


def run(
    database,
    catalog,
    jar,
    output,
    acronym,
    baseline,
    candidate,
    policy,
    kind,
    fixed,
    upgrade_baseline_pins=False,
    *,
    large_branches=False,
    large_ontologies=False,
    companion_evidence=False,
    staged_candidate=None,
    observations=None,
    max_members=None,
    max_path_depth=None,
    max_temp_bytes=None,
    timeout_seconds=None,
    inline_member_limit=None,
    sqlite_cache_kib=None,
    java_max_heap=None,
):
    if large_ontologies and not large_branches:
        raise ValueError("Pass --large-branches to use --large-ontologies")
    large_only_used = any(
        val is not None
        for val in (
            staged_candidate,
            observations,
            max_members,
            max_path_depth,
            max_temp_bytes,
            timeout_seconds,
            inline_member_limit,
            sqlite_cache_kib,
            java_max_heap,
        )
    ) or bool(companion_evidence)
    if large_only_used and not large_branches:
        raise ValueError("Pass --large-branches to use large-branch, companion-evidence, staged-candidate, observation, or limit options")

    output.mkdir(parents=True, exist_ok=True, mode=0o700)
    if output.stat().st_mode & 0o077 or output.stat().st_uid != os.getuid():
        raise ValueError("Use an owner-only run directory")
    before = dict(fixed)
    if len(before) != len(fixed):
        raise ValueError("Duplicate fixed release")
    if acronym in before:
        raise ValueError("Changed vocabulary also specified as fixed")
    before[acronym] = baseline
    after = {**before, acronym: candidate}

    if not large_branches:
        with closing(open_index(database)) as db, tempfile.TemporaryDirectory(dir=output) as tmp:
            corpus, info, summary = db.execute("SELECT id,manifest,summary FROM corpus").fetchone()
            # Retain provenance for declared pins, including any explicitly simulated upgrade.
            releases = set(before.items()) | set(after.items())
            # A pinned companion needs no floating assignment. Only include pins from
            # fields in this replay, never from unrelated revisions or artifact kinds.
            releases.update(db.execute("""SELECT DISTINCT acronym,version FROM usage
              WHERE artifact_kind=? AND binding='declared' AND acronym IS NOT NULL
              AND field IN (SELECT field FROM constraint_source WHERE acronym=?)""", (kind, acronym)))

            def identities():
                rows = []
                for name, version in sorted(releases):
                    try:
                        rows.append(snapshot(catalog, name, version))
                    except (ValueError, FileNotFoundError):
                        if (name, version) in before.items() or (name, version) in after.items():
                            raise
                        rows.append(dict(acronym=name, version=version, unavailable=True))
                return rows

            manifest = dict(corpus=corpus, input=json.loads(info), inventory=json.loads(summary),
                            acronym=acronym, kind=kind, before=before, after=after, policy=policy,
                            snapshots=identities(), evaluator=file_digest(jar), runner=file_digest(Path(__file__)),
                            scenario="simulate unpinned and floating sources, preserve declared releases")
            if upgrade_baseline_pins:
                if baseline == candidate:
                    raise ValueError("Pin simulation requires distinct releases")
                manifest.update(upgradePinsFor=acronym,
                                scenario="simulate floating sources and upgrade exact baseline pins for the changed vocabulary")
            run_id = digest(encoded(manifest).encode())
            stage = Path(tmp)
            with evaluator(jar, catalog, {name for name, _ in releases}) as engine:
                stats = replay(db, stage, manifest, engine)
            stats["complete"] = (manifest["inventory"]["status"] == "complete"
                                 and not stats["byChange"].get("unresolved"))
            if identities() != manifest["snapshots"] or file_digest(jar) != manifest["evaluator"]:
                raise ValueError("Inputs changed during replay")
            hashes = {p.name: file_digest(p) for p in stage.glob("*.jsonl")}
            report = dict(run=run_id, manifest=manifest, results=hashes, summary=stats)
            (stage / "manifest.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
            target = output / run_id
            if target.exists():
                if (json.loads((target / "manifest.json").read_text()) != report
                        or any(file_digest(target / k) != v for k, v in hashes.items())):
                    raise ValueError("Inconsistent result for identical inputs")
            else:
                os.replace(stage, target)
        return dict(run=run_id, **stats)

    # Explicit opt-in bounded-memory large branch & direct-child value-set path
    limits = large_impact.resolve_limits(
        max_members=max_members,
        max_path_depth=max_path_depth,
        max_temp_bytes=max_temp_bytes,
        timeout_seconds=timeout_seconds,
        inline_member_limit=inline_member_limit,
        sqlite_cache_kib=sqlite_cache_kib,
        java_max_heap=java_max_heap,
    )
    database = database.resolve(strict=True)
    database_sha = file_digest(database)
    catalog_resolved = catalog.resolve(strict=True)
    catalog_sha_before = file_digest(catalog_resolved)
    obs_resolved = observations.resolve(strict=True) if observations is not None else None
    obs_sha_before = file_digest(obs_resolved) if obs_resolved is not None else None

    with closing(open_index(database)) as db, tempfile.TemporaryDirectory(dir=output) as tmp:
        tmp_root = Path(tmp)
        os.chmod(tmp_root, 0o700)
        stage = tmp_root / "run"
        scratch = tmp_root / "scratch"
        stage.mkdir(mode=0o700)
        scratch.mkdir(mode=0o700)

        staged_info = None
        effective_catalog = catalog_resolved
        if staged_candidate is not None:
            overlay_path = scratch / "comparison.sqlite"
            staged_info = large_impact.staged_overlay(
                catalog_resolved, staged_candidate, acronym, baseline, candidate, overlay_path
            )
            effective_catalog = overlay_path

        corpus, info, summary = db.execute("SELECT id,manifest,summary FROM corpus").fetchone()
        if logical_digest(db) != json.loads(summary)["logicalDigest"] or digest(encoded(json.loads(info)).encode()) != corpus:
            raise ValueError("Usage index does not match its recorded inventory or corpus")
        releases = set(before.items()) | set(after.items())
        releases.update(db.execute("""SELECT DISTINCT acronym,version FROM usage
          WHERE artifact_kind=? AND binding='declared' AND acronym IS NOT NULL
          AND field IN (SELECT field FROM constraint_source WHERE acronym=?)""", (kind, acronym)))

        def identities():
            rows = []
            for name, version in sorted(releases):
                try:
                    rows.append(snapshot(effective_catalog, name, version))
                except (ValueError, FileNotFoundError):
                    if (name, version) in before.items() or (name, version) in after.items():
                        raise
                    rows.append(dict(acronym=name, version=version, unavailable=True))
            return rows

        snaps = identities()
        evaluator_sha = file_digest(jar)
        runner_sha = file_digest(Path(__file__))
        adapter_sha = file_digest(Path(large_impact.__file__))
        effective_catalog_sha = file_digest(effective_catalog)
        mode = large_impact.comparison_mode(bool(large_ontologies))
        budgets = large_impact.effective_budgets(limits, large_ontologies=bool(large_ontologies))
        ordered_inputs: dict = dict(
            databaseSha256=database_sha,
            catalogSha256=effective_catalog_sha,
            fixed=[[k, before[k]] for k in sorted(before) if k != acronym],
            releases=[[s["acronym"], s["version"]] for s in snaps],
        )
        if obs_sha_before is not None:
            ordered_inputs["observationsSha256"] = obs_sha_before
        if staged_info is not None:
            ordered_inputs["stagedCandidate"] = staged_info
        worker = dict(
            mainClass=MAIN,
            evaluatorSha256=evaluator_sha,
            runnerSha256=runner_sha,
            adapterSha256=adapter_sha,
            mode=mode,
        )

        manifest = dict(
            corpus=corpus,
            input=json.loads(info),
            inventory=json.loads(summary),
            acronym=acronym,
            kind=kind,
            before=before,
            after=after,
            policy=policy,
            snapshots=snaps,
            evaluator=evaluator_sha,
            runner=runner_sha,
            adapter=adapter_sha,
            catalogSha256=effective_catalog_sha,
            scenario="simulate unpinned and floating sources, preserve declared releases",
            largeBranch=dict(
                enabled=True,
                largeOntologies=bool(large_ontologies),
                mode=mode,
                companionEvidence=bool(companion_evidence),
                limits=limits,
                effectiveBudgets=budgets,
                worker=worker,
                orderedInputs=ordered_inputs,
            ),
        )
        if staged_info is not None:
            manifest["stagedCandidate"] = staged_info
        if obs_sha_before is not None:
            manifest["observations"] = dict(sha256=obs_sha_before)
        if upgrade_baseline_pins:
            if baseline == candidate:
                raise ValueError("Pin simulation requires distinct releases")
            manifest.update(
                upgradePinsFor=acronym,
                scenario="simulate floating sources and upgrade exact baseline pins for the changed vocabulary",
            )

        run_id = digest(encoded(manifest).encode())
        with large_impact.large_branch_evaluator(
            jar,
            effective_catalog,
            {name for name, _ in releases},
            limits["java_max_heap"],
            large_ontologies=bool(large_ontologies),
        ) as engine:
            stats, field_to_evidence, field_fingerprints = _replay_large(
                db, stage, scratch, manifest, engine, limits,
                bool(companion_evidence), obs_resolved is not None,
                bool(large_ontologies),
            )

        if obs_resolved is not None:
            obs_meta = None
            if _is_sqlite_file(obs_resolved):
                obs_jsonl = scratch / "observations.jsonl"
                obs_meta = large_impact.export_sqlite_observations_for_fields(
                    obs_resolved, manifest, field_fingerprints, obs_jsonl
                )
            else:
                obs_jsonl = obs_resolved
                obs_meta = dict(sourceKind="synthetic_jsonl", sha256=obs_sha_before)
            obs_report = large_impact.evaluate_batch_observations(
                jar, field_to_evidence, obs_jsonl, effective_catalog, limits["java_max_heap"]
            )
            obs_payload = dict(inputs=obs_meta, impact=obs_report)
            obs_out = stage / "observations_impact.json"
            obs_out.touch(mode=0o600)
            obs_out.write_text(json.dumps(obs_payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            stats["observations"] = dict(
                status=obs_report["status"],
                unresolvedJoins=obs_meta.get("unresolvedJoins"),
                unknownFieldSlots=obs_report["unknownFieldSlots"],
                vocabularyPresenceChecked=obs_report["vocabularyPresenceChecked"],
                distinctObservedRecords=obs_report["distinctObservedRecords"],
                confirmedLosingRecords=obs_report["confirmedLosingRecords"],
                distinctLosingRecords=obs_report["distinctLosingRecords"],
                confirmedAffectedRecords=obs_report["confirmedAffectedRecords"],
                distinctAffectedRecords=obs_report["distinctAffectedRecords"],
                occurrenceCounts=obs_report["occurrenceCounts"],
                recordCountsByCategory=obs_report["recordCountsByCategory"],
                affectedFields=obs_report["affectedFields"],
            )

        stats["complete"] = (
            manifest["inventory"]["status"] == "complete"
            and not stats["byChange"].get("unresolved")
        )

        # Verify every input remained immutable throughout the replay
        if (
            file_digest(database) != database_sha
            or file_digest(catalog_resolved) != catalog_sha_before
            or identities() != manifest["snapshots"]
            or file_digest(jar) != manifest["evaluator"]
            or (obs_resolved is not None and file_digest(obs_resolved) != obs_sha_before)
        ):
            raise ValueError("Inputs changed during replay")
        if staged_candidate is not None and staged_info is not None:
            large_impact.verify_staged_candidate_unchanged(staged_candidate, acronym, candidate, staged_info)

        hashes = {p.name: file_digest(p) for p in sorted(stage.glob("*.jsonl"))}
        companion_hashes = large_impact.collect_companion_digests(stage)
        report = dict(run=run_id, manifest=manifest, results=hashes, summary=stats)
        if companion_hashes:
            report["companionResults"] = companion_hashes
        manifest_file = stage / "manifest.json"
        manifest_file.touch(mode=0o600)
        manifest_file.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")

        target = output / run_id
        if target.exists():
            if (
                json.loads((target / "manifest.json").read_text(encoding="utf-8")) != report
                or any(file_digest(target / k) != v for k, v in hashes.items())
                or large_impact.collect_companion_digests(target) != companion_hashes
            ):
                raise ValueError("Inconsistent result for identical inputs")
        else:
            os.replace(stage, target)

    return dict(run=run_id, **stats)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("database", "catalog", "jar", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    for key in ("acronym", "baseline", "candidate"):
        parser.add_argument("--" + key, required=True)
    parser.add_argument("--policy", choices=["DESCENDANTS", "INCLUSIVE"], required=True)
    parser.add_argument("--kind", choices=["template", "element", "field"], default="template")
    parser.add_argument("--fixed", nargs=2, action="append", default=[], metavar=("ACRONYM", "VERSION"))
    parser.add_argument("--upgrade-baseline-pins", action="store_true",
                        help="Also simulate moving exact baseline pins of the selected vocabulary to the candidate")
    parser.add_argument("--large-branches", action="store_true",
                        help="Opt in to the bounded-memory Java engine for large branches and direct-child value sets")
    parser.add_argument("--large-ontologies", action="store_true",
                        help="Opt in to bounded whole-ontology and mixed-source expansion above 25,000 concepts (requires --large-branches)")
    parser.add_argument("--companion-evidence", action="store_true",
                        help="Retain verified companion evidence.sqlite and delta files per definition (requires --large-branches)")
    parser.add_argument("--staged-candidate", type=Path, default=None,
                        help="Isolated staged candidate directory containing catalog.sqlite to overlay read-only (requires --large-branches)")
    parser.add_argument("--observations", type=Path, default=None,
                        help="Scoped cedar_observations.py SQLite database or NDJSON stream (requires --large-branches)")
    parser.add_argument("--max-members", type=int, default=None, help="Maximum witness count per side (requires --large-branches)")
    parser.add_argument("--max-path-depth", type=int, default=None, help="Maximum traversal path depth (requires --large-branches)")
    parser.add_argument("--max-temp-bytes", type=int, default=None, help="Maximum temp/evidence disk bytes (requires --large-branches)")
    parser.add_argument("--timeout-seconds", type=int, default=None, help="Per-definition timeout in seconds (requires --large-branches)")
    parser.add_argument("--inline-member-limit", type=int, default=None,
                        help="Max members per side materialized inline in evaluations.jsonl (requires --large-branches)")
    parser.add_argument("--sqlite-cache-kib", type=int, default=None, help="SQLite cache size in KiB (requires --large-branches)")
    parser.add_argument("--java-max-heap", default=None, help="Bounded JVM heap size e.g. 256m (requires --large-branches)")
    try:
        print(encoded(run(**vars(parser.parse_args()))))
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
