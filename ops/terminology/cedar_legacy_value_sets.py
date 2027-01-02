#!/usr/bin/env python3
"""Count the legacy value-set references a CEDAR snapshot holds, offline and in aggregate.

Retiring ``valueSets`` needs a count of what still depends on it. This reads every template, element
and standalone field in an archive written by ``ops/artifacts/cedar_snapshot.py`` and counts:

- ``valueSets`` entries by collection (CADSR-VS, CEDARVS, NLMVS, any other, or none stated), on
  inline fields and in the rules a bound field caches
- classes, branches, ontologies and composed operands that draw on one of those three collections
- the term counts, releases, exclusions, actions and defaults a migration has to carry over
- residual references: an action, a default or a caDSR term IRI that still points at a legacy
  collection on a field whose rules draw on none

    python3 ops/terminology/cedar_legacy_value_sets.py SNAPSHOT.tar.zst [--plan PLAN.json] [--review FILE]

The report holds counts under fixed labels. It never prints an identifier, IRI, name, label or
collection found in the data, and an error prints only its type. Nothing is contacted, and nothing is
written unless ``--review`` asks for it.

``--plan`` reads a ``plan.json`` written by the direct importer in ``cedar-adapters`` (``cadsr/``) and adds
``cadsrPlan`` to the report. Each CADSR-VS reference is looked up in the plan twice, by exact text:

- its IRI, ``.../CADSR-VS/VD<public ID>v<version>``, identifies a value domain
- its field's ``schema:identifier`` and ``pav:version`` identify a CDE

A CDE counts as retired only when the plan quotes a workflow status that begins with ``RETIRED``. A
CDE or domain the plan does not hold is ``notInPlan``. An export of released CDEs omits retired ones,
so absence shows neither retirement nor a failed mapping. The plan gives one reason per CDE and checks
workflow status before the domain, so each CDE outcome is reported beside the state of the domain.

``--review`` writes a new file that only its owner can read. It locates unread artifacts, unreadable
positions, value sets outside a schema position, the references to every value set with differing term
counts, and every reference the plan does not carry over. It holds artifact identifiers and IRIs, so
keep it private. The same inputs always produce the same file.

Exit status 0 means every available schema artifact was read without a detected gap. Status 1 means the report has
gaps, so its counts are lower bounds. Status 2 means the snapshot or the plan could not be read, or the
review file could not be written. Findings from the plan do not affect the status.

Equal term counts do not show that two references permit the same answers. Standalone value
constraints and instances are not scanned.

An artifact the store no longer holds is counted by the status the server answered, 404 or 410.
Neither status says that caDSR retired the CDE. An artifact does not record the caDSR workflow
status, so that question needs the caDSR export.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterator, Optional

KINDS = ("template", "element", "field")
COLLECTIONS = ("CADSR-VS", "CEDARVS", "NLMVS")
OTHER = "other"
UNSTATED = "unstated"
# The keys that name a source in each grouped list other than valueSets. A branch's or a class's
# `uri` identifies a term, so it says nothing about the source.
SOURCE_KEYS = {"classes": ("source",), "branches": ("acronym", "source"), "ontologies": ("acronym", "uri")}
# The keys that identify a term, in a grouped entry and in a composed operand.
TERM_KEYS = ("uri", "termIri", "termBaseIri")
# The legacy caDSR importer minted its value sets and their values under this IRI.
CADSR_IRIS = "https://cadsr.nci.nih.gov/metadata/CADSR-VS/"
# Mirrors RESERVED_CHILD_NAMES in ops/artifacts/cedar_artifact_rest_audit.py; a test compares them.
RESERVED_CHILD_NAMES = frozenset({
    "@context", "@id", "@type", "@value", "@graph", "@base", "@container", "@index", "@language",
    "@list", "@nest", "@none", "@prefix", "@reverse", "@version", "@vocab",
    "schema:name", "schema:description", "schema:identifier", "pav:createdOn", "pav:createdBy",
    "pav:lastUpdatedOn", "pav:derivedFrom", "oslc:modifiedBy",
    "_annotations", "schema:isBasedOn", "rdfs:label", "skos:notation", "skos:prefLabel",
    "skos:altLabel",
})
DISPLAY_NAME = re.compile(r"\(([^()]+)\)$")
VERSION_ID = re.compile(r"[0-9a-f]{64}")

CADSR = "CADSR-VS"
DOMAIN_IRI = re.compile(re.escape(CADSR_IRIS) + r"VD([0-9]+v[0-9]+(?:\.[0-9]+)*)\Z")
PLAN_FORMAT = "cadsr-direct-plan/1"
DOMAIN_STATES = {"MAPPED": "mapped", "UNSUPPORTED": "unsupported", "CONFLICT": "conflict", "BLOCKED": "blocked"}
# The sentence the importer's Planner writes. It prints "null" for a CDE that states no status.
WORKFLOW_STATUS = re.compile(r"Workflow status (.+) is not imported, as in the legacy importer\.")

# A position in a document: None at its root, and (parent, key) below it.
Location = Optional[tuple]


def source_name(value: Any) -> tuple[Optional[str], str]:
    """The acronym a source is stated by, and whether it was an acronym, an IRI or a display name."""
    if not isinstance(value, str) or not value.strip():
        return None, UNSTATED
    text = value.strip()
    display = DISPLAY_NAME.search(text)
    if display:
        return display.group(1).strip(), "displayName"
    if "://" in text:
        return text.rstrip("/").rsplit("/", 1)[-1], "iri"
    return text, "acronym"


def legacy_collection(*values: Any) -> Optional[str]:
    return next((name for name, _ in map(source_name, values) if name in COLLECTIONS), None)


def has_cadsr_iri(entry: dict, *keys: str) -> bool:
    return any(isinstance(entry.get(key), str) and entry[key].strip().startswith(CADSR_IRIS) for key in keys)


def states_rules(rules: dict) -> bool:
    """Whether coded rules permit anything. An exclusion alone does not."""
    return any(rules.get(key) for key in ("valueSets", *SOURCE_KEYS, "values"))


def term_count_state(entry: dict) -> str:
    if "numTerms" not in entry:
        return "absent"
    count = entry["numTerms"]
    if type(count) is not int or count < 0:
        return "invalid"
    return "positive" if count else "zero"


def version_state(version: Any) -> tuple[str, Any]:
    """How a release is stated, and a key two entries share only when they state the same one."""
    if version is None:
        return "absent", None
    if version == "latest":
        return "latest", None
    if isinstance(version, str):
        return "selectorText", version
    if isinstance(version, dict):
        identifier = version.get("id")
        if isinstance(identifier, str) and VERSION_ID.fullmatch(identifier):
            return "exactId", identifier
        return "mappingWithoutExactId", json.dumps(version, sort_keys=True)
    return "invalid", None


def pointer(location: Location) -> str:
    """The JSON Pointer of a location."""
    keys = []
    while location is not None:
        location, key = location
        keys.append("/" + str(key).replace("~", "~0").replace("/", "~1"))
    return "".join(reversed(keys))


def value_set_blocks(document: Any) -> Iterator[tuple[Location, dict]]:
    """Every value constraint object, including copies outside schema positions."""
    pending: list[tuple[Location, Any]] = [(None, document)]
    while pending:
        at, node = pending.pop()
        if isinstance(node, dict):
            rules = node.get("_valueConstraints")
            if isinstance(rules, dict):
                yield (at, "_valueConstraints"), rules
            pending.extend(((at, key), child) for key, child in node.items())
        elif isinstance(node, list):
            pending.extend(((at, index), child) for index, child in enumerate(node))


class Plan:
    """What a direct import plan says about each value domain and each CDE."""

    def __init__(self, document: Any) -> None:
        if document["format"] != PLAN_FORMAT:
            raise ValueError("not a direct import plan")
        self.domains: dict[str, dict[str, Any]] = {}
        for domain in document["domains"]:
            if domain["key"] in self.domains:
                raise ValueError("the plan lists a domain twice")
            coded = domain["state"] == "MAPPED" and domain["kind"] == "CODED"
            self.domains[domain["key"]] = {
                "state": DOMAIN_STATES[domain["state"]], "reasonCode": domain["reasonCode"],
                "numTerms": len(domain["rules"]["values"]) if coded else None}
        # A plan can list versions 1 and 1.0 of a CDE separately. Both give their field CEDAR version 1.0.0.
        self.cdes: dict[tuple[str, str], list[dict]] = defaultdict(list)
        for cde in document["fields"]:
            self.cdes[cde["cdePublicId"], self.field_version(cde["cdeVersion"])].append(cde)

    @staticmethod
    def field_version(version: str) -> str:
        """The CEDAR version of a CDE's field. Mirrors Versions.cdeFieldVersion in the importer."""
        return ".".join((version.strip().split(".") + ["0", "0"])[:3])

    def domain(self, uri: Any) -> tuple[Optional[str], dict[str, Any]]:
        """The domain a legacy IRI identifies, and what the plan says about it."""
        match = DOMAIN_IRI.fullmatch(uri) if isinstance(uri, str) else None
        if match is None:
            return None, {"state": "notADomainIri", "reasonCode": None, "numTerms": None}
        key = match.group(1)
        return key, self.domains.get(key, {"state": "notInPlan", "reasonCode": None, "numTerms": None})

    def cde(self, identifier: Any, version: Any) -> dict[str, Any]:
        """The outcome for the CDE a field states, with the reason and workflow status the plan gives."""
        if not all(isinstance(value, str) and value.strip() for value in (identifier, version)):
            return {"outcome": "notStatedByField"}
        found = self.cdes.get((identifier, version), [])
        if len(found) != 1:
            return {"outcome": "severalInPlan" if found else "notInPlan"}
        reason = found[0]["reasonCode"]
        result = {"outcome": "otherException", "reasonCode": reason, "domain": found[0]["domainKey"]}
        if reason is None:
            result["outcome"] = "planned"
        elif reason.startswith("domain-not-published:"):
            result["outcome"] = "domainNotPublished"
        elif reason == "unsupported-workflow-status":
            match = WORKFLOW_STATUS.fullmatch(found[0]["reasonDetail"] or "")
            status = match.group(1) if match and match.group(1) != "null" else None
            result["workflowStatus"] = status
            if status is None:
                result["outcome"] = "workflowStatusNotStated"
            else:
                result["outcome"] = "retired" if re.match(r"RETIRED\b", status) else "otherWorkflowStatus"
        return result


