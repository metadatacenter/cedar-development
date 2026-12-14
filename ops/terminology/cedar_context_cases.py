#!/usr/bin/env python3
"""Compile one prediction task over CEDAR's usage index, coded observations and exact
permitted-answer evidence into cases for the contextual recommendation engine.

The compiler keeps four kinds of answer apart. An offered answer is not observed in this data. A
permitted answer is a member of one complete side of a verified research replay run. A recorded
answer is a coded observation. A scientifically appropriate answer is not assessed. Cases are
recorded answers that are also permitted, and every other occurrence is counted in an ordered
attrition ledger. Output is private and atomic, and stdout carries aggregate counts only.

  keygen    create the private key that makes exported identifiers opaque
  pin       fill a draft task's identities from the exact inputs
  validate  check a task against its inputs without compiling cases
  build     compile cases, ledger and engine inputs into a private build directory
  inspect   print a verified build's ledger and summary
  verify    detect tampered outputs and, given the inputs, stale ones
  replay    run the engine's baseline and experiment modes on a verified build
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from cedar_case_evidence import engine_evidence, engine_id, load_run, read_definitions  # noqa: E402
from cedar_case_groups import Keys, commitment, keygen, load_key, load_map, predict_split  # noqa: E402
from cedar_case_join import (TARGET, FieldBinding, RevisionBinding, answer_equal_context,  # noqa: E402
                             compile_cases, context_summary, relation)
from cedar_case_task import TaskError, parse, strict_json  # noqa: E402
from cedar_observations import private, steps  # noqa: E402
from cedar_usage_index import digest, encoded, file_digest, open_index, pointer_key  # noqa: E402

BUILD_FORMAT = "cedar-context-build"
SOURCES = ("cedar_context_cases.py", "cedar_case_task.py", "cedar_case_evidence.py", "cedar_case_join.py",
           "cedar_case_groups.py", "cedar_observations.py", "cedar_usage_index.py", "cedar_research_index.py")
ENGINE_TIMEOUT_SECONDS = 3600


@dataclass
class Bound:
    """A task resolved against its exact inputs."""
    task: object
    usage: dict
    observations: dict
    revisions: list
    bindings: list
    target: object
    runs: dict
    chosen: dict
    maps: dict
    records: dict


def _one(db, sql, what):
    rows = db.execute(sql).fetchall()
    if len(rows) != 1:
        raise TaskError("INVALID_INPUT", f"{what} must hold exactly one row")
    return rows[0]


def _identities(usage_db, obs_db):
    corpus, manifest_text, summary_text = _one(usage_db, "SELECT id,manifest,summary FROM corpus", "The usage corpus")
    manifest, summary = strict_json(manifest_text, "usage manifest"), strict_json(summary_text, "usage summary")
    if corpus != digest(encoded(manifest).encode()):
        raise TaskError("INVALID_INPUT", "The usage index identity does not match its manifest")
    identity, obs_corpus, info_text, counts_text = _one(obs_db, "SELECT id,corpus,manifest,counts FROM metadata",
                                                        "Observation metadata")
    info = strict_json(info_text, "observation manifest")
    if identity != digest(encoded(info).encode()):
        raise TaskError("INVALID_INPUT", "The observation identity does not match its manifest")
    if (obs_corpus != corpus or info.get("corpus") != corpus or info.get("scope") != manifest.get("scope")
            or info.get("archive") != manifest.get("archive") or info.get("schema") != 1
            or info.get("inventory") != summary.get("logicalDigest")):
        raise TaskError("WRONG_SNAPSHOT", "The observations were not imported from this usage index's snapshot")
    return (dict(corpus=corpus, logicalDigest=summary["logicalDigest"], scope=manifest["scope"]),
            dict(identity=identity, unresolvedJoins=strict_json(counts_text, "observation counts").get("unresolvedJoins")))


def _revision(usage_db, obs_db, spec, where):
    row = usage_db.execute("SELECT revision,sha256 FROM artifact_revision WHERE kind='template' AND key=?",
                           (spec.key,)).fetchone()
    if row is None or row[1] is None:
        raise TaskError("UNKNOWN_REVISION", f"{where} is not a template revision in the usage index")
    if spec.sha256 is not None and spec.sha256 != row[1]:
        raise TaskError("STALE_REVISION", f"{where} differs from the pinned template revision")
    revision = row[0]

    def field(ref, name):
        found = usage_db.execute("SELECT field,fingerprint FROM field_occurrence WHERE revision=? AND pointer=?",
                                 (revision, ref.pointer)).fetchone()
        if found is None:
            raise TaskError("UNKNOWN_FIELD", f"{where} has no field at the pointer given for {name}")
        number, fingerprint = found
        if ref.fingerprint is not None and ref.fingerprint != fingerprint:
            raise TaskError("STALE_FIELD", f"{where}: the {name} field's constraint definition changed")
        path = tuple(steps(ref.pointer))
        coded = obs_db.execute("SELECT revision,pointer,parent,fingerprint FROM coded_field WHERE field=?",
                               (number,)).fetchone()
        if coded is None:
            raise TaskError("UNCODED_FIELD", f"{where}: the {name} field has no controlled terms to observe")
        if tuple(coded) != (revision, ref.pointer, encoded(list(path[:-1])), fingerprint):
            raise TaskError("WRONG_SNAPSHOT", f"{where}: observations describe the {name} field differently")
        return dict(field=number, pointer=ref.pointer, fingerprint=fingerprint, path=path)

    return dict(revision=revision, key=spec.key, sha256=row[1], target=field(spec.target, "target"),
                context={k: field(v, "context " + k) for k, v in spec.context.items()})


def _one_family(usage_db, revisions):
    """Mapped revisions must be versions of one template, linked by pav:previousVersion."""
    if len(revisions) == 1:
        return
    rows = usage_db.execute("SELECT revision,artifact_id,previous FROM artifact_revision "
                            "WHERE kind='template' AND sha256 IS NOT NULL").fetchall()
    by_artifact = defaultdict(set)
    for revision, artifact, _ in rows:
        if artifact:
            by_artifact[artifact].add(revision)
    links = defaultdict(set)
    for revision, _, previous in rows:
        for other in by_artifact.get(previous, ()) if previous else ():
            links[revision].add(other)
            links[other].add(revision)
    seen, todo = {revisions[0]["revision"]}, [revisions[0]["revision"]]
    while todo:
        for other in links[todo.pop()] - seen:
            seen.add(other)
            todo.append(other)
    if any(r["revision"] not in seen for r in revisions):
        raise TaskError("UNRELATED_REVISIONS", "Mapped revisions must be versions of one template family")


def _choose_run(runs, eligibility, where):
    if eligibility.run is None:
        matches = [r for r in runs.values() if r.manifest["acronym"] == eligibility.acronym]
        if len(matches) != 1:
            raise TaskError("PIN_RUN", f"Supply exactly one replay run for {eligibility.acronym} ({where})")
        return matches[0]
    run = runs.get(eligibility.run)
    if run is None:
        raise TaskError("MISSING_RUN", f"Supply the replay run pinned for {where}")
    if run.manifest["acronym"] != eligibility.acronym:
        raise TaskError("WRONG_RUN", f"The run pinned for {where} replays another vocabulary")
    if run.manifest["policy"] != eligibility.root_policy or run.manifest[eligibility.side] != eligibility.releases:
        raise TaskError("WRONG_RELEASE", f"The run pinned for {where} uses another root policy or release assignment")
    return run


def bind(task, usage_path, obs_path, run_paths, map_paths):
    """Resolve a task, pinned or draft, against exact inputs. Refuses on any disagreement."""
    usage_sha, obs_sha = file_digest(usage_path), file_digest(obs_path)
    with closing(open_index(usage_path)) as usage_db, closing(open_index(obs_path)) as obs_db:
        usage, observations = _identities(usage_db, obs_db)
        usage["sha256"], observations["sha256"] = usage_sha, obs_sha
        if task.scope != usage["scope"]:
            raise TaskError("WRONG_SCOPE", "The task's scope differs from the usage index scope")
        if task.inputs is not None and task.inputs != dict(
                usage={k: usage[k] for k in ("corpus", "logicalDigest", "sha256")},
                observations={k: observations[k] for k in ("identity", "sha256")}):
            raise TaskError("STALE_INPUT", "The usage index or observations differ from the pinned generation")
        revisions = [_revision(usage_db, obs_db, spec, f"template.revisions[{i}]")
                     for i, spec in enumerate(task.revisions)]
        _one_family(usage_db, revisions)
        fingerprint = revisions[0]["target"]["fingerprint"]
        if any(r["target"]["fingerprint"] != fingerprint for r in revisions):
            raise TaskError("INCOMPATIBLE_REVISIONS", "Every mapped revision's target must share one constraint "
                                                      "definition, so one permitted set applies")
        if any(f["fingerprint"] == fingerprint for r in revisions for f in r["context"].values()):
            raise TaskError("TARGET_ALIAS", "A context field shares the target's constraint definition")

        runs = {}
        for path in run_paths:
            run = load_run(Path(path))
            m = run.manifest
            if (m["corpus"] != usage["corpus"] or m["input"]["scope"] != usage["scope"]
                    or m["inventory"]["logicalDigest"] != usage["logicalDigest"]):
                raise TaskError("WRONG_SNAPSHOT", "A replay run was computed over another corpus or scope")
            if run.id in runs:
                raise TaskError("DUPLICATE_RUN", "A replay run was supplied twice")
            runs[run.id] = run
        target_run = _choose_run(runs, task.target_eligibility, "the target")
        context_runs = {s.key: _choose_run(runs, s.eligibility, "context " + s.key) for s in task.context}
        wanted = defaultdict(dict)

        def want(run, revision, item):
            wanted[run.id][item["field"]] = dict(key=revision["key"], sha256=revision["sha256"],
                                                 pointer=item["pointer"], fingerprint=item["fingerprint"])

        for revision in revisions:
            want(target_run, revision, revision["target"])
            for key, run in context_runs.items():
                want(run, revision, revision["context"][key])
        unused = set(runs) - set(wanted)
        if unused:
            raise TaskError("UNUSED_RUN", "A supplied replay run is not used by the task")
        evaluations = {rid: read_definitions(runs[rid], fields) for rid, fields in sorted(wanted.items())}

        def evidence(run, side, fp):
            return engine_evidence(run, side, fp, evaluations[run.id][fp], policy=run.manifest["policy"],
                                   releases=run.manifest[side], max_members=task.budget["maxPermitted"])

        target = evidence(target_run, task.target_eligibility.side, fingerprint)
        bindings = []
        for revision in revisions:
            context = {}
            for spec in task.context:
                item = revision["context"][spec.key]
                found = evidence(context_runs[spec.key], spec.eligibility.side, item["fingerprint"])
                item["evidence"] = found.digest
                context[spec.key] = FieldBinding(item["field"], item["path"], found.permitted)
            bindings.append(RevisionBinding(revision["revision"],
                                            FieldBinding(revision["target"]["field"], revision["target"]["path"]),
                                            context))

        numbers = [r["revision"] for r in revisions]
        marks = ",".join("?" * len(numbers))
        cohort = obs_db.execute(f"SELECT count(*) FROM record WHERE status='joined' AND revision IN ({marks})",
                                numbers).fetchone()[0]
        records = dict(
            observations=obs_db.execute("SELECT count(*) FROM record").fetchone()[0],
            unresolvedTemplateJoins=obs_db.execute(
                "SELECT count(*) FROM record WHERE status NOT IN ('joined','noCodedFields')").fetchone()[0],
            otherRevisions=obs_db.execute(
                f"SELECT count(*) FROM record WHERE status IN ('joined','noCodedFields') AND revision NOT IN ({marks})",
                numbers).fetchone()[0],
            cohort=cohort)
        known = {r for (r,) in obs_db.execute("SELECT record FROM record")} if task.reviewed else set()
        unrequested = set(map_paths) - set(task.reviewed)
        if unrequested:
            raise TaskError("UNREQUESTED_MAP", "A reviewed map was supplied that the task does not use")
        maps = {}
        for unit, sha256 in sorted(task.reviewed.items()):
            if unit not in map_paths:
                raise TaskError("MISSING_MAP", f"Supply the reviewed {unit} map")
            maps[unit] = load_map(map_paths[unit], unit, expected_sha256=sha256, observations=observations["identity"],
                                  database=obs_sha, corpus=usage["corpus"], known_records=known)
    if file_digest(usage_path) != usage_sha or file_digest(obs_path) != obs_sha:
        raise TaskError("CHANGED_INPUT", "An input changed while it was read")
    return Bound(task, usage, observations, revisions, bindings, target,
                 {rid: dict(runs[rid].results) for rid in sorted(runs)}, dict(context_runs, **{TARGET: target_run}),
                 maps, records)


def pin(draft_path, usage_path, obs_path, run_paths, map_paths, output):
    """Write the draft with every identity filled from the exact inputs."""
    task = parse(Path(draft_path).read_bytes(), pinned=False)
    bound = bind(task, usage_path, obs_path, run_paths, map_paths)
    out = task.canonical()
    out["inputs"] = dict(usage={k: bound.usage[k] for k in ("corpus", "logicalDigest", "sha256")},
                         observations={k: bound.observations[k] for k in ("identity", "sha256")})
    for revision, item in zip(bound.revisions, out["template"]["revisions"]):
        item["sha256"] = revision["sha256"]
        item["target"]["fingerprint"] = revision["target"]["fingerprint"]
        for key, ref in item["context"].items():
            ref["fingerprint"] = revision["context"][key]["fingerprint"]
    chosen = [(out["target"]["eligibility"], bound.chosen[TARGET])]
    chosen += [(c["eligibility"], bound.chosen[c["key"]]) for c in out["context"]]
    for eligibility, run in chosen:
        eligibility.update(run=run.id, rootPolicy=run.manifest["policy"], releases=run.manifest[eligibility["side"]])
    out["grouping"]["reviewed"] = {unit: dict(sha256=info["sha256"]) for unit, (_, info) in bound.maps.items()}
    pinned = parse(encoded(out), pinned=True)
    bind(pinned, usage_path, obs_path, run_paths, map_paths)
    text = json.dumps(pinned.canonical(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    _write_private(Path(output), text.encode())
    return dict(task=pinned.task, plan=digest(encoded(pinned.canonical()).encode()),
                runs=sorted({run.id for _, run in chosen}))


def _write_private(path, data):
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".pin-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.chmod(name, 0o600)
        try:
            os.link(name, path)
        except FileExistsError as exc:
            raise TaskError("OUTPUT_EXISTS", "Choose a new path for the pinned task") from exc
    finally:
        if os.path.exists(name):
            os.unlink(name)


def compiler_digests():
    return {name: file_digest(HERE / name) for name in SOURCES}


def _parent_pointer(path):
    return "".join("/properties/" + pointer_key(name) + ("/items" if repeated else "") for name, repeated in path[:-1])


def _wire(state):
    kind, value = state
    if kind == "coded":
        return value
    if kind == "missing":
        return None
    if kind == "ambiguous" and len(value) >= 2:
        return dict(state="AMBIGUOUS_MULTIPLET", multiplets=list(value))
    return dict(state="UNRESOLVED")


def compile_build(task_path, usage_path, obs_path, run_paths, map_paths, key_path):
    """Everything a build writes, without writing it."""
    raw = Path(task_path).read_bytes()
    task = parse(raw, pinned=True)
    key = load_key(key_path)
    bound = bind(task, usage_path, obs_path, run_paths, map_paths)
    splits = task.splits
    gates = []
    if "accession" in splits:
        gates.append(("accessionProxyUnavailable", lambda record, accession: accession is not None))
    reviewed_unit = next((u for u in ("study", "project") if u in bound.maps), None)
    if reviewed_unit:
        mapped = bound.maps[reviewed_unit][0]
        gates.append((f"reviewed{reviewed_unit.title()}Unmapped", lambda record, accession: record in mapped))
    with closing(open_index(obs_path)) as db:
        cases, stages, totals = compile_cases(db, task, bound.bindings, bound.target.permitted, gates, task.budget)
    if not cases:
        raise TaskError("EMPTY_COHORT", "No case survives the task's exclusions")
    keys = [spec.key for spec in task.context]
    equal = answer_equal_context(cases, keys)
    for name, count in equal.items():
        if count > task.max_answer_equal_context * len(cases):
            raise TaskError("TARGET_LEAKAGE", f"Context {name} equals a recorded answer in {count} of {len(cases)} "
                                              "cases, the signature of a target alias or answer-derived variable")

    ids = Keys(key, task.scope, task.cohort)
    record_key = {r: ids.make("record", r) for r in sorted({c.record for c in cases})}
    unit_key = {}
    for unit, (mapping, _) in bound.maps.items():
        purpose = "duplicate" if unit == "duplicates" else unit
        unit_key[unit] = {r: ids.make(purpose, mapping[r]) for r in record_key if r in mapping}
    duplicates = unit_key.get("duplicates", {})
    wire = []
    for case in cases:
        item = dict(case=ids.make("case", case.record, list(case.occurrence)), record=record_key[case.record],
                    group=ids.make("accession", case.accession) if "accession" in splits else record_key[case.record],
                    parentOccurrence=encoded(list(case.occurrence)),
                    context={k: _wire(case.context[k]) for k in keys})
        if task.target_values == "single":
            item["answer"] = case.answers[0]
        else:
            item["answers"] = list(case.answers)
        if case.record in duplicates:
            item["duplicateCluster"] = duplicates[case.record]
        wire.append((item, case))
    wire.sort(key=lambda pair: (pair[0]["group"], encoded(pair[0]["context"]), pair[1].answers,
                                pair[0]["parentOccurrence"], pair[0]["case"]))
    for item, _ in wire:
        for value in (item["case"], item["record"], item["group"], *exported_iris(item)):
            if not engine_id(value):
                raise TaskError("INVALID_EXPORT", "An exported identifier would be rejected by the engine")

    raw_keys = dict(
        record=[item["record"] for item, _ in wire],
        accession=[item["group"] for item, _ in wire],
        study=[unit_key.get("study", {}).get(case.record) for _, case in wire],
        project=[unit_key.get("project", {}).get(case.record) for _, case in wire])
    records = [item["record"] for item, _ in wire]
    clusters = [item.get("duplicateCluster") for item, _ in wire]
    folds, seed = task.experiment["folds"], task.experiment["seed"]
    predictions = {s: predict_split(raw_keys[s], records, clusters, strategy=s, folds=folds, seed=seed) for s in splits}
    primary = predictions[task.primary]
    if primary["status"] != "AVAILABLE":
        raise TaskError("PRIMARY_SPLIT_UNAVAILABLE", f"The {task.primary} split cannot be formed: {primary['reason']}")

    first = bound.revisions[0]
    experiment = dict(
        format=1, mode="experiment", **task.experiment,
        scopeId=digest(task.scope.encode()), cohortId=task.cohort, corpusDigest=bound.usage["corpus"],
        observationsDigest=bound.observations["identity"], databaseDigest=bound.observations["sha256"],
        templateFamily=task.family, targetFieldPointer=first["target"]["pointer"],
        parentPointer=_parent_pointer(first["target"]["path"]),
        contextBindings={k: first["context"][k]["pointer"] for k in keys},
        constraintEvidence=bound.target.envelope, splits=list(splits), cases=[item for item, _ in wire])
    for unit, name in (("study", "reviewedStudyMap"), ("project", "reviewedProjectMap")):
        if unit_key.get(unit):
            experiment[name] = dict(corpus=bound.usage["corpus"], observations=bound.observations["identity"],
                                    database=bound.observations["sha256"], unit=unit,
                                    groups=sorted([record_key[r], g] for r, g in unit_key[unit].items()))
    files = {"experiment.json": (encoded(experiment) + "\n").encode()}
    if len(files["experiment.json"]) > task.budget["maxRequestBytes"]:
        raise TaskError("BUDGET_EXCEEDED", "The engine request exceeds budget.maxRequestBytes")

    baseline_reason = None
    if not task.baseline:
        baseline_reason = "not requested"
    elif keys != ["tissue"] or task.target_values != "single":
        baseline_reason = "the baseline reads exactly one coded context named tissue and one answer per case"
    elif any(case.context["tissue"][0] != "coded" for _, case in wire):
        baseline_reason = "some cases lack a coded tissue; mark the context required"
    else:
        baseline = dict(format=1, mode="baseline", seed=seed, folds=folds, support=task.experiment["support"],
                        permitted=sorted(bound.target.permitted),
                        cases=[dict(case=item["case"], group=token, context=dict(tissue=item["context"]["tissue"]),
                                    answer=item["answer"]) for (item, _), token in zip(wire, primary["tokens"])])
        files["baseline.json"] = (encoded(baseline) + "\n").encode()

    case_records = {case.record for case in cases}
    ledger = dict(
        format="cedar-context-ledger", version=1, task=task.task,
        records=bound.records, occurrences=totals, stages=stages,
        cases=dict(occurrences=len(cases), records=len(case_records)),
        contextStates=context_summary(cases, keys),
        relations={k: dict(zip(("sharedRepeats", "fanout"), relation(first["target"]["path"], first["context"][k]["path"])))
                   for k in keys},
        answers=dict(distinct=len({a for c in cases for a in c.answers}),
                     multiValuedCases=sum(1 for c in cases if len(c.answers) > 1)),
        answerEqualsContext=equal,
        permitted=dict(target=len(bound.target.permitted)),
        reviewedMaps={unit: info for unit, (_, info) in sorted(bound.maps.items())},
        splits={s: {k: v for k, v in p.items() if k not in ("tokens", "folds")} for s, p in predictions.items()},
        baseline=dict(emitted="baseline.json" in files, reason=baseline_reason),
        semantics=dict(offered="not observed", permitted=f"{task.target_eligibility.side} side of the replay run",
                       recorded="coded answers in the observation generation", appropriate="not assessed",
                       accessionProxy="leakage reduction only, never a verified study"))
    files["ledger.json"] = (encoded(ledger) + "\n").encode()

    binding = dict(
        task=dict(name=task.task, plan=digest(encoded(task.canonical()).encode())),
        inputs=dict(usage={k: bound.usage[k] for k in ("corpus", "logicalDigest", "sha256")},
                    observations={k: bound.observations[k] for k in ("identity", "sha256")},
                    runs=bound.runs, maps={unit: info["sha256"] for unit, (_, info) in sorted(bound.maps.items())}),
        compiler=compiler_digests(), key=commitment(key))
    build_id = digest(encoded(binding).encode())
    manifest = dict(
        format=BUILD_FORMAT, version=1, build=build_id, **binding,
        evidence=dict(run=bound.target.run, side=bound.target.side, fingerprint=bound.target.fingerprint,
                      digest=bound.target.digest, releases=bound.target.releases,
                      permitted=len(bound.target.permitted), rootPolicy=bound.target.envelope["rootPolicy"]),
        predictions=dict(cases=len(cases), records=len(case_records), primary=task.primary,
                         permitted=len(bound.target.permitted), splits=ledger["splits"]),
        outputs={name: digest(data) for name, data in sorted(files.items())})
    manifest["seal"] = digest(encoded(manifest).encode())
    files["manifest.json"] = (encoded(manifest) + "\n").encode()
    if Path(task_path).read_bytes() != raw:
        raise TaskError("CHANGED_INPUT", "The task file changed while it was read")
    return build_id, files, ledger


def exported_iris(item):
    """Every IRI a case exports: answers and coded or multiplet context values."""
    values = [item["answer"]] if "answer" in item else list(item["answers"])
    for value in item["context"].values():
        if isinstance(value, str):
            values.append(value)
        elif isinstance(value, dict):
            values.extend(value.get("multiplets", ()))
    return values


def _private_directory(path):
    if path.is_symlink():
        raise TaskError("UNSAFE_OUTPUT", "Use a private directory, not a symbolic link")
    try:
        private(path)
    except ValueError as exc:
        raise TaskError("UNSAFE_OUTPUT", "Use a private output directory") from exc


def _check_files(path):
    def unsafe(p):
        return p.is_symlink() or p.stat().st_uid != os.getuid() or p.stat().st_mode & 0o077
    if (unsafe(path) or not path.is_dir()
            or any(unsafe(p) or not p.is_file() for p in path.iterdir())):
        raise TaskError("TAMPERED", "Expected a private result directory of regular files")


def _publish(output, name, files):
    """Write a directory of 0600 files atomically. An existing result must match byte for byte."""
    _private_directory(output)
    target = output / name
    stage = Path(tempfile.mkdtemp(dir=output, prefix=".stage-"))
    try:
        for file, data in files.items():
            fd = os.open(stage / file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
        if target.exists() or target.is_symlink():
            _check_files(target)
            existing = {p.name for p in target.iterdir()}
            if existing != set(files) or any((target / f).read_bytes() != d for f, d in files.items()):
                raise TaskError("NON_REPRODUCIBLE", "An earlier result for identical inputs differs")
            return True
        os.replace(stage, target)
        return False
    finally:
        if stage.exists():
            shutil.rmtree(stage)


def build(task_path, usage_path, obs_path, run_paths, map_paths, key_path, output):
    build_id, files, ledger = compile_build(task_path, usage_path, obs_path, run_paths, map_paths, key_path)
    reused = _publish(Path(output), build_id, files)
    return dict(build=build_id, reused=reused, **_ledger_summary(ledger))


def _ledger_summary(ledger):
    return dict(task=ledger["task"], cases=ledger["cases"], occurrences=ledger["occurrences"]["occurrences"],
                excluded={s["stage"]: s["excluded"]["occurrences"] for s in ledger["stages"]},
                splits={s: dict(status=p["status"], groups=p.get("groups")) for s, p in ledger["splits"].items()},
                baseline=ledger["baseline"]["emitted"], permitted=ledger["permitted"]["target"])


def _read_build(build_dir):
    """A build's manifest after checking that no output was altered, added or removed."""
    build_dir = Path(build_dir)
    _check_files(build_dir)
    manifest = strict_json((build_dir / "manifest.json").read_bytes(), "manifest.json")
    if (not isinstance(manifest, dict) or manifest.get("format") != BUILD_FORMAT or manifest.get("version") != 1
            or not isinstance(manifest.get("outputs"), dict)
            or not {"experiment.json", "ledger.json"} <= set(manifest["outputs"]) <= {
                "experiment.json", "ledger.json", "baseline.json"
            }):
        raise TaskError("TAMPERED", "Not a case compiler build")
    sealed = digest(encoded({k: v for k, v in manifest.items() if k != "seal"}).encode())
    if manifest.get("seal") != sealed:
        raise TaskError("TAMPERED", "The build manifest was altered")
    if {p.name for p in build_dir.iterdir()} != {"manifest.json", *manifest["outputs"]}:
        raise TaskError("TAMPERED", "The build directory holds unexpected or missing files")
    for name, sha256 in manifest["outputs"].items():
        if file_digest(build_dir / name) != sha256:
            raise TaskError("TAMPERED", f"{name} differs from the build manifest")
    binding = {k: manifest.get(k) for k in ("task", "inputs", "compiler", "key")}
    if manifest.get("build") != digest(encoded(binding).encode()) or manifest["build"] != build_dir.name:
        raise TaskError("TAMPERED", "The build identity does not match its manifest")
    return manifest


