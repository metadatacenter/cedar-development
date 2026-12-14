#!/usr/bin/env python3
"""Occurrence joins, context states and the attrition ledger for cedar_context_cases.py.

A case is one occurrence of the target field: a record plus the repeat indices of the target's
parent elements. A context value joins to it by record, exact template revision and only the
repeat indices the two fields share. A value from a sibling repeat therefore never reaches another
occurrence. No join forms a Cartesian product, because every observation row is indexed once and
every occurrence looks up only its own shared indices.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
import itertools
import json

from cedar_case_evidence import engine_id
from cedar_case_task import TaskError

TARGET = "@target"
STATUSES = frozenset({"coded", "missing", "malformed", "uncoded"})
ROWS = "SELECT record,context,ordinal,iri,status FROM answer WHERE field=? ORDER BY record,context,ordinal"


@dataclass(frozen=True)
class FieldBinding:
    field: int
    path: tuple
    permitted: frozenset | None = None


@dataclass(frozen=True)
class RevisionBinding:
    revision: int
    target: FieldBinding
    context: dict


@dataclass
class Case:
    record: int
    occurrence: tuple
    revision: int
    answers: tuple
    context: dict
    accession: str | None


def relation(target_path, context_path):
    """How a context field reaches a target occurrence: the number of repeat indices the two
    share, and whether one occurrence can see several context values (fan-out)."""
    t, c = target_path[:-1], context_path[:-1]
    common = 0
    while common < min(len(t), len(c)) and t[common] == c[common]:
        common += 1
    shared = sum(1 for _, repeated in t[:common] if repeated)
    fanout = any(repeated for _, repeated in c[common:]) or context_path[-1][1]
    return shared, fanout


def stage_names(task, gates):
    names = ["targetMissing", "targetMalformed", "targetUncoded", "targetInvalidIdentifier"]
    if task.target_values == "single":
        names.append("targetMultiValued")
    names.append("targetOutOfSet")
    for spec in task.context:
        if spec.multiple == "excludeCase":
            names.append("contextAmbiguous:" + spec.key)
        if spec.required:
            names.append("contextNotCoded:" + spec.key)
    return names + [name for name, _ in gates]


class _Contexts:
    """Parses each distinct repeat-context string once."""

    def __init__(self):
        self.cache = {}

    def __call__(self, text):
        value = self.cache.get(text)
        if value is None:
            parsed = json.loads(text) if isinstance(text, str) else None
            if not isinstance(parsed, list) or not all(type(i) is int and i >= 0 for i in parsed):
                raise TaskError("CORRUPT_OBSERVATIONS", "An observation has an invalid repeat context")
            value = self.cache[text] = tuple(parsed)
        return value


def _target_outcome(rows, values, permitted):
    statuses = [row[4] for row in rows]
    if not STATUSES.issuperset(statuses):
        raise TaskError("CORRUPT_OBSERVATIONS", "An observation has an unknown status")
    if all(s == "missing" for s in statuses):
        return "targetMissing", None
    if "malformed" in statuses:
        return "targetMalformed", None
    if "uncoded" in statuses:
        return "targetUncoded", None
    coded = [row[3] for row in rows if row[4] == "coded"]
    if not all(engine_id(iri) for iri in coded):
        return "targetInvalidIdentifier", None
    if values == "single" and len(rows) > 1:
        return "targetMultiValued", None
    if any(iri not in permitted for iri in coded):
        return "targetOutOfSet", None
    return None, tuple(sorted(set(coded)))


def context_state(rows, permitted):
    """One context key's state for one occurrence. Only permitted members are ever exported, so
    a value outside the context's verified set is kept as a withheld state, never as text."""
    valid, unresolved = set(), False
    for row in rows:
        status, iri = row[4], row[3]
        if status not in STATUSES:
            raise TaskError("CORRUPT_OBSERVATIONS", "An observation has an unknown status")
        if status == "coded" and engine_id(iri):
            valid.add(iri)
        elif status != "missing":
            unresolved = True
    if len(valid) > 1:
        return "ambiguous", tuple(sorted(iri for iri in valid if iri in permitted))
    if valid:
        iri = next(iter(valid))
        return ("coded", iri) if iri in permitted else ("outOfSet", None)
    return ("unresolved", None) if unresolved else ("missing", None)


def _streams(db, binding):
    fields = {TARGET: binding.target.field, **{k: f.field for k, f in binding.context.items()}}
    return {name: itertools.groupby(db.execute(ROWS, (field,)), key=lambda row: row[0])
            for name, field in fields.items()}


