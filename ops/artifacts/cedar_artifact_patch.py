#!/usr/bin/env python3
"""Find and repair the defects that live in stored CEDAR artifacts rather than in code.

Each check begins the same way: a query over stored artifacts that says how far a known defect
generalizes. This is that query, and for defects whose correction is settled it is also the rewrite.

Two sources are supported. A tree of artifact files is the corpus, and a Mongo artifact store is
what a deployment holds. Reporting is the default and mutates nothing; `--apply` requires explicit
items. Mongo writes first persist canonical Extended JSON pre-images and use conditional replacement.

The corpus keeps preprod captures beside their corrected copies, named `*-original.json`, so a
defect stays legible after it has been fixed everywhere it mattered. Those captures are evidence
and are skipped unless `--include-originals` asks for them.

Usage:

    cedar_artifact_patch.py --tree ../../cedar-test-artifacts/artifacts
    cedar_artifact_patch.py --mongo mongodb://localhost:27017 --db cedar
    cedar_artifact_patch.py --mongo mongodb://localhost:27017 --db cedar --items 26,27,28 --apply
"""

from __future__ import annotations

import argparse
import collections
import copy
import datetime as dt
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator, Optional
from urllib.parse import urlsplit

JsonNode = Any

# The collections a CEDAR artifact store keeps, and the resource each holds.
COLLECTIONS = {
    "templates": "template",
    "template-elements": "element",
    "template-fields": "field",
    "template-instances": "instance",
}

CATALOG = "/Users/martin/CEDAR/cedar-term/catalog.sqlite"

# Prefixes and system keys an instance's `@context` always carries. Anything else naming a string
# is a term for a child or an attribute, which is what item 30 is about.
CONTEXT_PREFIXES = {
    "schema", "pav", "oslc", "rdfs", "xsd", "skos", "bibo", "dc", "dcterms", "prov", "rdf", "owl",
}
SYSTEM_CONTEXT_KEYS = {
    "schema:isBasedOn", "schema:name", "schema:description", "pav:derivedFrom", "pav:createdOn",
    "pav:createdBy", "pav:lastUpdatedOn", "oslc:modifiedBy", "skos:notation", "rdfs:label",
    "schema:identifier",
}

# A granularity of a day or coarser can only be a date; below that a field may be a time of day or a
# full timestamp, and the granularity does not say which. Measured over the shared corpus, where 64
# of 64 date granularities agree and both sub-day granularities appear against two temporal types.
GRANULARITY_TO_TEMPORAL_TYPE = {
    "year": "xsd:date",
    "month": "xsd:date",
    "day": "xsd:date",
}
SUB_DAY_GRANULARITIES = {"hour", "minute", "second", "decimalSecond"}

DATE_TIME_VALUE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]")
TIME_ONLY_VALUE = re.compile(r"^\d{2}:\d{2}")

# What a constraint entry constrains, for a message that reads. A `classes` entry carries no acronym
# of its own, which is why the distinction is worth naming when one cannot be resolved.
CONSTRAINT_KINDS = {
    "ontologies": "this ontology constraint",
    "valueSets": "this value set",
    "classes": "this class",
    "branches": "this branch",
}

# `source` is the legacy free-text display string, so it holds either an acronym on its own or a name
# with the acronym in parentheses, as in "Human Disease Ontology (DOID)".
PARENTHESIZED_ACRONYM = re.compile(r"\(([A-Za-z][A-Za-z0-9_.-]{1,63})\)\s*$")
BARE_ACRONYM = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{1,63}$")
BIOPORTAL_ONTOLOGY_URL = re.compile(
    r"https?://(?:data|bioportal)[.]bioontology[.]org/ontologies/([A-Za-z0-9_.-]+)(?:[/?#].*)?$"
)


def acronym_from_source(source: Optional[str]) -> Optional[str]:
    """The acronym a legacy `source` string names, when it names one at all."""
    if not isinstance(source, str):
        return None
    service = re.fullmatch(r"https?://data[.]bioontology[.]org/ontologies/([A-Za-z0-9_.-]+)/?", source)
    if service:
        return service.group(1)
    parenthesized = PARENTHESIZED_ACRONYM.search(source)
    if parenthesized:
        return parenthesized.group(1)
    return source.strip() if BARE_ACRONYM.fullmatch(source.strip()) else None


def explicit_acronym_from_source(source: Optional[str]) -> Optional[str]:
    """An acronym explicitly encoded in `source` (parenthesized or BioPortal ontology URL).

    Unlike `acronym_from_source`, a bare single-word display name such as "Gazetteer" is not treated
    as a competing acronym when the entry already states `acronym` or `sourceAcronym`.
    """
    if not isinstance(source, str):
        return None
    url = BIOPORTAL_ONTOLOGY_URL.fullmatch(source.strip())
    if url:
        return url.group(1)
    parenthesized = PARENTHESIZED_ACRONYM.search(source)
    if parenthesized:
        return parenthesized.group(1)
    return None

ITEMS = {
    25: "temporal-type",
    26: "derived-from",
    27: "empty-id",
    28: "ui-pages",
    29: "empty-attribute-name",
    30: "orphan-context-term",
    31: "constraint-iri",
    32: "inherently-multiple-shape",
    33: "static-field-required",
    34: "description-key",
    35: "constraint-source-system",
}

STATIC_TEMPLATE_FIELD = "https://schema.metadatacenter.org/core/StaticTemplateField"

# What the legacy Template Designer stored for a description its author left empty. It filled the gap
# with the translation of one of these keys. That translation is the empty string, but the
# translations load asynchronously, and until they have loaded angular-translate answers with the key
# itself, which is what was stored.
DESCRIPTION_KEYS = {"VALIDATION.noDescriptionField", "VALIDATION.noDescriptionElement"}


