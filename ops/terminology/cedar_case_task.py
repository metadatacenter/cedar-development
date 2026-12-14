#!/usr/bin/env python3
"""Typed, versioned prediction-task files for cedar_context_cases.py.

A task names one target field, the context fields whose values exist before the target is
answered, the exact evidence that defines permitted answers, and the grouping that keeps related
cases in one fold. A draft may leave identities unpinned. `cedar_context_cases.py pin` fills them
from the exact inputs, and every other command requires a pinned task.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
import re

from cedar_observations import steps

FORMAT = "cedar-context-task"
VERSION = 1
# The engine chooses its primary split in this order (ExperimentRunner.choosePrimarySplit).
SPLIT_PREFERENCE = ("study", "project", "accession", "record")
SIDES = ("before", "after")
ROOT_POLICIES = ("DESCENDANTS", "INCLUSIVE")
AVAILABILITY = ("beforeTarget", "afterTarget", "derivedFromTarget")
MULTIPLE_POLICIES = ("multiplet", "excludeCase")
CONFLICT_RESOLUTIONS = ("WEIGHTED_SHRINKAGE", "SPECIFICITY_PRIORITY", "ABSTAIN_ON_CONFLICT")
# ModelTrainer pairs only the first eight coded context keys of a case.
MAX_CONTEXT_FIELDS = 8
MAX_REVISIONS = 16
ENGINE_MAX_INPUT_BYTES = 256 * 1024 * 1024
REVIEWED_UNITS = ("study", "project", "duplicates")

TASK_KEY = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
CONTEXT_KEY = re.compile(r"[a-z][A-Za-z0-9_]{0,63}")
FAMILY_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
ACRONYM = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
HEX64 = re.compile(r"[0-9a-f]{64}")

EXPERIMENT_DEFAULTS = dict(
    smoothingAlpha=10.0,
    pairSmoothingAlpha=5.0,
    tuneWithinTrainingFolds=True,
    bootstrapSamples=500,
    abstentionMaxEntropy=0.85,
    abstentionMinTopMargin=0.05,
    conflictResolution="WEIGHTED_SHRINKAGE",
    runPrefixSimulation=True,
    runContextAblations=True,
    runNegativeControl=True,
)
BUDGET_DEFAULTS = dict(
    maxCases=500_000,
    maxObservationRows=10_000_000,
    maxPermitted=2_000_000,
    maxValuesPerOccurrence=256,
    maxRequestBytes=ENGINE_MAX_INPUT_BYTES,
)


class TaskError(ValueError):
    """A refusal with a stable code. The message never carries record data."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def strict_json(data, label):
    """Parse UTF-8 JSON, rejecting duplicate keys, non-finite constants and invalid text."""

    def reject(value):
        raise TaskError("INVALID_JSON", f"{label}: unsupported constant {value}")

    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise TaskError("INVALID_JSON", f"{label}: duplicate key")
        return result

    try:
        text = data.decode("utf-8") if isinstance(data, bytes) else data
        return json.loads(text, parse_constant=reject, object_pairs_hook=unique)
    except UnicodeDecodeError as exc:
        raise TaskError("INVALID_JSON", f"{label}: invalid UTF-8") from exc
    except json.JSONDecodeError as exc:
        raise TaskError("INVALID_JSON", f"{label}: malformed JSON") from exc


@dataclass(frozen=True)
class FieldRef:
    pointer: str
    fingerprint: str | None


@dataclass(frozen=True)
class Revision:
    key: str
    sha256: str | None
    target: FieldRef
    context: dict


@dataclass(frozen=True)
class Eligibility:
    acronym: str
    side: str
    run: str | None
    root_policy: str | None
    releases: dict | None


@dataclass(frozen=True)
class ContextSpec:
    key: str
    availability: str
    required: bool
    multiple: str
    eligibility: Eligibility