def verify(build_dir, inputs=None):
    """Check a build for tampering and, given its inputs, for staleness. A current build is one its
    inputs reproduce byte for byte."""
    manifest = _read_build(build_dir)
    result = dict(build=manifest["build"], tampered=False)
    if inputs is not None:
        try:
            current, files, _ = compile_build(**inputs)
        except TaskError as exc:
            raise TaskError("STALE_BUILD", f"The build no longer matches its inputs: [{exc.code}] {exc}") from exc
        if current != manifest["build"]:
            raise TaskError("STALE_BUILD", "The build no longer matches its inputs, compiler or key")
        if any((Path(build_dir) / name).read_bytes() != data for name, data in files.items()):
            raise TaskError("NON_REPRODUCIBLE", "The inputs reproduce this build's identity but not its bytes")
        result["stale"] = False
    return result


def inspect(build_dir):
    manifest = _read_build(build_dir)
    ledger = strict_json((Path(build_dir) / "ledger.json").read_bytes(), "ledger.json")
    return dict(build=manifest["build"], ledger=ledger)


def engine_digest(engine):
    """The engine's identity: the replay script, its build file, helper scripts and main sources."""
    script = Path(engine).resolve()
    root = script.parent
    if not script.is_file() or not (root / "pom.xml").is_file():
        raise TaskError("ENGINE_FAILED", "The engine must be a replay script beside its pom.xml")
    files = [script, root / "pom.xml", *sorted((root / "scripts").glob("*.sh")),
             *sorted((root / "src" / "main").rglob("*.java"))]
    return digest(encoded([[str(p.relative_to(root)), file_digest(p)] for p in files]).encode())