@dataclass
class Finding:
    """One defect in one artifact, and the repair for it when the correction is settled."""

    item: int
    source: str
    path: str
    note: str
    repair: Optional[Callable[[], None]] = None

    @property
    def slug(self) -> str:
        return ITEMS[self.item]

    @property
    def fixable(self) -> bool:
        return self.repair is not None


@dataclass
class Report:
    findings: list[Finding] = field(default_factory=list)
    documents: int = 0
    unreadable: list[str] = field(default_factory=list)
    backups: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    backup_directory: Optional[str] = None

    def add(self, finding: Finding) -> None:
        self.findings.append(finding)

    def by_item(self) -> dict[int, list[Finding]]:
        grouped: dict[int, list[Finding]] = collections.defaultdict(list)
        for f in self.findings:
            grouped[f.item].append(f)
        return grouped


# --------------------------------------------------------------------------------------------------
# The detectors. Each takes one node of a document and yields what is wrong with that node alone.
# --------------------------------------------------------------------------------------------------


def detect_derived_from(node: dict, source: str, path: str) -> Iterator[Finding]:
    """26. `pav:derivedFrom` names the artifact a copy was made from, and is optional: an artifact
    derived from nothing leaves it out. An empty string claims a derivation from an artifact whose
    identifier is empty, which is no artifact. Both model libraries now refuse it on read."""
    if node.get("pav:derivedFrom") == "":
        yield Finding(26, source, path, "empty pav:derivedFrom, dropping the key",
                      lambda: node.pop("pav:derivedFrom", None))


def detect_empty_id(node: dict, source: str, path: str, is_root: bool) -> Iterator[Finding]:
    """27. An identifier is the repository's to assign, and `null` is how a document says none has
    been assigned. An empty string says one was, and that it is empty. A stored artifact's own `@id`
    being empty is a louder problem than an occurrence's and is reported without a repair."""
    if node.get("@id") != "":
        return
    if is_root:
        yield Finding(27, source, path, "the artifact's own @id is empty, which no rewrite can settle")
    else:
        yield Finding(27, source, path, "empty @id below the artifact root, rewriting to null",
                      lambda: node.__setitem__("@id", None))


def detect_ui_pages(node: dict, source: str, path: str) -> Iterator[Finding]:
    """28. A template's `_ui` may carry `order`, `propertyLabels`, `propertyDescriptions`, `header`
    and `footer`, and the meta-schema pins `additionalProperties` to false, so `CedarValidator`
    rejects a template carrying `pages`. Every occurrence in the shared corpus is the empty array,
    so the key records nothing and dropping it loses nothing. A populated one would be a different
    finding, and is reported without a repair so it cannot be dropped silently."""
    ui = node.get("_ui")
    if not isinstance(ui, dict) or "pages" not in ui:
        return
    pages = ui["pages"]
    if pages:
        yield Finding(28, source, f"{path}/_ui/pages",
                      f"_ui.pages is populated ({json.dumps(pages)[:60]}), so it is not empty residue")
    else:
        yield Finding(28, source, f"{path}/_ui/pages", "empty _ui.pages, a key the meta-schema forbids",
                      lambda: ui.pop("pages", None))


def detect_static_field_required(node: dict, source: str, path: str) -> Iterator[Finding]:
    """33. A static field renders and holds nothing, so it is not a property of an instance, and
    every CEDAR editor omits it when it builds one. A container that names such a child in
    `required`, in `@context.required`, or in `@context.properties` therefore describes an instance
    no editor produces, and no instance of it validates: the artifact is unsatisfiable as stored.

    Two authoring paths put it there. Creating a field inline did so until the Template Designer
    gained its `isStaticField` guard, and adding an existing first-class field still does, because
    the path that adds one never had that guard. The `@context` block is written by a third place,
    which asks only whether the field carries a property IRI and never what type it is.

    The correction is settled, so the repair is offered: the name leaves all three lists, and the
    property IRI goes with it, since a static field is addressed by none. `_ui.order` and
    `_ui.propertyLabels` are where the field legitimately appears and are left alone."""
    properties = node.get("properties")
    if not isinstance(properties, dict):
        return
    context = properties.get("@context")
    context_properties = context.get("properties") if isinstance(context, dict) else None
    context_required = context.get("required") if isinstance(context, dict) else None
    for name, child in properties.items():
        target = child.get("items") if (isinstance(child, dict)
                                        and isinstance(child.get("items"), dict)) else child
        if not isinstance(target, dict) or target.get("@type") != STATIC_TEMPLATE_FIELD:
            continue
        named = []
        if isinstance(node.get("required"), list) and name in node["required"]:
            named.append("required")
        if isinstance(context_required, list) and name in context_required:
            named.append("@context.required")
        if isinstance(context_properties, dict) and name in context_properties:
            named.append("@context.properties")
        if not named:
            continue

        def repair(child_name: str = name) -> None:
            if isinstance(node.get("required"), list):
                node["required"] = [k for k in node["required"] if k != child_name]
            if isinstance(context_required, list) and child_name in context_required:
                context_required.remove(child_name)
            if isinstance(context_properties, dict):
                context_properties.pop(child_name, None)

        yield Finding(33, source, f"{path}/{name}",
                      f"static field named in {', '.join(named)}, so no instance can satisfy it",
                      repair)


def detect_description_key(node: dict, source: str, path: str) -> Iterator[Finding]:
    """34. An artifact with no description has the empty string as its `schema:description`. The
    legacy Template Designer saved a template, element or field whose author left the description
    empty with a translation key in its place, and every editor and viewer that shows a description
    then shows the key. Its designers now store the empty string without asking for a translation.

    The correction is settled, so the repair is offered: the key becomes the empty string. A key is
    not text anyone wrote, so nothing an author wrote is lost.

    The resource server also keeps a description on the artifact's graph node and in the search
    index, and a Mongo write reaches neither. Re-save each artifact repaired in a store through the
    resource server with `PUT ?verbatim=true`, which refreshes both and keeps its provenance."""
    description = node.get("schema:description")
    # Below an artifact's root the same key also names the property in `@context` and `properties`.
    if isinstance(description, str) and description in DESCRIPTION_KEYS:
        yield Finding(34, source, f"{path}/schema:description",
                      f"schema:description is the translation key {description}, emptying it",
                      lambda: node.__setitem__("schema:description", ""))


