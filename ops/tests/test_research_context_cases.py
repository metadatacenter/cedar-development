"""Tests for cedar_context_cases.py, the offline contextual recommendation case compiler.

Synthetic workspaces come from cedar_case_synthetic.py, which runs the existing usage-index and
observation importers over a generated snapshot archive. Oracles in this module classify the
generated instance bodies directly, without the importers or the compiler. Engine tests run the
reference engine's replay.sh in both modes. CEDAR_CONTEXT_ENGINE names replay.sh when the engine
is not checked out beside cedar-development, and the engine tests are skipped when it is absent.
The scale trial runs only when CEDAR_CONTEXT_SCALE sets its number of BioSample-like records, and
60000 yields more than 100,000 coded observations.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing
import copy
import dataclasses
import itertools
import json
import os
from pathlib import Path
import resource
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

OPS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OPS / "terminology"))

import cedar_case_synthetic as synthetic  # noqa: E402
import cedar_context_cases as cases  # noqa: E402
from cedar_case_groups import Keys, keygen, load_key  # noqa: E402
from cedar_case_task import TaskError, parse  # noqa: E402
from cedar_context_replay import assignment, experiment, ranks  # noqa: E402
from cedar_usage_index import digest, encoded, open_index  # noqa: E402

CLI = OPS / "terminology" / "cedar_context_cases.py"
FIXTURES = OPS / "tests" / "fixtures" / "context_cases"
DRAFTS = dict(tissue=FIXTURES / "tissue_cell_type.json", assay=FIXTURES / "assay_readout.json")
COHORTS = dict(tissue="synthetic-biosample", assay="synthetic-assay-panel")
RUNS = dict(tissue=("CL", "UBERON"), assay=("EFO", "TAXON", "DOID", "UBERON", "OBI"))
ENGINE = Path(os.environ.get("CEDAR_CONTEXT_ENGINE", OPS.parents[1] / "cedar-research" / "context-engine" / "replay.sh"))
FOLD_METRICS = ("fallback", "fallbackHits", "unseen", "global", "tissue", "abstain")
# A fixed synthetic key makes fold assignments, and so every engine figure, reproducible.
TEST_KEY = digest(b"cedar-context-cases synthetic test key")
_names = itertools.count()

requires_engine = unittest.skipUnless(ENGINE.is_file(), "reference engine replay.sh not found")


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


class Lab:
    """A synthetic workspace, a key and private output directories under one temporary root."""

    def __init__(self, root, key=None, **options):
        self.root = Path(root)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.ws = synthetic.build(self.root / "ws", **options)
        self.key = self.root / "key"
        fd = os.open(self.key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as handle:
            handle.write(TEST_KEY if key is None else Path(key).read_text(encoding="ascii"))
        self.builds = self.root / "builds"
        self.results = self.root / "results"

    def inputs(self, name, **overrides):
        out = dict(usage_path=self.ws.usage, obs_path=self.ws.observations,
                   run_paths=[self.ws.runs[acronym] for acronym in RUNS[name]],
                   map_paths={} if name == "tissue" else dict(self.ws.maps))
        out.update(overrides)
        return out

    def draft(self, name, change=None):
        obj = load(DRAFTS[name])
        if change is not None:
            change(obj)
        path = self.root / f"draft-{next(_names)}.json"
        path.write_text(json.dumps(obj), encoding="utf-8")
        return path

    def pin(self, name, change=None, **overrides):
        path = self.root / f"task-{next(_names)}.json"
        cases.pin(self.draft(name, change), output=path, **self.inputs(name, **overrides))
        return path

    def build(self, name, task=None, change=None, output=None, **overrides):
        task = task or self.pin(name, change, **overrides)
        output = Path(output or self.builds)
        summary = cases.build(task, key_path=self.key, output=output, **self.inputs(name, **overrides))
        return summary, output / summary["build"]

    def replay(self, build, modes=("baseline", "experiment")):
        result = cases.replay(build, ENGINE, self.results, modes)
        directory = self.results / result["replay"]
        return result, {path.stem: load(path) for path in directory.glob("*.json") if path.name != "replay.json"}

    def keys(self, name):
        return Keys(load_key(self.key), synthetic.SCOPE, COHORTS[name])

    def number(self, key):
        return self.ws.numbers[key]


class Shared:
    root = None
    lab = None
    other = None
    builds = {}
    replays = {}


def setUpModule():
    if shutil.which("zstd") is None:
        raise unittest.SkipTest("zstd CLI not installed")
    Shared.root = Path(tempfile.mkdtemp(prefix="context-cases-"))
    Shared.lab = Lab(Shared.root / "main")
    Shared.other = Lab(Shared.root / "other", seed=8, biosample_count=40, assay_count=20)


def tearDownModule():
    if Shared.root is not None:
        shutil.rmtree(Shared.root, ignore_errors=True)


def built(name):
    if name not in Shared.builds:
        Shared.builds[name] = Shared.lab.build(name)
    return Shared.builds[name]


def replayed(name):
    if name not in Shared.replays:
        Shared.replays[name] = Shared.lab.replay(built(name)[1], ("baseline", "experiment"))
    return Shared.replays[name]


def biosample_oracle(lab, permitted=None):
    """Classify every BioSample-like instance from its body alone. Each record holds one occurrence."""
    permitted = set(synthetic.CL + synthetic.TIES) if permitted is None else permitted
    stages, found = {}, {}
    for instance in lab.ws.instances:
        if instance.template not in synthetic.BIOSAMPLE or not isinstance(instance.body, dict):
            continue
        body, number = instance.body, lab.number(instance.key)
        target = body.get("cell_type")
        tissue = body.get("sample_tissue" if instance.template == synthetic.BIOSAMPLE[1] else "tissue")
        tissue = tissue.get("@id") if isinstance(tissue, dict) else None
        if target is None:
            stage = "targetMissing"
        elif not isinstance(target, dict):
            stage = "targetMalformed"
        elif "@id" not in target:
            stage = "targetUncoded"
        elif target["@id"] != target["@id"].strip():
            stage = "targetInvalidIdentifier"
        elif target["@id"] not in permitted:
            stage = "targetOutOfSet"
        elif tissue not in synthetic.UBERON:
            stage = "contextNotCoded:tissue"
        elif "biosample_accession" not in body:
            stage = "accessionProxyUnavailable"
        else:
            stage = None
            block = int(body["biosample_accession"]["@value"][len("SYNTH"):]) // 1000
            found[number] = (tissue, target["@id"], digest(f"SYNTH:{block}".encode()))
        stages[number] = stage
    return stages, found


def _iri(value):
    return value.get("@id") if isinstance(value, dict) else None


def assay_oracle(lab, *, single=False, conditions_policy="multiplet"):
    """Enumerate assay occurrences, their stages and their contexts from instance bodies alone."""
    mapped = {lab.number(i.key) for i in lab.ws.instances if i.template == synthetic.ASSAY and i.study}
    stages, found = {}, {}
    for instance in lab.ws.instances:
        if instance.template != synthetic.ASSAY or not isinstance(instance.body, dict):
            continue
        body, number = instance.body, lab.number(instance.key)
        conditions = sorted({_iri(c) for c in body.get("condition", [])})
        occurrences = []
        samples = body.get("samples") or []
        if not samples:
            occurrences.append(((), [], {}, {}))
        for i, sample in enumerate(samples):
            assays = sample.get("assays") or []
            if not assays:
                occurrences.append(((i,), [], sample, {}))
            for j, assay in enumerate(assays):
                occurrences.append(((i, j), assay.get("readout") or [], sample, assay))
        for occurrence, readouts, sample, assay in occurrences:
            platform = _iri(assay.get("platform"))
            if not readouts:
                stage = "targetMissing"
            elif any("@id" not in r for r in readouts):
                stage = "targetUncoded"
            elif single and len(readouts) > 1:
                stage = "targetMultiValued"
            elif any(r["@id"] not in synthetic.EFO for r in readouts):
                stage = "targetOutOfSet"
            elif conditions_policy == "excludeCase" and len(conditions) > 1:
                stage = "contextAmbiguous:condition"
            elif platform not in synthetic.OBI:
                stage = "contextNotCoded:platform"
            elif number not in mapped:
                stage = "reviewedStudyUnmapped"
            else:
                stage = None
                condition = (None if not conditions else conditions[0] if len(conditions) == 1
                             else dict(state="AMBIGUOUS_MULTIPLET", multiplets=conditions))
                context = dict(condition=condition, organism=_iri(body.get("organism")), platform=platform,
                               tissue=_iri(sample.get("tissue")))
                found[(number, occurrence)] = (sorted({r["@id"] for r in readouts}), context)
            stages[(number, occurrence)] = stage
    return stages, found


TISSUE_STAGES = ["targetMissing", "targetMalformed", "targetUncoded", "targetInvalidIdentifier", "targetMultiValued",
                 "targetOutOfSet", "contextAmbiguous:tissue", "contextNotCoded:tissue", "accessionProxyUnavailable"]
ASSAY_STAGES = ["targetMissing", "targetMalformed", "targetUncoded", "targetInvalidIdentifier", "targetOutOfSet",
                "contextAmbiguous:organism", "contextAmbiguous:platform", "contextNotCoded:platform",
                "contextAmbiguous:tissue", "reviewedStudyUnmapped"]


def expected_ledger(names, stages, record_of):
    """The ordered ledger implied by per-occurrence oracle stages. A record remains after a stage
    while any of its occurrences does."""
    rank = {name: i for i, name in enumerate(names)}
    furthest = {}
    for item, stage in stages.items():
        furthest[record_of(item)] = max(furthest.get(record_of(item), -1), len(names) if stage is None else rank[stage])
    out, remaining = [], len(stages)
    for i, name in enumerate(names):
        hit = [item for item, stage in stages.items() if stage == name]
        remaining -= len(hit)
        out.append(dict(stage=name, excluded=dict(occurrences=len(hit), records=len({record_of(x) for x in hit})),
                        remaining=dict(occurrences=remaining, records=sum(1 for v in furthest.values() if v > i))))
    return out


def fold_plan(items, folds, seed):
    """Fold assignment by breadth-first search over shared keys. Each item is (split key, links);
    a component is named by its smallest split key."""
    by_key = defaultdict(list)
    for index, (split, links) in enumerate(items):
        for key in (("split", split), *links):
            by_key[key].append(index)
    seen, plan, fold_of = set(), {}, {}
    for start in range(len(items)):
        if start in seen:
            continue
        component, queue = [], [start]
        seen.add(start)
        while queue:
            i = queue.pop()
            component.append(i)
            for key in (("split", items[i][0]), *items[i][1]):
                for j in by_key[key]:
                    if j not in seen:
                        seen.add(j)
                        queue.append(j)
        token = min(items[i][0] for i in component)
        plan[token] = assignment(token, folds, seed)
        for i in component:
            fold_of[i] = plan[token]
    return plan, fold_of


def normalized(result):
    out = json.loads(json.dumps(result))
    for fold in out["folds"]:
        for key in FOLD_METRICS:
            fold.setdefault(key, 0)
    return out


def contribution(answer, tissue, training, support):
    """One held-out case's effect on its fold's baseline counts, by the Python frequency rules."""
    total = Counter(a for _, a in training)
    conditional = Counter(a for t, a in training if t == tissue)
    supported = sum(conditional.values()) >= support
    global_rank = ranks(total).get(answer)
    tissue_rank = (ranks(conditional) if supported else ranks(total)).get(answer)
    global_hit = bool(global_rank and global_rank <= 3)
    out = Counter(unseen=int(answer not in total), global_=int(global_hit),
                  tissue=int(bool(tissue_rank and tissue_rank <= 3)),
                  abstain=int(supported and bool(tissue_rank and tissue_rank <= 3)),
                  fallbackHits=int(not supported and global_hit))
    out["global"] = out.pop("global_")
    return out


class TaskFileTests(unittest.TestCase):
    """Static validation of task files, before any input is read."""

    def task(self, change=None, name="tissue", pinned=False):
        obj = load(DRAFTS[name])
        if change is not None:
            change(obj)
        return parse(json.dumps(obj), pinned=pinned)

    def refused(self, code, change, name="tissue", pinned=False):
        with self.assertRaises(TaskError) as caught:
            self.task(change, name, pinned)
        self.assertEqual(code, caught.exception.code, str(caught.exception))

    def test_drafts_parse_and_pinned_commands_need_identities(self):
        self.assertEqual(("accession", "record"), self.task().splits)
        self.assertEqual(["condition", "organism", "platform", "tissue"], [c.key for c in self.task(name="assay").context])
        self.refused("UNPINNED_TASK", None, pinned=True)

    def test_context_availability_must_precede_the_target(self):
        for availability in ("afterTarget", "derivedFromTarget"):
            self.refused("UNAVAILABLE_CONTEXT", lambda o: o["context"][0].update(availability=availability))
        self.refused("INVALID_TASK", lambda o: o["context"][0].update(availability="unknown"))
        self.refused("MISSING_KEY", lambda o: o["context"][0].pop("availability"))

    def test_target_and_mapping_refusals(self):
        def target_in_context(o):
            o["template"]["revisions"][0]["context"]["tissue"]["pointer"] = "/properties/cell_type"
        self.refused("TARGET_IN_CONTEXT", target_in_context)

        def unmapped_key(o):
            o["template"]["revisions"][1]["context"] = {}
        self.refused("INCOMPLETE_REVISION_MAP", unmapped_key)

        def unreviewed(o):
            o["template"].pop("review")
        self.refused("UNREVIEWED_MAP", unreviewed)
        self.refused("UNREVIEWED_MAP", lambda o: o["template"]["review"].update(reviewed=False))

        def same_revision_twice(o):
            o["template"]["revisions"][1]["key"] = o["template"]["revisions"][0]["key"]
        self.refused("DUPLICATE_MAPPING", same_revision_twice)

        def shared_field(o):
            for revision in o["template"]["revisions"]:
                revision["context"]["organism"] = dict(revision["context"]["tissue"])
            o["context"].append(dict(o["context"][0], key="organism"))
        self.refused("DUPLICATE_MAPPING", shared_field)
        self.refused("INVALID_POINTER", lambda o: o["template"]["revisions"][0]["target"].update(pointer="/cell_type"))

    def test_grouping_refusals(self):
        self.refused("UNSUPPORTED_SPLIT", lambda o: o["grouping"].update(primary="templateFamily"))
        self.refused("SPLIT_ORDER", lambda o: o["grouping"].update(primary="record", compare=["accession"]))
        self.refused("REVIEWED_MAP_MISMATCH", lambda o: o["grouping"].update(primary="study", compare=["accession"]))
        self.refused("REVIEWED_MAP_MISMATCH", lambda o: o["grouping"].update(reviewed={"project": {}}))
        self.refused("UNSUPPORTED_SPLIT", lambda o: o["grouping"].update(compare=["record", "record"]))

    def test_shape_refusals(self):
        def many_contexts(o):
            o["context"] = [dict(o["context"][0], key=f"k{i}") for i in range(9)]
        self.refused("TOO_MANY_CONTEXT_FIELDS", many_contexts)
        self.refused("UNKNOWN_KEY", lambda o: o.update(notes="free text"))
        self.refused("UNSUPPORTED_FORMAT", lambda o: o.update(version=2))
        self.refused("INVALID_TASK", lambda o: o["experiment"].update(folds=1))
        self.refused("INVALID_TASK", lambda o: o["experiment"].update(smoothingAlpha=0))
        self.refused("INVALID_TASK", lambda o: o["experiment"].update(bootstrapSamples=99))
        self.refused("INVALID_TASK", lambda o: o["experiment"].update(conflictResolution="GUESS"))
        self.refused("INVALID_TASK", lambda o: o.update(leakage={"maxAnswerEqualContext": 2}))
        self.refused("INVALID_TASK", lambda o: o.update(task="Tissue Task"))

        def pinned_floating(o):
            o["target"]["eligibility"].update(run="0" * 64, rootPolicy="DESCENDANTS", releases={"CL": "latest"})
        self.refused("FLOATING_RELEASE", pinned_floating)
        with self.assertRaises(TaskError) as caught:
            parse('{"format":"cedar-context-task","format":"x"}')
        self.assertEqual("INVALID_JSON", caught.exception.code)
        with self.assertRaises(TaskError) as caught:
            parse(json.dumps(load(DRAFTS["tissue"])).replace('"seed": 50', '"seed": NaN'), pinned=False)
        self.assertEqual("INVALID_JSON", caught.exception.code)

    def test_context_keys_are_unique(self):
        self.refused("DUPLICATE_CONTEXT", lambda o: o["context"].append(dict(o["context"][0])))

    def test_canonical_plan_ignores_order(self):
        obj = load(DRAFTS["assay"])
        reordered = json.loads(json.dumps(obj))
        reordered["context"].reverse()
        reordered = {key: reordered[key] for key in reversed(list(reordered))}
        first, second = parse(json.dumps(obj), pinned=False), parse(json.dumps(reordered), pinned=False)
        self.assertEqual(encoded(first.canonical()), encoded(second.canonical()))


class CompilerTests(unittest.TestCase):
    """The worked examples against independent oracles."""

    def test_tissue_ledger_and_cases_match_the_oracle(self):
        lab = Shared.lab
        summary, build = built("tissue")
        ledger, request = load(build / "ledger.json"), load(build / "experiment.json")
        stages, found = biosample_oracle(lab)
        self.assertEqual(expected_ledger(TISSUE_STAGES, stages, lambda record: record), ledger["stages"])
        self.assertEqual(len(stages), ledger["occurrences"]["occurrences"])
        self.assertEqual(dict(occurrences=len(found), records=len(found)), ledger["cases"])
        self.assertEqual((len(found), len(found)), tuple(ledger["stages"][-1]["remaining"].values()))
        keys = lab.keys("tissue")
        want = {keys.make("case", n, []): dict(record=keys.make("record", n), group=keys.make("accession", group),
                                               context=dict(tissue=tissue), answer=answer, parentOccurrence="[]")
                for n, (tissue, answer, group) in found.items()}
        self.assertEqual(want, {c.pop("case"): c for c in copy.deepcopy(request["cases"])})
        self.assertEqual(len(synthetic.CL + synthetic.TIES), len(request["constraintEvidence"]["expansion"]["members"]))
        # Besides the two record families, the archive holds five unrelated records, three with an
        # unknown template and two broken bodies. The index also names two records it lacks.
        biosamples = sum(1 for i in lab.ws.instances if i.template in synthetic.BIOSAMPLE)
        assays = sum(1 for i in lab.ws.instances if i.template == synthetic.ASSAY)
        self.assertEqual((240, 240, 490), (biosamples, assays, len(lab.ws.instances)))
        self.assertEqual(dict(observations=492, unresolvedTemplateJoins=3 + 2 + 2, otherRevisions=assays + 5,
                              cohort=biosamples), ledger["records"])

    def test_assay_cases_join_only_their_own_repeats(self):
        lab = Shared.lab
        _, build = built("assay")
        ledger, request = load(build / "ledger.json"), load(build / "experiment.json")
        stages, found = assay_oracle(lab)
        self.assertEqual(expected_ledger(ASSAY_STAGES, stages, lambda item: item[0]), ledger["stages"])
        self.assertEqual(dict(occurrences=len(stages), records=len({item[0] for item in stages}),
                              rowsRead=ledger["occurrences"]["rowsRead"]), ledger["occurrences"])
        keys = lab.keys("assay")
        duplicates = {lab.number(i.key): keys.make("duplicate", digest(i.duplicate.encode()))
                      for i in lab.ws.instances if i.duplicate}
        want = {}
        for (number, occurrence), (answers, context) in found.items():
            item = dict(record=keys.make("record", number), group=keys.make("record", number),
                        parentOccurrence=encoded(list(occurrence)), context=context, answers=answers)
            if number in duplicates:
                item["duplicateCluster"] = duplicates[number]
            want[keys.make("case", number, list(occurrence))] = item
        self.assertEqual(want, {c.pop("case"): c for c in copy.deepcopy(request["cases"])})
        # Repeated contexts and multi-valued targets are both present, so the join is exercised.
        self.assertTrue(any(c["context"]["tissue"] is None for c in request["cases"]))
        self.assertTrue(any(isinstance(c["context"]["condition"], dict) for c in request["cases"]))
        self.assertTrue(any(len(c["answers"]) > 1 for c in request["cases"]))
        self.assertTrue(any(json.loads(c["parentOccurrence"])[0] > 0 for c in request["cases"]))
        relations = ledger["relations"]
        self.assertEqual(dict(sharedRepeats=2, fanout=False), relations["platform"])
        self.assertEqual(dict(sharedRepeats=1, fanout=False), relations["tissue"])
        self.assertEqual(dict(sharedRepeats=0, fanout=True), relations["condition"])
        self.assertEqual(
            "/properties/samples/items/properties/assays/items", request["parentPointer"])

    def test_ambiguity_and_single_value_policies(self):
        lab = Shared.lab

        def exclude_multiplets(o):
            next(c for c in o["context"] if c["key"] == "condition")["multiple"] = "excludeCase"
        _, build = lab.build("assay", change=exclude_multiplets)
        stages, _ = assay_oracle(lab, conditions_policy="excludeCase")
        names = ASSAY_STAGES[:5] + ["contextAmbiguous:condition"] + ASSAY_STAGES[5:]
        self.assertEqual(expected_ledger(names, stages, lambda item: item[0]), load(build / "ledger.json")["stages"])
        self.assertNotIn("AMBIGUOUS_MULTIPLET", (build / "experiment.json").read_text(encoding="utf-8"))

        _, build = lab.build("assay", change=lambda o: o["target"].update(values="single"))
        stages, _ = assay_oracle(lab, single=True)
        names = ASSAY_STAGES[:4] + ["targetMultiValued"] + ASSAY_STAGES[4:]
        self.assertEqual(expected_ledger(names, stages, lambda item: item[0]), load(build / "ledger.json")["stages"])
        self.assertTrue(all("answer" in c and "answers" not in c for c in load(build / "experiment.json")["cases"]))

    def test_exports_hold_no_free_text_accession_or_local_identifier(self):
        lab = Shared.lab
        for name in ("tissue", "assay"):
            _, build = built(name)
            text = "".join(path.read_text(encoding="utf-8") for path in sorted(build.iterdir()))
            for needle in ("free text", "bare string", "SYNTH", "instances/", "synthetic biosample", "study-",
                           "family-", synthetic.OUT_OF_SET["CL"], synthetic.OUT_OF_SET["EFO"]):
                self.assertNotIn(needle, text, f"{name}: {needle}")
            for instance in lab.ws.instances:
                if instance.study:
                    self.assertNotIn(digest(instance.study.encode()), text)
            for block in range(60):
                self.assertNotIn(digest(f"SYNTH:{100 + block}".encode()), text)
            request = load(build / "experiment.json")
            for item in request["cases"]:
                for key in ("case", "record", "group", "duplicateCluster"):
                    if key in item:
                        self.assertRegex(item[key], "^[0-9a-f]{64}$")

    def test_context_outside_its_permitted_set_is_withheld(self):
        def edit(instances):
            out = []
            for instance in instances:
                if instance.template == synthetic.ASSAY and instance.key.endswith(("-1", "-2", "-3")):
                    body = copy.deepcopy(instance.body)
                    sample = body["samples"][0]
                    sample["tissue"] = ({"@id": synthetic.OUT_OF_SET["UBERON"]} if instance.key.endswith("-1")
                                        else {"@value": "free text tissue"} if instance.key.endswith("-2")
                                        else "a bare string")
                    instance = dataclasses.replace(instance, body=body)
                out.append(instance)
            return out
        lab = Lab(Shared.root / f"withheld-{next(_names)}", key=Shared.lab.key, edit=edit)
        _, build = lab.build("assay")
        request = load(build / "experiment.json")
        text = (build / "experiment.json").read_text(encoding="utf-8")
        self.assertNotIn("9999999", text)
        self.assertNotIn("free text", text)
        keys = lab.keys("assay")
        for suffix in ("-1", "-2", "-3"):
            number = lab.number(f"{synthetic.BASE}instances/assay{suffix}")
            states = [c["context"]["tissue"] for c in request["cases"]
                      if c["record"] == keys.make("record", number) and json.loads(c["parentOccurrence"])[0] == 0]
            self.assertTrue(states)
            self.assertTrue(all(s == {"state": "UNRESOLVED"} for s in states), states)
        states = load(build / "ledger.json")["contextStates"]["tissue"]
        self.assertIn("outOfSet", states)
        self.assertIn("unresolved", states)

    def test_permitted_side_is_the_selected_side_of_the_run(self):
        lab = Shared.lab

        def before(o):
            o["target"]["eligibility"]["side"] = "before"
        _, build = lab.build("tissue", change=before)
        stages, found = biosample_oracle(lab, permitted=set(synthetic.CL[:-2]))
        self.assertEqual(expected_ledger(TISSUE_STAGES, stages, lambda record: record),
                         load(build / "ledger.json")["stages"])
        manifest = load(build / "manifest.json")
        self.assertEqual(("before", 10, {"CL": "2025-01-01"}),
                         (manifest["evidence"]["side"], manifest["evidence"]["permitted"], manifest["evidence"]["releases"]))
        ledger = load(build / "ledger.json")
        self.assertEqual("not assessed", ledger["semantics"]["appropriate"])
        self.assertEqual("not observed", ledger["semantics"]["offered"])
        self.assertTrue(set(c["answer"] for c in load(build / "experiment.json")["cases"]) <= set(synthetic.CL[:-2]))

    def test_rebuilds_are_reused_and_byte_identical(self):
        lab = Shared.lab
        summary, build = built("tissue")
        task = lab.root / "rebuild.json"
        shutil.copyfile(lab.pin("tissue"), task)
        again, _ = lab.build("tissue", task=task)
        self.assertEqual(summary["build"], again["build"])
        self.assertTrue(again["reused"])
        fresh, other = lab.build("tissue", task=task, output=lab.root / f"fresh-{next(_names)}")
        self.assertEqual(summary["build"], fresh["build"])
        for path in build.iterdir():
            self.assertEqual(path.read_bytes(), (other / path.name).read_bytes(), path.name)
            self.assertEqual(0o600, path.stat().st_mode & 0o777)
        self.assertEqual(0o700, build.stat().st_mode & 0o777)

    def test_reordered_task_file_builds_the_same_cases(self):
        lab = Shared.lab
        summary, _ = built("assay")
        pinned = load(lab.pin("assay"))
        pinned["context"].reverse()
        pinned = {key: pinned[key] for key in reversed(list(pinned))}
        task = lab.root / f"reordered-{next(_names)}.json"
        task.write_text(json.dumps(pinned, indent=1), encoding="utf-8")
        again, _ = lab.build("assay", task=task)
        self.assertEqual((summary["build"], True), (again["build"], again["reused"]))

    def test_synthetic_workspace_must_be_new(self):
        with self.assertRaises(FileExistsError):
            synthetic.build(Shared.lab.root / "ws")

    def test_pin_never_replaces_a_source(self):
        lab = Shared.lab
        draft = lab.draft("tissue")
        original = draft.read_bytes()
        with self.assertRaises(TaskError) as caught:
            cases.pin(draft, output=draft, **lab.inputs("tissue"))
        self.assertEqual("OUTPUT_EXISTS", caught.exception.code)
        self.assertEqual(original, draft.read_bytes())

    def test_rejects_linked_build_files_and_directories(self):
        lab = Shared.lab
        _, build = lab.build("tissue")
        root = lab.root / f"links-{next(_names)}"
        root.mkdir(mode=0o700)
        target = root / build.name
        target.symlink_to(build, target_is_directory=True)
        with self.assertRaises(TaskError):
            cases.verify(target)
        target.unlink()
        shutil.copytree(build, target)
        (target / "experiment.json").unlink()
        (target / "experiment.json").symlink_to(build / "experiment.json")
        with self.assertRaises(TaskError):
            cases.verify(target)
        with self.assertRaises(TaskError):
            lab.build("tissue", output=root)

    def test_verify_detects_tampering_and_staleness(self):
        lab = Shared.lab
        _, build = lab.build("tissue")
        copy_dir = lab.root / f"tamper-{next(_names)}"
        shutil.copytree(build, copy_dir / build.name)
        target = copy_dir / build.name
        self.assertEqual(dict(build=build.name, tampered=False), cases.verify(target))
        with (target / "experiment.json").open("ab") as handle:
            handle.write(b" ")
        with self.assertRaises(TaskError) as caught:
            cases.verify(target)
        self.assertEqual("TAMPERED", caught.exception.code)
        shutil.rmtree(target)
        shutil.copytree(build, target)
        (target / "extra.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(TaskError) as caught:
            cases.verify(target)
        self.assertEqual("TAMPERED", caught.exception.code)
        shutil.rmtree(target)
        shutil.copytree(build, target)
        manifest = load(target / "manifest.json")
        manifest["predictions"]["cases"] += 1
        (target / "manifest.json").write_text(encoded(manifest) + "\n", encoding="utf-8")
        with self.assertRaises(TaskError) as caught:
            cases.verify(target)
        self.assertEqual("TAMPERED", caught.exception.code)

        task = lab.root / f"stale-{next(_names)}.json"
        shutil.copyfile(lab.pin("tissue"), task)
        _, build = lab.build("tissue", task=task)
        inputs = dict(task_path=task, key_path=lab.key, **lab.inputs("tissue"))
        self.assertEqual(False, cases.verify(build, inputs)["stale"])
        other_key = lab.root / f"key-{next(_names)}"
        keygen(other_key)
        with self.assertRaises(TaskError) as caught:
            cases.verify(build, dict(inputs, key_path=other_key))
        self.assertEqual("STALE_BUILD", caught.exception.code)
        with self.assertRaises(TaskError) as caught:
            cases.verify(build, dict(Shared.other.inputs("tissue"), task_path=task, key_path=lab.key))
        self.assertEqual("STALE_BUILD", caught.exception.code)

        # A consistent rewrite, with every digest and the seal recomputed, passes the tamper check
        # and fails only against the inputs.
        rewritten = lab.root / f"rewritten-{next(_names)}" / build.name
        shutil.copytree(build, rewritten)
        ledger = load(rewritten / "ledger.json")
        ledger["stages"][0]["excluded"]["occurrences"] += 1
        data = (encoded(ledger) + "\n").encode()
        (rewritten / "ledger.json").write_bytes(data)
        manifest = load(rewritten / "manifest.json")
        manifest.pop("seal")
        manifest["outputs"]["ledger.json"] = digest(data)
        manifest["seal"] = digest(encoded(manifest).encode())
        (rewritten / "manifest.json").write_text(encoded(manifest) + "\n", encoding="utf-8")
        self.assertEqual(dict(build=build.name, tampered=False), cases.verify(rewritten))
        with self.assertRaises(TaskError) as caught:
            cases.verify(rewritten, inputs)
        self.assertEqual("NON_REPRODUCIBLE", caught.exception.code)

    def test_replay_refuses_failing_or_contradicting_engines(self):
        lab = Shared.lab
        _, tissue = built("tissue")
        _, assay = built("assay")
        fake = lab.root / f"engine-{next(_names)}"
        fake.mkdir()
        (fake / "pom.xml").write_text("<project/>\n", encoding="utf-8")
        script = fake / "replay.sh"
        script.write_text("echo refused >&2\nexit 3\n", encoding="utf-8")
        with self.assertRaises(TaskError) as caught:
            cases.replay(tissue, script, lab.results, ("baseline",))
        self.assertEqual(("ENGINE_FAILED", True), (caught.exception.code, "refused" in str(caught.exception)))
        # A result that contradicts the build's predicted cohort and split is refused, not kept.
        result = encoded(dict(format=1, mode="baseline", results=dict(n=1, groups=1, splitDigest="0" * 64, scores={})))
        script.write_text(f"printf '%s\\n' '{result}' > \"$4\"\n", encoding="utf-8")
        with self.assertRaises(TaskError) as caught:
            cases.replay(tissue, script, lab.results, ("baseline",))
        self.assertEqual("ENGINE_DISAGREES", caught.exception.code)
        with self.assertRaises(TaskError) as caught:
            cases.replay(assay, script, lab.results, ("baseline",))
        self.assertEqual("NOTHING_TO_REPLAY", caught.exception.code)
        (fake / "pom.xml").unlink()
        with self.assertRaises(TaskError) as caught:
            cases.replay(tissue, script, lab.results, ("baseline",))
        self.assertEqual("ENGINE_FAILED", caught.exception.code)
        self.assertFalse(lab.results.exists() and any(p.name.startswith(".") for p in lab.results.iterdir()))

    def test_cli_prints_aggregates_and_refuses_with_codes(self):
        lab = Shared.lab
        task = lab.pin("tissue")
        output = lab.root / f"cli-{next(_names)}"
        args = [sys.executable, "-B", str(CLI), "build", "--task", str(task), "--usage", str(lab.ws.usage),
                "--observations", str(lab.ws.observations), "--key", str(lab.key), "--output", str(output)]
        for acronym in RUNS["tissue"]:
            args += ["--run", str(lab.ws.runs[acronym])]
        done = subprocess.run(args, capture_output=True, text=True, check=False)
        self.assertEqual(0, done.returncode, done.stderr)
        summary = json.loads(done.stdout)
        request = load(output / summary["build"] / "experiment.json")
        for item in request["cases"][:50]:
            self.assertNotIn(item["case"], done.stdout)
            self.assertNotIn(item["record"], done.stdout)
        self.assertNotIn("https://", done.stdout)
        inspected = subprocess.run([sys.executable, "-B", str(CLI), "inspect", "--build",
                                    str(output / summary["build"])], capture_output=True, text=True, check=False)
        self.assertEqual(0, inspected.returncode, inspected.stderr)
        self.assertEqual(summary["cases"], json.loads(inspected.stdout)["ledger"]["cases"])
        wrong = load(task)
        wrong["scope"] = "another-scope"
        wrong_path = lab.root / f"wrong-{next(_names)}.json"
        wrong_path.write_text(json.dumps(wrong), encoding="utf-8")
        validate = [sys.executable, "-B", str(CLI), "validate", "--task", str(wrong_path), "--usage", str(lab.ws.usage),
                    "--observations", str(lab.ws.observations)]
        for acronym in RUNS["tissue"]:
            validate += ["--run", str(lab.ws.runs[acronym])]
        refused = subprocess.run(validate, capture_output=True, text=True, check=False)
        self.assertEqual(2, refused.returncode)
        self.assertTrue(refused.stderr.startswith("ERROR [WRONG_SCOPE]: "), refused.stderr)
        draft = subprocess.run(validate[:5] + [str(DRAFTS["tissue"])] + validate[6:], capture_output=True, text=True,
                               check=False)
        self.assertEqual(2, draft.returncode)
        self.assertTrue(draft.stderr.startswith("ERROR [UNPINNED_TASK]: "), draft.stderr)


class InputRefusalTests(unittest.TestCase):
    """Wrong or incomplete inputs are refused with a stable code, never guessed."""

    def refused(self, code, call, *args, **kwargs):
        with self.assertRaises(TaskError) as caught:
            call(*args, **kwargs)
        self.assertEqual(code, caught.exception.code, str(caught.exception))
        return caught.exception

    def test_wrong_scope_snapshot_and_generation(self):
        lab, other = Shared.lab, Shared.other
        self.refused("WRONG_SCOPE", lab.pin, "tissue", lambda o: o.update(scope="another-scope"))
        self.refused("WRONG_SNAPSHOT", lab.pin, "tissue", obs_path=other.ws.observations)
        self.refused("WRONG_SNAPSHOT", lab.pin, "tissue", run_paths=[other.ws.runs["CL"], lab.ws.runs["UBERON"]])
        task = lab.pin("tissue")
        self.refused("STALE_INPUT", lab.build, "tissue", task=task, **other.inputs("tissue"))

    def test_pinned_identities_are_enforced(self):
        lab = Shared.lab
        pinned = load(lab.pin("tissue"))

        def variant(change):
            obj = json.loads(json.dumps(pinned))
            change(obj)
            path = lab.root / f"variant-{next(_names)}.json"
            path.write_text(json.dumps(obj), encoding="utf-8")
            return path
        self.refused("WRONG_RELEASE", lab.build, "tissue", task=variant(
            lambda o: o["target"]["eligibility"].update(releases={"CL": "2024-01-01"})))
        self.refused("WRONG_RELEASE", lab.build, "tissue", task=variant(
            lambda o: o["target"]["eligibility"].update(rootPolicy="INCLUSIVE")))
        self.refused("MISSING_RUN", lab.build, "tissue", task=variant(
            lambda o: o["target"]["eligibility"].update(run="0" * 64)))
        self.refused("STALE_FIELD", lab.build, "tissue", task=variant(
            lambda o: o["template"]["revisions"][0]["target"].update(fingerprint="0" * 64)))
        self.refused("STALE_REVISION", lab.build, "tissue", task=variant(
            lambda o: o["template"]["revisions"][0].update(sha256="0" * 64)))
        self.refused("UNUSED_RUN", lab.build, "tissue", task=variant(lambda o: None),
                     run_paths=[lab.ws.runs[a] for a in ("CL", "UBERON", "EFO")])

    def test_unknown_membership_is_refused(self):
        lab = Shared.lab

        def run_with(**edits):
            directory = lab.root / f"run-{next(_names)}"
            synthetic.write_run(directory, lab.ws.usage, "CL", **edits)
            return [directory, lab.ws.runs["UBERON"]]

        def after(change):
            def edit(evaluation):
                change(evaluation["after"])
                return evaluation
            return edit
        for status in ("partial", "unavailable"):
            self.refused("INCOMPLETE_EVIDENCE", lab.pin, "tissue",
                         run_paths=run_with(edit_evaluation=after(lambda s: s.update(status=status))))
        self.refused("INCOMPLETE_EVIDENCE", lab.pin, "tissue",
                     run_paths=run_with(edit_evaluation=after(lambda s: s.update(members={}, memberCount=0))))
        self.refused("INCOMPLETE_EVIDENCE", lab.pin, "tissue",
                     run_paths=run_with(edit_evaluation=after(lambda s: s.update(memberCount=3))))
        self.refused("INCOMPLETE_EVIDENCE", lab.pin, "tissue", run_paths=run_with(
            edit_evaluation=lambda e: dict(e, inlineMode="limit_exceeded")))

        def companion(row):
            return dict(row, companionEvidence=f"evidence/{row['fingerprint']}", inlineMode="limit_exceeded")

        def summary_only(evaluation):
            return dict(fingerprint=evaluation["fingerprint"], summary={"status": "complete"})
        self.refused("COMPANION_EVIDENCE", lab.pin, "tissue",
                     run_paths=run_with(edit_field=companion, edit_evaluation=summary_only))
        self.refused("COMPANION_EVIDENCE", lab.pin, "tissue", run_paths=run_with(
            edit_field=lambda row: dict(row, companionEvidence="evidence/x"),
            edit_evaluation=after(lambda s: s.pop("memberCount"))))
        # A companion-backed definition whose verified evaluation lists every member is exact.
        lab.pin("tissue", run_paths=run_with(edit_field=lambda row: dict(row, companionEvidence="evidence/x",
                                                                         inlineMode="inline")))

        def root_member(side):
            source = side["sources"][0]
            side["members"][source["target"]] = [dict(source=source, path=[source["target"]], label=None,
                                                      obsolete=False, replacedBy=None)]
            side["memberCount"] += 1
        self.refused("INVALID_EVIDENCE", lab.pin, "tissue", run_paths=run_with(edit_evaluation=after(root_member)))
        self.refused("FLOATING_RELEASE", lab.pin, "tissue", run_paths=run_with(
            edit_evaluation=after(lambda s: s["sources"][0].update(resolved="latest"))))
        tampered = run_with()
        with (tampered[0] / "evaluations.jsonl").open("ab") as handle:
            handle.write(b"{}\n")
        self.refused("UNVERIFIED_RUN", lab.pin, "tissue", run_paths=tampered)

    def test_runs_must_match_the_task_and_the_index(self):
        lab = Shared.lab
        cl, uberon = lab.ws.runs["CL"], lab.ws.runs["UBERON"]
        self.refused("DUPLICATE_RUN", lab.pin, "tissue", run_paths=[cl, uberon, cl])
        self.refused("PIN_RUN", lab.pin, "tissue", run_paths=[cl])
        pinned = load(lab.pin("tissue"))
        pinned["context"][0]["eligibility"]["run"] = pinned["target"]["eligibility"]["run"]
        task = lab.root / f"wrong-run-{next(_names)}.json"
        task.write_text(json.dumps(pinned), encoding="utf-8")
        self.refused("WRONG_RUN", lab.build, "tissue", task=task)

        def cl_run(edit_field):
            directory = lab.root / f"run-{next(_names)}"
            synthetic.write_run(directory, lab.ws.usage, "CL", edit_field=edit_field)
            return [directory, uberon]

        def target_rows(change):
            return lambda row: dict(row, **change(row)) if row["pointer"] == "/properties/cell_type" else row
        self.refused("FIELD_MISMATCH", lab.pin, "tissue",
                     run_paths=cl_run(target_rows(lambda row: dict(pointer="/properties/cell_type_old"))))
        self.refused("FIELD_NOT_IN_RUN", lab.pin, "tissue",
                     run_paths=cl_run(target_rows(lambda row: dict(field=row["field"] + 100_000))))

    def test_observation_databases_are_checked_not_trusted(self):
        lab = Shared.lab

        def copy_with(sql):
            path = lab.root / f"observations-{next(_names)}.sqlite"
            shutil.copyfile(lab.ws.observations, path)
            with closing(sqlite3.connect(path)) as db:
                db.execute(sql)
                db.commit()
            return path
        self.refused("INVALID_INPUT", lab.pin, "tissue", obs_path=copy_with("UPDATE metadata SET id='" + "0" * 64 + "'"))
        first = ("(record,field,context,ordinal)=(SELECT record,field,context,ordinal FROM answer WHERE {} AND field IN "
                 "(SELECT field FROM coded_field WHERE pointer='{}') ORDER BY record LIMIT 1)")
        for sql in ("UPDATE answer SET status='guessed' WHERE " + first.format("status='coded'", "/properties/cell_type"),
                    "UPDATE answer SET context='[-1]' WHERE " + first.format("1", "/properties/tissue")):
            corrupt = copy_with(sql)
            task = lab.pin("tissue", obs_path=corrupt)
            self.refused("CORRUPT_OBSERVATIONS", lab.build, "tissue", task=task, obs_path=corrupt)

    def test_a_task_that_excludes_everything_is_refused(self):
        def no_answers(instances):
            return [dataclasses.replace(i, body={k: v for k, v in i.body.items() if k != "cell_type"})
                    if i.template in synthetic.BIOSAMPLE else i for i in instances]
        empty = Lab(Shared.root / f"empty-{next(_names)}", edit=no_answers)
        self.refused("EMPTY_COHORT", empty.build, "tissue")

    def test_reviewed_maps_are_bound_to_the_generation(self):
        lab, other = Shared.lab, Shared.other
        pairs = [(lab.number(i.key), i.study) for i in lab.ws.instances if i.study]

        def with_map(unit="study", **overrides):
            path = lab.root / f"map-{next(_names)}.json"
            synthetic.write_map(path, lab.ws.observations, unit, pairs, **overrides)
            return dict(lab.ws.maps, study=path)
        with_other = dict(lab.ws.maps, study=other.ws.maps["study"])
        self.refused("MAP_GENERATION_MISMATCH", lab.pin, "assay", map_paths=with_other)
        for name in ("observations", "database", "corpus"):
            self.refused("MAP_GENERATION_MISMATCH", lab.pin, "assay", map_paths=with_map(**{name: "0" * 64}))
        self.refused("MAP_UNIT_MISMATCH", lab.pin, "assay", map_paths=with_map(unit="project"))
        self.refused("UNKNOWN_RECORD", lab.pin, "assay", map_paths=with_map(groups=[[999999, "0" * 64]]))
        self.refused("DUPLICATE_RECORD", lab.pin, "assay", map_paths=with_map(groups=[[5, "0" * 64], [5, "1" * 64]]))
        self.refused("INVALID_MAP", lab.pin, "assay", map_paths=with_map(groups=[[5, "not-a-digest"]]))
        self.refused("INVALID_MAP", lab.pin, "assay", map_paths=with_map(groups=[["5", "0" * 64]]))
        self.refused("INVALID_MAP", lab.pin, "assay", map_paths=with_map(groups=[[5, "0" * 64, "extra"]]))
        self.refused("MISSING_MAP", lab.pin, "assay", map_paths={"study": lab.ws.maps["study"]})
        self.refused("UNREQUESTED_MAP", lab.pin, "tissue", map_paths={"study": lab.ws.maps["study"]})
        task = lab.pin("assay")
        self.refused("STALE_MAP", lab.build, "assay", task=task, map_paths=with_map(groups=[]))

    def test_template_revision_maps(self):
        lab = Shared.lab

        def revision(index, **fields):
            def change(o):
                o["template"]["revisions"][index].update(fields)
            return change
        self.refused("UNKNOWN_REVISION", lab.pin, "tissue", revision(0, key=synthetic.BASE + "templates/none"))
        self.refused("UNKNOWN_FIELD", lab.pin, "tissue", revision(0, target={"pointer": "/properties/nonexistent"}))
        self.refused("UNCODED_FIELD", lab.pin, "tissue",
                     revision(0, target={"pointer": "/properties/biosample_accession"}))
        self.refused("INCOMPATIBLE_REVISIONS", lab.pin, "tissue", revision(
            1, target={"pointer": "/properties/sample_tissue"}, context={"tissue": {"pointer": "/properties/cell_type"}}))

    def test_target_aliases_and_answer_derived_context_are_refused(self):
        def templates(bodies):
            v1 = bodies[synthetic.BIOSAMPLE[0]]
            v1["properties"]["reported_cell_type"] = copy.deepcopy(v1["properties"]["cell_type"])
            annotated = copy.deepcopy(v1["properties"]["cell_type"])
            annotated["_valueConstraints"]["branches"][0]["maxDepth"] = 5
            v1["properties"]["annotated_cell"] = annotated
            unrelated = bodies[synthetic.UNRELATED]["properties"]
            unrelated.update(cell_type=copy.deepcopy(v1["properties"]["cell_type"]),
                             tissue=copy.deepcopy(v1["properties"]["tissue"]))
            return bodies

        def instances(items):
            out = []
            for instance in items:
                if instance.template == synthetic.BIOSAMPLE[0]:
                    body = copy.deepcopy(instance.body)
                    if isinstance(body.get("cell_type"), dict):
                        body["reported_cell_type"] = body["annotated_cell"] = dict(body["cell_type"])
                    instance = dataclasses.replace(instance, body=body)
                out.append(instance)
            return out
        lab = Lab(Shared.root / f"alias-{next(_names)}", edit=instances, edit_templates=templates)

        def one_revision(extra_key, pointer):
            def change(o):
                o["template"]["revisions"].pop()
                o["template"].pop("review")
                o["template"]["revisions"][0]["context"][extra_key] = {"pointer": pointer}
                o["context"].append(dict(key=extra_key, availability="beforeTarget", required=False,
                                         multiple="excludeCase", eligibility={"acronym": "CL", "side": "after"}))
                o["baseline"] = False
            return change
        self.refused("TARGET_ALIAS", lab.pin, "tissue", one_revision("reported", "/properties/reported_cell_type"))
        leaking = one_revision("annotated", "/properties/annotated_cell")
        error = self.refused("TARGET_LEAKAGE", lab.build, "tissue", change=leaking)
        self.assertNotIn("http", str(error))

        def tolerated(o):
            leaking(o)
            o["leakage"] = {"maxAnswerEqualContext": 1.0}
        _, build = lab.build("tissue", change=tolerated)
        ledger = load(build / "ledger.json")
        self.assertEqual(ledger["cases"]["occurrences"], len(load(build / "experiment.json")["cases"]))
        self.assertGreater(ledger["answerEqualsContext"]["annotated"], 0)
        self.assertEqual(0, ledger["answerEqualsContext"]["tissue"])

        def unrelated_family(o):
            o["template"]["revisions"][1] = dict(key=synthetic.UNRELATED, target={"pointer": "/properties/cell_type"},
                                                 context={"tissue": {"pointer": "/properties/tissue"}})
        self.refused("UNRELATED_REVISIONS", lab.pin, "tissue", unrelated_family)

    def test_budgets_and_insufficient_groups(self):
        lab = Shared.lab
        for budget in ({"maxCases": 10}, {"maxPermitted": 5}, {"maxRequestBytes": 1000}, {"maxObservationRows": 10}):
            self.refused("BUDGET_EXCEEDED", lab.build, "tissue", change=lambda o, b=budget: o.update(budget=b))
        self.refused("BUDGET_EXCEEDED", lab.build, "assay", change=lambda o: o.update(budget={"maxValuesPerOccurrence": 1}))
        self.refused("PRIMARY_SPLIT_UNAVAILABLE", lab.build, "tissue",
                     change=lambda o: o["experiment"].update(folds=200))

    def test_key_files(self):
        lab = Shared.lab
        self.refused("KEY_EXISTS", keygen, lab.key)
        loose = lab.root / f"loose-{next(_names)}"
        keygen(loose)
        os.chmod(loose, 0o644)
        self.refused("INSECURE_KEY", load_key, loose)
        link = lab.root / f"link-{next(_names)}"
        link.symlink_to(lab.key)
        self.refused("INSECURE_KEY", load_key, link)
        self.refused("KEY_NOT_FOUND", load_key, lab.root / "absent")
        garbled = lab.root / f"garbled-{next(_names)}"
        fd = os.open(garbled, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(b"\xff" * 64)
        self.refused("INVALID_KEY", load_key, garbled)
        self.assertEqual(bytes.fromhex(TEST_KEY), load_key(lab.key))


@requires_engine
class EngineTests(unittest.TestCase):
    """Both engine modes on compiled cases, checked against Python and independent fold plans."""

    def test_baseline_parity_with_the_python_frequency_baseline(self):
        _, build = built("tissue")
        request = load(build / "baseline.json")
        rows = [(c["group"], c["context"]["tissue"], c["answer"]) for c in request["cases"]]
        python = normalized(experiment(rows, request["support"], request["folds"], request["seed"]))
        java = normalized(replayed("tissue")[1]["baseline"]["results"])
        python_scores, java_scores = python.pop("scores"), java.pop("scores")
        self.assertEqual(python, java)
        for model, scores in python_scores.items():
            for key, value in scores.items():
                if isinstance(value, float):
                    self.assertAlmostEqual(value, java_scores[model][key], places=12, msg=f"{model}.{key}")
                else:
                    self.assertEqual(value, java_scores[model][key], f"{model}.{key}")

    def test_unicode_ties_are_present_and_ranked_in_code_point_order(self):
        _, build = built("tissue")
        request = load(build / "baseline.json")
        first, second = synthetic.TIES
        self.assertLess(first, second)
        self.assertGreater(first.encode("utf-16-be"), second.encode("utf-16-be"))
        folds, seed = request["folds"], request["seed"]
        tied = 0
        for fold in range(folds):
            counts = Counter(c["answer"] for c in request["cases"]
                             if assignment(c["group"], folds, seed) != fold and c["answer"] in synthetic.TIES)
            held = [c for c in request["cases"]
                    if assignment(c["group"], folds, seed) == fold and c["answer"] == second]
            if counts[first] and counts[first] == counts[second] and held:
                tied += 1
                self.assertEqual((1, 2), (ranks(counts)[first], ranks(counts)[second]))
        # A held-out second member of a tie scores 1/2 in code point order and 1 in UTF-16 order,
        # so the parity of reciprocal ranks with Python settles the engine's order.
        self.assertGreater(tied, 0)

    def test_engine_reports_agree_with_independent_fold_plans(self):
        _, build = built("tissue")
        request = load(build / "experiment.json")
        report = replayed("tissue")[1]["experiment"]
        folds, seed = request["folds"], request["seed"]
        for name, split in (("accession", lambda c: c["group"]), ("record", lambda c: c["record"])):
            items = [(split(c), [("record", c["record"])]) for c in request["cases"]]
            plan, fold_of = fold_plan(items, folds, seed)
            self.assertEqual(digest(encoded(plan).encode()), report["splits"][name]["splitDigest"], name)
            self.assertEqual(len(plan), report["splits"][name]["groups"])
            by_group = defaultdict(set)
            for i, case in enumerate(request["cases"]):
                by_group[case["group"]].add(fold_of[i])
                by_group[case["record"]].add(fold_of[i])
            if name == "accession":
                self.assertTrue(all(len(f) == 1 for f in by_group.values()))
        self.assertEqual("accession", report["primarySplitStrategy"])
        self.assertEqual(0, report["splits"]["accession"]["referenceOverlap"]["splitGroups"])

        _, build = built("assay")
        request = load(build / "experiment.json")
        report = replayed("assay")[1]["experiment"]
        study = dict(map(tuple, request["reviewedStudyMap"]["groups"]))
        items = [(study[c["record"]], [("record", c["record"])] + ([("duplicate", c["duplicateCluster"])]
                                                                    if "duplicateCluster" in c else []))
                 for c in request["cases"]]
        plan, fold_of = fold_plan(items, request["folds"], request["seed"])
        self.assertEqual(digest(encoded(plan).encode()), report["splits"]["study"]["splitDigest"])
        folds_of = defaultdict(set)
        for i, case in enumerate(request["cases"]):
            for key in (study[case["record"]], case["record"], case.get("duplicateCluster")):
                if key:
                    folds_of[key].add(fold_of[i])
        self.assertTrue(all(len(f) == 1 for f in folds_of.values()))
        split = report["splits"]["study"]
        self.assertGreater(split["duplicateClustersBound"], 0)
        self.assertEqual(0, split["duplicateClusterOverlap"]["splitGroups"])
        self.assertEqual("UNAVAILABLE", report["splits"]["project"]["status"])
        self.assertIn("project", report["splits"]["project"]["unavailableReason"])
        self.assertEqual("study", report["primarySplitStrategy"])
        self.assertEqual(0, report["unmatchedEligibleCases"])

    def test_abstention_is_reported_not_hidden(self):
        cases_ = load(built("tissue")[1] / "baseline.json")["cases"]
        abstain = replayed("tissue")[1]["baseline"]["results"]["scores"]["abstain"]
        self.assertLess(abstain["issued"], len(cases_))
        self.assertAlmostEqual(abstain["issued"] / len(cases_), abstain["coverage"], places=12)
        for name in ("tissue", "assay"):
            report = replayed(name)[1]["experiment"]
            models = report["splits"][report["primarySplitStrategy"]]["models"]
            for model in ("abstain", "multiContextAbstain"):
                self.assertEqual(models[model]["n"], models[model]["issued"] + models[model]["abstained"], model)
            self.assertGreater(models["abstain"]["abstained"] + models["multiContextAbstain"]["abstained"], 0)

    def test_replay_reruns_are_identical(self):
        lab = Shared.lab
        first, _ = replayed("tissue")
        again, _ = lab.replay(built("tissue")[1], ("baseline", "experiment"))
        self.assertEqual(first["replay"], again["replay"])
        self.assertTrue(again["reused"])

    def test_changing_a_held_out_target_changes_only_its_own_contribution(self):
        lab = Shared.lab
        _, build = built("tissue")
        request = load(build / "baseline.json")
        folds, seed, support = request["folds"], request["seed"], request["support"]
        fold_of = {c["case"]: assignment(c["group"], folds, seed) for c in request["cases"]}
        choice = None
        for case in request["cases"]:
            fold = fold_of[case["case"]]
            training = [(c["context"]["tissue"], c["answer"]) for c in request["cases"] if fold_of[c["case"]] != fold]
            conditional = Counter(a for t, a in training if t == case["context"]["tissue"])
            if sum(conditional.values()) < support or ranks(conditional).get(case["answer"], 99) > 3:
                continue
            others = [iri for iri in request["permitted"] if ranks(conditional).get(iri, 99) > 3]
            choice = case, fold, training, others[0]
            break
        self.assertIsNotNone(choice)
        case, fold, training, replacement = choice
        keys = lab.keys("tissue")
        instance = next(i for i in lab.ws.instances
                        if i.template in synthetic.BIOSAMPLE and keys.make("case", lab.number(i.key), []) == case["case"])

        def edit(instances):
            out = []
            for item in instances:
                if item.key == instance.key:
                    body = copy.deepcopy(item.body)
                    body["cell_type"] = {"@id": replacement}
                    item = dataclasses.replace(item, body=body)
                out.append(item)
            return out
        changed = Lab(Shared.root / f"metamorphic-{next(_names)}", key=lab.key, edit=edit)
        _, changed_build = changed.build("tissue")
        before_cases = {c["case"]: c for c in load(build / "experiment.json")["cases"]}
        after_cases = {c["case"]: c for c in load(changed_build / "experiment.json")["cases"]}
        self.assertEqual(set(before_cases), set(after_cases))
        for key, item in before_cases.items():
            expected = dict(item, answer=replacement) if key == case["case"] else item
            self.assertEqual(expected, after_cases[key])
        self.assertEqual(load(build / "ledger.json")["splits"], load(changed_build / "ledger.json")["splits"])

        before = normalized(replayed("tissue")[1]["baseline"]["results"])
        _, outputs = changed.replay(changed_build, ("baseline", "experiment"))
        after = normalized(outputs["baseline"]["results"])
        self.assertEqual(before["splitDigest"], after["splitDigest"])
        want = dict(before["folds"][fold])
        old = contribution(case["answer"], case["context"]["tissue"], training, support)
        new = contribution(replacement, case["context"]["tissue"], training, support)
        for metric in ("unseen", "global", "tissue", "abstain", "fallbackHits"):
            want[metric] += new[metric] - old[metric]
        self.assertEqual(want, after["folds"][fold])
        self.assertNotEqual(old, new)
        for other in range(folds):
            self.assertEqual((before["folds"][other]["test"], before["folds"][other]["train"]),
                             (after["folds"][other]["test"], after["folds"][other]["train"]))
        for name in ("accession", "record"):
            self.assertEqual(
                [replayed("tissue")[1]["experiment"]["splits"][name][k] for k in ("n", "groups", "splitDigest")],
                [outputs["experiment"]["splits"][name][k] for k in ("n", "groups", "splitDigest")])

    def test_changed_record_order_keeps_proxy_grouped_results(self):
        lab = Shared.lab
        reordered = Lab(Shared.root / f"reversed-{next(_names)}", key=lab.key, edit=lambda items: items[::-1])
        _, build = built("tissue")
        _, other = reordered.build("tissue")
        first, second = load(build / "ledger.json"), load(other / "ledger.json")
        self.assertEqual(first["stages"], second["stages"])
        self.assertEqual(first["splits"]["accession"], second["splits"]["accession"])

        def content(path):
            return sorted(encoded([c["group"], c["context"], c["answer"]]) for c in load(path)["cases"])
        self.assertEqual(content(build / "experiment.json"), content(other / "experiment.json"))
        _, outputs = reordered.replay(other, ("baseline", "experiment"))
        self.assertEqual(replayed("tissue")[1]["baseline"]["results"], outputs["baseline"]["results"])
        before = replayed("tissue")[1]["experiment"]["splits"]["accession"]["models"]
        after = outputs["experiment"]["splits"]["accession"]["models"]
        for model in before:
            for key in ("n", "issued", "hitsTop1", "hitsTop3", "abstained"):
                self.assertEqual(before[model][key], after[model][key], f"{model}.{key}")
            for key in ("top3", "mrr", "coverage"):
                self.assertAlmostEqual(before[model][key], after[model][key], places=12, msg=f"{model}.{key}")

    def test_changed_order_of_repeated_values_changes_nothing(self):
        def edit(instances):
            out = []
            for instance in instances:
                if instance.template == synthetic.ASSAY:
                    body = copy.deepcopy(instance.body)
                    for sample in body.get("samples", []):
                        for assay in sample.get("assays", []):
                            assay["readout"].reverse()
                    body.get("condition", []).reverse()
                    instance = dataclasses.replace(instance, body=body)
                out.append(instance)
            return out
        reordered = Lab(Shared.root / f"repeats-{next(_names)}", key=Shared.lab.key, edit=edit)
        _, build = reordered.build("assay")
        self.assertEqual(load(built("assay")[1] / "experiment.json")["cases"], load(build / "experiment.json")["cases"])


@requires_engine
@unittest.skipUnless(os.environ.get("CEDAR_CONTEXT_SCALE"), "set CEDAR_CONTEXT_SCALE=60000 to run the scale trial")
class ScaleTrial(unittest.TestCase):
    """At least 100,000 coded observations through import, compilation and both engine modes."""

    def test_scale(self):
        count = int(os.environ["CEDAR_CONTEXT_SCALE"])
        root = Shared.root / "scale"
        clock = time.perf_counter()
        lab = Lab(root, biosample_count=count, assay_count=count // 30)
        generated = time.perf_counter() - clock
        with closing(open_index(lab.ws.observations)) as db:
            coded = db.execute("SELECT count(*) FROM answer WHERE status='coded'").fetchone()[0]
        self.assertGreaterEqual(coded, 100_000)
        clock = time.perf_counter()
        summary, build = lab.build("tissue", change=lambda o: o["experiment"].update(bootstrapSamples=100))
        compiled = time.perf_counter() - clock
        clock = time.perf_counter()
        _, outputs = lab.replay(build, ("baseline",))
        baseline_seconds = time.perf_counter() - clock
        clock = time.perf_counter()
        _, outputs_experiment = lab.replay(build, ("experiment",))
        experiment_seconds = time.perf_counter() - clock
        request = load(build / "baseline.json")
        rows = [(c["group"], c["context"]["tissue"], c["answer"]) for c in request["cases"]]
        python = normalized(experiment(rows, request["support"], request["folds"], request["seed"]))
        java = normalized(outputs["baseline"]["results"])
        for key in ("n", "groups", "splitDigest", "folds", "fallback", "unseen", "pairedTop3", "fallbackHits"):
            self.assertEqual(python[key], java[key], key)
        unit = 1 if sys.platform == "darwin" else 1024
        report = dict(codedObservations=coded, cases=summary["cases"]["occurrences"],
                      records=summary["cases"]["records"], occurrences=summary["occurrences"],
                      excluded={k: v for k, v in summary["excluded"].items() if v},
                      engineExcluded=outputs_experiment["experiment"]["excludedRawByReason"],
                      seconds=dict(generate=round(generated, 2), compile=round(compiled, 2),
                                   baseline=round(baseline_seconds, 2), experiment=round(experiment_seconds, 2)),
                      peakResidentMiB=dict(
                          python=round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * unit / 2**20),
                          engine=round(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * unit / 2**20)),
                      primary=outputs_experiment["experiment"]["primarySplitStrategy"])
        print("\nscale trial " + encoded(report), file=sys.stderr)


if __name__ == "__main__":
    unittest.main()