def _scores(models):
    return {name: dict(top3=m.get("top3"), mrr=m.get("mrr"), coverage=m.get("coverage"), issued=m.get("issued"))
            for name, m in sorted(models.items())}


def _check_engine(mode, result, manifest):
    """The engine must agree with every prediction the build made about it."""
    expected = manifest["predictions"]
    primary = expected["splits"][expected["primary"]]
    problems = []
    if mode == "baseline":
        got = result["results"]
        if (got["n"], got["groups"], got["splitDigest"]) != (expected["cases"], primary["groups"], primary["splitDigest"]):
            problems.append("baseline cohort or split")
        return problems, dict(n=got["n"], groups=got["groups"], scores=_scores(got["scores"]))
    if (result["totalEligibleCases"], result["matchedCases"], result["unmatchedEligibleCases"]) != (expected["cases"], expected["cases"], 0):
        problems.append("cohort size")
    if result["permittedChoices"] != expected["permitted"] or result["constraintDigest"] != manifest["evidence"]["digest"]:
        problems.append("permitted evidence")
    if result["primarySplitStrategy"] != expected["primary"]:
        problems.append("primary split")
    splits = {}
    for name, predicted in expected["splits"].items():
        got = result["splits"].get(name, {})
        if got.get("status") != predicted["status"] or (predicted["status"] == "AVAILABLE" and (
                got.get("splitDigest"), got.get("groups")) != (predicted["splitDigest"], predicted["groups"])):
            problems.append(name + " split")
        splits[name] = dict(status=got.get("status"), n=got.get("n"), groups=got.get("groups"),
                            models=_scores(got.get("models") or {}))
    return problems, dict(primary=result["primarySplitStrategy"], splits=splits)