def detect_empty_attribute_name(node: dict, source: str, path: str) -> Iterator[Finding]:
    """29. An attribute-value field's value is the list of attributes a user named, and each name is
    a sibling key holding that attribute's value. An empty name is an attribute nobody named: it has
    no sibling value and gets no `@context` term, because a property IRI for it would name a property
    nothing can be said about. A field naming no attributes is the empty list."""
    for key, value in list(node.items()):
        if not (isinstance(value, list) and value and all(isinstance(v, str) for v in value)):
            continue
        if "" not in value:
            continue
        context = node.get("@context")
        blocked = "" in node or (isinstance(context, dict) and "" in context)
        note = f"attribute-value field names {value.count('')} empty attribute(s)"
        if blocked:
            yield Finding(29, source, f"{path}/{key}",
                          f"{note}, and something is keyed by the empty name, so the value would be orphaned")
        else:
            yield Finding(29, source, f"{path}/{key}", f"{note}, dropping the empty name(s)",
                          lambda n=node, k=key: n.__setitem__(k, [v for v in n[k] if v != ""]))


def detect_temporal_type(node: dict, source: str, path: str,
                         values: Optional[list[str]] = None) -> Iterator[Finding]:
    """25. A temporal field states what kind of temporal value it holds in
    `_valueConstraints.temporalType`. A field declaring none cannot be filled in: it sits in the
    template as a slot nobody can complete, and no reader refuses it, so nothing surfaces the field
    until a user reaches it.

    `_ui.temporalGranularity` settles the type for a day or coarser. Below that a field may be a
    time of day or a full timestamp, so the values the field already holds decide, and where there
    are none the finding is reported without a repair."""
    ui = node.get("_ui")
    if not isinstance(ui, dict) or ui.get("inputType") != "temporal":
        return
    constraints = node.get("_valueConstraints")
    if isinstance(constraints, dict) and constraints.get("temporalType"):
        return
    if "_valueConstraintRef" in node:
        yield Finding(25, source, path, "missing temporalType must be checked against the pinned definition")
        return

    granularity = ui.get("temporalGranularity")
    derived = GRANULARITY_TO_TEMPORAL_TYPE.get(granularity)
    if derived is None and granularity in SUB_DAY_GRANULARITIES:
        derived = temporal_type_from_values(values)
    if derived is None:
        yield Finding(25, source, path,
                      f"temporal field declares no temporalType and granularity {granularity!r} "
                      f"does not settle it; the values it holds have to")
        return

    def repair() -> None:
        target = node.setdefault("_valueConstraints", {})
        target["temporalType"] = derived

    yield Finding(25, source, path,
                  f"temporal field declares no temporalType, deriving {derived} from granularity "
                  f"{granularity!r}" if granularity in GRANULARITY_TO_TEMPORAL_TYPE else
                  f"temporal field declares no temporalType, deriving {derived} from the values it holds",
                  repair)


def temporal_type_from_values(values: Optional[list[str]]) -> Optional[str]:
    """The temporal type the given values agree on, or nothing when they disagree or there are none."""
    if not values:
        return None
    seen = set()
    for value in values:
        if not isinstance(value, str):
            continue
        if DATE_TIME_VALUE.match(value):
            seen.add("xsd:dateTime")
        elif TIME_ONLY_VALUE.match(value):
            seen.add("xsd:time")
    return seen.pop() if len(seen) == 1 else None


def detect_constraint_iri(node: dict, source: str, path: str,
                          catalog: "Catalog") -> Iterator[Finding]:
    """31. Add only an independently reviewed identity for this authority and release.

    A class's uri is a term identifier. A value set's iri is not an ontology
    identity. Neither is evidence of the owning ontology.
    """
    constraints = node.get("_valueConstraints")
    if not isinstance(constraints, dict):
        return
    for key in ("ontologies", "classes", "branches"):
        entries = constraints.get(key)
        if not isinstance(entries, list):
            continue
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                continue
            where = f"{path}/_valueConstraints/{key}[{index}]"
            if "sourceUri" in entry:
                yield Finding(31, source, where, "carries sourceUri, which is no longer authored")
            if "iri" in entry:
                continue
            if "_valueConstraintRef" in node:
                yield Finding(31, source, where, "no optional ontology iri, pinned snapshot left unchanged")
                continue
            authority = entry.get("sourceSystem", "bioportal")
            explicit = [entry[k] for k in ("sourceAcronym", "acronym") if k in entry]
            legacy = acronym_from_source(entry.get("source"))
            if not isinstance(authority, str) or not authority or authority != authority.strip() or any(
                    not isinstance(x, str) or not x or x.strip() != x for x in explicit):
                yield Finding(31, source, where, "invalid source key")
                continue
            if legacy and (explicit or authority.lower() == "bioportal"):
                explicit.append(legacy)
            if "versionId" in entry or "sourceVersion" in entry:
                yield Finding(31, source, where, "unsupported release selector")
                continue
            if len(set(explicit)) != 1 or (authority.lower() != "bioportal" and
                                          isinstance(entry.get("source"), str) and
                                          re.match(r"https?://data[.]bioontology[.]org/", entry["source"])):
                yield Finding(31, source, where, "missing or conflicting source acronym")
                continue
            acronym = explicit[0]
            version = entry.get("version")
            release = version.get("id") if isinstance(version, dict) else version
            if "version" in entry and (not isinstance(release, str) or
                                       not re.fullmatch(r"[0-9a-f]{64}", release)):
                yield Finding(31, source, where, "invalid or non-exact release selector")
                continue
            canonical = catalog.iri_for(acronym, authority.lower(), release)
            if canonical and ("sourceIri" not in entry or entry["sourceIri"] == canonical):
                yield Finding(31, source, where,
                              f"no canonical iri, writing {canonical} for {authority}:{acronym}",
                              lambda e=entry, v=canonical: e.__setitem__("iri", v))
            else:
                yield Finding(31, source, where, f"no matching reviewed iri for {authority}:{acronym}")