class Target:
    """One value set as one provider and collection distributes it."""

    def __init__(self) -> None:
        self.references: list[dict[str, Any]] = []
        self.uncounted = 0
        self.counts: set[int] = set()
        self.standalone_counts: set[int] = set()
        self.counts_by_version: dict[Any, set[int]] = defaultdict(set)


class FieldRules:
    """What one field's rules were found to use."""

    def __init__(self, kind: str, node: dict) -> None:
        self.kind = kind
        self.bound = "_valueConstraintRef" in node
        self.identity = node.get("schema:identifier"), node.get("pav:version")
        self.value_sets = 0
        self.elsewhere = 0
        self.other_sources = 0
        self.excluded_operands = 0
        self.residual: Counter = Counter()
        self.names: dict[str, str] = {}
        self.uris: dict[str, str] = {}


class Inventory:
    def __init__(self, plan: Optional[Plan] = None) -> None:
        self.plan = plan
        self.artifacts = {kind: Counter() for kind in KINDS}
        self.gaps: Counter = Counter()
        self.fields: Counter = Counter()
        self.value_sets: dict[str, dict[str, Counter]] = defaultdict(lambda: defaultdict(Counter))
        self.targets: dict[str, dict[tuple, Target]] = defaultdict(lambda: defaultdict(Target))
        self.other_collections: set[str] = set()
        self.elsewhere: dict[str, Counter] = defaultdict(Counter)
        self.actions: dict[str, Counter] = defaultdict(Counter)
        self.defaults: Counter = Counter()
        self.residual: Counter = Counter()
        self.outside_schema_elsewhere = 0
        # What the review file locates. `artifact` is the one being read.
        self.artifact: dict[str, Any] = {}
        self.unread: list[dict[str, Any]] = []
        self.unreadable: list[dict[str, Any]] = []
        self.outside_schema: list[dict[str, Any]] = []
        self.cadsr_references: list[tuple[dict[str, Any], tuple[Any, Any]]] = []

    def gap(self, name: str, at: Location) -> None:
        self.gaps[name] += 1
        self.unreadable.append({**self.artifact, "pointer": pointer(at), "gap": name})

    def add(self, kind: str, body: bytes | str, identifier: Optional[str] = None) -> None:
        self.artifact = {"type": kind, "id": identifier}
        tally = self.artifacts[kind]
        tally["read"] += 1
        gaps = sum(self.gaps.values())
        self.read_artifact(kind, body, tally)
        tally["withGaps"] += sum(self.gaps.values()) > gaps

    def read_artifact(self, kind: str, body: bytes | str, tally: Counter) -> None:
        try:
            document = json.loads(body)
        except (ValueError, RecursionError):
            self.gap("artifactsNotJson", None)
            return
        if not isinstance(document, dict):
            self.gap("artifactsNotObjects", None)
            return
        read = set()
        value_sets = elsewhere = residual = 0
        for at, node in self.schema_nodes(document):
            read.add(id(node.get("_valueConstraints")))
            field = self.read_field(kind, node, at)
            value_sets += field.value_sets
            elsewhere += field.elsewhere
            residual += sum(field.residual.values())
        tally["withValueSets"] += bool(value_sets)
        tally["withLegacySourceOnlyInOtherConstraints"] += bool(elsewhere and not value_sets)
        tally["withOnlyResidualReferences"] += bool(residual and not value_sets and not elsewhere)
        for at, rules in value_set_blocks(document):
            if id(rules) in read:
                continue
            if rules.get("valueSets"):
                self.outside_schema.append({**self.artifact, "pointer": pointer(at)})
            else:
                field = Inventory().read_field(kind, {"_valueConstraints": rules}, None)
                self.outside_schema_elsewhere += bool(field.elsewhere or any(field.residual.values()))

    def schema_nodes(self, root: dict) -> Iterator[tuple[Location, dict]]:
        """The artifact and every field and element it embeds.

        Only a schema's children are followed. A block copied into an annotation, a default or an
        instance value states no rule, and a child may itself be called ``valueSets``.
        """
        pending: list[tuple[Location, dict]] = [(None, root)]
        while pending:
            at, node = pending.pop()
            yield at, node
            properties = node.get("properties")
            if properties is None:
                continue
            if not isinstance(properties, dict):
                self.gap("propertiesNotObjects", (at, "properties"))
                continue
            for name, child in properties.items():
                if name in RESERVED_CHILD_NAMES:
                    continue
                child_at = ((at, "properties"), name)
                while isinstance(child, dict) and child.get("type") == "array":
                    child, child_at = child.get("items"), (child_at, "items")
                if isinstance(child, dict):
                    pending.append((child_at, child))
                else:
                    self.gap("childrenNotObjects", child_at)

    def read_field(self, kind: str, node: dict, at: Location) -> FieldRules:
        field = FieldRules(kind, node)
        rules = node.get("_valueConstraints")
        rules_at = (at, "_valueConstraints")
        if not isinstance(rules, dict):
            if "_valueConstraints" in node:
                self.gap("constraintsNotObjects", rules_at)
            elif field.bound:
                self.gap("boundFieldsWithoutCachedRules", at)
            return field
        self.read_rules(rules, field, False, rules_at)
        # A controlled-term field holds its answer in @id and every other bindable field in @value, so
        # only a controlled-term field's cache must state coded rules.
        properties = node.get("properties")
        if (field.bound and not states_rules(rules) and isinstance(properties, dict)
                and "@id" in properties and "@value" not in properties):
            self.gap("boundFieldsWithoutCachedRules", rules_at)
        uses_legacy = bool(field.value_sets or field.elsewhere)
        actions = self.entries(rules, "actions", rules_at)
        for _, action in actions:
            self.read_action(action, field, uses_legacy)
        default = rules.get("defaultValue")
        if isinstance(default, dict):
            field.residual["defaults"] += (legacy_collection(default.get("sourceAcronym")) is not None
                                           or has_cadsr_iri(default, "termUri", "termIri"))
        if not uses_legacy and any(field.residual.values()):
            self.residual["fields"] += 1
            self.residual.update(field.residual)
        if uses_legacy:
            self.fields["total"] += 1
            self.fields["withValueSets"] += bool(field.value_sets)
            self.fields["bound"] += field.bound
            self.fields["alsoUsingOtherSources"] += bool(field.other_sources)
            self.fields["withActions"] += bool(actions)
            self.fields["withExcludedOperands"] += bool(field.excluded_operands)
            self.read_default(default)
        return field

    def entries(self, rules: dict, key: str, at: Location) -> list[tuple[Location, dict]]:
        value = rules.get(key)
        if value is None:
            return []
        if not isinstance(value, list):
            self.gap("constraintListsNotArrays", (at, key))
            return []
        kept = []
        for index, entry in enumerate(value):
            entry_at = ((at, key), index)
            if isinstance(entry, dict):
                kept.append((entry_at, entry))
            else:
                self.gap("constraintEntriesNotObjects", entry_at)
        return kept

    def read_rules(self, rules: dict, field: FieldRules, excluded: bool, at: Location) -> None:
        for entry_at, entry in self.entries(rules, "valueSets", at):
            self.read_value_set(entry, field, entry_at)
        for group, keys in SOURCE_KEYS.items():
            for entry_at, entry in self.entries(rules, group, at):
                self.read_other_source(group, entry, keys, entry_at,
                                       group == "classes" and entry.get("type") == "Value", field)
        self.read_operands(rules, "values", field, excluded, at)
        self.read_operands(rules, "exclude", field, True, at)

    def read_operands(self, rules: dict, key: str, field: FieldRules, excluded: bool, at: Location) -> None:
        """A composed rule's operands, through an intersection and through a cached reference."""
        for operand_at, operand in self.entries(rules, key, at):
            field.excluded_operands += excluded
            kind = operand.get("type")
            if kind in ("class", "branch", "ontology"):
                self.read_other_source(f"{'excluded' if excluded else 'permitted'}Operands.{kind}",
                                       operand, ("sourceAcronym",), operand_at,
                                       kind == "class" and operand.get("termType") == "value", field)
            elif kind == "intersection":
                if not operand.get("of"):
                    self.gap("intersectionsWithoutOperands", operand_at)
                self.read_operands(operand, "of", field, excluded, operand_at)
            elif kind == "reference":
                resolved = operand.get("resolved")
                if not isinstance(resolved, dict) or not states_rules(resolved):
                    self.gap("referencesWithoutResolvedRules", operand_at)
                if isinstance(resolved, dict):
                    self.read_rules(resolved, field, excluded, (operand_at, "resolved"))
            else:
                self.gap("operandsOfUnknownType", operand_at)

    def read_other_source(self, group: str, entry: dict, keys: tuple[str, ...], at: Location, is_value: bool,
                          field: FieldRules) -> None:
        """A term typed as a value came from some value set, even where its source is not one of the three."""
        sources = [entry.get(key) for key in keys]
        collection = legacy_collection(*sources)
        if collection is None:
            field.other_sources += 1
            if all(source_name(source)[0] is None for source in sources):
                self.gap("sourcesNotStatedAsText", at)
            if not is_value:
                if group != "ontologies":
                    field.residual[group] += has_cadsr_iri(entry, *TERM_KEYS)
                return
            collection = OTHER
        self.elsewhere[collection][group] += 1
        field.elsewhere += 1

    def read_value_set(self, entry: dict, field: FieldRules, at: Location) -> None:
        if entry.get("vsCollection") is not None and not isinstance(entry.get("vsCollection"), str):
            self.gap("sourcesNotStatedAsText", at)
        name, form = source_name(entry.get("vsCollection"))
        collection = UNSTATED if name is None else name if name in COLLECTIONS else OTHER
        if collection == OTHER:
            self.other_collections.add(name)
        field.value_sets += 1
        if name is not None:
            field.names[name] = collection
        tally = self.value_sets[collection]
        tally["references"][field.kind] += 1
        tally["binding"]["boundCache" if field.bound else "inline"] += 1
        tally["collectionStatedAs"][form] += 1
        count_state = term_count_state(entry)
        tally["numTerms"][count_state] += 1
        version, version_key = version_state(entry.get("version"))
        tally["version"][version] += 1

        exclusions = entry.get("exclusions")
        if exclusions is not None and not isinstance(exclusions, list):
            self.gap("exclusionsNotArrays", (at, "exclusions"))
        elif exclusions:
            tally["exclusions"]["references"] += 1
            tally["exclusions"]["terms"] += len(exclusions)

        # Providers can distribute the same IRI, so an absent system is BioPortal and nothing else merges.
        system = entry.get("sourceSystem")
        if system is None or isinstance(system, str):
            system = (system or "").strip().lower() or "bioportal"
        else:
            self.gap("sourceSystemsNotText", (at, "sourceSystem"))
            system = None
        reference = {**self.artifact, "pointer": pointer(at),
                     **{key: entry[key] for key in ("uri", "numTerms", "version") if key in entry}}
        if collection == CADSR:
            self.cadsr_references.append((reference, field.identity))
        uri = entry.get("uri")
        if not isinstance(uri, str) or not uri.strip():
            tally["uri"]["absentOrInvalid"] += 1
            return
        field.uris[uri] = collection
        target = self.targets[collection][system, name, uri]
        target.references.append(reference)
        if count_state in ("positive", "zero"):
            target.counts.add(entry["numTerms"])
            target.counts_by_version[version, version_key].add(entry["numTerms"])
            if field.kind == "field":
                target.standalone_counts.add(entry["numTerms"])
        else:
            target.uncounted += 1

    def read_action(self, action: dict, field: FieldRules, uses_legacy: bool) -> None:
        name, _ = source_name(action.get("source"))
        source_uri = action.get("sourceUri")
        by_uri = legacy_collection(source_uri)
        field.residual["actions"] += (name in COLLECTIONS or by_uri is not None
                                      or has_cadsr_iri(action, "termUri", "sourceUri"))
        if name in COLLECTIONS:
            collection = name
        elif name in field.names:
            collection = field.names[name]
        elif isinstance(source_uri, str) and source_uri in field.uris:
            collection = field.uris[source_uri]
        elif by_uri is not None:
            collection = by_uri
        elif uses_legacy:
            collection = "notAttributed"
        else:
            return
        kind = action.get("action")
        self.actions[collection][kind if kind in ("move", "delete") else "unrecognized"] += 1

    def read_default(self, default: Any) -> None:
        if default is None:
            self.defaults["absent"] += 1
        elif isinstance(default, dict) and any(isinstance(default.get(key), str) for key in ("termUri", "termIri")):
            self.defaults["term"] += 1
            self.defaults["termNamingLegacySource"] += legacy_collection(default.get("sourceAcronym")) is not None
        else:
            self.defaults["otherShape"] += 1

    def target_report(self, collection: str) -> dict[str, int]:
        targets = self.targets[collection].values()
        differing = [target for target in targets if len(target.counts) > 1]
        return {
            "distinct": len(targets),
            "withSeveralReferences": sum(len(target.references) > 1 for target in targets),
            "withDifferingNumTerms": len(differing),
            "referencesToThose": sum(len(target.references) for target in differing),
            "differingWithoutCountingZero": sum(len(target.counts - {0}) > 1 for target in differing),
            # The rest differ only once the copies embedded in templates and elements are compared.
            "differingAmongStandaloneFields": sum(len(target.standalone_counts) > 1 for target in differing),
            # No disagreement was found, but a reference without a usable count was left out of the comparison.
            "notFullyCompared": sum(len(target.references) > 1 and target.uncounted > 0 and len(target.counts) < 2
                                    for target in targets),
            # Two absent or floating selectors do not establish that the release was the same.
            "differingWithNoVersion": sum(
                len(target.counts_by_version.get(("absent", None), ())) > 1 for target in differing),
            "differingWithinOneExactPin": sum(
                any(kind == "exactId" and len(counts) > 1
                    for (kind, _), counts in target.counts_by_version.items()) for target in differing),
        }

    def plan_report(self, plan: Plan) -> dict[str, Any]:
        """How the CADSR-VS value sets and references stand in the plan. No stored count is chosen as right."""
        states: Counter = Counter()
        counts = {"differing": Counter(), "notDiffering": Counter()}
        for (_, _, uri), target in self.targets[CADSR].items():
            _, domain = plan.domain(uri)
            states[domain["state"]] += 1
            if domain["numTerms"] is None:
                comparison = "noPlanCount"
            elif not target.counts:
                comparison = "noStoredCount"
            else:
                comparison = "planCountStored" if domain["numTerms"] in target.counts else "planCountNotStored"
            counts["differing" if len(target.counts) > 1 else "notDiffering"][comparison] += 1
        outcomes: dict[str, Counter] = defaultdict(Counter)
        another = 0
        for reference, identity in self.cadsr_references:
            key, domain = plan.domain(reference.get("uri"))
            cde = plan.cde(*identity)
            outcomes[cde["outcome"]][domain["state"]] += 1
            another += key is not None and cde.get("domain") not in (None, key)
        return {
            "targetsByDomainState": plain(states),
            "targetsByNumTerms": {name: plain(tally) for name, tally in counts.items()},
            "referencesByCdeOutcomeAndDomainState": {name: plain(tally) for name, tally in sorted(outcomes.items())},
            "referencesWhereTheCdeUsesAnotherDomain": another,
        }

    def review(self) -> dict[str, Any]:
        """Where everything unread, differing or not carried over sits, in an order independent of the archive."""
        differing = []
        for collection, targets in self.targets.items():
            for (system, name, uri), target in targets.items():
                if len(target.counts) > 1:
                    row = {"collection": name, "sourceSystem": system, "uri": uri, "numTerms": sorted(target.counts),
                           "references": in_order(target.references)}
                    if self.plan and collection == CADSR:
                        row["domain"], row["domainPlan"] = self.plan.domain(uri)
                    differing.append(row)
        document = {
            "format": "cedar-legacy-value-set-review/1",
            "unreadArtifacts": in_order(self.unread),
            "unreadablePositions": in_order(self.unreadable),
            "valueSetsOutsideSchemaPositions": in_order(self.outside_schema),
            "differingNumTerms": in_order(differing),
        }
        if self.plan:
            exceptions = []
            for reference, (identifier, version) in self.cadsr_references:
                key, domain = self.plan.domain(reference.get("uri"))
                cde = self.plan.cde(identifier, version)
                if domain["state"] != "mapped" or cde["outcome"] != "planned" or cde["domain"] != key:
                    exceptions.append({**reference, "domain": key, "domainPlan": domain, "cdePlan": cde,
                                       "fieldIdentifier": identifier, "fieldVersion": version})
            document["planExceptions"] = in_order(exceptions)
        return document

    def report(self) -> dict[str, Any]:
        value_sets = {}
        for collection in (*COLLECTIONS, OTHER, UNSTATED):
            tally = self.value_sets[collection]
            row: dict[str, Any] = {"total": sum(tally["references"].values())}
            if row["total"]:
                row.update({key: plain(tally[key]) for key in (
                    "references", "binding", "collectionStatedAs", "numTerms", "version", "exclusions", "uri")})
                row["targets"] = self.target_report(collection)
            if collection == OTHER:
                row["distinctCollections"] = len(self.other_collections)
            value_sets[collection] = row
        report = {
            "artifacts": {kind: plain(tally) for kind, tally in self.artifacts.items()},
            "fieldsUsingLegacySources": plain(self.fields),
            "valueSets": value_sets,
            "otherConstraints": {name: plain(tally) for name, tally in sorted(self.elsewhere.items())},
            "actions": {name: plain(tally) for name, tally in sorted(self.actions.items())},
            "defaults": plain(self.defaults),
            "residualReferences": plain(self.residual),
            "valueSetsOutsideSchemaPositions": len(self.outside_schema),
            "otherLegacyReferencesOutsideSchemaPositions": self.outside_schema_elsewhere,
            "gaps": plain(self.gaps),
        }
        if self.plan:
            report["cadsrPlan"] = self.plan_report(self.plan)
        return report