def replay(build_dir, engine, output, modes=("baseline", "experiment")):
    """Run the engine on a verified build and keep its outputs beside a replay manifest."""
    manifest = _read_build(build_dir)
    engine = Path(engine).resolve()
    identity = engine_digest(engine)
    _private_directory(Path(output))
    outputs, summary = {}, {}
    with tempfile.TemporaryDirectory(dir=output, prefix=".replay-") as tmp:
        for mode in modes:
            if mode not in ("baseline", "experiment"):
                raise TaskError("BAD_MODE", "Unknown replay mode")
            source = Path(build_dir) / f"{mode}.json"
            if source.name not in manifest["outputs"]:
                summary[mode] = dict(skipped="not emitted by this build")
                continue
            data = source.read_bytes()
            if digest(data) != manifest["outputs"].get(source.name):
                raise TaskError("TAMPERED", "Case data changed during replay")
            source = Path(tmp) / f"{mode}-input.json"
            source.write_bytes(data)
            del data
            target = Path(tmp) / f"{mode}.json"
            proc = subprocess.run(["bash", str(engine), "--input", str(source.resolve()), "--output", str(target)],
                                  capture_output=True, text=True, timeout=ENGINE_TIMEOUT_SECONDS, check=False)
            if proc.returncode != 0:
                raise TaskError("ENGINE_FAILED", f"{mode} replay failed: {proc.stderr.strip()[-400:]}")
            data = target.read_bytes()
            problems, summary[mode] = _check_engine(mode, strict_json(data, f"{mode} result"), manifest)
            if problems:
                raise TaskError("ENGINE_DISAGREES", f"The engine contradicts the build's {', '.join(problems)}")
            outputs[f"{mode}.json"] = data
        if not outputs:
            raise TaskError("NOTHING_TO_REPLAY", "The build holds none of the requested modes")
    # The identity covers the inputs only, so a rerun whose engine output differs is refused.
    if engine_digest(engine) != identity:
        raise TaskError("CHANGED_INPUT", "The engine changed during replay")
    record = dict(format="cedar-context-replay", version=1, build=manifest["build"], engine=identity,
                  modes=sorted(name[:-len(".json")] for name in outputs))
    replay_id = digest(encoded(record).encode())
    record = dict(record, replay=replay_id, outputs={name: digest(data) for name, data in sorted(outputs.items())})
    files = dict(outputs, **{"replay.json": (encoded(record) + "\n").encode()})
    reused = _publish(Path(output), replay_id, files)
    return dict(replay=replay_id, build=manifest["build"], reused=reused, **summary)