def detect_constraint_source_system(node: dict, source: str, path: str,
                                    catalog: "Catalog") -> Iterator[Finding]:
    """35. Make BioPortal terminology sourceSystem explicit before a second system is served.

    Writes `sourceSystem: "bioportal"` only when the constraint's acronym resolves unambiguously to
    `bioportal` in the catalog. Never derives the serving system from a term IRI, never rewrites a
    local choice or a pinned `_valueConstraintRef` snapshot, and reports anything it cannot prove.
    """
    constraints = node.get("_valueConstraints")
    if not isinstance(constraints, dict):
        return
    for key in ("ontologies", "classes", "branches"):
        entries = constraints.get(key)
        if not isinstance(entries, list):
            continue
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                continue
            if (entry.get("source") == "LOCAL" or entry.get("type") == "Value"
                    or entry.get("termType") == "value"):
                continue
            where = f"{path}/_valueConstraints/{key}[{index}]"
            if "sourceSystem" in entry:
                current = entry["sourceSystem"]
                if isinstance(current, str) and current and current == current.strip():
                    continue
                yield Finding(35, source, where, "invalid sourceSystem value")
                continue
            if "_valueConstraintRef" in node:
                yield Finding(35, source, where,
                              "no explicit sourceSystem, pinned snapshot left unchanged")
                continue

            explicit_keys = [k for k in ("sourceAcronym", "acronym") if k in entry]
            if any(not isinstance(entry[k], str) or not entry[k] or entry[k].strip() != entry[k]
                   for k in explicit_keys):
                yield Finding(35, source, where, "invalid source acronym")
                continue
            if explicit_keys:
                candidates = {entry[k] for k in explicit_keys}
                explicit_source = explicit_acronym_from_source(entry.get("source"))
                if explicit_source:
                    candidates.add(explicit_source)
                if len(candidates) != 1:
                    yield Finding(35, source, where, "conflicting source acronym")
                    continue
                acronym = next(iter(candidates))
            else:
                legacy = (explicit_acronym_from_source(entry.get("source"))
                          or acronym_from_source(entry.get("source")))
                if not legacy:
                    yield Finding(35, source, where, "missing source acronym")
                    continue
                acronym = legacy

            system = (catalog.source_system_for(acronym)
                      if hasattr(catalog, "source_system_for") else None)
            if system == "bioportal":
                yield Finding(35, source, where,
                              f"no explicit sourceSystem, writing {system} for {acronym}",
                              lambda e=entry, v=system: e.__setitem__("sourceSystem", v))
            else:
                yield Finding(35, source, where,
                              f"cannot establish sourceSystem for acronym {acronym}")


def detect_orphan_context_terms(instance: dict, source: str, path: str,
                                declared: Optional[set[str]]) -> Iterator[Finding]:
    """30. The server assigns a property IRI to every attribute an instance names and leaves an
    assigned one alone, but nothing removed a term when the attribute it named was renamed or
    deleted, so a stored context accumulates one orphan per attribute a user changed their mind
    about.

    A term whose name is no key in the instance is not automatically an orphan: it may be a child the
    instance does not fill. Only the template says which, so without one the finding is reported and
    nothing is rewritten."""
    context = instance.get("@context")
    if not isinstance(context, dict):
        return
    for term, value in list(context.items()):
        if term.startswith("@") or term in CONTEXT_PREFIXES or term in SYSTEM_CONTEXT_KEYS:
            continue
        if not isinstance(value, str):
            continue
        if term in instance:
            continue
        if declared is None:
            yield Finding(30, source, f"{path}/@context/{term}",
                          "term names no key in the instance; without the template it cannot be told "
                          "from a child the instance does not fill")
        elif term not in declared:
            yield Finding(30, source, f"{path}/@context/{term}",
                          "term names neither a key in the instance nor a child the template declares",
                          lambda t=term: context.pop(t, None))


