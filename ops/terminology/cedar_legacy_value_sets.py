#!/usr/bin/env python3
"""Count the legacy value-set references a CEDAR snapshot holds, offline and in aggregate.

Retiring ``valueSets`` needs a count of what still depends on it. This reads every template, element
and standalone field in an archive written by ``ops/artifacts/cedar_snapshot.py`` and counts:

- ``valueSets`` entries by collection (CADSR-VS, CEDARVS, NLMVS, any other, or none stated), on
  inline fields and in the rules a bound field caches
- classes, branches, ontologies and composed operands that draw on one of those three collections
- the term counts, releases, exclusions, actions and defaults a migration has to carry over

    python3 ops/terminology/cedar_legacy_value_sets.py SNAPSHOT.tar.zst

The report holds counts under fixed labels. It never prints an identifier, IRI, name, label or
collection found in the data, and an error prints only its type. Nothing is written or contacted.

Exit status 0 means every available schema artifact was read without a detected gap. Status 1 means the report has
gaps, so its counts are lower bounds. Status 2 means the snapshot could not be read.

Equal term counts do not show that two references permit the same answers. Standalone value
constraints and instances are not scanned.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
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


def value_set_blocks(document: Any) -> int:
    """Every ``_valueConstraints`` with a ``valueSets`` value, wherever it sits in the document."""
    found, pending = 0, [document]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            rules = node.get("_valueConstraints")
            found += isinstance(rules, dict) and bool(rules.get("valueSets"))
            pending.extend(node.values())
        elif isinstance(node, list):
            pending.extend(node)
    return found


class Target:
    """One value set as one provider and collection distributes it."""

    def __init__(self) -> None:
        self.references = 0
        self.counts: set[int] = set()
        self.counts_by_version: dict[Any, set[int]] = defaultdict(set)


class FieldRules:
    """What one field's rules were found to use."""

    def __init__(self, kind: str, bound: bool) -> None:
        self.kind = kind
        self.bound = bound
        self.value_sets = 0
        self.elsewhere = 0
        self.other_sources = 0
        self.excluded_operands = 0
        self.names: dict[str, str] = {}
        self.uris: dict[str, str] = {}


