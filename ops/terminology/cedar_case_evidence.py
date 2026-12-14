#!/usr/bin/env python3
"""Exact permitted-answer evidence for cedar_context_cases.py.

Reads one side of a verified research replay run through cedar_research_index's verified readers
and accepts it only when that side carries complete inline members. From it the module rebuilds
the constraint evidence the reference engine parses (PrecomputedEvidenceProvider.parseSnapshot),
digest included. Evidence the engine would treat as unusable is refused here, because the engine
would otherwise reject every case as a disallowed answer.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cedar_research_index as run_index
from cedar_case_task import HEX64, ROOT_POLICIES, TaskError, strict_json
from cedar_usage_index import digest, encoded

MAX_IDENTIFIER_UNITS = 4096
MAX_KEY_UNITS = 256
# The code points java.lang.String.strip() removes (Character.isWhitespace).
JAVA_WHITESPACE = frozenset([0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x1C, 0x1D, 0x1E, 0x1F, 0x20, 0x1680,
                             *range(0x2000, 0x2007), 0x2008, 0x2009, 0x200A, 0x2028, 0x2029, 0x205F, 0x3000])


def scalar_text(value):
    """True for a string without unpaired surrogates, which canonical JSON can encode."""
    return isinstance(value, str) and not any(0xD800 <= ord(c) <= 0xDFFF for c in value)


def engine_id(value, *, key=False):
    """True when the engine's Ids.requireOpaqueId, or requireKey, accepts value unchanged."""
    if not scalar_text(value) or not value:
        return False
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in value):
        return False
    if ord(value[0]) in JAVA_WHITESPACE or ord(value[-1]) in JAVA_WHITESPACE or value != value.strip():
        return False
    units = sum(2 if ord(c) > 0xFFFF else 1 for c in value)
    return units <= (MAX_KEY_UNITS if key else MAX_IDENTIFIER_UNITS)


@dataclass(frozen=True)
class Run:
    id: str
    path: Path
    results: dict
    manifest: dict


@dataclass(frozen=True)
class Evidence:
    """One side of one field definition, as the engine will read it."""
    run: str
    side: str
    fingerprint: str
    envelope: dict
    digest: str
    permitted: frozenset
    releases: dict


def load_run(path):
    """Verify a replay run's manifest digest and its declared shape."""
    try:
        run_id, results, text, _, _ = run_index._load_and_verify_manifest(path)
    except run_index.ResearchIndexError as exc:
        raise TaskError("UNVERIFIED_RUN", f"Replay run is not verified: {exc}") from exc
    manifest = strict_json(text, "manifest.json")["manifest"]
    shape = (manifest.get("kind") == "template" and isinstance(manifest.get("corpus"), str)
             and HEX64.fullmatch(manifest["corpus"]) and isinstance(manifest.get("input"), dict)
             and isinstance(manifest["input"].get("scope"), str) and isinstance(manifest.get("inventory"), dict)
             and isinstance(manifest["inventory"].get("logicalDigest"), str)
             and isinstance(manifest.get("acronym"), str) and manifest.get("policy") in ROOT_POLICIES
             and all(isinstance(manifest.get(s), dict) for s in ("before", "after")))
    if not shape:
        raise TaskError("UNVERIFIED_RUN", "Use a verified template replay run")
    return Run(run_id, Path(path), results, manifest)


@dataclass(frozen=True)
class Definition:
    """One evaluated constraint definition and how its field rows say it was recorded."""
    evaluation: dict
    companion: bool
    mode: str | None