@dataclass(frozen=True)
class Task:
    task: str
    scope: str
    cohort: str
    inputs: dict | None
    family: str
    revisions: tuple
    review: dict | None
    target_values: str
    target_eligibility: Eligibility
    context: tuple
    primary: str
    compare: tuple
    reviewed: dict
    experiment: dict
    max_answer_equal_context: float
    budget: dict
    baseline: bool

    @property
    def splits(self):
        return (self.primary, *self.compare)

    def canonical(self):
        """The normalized task: defaults filled, contexts ordered by key, JSON-ready."""

        def eligibility(e):
            out = dict(acronym=e.acronym, side=e.side)
            if e.run is not None:
                out.update(run=e.run, rootPolicy=e.root_policy, releases=dict(sorted(e.releases.items())))
            return out

        def field(ref):
            out = dict(pointer=ref.pointer)
            if ref.fingerprint is not None:
                out["fingerprint"] = ref.fingerprint
            return out

        revisions = []
        for rev in self.revisions:
            item = dict(key=rev.key, target=field(rev.target),
                        context={k: field(v) for k, v in sorted(rev.context.items())})
            if rev.sha256 is not None:
                item["sha256"] = rev.sha256
            revisions.append(item)
        template = dict(family=self.family, revisions=revisions)
        if self.review is not None:
            template["review"] = dict(self.review)
        out = dict(
            format=FORMAT, version=VERSION, task=self.task, scope=self.scope, cohort=self.cohort,
            template=template,
            target=dict(values=self.target_values, eligibility=eligibility(self.target_eligibility)),
            context=[dict(key=c.key, availability=c.availability, required=c.required, multiple=c.multiple,
                          eligibility=eligibility(c.eligibility)) for c in self.context],
            grouping=dict(primary=self.primary, compare=list(self.compare),
                          reviewed={unit: ({} if sha is None else dict(sha256=sha))
                                    for unit, sha in sorted(self.reviewed.items())}),
            experiment=dict(sorted(self.experiment.items())),
            leakage=dict(maxAnswerEqualContext=self.max_answer_equal_context),
            budget=dict(sorted(self.budget.items())),
            baseline=self.baseline,
        )
        if self.inputs is not None:
            out["inputs"] = self.inputs
        return out

    def is_pinned(self):
        return (self.inputs is not None and all(r.sha256 for r in self.revisions)
                and all(f.fingerprint for r in self.revisions for f in (r.target, *r.context.values()))
                and all(e.run for e in (self.target_eligibility, *(c.eligibility for c in self.context)))
                and all(self.reviewed.values()))


def _object(value, where, required=(), optional=()):
    if not isinstance(value, dict):
        raise TaskError("INVALID_TASK", f"{where} must be an object")
    unknown = sorted(set(value) - set(required) - set(optional))
    if unknown:
        raise TaskError("UNKNOWN_KEY", f"{where} has unsupported keys {unknown}")
    missing = [k for k in required if k not in value]
    if missing:
        raise TaskError("MISSING_KEY", f"{where} is missing {missing}")
    return value


def _match(pattern, value, where):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise TaskError("INVALID_TASK", f"{where} has an invalid value")
    return value


def _hex(value, where, pinned):
    if value is None and not pinned:
        return None
    return _match(HEX64, value, where)


def _int(value, where, low, high=2**63 - 1):
    if type(value) is not int or not low <= value <= high:
        raise TaskError("INVALID_TASK", f"{where} must be an integer in [{low}, {high}]")
    return value


def _float(value, where, low, *, exclusive=False, high=None):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise TaskError("INVALID_TASK", f"{where} must be a finite number")
    value = float(value)
    if value < low or (exclusive and value == low) or (high is not None and value > high):
        raise TaskError("INVALID_TASK", f"{where} is out of range")
    return value


def _bool(value, where):
    if type(value) is not bool:
        raise TaskError("INVALID_TASK", f"{where} must be true or false")
    return value