class Inventory:
    def __init__(self) -> None:
        self.artifacts = {kind: Counter() for kind in KINDS}
        self.gaps: Counter = Counter()
        self.fields: Counter = Counter()
        self.value_sets: dict[str, dict[str, Counter]] = defaultdict(lambda: defaultdict(Counter))
        self.targets: dict[str, dict[tuple, Target]] = defaultdict(lambda: defaultdict(Target))
        self.other_collections: set[str] = set()
        self.elsewhere: dict[str, Counter] = defaultdict(Counter)
        self.actions: dict[str, Counter] = defaultdict(Counter)
        self.defaults: Counter = Counter()
        self.outside_schema = 0

    def add(self, kind: str, body: bytes | str) -> None:
        tally = self.artifacts[kind]
        tally["read"] += 1
        try:
            document = json.loads(body)
        except (ValueError, RecursionError):
            self.gaps["artifactsNotJson"] += 1
            return
        if not isinstance(document, dict):
            self.gaps["artifactsNotObjects"] += 1
            return
        blocks = 0
        value_sets = elsewhere = 0
        for node in self.schema_nodes(document):
            rules = node.get("_valueConstraints")
            blocks += isinstance(rules, dict) and bool(rules.get("valueSets"))
            field = self.read_field(kind, node)
            value_sets += field.value_sets
            elsewhere += field.elsewhere
        tally["withValueSets"] += bool(value_sets)
        tally["withLegacySourceOnlyInOtherConstraints"] += bool(elsewhere and not value_sets)
        self.outside_schema += value_set_blocks(document) - blocks

    def schema_nodes(self, root: dict) -> Iterator[dict]:
        """The artifact and every field and element it embeds.

        Only a schema's children are followed. A block copied into an annotation, a default or an
        instance value states no rule, and a child may itself be called ``valueSets``.
        """
        pending = [root]
        while pending:
            node = pending.pop()
            yield node
            properties = node.get("properties")
            if properties is None:
                continue
            if not isinstance(properties, dict):
                self.gaps["propertiesNotObjects"] += 1
                continue
            for name, child in properties.items():
                if name in RESERVED_CHILD_NAMES:
                    continue
                while isinstance(child, dict) and child.get("type") == "array":
                    child = child.get("items")
                if isinstance(child, dict):
                    pending.append(child)
                else:
                    self.gaps["childrenNotObjects"] += 1

    def read_field(self, kind: str, node: dict) -> FieldRules:
        field = FieldRules(kind, "_valueConstraintRef" in node)
        rules = node.get("_valueConstraints")
        if not isinstance(rules, dict):
            if "_valueConstraints" in node:
                self.gaps["constraintsNotObjects"] += 1
            elif field.bound:
                self.gaps["boundFieldsWithoutCachedRules"] += 1
            return field
        self.read_rules(rules, field, excluded=False)
        uses_legacy = bool(field.value_sets or field.elsewhere)
        actions = self.entries(rules, "actions")
        for action in actions:
            self.read_action(action, field, uses_legacy)
        if uses_legacy:
            self.fields["total"] += 1
            self.fields["withValueSets"] += bool(field.value_sets)
            self.fields["bound"] += field.bound
            self.fields["alsoUsingOtherSources"] += bool(field.other_sources)
            self.fields["withActions"] += bool(actions)
            self.fields["withExcludedOperands"] += bool(field.excluded_operands)
            self.read_default(rules.get("defaultValue"))
        return field

    def entries(self, rules: dict, key: str) -> list[dict]:
        value = rules.get(key)
        if value is None:
            return []
        if not isinstance(value, list):
            self.gaps["constraintListsNotArrays"] += 1
            return []
        kept = [entry for entry in value if isinstance(entry, dict)]
        self.gaps["constraintEntriesNotObjects"] += len(value) - len(kept)
        return kept

    def read_rules(self, rules: dict, field: FieldRules, excluded: bool) -> None:
        for entry in self.entries(rules, "valueSets"):
            self.read_value_set(entry, field)
        for group, keys in SOURCE_KEYS.items():
            for entry in self.entries(rules, group):
                self.read_other_source(group, legacy_collection(*map(entry.get, keys)),
                                       group == "classes" and entry.get("type") == "Value", field)
        self.read_operands(rules, "values", field, excluded)
        self.read_operands(rules, "exclude", field, True)

    def read_operands(self, rules: dict, key: str, field: FieldRules, excluded: bool) -> None:
        """A composed rule's operands, through an intersection and through a cached reference."""
        for operand in self.entries(rules, key):
            field.excluded_operands += excluded
            kind = operand.get("type")
            if kind in ("class", "branch", "ontology"):
                self.read_other_source(f"{'excluded' if excluded else 'permitted'}Operands.{kind}",
                                       legacy_collection(operand.get("sourceAcronym")),
                                       kind == "class" and operand.get("termType") == "value", field)
            elif kind == "intersection":
                self.read_operands(operand, "of", field, excluded)
            elif kind == "reference":
                if isinstance(operand.get("resolved"), dict):
                    self.read_rules(operand["resolved"], field, excluded)
                else:
                    self.gaps["referencesWithoutResolvedRules"] += 1
            else:
                self.gaps["operandsOfUnknownType"] += 1

    def read_other_source(self, group: str, collection: Optional[str], is_value: bool, field: FieldRules) -> None:
        """A term typed as a value came from some value set, even where its source is not one of the three."""
        if collection is None:
            field.other_sources += 1
            if not is_value:
                return
            collection = OTHER
        self.elsewhere[collection][group] += 1
        field.elsewhere += 1

    def read_value_set(self, entry: dict, field: FieldRules) -> None:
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
            self.gaps["exclusionsNotArrays"] += 1
        elif exclusions:
            tally["exclusions"]["references"] += 1
            tally["exclusions"]["terms"] += len(exclusions)

        # Providers can distribute the same IRI, so an absent system is BioPortal and nothing else merges.
        system = entry.get("sourceSystem")
        if system is None or isinstance(system, str):
            system = (system or "").strip().lower() or "bioportal"
        else:
            self.gaps["sourceSystemsNotText"] += 1
            system = None
        uri = entry.get("uri")
        if not isinstance(uri, str) or not uri.strip():
            tally["uri"]["absentOrInvalid"] += 1
            return
        field.uris[uri] = collection
        target = self.targets[collection][system, name, uri]
        target.references += 1
        if count_state in ("positive", "zero"):
            target.counts.add(entry["numTerms"])
            target.counts_by_version[version, version_key].add(entry["numTerms"])

    def read_action(self, action: dict, field: FieldRules, uses_legacy: bool) -> None:
        name, _ = source_name(action.get("source"))
        source_uri = action.get("sourceUri")
        if name in COLLECTIONS:
            collection = name
        elif name in field.names:
            collection = field.names[name]
        elif isinstance(source_uri, str) and source_uri in field.uris:
            collection = field.uris[source_uri]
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
            "withSeveralReferences": sum(target.references > 1 for target in targets),
            "withDifferingNumTerms": len(differing),
            "referencesToThose": sum(target.references for target in differing),
            "differingWithoutCountingZero": sum(len(target.counts - {0}) > 1 for target in differing),
            # Two absent or floating selectors do not establish that the release was the same.
            "differingWithNoVersion": sum(
                len(target.counts_by_version.get(("absent", None), ())) > 1 for target in differing),
            "differingWithinOneExactPin": sum(
                any(kind == "exactId" and len(counts) > 1
                    for (kind, _), counts in target.counts_by_version.items()) for target in differing),
        }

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
        return {
            "artifacts": {kind: plain(tally) for kind, tally in self.artifacts.items()},
            "fieldsUsingLegacySources": plain(self.fields),
            "valueSets": value_sets,
            "otherConstraints": {name: plain(tally) for name, tally in sorted(self.elsewhere.items())},
            "actions": {name: plain(tally) for name, tally in sorted(self.actions.items())},
            "defaults": plain(self.defaults),
            "valueSetsOutsideSchemaPositions": self.outside_schema,
            "gaps": plain(self.gaps),
        }


def plain(tally: Counter) -> dict[str, int]:
    return {key: int(count) for key, count in sorted(tally.items()) if count}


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
            "unread": counts.get("enumerated", 0) - served - gone,
            "listed": bool(listing),
            "sampled": bool(listing) and listing.get("limit") is not None,
        }
        complete &= row["listed"] and not row["sampled"] and not row["unread"] and row["read"] == served
        rows[kind] = row
    return rows, complete


def take_inventory(snapshot: Any) -> tuple[dict[str, Any], bool]:
    """The report on anything that offers ``header()`` and ``artifacts(types)`` as ``Snapshot`` does."""
    manifest, _ = snapshot.header()
    inventory = Inventory()
    for entry, body in snapshot.artifacts(KINDS):
        inventory.add(entry["type"], body)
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


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("snapshot", type=Path, help="an archive written by ops/artifacts/cedar_snapshot.py")
    arguments = parser.parse_args(argv)
    try:
        report, complete = take_inventory(open_snapshot(arguments.snapshot))
    except Exception as error:  # noqa: BLE001 - the reader's messages quote artifact identifiers
        print(f"The snapshot could not be inventoried: {type(error).__name__}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    return 0 if complete else 1


if __name__ == "__main__":
    sys.exit(main())