def detect_inherently_multiple_shapes(document: JsonNode, source: str) -> Iterator[Finding]:
    """32. Checkbox, attribute-value, and multiple-choice list fields emit arrays whenever they
    are deployed in a template or element. Legacy container artifacts can describe the same child
    as an object, making every populated instance fail its exact JSON Schema.

    A standalone field artifact is deliberately excluded: it is the reusable inner field
    definition and is correctly object-shaped. Only child deployments under a template or element's
    ``properties`` are inspected. Repair is intentionally confined to this report-first migration
    tool; loading an artifact in the Template Designer does not rewrite it. Arbitrary field metadata
    remains on the inner definition and cardinality stays on the array envelope.
    """

    def pointer_segment(value: str) -> str:
        return value.replace("~", "~0").replace("/", "~1")

    def inherent(field: dict) -> bool:
        ui = field.get("_ui")
        if not isinstance(ui, dict):
            return False
        input_type = ui.get("inputType")
        if input_type in {"checkbox", "attribute-value"}:
            return True
        constraints = field.get("_valueConstraints")
        return (input_type == "list" and isinstance(constraints, dict)
                and constraints.get("multipleChoice") is True)

    def visit_container(container: JsonNode, path: str) -> Iterator[Finding]:
        if not isinstance(container, dict):
            return
        schema = container.get("items") if container.get("type") == "array" else container
        if not isinstance(schema, dict):
            return
        properties = schema.get("properties")
        if not isinstance(properties, dict):
            return

        for name, declared in properties.items():
            if not isinstance(declared, dict):
                continue
            where = f"{path}/properties/{pointer_segment(name)}"
            field = declared.get("items") if declared.get("type") == "array" else declared
            if not isinstance(field, dict):
                continue

            if inherent(field):
                if declared.get("type") != "array":
                    min_items = declared.get("minItems")
                    if not isinstance(min_items, int) or isinstance(min_items, bool):
                        # The bound both model libraries read a silent child with. A checkbox
                        # or multiple-choice list takes zero because choosing nothing is a state
                        # it can mean, and an attribute-value field because requiring one would
                        # mean requiring an attribute nobody has named yet. Neither consults
                        # requiredValue.
                        min_items = 0
                    max_items = declared.get("maxItems")
                    bounded_max = (max_items if isinstance(max_items, int)
                                   and not isinstance(max_items, bool) and max_items > 0 else None)
                    if bounded_max is not None and bounded_max < min_items:
                        yield Finding(
                            32, source, where,
                            f"inherently multiple {field.get('_ui', {}).get('inputType')} field is "
                            f"object-shaped, but maxItems {bounded_max} is below minItems {min_items}; "
                            "cardinality needs a decision")
                        continue

                    def repair(target: dict = declared, minimum: int = min_items,
                               maximum: Optional[int] = bounded_max) -> None:
                        inner = copy.deepcopy(target)
                        inner.pop("minItems", None)
                        inner.pop("maxItems", None)
                        target.clear()
                        target["type"] = "array"
                        target["minItems"] = minimum
                        if maximum is not None:
                            target["maxItems"] = maximum
                        target["items"] = inner

                    yield Finding(
                        32, source, where,
                        f"inherently multiple {field.get('_ui', {}).get('inputType')} field is "
                        f"object-shaped, wrapping it as an array with minItems {min_items}",
                        repair)
                continue

            ui = field.get("_ui")
            if (field.get("@type") == "https://schema.metadatacenter.org/core/TemplateElement"
                    or isinstance(ui, dict) and isinstance(ui.get("order"), list)):
                yield from visit_container(field, where)

    yield from visit_container(document, "")


# --------------------------------------------------------------------------------------------------
# Walking a document. One pass, every detector, so a large store is read once.
# --------------------------------------------------------------------------------------------------


def public_ontology_iri(value: Any) -> bool:
    if not isinstance(value, str) or re.search(r"[\\#\s\x00-\x1f]|%(?![A-Fa-f0-9]{2})", value):
        return False
    try:
        uri = urlsplit(value)
        host = uri.hostname
        if (uri.scheme not in ("http", "https") or not host or "." not in host
                or host.rstrip(".").endswith((".local", ".localhost", ".internal"))
                or uri.username is not None or uri.port == 0):
            return False
        try:
            return ipaddress.ip_address(host).is_global
        except ValueError:
            return bool(re.fullmatch(r"[a-z0-9.-]+[a-z][a-z0-9-]*", host))
    except ValueError:
        return False


class Catalog:
    """Review evidence is bound to both the content ID and the download hash.
    A historical pin uses its frozen identity. An unpinned rule uses latest.
    An acronym-only catalog cannot prove either binding.
    """

    def __init__(self, path: str = CATALOG, review: Optional[str] = None,
                 local: Optional[str] = None):
        self.available = False
        self.sources_available = False
        self.unresolved: set[str] = set()
        self.unresolved_systems: set[str] = set()
        self._iris: dict[tuple[str, str, Optional[str]], str] = {}
        self._source_systems: dict[str, set[str]] = collections.defaultdict(set)
        if not Path(path).is_file():
            return

        db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
        try:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "ontology_source" in tables:
                for sysname, name in db.execute("SELECT source_system, acronym FROM ontology_source"):
                    if isinstance(sysname, str) and sysname and isinstance(name, str) and name:
                        self._source_systems[name].add(sysname.lower())
                self.sources_available = True
            if not review:
                return
            decisions = json.loads(Path(review).read_text(encoding="utf-8"))
            approved = {}
            for decision in decisions:
                claim = decision["claim"]
                source = claim["key"]
                key = (source["sourceSystem"], source["acronym"], claim["version"], claim["fileHash"])
                if key in approved:
                    raise ValueError("Repeated release in ontology IRI review")
                iri = decision.get("iri")
                reason = decision.get("reason")
                eligible = (reason in ("declaration", "approvedBinding", "registry")
                            and not claim.get("declarationIssue") and decision.get("peers") == []
                            and public_ontology_iri(iri) and public_ontology_iri(claim.get("declaration"))
                            and (reason == "registry" or iri == claim["declaration"]))
                approved[key] = iri if eligible else None

            allowed = None
            if local is not None:
                allowed = set()
                for raw in local.split(","):
                    token = raw.strip()
                    if not token:
                        continue
                    authority, name = token.split(":", 1) if ":" in token else ("bioportal", token)
                    allowed.add((authority.lower(), name))

            if not {"snapshot", "version_tag", "snapshot_identity", "ontology_source"} <= tables:
                return
            owners = collections.defaultdict(set)
            for sysname, name, iri in db.execute("""
                    SELECT source_system, acronym, iri FROM ontology_source
                    UNION SELECT source_system, acronym, iri FROM snapshot_identity"""):
                if iri:
                    owners[sysname, iri.rstrip("/#")].add(name)
            for (sysname, name, _, _), iri in approved.items():
                if iri:
                    owners[sysname, iri.rstrip("/#")].add(name)
            for sysname, name, version, digest, frozen, current, selected in db.execute("""
                    SELECT s.source_system, s.acronym, s.version_id, s.file_hash, i.iri, o.iri, t.tag
                    FROM snapshot s JOIN ontology_source o USING(source_system, acronym)
                    LEFT JOIN snapshot_identity i USING(source_system, acronym, version_id)
                    LEFT JOIN version_tag t ON t.source_system=s.source_system AND t.acronym=s.acronym
                      AND t.version_id=s.version_id AND t.tag='latest'"""):
                iri = approved.get((sysname, name, version, digest))
                if not iri or owners[sysname, iri.rstrip("/#")] != {name}:
                    continue
                if sysname == "bioportal-current" or (allowed is not None and
                        (sysname, name) not in allowed and (sysname, "*") not in allowed):
                    continue
                if frozen == iri:
                    self._iris[sysname, name, version] = iri
                if selected and current == iri and frozen in (None, iri):
                    self._iris[sysname, name, None] = iri
            self.available = True
        finally:
            db.close()

    def iri_for(self, acronym: str, system: str = "bioportal", version: Optional[str] = None) -> Optional[str]:
        found = self._iris.get((system, acronym, version))
        if found is None:
            self.unresolved.add(f"{system}:{acronym}")
        return found

    def source_system_for(self, acronym: str) -> Optional[str]:
        """Return 'bioportal' only when the catalog proves the acronym resolves solely in BioPortal."""
        systems = self._source_systems.get(acronym)
        if systems == {"bioportal"}:
            return "bioportal"
        self.unresolved_systems.add(acronym)
        return None

    def describe(self) -> str:
        parts = []
        if self.available:
            parts.append(f"Verified {len(self._iris)} source and release bindings")
        else:
            parts.append("No matching release catalog and ownership review. Rule 31 is report-only.")
        if self.sources_available:
            bioportal_only = sum(1 for systems in self._source_systems.values() if systems == {"bioportal"})
            parts.append(f"Loaded {bioportal_only} BioPortal source acronyms for rule 35")
        else:
            parts.append("No terminology catalog loaded. Rule 35 is report-only.")
        return " ".join(parts)