def _text(value, where, limit=1024):
    if (not isinstance(value, str) or not value.strip() or value != value.strip() or len(value) > limit
            or any(ord(c) < 0x20 or ord(c) == 0x7F or 0xD800 <= ord(c) <= 0xDFFF for c in value)):
        raise TaskError("INVALID_TASK", f"{where} must be a trimmed, printable string")
    return value


def _pointer(value, where):
    _text(value, where, 4096)
    if not value.startswith("/properties/"):
        raise TaskError("INVALID_POINTER", f"{where} must be a template field pointer")
    try:
        steps(value)
    except ValueError as exc:
        raise TaskError("INVALID_POINTER", f"{where}: {exc}") from exc
    return value


def _field(value, where, pinned):
    obj = _object(value, where, ("pointer",), ("fingerprint",))
    return FieldRef(_pointer(obj["pointer"], where + ".pointer"),
                    _hex(obj.get("fingerprint"), where + ".fingerprint", pinned))


def _eligibility(value, where, pinned):
    pin_keys = ("run", "rootPolicy", "releases")
    obj = _object(value, where, ("acronym", "side") + (pin_keys if pinned else ()), () if pinned else pin_keys)
    acronym = _match(ACRONYM, obj["acronym"], where + ".acronym")
    side = obj["side"]
    if side not in SIDES:
        raise TaskError("INVALID_TASK", f"{where}.side must be before or after")
    present = [k for k in pin_keys if k in obj]
    if present and len(present) != len(pin_keys):
        raise TaskError("INVALID_TASK", f"{where} must pin run, rootPolicy and releases together")
    if not present:
        return Eligibility(acronym, side, None, None, None)
    run = _match(HEX64, obj["run"], where + ".run")
    if obj["rootPolicy"] not in ROOT_POLICIES:
        raise TaskError("INVALID_TASK", f"{where}.rootPolicy must be DESCENDANTS or INCLUSIVE")
    releases = obj["releases"]
    if not isinstance(releases, dict) or not releases:
        raise TaskError("INVALID_TASK", f"{where}.releases must be a non-empty object")
    for name, version in releases.items():
        _match(ACRONYM, name, where + ".releases key")
        _text(version, f"{where}.releases.{name}", 256)
        if version.lower() == "latest":
            raise TaskError("FLOATING_RELEASE", f"{where}.releases.{name} must be an exact release")
    if acronym not in releases:
        raise TaskError("INVALID_TASK", f"{where}.releases must assign {acronym}")
    return Eligibility(acronym, side, run, obj["rootPolicy"], dict(releases))