def _inputs(args):
    maps = {unit: path for unit, path in (("study", args.study_map), ("project", args.project_map),
                                          ("duplicates", args.duplicate_map)) if path is not None}
    return dict(usage_path=args.usage, obs_path=args.observations, run_paths=args.run or [], map_paths=maps)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    sub = commands.add_parser("keygen")
    sub.add_argument("--output", required=True, type=Path)
    for name in ("pin", "validate", "build", "verify"):
        sub = commands.add_parser(name)
        required = name != "verify"
        sub.add_argument("--task", required=required, type=Path)
        sub.add_argument("--usage", required=required, type=Path)
        sub.add_argument("--observations", required=required, type=Path)
        sub.add_argument("--run", action="append", type=Path)
        for unit in ("study", "project", "duplicate"):
            sub.add_argument(f"--{unit}-map", type=Path)
        if name in ("build", "verify"):
            sub.add_argument("--key", required=required, type=Path)
        if name in ("pin", "build"):
            sub.add_argument("--output", required=True, type=Path)
        if name == "verify":
            sub.add_argument("--build", required=True, type=Path)
    sub = commands.add_parser("inspect")
    sub.add_argument("--build", required=True, type=Path)
    sub = commands.add_parser("replay")
    sub.add_argument("--build", required=True, type=Path)
    sub.add_argument("--engine", required=True, type=Path)
    sub.add_argument("--output", required=True, type=Path)
    sub.add_argument("--mode", action="append", choices=["baseline", "experiment"])
    args = parser.parse_args(argv)
    try:
        if args.command == "keygen":
            result = dict(key=keygen(args.output))
        elif args.command == "pin":
            result = pin(args.task, args.usage, args.observations, args.run or [], _inputs(args)["map_paths"], args.output)
        elif args.command == "validate":
            task = parse(args.task.read_bytes(), pinned=True)
            bound = bind(task, **_inputs(args))
            result = dict(task=task.task, valid=True, revisions=len(bound.revisions), records=bound.records,
                          permitted=len(bound.target.permitted),
                          reviewedMaps={u: i for u, (_, i) in sorted(bound.maps.items())})
        elif args.command == "build":
            result = build(args.task, key_path=args.key, output=args.output, **_inputs(args))
        elif args.command == "verify":
            given = [args.task, args.usage, args.observations, args.key]
            if (any(given) or args.run or _inputs(args)["map_paths"]) and not all(given):
                parser.error("verify needs --task, --usage, --observations and --key together, or none of them")
            inputs = dict(task_path=args.task, key_path=args.key, **_inputs(args)) if all(given) else None
            result = verify(args.build, inputs)
        elif args.command == "inspect":
            result = inspect(args.build)
        else:
            result = replay(args.build, args.engine, args.output, tuple(args.mode or ("baseline", "experiment")))
    except (OSError, sqlite3.Error, subprocess.TimeoutExpired) as exc:
        print(f"ERROR [IO]: {exc}", file=sys.stderr)
        return 2
    except TaskError as exc:
        print(f"ERROR [{exc.code}]: {exc}", file=sys.stderr)
        return 2
    print(encoded(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