def compile_cases(db, task, bindings, permitted, gates, budget):
    """Join every occurrence of the target in the cohort and assign it to its first failing stage.

    `gates` lists record-level stages applied last, as (name, predicate on record and accession
    proxy) pairs. Returns the cases and the per-stage occurrence and record counts."""
    names = stage_names(task, gates)
    position = {name: i for i, name in enumerate(names)}
    excluded = Counter()
    excluded_records = defaultdict(set)
    furthest = {}
    cases = []
    rows_read = 0
    parse = _Contexts()
    specs = {spec.key: spec for spec in task.context}
    limit = budget["maxValuesPerOccurrence"]
    occurrences = 0

    for binding in sorted(bindings, key=lambda b: b.revision):
        depth = sum(1 for _, repeated in binding.target.path[:-1] if repeated)
        shapes = {k: relation(binding.target.path, f.path) for k, f in binding.context.items()}
        streams = _streams(db, binding)
        heads = {name: next(stream, None) for name, stream in streams.items()}
        records = db.execute("SELECT record,accession_group FROM record WHERE revision=? AND status='joined' "
                             "ORDER BY record", (binding.revision,))
        for record, accession in records:
            fetched = {}
            for name, stream in streams.items():
                head = heads[name]
                if head is not None and head[0] < record:
                    raise TaskError("CORRUPT_OBSERVATIONS", "Observations reference a record outside the cohort")
                if head is not None and head[0] == record:
                    fetched[name] = list(head[1])
                    heads[name] = next(stream, None)
                else:
                    fetched[name] = []
                rows_read += len(fetched[name])
            if rows_read > budget["maxObservationRows"]:
                raise TaskError("BUDGET_EXCEEDED", "The task reads more observations than budget.maxObservationRows")

            grouped = defaultdict(list)
            for row in fetched[TARGET]:
                grouped[parse(row[1])].append(row)
            indexes = {}
            for key, (shared, _) in shapes.items():
                index = defaultdict(list)
                for row in fetched[key]:
                    c = parse(row[1])
                    index[c[:shared] if len(c) >= shared else c].append(row)
                indexes[key] = index

            for occurrence in sorted(grouped):
                rows = grouped[occurrence]
                occurrences += 1
                if len(rows) > limit:
                    raise TaskError("BUDGET_EXCEEDED", "An occurrence holds more values than budget.maxValuesPerOccurrence")
                stage, answers = _target_outcome(rows, task.target_values, permitted)
                context = {}
                if stage is None:
                    if len(occurrence) != depth:
                        raise TaskError("CORRUPT_OBSERVATIONS", "A coded answer lacks its parent repeat indices")
                    for key in sorted(shapes):
                        shared, _ = shapes[key]
                        # Rows are indexed under their shared indices, or under a shorter prefix when
                        # an enclosing element is missing, so each lookup key is distinct.
                        matched = []
                        for size in range(shared + 1):
                            matched.extend(indexes[key].get(occurrence[:size], ()))
                        if len(matched) > limit:
                            raise TaskError("BUDGET_EXCEEDED",
                                            "An occurrence sees more context values than budget.maxValuesPerOccurrence")
                        state = context_state(matched, binding.context[key].permitted)
                        context[key] = state
                        spec = specs[key]
                        if state[0] == "ambiguous" and spec.multiple == "excludeCase":
                            stage = "contextAmbiguous:" + key
                            break
                        if spec.required and state[0] != "coded":
                            stage = "contextNotCoded:" + key
                            break
                if stage is None:
                    for name, admits in gates:
                        if not admits(record, accession):
                            stage = name
                            break
                index = position[stage] if stage is not None else len(names)
                furthest[record] = max(furthest.get(record, -1), index)
                if stage is not None:
                    excluded[stage] += 1
                    excluded_records[stage].add(record)
                    continue
                cases.append(Case(record, occurrence, binding.revision, answers, context, accession))
                if len(cases) > budget["maxCases"]:
                    raise TaskError("BUDGET_EXCEEDED", "The cohort holds more cases than budget.maxCases")
        if any(head is not None for head in heads.values()):
            raise TaskError("CORRUPT_OBSERVATIONS", "Observations reference a record outside the cohort")

    stages = []
    remaining_occurrences = occurrences
    for i, name in enumerate(names):
        remaining_occurrences -= excluded[name]
        stages.append(dict(stage=name,
                           excluded=dict(occurrences=excluded[name], records=len(excluded_records[name])),
                           remaining=dict(occurrences=remaining_occurrences,
                                          records=sum(1 for v in furthest.values() if v > i))))
    totals = dict(occurrences=occurrences, records=len(furthest), rowsRead=rows_read)
    return cases, stages, totals


def context_summary(cases, keys):
    """Per context key, occurrences and distinct records in each state, over the final cases."""
    summary = {}
    for key in keys:
        counts, records = Counter(), defaultdict(set)
        for case in cases:
            state = case.context[key][0]
            counts[state] += 1
            records[state].add(case.record)
        summary[key] = {state: dict(occurrences=counts[state], records=len(records[state]))
                        for state in sorted(counts)}
    return summary


def answer_equal_context(cases, keys):
    """Per key, the number of cases whose context value equals one of their own answers. Such a
    match is the signature of a target alias or an answer-derived variable."""

    def leaks(case, key):
        state, value = case.context[key]
        if state == "coded":
            return value in case.answers
        return state == "ambiguous" and not set(value).isdisjoint(case.answers)

    return {key: sum(1 for c in cases if leaks(c, key)) for key in keys}