def parse(data, *, pinned=True):
    """Parse and statically validate a task. Pinned tasks must carry every identity."""
    root = _object(strict_json(data, "task"), "task",
                   ("format", "version", "task", "scope", "cohort", "template", "target", "context",
                    "grouping", "experiment"),
                   ("inputs", "leakage", "budget", "baseline"))
    if root["format"] != FORMAT or root["version"] != VERSION or type(root["version"]) is not int:
        raise TaskError("UNSUPPORTED_FORMAT", f"Expected format {FORMAT} version {VERSION}")
    name = _match(TASK_KEY, root["task"], "task.task")
    scope = _text(root["scope"], "task.scope")
    cohort = _match(TASK_KEY, root["cohort"], "task.cohort")

    inputs = None
    if "inputs" in root:
        obj = _object(root["inputs"], "inputs", ("usage", "observations"))
        usage = _object(obj["usage"], "inputs.usage", ("corpus", "logicalDigest", "sha256"))
        observed = _object(obj["observations"], "inputs.observations", ("identity", "sha256"))
        inputs = dict(
            usage={k: _match(HEX64, usage[k], "inputs.usage." + k) for k in ("corpus", "logicalDigest", "sha256")},
            observations={k: _match(HEX64, observed[k], "inputs.observations." + k) for k in ("identity", "sha256")})
    elif pinned:
        raise TaskError("UNPINNED_TASK", "Pin the task's input identities first")

    context_items = root["context"]
    if not isinstance(context_items, list) or not context_items:
        raise TaskError("INVALID_TASK", "task.context must list at least one context field")
    if len(context_items) > MAX_CONTEXT_FIELDS:
        raise TaskError("TOO_MANY_CONTEXT_FIELDS",
                        f"The engine pairs at most {MAX_CONTEXT_FIELDS} context fields per case")
    contexts = {}
    for i, item in enumerate(context_items):
        where = f"context[{i}]"
        obj = _object(item, where, ("key", "availability", "required", "multiple", "eligibility"))
        key = _match(CONTEXT_KEY, obj["key"], where + ".key")
        if key in contexts:
            raise TaskError("DUPLICATE_CONTEXT", f"Context key {key} appears twice")
        availability = obj["availability"]
        if availability not in AVAILABILITY:
            raise TaskError("INVALID_TASK", f"{where}.availability must be one of {list(AVAILABILITY)}")
        if availability != "beforeTarget":
            raise TaskError("UNAVAILABLE_CONTEXT",
                            f"Context {key} is declared {availability}. Only values recorded before the "
                            "target is answered can be features")
        if obj["multiple"] not in MULTIPLE_POLICIES:
            raise TaskError("INVALID_TASK", f"{where}.multiple must be multiplet or excludeCase")
        contexts[key] = ContextSpec(key, availability, _bool(obj["required"], where + ".required"), obj["multiple"],
                                    _eligibility(obj["eligibility"], where + ".eligibility", pinned))

    template = _object(root["template"], "template", ("family", "revisions"), ("review",))
    family = _match(FAMILY_KEY, template["family"], "template.family")
    items = template["revisions"]
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_REVISIONS:
        raise TaskError("INVALID_TASK", f"template.revisions must list 1 to {MAX_REVISIONS} revisions")
    revisions = []
    for i, item in enumerate(items):
        where = f"template.revisions[{i}]"
        obj = _object(item, where, ("key", "target", "context"), ("sha256",))
        target = _field(obj["target"], where + ".target", pinned)
        mapped = obj["context"]
        if not isinstance(mapped, dict) or set(mapped) != set(contexts):
            raise TaskError("INCOMPLETE_REVISION_MAP", f"{where}.context must map exactly the task's context keys")
        fields = {key: _field(mapped[key], f"{where}.context.{key}", pinned) for key in sorted(mapped)}
        pointers = [target.pointer] + [f.pointer for f in fields.values()]
        if target.pointer in pointers[1:]:
            raise TaskError("TARGET_IN_CONTEXT", f"{where} binds the target field as context")
        if len(set(pointers)) != len(pointers):
            raise TaskError("DUPLICATE_MAPPING", f"{where} binds one field to two context keys")
        revisions.append(Revision(_text(obj["key"], where + ".key", 4096),
                                  _hex(obj.get("sha256"), where + ".sha256", pinned), target, fields))
    if len({r.key for r in revisions}) != len(revisions):
        raise TaskError("DUPLICATE_MAPPING", "A template revision appears twice")
    review = None
    if "review" in template:
        obj = _object(template["review"], "template.review", ("reviewed", "reference"))
        if obj["reviewed"] is not True:
            raise TaskError("UNREVIEWED_MAP", "template.review.reviewed must be true")
        review = dict(reviewed=True, reference=_text(obj["reference"], "template.review.reference", 256))
    if len(revisions) > 1 and review is None:
        raise TaskError("UNREVIEWED_MAP", "Cross-revision maps must carry a review")

    target = _object(root["target"], "target", ("values", "eligibility"))
    if target["values"] not in ("single", "multiple"):
        raise TaskError("INVALID_TASK", "target.values must be single or multiple")

    grouping = _object(root["grouping"], "grouping", ("primary",), ("compare", "reviewed"))
    primary = grouping["primary"]
    if primary not in SPLIT_PREFERENCE:
        raise TaskError("UNSUPPORTED_SPLIT", f"grouping.primary must be one of {list(SPLIT_PREFERENCE)}")
    compare = grouping.get("compare", [])
    if (not isinstance(compare, list) or any(s not in SPLIT_PREFERENCE for s in compare)
            or len(set(compare)) != len(compare) or primary in compare):
        raise TaskError("UNSUPPORTED_SPLIT", "grouping.compare must list distinct supported splits other than primary")
    rank = SPLIT_PREFERENCE.index
    if any(rank(s) < rank(primary) for s in compare):
        raise TaskError("SPLIT_ORDER", "The engine would choose a comparison split as primary. "
                                       f"Order of preference: {list(SPLIT_PREFERENCE)}")
    compare = tuple(sorted(compare, key=rank))
    reviewed = {}
    for unit, value in _object(grouping.get("reviewed", {}), "grouping.reviewed", (), REVIEWED_UNITS).items():
        ref = _object(value, f"grouping.reviewed.{unit}", ("sha256",) if pinned else (), () if pinned else ("sha256",))
        reviewed[unit] = _hex(ref.get("sha256"), f"grouping.reviewed.{unit}.sha256", pinned)
    for unit in ("study", "project"):
        if (unit in reviewed) != (unit in (primary, *compare)):
            raise TaskError("REVIEWED_MAP_MISMATCH", f"Request the {unit} split exactly when a reviewed {unit} map is supplied")

    exp = _object(root["experiment"], "experiment", ("seed", "folds", "support"), tuple(EXPERIMENT_DEFAULTS))
    experiment = dict(EXPERIMENT_DEFAULTS)
    experiment.update(seed=_int(exp["seed"], "experiment.seed", 0), folds=_int(exp["folds"], "experiment.folds", 2, 1000),
                      support=_int(exp["support"], "experiment.support", 1))
    for key in ("smoothingAlpha", "pairSmoothingAlpha"):
        if key in exp:
            experiment[key] = _float(exp[key], "experiment." + key, 0.0, exclusive=True)
    for key in ("abstentionMaxEntropy", "abstentionMinTopMargin"):
        if key in exp:
            experiment[key] = _float(exp[key], "experiment." + key, 0.0)
    for key in ("tuneWithinTrainingFolds", "runPrefixSimulation", "runContextAblations", "runNegativeControl"):
        if key in exp:
            experiment[key] = _bool(exp[key], "experiment." + key)
    if "bootstrapSamples" in exp:
        experiment["bootstrapSamples"] = _int(exp["bootstrapSamples"], "experiment.bootstrapSamples", 100, 1_000_000)
    if "conflictResolution" in exp:
        if exp["conflictResolution"] not in CONFLICT_RESOLUTIONS:
            raise TaskError("INVALID_TASK", "experiment.conflictResolution is not an engine policy")
        experiment["conflictResolution"] = exp["conflictResolution"]

    leakage = _object(root.get("leakage", {}), "leakage", (), ("maxAnswerEqualContext",))
    ceiling = _float(leakage.get("maxAnswerEqualContext", 0.0), "leakage.maxAnswerEqualContext", 0.0, high=1.0)
    budget = dict(BUDGET_DEFAULTS)
    for key, value in _object(root.get("budget", {}), "budget", (), tuple(BUDGET_DEFAULTS)).items():
        budget[key] = _int(value, "budget." + key, 1, ENGINE_MAX_INPUT_BYTES if key == "maxRequestBytes" else 2**31 - 1)
    baseline = _bool(root.get("baseline", True), "baseline")

    return Task(name, scope, cohort, inputs, family, tuple(revisions), review, target["values"],
                _eligibility(target["eligibility"], "target.eligibility", pinned),
                tuple(contexts[k] for k in sorted(contexts)), primary, compare, reviewed, experiment, ceiling,
                budget, baseline)