def plain(tally: Counter) -> dict[str, int]:
    return {key: int(count) for key, count in sorted(tally.items()) if count}


def in_order(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(rows, key=lambda row: json.dumps(row, sort_keys=True))


def coverage(manifest: dict[str, Any], inventory: Inventory) -> tuple[dict[str, Any], bool]:
    """Whether every artifact the snapshot enumerated was read. One the store no longer holds has no body."""
    rows, complete = {}, True
    for kind in KINDS:
        listing = (manifest.get("enumeration") or {}).get(kind)
        counts = manifest["counts"]["byType"].get(kind, {})
        served = counts.get("served", 0) + counts.get("servedNotAnObject", 0)
        gone = counts.get("status404", 0) + counts.get("status410", 0)
        row = {
            "enumerated": counts.get("enumerated", 0),
            "read": inventory.artifacts[kind]["read"],
            "noLongerStored": gone,
            "answered404": counts.get("status404", 0),
            "answered410": counts.get("status410", 0),
            "unread": counts.get("enumerated", 0) - served - gone,
            "listed": bool(listing),
            "sampled": bool(listing) and listing.get("limit") is not None,
        }
        complete &= row["listed"] and not row["sampled"] and not row["unread"] and row["read"] == served
        rows[kind] = row
    return rows, complete


def take_inventory(snapshot: Any, inventory: Optional[Inventory] = None) -> tuple[dict[str, Any], bool]:
    """The report on anything that offers ``header()`` and ``artifacts(types)`` as ``Snapshot`` does."""
    manifest, index = snapshot.header()
    inventory = inventory or Inventory()
    read = set()
    for entry, body in snapshot.artifacts(KINDS):
        inventory.add(entry["type"], body, entry["id"])
        read.add((entry["type"], entry["id"]))
    for entry in index:
        if (entry["type"] in KINDS and entry["status"] not in (404, 410)
                and (entry["type"], entry["id"]) not in read):
            inventory.unread.append({key: entry[key] for key in ("type", "id", "status")})
    rows, complete = coverage(manifest, inventory)
    report = inventory.report()
    complete = complete and not report["gaps"]
    definitions = manifest["counts"]["byType"].get("value-constraint", {})
    return {"complete": complete, "coverage": rows,
            "notScanned": {"standaloneValueConstraints": definitions.get("enumerated", 0)}, **report}, complete


def open_snapshot(path: Path) -> Any:
    sys.dont_write_bytecode = True
    location = Path(__file__).resolve().parents[1] / "artifacts" / "cedar_snapshot.py"
    spec = importlib.util.spec_from_file_location("cedar_snapshot", location)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module.Snapshot(path)


def write_review(path: Path, review: dict[str, Any]) -> None:
    """Refuses a path that exists, so one review never replaces another."""
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with open(descriptor, "w", encoding="utf-8") as handle:
        json.dump(review, handle, indent=2)
        handle.write("\n")


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("snapshot", type=Path, help="an archive written by ops/artifacts/cedar_snapshot.py")
    parser.add_argument("--plan", type=Path, help="a plan.json written by the caDSR direct importer")
    parser.add_argument("--review", type=Path, help="a new private file that locates what the report counts")
    arguments = parser.parse_args(argv)
    if arguments.review and os.path.lexists(arguments.review):
        parser.error("the review file already exists")
    plan = None
    if arguments.plan:
        try:
            plan = Plan(json.loads(arguments.plan.read_bytes()))
        except Exception as error:  # noqa: BLE001 - a message can quote the plan
            print(f"The plan could not be read: {type(error).__name__}", file=sys.stderr)
            return 2
    inventory = Inventory(plan)
    try:
        report, complete = take_inventory(open_snapshot(arguments.snapshot), inventory)
    except Exception as error:  # noqa: BLE001 - the reader's messages quote artifact identifiers
        print(f"The snapshot could not be inventoried: {type(error).__name__}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    if arguments.review:
        try:
            write_review(arguments.review, inventory.review())
        except Exception as error:  # noqa: BLE001 - a message can quote the data
            print(f"The review file could not be written: {type(error).__name__}", file=sys.stderr)
            return 2
    return 0 if complete else 1


if __name__ == "__main__":
    sys.exit(main())