def read_definitions(run, wanted):
    """Stream a run's verified field and evaluation files once, keeping only the wanted fields.

    `wanted` maps a usage-index field number to its expected row. Results are returned only after
    each file's digest has been checked, so a tampered file never contributes evidence. Returns
    one Definition per wanted fingerprint."""
    rows, evaluations = {}, {}
    try:
        for _, row in run_index._stream_jsonl(run.path / "fields.jsonl", run.results["fields.jsonl"], "fields.jsonl"):
            number = row.get("field")
            if type(number) is int and number in wanted:
                if number in rows:
                    raise TaskError("UNVERIFIED_RUN", "A field appears twice in the replay run")
                rows[number] = row
        fingerprints = {expected["fingerprint"] for expected in wanted.values()}
        for _, evaluation in run_index._stream_jsonl(run.path / "evaluations.jsonl", run.results["evaluations.jsonl"],
                                                     "evaluations.jsonl"):
            fingerprint = evaluation.get("fingerprint")
            if isinstance(fingerprint, str) and fingerprint in fingerprints:
                if fingerprint in evaluations:
                    raise TaskError("UNVERIFIED_RUN", "A definition is evaluated twice in the replay run")
                evaluations[fingerprint] = evaluation
    except run_index.ResearchIndexError as exc:
        raise TaskError("UNVERIFIED_RUN", f"Replay run is not verified: {exc}") from exc
    companion, modes = set(), {}
    for number, expected in wanted.items():
        row = rows.get(number)
        if row is None:
            raise TaskError("FIELD_NOT_IN_RUN", "A task field is not part of the replay run")
        if any(row.get(k) != expected[k] for k in ("key", "sha256", "pointer", "fingerprint")):
            raise TaskError("FIELD_MISMATCH", "The replay run describes a task field differently from the usage index")
        if expected["fingerprint"] not in evaluations:
            raise TaskError("FIELD_NOT_IN_RUN", "The replay run has no evaluation for a task field")
        if row.get("companionEvidence") is not None:
            companion.add(expected["fingerprint"])
        mode = row.get("inlineMode")
        if modes.setdefault(expected["fingerprint"], mode) != mode:
            raise TaskError("UNVERIFIED_RUN", "Fields of one definition disagree about how it was evaluated")
    return {fp: Definition(evaluation, fp in companion, modes[fp]) for fp, evaluation in evaluations.items()}


def inline_side(definition, side):
    """The selected side, only when the verified evaluation itself carries all of its members.

    Members kept only in companion evidence need the terminology evaluator to read, so such a
    side is refused. A companion-backed definition whose evaluation also lists every member
    inline is accepted only when an explicit member count attests that the list is complete."""
    evaluation = definition.evaluation
    obj = evaluation.get(side)
    companion = definition.companion or (isinstance(obj, dict) and obj.get("companionEvidence") is not None)
    refusal = "COMPANION_EVIDENCE" if companion else "INCOMPLETE_EVIDENCE"
    for mode in (evaluation.get("inlineMode"), definition.mode):
        if mode is not None and mode != "inline":
            raise TaskError(refusal, f"The definition was not expanded inline ({mode}). Exact members are "
                                     "unavailable without the terminology evaluator")
    if not isinstance(obj, dict):
        raise TaskError(refusal, "The evaluation does not carry the selected side inline")
    status = obj.get("status")
    if status != "complete":
        raise TaskError("INCOMPLETE_EVIDENCE",
                        f"The selected side is {status}. Unknown membership is never treated as empty or unrestricted")
    members = obj.get("members")
    if not isinstance(members, dict) or not members:
        raise TaskError(refusal, "The selected side does not list its members inline")
    count = obj.get("memberCount")
    if count is None and companion:
        raise TaskError("COMPANION_EVIDENCE", "Companion-backed evidence must attest its member count")
    if count is not None and (type(count) is not int or count != len(members)):
        raise TaskError("INCOMPLETE_EVIDENCE", "The selected side's member count disagrees with its members")
    return obj


def _release(version):
    return isinstance(version, str) and engine_id(version) and version.lower() != "latest"


def _source(obj):
    """ConstraintSourceRef as the engine reads it, refusing shapes it would coerce."""
    if not isinstance(obj, dict):
        raise TaskError("INVALID_EVIDENCE", "A constraint source must be an object")
    kind, ordinal, acronym = obj.get("kind"), obj.get("ordinal"), obj.get("acronym")
    declared, resolved, target = obj.get("declared"), obj.get("resolved"), obj.get("target", "")
    depth = obj.get("maxDepth")
    if (not scalar_text(kind) or type(ordinal) is not int or not 0 <= ordinal < 2**31 or not scalar_text(acronym)
            or any(v is not None and not scalar_text(v) for v in (declared, resolved))
            or not (target is None or scalar_text(target))
            or not (depth is None or (type(depth) is int and 0 <= depth < 2**31))):
        raise TaskError("INVALID_EVIDENCE", "A constraint source has a shape the engine does not accept")
    return dict(kind=kind, ordinal=ordinal, acronym=acronym, declared=declared, resolved=resolved,
                target=target or "", maxDepth=depth or 0)