def inspect_document(document: JsonNode, source: str, items: set[int], catalog: Catalog,
                     declared: Optional[set[str]] = None,
                     temporal_values: Optional[dict[str, list[str]]] = None) -> Iterator[Finding]:
    """Every finding in one artifact. `declared` is the set of child names its template declares, and
    `temporal_values` maps a field's name to the values instances hold for it; both are what the
    detectors that need more than the document itself get."""
    if 30 in items and isinstance(document, dict):
        yield from detect_orphan_context_terms(document, source, "", declared)
    if 32 in items:
        yield from detect_inherently_multiple_shapes(document, source)

    def walk(node: JsonNode, path: str, is_root: bool) -> Iterator[Finding]:
        if isinstance(node, dict):
            if 26 in items:
                yield from detect_derived_from(node, source, path or "/")
            if 27 in items:
                yield from detect_empty_id(node, source, path or "/", is_root)
            if 28 in items:
                yield from detect_ui_pages(node, source, path)
            if 29 in items:
                yield from detect_empty_attribute_name(node, source, path)
            if 33 in items:
                yield from detect_static_field_required(node, source, path)
            if 34 in items:
                yield from detect_description_key(node, source, path)
            if 25 in items:
                name = path.rsplit("/", 1)[-1] if path else ""
                yield from detect_temporal_type(
                    node, source, path or "/", (temporal_values or {}).get(name))
            if 31 in items:
                yield from detect_constraint_iri(node, source, path or "/", catalog)
            if 35 in items:
                yield from detect_constraint_source_system(node, source, path or "/", catalog)
            for key, value in node.items():
                if "_valueConstraintRef" in node and key in ("_valueConstraintRef", "_valueConstraints"):
                    # General metadata repairs cannot rewrite a binding or its frozen snapshot.
                    continue
                yield from walk(value, f"{path}/{key}", False)
        elif isinstance(node, list):
            for index, value in enumerate(node):
                yield from walk(value, f"{path}[{index}]", False)

    yield from walk(document, "", True)


def declared_children(template: Optional[JsonNode]) -> Optional[set[str]]:
    """Every child name a template declares, at any depth. A term naming one of these is a child the
    instance does not fill rather than an orphan."""
    if not isinstance(template, dict):
        return None
    names: set[str] = set()

    def walk(node: JsonNode) -> None:
        if isinstance(node, dict):
            properties = node.get("properties")
            if isinstance(properties, dict):
                for name, child in properties.items():
                    if not name.startswith("@") and name not in SYSTEM_CONTEXT_KEYS:
                        names.add(name)
                    walk(child)
            items = node.get("items")
            if isinstance(items, dict):
                walk(items)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(template)
    return names


# --------------------------------------------------------------------------------------------------
# Sources.
# --------------------------------------------------------------------------------------------------


def run_over_tree(root: str, items: set[int], catalog: Catalog, include_originals: bool,
                  apply_repairs: bool) -> Report:
    """Every JSON artifact under a directory. An instance's template is its sibling, which is how the
    corpus is laid out, so item 30 gets one where the layout supplies it."""
    report = Report()
    for directory, _, files in os.walk(root):
        for name in sorted(files):
            if not name.endswith(".json"):
                continue
            if not include_originals and name.endswith("-original.json"):
                continue
            path = os.path.join(directory, name)
            source = os.path.relpath(path, root)
            try:
                with open(path) as handle:
                    document = json.load(handle)
            except (OSError, json.JSONDecodeError) as error:
                report.unreadable.append(f"{source}: {error}")
                continue
            report.documents += 1

            declared = None
            if 30 in items and name.startswith("instance-"):
                # The corpus names an instance's template for the directory holding both, and an
                # instance may be one of several renderings of the same document.
                sibling = os.path.join(directory, f"template-{os.path.basename(directory)}.json")
                if os.path.exists(sibling):
                    try:
                        with open(sibling) as handle:
                            declared = declared_children(json.load(handle))
                    except (OSError, json.JSONDecodeError):
                        declared = None

            found = list(inspect_document(document, source, items, catalog, declared))
            for finding in found:
                report.add(finding)
            if apply_repairs and any(f.fixable for f in found):
                for finding in found:
                    if finding.repair:
                        finding.repair()
                write_json(path, document)
    return report