def _evidence(obj, iri, policy):
    """ConstraintEvidence, with the root-policy and depth invariants parseEvidence enforces."""
    if not isinstance(obj, dict) or not isinstance(obj.get("source"), dict):
        raise TaskError("INVALID_EVIDENCE", "Member evidence must carry a source object")
    source = _source(obj["source"])
    path, label, replaced = obj.get("path"), obj.get("label"), obj.get("replacedBy")
    obsolete = obj.get("obsolete")
    if (not isinstance(path, list) or not path or not all(scalar_text(p) for p in path)
            or not (label is None or scalar_text(label)) or not (replaced is None or scalar_text(replaced))
            or obsolete not in (None, True, False)):
        raise TaskError("INVALID_EVIDENCE", "Member evidence has a shape the engine does not accept")
    if path[-1] != iri:
        raise TaskError("INVALID_EVIDENCE", "An evidence path does not end at its member")
    if source["kind"] == "branches":
        if policy == "DESCENDANTS" and len(path) == 1 and path[0] == source["target"]:
            raise TaskError("INVALID_EVIDENCE", "A branch root is admitted under the DESCENDANTS policy")
        if source["maxDepth"] > 0 and len(path) - 1 > source["maxDepth"]:
            raise TaskError("INVALID_EVIDENCE", "An evidence path exceeds its source's maxDepth")
    elif source["kind"] == "valueSets" and (len(path) != 2 or path[0] != source["target"]):
        raise TaskError("INVALID_EVIDENCE", "Value-set evidence must be a direct child of its root")
    return dict(source=source, path=list(path), label=label, obsolete=bool(obsolete), replacedBy=replaced)


def engine_evidence(run, side, fingerprint, definition, *, policy, releases, max_members):
    """Rebuild the selected side as the engine's evidence envelope and compute its digest.

    `releases` is the run's release assignment for the side, which the engine receives as explicit
    release bindings, as ResearchReplayAdapter passes them."""
    obj = inline_side(definition, side)
    if policy not in ROOT_POLICIES:
        raise TaskError("INVALID_EVIDENCE", "Unsupported root policy")
    explicit = {}
    for acronym, version in sorted(releases.items()):
        if not engine_id(acronym, key=True) or not _release(version):
            raise TaskError("FLOATING_RELEASE", "Every release assignment must be an exact release")
        explicit[acronym] = version
    raw = obj.get("diagnostics")
    diagnostics = [d for d in raw if isinstance(d, str)] if isinstance(raw, list) else []
    if not all(scalar_text(d) for d in diagnostics):
        raise TaskError("INVALID_EVIDENCE", "A diagnostic cannot be encoded")
    raw = obj.get("sources")
    if raw is not None and not isinstance(raw, list):
        raise TaskError("INVALID_EVIDENCE", "Sources must be a list")
    sources = [_source(s) for s in raw or []]
    resolved = dict(explicit)
    for source in sources:
        if not _release(source["resolved"]):
            raise TaskError("FLOATING_RELEASE", "Complete evidence lacks an exact resolved release for a source")
        current = resolved.get(source["acronym"])
        if current is None:
            if not engine_id(source["acronym"], key=True):
                raise TaskError("INVALID_EVIDENCE", "A source acronym is not an engine key")
            resolved[source["acronym"]] = source["resolved"]
        elif current != source["resolved"] and source["declared"] is None:
            raise TaskError("FLOATING_RELEASE", "Unpinned sources resolve to conflicting releases")
    members = obj["members"]
    if len(members) > max_members:
        raise TaskError("BUDGET_EXCEEDED", "The permitted set exceeds budget.maxPermitted")
    canonical = {}
    for iri, entries in members.items():
        if not engine_id(iri):
            raise TaskError("INVALID_EVIDENCE", "A permitted member is not an identifier the engine accepts")
        if not isinstance(entries, list) or not entries:
            raise TaskError("INVALID_EVIDENCE", "Every permitted member needs evidence")
        canonical[iri] = [_evidence(e, iri, policy) for e in entries]
    expansion = dict(status="complete", sources=sources, members=canonical, diagnostics=diagnostics)
    evidence_digest = digest(encoded(dict(expansion, rootPolicy=policy, releaseBindings=resolved)).encode())
    envelope = dict(rootPolicy=policy, releaseBindings=explicit, evidenceDigest=evidence_digest, expansion=expansion)
    return Evidence(run.id, side, fingerprint, envelope, evidence_digest, frozenset(canonical), dict(sorted(resolved.items())))