def write_json(path: str, document: JsonNode) -> None:
    """Rewrite a corpus file in the two-space form the corpus is committed in, newline-terminated."""
    with open(path, "w") as handle:
        json.dump(document, handle, indent=2, ensure_ascii=False)
        handle.write("\n")


def default_backup_dir() -> Path:
    """A unique, durable-by-default destination for one Mongo apply run."""
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    return Path.cwd() / f"cedar-artifact-patch-backup-{stamp}-{os.getpid()}"


def mongo_json(document: JsonNode, json_util: Any, *, indent: Optional[int] = None) -> str:
    """Canonical Extended JSON for hashes and restorable pre-images."""
    arguments: dict[str, Any] = {
        "ensure_ascii": False,
        "sort_keys": True,
    }
    if indent is None:
        arguments["separators"] = (",", ":")
    else:
        arguments["indent"] = indent
    canonical = getattr(json_util, "CANONICAL_JSON_OPTIONS", None)
    if canonical is not None:
        arguments["json_options"] = canonical
    return json_util.dumps(document, **arguments)


def mongo_document_hash(document: JsonNode, json_util: Any) -> str:
    return hashlib.sha256(mongo_json(document, json_util).encode("utf-8")).hexdigest()


def write_mongo_preimage(root: Path, collection: str, source: str, document: JsonNode,
                         json_util: Any) -> tuple[Path, str]:
    """Persist the exact BSON pre-image before attempting its conditional replacement."""
    digest = mongo_document_hash(document, json_util)
    mongo_id = str(document.get("_id", "missing-id"))
    safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", mongo_id)[:80] or "missing-id"
    directory = root / collection
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{safe_id}-{digest[:16]}.json"
    payload = {
        "collection": collection,
        "source": source,
        "preImageSha256": digest,
        "document": document,
    }
    with path.open("x", encoding="utf-8") as handle:
        handle.write(mongo_json(payload, json_util, indent=2))
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    return path, digest


def run_over_mongo(uri: str, database: str, items: set[int], catalog: Catalog,
                   apply_repairs: bool, limit: Optional[int],
                   backup_dir: Optional[Path] = None) -> Report:
    """Every artifact in a store. Templates are read first, so an instance's `schema:isBasedOn` can
    be resolved for item 30 and a template's temporal fields can be checked against the values its
    instances hold for item 25."""
    try:
        from pymongo import MongoClient
        from bson import json_util
    except ImportError:
        sys.exit("pymongo is not installed: pip3 install pymongo")

    backup_root = None
    if apply_repairs:
        backup_root = backup_dir or default_backup_dir()
        try:
            backup_root.mkdir(parents=True, exist_ok=False)
        except FileExistsError as error:
            raise RuntimeError(f"backup directory already exists: {backup_root}") from error

    client = MongoClient(uri, serverSelectionTimeoutMS=5000)
    store = client[database]
    report = Report()
    report.backup_directory = str(backup_root) if backup_root else None

    try:
        templates: dict[str, JsonNode] = {}
        if 30 in items:
            for document in store["templates"].find({}, {"_id": 0}):
                identifier = document.get("@id")
                if identifier:
                    templates[identifier] = document

        for collection, kind in COLLECTIONS.items():
            cursor = store[collection].find({})
            if limit:
                cursor = cursor.limit(limit)
            for fetched in cursor:
                preimage = copy.deepcopy(fetched)
                mongo_id = preimage.get("_id")
                stored = copy.deepcopy(fetched)
                stored.pop("_id", None)
                report.documents += 1
                source = f"{collection}/{stored.get('@id') or mongo_id}"

                declared = None
                if 30 in items and kind == "instance":
                    based_on = stored.get("schema:isBasedOn")
                    declared = declared_children(templates.get(based_on))

                found = list(inspect_document(stored, source, items, catalog, declared))
                for finding in found:
                    report.add(finding)
                if not (apply_repairs and any(f.fixable for f in found)):
                    continue

                for finding in found:
                    if finding.repair:
                        finding.repair()

                expected_hash = mongo_document_hash(preimage, json_util)
                current = store[collection].find_one({"_id": mongo_id})
                current_hash = mongo_document_hash(current, json_util) if current is not None else "missing"
                if current_hash != expected_hash:
                    report.conflicts.append(
                        f"{source}: changed after scan (expected {expected_hash}, found {current_hash})"
                    )
                    return report

                assert backup_root is not None
                backup_path, backup_hash = write_mongo_preimage(
                    backup_root, collection, source, preimage, json_util
                )
                report.backups.append(str(backup_path))
                if backup_hash != expected_hash:
                    raise RuntimeError(f"pre-image hash changed while backing up {source}")

                revision = preimage.get("_cedarRevision", 0)
                if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
                    report.conflicts.append(f"{source}: invalid _cedarRevision {revision!r}")
                    return report
                stored["_id"] = mongo_id
                stored["_cedarRevision"] = revision + 1

                # The hash check gives a useful conflict identity. The full pre-image is the atomic
                # Mongo predicate, so a server save in the gap between find_one and replace_one
                # matches nothing instead of being overwritten.
                result = store[collection].replace_one(preimage, stored)
                if result.matched_count != 1:
                    report.conflicts.append(
                        f"{source}: changed before replace (pre-image {expected_hash})"
                    )
                    return report
    finally:
        client.close()
    return report


# --------------------------------------------------------------------------------------------------
# Reporting.
# --------------------------------------------------------------------------------------------------


def print_report(report: Report, catalog: Catalog, applied: bool, samples: int) -> None:
    print(f"{report.documents} artifacts read")
    if report.backup_directory:
        print(f"{len(report.backups)} Mongo pre-image backup(s) written under "
              f"{report.backup_directory}")
    if report.conflicts:
        print(f"{len(report.conflicts)} concurrent modification conflict(s); repairs stopped:")
        for entry in report.conflicts[:samples]:
            print(f"    {entry}")
    if report.unreadable:
        print(f"{len(report.unreadable)} unreadable:")
        for entry in report.unreadable[:samples]:
            print(f"    {entry}")
    print(catalog.describe())
    print()

    grouped = report.by_item()
    if not grouped:
        print("no findings")
        return

    verb = "repaired" if applied else "repairable"
    print(f"{'item':>5}  {'defect':<22} {'found':>6} {verb:>11}  {'reported':>9}")
    for item in sorted(ITEMS):
        findings = grouped.get(item, [])
        if not findings:
            continue
        fixable = sum(1 for f in findings if f.fixable)
        print(f"{item:>5}  {ITEMS[item]:<22} {len(findings):>6} {fixable:>11}  "
              f"{len(findings) - fixable:>9}")
    print()

    for item in sorted(grouped):
        findings = grouped[item]
        print(f"--- {item}. {ITEMS[item]} ({len(findings)}) ---")
        per_source = collections.Counter(f.source for f in findings)
        for source, count in per_source.most_common(samples):
            print(f"    {count:>5}  {source}")
        if len(per_source) > samples:
            print(f"           … {len(per_source) - samples} more artifacts")
        for finding in findings[:2]:
            print(f"      e.g. {finding.path or '/'} — {finding.note}")
        print()


def parse_arguments(argv: Optional[list[str]] = None) -> tuple[argparse.ArgumentParser,
                                                               argparse.Namespace, set[int]]:
    parser = argparse.ArgumentParser(
        description="Find and repair defects in stored CEDAR artifacts.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Reporting is the default. Nothing is written without --apply.")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--tree", help="directory of artifact files, such as the shared corpus")
    source.add_argument("--mongo", help="Mongo URI of an artifact store")
    parser.add_argument("--db", default="cedar", help="database name for --mongo (default: cedar)")
    parser.add_argument("--items",
                        help="which roadmap items to check, comma-separated (report default: all; "
                             "required with --apply)")
    parser.add_argument("--apply", action="store_true", help="write the repairs")
    parser.add_argument("--backup-dir",
                        help="new directory for Mongo pre-images (default: timestamped directory)")
    parser.add_argument("--include-originals", action="store_true",
                        help="also read *-original.json, the preprod captures a tree keeps as evidence")
    parser.add_argument("--limit", type=int, help="read at most this many artifacts per collection")
    parser.add_argument("--samples", type=int, default=10, help="artifacts to name per item")
    parser.add_argument("--local-ontologies", help="Target service's comma-separated local ontology allowlist")
    parser.add_argument("--source-review", help="Reviewed DeriveOntologyIriBackfill JSON for rule 31")
    parser.add_argument("--catalog", default=CATALOG, help="terminology catalog for canonical IRIs")
    parser.add_argument("--json", help="write the findings to this file as JSON")
    arguments = parser.parse_args(argv)

    if arguments.apply and arguments.items is None:
        parser.error("--apply requires an explicit --items list")
    if arguments.backup_dir and not (arguments.mongo and arguments.apply):
        parser.error("--backup-dir requires --mongo and --apply")

    raw_items = arguments.items
    if raw_items is None:
        raw_items = ",".join(str(i) for i in sorted(ITEMS))
    try:
        items = {int(value) for value in raw_items.split(",") if value.strip()}
    except ValueError:
        parser.error(f"--items takes numbers from {sorted(ITEMS)}")
    if not items:
        parser.error("--items must name at least one repair item")
    unknown = items - set(ITEMS)
    if unknown:
        parser.error(f"unknown items {sorted(unknown)}; known items are {sorted(ITEMS)}")
    if arguments.apply and 31 in items and (not arguments.source_review or not arguments.local_ontologies):
        parser.error("applying rule 31 requires --source-review and --local-ontologies from the target service")
    if arguments.apply and 35 in items and not Path(arguments.catalog).is_file():
        parser.error("applying rule 35 requires an existing --catalog sqlite file")
    return parser, arguments, items


def main() -> None:
    parser, arguments, items = parse_arguments()

    catalog = Catalog(arguments.catalog, arguments.source_review, arguments.local_ontologies)

    if arguments.tree:
        if arguments.apply and arguments.include_originals:
            parser.error("--apply with --include-originals would rewrite the captures kept as evidence")
        report = run_over_tree(arguments.tree, items, catalog, arguments.include_originals,
                               arguments.apply)
    else:
        report = run_over_mongo(arguments.mongo, arguments.db, items, catalog, arguments.apply,
                                arguments.limit,
                                Path(arguments.backup_dir) if arguments.backup_dir else None)

    print_report(report, catalog, arguments.apply, arguments.samples)

    if arguments.json:
        with open(arguments.json, "w") as handle:
            json.dump([{"item": f.item, "defect": f.slug, "artifact": f.source, "path": f.path,
                        "note": f.note, "repairable": f.fixable} for f in report.findings],
                      handle, indent=2)
        print(f"findings written to {arguments.json}")

    if catalog.unresolved:
        print(f"acronyms the catalog cannot derive an IRI for: "
              f"{', '.join(sorted(catalog.unresolved))}")
    if catalog.unresolved_systems:
        print(f"acronyms the catalog cannot establish a sourceSystem for: "
              f"{', '.join(sorted(catalog.unresolved_systems))}")
    if report.conflicts:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
